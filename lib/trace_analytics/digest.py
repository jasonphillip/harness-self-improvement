"""trace_analytics.digest — sanitized per-session digest for triage (2026-08-22).

Turns ONE Claude Code session JSONL into a small markdown digest that downstream triage
(human session or headless engine) can read safely.

SAFETY CONTRACT — the whole reason this module exists:
- `thinking` / `redacted_thinking` / any reasoning-class block is DROPPED at parse time.
  No reasoning content, in any form, ever reaches the digest (Fable `reasoning_extraction`
  safeguard: reasoning text in a prompt kills the consuming run).
- Tool OUTPUT is dropped. Only a tool_result with `is_error: true` contributes text — the
  error message, redacted, <=160 chars.
- Assistant prose is dropped except the first line of the first text block per assistant
  message, redacted, <=120 chars.
- User prompts are redacted (lib/trace_analytics/redact.py) and cut to <=300 chars.
- Digest is capped at `max_lines` (default 400). The full-session tool histogram lives in
  the header, so truncation never loses aggregate evidence.

`--verify` re-opens the raw trace, shingles every dropped-class string (thinking blocks and
non-error tool outputs), and FAILS (exit 2) if any shingle appears in the digest AND can't be
explained by a whitelisted field (see _verify docstring — two turns sharing a file path or
command across a thinking block and its enacting tool call is expected source overlap, not a
leak). It prints counts only — never content. `--verify` is claude-only (see below).

LOCAL-MODEL CoT (dsh/opencode, 2026-08-22) — a SEPARATE, opt-in path, policy-gated the other way:
the reasoning in dsh (`@deepseek-ai/dsh`) and OpenCode traces is the owner's own local
DeepSeek-V4 (MIT-licensed weights) — analyzing it is allowed and encouraged. The ONLY restriction
is where: that content must never enter an Anthropic-Fable/Claude context. `make_digest_dsh()` /
`make_digest_opencode()` build the SAME kind of sanitized digest (prompts, tool calls, errors —
reasoning dropped by default, exactly like the claude path), but accept `include_reasoning=True`
to ALSO render bounded CoT excerpts (first/last 200 chars per reasoning block, capped at 150
excerpt lines) under a clearly marked `## reasoning (local model — codex/local analysis only)`
section. The CLI enforces the gate: `--include-reasoning` is a hard error for `--format
claude|codex`. A digest WITHOUT `--include-reasoning` still carries the NUMERIC reasoning stats
(`reasoning_msgs`, `reasoning_chars_total`, `reasoning_ratio`) in its header — those are lengths,
never text, and are safe in any context, exactly like `lib/trace_analytics/core.py`'s
REASONING_HEAVY flag. Callers that DO include reasoning content must route it to `codex exec` or
read it locally — never to a Claude/Fable session (see skills/trace-triage/scripts/trace_triage.sh
and docs/trace-analytics.md, "Local-model CoT analytics").

CLI:  python3 -m lib.trace_analytics.digest <trace> <out.md> [--format claude|codex|dsh|opencode]
                                            [--max-lines N] [--verify] [--include-reasoning]
      (--format defaults to claude. opencode's <trace> is 'dbpath#session_id', or pass --session-id.)
"""
from __future__ import annotations

from .core import id8 as _id8

import argparse
import hashlib
import json
import re
import sys
from collections import Counter
from pathlib import Path

from .redact import redact_prompt
from .reader_claude import classify_user_text, _prompt_text, _is_subagent_path
from .privacy import is_private_session, PrivateSessionError

# Block types that are reasoning-class: never read past the type field.
_REASONING_TYPES = {"thinking", "redacted_thinking", "reasoning", "reasoning_content"}
# Key names that must never be copied from any block (incl. `data` — redacted_thinking's
# opaque payload; defense-in-depth for the --verify detector, not load-bearing for _parse,
# which skips the whole block by type before any key is ever read).
_FORBIDDEN_KEYS = {"thinking", "signature", "reasoning", "reasoning_content", "reasoningText", "data"}

_WS = re.compile(r"\s+")


def _one_line(s: str, limit: int) -> str:
    """Redact + collapse to one line + truncate. The only path text takes into a digest."""
    return redact_prompt(s or "", limit=limit)


def _first_line(s: str, limit: int) -> str:
    first = (s or "").strip().split("\n", 1)[0]
    return _one_line(first, limit)


def _args_compact(inp, limit: int = 120) -> str:
    if inp is None:
        return ""
    try:
        s = json.dumps(inp, separators=(",", ":"), ensure_ascii=False, default=str)
    except Exception:
        s = repr(inp)
    return _one_line(s, limit)


def _result_error_text(content, limit: int = 160) -> str:
    """Error text from an is_error tool_result content (str or [blocks])."""
    if isinstance(content, str):
        return _one_line(content, limit)
    if isinstance(content, list):
        parts = []
        for b in content:
            if isinstance(b, dict) and b.get("type") == "text":
                parts.append(str(b.get("text", "")))
        return _one_line(" ".join(parts), limit)
    return ""


class _Call:
    __slots__ = ("name", "args", "ok", "err")

    def __init__(self, name: str, args: str):
        self.name = name
        self.args = args
        self.ok: bool | None = None
        self.err: str = ""


