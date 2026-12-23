#!/usr/bin/env python3
"""Recount the sessions: who started each one, and the tracked mistakes among sessions the user started.

Why this exists (2026-12-23): the loop's reports count every session file that is not a subagent's.
Most of those files are headless runs (eval runs, timers, runs that another session started) or empty
files. No tracked mistake was found in any of them, so they only make a rate per 100 sessions smaller,
and by a different amount in each month. The loop's before/after report also counted hits, not sessions.

It reads the same roots as the monthly review (`skills/trace-triage/scripts/archive_mine.py`; set
TRACE_ARCHIVE_CLAUDE_ROOTS and TRACE_ARCHIVE_CODEX_ROOT for other places) and writes in this folder:

  session_census.csv    per month: files the loop counted, and who started them
  session_machines.csv  sessions the user started, by kind of machine
  monthly_models.csv    which models wrote the replies in those sessions, by month
  monthly_rates.csv     per detector and month: sessions the user started, and those with the mistake
  rule_effect.csv       28 days before and after each rule was loaded: the loop's count and the recount

Load dates, removal dates and detector precision come from rules_loaded.csv.

Usage (my run of 2026-12-23, with the names of my own session roots):
  python3 results/recount_sessions.py --until 2026-12-22 --app-hosts laptop,winhost \\
      --machines "NVIDIA DGX Spark=live,host0,host1;laptop=laptop;Windows PC=winhost"
On your own sessions, write somewhere else so that the published files stay as they are:
  python3 results/recount_sessions.py --out /tmp/recount
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from collections import Counter
from datetime import date, timedelta
from math import comb
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "skills/trace-triage/scripts"))

from lib.trace_analytics import detectors, origin, reader_claude, reader_codex, rule_effect  # noqa: E402
from lib.trace_analytics.privacy import is_private_session  # noqa: E402
import archive_mine  # noqa: E402
import rule_effect_cli  # noqa: E402

SIGNATURES = {slug: d for slug, d in detectors.DETECTORS.items() if d.kind == "signature"}


def first_session_id(path: Path) -> str:
    """The id that `reader_claude.parse_file` gives a main session: the first sessionId, else the file stem."""
    with path.open(encoding="utf-8", errors="replace") as stream:
        for line in stream:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict) and row.get("sessionId"):
                return str(row["sessionId"])
    return path.stem


def scan(app_hosts: set[str]) -> list[dict]:
    """One row per main session, with the same roots, order, duplicate rule and private filter as the monthly review."""
    claude_roots, codex_root = archive_mine.roots()
    rows: list[dict] = []
    seen: set[str] = set()
    for index, root in enumerate(claude_roots):
        root = Path(root)
        if not root.exists():
            continue
        label = "live" if index == 0 else root.name
        for path in reader_claude.iter_files(str(root)):
            if reader_claude._is_subagent_path(path) or is_private_session(path):
                continue
            session_id = first_session_id(path)
            if session_id in seen:
                continue
            seen.add(session_id)
            rec = reader_claude.parse_file(path)
            if is_private_session(rec) or not rec.session_id:
                continue
            trace = detectors.parse_trace(path)
            rows.append({
                "harness": "claude", "root": label, "live": index == 0, "month": archive_mine.record_month(rec),
                "first_day": (rec.started or rec.ended or "")[:10], "last_day": trace.timestamp[:10],
                "prompts": rec.turns, "models": trace.models,
                "who": origin.started_by("claude", origin.claude_start(path), app_host=label in app_hosts),
                "hits": {slug: len(d.fn(trace)) for slug, d in SIGNATURES.items()},
            })
    seen_codex: set[str] = set()
    for rec in reader_codex.iter_sessions(str(codex_root)):
        if rec.subagent or is_private_session(rec) or not rec.session_id or rec.session_id in seen_codex:
            continue
        seen_codex.add(rec.session_id)
        trace = detectors.parse_codex_trace(Path(rec.path))
        rows.append({
            "harness": "codex", "root": "live", "live": True, "month": archive_mine.record_month(rec),
            "first_day": (rec.started or rec.ended or "")[:10], "last_day": (rec.ended or rec.started or "")[:10],
            "prompts": rec.turns, "models": {},
            "who": origin.started_by("codex", {"originator": rec.extra.get("originator")}),
            "hits": {slug: len(d.fn(trace)) for slug, d in SIGNATURES.items()},
        })
    return rows


def exact_p(a: int, b: int, c: int, d: int) -> float:
    """Two-sided Fisher exact test for the table [[a, b], [c, d]]."""
    n1, n2, k = a + b, c + d, a + c

    def prob(x: int) -> float:
        return comb(n1, x) * comb(n2, k - x) / comb(n1 + n2, k)

    observed = prob(a)
    return sum(prob(x) for x in range(max(0, k - n2), min(k, n1) + 1) if prob(x) <= observed * (1 + 1e-9))


def model_mix(sessions: list[dict]) -> str:
    counts: Counter = Counter()
    for row in sessions:
        counts.update(row["models"])
    return rule_effect.format_model_mix(dict(counts))


OUT = HERE


def write(name: str, header: list[str], body: list[list]) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    with (OUT / name).open("w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream, lineterminator="\n")
        writer.writerow(header)
        writer.writerows(body)
    print(f"{OUT / name}: {len(body)} rows")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--until", default=date.today().isoformat(), help="last day to count (YYYY-MM-DD)")
    parser.add_argument("--app-hosts", default="laptop,winhost",
                        help="root folder names of machines where queued prompts come from the desktop app")
    parser.add_argument("--machines", default="",
                        help='kinds of machine for session_machines.csv: "KIND=root,root;KIND=root"')
    parser.add_argument("--out", type=Path, default=HERE,
                        help="folder for the CSV files (default: this folder, which holds my own numbers)")
    args = parser.parse_args(argv)
    global OUT
    OUT = args.out
    until = date.fromisoformat(args.until)
    app_hosts = {name for name in args.app_hosts.split(",") if name}

    rows = [r for r in scan(app_hosts) if r["month"] and r["first_day"] and r["first_day"] <= args.until]
    for r in rows:
        r["mine"] = r["who"] == origin.USER and r["prompts"] >= 1
    mine = [r for r in rows if r["mine"]]
    months = sorted({r["month"] for r in rows})
    with (HERE / "rules_loaded.csv").open(newline="", encoding="utf-8") as stream:
        rules = {r["rule"]: r for r in csv.DictReader(stream)}

    # 1. census: what the loop counted as main sessions
    body = []
    for month in months:
        in_month = [r for r in rows if r["month"] == month]
        who = Counter(r["who"] for r in in_month)
        body.append([month, min(r["first_day"] for r in in_month), max(r["first_day"] for r in in_month), len(in_month),
                     who[origin.USER], who[origin.SCRIPT], who[origin.SESSION], who[origin.EMPTY], who[origin.UNKNOWN],
                     sum(r["month"] == month for r in mine)])
    write("session_census.csv", ["month", "first_day", "last_day", "files_the_loop_counted", "started_by_me",
                                 "started_by_a_script", "started_by_another_session", "empty_files", "unknown",
                                 "started_by_me_with_a_prompt"], body)

    # 2. machines
    kinds: dict[str, str] = {}
    for part in filter(None, args.machines.split(";")):
        kind, _, names = part.partition("=")
        kinds.update({name.strip(): kind.strip() for name in names.split(",") if name.strip()})
    by_kind = Counter(kinds.get(r["root"], r["root"]) for r in mine)
    write("session_machines.csv", ["machine", "sessions_i_started", "percent"],
          [[kind, n, f"{100 * n / len(mine):.1f}"] for kind, n in by_kind.most_common()])

    # 2b. which models wrote the replies in those sessions, by month (Claude Code sessions carry the model name)
    body = []
    for month in months:
        counts: Counter = Counter()
        for r in mine:
            if r["month"] == month:
                counts.update({name: n for name, n in r["models"].items() if name != "<synthetic>"})
        total = sum(counts.values())
        body += [[month, name, n, f"{100 * n / total:.1f}"] for name, n in counts.most_common()]
    write("monthly_models.csv", ["month", "model", "replies", "percent"], body)

    # 3. monthly rate of each tracked mistake, over sessions the user started
    per_month = Counter(r["month"] for r in mine)
    body = []
    for slug in sorted(SIGNATURES):
        rule = rules.get(slug, {})
        loaded, removed = rule.get("loaded", ""), rule.get("removed", "")
        for month in months:
            with_hit = sum(r["month"] == month and r["hits"][slug] > 0 for r in mine)
            if removed and month > removed[:7]:
                status = "removed"
            elif removed and month == removed[:7]:
                status = f"removed on {removed}"
            elif loaded and month > loaded[:7]:
                status = "loaded"
            elif loaded and month == loaded[:7]:
                status = f"loaded on {loaded}"
            else:
                status = "not loaded"
            body.append([slug, month, per_month[month], with_hit,
                         f"{100 * with_hit / per_month[month]:.1f}" if per_month[month] else "", status,
                         rule.get("detector_precision", "")])
    write("monthly_rates.csv", ["mistake_detector", "month", "sessions_i_started", "sessions_with_the_mistake",
                                "per_100", "rule_status", "detector_precision"], body)
    stray = {slug: sum(r["hits"][slug] > 0 for r in rows if not r["mine"]) for slug in SIGNATURES}
    print("sessions with a hit that the user did not start:", stray)

    # 4. before and after: the loop's own count, then the recount
    loop_sessions = list(rule_effect_cli.load_sessions())
    loop_mine = {id(s) for s in loop_sessions
                 if origin.started_by("claude", origin.claude_start(Path(s.path))) == origin.USER}
    live_mine = [r for r in mine if r["harness"] == "claude" and r["live"] and r["last_day"]]
    body = []
    for slug in sorted(SIGNATURES):
        rule = rules.get(slug)
        if not rule or not rule.get("loaded"):
            continue
        loaded = date.fromisoformat(rule["loaded"])
        hits = [hit for session in loop_sessions for hit in SIGNATURES[slug].fn(session)]
        loop = rule_effect.compute({"promoted_date": rule["loaded"]}, loop_sessions, hits, until)
        start, end = loaded - timedelta(days=28), min(until + timedelta(days=1), loaded + timedelta(days=28))
        loop_days = [(date.fromisoformat(s.timestamp[:10]), id(s) in loop_mine) for s in loop_sessions]
        loop_before_mine = sum(mine_ and start <= day < loaded for day, mine_ in loop_days)
        loop_after_mine = sum(mine_ and loaded <= day < end for day, mine_ in loop_days)
        before = [r for r in live_mine if start <= date.fromisoformat(r["last_day"]) < loaded]
        after = [r for r in live_mine if loaded <= date.fromisoformat(r["last_day"]) < end]
        b_hit = sum(r["hits"][slug] > 0 for r in before)
        a_hit = sum(r["hits"][slug] > 0 for r in after)
        body.append([slug, rule["loaded"], start.isoformat(), (end - timedelta(days=1)).isoformat(),
                     loop["before_hits"], loop["before_sessions"], loop_before_mine,
                     loop["after_hits"], loop["after_sessions"], loop_after_mine,
                     b_hit, len(before), f"{100 * b_hit / len(before):.1f}" if before else "",
                     a_hit, len(after), f"{100 * a_hit / len(after):.1f}" if after else "",
                     f"{exact_p(b_hit, len(before) - b_hit, a_hit, len(after) - a_hit):.3f}" if before and after else "",
                     model_mix(before), model_mix(after), rule.get("detector_precision", "")])
    write("rule_effect.csv", ["rule", "loaded", "window_start", "window_end",
                              "loop_before_hits", "loop_before_files", "loop_before_files_i_started",
                              "loop_after_hits", "loop_after_files", "loop_after_files_i_started",
                              "before_sessions_with_the_mistake", "before_sessions", "before_per_100",
                              "after_sessions_with_the_mistake", "after_sessions", "after_per_100", "exact_test_p",
                              "before_model_mix", "after_model_mix", "detector_precision"], body)
    print(f"{len(rows)} files the loop counts, {len(mine)} sessions the user started with a prompt, until {args.until}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
