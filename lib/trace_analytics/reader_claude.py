"""trace_analytics.reader_claude — Claude Code CLI JSONL traces (2026-08-22).

Root: ~/.claude/projects/ — layout `<project-slug>/<session>.jsonl`, plus
`<project-slug>/<session>/subagents/**/agent-*.jsonl` and `…/subagents/workflows/wf_*/agent-*.jsonl`
(both → subagent=True). A --root may also point at ONE project dir.

Line shape (verified on host1 files from 2026-07 → 2026-08-22): one JSON object per line; top-level
`type` in {user, assistant, system, attachment, summary, mode, file-history-snapshot, …}; `message.role`,
`message.content` = str | [blocks: text | tool_use(id,name,input) | tool_result(tool_use_id,is_error) | thinking | image];
`message.usage` on assistant lines (input_tokens, cache_read_input_tokens, cache_creation_input_tokens,
output_tokens). One assistant *message* (message.id) is split over several lines (thinking / text / tool_use),
so assistant_msgs counts distinct message.id. `timestamp`, `cwd`, `sessionId`, `isSidechain`, `isMeta`,
`toolUseResult` on tool-result user lines.

Turn = user line that is a real prompt: not isMeta, not a tool_result line, not a local-command echo
(`<local-command-caveat>`, `<local-command-stdout>`, `<bash-input>`…), not a builtin slash command
(`<command-name>/clear</command-name>` …), non-empty after stripping <system-reminder> blocks, and not a
sidechain line inside a main-session file (old-format inline subagents).

Streaming: tool results are parsed to compute bounded result signatures. Tool OUTPUT is never copied into records.
State: `state[path] = {"mtime": float, "record": <to_dict + derived>}` — unchanged files are replayed from
the cached record (extra.cached=True) and never re-read.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator, Optional

from .model import SessionRecord, ToolCall
from .redact import redact_prompt
from .privacy import private_markers

DEFAULT_ROOT = os.path.expanduser("~/.claude/projects")
DEFAULT_ROOTS = (DEFAULT_ROOT,
                 os.path.expanduser("~/.corpus/claude-history/raw_jsonl/laptop"),
                 os.path.expanduser("~/.corpus/claude-history/raw_jsonl/winhost"))

_TS_RX = re.compile(r'"timestamp":"([^"]+)"')
_SYSREM_RX = re.compile(r"<system-reminder>[\s\S]*?</system-reminder>", re.I)
_CMD_NAME_RX = re.compile(r"<command-name>\s*/?([^<\s]+)\s*</command-name>")
_CMD_ARGS_RX = re.compile(r"<command-args>([\s\S]*?)</command-args>")
_CMD_MSG_RX = re.compile(r"<command-message>([\s\S]*?)</command-message>")
_CORRECTION_RX = re.compile(r"\b(?:no[,.:;!]|not what i asked|wr(?:ong|nog)\b|i said\b|stop\b|undo\b|revert\b|that['’]?s not\b|you didn['’]?t\b|ag(?:ain|ian)\b)", re.I)
_DENIAL_RX = re.compile(r"doesn['’]?t want to proceed|\b(?:permission denied|permission rejection|user denied|denied by user|hook blocked|blocked by hook)\b", re.I)
_GENERIC_DENIAL_RX = re.compile(r"\bdenied\b", re.I)
_DONE_RX = re.compile(r"verified_done_gate.{0,100}\b(?:passed|pass|success)\b", re.I | re.S)
_INTERRUPT = "[Request interrupted by user"
_ERROR_TOKEN_RX = re.compile(
    r"Traceback|\bError\b|error:|denied|not found|No such|failed|FAILED|Permission|exit code 12[6-8]|command not found|Blocked",
    re.I,
)


def result_signature(text: str) -> str:
    """Fingerprint bounded result sections without retaining tool output."""
    sample = text[:1500] + str(len(text)) + text[-300:]
    return hashlib.sha256(sample.encode("utf-8", "replace")).hexdigest()


def bash_error_result(text: str) -> bool:
    return bool(_ERROR_TOKEN_RX.search(text))

# Local/builtin slash commands are not model turns.
BUILTIN_COMMANDS = {
    "clear", "compact", "exit", "quit", "help", "config", "cost", "status", "model", "resume", "login",
    "logout", "doctor", "bug", "memory", "init", "mcp", "permissions", "terminal-setup", "vim", "theme",
    "hooks", "agents", "plugins", "context", "release-notes", "export", "rename", "usage", "stats",
    "add-dir", "upgrade", "fast", "output-style", "privacy-settings", "statusline", "approved-tools",
    "pr-comments", "review", "security-review", "todos", "tasks", "rewind", "settings",
}
_NON_PROMPT_PREFIXES = (
    "<local-command-caveat>", "<local-command-stdout>", "<local-command-stderr>",
    "<bash-input>", "<bash-stdout>", "<bash-stderr>", "<user-memory-input>",
)


def args_hash(inp) -> str:
    try:
        s = json.dumps(inp if inp is not None else {}, sort_keys=True, separators=(",", ":"), default=str)
    except Exception:
        s = repr(inp)
    return hashlib.sha1(s.encode("utf-8", "replace")).hexdigest()


def _parse_ts(s: Optional[str]) -> Optional[datetime]:
    if not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None


def _is_subagent_path(p: Path) -> bool:
    parts = p.parts
    return "subagents" in parts or "workflows" in parts or p.name.startswith("agent-")


def _prompt_text(content) -> str:
    """Text of a user content payload (str or list of blocks); '' if only non-text blocks."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for b in content:
            if isinstance(b, dict) and b.get("type") == "text":
                parts.append(str(b.get("text", "")))
        return "\n".join(parts)
    return ""


