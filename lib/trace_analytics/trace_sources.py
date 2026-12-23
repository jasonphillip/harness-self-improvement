"""Trace roots shared by rule-effect commands. WP3 can extend this provider."""
from __future__ import annotations

from pathlib import Path
from contextlib import contextmanager
import io

from .reader_claude import DEFAULT_ROOT, iter_files


def iter_claude_paths(roots=None):
    for root in roots or [Path(DEFAULT_ROOT)]:
        if Path(root).exists():
            yield from iter_files(str(root))


def iter_codex_paths(roots):
    for root in roots:
        root = Path(root)
        if root.is_file() and root.name.startswith("rollout-") and root.name.endswith((".jsonl", ".jsonl.zst")):
            yield root
        elif root.is_dir():
            yield from (p for p in root.rglob("rollout-*") if p.name.endswith((".jsonl", ".jsonl.zst")))


@contextmanager
def open_jsonl(path):
    """Stream plain or zstd compressed JSONL without materializing the rollout."""
    path = Path(path)
    if path.name.endswith(".jsonl.zst"):
        import zstandard
        with path.open("rb") as raw, zstandard.ZstdDecompressor().stream_reader(raw) as decoded:
            with io.TextIOWrapper(decoded, encoding="utf-8", errors="replace") as stream:
                yield stream
    else:
        with path.open(encoding="utf-8", errors="replace") as stream:
            yield stream
