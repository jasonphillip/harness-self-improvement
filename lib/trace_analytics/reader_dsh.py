"""trace_analytics.reader_dsh — dsh (DeepSeek Harness, `@deepseek-ai/dsh`) session logs → SessionRecord.

Source: `$DSH_HOME/sessions/--<normalized-cwd>--/<session-id>/session.jsonl.zstd` — a concatenation of
independent zstd frames (header frame + one frame per append batch); decoded, one JSON record per line.
SESSION_FORMAT_VERSION = 0 (pre-release). Shapes below were verified on the real 2026-08-21/22 smoke-test
logs on host2 (16 logs, structure only — see deepseek lane docs/deepseek-traces-2026-08-22.md):

    line 0   {"type":"session","version":0,"id":"session-<uuid>","createdAt":<ms>,"cwd":"…","delegationDepth":0}
    line n   {"type":"<event>","seq":N,"time":<ms>,"data":{…}[,"surfaceOp":"append"][,"sourceEventSeqs":[…]]}

    user/message        data.source.kind ∈ {user, plugin, agent-instructions, skill-catalog}; data.content[].text
                        (only kind == "user" is a human/driver prompt → counts as a turn)
    assistant/message   data.turn, data.step, data.message.content[] parts: text | reasoning | tool-call
                        (tool-call: id, name, arguments<str JSON>), data.usage.{inputTokens,outputTokens}
    tool/call           data.{turn, step, callId, name, arguments<str JSON>}
    tool/result         data.message.content[] tool-result parts: {toolCallId, isError, content[]}
    turn/end            data.turn, data.reason.kind ∈ {completed, error}
    session/title       data.title
    request/context     data.{provider, model, contextWindow}
    hook/invoked|result hook protocol events (none in the observed logs; counted into extra only)
    skipped: request/header (system prompt + tool schemas), assistant/chunk, text-chunks, reasoning-chunks,
             tool-call-chunks, session/title-llm-request, permission/preset, sandbox/mode, approval/policy,
             agent/inbox/spliced, turn/start, step/*

No standalone token-meter record exists in format v0: token usage is per assistant/message
(`max_input_tokens` = peak inputTokens, `total_output_tokens` = sum outputTokens).

Decoding: python `zstandard` when importable (miniconda), else `zstd -dc` (/usr/bin/zstd on host1/host2 —
host2's /usr/bin/python3 has no zstandard). A torn tail (partial last frame/line) yields the decoded prefix.
Tool OUTPUT is never copied into the record; the first prompt is redacted + truncated (<=500 chars).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from typing import Iterator, Optional

try:  # normal import as part of the lib.trace_analytics package
    from .model import SessionRecord, ToolCall
except ImportError:  # loaded standalone (spec_from_file_location)
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from model import SessionRecord, ToolCall  # type: ignore

HARNESS = "dsh"


def _result_sig(result) -> str:
    """Fingerprint of one tool result, in the shape of reader_claude.result_signature. The result itself is not kept.

    Added 2026-12-23: without it a run of equal calls with equal results was not flagged as a loop for this harness.
    """
    text = result if isinstance(result, str) else json.dumps(result, sort_keys=True, default=str)
    sample = text[:1500] + str(len(text)) + text[-300:]
    return hashlib.sha256(sample.encode("utf-8", "replace")).hexdigest()
FIRST_PROMPT_MAX = 500
SESSION_FILE_NAMES = ("session.jsonl.zstd", "session.jsonl")

# ---- redaction ------------------------------------------------------------------------
# Prefer the shared lib/trace_analytics/redact.py (written by another agent); fall back to a
# minimal local set mirroring ingest-claude-history/config/redact_patterns.yml.
_LOCAL_REDACT = [
    (re.compile(r"(ANTHROPIC|OPENAI|GOOGLE|GEMINI|EXA|TAVILY|BRAVE|FIRECRAWL|JINA|PERPLEXITY|PARALLEL|"
                r"DEEPSEEK|CONTEXT7)_API_KEY[=:][\s\"']*\S+"), r"\1_API_KEY=<REDACTED:api_key>"),
    (re.compile(r"AWS_(ACCESS|SECRET)_(KEY|ACCESS_KEY)[_A-Z]*[=:][\s\"']*\S+"), "AWS_KEY=<REDACTED:aws_key>"),
    (re.compile(r"(GITHUB_TOKEN|GH_TOKEN|GITHUB_PAT)[=:][\s\"']*\S+"), r"\1=<REDACTED:github_token>"),
    (re.compile(r"sk-ant-[A-Za-z0-9_-]{20,}"), "<REDACTED:anthropic_key>"),
    (re.compile(r"sk-(?:proj-)?[A-Za-z0-9_-]{20,}"), "<REDACTED:openai_key>"),
    (re.compile(r"gh[pousr]_[A-Za-z0-9]{36,}"), "<REDACTED:github_token>"),
    (re.compile(r"eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+"), "<REDACTED:jwt>"),
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]+?-----END [A-Z ]*PRIVATE KEY-----"),
     "<REDACTED:private_key_block>"),
    (re.compile(r"(?i)\b(api[_-]?key|token|secret|password|passwd)\s*[=:]\s*[\"']?[A-Za-z0-9_\-./+=]{12,}"),
     r"\1=<REDACTED>"),
]


def _local_redact(text: str) -> str:
    for rx, rep in _LOCAL_REDACT:
        text = rx.sub(rep, text)
    return text


def _shared_redact():
    try:
        from . import redact as _r  # type: ignore
    except Exception:
        try:
            import redact as _r  # type: ignore  (standalone load; sibling on sys.path)
        except Exception:
            return None
    fn = getattr(_r, "redact", None)
    if not callable(fn):
        return None
    try:  # the shared contract is redact(text) -> str; verify the signature fits before trusting it
        if not isinstance(fn("probe"), str):
            return None
    except TypeError:
        return None
    return fn


def redact_text(text: str) -> str:
    fn = _shared_redact()
    out = fn(text) if fn else text
    return _local_redact(out)  # local pass always runs too (cheap; catches the world's key names)


# ---- files ---------------------------------------------------------------------------
def find_session_files(root: str) -> list[str]:
    """root = sessions dir (walked recursively), a session dir, or a log file. Sorted by path."""
    root = os.path.expanduser(root)
    if os.path.isfile(root):
        return [root]
    out = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for n in SESSION_FILE_NAMES:
            if n in filenames:
                out.append(os.path.join(dirpath, n))
                break  # prefer the .zstd when both exist
    return sorted(out)


# ---- decode --------------------------------------------------------------------------
def decode_bytes(path: str) -> bytes:
    """Decoded JSONL bytes; concatenated zstd frames handled by both paths."""
    if not path.endswith(".zstd"):
        with open(path, "rb") as fh:
            return fh.read()
    try:
        import zstandard  # type: ignore
        dctx = zstandard.ZstdDecompressor()
        with open(path, "rb") as fh:
            try:
                with dctx.stream_reader(fh, read_across_frames=True) as r:
                    return r.read()
            except zstandard.ZstdError:
                pass  # torn tail: the CLI emits the decoded prefix
    except ImportError:
        pass
    r = subprocess.run(["zstd", "-dc", "-q", path], capture_output=True)
    if r.returncode != 0 and not r.stdout:
        raise RuntimeError(f"zstd failed on {path}: {r.stderr.decode('utf-8', 'replace').strip()[:200]}")
    return r.stdout


def iter_records(path: str) -> Iterator[dict]:
    """Parsed JSON records in file order; a torn last line or mid-log junk is skipped."""
    text = decode_bytes(path).decode("utf-8", "replace")
    for ln in text.split("\n"):
        ln = ln.strip()
        if not ln:
            continue
        try:
            rec = json.loads(ln)
        except json.JSONDecodeError:
            continue
        if isinstance(rec, dict):
            yield rec


# ---- helpers -------------------------------------------------------------------------
def _iso(ms) -> Optional[str]:
    if not isinstance(ms, (int, float)) or ms <= 0:
        return None
    return datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc).isoformat(timespec="seconds")


def _texts(content) -> list[str]:
    return [p["text"] for p in (content or [])
            if isinstance(p, dict) and p.get("type") == "text" and isinstance(p.get("text"), str) and p["text"]]


def args_hash(arguments) -> str:
    """sha1 of canonical JSON of the tool arguments ("" if none). dsh stores arguments as a JSON string."""
    if arguments is None or arguments == "" or arguments == {}:
        return ""
    obj = arguments
    if isinstance(arguments, str):
        try:
            obj = json.loads(arguments)
        except json.JSONDecodeError:
            obj = arguments
    try:
        canon = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    except (TypeError, ValueError):
        canon = str(obj)
    return hashlib.sha1(canon.encode("utf-8", "replace")).hexdigest()


def _mtime_matches(state_val, mtime: float) -> bool:
    try:
        return abs(float(state_val) - mtime) < 1e-6
    except (TypeError, ValueError):
        return False


# ---- parse ---------------------------------------------------------------------------
def parse_session(path: str) -> Optional[SessionRecord]:
    """One session log → SessionRecord (None if the file has no usable header/records)."""
    recs = iter_records(path)
    header = None
    first_prompt = ""
    title = None
    turns = 0
    assistant_msgs = 0
    last_ms = None
    max_in: Optional[int] = None
    tot_out: Optional[int] = None
    delegation_depth = 0
    model = provider = None
    context_window = None
    turn_error_ends = 0
    hook_events = 0
    turn_steps: list[int] = []          # steps (assistant msgs + tool calls) per user turn, 1-based index-1
    # reasoning (CoT) length stats — NUMBERS ONLY, the text itself is measured and discarded, never stored
    # (policy: DeepSeek-V4 reasoning content may be analyzed locally/via codex, but must never enter a
    # cloud-model context; see lib/trace_analytics/digest.py's --include-reasoning gate for the content path)
    reasoning_msgs = 0
    reasoning_chars_total = 0
    reasoning_chars_max = 0
    output_chars_total = 0              # visible assistant "text" part chars — the reasoning_ratio denominator
    calls: dict[str, ToolCall] = {}     # callId → ToolCall (tool/call authoritative; tool-call parts fallback)
    call_order: list[str] = []
    results: dict[str, bool] = {}       # callId → ok
    result_sigs: dict[str, str] = {}    # callId → fingerprint of the result (the result itself is dropped)
    anon = 0

    def _bump_turn_steps(n=1):
        idx = max(turns, 1) - 1
        while len(turn_steps) <= idx:
            turn_steps.append(0)
        turn_steps[idx] += n

    def _add_call(call_id, name, arguments, ts, authoritative):
        nonlocal anon
        if not call_id:
            anon += 1
            call_id = f"_anon{anon}"
        if call_id in calls and not authoritative:
            return
        tc = ToolCall(name=str(name or "?"), args_hash=args_hash(arguments), turn=max(turns, 1), ts=ts)
        if call_id not in calls:
            call_order.append(call_id)
            _bump_turn_steps()
        calls[call_id] = tc

    for rec in recs:
        t = rec.get("type")
        if header is None:
            if t == "session":
                header = rec
                delegation_depth = int(rec.get("delegationDepth") or 0)
                continue
            # tolerate a missing/torn header: synthesize from the directory name
            header = {"id": os.path.basename(os.path.dirname(path)), "cwd": "", "createdAt": None}
        d = rec.get("data") if isinstance(rec.get("data"), dict) else {}
        ts_ms = rec.get("time")
        if isinstance(ts_ms, (int, float)):
            last_ms = ts_ms if last_ms is None else max(last_ms, ts_ms)
        ts = _iso(ts_ms)

        if t == "user/message":
            src = d.get("source") or {}
            if src.get("kind") == "user":
                turns += 1
                if not first_prompt:
                    body = "\n".join(_texts(d.get("content"))).strip()
                    if body:
                        first_prompt = body
        elif t == "assistant/message":
            assistant_msgs += 1
            _bump_turn_steps()
            m = d.get("message") or {}
            has_reasoning = False
            for p in m.get("content") or []:
                if not isinstance(p, dict):
                    continue
                pt = p.get("type")
                if pt == "tool-call":
                    _add_call(p.get("id"), p.get("name"), p.get("arguments"), ts, authoritative=False)
                elif pt == "reasoning":
                    txt = p.get("text")
                    ln = len(txt) if isinstance(txt, str) else 0
                    if ln:
                        reasoning_chars_total += ln
                        reasoning_chars_max = max(reasoning_chars_max, ln)
                        has_reasoning = True
                    # txt itself is never assigned anywhere else — length only, per policy
                elif pt == "text":
                    txt = p.get("text")
                    if isinstance(txt, str):
                        output_chars_total += len(txt)
            if has_reasoning:
                reasoning_msgs += 1
            u = d.get("usage") or {}
            if isinstance(u.get("inputTokens"), (int, float)):
                max_in = int(u["inputTokens"]) if max_in is None else max(max_in, int(u["inputTokens"]))
            if isinstance(u.get("outputTokens"), (int, float)):
                tot_out = (tot_out or 0) + int(u["outputTokens"])
        elif t == "tool/call":
            _add_call(d.get("callId"), d.get("name"), d.get("arguments"), ts, authoritative=True)
        elif t == "tool/result":
            m = d.get("message") or {}
            parts = m.get("content") or []
            for p in parts:
                if not isinstance(p, dict) or p.get("type") != "tool-result":
                    continue
                cid = p.get("toolCallId")
                is_err = p.get("isError")
                if is_err is None and isinstance(p.get("error"), (str, dict)):
                    is_err = True
                if is_err is None and p.get("status") in ("error", "failed"):
                    is_err = True
                if cid:
                    results[cid] = not bool(is_err) if is_err is not None else results.get(cid, None)
                    result_sigs[cid] = _result_sig(p.get("content") if p.get("content") is not None else p.get("error"))
        elif t == "turn/end":
            if ((d.get("reason") or {}).get("kind")) == "error":
                turn_error_ends += 1
        elif t == "session/title":
            if isinstance(d.get("title"), str):
                title = d["title"]
        elif t == "request/context":
            model = d.get("model") or model
            provider = d.get("provider") or provider
            if isinstance(d.get("contextWindow"), (int, float)):
                context_window = int(d["contextWindow"])
        elif isinstance(t, str) and t.startswith("hook/"):
            hook_events += 1

    if header is None:
        return None

    tool_calls: list[ToolCall] = []
    tool_errors = 0
    for cid in call_order:
        tc = calls[cid]
        if cid in results:
            tc.ok = results[cid]
            tc.is_error_result = tc.ok is False
            if tc.ok is False:
                tool_errors += 1
        tc.result_sig = result_sigs.get(cid)
        tool_calls.append(tc)

    started_ms = header.get("createdAt")
    started = _iso(started_ms)
    ended = _iso(last_ms) if last_ms is not None else started
    wall_s = None
    if isinstance(started_ms, (int, float)) and last_ms is not None and last_ms >= started_ms:
        wall_s = round((last_ms - started_ms) / 1000.0, 3)

    extra = {
        "delegationDepth": delegation_depth,
        "title": (title or "")[:120] or None,
        "model": model, "provider": provider, "contextWindow": context_window,
        "format_version": header.get("version"),
        "turn_error_ends": turn_error_ends,
        "hook_events": hook_events,
        "turn_steps": turn_steps,
    }
    if reasoning_msgs:
        extra["reasoning_msgs"] = reasoning_msgs
        extra["reasoning_chars_total"] = reasoning_chars_total
        extra["reasoning_chars_max"] = reasoning_chars_max
        extra["reasoning_ratio"] = round(reasoning_chars_total / max(output_chars_total, 1), 2)
    return SessionRecord(
        harness=HARNESS,
        session_id=str(header.get("id") or os.path.basename(os.path.dirname(path))),
        path=path,
        project=str(header.get("cwd") or ""),
        started=started, ended=ended, wall_s=wall_s,
        turns=turns, assistant_msgs=assistant_msgs,
        steps=assistant_msgs + len(tool_calls),
        tool_calls=tool_calls, tool_errors=tool_errors,
        max_input_tokens=max_in, total_output_tokens=tot_out,
        first_prompt=redact_text(first_prompt)[:FIRST_PROMPT_MAX],
        subagent=delegation_depth > 0,
        extra=extra,
    )


# ---- public contract -----------------------------------------------------------------
def iter_sessions(root: str, since: Optional[datetime] = None, state: Optional[dict] = None,
                  stats: Optional[dict] = None) -> Iterator[SessionRecord]:
    """Yield one SessionRecord per dsh session log under `root`.

    root  : $DSH_HOME/sessions (walked), a single session dir, or a session.jsonl[.zstd] file.
    since : skip files whose mtime is older than this datetime (naive = local time, aware = as given).
    state : mutable {path: mtime} — files whose mtime is unchanged are skipped; updated in place for
            every file that was parsed (the CLI persists it between runs).
    stats : optional dict; receives {"files", "skipped_unchanged", "skipped_old", "errors"} counts.
    """
    st = stats if stats is not None else {}
    st.update({"files": 0, "skipped_unchanged": 0, "skipped_old": 0, "errors": 0})
    since_ts = None
    if since is not None:
        since_ts = since.timestamp() if since.tzinfo else since.replace(tzinfo=None).timestamp()
    for path in find_session_files(root):
        st["files"] += 1
        try:
            mtime = os.stat(path).st_mtime
        except OSError:
            st["errors"] += 1
            continue
        if since_ts is not None and mtime < since_ts:
            st["skipped_old"] += 1
            continue
        if state is not None and path in state and _mtime_matches(state[path], mtime):
            st["skipped_unchanged"] += 1
            continue
        try:
            rec = parse_session(path)
        except Exception as e:  # unreadable log: report on stderr, keep going, do not record state
            st["errors"] += 1
            print(f"reader_dsh: {path}: {type(e).__name__}: {e}", file=sys.stderr)
            continue
        if rec is None:
            st["errors"] += 1
            continue
        if state is not None:
            state[path] = mtime
        yield rec


if __name__ == "__main__":  # tiny self-check: python reader_dsh.py <root>
    import pprint
    for r in iter_sessions(sys.argv[1] if len(sys.argv) > 1 else os.path.expanduser("~/projects/deepseek/home/sessions")):
        pprint.pprint({k: v for k, v in r.to_dict().items() if k != "first_prompt"})
