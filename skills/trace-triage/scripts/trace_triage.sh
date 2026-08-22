#!/usr/bin/env bash
# trace_triage.sh — weekly automated trace triage.
#
# candidates (claude-auto/trace-analytics/candidates/claude-*.md) -> lib/trace_analytics/digest.py
# -> ONE assembled prompt (digests only; the no-thinking rule is restated inside for the receiving
# engine, defense-in-depth even though the digests are already sanitized) -> engine (codex exec by
# default, claude -p --model sonnet as fallback, --engine none prints the assembled prompt and
# exits without calling anything) -> claude-auto/trace-triage/triage-<date>.md + one CHANGELOG
# line. Applies nothing itself — promoting an AUTO-APPLY-SAFE block into a real wiki lesson is a
# separate, deliberate step: scripts/apply_lessons.py (not invoked by this script or the timer).
#
#   trace-triage                        # codex exec, every current claude-* candidate
#   trace-triage --engine claude        # force the claude -p --model sonnet fallback
#   trace-triage --engine none          # print the assembled prompt, call no engine, exit 0
#   trace-triage --limit 3              # only the first N candidates (smoke test)
#   trace-triage --no-changelog         # skip the CHANGELOG line (dry runs)
#
# Read-only over the trace stores and the candidates directory; writes only under
# claude-auto/trace-triage/ (digests/, triage-<date>.md) plus the one CHANGELOG line. A candidate
# whose --verify fails is excluded from the assembled prompt (fail-closed per file — see
# lib/trace_analytics/digest.py's _verify docstring for the documented false-positive class before
# assuming a real leak) and logged to stderr, not silently dropped.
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
while [[ $# -gt 0 ]]; do
  case "$1" in
    --engine) ENGINE="$2"; shift 2 ;;
    --limit) LIMIT="$2"; shift 2 ;;
    --no-changelog) NO_CHANGELOG=1; shift ;;
    -h|--help) sed -n '2,25p' "$SELF" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "unknown arg: $1" >&2; exit 2 ;;
  esac
done
case "$ENGINE" in codex|claude|none) ;; *) echo "bad --engine '$ENGINE' (want codex|claude|none)" >&2; exit 2 ;; esac

cd "$REPO"   # lib.trace_analytics.digest is a package-relative import; needs REPO as cwd (or on PYTHONPATH)

DATE_TAG="$(date +%Y-%m-%d)"
mkdir -p "$DIG_DIR" "$OUT_DIR"

CLEANUP_PATHS=()
cleanup() { local p; for p in "${CLEANUP_PATHS[@]:-}"; do [[ -n "$p" ]] && rm -rf "$p"; done; }
trap cleanup EXIT

