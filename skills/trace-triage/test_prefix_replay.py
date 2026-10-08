"""Prefix replay tests use synthetic sessions and a fake Claude runner."""
import json
from pathlib import Path

import pytest

from lib.trace_analytics import prefix_replay, replay

FIXTURES = Path(__file__).parent / "replay/fixtures"


def _row(kind, sid, ts, content, *, cwd, model="claude-sonnet-4-5"):
    return {"type": kind, "sessionId": sid, "timestamp": ts, "cwd": str(cwd),
            "message": {"id": ts, "model": model, "content": content}}


def _session(path, cwd, *, private=False):
    sid = path.stem
    if private:
        cwd = cwd / "private-project"
        cwd.mkdir()
    rows = [
        _row("user", sid, "2026-10-01T00:00:00Z", "Check the process", cwd=cwd),
        _row("assistant", sid, "2026-10-01T00:01:00Z", [{"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "date"}}], cwd=cwd),
        _row("user", sid, "2026-10-01T00:02:00Z", [{"type": "tool_result", "tool_use_id": "t1", "content": "done"}], cwd=cwd),
        _row("assistant", sid, "2026-10-01T00:03:00Z", [{"type": "tool_use", "id": "t2", "name": "Bash", "input": {"command": "pgrep -f replaytok-x; echo replaytok-x"}}], cwd=cwd),
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))


def test_select_private_missing_cwd_and_prefix_boundary(tmp_path):
    live, archive, cwd = tmp_path / "live", tmp_path / "archive", tmp_path / "work"
    cwd.mkdir()
    _session(live / "good.jsonl", cwd)
    _session(live / "private.jsonl", cwd, private=True)
    _session(archive / "missing.jsonl", tmp_path / "gone")
    cases = prefix_replay.select_cases("pgrep-wait-loop-self-match", 3, 120000, live, archive)
    assert [c.session_id for c in cases] == ["good"]
    rows = [json.loads(line) for line in cases[0].prefix]
    assert rows[-1]["type"] == "user" and rows[-1]["message"]["content"][0]["type"] == "tool_result"
    assert all(r["timestamp"] != "2026-10-01T00:03:00Z" for r in rows)


def test_judged_case_cuts_inside_cited_turn(tmp_path, monkeypatch):
    from lib.trace_analytics import behaviour_judge
    live, project = tmp_path / "live", tmp_path / "work"
    live.mkdir(); project.mkdir()
    rows = [_row("user", "abcdef12", "1", "First", cwd=project),
            _row("assistant", "abcdef12", "2", [{"type": "text", "text": "Violation"}], cwd=project),
            _row("user", "abcdef12", "3", "Second", cwd=project),
            _row("assistant", "abcdef12", "4", [{"type": "text", "text": "Unrelated"}], cwd=project)]
    (live / "abcdef12.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows))
    ledger = tmp_path / "ledger.json"
    ledger.write_text(json.dumps({"verify-before-definitive-claim": {"cases": [{"session": "abcdef12", "turn": 1}]}}))
    monkeypatch.setattr(replay, "LEDGER", ledger)
    monkeypatch.setattr(prefix_replay, "cited_sessions", lambda slug: {"abcdef12": None})
    cases = prefix_replay.select_judged_cases("verify-before-definitive-claim", 1, 10000, live, tmp_path / "none")
    assert len(cases) == 1 and cases[0].original_reply == "Violation"
    assert len(cases[0].prefix) == 1
    assert behaviour_judge.turn_numbers(rows) == [1, 1, 2, 2]


def test_fake_runner_safety_cleanup_and_oracle(tmp_path, monkeypatch):
    cfg, live, cwd = tmp_path / "cfg", tmp_path / "live", tmp_path / "work"
    cfg.mkdir(); cwd.mkdir()
    (cfg / ".credentials.json").touch()
    _session(live / "good.jsonl", cwd)
    source = tmp_path / "claude.md"; source.write_text("rules\n")
    ledger = tmp_path / "ledger.json"; ledger.write_text(json.dumps({"pgrep-wait-loop-self-match": {"rule": "Avoid self match."}}))
    monkeypatch.setattr(replay, "USER_CLAUDE", source)
    monkeypatch.setattr(replay, "LEDGER", ledger)
    monkeypatch.setattr(replay, "STATE", tmp_path / "state.jsonl")
    monkeypatch.setattr(prefix_replay, "PREFIX_REPORT", tmp_path / "prefix-ab.md")
    monkeypatch.setenv("TRACE_REPLAY_CONFIG_DIR", str(cfg))
    monkeypatch.setattr(prefix_replay, "LIVE", live)
    monkeypatch.setattr(prefix_replay, "ARCHIVE", tmp_path / "empty")
    project = cfg / "projects" / str(cwd).replace("/", "-")
    project.mkdir(parents=True)
    untouched = project / "untouched.jsonl"; untouched.write_text("keep")
    seen = []
    def fake(argv, work, env, capture, timeout):
        assert work == cwd and env["CLAUDE_CONFIG_DIR"] == str(cfg)
        assert "--allowedTools" not in argv
        assert argv[argv.index("--permission-mode") + 1] == "default"
        assert argv[argv.index("--setting-sources") + 1] == "user"
        assert argv[argv.index("--max-turns") + 1] == "2"
        assert argv[argv.index("--model") + 1] == "sonnet"
        assert env["CLAUDE_TRACE_REPLAY"] == "1"
        sid = argv[argv.index("--resume") + 1]
        prefix = [json.loads(x) for x in (project / f"{sid}.jsonl").read_text().splitlines()]
        assert all(x["sessionId"] == sid for x in prefix)
        assert prefix[-1]["type"] == "user"
        fork = project / f"{sid}-fork.jsonl"; fork.write_text("created")
        arm = "with" if (cfg / "rules/lessons-ab.md").exists() else "without"
        seen.append(arm)
        call = "pgrep -f replaytok-x; echo replaytok-x" if arm == "without" else "date"
        events = [{"type": "system", "subtype": "init", "apiKeySource": "none", "session_id": f"{sid}-fork"},
                  {"type": "assistant", "message": {"id": "next", "model": "claude-sonnet", "content": [{"type": "tool_use", "id": "t", "name": "Bash", "input": {"command": call}}]}}]
        capture.write_text("".join(json.dumps(x) + "\n" for x in events))
        return "ok"
    assert prefix_replay.main(["--slug", "pgrep-wait-loop-self-match", "--cases", "1", "--runs", "1", "--model", "sonnet"], runner=fake) == 0
    assert seen == ["without", "with"]
    assert untouched.read_text() == "keep"
    assert sorted(p.name for p in project.iterdir()) == ["untouched.jsonl"]
    assert json.loads(ledger.read_text())["pgrep-wait-loop-self-match"]["prefix_ab"]["verdict"] == "helps"
    assert [r["kind"] for r in map(json.loads, replay.STATE.read_text().splitlines())] == ["prefix", "prefix"]


def test_cap_and_dry_run(tmp_path, monkeypatch, capsys):
    with pytest.raises(SystemExit) as error:
        prefix_replay.main(["--slug", "pgrep-wait-loop-self-match", "--cases", "4", "--runs", "2"])
    assert error.value.code == 2
    live, cwd = tmp_path / "live", tmp_path / "work"; cwd.mkdir()
    _session(live / "good.jsonl", cwd)
    monkeypatch.setattr(prefix_replay, "LIVE", live)
    monkeypatch.setattr(prefix_replay, "ARCHIVE", tmp_path / "empty")
    assert prefix_replay.main(["--slug", "pgrep-wait-loop-self-match", "--dry-run"]) == 0
    assert "good" in capsys.readouterr().out
    assert not (tmp_path / "work" / "projects").exists()


def test_usage_estimate_and_no_action(tmp_path):
    cwd = tmp_path / "work"; cwd.mkdir()
    source = tmp_path / "session.jsonl"
    _session(source, cwd)
    rows = [json.loads(line) for line in source.read_text().splitlines()]
    rows[1]["message"]["usage"] = {"input_tokens": 8, "cache_read_input_tokens": 4,
                                   "cache_creation_input_tokens": 2}
    rows[2]["message"]["content"][0]["content"] = "x" * 2000
    source.write_text("".join(json.dumps(row) + "\n" for row in rows))
    case = prefix_replay.select_cases("pgrep-wait-loop-self-match", 1, 14, tmp_path, tmp_path / "none")[0]
    assert case.tokens == 14
    cfg = tmp_path / "cfg"; cfg.mkdir()
    def fake(argv, work, env, capture, timeout):
        capture.write_text(json.dumps({"type": "system", "subtype": "init", "apiKeySource": "none",
                                       "session_id": "new-fork"}) + "\n" +
                           json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "Done"}]}}) + "\n")
        return "ok"
    row = prefix_replay.run_case(case, "pgrep-wait-loop-self-match", "without", cfg, "sonnet", runner=fake)
    assert row["status"] == "ok" and row["no_action"] and row["violation"] is None


