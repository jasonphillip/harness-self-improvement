"""The front page and the method page must quote the numbers that the CSV files hold.

If a result file changes, this test fails until the text is changed too. It reads files of this repository only.
"""
from __future__ import annotations

import csv
import subprocess
import sys
from collections import Counter
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
RESULTS = REPO / "results"


def rows(name: str) -> list[dict[str, str]]:
    with (RESULTS / name).open(newline="", encoding="utf-8") as stream:
        return list(csv.DictReader(stream))


def text(path: str) -> str:
    return " ".join((REPO / path).read_text(encoding="utf-8").split())


def arm(test: str, rule: str | None = None, model: str | None = None) -> dict[str, tuple[int, int]]:
    out = {"with": [0, 0], "without": [0, 0]}
    for r in rows("replay_runs.csv"):
        if r["test"] == test and r["arm"] in out and rule in (None, r["rule"]) and model in (None, r["model"]):
            out[r["arm"]][0] += int(r["violation"])
            out[r["arm"]][1] += 1
    return {k: (v[0], v[1]) for k, v in out.items()}


def test_results_page_is_rebuilt_from_the_csv_files() -> None:
    before = (RESULTS / "README.md").read_text(encoding="utf-8")
    subprocess.run([sys.executable, str(RESULTS / "rebuild_tables.py")], check=True, capture_output=True)
    assert (RESULTS / "README.md").read_text(encoding="utf-8") == before


def test_census_adds_up() -> None:
    for r in rows("session_census.csv"):
        parts = sum(int(r[k]) for k in ("started_by_me", "started_by_a_script", "started_by_another_session",
                                         "empty_files", "unknown"))
        assert parts == int(r["files_the_loop_counted"]), r["month"]
        assert int(r["started_by_me_with_a_prompt"]) <= int(r["started_by_me"])
    monthly = {(r["mistake_detector"], r["month"]): r for r in rows("monthly_rates.csv")}
    for r in rows("session_census.csv"):
        for (_, month), cell in monthly.items():
            if month == r["month"]:
                assert cell["sessions_i_started"] == r["started_by_me_with_a_prompt"]
                assert int(cell["sessions_with_the_mistake"]) <= int(cell["sessions_i_started"])


def test_front_page_quotes_the_census_and_the_recount() -> None:
    readme, method = text("README.md"), text("docs/method.md")
    census = rows("session_census.csv")
    files = sum(int(r["files_the_loop_counted"]) for r in census)
    mine = sum(int(r["started_by_me"]) for r in census)
    with_prompt = sum(int(r["started_by_me_with_a_prompt"]) for r in census)
    for page in (readme, method):
        assert f"{files:,}" in page and f"{mine:,}" in page
    assert f"{with_prompt:,} sessions" in method and f"{with_prompt:,} of those hold a prompt" in readme
    models = rows("monthly_models.csv")
    top = [max((r for r in models if r["month"] == m), key=lambda r: float(r["percent"]))["model"]
           for m in sorted({r["month"] for r in models})]
    assert sum(a != b for a, b in zip(top, top[1:])) == 5 and "changed five times in these months" in readme
    october = sorted((float(r["percent"]), r["model"]) for r in models if r["month"] == "2026-10")[-2:]
    assert all(45 < share < 55 for share, _ in october) and {m for _, m in october} == {"claude-fable-5-1", "claude-opus-5-5"}
    september = max((r for r in models if r["month"] == "2026-09"), key=lambda r: float(r["percent"]))
    august = {r["model"]: float(r["percent"]) for r in models if r["month"] == "2026-08"}
    assert september["model"] == "claude-fable-5-1" and august.get("claude-fable-5-1", 0) < 5
    for key in ("started_by_a_script", "started_by_another_session", "empty_files"):
        assert f"{sum(int(r[key]) for r in census):,}" in method
    effect = {r["rule"]: r for r in rows("rule_effect.csv")}
    stage, pgrep, reuse = (effect[k] for k in ("stage-complex-remote-payloads", "pgrep-wait-loop-self-match",
                                               "reuse-learned-tool-contracts"))
    assert (f"{stage['before_sessions_with_the_mistake']} of {stage['before_sessions']} sessions to "
            f"{stage['after_sessions_with_the_mistake']} of {stage['after_sessions']}") in readme
    for r in (stage, pgrep, reuse):
        assert (f"{r['before_sessions_with_the_mistake']} of {r['before_sessions']} / "
                f"{r['after_sessions_with_the_mistake']} of {r['after_sessions']}") in readme
    loop_before = 100 * int(stage["loop_before_hits"]) / int(stage["loop_before_files"])
    loop_after = 100 * int(stage["loop_after_hits"]) / int(stage["loop_after_files"])
    assert f"{loop_before:.1f} mistakes per 100 sessions before and {loop_after:.1f} after" in readme
    assert 0.10 < float(stage["exact_test_p"]) < 0.125 and "about one time in nine" in readme
    assert (f"in {pgrep['before_sessions_with_the_mistake']} of {pgrep['before_sessions']} sessions before its rule was loaded "
            f"and in {pgrep['after_sessions_with_the_mistake']} of {pgrep['after_sessions']} after") in readme
    assert 0.015 < float(pgrep["exact_test_p"]) < 0.0185 and "about one time in sixty" in readme
    for r in (stage, pgrep):
        assert f"({r['before_per_100']} and {r['after_per_100']} per 100)" in readme
    assert (f"I had started {stage['loop_before_files_i_started']} of its {stage['loop_before_files']} files in the window "
            f"before and {stage['loop_after_files_i_started']} of its {stage['loop_after_files']} files in the window after") in method
    assert f"the {stage['loop_before_hits']} hits before the rule were in {stage['before_sessions_with_the_mistake']} sessions" in method
    bench = Counter(r["valid_trials"] for r in rows("bench_scores.csv"))
    assert bench == {"12": 11, "8": 1} and "eleven with 12 trials and one with 8" in method
    spark = next(r for r in rows("session_machines.csv") if "DGX Spark" in r["machine"])
    assert f"{round(float(spark['percent']))}% were recorded on DGX Spark machines" in readme


