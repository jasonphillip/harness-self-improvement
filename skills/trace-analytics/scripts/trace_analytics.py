#!/usr/bin/env python3
"""trace_analytics.py — cross-harness agent-trace analytics CLI (2026-08-22).

  trace_analytics.py --format claude|codex|opencode|dsh [--root PATH] [--since 7d] [--out DIR] [--state FILE]
                     [--candidates DIR] [--json] [--dry-run] [--no-changelog] [--no-cache]
  trace_analytics.py --all-formats [...]          # claude + codex (+ opencode/dsh when their readers exist)

Readers are imported lazily: a missing reader (e.g. reader_opencode.py not yet written) prints
"reader not available" and exits 0 for that format. Local-only, read-only over the trace stores.
Reports never include tool output. Exit 0; prints the report path; --dry-run prints the per-session table.
Cache: unchanged files replay from the state file (--state; --no-cache ignores it); replayed records are
RE-FLAGGED under the current TA_* thresholds by core.analyze (2026-08-22), and entries with an older
core.CACHE_VERSION are re-parsed — so changing a threshold never needs --no-cache.
"""
from __future__ import annotations

import argparse
import importlib
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

from lib.trace_analytics import core, report, corrected, outcomes  # noqa: E402
from lib.trace_analytics.model import HARNESSES, SessionRecord  # noqa: E402

WIKI = os.path.expanduser(os.environ.get("TRACE_WIKI", "~/trace-wiki"))
DEFAULT_OUT = os.path.join(WIKI, "claude-auto/trace-analytics")
DEFAULT_STATE_DIR = os.path.expanduser("~/.local/state/trace-analytics")
CHANGELOG = os.path.join(WIKI, "CHANGELOG.md")
DEFAULT_ROOTS = {
    "claude": "~/.claude/projects",
    "codex": "~/.codex/sessions",
    "opencode": os.environ.get("OPENCODE_DB", "~/.local/share/opencode/opencode.db"),
    "dsh": os.path.join(os.environ.get("DSH_HOME", "~/.dsh"), "sessions"),
}


def parse_since(s: str | None, now: datetime | None = None) -> datetime | None:
    """'7d' | '24h' | '2w' | '90m' | ISO date/datetime | 'all'/'' -> aware UTC datetime (or None)."""
    if not s or s.lower() in ("all", "none", "0"):
        return None
    now = now or datetime.now(timezone.utc)
    m = re.fullmatch(r"(\d+(?:\.\d+)?)([smhdw])", s.strip().lower())
    if m:
        n = float(m.group(1))
        unit = m.group(2)
        mult = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}[unit]
        return now - timedelta(seconds=n * mult)
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        raise SystemExit(f"trace-analytics: cannot parse --since {s!r} (want 7d / 24h / 2w / ISO date)")
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def load_reader(fmt: str):
    name = f"lib.trace_analytics.reader_{fmt}"
    try:
        return importlib.import_module(name)
    except ModuleNotFoundError as e:
        if e.name == name:          # the reader itself is absent (another agent may still be writing it)
            return None
        raise                       # the reader exists but one of ITS deps is missing — surface that


def load_state(path: Path) -> dict:
    try:
        d = json.loads(path.read_text())
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def save_state(path: Path, state: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(state, default=str))
    os.replace(tmp, path)


def _rec_dt(rec: SessionRecord) -> datetime | None:
    for s in (rec.ended, rec.started):
        if s:
            try:
                dt = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
                return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
            except ValueError:
                continue
    return None


def changelog_insert(line: str, path: str = CHANGELOG, day: str | None = None) -> bool:
    """Insert `line` at the top of today's `## YYYY-MM-DD` section (create the section, descending order)."""
    p = Path(os.path.expanduser(path))
    if not p.exists():
        return False
    day = day or datetime.now().strftime("%Y-%m-%d")
    text = p.read_text(encoding="utf-8")
    lines = text.split("\n")
    header = f"## {day}"
    try:
        i = lines.index(header)
        lines.insert(i + 1, line)
    except ValueError:
        # find first day-section; insert a new section before the first one whose date < day
        idx = None
        for j, ln in enumerate(lines):
            m = re.match(r"^## (\d{4}-\d{2}-\d{2})\s*$", ln)
            if m:
                if m.group(1) < day:
                    idx = j
                    break
        block = [header, line, ""]
        if idx is None:
            # no older section found → append a new section at the very end of the day-sections
            # (after any trailing content); keep it above nothing else by appending at end
            if lines and lines[-1] != "":
                lines.append("")
            lines.extend(block)
        else:
            lines[idx:idx] = block
    p.write_text("\n".join(lines), encoding="utf-8")
    return True


