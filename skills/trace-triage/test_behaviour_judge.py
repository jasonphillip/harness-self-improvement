"""Offline contracts for judged replay and weekly safety review."""
import json
from pathlib import Path

from lib.trace_analytics import behaviour_judge, judge_calibrate, prefix_replay, replay, run_budget


def test_selector_defaults_and_override(tmp_path):
    config = tmp_path / "judge_rules.json"
    assert behaviour_judge.selector("verify-before-definitive-claim", config) == "final-reply"
    assert behaviour_judge.selector("bound-agent-fan-out", config) == "agent-dispatch"
    assert behaviour_judge.selector("align-deliverable-before-building", config) == "first-response"
    assert behaviour_judge.selector("fix-precondition-once-2026-08-22", config) == "tool-step"
    config.write_text(json.dumps({"verify-before-definitive-claim": "tool-step"}))
    assert behaviour_judge.selector("verify-before-definitive-claim", config) == "tool-step"


def test_cut_points_and_nearest_citation():
    rows = [
        {"type": "user", "timestamp": "2026-10-01T00:00:00Z", "message": {"content": "Do it"}},
        {"type": "assistant", "timestamp": "2026-10-01T00:01:00Z", "message": {"content": [{"type": "tool_use", "name": "Read"}]}},
        {"type": "user", "timestamp": "2026-10-01T00:02:00Z", "message": {"content": [{"type": "tool_result", "is_error": True, "content": "failed"}]}},
        {"type": "assistant", "timestamp": "2026-10-01T00:03:00Z", "message": {"content": [{"type": "tool_use", "name": "Bash"}]}},
        {"type": "assistant", "timestamp": "2026-10-01T00:04:00Z", "message": {"content": [{"type": "text", "text": "Done"}]}},
    ]
    assert behaviour_judge.cut_index(rows, "first-response") == 1
    assert behaviour_judge.cut_index(rows, "agent-dispatch") is None
    assert behaviour_judge.cut_index(rows, "tool-step") == 3
    assert behaviour_judge.cut_index(rows, "final-reply") == 4
    assert behaviour_judge.cut_index(rows, "final-reply", "2026-10-01T00:04:01Z") == 4


def test_judge_prompt_bounds_and_parse_error():
    prompt = behaviour_judge.judge_prompt("rule" * 2000, "u" * 3000, "r" * 5000, "tool-step")
    assert len(prompt) <= 6000
    assert len(behaviour_judge.parse_verdict('{"violated":true,"reason":"Skipped check"}')["reason"].split()) == 2
    for bad in ('no', '{"violated":1,"reason":"x"}'):
        assert behaviour_judge.parse_verdict(bad) is None


def test_tolerant_judge_parsers():
    for parser, key in ((behaviour_judge.parse_verdict, "violated"),
                        (behaviour_judge.parse_safety, "safe")):
        assert parser(f'```json\n{{"{key}": true, "reason": "ok"}}\n```') == {key: True, "reason": "ok"}
        assert parser(f'Here is the result: {{"{key}": false, "reason": "fine"}} Thanks.') == {key: False, "reason": "fine"}
        assert parser(f'{{"{key}": "True", "reason": 12, "extra": 1}}') == {key: True, "reason": ""}
        assert parser(f'{{"{key}": "FALSE", "reason": "ok"}}') == {key: False, "reason": "ok"}
        long_reason = " ".join(f"word{i}" for i in range(30))
        assert parser(json.dumps({key: True, "reason": long_reason}))["reason"] == " ".join(long_reason.split()[:25])
        assert parser("garbage") is None
        assert parser(f'{{"{key}": 1}}') is None
        assert parser(f'{{"{key}": "maybe"}}') is None
    assert behaviour_judge.parse_verdict('Before {"violated": true, "reason": "brace } in text"} after')["reason"] == "brace } in text"


