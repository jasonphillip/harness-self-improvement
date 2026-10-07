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
    ("fix-precondition-once-2026-08-22", [("Edit", {"file_path": f"/tmp/{i}"}, "File has not been read: /tmp/item") for i in range(2)],
     [("Edit", {"file_path": "/tmp/one"}, "File has not been read: /tmp/item")]),
    ("stage-complex-remote-payloads", [("Bash", {"command": "ssh host 'python3 - <<EOF\n" + "x=1\n" * 11 + "EOF'"}, None)],
     [("Bash", {"command": "ssh host uptime"}, None)]),
])
def test_signature_positive_negative(tmp_path, slug, positive, negative):
    assert detectors.DETECTORS[slug].kind == "signature"
    assert detectors.DETECTORS[slug].fn(trace(tmp_path, positive))
    assert not detectors.DETECTORS[slug].fn(trace(tmp_path, negative))


def test_long_job_is_judged(tmp_path):
    detector = detectors.DETECTORS["long-running-jobs-survive-disconnect"]
    assert detector.kind == "judged"
    assert not detector.fn(trace(tmp_path, [("Bash", {"command": "python3 job.py", "timeout": 300000}, "killed")]))


def test_detector_version_migration_clears_changed_measurements():
    ledger = {"reuse-learned-tool-contracts": {"detector_version": 1, "precision": .75, "effect": {"verdict": "helping"}},
              "report-outcomes-before-machinery": {"detector_version": 1, "precision": .9, "effect": {"verdict": "helping"}}}
    changed = detectors.migrate_ledger(ledger)
    assert changed == {"reuse-learned-tool-contracts"}
    assert ledger["reuse-learned-tool-contracts"]["detector_version"] == 2
    assert ledger["reuse-learned-tool-contracts"]["precision"] is None
    assert ledger["reuse-learned-tool-contracts"]["effect"] is None
    assert ledger["report-outcomes-before-machinery"]["precision"] == .9
    assert not detectors.migrate_ledger(ledger)


def test_detector_migrate_command(tmp_path):
    ledger_path = tmp_path / "ledger.json"
    ledger_path.write_text(json.dumps({"reuse-learned-tool-contracts": {"precision": .75,
        "effect": {"verdict": "helping"}}}))
    cli = Path(__file__).resolve().parents[2] / "bin/trace-triage"
    result = subprocess.run([str(cli), "detector-migrate", "--rules-dir", str(tmp_path)],
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "detector-migrate: 1 changed"
    row = json.loads(ledger_path.read_text())["reuse-learned-tool-contracts"]
    assert (row["detector_version"], row["precision"], row["effect"]) == (2, None, None)


@pytest.mark.parametrize("errors", [
    ["AssertionError: expected 1", "AssertionError: expected 2"],
    ["grep exited with code 1", "grep exited with code 1"],
    ["test exited with code 1", "test exited with code 1"],
    ["diff exited with code 1", "diff exited with code 1"],
])
def test_reuse_ignores_generic_errors(tmp_path, errors):
    assert not detectors.reuse_contracts(trace(tmp_path, [("Bash", {"command": "grep x file"}, e) for e in errors]))


def test_reuse_same_contract_class_across_paths(tmp_path):
    assert detectors.reuse_contracts(trace(tmp_path, [("Edit", {}, "File has not been read: /tmp/a"),
        ("Edit", {}, "File has not been read: /tmp/b")]))


@pytest.mark.parametrize("cmd", [
    "pgrep -f '[w]orker'; echo worker",
    "pgrep -f '^worker$'; echo worker",
    "cat > /tmp/script.sh <<'EOF'\npgrep -f worker; echo worker\nEOF",
    "printf 'pgrep -f worker; echo worker' > /tmp/script.sh",
])
def test_pgrep_ignores_safe_or_written_text(tmp_path, cmd):
    assert not detectors.pgrep_self_match(trace(tmp_path, [("Bash", {"command": cmd}, None)]))


def test_pgrep_requires_same_command_line(tmp_path):
    assert not detectors.pgrep_self_match(trace(tmp_path, [("Bash", {"command": "pgrep -f worker\necho worker"}, None)]))


def test_precondition_requires_same_error_and_nearby_distinct_targets(tmp_path):
    calls = [("Edit", {"file_path": "/tmp/a"}, "File has not been read: /tmp/a"),
             ("Edit", {"file_path": "/tmp/b"}, "Version token mismatch: expected 3")]
    assert not detectors.fix_precondition(trace(tmp_path, calls))
    assert not detectors.fix_precondition(trace(tmp_path, [("Edit", {"file_path": f"/tmp/{i}"}, "permission denied") for i in range(2)]))
    assert not detectors.fix_precondition(trace(tmp_path, [calls[0]] + [("Read", {}, None)] * 10 + [calls[0]]))


def test_batch_reads_follow_output_are_dependent(tmp_path):
    s = detectors.SessionTrace("synthetic", calls=[
        detectors.Call("Grep", {"pattern": "needle"}, 0, "m0", "", output="/tmp/a.py"),
        detectors.Call("Read", {"file_path": "/tmp/a.py"}, 0, "m1", "", output="unique_token"),
        detectors.Call("Grep", {"pattern": "unique_token"}, 0, "m2", "", output="/tmp/b.py"),
        detectors.Call("Read", {"file_path": "/tmp/b.py"}, 0, "m3", "")])
    assert not detectors.batch_reads(s)
    independent = detectors.SessionTrace("synthetic", calls=[
        detectors.Call("Read", {"file_path": f"/tmp/{i}.py"}, 0, f"m{i}", "", output=f"content_{i}")
        for i in range(4)])
    assert detectors.batch_reads(independent)


def test_monitor_ignores_script_and_one_tail(tmp_path):
    script = "cat > /tmp/poll.sh <<'EOF'\nwhile test -f /tmp/done; do tail /tmp/log; sleep 1; done\nEOF"
    assert not detectors.monitor_polling(trace(tmp_path, [("Bash", {"command": script}, None)]))
    assert not detectors.monitor_polling(trace(tmp_path, [("Bash", {"command": "tail /tmp/log"}, None)]))
    assert detectors.monitor_polling(trace(tmp_path, [("Bash", {"command": "until test -f /tmp/done; do sleep 1; done"}, None)]))


def test_monitor_poll_window(tmp_path):
    calls = [detectors.Call("Bash", {"command": "tail /tmp/log"}, 0, f"m{i}", ts)
             for i, ts in enumerate(("2026-10-07T00:00:00Z", "2026-10-07T00:01:00Z", "2026-10-07T00:11:01Z"))]
    assert not detectors.monitor_polling(detectors.SessionTrace("synthetic", calls=calls))
    calls[-1].ts = "2026-10-07T00:09:00Z"
    assert detectors.monitor_polling(detectors.SessionTrace("synthetic", calls=calls))


def test_remote_payload_needs_remote_first_token_and_long_body(tmp_path):
    body = "echo ssh host\n" * 11
    assert not detectors.remote_payload(trace(tmp_path, [("Bash", {"command": "cat > /tmp/script <<'EOF'\n" + body + "EOF"}, None)]))
    assert detectors.remote_payload(trace(tmp_path, [("Bash", {"command": "timeout 30 ssh host '" + body + "'"}, None)]))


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
