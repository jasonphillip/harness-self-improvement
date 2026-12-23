# trace_analytics — spec (2026-08-22)

Purpose: turn agent traces (Claude Code CLI, Codex CLI, OpenCode, dsh) into (1) candidate eval cases,
(2) failure-mode evidence for prompt/instruction tuning, (3) harness-efficiency metrics (needless tool calls, loops,
15-steps-for-5 trajectories). One core, one reader per format, thin per-world wrappers. Local-only. Read-only over
the trace stores. **Reports never contain tool output; prompts are truncated (<=500 chars) and secret-redacted.**

Layout (this repo):
- `lib/trace_analytics/model.py`   — SessionRecord / ToolCall (frozen contract; see docstring)
- `lib/trace_analytics/core.py`    — analyze(records) → derived fields + flags; thresholds in THRESHOLDS
- `lib/trace_analytics/redact.py`  — redact(text) (reuse ingest-claude-history patterns where possible)
- `lib/trace_analytics/report.py`  — render_markdown(...), write_candidates(...), summary.json
- `lib/trace_analytics/reader_claude.py`   — ~/.claude/projects/**/*.jsonl (+subagents/, workflows/ as subagent=True)
- `lib/trace_analytics/reader_codex.py`    — ~/.codex/sessions/**/rollout-*.jsonl
- `lib/trace_analytics/reader_opencode.py` — OpenCode sqlite (`opencode.db`, table `message` …)
- `lib/trace_analytics/reader_dsh.py`      — $DSH_HOME/sessions/**/session.jsonl.zstd (zstd frames → JSONL records)
- `skills/trace-analytics/SKILL.md` + `skills/trace-analytics/scripts/trace_analytics.py` — CLI:
    trace_analytics.py --format claude|codex|opencode|dsh --root PATH [--since 7d] [--out DIR] [--state FILE]
                       [--candidates DIR] [--json] [--dry-run]
  exit 0; prints the report path; `--dry-run` prints the per-session table only.
- `bin/trace-analytics` — shell shim (same pattern as bin/corpus).

Flags (core.THRESHOLDS, overridable by env TA_*): LOOP = same (tool,args) >= 3 consecutive OR >= 5 in session;
LONG_TURN = > 15 steps in one user turn; ERROR_HEAVY = tool_errors >= 3 or >= 25% of calls; CONTEXT_HEAVY =
max_input_tokens > 150000; MANY_STEPS = steps > 60; REASONING_HEAVY (dsh/opencode only, 2026-08-22) =
reasoning_ratio > 6.0 (local-model CoT chars / visible output chars — a NUMBER; see "Local-model CoT
analytics" in docs/trace-analytics.md for the content-vs-numeric policy split). Candidate eval case = any flagged session, one markdown file:
`<harness>-<session8>.md` with frontmatter (harness, session_id, project, started, flags, steps, tool_calls,
tool_errors, path) + the redacted first prompt + the metric table + "why flagged" + "suggested check".

Report (markdown): period, sessions analyzed (+skipped unchanged), totals, tool histogram (top 15), per-session table
sorted by steps desc (id8, project, turns, steps, calls, errors, repeat-max, longest-turn, flags), outliers section,
candidates written. Also `summary.json` (same numbers) for timers/retro consumers.
