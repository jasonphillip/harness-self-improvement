"""Shared boundary for sessions that must not leave local analysis."""
from __future__ import annotations

from pathlib import Path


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
    return any("private-project" in str(value).lower() for value in values if value)
