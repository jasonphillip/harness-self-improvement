"""Regression fixtures for the 2026-10-22 detector and health calibration."""
import importlib.util
import json
import sqlite3
from pathlib import Path

import zstandard

from lib.trace_analytics import core, reader_claude, reader_codex, trace_locate
from lib.trace_analytics.model import SessionRecord, ToolCall
from lib.trace_analytics.trace_sources import iter_codex_paths, open_jsonl


def _write(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))


def test_subagent_two_hundred_steps_has_no_long_turn(tmp_path):
    path = tmp_path / "session" / "subagents" / "agent-example.jsonl"
    rows = [{"type": "user", "sessionId": "parent", "isSidechain": True,
             "message": {"role": "user", "content": "work"}}]
    for i in range(100):
        rows.append({"type": "assistant", "sessionId": "parent", "message": {
            "id": f"m{i}", "role": "assistant", "content": [{"type": "tool_use", "id": f"t{i}",
            "name": "Read", "input": {"file_path": str(i)}}]}})
    _write(path, rows)
    rec = core.analyze_one(reader_claude.parse_file(path))
    assert rec.subagent and rec.steps == 200
    assert "LONG_TURN" not in rec.flags and "MANY_STEPS" in rec.flags


def test_population_error_thresholds_and_main_override():
    core.reload_thresholds({})
    try:
        calls = [ToolCall("Read", str(i), 1) for i in range(50)]
        main = SessionRecord("claude", "main", "p", tool_calls=calls, tool_errors=5,
                             max_input_tokens=550001, steps=501)
        sub = SessionRecord("claude", "sub", "p", tool_calls=calls, tool_errors=5,
                            max_input_tokens=260001, steps=121, subagent=True)
        core.analyze_one(main)
        core.analyze_one(sub)
        assert "ERROR_HEAVY" not in main.flags
        assert {"ERROR_HEAVY", "CONTEXT_HEAVY", "MANY_STEPS"}.issubset(sub.flags)
        core.reload_thresholds({"TA_CTX_TOKENS": "600000", "TA_MANY_STEPS": "600",
                                "TA_ERR_MIN": "5"})
        core.analyze_one(main)
        assert "ERROR_HEAVY" in main.flags
        assert "CONTEXT_HEAVY" not in main.flags and "MANY_STEPS" not in main.flags
    finally:
        core.reload_thresholds({})


def test_changing_poll_results_do_not_flag_loop(tmp_path):
    path = tmp_path / "session.jsonl"
    rows = [{"type": "user", "sessionId": "main", "message": {"role": "user", "content": "poll"}}]
    for i in range(4):
        rows += [{"type": "assistant", "sessionId": "main", "message": {
            "id": f"m{i}", "role": "assistant", "content": [{"type": "tool_use", "id": f"t{i}",
            "name": "Bash", "input": {"command": "status"}}]}},
            {"type": "user", "sessionId": "main", "message": {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": f"t{i}", "is_error": False,
                 "content": f"progress {i}"}]}}]
    _write(path, rows)
    rec = core.analyze_one(reader_claude.parse_file(path))
    assert rec.repeated_identical == 4 and "LOOP" not in rec.flags


def test_immediate_same_shape_retry_after_error_flags_loop():
    calls = [ToolCall("Bash", "same", 1, ok=False, result_sig="bad"),
             ToolCall("Bash", "same", 1, ok=True, result_sig="good")]
    rec = core.analyze_one(SessionRecord("claude", "retry", "p", tool_calls=calls))
    assert "LOOP" in rec.flags


def test_nonzero_bash_without_error_token_is_not_error(tmp_path):
    path = tmp_path / "session.jsonl"
    _write(path, [{"type": "user", "message": {"role": "user", "content": "check"}},
                  {"type": "assistant", "message": {"id": "m", "content": [
                      {"type": "tool_use", "id": "t", "name": "Bash", "input": {"command": "rg x"}}]}},
                  {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t",
                      "is_error": True, "content": "Exit code 1\nOutput:\nno matches"}]}}])
    assert reader_claude.parse_file(path).tool_errors == 0
    retry = core.analyze_one(SessionRecord("claude", "retry", "p", tool_calls=[
        ToolCall("Bash", "same", 1, ok=True, is_error_result=True),
        ToolCall("Bash", "same", 1, ok=True)]))
    assert "LOOP" in retry.flags


def test_zst_failed_command_execution_counts_error(tmp_path):
    path = tmp_path / "rollout-test.jsonl.zst"
    rows = [
        {"type": "session_meta", "payload": {"id": "sid", "cwd": "/tmp"}},
        {"type": "response_item", "payload": {"type": "function_call", "name": "exec_command",
            "call_id": "c1", "arguments": json.dumps({"cmd": "false"})}},
        {"type": "event_msg", "payload": {"type": "item_completed", "item": {
            "id": "exec-1", "type": "CommandExecution", "status": "failed", "exit_code": 1}}},
        {"type": "response_item", "payload": {"type": "function_call_output", "call_id": "c1",
            "output": "Script completed\nOutput:\n"}},
    ]
    path.write_bytes(zstandard.ZstdCompressor().compress("".join(json.dumps(x) + "\n" for x in rows).encode()))
    assert list(iter_codex_paths([tmp_path])) == [path]
    with open_jsonl(path) as stream:
        assert sum(1 for _ in stream) == 4
    rec = core.analyze_one(reader_codex.parse_file(path))
    assert rec.tool_errors == 1 and rec.tool_calls[0].ok is False
    with open_jsonl(path) as stream:
        mapped = trace_locate._codex_judge_rows(json.loads(line) for line in stream)
    assert [row["type"] for row in mapped] == ["assistant", "user"]


def test_failed_file_change_counts_once(tmp_path):
    path = tmp_path / "rollout-patch.jsonl"
    _write(path, [{"type": "event_msg", "payload": {"type": "item_completed", "item": {
        "id": "patch-1", "type": "FileChange", "status": "failed"}}},
        {"type": "event_msg", "payload": {"type": "item_completed", "item": {
        "id": "patch-1", "type": "FileChange", "status": "failed"}}}])
    assert reader_codex.parse_file(path).tool_errors == 1


def test_locked_fts_check_warns(monkeypatch, tmp_path):
    script = Path(__file__).resolve().parents[1] / "skills/corpus-health/scripts/corpus_health.py"
    spec = importlib.util.spec_from_file_location("corpus_health_task_b", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    class Locked:
        attempts = 0
        def execute(self, sql):
            if sql.startswith("INSERT"):
                self.attempts += 1
                raise sqlite3.OperationalError("database is locked")
            return self
        def fetchall(self):
            return []
        def close(self):
            pass

    conn = Locked()
    monkeypatch.setattr(module, "rw_connect_for_fts_check", lambda path: conn)
    status, detail = module.fts5_integrity_and_clean(tmp_path / "chunks.db")
    assert conn.attempts == 2 and (status, detail) == ("skipped", "database locked (another writer)")
    flags = module.collect_flags({"corpus": "example", "status": "ok", "journal_mode": "wal",
                                  "fts5_integrity": f"skipped ({detail})"})
    assert any(f["severity"] == "WARN" and f["summary"] == "FTS5 check skipped: database locked (another writer)" for f in flags)