def _parse(path: Path) -> dict:
    """Stream the JSONL into a sanitized turn structure. Only whitelisted fields are copied."""
    turns: list[dict] = []          # {"prompt": str, "entries": [(kind, payload)], "amsgs": int}
    by_id: dict[str, _Call] = {}
    seen_msg: set[str] = set()
    text_done: set[str] = set()
    session_id = ""
    cwd = ""
    first_ts = last_ts = None
    n_calls = 0
    n_errors = 0
    bad = 0

    def turn_slot() -> dict:
        # reader_claude convention: pre-prompt activity belongs to turn 1 (max(turn,1))
        if not turns:
            turns.append({"prompt": "(pre-prompt/context)", "entries": [], "amsgs": 0})
        return turns[-1]

    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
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
            if ts:
                last_ts = ts
            if not cwd and o.get("cwd"):
                cwd = str(o.get("cwd"))
            if not session_id and o.get("sessionId"):
                session_id = str(o.get("sessionId"))
            if t not in ("user", "assistant"):
                continue
            if first_ts is None and ts:
                first_ts = ts
            msg = o.get("message") or {}
            content = msg.get("content")

            if t == "assistant":
                mid = str(msg.get("id") or o.get("uuid") or "")
                if mid and mid not in seen_msg:
                    seen_msg.add(mid)
                    turn_slot()["amsgs"] += 1
                if isinstance(content, list):
                    for b in content:
                        if not isinstance(b, dict):
                            continue
                        bt = b.get("type")
                        if bt in _REASONING_TYPES:
                            continue  # DROPPED — never read the payload
                        if bt == "text" and mid not in text_done:
                            fl = _first_line(str(b.get("text", "")), 120)
                            if fl:
                                text_done.add(mid)
                                turn_slot()["entries"].append(("a", fl))
                        elif bt == "tool_use":
                            call = _Call(str(b.get("name") or "?"), _args_compact(b.get("input")))
                            n_calls += 1
                            turn_slot()["entries"].append(("t", call))
                            tid = b.get("id")
                            if tid:
                                by_id[str(tid)] = call
                continue

            # ---- user line
            is_tool_result = False
            if isinstance(content, list):
                for b in content:
                    if isinstance(b, dict) and b.get("type") == "tool_result":
                        is_tool_result = True
                        call = by_id.get(str(b.get("tool_use_id")))
                        err = bool(b.get("is_error"))
                        if call is not None:
                            if err and call.ok is not False:
                                n_errors += 1
                                call.err = _result_error_text(b.get("content"))
                            call.ok = (not err) if call.ok is None else (call.ok and not err)
                        elif err:
                            n_errors += 1
            if is_tool_result or "toolUseResult" in o:
                continue
            if o.get("isMeta"):
                continue
            text = classify_user_text(_prompt_text(content))
            if text is None:
                continue
            turns.append({"prompt": _one_line(text, 300), "entries": [], "amsgs": 0})

    return {
        "turns": turns, "session_id": session_id or path.stem, "cwd": cwd,
        "started": first_ts, "ended": last_ts, "calls": n_calls, "errors": n_errors, "bad": bad,
    }


def _render(parsed: dict, path: Path, max_lines: int) -> str:
    turns = parsed["turns"]
    hist = Counter()
    err_hist = Counter()
    steps = 0
    for tr in turns:
        steps += tr["amsgs"]
        for kind, p in tr["entries"]:
            if kind == "t":
                steps += 1
                hist[p.name] += 1
                if p.ok is False:
                    err_hist[p.name] += 1

    sha = hashlib.sha256(path.read_bytes()).hexdigest()[:16]
    sid = parsed["session_id"]
    head = [
        "---",
        "harness: claude",
        f"session_id: {sid}",
        f"id8: {_id8(sid)}",
        f"project: {parsed['cwd']}",
        f"started: {parsed['started'] or ''}",
        f"ended: {parsed['ended'] or ''}",
        f"subagent: {str(_is_subagent_path(path)).lower()}",
        f"turns: {len(turns)}",
        f"steps: {steps}",
        f"tool_calls: {parsed['calls']}",
        f"tool_errors: {parsed['errors']}",
        f"source: {path}",
        f"source_sha256: {sha}",
        "sanitizer: trace_analytics.digest v1 — thinking/reasoning blocks and tool outputs dropped at parse time",
        "---",
        "",
        "Tools: " + (", ".join(f"{n}x{c}" for n, c in hist.most_common()) or "(none)"),
        "Errors by tool: " + (", ".join(f"{n}x{c}" for n, c in err_hist.most_common()) or "(none)"),
        "",
    ]

    def call_line(i: int, c: _Call) -> str:
        status = "ok" if c.ok else ("ERR" if c.ok is False else "?")
        s = f"- {i}. {c.name}({c.args}) -> {status}"
        if c.ok is False and c.err:
            s += f" :: {c.err}"
        return s

    def turn_block(k: int, tr: dict, collapse: bool) -> list[str]:
        ncalls = sum(1 for kd, _ in tr["entries"] if kd == "t")
        nerr = sum(1 for kd, p in tr["entries"] if kd == "t" and p.ok is False)
        out = [f"## Turn {k} ({tr['amsgs']} asst msgs, {ncalls} calls, {nerr} errors)",
               f"PROMPT: {tr['prompt']}"]
        i = 0
        entries = tr["entries"]
        j = 0
        while j < len(entries):
            kind, p = entries[j]
            if kind == "a":
                out.append(f'- a: "{p}"')
                j += 1
                continue
            # tool call; optionally collapse a run of consecutive ok-calls to the same tool
            if collapse:
                run = [p]
                jj = j + 1
                while jj < len(entries):
                    k2, p2 = entries[jj]
                    if k2 == "t" and p2.name == p.name and p2.ok is not False and p.ok is not False:
                        run.append(p2)
                        jj += 1
                    else:
                        break
                if len(run) >= 3:
                    i += 1
                    first_i = i
                    i += len(run) - 1
                    out.append(f"- {first_i}-{i}. {p.name} x{len(run)} ok (first: {p.args})")
                    j = jj
                    continue
            i += 1
            out.append(call_line(i, p))
            j += 1
        out.append("")
        return out

    for collapse in (False, True):
        lines = list(head)
        for k, tr in enumerate(turns, 1):
            lines.extend(turn_block(k, tr, collapse))
        if len(lines) <= max_lines:
            return "\n".join(lines) + "\n"

    # Still too long: keep header + as many full turn blocks as fit, then one-line summaries.
    lines = list(head)
    k = 0
    for k, tr in enumerate(turns, 1):
        blk = turn_block(k, tr, True)
        if len(lines) + len(blk) > max_lines - (len(turns) - k) - 2:
            break
        lines.extend(blk)
    for k2 in range(k, len(turns) + 1):
        if k2 < 1 or k2 > len(turns):
            continue
        tr = turns[k2 - 1]
        ncalls = sum(1 for kd, _ in tr["entries"] if kd == "t")
        nerr = sum(1 for kd, p in tr["entries"] if kd == "t" and p.ok is False)
        lines.append(f"## Turn {k2} (SUMMARIZED: {ncalls} calls, {nerr} errors) PROMPT: {tr['prompt'][:80]}")
        if len(lines) >= max_lines - 1:
            break
    lines.append(f"... digest truncated at {max_lines} lines ({len(turns)} turns, {parsed['calls']} calls total; header histogram is complete)")
    return "\n".join(lines[:max_lines]) + "\n"