# --- 1) digest every current claude-harness candidate --------------------------------------
# digest.py is Claude-Code-JSONL-specific (reader_claude); a codex/opencode/dsh candidate is
# skipped with a note, not an error — no reader for those formats yet.
shopt -s nullglob
DIGESTS=()
N=0
for f in "$CAND_DIR"/*.md; do
  id8="$(basename "$f" .md | sed -E 's/^[a-z0-9]+-//')"
  harness="$(grep -m1 '^harness:' "$f" 2>/dev/null | awk '{print $2}')"
  if [[ "$harness" != "claude" ]]; then
    echo "skip $id8 (harness=${harness:-unknown}): no digest reader for this harness yet" >&2
    continue
  fi
  path="$(grep -m1 '^path:' "$f" | sed 's/^path: //')"
  if [[ -z "$path" || ! -f "$path" ]]; then
    echo "skip $id8: no path field, or trace file missing ($path)" >&2
    continue
  fi
  out="$DIG_DIR/${id8}.md"
  if st="$("$PY" -m lib.trace_analytics.digest "$path" "$out" --verify 2>&1)"; then
    echo "digest $id8: $st" >&2
  else
    echo "digest $id8: $st" >&2
    echo "  -> --verify FAIL for $id8: EXCLUDING from the assembled prompt (fail-closed)." >&2
    continue
  fi
  DIGESTS+=("$out")
  N=$((N + 1))
  if [[ $LIMIT -gt 0 && $N -ge $LIMIT ]]; then break; fi
done

if [[ ${#DIGESTS[@]} -eq 0 ]]; then
  echo "no digestible candidates in $CAND_DIR — nothing to triage this run" >&2
  exit 0
fi

# --- 2) assemble ONE prompt (digests only) --------------------------------------------------
PROMPT_FILE="$(mktemp "${TMPDIR:-/tmp}/trace-triage-prompt.XXXXXX.md")"
CLEANUP_PATHS+=("$PROMPT_FILE")

{
  cat <<'HEADER'
You are triaging Claude Code agent-trace digests to find recurring failure modes and propose fixes.

SAFETY (read first): every digest below is a SANITIZED summary produced by
lib/trace_analytics/digest.py. Reasoning/thinking-class blocks and non-error tool output were
dropped BEFORE this file was built, by a type check that runs before any such field is ever read —
nothing below is raw chain-of-thought. You have no filesystem or network access for this task and
need none: do not attempt to open, fetch, or reconstruct any raw trace file. If any fragment below
still resembles an internal reasoning trace, treat it as a rendering artifact to ignore, never as
content to analyze, quote at length, or reproduce in your output.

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
LONG_TURN/CONTEXT_HEAVY/MANY_STEPS) rather than an agent behavior fix. Not acted on; recorded so a
future threshold-tuning pass has a starting list.

Digests follow, one per session, separated by `---`.
HEADER
  for d in "${DIGESTS[@]}"; do
    printf '\n---\n\n'
    cat "$d"
  done
} > "$PROMPT_FILE"

# --- 3) run the engine -----------------------------------------------------------------------
if [[ "$ENGINE" == "none" ]]; then
  cat "$PROMPT_FILE"
  exit 0
fi

ENGINE_USED=""
RAW=""

if [[ "$ENGINE" == "codex" ]]; then
  WORKDIR="$(mktemp -d "${TMPDIR:-/tmp}/trace-triage-codex.XXXXXX")"
  CLEANUP_PATHS+=("$WORKDIR")
  RAW="$WORKDIR/out.md"
  if timeout 900 codex exec --sandbox read-only --skip-git-repo-check -C "$WORKDIR" \
       -o "$RAW" - < "$PROMPT_FILE" > "$WORKDIR/log.txt" 2>&1; then
    ENGINE_USED="codex"
  else
    echo "codex exec failed; falling back to claude -p --model sonnet. codex log:" >&2
    cat "$WORKDIR/log.txt" >&2
    ENGINE="claude"
  fi
fi

if [[ "$ENGINE" == "claude" && -z "$ENGINE_USED" ]]; then
  RAW="$(mktemp "${TMPDIR:-/tmp}/trace-triage-claude.XXXXXX.md")"
  ERRF="$(mktemp "${TMPDIR:-/tmp}/trace-triage-claude-err.XXXXXX.txt")"
  CLEANUP_PATHS+=("$RAW" "$ERRF")
  if timeout 900 claude -p --model sonnet < "$PROMPT_FILE" > "$RAW" 2>"$ERRF"; then
    ENGINE_USED="claude"
  else
    echo "claude -p also failed:" >&2
    cat "$ERRF" >&2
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
  echo "Engine: $ENGINE_USED · candidates digested: ${#DIGESTS[@]} · generated: $RUN_TS · repo: $REPO"
  echo
  echo "Unattended run of \`skills/trace-triage/scripts/trace_triage.sh\`. Applies nothing itself —"
  echo "AUTO-APPLY-SAFE items below need \`scripts/apply_lessons.py\` run deliberately to land in"
  echo "\`wiki/lessons/\`; NEEDS-OWNER items need explicit review. Digests read (sanitized, no raw"
  echo "trace opened by this script or by the engine): $(printf '%s ' "${DIGESTS[@]##*/}")"
  echo
  echo "---"
  echo
  cat "$RAW"
} > "$RESULT_FILE"

echo "triage: $RESULT_FILE (engine=$ENGINE_USED, ${#DIGESTS[@]} digests)"

if [[ "$NO_CHANGELOG" -eq 0 ]]; then
  "$PY" - "$CHANGELOG" "$DATE_TAG" "$RESULT_FILE" "$WIKI" "$ENGINE_USED" "${#DIGESTS[@]}" <<'PYEOF'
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
