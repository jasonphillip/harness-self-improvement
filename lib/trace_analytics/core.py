"""trace_analytics.core — derived metrics + flags over SessionRecords (2026-08-22).

analyze(records)  -> fills tool_calls_by_name, repeated_identical, longest_turn_steps, flags (in place; returns list)
summarize(records, **meta) -> dict with totals, tool histogram, per-session rows, outliers (the summary.json shape)

Thresholds live in THRESHOLDS and are overridable by env TA_* (read at import; call reload_thresholds() to re-read).
LOOP requires three consecutive equal call/result signatures or an immediate same-shape retry after error.
LONG_TURN applies to main sessions only. Other thresholds use separate main and subagent populations.
ERROR_HEAVY requires both a minimum error count and a minimum share of calls.
REASONING_HEAVY (2026-08-22, dsh/opencode only — local-model CoT) = extra.reasoning_ratio > REASONING_RATIO
(reasoning chars / max(visible output chars, 1); default 6.0). reasoning_ratio is a NUMBER derived by the
reader from CoT text length — never the text itself — so this flag, like the others, is safe to compute and
report anywhere; only the CoT *content* is gated (lib/trace_analytics/digest.py --include-reasoning).

Cache replay (2026-08-22): a record replayed from the state file (extra.cached) keeps its parsed numbers but its
`flags` are RECOMPUTED by analyze() from the stored derived numbers (steps, extra.tool_calls_n, tool_errors,
extra.loop_detected, longest_turn_steps, max_input_tokens) under the CURRENT thresholds —
changing TA_* never requires a re-parse. Cached dicts carry `cache_version`; readers treat entries with a
different version (or missing re-flag inputs) as stale via cache_record_ok() and re-parse the file.
"""
from __future__ import annotations

import os
from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Iterable

from .model import SessionRecord, ToolCall

_DEFAULTS = {
    "LOOP_CONSEC": 3,
    "LOOP_TOTAL": 5,
    "LONG_TURN": 120,
    "ERR_MIN": 6,
    "ERR_PCT": 4,
    "ERR_PCT_MIN_CALLS": 4,
    "CTX_TOKENS": 550000,
    "MANY_STEPS": 500,
    "REASONING_RATIO": 6.0,   # a ratio, not a count — kept as float end-to-end; see reload_thresholds()
}
THRESHOLDS: dict[str, int | float] = dict(_DEFAULTS)

FLAG_ORDER = ("LOOP", "LONG_TURN", "ERROR_HEAVY", "CONTEXT_HEAVY", "MANY_STEPS", "REASONING_HEAVY", "HUMAN_CORRECTED")

# Bump when record_to_cache() gains a field the re-flag path needs; older entries are re-parsed.
CACHE_VERSION = 4
_REFLAG_EXTRA_KEYS = ("loop_detected", "tool_calls_n")


def id8(session_id):
    """Short display id. Strips generic prefixes (dsh ids all start 'session-', which made [:8] collide)."""
    sid = (session_id or "x")
    for pre in ("session-", "ses_", "rollout-"):
        if sid.startswith(pre) and len(sid) > len(pre) + 4:
            sid = sid[len(pre):]
            break
    return sid[:8]

def reload_thresholds(env: dict | None = None) -> dict[str, int | float]:
    """Re-read TA_<NAME> overrides from env (default os.environ). Bad values are ignored.

    Overrides are cast to the same type as the default: int for step/count thresholds (unchanged
    behavior), float for ratio thresholds (REASONING_RATIO) so e.g. TA_REASONING_RATIO=4.5 keeps
    its fraction instead of being floored to 4.
    """
    env = os.environ if env is None else env
    for k, v in _DEFAULTS.items():
        raw = env.get(f"TA_{k}")
        if raw is None or raw == "":
            THRESHOLDS[k] = v
            continue
        caster = float if isinstance(v, float) else (lambda x: int(float(x)))
        try:
            THRESHOLDS[k] = caster(raw)
        except ValueError:
            THRESHOLDS[k] = v
    return THRESHOLDS


reload_thresholds()


# ---------------------------------------------------------------- per-session metrics

def repeat_stats(calls: list[ToolCall]) -> tuple[int, int]:
    """(max count of one (name,args_hash) in session, longest consecutive run of the same (name,args_hash))."""
    if not calls:
        return 0, 0
    total = Counter((c.name, c.args_hash) for c in calls)
    max_total = max(total.values())
    run = best = 1
    prev = (calls[0].name, calls[0].args_hash)
    for c in calls[1:]:
        key = (c.name, c.args_hash)
        if key == prev:
            run += 1
        else:
            run = 1
            prev = key
        best = max(best, run)
    return max_total, best


