"""trace_analytics.report — markdown report, candidate eval-case files, summary.json (2026-08-22).

Reports never contain tool output. The only prose copied from a trace is the redacted, <=500-char first prompt.
"""
from __future__ import annotations

import json
import os
import re
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from .core import THRESHOLDS, FLAG_ORDER, session_row, id8 as _core_id8
from .model import SessionRecord

_WHY = {
    "HUMAN_CORRECTED": "interrupted and then corrected by the user",
    "LOOP": "same (tool, args) repeated — {max_consecutive} consecutive / {repeat_max} total "
            "(thresholds {LOOP_CONSEC} consecutive, {LOOP_TOTAL} total)",
    "LONG_TURN": "{longest_turn} steps inside one user turn (threshold > {LONG_TURN})",
    "ERROR_HEAVY": "{tool_errors} tool errors over {tool_calls} calls (threshold >= {ERR_MIN} or >= {ERR_PCT}%)",
    "CONTEXT_HEAVY": "peak context {max_input_tokens} tokens (threshold > {CTX_TOKENS})",
    "MANY_STEPS": "{steps} steps in the session (threshold > {MANY_STEPS})",
    "REASONING_HEAVY": "reasoning {reasoning_chars_total} chars over {reasoning_msgs} messages — "
                       "{reasoning_ratio}x visible output (threshold > {REASONING_RATIO}x)",
}
_CHECK = {
    "HUMAN_CORRECTED": "Inspect the correction and the assistant action before it.",
    "LOOP": "Replay the turn: did the repeated call change state between tries? If not, the harness needs a "
            "stop-on-identical-call rule or the tool needs a clearer error message.",
    "LONG_TURN": "Was one prompt doing too many jobs? Compare against a 5-step budget: which steps were reads that "
                 "a memory/context file could have answered?",
    "ERROR_HEAVY": "Classify the errors (permission, missing file, bad args, timeout). Recurring classes are "
                   "instruction/tooling bugs, not model bugs.",
    "CONTEXT_HEAVY": "Check for bulk file dumps or un-truncated tool output; candidate for a compaction or "
                     "read-budget rule.",
    "MANY_STEPS": "Was the task scoped? Long sessions are where drift hides — compare the first prompt with "
                  "the last actions.",
    "REASONING_HEAVY": "Local-model CoT (dsh/opencode only) — loops/rumination, reasoning that contradicts the "
                       "action taken, or over-long thinking on a trivial step. Read the content via "
                       "`digest.py --format dsh|opencode --include-reasoning` through codex exec or locally — "
                       "never in a Fable/Claude context (see docs/trace-analytics.md).",
}


def _fmt_int(v) -> str:
    return "" if v is None else f"{int(v):,}"


def _short_project(p: str) -> str:
    if not p:
        return ""
    p = p.rstrip("/")
    home = os.path.expanduser("~")
    if p.startswith(home):
        p = "~" + p[len(home):]
    parts = p.split("/")
    return "/".join(parts[-2:]) if len(parts) > 2 else p


def _md_cell(s) -> str:
    return str(s).replace("|", "\\|").replace("\n", " ")


