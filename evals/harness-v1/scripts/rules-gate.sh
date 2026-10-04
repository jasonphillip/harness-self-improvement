#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
CLAUDE_BIN="${CLAUDE_BIN:-claude}"
PYTHON="${PYTHON:-python3}"
candidate="$HOME/trace-wiki/lessons/rules/universal.md"
model=sonnet
runs=3
case_glob=
case_given=false
accept=false
OUT="$ROOT/evals/results/gate-$(date -u +%Y%m%dT%H%M%SZ).json"
printf 'OUT: %s\n' "$OUT"

usage() {
    printf 'Usage: %s [--candidate <rules-file>] [--model <m>] [--runs <n>] [--case <glob>] [--accept]\n' "$0" >&2
    exit 2
}
while (($#)); do
    case "$1" in
        --candidate|--model|--runs|--case)
            (($# >= 2)) || usage
            case "$1" in
                --candidate) candidate="$2" ;;
                --model) model="$2" ;;
                --runs) runs="$2" ;;
                --case) case_glob="$2"; case_given=true ;;
            esac
            shift 2 ;;
        --accept) accept=true; shift ;;
        *) usage ;;
    esac
done
if [[ "$accept" == true && "$case_given" == true ]]; then
    printf '%s\n' '--accept cannot be combined with --case' >&2
    exit 2
fi
if [[ ! -f "$candidate" ]]; then
    printf 'Candidate file does not exist: %s\n' "$candidate" >&2
    exit 2
fi
if [[ ! "$runs" =~ ^[1-9][0-9]*$ ]]; then
    printf '%s\n' '--runs must be a positive integer' >&2
    exit 2
fi
if [[ "$case_given" == true && -z "$case_glob" ]]; then
    printf '%s\n' '--case requires a nonempty glob' >&2
    exit 2
fi

mkdir -p "$ROOT/rules"
cp -L "$candidate" "$ROOT/rules/universal.md"
eval_args=(plugin eval "$ROOT" --runs "$runs" --model "$model" --trust-plugin --no-publish --ablation none -j 3 --max-cost-usd 12)
if [[ -n "$case_glob" ]]; then
    eval_args+=(--case "$case_glob")
fi
eval_args+=(--json "$OUT")
if (cd "$ROOT" && env -u ANTHROPIC_API_KEY "$CLAUDE_BIN" "${eval_args[@]}"); then
    :
else
    eval_status=$?
    printf 'Eval exited %s; checking result JSON.\n' "$eval_status" >&2
fi
if [[ ! -f "$OUT" ]]; then
    printf 'Eval did not write result JSON: %s\n' "$OUT" >&2
    exit 2
fi

ACC="$ROOT/evals/results/accepted.json"
if [[ ! -f "$ACC" ]]; then
    if [[ "$accept" == true ]]; then
        cp "$OUT" "$ACC"
        cp "$ROOT/rules/universal.md" "$ROOT/rules/accepted-universal.md"
        printf '%s\n' 'ACCEPTED (first baseline)'
    else
        printf 'No accepted baseline exists. Record one with %s --accept.\n' "$0"
    fi
    exit 0
fi
compare_args=("$ACC" "$OUT")
if [[ -n "$case_glob" ]]; then
    compare_args+=(--only-common)
fi
if "$PYTHON" "$ROOT/scripts/compare_scores.py" "${compare_args[@]}"; then
    if [[ "$accept" == true ]]; then
        cp "$OUT" "$ACC"
        cp "$ROOT/rules/universal.md" "$ROOT/rules/accepted-universal.md"
        printf '%s\n' ACCEPTED
    fi
else
    if [[ -f "$ROOT/rules/accepted-universal.md" ]]; then
        cp "$ROOT/rules/accepted-universal.md" "$ROOT/rules/universal.md"
    fi
    printf '%s\n' 'REJECTED: rule change regresses the suite'
    exit 1
fi
