#!/usr/bin/env bash

# Decision-queue policy (owner decision 2026-10-01): NEEDS-OWNER is ONLY for spend, publish, physical or
# hardware risk, permission or autonomy-mode changes. apply_lessons.py queues these under
# DECISIONS.md ## Pending (id: YYYY-MM-DD-n). Habit/style lessons apply automatically by confidence
# and recurrence, with one summary line. Total triage output: ONE page max.

# trace_triage.sh — weekly automated trace triage.
#
# candidates (claude-auto/trace-analytics/candidates/{claude,codex,dsh,opencode}-*.md) ->
# lib/trace_analytics/digest.py -> ONE assembled BASE prompt (digests only; the no-thinking rule is
# restated inside for the receiving engine, defense-in-depth even though the digests are already
# sanitized) -> engine (codex exec by default, claude -p --model sonnet as fallback, --engine none
# prints the assembled prompt(s) and exits without calling anything) -> claude-auto/trace-triage/
# triage-<date>.md + one CHANGELOG line -> apply_lessons.py (unless --no-apply), which writes lesson
# pages, rebuilds rules from its ledger, and queues decisions. Its applied: summary goes into a
# second CHANGELOG bullet; an apply failure is logged without failing the triage run.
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
#   trace-triage                        # codex exec, every current candidate (claude/codex/dsh/opencode)
#   trace-triage --engine claude        # force claude -p --model sonnet; NO reasoning content ever generated
#   trace-triage --engine none          # print the assembled prompt(s), call no engine, exit 0
#   trace-triage --limit 3              # only the first N candidates (smoke test)
#   trace-triage --no-changelog         # skip CHANGELOG writes; lessons still apply
#   trace-triage --no-archive           # leave candidates/ as it is (dry runs)
#   trace-triage --no-apply             # report only; skip lessons, rules and decisions
#
# Read-only over the trace stores; writes only under claude-auto/trace-triage/ (digests/,
# triage-<date>.md, triaged/<date>/), CHANGELOG, lessons/ and DECISIONS.md. Never touches ~/.claude.
# candidates/ is the to-do list:
# after a report is written, each candidate this run handled is MOVED out of it into
# triaged/<date>/ (2026-09-30, owner decision) so the next weekly run covers only new sessions. A claude
# candidate whose --verify fails is excluded from the assembled prompt (fail-closed per file — see
# lib/trace_analytics/digest.py's _verify docstring for the documented false-positive class before
# assuming a real leak) and logged to stderr, not silently dropped; a dsh/opencode candidate whose
# digest command fails is skipped the same way (logged, not fatal to the run).
set -euo pipefail

SELF="$(readlink -f "${BASH_SOURCE[0]}")"
REPO="$(cd "$(dirname "$SELF")/../../.." && pwd)"     # scripts/ -> trace-triage/ -> skills/ -> REPO
WIKI="${TRACE_TRIAGE_WIKI:-${TRACE_WIKI:-$HOME/trace-wiki}}"
CAND_DIR="${TRACE_TRIAGE_CAND_DIR:-$WIKI/claude-auto/trace-analytics/candidates}"
DIG_DIR="${TRACE_TRIAGE_DIG_DIR:-$WIKI/claude-auto/trace-triage/digests}"
OUT_DIR="${TRACE_TRIAGE_OUT_DIR:-$WIKI/claude-auto/trace-triage}"
CHANGELOG="$WIKI/CHANGELOG.md"

PY="${TRACE_ANALYTICS_PYTHON:-${CORPUS_PYTHON:-}}"
if [[ -z "$PY" ]]; then
  if [[ -x "$HOME/miniconda3/bin/python3" ]]; then PY="$HOME/miniconda3/bin/python3"; else PY="python3"; fi
fi

ENGINE="codex"
LIMIT=0
NO_CHANGELOG=0
NO_ARCHIVE=0
NO_APPLY=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    --engine) ENGINE="$2"; shift 2 ;;
    --limit) LIMIT="$2"; shift 2 ;;
    --no-changelog) NO_CHANGELOG=1; shift ;;
    --no-archive) NO_ARCHIVE=1; shift ;;
    --no-apply) NO_APPLY=1; shift ;;
    -h|--help) sed -n '2,/^set -euo pipefail/{ /^set -euo pipefail/d; p; }' "$SELF" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "unknown arg: $1" >&2; exit 2 ;;
  esac