def _verify(trace: Path, digest_text: str, cwd: str = "", win: int = 48, step: int = 24) -> dict:
    """Prove no dropped-class content leaked into rendered digest text. Returns counts only; never content.

    The digest can ONLY ever contain text copied from whitelisted fields — see _parse/_render:
    user prompt text, an assistant text-block, a tool_use `input`, or an is_error tool_result's
    text. So a raw shingle from forbidden content (thinking/reasoning payloads, non-error tool
    output) only proves a leak if the matching digest text can't ALSO be explained by one of
    those whitelisted fields. Two coding-agent turns routinely share a file path, command, or
    code snippet across a thinking block and the tool_use args that enact it — that's expected
    overlap in the *source*, not a hygiene violation, since the args were always going to be
    rendered. Subtracting `allowed` shingles (built from the same whitelisted fields _render
    draws from) before counting hits removes exactly that class of false positive while leaving
    a genuine leak (forbidden text reaching the digest via anything other than a whitelisted
    field) detectable.
    """
    # Newlines are HARD boundaries, not collapsible whitespace: every field _render ever writes
    # is already single-line (via _one_line/_first_line), so no legitimate field spans a digest
    # newline. Collapsing `\s+` (which matches \n) across the whole text would let a window span
    # from the tail of one line into the head of the next, joining two independently-legitimate
    # lines into a string that can coincidentally match unrelated forbidden content — a real
    # false-positive class this line-wise join eliminates.
    norm_digest = "\x00".join(_WS.sub(" ", ln) for ln in digest_text.split("\n"))
    forbidden: set[str] = set()
    allowed_parts: list[str] = []
    n_thinking = 0
    n_outputs = 0
    # Build `allowed` with the SAME transforms _render uses (redact + compact-json), just
    # with a generous cap instead of the real 120/300/160-char render limits — the actual
    # digest is already truncated far below this, so over-covering here is safe (it can only
    # suppress a false positive, never hide a true one: the hit gate below still requires the
    # shingle to literally appear in `norm_digest`, which the render truncation already bounds).
    # `allowed` is checked by SUBSTRING containment against one joined blob, not by shingle-set
    # equality — two different source strings sharing a run >= win chars will very rarely tile
    # it at the same stride offset, so set-equality between independently-strided shingles
    # under-cancels; substring containment is alignment-independent, same as the hit test below.
    _CAP = 20_000
    # The digest HEADER also carries two literal metadata strings, not shingled content: the
    # session cwd (`project:`) and the trace's own absolute path (`source:`). Coding-agent
    # traces routinely reference their own project dir or transcript path in a thinking block
    # or a tool output (e.g. a `find ~/.claude/projects -name "*.jsonl"` listing) — that's the
    # same legitimate-overlap class as tool args, just via the header instead of a turn block.
    if cwd:
        allowed_parts.append(_one_line(cwd, _CAP))
    allowed_parts.append(_one_line(str(trace), _CAP))
    # Pure render boilerplate (literal template text _render always emits, independent of trace
    # content — see the "sanitizer:" head line) can never itself be a leak; the >=win-char ones
    # are worth listing explicitly since they could otherwise register as an unexplained hit.
    allowed_parts.append("sanitizer: trace_analytics.digest v1 — thinking/reasoning blocks and tool outputs dropped at parse time")

    def shingle(dst: set[str], s) -> None:
        s = _WS.sub(" ", str(s or ""))
        if len(s) < win:
            return
        for i in range(0, len(s) - win + 1, step):
            dst.add(s[i:i + win])

    def result_text(content) -> str:
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            return " ".join(str(x.get("text", "")) for x in content if isinstance(x, dict) and x.get("type") == "text")
        return ""

    with open(trace, "r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            try:
                o = json.loads(line)
            except Exception:
                continue
            if not isinstance(o, dict):
                continue
            content = ((o.get("message") or {}).get("content"))
            if isinstance(content, str):
                allowed_parts.append(_one_line(content, _CAP))  # plain-string user turn — whitelisted field
            if not isinstance(content, list):
                continue
            for b in content:
                if not isinstance(b, dict):
                    continue
                bt = b.get("type")
                if bt in _REASONING_TYPES:
                    n_thinking += 1
                    for kk in _FORBIDDEN_KEYS:
                        if kk in b:
                            shingle(forbidden, b.get(kk))  # RAW payload — redaction must not be relied on to hide this
                elif bt == "text":
                    allowed_parts.append(_one_line(str(b.get("text", "")), _CAP))  # assistant text block — whitelisted class
                elif bt == "tool_use":
                    allowed_parts.append(_args_compact(b.get("input"), limit=_CAP))  # exact render-path transform
                elif bt == "tool_result":
                    if b.get("is_error"):
                        allowed_parts.append(_result_error_text(b.get("content"), limit=_CAP))  # whitelisted, rendered
                    else:
                        n_outputs += 1
                        shingle(forbidden, result_text(b.get("content")))

    # "\x00"-joined so a forbidden shingle can't spuriously match text spanning two entries.
    allowed_text = _WS.sub(" ", "\x00".join(allowed_parts))
    hit_candidates = [s for s in forbidden if s in norm_digest]
    hits = sum(1 for s in hit_candidates if s not in allowed_text)
    return {"forbidden_shingles": len(forbidden), "hits": hits,
            "thinking_blocks": n_thinking, "tool_outputs": n_outputs, "ok": hits == 0}


def make_digest(path, out, max_lines: int = 400, verify: bool = False) -> dict:
    """Stream trace `path` into sanitized digest `out`. Returns a small stats dict."""
    path = Path(path).expanduser()
    out = Path(out).expanduser()
    if is_private_session(path):
        raise PrivateSessionError("private session digest refused")
    parsed = _parse(path)
    if is_private_session(parsed):
        raise PrivateSessionError("private session digest refused")
    text = _render(parsed, path, max_lines=max_lines)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    stats = {
        "out": str(out), "lines": text.count("\n"), "turns": len(parsed["turns"]),
        "tool_calls": parsed["calls"], "tool_errors": parsed["errors"],
    }
    if verify:
        stats["verify"] = _verify(path, text, cwd=parsed.get("cwd", ""))
    return stats


def digest_codex(path, out, max_lines: int = 400) -> dict:
    """Sanitize a Codex rollout: drop reasoning and successful tool output at parse time."""
    from .reader_codex import _output_is_error, _output_text, _user_text
    path, out = Path(path).expanduser(), Path(out).expanduser()
    if is_private_session(path):
        raise PrivateSessionError("private session digest refused")
    turns, calls = [], {}
    sid, cwd, started, ended = path.stem, "", "", ""
    n_calls = n_errors = 0
    item_open = False

    def slot():
        if not turns:
            turns.append({"prompt": "(pre-prompt/context)", "entries": [], "amsgs": 0})
        return turns[-1]

    with path.open(encoding="utf-8", errors="replace") as handle:
        for line in handle:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if not isinstance(row, dict):
                continue
            stamp = row.get("timestamp") or ""
            started = started or stamp
            ended = stamp or ended
            kind, payload = row.get("type"), row.get("payload") or {}
            if kind == "session_meta":
                sid = str(payload.get("id") or payload.get("session_id") or sid)
                cwd = _one_line(str(payload.get("cwd") or ""), 240)
                if is_private_session(cwd):
                    raise PrivateSessionError("private session digest refused")
            elif kind == "event_msg" and payload.get("type") == "user_message":
                if item_open:
                    item_open = False
                else:
                    turns.append({"prompt": _one_line(str(payload.get("message") or ""), 300),
                                  "entries": [], "amsgs": 0})
            elif kind == "response_item":
                typ = payload.get("type")
                if typ == "message":
                    role = payload.get("role")
                    if role == "user":
                        prompt = _user_text(payload.get("content")).strip()
                        if prompt:
                            turns.append({"prompt": _one_line(prompt, 300), "entries": [], "amsgs": 0})
                            item_open = True
                    elif role == "assistant":
                        tr = slot()
                        tr["amsgs"] += 1
                        content = payload.get("content") or []
                        for block in content if isinstance(content, list) else []:
                            if isinstance(block, dict) and block.get("type") in {"output_text", "text"}:
                                tr["entries"].append(("a", _first_line(str(block.get("text") or ""), 120)))
                                break
                elif typ in {"function_call", "custom_tool_call", "web_search_call", "tool_search_call",
                             "image_generation_call", "local_shell_call"}:
                    name = _one_line(str(payload.get("name") or typ), 60)
                    args = payload.get("arguments", payload.get("input", payload.get("action", payload.get("queries"))))
                    call = _Call(name, _args_compact(args))
                    slot()["entries"].append(("t", call))
                    n_calls += 1
                    if payload.get("call_id"):
                        calls[str(payload["call_id"])] = call
                elif typ in {"function_call_output", "custom_tool_call_output", "tool_search_output"}:
                    call = calls.get(str(payload.get("call_id")))
                    if call and _output_is_error(payload.get("output")) is True:
                        if call.ok is not False:
                            n_errors += 1
                        call.ok = False
                        call.err = _one_line(_output_text(payload.get("output")), 160)
            elif kind == "event_msg" and payload.get("type") in {"exec_command_end", "patch_apply_end"}:
                call = calls.get(str(payload.get("call_id")))
                failed = (payload.get("type") == "exec_command_end" and payload.get("exit_code") not in (None, 0)) or (
                    payload.get("type") == "patch_apply_end" and payload.get("success") is False)
                if call and failed and call.ok is not False:
                    call.ok = False
                    n_errors += 1
    hist = Counter(c.name for tr in turns for kind, c in tr["entries"] if kind == "t")
    head = ["---", "harness: codex", f"session_id: {_one_line(sid, 100)}", f"id8: {_id8(sid)}",
            f"project: {cwd}", f"repo: {cwd}", f"started: {started}", f"ended: {ended}",
            f"turns: {len(turns)}", f"tool_calls: {n_calls}", f"tool_errors: {n_errors}",
            f"source: {path}", "sanitizer: trace_analytics.digest v1 — reasoning and non-error outputs dropped",
            "---", "", "Tools: " + (", ".join(f"{n}x{c}" for n, c in hist.most_common()) or "(none)"), ""]
    body = _shared_render_body(head, turns, max_lines, n_calls)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(body, encoding="utf-8")
    return {"out": str(out), "lines": body.count("\n"), "turns": len(turns),
            "tool_calls": n_calls, "tool_errors": n_errors}


# ================================================================================================
# LOCAL-MODEL CoT (dsh / opencode) — see module docstring "LOCAL-MODEL CoT" section for the policy.
# The turn-rendering algorithm below (_shared_call_line / _shared_turn_block / _shared_render_body)
# is a verbatim copy of _render()'s nested call_line/turn_block/truncation logic, lifted to module
# scope so make_digest_dsh/make_digest_opencode can reuse it WITHOUT touching _parse/_render/_verify
# (the existing claude path stays byte-for-byte as it was).
# ================================================================================================

REASONING_SECTION_HEADER = "## reasoning (local model — codex/local analysis only)"
_REASONING_EXCERPT_CAP = 150     # total excerpt LINES across one digest (spec: "capped 150 lines")
_REASONING_CAPABLE_FORMATS = ("dsh", "opencode")


def _reasoning_excerpt(text: str, per_side: int = 200) -> str:
    """First/last `per_side` chars of one reasoning block, each independently redacted+collapsed.
    This is the ONLY function in this module that ever copies reasoning TEXT (as opposed to just its
    length) — called only when the caller explicitly asked for --include-reasoning on a dsh/opencode
    digest; see main()'s --format gate."""
    t = _WS.sub(" ", (text or "")).strip()
    if not t:
        return ""
    if len(t) <= per_side * 2:
        return _one_line(t, per_side * 2)
    head = _one_line(t[:per_side], per_side)
    tail = _one_line(t[-per_side:], per_side)
    return f"{head} … [{len(t)} chars total] … {tail}"


def _render_reasoning_section(excerpts: list[tuple[int, str]]) -> str:
    lines = [REASONING_SECTION_HEADER, "",
            "Local-model (DeepSeek-V4, MIT-licensed weights the owner runs locally) chain-of-thought "
            "excerpts. Owned locally; analyze locally or via `codex exec` only — NEVER paste this "
            "section into a Claude/Fable context (docs/trace-analytics.md, \"Local-model CoT analytics\")."]
    shown = excerpts[:_REASONING_EXCERPT_CAP]
    for turn_no, excerpt in shown:
        lines.append(f'- Turn {turn_no}: "{excerpt}"')
    if len(excerpts) > len(shown):
        lines.append(f"... {len(excerpts) - len(shown)} more reasoning excerpt(s) omitted "
                     f"(capped at {_REASONING_EXCERPT_CAP})")
    lines.append("")
    return "\n".join(lines)


def _shared_call_line(i: int, c: _Call) -> str:
    status = "ok" if c.ok else ("ERR" if c.ok is False else "?")
    s = f"- {i}. {c.name}({c.args}) -> {status}"
    if c.ok is False and c.err:
        s += f" :: {c.err}"
    return s


def _shared_turn_block(k: int, tr: dict, collapse: bool) -> list[str]:
    ncalls = sum(1 for kd, _ in tr["entries"] if kd == "t")
    nerr = sum(1 for kd, p in tr["entries"] if kd == "t" and p.ok is False)
    out = [f"## Turn {k} ({tr['amsgs']} asst msgs, {ncalls} calls, {nerr} errors)",
           f"PROMPT: {tr['prompt']}"]
    i = 0
    entries = tr["entries"]
    j = 0
    while j < len(entries):
        kind, p = entries[j]
        if kind == "a":
            out.append(f'- a: "{p}"')
            j += 1
            continue
        if collapse:
            run = [p]
            jj = j + 1
            while jj < len(entries):
                k2, p2 = entries[jj]
                if k2 == "t" and p2.name == p.name and p2.ok is not False and p.ok is not False:
                    run.append(p2)
                    jj += 1
                else:
                    break
            if len(run) >= 3:
                i += 1
                first_i = i
                i += len(run) - 1
                out.append(f"- {first_i}-{i}. {p.name} x{len(run)} ok (first: {p.args})")
                j = jj
                continue
        i += 1
        out.append(_shared_call_line(i, p))
        j += 1
    out.append("")
    return out


def _shared_render_body(head: list[str], turns: list[dict], max_lines: int, total_calls: int) -> str:
    """Try uncollapsed, then collapsed runs of >=3 identical ok calls, then hard-truncate with
    one-line per-turn summaries. `head` is the format-specific frontmatter+histogram, already built."""
    for collapse in (False, True):
        lines = list(head)
        for k, tr in enumerate(turns, 1):
            lines.extend(_shared_turn_block(k, tr, collapse))
        if len(lines) <= max_lines:
            return "\n".join(lines) + "\n"

    lines = list(head)
    k = 0
    for k, tr in enumerate(turns, 1):
        blk = _shared_turn_block(k, tr, True)
        if len(lines) + len(blk) > max_lines - (len(turns) - k) - 2:
            break
        lines.extend(blk)
    for k2 in range(k, len(turns) + 1):
        if k2 < 1 or k2 > len(turns):
            continue
        tr = turns[k2 - 1]
        ncalls = sum(1 for kd, _ in tr["entries"] if kd == "t")
        nerr = sum(1 for kd, p in tr["entries"] if kd == "t" and p.ok is False)
        lines.append(f"## Turn {k2} (SUMMARIZED: {ncalls} calls, {nerr} errors) PROMPT: {tr['prompt'][:80]}")
        if len(lines) >= max_lines - 1:
            break
    lines.append(f"... digest truncated at {max_lines} lines ({len(turns)} turns, {total_calls} calls total; "
                 f"header histogram is complete)")
    return "\n".join(lines[:max_lines]) + "\n"


# ---- dsh --------------------------------------------------------------------------------------

def _parse_dsh(path: Path, include_reasoning: bool) -> dict:
    """One self-contained pass over a dsh session log: reuses reader_dsh.iter_records (decode +
    JSON-per-line) and reader_dsh._texts/_iso; the turn/call/reasoning aggregation below is
    digest-specific rendering logic, mirroring _parse()'s shape for the claude format."""
    from . import reader_dsh as RD

    turns: list[dict] = []
    by_id: dict[str, _Call] = {}
    text_done: set[str] = set()
    session_id = ""
    cwd = ""
    subagent = False
    first_ts = last_ts = None
    n_calls = 0
    n_errors = 0
    reasoning_msgs = 0
    reasoning_chars_total = 0
    reasoning_chars_max = 0
    output_chars_total = 0              # SAME definition as reader_dsh.py's part-1 stats (sum of all
    excerpts: list[tuple[int, str]] = []  # "text" part lengths) so this header's ratio matches the reader's

    def turn_slot() -> dict:
        if not turns:
            turns.append({"prompt": "(pre-prompt/context)", "entries": [], "amsgs": 0})
        return turns[-1]

    header_seen = False
    for rec in RD.iter_records(str(path)):
        t = rec.get("type")
        if not header_seen and t == "session":
            header_seen = True
            session_id = str(rec.get("id") or "")
            cwd = str(rec.get("cwd") or "")
            subagent = int(rec.get("delegationDepth") or 0) > 0
            continue
        d = rec.get("data") if isinstance(rec.get("data"), dict) else {}
        ts_ms = rec.get("time")
        if isinstance(ts_ms, (int, float)):
            first_ts = ts_ms if first_ts is None else min(first_ts, ts_ms)
            last_ts = ts_ms if last_ts is None else max(last_ts, ts_ms)

        if t == "user/message":
            src = d.get("source") or {}
            if src.get("kind") == "user":
                body = "\n".join(RD._texts(d.get("content"))).strip()
                turns.append({"prompt": _one_line(body, 300), "entries": [], "amsgs": 0})
            continue

        if t == "assistant/message":
            turn_slot()["amsgs"] += 1
            m = d.get("message") or {}
            mid = str(m.get("id") or "")
            turn_no = d.get("turn") or max(len(turns), 1)
            has_reasoning = False
            for p in m.get("content") or []:
                if not isinstance(p, dict):
                    continue
                pt = p.get("type")
                if pt == "reasoning":
                    txt = p.get("text") if isinstance(p.get("text"), str) else ""
                    ln = len(txt)
                    if ln:
                        reasoning_chars_total += ln
                        reasoning_chars_max = max(reasoning_chars_max, ln)
                        has_reasoning = True
                        if include_reasoning:
                            excerpts.append((turn_no, _reasoning_excerpt(txt)))
                    continue
                if pt == "text":
                    txt = p.get("text")
                    if isinstance(txt, str) and txt:
                        output_chars_total += len(txt)          # ungated: matches the reader exactly
                    if isinstance(txt, str) and mid not in text_done:
                        fl = _first_line(txt, 120)
                        if fl:
                            text_done.add(mid)
                            turn_slot()["entries"].append(("a", fl))
                    continue
                if pt == "tool-call":
                    args = p.get("arguments")
                    if isinstance(args, str):
                        try:
                            args = json.loads(args)
                        except Exception:
                            pass
                    call = _Call(str(p.get("name") or "?"), _args_compact(args))
                    n_calls += 1
                    turn_slot()["entries"].append(("t", call))
                    cid = p.get("id")
                    if cid:
                        by_id[str(cid)] = call
            if has_reasoning:
                reasoning_msgs += 1
            continue

        if t == "tool/result":
            m = d.get("message") or {}
            for p in m.get("content") or []:
                if not isinstance(p, dict) or p.get("type") != "tool-result":
                    continue
                cid = p.get("toolCallId")
                call = by_id.get(str(cid)) if cid else None
                err = bool(p.get("isError"))
                if call is not None:
                    if err and call.ok is not False:
                        n_errors += 1
                        call.err = _result_error_text(p.get("content"))
                    call.ok = (not err) if call.ok is None else (call.ok and not err)
                elif err:
                    n_errors += 1
            continue

    ratio = round(reasoning_chars_total / max(output_chars_total, 1), 2) if reasoning_chars_total else 0.0
    return {
        "turns": turns, "session_id": session_id or path.stem, "cwd": cwd, "subagent": subagent,
        "started": RD._iso(first_ts) if first_ts else None, "ended": RD._iso(last_ts) if last_ts else None,
        "calls": n_calls, "errors": n_errors,
        "reasoning_msgs": reasoning_msgs, "reasoning_chars_total": reasoning_chars_total,
        "reasoning_chars_max": reasoning_chars_max, "reasoning_ratio": ratio, "excerpts": excerpts,
    }


def _render_dsh(parsed: dict, path: Path, max_lines: int, include_reasoning: bool) -> str:
    turns = parsed["turns"]
    hist: Counter = Counter()
    err_hist: Counter = Counter()
    steps = 0
    for tr in turns:
        steps += tr["amsgs"]
        for kind, p in tr["entries"]:
            if kind == "t":
                steps += 1
                hist[p.name] += 1
                if p.ok is False:
                    err_hist[p.name] += 1

    sha = hashlib.sha256(path.read_bytes()).hexdigest()[:16]
    sid = parsed["session_id"]
    head = [
        "---",
        "harness: dsh",
        f"session_id: {sid}",
        f"id8: {_id8(sid)}",
        f"project: {parsed['cwd']}",
        f"started: {parsed['started'] or ''}",
        f"ended: {parsed['ended'] or ''}",
        f"subagent: {str(parsed['subagent']).lower()}",
        f"turns: {len(turns)}",
        f"steps: {steps}",
        f"tool_calls: {parsed['calls']}",
        f"tool_errors: {parsed['errors']}",
        f"reasoning_msgs: {parsed['reasoning_msgs']}",
        f"reasoning_chars_total: {parsed['reasoning_chars_total']}",
        f"reasoning_ratio: {parsed['reasoning_ratio']}",
        f"source: {path}",
        f"source_sha256: {sha}",
        "sanitizer: trace_analytics.digest v1 (dsh) — reasoning TEXT dropped unless --include-reasoning "
        "was passed (numeric reasoning_* stats above are always present); tool outputs always dropped",
        "---",
        "",
        "Tools: " + (", ".join(f"{n}x{c}" for n, c in hist.most_common()) or "(none)"),
        "Errors by tool: " + (", ".join(f"{n}x{c}" for n, c in err_hist.most_common()) or "(none)"),
        "",
    ]
    text = _shared_render_body(head, turns, max_lines, parsed["calls"])
    if include_reasoning and parsed["excerpts"]:
        text = text.rstrip("\n") + "\n\n" + _render_reasoning_section(parsed["excerpts"])
    return text


def make_digest_dsh(path, out, max_lines: int = 400, include_reasoning: bool = False) -> dict:
    """Stream dsh session log `path` into sanitized digest `out`. Numeric reasoning stats are always
    in the header; reasoning EXCERPT TEXT is included only when include_reasoning=True."""
    path = Path(path).expanduser()
    out = Path(out).expanduser()
    if is_private_session(path):
        raise PrivateSessionError("private session digest refused")
    parsed = _parse_dsh(path, include_reasoning=include_reasoning)
    if is_private_session(parsed):
        raise PrivateSessionError("private session digest refused")
    text = _render_dsh(parsed, path, max_lines=max_lines, include_reasoning=include_reasoning)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    return {
        "out": str(out), "lines": text.count("\n"), "turns": len(parsed["turns"]),
        "tool_calls": parsed["calls"], "tool_errors": parsed["errors"],
        "reasoning_msgs": parsed["reasoning_msgs"], "reasoning_ratio": parsed["reasoning_ratio"],
        # the actual count WRITTEN to `out` (post _REASONING_EXCERPT_CAP truncation) — reasoning_msgs
        # above is the uncapped total, matching how `turns`/`tool_calls` report uncapped totals too
        "reasoning_excerpts_included": min(len(parsed["excerpts"]), _REASONING_EXCERPT_CAP) if include_reasoning else 0,
    }


# ---- opencode -----------------------------------------------------------------------------------

def _parse_opencode(db_path: str, session_id: str, include_reasoning: bool) -> dict:
    """One self-contained pass over ONE OpenCode session: reuses reader_opencode's
    resolve_db/open_ro/_loads/_ms/_iso/_columns (connection + row decoding); the turn/call/reasoning
    aggregation below is digest-specific rendering logic, scoped to a single session_id."""
    from . import reader_opencode as RO

    db = RO.resolve_db(db_path)
    conn, _how = RO.open_ro(db)
    try:
        srow = conn.execute("select * from session where id=?", (session_id,)).fetchone()
        if srow is None:
            raise ValueError(f"no session {session_id!r} in {db}")
        scols = RO._columns(conn, "session")
        g = (lambda k: srow[k] if k in scols else None)
        cwd = str(g("directory") or "")
        subagent = bool(g("parent_id"))

        parts_by_msg: dict[str, list[dict]] = {}
        for prow in conn.execute(
                "select message_id, data from part where session_id=? order by time_created, id", (session_id,)):
            parts_by_msg.setdefault(str(prow["message_id"]), []).append(RO._loads(prow["data"]))

        turns: list[dict] = []
        turn = 0
        n_calls = 0
        n_errors = 0
        reasoning_msgs = 0
        reasoning_chars_total = 0
        reasoning_chars_max = 0
        output_chars_total = 0
        excerpts: list[tuple[int, str]] = []
        first_ms = last_ms = None

        def turn_slot() -> dict:
            if not turns:
                turns.append({"prompt": "(pre-prompt/context)", "entries": [], "amsgs": 0})
            return turns[-1]

        for mrow in conn.execute(
                "select id, time_created, time_updated, data from message where session_id=? "
                "order by time_created, id", (session_id,)):
            mid = str(mrow["id"])
            m = RO._loads(mrow["data"])
            role = m.get("role")
            tc_ms = RO._ms(mrow["time_created"]) or RO._ms((m.get("time") or {}).get("created"))
            if tc_ms:
                first_ms = tc_ms if first_ms is None else min(first_ms, tc_ms)
                last_ms = tc_ms if last_ms is None else max(last_ms, tc_ms)
            tu_ms = RO._ms(mrow["time_updated"])
            if tu_ms:
                last_ms = tu_ms if last_ms is None else max(last_ms, tu_ms)
            parts = parts_by_msg.get(mid, [])

            if role == "user":
                text = "\n".join(str(p.get("text", "")) for p in parts
                                 if p.get("type") == "text" and p.get("text") and not p.get("synthetic")).strip()
                if not text:
                    continue
                turn += 1
                turns.append({"prompt": _one_line(text, 300), "entries": [], "amsgs": 0})
                continue

            if role != "assistant":
                continue
            turn_slot()["amsgs"] += 1
            has_reasoning = False
            first_text_done = False
            for p in parts:
                ptype = p.get("type")
                if ptype == "reasoning":
                    txt = p.get("text")
                    ln = len(txt) if isinstance(txt, str) else 0
                    if ln:
                        reasoning_chars_total += ln
                        reasoning_chars_max = max(reasoning_chars_max, ln)
                        has_reasoning = True
                        if include_reasoning:
                            excerpts.append((max(turn, 1), _reasoning_excerpt(txt)))
                    continue
                if ptype == "text":
                    txt = p.get("text")
                    if isinstance(txt, str) and txt and not p.get("synthetic"):
                        output_chars_total += len(txt)          # ungated: matches the reader exactly
                        if not first_text_done:
                            fl = _first_line(txt, 120)
                            if fl:
                                first_text_done = True
                                turn_slot()["entries"].append(("a", fl))
                    continue
                if ptype != "tool":
                    continue
                state = p.get("state") or {}
                status = state.get("status")
                call = _Call(str(p.get("tool") or "?"), _args_compact(state.get("input")))
                n_calls += 1
                if status == "error":
                    call.ok = False
                    call.err = _one_line(str(state.get("error") or ""), 160)
                    n_errors += 1
                elif status == "completed":
                    call.ok = True
                turn_slot()["entries"].append(("t", call))
            if has_reasoning:
                reasoning_msgs += 1

        ratio = round(reasoning_chars_total / max(output_chars_total, 1), 2) if reasoning_chars_total else 0.0
        return {
            "turns": turns, "session_id": session_id, "cwd": cwd, "subagent": subagent,
            "started": RO._iso(first_ms) if first_ms else None, "ended": RO._iso(last_ms) if last_ms else None,
            "calls": n_calls, "errors": n_errors,
            "reasoning_msgs": reasoning_msgs, "reasoning_chars_total": reasoning_chars_total,
            "reasoning_chars_max": reasoning_chars_max, "reasoning_ratio": ratio, "excerpts": excerpts,
        }
    finally:
        conn.close()


def _render_opencode(parsed: dict, db_path: str, session_id: str, max_lines: int, include_reasoning: bool) -> str:
    turns = parsed["turns"]
    hist: Counter = Counter()
    err_hist: Counter = Counter()
    steps = 0
    for tr in turns:
        steps += tr["amsgs"]
        for kind, p in tr["entries"]:
            if kind == "t":
                steps += 1
                hist[p.name] += 1
                if p.ok is False:
                    err_hist[p.name] += 1

    try:
        sha = hashlib.sha256(Path(db_path).read_bytes()).hexdigest()[:16]
    except OSError:
        sha = "?"
    sid = parsed["session_id"]
    head = [
        "---",
        "harness: opencode",
        f"session_id: {sid}",
        f"id8: {_id8(sid)}",
        f"project: {parsed['cwd']}",
        f"started: {parsed['started'] or ''}",
        f"ended: {parsed['ended'] or ''}",
        f"subagent: {str(parsed['subagent']).lower()}",
        f"turns: {len(turns)}",
        f"steps: {steps}",
        f"tool_calls: {parsed['calls']}",
        f"tool_errors: {parsed['errors']}",
        f"reasoning_msgs: {parsed['reasoning_msgs']}",
        f"reasoning_chars_total: {parsed['reasoning_chars_total']}",
        f"reasoning_ratio: {parsed['reasoning_ratio']}",
        f"source: {db_path}#{session_id}",
        f"source_db_sha256: {sha}",
        "sanitizer: trace_analytics.digest v1 (opencode) — reasoning TEXT dropped unless "
        "--include-reasoning was passed (numeric reasoning_* stats above are always present); "
        "tool outputs always dropped",
        "---",
        "",
        "Tools: " + (", ".join(f"{n}x{c}" for n, c in hist.most_common()) or "(none)"),
        "Errors by tool: " + (", ".join(f"{n}x{c}" for n, c in err_hist.most_common()) or "(none)"),
        "",
    ]
    text = _shared_render_body(head, turns, max_lines, parsed["calls"])
    if include_reasoning and parsed["excerpts"]:
        text = text.rstrip("\n") + "\n\n" + _render_reasoning_section(parsed["excerpts"])
    return text


def make_digest_opencode(db_path, session_id: str, out, max_lines: int = 400,
                         include_reasoning: bool = False) -> dict:
    """Stream ONE OpenCode session (`db_path` + `session_id`) into sanitized digest `out`.
    Never writes to the live db (reader_opencode.open_ro is read-only, copy-on-read fallback)."""
    out = Path(out).expanduser()
    if is_private_session(db_path):
        raise PrivateSessionError("private session digest refused")
    parsed = _parse_opencode(str(db_path), str(session_id), include_reasoning=include_reasoning)
    if is_private_session(parsed):
        raise PrivateSessionError("private session digest refused")
    text = _render_opencode(parsed, str(db_path), str(session_id), max_lines=max_lines,
                            include_reasoning=include_reasoning)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    return {
        "out": str(out), "lines": text.count("\n"), "turns": len(parsed["turns"]),
        "tool_calls": parsed["calls"], "tool_errors": parsed["errors"],
        "reasoning_msgs": parsed["reasoning_msgs"], "reasoning_ratio": parsed["reasoning_ratio"],
        # the actual count WRITTEN to `out` (post _REASONING_EXCERPT_CAP truncation) — reasoning_msgs
        # above is the uncapped total, matching how `turns`/`tool_calls` report uncapped totals too
        "reasoning_excerpts_included": min(len(parsed["excerpts"]), _REASONING_EXCERPT_CAP) if include_reasoning else 0,
    }


def _split_opencode_trace(trace: str) -> tuple[str, str]:
    """'dbpath#session_id' -> (dbpath, session_id); split at the LAST '.db#' so a path containing an
    incidental '#' before the db name doesn't confuse it (db always ends in DB_NAME = 'opencode.db')."""
    if ".db#" in trace:
        db, sid = trace.rsplit(".db#", 1)
        return db + ".db", sid
    if "#" in trace:
        db, sid = trace.rsplit("#", 1)
        return db, sid
    raise SystemExit(f"--format opencode needs 'dbpath#session_id' as the trace arg (or --session-id); "
                     f"got: {trace!r}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python3 -m lib.trace_analytics.digest",
                                 description="Sanitized digest of one agent-trace session (no thinking/reasoning "
                                             "content, no tool output, unless explicitly opted in via "
                                             "--include-reasoning for the local-model dsh/opencode formats).")
    ap.add_argument("trace", help="claude/codex: a .jsonl path. dsh: a session.jsonl[.zstd] path. "
                                  "opencode: 'dbpath#session_id' (or pass a bare db path with --session-id).")
    ap.add_argument("out")
    ap.add_argument("--format", choices=("claude", "codex", "opencode", "dsh"), default="claude",
                    help="trace format (default claude — this CLI's original single-format shape)")
    ap.add_argument("--session-id", help="opencode only: session id, if not embedded in `trace` as 'dbpath#id'")
    ap.add_argument("--max-lines", type=int, default=400)
    ap.add_argument("--include-reasoning", action="store_true",
                    help="dsh/opencode ONLY: also render local-model CoT excerpts. POLICY: this content must "
                         "never reach a Claude/Fable context — pipe the result to `codex exec` or read it "
                         "locally only. Hard error for --format claude|codex.")
    ap.add_argument("--verify", action="store_true",
                    help="claude only: shingle-check the digest against dropped content; exit 2 on leak")
    ap.add_argument("--quiet", action="store_true")
    a = ap.parse_args(argv)

    if a.include_reasoning and a.format not in _REASONING_CAPABLE_FORMATS:
        ap.error(f"--include-reasoning is only valid for --format dsh|opencode (local DeepSeek-V4 reasoning is "
                 f"analyzable; Claude/Codex reasoning must never enter a digest) — got --format {a.format}")
    if a.verify and a.format != "claude":
        ap.error("--verify is only implemented for --format claude")

    if a.format == "codex":
        st = digest_codex(a.trace, a.out, max_lines=a.max_lines)
    elif a.format == "opencode":
        if a.session_id:
            db_path, session_id = a.trace, a.session_id
        else:
            db_path, session_id = _split_opencode_trace(a.trace)
        st = make_digest_opencode(db_path, session_id, a.out, max_lines=a.max_lines,
                                  include_reasoning=a.include_reasoning)
    elif a.format == "dsh":
        st = make_digest_dsh(a.trace, a.out, max_lines=a.max_lines, include_reasoning=a.include_reasoning)
    else:  # claude — UNCHANGED from before --format existed
        st = make_digest(a.trace, a.out, max_lines=a.max_lines, verify=a.verify)

    if not a.quiet:
        line = (f"digest[{a.format}]: {st['out']} ({st['lines']} lines, {st['turns']} turns, "
               f"{st['tool_calls']} calls, {st['tool_errors']} errors)")
        if a.format in _REASONING_CAPABLE_FORMATS:
            line += f" | reasoning: {st['reasoning_msgs']} msgs, ratio {st['reasoning_ratio']}x"
            if a.include_reasoning:
                line += f", {st['reasoning_excerpts_included']} excerpt(s) included"
        if "verify" in st:
            v = st["verify"]
            line += (f" | VERIFY {'PASS' if v['ok'] else 'FAIL'}: {v['hits']}/{v['forbidden_shingles']} forbidden shingles present"
                     f" (thinking_blocks={v['thinking_blocks']}, tool_outputs={v['tool_outputs']})")
        print(line)
    if a.verify and "verify" in st and not st["verify"]["ok"]:
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
