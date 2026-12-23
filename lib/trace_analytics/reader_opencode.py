"""trace_analytics.reader_opencode — OpenCode sqlite session store (2026-08-22).

Root: the `opencode.db` file, or a directory that contains it (`<dir>/opencode.db` or
`<dir>/opencode/opencode.db`). The local stack keeps it at `$XDG_DATA_HOME/opencode/opencode.db`
(= `<world>/.xdg/data/opencode/opencode.db`; legacy `~/.local/share/opencode/opencode.db`).

Schema (OpenCode 1.18.16 — read out of the bundled migrations in opencode-linux-arm64-1.18.16
`bin/opencode`, strings dump line 134192, consolidated `CREATE TABLE` block; later ALTERs fold in):
  session(id, project_id, workspace_id, parent_id, slug, directory, path, title, version, share_url,
          summary_*, metadata, cost, tokens_input, tokens_output, tokens_reasoning, tokens_cache_read,
          tokens_cache_write, revert, permission, agent, model, time_created, time_updated,
          time_compacting, time_archived)
  message(id, session_id, time_created, time_updated, data TEXT json)
  part(id, message_id, session_id, time_created, time_updated, data TEXT json)
Row -> object mapping (same dump, line 132514): message = {...JSON.parse(data), id, sessionID},
part = {...JSON.parse(data), id, sessionID, messageID} — so the columns are authoritative for ids and
`data` carries everything else. Times are epoch MILLISECONDS (the capture script compares them with
time.time()*1000).
JSON shapes (same dump, line 134215, Effect schemas):
  UserMessage      {role:"user", time:{created}, agent, model:{providerID,modelID}, ...}
  AssistantMessage {role:"assistant", time:{created,completed?}, error?, parentID, modelID, providerID,
                    mode, agent, path:{cwd,root}, cost, tokens:{total?,input,output,reasoning,
                    cache:{read,write}}, finish?}
  Part union on `type`: text{text,synthetic?,ignored?} | reasoning | file | tool | step-start |
                    step-finish{reason,cost,tokens{...}} | snapshot | patch | agent | subtask | retry
  ToolPart         {type:"tool", callID, tool, state, metadata?}
  ToolState on `status`: pending{input,raw} | running{input,title?,time{start}} |
                    completed{input,output,title,metadata,time{start,end}} | error{input,error,time{start,end}}

Mapping to SessionRecord: one record per `session` row; project = session.directory (title in
extra); subagent = parent_id not null; turn = user message that has a non-empty, non-synthetic
text part; assistant_msgs = assistant messages; tool calls = `tool` parts (name = tool, args_hash =
sha1 canonical JSON of state.input, ok = status != error, ts = state.time.start); tool_errors =
parts with status "error"; max_input_tokens = peak (input + cache.read + cache.write) over assistant
messages; total_output_tokens = sum(output). Tool OUTPUT is parsed only to be discarded — never copied.
The db is opened READ-ONLY (file:…?mode=ro → immutable=1 → copy-on-read fallback); never written.
State: `state["<dbpath>#<session_id>"] = {"mtime": int, "time_updated": int, "record": …}` (stamp =
max(session.time_updated, max(message.time_updated)) in epoch ms) — unchanged sessions are
replayed from the cached record (extra.cached=True) and their messages are never re-read.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import tempfile
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator, Optional

from .model import SessionRecord, ToolCall


def _result_sig(result) -> str:
    """Fingerprint of one tool result, in the shape of reader_claude.result_signature. The result itself is not kept.

    Added 2026-12-23: without it a run of equal calls with equal results was not flagged as a loop for this harness.
    """
    text = result if isinstance(result, str) else json.dumps(result, sort_keys=True, default=str)
    sample = text[:1500] + str(len(text)) + text[-300:]
    return hashlib.sha256(sample.encode("utf-8", "replace")).hexdigest()

try:  # shared redactor (written by the core agent); fall back to a local minimal copy of its rules
    from .redact import redact_prompt
except Exception:  # pragma: no cover - only when redact.py is absent
    _LOCAL_RULES = [
        (re.compile(r'\b([A-Z][A-Z0-9_]*?(?:_API_KEY|_TOKEN|_SECRET|_PASSWORD|_PAT))[=:][\s"\']*[^\s"\']+'),
         r"\1=<REDACTED:env_secret>"),
        (re.compile(r"sk-ant-[A-Za-z0-9_-]{20,}"), "<REDACTED:anthropic_key>"),
        (re.compile(r"sk-(?:proj-|svcacct-)?[A-Za-z0-9_-]{20,}"), "<REDACTED:openai_key>"),
        (re.compile(r"gh[pousr]_[A-Za-z0-9]{30,}"), "<REDACTED:github_token>"),
        (re.compile(r"github_pat_[A-Za-z0-9_]{30,}"), "<REDACTED:github_token>"),
        (re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"), "<REDACTED:aws_key>"),
        (re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}"), "<REDACTED:slack_token>"),
        (re.compile(r"\bAIza[0-9A-Za-z_-]{30,}"), "<REDACTED:google_key>"),
        (re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._~+/=-]{16,}"), r"\1 <REDACTED:bearer>"),
        (re.compile(r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"), "<REDACTED:jwt>"),
        (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]+?-----END [A-Z ]*PRIVATE KEY-----"),
         "<REDACTED:private_key_block>"),
        (re.compile(r"\bhf_[A-Za-z0-9]{30,}"), "<REDACTED:hf_token>"),
        (re.compile(r"\b(?:tvly|exa)-[A-Za-z0-9_-]{20,}"), "<REDACTED:api_key>"),
    ]

    def redact_prompt(text: str, limit: int = 500, emails: bool = False) -> str:  # type: ignore[misc]
        t = text or ""
        for rx, repl in _LOCAL_RULES:
            t = rx.sub(repl, t)
        t = re.sub(r"\s+", " ", t).strip()
        if len(t) > limit:
            t = t[: limit - 1].rstrip() + "…"
        return t


DEFAULT_ROOT = os.path.expanduser("~/.local/share/opencode/opencode.db")
DB_NAME = "opencode.db"
_SIDECARS = ("-wal", "-shm", "-journal")

# Keep the tmp copies (copy-on-read fallback) alive for the process; cleaned at exit.
_TMPDIRS: list[tempfile.TemporaryDirectory] = []


# ---------------------------------------------------------------- helpers

def args_hash(inp) -> str:
    """sha1 of canonical JSON args; '' when there are no args (contract: repeat detection)."""
    if inp is None or inp == {} or inp == []:
        return ""
    try:
        s = json.dumps(inp, sort_keys=True, separators=(",", ":"), default=str)
    except Exception:
        s = repr(inp)
    return hashlib.sha1(s.encode("utf-8", "replace")).hexdigest()


def _iso(ms) -> Optional[str]:
    """Epoch milliseconds (OpenCode time fields) -> ISO-8601 UTC; None on junk."""
    try:
        ms = float(ms)
    except (TypeError, ValueError):
        return None
    if ms <= 0:
        return None
    if ms > 1e11:  # milliseconds
        ms /= 1000.0
    return datetime.fromtimestamp(ms, tz=timezone.utc).isoformat().replace("+00:00", "Z")


def _ms(v) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return 0


def _loads(s) -> dict:
    if isinstance(s, (bytes, bytearray)):
        s = s.decode("utf-8", "replace")
    try:
        o = json.loads(s) if s else {}
    except Exception:
        return {}
    return o if isinstance(o, dict) else {}


def resolve_db(root: str) -> Path:
    """`root` = the db file or a directory holding it (directly or under opencode/)."""
    p = Path(os.path.expanduser(root))
    if p.is_file():
        return p
    for cand in (p / DB_NAME, p / "opencode" / DB_NAME, p / ".xdg" / "data" / "opencode" / DB_NAME):
        if cand.is_file():
            return cand
    raise FileNotFoundError(f"no {DB_NAME} at {root}")


def _probe(conn: sqlite3.Connection) -> None:
    conn.execute("select count(*) from sqlite_master").fetchone()
    conn.execute("select 1 from session limit 1").fetchall()


def open_ro(db: Path) -> tuple[sqlite3.Connection, str]:
    """Open READ-ONLY. Order: file:…?mode=ro → mode=ro&immutable=1 → copy db(+sidecars) to a tmpdir.
    Returns (conn, how). Never writes to the live db."""
    quoted = urllib.parse.quote(str(db.resolve()))
    last: Optional[Exception] = None
    for how, uri in (("ro", f"file:{quoted}?mode=ro"), ("immutable", f"file:{quoted}?mode=ro&immutable=1")):
        try:
            conn = sqlite3.connect(uri, uri=True, timeout=5.0)
            conn.row_factory = sqlite3.Row
            _probe(conn)
            return conn, how
        except sqlite3.Error as e:
            last = e
            try:
                conn.close()  # type: ignore[possibly-undefined]
            except Exception:
                pass
    # copy-on-read fallback: the world may hold the db locked / WAL unreadable for a ro opener
    td = tempfile.TemporaryDirectory(prefix="trace_analytics_opencode_")
    _TMPDIRS.append(td)
    dst = Path(td.name) / DB_NAME
    shutil.copy2(db, dst)
    for suf in _SIDECARS:
        side = Path(str(db) + suf)
        if side.exists():
            try:
                shutil.copy2(side, Path(str(dst) + suf))
            except OSError:
                pass
    try:
        conn = sqlite3.connect(f"file:{urllib.parse.quote(str(dst))}?mode=ro", uri=True, timeout=5.0)
        conn.row_factory = sqlite3.Row
        _probe(conn)
        return conn, "copy"
    except sqlite3.Error as e:
        raise sqlite3.OperationalError(f"cannot open {db} read-only ({last}); copy failed too ({e})") from e


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    try:
        return {r[1] for r in conn.execute(f"pragma table_info({table})")}
    except sqlite3.Error:
        return set()


# ---------------------------------------------------------------- per-session parse

def _text_of_parts(parts: list[dict]) -> str:
    out = []
    for p in parts:
        if p.get("type") == "text" and p.get("text") and not p.get("synthetic"):
            out.append(str(p["text"]))
    return "\n".join(out)


def parse_session(conn: sqlite3.Connection, srow: sqlite3.Row, db_path: str,
                  scols: set[str]) -> SessionRecord:
    """Build one SessionRecord from a `session` row + its messages/parts (no derived fields)."""
    sid = str(srow["id"])
    g = (lambda k: srow[k] if k in scols else None)
    rec = SessionRecord(harness="opencode", session_id=sid, path=f"{db_path}#{sid}",
                        project=str(g("directory") or ""), subagent=bool(g("parent_id")))
    rec.extra["title"] = redact_prompt(str(g("title") or ""), limit=120)
    for k in ("agent", "model", "version", "project_id", "parent_id", "slug"):
        v = g(k)
        if v:
            rec.extra[k] = str(v)[:120]
    # session-level token roll-ups (present since migration 20260510033149_session_usage)
    st = {}
    for k in ("tokens_input", "tokens_output", "tokens_reasoning", "tokens_cache_read", "tokens_cache_write", "cost"):
        v = g(k)
        if v:
            st[k] = v
    if st:
        rec.extra["session_usage"] = st

    # parts grouped by message (one pass; tool output parsed then dropped)
    parts_by_msg: dict[str, list[dict]] = {}
    for prow in conn.execute(
            "select message_id, data from part where session_id=? order by time_created, id", (sid,)):
        parts_by_msg.setdefault(str(prow["message_id"]), []).append(_loads(prow["data"]))

    turn = 0
    per_turn_msgs: dict[int, int] = {}
    max_in = 0
    out_tokens = 0
    reasoning_tokens = 0
    # reasoning (CoT) length stats — NUMBERS ONLY, text is measured then discarded, never stored (same
    # policy as reader_dsh.py: DeepSeek-V4 reasoning may be analyzed locally/via codex, never in a cloud context)
    reasoning_msgs = 0
    reasoning_chars_total = 0
    reasoning_chars_max = 0
    output_chars_total = 0              # visible assistant "text" part chars — the reasoning_ratio denominator
    assistant_errors = 0
    first_ms: Optional[int] = None
    last_ms: Optional[int] = None
    pending = 0
    for mrow in conn.execute(
            "select id, time_created, time_updated, data from message where session_id=? "
            "order by time_created, id", (sid,)):
        mid = str(mrow["id"])
        m = _loads(mrow["data"])
        role = m.get("role")
        tc_ms = _ms(mrow["time_created"]) or _ms((m.get("time") or {}).get("created"))
        if tc_ms:
            first_ms = tc_ms if first_ms is None else min(first_ms, tc_ms)
            last_ms = tc_ms if last_ms is None else max(last_ms, tc_ms)
        tu_ms = _ms(mrow["time_updated"])
        if tu_ms:
            last_ms = tu_ms if last_ms is None else max(last_ms, tu_ms)
        parts = parts_by_msg.get(mid, [])

        if role == "user":
            text = _text_of_parts(parts).strip()
            if not text:
                continue  # attachment-only / synthetic (e.g. compaction) user messages are not turns
            turn += 1
            if not rec.first_prompt:
                rec.first_prompt = redact_prompt(text)
            continue

        if role != "assistant":
            continue
        rec.assistant_msgs += 1
        tk = max(turn, 1)
        per_turn_msgs[tk] = per_turn_msgs.get(tk, 0) + 1
        if m.get("error"):
            assistant_errors += 1
        tok = m.get("tokens") or {}
        if isinstance(tok, dict) and tok:
            cache = tok.get("cache") or {}
            ctx = _ms(tok.get("input")) + _ms(cache.get("read")) + _ms(cache.get("write"))
            max_in = max(max_in, ctx)
            out_tokens += _ms(tok.get("output"))
            reasoning_tokens += _ms(tok.get("reasoning"))
        has_reasoning = False
        for p in parts:
            ptype = p.get("type")
            if ptype == "reasoning":
                txt = p.get("text")
                ln = len(txt) if isinstance(txt, str) else 0
                if ln:
                    reasoning_chars_total += ln
                    reasoning_chars_max = max(reasoning_chars_max, ln)
                    has_reasoning = True
                # txt itself is never assigned anywhere else — length only, per policy
                continue
            if ptype == "text":
                txt = p.get("text")
                if isinstance(txt, str) and not p.get("synthetic"):
                    output_chars_total += len(txt)
                continue
            if ptype != "tool":
                continue
            state = p.get("state") or {}
            status = state.get("status")
            ok: Optional[bool]
            if status == "error":
                ok = False
                rec.tool_errors += 1
            elif status == "completed":
                ok = True
            else:
                ok = None
                pending += 1
            tstart = (state.get("time") or {}).get("start")
            result = state.get("error") if status == "error" else state.get("output") if status == "completed" else None
            rec.tool_calls.append(ToolCall(
                name=str(p.get("tool") or "?"), args_hash=args_hash(state.get("input")),
                turn=tk, ok=ok, ts=_iso(tstart) if tstart else _iso(tc_ms),
                result_sig=_result_sig(result) if result is not None else None, is_error_result=status == "error"))
        if has_reasoning:
            reasoning_msgs += 1

    rec.turns = turn
    rec.steps = rec.assistant_msgs + len(rec.tool_calls)
    s_created = _ms(g("time_created"))
    s_updated = _ms(g("time_updated"))
    start_ms = s_created or first_ms
    end_ms = max([x for x in (s_updated, last_ms) if x] or [start_ms or 0]) or None
    rec.started = _iso(start_ms) if start_ms else None
    rec.ended = _iso(end_ms) if end_ms else None
    if start_ms and end_ms:
        rec.wall_s = max(0.0, (end_ms - start_ms) / 1000.0)
    rec.max_input_tokens = max_in or None
    rec.total_output_tokens = out_tokens or None
    if reasoning_tokens:
        rec.extra["tokens_reasoning"] = reasoning_tokens        # session.tokens_reasoning column's sibling —
        # this is the SUM of per-message tokens.reasoning (already in each message's tokens JSON); a raw token
        # count, never text — safe everywhere, same as max_input_tokens/total_output_tokens.
    if reasoning_msgs:
        rec.extra["reasoning_msgs"] = reasoning_msgs
        rec.extra["reasoning_chars_total"] = reasoning_chars_total
        rec.extra["reasoning_chars_max"] = reasoning_chars_max
        rec.extra["reasoning_ratio"] = round(reasoning_chars_total / max(output_chars_total, 1), 2)
    if assistant_errors:
        rec.extra["assistant_errors"] = assistant_errors
    if pending:
        rec.extra["tool_calls_unfinished"] = pending
    rec.extra["assistant_msgs_by_turn"] = {str(k): v for k, v in per_turn_msgs.items()}
    return rec


# ---------------------------------------------------------------- public entry

def iter_sessions(root: str = DEFAULT_ROOT, since: Optional[datetime] = None,
                  state: Optional[dict] = None) -> Iterator[SessionRecord]:
    """Yield one SessionRecord per `session` row (newest activity first). Read-only."""
    from .core import record_from_dict, cache_record_ok  # local import: keep reader importable standalone

    db = resolve_db(root)
    db_path = str(db)
    conn, how = open_ro(db)
    try:
        scols = _columns(conn, "session")
        if "id" not in scols:
            return
        # activity stamp per session = max(session.time_updated, max(message.time_updated))
        rows = conn.execute(
            "select s.*, coalesce((select max(m.time_updated) from message m where m.session_id = s.id), 0)"
            " as _msg_updated from session s order by s.time_updated desc").fetchall()
        since_ms = int(since.timestamp() * 1000) if since else None
        for srow in rows:
            sid = str(srow["id"])
            activity = max(_ms(srow["time_updated"]), _ms(srow["_msg_updated"]))
            if since_ms is not None and activity and activity < since_ms:
                continue
            key = f"{db_path}#{sid}"
            cached = state.get(key) if isinstance(state, dict) else None
            stamp = cached.get("time_updated", cached.get("mtime")) if isinstance(cached, dict) else None
            if stamp == activity and cache_record_ok(cached.get("record")):
                rec = record_from_dict(cached["record"])
                rec.extra["cached"] = True
                yield rec
                continue
            try:
                rec = parse_session(conn, srow, db_path, scols)
            except Exception as e:  # one bad session must not kill the pass
                rec = SessionRecord(harness="opencode", session_id=sid, path=key,
                                    extra={"parse_error": f"{type(e).__name__}: {e}"[:200]})
            rec.extra["db_open"] = how
            if isinstance(state, dict):
                # "mtime" duplicates the stamp so the CLI's generic {"mtime": ...} convention stores the
                # analyzed record next to it (that is what makes the replay path above fire next run).
                state[key] = {"mtime": activity, "time_updated": activity}
            yield rec
    finally:
        conn.close()


__all__ = ["iter_sessions", "parse_session", "open_ro", "resolve_db", "args_hash", "DEFAULT_ROOT"]
