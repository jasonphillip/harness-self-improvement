"""trace_triage.sh archive step (2026-09-30): a triaged candidate leaves candidates/ so the next
weekly run covers only new sessions. Engines are stubbed; nothing here calls codex or claude.
Run: python3 tests/test_trace_triage_archive.py  (or pytest)."""
from __future__ import annotations

import os
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
import json

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from tests.test_trace_analytics_core import _claude_lines, _write_jsonl  # noqa: E402

SCRIPT = REPO / "skills" / "trace-triage" / "scripts" / "trace_triage.sh"
DATE = time.strftime("%Y-%m-%d")

CODEX_STUB = """#!/usr/bin/env bash
# stand-in for `codex exec ... -o FILE -`: writes a canned answer, exits $STUB_CODEX_RC
out=""
while [[ $# -gt 0 ]]; do case "$1" in -o) out="$2"; shift 2 ;; *) shift ;; esac; done
cat > /dev/null
[[ "${STUB_CODEX_RC:-0}" -eq 0 ]] && printf '## Clusters\\nstub\\n' > "$out"
exit "${STUB_CODEX_RC:-0}"
"""
CLAUDE_STUB = """#!/usr/bin/env bash
cat > /dev/null
[[ "${STUB_CLAUDE_RC:-0}" -eq 0 ]] && printf '## Clusters\\nstub\\n'
exit "${STUB_CLAUDE_RC:-0}"
"""


class World:
    """A scratch wiki + trace store + stub engines on PATH."""

    def __init__(self, td: str):
        self.root = Path(td)
        self.wiki = self.root / "wiki"
        self.cands = self.wiki / "claude-auto" / "trace-analytics" / "candidates"
        self.out = self.wiki / "claude-auto" / "trace-triage"
        self.archive = self.out / "triaged" / DATE
        self.cands.mkdir(parents=True)
        bindir = self.root / "bin"
        bindir.mkdir()
        for name, body in (("codex", CODEX_STUB), ("claude", CLAUDE_STUB)):
            p = bindir / name
            p.write_text(body)
            p.chmod(p.stat().st_mode | stat.S_IXUSR)
        self.env = {**os.environ, "TRACE_TRIAGE_WIKI": str(self.wiki), "TRACE_ANALYTICS_PYTHON": sys.executable,
                    "PATH": f"{bindir}:{os.environ['PATH']}", "TMPDIR": str(self.root)}

    def candidate(self, id8: str, age_s: int = 0, trace: bool = True) -> Path:
        """One candidate note (+ its trace unless trace=False), mtime `age_s` seconds ago."""
        session = f"{id8}-0000-0000-0000-000000000000"
        tpath = self.root / "traces" / "-p" / f"{session}.jsonl"
        if trace:
            _write_jsonl(tpath, _claude_lines(session=session))
        c = self.cands / f"claude-{id8}.md"
        c.write_text(f"---\nharness: claude\nsession_id: {session}\npath: {tpath}\n---\n")
        t = time.time() - age_s
        os.utime(c, (t, t))
        return c

    def run(self, *args: str, **env: str) -> subprocess.CompletedProcess:
        return subprocess.run([str(SCRIPT), "--no-changelog", *args], env={**self.env, **env},
                              capture_output=True, text=True)


def test_triaged_candidate_is_archived():
    with tempfile.TemporaryDirectory() as td:
        w = World(td)
        c = w.candidate("abcdef12")
        r = w.run()
        assert r.returncode == 0, r.stderr
        assert (w.out / f"triage-{DATE}.md").exists()
        assert not c.exists(), "triaged candidate still in candidates/"
        assert (w.archive / c.name).exists()


def test_empty_candidates_is_a_clean_exit():
    """After archiving, an empty candidates/ is the normal state of a quiet week: exit 0, no report."""
    with tempfile.TemporaryDirectory() as td:
        w = World(td)
        r = w.run()
        assert r.returncode == 0, r.stderr
        assert not (w.out / f"triage-{DATE}.md").exists()


def test_undigestible_candidate_goes_to_skipped():
    with tempfile.TemporaryDirectory() as td:
        w = World(td)
        w.candidate("abcdef12")
        gone = w.candidate("deadbeef", trace=False)      # its trace file does not exist
        r = w.run()
        assert r.returncode == 0, r.stderr
        assert not gone.exists()
        assert (w.archive / "skipped" / gone.name).exists()


def test_no_archive_flag_leaves_candidates():
    with tempfile.TemporaryDirectory() as td:
        w = World(td)
        c = w.candidate("abcdef12")
        r = w.run("--no-archive")
        assert r.returncode == 0, r.stderr
        assert c.exists() and not w.archive.exists()


def test_engine_none_leaves_candidates():
    with tempfile.TemporaryDirectory() as td:
        w = World(td)
        c = w.candidate("abcdef12")
        r = w.run("--engine", "none")
        assert r.returncode == 0, r.stderr
        assert c.exists() and not w.archive.exists()


def test_outcome_reaches_engine_prompt():
    with tempfile.TemporaryDirectory() as td:
        w = World(td)
        candidate = w.candidate("abcdef12")
        candidate.write_text(candidate.read_text().replace("---\n", "outcome: completed-verified\n---\n", 1))
        result = w.run("--engine", "none")
        assert result.returncode == 0, result.stderr
        assert "outcome: completed-verified" in result.stdout
        assert "should say what worked, not only what failed" in result.stdout


def test_codex_candidate_is_digested_without_reasoning_or_success_output():
    with tempfile.TemporaryDirectory() as td:
        w = World(td)
        source = w.root / "rollout-synthetic.jsonl"
        rows = [
            {"type": "session_meta", "payload": {"id": "abcdef12-0000-0000-0000-000000000000", "cwd": str(w.root)}},
            {"type": "response_item", "payload": {"type": "reasoning", "text": "private reasoning"}},
            {"type": "event_msg", "payload": {"type": "user_message", "message": "inspect"}},
            {"type": "response_item", "payload": {"type": "function_call", "name": "exec_command", "arguments": "{}", "call_id": "x"}},
            {"type": "response_item", "payload": {"type": "function_call_output", "call_id": "x", "output": "private success output"}},
        ]
        source.write_text("".join(json.dumps(row) + "\n" for row in rows))
        candidate = w.cands / "codex-abcdef12.md"
        candidate.write_text(f"---\nharness: codex\npath: {source}\n---\n")
        result = w.run("--engine", "none")
        assert result.returncode == 0, result.stderr
        assert "harness: codex" in result.stdout
        assert "private reasoning" not in result.stdout
        assert "private success output" not in result.stdout
        assert candidate.exists()


def test_failed_engines_leave_candidates():
    with tempfile.TemporaryDirectory() as td:
        w = World(td)
        c = w.candidate("abcdef12")
        r = w.run(STUB_CODEX_RC="1", STUB_CLAUDE_RC="1")
        assert r.returncode == 1
        assert c.exists() and not w.archive.exists()


def test_candidate_left_out_by_budget_stays_for_next_week():
    with tempfile.TemporaryDirectory() as td:
        w = World(td)
        new = w.candidate("abcdef12", age_s=0)
        old = w.candidate("0badf00d", age_s=3600)
        full = w.run("--engine", "none")
        assert full.returncode == 0, full.stderr
        budget = len(full.stdout.encode()) - 1            # one byte short of both digests
        r = w.run(TRACE_TRIAGE_MAX_CHARS=str(budget))
        assert r.returncode == 0, r.stderr
        assert (w.archive / new.name).exists() and not new.exists()
        assert old.exists(), "the candidate that did not fit must stay in candidates/"


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok", name)
