---
name: trace-analytics
description: Cross-harness agent-trace analytics over local trace stores — Claude Code CLI JSONL (~/.claude/projects), Codex CLI rollouts (~/.codex/sessions), OpenCode sqlite, dsh session logs. Produces a weekly markdown report + candidate eval cases + summary.json (tool histogram, loops, long turns, error-heavy / context-heavy / many-step sessions). Use when the user asks "how are my agents behaving", "find looping / wasteful sessions", "needless tool calls", "which sessions errored", "candidate eval cases from traces", "harness efficiency metrics", or wants the trace report regenerated for one project or one week. Read-only, local-only; reports never contain tool output. Do NOT use for searching conversation CONTENT (use /search-corpus claude-history or codex-history) or for ingesting history into a corpus (use /ingest-claude-history, /ingest-codex-history).
---

# trace-analytics

One core (`lib/trace_analytics/`), one reader per trace format, one CLI. Spec + frozen record contract:
`lib/trace_analytics/SPEC.md`, `lib/trace_analytics/model.py`. Ops doc: `docs/trace-analytics.md`.

## Run

```bash
trace-analytics --format claude --since 7d --dry-run        # per-session table only, no files
trace-analytics --format claude --since 7d                  # report + candidates + summary.json + CHANGELOG line
trace-analytics --format codex --since 30d
trace-analytics --all-formats                               # claude + codex (+ opencode/dsh when their readers/roots exist)
trace-analytics --format claude --root ~/.claude/projects/-home-user-projects-<slug> --since 30d   # one project
```

`bin/trace-analytics` is the shim (`~/bin/trace-analytics` symlink); it runs
`skills/trace-analytics/scripts/trace_analytics.py` under miniconda python.

Options: `--since 7d|24h|2w|ISO|all` (default 7d) · `--out DIR` (default
`~/trace-wiki/claude-auto/trace-analytics/`) · `--candidates DIR` (default `<out>/candidates/`) ·
`--state FILE` (default `~/.local/state/trace-analytics/<format>.json`) · `--candidate-flags LOOP,ERROR_HEAVY`
(narrow which flags qualify a candidate; default any) · `--json` · `--no-changelog` · `--no-cache`.

Outputs: `<out>/<format>-<YYYY-MM-DD>.md`, `<out>/<format>-<YYYY-MM-DD>.summary.json`, `<out>/<format>-summary.json`
(latest pointer), `<out>/candidates/<format>-<session8>.md`. One CHANGELOG line per non-dry run, inserted in the
current day-section.

## Flags (thresholds env-overridable: TA_LOOP_CONSEC, TA_LOOP_TOTAL, TA_LONG_TURN, TA_ERR_MIN, TA_ERR_PCT, TA_CTX_TOKENS, TA_MANY_STEPS, TA_REASONING_RATIO)

LOOP = same (tool,args) ≥3 consecutive or ≥5 in session · LONG_TURN = >15 steps in one user turn ·
ERROR_HEAVY = ≥3 tool errors or ≥25 % of calls (pct rule from 4 calls up) · CONTEXT_HEAVY = peak context >150k tokens ·
MANY_STEPS = >60 steps · REASONING_HEAVY (dsh/opencode only — local-model CoT length, never content) =
reasoning chars >6x visible output chars. Any flagged session becomes a candidate eval case.

## Guardrails

- Read-only over the trace stores; never copies tool output; prompts are redacted (`lib/trace_analytics/redact.py`,
  reuses ingest-claude-history patterns + generic key/token patterns) and cut to 500 chars.
- State files cache the analyzed record per path+mtime; unchanged files are replayed, not re-read. Delete the state
  file (or `--no-cache`) to force a full re-parse.
- Timer: `systemd/user/trace-analytics.timer` — Mon 14:00 ET, before trace-triage (Mon 14:15 ET).