def classify_user_text(text: str) -> Optional[str]:
    """Return the prompt text if this user text is a real turn, else None."""
    t = (text or "").strip()
    if not t:
        return None
    if t.startswith(_NON_PROMPT_PREFIXES):
        return None
    if t.startswith("<command-name>"):
        m = _CMD_NAME_RX.search(t)
        name = (m.group(1) if m else "").strip()
        if not name or name.split(":")[0] in BUILTIN_COMMANDS:
            return None
        a = _CMD_ARGS_RX.search(t)
        args = (a.group(1).strip() if a else "")
        return f"/{name} {args}".strip()
    stripped = _SYSREM_RX.sub("", t).strip()
    if not stripped:
        return None
    if stripped.startswith(_NON_PROMPT_PREFIXES):
        return None
    return stripped


def _usage_input(u: dict) -> int:
    return int(u.get("input_tokens") or 0) + int(u.get("cache_read_input_tokens") or 0) + \
        int(u.get("cache_creation_input_tokens") or 0)


def is_correction_prefilter(text: str) -> bool:
    return bool(_CORRECTION_RX.search(text)) and not bool(re.fullmatch(r"\s*no[.!]?\s*(?:thanks)?\s*", text, re.I))


def _eligible(path: Path, subagent: bool = False) -> bool:
    markers = private_markers()
    return not subagent and not any(marker in part.lower() for part in path.parts for marker in markers)


def collect_correction_hits(path: Path) -> list[dict]:
    """Collect bounded, redacted windows only when judging or sampling."""
    if not _eligible(path, _is_subagent_path(path)):
        return []
    previous = ""
    hits = []
    with path.open(encoding="utf-8", errors="replace") as fh:
        for line in fh:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if row.get("isSidechain") or row.get("isMeta"):
                continue
            content = (row.get("message") or {}).get("content")
            if row.get("type") == "assistant":
                text = _prompt_text(content)
                if text:
                    previous = text[-200:]
            elif row.get("type") == "user" and "toolUseResult" not in row:
                if isinstance(content, list) and any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content):
                    continue
                text = classify_user_text(_prompt_text(content))
                if text and is_correction_prefilter(text):
                    window = redact_prompt(previous[-200:], limit=200, emails=True) + "\n" + redact_prompt(text[:200], limit=200, emails=True)
                    hits.append({"state": window[:400]})
    return hits