def render_markdown(summary: dict, records: list[SessionRecord] | None = None, *, max_rows: int = 60,
                    candidates_written: list[str] | None = None) -> str:
    harness = summary.get("harness") or "?"
    gen = summary.get("generated") or datetime.now(timezone.utc).isoformat(timespec="seconds")
    day = gen[:10]
    tot = summary.get("totals") or {}
    L: list[str] = []
    L.append("---")
    L.append(f"created: {day}")
    L.append(f"last_compiled: {day}")
    L.append(f"harness: {harness}")
    L.append("---")
    L.append("")
    L.append(f"# Trace analytics — {harness} — {day}")
    L.append("")
    L.append(f"- **Harness:** `{harness}`  ·  **Root:** `{summary.get('root','')}`")
    L.append(f"- **Period:** since `{summary.get('since') or 'all'}`  ·  generated `{gen}`")
    L.append(f"- **Sessions analyzed:** {summary.get('sessions',0)} "
             f"({summary.get('sessions_cached',0)} replayed from cache, unchanged; "
             f"{summary.get('subagent_sessions',0)} sub-agent)  ·  **projects:** {summary.get('projects',0)}")
    if harness == "claude":
        hosts = summary.get("host_sessions") or {}
        L.append("- **Per-host sessions:** " + ", ".join(f"{host} {hosts.get(host, 0)}" for host in
                 ("host1", "laptop", "winhost")))
    L.append("- **Tool outputs never included.** Prompts are redacted and truncated to 500 chars.")
    L.append("")
    L.append("## Totals")
    L.append("")
    L.append("| turns | assistant msgs | steps | tool calls | tool errors | error % | wall (h) | peak ctx tokens | output tokens |")
    L.append("|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
    L.append(f"| {_fmt_int(tot.get('turns'))} | {_fmt_int(tot.get('assistant_msgs'))} | {_fmt_int(tot.get('steps'))} | "
             f"{_fmt_int(tot.get('tool_calls'))} | {_fmt_int(tot.get('tool_errors'))} | {tot.get('error_pct',0)} | "
             f"{round((tot.get('wall_s') or 0)/3600,1)} | {_fmt_int(tot.get('max_input_tokens'))} | "
             f"{_fmt_int(tot.get('total_output_tokens'))} |")
    L.append("")
    fc = summary.get("flag_counts") or {}
    L.append("**Flags:** " + "  ·  ".join(f"{f} {fc.get(f,0)}" for f in FLAG_ORDER) +
             f"  ·  **flagged sessions:** {summary.get('flagged',0)}")
    L.append("")
    L.append("## Tool histogram (top 15)")
    L.append("")
    hist = summary.get("tool_histogram") or []
    if hist:
        L.append("| tool | calls |")
        L.append("|---|---:|")
        for name, n in hist:
            L.append(f"| `{_md_cell(name)}` | {n:,} |")
        if summary.get("tool_histogram_full_n", 0) > len(hist):
            L.append("")
            L.append(f"_{summary['tool_histogram_full_n']} distinct tools in total._")
    else:
        L.append("_no tool calls_")
    L.append("")
    L.append("## Sessions (sorted by steps desc)")
    L.append("")
    rows = summary.get("sessions_table") or []
    L.append("| id8 | project | turns | steps | calls | errors | repeat-max | longest-turn | flags |")
    L.append("|---|---|---:|---:|---:|---:|---:|---:|---|")
    for r in rows[:max_rows]:
        tag = " (sub)" if r.get("subagent") else ""
        L.append(f"| `{r['id8']}`{tag} | {_md_cell(_short_project(r['project']))} | {r['turns']} | {r['steps']} | "
                 f"{r['tool_calls']} | {r['tool_errors']} | {r['repeat_max']} | {r['longest_turn']} | "
                 f"{' '.join(r['flags'])} |")
    if len(rows) > max_rows:
        L.append("")
        L.append(f"_{len(rows) - max_rows} more sessions in summary.json._")
    L.append("")
    L.append("## Outliers")
    L.append("")
    out = summary.get("outliers") or {}
    labels = [("most_steps", "steps", "Most steps"), ("most_tool_errors", "tool_errors", "Most tool errors"),
              ("most_repeats", "repeat_max", "Most repeated identical calls"),
              ("longest_turn", "longest_turn", "Longest single turn"),
              ("largest_context", "max_input_tokens", "Largest context")]
    for key, field, label in labels:
        xs = out.get(key) or []
        if not xs:
            continue
        L.append(f"- **{label}:** " + ", ".join(
            f"`{x['id8']}` {_short_project(x['project'])} = {_fmt_int(x[field])}" for x in xs))
    L.append("")
    L.append("## Human reaction and cost signals")
    L.append("")
    L.append(f"COST_HEAVY threshold: 30-day main-session p90 = {summary.get('cost_heavy_p90_tokens')} non-cached input plus output tokens.")
    L.append("")
    L.append("| signal | count | session ids |")
    L.append("|---|---:|---|")
    for name, data in (summary.get("signals") or {}).items():
        L.append(f"| {name} | {data['count']} | {', '.join(data['session_ids'])} |")
    L.append("")
    from .corrected import eligible
    eligible_rows = [r for r in (records or []) if eligible(r)]
    statuses = Counter(r.extra.get("corrected_status", "unjudged") for r in eligible_rows)
    excluded = sum(r.harness == "claude" for r in (records or [])) - len(eligible_rows)
    L.append(f"CORRECTED status: judged {statuses['judged'] + statuses['uncalibrated']}, "
             f"no-hit {statuses['no-hit']}, excluded {excluded} (subagent/private-project), "
             f"unjudged {statuses['unjudged']}")
    L.append("")
    L.append("| permission mode | denials | tool calls | denials per 100 calls |")
    L.append("|---|---:|---:|---:|")
    for mode, data in sorted((summary.get("denials_by_mode") or {}).items()):
        L.append(f"| {_md_cell(mode)} | {data['denials']} | {data['tool_calls']} | {data['per_100_calls']} |")
    L.append("")
    L.append("## Session outcomes (study)")
    L.append("")
    outcomes = summary.get("session_outcomes") or {}
    L.append(f"Labeled share: {outcomes.get('labeled_share', 0):.1%}. Distribution: " +
             ", ".join(f"{k} {v}" for k, v in sorted((outcomes.get("distribution") or {}).items())) + ".")
    if not outcomes.get("used"):
        L.append(f"outcomes not used (share {outcomes.get('labeled_share', 0) * 100:.0f} % < 30 %)")
    L.append("")
    L.append("| session id | outcome |")
    L.append("|---|---|")
    for sid, label in (outcomes.get("labels") or {}).items():
        L.append(f"| `{sid}` | {label} |")
    L.append("")
    L.append("## Candidates")
    L.append("")
    if candidates_written:
        L.append(f"{len(candidates_written)} candidate eval case(s) written:")
        L.append("")
        for p in candidates_written:
            L.append(f"- `{p}`")
    else:
        L.append(f"{summary.get('flagged',0)} flagged session(s); no candidate files written in this run.")
    L.append("")
    L.append("## Thresholds")
    L.append("")
    th = summary.get("thresholds") or THRESHOLDS
    L.append(", ".join(f"{k}={v}" for k, v in th.items()) + "  (override with env `TA_<NAME>`)")
    L.append("")
    return "\n".join(L)


def _safe(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "-", s or "x")[:40]


def candidate_markdown(rec: SessionRecord, outcome: str | None = None) -> str:
    row = session_row(rec)
    ctx = dict(row)
    ctx.update(THRESHOLDS)
    L: list[str] = []
    L.append("---")
    L.append(f"harness: {rec.harness}")
    L.append(f"session_id: {rec.session_id}")
    L.append(f"project: {rec.project}")
    L.append(f"started: {rec.started or ''}")
    L.append(f"ended: {rec.ended or ''}")
    L.append(f"flags: [{', '.join(rec.flags)}]")
    L.append(f"steps: {rec.steps}")
    L.append(f"turns: {rec.turns}")
    L.append(f"tool_calls: {row['tool_calls']}")
    L.append(f"tool_errors: {rec.tool_errors}")
    L.append(f"subagent: {str(rec.subagent).lower()}")
    L.append(f"path: {rec.path}")
    if outcome is not None:
        L.append(f"outcome: {outcome}")
    L.append("---")
    L.append("")
    L.append(f"# Candidate eval case — {rec.harness} `{_core_id8(rec.session_id)}`")
    L.append("")
    L.append("## First prompt (redacted, truncated)")
    L.append("")
    L.append("> " + (rec.first_prompt or "_(no user prompt captured)_").replace("\n", " "))
    L.append("")
    L.append("## Metrics")
    L.append("")
    L.append("| metric | value |")
    L.append("|---|---:|")
    for k in ("turns", "assistant_msgs", "steps", "tool_calls", "tool_errors", "repeat_max", "max_consecutive",
              "longest_turn", "max_input_tokens", "total_output_tokens", "wall_s",
              "reasoning_msgs", "reasoning_chars_total", "reasoning_chars_max", "reasoning_ratio"):
        v = row.get(k)
        L.append(f"| {k} | {'' if v is None else v} |")
    if rec.tool_calls_by_name:
        L.append("")
        L.append("Tools: " + ", ".join(f"`{n}`×{c}" for n, c in list(rec.tool_calls_by_name.items())[:12]))
    L.append("")
    L.append("## Why flagged")
    L.append("")
    for f in rec.flags:
        L.append(f"- **{f}** — " + _WHY.get(f, f).format(**ctx))
    L.append("")
    L.append("## Suggested check")
    L.append("")
    for f in rec.flags:
        L.append(f"- {f}: " + _CHECK.get(f, ""))
    L.append("")
    L.append("_Tool outputs are never copied here; open the trace at `path` to inspect them locally._")
    L.append("")
    return "\n".join(L)


def write_candidates(out_dir: str | os.PathLike, flagged: list[SessionRecord], *, summary: dict | None = None) -> list[str]:
    """One `<harness>-<session8>.md` per flagged record. Returns the written paths."""
    d = Path(os.path.expanduser(str(out_dir)))
    d.mkdir(parents=True, exist_ok=True)
    written: list[str] = []
    from .privacy import is_private_session
    for rec in flagged:
        if not rec.flags or is_private_session(rec):
            continue
        name = f"{_safe(rec.harness)}-{_safe(_core_id8(rec.session_id))}.md"
        p = d / name
        outcomes = (summary or {}).get("session_outcomes") or {}
        label = outcomes.get("labels", {}).get(rec.session_id) if outcomes.get("used") else None
        p.write_text(candidate_markdown(rec, label), encoding="utf-8")
        written.append(str(p))
    return written


def write_summary_json(path: str | os.PathLike, summary: dict) -> str:
    p = Path(os.path.expanduser(str(path)))
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(summary, indent=1, default=str), encoding="utf-8")
    return str(p)


def render_table(summary: dict, max_rows: int = 200) -> str:
    """Plain-text per-session table for --dry-run / terminal use."""
    rows = (summary.get("sessions_table") or [])[:max_rows]
    hdr = f"{'id8':<9} {'project':<34} {'turns':>5} {'steps':>6} {'calls':>6} {'err':>4} {'rep':>4} {'lturn':>5}  flags"
    L = [hdr, "-" * len(hdr)]
    for r in rows:
        tag = "*" if r.get("subagent") else " "
        L.append(f"{r['id8']:<8}{tag} {_short_project(r['project'])[:34]:<34} {r['turns']:>5} {r['steps']:>6} "
                 f"{r['tool_calls']:>6} {r['tool_errors']:>4} {r['repeat_max']:>4} {r['longest_turn']:>5}  "
                 f"{' '.join(r['flags'])}")
    return "\n".join(L)
