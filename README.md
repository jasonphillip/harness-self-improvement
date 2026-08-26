# agent-trace-analytics

Tooling for instrumenting multiple AI coding-agent harnesses and mining their
session traces for failure patterns — turning "the agent felt off this week"
into ranked, quantified outliers (blocked tool-call retries, poll loops,
rejected mid-flow questions, verification gaps), and turning those outliers
into eval cases.

**Status: extraction in progress.** The working implementation runs privately
across four harnesses (Claude Code, Codex, an OpenCode-based local stack, and a
custom DeepSeek harness). Code lands here after scrubbing trace content — the
tooling ships, raw traces never do. Aggregated findings from real triage runs
will ship as the demo dataset.
