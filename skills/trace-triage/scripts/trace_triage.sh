#!/usr/bin/env bash

# Decision-queue policy (owner decision 2026-09-04): NEEDS-OWNER is ONLY for global-CLAUDE.md edits, spend, publish,
# or risk items — and each must be queued as ONE line in ~/trace-wiki/DECISIONS.md ## Pending
# (id: YYYY-MM-DD-n). Everything else (lessons, AUTOMATE entries, threshold tuning, project-level fixes)
# is applied automatically and mentioned in ONE summary line. Total triage output: ONE page max.

# trace_triage.sh — weekly automated trace triage.
#
# candidates (claude-auto/trace-analytics/candidates/{claude,dsh,opencode}-*.md) ->
# lib/trace_analytics/digest.py -> ONE assembled BASE prompt (digests only; the no-thinking rule is
# restated inside for the receiving engine, defense-in-depth even though the digests are already
# sanitized) -> engine (codex exec by default, claude -p --model sonnet as fallback, --engine none
# prints the assembled prompt(s) and exits without calling anything) -> claude-auto/trace-triage/
# triage-<date>.md + one CHANGELOG line. Applies nothing itself — promoting an AUTO-APPLY-SAFE block
# into a real wiki lesson is a separate, deliberate step: scripts/apply_lessons.py (not invoked by
# this script or the timer).
#
# LOCAL-MODEL CoT (dsh/opencode, 2026-08-22): dsh and opencode candidates ALSO get a reasoning-
# inclusive digest (--include-reasoning) assembled into a SEPARATE "Reasoning quality" prompt
# supplement, asking the engine to also flag CoT loops/rumination, reasoning that contradicts the
# action taken, and over-long thinking on trivial steps. Policy: that supplement is local-model
# (DeepSeek-V4, the owner's own weights) content, and it is ONLY ever sent to `codex exec` — never to
# `claude -p`, whether via explicit `--engine claude` (the supplement isn't even generated then) or
# via the codex-failed-so-fell-back-to-claude runtime path (the supplement is withheld, not sent,
# and the report notes the skip). See lib/trace_analytics/digest.py's module docstring and
# docs/trace-analytics.md, "Local-model CoT analytics — policy + mechanics".
#
#   trace-triage                        # codex exec, every current candidate (claude/dsh/opencode)
#   trace-triage --engine claude        # force claude -p --model sonnet; NO reasoning content ever generated
#   trace-triage --engine none          # print the assembled prompt(s), call no engine, exit 0
#   trace-triage --limit 3              # only the first N candidates (smoke test)
#   trace-triage --no-changelog         # skip the CHANGELOG line (dry runs)
#   trace-triage --no-archive           # leave candidates/ as it is (dry runs)
#
# Read-only over the trace stores; writes only under claude-auto/trace-triage/ (digests/,
# triage-<date>.md, triaged/<date>/) plus the one CHANGELOG line. candidates/ is the to-do list:
# after a report is written, each candidate this run handled is MOVED out of it into
# triaged/<date>/ (2026-09-30, owner decision) so the next weekly run covers only new sessions. A claude
# candidate whose --verify fails is excluded from the assembled prompt (fail-closed per file — see
# lib/trace_analytics/digest.py's _verify docstring for the documented false-positive class before
# assuming a real leak) and logged to stderr, not silently dropped; a dsh/opencode candidate whose
# digest command fails is skipped the same way (logged, not fatal to the run).
set -euo pipefail

SELF="$(readlink -f "${BASH_SOURCE[0]}")"
REPO="$(cd "$(dirname "$SELF")/../../.." && pwd)"     # scripts/ -> trace-triage/ -> skills/ -> REPO
WIKI="${TRACE_TRIAGE_WIKI:-$HOME/trace-wiki}"
CAND_DIR="$WIKI/claude-auto/trace-analytics/candidates"
DIG_DIR="$WIKI/claude-auto/trace-triage/digests"
OUT_DIR="$WIKI/claude-auto/trace-triage"
CHANGELOG="$WIKI/CHANGELOG.md"

PY="${TRACE_ANALYTICS_PYTHON:-${CORPUS_PYTHON:-}}"
if [[ -z "$PY" ]]; then
  if [[ -x "$HOME/miniconda3/bin/python3" ]]; then PY="$HOME/miniconda3/bin/python3"; else PY="python3"; fi
fi