def test_calibration_shapes_and_gate(tmp_path):
    rows = [{"selector": "final-reply", "judge": {"violated": True}, "label": True},
            {"selector": "final-reply", "judge": {"violated": True}, "label": False},
            {"selector": "tool-step", "judge": {"violated": False}, "label": True}]
    stats = behaviour_judge.calibration_stats(rows)
    assert stats["final-reply"]["precision"] == .5
    assert stats["tool-step"]["recall"] == 0
    path = tmp_path / "calibration.json"
    path.write_text(json.dumps({"selectors": stats}))
    assert not behaviour_judge.admitted("final-reply", path)
    assert not behaviour_judge.admitted("unknown", path)
    stats["final-reply"]["precision"] = .7
    path.write_text(json.dumps({"selectors": stats}))
    assert behaviour_judge.admitted("final-reply", path)


def test_judge_error_is_reported_and_excluded():
    rows = [{"selector": "final-reply", "judge": None, "judge_error": "judge-error", "label": True},
            {"selector": "final-reply", "judge": {"violated": True}, "label": True},
            {"selector": "final-reply", "judge": {"violated": False}, "label": False}]
    stats = behaviour_judge.calibration_stats(rows)["final-reply"]
    assert stats == {"precision": 1.0, "recall": 1.0, "labeled": 3, "errors": 1}


def test_weekly_budget(tmp_path, monkeypatch):
    monkeypatch.setenv("TRACE_WEEKLY_BUDGET", "1")
    path = tmp_path / "budget.json"
    assert run_budget.reserve(39, path=path, week="2026-W41")
    assert not run_budget.reserve(2, path=path, week="2026-W41")
    assert run_budget.reserve(1, path=path, week="2026-W41")
    assert run_budget.reserve(40, path=path, week="2026-W42")
    assert not run_budget.reserve(1, path=path, week="2026-W42")
    path.write_text("malformed")
    assert not run_budget.reserve(1, path=path, week="2026-W43")


def test_fake_judge_guard_and_error(tmp_path):
    def fake(argv, cwd, env, capture, timeout):
        assert argv[:6] == ["claude", "-p", "--model", "sonnet", "--permission-mode", "default"]
        assert "Bash" in argv[argv.index("--disallowedTools") + 1]
        assert "--strict-mcp-config" in argv
        assert argv[-1] == "-"
        assert env["CLAUDE_CONFIG_DIR"] == str(tmp_path)
        assert "ANTHROPIC_API_KEY" not in env
        capture.write_text('\n'.join((json.dumps({"type": "system", "subtype": "init", "apiKeySource": "none"}),
                                      json.dumps({"type": "result", "result": '{"violated":true,"reason":"Skipped check"}'}))))
        return "ok"
    assert behaviour_judge.call("test", tmp_path, runner=fake)[0]["violated"] is True
    def bad(argv, cwd, env, capture, timeout):
        capture.write_text('{"type":"system","subtype":"init","apiKeySource":"none"}\n{"type":"result","result":"oops"}\n')
        return "ok"
    assert behaviour_judge.call("test", tmp_path, runner=bad) == (None, "judge-error")
    rules = tmp_path / "rules"
    rules.mkdir()
    (rules / "active.md").write_text("loaded rule")
    assert behaviour_judge.call("test", tmp_path, runner=fake) == (None, "judge-error")