def test_front_page_quotes_the_rules_and_the_replays() -> None:
    readme = text("README.md")
    loaded = rows("rules_loaded.csv")
    removed = [r for r in loaded if r["removed"]]
    states = Counter(r["state_2026-12-23"] for r in rows("lessons.csv"))
    assert len(loaded) == 11 and "loaded 11 rules" in readme
    assert len(removed) == 8 and "removed eight of the eleven" in readme
    assert states["promoted"] == len(loaded) - len(removed) and states["evicted"] == len(removed)
    assert f"{len(rows('lessons.csv'))} written, {len(loaded)} loaded as rules" in readme
    assert states["pending"] == 13 and "Thirteen more lessons wait" in readme
    real = arm("real-session replay", model="sonnet")
    assert real == {"with": (0, 10), "without": (0, 10)}
    assert arm("real-session replay", model="opus") == {"with": (0, 2), "without": (0, 2)} and "gave 0 of 2 and 0 of 2" in readme
    assert "30 runs on synthetic tasks, 10 runs of Claude Sonnet on real sessions and 2 runs of Claude Opus" in readme
    assert "0 of 10 runs without the rule and in 0 of 10 with it" in readme
    synthetic = arm("with/without")
    assert synthetic == {"with": (0, 30), "without": (0, 30)} and "gave 0 of 30 and 0 of 30" in readme
    for title, rule in (("Avoid self-matching watchers", "pgrep-wait-loop-self-match"),
                        ("Reuse learned tool contracts", "reuse-learned-tool-contracts"),
                        ("Keep the requested edit scope", "freeze-requested-delta"),
                        ("Report outcomes before machinery", "report-outcomes-before-machinery")):
        runs = {a: tuple(x + y for x, y in zip(arm("with/without", rule)[a], arm("real-session replay", rule)[a]))
                for a in ("with", "without")}
        assert f"| {title} | {runs['without'][0]} of {runs['without'][1]} / {runs['with'][0]} of {runs['with'][1]} |" in readme
    dates = sorted({r["date"] for r in rows("replay_status_by_day.csv")
                    if r["status"] != "ok" and r["date"] > "2026-10-08"})
    assert len(dates) == 11 and dates[0] == "2026-10-12" and dates[-1] == "2026-12-21"
    assert "failed eleven times in a row" in readme and "from 12 October to 21 December" in readme


def test_front_page_quotes_the_other_loops() -> None:
    readme = text("README.md")
    proposals = [r["patch_target"] for r in rows("patch_proposals.csv")]
    assert len(proposals) == 10 and proposals[1:8] == ["retry_policy"] * 7
    assert "same target in seven of its ten proposals" in readme and "Seven in a row named the same target" in readme
    assert len(rows("bench_scores.csv")) == 12 and "twelve nights have valid verifiers" in readme
    base = rows("local_harness_baseline.csv")[0]
    board = rows("local_harness_scoreboard.csv")
    first, later = board[0], board[1:]
    shares = [100 * int(r["done_checks_passed"]) / int(r["done_checks_total"]) for r in later]
    assert (f"{base['done_checks_passed']} of {base['done_checks_total']} checks passed before, "
            f"{first['done_checks_passed']} of {first['done_checks_total']} in the first week after, and "
            f"{round(min(shares))}% to {round(max(shares))}% in the {len(later)} weekly reviews since") in readme
    gate = rows("gate_selftest.csv")[0]
    assert gate["verdict"] == "rejected" and f"{gate['cases']} cases, {gate['runs_per_case']} runs each" in readme
    judge = next(r for r in rows("detector_precision.csv") if r["labelled_hits"] == "68")
    assert f"precision of {judge['precision']} on {judge['labelled_hits']} labelled hits" in readme