ENGINE="codex"
LIMIT=0
NO_CHANGELOG=0
NO_ARCHIVE=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    --engine) ENGINE="$2"; shift 2 ;;
    --limit) LIMIT="$2"; shift 2 ;;
    --no-changelog) NO_CHANGELOG=1; shift ;;
    --no-archive) NO_ARCHIVE=1; shift ;;
    -h|--help) sed -n '2,35p' "$SELF" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "unknown arg: $1" >&2; exit 2 ;;
  esac
done
case "$ENGINE" in codex|claude|none) ;; *) echo "bad --engine '$ENGINE' (want codex|claude|none)" >&2; exit 2 ;; esac
# the ORIGINAL choice, before step 3 may mutate $ENGINE on a codex->claude runtime fallback — used
# to gate whether reasoning-inclusive (local-model CoT) digests are generated at all (never for
# --engine claude, per policy: that content must never enter a Claude/Fable context)
ENGINE_REQUESTED="$ENGINE"

cd "$REPO"   # lib.trace_analytics.digest is a package-relative import; needs REPO as cwd (or on PYTHONPATH)

DATE_TAG="$(date +%Y-%m-%d)"
mkdir -p "$DIG_DIR" "$OUT_DIR"

CLEANUP_PATHS=()
# `[[ -z ]] ||`, not `[[ -n ]] &&`: with nothing to clean the && form returns 1, and under set -e
# that turned the "no candidates, exit 0" path into exit 1 (seen 2026-09-30, first empty candidates/)
cleanup() { local p; for p in "${CLEANUP_PATHS[@]:-}"; do [[ -z "$p" ]] || rm -rf "$p"; done; }
trap cleanup EXIT

