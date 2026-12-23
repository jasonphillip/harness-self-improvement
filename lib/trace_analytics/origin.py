"""Who started a session: the user, a script, another session, or nobody (an empty file).

Added 2026-12-23. The readers count every session file that is not a subagent's as a "main session".
Many of those files are headless runs that a script or another session started. A rate per 100 sessions
is only fair when the denominator holds sessions of one kind, so the recount in `results/` uses this module.

Signals, in order:

1. Claude Code writes an `entrypoint` field on session lines. `cli` and `claude-desktop` are sessions that
   a person typed into. `sdk-cli` (print mode) and `sdk-py` (the Python SDK) are headless runs.
2. Files written before that field existed (February and March 2026 here) are classified by their first
   line. A prompt that arrives through print mode, an SDK or the desktop app is logged as a
   `queue-operation` line before the first message. An interactive session starts with another line type.
   Checked on 2026-12-23 on the 550 files of my own that carry both signals and started before August 2026:
   the first-line rule agreed with `entrypoint` on every one (464 `cli`, 86 SDK or desktop app).
   The desktop app queues its prompts too, so the caller says which machines run the app (`app_host`).
3. A file with no user or assistant line is empty: a queued prompt that never ran.
4. A Codex rollout names an `originator` in its `session_meta` line.
"""
from __future__ import annotations

import json
from pathlib import Path

USER = "user"          # a person started the session and typed into it
SCRIPT = "script"      # a script, a timer or an eval runner started it
SESSION = "session"    # another agent session started it
EMPTY = "empty"        # no model message in the file
UNKNOWN = "unknown"

CLAUDE_ENTRYPOINTS = {"cli": USER, "claude-desktop": USER, "sdk-cli": SCRIPT, "sdk-py": SCRIPT}
# Originators seen in my own rollouts. Add yours here; an unlisted originator is counted as UNKNOWN.
CODEX_ORIGINATORS = {"Codex Desktop": USER, "codex_exec": SCRIPT, "Claude Code": SESSION}


def claude_start(path: Path, limit: int = 2000) -> dict:
    """Read the start of a Claude Code session file: entrypoint, first line type, any message at all."""
    entrypoint: str | None = None
    first_type: str | None = None
    has_message = False
    with Path(path).open(encoding="utf-8", errors="replace") as stream:
        for index, line in enumerate(stream):
            if index >= limit or (entrypoint and has_message):
                break
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if not isinstance(row, dict):
                continue
            if first_type is None:
                first_type = str(row.get("type"))
            if entrypoint is None and isinstance(row.get("entrypoint"), str) and row["entrypoint"]:
                entrypoint = row["entrypoint"]
            if row.get("type") in ("user", "assistant"):
                has_message = True
    return {"entrypoint": entrypoint, "first_type": first_type, "has_message": has_message}


def started_by(harness: str, start: dict, *, app_host: bool = False) -> str:
    """Classify one session. `start` is `claude_start(path)` or `{"originator": ...}` for Codex.

    `app_host`: the file comes from a machine where queued prompts come from the desktop app, not from scripts.
    It matters only for Claude Code files that have no `entrypoint` field.
    """
    if harness == "codex":
        return CODEX_ORIGINATORS.get(str(start.get("originator")), UNKNOWN)
    if harness != "claude":
        return UNKNOWN
    if not start.get("has_message"):
        return EMPTY
    entrypoint = start.get("entrypoint")
    if entrypoint:
        return CLAUDE_ENTRYPOINTS.get(entrypoint, UNKNOWN)
    if start.get("first_type") == "queue-operation":
        return USER if app_host else SCRIPT
    return USER


__all__ = ["USER", "SCRIPT", "SESSION", "EMPTY", "UNKNOWN", "claude_start", "started_by"]
