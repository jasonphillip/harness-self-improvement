"""Shared boundary for sessions that must not leave local analysis."""
from __future__ import annotations

import os
from pathlib import Path


def private_markers() -> tuple[str, ...]:
    """Lower-case substrings that mark a project as private (never sent to a hosted model).

    Set TRACE_PRIVATE_PROJECTS to a comma-separated list. Default: "private-project".
    """
    raw = os.environ.get("TRACE_PRIVATE_PROJECTS", "private-project")
    return tuple(part.strip().lower() for part in raw.split(",") if part.strip())


class PrivateSessionError(ValueError):
    """A private session was refused before a digest or hosted call."""


def is_private_session(record_or_path) -> bool:
    """Match project cwd and Claude project-directory names across hosts."""
    if isinstance(record_or_path, dict):
        values = (record_or_path.get(key) for key in ("project", "cwd", "path", "directory"))
    elif isinstance(record_or_path, (str, Path)):
        values = (record_or_path,)
    else:
        values = (getattr(record_or_path, key, None) for key in ("project", "cwd", "path", "directory"))
    markers = private_markers()
    return any(marker in str(value).lower() for value in values if value for marker in markers)