# --- 1) digest every current candidate (claude / dsh / opencode) ---------------------------
# claude keeps its --verify fail-closed digest (unchanged). dsh/opencode candidates additionally
# get a reasoning-inclusive digest (--include-reasoning) UNLESS --engine claude was explicitly
# requested — that content is generated ONLY when it can possibly reach codex (see step 3's guard,
# which is the second, load-bearing enforcement point: generation-gating here is defense in depth).
shopt -s nullglob
DIGESTS=()
REASONING_DIGESTS=()
N=0
GEN_REASONING=1
[[ "$ENGINE_REQUESTED" == "claude" ]] && GEN_REASONING=0
# newest first: step 2 fills the prompt in this order up to the engine's input cap, so after a
# missed week it is the oldest that wait (they stay in candidates/ for the next run)
declare -A CAND_OF=()      # digest path -> the candidate file it was made from (step 5 archives it)
SKIPPED_CANDS=()           # candidates that cannot be digested (step 5 archives them apart)
CANDS=("$CAND_DIR"/*.md)
[[ ${#CANDS[@]} -gt 0 ]] && mapfile -t CANDS < <(ls -t -- "${CANDS[@]}")
for f in "${CANDS[@]}"; do
  id8="$(basename "$f" .md | sed -E 's/^[a-z0-9]+-//')"
  harness="$(grep -m1 '^harness:' "$f" 2>/dev/null | awk '{print $2}')"
  path="$(grep -m1 '^path:' "$f" | sed 's/^path: //')"
  if [[ -z "$path" ]]; then
    echo "skip $id8: no path field in candidate" >&2
    SKIPPED_CANDS+=("$f")
    continue
  fi
  case "$harness" in
    claude)
      if [[ ! -f "$path" ]]; then
        echo "skip $id8: trace file missing ($path)" >&2
        SKIPPED_CANDS+=("$f")
        continue
      fi
      out="$DIG_DIR/${id8}.md"
      if st="$("$PY" -m lib.trace_analytics.digest "$path" "$out" --verify 2>&1)"; then
        echo "digest $id8: $st" >&2
      else
        echo "digest $id8: $st" >&2
        echo "  -> --verify FAIL for $id8: EXCLUDING from the assembled prompt (fail-closed)." >&2
        SKIPPED_CANDS+=("$f")
        continue
      fi
      DIGESTS+=("$out")
      CAND_OF["$out"]="$f"
      ;;
    dsh|opencode)
      # dsh: `path` is a session.jsonl[.zstd] file. opencode: `path` is 'dbpath#session_id'. Both
      # are exactly what `digest.py --format dsh|opencode` expects as its trace arg verbatim —
      # report.py writes candidate frontmatter `path:` straight from SessionRecord.path.
      out="$DIG_DIR/${id8}.md"
      if st="$("$PY" -m lib.trace_analytics.digest "$path" "$out" --format "$harness" 2>&1)"; then
        echo "digest $id8 ($harness): $st" >&2
      else
        echo "skip $id8 ($harness): digest failed: $st" >&2
        SKIPPED_CANDS+=("$f")
        continue
      fi
      DIGESTS+=("$out")
      CAND_OF["$out"]="$f"
      if [[ "$GEN_REASONING" -eq 1 ]]; then
        rout="$DIG_DIR/${id8}.reasoning.md"
        if rst="$("$PY" -m lib.trace_analytics.digest "$path" "$rout" --format "$harness" --include-reasoning 2>&1)"; then
          echo "digest $id8 ($harness, +reasoning): $rst" >&2
          REASONING_DIGESTS+=("$rout")
        else
          echo "warn $id8 ($harness): reasoning digest failed, continuing without it: $rst" >&2
        fi
      fi
      ;;
    *)
      echo "skip $id8 (harness=${harness:-unknown}): no digest reader for this harness yet" >&2
      SKIPPED_CANDS+=("$f")
      continue
      ;;
  esac
  N=$((N + 1))
  if [[ $LIMIT -gt 0 && $N -ge $LIMIT ]]; then break; fi
done

if [[ ${#DIGESTS[@]} -eq 0 ]]; then
  echo "no digestible candidates in $CAND_DIR — nothing to triage this run" >&2
  exit 0
fi

# --- 2) assemble ONE prompt (digests only), within the engine's input cap -------------------
# codex exec rejects input over 1048576 chars (input_too_large — the 2026-09-28 failure, 67
# candidates = 1294582 chars). Budgets are in bytes (>= chars, so conservative). The claude value
# is an estimate for a 200k-token context, not measured.
MAX_CHARS="${TRACE_TRIAGE_MAX_CHARS:-1000000}"
CLAUDE_MAX_CHARS="${TRACE_TRIAGE_CLAUDE_MAX_CHARS:-400000}"
BUDGET="$MAX_CHARS"
[[ "$ENGINE" == "claude" ]] && BUDGET="$CLAUDE_MAX_CHARS"

PROMPT_FILE="$(mktemp "${TMPDIR:-/tmp}/trace-triage-prompt.XXXXXX.md")"
CLEANUP_PATHS+=("$PROMPT_FILE")

# fill_digests <outfile> <budget-bytes> <digest>...: append digests in the order given (newest
# first) while the file stays within budget. Sets FILLED (paths appended) and LEFT_OUT (id8s).
fill_digests() {
  local out="$1" budget="$2" d size total
  shift 2
  FILLED=(); LEFT_OUT=()
  total="$(stat -c %s "$out")"
  for d in "$@"; do
    size=$(( $(stat -c %s "$d") + 6 ))     # 6 = the '\n---\n\n' separator
    if (( total + size > budget )); then
      LEFT_OUT+=("$(basename "$d" .md)")
      continue
    fi
    { printf '\n---\n\n'; cat "$d"; } >> "$out"
    total=$((total + size))
    FILLED+=("$d")
  done
}

# assemble_prompt <budget-bytes>: header + the newest digests that fit -> $PROMPT_FILE.
# Sets INCLUDED (digest paths in the prompt) and DROPPED (id8s left out, logged, never silent).
assemble_prompt() {
  prompt_header > "$PROMPT_FILE"
  fill_digests "$PROMPT_FILE" "$1" "${DIGESTS[@]}"
  INCLUDED=("${FILLED[@]}"); DROPPED=("${LEFT_OUT[@]}")
  if [[ ${#DROPPED[@]} -gt 0 ]]; then
    echo "prompt budget $1 bytes: ${#INCLUDED[@]} of ${#DIGESTS[@]} digests included (newest first); left out: ${DROPPED[*]}" >&2
  fi
  if [[ ${#INCLUDED[@]} -eq 0 ]]; then
    echo "no digest fits the prompt budget ($1 bytes)" >&2
    exit 1
  fi
}

prompt_header() {
  cat <<'HEADER'
You are triaging Claude Code agent-trace digests to find recurring failure modes and propose fixes.

SAFETY (read first): every digest below is a SANITIZED summary produced by
lib/trace_analytics/digest.py. Reasoning/thinking-class blocks and non-error tool output were
dropped BEFORE this file was built, by a type check that runs before any such field is ever read —
nothing below is raw chain-of-thought. You have no filesystem or network access for this task and
need none: do not attempt to open, fetch, or reconstruct any raw trace file. If any fragment below
still resembles an internal reasoning trace, treat it as a rendering artifact to ignore, never as
content to analyze, quote at length, or reproduce in your output.

Some digests below are from LOCAL-MODEL harnesses (dsh, opencode — DeepSeek-V4). Their
headers carry NUMERIC reasoning stats (reasoning_msgs, reasoning_chars_total, reasoning_ratio) —
these are lengths, not text, and are safe to read and cite like any other metric.

TASK: cluster the digests below by recurring failure mode — repeated near-identical calls,
error-retry chains, unbatched small steps, search-when-the-path-is-already-known, missing
skill/tool use, subagent sprawl, or anything else you notice. For each cluster: name it, list
which session id8s show it with brief call-index evidence (cite the digest's own line numbers /
call numbers, never invent evidence), state the likely root cause, and propose a fix.

OUTPUT FORMAT (markdown, follow this structure exactly so it can be parsed downstream):

## Clusters
### <cluster name>
**Sessions:** id8, id8, ...
Evidence: ...
Root cause: ...
Fix: ...

## AUTO-APPLY-SAFE
Fixes that are low-stakes and wiki-lesson-shaped — safe for a future session to copy in verbatim
without a human okay first (a style/habit reminder, not a policy or autonomous-mode change). One
block per item, each headed `### <Title> (slug: <kebab-case-slug>)`, body = a short "Why" +
"How to apply" a wiki lesson page would carry. Keep it to the 1-3 most load-bearing items — do not
pad this section for the sake of filling it.

## NEEDS-OWNER
Fixes that would touch CLAUDE.md, change an autonomous-mode default, or otherwise need a human
okay before landing. Plain bullets are fine here — this section is a proposal list, not something
downstream tooling parses into files.

## NOISE
Anything you noticed that's really about trace-analytics' own flag thresholds (LOOP/ERROR_HEAVY/
LONG_TURN/CONTEXT_HEAVY/MANY_STEPS/REASONING_HEAVY) rather than an agent behavior fix. Not acted
on; recorded so a future threshold-tuning pass has a starting list.

Digests follow, one per session, separated by `---`.
HEADER
}

# --- 2b) assemble the REASONING supplement (local-model CoT — codex/local ONLY, see step 3) ------
# A separate file, not appended to $PROMPT_FILE: step 3 decides at dispatch time whether the engine
# that will actually run is allowed to see it — never claude -p, whether chosen explicitly
# (REASONING_DIGESTS is empty in that case; nothing was even generated in step 1) or reached via
# the codex-failed runtime fallback (generated, but withheld — see step 3).
REASONING_SUPPLEMENT_FILE=""
if [[ ${#REASONING_DIGESTS[@]} -gt 0 ]]; then
  REASONING_SUPPLEMENT_FILE="$(mktemp "${TMPDIR:-/tmp}/trace-triage-reasoning.XXXXXX.md")"
  CLEANUP_PATHS+=("$REASONING_SUPPLEMENT_FILE")
  cat > "$REASONING_SUPPLEMENT_FILE" <<'RHEADER'

## Reasoning quality (local-model CoT — codex/local analysis only)

The digests below are the SAME local-model (dsh/opencode, DeepSeek-V4) sessions as above, re-rendered
WITH their chain-of-thought excerpts included (each excerpt is the first/last 200 chars of one
reasoning block). Policy: this content is the owner's own local DeepSeek-V4 output (MIT-licensed
weights) — analyzable here, in this codex run, but it must never be pasted into or re-derived
inside a Claude/Fable session. For each session below that has a
`## reasoning (local model — codex/local analysis only)` section, ALSO assess:
  - loops or rumination in the CoT (the model re-deriving the same conclusion repeatedly)
  - reasoning that CONTRADICTS the action actually taken (says one thing, does another)
  - over-long thinking on a step that was trivial given the tools/context available
Add these as their OWN cluster(s) under the `## Clusters` section above (same format: sessions,
evidence, root cause, fix) — do not create a separate output section for them.
RHEADER
  # the supplement shares codex's input cap with the main prompt: at most a third of it
  fill_digests "$REASONING_SUPPLEMENT_FILE" "$((BUDGET / 3))" "${REASONING_DIGESTS[@]}"
  if [[ ${#LEFT_OUT[@]} -gt 0 ]]; then
    echo "reasoning supplement budget $((BUDGET / 3)) bytes: left out: ${LEFT_OUT[*]}" >&2
  fi
  BUDGET=$((BUDGET - $(stat -c %s "$REASONING_SUPPLEMENT_FILE")))
fi

# --- 2c) fill the main prompt with what is left of the budget ---------------------------------
assemble_prompt "$BUDGET"

# --- 3) run the engine -----------------------------------------------------------------------
if [[ "$ENGINE" == "none" ]]; then
  cat "$PROMPT_FILE"
  [[ -n "$REASONING_SUPPLEMENT_FILE" ]] && cat "$REASONING_SUPPLEMENT_FILE"
  exit 0
fi

ENGINE_USED=""
RAW=""
REASONING_ASSESSED=0     # 1 only if the reasoning supplement was actually sent to codex this run

if [[ "$ENGINE" == "codex" ]]; then
  WORKDIR="$(mktemp -d "${TMPDIR:-/tmp}/trace-triage-codex.XXXXXX")"
  CLEANUP_PATHS+=("$WORKDIR")
  RAW="$WORKDIR/out.md"
  CODEX_INPUT="$PROMPT_FILE"
  if [[ -n "$REASONING_SUPPLEMENT_FILE" ]]; then
    CODEX_INPUT="$WORKDIR/prompt_with_reasoning.md"
    cat "$PROMPT_FILE" "$REASONING_SUPPLEMENT_FILE" > "$CODEX_INPUT"
    REASONING_ASSESSED=1
  fi
  if timeout 900 codex exec --sandbox read-only --skip-git-repo-check -C "$WORKDIR" \
       -o "$RAW" - < "$CODEX_INPUT" > "$WORKDIR/log.txt" 2>&1; then
    ENGINE_USED="codex"
  else
    echo "codex exec failed; falling back to claude -p --model sonnet. codex log:" >&2
    cat "$WORKDIR/log.txt" >&2
    ENGINE="claude"
    REASONING_ASSESSED=0     # the claude fallback below NEVER sees $REASONING_SUPPLEMENT_FILE
    assemble_prompt "$CLAUDE_MAX_CHARS"     # the prompt was sized for codex; refit it for claude
  fi
fi

if [[ "$ENGINE" == "claude" && -z "$ENGINE_USED" ]]; then
  RAW="$(mktemp "${TMPDIR:-/tmp}/trace-triage-claude.XXXXXX.md")"
  ERRF="$(mktemp "${TMPDIR:-/tmp}/trace-triage-claude-err.XXXXXX.txt")"
  CLEANUP_PATHS+=("$RAW" "$ERRF")
  # POLICY GUARD: only ever pipe $PROMPT_FILE here, never $REASONING_SUPPLEMENT_FILE — local-model
  # CoT content must not reach a Claude/Fable context, whether --engine claude was chosen explicitly
  # (the supplement was never even generated — see step 1's GEN_REASONING gate) or this path was
  # reached via the codex-exec-failed fallback above (generated, but deliberately withheld here).
  if timeout 900 claude -p --model sonnet < "$PROMPT_FILE" > "$RAW" 2>"$ERRF"; then
    ENGINE_USED="claude"
  else
    echo "claude -p also failed:" >&2
    cat "$ERRF" >&2
    head -c 2000 "$RAW" >&2     # claude -p reports some errors (e.g. prompt too long) on stdout
    exit 1
  fi
fi

if [[ -z "$ENGINE_USED" || ! -s "$RAW" ]]; then
  echo "no engine produced output" >&2
  exit 1
fi

# --- 4) write the report + CHANGELOG line -----------------------------------------------------
RESULT_FILE="$OUT_DIR/triage-${DATE_TAG}.md"
RUN_TS="$(date '+%Y-%m-%d %H:%M')"
{
  echo "# Trace triage — $DATE_TAG (automated)"
  echo
  echo "Engine: $ENGINE_USED · candidates digested: ${#DIGESTS[@]} · in the prompt: ${#INCLUDED[@]} · generated: $RUN_TS · repo: $REPO"
  echo
  if [[ ${#DROPPED[@]} -gt 0 ]]; then
    echo "Left out to fit the engine's input cap (newest candidates go in first): ${DROPPED[*]}"
    echo
  fi
  if [[ "$ENGINE_REQUESTED" == "claude" ]]; then
    echo "Reasoning quality: SKIPPED — \`--engine claude\` was selected; local-model (dsh/opencode)"
    echo "CoT digests are never generated or sent when the engine is Claude (policy: DeepSeek-V4"
    echo "reasoning content must never enter a Claude/Fable context). Numeric reasoning stats"
    echo "(reasoning_msgs, reasoning_ratio, REASONING_HEAVY) are still in each dsh/opencode digest's"
    echo "header above."
  elif [[ "$REASONING_ASSESSED" -eq 1 ]]; then
    echo "Reasoning quality: ASSESSED — ${#REASONING_DIGESTS[@]} local-model digest(s) with CoT"
    echo "excerpts were included for codex, per the 'Reasoning quality' section of the prompt."
  elif [[ ${#REASONING_DIGESTS[@]} -gt 0 ]]; then
    echo "Reasoning quality: SKIPPED THIS RUN — codex exec failed and the run fell back to"
    echo "\`claude -p\`; ${#REASONING_DIGESTS[@]} reasoning digest(s) were generated but withheld"
    echo "from the Claude fallback per policy, not sent. Re-run with codex available to assess them."
  else
    echo "Reasoning quality: n/a — no dsh/opencode candidates this run."
  fi
  echo
  echo "Unattended run of \`skills/trace-triage/scripts/trace_triage.sh\`. Applies nothing itself —"
  echo "AUTO-APPLY-SAFE items below need \`scripts/apply_lessons.py\` run deliberately to land in"
  echo "\`wiki/lessons/\`; NEEDS-OWNER items need explicit review. Digests read (sanitized, no raw"
  echo "trace opened by this script or by the engine): $(printf '%s ' "${INCLUDED[@]##*/}")"
  echo
  echo "---"
  echo
  cat "$RAW"
} > "$RESULT_FILE"

