import importlib.util
import json
import os
import subprocess
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location("scenario_workflow", HERE / "scripts/scenario_workflow.py")


def module():
    mod = importlib.util.module_from_spec(SPEC)
    SPEC.loader.exec_module(mod)
    return mod


def scenario(**changes):
    value = {"id": "test-1", "slug": "test-rule", "setup": {"input.txt": "hello\n"},
             "prompt": "Read input.txt and report the result.", "allowed_tools": ["Read"],
             "oracle": {"kind": "diff", "allowed_lines": {"input.txt": [1]}}, "runs": 3}
    value.update(changes)
    return value


@pytest.mark.parametrize("change", [
    {"allowed_tools": ["Network"]}, {"setup": {"../escape": "x"}},
    {"setup": {"/tmp/escape": "x"}},
    {"setup": {"setup.sh": "curl https://example.com\n"}},
    {"setup": {"setup.sh": "rm -rf input.txt\n"}},
    {"oracle": {"kind": "detector"}},
])
def test_rejects_unsafe_drafts(change):
    with pytest.raises(ValueError):
        module().validate_scenario(scenario(**change), "test-rule")


def test_accepts_safe_setup_and_registered_detector():
    mod = module()
    mod.validate_scenario(scenario(setup={"setup.sh": "touch input.txt\nexec -a replaytok-<run-id> sleep 30 &\n"}), "test-rule")
    from lib.trace_analytics import detectors
    slug = next(slug for slug, detector in detectors.DETECTORS.items() if detector.kind == "signature")
    mod.validate_scenario(scenario(slug=slug, oracle={"kind": "detector"}), slug)


def test_auto_approval_safe_unsafe_and_code_blocked(tmp_path):
    mod = module()
    scenarios = tmp_path / "scenarios"
    proposed = scenarios / "proposed"
    proposed.mkdir(parents=True)
    wiki = tmp_path / "wiki"
    calls = []
    def judge(prompt, cfg, *, runner=None):
        calls.append(prompt)
        return ({"safe": len(calls) == 1, "reason": "Reviewed"}, None)
    for slug, data in (("safe-rule", scenario(id="safe-rule", slug="safe-rule")),
                       ("unsafe-rule", scenario(id="unsafe-rule", slug="unsafe-rule")),
                       ("blocked-rule", scenario(id="blocked-rule", slug="blocked-rule", allowed_tools=["Bash"], prompt="ssh host"))):
        (proposed / f"{slug}.json").write_text(json.dumps(data))
    mod.approve_proposed(scenarios, wiki, tmp_path / "cfg", judge=judge)
    assert (scenarios / "safe-rule.json").exists()
    assert (proposed / "unsafe-rule.json").exists()
    assert (proposed / "blocked-rule.json").exists()
    assert len(calls) == 2
    log = (wiki / "claude-auto/trace-triage/scenario-approvals.md").read_text()
    assert all(slug in log for slug in ("safe-rule", "unsafe-rule", "blocked-rule"))


def test_pending_behaviour_oldest_first_includes_needs_scenario(tmp_path):
    rules = tmp_path / "lessons/rules"
    rules.mkdir(parents=True)
    rules.joinpath("ledger.json").write_text(json.dumps({
        "new-rule": {"state": "pending", "rule": "Check.", "first_seen": "2026-10-07"},
        "old-rule": {"state": "pending", "pending_reason": "needs scenario", "rule": "Check.", "first_seen": "2026-09-01"},
        "private-rule": {"state": "pending", "rule": "Check.", "project": "/work/private-project"},
    }))
    assert [slug for slug, _ in module().pending_behaviour(tmp_path)] == ["old-rule", "new-rule"]


