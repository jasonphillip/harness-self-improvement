---
name: trace-triage
description: Triage flagged agent sessions through sanitized digests, cluster recurring failures, and automatically apply lessons by confidence and recurrence. Writes a report, generated rules, a lesson ledger, decision queue entries, and CHANGELOG summaries. Uses codex exec by default with claude -p --model sonnet as fallback. Use when the user asks to triage flagged sessions, find recurring failure modes, or rerun the weekly report. Never read raw thinking-bearing traces in a Fable/Claude session; use digest.py. Not for one-off session questions (read the digest) or efficiency metrics (use trace-analytics).
---

# trace-triage

Turns the trace-analytics skill's candidate eval cases into a clustered, sanitized failure-mode
report. One core (`lib/trace_analytics/digest.py`), one assembly+dispatch script, one promotion
script. Spec context: `lib/trace_analytics/SPEC.md` (the broader trace_analytics library this
skill sits on top of); ops doc for the underlying weekly report: `docs/trace-analytics.md`.


## Full description (moved from frontmatter 2026-09-04 — Agent Skills spec caps description at 1024 chars)

Digest each candidate through `lib/trace_analytics/digest.py`, then cluster failures with the headless engine.
The digest drops thinking blocks before reading their fields and drops non-error tool output.
The default engine is `codex exec`; `claude -p --model sonnet` is the fallback.
The run writes the report, archives handled candidates, then applies lessons and queues decisions.
Never read raw traces in a Fable/Claude session; always use the digest.
See `lessons/fable-reasoning-extraction-safeguard-2026-08-22.md` for the hygiene policy.
Route trace-triage subagent work to Sonnet or Codex.
For one session, read its digest. For efficiency metrics, use trace-analytics.

## Pipeline

```
claude-auto/trace-analytics/candidates/{claude,codex,dsh,opencode}-*.md   (trace-analytics timer, Mon 14:00 ET)
  -> lib/trace_analytics/digest.py --verify              (claude: sanitized digest + leak check)
  -> lib/trace_analytics/digest.py --format dsh|opencode (dsh/opencode: sanitized digest; NUMBERS-only
                                                           reasoning stats always in the header)
  -> lib/trace_analytics/digest.py --format codex        (codex: reasoning and non-error outputs dropped)
  -> claude-auto/trace-triage/digests/<id8>.md            (+ <id8>.reasoning.md — local-model CoT
                                                           excerpts, codex-only, see below)
  -> ONE assembled BASE prompt (digests only, no-thinking rule restated inside) + an optional
     "Reasoning quality" SUPPLEMENT (dsh/opencode CoT excerpts — never sent to claude -p)
  -> codex exec --sandbox read-only  (default, sees both)  |  claude -p --model sonnet  (fallback,
     BASE prompt only)  |  none (print both, no engine call)
  -> claude-auto/trace-triage/triage-<date>.md + one CHANGELOG line
  -> apply_lessons.py (unless --no-apply)
     -> lessons/<slug>.md + lessons/rules/ledger.json
     -> lessons/rules/universal.md + lessons/rules/paths-<slug>.md
     -> DECISIONS.md ## Pending + applied: summary in CHANGELOG
```

**Local-model CoT (dsh/opencode, 2026-08-22):** the reasoning in dsh/OpenCode traces is the owner's own
local DeepSeek-V4 (MIT) — analyzable, but it must never enter a Claude/Fable context. So the
reasoning-inclusive digest and its prompt supplement are (a) never even generated when `--engine
claude` was requested, and (b) never piped into `claude -p` even on the codex-exec-failed runtime
fallback (the triage report says so explicitly when that happens). See `lib/trace_analytics/digest.py`'s
module docstring and `docs/trace-analytics.md`, "Local-model CoT analytics — policy + mechanics".

Lessons apply automatically after the report and CHANGELOG entry. An apply failure prints an error but preserves triage success.
The prompt includes existing lesson slugs and titles. Cite an existing slug only for the same failure; otherwise create one.
The report allows up to five `## AUTO-APPLY-SAFE` items. Put metadata directly below each heading:

```text
### Check before retrying (slug: check-before-retrying)
meta: confidence=high; sessions=3; scope=universal; paths=-; rule=Check the error before retrying a failed command.
Sessions: abcdef12, 1234abcd, deadbeef
```

High confidence requires the same behavioral failure in at least three distinct batch sessions, with a habit as the fix. Each lesson block lists those session IDs; the apply script downgrades high to medium when it finds fewer than three distinct IDs.
Medium requires two sessions; low means one session or a guess. Rules are imperative sentences of at most 30 words, without markdown.
Use `universal` for any project, `paths` with comma-separated file globs, or `reference` for background.

