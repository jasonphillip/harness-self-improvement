"""Trace roots shared by rule-effect commands. WP3 can extend this provider."""
from __future__ import annotations

from pathlib import Path

from .reader_claude import DEFAULT_ROOT, iter_files


def iter_claude_paths(roots=None):
    for root in roots or [Path(DEFAULT_ROOT)]:
        if Path(root).exists():
            yield from iter_files(str(root))
