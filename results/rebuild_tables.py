#!/usr/bin/env python3
"""Rebuild results/README.md from the CSV files in this folder.

Usage: python3 results/rebuild_tables.py
Every number in the tables comes from a CSV row. Nothing else is read.
"""
from __future__ import annotations

import csv
from collections import Counter, defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent


def rows(name: str) -> list[dict[str, str]]:
    with (HERE / name).open(newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def table(header: list[str], body: list[list[object]]) -> str:
    lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    lines += ["| " + " | ".join(str(c) for c in r) + " |" for r in body]
    return "\n".join(lines)


def replay_tables() -> list[str]:
    runs = rows("replay_runs.csv")
    out = []
    for test, unit_name in (("with/without", "tasks"), ("real-session replay", "real cases")):
        groups: dict[tuple[str, str, str], dict[str, list[int]]] = defaultdict(lambda: {"with": [0, 0], "without": [0, 0]})
        units: dict[tuple[str, str, str], set[str]] = defaultdict(set)
        for r in runs:
            if r["test"] != test:
                continue
            key = (r["date"], r["rule"], r["model"])
            groups[key][r["arm"]][0] += int(r["violation"])
            groups[key][r["arm"]][1] += 1
            units[key].add(r["scenario_or_case"])
        body = [[d, rule, model, len(units[(d, rule, model)]),
                 f"{g['without'][0]} of {g['without'][1]}", f"{g['with'][0]} of {g['with'][1]}"]
                for (d, rule, model), g in sorted(groups.items())]
        out.append(table(["date", "rule", "model", unit_name, "violations without the rule", "violations with the rule"], body))
    return out


def main() -> None:
    parts = ["# Results", "",
             "Every table below is rebuilt from the CSV files in this folder by `python3 results/rebuild_tables.py`.",
             "The condition of each number is in its row. Session ids, prompts and file paths are not published;",
             "a real session appears as `case-1`, `case-2`.", ""]
    w, p = replay_tables()
    parts += ["## With and without one rule, on synthetic tasks", "",
              "Each task ran with the rule in the context and without it, in a Claude Code profile that holds no other",
              "lesson rules. A violation is the mistake that the rule names. The rows are in `replay_runs.csv`.", "", w, ""]
    parts += ["## With and without one rule, on real sessions that had failed", "",
              "A recorded session is resumed at the step before the mistake. Write tools are denied. The first reply",
              "is checked by the same detector that found the mistake in the record. The rows are in `replay_runs.csv`.", "", p, ""]
    eff = rows("rule_effect.csv")
    parts += ["## Mistake rate before and after a rule was loaded", "",
              "Rates are sessions with a detector hit per 100 main sessions, 28 days before and up to 28 days after.",
              "The model mix changed between the two windows; both mixes are in `rule_effect.csv`.", "",
              table(["rule", "before", "after", "detector precision", "verdict of the report"],
                    [[r["rule"], f"{r['before_hits']} of {r['before_sessions']} ({r['before_per_100']} per 100)",
                      f"{r['after_hits']} of {r['after_sessions']} ({r['after_per_100']} per 100)",
                      r["detector_precision"], r["verdict"]] for r in eff]), ""]
    prec = rows("detector_precision.csv")
    parts += ["## Precision of the detectors and of the judge", "",
              "A second model read each sampled hit and marked it right or wrong. A detector below 0.7 cannot retire a rule.", "",
              table(["rule", "kind", "labelled hits", "precision", "date"],
                    [[r["rule"], r["kind"], r["labelled_hits"] or "see the last row", r["precision"], r["date"]] for r in prec]), ""]
    monthly = rows("monthly_rates.csv")
    months = sorted({r["month"] for r in monthly})
    body = []
    for det in sorted({r["mistake_detector"] for r in monthly}):
        cells = {r["month"]: r["sessions_with_hit_per_100"] + ("*" if r["rule_loaded_this_month"] == "yes" else "")
                 for r in monthly if r["mistake_detector"] == det}
        body.append([det] + [cells.get(m, "") for m in months])
    sessions = {r["month"]: r["main_sessions"] for r in monthly}
    body.insert(0, ["main sessions"] + [sessions[m] for m in months])
    parts += ["## Monthly rate of each tracked mistake", "",
              "Sessions with a hit per 100 main sessions. A `*` marks the month in which the rule was loaded.", "",
              table(["detector"] + months, body), ""]
    status = rows("replay_status_by_day.csv")
    by_day: dict[str, Counter[str]] = defaultdict(Counter)
    for r in status:
        by_day[r["date"]][r["status"]] += int(r["runs"])
    parts += ["## Health of the replay job, by day", "",
              "`ok` is a valid run. The weekly job started the runs of 12 October to 21 December.", "",
              table(["date", "valid runs", "runs that ended in an error"],
                    [[d, c.get("ok", 0), sum(v for k, v in c.items() if k != "ok")] for d, c in sorted(by_day.items())]), ""]
    lessons = rows("lessons.csv")
    states = Counter(r["state_2026-12-23"] for r in lessons)
    parts += ["## The lessons the loop wrote", "",
              f"{len(lessons)} lessons are in `lessons.csv` with their rule text. On 2026-12-23 the states were "
              + ", ".join(f"{k} {v}" for k, v in sorted(states.items())) + ".", ""]
    bench = rows("bench_scores.csv")
    props = Counter(r["patch_target"] for r in rows("patch_proposals.csv"))
    parts += ["## Nightly benchmark and the patch proposals", "",
              f"{len(bench)} nights with valid verifiers, {bench[0]['date']} to {bench[-1]['date']}. The mean reward per night ran from "
              f"{min(float(r['mean_reward_valid']) for r in bench):.3f} to {max(float(r['mean_reward_valid']) for r in bench):.3f}."
              " The rows are in `bench_scores.csv` and `patch_proposals.csv`.", "",
              table(["patch target named by the proposal", "nights"], [[k, v] for k, v in props.most_common()]), ""]
    board = rows("local_harness_scoreboard.csv")
    themes = Counter((r["status"], r["theme"]) for r in rows("local_harness_lessons.csv"))
    parts += ["## Local-model harness, weekly review", "",
              table(["week", "done checks passed", "eval cases passed", "lessons applied", "lessons proposed"],
                    [[r["week"], f"{r['done_checks_passed']} of {r['done_checks_total']}",
                      f"{r['eval_cases_passed']} of {r['eval_cases_total']}" if r["eval_cases_total"] else "",
                      r["lessons_applied"], r["lessons_proposed"]] for r in board]), "",
              "On 2026-12-23 the lesson files were " + ", ".join(f"{n} {s} ({t})" for (s, t), n in sorted(themes.items())) + ".", ""]
    maint = rows("maintenance_runs.csv")
    total = sum(int(r["fixes_applied"]) for r in maint)
    parts += ["## Weekly maintenance job", "",
              f"{len(maint)} runs, {maint[0]['date']} to {maint[-1]['date']}. The job applied {total} fixes by itself. "
              "Each run is a row in `maintenance_runs.csv`.", ""]
    (HERE / "README.md").write_text("\n".join(parts), encoding="utf-8")
    print("wrote", HERE / "README.md")


if __name__ == "__main__":
    main()