def loop_detected(calls: list[ToolCall]) -> bool:
    """A stable three-result run, or an immediate same-shape retry after an error."""
    previous = None
    run = 0
    for call in calls:
        key = (call.name, call.args_hash)
        if previous and key == (previous.name, previous.args_hash) and (previous.is_error_result or previous.ok is False):
            return True
        signature = (key, call.result_sig) if call.result_sig is not None else None
        prior = ((previous.name, previous.args_hash), previous.result_sig) if previous and previous.result_sig is not None else None
        run = run + 1 if signature is not None and signature == prior else (1 if signature is not None else 0)
        if run >= 3:
            return True
        previous = call
    return False


def longest_turn(rec: SessionRecord) -> int:
    """Steps in the busiest user turn = tool calls in the turn + assistant messages in the turn.

    Assistant-messages-per-turn is reader-optional: `extra["assistant_msgs_by_turn"]` = {turn: n}.
    Without it, only tool calls are counted (a lower bound).
    """
    per_turn: Counter = Counter()
    for c in rec.tool_calls:
        per_turn[int(c.turn)] += 1
    amt = rec.extra.get("assistant_msgs_by_turn") if isinstance(rec.extra, dict) else None
    if isinstance(amt, dict):
        for t, n in amt.items():
            try:
                per_turn[int(t)] += int(n)
            except (TypeError, ValueError):
                continue
    return max(per_turn.values()) if per_turn else 0


def flags_for(rec: SessionRecord, max_consec: int) -> list[str]:
    T = THRESHOLDS
    out: list[str] = []
    n_calls = len(rec.tool_calls) if rec.tool_calls else int(rec.extra.get("tool_calls_n", 0) or 0)
    if rec.extra.get("loop_detected", False):
        out.append("LOOP")
    if not rec.subagent and rec.longest_turn_steps > T["LONG_TURN"]:
        out.append("LONG_TURN")
    err_min, err_pct = (3, 8) if rec.subagent else (T["ERR_MIN"], T["ERR_PCT"])
    if rec.tool_errors >= err_min and n_calls and rec.tool_errors * 100 >= err_pct * n_calls:
        out.append("ERROR_HEAVY")
    ctx = 260000 if rec.subagent else T["CTX_TOKENS"]
    if rec.max_input_tokens is not None and rec.max_input_tokens > ctx:
        out.append("CONTEXT_HEAVY")
    if rec.steps > (120 if rec.subagent else T["MANY_STEPS"]):
        out.append("MANY_STEPS")
    rr = rec.extra.get("reasoning_ratio") if isinstance(rec.extra, dict) else None
    if isinstance(rr, (int, float)) and rr > T["REASONING_RATIO"]:
        out.append("REASONING_HEAVY")
    return out


def cached_max_consecutive(rec: SessionRecord) -> int:
    try:
        return int(rec.extra.get("max_consecutive", 0) or 0) if isinstance(rec.extra, dict) else 0
    except (TypeError, ValueError):
        return 0


def reflag(rec: SessionRecord) -> SessionRecord:
    """Recompute rec.flags from the stored derived numbers under the CURRENT thresholds (no tool_calls needed)."""
    rec.flags = flags_for(rec, cached_max_consecutive(rec))
    return rec


def _datetime(value):
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except (ValueError, TypeError):
        return None


def apply_human_signals(records: list[SessionRecord], *, now=None,
                        cohort_records: list[SessionRecord] | None = None) -> int | None:
    """Recompute cohort-relative cost and the combined human flag on fresh and cached rows."""
    now = now or datetime.now(timezone.utc)
    cohort = sorted(int(r.extra.get("noncached_tokens") or 0) for r in (cohort_records if cohort_records is not None else records)
                    if r.harness == "claude" and not r.subagent and r.extra.get("noncached_tokens") is not None
                    and (dt := _datetime(r.started)) and now - timedelta(days=30) <= dt <= now)
    threshold = None
    if cohort:
        rank = .9 * (len(cohort) - 1)
        lo, hi = int(rank), min(int(rank) + 1, len(cohort) - 1)
        threshold = int(cohort[lo] + (cohort[hi] - cohort[lo]) * (rank - lo) + .5)
    for r in records:
        extra = r.extra
        signals = {}
        if r.harness == "claude":
            signals = {"INTERRUPTED": int(extra.get("interrupted") or 0),
                       "DENIED": int(extra.get("denied") or 0),
                       "CORRECTED": int(extra.get("corrected") or 0),
                       "COST_HEAVY": int(bool(threshold is not None and not r.subagent and
                                                (dt := _datetime(r.started)) and now - timedelta(days=30) <= dt <= now and
                                                int(extra.get("noncached_tokens") or 0) > threshold))}
        extra["signals"] = signals
        r.flags = [f for f in r.flags if f != "HUMAN_CORRECTED"]
        if signals.get("INTERRUPTED") and signals.get("CORRECTED") and extra.get("corrected_status") in {"judged", "uncalibrated"}:
            r.flags.append("HUMAN_CORRECTED")
    return threshold


