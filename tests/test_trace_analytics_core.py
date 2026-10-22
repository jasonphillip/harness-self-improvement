"""trace_analytics core/readers/report tests (2026-08-22). Run: python3 tests/test_trace_analytics_core.py  (or pytest)."""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from lib.trace_analytics import core, redact, report  # noqa: E402
from lib.trace_analytics.model import SessionRecord, ToolCall  # noqa: E402
from lib.trace_analytics import reader_claude, reader_codex  # noqa: E402


# ---------------------------------------------------------------- fixtures

def _claude_lines(session="abcdef12-0000-0000-0000-000000000000", cwd="/home/u/projects/demo"):
    """A tiny Claude Code session: 2 turns; turn 2 loops the same Bash call 3x and errors twice."""
    base = {"sessionId": session, "cwd": cwd, "isSidechain": False, "userType": "external"}
    L = []
    L.append({"type": "mode", "mode": "normal", "sessionId": session})
    L.append({**base, "type": "user", "isMeta": True, "timestamp": "2026-08-20T10:00:00.000Z",
              "message": {"role": "user", "content": "<local-command-caveat>Caveat: ..."}})
    L.append({**base, "type": "user", "timestamp": "2026-08-20T10:00:01.000Z",
              "message": {"role": "user", "content": "<command-name>/clear</command-name><command-message>clear</command-message><command-args></command-args>"}})
    L.append({**base, "type": "user", "timestamp": "2026-08-20T10:00:02.000Z",
              "message": {"role": "user", "content": [{"type": "text", "text": "<system-reminder>noise</system-reminder>"}]}})
    L.append({**base, "type": "user", "timestamp": "2026-08-20T10:00:03.000Z",
              "message": {"role": "user", "content": "fix the build; my key is sk-ant-api03-ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 ok"}})

    def asst(mid, blocks, inp=1000, cr=0, cc=0, out=10, ts="2026-08-20T10:00:04.000Z"):
        return {**base, "type": "assistant", "timestamp": ts,
                "message": {"id": mid, "role": "assistant", "content": blocks,
                            "usage": {"input_tokens": inp, "cache_read_input_tokens": cr,
                                      "cache_creation_input_tokens": cc, "output_tokens": out}}}

    def tres(tid, err=False, ts="2026-08-20T10:00:05.000Z"):
        return {**base, "type": "user", "timestamp": ts, "toolUseResult": "x",
                "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": tid,
                                                          "is_error": err, "content": "Error: TOOL OUTPUT MUST NOT LEAK"}]}}
    # turn 1: one assistant message split into thinking + text + tool_use (same message id)
    L.append(asst("m1", [{"type": "thinking", "thinking": "…"}]))
    L.append(asst("m1", [{"type": "text", "text": "on it"}]))
    L.append(asst("m1", [{"type": "tool_use", "id": "t1", "name": "Read", "input": {"file_path": "/a"}}]))
    L.append(tres("t1"))
    L.append(asst("m2", [{"type": "text", "text": "done"}], inp=2000, cr=600000, cc=1000, out=20))
    # turn 2
    L.append({**base, "type": "user", "timestamp": "2026-08-20T10:01:00.000Z",
              "message": {"role": "user", "content": [{"type": "text", "text": "now run tests"}]}})
    for i in range(3):
        L.append(asst(f"m3{i}", [{"type": "tool_use", "id": f"b{i}", "name": "Bash", "input": {"command": "pytest"}}],
                      ts=f"2026-08-20T10:01:0{i+1}.000Z"))
        L.append(tres(f"b{i}", err=(i < 2), ts=f"2026-08-20T10:01:0{i+1}.500Z"))
    L.append(asst("m4", [{"type": "text", "text": "tests pass"}], ts="2026-08-20T10:02:00.000Z"))
    return L