def parse_file(path: Path, subagent: Optional[bool] = None) -> SessionRecord:
    """Stream one JSONL file into a SessionRecord (no derived fields)."""
    if subagent is None:
        subagent = _is_subagent_path(path)
    rec = SessionRecord(harness="claude", session_id=path.stem, path=str(path), subagent=subagent)
    turn = 0
    first_ts: Optional[str] = None
    last_ts: Optional[str] = None
    seen_msg: set[str] = set()
    usage_by_id: dict[str, tuple[int, int, int]] = {}
    by_id: dict[str, ToolCall] = {}
    per_turn_msgs: dict[int, int] = {}
    max_in = 0
    out_tokens = 0
    cwd = ""
    session_id = ""
    agent_id = ""
    n_tool_result_lines = 0
    n_lines = 0
    bad = 0
    interrupted = denied = corrected_prefilter = noncached_input = 0
    permission_mode = None
    verified_done = reverted = False
    edited_paths: set[str] = set()

    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            n_lines += 1
            if len(line) < 2:
                continue
            try:
                o = json.loads(line)
            except Exception:
                bad += 1
                continue
            if not isinstance(o, dict):
                continue
            t = o.get("type")
            if permission_mode is None:
                mode = o.get("permissionMode")
                if not mode and isinstance(o.get("permission"), dict):
                    mode = o["permission"].get("mode")
                if isinstance(mode, str) and mode:
                    permission_mode = mode
            ts = o.get("timestamp")
            if ts:
                last_ts = ts
            if not cwd and o.get("cwd"):
                cwd = o["cwd"]
            if not session_id and o.get("sessionId"):
                session_id = o["sessionId"]
            if not agent_id and o.get("agentId"):
                agent_id = o["agentId"]
            if t not in ("user", "assistant"):
                if t == "system" and _DONE_RX.search(str(o.get("content", ""))[:1000]):
                    verified_done = True
                continue
            if first_ts is None and ts:
                first_ts = ts
            msg = o.get("message") or {}
            content = msg.get("content")

            if t == "assistant":
                mid = msg.get("id") or o.get("uuid") or f"line{n_lines}"
                if mid not in seen_msg:
                    seen_msg.add(mid)
                    rec.assistant_msgs += 1
                    tk = max(turn, 1)
                    per_turn_msgs[tk] = per_turn_msgs.get(tk, 0) + 1
                u = msg.get("usage") or {}
                if u:
                    current = (int(u.get("input_tokens") or 0), int(u.get("output_tokens") or 0), _usage_input(u))
                    old = usage_by_id.get(mid, (0, 0, 0))
                    usage_by_id[mid] = tuple(max(a, b) for a, b in zip(old, current))
                if isinstance(content, list):
                    for b in content:
                        if isinstance(b, dict) and b.get("type") == "tool_use":
                            inp = b.get("input") or {}
                            if isinstance(inp, dict):
                                if b.get("name") in {"Edit", "Write", "MultiEdit", "NotebookEdit"}:
                                    edited_paths.add(str(inp.get("file_path") or inp.get("notebook_path") or ""))
                                if b.get("name") in {"Bash", "bash"}:
                                    cmd = str(inp.get("command") or "")
                                    if re.search(r"\bgit\s+(?:revert|checkout\s+--|restore\b)", cmd) and any(p and p in cmd for p in edited_paths):
                                        reverted = True
                            tc = ToolCall(name=str(b.get("name") or "?"), args_hash=args_hash(b.get("input")),
                                          turn=max(turn, 1), ok=None, ts=ts)
                            rec.tool_calls.append(tc)
                            tid = b.get("id")
                            if tid:
                                by_id[str(tid)] = tc
                continue

            # ---- user line
            is_tool_result = False
            if isinstance(content, list):
                for b in content:
                    if isinstance(b, dict) and b.get("type") == "tool_result":
                        is_tool_result = True
                        result_text = _prompt_text(b.get("content"))
                        if _DENIAL_RX.search(result_text) or (b.get("is_error") and _GENERIC_DENIAL_RX.search(result_text)):
                            denied += 1
                        if _DONE_RX.search(result_text):
                            verified_done = True
                        tc = by_id.get(str(b.get("tool_use_id")))
                        err = bool(b.get("is_error"))
                        if tc is not None and tc.name in {"Bash", "bash"} and err:
                            err = bash_error_result(result_text)
                        if tc is not None:
                            tc.is_error_result = bool(b.get("is_error"))
                            tc.result_sig = result_signature(result_text)
                            if err and tc.ok is not False:
                                rec.tool_errors += 1
                            tc.ok = (not err) if tc.ok is None else (tc.ok and not err)
                        elif err:
                            rec.tool_errors += 1
            if is_tool_result or "toolUseResult" in o:
                n_tool_result_lines += 1
                continue
            if o.get("isMeta"):
                continue
            if o.get("isSidechain") and not subagent:
                continue
            text = classify_user_text(_prompt_text(content))
            if text is None:
                continue
            interrupted += text.count(_INTERRUPT)
            if _eligible(path, subagent) and is_correction_prefilter(text):
                corrected_prefilter += 1
            turn += 1
            if not rec.first_prompt:
                rec.first_prompt = redact_prompt(text)

    rec.turns = turn
    rec.steps = rec.assistant_msgs + len(rec.tool_calls)
    rec.project = cwd
    if subagent:
        rec.session_id = agent_id or path.stem
        rec.extra["parent_session"] = session_id
    else:
        rec.session_id = session_id or path.stem
    rec.started = first_ts
    rec.ended = last_ts
    a, b = _parse_ts(first_ts), _parse_ts(last_ts)
    if a and b:
        rec.wall_s = max(0.0, (b - a).total_seconds())
    noncached_input = sum(row[0] for row in usage_by_id.values())
    out_tokens = sum(row[1] for row in usage_by_id.values())
    max_in = max((row[2] for row in usage_by_id.values()), default=0)
    rec.max_input_tokens = max_in or None
    rec.total_output_tokens = out_tokens or None
    rec.extra.update(interrupted=interrupted, denied=denied, permission_mode=permission_mode,
                     noncached_tokens=noncached_input + out_tokens, corrected_prefilter=corrected_prefilter,
                     verified_done=verified_done, reverted=reverted)
    rec.extra["assistant_msgs_by_turn"] = {str(k): v for k, v in per_turn_msgs.items()}
    rec.extra["tool_result_lines"] = n_tool_result_lines
    rec.extra["lines"] = n_lines
    if bad:
        rec.extra["bad_lines"] = bad
    rec.extra["size_bytes"] = path.stat().st_size
    return rec


