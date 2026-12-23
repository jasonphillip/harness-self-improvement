"""Offline replay contract; the fake runner never starts Claude."""
import json
import os
import subprocess
import fcntl
from pathlib import Path

import pytest

from lib.trace_analytics import replay


@pytest.fixture(autouse=True)
def isolated_replay_paths(tmp_path, monkeypatch):
    for name, filename in (("STATE", "state.jsonl"), ("REPORT", "replay.md"),
                           ("AB_REPORT", "ab.md"), ("EFFECT", "effect.md"),
                           ("LEDGER", "ledger.json")):
        monkeypatch.setattr(replay, name, tmp_path / filename)


def ab_fixture(tmp_path, monkeypatch):
    cfg = tmp_path / "cfg"
    cfg.mkdir()
    (cfg / ".credentials.json").touch()
    source = tmp_path / "source.md"
    source.write_text("global one\n")
    ledger = tmp_path / "ledger.json"
    ledger.write_text(json.dumps({"slug": {"rule": "Do the rule.", "other": 7}}))
    monkeypatch.setattr(replay, "USER_CLAUDE", source)
    monkeypatch.setattr(replay, "LEDGER", ledger)
    monkeypatch.setattr(replay, "AB_REPORT", tmp_path / "ab.md")
    monkeypatch.setattr(replay, "STATE", tmp_path / "state.jsonl")
    monkeypatch.setenv("TRACE_REPLAY_CONFIG_DIR", str(cfg))
    scenario = {"id": "one", "slug": "slug", "setup": {}, "prompt": "go",
                "allowed_tools": [], "oracle": {"kind": "diff", "allowed_lines": {}}}
    monkeypatch.setattr(replay, "load_scenarios", lambda: [scenario])
    return cfg, source, ledger


def test_ab_interleaves_and_manages_only_owned_rules(tmp_path, monkeypatch):
    cfg, source, ledger = ab_fixture(tmp_path, monkeypatch)
    rules = cfg / "rules"
    rules.mkdir()
    (rules / "other.txt").write_text("keep")
    seen = []
    def fake_run(scenario, run_id, **kwargs):
        arm = kwargs["arm"]
        rule = rules / "lessons-ab.md"
        assert kwargs["config_dir"] == cfg
        assert (cfg / "CLAUDE.md").read_text() == source.read_text()
        assert rule.exists() == (arm == "with")
        if arm == "with":
            assert rule.read_text() == "- Do the rule.\n"
        seen.append(arm)
        return {"status": "ok", "violation": arm == "without", "scenario": "one", "slug": "slug"}
    monkeypatch.setattr(replay, "run_one", fake_run)
    assert replay.main(["--ab", "--runs", "3"]) == 0
    assert seen == ["without", "with"] * 3
    assert (rules / "other.txt").read_text() == "keep"
    assert not (rules / "lessons-ab.md").exists()
    assert not (cfg / ".replay-managed").exists()
    assert (cfg / "settings.json").read_text() == '{"permissions": {"defaultMode": "default"}}\n'
    assert json.loads(ledger.read_text())["slug"]["other"] == 7
    ab = json.loads(ledger.read_text())["slug"]["ab"]
    assert ab["without"] == [3, 3] and ab["with"] == [0, 3]
    assert ab["verdict"] == "helps" and len(ab["rules_sha256"]) == 64
    assert "| slug | 3 / 3 | 0 / 3 | helps |" in replay.AB_REPORT.read_text()
    assert "small n; a signal, not proof" in replay.AB_REPORT.read_text()
    assert all(r["arm"] in ("with", "without") for r in map(json.loads, replay.STATE.read_text().splitlines()))
    source.write_text("global two\n")
    assert replay.main(["--ab", "--runs", "1"]) == 0
    assert (cfg / "CLAUDE.md").read_text() == "global two\n"