def analyze_one(rec: SessionRecord) -> SessionRecord:
    """Fill derived fields on one record (in place).

    Cached records (extra.cached) keep their parsed numbers; only `flags` are recomputed (reflag) so a
    threshold change (env TA_*) applies to replayed sessions too.
    """
    if isinstance(rec.extra, dict) and rec.extra.get("cached"):
        return reflag(rec)
    rec.tool_calls_by_name = dict(Counter(c.name for c in rec.tool_calls).most_common())
    rec.repeated_identical, max_consec = repeat_stats(rec.tool_calls)
    rec.extra["max_consecutive"] = max_consec
    rec.extra["loop_detected"] = loop_detected(rec.tool_calls)
    rec.longest_turn_steps = longest_turn(rec)
    if not rec.steps:
        rec.steps = rec.assistant_msgs + len(rec.tool_calls)
    rec.flags = flags_for(rec, max_consec)
    return rec


def analyze(records: Iterable[SessionRecord]) -> list[SessionRecord]:
    return [analyze_one(r) for r in records]


# ---------------------------------------------------------------- cache helpers

_RECORD_FIELDS = ("harness", "session_id", "path", "project", "started", "ended", "wall_s", "turns",
                  "assistant_msgs", "steps", "tool_errors", "max_input_tokens", "total_output_tokens",
                  "first_prompt", "subagent", "extra", "tool_calls_by_name", "repeated_identical",
                  "longest_turn_steps", "flags")


def record_to_cache(rec: SessionRecord) -> dict:
    """Serializable form for the state file: to_dict() (tool_calls -> count) minus the cached marker.

    Always carries `cache_version` plus the re-flag inputs (extra.tool_calls_n, extra.max_consecutive).
    """
    d = rec.to_dict()
    extra = dict(d.get("extra") or {})
    extra.pop("cached", None)
    extra["tool_calls_n"] = len(rec.tool_calls) if rec.tool_calls else int(extra.get("tool_calls_n", 0) or 0)
    if "max_consecutive" not in extra:
        extra["max_consecutive"] = repeat_stats(rec.tool_calls)[1] if rec.tool_calls else 0
    extra.setdefault("loop_detected", loop_detected(rec.tool_calls))
    d["extra"] = extra
    d["cache_version"] = CACHE_VERSION
    return d


def cache_record_ok(d) -> bool:
    """True if a cached record dict can be replayed: current cache_version + every re-flag input present.
    Readers call this (in addition to their own mtime/stamp check) and re-parse the file when it is False."""
    if not isinstance(d, dict) or d.get("cache_version") != CACHE_VERSION:
        return False
    extra = d.get("extra")
    return isinstance(extra, dict) and all(k in extra for k in _REFLAG_EXTRA_KEYS)


def record_from_dict(d: dict) -> SessionRecord:
    """Rebuild a SessionRecord from a cached dict. tool_calls are NOT restored (count in extra.tool_calls_n)."""
    kw = {k: d.get(k) for k in _RECORD_FIELDS if k in d}
    kw.setdefault("harness", "?")
    kw.setdefault("session_id", "?")
    kw.setdefault("path", "")
    kw["extra"] = dict(kw.get("extra") or {})
    if isinstance(d.get("tool_calls"), int):
        kw["extra"].setdefault("tool_calls_n", d["tool_calls"])
    kw["tool_calls_by_name"] = dict(kw.get("tool_calls_by_name") or {})
    kw["flags"] = list(kw.get("flags") or [])
    for k in ("turns", "assistant_msgs", "steps", "tool_errors", "repeated_identical", "longest_turn_steps"):
        kw[k] = int(kw.get(k) or 0)
    kw["subagent"] = bool(kw.get("subagent"))
    kw["project"] = kw.get("project") or ""
    kw["first_prompt"] = kw.get("first_prompt") or ""
    rec = SessionRecord(**kw)
    rec.tool_calls = []
    return rec


