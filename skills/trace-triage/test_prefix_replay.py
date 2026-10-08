"""Prefix replay tests use synthetic sessions and a fake Claude runner."""
import json
from pathlib import Path

import pytest

from lib.trace_analytics import prefix_replay, replay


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
