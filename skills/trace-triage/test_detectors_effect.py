"""Synthetic traces only: no network or real transcript content."""
import json
import importlib.util
import os
import subprocess
from pathlib import Path
from datetime import date

import pytest

from lib.trace_analytics import detectors, rule_effect


def trace(tmp_path, calls, *, prompts=("task",), model="claude-sonnet-4-5"):
    rows = []
    for prompt in prompts:
        rows.append({"type": "user", "timestamp": "2026-09-30T00:00:00Z", "message": {"content": prompt}})
    for i, (name, args, error) in enumerate(calls):
        rows.append({"type": "assistant", "timestamp": "2026-09-30T00:01:00Z", "version": "2.0.0",
                     "message": {"id": f"m{i}", "model": model, "content": [{"type": "tool_use", "id": f"t{i}",
                     "name": name, "input": args}]}})
        rows.append({"type": "user", "timestamp": "2026-09-30T00:01:01Z", "message": {"content": [
            {"type": "tool_result", "tool_use_id": f"t{i}", "is_error": bool(error),
             "content": error or "ok"}]}})
    path = tmp_path / "session.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    return detectors.parse_trace(path)


@pytest.mark.parametrize("slug,positive,negative", [
    ("reuse-learned-tool-contracts", [("Edit", {}, "must Read first"), ("Edit", {}, "must Read first")],
     [("Edit", {}, "must Read first")]),
    ("pgrep-wait-loop-self-match", [("Bash", {"command": "pgrep -f worker; echo worker"}, None)],
     [("Bash", {"command": "pgrep -f worker"}, None)]),
    ("monitor-tool-for-background-polling", [("Bash", {"command": "tail /tmp/log"}, None)] * 3,
     [("Bash", {"command": "tail /tmp/log"}, None)] * 2),
    ("batch-related-work-first", [("Read", {"file_path": f"/tmp/{i}"}, None) for i in range(4)],
     [("Read", {}, None)] * 3),
    ("fix-precondition-once-2026-08-22", [("Edit", {"file_path": f"/tmp/{i}"}, "permission denied") for i in range(2)],
     [("Edit", {"file_path": "/tmp/one"}, "permission denied")]),
    ("stage-complex-remote-payloads", [("Bash", {"command": "ssh host 'python3 - <<EOF\n" + "x=1\n" * 11 + "EOF'"}, None)],
     [("Bash", {"command": "ssh host uptime"}, None)]),
    ("long-running-jobs-survive-disconnect", [("Bash", {"command": "python3 job.py", "timeout": 300000}, "killed")],
     [("Bash", {"command": "python3 job.py --cursor /tmp/state", "timeout": 300000}, "killed")]),
])
def test_signature_positive_negative(tmp_path, slug, positive, negative):
    assert detectors.DETECTORS[slug].kind == "signature"
    assert detectors.DETECTORS[slug].fn(trace(tmp_path, positive))
    assert not detectors.DETECTORS[slug].fn(trace(tmp_path, negative))


def test_hit_metadata_and_local_evidence(tmp_path):
    hit = detectors.DETECTORS["reuse-learned-tool-contracts"].fn(trace(tmp_path, [
        ("Edit", {}, "must Read first"), ("Edit", {}, "must Read first")]))[0]
    assert hit.model == "claude-sonnet-4-5" and hit.version == "2.0.0"
    assert len(hit.evidence) <= 120 and hit.session_id == "session"


def test_remote_payload_counts_one_multiline_ssh_call(tmp_path):
    cmd = "ssh winhost 'bash -s' <<'EOF'\n" + "echo work\n" * 11 + "EOF"
    session = trace(tmp_path, [("Bash", {"command": cmd}, None)])
    assert len(detectors.remote_payload(session)) == 1
    assert detectors.remote_payload(trace(tmp_path, [("Bash", {"command": "ssh winhost <<EOF\necho tiny\nEOF"}, None)])) == []


@pytest.mark.parametrize("before,after,expected", [(0, 0, "no signal"), (4, 5, "insufficient data"),
    (5, 2, "helping"), (5, 5, "not helping"), (10, 7, "unclear")])
def test_verdict(before, after, expected):
    assert rule_effect.verdict(before, after, 100, 100) == expected


def test_advisory_never_evicts():
    assert not rule_effect.evictable_effect({"precision": None, "effect": {"verdict": "not helping", "before_hits": 8}})
    assert not rule_effect.evictable_effect({"precision": .69, "effect": {"verdict": "not helping", "before_hits": 8}})
    assert rule_effect.evictable_effect({"precision": .7, "effect": {"verdict": "not helping", "before_hits": 8}})