def run_format(fmt: str, args) -> dict | None:
    reader = load_reader(fmt)
    if reader is None or not hasattr(reader, "iter_sessions"):
        print(f"[{fmt}] reader not available (lib/trace_analytics/reader_{fmt}.py missing) — skipped")
        return None
    roots = ([os.path.expanduser(p) for p in args.roots.split(",") if p.strip()] if fmt == "claude" and args.roots
             else [os.path.expanduser(args.root)] if args.root else
             list(reader.DEFAULT_ROOTS) if fmt == "claude" else
             [getattr(reader, "DEFAULT_ROOT", None) or DEFAULT_ROOTS.get(fmt, "")])
    root = ",".join(roots) if fmt == "claude" else roots[0]
    if not any(os.path.exists(p) for p in roots):
        print(f"[{fmt}] root not found: {root} — skipped")
        return None
    since = parse_since(args.since)
    now = datetime.now(timezone.utc)
    gen = now.isoformat(timespec="seconds")
    day = now.astimezone().strftime("%Y-%m-%d")

    state_path = Path(os.path.expanduser(args.state)) if args.state else Path(DEFAULT_STATE_DIR) / f"{fmt}.json"
    state = {} if args.no_cache else load_state(state_path)

    t0 = datetime.now()
    records: list[SessionRecord] = []
    cohort_records: list[SessionRecord] = []
    n_seen = 0
    scan_since = min(since, now - timedelta(days=30)) if fmt == "claude" and since else since
    source = reader.iter_roots(roots, since=scan_since, state=state) if fmt == "claude" else reader.iter_sessions(root, since=scan_since, state=state)
    for rec in source:
        n_seen += 1
        if fmt == "claude":
            cohort_records.append(rec)
        if since is not None:
            dt = _rec_dt(rec)
            if dt is not None and dt < since:
                continue
        records.append(rec)
    core.analyze(cohort_records if fmt == "claude" else records)
    if fmt == "claude":
        if args.no_judge:
            for rec in records:
                rec.extra["corrected"] = int(rec.extra.get("corrected_prefilter") or 0) if corrected.eligible(rec) else 0
                rec.extra["corrected_status"] = "unjudged"
        else:
            try:
                corrected.judge(records, run_cap=args.run_cap_usd)
            except Exception as exc:
                print(f"[claude] correction judge failed: {type(exc).__name__}; eligible hits remain unjudged",
                      file=sys.stderr)
    p90 = core.apply_human_signals(records, now=now, cohort_records=cohort_records if fmt == "claude" else None)
    # write analyzed records back into the state (only for entries using the {"mtime": ...} dict convention)
    if not args.no_cache:
        for rec in (cohort_records if fmt == "claude" else records):
            ent = state.get(rec.path)
            if isinstance(ent, dict) and "mtime" in ent:
                ent["record"] = core.record_to_cache(rec)
    skipped_cached = sum(1 for r in records if isinstance(r.extra, dict) and r.extra.get("cached"))
    elapsed = (datetime.now() - t0).total_seconds()

    summary = core.summarize(records, harness=fmt, root=root, since=args.since, generated=gen,
                             skipped_unchanged=skipped_cached,
                             outcome_decisions=outcomes.read_decisions() if fmt == "claude" else None,
                             extra_meta={"elapsed_s": round(elapsed, 1), "files_seen": n_seen,
                                         "cost_heavy_p90_tokens": p90,
                                         "state_file": str(state_path)})
    flagged = [r for r in records if r.flags]
    # optional narrowing of which flags make a session a candidate (default: any flag, per SPEC)
    cand_flags = (args.candidate_flags or os.environ.get("TA_CANDIDATE_FLAGS") or "").strip()
    if cand_flags:
        want = {f.strip().upper() for f in cand_flags.split(",") if f.strip()}
        candidates = [r for r in flagged if want & set(r.flags)]
    else:
        candidates = flagged

    if args.dry_run:
        print(f"[{fmt}] root={root} since={args.since or 'all'} files_seen={n_seen} sessions={len(records)} "
              f"(cached {skipped_cached}) flagged={len(flagged)} elapsed={elapsed:.1f}s")
        if fmt == "claude":
            hosts = summary["host_sessions"]
            print("per-host sessions: " + ", ".join(f"{name} {hosts.get(name, 0)}" for name in
                  ("host1", "laptop", "winhost")))
        print(report.render_table(summary))
        t = summary["totals"]
        print(f"totals: turns={t['turns']} steps={t['steps']} calls={t['tool_calls']} errors={t['tool_errors']} "
              f"flags={summary['flag_counts']}")
        if args.json:
            print(json.dumps(summary, default=str)[:200000])
        # persist parsed records even on dry-run so the next real run is fast (state has no report side effects)
        if not args.no_cache:
            save_state(state_path, state)
        return summary

    out_dir = Path(os.path.expanduser(args.out or DEFAULT_OUT))
    out_dir.mkdir(parents=True, exist_ok=True)
    cand_dir = Path(os.path.expanduser(args.candidates)) if args.candidates else out_dir / "candidates"
    written = report.write_candidates(cand_dir, candidates, summary=summary)
    summary["candidates_written"] = written
    md = report.render_markdown(summary, records, candidates_written=written)
    report_path = out_dir / f"{fmt}-{day}.md"
    report_path.write_text(md, encoding="utf-8")
    json_path = report.write_summary_json(out_dir / f"{fmt}-{day}.summary.json", summary)
    report.write_summary_json(out_dir / f"{fmt}-summary.json", summary)  # latest pointer for timers/retro
    if not args.no_cache:
        save_state(state_path, state)
    print(str(report_path))
    print(f"[{fmt}] outcome distribution: {summary['session_outcomes']['distribution']}; "
          f"labeled share: {summary['session_outcomes']['labeled_share']:.1%}")
    if args.json:
        print(json.dumps({k: v for k, v in summary.items() if k != "sessions_table"}, default=str))
    t = summary["totals"]
    print(f"[{fmt}] sessions={len(records)} (cached {skipped_cached}) steps={t['steps']} calls={t['tool_calls']} "
          f"errors={t['tool_errors']} flagged={len(flagged)} candidates={len(written)} elapsed={elapsed:.1f}s "
          f"json={json_path}")
    if not args.no_changelog:
        rel = str(report_path).replace(WIKI.rstrip("/") + "/", "")
        line = (f"- {datetime.now().strftime('%Y-%m-%d %H:%M')} | research | {rel} | trace-analytics {fmt}: "
                f"{len(records)} sessions since {args.since or 'all'}, {t['steps']} steps, {t['tool_calls']} calls, "
                f"{t['tool_errors']} errors, {len(flagged)} flagged ({len(written)} candidates)")
        if changelog_insert(line):
            print(f"[{fmt}] CHANGELOG line inserted")
    return summary


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Cross-harness agent-trace analytics (local, read-only).")
    ap.add_argument("--format", choices=HARNESSES, help="trace format / harness")
    ap.add_argument("--all-formats", action="store_true", help="run claude + codex (+ opencode/dsh if readers exist)")
    ap.add_argument("--root", help="trace store root (default per format)")
    ap.add_argument("--roots", help="Claude roots in priority order, comma separated; overrides defaults")
    ap.add_argument("--since", default="7d", help="window: 7d | 24h | 2w | ISO | all (default 7d)")
    ap.add_argument("--out", help=f"report dir (default {DEFAULT_OUT})")
    ap.add_argument("--state", help=f"state file (default {DEFAULT_STATE_DIR}/<format>.json)")
    ap.add_argument("--candidates", help="candidate dir (default <out>/candidates)")
    ap.add_argument("--candidate-flags", help="comma list of flags that qualify a session as a candidate "
                    "(default: any flag; env TA_CANDIDATE_FLAGS)")
    ap.add_argument("--json", action="store_true", help="also print summary JSON")
    ap.add_argument("--dry-run", action="store_true", help="print the per-session table only; no files, no changelog")
    ap.add_argument("--no-changelog", action="store_true", help="do not insert the wiki CHANGELOG line")
    ap.add_argument("--no-cache", action="store_true", help="ignore and do not write the state file")
    ap.add_argument("--no-judge", action="store_true", help="keep correction prefilter only; label it unjudged")
    ap.add_argument("--run-cap-usd", type=float, default=1.0, help="classifier cap (weekly default $1; backfill max $3)")
    ap.add_argument("command", nargs="?", choices=["calibrate-corrected"])
    ap.add_argument("--sample", type=int, default=30)
    ap.add_argument("--labeled")
    args = ap.parse_args(argv)
    if args.command == "calibrate-corrected":
        if args.labeled:
            print(json.dumps(corrected.calibrate(args.labeled, run_cap=args.run_cap_usd)))
            return 0
        if not args.out:
            ap.error("calibrate-corrected --sample needs --out PATH")
        reader = load_reader("claude")
        roots = ([os.path.expanduser(p.strip()) for p in args.roots.split(",") if p.strip()] if args.roots else
                 [os.path.expanduser(args.root)] if args.root else list(reader.DEFAULT_ROOTS))
        records = list(reader.iter_roots(roots, since=parse_since(args.since)))
        print(f"calibration sample: {corrected.sample(records, args.out, count=args.sample)} rows in {args.out}")
        return 0
    if not args.format and not args.all_formats:
        ap.error("need --format or --all-formats")
    core.reload_thresholds()
    fmts = list(HARNESSES) if args.all_formats else [args.format]
    if args.all_formats and args.root:
        ap.error("--root applies to a single --format")
    for f in fmts:
        try:
            run_format(f, args)
        except KeyboardInterrupt:
            raise
        except Exception as e:  # one harness must not kill the others in --all-formats
            print(f"[{f}] FAILED: {type(e).__name__}: {e}", file=sys.stderr)
            if not args.all_formats:
                raise
    return 0


if __name__ == "__main__":
    sys.exit(main())