# ---------------------------------------------------------------- roll-up

def _n_calls(rec: SessionRecord) -> int:
    if rec.tool_calls:
        return len(rec.tool_calls)
    return int(rec.extra.get("tool_calls_n", 0) or 0) if isinstance(rec.extra, dict) else 0


def session_row(rec: SessionRecord) -> dict:
    return {
        "id8": id8(rec.session_id),
        "session_id": rec.session_id,
        "harness": rec.harness,
        "project": rec.project,
        "started": rec.started,
        "ended": rec.ended,
        "wall_s": rec.wall_s,
        "turns": rec.turns,
        "assistant_msgs": rec.assistant_msgs,
        "steps": rec.steps,
        "tool_calls": _n_calls(rec),
        "tool_errors": rec.tool_errors,
        "repeat_max": rec.repeated_identical,
        "max_consecutive": rec.extra.get("max_consecutive", 0) if isinstance(rec.extra, dict) else 0,
        "longest_turn": rec.longest_turn_steps,
        "max_input_tokens": rec.max_input_tokens,
        "total_output_tokens": rec.total_output_tokens,
        "reasoning_msgs": rec.extra.get("reasoning_msgs", 0) if isinstance(rec.extra, dict) else 0,
        "reasoning_chars_total": rec.extra.get("reasoning_chars_total", 0) if isinstance(rec.extra, dict) else 0,
        "reasoning_chars_max": rec.extra.get("reasoning_chars_max", 0) if isinstance(rec.extra, dict) else 0,
        "reasoning_ratio": rec.extra.get("reasoning_ratio", 0.0) if isinstance(rec.extra, dict) else 0.0,
        "signals": dict(rec.extra.get("signals") or {}),
        "permission_mode": rec.extra.get("permission_mode"),
        "noncached_tokens": rec.extra.get("noncached_tokens"),
        "corrected_status": rec.extra.get("corrected_status", "unjudged"),
        "verified_done": bool(rec.extra.get("verified_done")),
        "reverted": bool(rec.extra.get("reverted")),
        "flags": list(rec.flags),
        "subagent": rec.subagent,
        "path": rec.path,
        "cached": bool(rec.extra.get("cached")) if isinstance(rec.extra, dict) else False,
    }


def _reasoning_totals(records: list[SessionRecord]) -> dict:
    """Roll up the per-session reasoning length stats into a cohort-wide total (numbers only).

    reasoning_ratio is defined per-session as reasoning_chars_total / max(output_chars_total, 1), so
    whenever a session has reasoning (reasoning_chars_total > 0) that ratio is always > 0 and
    max(output_chars_total, 1) can be recovered exactly as reasoning_chars_total / reasoning_ratio —
    no separate output-chars field needs to be stored to compute the correctly weighted cohort ratio
    (sum of reasoning chars / sum of output chars, not an average-of-ratios).
    """
    msgs = chars_total = 0
    chars_max = 0
    out_chars = 0.0
    for r in records:
        extra = r.extra if isinstance(r.extra, dict) else {}
        m = int(extra.get("reasoning_msgs", 0) or 0)
        if not m:
            continue
        ct = int(extra.get("reasoning_chars_total", 0) or 0)
        msgs += m
        chars_total += ct
        chars_max = max(chars_max, int(extra.get("reasoning_chars_max", 0) or 0))
        ratio = extra.get("reasoning_ratio")
        if isinstance(ratio, (int, float)) and ratio > 0:
            out_chars += ct / ratio
    return {
        "reasoning_msgs": msgs,
        "reasoning_chars_total": chars_total,
        "reasoning_chars_max": chars_max,
        "reasoning_ratio": round(chars_total / max(out_chars, 1), 2) if chars_total else 0.0,
    }