def iter_files(root: str) -> Iterator[Path]:
    rootp = Path(os.path.expanduser(root))
    if rootp.is_file():
        yield rootp
        return
    for dirpath, dirnames, filenames in os.walk(rootp):
        dirnames[:] = [d for d in dirnames if not d.startswith(".")]
        for fn in filenames:
            if fn.endswith(".jsonl"):
                yield Path(dirpath) / fn


def iter_sessions(root: str = DEFAULT_ROOT, since: Optional[datetime] = None,
                  state: Optional[dict] = None) -> Iterator[SessionRecord]:
    from .core import record_from_dict, cache_record_ok  # local import: keep reader importable standalone
    since_ts = since.timestamp() if since else None
    for p in iter_files(root):
        try:
            st = p.stat()
        except OSError:
            continue
        if since_ts is not None and st.st_mtime < since_ts:
            continue
        key = str(p)
        cached = state.get(key) if isinstance(state, dict) else None
        if isinstance(cached, dict) and cached.get("mtime") == st.st_mtime and cache_record_ok(cached.get("record")):
            rec = record_from_dict(cached["record"])
            rec.extra["cached"] = True
            yield rec
            continue
        try:
            rec = parse_file(p)
        except Exception as e:  # one bad file must not kill the pass
            rec = SessionRecord(harness="claude", session_id=p.stem, path=key, subagent=_is_subagent_path(p),
                                extra={"parse_error": f"{type(e).__name__}: {e}"[:200]})
        if isinstance(state, dict):
            state[key] = {"mtime": st.st_mtime}
        yield rec


def iter_roots(roots=DEFAULT_ROOTS, since: Optional[datetime] = None,
               state: Optional[dict] = None) -> Iterator[SessionRecord]:
    """Scan roots in priority order. A local main-session copy wins by session ID."""
    seen = set()
    for index, root in enumerate(roots):
        root = os.path.abspath(os.path.expanduser(str(root)))
        if not os.path.exists(root):
            continue
        host = ("laptop" if "laptop" in root or Path(root).name == "mac" else
                "winhost" if Path(root).name == "winhost" else
                "host1" if index == 0 else Path(root).name)
        for rec in iter_sessions(root, since=since, state=state):
            key = (rec.session_id, rec.subagent,
                   rec.extra.get("parent_session") if rec.subagent else None)
            if key in seen:
                continue
            seen.add(key)
            rec.extra["host"] = host
            if rec.project:
                rec.project = Path(rec.project.rstrip("/")).name
            elif rec.path:
                rec.project = Path(rec.path).parent.name.rsplit("-projects-", 1)[-1]
            yield rec


__all__ = ["iter_sessions", "parse_file", "classify_user_text", "args_hash", "DEFAULT_ROOT"]