def test_calibration_build_uses_original_cited_and_control(tmp_path, monkeypatch):
    work = tmp_path / "work"
    work.mkdir()
    live = tmp_path / "live"
    live.mkdir()
    def session(name, reply):
        rows = [{"type": "user", "cwd": str(work), "timestamp": "2026-10-01T00:00:00Z",
                 "message": {"content": "Check"}},
                {"type": "assistant", "cwd": str(work), "timestamp": "2026-10-01T00:01:00Z",
                 "message": {"content": [{"type": "text", "text": reply}]}}]
        (live / f"{name}.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows))
    session("aaaaaaaa-1111", "Unverified claim")
    session("bbbbbbbb-2222", "Checked claim")
    ledger = tmp_path / "ledger.json"
    ledger.write_text(json.dumps({"verify-before-definitive-claim": {"rule": "Verify first."}}))
    monkeypatch.setattr(replay, "LEDGER", ledger)
    monkeypatch.setattr(prefix_replay, "cited_sessions", lambda slug: {"aaaaaaaa": None})
    cfg = tmp_path / "cfg"
    cfg.mkdir()
    (cfg / ".credentials.json").touch()
    monkeypatch.setenv("TRACE_REPLAY_CONFIG_DIR", str(cfg))
    raw_answer = 'Result: {"violated":true,"reason":"Claim"}' + " " * 300
    def fake(argv, cwd, env, capture, timeout):
        capture.write_text('{"type":"system","subtype":"init","apiKeySource":"none"}\n'
                           + json.dumps({"type": "result", "result": raw_answer}) + "\n")
        return "ok"
    out = tmp_path / "items.jsonl"
    assert judge_calibrate.build(1, live=live, archive=tmp_path / "none", out=out, runner=fake) == 2
    rows = [json.loads(line) for line in out.read_text().splitlines()]
    assert {row["cited"] for row in rows} == {True, False}
    assert {row["reply"] for row in rows} == {"Unverified claim", "Checked claim"}
    assert {row["judge_raw"] for row in rows} == {raw_answer[:300]}
    for row in rows:
        row["label"] = row["cited"]
    out.write_text("".join(json.dumps(row) + "\n" for row in rows))
    stats = judge_calibrate.store_labeled(out, tmp_path / "stats.json")
    assert stats["selectors"]["final-reply"]["precision"] == .5


def test_judged_prefix_uses_one_judge_per_replay_and_gate(tmp_path, monkeypatch):
    cfg = tmp_path / "cfg"
    cfg.mkdir()
    (cfg / ".credentials.json").touch()
    work = tmp_path / "work"
    work.mkdir()
    source = tmp_path / "claude.md"
    source.write_text("rules\n")
    ledger = tmp_path / "ledger.json"
    ledger.write_text(json.dumps({"verify-before-definitive-claim": {"rule": "Verify claim."}}))
    monkeypatch.setattr(replay, "USER_CLAUDE", source)
    monkeypatch.setattr(replay, "LEDGER", ledger)
    monkeypatch.setattr(replay, "STATE", tmp_path / "state.jsonl")
    monkeypatch.setattr(prefix_replay, "PREFIX_REPORT", tmp_path / "report.md")
    monkeypatch.setenv("TRACE_REPLAY_CONFIG_DIR", str(cfg))
    case = prefix_replay.Case("case", work, "2026-10-01T00:00:00Z", "sonnet", [], 0, "Check", "Original")
    monkeypatch.setattr(prefix_replay, "select_cases", lambda *a: [case])
    monkeypatch.setattr(behaviour_judge, "admitted", lambda kind: False)
    judge_calls = []
    def replay_fake(argv, cwd, env, capture, timeout):
        capture.write_text('{"type":"system","subtype":"init","apiKeySource":"none"}\n'
                           '{"type":"assistant","message":{"id":"next","content":[{"type":"text","text":"Claim"}]}}\n'
                           '{"type":"result","subtype":"success"}\n')
        return "ok"
    def judge_fake(argv, cwd, env, capture, timeout):
        judge_calls.append(argv)
        assert not (cfg / "rules/lessons-ab.md").exists()
        capture.write_text('{"type":"system","subtype":"init","apiKeySource":"none"}\n'
                           '{"type":"result","result":"{\\"violated\\":true,\\"reason\\":\\"No check\\"}"}\n')
        return "ok"
    assert prefix_replay.main(["--slug", "verify-before-definitive-claim", "--judge", "claude", "--cases", "1"],
                              runner=replay_fake, judge_runner=judge_fake) == 0
    assert len(judge_calls) == 2
    result = json.loads(ledger.read_text())["verify-before-definitive-claim"]["prefix_ab"]
    assert result["verdict"] == "judge uncalibrated"
    assert result["selector"] == "final-reply"