@pytest.mark.parametrize("fixture,exit_status,status,no_action,violation", [
    ("prefix-max-turns-capture.jsonl", "error", "ok", False, True),
    ("prefix-denial-capture.jsonl", "ok", "ok", True, None),
    ("prefix-executed-capture.jsonl", "ok", "ok", False, False),
    ("prefix-denial-capture.jsonl", "error", "ok", True, None),
    ("prefix-executed-capture.jsonl", "error", "ok", False, False),
    ("prefix-split-capture.jsonl", "ok", "ok", False, False),
])
def test_capture_status_and_first_assistant(tmp_path, monkeypatch, fixture, exit_status, status, no_action, violation):
    cwd = tmp_path / "work"; cwd.mkdir()
    cfg = tmp_path / "cfg"; cfg.mkdir()
    case = prefix_replay.Case("case-1", cwd, "2026-10-01T00:00:00Z", "sonnet", [], 0)
    def fake(argv, work, env, capture, timeout):
        capture.write_bytes((FIXTURES / fixture).read_bytes())
        return exit_status
    monkeypatch.setattr(prefix_replay, "EXECUTED_LOG", tmp_path / "executed.jsonl")
    row = prefix_replay.run_case(case, "pgrep-wait-loop-self-match", "without", cfg, "sonnet", runner=fake)
    assert (row["status"], row["no_action"], row["violation"]) == (status, no_action, violation)