def _codex_lines(sid="01a0aaaa-0000-7000-8000-000000000000", cwd="/home/u/projects/cx"):
    L = []
    L.append({"timestamp": "2026-08-20T12:00:00.000Z", "type": "session_meta",
              "payload": {"id": sid, "cwd": cwd, "cli_version": "0.144.5", "originator": "codex_cli"}})
    L.append({"timestamp": "2026-08-20T12:00:01.000Z", "type": "response_item",
              "payload": {"type": "message", "role": "user", "content": [
                  {"type": "input_text", "text": "# AGENTS.md instructions for /x\nblah"},
                  {"type": "input_text", "text": "<environment_context>..</environment_context>"}]}})
    L.append({"timestamp": "2026-08-20T12:00:01.100Z", "type": "response_item",
              "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "list the repo"}]}})
    L.append({"timestamp": "2026-08-20T12:00:01.200Z", "type": "event_msg",
              "payload": {"type": "user_message", "message": "list the repo"}})
    L.append({"timestamp": "2026-08-20T12:00:02.000Z", "type": "response_item",
              "payload": {"type": "reasoning", "summary": []}})
    for i in range(5):
        L.append({"timestamp": f"2026-08-20T12:00:0{3+i}.000Z", "type": "response_item",
                  "payload": {"type": "function_call", "name": "exec_command", "call_id": f"c{i}",
                              "arguments": json.dumps({"cmd": "ls"})}})
        L.append({"timestamp": f"2026-08-20T12:00:0{3+i}.500Z", "type": "response_item",
                  "payload": {"type": "function_call_output", "call_id": f"c{i}",
                              "output": ("Process exited with code 1\nOutput:\nboom" if i == 0 else
                                         "Process exited with code 0\nOutput:\nfile")}})
    # JS `exec` wrapper (custom_tool_call): the real command hides inside the JS string
    L.append({"timestamp": "2026-08-20T12:00:08.100Z", "type": "response_item",
              "payload": {"type": "custom_tool_call", "name": "exec", "call_id": "j0",
                          "input": 'const r = await tools.exec_command({cmd:"git status --short"}); text(r);\n'}})
    L.append({"timestamp": "2026-08-20T12:00:08.200Z", "type": "response_item",
              "payload": {"type": "custom_tool_call_output", "call_id": "j0", "output": "Process exited with code 0\nOutput:\n M x"}})
    L.append({"timestamp": "2026-08-20T12:00:08.300Z", "type": "response_item",
              "payload": {"type": "custom_tool_call", "name": "exec", "call_id": "j1",
                          "input": 'const r = await tools.web__run({search_query:[{q:"x"}]}); text(r);\n'}})
    L.append({"timestamp": "2026-08-20T12:00:09.000Z", "type": "event_msg",
              "payload": {"type": "token_count", "info": {"last_token_usage": {"input_tokens": 12345},
                                                          "total_token_usage": {"output_tokens": 777}}}})
    L.append({"timestamp": "2026-08-20T12:00:10.000Z", "type": "response_item",
              "payload": {"type": "message", "role": "assistant",
                          "content": [{"type": "output_text", "text": "here you go"}]}})
    L.append({"timestamp": "2026-08-20T12:00:11.000Z", "type": "event_msg",
              "payload": {"type": "task_complete", "last_agent_message": "x"}})
    return L


def _write_jsonl(path: Path, lines):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w") as fh:
        for o in lines:
            fh.write(json.dumps(o) + "\n")


# ---------------------------------------------------------------- tests

def test_redact_basic():
    s = ("ANTHROPIC_API_KEY=sk-ant-api03-ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 and ghp_" + "a" * 36 +
         " and AKIAABCDEFGHIJKLMNOP and xoxb-123456789012-abcdefghij and Bearer abcdefghijklmnopqrstuvwxyz "
         "and MY_SERVICE_API_KEY=topsecretvalue and hf_" + "b" * 34 + " and eyJhbGciOi.eyJzdWIiOi.abcdefghijk")
    r = redact.redact(s)
    for bad in ("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789", "ghp_aaaa", "AKIAABCDEFGHIJKLMNOP", "xoxb-1234",
                "topsecretvalue", "hf_bbbb", "abcdefghijklmnopqrstuvwxyz", "eyJzdWIiOi"):
        assert bad not in r, (bad, r)
    assert "<REDACTED:" in r
    assert redact.redact_prompt("a" * 1000) .endswith("…") and len(redact.redact_prompt("a" * 1000)) <= 500
    assert redact.redact("plain text stays") == "plain text stays"
    assert "<REDACTED:email>" not in redact.redact("x@y.org") and "<REDACTED:email>" in redact.redact("x@y.org", emails=True)


def test_repeat_stats_and_flags(monkeypatch=None):
    calls = [ToolCall("Bash", "h1", 1), ToolCall("Bash", "h1", 1), ToolCall("Read", "h2", 1),
             ToolCall("Bash", "h1", 2, result_sig="stable"), ToolCall("Bash", "h1", 2, result_sig="stable"), ToolCall("Bash", "h1", 2, result_sig="stable")]
    assert core.repeat_stats(calls) == (5, 3)
    rec = SessionRecord(harness="claude", session_id="s", path="p", tool_calls=calls, assistant_msgs=2,
                        tool_errors=0, max_input_tokens=10)
    core.analyze_one(rec)
    assert rec.tool_calls_by_name == {"Bash": 5, "Read": 1}
    assert rec.repeated_identical == 5 and rec.extra["max_consecutive"] == 3
    assert rec.steps == 8
    assert "LOOP" in rec.flags and "LONG_TURN" not in rec.flags and "ERROR_HEAVY" not in rec.flags
    # error pct rule needs >= ERR_PCT_MIN_CALLS calls
    r2 = SessionRecord(harness="claude", session_id="s2", path="p", tool_calls=[ToolCall("Bash", "x", 1)], tool_errors=1)
    core.analyze_one(r2)
    assert "ERROR_HEAVY" not in r2.flags
    r3 = SessionRecord(harness="claude", session_id="s3", path="p",
                       tool_calls=[ToolCall("Bash", f"x{i}", 1) for i in range(4)], tool_errors=1)
    core.analyze_one(r3)
    assert "ERROR_HEAVY" not in r3.flags
    r4 = SessionRecord(harness="claude", session_id="s4", path="p", max_input_tokens=550001, steps=501)
    core.analyze_one(r4)
    assert r4.flags == ["CONTEXT_HEAVY", "MANY_STEPS"]


def test_threshold_env_override():
    core.reload_thresholds({"TA_LONG_TURN": "2", "TA_CTX_TOKENS": "bad"})
    assert core.THRESHOLDS["LONG_TURN"] == 2 and core.THRESHOLDS["CTX_TOKENS"] == 550000
    rec = SessionRecord(harness="claude", session_id="s", path="p",
                        tool_calls=[ToolCall("Read", "a", 1), ToolCall("Read", "b", 1), ToolCall("Read", "c", 1)])
    core.analyze_one(rec)
    assert "LONG_TURN" in rec.flags
    core.reload_thresholds({})
    assert core.THRESHOLDS["LONG_TURN"] == 120


def test_reasoning_heavy_flag_and_float_threshold():
    """REASONING_HEAVY reads extra.reasoning_ratio (a NUMBER — dsh/opencode readers write it, never text).
    Its threshold (TA_REASONING_RATIO, default 6.0) is a ratio, not a step/count, so an env override must
    keep its fraction rather than being floored to an int like the other TA_* thresholds."""
    core.reload_thresholds({})
    try:
        assert core.THRESHOLDS["REASONING_RATIO"] == 6.0
        rec = SessionRecord(harness="dsh", session_id="s", path="p", extra={"reasoning_ratio": 6.01})
        core.analyze_one(rec)
        assert "REASONING_HEAVY" in rec.flags
        rec2 = SessionRecord(harness="dsh", session_id="s2", path="p", extra={"reasoning_ratio": 6.0})
        core.analyze_one(rec2)
        assert "REASONING_HEAVY" not in rec2.flags               # threshold is strictly >, not >=
        rec3 = SessionRecord(harness="opencode", session_id="s3", path="p")   # no reasoning fields at all
        core.analyze_one(rec3)
        assert rec3.flags == []
        core.reload_thresholds({"TA_REASONING_RATIO": "2.5"})
        assert core.THRESHOLDS["REASONING_RATIO"] == 2.5          # kept as a float, not int(2.5) == 2
        rec4 = SessionRecord(harness="dsh", session_id="s4", path="p", extra={"reasoning_ratio": 3.0})
        core.analyze_one(rec4)
        assert "REASONING_HEAVY" in rec4.flags
    finally:
        core.reload_thresholds()


def test_reasoning_totals_rollup():
    """summarize()'s totals.reasoning_ratio is the correctly WEIGHTED cohort ratio (sum/sum), not an
    average of per-session ratios — recovering each session's output-char count from
    reasoning_chars_total / reasoning_ratio (exact by construction, see core._reasoning_totals)."""
    r1 = SessionRecord(harness="dsh", session_id="a", path="p", extra={
        "reasoning_msgs": 1, "reasoning_chars_total": 100, "reasoning_chars_max": 100, "reasoning_ratio": 2.0})
    r2 = SessionRecord(harness="dsh", session_id="b", path="p", extra={
        "reasoning_msgs": 2, "reasoning_chars_total": 50, "reasoning_chars_max": 40, "reasoning_ratio": 5.0})
    r3 = SessionRecord(harness="claude", session_id="c", path="p")   # no reasoning at all
    summ = core.summarize([r1, r2, r3], harness="mixed")
    tot = summ["totals"]
    assert tot["reasoning_msgs"] == 3
    assert tot["reasoning_chars_total"] == 150
    assert tot["reasoning_chars_max"] == 100
    # r1's implied output = 100/2.0 = 50; r2's implied output = 50/5.0 = 10 -> pooled output = 60
    assert tot["reasoning_ratio"] == round(150 / 60, 2) == 2.5


def test_longest_turn_uses_assistant_msgs_by_turn():
    rec = SessionRecord(harness="claude", session_id="s", path="p",
                        tool_calls=[ToolCall("Read", "a", 1), ToolCall("Read", "b", 2)],
                        extra={"assistant_msgs_by_turn": {"2": 4}})
    core.analyze_one(rec)
    assert rec.longest_turn_steps == 5


def test_reader_claude_end_to_end():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        main = root / "-home-u-projects-demo" / "abcdef12-0000-0000-0000-000000000000.jsonl"
        _write_jsonl(main, _claude_lines())
        sub = root / "-home-u-projects-demo" / "abcdef12-0000-0000-0000-000000000000" / "subagents" / "agent-a1b2c3.jsonl"
        sub_lines = [{"type": "user", "isSidechain": True, "agentId": "a1b2c3", "sessionId": "abcdef12-0000-0000-0000-000000000000",
                      "cwd": "/home/u/projects/demo", "timestamp": "2026-08-20T10:00:00.000Z",
                      "message": {"role": "user", "content": "subagent prompt"}}]
        _write_jsonl(sub, sub_lines)
        state: dict = {}
        recs = list(reader_claude.iter_sessions(str(root), since=None, state=state))
        assert len(recs) == 2
        m = next(r for r in recs if not r.subagent)
        s = next(r for r in recs if r.subagent)
        assert s.session_id == "a1b2c3" and s.turns == 1 and s.extra["parent_session"].startswith("abcdef12")
        assert m.session_id == "abcdef12-0000-0000-0000-000000000000"
        assert m.project == "/home/u/projects/demo"
        assert m.turns == 2, m.turns                      # caveat / /clear / system-reminder-only are not turns
        assert m.assistant_msgs == 6, m.assistant_msgs    # m1 (3 lines, one message), m2, m30..m32, m4
        assert len(m.tool_calls) == 4 and m.tool_errors == 2
        assert m.steps == 10
        assert m.max_input_tokens == 603000
        assert m.total_output_tokens == 10 + 20 + 3 * 10 + 10
        assert "sk-ant" not in m.first_prompt and "<REDACTED:anthropic_key>" in m.first_prompt
        assert m.first_prompt.startswith("fix the build")
        assert "TOOL OUTPUT MUST NOT LEAK" not in json.dumps(m.to_dict())
        core.analyze(recs)
        assert m.repeated_identical == 3 and m.extra["max_consecutive"] == 3
        assert "LOOP" in m.flags and "CONTEXT_HEAVY" in m.flags
        assert m.longest_turn_steps == 3 + 4   # turn 2: 3 tool calls + 4 assistant msgs
        assert m.tool_calls[0].ok is True and m.tool_calls[1].ok is False
        # state/cache round trip: second pass replays from cache without re-parsing
        for r in recs:
            state[r.path]["record"] = core.record_to_cache(r)
        recs2 = list(reader_claude.iter_sessions(str(root), since=None, state=state))
        m2 = next(r for r in recs2 if not r.subagent)
        assert m2.extra.get("cached") is True and m2.flags == m.flags and m2.steps == m.steps
        assert m2.tool_calls == [] and m2.extra["tool_calls_n"] == 4
        core.analyze(recs2)  # must be a no-op for cached records
        assert m2.flags == m.flags
        summ = core.summarize(recs2, harness="claude", root=str(root))
        assert summ["sessions"] == 2 and summ["sessions_cached"] == 2
        assert summ["totals"]["tool_calls"] == 4
        # mtime change invalidates the cache
        os.utime(main, (1, 1))
        recs3 = list(reader_claude.iter_sessions(str(root), since=None, state=state))
        m3 = next(r for r in recs3 if not r.subagent)
        assert not m3.extra.get("cached") and len(m3.tool_calls) == 4


def test_classify_user_text():
    c = reader_claude.classify_user_text
    assert c("<command-name>/clear</command-name>") is None
    assert c("<command-name>/search-corpus</command-name><command-args>foo bar</command-args>") == "/search-corpus foo bar"
    assert c("  <system-reminder>x</system-reminder>  ") is None
    assert c("<bash-input>ls</bash-input>") is None
    assert c("real question <system-reminder>x</system-reminder>") == "real question"


def test_reader_codex_end_to_end():
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "2026" / "08" / "20" / "rollout-2026-08-20T12-00-00-01a0aaaa-0000-7000-8000-000000000000.jsonl"
        _write_jsonl(p, _codex_lines())
        recs = list(reader_codex.iter_sessions(td, since=None, state={}))
        assert len(recs) == 1
        r = recs[0]
        assert r.session_id == "01a0aaaa-0000-7000-8000-000000000000"
        assert r.project == "/home/u/projects/cx"
        assert r.turns == 1, r.turns          # item + event = one turn; boilerplate item ignored
        assert r.assistant_msgs == 1 and len(r.tool_calls) == 7 and r.tool_errors == 1
        assert r.max_input_tokens == 12345 and r.total_output_tokens == 777
        assert r.first_prompt == "list the repo"
        assert r.tool_calls[0].ok is False and r.tool_calls[1].ok is True
        # shell-wrapper sub-names: exec_command{"cmd":"ls"} -> exec:ls; JS exec wrapper -> exec:git / exec:web__run
        assert [c.name for c in r.tool_calls] == ["exec:ls"] * 5 + ["exec:git", "exec:web__run"]
        assert r.extra["raw_tool_names"] == {"exec_command": 5, "exec": 2}
        core.analyze(recs)
        assert r.tool_calls_by_name == {"exec:ls": 5, "exec:git": 1, "exec:web__run": 1}
        assert r.repeated_identical == 5 and r.extra["max_consecutive"] == 5
        assert "LOOP" in r.flags
        assert "boom" not in json.dumps(r.to_dict())
        assert "git status" not in json.dumps(r.to_dict())   # arguments are hashed, never stored


def test_codex_tool_subname():
    f = reader_codex.tool_subname
    assert f("exec", 'const r = await tools.exec_command({cmd:"sed -n \'1,8p\' /x && wc -l /y"});') == "exec:sed"
    assert f("exec", 'const r = await tools.exec_command({\n  cmd: "FOO=1 /usr/bin/python3 - <<\'PY\'\\nprint(1)"') == "exec:python3"
    assert f("exec", 'const r = await tools.exec_command({ command: `rg -n foo .` });') == "exec:rg"
    assert f("exec", 'const r = await tools.exec_command({"cmd":"/usr/bin/sed -n \'1,2p\' x","workdir":"/w"});') == "exec:sed"
    assert f("exec", 'const r = await tools.web__run({search_query:[{q:"x"}]});') == "exec:web__run"
    assert f("exec", 'const patch = "*** Begin"; await tools.apply_patch({input: patch});') == "exec:apply_patch"
    assert f("exec", 'const ms = ALL_TOOLS.filter(x => /thread/.test(x.name)); text(ms);') == "exec:js"
    assert f("exec", "") == "exec:?" and f("exec", 'tools.exec_command({cmd:""})') == "exec:?"
    assert f("exec_command", {"cmd": "git status", "workdir": "/x"}) == "exec:git"
    assert f("exec_command", {"cmd": "bash -lc 'rg -n foo .'"}) == "exec:rg"
    assert f("local_shell", {"type": "exec", "command": ["/bin/ls", "-la"]}) == "exec:ls"
    assert f("shell", {"command": ["bash", "-lc", "cd /x && git log"]}) == "exec:cd"
    assert f("update_plan", {"plan": []}) == "update_plan"          # non-shell tools untouched
    assert f("apply_patch", "*** Begin Patch") == "apply_patch"


def test_cache_reflag_with_current_thresholds():
    """A record replayed from the state cache is re-flagged under the CURRENT TA_* thresholds (no re-parse)."""
    core.reload_thresholds({})
    try:
        rec = SessionRecord(harness="claude", session_id="cafe0000-1", path="/x/a.jsonl", turns=1, assistant_msgs=2)
        rec.tool_calls = [ToolCall(name="Bash", args_hash=f"h{i}", turn=1) for i in range(20)]
        core.analyze([rec])
        assert rec.longest_turn_steps == 20 and "LONG_TURN" not in rec.flags and "LOOP" not in rec.flags
        cached = core.record_to_cache(rec)
        assert cached["cache_version"] == core.CACHE_VERSION and core.cache_record_ok(cached)
        assert cached["extra"]["tool_calls_n"] == 20 and cached["extra"]["max_consecutive"] == 1
        core.reload_thresholds({"TA_LONG_TURN": "10"})
        r2 = core.record_from_dict(json.loads(json.dumps(cached)))
        r2.extra["cached"] = True
        core.analyze([r2])
        assert "LONG_TURN" in r2.flags and r2.tool_calls == []
        # raised threshold: replay drops the flag without re-parsing
        core.reload_thresholds({"TA_LONG_TURN": "999999"})
        r3 = core.record_from_dict(json.loads(json.dumps(cached)))
        r3.extra["cached"] = True
        core.analyze([r3])
        assert "LONG_TURN" not in r3.flags, r3.flags
        # Argument-only repetition cannot become a result-confirmed loop.
        core.reload_thresholds({"TA_LOOP_CONSEC": "1"})
        r4 = core.record_from_dict(json.loads(json.dumps(cached)))
        r4.extra["cached"] = True
        core.analyze([r4])
        assert "LOOP" not in r4.flags
        # stale cache entries (older cache_version / missing re-flag inputs) are NOT replayed
        stale = dict(cached); stale["cache_version"] = 1
        assert not core.cache_record_ok(stale)
        stale2 = json.loads(json.dumps(cached)); stale2["extra"].pop("loop_detected")
        assert not core.cache_record_ok(stale2)
        # end-to-end through the reader: a v1 entry in state is re-parsed, a v2 entry is replayed + re-flagged
        core.reload_thresholds({})
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            main = root / "-home-u-projects-demo" / "abcdef12-0000-0000-0000-000000000000.jsonl"
            _write_jsonl(main, _claude_lines())
            state: dict = {}
            recs = core.analyze(list(reader_claude.iter_sessions(str(root), since=None, state=state)))
            m = next(r for r in recs if not r.subagent)
            assert "CONTEXT_HEAVY" in m.flags
            state[m.path]["record"] = core.record_to_cache(m)
            state[m.path]["record"]["cache_version"] = 1            # simulate a pre-2 state file
            recs2 = list(reader_claude.iter_sessions(str(root), since=None, state=state))
            m2 = next(r for r in recs2 if not r.subagent)
            assert not m2.extra.get("cached") and len(m2.tool_calls) == 4   # stale -> re-parsed
            core.analyze(recs2)
            state[m2.path]["record"] = core.record_to_cache(m2)
            core.reload_thresholds({"TA_CTX_TOKENS": "999999999"})
            recs3 = core.analyze(list(reader_claude.iter_sessions(str(root), since=None, state=state)))
            m3 = next(r for r in recs3 if not r.subagent)
            assert m3.extra.get("cached") is True and "CONTEXT_HEAVY" not in m3.flags and "LOOP" in m3.flags
    finally:
        core.reload_thresholds()


def test_report_and_candidates():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td) / "store"
        _write_jsonl(root / "-p" / "abcdef12-0000-0000-0000-000000000000.jsonl", _claude_lines())
        recs = core.analyze(list(reader_claude.iter_sessions(str(root), state={})))
        summ = core.summarize(recs, harness="claude", root=str(root), since="7d", generated="2026-08-22T00:00:00+00:00")
        flagged = [r for r in recs if r.flags]
        written = report.write_candidates(Path(td) / "cand", flagged)
        assert len(written) == 1 and written[0].endswith("claude-abcdef12.md")
        cand = Path(written[0]).read_text()
        assert "TOOL OUTPUT MUST NOT LEAK" not in cand and "<REDACTED:anthropic_key>" in cand
        assert "flags: [LOOP" in cand and "## Why flagged" in cand and "## Suggested check" in cand
        md = report.render_markdown(summ, recs, candidates_written=written)
        assert md.startswith("---\ncreated: 2026-08-22")
        assert "Tool outputs never included" in md and "| `Bash` | 3 |" in md
        assert "TOOL OUTPUT MUST NOT LEAK" not in md
        jp = report.write_summary_json(Path(td) / "s.json", summ)
        assert json.loads(Path(jp).read_text())["sessions"] == 1
        assert report.render_table(summ).count("\n") >= 2


def test_cli_dry_run_and_missing_reader():
    import importlib.util
    spec = importlib.util.spec_from_file_location("ta_cli", REPO / "skills/trace-analytics/scripts/trace_analytics.py")
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)
    assert cli.parse_since("7d") is not None and cli.parse_since("all") is None
    assert cli.parse_since("2026-08-01").year == 2026
    with tempfile.TemporaryDirectory() as td:
        root = Path(td) / "store"
        _write_jsonl(root / "-p" / "abcdef12-0000-0000-0000-000000000000.jsonl", _claude_lines())
        st = Path(td) / "state.json"
        out = Path(td) / "out"
        rc = cli.main(["--format", "claude", "--root", str(root), "--since", "all", "--dry-run", "--state", str(st)])
        assert rc == 0 and st.exists()
        rc = cli.main(["--format", "claude", "--root", str(root), "--since", "all", "--out", str(out),
                       "--state", str(st), "--no-changelog"])
        assert rc == 0
        reps = list(out.glob("claude-*.md"))
        assert len(reps) == 1 and (out / "candidates" / "claude-abcdef12.md").exists()
        assert (out / "claude-summary.json").exists()
        js = json.loads((out / "claude-summary.json").read_text())
        assert js["sessions_cached"] == 1   # second run replayed from the dry-run's state
        # changelog insertion into an existing day-section, and section creation
        cl = Path(td) / "CHANGELOG.md"
        cl.write_text("# CHANGELOG\n\n---\n\n## 2026-08-21\n- 2026-08-21 10:00 | x | y | z\n")
        assert cli.changelog_insert("- 2026-08-22 09:00 | research | r | new", str(cl), day="2026-08-22")
        t = cl.read_text()
        assert t.index("## 2026-08-22") < t.index("## 2026-08-21") and "| research | r | new" in t
        assert cli.changelog_insert("- 2026-08-22 09:01 | research | r | second", str(cl), day="2026-08-22")
        t = cl.read_text().split("\n")
        i = t.index("## 2026-08-22")
        assert t[i + 1].endswith("second") and t[i + 2].endswith("new")
        # missing reader → None
        assert cli.load_reader("nonexistent_format_xyz") is None


if __name__ == "__main__":
    import traceback
    fails = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"ok   {name}")
            except Exception:
                fails += 1
                print(f"FAIL {name}")
                traceback.print_exc()
    print(f"{'ALL PASSED' if not fails else str(fails) + ' FAILED'}")
    sys.exit(1 if fails else 0)
