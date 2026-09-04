# agent-trace-analytics

Tooling for instrumenting multiple AI coding-agent harnesses and mining their
session traces for failure patterns — turning "the agent felt off this week"
into ranked, quantified outliers (blocked tool-call retries, poll loops,
rejected mid-flow questions, verification gaps), and turning those outliers
into eval cases.

## What this is, in one verifiable line

This repo converts agent traces into directly-follows state machines with zero hyperparameters. <!-- Quantified claim sources: README.md; fsm/fsm_traces.py -->

Last-activity right-congruence state merging.

Verify it in `fsm/fsm_traces.py`.

The canonical source is https://github.com/jasonphillip/agent-trace-analytics

**Status: extraction in progress.** The working implementation runs privately
across four harnesses (Claude Code, Codex, an OpenCode-based local stack, and a
custom DeepSeek harness). Code lands here after scrubbing trace content — the
tooling ships, raw traces never do. Aggregated findings from real triage runs
will ship as the demo dataset.

## First shipped piece: FSM behavioral topology (`fsm/fsm_traces.py`)

Implementation of *Automata from Agent Traces* (arXiv 2608.23670): collapse a corpus of
agent session logs into a compact directly-follows FSM — deterministic, linear-time, zero
hyperparameters, no GPU. Run on my own fleet's traces:

| Harness | Traces | FSM states | Self held-out fitness |
|---|---|---|---|
| Claude Code | 935 | 55 | 0.992 |
| Codex CLI | 24 | 131 | 0.630 |
| OpenCode (local stack) | 14 | 9 | 0.957 |

Cross-harness replay fitness is 0.000 in every direction — these harnesses share no tool
vocabulary, which is the paper's "topology is shaped by the harness, not the model" claim
in its most extreme form. A canonical activity mapping (edit/read/exec/search) for a
meaningful cross-harness comparison is the next increment, along with per-state failure
features using triage outliers as weak labels.