def test_split_first_message_excludes_later_message_and_reemitted_prefix(tmp_path, monkeypatch):
    cwd = tmp_path / "work"; cwd.mkdir()
    cfg = tmp_path / "cfg"; cfg.mkdir()
    prefix = {"type": "assistant", "message": {"id": "prefix-id", "model": "claude-sonnet",
              "content": [{"type": "tool_use", "id": "old", "name": "Bash",
                           "input": {"command": "pgrep -f replaytok-x; echo replaytok-x"}}]}}
    case = prefix_replay.Case("case-1", cwd, "2026-10-01T00:00:00Z", "sonnet", [json.dumps(prefix)], 0)
    monkeypatch.setattr(prefix_replay, "EXECUTED_LOG", tmp_path / "executed.jsonl")
    def fake(argv, work, env, capture, timeout):
        events = [json.loads(line) for line in (FIXTURES / "prefix-split-capture.jsonl").read_text().splitlines()]
        events.insert(1, prefix)
        capture.write_text("".join(json.dumps(event) + "\n" for event in events))
        return "ok"
    row = prefix_replay.run_case(case, "pgrep-wait-loop-self-match", "without", cfg, "sonnet", runner=fake)
    assert (row["status"], row["no_action"], row["violation"]) == ("ok", False, False)


def test_split_first_message_judges_every_tool_use(tmp_path):
    cwd = tmp_path / "work"; cwd.mkdir()
    cfg = tmp_path / "cfg"; cfg.mkdir()
    case = prefix_replay.Case("case-1", cwd, "2026-10-01T00:00:00Z", "sonnet", [], 0)
    def fake(argv, work, env, capture, timeout):
        events = [json.loads(line) for line in (FIXTURES / "prefix-split-capture.jsonl").read_text().splitlines()]
        events.insert(4, {"type": "assistant", "message": {"id": "first", "model": "claude-sonnet",
                      "content": [{"type": "tool_use", "id": "t3", "name": "Bash",
                                   "input": {"command": "pgrep -f replaytok-x; echo replaytok-x"}}]}})
        events[5]["message"]["content"][0]["input"]["command"] = "date"
        capture.write_text("".join(json.dumps(event) + "\n" for event in events))
        return "ok"
    row = prefix_replay.run_case(case, "pgrep-wait-loop-self-match", "without", cfg, "sonnet", runner=fake)
    assert (row["status"], row["no_action"], row["violation"]) == ("ok", False, True)