def test_summary_five_lines():
    rows = {f"rule-{i}": {"state": "promoted", "effect": {"verdict": "helping"}} for i in range(30)}
    rows["candidate"] = {"state": "candidate"}
    rows["pending"] = {"state": "pending"}
    rows["evicted"] = {"state": "evicted", "evicted": date.today().isoformat()}
    text = rule_effect.summary(rows, date.today())
    assert len(text.splitlines()) <= 5 and "pending: 1" in text


def test_weekly_chain_stops_on_first_failure(tmp_path):
    calls = tmp_path / "calls"
    scripts = []
    for name, code in (("analytics", 0), ("triage", 7), ("effect", 0)):
        path = tmp_path / name
        path.write_text(f"#!/bin/sh\necho {name} >> '{calls}'\nexit {code}\n")
        path.chmod(0o755)
        scripts.append(path)
    chain = Path(__file__).resolve().parents[2] / "bin/trace-weekly"
    env = {**os.environ, "TRACE_WEEKLY_ANALYTICS": str(scripts[0]),
           "TRACE_WEEKLY_TRIAGE": str(scripts[1]), "TRACE_WEEKLY_EFFECT": str(scripts[2])}
    result = subprocess.run([str(chain)], env=env, capture_output=True, text=True)
    assert result.returncode == 7 and calls.read_text().splitlines() == ["analytics", "triage"]


def test_effect_cli_no_judge_and_precision(tmp_path):
    root = tmp_path / "traces"
    root.mkdir()
    session = trace(root, [("Edit", {}, "must Read first"), ("Edit", {}, "must Read first")])
    rules = tmp_path / "rules"
    rules.mkdir()
    ledger = {"reuse-learned-tool-contracts": {"rule": "Reuse constraints.", "state": "promoted",
        "promoted_date": "2026-10-01", "precision": None},
        "report-outcomes-before-machinery": {"rule": "Report outcomes.", "state": "promoted",
        "promoted_date": "2026-10-01", "precision": None},
        "candidate": {"state": "candidate"}}
    (rules / "ledger.json").write_text(json.dumps(ledger))
    cli = Path(__file__).resolve().parents[2] / "bin/trace-triage"
    cmd = [str(cli)]
    result = subprocess.run([*cmd, "effect", "--no-judge", "--root", str(root),
                             "--rules-dir", str(rules)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    report = (rules / "effect.md").read_text()
    assert "must Read first" not in report and "unmeasured" in report
    assert len((rules / "effect-summary.md").read_text().splitlines()) == 5
    sample = tmp_path / "sample.jsonl"
    result = subprocess.run([*cmd, "detector-sample", "reuse-learned-tool-contracts", "--n", "20",
                             "--out", str(sample), "--root", str(root), "--rules-dir", str(rules)],
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    rows = [json.loads(line) for line in sample.read_text().splitlines()]
    assert len(rows) == 1 and rows[0]["label"] is None
    rows[0]["label"] = True
    sample.write_text(json.dumps(rows[0]) + "\n")
    result = subprocess.run([*cmd, "detector-precision", "reuse-learned-tool-contracts", "--labeled",
                             str(sample), "--rules-dir", str(rules)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert json.loads((rules / "ledger.json").read_text())["reuse-learned-tool-contracts"]["precision"] == 1.0


def test_judged_batch_uses_one_bounded_digest_per_session(tmp_path):
    session = trace(tmp_path, [("Read", {"file_path": "/tmp/a"}, None)])
    path = Path(__file__).resolve().parent / "scripts/rule_effect_cli.py"
    spec = importlib.util.spec_from_file_location("rule_effect_cli", path)
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)
    calls = []

    class Guard:
        def check(self, cap):
            assert cap == 1.0
            return {"usd": 0}

        def usage_total(self):
            return {"usd": .01}

        def record(self, *args):
            calls.append("record")

    def fake_runner(argv, **_kw):
        inputs = Path(argv[argv.index("--in") + 1])
        items = [json.loads(line) for line in inputs.read_text().splitlines()]
        assert len(items) == 1 and len(items[0]["state"]) <= 400
        assert "--max-usd" in argv and argv[argv.index("--max-usd") + 1] == "1.0"
        questions = json.loads(Path(argv[argv.index("--questions") + 1]).read_text())
        assert set(questions) == {"freeze-requested-delta", "report-outcomes-before-machinery"}
        out = Path(argv[argv.index("--out") + 1])
        out.write_text(json.dumps({"id": session.session_id, "answers": {
            "freeze-requested-delta": {"type": "noul", "noul": .9},
            "report-outcomes-before-machinery": {"type": "noul", "noul": .1}}}) + "\n")
        return subprocess.CompletedProcess(argv, 0, "", "")

    result = cli.judge_sessions([session], {"freeze-requested-delta": "Freeze.",
                                "report-outcomes-before-machinery": "Report."},
                                cap=1.0, runner=fake_runner, guard=Guard())
    assert len(result["freeze-requested-delta"]) == 1
    assert result["report-outcomes-before-machinery"] == [] and calls == ["record"]
