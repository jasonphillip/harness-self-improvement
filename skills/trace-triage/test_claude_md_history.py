"""Offline regression tests for global-rule history and rate comparisons."""
import subprocess
from datetime import date
from pathlib import Path

from lib.trace_analytics.detectors import SessionTrace
from lib.trace_analytics import detectors

from lib.trace_analytics.claude_md_history import extract_lines, map_line, measure_detector, verdict


def git(repo, *args, date_string=None):
    env = None
    if date_string:
        import os
        env = {**os.environ, "GIT_AUTHOR_DATE": date_string, "GIT_COMMITTER_DATE": date_string}
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, env=env)


def test_added_lines_and_rewrap(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    git(repo, "config", "user.name", "Fixture")
    git(repo, "config", "user.email", "fixture@example.invalid")
    path = repo / "CLAUDE.md"
    path.write_text("- Use the Monitor tool for background polling.\n")
    git(repo, "add", "CLAUDE.md")
    git(repo, "commit", "-qm", "first", date_string="2026-09-01T12:00:00+0000")
    path.write_text("- Use the Monitor tool\n  for background polling.\n- Never use pgrep -f in a wait loop.\n")
    git(repo, "add", "CLAUDE.md")
    git(repo, "commit", "-qm", "second", date_string="2026-09-10T12:00:00+0000")
    rows = extract_lines(repo, "CLAUDE.md")
    assert len(rows) == 2
    assert [r.day for r in rows] == [date(2026, 9, 1), date(2026, 9, 10)]
    assert all(len(r.commit) == 40 for r in rows)


def test_override_and_overlap():
    ledger = {"verify-before-definitive-claim": {"rule": "Verify before a definitive claim"}}
    ledger["monitor-tool-for-background-polling"] = {"rule": "Use Monitor tool for background polling"}
    assert map_line("Use the Monitor tool for background polling", ledger,
                    {"monitor tool": "monitor-tool-for-background-polling"}) == ("monitor-tool-for-background-polling", "lesson")
    assert map_line("Verify before a definitive claim", ledger, {}) == ("verify-before-definitive-claim", "lesson")
    assert map_line("**State plainly** only what a command established", ledger,
                    {"state plainly only what a command": "verify-before-definitive-claim"}) == ("verify-before-definitive-claim", "lesson")


def test_before_after_dedup_privacy_and_verdict():
    day = date(2026, 9, 15)
    sessions = [SessionTrace(f"b{i}", timestamp="2026-09-10T00:00:00Z", model="m") for i in range(6)]
    sessions += [SessionTrace("b0", timestamp="2026-09-10T00:00:00Z", model="m")]
    sessions += [SessionTrace("private", project="/tmp/private-project", timestamp="2026-09-10T00:00:00Z")]
    sessions += [SessionTrace(f"a{i}", timestamp="2026-09-20T00:00:00Z", model="n") for i in range(6)]
    hit_ids = {"b0", "b1", "b2", "b3", "b4", "private", "a0"}
    measured = measure_detector(day, sessions, hit_ids)
    assert measured["before"] == (5, 6)
    assert measured["after"] == (1, 6)
    assert measured["verdict"] == "dropped"
    assert verdict(4, 1, 6, 6) == "too little data (< 5 before-hits)"
