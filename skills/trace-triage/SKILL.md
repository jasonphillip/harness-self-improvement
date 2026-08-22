---
name: trace-triage
description: Weekly automated triage of the trace-analytics candidate eval cases (flagged Claude Code sessions) — digests each candidate through lib/trace_analytics/digest.py (thinking/reasoning blocks dropped by type check before any field is read, non-error tool output dropped), assembles one sanitized prompt, and hands it to a headless engine (codex exec by default, claude -p --model sonnet fallback) to cluster recurring failure modes and propose fixes. Writes claude-auto/trace-triage/triage-<date>.md + a CHANGELOG line; applies nothing itself. Use when the user asks "what's going wrong in my agent traces", "triage the flagged sessions", "find recurring failure modes", or wants the weekly trace-triage report regenerated or run manually. IMPORTANT — hygiene: this pipeline exists specifically because loading a raw thinking-bearing JSONL trace (or CoT-adjacent web research) into a Fable context trips the `[reasoning_extraction]` safeguard (see lessons/fable-reasoning-extraction-safeguard-2026-08-22.md); never read a raw trace file directly in a Fable/Claude session — always go through digest.py first, and route any trace-triage subagent work to Sonnet or Codex, never default/high-reasoning Claude. Do NOT use this for a one-off "why did this specific session do X" question (read its digest directly, or use /search-corpus claude-history) or for the weekly efficiency-metrics report itself (that's the trace-analytics skill, which trace-triage consumes).
---

# trace-triage

Turns the trace-analytics skill's candidate eval cases into a clustered, sanitized failure-mode
report. One core (`lib/trace_analytics/digest.py`), one assembly+dispatch script, one promotion
script. Spec context: `lib/trace_analytics/SPEC.md` (the broader trace_analytics library this
skill sits on top of); ops doc for the underlying weekly report: `docs/trace-analytics.md`.

## Pipeline

```
claude-auto/trace-analytics/candidates/claude-*.md      (produced by the trace-analytics timer, Sun 15:00 ET)
  -> lib/trace_analytics/digest.py --verify              (per session; sanitized digest + leak check)
  -> claude-auto/trace-triage/digests/<id8>.md
  -> ONE assembled prompt (digests only, no-thinking rule restated inside)
  -> codex exec --sandbox read-only  (default)  |  claude -p --model sonnet  (fallback)  |  none (print only)
  -> claude-auto/trace-triage/triage-<date>.md + one CHANGELOG line
```

Nothing is applied automatically. The report's `## AUTO-APPLY-SAFE` section names low-stakes,
lesson-shaped fixes; promoting one into a real `wiki/lessons/<slug>.md` file is a **separate,
deliberate step** — run `scripts/apply_lessons.py` by hand (or from an interactive session) after
reading the report. The `## NEEDS-OWNER` section is a plain proposal list for anything touching
CLAUDE.md or an autonomous-mode default; nothing acts on it automatically either.

## Run

```bash
trace-triage                          # codex exec, every current claude-* candidate
trace-triage --engine claude          # force the claude -p --model sonnet fallback
trace-triage --engine none            # print the assembled prompt, call no engine, exit 0 (inspect before spending)
trace-triage --limit 3                # only the first N candidates — smoke test / cost control
trace-triage --no-changelog           # skip the CHANGELOG line (dry runs)

# after reading claude-auto/trace-triage/triage-<date>.md:
python3 skills/trace-triage/scripts/apply_lessons.py                 # most recent triage report
python3 skills/trace-triage/scripts/apply_lessons.py --dry-run       # preview without writing
python3 skills/trace-triage/scripts/apply_lessons.py path/to/triage-2026-08-22.md
```

`bin/trace-triage` is the shim (`~/bin/trace-triage` symlink; same pattern as `bin/trace-analytics`
and `bin/corpus`) — resolves the skills repo from its own real path and runs
`skills/trace-triage/scripts/trace_triage.sh` directly (a shell script, not a Python CLI, since it
shells out to `codex`/`claude`).

## Digesting a single trace by hand

```bash
python3 -m lib.trace_analytics.digest <trace.jsonl> <out.md> --verify
```
See `lib/trace_analytics/digest.py`'s module docstring for the full safety contract — reasoning
blocks are dropped by type check before any field is ever read (never partially decoded), and
`--verify` re-opens the raw trace to shingle-check the rendered digest against everything that was
supposed to be dropped, counts only, never content.

## Guardrails

- Read-only over `claude-auto/trace-analytics/candidates/` and the trace stores; writes only under
  `claude-auto/trace-triage/` (`digests/`, `triage-<date>.md`) and the one CHANGELOG line.
- A candidate whose harness isn't `claude` is skipped (logged, not an error) — `digest.py` is
  Claude-Code-JSONL-specific; no reader for Codex/OpenCode/dsh traces yet.
- A candidate whose `--verify` fails is **excluded** from the assembled prompt (fail-closed per
  file) and logged to stderr with the reason — see `digest.py`'s `_verify` docstring for the
  documented false-positive class (a render-boilerplate-adjacent shingle match, not a content
  leak) before assuming an exclusion means something is actually wrong.
- `codex exec` runs with `--sandbox read-only --skip-git-repo-check` in a throwaway scratch
  directory; the assembled prompt is piped via stdin so the engine needs no filesystem access at
  all to do its job. `claude -p` runs with `--model sonnet` (never a higher-reasoning Claude model,
  and never Fable — see the top-of-file hygiene note).
- Timer: `systemd/user/trace-triage.timer` — Mon 14:15 ET, 15 minutes after `trace-analytics.timer`
  (Mon 14:00 ET) so a fresh candidates directory exists before this pipeline reads it.
