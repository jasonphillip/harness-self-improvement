#!/usr/bin/env python3
"""Rebuild results/README.md from the CSV files in this folder.

Usage: python3 results/rebuild_tables.py
Every number in the tables comes from a CSV row. Nothing else is read.
`recount_sessions.py` writes five of the CSV files from the session files themselves.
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


def arm_totals(runs: list[dict[str, str]], test: str, rule: str) -> tuple[dict[str, list[int]], int]:
    """Violations and runs per arm for one rule and one test, over all dates and models; and the number of tasks or cases."""
    arms = {"without": [0, 0], "with": [0, 0]}
    units = set()
    for r in runs:
        if r["test"] == test and r["rule"] == rule and r["arm"] in arms:
            arms[r["arm"]][0] += int(r["violation"])
            arms[r["arm"]][1] += 1
            units.add(r["scenario_or_case"])
    return arms, len(units)


def hits(n: str, files: str) -> str:
    return f"{n} hit{'' if n == '1' else 's'} in {files} files"


def rules_table() -> str:
    runs = rows("replay_runs.csv")
    effect = {r["rule"]: r for r in rows("rule_effect.csv")}
    body = []
    for r in rows("rules_loaded.csv"):
        cells = []
        for test, unit in (("with/without", "task"), ("real-session replay", "session")):
            arms, n = arm_totals(runs, test, r["rule"])
            cells.append(f"{n} {unit}{'s' if n != 1 else ''}: {arms['without'][0]} of {arms['without'][1]} without, "
                         f"{arms['with'][0]} of {arms['with'][1]} with" if n else "none")
        e = effect.get(r["rule"])
        cells.append(f"{e['before_sessions_with_the_mistake']} of {e['before_sessions']} before, "
                     f"{e['after_sessions_with_the_mistake']} of {e['after_sessions']} after" if e else "no detector")
        body.append([r["title"], r["kind"], r["loaded"], *cells, f"removed {r['removed']}" if r["removed"] else "loaded"])
    body.sort(key=lambda row: (sum(cell in ("none", "no detector") for cell in row[3:6]), row[0].lower()))
    return table(["rule", "kind", "loaded", "with/without on synthetic tasks (violations)",
                  "replay of real sessions that had failed (violations)", "sessions with the mistake, 28 days each side",
                  "state on 2026-12-23"], body)


def main() -> None:
    parts = ["# Results", "",
             "Every table below is rebuilt from the CSV files in this folder by `python3 results/rebuild_tables.py`.",
             "The condition of each number is in its row. Session ids, prompts and file paths are not published;",
             "a real session appears as `case-1`, `case-2`.", "",
             "Five files (`session_census.csv`, `session_machines.csv`, `monthly_models.csv`, `monthly_rates.csv`,",
             "`rule_effect.csv`) come from `recount_sessions.py`, which reads the session files. The other files come from",
             "the records of the runs.", ""]
    loaded = rows("rules_loaded.csv")
    removed = sum(bool(r["removed"]) for r in loaded)
    parts += ["## The rules the loop loaded", "",
              f"{len(loaded)} rules were loaded. {removed} were removed later and {len(loaded) - removed} were still loaded on 2026-12-23.",
              "A violation is the mistake that the rule names. The test columns add up every run of 8 October and 23 December 2026.",
              "The rows are in `rules_loaded.csv`, `replay_runs.csv` and `rule_effect.csv`.", "", rules_table(), ""]
    w, p = replay_tables()
    parts += ["## With and without one rule, on synthetic tasks", "",
              "Each task ran with the rule in the context and without it, in a Claude Code profile that holds no other",
              "lesson rules. The rows are in `replay_runs.csv`.", "", w, ""]
    parts += ["## With and without one rule, on real sessions that had failed", "",
              "A recorded session is cut just before the tool call that held the mistake, and the model continues from there.",
              "Write tools are denied. The first reply is checked by the same detector that found the mistake in the record.",
              "The rows are in `replay_runs.csv`.", "", p, "",
              "The five sessions, with the model that made the mistake in the first place (`replay_cases.csv`):", "",
              table(["rule", "case", "month of the original session", "model of the original session"],
                    [[r["rule"], r["case"], r["month_of_the_original_session"], r["model_of_the_original_session"]]
                     for r in rows("replay_cases.csv")]), ""]
    eff = rows("rule_effect.csv")
    parts += ["## Sessions with the mistake before and after a rule was loaded", "",
              "Each window is 28 days. The recount counts Claude Code sessions on the main machine that I started and that hold",
              "a prompt. The exact test is Fisher's, two-sided. The loop's own report is in the last two columns. It counted hits,",
              "not sessions, and it counted every session file, also the runs that scripts started. The brackets say how many of",
              "its files I started.", "",
              table(["rule", "before", "after", "exact test p", "detector precision", "the loop's report, before", "the loop's report, after"],
                    [[r["rule"],
                      f"{r['before_sessions_with_the_mistake']} of {r['before_sessions']} ({r['before_per_100']} per 100)",
                      f"{r['after_sessions_with_the_mistake']} of {r['after_sessions']} ({r['after_per_100']} per 100)",
                      r["exact_test_p"], r["detector_precision"],
                      hits(r["loop_before_hits"], r["loop_before_files"]) + f" ({r['loop_before_files_i_started']} mine)",
                      hits(r["loop_after_hits"], r["loop_after_files"]) + f" ({r['loop_after_files_i_started']} mine)"]
                     for r in eff]), "",
              "The models changed between the two windows. Share of model replies in the sessions of the recount:", "",
              table(["rule", "models before", "models after"],
                    [[r["rule"], r["before_model_mix"], r["after_model_mix"]] for r in eff]), ""]
    monthly = rows("monthly_rates.csv")
    months = sorted({r["month"] for r in monthly})
    marks = {"loaded on": "*", "removed on": "†"}
    body = []
    for det in sorted({r["mistake_detector"] for r in monthly}):
        cells = {}
        for r in monthly:
            if r["mistake_detector"] == det:
                mark = next((m for key, m in marks.items() if r["rule_status"].startswith(key)), "")
                cells[r["month"]] = f"{r['sessions_with_the_mistake']} ({r['per_100']}){mark}"
        body.append([det] + [cells.get(m, "") for m in months])
    sessions = {r["month"]: r["sessions_i_started"] for r in monthly}
    body.insert(0, ["sessions I started"] + [sessions[m] for m in months])
    census = rows("session_census.csv")
    parts += ["## Monthly count of each tracked mistake", "",
              "Sessions with the mistake, and in brackets the rate per 100 sessions that I started. `*` marks the month in which",
              f"the rule was loaded and `†` the month in which it was removed. The first month starts on {census[0]['first_day']} and the",
              f"last month ends on {census[-1]['last_day']}.", "",
              table(["detector"] + months, body), ""]
    models = rows("monthly_models.csv")
    parts += ["## Models by month", "",
              "Share of the model replies in the Claude Code sessions that I started. A model under 5% is left out.",
              "The rows are in `monthly_models.csv`.", "",
              table(["month", "models"],
                    [[m, ", ".join(f"{r['model']} {round(float(r['percent']))}%" for r in models
                                   if r["month"] == m and float(r["percent"]) >= 5)] for m in months]), ""]
    total = {k: sum(int(r[k]) for r in census) for k in census[0] if k not in ("month", "first_day", "last_day")}
    parts += ["## What the loop counted as a session", "",
              "The loop counts every session file that is not a subagent's. This table says who started those files.",
              "No tracked mistake was found in a file that I did not start.", "",
              table(["month", "files the loop counted", "started by me", "started by a script", "started by another session",
                     "empty files", "started by me, with a prompt"],
                    [[r["month"], r["files_the_loop_counted"], r["started_by_me"], r["started_by_a_script"],
                      r["started_by_another_session"], r["empty_files"], r["started_by_me_with_a_prompt"]] for r in census]
                    + [["all", total["files_the_loop_counted"], total["started_by_me"], total["started_by_a_script"],
                        total["started_by_another_session"], total["empty_files"], total["started_by_me_with_a_prompt"]]]), "",
              "Sessions that I started and that hold a prompt, by kind of machine: " +
              ", ".join(f"{r['machine']} {r['sessions_i_started']} ({r['percent']}%)" for r in rows("session_machines.csv")) + ".", ""]
    prec = rows("detector_precision.csv")
    parts += ["## Precision of the detectors and of the judge", "",
              "A second model read each sampled hit and marked it right or wrong. A detector below 0.7 cannot retire a rule.", "",
              table(["rule", "kind", "labelled hits", "precision", "date"],
                    [[r["rule"], r["kind"], r["labelled_hits"] or "see the last row", r["precision"], r["date"]] for r in prec]), ""]
    gate = rows("gate_selftest.csv")
    parts += ["## Gate self-test", "",
              "A bad rule was planted to see if the gate stops it. The row is in `gate_selftest.csv`.", "",
              table(["date", "planted rule", "cases", "runs per case", "runs passed", "verdict", "model"],
                    [[r["date"], r["planted_rule"], r["cases"], r["runs_per_case"], r["runs_passed"], r["verdict"], r["model"]]
                     for r in gate]), ""]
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
              + ", ".join(f"{k} {v}" for k, v in sorted(states.items())) + ".",
              "`promoted` is a loaded rule. `evicted` is a rule that was loaded and then removed. `pending` is a lesson that may load",
              "after a with/without test shows that it helps. `candidate` is a lesson seen once or with low confidence.",
              "`reference` is a background note.", ""]
    bench = rows("bench_scores.csv")
    proposals = rows("patch_proposals.csv")
    props = Counter(r["patch_target"] for r in proposals)
    parts += ["## Nightly benchmark and the patch proposals", "",
              f"{len(bench)} nights with valid verifiers, {bench[0]['date']} to {bench[-1]['date']}. The mean reward per night ran from "
              f"{min(float(r['mean_reward_valid']) for r in bench):.3f} to {max(float(r['mean_reward_valid']) for r in bench):.3f}."
              f" {len(proposals)} proposals, {proposals[0]['date']} to {proposals[-1]['date']}."
              " The rows are in `bench_scores.csv` and `patch_proposals.csv`.", "",
              table(["patch target named by the proposal", "proposals"], [[k, v] for k, v in props.most_common()]), ""]
    board = rows("local_harness_scoreboard.csv")
    themes = Counter((r["status"], r["theme"]) for r in rows("local_harness_lessons.csv"))
    parts += ["## Local-model harness, weekly review", "",
              "A done check runs each time the model stops. It passes when the last message holds the verification line.",
              *[f"Before the launcher change of {r['date']}, {r['done_checks_passed']} of {r['done_checks_total']} checks had passed "
                "(`local_harness_baseline.csv`)." for r in rows("local_harness_baseline.csv")], "",
              table(["week", "done checks passed", "eval cases passed", "lessons applied", "lessons proposed"],
                    [[r["week"], f"{r['done_checks_passed']} of {r['done_checks_total']}",
                      f"{r['eval_cases_passed']} of {r['eval_cases_total']}" if r["eval_cases_total"] else "",
                      r["lessons_applied"], r["lessons_proposed"]] for r in board]), "",
              "On 2026-12-23 the lesson files were " + ", ".join(f"{n} {s} ({t})" for (s, t), n in sorted(themes.items())) + ".",
              "The weekly row of 2026-12-21 was written before that day's lesson file, so its count of proposed lessons is one less.", ""]
    maint = rows("maintenance_runs.csv")
    total_fixes = sum(int(r["fixes_applied"]) for r in maint)
    parts += ["## Weekly maintenance job", "",
              f"{len(maint)} runs, {maint[0]['date']} to {maint[-1]['date']}. The job applied {total_fixes} fixes by itself. "
              "Each run is a row in `maintenance_runs.csv`.", ""]
    (HERE / "README.md").write_text("\n".join(parts), encoding="utf-8")
    print("wrote", HERE / "README.md")


if __name__ == "__main__":
    main()