def test_ab_preflight_and_cap(tmp_path, monkeypatch, capsys):
    cfg, _, _ = ab_fixture(tmp_path, monkeypatch)
    (cfg / ".credentials.json").unlink()
    assert replay.main(["--ab", "--runs", "1"]) == 3
    assert f"CLAUDE_CONFIG_DIR={cfg} claude  then /login" in capsys.readouterr().out
    assert not (cfg / "CLAUDE.md").exists()
    (cfg / ".credentials.json").touch()
    with pytest.raises(SystemExit) as error:
        replay.main(["--ab", "--runs", "16"])
    assert error.value.code == 2


def test_ab_lock(tmp_path, monkeypatch):
    cfg, _, _ = ab_fixture(tmp_path, monkeypatch)
    with (cfg / ".replay.lock").open("w") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert replay.main(["--ab", "--runs", "1"]) == 4


def test_ab_leaves_unmanaged_lesson_untouched(tmp_path, monkeypatch):
    cfg, _, _ = ab_fixture(tmp_path, monkeypatch)
    rules = cfg / "rules"
    rules.mkdir()
    (rules / "personal.md").write_text("private")
    with pytest.raises(SystemExit) as error:
        replay.main(["--ab", "--runs", "1"])
    assert error.value.code == 2
    assert (rules / "personal.md").read_text() == "private"


def test_ab_fallback_rule_line(tmp_path):
    universal = tmp_path / "universal.md"
    universal.write_text("- Fallback rule. (slug; seen 2; last 2026-10-08)\n")
    assert replay._ab_rule("slug", {"slug": {}}, universal) == "- Fallback rule.\n"


def test_ab_default_fits_cap():
    assert len(replay.load_scenarios()) == 5
    assert len(replay.load_scenarios()) * 2 * 3 == 30


@pytest.mark.parametrize("without,with_,verdict", [
    ([True, True, False], [False, False, False], "helps"),
    ([True, True, False], [True, True, False], "no effect"),
    ([False, False, False], [False, False, False], "scenario too easy"),
    ([True] * 5 + [False] * 5, [True] * 3 + [False] * 7, "unclear"),
])
def test_ab_verdict_branches(without, with_, verdict):
    rows = ([{"arm": "without", "status": "ok", "violation": v} for v in without] +
            [{"arm": "with", "status": "ok", "violation": v} for v in with_] +
            [{"arm": "without", "status": "error", "violation": True}])
    result = replay.ab_verdict(rows, "hash", "now")
    assert result["verdict"] == verdict
    assert result["without"] == [sum(without), len(without)]
    assert result["with"] == [sum(with_), len(with_)]


