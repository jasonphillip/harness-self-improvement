"""Offline replay contract; the fake runner never starts Claude."""
import json
import os
import subprocess
from pathlib import Path

import pytest

from lib.trace_analytics import replay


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
           "TRACE_WEEKLY_EFFECT": effect, "TRACE_WEEKLY_REPLAY": replay_cli}
    result = subprocess.run([str(chain)], env=env, capture_output=True, text=True)
    assert result.returncode == 0 and "replay: skipped (rules unchanged)" in result.stdout
    assert calls.read_text().splitlines() == ["analytics", "triage", "effect", "replay"]
