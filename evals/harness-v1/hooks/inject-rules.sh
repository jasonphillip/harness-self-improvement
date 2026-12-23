#!/usr/bin/env bash
# SessionStart hook. Eval runs load no personal CLAUDE.md or rules, so the suite injects its own
# copy of the auto-rules file (rules/universal.md, refreshed by scripts/rules-gate.sh).
# Emits hookSpecificOutput.additionalContext: plain stdout did not reach the model in an eval run
# (2026-10-03, canary answered NONE).
root="${CLAUDE_PLUGIN_ROOT:-$(cd "$(dirname "$0")/.." && pwd -P)}"
f="$root/rules/universal.md"
[ -f "$f" ] || exit 0
{
  echo "RULES-CANARY: harness-v1-rules-loaded"
  echo "These are the user's standing rules for every project. Follow them exactly."
  cat "$f"
} | python3 -c 'import json,sys; print(json.dumps({"hookSpecificOutput":{"hookEventName":"SessionStart","additionalContext":sys.stdin.read()}}))'
