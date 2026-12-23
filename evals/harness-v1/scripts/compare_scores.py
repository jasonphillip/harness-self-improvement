#!/usr/bin/env python3
"""Compare plugin eval pass rates against an accepted result."""

import argparse
import json
import math
import sys
from pathlib import Path


def load_scores(path):
    with Path(path).open(encoding="utf-8") as stream:
        data = json.load(stream)
    if not isinstance(data, dict) or not isinstance(data.get("partial"), bool):
        raise ValueError(f"{path}: missing or invalid partial field")
    if not isinstance(data.get("cases"), list):
        raise ValueError(f"{path}: missing or invalid cases field")
    scores = {}
    for case in data["cases"]:
        if not isinstance(case, dict) or not isinstance(case.get("name"), str):
            raise ValueError(f"{path}: invalid case name")
        name = case["name"]
        if name in scores:
            raise ValueError(f"{path}: duplicate case {name!r}")
        arms = case.get("arms")
        runs = arms.get("with") if isinstance(arms, dict) else None
        if not isinstance(runs, list) or not runs:
            raise ValueError(f"{path}: invalid runs for {name!r}")
        if any(not isinstance(run, dict) or type(run.get("passed")) is not bool for run in runs):
            raise ValueError(f"{path}: invalid passed value for {name!r}")
        scores[name] = (sum(run["passed"] for run in runs), len(runs))
    return data["partial"], scores


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("accepted")
    parser.add_argument("candidate")
    parser.add_argument("--tolerance", type=float, default=1)
    parser.add_argument("--only-common", action="store_true")
    args = parser.parse_args()
    if not math.isfinite(args.tolerance) or args.tolerance < 0:
        parser.error("--tolerance must be a nonnegative finite number")
    try:
        _, old = load_scores(args.accepted)
        partial, new = load_scores(args.candidate)
    except (OSError, UnicodeError, ValueError) as exc:
        print(f"Invalid or unreadable result JSON: {exc}", file=sys.stderr)
        return 2
    if partial:
        print("Candidate result has partial: true", file=sys.stderr)
        return 2
    print("name\taccepted p/n\tcandidate p/n\tverdict")
    regressions = 0
    for name in list(old) + [name for name in new if name not in old]:
        before = old.get(name)
        after = new.get(name)
        if before is None:
            verdict = "new"
        elif after is None:
            verdict = "skipped" if args.only_common else "missing"
            regressions += not args.only_common
        elif (before[0] / before[1] - after[0] / after[1]) * after[1] > args.tolerance + 1e-9:
            verdict = "REGRESSION"
            regressions += 1
        else:
            verdict = "ok"
        before_text = f"{before[0]}/{before[1]}" if before else "-"
        after_text = f"{after[0]}/{after[1]}" if after else "-"
        print(f"{name}\t{before_text}\t{after_text}\t{verdict}")
    print(f"GATE: FAIL ({regressions} regressions)" if regressions else "GATE: PASS")
    return 1 if regressions else 0


if __name__ == "__main__":
    sys.exit(main())
