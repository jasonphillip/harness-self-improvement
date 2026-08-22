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
leak). It prints counts only — never content.

CLI:  python3 -m lib.trace_analytics.digest <trace.jsonl> <out.md> [--max-lines N] [--verify]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections import Counter
from pathlib import Path

from .redact import redact_prompt
from .reader_claude import classify_user_text, _prompt_text, _is_subagent_path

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
        f"id8: {sid[:8]}",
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
    parsed = _parse(path)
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


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python3 -m lib.trace_analytics.digest",
                                 description="Sanitized digest of one Claude session JSONL (no thinking, no tool output).")
    ap.add_argument("trace")
    ap.add_argument("out")
    ap.add_argument("--max-lines", type=int, default=400)
    ap.add_argument("--verify", action="store_true", help="shingle-check the digest against dropped content; exit 2 on leak")
    ap.add_argument("--quiet", action="store_true")
    a = ap.parse_args(argv)
    st = make_digest(a.trace, a.out, max_lines=a.max_lines, verify=a.verify)
    if not a.quiet:
        line = f"digest: {st['out']} ({st['lines']} lines, {st['turns']} turns, {st['tool_calls']} calls, {st['tool_errors']} errors)"
        if "verify" in st:
            v = st["verify"]
            line += (f" | VERIFY {'PASS' if v['ok'] else 'FAIL'}: {v['hits']}/{v['forbidden_shingles']} forbidden shingles present"
                     f" (thinking_blocks={v['thinking_blocks']}, tool_outputs={v['tool_outputs']})")
        print(line)
    if a.verify and not st["verify"]["ok"]:
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