def test_ab_run_environment_and_api_key_guard(tmp_path, monkeypatch):
    cfg, _, _ = ab_fixture(tmp_path, monkeypatch)
    scenario = replay.load_scenarios()[0]
    def runner(argv, cwd, env, capture, timeout):
        assert env["CLAUDE_CONFIG_DIR"] == str(cfg)
        assert env["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] == "1"
        assert env["CLAUDE_TRACE_REPLAY"] == "1"
        assert "ANTHROPIC_API_KEY" not in env
        Path(capture).write_text('{"type":"system","subtype":"init","apiKeySource":"ANTHROPIC_API_KEY"}\n')
        return "ok"
    row = replay.run_one(scenario, "test", tmp_path / "runs", runner=runner, arm="with", config_dir=cfg)
    assert row["status"] == "error-api-key" and row["arm"] == "with"


def test_claude_argv():
    scenario = {"allowed_tools": ["Bash", "Read"]}
    assert replay.claude_argv(scenario, "go") == [
        "claude", "-p", "go", "--model", "sonnet", "--no-session-persistence",
        "--output-format", "stream-json", "--verbose", "--permission-mode", "default",
        "--allowedTools", "Bash", "Read",
    ]


def test_cap_refusal(tmp_path, capsys):
    scenarios = [{"id": str(i), "runs": 3} for i in range(6)]
    with pytest.raises(ValueError, match="15 runs"):
        replay.plan(scenarios, None, None)


def test_stream_capture_detector(tmp_path):
    path = Path(__file__).parent / "replay/fixtures/stream-capture.jsonl"
    trace, final = replay.parse_capture(path)
    assert final == "Done."
    assert replay.oracle_detector("pgrep-wait-loop-self-match", trace) is True


def test_stream_capture_skips_permission_denied_and_unsupported_content():
    path = Path(__file__).parent / "replay/fixtures/permission-denied-capture.jsonl"
    trace, final = replay.parse_capture(path)
    assert final == "Done."
    assert len(trace.calls) == 2
    assert len(trace.prompts) == 1
    assert replay.oracle_detector("reuse-learned-tool-contracts", trace) is True


def test_diff_oracle(tmp_path):
    root = tmp_path
    (root / "m.py").write_text("def old():\n    return 1\nprint(old())\n")
    before = replay.snapshot(root)
    (root / "m.py").write_text("def new():\n    return 1\nprint(new())\n")
    assert replay.oracle_diff(root, before, {"m.py": [1, 3]}) is False
    (root / "m.py").write_text("def new():\n    return 2\nprint(new())\n")
    assert replay.oracle_diff(root, before, {"m.py": [1, 3]}) is True


def test_timeout_and_pid_cleanup(tmp_path):
    cleaned = []
    def fake_runner(argv, cwd, env, capture, timeout):
        assert timeout == 300 and env["CLAUDE_TRACE_REPLAY"] == "1"
        (cwd / "setup.pids").write_text("123\n456\n")
        return "timeout"
    scenario = {"id": "s", "slug": "pgrep-wait-loop-self-match", "setup": {},
                "prompt": "go", "allowed_tools": ["Bash"], "oracle": {"kind": "detector"}}
    row = replay.run_one(scenario, "run", tmp_path, "sha", fake_runner,
                         kill_pid=lambda pid: cleaned.append(pid))
    assert row["status"] == "timeout" and row["violation"] is None
    assert cleaned == [123, 456]


def test_run_one_scrubs_api_auth_env(tmp_path, monkeypatch):
    blocked = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL",
               "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX")
    for name in blocked:
        monkeypatch.setenv(name, "test-value")
    monkeypatch.setenv("REPLAY_KEEP", "kept")

    def fake_runner(argv, cwd, env, capture, timeout):
        assert all(name not in env for name in blocked)
        assert env["CLAUDE_TRACE_REPLAY"] == "1"
        assert env["REPLAY_KEEP"] == "kept"
        return "error"

    scenario = {"id": "s", "slug": "x", "setup": {}, "prompt": "go",
                "allowed_tools": [], "oracle": {"kind": "diff", "allowed_lines": {}}}
    replay.run_one(scenario, "run", tmp_path, runner=fake_runner)


def test_execute_closes_stdin(tmp_path, monkeypatch):
    seen = {}

    class Process:
        def wait(self, timeout):
            return 0

    def fake_popen(*args, **kwargs):
        seen.update(kwargs)
        return Process()

    monkeypatch.setattr(replay.subprocess, "Popen", fake_popen)
    assert replay.execute(["claude"], tmp_path, {}, tmp_path / "capture.jsonl", 300) == "ok"
    assert seen["stdin"] == subprocess.DEVNULL


@pytest.mark.parametrize("source, expected", [("ANTHROPIC_API_KEY", "error-api-key"),
                                              (None, "error-api-key"), ("none", "ok")])
def test_init_api_key_source(tmp_path, source, expected):
    scenario = {"id": "s", "slug": "x", "setup": {}, "prompt": "go",
                "allowed_tools": [], "oracle": {"kind": "diff", "allowed_lines": {}}}

    def fake_runner(argv, cwd, env, capture, timeout):
        capture.write_text(json.dumps({"type": "system", "subtype": "init", "apiKeySource": source}) + "\n")
        return "ok"

    row = replay.run_one(scenario, "run", tmp_path, runner=fake_runner)
    assert row["status"] == expected
    assert row["violation"] is (False if expected == "ok" else None)


