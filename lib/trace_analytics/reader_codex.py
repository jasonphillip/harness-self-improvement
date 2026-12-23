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

Shell-wrapper sub-names (2026-08-22): `exec` (custom_tool_call, JS wrapper `const r = await tools.exec_command({cmd:"…"})`),
`exec_command`/`shell` (function_call, JSON `{"cmd"|"command"|"argv": …}`) and `local_shell_call` (`action.command[]`)
hide the real command behind one histogram bucket. tool_subname() derives `exec:<first-token>` (e.g. `exec:git`,
`exec:python3`, `exec:rg`; leading VAR=… assignments and `bash -lc` unwrapped, path basename'd) — for the JS wrapper
calling a non-shell tool, `exec:<inner-tool>` (e.g. `exec:web__run`, `exec:apply_patch`), else `exec:js`. The raw
names stay in `extra.raw_tool_names` ({raw: n}) and args_hash is still the hash of the raw arguments.
"""
from __future__ import annotations

import json
import os
import re
import shlex
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Iterator, Optional

from .model import SessionRecord, ToolCall
from .redact import redact_prompt
from .reader_claude import args_hash, _parse_ts, result_signature
from .trace_sources import iter_codex_paths, open_jsonl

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
# Tool names whose arguments carry the real shell command (JSON dict or JS wrapper string).
_SHELL_WRAPPERS = {"exec", "shell", "exec_command", "shell_command", "local_shell", "container.exec"}
_SHELL_INNER = {"exec_command", "shell", "shell_command", "exec", "local_shell"}
_JS_TOOL_RX = re.compile(r"\btools\.([A-Za-z0-9_]+)\s*\(")
# cmd:"…" | "cmd":"…" | command:'…' | cmd:`…` | command:["first", …]  (JS/JSON literal, first string only)
_JS_CMD_RX = re.compile(
    r"""\b(?:cmd|command|argv)["']?\s*:\s*(?:"((?:[^"\\]|\\.)*)"|'((?:[^'\\]|\\.)*)'|`((?:[^`\\]|\\.)*)`"""
    r"""|\[\s*(?:"((?:[^"\\]|\\.)*)"|'((?:[^'\\]|\\.)*)'))""", re.S)
_ENV_ASSIGN_RX = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_BOILERPLATE_PREFIXES = ("<recommended_plugins>", "# AGENTS.md instructions", "<environment_context>",
                         "<permissions instructions>", "<skills_instructions>", "<apps_instructions>",
                         "<collaboration_mode>", "<turn_aborted>", "<codex_internal_context",
                         "# Files mentioned by the user:")


def _first_token(cmd: str, depth: int = 0) -> str:
    """First command word of a shell string: skips leading VAR=… assignments, unwraps `bash -lc "…"`/`sh -c`,
    reduces a path to its basename. '' if nothing usable."""
    s = (cmd or "").strip()
    if not s:
        return ""
    try:
        toks = shlex.split(s, posix=True)
    except ValueError:
        toks = s.split()
    while toks and _ENV_ASSIGN_RX.match(toks[0]):
        toks.pop(0)
    if not toks:
        return ""
    if depth < 2 and len(toks) >= 3 and toks[0] in ("bash", "sh", "zsh", "dash") and toks[1] in ("-c", "-lc", "-ec", "-lec"):
        inner = _first_token(toks[2], depth + 1)
        if inner:
            return inner
    tok = toks[0].strip("\"'`")
    if "/" in tok:
        tok = tok.rstrip("/").rsplit("/", 1)[-1]
    return tok[:40]


def _js_unescape(s: str) -> str:
    try:
        return json.loads('"' + s + '"')
    except Exception:
        return s.replace("\\\"", '"').replace("\\n", "\n")


def tool_subname(name: str, raw_args) -> str:
    """Histogram name for a call: `exec:<first-token>` for shell wrappers, otherwise `name` unchanged."""
    if name not in _SHELL_WRAPPERS:
        return name
    cmd = None
    if isinstance(raw_args, dict):
        for k in ("cmd", "command", "argv", "script"):
            v = raw_args.get(k)
            if isinstance(v, list) and v:
                v = " ".join(str(x) for x in v)
            if isinstance(v, str) and v.strip():
                cmd = v
                break
    elif isinstance(raw_args, list) and raw_args:
        cmd = " ".join(str(x) for x in raw_args)
    elif isinstance(raw_args, str):
        js = raw_args
        if not js.strip():
            return "exec:?"
        m = _JS_TOOL_RX.search(js)
        inner = m.group(1) if m else None
        if inner and inner not in _SHELL_INNER:
            return f"exec:{inner[:40]}"
        mc = _JS_CMD_RX.search(js)
        if mc:
            cmd = _js_unescape(next(g for g in mc.groups() if g is not None))
        elif inner is None:
            return "exec:js"
    tok = _first_token(cmd) if cmd else ""
    return f"exec:{tok}" if tok else "exec:?"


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
    raw_names: Counter = Counter()

    completed_errors: set[str] = set()
    with open_jsonl(path) as fh:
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
                if pt == "item_completed":
                    item = p.get("item") or {}
                    if isinstance(item, dict) and item.get("type") in {"CommandExecution", "FileChange"} and item.get("status") == "failed":
                        item_id = str(item.get("id") or f"line{n_lines}")
                        if item_id not in completed_errors:
                            completed_errors.add(item_id)
                            rec.tool_errors += 1
                            if rec.tool_calls:
                                rec.tool_calls[-1].ok = False
                                rec.tool_calls[-1].is_error_result = True
                    continue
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
                        tc.is_error_result = tc.is_error_result or err
                elif pt == "patch_apply_end":
                    tc = by_call.get(str(p.get("call_id")))
                    if tc is not None and p.get("success") is False and tc.ok is not False:
                        rec.tool_errors += 1
                        tc.ok = False
                        tc.is_error_result = True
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
                sub = tool_subname(name, raw_args)
                if sub != name:
                    raw_names[name] += 1
                    name = sub
                tc = ToolCall(name=name, args_hash=args_hash(raw_args), turn=max(turn, 1), ok=None, ts=ts)
                rec.tool_calls.append(tc)
                cid = p.get("call_id") or p.get("id")
                if cid:
                    by_call[str(cid)] = tc
                continue
            if pt in _OUTPUT_TYPES:
                tc = by_call.get(str(p.get("call_id")))
                if tc is not None:
                    tc.result_sig = result_signature(_output_text(p.get("output")))
                    err = _output_is_error(p.get("output"))
                    if err is True and tc.ok is not False:
                        rec.tool_errors += 1
                        tc.ok = False
                        tc.is_error_result = True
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
    if raw_names:
        rec.extra["raw_tool_names"] = dict(raw_names)
    if bad:
        rec.extra["bad_lines"] = bad
    rec.extra["size_bytes"] = path.stat().st_size
    return rec


def iter_files(root: str) -> Iterator[Path]:
    rootp = Path(os.path.expanduser(root))
    if rootp.is_file():
        yield rootp
        return
    yield from iter_codex_paths([rootp])


def iter_sessions(root: str = DEFAULT_ROOT, since: Optional[datetime] = None,
                  state: Optional[dict] = None) -> Iterator[SessionRecord]:
    from .core import record_from_dict, cache_record_ok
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
        except Exception as e:
            rec = SessionRecord(harness="codex", session_id=p.stem, path=key,
                                extra={"parse_error": f"{type(e).__name__}: {e}"[:200]})
        if isinstance(state, dict):
            state[key] = {"mtime": st.st_mtime}
        yield rec


__all__ = ["iter_sessions", "parse_file", "tool_subname", "DEFAULT_ROOT"]
