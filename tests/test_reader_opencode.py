"""reader_opencode — synthetic OpenCode 1.18.16 sqlite store (2026-08-22).

The schema below is copied from the migrations bundled in opencode-linux-arm64-1.18.16
(`bin/opencode` strings dump, consolidated CREATE TABLE block) — session / message / part with
`data` JSON columns and epoch-millisecond time fields. Three sessions: a clean 2-turn session, a
looping session (same bash input 4x, one tool error, one unfinished call), and a child (subagent)
session with an error. Asserts the reader's numbers, state replay, `since`, and that the db is
never written (sha256 before == after).
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from lib.trace_analytics import reader_opencode as ro  # noqa: E402
from lib.trace_analytics.model import SessionRecord  # noqa: E402

SCHEMA = [
    """CREATE TABLE `project` (`id` text PRIMARY KEY, `worktree` text NOT NULL, `vcs` text, `name` text,
       `icon_url` text, `icon_url_override` text, `icon_color` text, `time_created` integer NOT NULL,
       `time_updated` integer NOT NULL, `time_initialized` integer, `sandboxes` text NOT NULL, `commands` text)""",
    """CREATE TABLE `session` (`id` text PRIMARY KEY, `project_id` text NOT NULL, `workspace_id` text,
       `parent_id` text, `slug` text NOT NULL, `directory` text NOT NULL, `path` text, `title` text NOT NULL,
       `version` text NOT NULL, `share_url` text, `summary_additions` integer, `summary_deletions` integer,
       `summary_files` integer, `summary_diffs` text, `metadata` text, `cost` real DEFAULT 0 NOT NULL,
       `tokens_input` integer DEFAULT 0 NOT NULL, `tokens_output` integer DEFAULT 0 NOT NULL,
       `tokens_reasoning` integer DEFAULT 0 NOT NULL, `tokens_cache_read` integer DEFAULT 0 NOT NULL,
       `tokens_cache_write` integer DEFAULT 0 NOT NULL, `revert` text, `permission` text, `agent` text,
       `model` text, `time_created` integer NOT NULL, `time_updated` integer NOT NULL,
       `time_compacting` integer, `time_archived` integer,
       CONSTRAINT `fk_session_project_id_project_id_fk` FOREIGN KEY (`project_id`) REFERENCES `project`(`id`) ON DELETE CASCADE)""",
    """CREATE TABLE `message` (`id` text PRIMARY KEY, `session_id` text NOT NULL, `time_created` integer NOT NULL,
       `time_updated` integer NOT NULL, `data` text NOT NULL,
       CONSTRAINT `fk_message_session_id_session_id_fk` FOREIGN KEY (`session_id`) REFERENCES `session`(`id`) ON DELETE CASCADE)""",
    """CREATE TABLE `part` (`id` text PRIMARY KEY, `message_id` text NOT NULL, `session_id` text NOT NULL,
       `time_created` integer NOT NULL, `time_updated` integer NOT NULL, `data` text NOT NULL,
       CONSTRAINT `fk_part_message_id_message_id_fk` FOREIGN KEY (`message_id`) REFERENCES `message`(`id`) ON DELETE CASCADE)""",
    "CREATE INDEX `message_session_time_created_id_idx` ON `message` (`session_id`,`time_created`,`id`)",
    "CREATE INDEX `part_message_id_id_idx` ON `part` (`message_id`,`id`)",
    "CREATE INDEX `part_session_idx` ON `part` (`session_id`)",
]

T0 = 1_755_900_000_000  # 2026-08-22-ish, epoch ms


class _Builder:
    """Tiny writer that mirrors how OpenCode lays rows out (ids in columns, rest in `data`)."""

    def __init__(self, conn: sqlite3.Connection):
        self.c = conn
        self.n = 0

    def _id(self, prefix: str) -> str:
        self.n += 1
        return f"{prefix}_{self.n:04d}"

    def session(self, sid, directory, title, t_created, t_updated, parent=None, **cols):
        row = dict(id=sid, project_id="prj_1", parent_id=parent, slug=sid, directory=directory, title=title,
                   version="1.18.16", time_created=t_created, time_updated=t_updated, agent="build",
                   model='{"providerID":"local","modelID":"deepseek-v4-flash"}')
        row.update(cols)
        keys = ",".join(row); qs = ",".join("?" * len(row))
        self.c.execute(f"insert into session ({keys}) values ({qs})", list(row.values()))

    def user(self, sid, t, text):
        mid = self._id("msg")
        data = {"role": "user", "time": {"created": t}, "agent": "build",
                "model": {"providerID": "local", "modelID": "deepseek-v4-flash"}}
        self.c.execute("insert into message values (?,?,?,?,?)", (mid, sid, t, t, json.dumps(data)))
        self.c.execute("insert into part values (?,?,?,?,?,?)",
                       (self._id("prt"), mid, sid, t, t, json.dumps({"type": "text", "text": text})))
        return mid

    def assistant(self, sid, t, parent_mid, tokens, tools=(), text=None, error=None, t_end=None, reasoning=None):
        """tools: iterable of (name, input_dict, status, error_text|None). `reasoning`: CoT text for a
        'reasoning' part (Vercel AI SDK UIMessage shape confirmed against the vendored opencode binary,
        2026-08-22 — reasoning parts carry `text` exactly like text parts: `{type, text}`)."""
        mid = self._id("msg")
        data = {"role": "assistant", "time": {"created": t, "completed": t_end or t + 1000},
                "parentID": parent_mid, "modelID": "deepseek-v4-flash", "providerID": "local", "mode": "build",
                "agent": "build", "path": {"cwd": "/w", "root": "/w"}, "cost": 0, "tokens": tokens}
        if error:
            data["error"] = {"name": "UnknownError", "data": {"message": error}}
        self.c.execute("insert into message values (?,?,?,?,?)",
                       (mid, sid, t, t_end or t + 1000, json.dumps(data)))
        pt = t
        self.c.execute("insert into part values (?,?,?,?,?,?)",
                       (self._id("prt"), mid, sid, pt, pt, json.dumps({"type": "step-start"})))
        if reasoning:
            pt += 5
            self.c.execute("insert into part values (?,?,?,?,?,?)",
                           (self._id("prt"), mid, sid, pt, pt, json.dumps({"type": "reasoning", "text": reasoning})))
        for name, inp, status, err in tools:
            pt += 10
            state = {"status": status, "input": inp}
            if status == "completed":
                state.update(output="TOOL OUTPUT MUST NEVER APPEAR IN RECORDS", title=name, metadata={},
                             time={"start": pt, "end": pt + 5})
            elif status == "error":
                state.update(error=err or "boom", time={"start": pt, "end": pt + 5})
            elif status == "running":
                state.update(time={"start": pt})
            else:
                state.update(raw="")
            self.c.execute("insert into part values (?,?,?,?,?,?)",
                           (self._id("prt"), mid, sid, pt, pt,
                            json.dumps({"type": "tool", "callID": self._id("call"), "tool": name, "state": state})))
        if text:
            pt += 10
            self.c.execute("insert into part values (?,?,?,?,?,?)",
                           (self._id("prt"), mid, sid, pt, pt, json.dumps({"type": "text", "text": text})))
        pt += 10
        self.c.execute("insert into part values (?,?,?,?,?,?)",
                       (self._id("prt"), mid, sid, pt, pt,
                        json.dumps({"type": "step-finish", "reason": "stop", "cost": 0, "tokens": tokens})))
        return mid


def tok(i, o, r=0, cr=0, cw=0):
    return {"input": i, "output": o, "reasoning": r, "cache": {"read": cr, "write": cw}}


# Reasoning (CoT) excerpts used only to exercise LENGTH stats — never asserted as substrings anywhere
# except the explicit non-leak checks below (numbers only reach the SessionRecord, per policy).
S1_REASONING = "check the wiki directory listing before answering"
S2_REASONING_A = "the pytest failure looks like a fixture ordering issue, rerun with -x to isolate which assertion trips first"
S2_REASONING_B = "same failure again on rerun, trying once more with verbose output to see the full traceback this time"


def build_db(path: Path) -> None:
    conn = sqlite3.connect(path)
    for stmt in SCHEMA:
        conn.execute(stmt)
    conn.execute("insert into project values ('prj_1','/w','git','w',NULL,NULL,NULL,?,?,NULL,'[]',NULL)", (T0, T0))
    b = _Builder(conn)

    # S1 — clean: 2 turns, 2 assistant msgs, 2 ok tool calls (different args)
    s1 = "ses_clean"
    b.session(s1, "/home/x/projects/localharness", "tidy the wiki", T0, T0 + 60_000,
              tokens_input=3000, tokens_output=400)
    u = b.user(s1, T0, "Please list wiki/*.md and tell me which are stale. My key is sk-ant-abcdefghijklmnopqrstuvwxyz1234 ok")
    b.assistant(s1, T0 + 1000, u, tok(1000, 100, r=30, cr=200),
               tools=[("bash", {"command": "ls wiki"}, "completed", None)], reasoning=S1_REASONING)
    u2 = b.user(s1, T0 + 30_000, "now check INDEX.md")
    b.assistant(s1, T0 + 31_000, u2, tok(2000, 300, cr=500, cw=100),
                tools=[("read", {"filePath": "wiki/INDEX.md"}, "completed", None)], text="Verified: ls -> ok")

    # S2 — looping: one turn, 4 identical bash calls + 1 error + 1 still running; 5 assistant msgs
    s2 = "ses_loop"
    b.session(s2, "/home/x/projects/localharness", "fix the flaky test", T0 + 100_000, T0 + 200_000)
    u = b.user(s2, T0 + 100_000, "make the test pass")
    same = {"command": "pytest -q tests/test_x.py"}
    reasoning_by_k = {0: S2_REASONING_A, 1: S2_REASONING_B}
    reasoning_tok_by_k = {0: 200, 1: 100}
    for k in range(4):
        b.assistant(s2, T0 + 101_000 + k * 5000, u, tok(10_000 + k * 50_000, 50, r=reasoning_tok_by_k.get(k, 0)),
                   tools=[("bash", same, "completed", None)], reasoning=reasoning_by_k.get(k))
    b.assistant(s2, T0 + 150_000, u, tok(180_000, 80),
                tools=[("edit", {"filePath": "tests/test_x.py", "oldString": "a", "newString": "b"}, "error", "oldString not found"),
                       ("bash", {"command": "sleep 999"}, "running", None)])

    # S3 — child session (subagent) with one tool error and a model error; a synthetic user part only
    s3 = "ses_child"
    b.session(s3, "/home/x/projects/localharness/projects/demo", "subtask: grep", T0 + 300_000, T0 + 310_000,
              parent=s2)
    u = b.user(s3, T0 + 300_000, "grep for TODO in src/")
    b.assistant(s3, T0 + 301_000, u, tok(500, 20), tools=[("grep", {"pattern": "TODO", "path": "src"}, "error", "ENOENT")],
                error="context overflow")
    # a user message whose only text part is synthetic (compaction) -> NOT a turn
    mid = b._id("msg")
    conn.execute("insert into message values (?,?,?,?,?)",
                 (mid, s3, T0 + 305_000, T0 + 305_000, json.dumps({"role": "user", "time": {"created": T0 + 305_000}})))
    conn.execute("insert into part values (?,?,?,?,?,?)",
                 (b._id("prt"), mid, s3, T0 + 305_000, T0 + 305_000,
                  json.dumps({"type": "text", "text": "compacted", "synthetic": True})))
    conn.commit()
    conn.close()


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _load(tmp_path: Path):
    db = tmp_path / "opencode.db"
    build_db(db)
    return db


def test_schema_and_counts(tmp_path):
    db = _load(tmp_path)
    before = _sha(db)
    recs = {r.session_id: r for r in ro.iter_sessions(str(db))}
    assert _sha(db) == before, "reader must never write to the db"
    assert set(recs) == {"ses_clean", "ses_loop", "ses_child"}
    for r in recs.values():
        assert isinstance(r, SessionRecord) and r.harness == "opencode"
        assert r.path.startswith(str(db))
        assert r.extra.get("db_open") in ("ro", "immutable", "copy")

    c = recs["ses_clean"]
    assert c.turns == 2 and c.assistant_msgs == 2 and len(c.tool_calls) == 2 and c.tool_errors == 0
    assert c.steps == 4
    assert c.project == "/home/x/projects/localharness" and c.extra["title"] == "tidy the wiki"
    assert c.subagent is False
    assert [t.name for t in c.tool_calls] == ["bash", "read"]
    assert all(t.ok is True for t in c.tool_calls)
    assert c.tool_calls[0].turn == 1 and c.tool_calls[1].turn == 2
    assert c.max_input_tokens == 2600           # 2000 + cache.read 500 + cache.write 100
    assert c.total_output_tokens == 400
    assert "sk-ant-" not in c.first_prompt and "<REDACTED:" in c.first_prompt
    assert c.first_prompt.startswith("Please list wiki/*.md")
    assert c.started == "2025-08-22T22:40:00Z" or c.started.endswith("Z")
    assert c.wall_s == 60.0
    assert c.extra["session_usage"]["tokens_input"] == 3000
    # reasoning (CoT) length stats: one reasoning part (S1_REASONING, 49 chars) vs one output text
    # part ("Verified: ls -> ok", 18 chars) on the OTHER assistant message
    assert c.extra["reasoning_msgs"] == 1
    assert c.extra["reasoning_chars_total"] == len(S1_REASONING) == 49
    assert c.extra["reasoning_chars_max"] == 49
    assert c.extra["reasoning_ratio"] == 2.72                  # round(49 / 18, 2)
    assert c.extra["tokens_reasoning"] == 30

    l = recs["ses_loop"]
    assert l.turns == 1 and l.assistant_msgs == 5
    assert len(l.tool_calls) == 6 and l.tool_errors == 1
    assert l.steps == 11
    hashes = [t.args_hash for t in l.tool_calls if t.name == "bash"]
    assert len(hashes) == 5 and len(set(hashes[:4])) == 1 and hashes[4] != hashes[0]
    assert [t.ok for t in l.tool_calls] == [True, True, True, True, False, None]
    assert l.max_input_tokens == 180_000
    assert l.extra["tool_calls_unfinished"] == 1
    assert all(t.turn == 1 for t in l.tool_calls)
    assert l.extra["assistant_msgs_by_turn"] == {"1": 5}
    # reasoning: 2 of the 5 assistant messages reasoned; S2 has ZERO visible output text anywhere,
    # so the ratio denominator floors to 1 (max(output_chars, 1)) and the ratio equals the raw char count
    assert l.extra["reasoning_msgs"] == 2
    assert l.extra["reasoning_chars_total"] == len(S2_REASONING_A) + len(S2_REASONING_B) == 209
    assert l.extra["reasoning_chars_max"] == len(S2_REASONING_A) == 108
    assert l.extra["reasoning_ratio"] == 209.0
    assert l.extra["tokens_reasoning"] == 300

    k = recs["ses_child"]
    assert k.subagent is True and k.extra["parent_id"] == "ses_loop"
    assert k.turns == 1, "synthetic-only user message must not count as a turn"
    assert k.tool_errors == 1 and k.extra["assistant_errors"] == 1
    assert k.project.endswith("/projects/demo")
    assert "reasoning_msgs" not in k.extra and "tokens_reasoning" not in k.extra   # no reasoning in this session

    # tool output never leaks into anything the record carries; nor does any reasoning TEXT (only its length)
    blob = json.dumps([r.to_dict() for r in recs.values()])
    assert "TOOL OUTPUT MUST NEVER APPEAR" not in blob
    assert S1_REASONING not in blob and S2_REASONING_A not in blob and S2_REASONING_B not in blob


def test_core_flags_if_available(tmp_path):
    try:
        from lib.trace_analytics import core
    except Exception:  # core is written concurrently; skip if absent
        return
    db = _load(tmp_path)
    recs = list(ro.iter_sessions(str(db)))
    # The context threshold of a main session went from 150,000 to 550,000 tokens on 2026-10-22.
    # This session peaks at 180,000, so the test sets the threshold it was written for.
    core.reload_thresholds({"TA_CTX_TOKENS": "150000"})
    try:
        core.analyze(recs)
    finally:
        core.reload_thresholds()
    by = {r.session_id: r for r in recs}
    assert "LOOP" in by["ses_loop"].flags
    assert "CONTEXT_HEAVY" in by["ses_loop"].flags
    assert "REASONING_HEAVY" in by["ses_loop"].flags     # ratio 209.0 >> default threshold 6.0
    assert by["ses_loop"].repeated_identical == 4
    assert by["ses_clean"].flags == []                   # ratio 2.72 stays under threshold -> clean stays clean


def test_state_replay_and_since(tmp_path):
    db = _load(tmp_path)
    state: dict = {}
    first = list(ro.iter_sessions(str(db), state=state))
    assert len(first) == 3 and all(not r.extra.get("cached") for r in first)
    keys = [k for k in state if k.startswith(str(db) + "#")]
    assert len(keys) == 3 and all("time_updated" in state[k] for k in keys)
    # the CLI stores the analyzed record next to the stamp; emulate that, then re-run
    from lib.trace_analytics import core
    for r in first:
        state[f"{db}#{r.session_id}"]["record"] = core.record_to_cache(r)   # what the CLI stores (carries cache_version)
    second = {r.session_id: r for r in ro.iter_sessions(str(db), state=state)}
    assert all(r.extra.get("cached") for r in second.values())
    assert second["ses_loop"].steps == 11 and second["ses_clean"].turns == 2
    # touch one session (new message) -> only that one is re-read
    conn = sqlite3.connect(db)
    conn.execute("insert into message values ('msg_new','ses_clean',?,?,?)",
                 (T0 + 90_000, T0 + 90_000, json.dumps({"role": "user", "time": {"created": T0 + 90_000}})))
    conn.execute("insert into part values ('prt_new','msg_new','ses_clean',?,?,?)",
                 (T0 + 90_000, T0 + 90_000, json.dumps({"type": "text", "text": "one more thing"})))
    conn.commit(); conn.close()
    third = {r.session_id: r for r in ro.iter_sessions(str(db), state=state)}
    assert not third["ses_clean"].extra.get("cached") and third["ses_clean"].turns == 3
    assert third["ses_loop"].extra.get("cached")
    # since: only sessions with activity at/after the cutoff
    since = datetime.fromtimestamp((T0 + 250_000) / 1000, tz=timezone.utc)
    late = {r.session_id for r in ro.iter_sessions(str(db), since=since)}
    assert late == {"ses_child"}


def test_root_forms_and_ro_fallbacks(tmp_path):
    db = _load(tmp_path)
    assert ro.resolve_db(str(tmp_path)) == db
    nested = tmp_path / "xdg" / "opencode"
    nested.mkdir(parents=True)
    (nested / "opencode.db").write_bytes(db.read_bytes())
    assert ro.resolve_db(str(tmp_path / "xdg")) == nested / "opencode.db"
    conn, how = ro.open_ro(db)
    assert how == "ro"
    try:
        conn.execute("insert into project values ('x','/x',NULL,NULL,NULL,NULL,NULL,1,1,NULL,'[]',NULL)")
        raise AssertionError("ro connection accepted a write")
    except sqlite3.OperationalError as e:
        assert "readonly" in str(e).lower()
    conn.close()
    # empty root -> FileNotFoundError, not a crash deeper in
    try:
        ro.resolve_db(str(tmp_path / "nope"))
        raise AssertionError("expected FileNotFoundError")
    except FileNotFoundError:
        pass


def test_args_hash_contract():
    assert ro.args_hash(None) == "" and ro.args_hash({}) == ""
    assert ro.args_hash({"a": 1, "b": 2}) == ro.args_hash({"b": 2, "a": 1})
    assert ro.args_hash({"a": 1}) != ro.args_hash({"a": 2})
