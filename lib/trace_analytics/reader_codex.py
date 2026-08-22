"""trace_analytics.reader_codex — Codex CLI rollouts (2026-08-22).

Root: ~/.codex/sessions/ — `YYYY/MM/DD/rollout-<ts>-<uuid>.jsonl`, one JSON object per line:
  {"timestamp": ISO, "type": <kind>, "payload": {...}}
kinds seen on host1 (25 files, 2026-04 → 2026-08-22):
  session_meta        payload.{id|session_id, cwd, cli_version, originator, git}
  turn_context        per-turn cwd / sandbox policy
  event_msg           payload.type in {user_message(message), agent_message, task_started, task_complete,
                      token_count(info.last_token_usage / total_token_usage), exec_command_end(call_id, exit_code),
                      patch_apply_end(call_id, success), context_compacted, turn_aborted, …}
  response_item       payload.type in {message(role user|assistant|developer, content[...]), reasoning,
                      function_call(name, arguments JSON-string, call_id), function_call_output(call_id, output),
                      custom_tool_call(name, input, call_id), custom_tool_call_output, web_search_call,
                      tool_search_call, image_generation_call, local_shell_call}
  compacted / world_state  ignored

Mapping: turn = event_msg.user_message (preferred; if a file has none, response_item message role=user whose
text is not Codex boilerplate). Assistant message = response_item message role=assistant. Tool call =
function_call / custom_tool_call / web_search_call / tool_search_call / image_generation_call / local_shell_call.
Tool error = exec_command_end.exit_code != 0, patch_apply_end.success == false, or a *_call_output whose
first 300 chars say `exited with code N` / `exit code N` (N != 0) or start with "Error". Tokens:
max_input_tokens = max(last_token_usage.input_tokens); total_output_tokens = max(total_token_usage.output_tokens).
Gaps: no per-call duration; errors inside MCP tool outputs are not detected (ok=None); sub-agents not modelled.
Tool OUTPUT is never copied. State: same convention as reader_claude (`{"mtime", "record"}`).
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Iterator, Optional

from .model import SessionRecord, ToolCall
from .redact import redact_prompt
from .reader_claude import args_hash, _parse_ts

DEFAULT_ROOT = os.path.expanduser("~/.codex/sessions")

_CALL_TYPES = {
    "function_call": "name",
    "custom_tool_call": "name",
    "web_search_call": None,
    "tool_search_call": None,
    "image_generation_call": None,
    "local_shell_call": None,
}
_OUTPUT_TYPES = ("function_call_output", "custom_tool_call_output", "tool_search_output")
_EXIT_RX = re.compile(r"(?:exited with code|exit code|Process exited with code)[:\s]+(-?\d+)", re.I)
_BOILERPLATE_PREFIXES = ("<recommended_plugins>", "# AGENTS.md instructions", "<environment_context>",
                         "<permissions instructions>", "<skills_instructions>", "<apps_instructions>",
                         "<collaboration_mode>", "<turn_aborted>", "<codex_internal_context",
                         "# Files mentioned by the user:")


def _output_text(out) -> str:
    if isinstance(out, str):
        return out
    if isinstance(out, list):
        return "\n".join(str(b.get("text", "")) for b in out if isinstance(b, dict))
    if isinstance(out, dict):
        return str(out.get("text") or out.get("output") or "")
    return ""


def _output_is_error(out) -> Optional[bool]:
    head = _output_text(out)[:300]
    if not head:
        return None
    m = _EXIT_RX.search(head)
    if m:
        try:
            return int(m.group(1)) != 0
        except ValueError:
            return None
    hs = head.lstrip()
    if hs.startswith(("Error", "error:", "ERROR", "Traceback")):
        return True
    return None


def _user_text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for b in content:
            if isinstance(b, dict) and b.get("type") in ("input_text", "text", "output_text"):
                t = str(b.get("text", ""))
                if t.lstrip().startswith(_BOILERPLATE_PREFIXES):
                    continue
                parts.append(t)
        return "\n".join(parts)
    return ""


def parse_file(path: Path) -> SessionRecord:
    rec = SessionRecord(harness="codex", session_id=path.stem, path=str(path))
    turn = 0
    first_ts: Optional[str] = None
    last_ts: Optional[str] = None
    by_call: dict[str, ToolCall] = {}
    per_turn_msgs: dict[int, int] = {}
    max_in = 0
    out_tokens = 0
    cwd = ""
    session_id = ""
    n_lines = bad = 0
    # A user prompt shows up twice: response_item message(role=user) and, a few ms later, event_msg
    # user_message. Either may be missing in older files, so pair them: an item opens a turn, the next
    # event closes the pairing; an event with no open item opens a turn itself.
    item_open = False
    compactions = 0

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
            ts = o.get("timestamp")
            p = o.get("payload") or {}
            if ts:
                last_ts = ts
                if first_ts is None:
                    first_ts = ts
            if t == "session_meta":
                session_id = p.get("id") or p.get("session_id") or session_id
                cwd = p.get("cwd") or cwd
                for k in ("cli_version", "originator", "source", "model_provider"):
                    if p.get(k):
                        rec.extra[k] = p[k]
                continue
            if t == "turn_context":
                if not cwd and p.get("cwd"):
                    cwd = p["cwd"]
                continue
            if t == "compacted":
                compactions += 1
                continue
            if t == "event_msg":
                pt = p.get("type")
                if pt == "user_message":
                    if item_open:
                        item_open = False
                    else:
                        turn += 1
                    if not rec.first_prompt:
                        rec.first_prompt = redact_prompt(str(p.get("message") or ""))
                elif pt == "token_count":
                    info = p.get("info") or {}
                    last = info.get("last_token_usage") or {}
                    tot = info.get("total_token_usage") or {}
                    max_in = max(max_in, int(last.get("input_tokens") or 0))
                    out_tokens = max(out_tokens, int(tot.get("output_tokens") or 0))
                elif pt == "exec_command_end":
                    tc = by_call.get(str(p.get("call_id")))
                    if tc is not None and p.get("exit_code") is not None:
                        err = int(p.get("exit_code") or 0) != 0
                        if err and tc.ok is not False:
                            rec.tool_errors += 1
                        tc.ok = (not err) if tc.ok is None else (tc.ok and not err)
                elif pt == "patch_apply_end":
                    tc = by_call.get(str(p.get("call_id")))
                    if tc is not None and p.get("success") is False and tc.ok is not False:
                        rec.tool_errors += 1
                        tc.ok = False
                elif pt == "context_compacted":
                    compactions += 1
                continue
            if t != "response_item":
                continue
            pt = p.get("type")
            if pt == "message":
                role = p.get("role")
                if role == "assistant":
                    rec.assistant_msgs += 1
                    tk = max(turn, 1)
                    per_turn_msgs[tk] = per_turn_msgs.get(tk, 0) + 1
                elif role == "user":
                    txt = _user_text(p.get("content")).strip()
                    if txt:
                        turn += 1
                        item_open = True
                        if not rec.first_prompt:
                            rec.first_prompt = redact_prompt(txt)
                continue
            if pt in _CALL_TYPES:
                name_key = _CALL_TYPES[pt]
                name = str(p.get(name_key) or pt.replace("_call", "")) if name_key else pt.replace("_call", "")
                raw_args = p.get("arguments", p.get("input", p.get("action", p.get("queries"))))
                if isinstance(raw_args, str):
                    try:
                        raw_args = json.loads(raw_args)
                    except Exception:
                        pass
                tc = ToolCall(name=name, args_hash=args_hash(raw_args), turn=max(turn, 1), ok=None, ts=ts)
                rec.tool_calls.append(tc)
                cid = p.get("call_id") or p.get("id")
                if cid:
                    by_call[str(cid)] = tc
                continue
            if pt in _OUTPUT_TYPES:
                tc = by_call.get(str(p.get("call_id")))
                if tc is not None:
                    err = _output_is_error(p.get("output"))
                    if err is True and tc.ok is not False:
                        rec.tool_errors += 1
                        tc.ok = False
                    elif err is False and tc.ok is None:
                        tc.ok = True
                continue

    rec.turns = turn
    rec.steps = rec.assistant_msgs + len(rec.tool_calls)
    rec.project = cwd
    rec.session_id = session_id or path.stem
    rec.started, rec.ended = first_ts, last_ts
    a, b = _parse_ts(first_ts), _parse_ts(last_ts)
    if a and b:
        rec.wall_s = max(0.0, (b - a).total_seconds())
    rec.max_input_tokens = max_in or None
    rec.total_output_tokens = out_tokens or None
    rec.extra["assistant_msgs_by_turn"] = {str(k): v for k, v in per_turn_msgs.items()}
    rec.extra["lines"] = n_lines
    if compactions:
        rec.extra["compactions"] = compactions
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
            if fn.startswith("rollout-") and fn.endswith(".jsonl"):
                yield Path(dirpath) / fn


def iter_sessions(root: str = DEFAULT_ROOT, since: Optional[datetime] = None,
                  state: Optional[dict] = None) -> Iterator[SessionRecord]:
    from .core import record_from_dict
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
        if isinstance(cached, dict) and cached.get("mtime") == st.st_mtime and isinstance(cached.get("record"), dict):
            rec = record_from_dict(cached["record"])
            rec.extra["cached"] = True
            yield rec
            continue
        try:
            rec = parse_file(p)
        except Exception as e:
            rec = SessionRecord(harness="codex", session_id=p.stem, path=key,
                                extra={"parse_error": f"{type(e).__name__}: {e}"[:200]})
        if isinstance(state, dict):
            state[key] = {"mtime": st.st_mtime}
        yield rec


__all__ = ["iter_sessions", "parse_file", "DEFAULT_ROOT"]