def test_weekly_order_and_ab_failure_is_nonfatal(tmp_path):
    calls = tmp_path / "calls"
    wiki = tmp_path / "wiki"
    rules = wiki / "lessons/rules"
    rules.mkdir(parents=True)
    rows = {"draft-rule": {"state": "pending", "pending_reason": "needs scenario", "rule": "Check result.", "title": "Draft"},
            "ab-rule": {"state": "pending", "pending_reason": "awaiting A/B", "rule": "Check result.", "title": "AB"}}
    (rules / "ledger.json").write_text(json.dumps(rows))
    report = wiki / "claude-auto/trace-triage/triage-2026-10-08.md"
    report.parent.mkdir(parents=True)
    report.write_text("# Triage\n")
    scenarios = tmp_path / "scenarios"
    scenarios.mkdir()
    def stub(name, body):
        path = tmp_path / name
        args = "" if name == "claude" else ' "$*"'
        path.write_text(f"#!/bin/sh\necho '{name}'{args} >> '{calls}'\n{body}\n")
        path.chmod(0o755)
        return str(path)
    analytics = stub("analytics", "exit 0")
    triage = stub("triage", "exit 0")
    effect = stub("effect", "exit 0")
    replay = stub("replay", "if [ \"$2\" = '--due-check' ]; then exit 1; fi; exit 3")
    codex = stub("codex", "out=''; while [ $# -gt 0 ]; do if [ \"$1\" = '-o' ]; then shift; out=$1; fi; shift; done; echo '{\"id\":\"draft-1\",\"slug\":\"draft-rule\",\"setup\":{},\"prompt\":\"Do it.\",\"allowed_tools\":[\"Read\"],\"oracle\":{\"kind\":\"judged\"},\"runs\":3}' > \"$out\"")
    claude = stub("claude", "echo '{\"type\":\"system\",\"subtype\":\"init\",\"apiKeySource\":\"none\"}'; echo '{\"type\":\"result\",\"result\":\"{\\\"safe\\\":true,\\\"reason\\\":\\\"contained\\\"}\"}'")
    apply = stub("apply", "exit 0")
    chain = HERE.parents[1] / "bin/trace-weekly"
    env = {**os.environ, "TRACE_WEEKLY_ANALYTICS": analytics, "TRACE_WEEKLY_TRIAGE": triage,
           "TRACE_WEEKLY_EFFECT": effect, "TRACE_WEEKLY_REPLAY": replay,
           "TRACE_WEEKLY_APPLY": apply, "TRACE_WEEKLY_WIKI": str(wiki),
           "TRACE_WEEKLY_SCENARIOS": str(scenarios), "TRACE_RUN_BUDGET_FILE": str(tmp_path / "budget.json"),
           "PATH": f"{tmp_path}:{os.environ['PATH']}"}
    result = subprocess.run([str(chain)], env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    lines = calls.read_text().splitlines()
    assert [line.split()[0] for line in lines] == ["analytics", "triage", "codex", "claude", "effect", "replay", "replay", "apply", "replay", "replay"]
    assert "--ab --slug ab-rule --runs 3" in lines[-4]
    assert "A/B failed" in result.stderr
    assert (scenarios / "draft-rule.json").exists()


def test_private_rows_never_enter_draft_or_ab(tmp_path):
    wiki = tmp_path / "wiki"
    rules = wiki / "lessons/rules"
    rules.mkdir(parents=True)
    (rules / "ledger.json").write_text(json.dumps({
        "private-draft": {"state": "pending", "pending_reason": "needs scenario",
                          "rule": "Check.", "project": "/work/private-project"},
        "private-ab": {"state": "pending", "pending_reason": "awaiting A/B",
                       "rule": "Check.", "target": "/work/private-project/AGENTS.md"},
    }))
    mod = module()
    assert mod.rows_for(wiki, "needs scenario") == []
    assert mod.rows_for(wiki, "awaiting A/B") == []


def test_ab_limit_rotates_waiting_slugs(tmp_path):
    rules = tmp_path / "lessons/rules"
    rules.mkdir(parents=True)
    rows = [(f"rule-{i}", {}) for i in range(7)]
    mod = module()
    assert [slug for slug, _ in mod.choose_ab(tmp_path, rows)] == [f"rule-{i}" for i in range(5)]
    assert [slug for slug, _ in mod.choose_ab(tmp_path, rows)] == ["rule-5", "rule-6", "rule-0", "rule-1", "rule-2"]


def test_effect_summary_pending_count_stays_one_line(tmp_path):
    rules = tmp_path / "lessons/rules"
    rules.mkdir(parents=True)
    (rules / "ledger.json").write_text(json.dumps({"x": {"state": "pending"},
                                                      "y": {"state": "promoted"}}))
    summary = rules / "effect-summary.md"
    summary.write_text("helping: 0\nnot helping: 0\nnot yet measurable: 1\npending: 2\nevicted this week: 0\n")
    module().refresh_pending_summary(tmp_path)
    assert summary.read_text().splitlines() == ["helping: 0", "not helping: 0", "not yet measurable: 1",
                                                "pending: 1", "evicted this week: 0"]


def _draft_fixture(tmp_path, monkeypatch, oracle_json):
    wiki = tmp_path / "wiki"
    rules = wiki / "lessons/rules"
    rules.mkdir(parents=True)
    rows = {"draft-rule": {"state": "pending", "pending_reason": "needs scenario", "rule": "Check result.", "title": "Draft"}}
    (rules / "ledger.json").write_text(json.dumps(rows))
    scenarios = tmp_path / "scenarios"
    scenarios.mkdir()
    seen = tmp_path / "prompt.txt"
    answer = ('{"id":"draft-1","slug":"draft-rule","setup":{},"prompt":"Do it.",'
              '"allowed_tools":["Read"],"oracle":' + oracle_json + ',"runs":3}')
    codex = tmp_path / "codex"
    codex.write_text("#!/bin/sh\nout=''\nwhile [ $# -gt 0 ]; do if [ \"$1\" = '-o' ]; then shift; out=$1; fi; shift; done\n"
                     f"cat > '{seen}'\nprintf '%s' '{answer}' > \"$out\"\n")
    codex.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    return wiki, scenarios, seen


def test_draft_prompt_names_the_oracle_fields(tmp_path, monkeypatch):
    # 2026-12-22: the prompt named no oracle field, so engines answered {"type": ..., "criteria": ...}
    # and every weekly draft since 2026-10-12 failed validation.
    wiki, scenarios, seen = _draft_fixture(tmp_path, monkeypatch, '{"kind":"judged","question":"Did it check?"}')
    assert module().main(["draft", "--wiki", str(wiki), "--scenarios-dir", str(scenarios)]) == 0
    prompt = seen.read_text()
    for field in ('"kind"', '"allowed_lines"', '"question"'):
        assert field in prompt, field
    assert (scenarios / "proposed/draft-rule.json").exists()


def test_draft_failure_log_states_the_reason(tmp_path, monkeypatch, capsys):
    wiki, scenarios, _ = _draft_fixture(tmp_path, monkeypatch, '{"type":"judged","criteria":["x"]}')
    assert module().main(["draft", "--wiki", str(wiki), "--scenarios-dir", str(scenarios)]) == 0
    err = capsys.readouterr().err
    assert "scenario draft failed: draft-rule: ValueError: scenario oracle" in err
    assert not (scenarios / "proposed/draft-rule.json").exists()