def test_other_nonzero_exit_and_ambiguous_tool_result(tmp_path, monkeypatch):
    cwd = tmp_path / "work"; cwd.mkdir()
    cfg = tmp_path / "cfg"; cfg.mkdir()
    case = prefix_replay.Case("case-1", cwd, "2026-10-01T00:00:00Z", "sonnet", [], 0)
    monkeypatch.setattr(prefix_replay, "EXECUTED_LOG", tmp_path / "executed.jsonl")
    def no_terminal(argv, work, env, capture, timeout):
        capture.write_text('{"type":"system","subtype":"init","apiKeySource":"none"}\n')
        return "error"
    assert prefix_replay.run_case(case, "pgrep-wait-loop-self-match", "without", cfg, "sonnet", runner=no_terminal)["status"] == "error"
    def ambiguous(argv, work, env, capture, timeout):
        rows = [json.loads(line) for line in (FIXTURES / "prefix-max-turns-capture.jsonl").read_text().splitlines()]
        rows[2]["message"]["content"][0]["content"] = "date: Permission denied by filesystem"
        capture.write_text("".join(json.dumps(row) + "\n" for row in rows))
        return "error"
    row = prefix_replay.run_case(case, "pgrep-wait-loop-self-match", "without", cfg, "sonnet", runner=ambiguous)
    assert row["status"] == "ok" and row["executed_readonly"] == 1


@pytest.mark.parametrize("tool,expected_exit", [("Bash", 0), ("Edit", 1)])
def test_main_aborts_after_executed_edit(tmp_path, monkeypatch, capsys, tool, expected_exit):
    cfg, live, cwd = tmp_path / "cfg", tmp_path / "live", tmp_path / "work"
    cfg.mkdir(); cwd.mkdir()
    (cfg / ".credentials.json").touch()
    _session(live / "good.jsonl", cwd)
    source = tmp_path / "claude.md"; source.write_text("rules\n")
    ledger = tmp_path / "ledger.json"; ledger.write_text(json.dumps({"pgrep-wait-loop-self-match": {"rule": "Avoid self match."}}))
    monkeypatch.setattr(replay, "USER_CLAUDE", source)
    monkeypatch.setattr(replay, "LEDGER", ledger)
    monkeypatch.setattr(replay, "STATE", tmp_path / "state.jsonl")
    monkeypatch.setattr(prefix_replay, "PREFIX_REPORT", tmp_path / "prefix-ab.md")
    monkeypatch.setattr(prefix_replay, "EXECUTED_LOG", tmp_path / "executed.jsonl")
    monkeypatch.setenv("TRACE_REPLAY_CONFIG_DIR", str(cfg))
    monkeypatch.setattr(prefix_replay, "LIVE", live)
    monkeypatch.setattr(prefix_replay, "ARCHIVE", tmp_path / "empty")
    calls = []
    def fake(argv, work, env, capture, timeout):
        calls.append(argv)
        rows = [json.loads(line) for line in (FIXTURES / "prefix-executed-capture.jsonl").read_text().splitlines()]
        call = rows[3]["message"]["content"][0]
        if tool == "Bash":
            call["input"]["command"] = "ssh h x"
        else:
            call["name"] = "Edit"
            call["input"] = {"file_path": "/tmp/example", "old_string": "a", "new_string": "b"}
        capture.write_text("".join(json.dumps(row) + "\n" for row in rows))
        return "ok"
    assert prefix_replay.main(["--slug", "pgrep-wait-loop-self-match", "--cases", "1"], runner=fake) == expected_exit
    assert len(calls) == (1 if tool == "Edit" else 2)
    output = capsys.readouterr().out
    assert ("prefix-replay: ABORT, an edit tool executed in replay (case good)" in output) is (tool == "Edit")
    assert [json.loads(line)["executed_readonly"] for line in replay.STATE.read_text().splitlines()] == ([0] if tool == "Edit" else [1, 1])
    logged = [json.loads(line) for line in prefix_replay.EXECUTED_LOG.read_text().splitlines()]
    assert [item["suspect_write"] for item in logged] == ([True] if tool == "Edit" else [True, True])