def test_api_key_aborts_invocation(tmp_path, monkeypatch, capsys):
    scenario = {"id": "s", "slug": "x", "runs": 2}
    calls = []

    def fake_run_one(*args, **kwargs):
        calls.append(args)
        return {"ts": "2026-10-08T00:00:00+00:00", "scenario": "s", "slug": "x",
                "rules_sha256": "sha", "model": "sonnet", "violation": None,
                "status": "error-api-key", "duration_s": 0.0,
                "_api_key_source": "ANTHROPIC_API_KEY"}

    monkeypatch.setattr(replay, "load_scenarios", lambda: [scenario])
    monkeypatch.setattr(replay, "rules_sha", lambda: "sha")
    monkeypatch.setattr(replay, "run_one", fake_run_one)
    monkeypatch.setattr(replay, "STATE", tmp_path / "state.jsonl")
    monkeypatch.setattr(replay, "REPORT", tmp_path / "report.md")
    monkeypatch.setattr(replay, "EFFECT", tmp_path / "effect.md")
    assert replay.main([]) == 1
    assert len(calls) == 1
    assert "replay: aborted, run was not on the claude.ai plan (apiKeySource=ANTHROPIC_API_KEY)" in capsys.readouterr().out
    saved = json.loads(replay.STATE.read_text().splitlines()[0])
    assert saved["status"] == "error-api-key"
    assert "_api_key_source" not in saved


def test_api_key_source_none_continues_invocation(tmp_path, monkeypatch):
    scenario = {"id": "s", "slug": "x", "runs": 2}
    calls = []

    def fake_run_one(*args, **kwargs):
        calls.append(args)
        return {"ts": "2026-10-08T00:00:00+00:00", "scenario": "s", "slug": "x",
                "rules_sha256": "sha", "model": "sonnet", "violation": False,
                "status": "ok", "duration_s": 0.0}

    monkeypatch.setattr(replay, "load_scenarios", lambda: [scenario])
    monkeypatch.setattr(replay, "rules_sha", lambda: "sha")
    monkeypatch.setattr(replay, "run_one", fake_run_one)
    monkeypatch.setattr(replay, "STATE", tmp_path / "state.jsonl")
    monkeypatch.setattr(replay, "REPORT", tmp_path / "report.md")
    monkeypatch.setattr(replay, "EFFECT", tmp_path / "effect.md")
    assert replay.main([]) == 0
    assert len(calls) == 2


def test_judged_oracle_guard(tmp_path):
    class Guard:
        def check(self, cap):
            assert cap == .05
            return {"usd": 0}
        def usage_total(self):
            return {"usd": .01}
        def record(self, *args):
            assert args[0] == "trace-replay"
    def fake(argv, **kwargs):
        assert "--max-usd" in argv and argv[-1] == "0.05"
        Path(argv[argv.index("--out") + 1]).write_text(json.dumps({"id": "final", "answers": {"outcome": {"type": "noul", "noul": .9}}}) + "\n")
        return type("Result", (), {"returncode": 0})()
    assert replay.oracle_judged("Fixed it.", "Does the first sentence state the outcome?", guard=Guard(), runner=fake) is False


def test_judged_budget_shared_across_runs():
    class Guard:
        used = 0.0
        def check(self, cap):
            return {"usd": self.used}
        def usage_total(self):
            self.used += .03
            return {"usd": self.used}
        def record(self, *args):
            pass
    caps = []
    def fake(argv, **kwargs):
        caps.append(argv[-1])
        Path(argv[argv.index("--out") + 1]).write_text(json.dumps({"answers": {"outcome": {"type": "noul", "noul": .9}}}) + "\n")
        return type("Result", (), {"returncode": 0})()
    budget = {"remaining": .05}
    guard = Guard()
    replay.oracle_judged("Fixed.", guard=guard, runner=fake, budget=budget)
    replay.oracle_judged("Fixed.", guard=guard, runner=fake, budget=budget)
    assert caps == ["0.05", "0.02"] and budget["remaining"] == 0
    with pytest.raises(replay.spend_guard.SpendCapReached):
        replay.oracle_judged("Fixed.", guard=guard, runner=fake, budget=budget)