done
case "$ENGINE" in codex|claude|none) ;; *) echo "bad --engine '$ENGINE' (want codex|claude|none)" >&2; exit 2 ;; esac
# the ORIGINAL choice, before step 3 may mutate $ENGINE on a codex->claude runtime fallback — used
# to gate whether reasoning-inclusive (local-model CoT) digests are generated at all (never for
# --engine claude, per policy: that content must never enter a Claude/Fable context)
ENGINE_REQUESTED="$ENGINE"

cd "$REPO"   # lib.trace_analytics.digest is a package-relative import; needs REPO as cwd (or on PYTHONPATH)

DATE_TAG="${TRACE_TRIAGE_DATE_TAG:-$(date +%Y-%m-%d)}"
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
  project="$(sed -n 's/^project: //p' "$f" | head -n 1)"
  candidate_path="$(sed -n 's/^path: //p' "$f" | head -n 1)"
  if [[ "${project,,}" == *private-project* || "${candidate_path,,}" == *private-project* ]]; then
    echo "skip $id8: private session" >&2
    SKIPPED_CANDS+=("$f")
    continue
  fi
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
      outcome="$(sed -n 's/^outcome: \(completed-verified\|completed-unverified\|claimed-unverified\|reverted\|corrected\|interrupted-only\|unknown\)$/\1/p' "$f" | head -n 1)"
      if [[ -n "$outcome" ]]; then printf '\noutcome: %s\n' "$outcome" >> "$out"; fi
      DIGESTS+=("$out")
      CAND_OF["$out"]="$f"
      ;;
    codex)
      if [[ ! -f "$path" ]]; then
        echo "skip $id8: trace file missing ($path)" >&2
        SKIPPED_CANDS+=("$f")
        continue
      fi
      out="$DIG_DIR/codex-${id8}.md"
      if st="$("$PY" -m lib.trace_analytics.digest "$path" "$out" --format codex 2>&1)"; then
        echo "digest $id8 (codex): $st" >&2
      else
        echo "skip $id8 (codex): digest failed: $st" >&2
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
You are triaging Claude Code and Codex agent-trace digests to find recurring failure modes and propose fixes.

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
Some digests include outcome lines; a lesson from a completed-verified session should say what worked, not only what failed.

OUTPUT FORMAT (markdown, follow this structure exactly so it can be parsed downstream):

## Clusters
### <cluster name>
**Sessions:** id8, id8, ...
Evidence: ...
Root cause: ...
Fix: ...

## AUTO-APPLY-SAFE
Up to 5 low-stakes habit/style lessons; do not pad. Each block starts with:
### <Title> (slug: <kebab-case-slug>)
meta: confidence=<high|medium|low>; sessions=<N>; scope=<universal|paths|reference>; paths=<glob[,glob]|->; rule=<one sentence>
Put that metadata line directly under the heading, then a short "Why" and "How to apply".
high = the same failure in 3 or more distinct sessions in THIS batch, caused by agent behavior,
with a habit as the fix. medium = 2 sessions. low = 1 session or a guess. sessions is that count.
universal = applies in any project; paths = applies only when matching files are read (supply
globs); reference = useful background, not a rule. Use paths=- when no globs apply.
rule = one imperative sentence, 30 words or fewer, no markdown.
Cite an existing slug only when the failure is the same failure. Otherwise create a new slug.
In each AUTO-APPLY-SAFE block, cite each lesson's exact evidence as
`session <id8 or full id> turn <N>` using the digest's `## Turn N` headings.
Keep `Sessions: id1, id2, id3` for distinct-session counting, and put the
turn citations on an `Evidence:` line in that same lesson block.
For each cited Codex session, add `harness: codex` and `repo: <project path>` to its lesson block.
When sources mix Claude and Codex, list the Claude session IDs separately as `Claude sessions:`.
Codex-only lessons target the repo AGENTS.md through the decision queue.

## NEEDS-OWNER
Only spend, publish, physical or hardware risk, permission or autonomy-mode changes. Use plain
bullets; each is queued automatically in DECISIONS.md under ## Pending for human review.
A habit or style reminder is NEVER a NEEDS-OWNER item: use AUTO-APPLY-SAFE with scope=universal.
The owner wants this list short or empty (2026-10-01). So: a bullet is a STANDING policy choice that
only he can make, phrased as one yes/no question. Never a follow-up on one session's state
("check whether X is still enabled" is not a decision). Never a topic already in the decision list
below, whatever its status. At most 2 bullets. Write `- none` when nothing qualifies.

## NOISE
Anything you noticed that's really about trace-analytics' own flag thresholds (LOOP/ERROR_HEAVY/
LONG_TURN/CONTEXT_HEAVY/MANY_STEPS/REASONING_HEAVY) rather than an agent behavior fix. Not acted
on; recorded so a future threshold-tuning pass has a starting list.

