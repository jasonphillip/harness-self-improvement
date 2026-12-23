"""Who started a session (lib/trace_analytics/origin.py). Synthetic files only."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from lib.trace_analytics import origin  # noqa: E402

USER_LINE = {"type": "user", "message": {"role": "user", "content": "list the files"}}
REPLY_LINE = {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": "ok"}]}}
QUEUE_LINE = {"type": "queue-operation", "operation": "enqueue", "content": "list the files"}


def _write(tmp_path: Path, rows: list[dict]) -> Path:
    path = tmp_path / "session.jsonl"
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    return path


@pytest.mark.parametrize("entrypoint,expected", [
    ("cli", origin.USER), ("claude-desktop", origin.USER),
    ("sdk-cli", origin.SCRIPT), ("sdk-py", origin.SCRIPT), ("something-new", origin.UNKNOWN),
])
def test_entrypoint_field_decides(tmp_path: Path, entrypoint: str, expected: str) -> None:
    path = _write(tmp_path, [{"type": "mode", "mode": "normal"},
                             {**USER_LINE, "entrypoint": entrypoint}, {**REPLY_LINE, "entrypoint": entrypoint}])
    assert origin.started_by("claude", origin.claude_start(path)) == expected


def test_headless_run_with_entrypoint_is_a_script_even_when_the_queue_line_comes_first(tmp_path: Path) -> None:
    path = _write(tmp_path, [QUEUE_LINE, {**USER_LINE, "entrypoint": "sdk-cli"}, REPLY_LINE])
    start = origin.claude_start(path)
    assert start["first_type"] == "queue-operation"
    assert origin.started_by("claude", start) == origin.SCRIPT


def test_old_file_without_the_field_uses_the_first_line(tmp_path: Path) -> None:
    interactive = _write(tmp_path, [{"type": "file-history-snapshot"}, USER_LINE, REPLY_LINE])
    assert origin.started_by("claude", origin.claude_start(interactive)) == origin.USER
    queued = _write(tmp_path, [QUEUE_LINE, {"type": "queue-operation", "operation": "dequeue"}, USER_LINE, REPLY_LINE])
    start = origin.claude_start(queued)
    assert origin.started_by("claude", start) == origin.SCRIPT
    assert origin.started_by("claude", start, app_host=True) == origin.USER


def test_file_with_no_message_is_empty(tmp_path: Path) -> None:
    path = _write(tmp_path, [QUEUE_LINE, {"type": "queue-operation", "operation": "dequeue"}])
    assert origin.started_by("claude", origin.claude_start(path)) == origin.EMPTY
    assert origin.started_by("claude", origin.claude_start(path), app_host=True) == origin.EMPTY


def test_bad_lines_are_skipped(tmp_path: Path) -> None:
    path = tmp_path / "session.jsonl"
    path.write_text("not json\n[1, 2]\n" + json.dumps({**USER_LINE, "entrypoint": "cli"}) + "\n", encoding="utf-8")
    start = origin.claude_start(path)
    assert start == {"entrypoint": "cli", "first_type": "user", "has_message": True}


@pytest.mark.parametrize("originator,expected", [
    ("Codex Desktop", origin.USER), ("codex_exec", origin.SCRIPT),
    ("Claude Code", origin.SESSION), ("another-client", origin.UNKNOWN), (None, origin.UNKNOWN),
])
def test_codex_originator(originator: str | None, expected: str) -> None:
    assert origin.started_by("codex", {"originator": originator}) == expected


def test_other_harness_is_unknown() -> None:
    assert origin.started_by("opencode", {}) == origin.UNKNOWN
