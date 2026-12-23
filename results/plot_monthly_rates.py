#!/usr/bin/env python3
"""Draw docs/media/mistake-rate-by-month.png from monthly_rates.csv, session_census.csv and monthly_models.csv.

Usage: python3 results/plot_monthly_rates.py      (needs matplotlib)
"""
from __future__ import annotations

import csv
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

HERE = Path(__file__).resolve().parent
OUT = HERE.parent / "docs/media/mistake-rate-by-month.png"

SURFACE, INK, INK_2, GRID = "#ffffff", "#191919", "#666666", "#e6e6e6"
SERIES = [  # fixed order: detector, legend text (rule title, then the mistake), colour
    ("reuse-learned-tool-contracts", "Reuse learned tool contracts (the agent repeats a tool error it already hit)", "#257de0"),
    ("stage-complex-remote-payloads", "Stage complex remote payloads (it sends a long script to a remote host inline)", "#f47230"),
    ("pgrep-wait-loop-self-match", "Avoid self-matching watchers (its watch command matches its own process)", "#00b894"),
]
MONTH_NAMES = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
MONTH_FULL = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
              "November", "December"]


def load() -> tuple[list[str], dict[str, list[float]], dict[str, int], list[str]]:
    with (HERE / "monthly_rates.csv").open(newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    months = sorted({r["month"] for r in rows})
    rates = {d: [0.0] * len(months) for d, _, _ in SERIES}
    sessions: dict[str, int] = {}
    loaded: list[str] = []
    for r in rows:
        rates[r["mistake_detector"]][months.index(r["month"])] = float(r["per_100"] or 0)
        sessions[r["month"]] = int(r["sessions_i_started"])
        if r["rule_status"].startswith("loaded on"):
            loaded.append(r["rule_status"].removeprefix("loaded on "))
    return months, rates, sessions, sorted(set(loaded))


def span() -> tuple[str, str]:
    with (HERE / "session_census.csv").open(newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    return rows[0]["first_day"], rows[-1]["last_day"]


def main_models(months: list[str], least: float = 25.0) -> list[str]:
    """Per month, the models that wrote at least `least` percent of the replies, largest first."""
    with (HERE / "monthly_models.csv").open(newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))

    def short(model: str) -> str:
        parts = [x for x in model.removeprefix("claude-").split("-") if not (x.isdigit() and len(x) == 8)]
        return parts[0].capitalize() + (" " + ".".join(parts[1:]) if parts[1:] else "")

    return ["\n".join(short(r["model"]) for r in rows if r["month"] == m and float(r["percent"]) >= least) for m in months]


def day_text(day: str) -> str:
    return f"{int(day[8:10])} {MONTH_FULL[int(day[5:7]) - 1]}"


def main() -> None:
    months, rates, sessions, loaded = load()
    first_day, last_day = span()
    x = list(range(len(months)))
    fig, ax = plt.subplots(figsize=(9, 6.2), dpi=160)
    fig.patch.set_facecolor(SURFACE)
    ax.set_facecolor(SURFACE)
    for detector, label, colour in SERIES:
        ax.plot(x, rates[detector], color=colour, linewidth=2, solid_capstyle="round", solid_joinstyle="round",
                label=label, zorder=3)
        ax.scatter(x, rates[detector], s=34, color=colour, edgecolors=SURFACE, linewidths=1.5, zorder=4)
        peak = max(rates[detector])
        at_peak = rates[detector].index(peak)
        ax.annotate(f"{peak:.1f}", xy=(at_peak, peak), xytext=(0, 8), textcoords="offset points",
                    ha="center", fontsize=10, color=INK)
    if loaded:
        # A month covers [i - 0.5, i + 0.5]; the rules were loaded in the first days of their month.
        at = months.index(loaded[0][:7]) - 0.5
        days = " and ".join(str(int(d[8:10])) for d in loaded)
        ax.axvline(at, color=INK_2, linewidth=1.5, linestyle=(0, (6, 4)), zorder=2)
        ax.annotate(f"the rules are loaded\n({days} {MONTH_FULL[int(loaded[0][5:7]) - 1]})", xy=(at, 20.5), xytext=(8, 0),
                    textcoords="offset points", ha="left", va="center", fontsize=10, color=INK_2)
    for at_month, names in zip(x, main_models(months)):
        ax.text(at_month, 27.0, names, ha="center", va="bottom", fontsize=8.5, color=INK, linespacing=1.15, clip_on=False)
    ax.text(-0.5, 30.6, "Main model of the month (a quarter or more of the replies)", ha="left", va="bottom", fontsize=9,
            color=INK_2, clip_on=False)
    ax.set_xticks(x)
    ax.set_xticklabels([f"{MONTH_NAMES[int(m[5:7]) - 1]}\n{sessions[m]}" for m in months], color=INK_2, fontsize=10)
    ax.set_xlim(-0.5, len(months) - 0.5)
    ax.set_ylim(0, 26)
    ax.set_yticks([0, 5, 10, 15, 20, 25])
    ax.tick_params(axis="y", colors=INK_2, labelsize=10, length=0)
    ax.tick_params(axis="x", length=0)
    ax.grid(axis="y", color=GRID, linewidth=1)
    ax.set_axisbelow(True)
    for side in ("top", "right", "left"):
        ax.spines[side].set_visible(False)
    ax.spines["bottom"].set_color(GRID)
    ax.set_ylabel("sessions with the mistake, per 100", color=INK_2, fontsize=10)
    fig.suptitle("Three tracked mistakes, by month", x=0.065, y=0.978, ha="left", fontsize=14, color=INK, fontweight="bold")
    fig.text(0.065, 0.915, f"Sessions I started, {day_text(first_day)} to {day_text(last_day)} {last_day[:4]}. "
             "The number under each month is the count of those sessions.", ha="left", fontsize=10, color=INK_2)
    legend = fig.legend(loc="lower left", bbox_to_anchor=(0.055, 0.005), frameon=False, fontsize=10, handlelength=1.6)
    for text in legend.get_texts():
        text.set_color(INK)
    fig.subplots_adjust(top=0.77, left=0.065, right=0.985, bottom=0.245)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(OUT, facecolor=SURFACE)
    print("wrote", OUT.relative_to(HERE.parent))


if __name__ == "__main__":
    main()