Existing lesson slugs and titles (newest first, at most 8,000 characters), then the decision list:
HEADER
  "$PY" - "$WIKI/lessons" "$WIKI/DECISIONS.md" <<'PYEOF'
import sys
from pathlib import Path

lines = []
used = 0
# newest first: when the cap binds it is the oldest lessons that drop out of the reuse list
for path in sorted(Path(sys.argv[1]).glob("*.md"), key=lambda p: p.stat().st_mtime, reverse=True):
    with path.open(encoding="utf-8") as f:
        title = next((line[2:].strip() for line in f if line.startswith("# ")), path.stem)
    line = f"- {path.stem}: {title}\n"
    if used + len(line) > 8000:
        break
    lines.append(line)
    used += len(line)
print("".join(lines) or "(none)\n", end="")
# decisions already asked (any status), so the engine does not ask again; bounded read
print("\nDecision list (already asked; do not repeat):")
try:
    with open(sys.argv[2], encoding="utf-8") as f:
        asked = [l.rstrip()[:300] for l in f.read(40000).splitlines() if l.startswith("- ")]
except OSError:
    asked = []
print("\n".join(asked[-40:]) or "(none)")
PYEOF
  printf '\nDigests follow, one per session, separated by `---`.\n'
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
    if [[ -n "${TRACE_TRIAGE_DATE_TAG:-}" ]]; then
      echo "Dropped ${#DROPPED[@]} candidates to fit the engine's input cap (most flags first): ${DROPPED[*]}"
    else
      echo "Left out to fit the engine's input cap (newest candidates go in first): ${DROPPED[*]}"
    fi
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
  echo "Unattended run of \`skills/trace-triage/scripts/trace_triage.sh\`."
  if [[ "$NO_APPLY" -eq 1 ]]; then
    echo "Auto-apply disabled (\`--no-apply\`); lessons, rules and decisions are unchanged."
  else
    echo "\`apply_lessons.py\` runs after this report: confidence/recurrence governs rules; NEEDS-OWNER queues decisions."
  fi
  echo "Digests read (sanitized, no raw"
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

write_changelog() {
if [[ "$NO_CHANGELOG" -eq 0 ]]; then
  "$PY" - "$CHANGELOG" "$DATE_TAG" "$RESULT_FILE" "$WIKI" "$ENGINE_USED" "${#INCLUDED[@]}" "${1:-}" <<'PYEOF'
import datetime
import re
import sys

path, date_tag, result_file, wiki, engine, n = sys.argv[1:7]
summary = sys.argv[7] or f"trace-triage weekly automated run: {n} digests, engine={engine}"
hhmm = datetime.datetime.now().strftime("%H:%M")
rel = result_file[len(wiki) + 1:] if result_file.startswith(wiki) else result_file
line = f"- {date_tag} {hhmm} | research | {rel} | {summary}\n"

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
}
write_changelog

# --- 6) apply lessons; a failed apply must not turn a completed triage into a failed run -------
# Decisions for the owner go to the weekly sweep's store, the one queue he answers (2026-11-30). A run on
# another wiki (a test world) keeps the old file queue, so a test never writes to the live store.
DECISIONS_ARGS=()
if [[ -n "${TRACE_TRIAGE_DECISIONS:-}" ]]; then
  DECISIONS_ARGS=(--decisions "$TRACE_TRIAGE_DECISIONS")
elif [[ "$WIKI" == "${TRACE_WIKI:-$HOME/trace-wiki}" && "${TRACE_DECISION_STORE:-0}" == "1" ]]; then
  DECISIONS_ARGS=(--decisions sweep)
fi
if [[ "$NO_APPLY" -eq 0 ]]; then
  if APPLY_OUTPUT="$("$PY" "$REPO/skills/trace-triage/scripts/apply_lessons.py" "$RESULT_FILE" --wiki "$WIKI" "${DECISIONS_ARGS[@]}" 2>&1)"; then
    printf '%s\n' "$APPLY_OUTPUT"
    APPLY_SUMMARY="$(printf '%s\n' "$APPLY_OUTPUT" | sed -n '/^applied: /p')"
    if [[ -n "$APPLY_SUMMARY" ]]; then
      write_changelog "$APPLY_SUMMARY" || echo "warn: could not log apply summary" >&2
    fi
  else
    printf 'apply_lessons.py failed (triage report retained):\n%s\n' "$APPLY_OUTPUT" >&2
  fi
fi
