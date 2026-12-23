#!/usr/bin/env python3
"""Draw docs/media/mistake-rate-by-month.png from results/monthly_rates.csv.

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
SERIES = [  # fixed order: detector, legend text, colour
    ("reuse-learned-tool-contracts", "repeats a tool error it already hit in the session", "#257de0"),
    ("stage-complex-remote-payloads", "sends a complex script to a remote host inline", "#f47230"),
    ("pgrep-wait-loop-self-match", "watcher command matches its own process", "#00b894"),
]
MONTH_NAMES = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def load() -> tuple[list[str], dict[str, list[float]], str]:
    with (HERE / "monthly_rates.csv").open(newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    months = sorted({r["month"] for r in rows})
    rates = {d: [0.0] * len(months) for d, _, _ in SERIES}
    loaded = ""
    for r in rows:
        rates[r["mistake_detector"]][months.index(r["month"])] = float(r["sessions_with_hit_per_100"])
        if r["rule_loaded_this_month"] == "yes":
            loaded = r["month"]
    return months, rates, loaded


def main() -> None:
    months, rates, loaded = load()
    x = list(range(len(months)))
    fig, ax = plt.subplots(figsize=(9, 5.4), dpi=160)
    fig.patch.set_facecolor(SURFACE)
    ax.set_facecolor(SURFACE)
    for detector, label, colour in SERIES:
        ax.plot(x, rates[detector], color=colour, linewidth=2, solid_capstyle="round", solid_joinstyle="round",
                label=label, zorder=3)
        ax.scatter([x[-1]], [rates[detector][-1]], s=64, color=colour, edgecolors=SURFACE, linewidths=2, zorder=4)
    if loaded:
        at = months.index(loaded)
        ax.axvline(at, color=INK_2, linewidth=1.5, linestyle=(0, (6, 4)), zorder=2)
        ax.annotate("the three rules are loaded", xy=(at, 14.2), xytext=(-8, 0), textcoords="offset points",
                    ha="right", va="center", fontsize=10, color=INK_2)
    peak = max(rates[SERIES[0][0]])
    at_peak = rates[SERIES[0][0]].index(peak)
    ax.annotate(f"{peak:.1f}", xy=(at_peak, peak), xytext=(0, 8), textcoords="offset points",
                ha="center", fontsize=10, color=INK)
    ax.set_xticks(x)
    ax.set_xticklabels([MONTH_NAMES[int(m[5:7]) - 1] for m in months], color=INK_2, fontsize=10)
    ax.set_ylim(0, 15)
    ax.set_yticks([0, 5, 10, 15])
    ax.tick_params(axis="y", colors=INK_2, labelsize=10, length=0)
    ax.tick_params(axis="x", length=0)
    ax.grid(axis="y", color=GRID, linewidth=1)
    ax.set_axisbelow(True)
    for side in ("top", "right", "left"):
        ax.spines[side].set_visible(False)
    ax.spines["bottom"].set_color(GRID)
    ax.set_ylabel("sessions with the mistake, per 100", color=INK_2, fontsize=10)
    fig.suptitle("Three tracked mistakes, by month", x=0.065, y=0.975, ha="left", fontsize=14, color=INK, fontweight="bold")
    fig.text(0.065, 0.895, "My own coding-agent sessions, February to October 2026. One rate had reached zero before its rule was loaded.",
             ha="left", fontsize=10, color=INK_2)
    legend = fig.legend(loc="lower left", bbox_to_anchor=(0.055, 0.005), frameon=False, fontsize=10, handlelength=1.6)
    for text in legend.get_texts():
        text.set_color(INK)
    fig.subplots_adjust(top=0.84, left=0.065, right=0.985, bottom=0.25)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(OUT, facecolor=SURFACE)
    print("wrote", OUT.relative_to(HERE.parent))


if __name__ == "__main__":
    main()
