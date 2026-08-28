#!/usr/bin/env python3
"""FSM-from-traces: implementation of arXiv 2608.23670 (Automata from Agent Traces)
over Claude Code session logs (any JSONL agent trace adapts in ~20 lines).

Method (paper §3): activity sequences -> prefix tree -> merge by last-activity right
congruence (= compact directly-follows FSM: one state per activity symbol + START) ->
prune transitions observed exactly once unless they are a state's only continuation.
Deterministic, linear time, zero hyperparameters. Fitness = fraction of held-out
transitions the FSM accepts on replay.

Also computes the paper's online-monitor signal (cycle-rate: 1 - unique_states/steps)
per trace, which their SWE-agent result uses to stop failing runs early.

Usage: fsm_traces.py [--dir GLOB] [--holdout 0.2] [--report PATH]
"""
import argparse, glob, json, os, random
from collections import Counter, defaultdict


def claude_sequences(pattern):
    """One activity sequence per Claude Code session file: ordered tool_use names."""
    seqs = []
    for f in sorted(glob.glob(os.path.expanduser(pattern))):
        seq = []
        try:
            for line in open(f, errors="replace"):
                try:
                    r = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if r.get("type") != "assistant":
                    continue
                c = (r.get("message") or {}).get("content")
                if isinstance(c, list):
                    for b in c:
                        if isinstance(b, dict) and b.get("type") == "tool_use" and b.get("name"):
                            seq.append(b["name"])
        except OSError:
            continue
        if len(seq) >= 3:
            seqs.append(seq + ["END"])
    return seqs


def build_fsm(train):
    """Directly-follows FSM: states = {START} ∪ alphabet; transitions = observed bigrams
    with counts; prune count-1 transitions unless sole continuation of their state."""
    counts = defaultdict(Counter)
    for seq in train:
        prev = "START"
        for a in seq:
            counts[prev][a] += 1
            prev = a
    fsm = {}
    for state, outs in counts.items():
        kept = {a: n for a, n in outs.items() if n > 1}
        if not kept and outs:                      # sole-continuation rule
            a, n = outs.most_common(1)[0]
            kept = {a: n}
        fsm[state] = kept
    return fsm


def fitness(fsm, seqs):
    ok = total = 0
    for seq in seqs:
        prev = "START"
        for a in seq:
            total += 1
            ok += a in fsm.get(prev, {})
            prev = a
    return ok / max(total, 1)


def cycle_rate(seq):
    return 1 - len(set(seq)) / max(len(seq), 1)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default="~/.claude/projects/*/*.jsonl")
    ap.add_argument("--holdout", type=float, default=0.2)
    ap.add_argument("--report", default="fsm-report.md")
    a = ap.parse_args()

    seqs = claude_sequences(a.dir)
    random.Random(0).shuffle(seqs)
    n_hold = max(1, int(len(seqs) * a.holdout))
    hold, train = seqs[:n_hold], seqs[n_hold:]

    fsm = build_fsm(train)
    n_trans = sum(len(v) for v in fsm.values())
    fit_hold = fitness(fsm, hold)
    fit_train = fitness(fsm, train)
    alphabet = sorted({s for seq in seqs for s in seq})
    crates = sorted(cycle_rate(s) for s in seqs)

    top = []
    for st, outs in fsm.items():
        for a2, n in outs.items():
            top.append((n, st, a2))
    top.sort(reverse=True)

    lines = [
        "# FSM from agent traces — our harness logs (method: arXiv 2608.23670)",
        "",
        f"- traces: {len(seqs)} sessions ({len(train)} train / {len(hold)} held-out), "
        f"total steps {sum(len(s) for s in seqs)}",
        f"- alphabet: {len(alphabet)} activity symbols",
        f"- FSM: {len(fsm)} states, {n_trans} transitions after pruning",
        f"- fitness: held-out **{fit_hold:.4f}**, train {fit_train:.4f}",
        f"- cycle-rate distribution: median {crates[len(crates)//2]:.3f}, "
        f"p90 {crates[int(len(crates)*0.9)]:.3f}, max {crates[-1]:.3f}",
        "",
        "Top transitions (count, from -> to):",
    ] + [f"- {n:6d}  {s} -> {t}" for n, s, t in top[:15]]

    os.makedirs(os.path.dirname(a.report), exist_ok=True)
    open(a.report, "w").write("\n".join(lines) + "\n")
    print("\n".join(lines[:8]))
    print(f"report -> {a.report}")


if __name__ == "__main__":
    main()


