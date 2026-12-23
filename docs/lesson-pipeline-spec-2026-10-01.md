# Lesson pipeline spec — 2026-10-01

> Design note of 1 October 2026, kept as it was written. Two things changed on 7 and 8 October: a rule is removed by a measured effect and not by the lowest count, and a lesson loads only after a with/without test shows that it helps. The current method is in [`method.md`](method.md).

Decision (owner decision 2026-10-01): lessons from the weekly trace triage are applied without him. A lesson with
high confidence is applied automatically. His decision queue stays as small as possible.

Evidence for the change: an internal gap audit of 2026-10-01 (gaps A and B).
Seven weekly triage reports existed; lessons landed from the first one only; no session read a lesson file.

## Flow

```
trace_triage.sh  ->  triage-<date>.md  ->  apply_lessons.py  ->  wiki/lessons/<slug>.md        (reference copy)
                                                              ->  wiki/lessons/rules/ledger.json (state)
                                                              ->  wiki/lessons/rules/universal.md      (loads at launch)
                                                              ->  wiki/lessons/rules/paths-<slug>.md   (loads on file match)
                                                              ->  wiki/DECISIONS.md ## Pending         (rare)
```

`~/.claude/rules/lessons` is a symlink to `~/trace-wiki/lessons/rules/`. Claude Code loads the `.md`
files there as user-level rules. The orchestrator creates the symlink; the code never touches `~/.claude`.

## 1. Report contract (prompt in `trace_triage.sh`)

Each `### <Title> (slug: <slug>)` item under `## AUTO-APPLY-SAFE` carries one metadata line directly under the
heading:

```
meta: confidence=<high|medium|low>; sessions=<N>; scope=<universal|paths|reference>; paths=<glob[,glob]|->; rule=<one sentence>
```

- `confidence`: high = the same failure in 3 or more distinct sessions of this batch, the cause is agent behavior,
  and the fix is a habit. medium = 2 sessions. low = 1 session or a guess.
- `scope`: universal = applies in any project. paths = applies only when files that match the globs are read.
  reference = useful background, not a rule.
- `rule`: one imperative sentence, 30 words or fewer, no markdown.
- Up to 5 items (was 1-3).
- The prompt also receives the existing lesson slugs with titles (bounded to 4,000 characters). The engine must
  REUSE an existing slug when a cluster repeats that lesson. Reuse is the recurrence signal.
- `## NEEDS-OWNER` narrows to: spend, publish, physical or hardware risk, permission or autonomy-mode changes.
  A habit or style reminder is never a NEEDS-OWNER item; it is an AUTO-APPLY-SAFE item with scope=universal.

## 2. `apply_lessons.py`

Inputs: triage file (default latest), `--wiki DIR`, `--rules-dir DIR` (default `<wiki>/lessons/rules`),
`--decisions FILE` (default `<wiki>/DECISIONS.md`), `--max-universal N` (default 12), `--dry-run`.

- Parse the `meta:` line. A block with no `meta:` line is confidence=medium, scope=reference (old reports).
- confidence=low: skip the item. Count it.
- New slug: write `wiki/lessons/<slug>.md` as today. Existing lesson file: never overwrite.
- Ledger `ledger.json`: `{slug: {title, rule, scope, paths, confidence, seen, first_seen, last_seen, sources[],
  promoted, evicted}}`. One triage file counts once per slug (`sources` holds file names). The highest confidence
  seen is kept. Write the ledger atomically (temp file + rename).
- Promotion (deterministic): scope is not reference, the rule text is not empty, and
  (confidence == high, or seen >= 2 with confidence >= medium).
- Generated files are rebuilt from the ledger on every run, never edited in place by a model:
  - `universal.md`: a two-line header comment, then one bullet per promoted universal lesson:
    `- <rule> (<slug>; seen <N>; last <YYYY-MM-DD>)`. No frontmatter.
  - `paths-<slug>.md`: YAML frontmatter `paths:` list, then the same bullet.
- Cap: at most `--max-universal` universal bullets. Over the cap, evict the lowest `seen`; tie = oldest
  `last_seen`. An evicted entry keeps its ledger row with `promoted=false` and `evicted=<date>`; it is promoted
  again only when `seen` grows.
- Rule text is sanitized: one line, collapsed whitespace, leading `#`, `-`, `*` and backticks stripped, cut at 240
  characters.
- `## NEEDS-OWNER` bullets: append each to `DECISIONS.md` under `## Pending` as
  `- [ ] <YYYY-MM-DD>-<n>: <text> (triage-<date>)`. Skip a bullet whose text is already in the file. `n` continues
  the highest number used for that date.
- Final line: `applied: <L> lessons written, <S> seen, <P> promoted, <E> evicted, <K> skipped-low, <D> decisions queued`.
- Files written only when content changed. No network. Standard library only.

## 3. `trace_triage.sh`

After the report and the CHANGELOG line, run `apply_lessons.py` on the new report unless `--no-apply` is given.
Put the `applied:` summary into the CHANGELOG line (or a second bullet under the same day). A failure in
`apply_lessons.py` must not fail the triage run: print the error and exit 0 for the triage itself.
Update the header comments, `--help` text and `skills/trace-triage/SKILL.md` to match.

## 4. Tests

`tests/test_apply_lessons.py`, pytest, socket-free, `tmp_path` only. Cases: meta parsing; low skipped; high
universal promoted on first sight; medium promoted only on the second report; the same report applied twice changes
nothing; cap eviction order; paths rule frontmatter; old-format block (no meta) writes the lesson file and
promotes nothing; `--dry-run` writes nothing; DECISIONS append is idempotent and numbers continue; sanitizer.

## Amendments after the first end-to-end run (2026-10-01, same day)

An isolated run (`TRACE_TRIAGE_WIKI=<temp>`, engine codex, 3 digests) passed: the engine wrote `meta:` lines,
reused three existing slugs, and `apply_lessons.py` wrote 2 lessons and queued 2 decisions. It showed four things
that were then changed:

- Slug list: newest first, cap 8,000 characters (was alphabetical, 4,000; the list was already near the cap).
- Rule wording is stable: a repeat with the same scope keeps the recorded rule text; only `seen` and `last_seen`
  move. An explicit change of scope still replaces the rule. A repeat with no `meta:` line never blanks a rule.
- NEEDS-OWNER: a standing yes/no policy choice only, never a follow-up on one session, at most 2 bullets,
  `- none` when empty. The prompt now carries the existing decision list so the engine does not ask twice.
- `- none` is not queued as a decision.