`apply_lessons.py` skips low confidence and never overwrites an existing lesson page.
Reports without metadata become medium-confidence reference pages. Each report filename counts once per slug in the ledger.
The ledger retains the highest confidence. A nonempty rule becomes eligible at high confidence or after two reports at medium confidence.
Reference entries never promote. Rule text becomes one line, loses leading markdown markers and backticks, and stops at 240 characters.
Codex-derived blocks carry `harness: codex` and `repo: <absolute path>`. Codex-only rules stay `reference` and queue `add to <repo>/AGENTS.md: <rule>` in `DECISIONS.md`.
For mixed sources, add `Claude sessions: <ids>`; Claude promotion proceeds and the Codex decision is also queued.
Rules rebuild from the ledger; `paths` rules carry YAML frontmatter. The universal cap defaults to 12.
`seen` remains for compatibility; `cited` is its synchronized alias. Both count distinct reports citing a slug, not recurrence.
Existing promoted universal rules keep their slots. Eligible rules wait in `rules/pending.md` when the cap is full.
An incoming rule can replace a promoted rule only when its effect verdict is `not helping`, before_hits is at least 5, detector precision is at least 0.7, and promoted_date is at least 28 days old.
The ledger stores `state`, first `promoted_date`, and nullable `detector`, `precision`, and `effect` fields. WP1b fills the effect fields and writes model_mix to effect.md.
Only changed content is written. `--dry-run` predicts changes without writing.

`## NEEDS-OWNER` contains only spend, publish, physical or hardware risk, permission or autonomy-mode changes.
Its bullets append to `DECISIONS.md` under `## Pending`; duplicate text is skipped and daily numbering continues.
Habit and style reminders belong in `AUTO-APPLY-SAFE` with `scope=universal`.
The orchestrator owns the `~/.claude/rules/lessons` symlink; this pipeline never creates or changes it.

## Run

```bash
trace-triage                          # codex exec, every current candidate (claude/codex/dsh/opencode)
trace-triage --engine claude          # force claude -p --model sonnet; no reasoning content ever generated
trace-triage --engine none            # print the assembled prompt, call no engine, exit 0 (inspect before spending)
trace-triage --limit 3                # only the first N candidates — smoke test / cost control
trace-triage --no-changelog           # skip CHANGELOG writes; lessons still apply
trace-triage --no-archive             # leave candidates in place
trace-triage --no-apply               # skip lesson, rule and decision writes

# Replay or preview a report; TRIAGE_FILE defaults to the latest report by modification time:
python3 ${CLAUDE_SKILL_DIR}/scripts/apply_lessons.py --dry-run
python3 ${CLAUDE_SKILL_DIR}/scripts/apply_lessons.py /path/to/triage-2026-10-01.md --wiki /path/to/wiki
python3 ${CLAUDE_SKILL_DIR}/scripts/apply_lessons.py --rules-dir /path/to/rules --decisions /path/to/DECISIONS.md --max-universal 12
```

`--wiki` defaults to `~/trace-wiki`. Rules and decisions default beneath that wiki.
Set `TRACE_TRIAGE_WIKI` to redirect all shell outputs when testing.
The final `applied:` line reports lesson writes, new citations, promoted, pending, evictable, evicted, downgraded-confidence, low skips, and queued decisions.

`bin/trace-triage` is the shim (`~/bin/trace-triage` symlink; same pattern as `bin/trace-analytics`
and `bin/corpus`) — resolves the skills repo from its own real path and runs
`skills/trace-triage/scripts/trace_triage.sh` directly (a shell script, not a Python CLI, since it
shells out to `codex`/`claude`).

## Digesting a single trace by hand

```bash
python3 -m lib.trace_analytics.digest <trace.jsonl> <out.md> --verify                 # claude
python3 -m lib.trace_analytics.digest <rollout.jsonl> <out.md> --format codex         # codex, sanitized
python3 -m lib.trace_analytics.digest <session.jsonl.zstd> <out.md> --format dsh      # dsh, numbers only
python3 -m lib.trace_analytics.digest <session.jsonl.zstd> <out.md> --format dsh --include-reasoning  # + CoT
python3 -m lib.trace_analytics.digest "dbpath#session_id" <out.md> --format opencode  # opencode
```
See `lib/trace_analytics/digest.py`'s module docstring for the full safety contract — reasoning
blocks are dropped by type check before any field is ever read (never partially decoded), and
`--verify` (claude only) re-opens the raw trace to shingle-check the rendered digest against
everything that was supposed to be dropped, counts only, never content. `--include-reasoning`
(dsh/opencode only — hard error otherwise) renders bounded local-model CoT excerpts; route that
output to `codex exec` or read it locally — never paste it into a Claude/Fable session.

## Guardrails

- Read-only over the trace stores; writes under `claude-auto/trace-triage/` (`digests/`,
  `triage-<date>.md`, `triaged/<date>/`), `lessons/`, `CHANGELOG.md`, and `DECISIONS.md`.
  Explicit apply options can redirect rules and decisions. No code writes to `~/.claude`.
- `candidates/` is the to-do list (2026-09-30). After a report is written, each candidate whose
  digest was in the prompt is moved to `trace-triage/triaged/<date>/`, and each one that cannot be
  digested to `triaged/<date>/skipped/`. A candidate the input budget kept out of the prompt
  (1,000,000 bytes for codex, newest first) stays for the next run. `--no-archive` and
  `--engine none` move nothing.
- Claude, Codex, dsh, and opencode candidates are digested. Failed digests are skipped and logged.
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