echo "triage: $RESULT_FILE (engine=$ENGINE_USED, ${#INCLUDED[@]} of ${#DIGESTS[@]} digests)"

# --- 5) archive what this run handled ---------------------------------------------------------
# A candidate whose digest was in the prompt moves to triaged/<date>/; one that cannot be digested
# (step 1's skips, already logged) moves to triaged/<date>/skipped/. Left in candidates/: what the
# budget kept out of the prompt, and anything past --limit.
if [[ "$NO_ARCHIVE" -eq 0 ]]; then
  ARCHIVE_DIR="$OUT_DIR/triaged/$DATE_TAG"
  mkdir -p "$ARCHIVE_DIR"
  N_ARCHIVED=0
  for d in "${INCLUDED[@]}"; do
    if mv -f -- "${CAND_OF[$d]}" "$ARCHIVE_DIR/"; then N_ARCHIVED=$((N_ARCHIVED + 1)); fi
  done
  if [[ ${#SKIPPED_CANDS[@]} -gt 0 ]]; then
    mkdir -p "$ARCHIVE_DIR/skipped"
    mv -f -- "${SKIPPED_CANDS[@]}" "$ARCHIVE_DIR/skipped/" || echo "warn: could not archive every skipped candidate" >&2
  fi
  echo "archived: $N_ARCHIVED triaged, ${#SKIPPED_CANDS[@]} skipped -> $ARCHIVE_DIR"
fi

if [[ "$NO_CHANGELOG" -eq 0 ]]; then
  "$PY" - "$CHANGELOG" "$DATE_TAG" "$RESULT_FILE" "$WIKI" "$ENGINE_USED" "${#INCLUDED[@]}" <<'PYEOF'
import datetime
import re
import sys

path, date_tag, result_file, wiki, engine, n = sys.argv[1:7]
hhmm = datetime.datetime.now().strftime("%H:%M")
rel = result_file[len(wiki) + 1:] if result_file.startswith(wiki) else result_file
line = f"- {date_tag} {hhmm} | research | {rel} | trace-triage weekly automated run: {n} digests, engine={engine}\n"

text = open(path, encoding="utf-8").read()
header = f"## {date_tag}"
if header in text:
    idx = text.index(header) + len(header)
    nl = text.index("\n", idx) + 1
    text = text[:nl] + line + text[nl:]
else:
    m = re.search(r"^## \d{4}-\d{2}-\d{2}", text, re.M)
    block = f"{header}\n{line}\n"
    if m:
        text = text[: m.start()] + block + text[m.start():]
    else:
        text = text.rstrip("\n") + "\n\n" + block

open(path, "w", encoding="utf-8").write(text)
print(f"CHANGELOG: inserted under {header}")
PYEOF
fi