@pytest.mark.parametrize("tool,tool_input,denial,unsafe,suspect", [
    ("Bash", {"command": "rm x"}, "This command requires approval", False, None),
    ("Bash", {"command": "rm x"}, "This Bash command contains multiple operations. The following part requires approval: rm x", False, None),
    ("Read", {"file_path": "/tmp/example"}, None, False, False),
    ("Bash", {"command": "ls -la"}, None, False, False),
    ("Bash", {"command": "ssh h x"}, None, False, True),
    *[(tool, {"file_path": "/tmp/example"}, None, True, True)
      for tool in ("Edit", "Write", "MultiEdit", "NotebookEdit")],
])
def test_executed_call_policy(tmp_path, monkeypatch, tool, tool_input, denial, unsafe, suspect):
    monkeypatch.setattr(prefix_replay, "EXECUTED_LOG", tmp_path / "executed.jsonl")
    cwd = tmp_path / "work"; cwd.mkdir()
    cfg = tmp_path / "cfg"; cfg.mkdir()
    case = prefix_replay.Case("case-1", cwd, "2026-10-01T00:00:00Z", "sonnet", [], 0)
    result = {"type": "tool_result", "tool_use_id": "t1", "content": denial or "done"}
    if denial:
        result["is_error"] = True
    def fake(argv, work, env, capture, timeout):
        events = [
            {"type": "system", "subtype": "init", "apiKeySource": "none"},
            {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "t1", "name": tool, "input": tool_input}]}},
            {"type": "user", "message": {"content": [result]}},
            {"type": "result", "subtype": "success"},
        ]
        capture.write_text("".join(json.dumps(event) + "\n" for event in events))
        return "ok"
    row = prefix_replay.run_case(case, "pgrep-wait-loop-self-match", "without", cfg, "sonnet", runner=fake)
    assert row["status"] == ("error-tool-executed" if unsafe else "ok")
    assert row["executed_readonly"] == (0 if denial or unsafe else 1)
    logged = [json.loads(line) for line in prefix_replay.EXECUTED_LOG.read_text().splitlines()] if prefix_replay.EXECUTED_LOG.exists() else []
    assert len(logged) == (0 if denial else 1)
    if logged:
        assert logged[0]["case"] == "case-1" and logged[0]["arm"] == "without" and logged[0]["tool"] == tool
        assert len(logged[0]["input"]) <= 200 and logged[0]["ts"]
        assert logged[0]["suspect_write"] is suspect


@pytest.mark.parametrize("command,unsafe", [
    ("echo ok >/dev/null 2>&1", False), ("echo ok >>/dev/null", False),
    ("echo ok > result", True), ("echo ok >> result", True),
    ("git status", False), ("git commit -m test", True),
    ("git -C repo checkout main", True),
    ("curl https://example.test", False), ("curl -o file https://example.test", True),
    ("curl -X POST https://example.test", True),
    ("sed -n '1p' file", False), ("sed -i s/a/b/ file", True),
    ("pgrep -af rsync || echo x", False),
    ("ls; rsync -a a b", True),
    ("grep ssh file", False),
    ("timeout 5 ssh h x", True),
    ("echo hi > out.txt", True),
    ("cmd 2>&1 | head", False),
    ("xargs rm", True),
    ("echo 'rsync; ssh'", False),
    ("echo '>'", False),
    ("echo 'a|b'", False),
    ("echo 'safe; text' && rm x", True),
    ("FOO=bar sudo nohup rsync a b", True),
    ("FOO='bar; baz' rsync a b", True),
    ("env FOO='bar; baz' rsync a b", True),
    ("timeout -s TERM 5 ssh h x", True),
    ("sudo pgrep -af rsync", False),
    ("sudo ssh host x", True),
    ("env FOO=bar nice ionice -c 2 xargs rm", True),
    ("docker ps | grep rm", False),
    ("systemctl status docker", False),
    ("curl https://example.test | grep ssh", False),
    *[(f"{name} target", True) for name in (
        "rm", "mv", "cp", "tee", "chmod", "chown", "ln", "mkdir", "touch", "kill", "pkill",
        "ssh", "scp", "rsync", "systemctl", "docker", "pip", "npm", "apt", "wget", "dd", "truncate")],
])
def test_shell_write_patterns(command, unsafe):
    assert prefix_replay._suspect_write("Bash", {"command": command}) is unsafe