def summarize(records: list[SessionRecord], *, harness: str = "", root: str = "", since: str | None = None,
              generated: str | None = None, skipped_unchanged: int = 0, top_tools: int = 15,
              extra_meta: dict | None = None, outcome_decisions: dict[str, str] | None = None) -> dict:
    """Build the summary dict (same numbers the markdown report prints; serialized as summary.json)."""
    rows = sorted((session_row(r) for r in records), key=lambda r: (-r["steps"], r["id8"]))
    tools: Counter = Counter()
    for r in records:
        tools.update(r.tool_calls_by_name)
    flag_counts: Counter = Counter()
    for r in records:
        flag_counts.update(r.flags)
    n_calls = sum(_n_calls(r) for r in records)
    n_errors = sum(r.tool_errors for r in records)
    tok_in = [r.max_input_tokens for r in records if r.max_input_tokens]
    tok_out = [r.total_output_tokens for r in records if r.total_output_tokens]
    flagged = [r for r in rows if r["flags"]]
    signal_names = ("INTERRUPTED", "DENIED", "CORRECTED", "COST_HEAVY")
    signal_summary = {name: {"count": sum(r["signals"].get(name, 0) for r in rows),
                             "session_ids": [r["session_id"] for r in rows if r["signals"].get(name, 0)]}
                      for name in signal_names}
    mode_denials = {}
    for row in rows:
        if row["harness"] != "claude":
            continue
        mode = row["permission_mode"] or "unknown"
        bucket = mode_denials.setdefault(mode, {"denials": 0, "tool_calls": 0})
        bucket["denials"] += row["signals"].get("DENIED", 0)
        bucket["tool_calls"] += row["tool_calls"]
    for bucket in mode_denials.values():
        bucket["per_100_calls"] = round(100 * bucket["denials"] / bucket["tool_calls"], 2) if bucket["tool_calls"] else 0.0
    from .outcomes import DECISION_LABELS
    outcomes = {}
    for row in rows:
        if row["subagent"]:
            continue
        sig = row["signals"]
        marker_label = DECISION_LABELS.get((outcome_decisions or {}).get(row["session_id"])) if harness == "claude" else None
        label = ("reverted" if row["reverted"] else
                 "corrected" if sig.get("CORRECTED") and row["corrected_status"] != "unjudged" else
                 marker_label if marker_label else
                 "interrupted-only" if sig.get("INTERRUPTED") else
                 "unknown")
        outcomes[row["session_id"]] = label
    distribution = dict(Counter(outcomes.values()))
    labeled_share = 1 - distribution.get("unknown", 0) / len(outcomes) if outcomes else 0.0
    if labeled_share >= .3:
        for row in rows:
            if not row["subagent"]:
                row["outcome"] = outcomes[row["session_id"]]
    summary = {
        "harness": harness,
        "root": root,
        "since": since,
        "generated": generated,
        "thresholds": dict(THRESHOLDS),
        "sessions": len(records),
        "sessions_cached": sum(1 for r in rows if r["cached"]),
        "skipped_unchanged": skipped_unchanged,
        "subagent_sessions": sum(1 for r in records if r.subagent),
        "projects": len({r.project for r in records if r.project}),
        "host_sessions": dict(Counter(r.extra.get("host", "host1") for r in records)) if harness == "claude" else {},
        "totals": {
            "turns": sum(r.turns for r in records),
            "assistant_msgs": sum(r.assistant_msgs for r in records),
            "steps": sum(r.steps for r in records),
            "tool_calls": n_calls,
            "tool_errors": n_errors,
            "error_pct": round(100.0 * n_errors / n_calls, 1) if n_calls else 0.0,
            "wall_s": round(sum(r.wall_s or 0 for r in records), 1),
            "max_input_tokens": max(tok_in) if tok_in else None,
            "total_output_tokens": sum(tok_out) if tok_out else None,
            **_reasoning_totals(records),
        },
        "tool_histogram": tools.most_common(top_tools),
        "tool_histogram_full_n": len(tools),
        "flag_counts": {f: flag_counts.get(f, 0) for f in FLAG_ORDER},
        "signals": signal_summary,
        "denials_by_mode": mode_denials,
        "session_outcomes": {"distribution": distribution, "labeled_share": round(labeled_share, 3),
                             "used": labeled_share >= .3, "labels": outcomes},
        "flagged": len(flagged),
        "sessions_table": rows,
        "outliers": _outliers(rows),
    }
    if extra_meta:
        summary.update(extra_meta)
    return summary


def _outliers(rows: list[dict]) -> dict:
    def top(key, n=5, pred=None):
        xs = [r for r in rows if (r.get(key) or 0) > 0 and (pred is None or pred(r))]
        xs.sort(key=lambda r: -(r.get(key) or 0))
        return [{"id8": r["id8"], "project": r["project"], key: r[key], "flags": r["flags"]} for r in xs[:n]]
    return {
        "most_steps": top("steps"),
        "most_tool_errors": top("tool_errors"),
        "most_repeats": top("repeat_max", pred=lambda r: r["repeat_max"] >= 2),
        "longest_turn": top("longest_turn"),
        "largest_context": top("max_input_tokens"),
    }