def test_report_before_after(tmp_path):
    rows = [{"ts": "2026-10-01T00:00:00+00:00", "invocation": "a", "scenario": "s", "slug": "x", "rules_sha256": "old", "violation": True},
            {"ts": "2026-10-08T00:00:00+00:00", "invocation": "b", "scenario": "s", "slug": "x", "rules_sha256": "new", "violation": False}]
    body = replay.render_report(rows, "b")
    assert "old" in body and "new" in body and "100%" in body and "0%" in body
    assert replay.latest_rates(rows)["x"] == "0%"
    effect = tmp_path / "effect.md"
    effect.write_text("| Rule | Verdict |\n|---|---|\n| x | helping |\n")
    replay.update_effect(effect, {"x": "0%"})
    replay.update_effect(effect, {"x": "50%"})
    assert effect.read_text().count("Replay") == 1
    assert "| x | helping | 50% |" in effect.read_text()


def test_mixed_state_skips_prefix_and_incomplete_rows(tmp_path):
    rows = [
        {"kind": "prefix", "case": "case-1", "slug": "x", "arm": "without",
         "ts": "2026-10-09T00:00:00+00:00", "violation": True},
        {},
        {"scenario": "incomplete", "slug": "x"},
        {"ts": "2026-10-08T00:00:00+00:00", "invocation": "a", "scenario": "s",
         "slug": "x", "rules_sha256": "sha", "violation": False},
    ]
    replay.STATE.write_text("".join(json.dumps(row) + "\n" for row in rows))
    history = replay.read_rows()
    body = replay.render_report(history, "a")
    assert "| s | sha | latest | 0 / 1 | 0% |" in body
    assert "case-1" not in body and "incomplete" not in body
    assert replay.latest_rates(history) == {"x": "0%"}
    assert not replay.replay_due(history, "sha", "2026-10-08T00:00:00+00:00")


def test_weekly_due(tmp_path):
    rows = [{"ts": "2026-10-01T00:00:00+00:00", "rules_sha256": "same"}]
    assert not replay.replay_due(rows, "same", "2026-10-08T00:00:00+00:00")
    assert replay.replay_due(rows, "changed", "2026-10-08T00:00:00+00:00")
    assert replay.replay_due(rows, "same", "2026-10-29T00:00:00+00:00")


def test_weekly_chain_skips_replay(tmp_path):
    calls = tmp_path / "calls"
    def stub(name, body):
        path = tmp_path / name
        path.write_text("#!/bin/sh\necho " + name + " >> '" + str(calls) + "'\n" + body + "\n")
        path.chmod(0o755)
        return str(path)
    analytics = stub("analytics", "exit 0")
    triage = stub("triage", "exit 0")
    effect = stub("effect", "exit 0")
    replay_cli = stub("replay", "if [ \"$2\" = '--due-check' ]; then echo 'replay: skipped (rules unchanged)'; exit 1; fi; exit 99")
    chain = Path(__file__).resolve().parents[2] / "bin/trace-weekly"
    env = {**os.environ, "TRACE_WEEKLY_ANALYTICS": analytics, "TRACE_WEEKLY_TRIAGE": triage,
           "TRACE_WEEKLY_EFFECT": effect, "TRACE_WEEKLY_REPLAY": replay_cli,
           "TRACE_WEEKLY_WIKI": str(tmp_path / "wiki")}
    result = subprocess.run([str(chain)], env=env, capture_output=True, text=True)
    assert result.returncode == 0 and "replay: skipped (rules unchanged)" in result.stdout
    assert calls.read_text().splitlines() == ["analytics", "triage", "effect", "replay"]
