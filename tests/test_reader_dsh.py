"""reader_dsh — dsh (DeepSeek Harness) session logs → SessionRecord.

Fixture: tests/fixtures/dsh_session_synthetic.jsonl — a SYNTHETIC session in the format-v0 shape observed on the
real host2 logs (2026-08-22; structure only, no copied content). The test compresses it into the real on-disk
layout (`<root>/--cwd--/<id>/session.jsonl.zstd`, several concatenated zstd frames) and asserts:
  turns (only source.kind == "user"), assistant msgs, steps, a 4x identical-args loop, one tool error,
  token usage, redaction + truncation of the first prompt, delegation → subagent, state skip, since filter,
  uncompressed + torn-tail tolerance.
Run: python3 -m pytest tests/test_reader_dsh.py -q      (also runnable as a script: python3 tests/test_reader_dsh.py)
"""
from __future__ import annotations

import collections
import importlib.util
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
FIXTURE = REPO / "tests" / "fixtures" / "dsh_session_synthetic.jsonl"
SESSION_ID = "session-0f1e2d3c-aaaa-bbbb-cccc-000000000001"

if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))


def _load_reader():
    try:
        from lib.trace_analytics import reader_dsh  # namespace-package import (lib/ has __init__.py)
        return reader_dsh
    except ImportError:
        p = REPO / "lib" / "trace_analytics" / "reader_dsh.py"
        spec = importlib.util.spec_from_file_location("reader_dsh", p)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod


R = _load_reader()


# ---- fixture builders -----------------------------------------------------------------
def _zstd_frames(chunks: list[bytes]) -> bytes:
    """Concatenate independent zstd frames (one per chunk) — the dsh append-batch layout."""
    try:
        import zstandard  # type: ignore
        c = zstandard.ZstdCompressor()
        return b"".join(c.compress(ch) for ch in chunks)
    except ImportError:
        assert shutil.which("zstd"), "need python zstandard or the zstd CLI to build the fixture"
        out = b""
        for ch in chunks:
            out += subprocess.run(["zstd", "-q", "-c"], input=ch, capture_output=True, check=True).stdout
        return out


def _lines() -> list[bytes]:
    return [ln.encode() + b"\n" for ln in FIXTURE.read_text().splitlines() if ln.strip()]


def build_root(tmp: Path, delegation_variant: bool = True) -> Path:
    root = tmp / "sessions"
    # main session: .zstd, 4 frames (header frame + 3 append batches), like the real logs
    d = root / "--home-user-projects-demo-work--" / SESSION_ID
    d.mkdir(parents=True)
    lines = _lines()
    frames = [b"".join(lines[:1]), b"".join(lines[1:20]), b"".join(lines[20:40]), b"".join(lines[40:])]
    (d / "session.jsonl.zstd").write_bytes(_zstd_frames(frames))
    if delegation_variant:
        # a delegated child session, uncompressed, minimal: header(depth 1) + 1 user + 1 assistant
        d2 = root / "--home-user-projects-demo-work--" / "session-0f1e2d3c-aaaa-bbbb-cccc-000000000002"
        d2.mkdir(parents=True)
        t0 = 1755900500000
        recs = [
            {"type": "session", "version": 0, "id": "session-0f1e2d3c-aaaa-bbbb-cccc-000000000002",
             "createdAt": t0, "cwd": "/home/user/projects/demo/work", "delegationDepth": 1},
            {"type": "user/message", "seq": 0, "time": t0 + 10, "data": {"content": [{"type": "text", "text": "child task"}],
             "source": {"kind": "user"}, "role": "user", "id": "c1"}},
            {"type": "assistant/message", "seq": 1, "time": t0 + 500, "data": {"turn": 1, "step": 1,
             "message": {"role": "assistant", "content": [{"type": "text", "text": "child done"}], "id": "ca1"},
             "usage": {"inputTokens": 1200, "outputTokens": 8}}},
            {"type": "turn/end", "seq": 2, "time": t0 + 600, "data": {"turn": 1, "reason": {"kind": "completed"}}},
        ]
        (d2 / "session.jsonl").write_text("".join(json.dumps(r) + "\n" for r in recs))
    return root


def _main(records):
    return next(r for r in records if r.session_id == SESSION_ID)


# ---- tests ----------------------------------------------------------------------------
def test_counts_loop_error_tokens(tmp_path):
    root = build_root(tmp_path)
    stats = {}
    recs = list(R.iter_sessions(str(root), stats=stats))
    assert stats["files"] == 2 and len(recs) == 2
    s = _main(recs)
    assert s.harness == "dsh"
    assert s.project == "/home/user/projects/demo/work"
    assert s.started == "2025-08-22T22:00:00+00:00"
    assert s.ended == "2025-08-22T22:00:01+00:00"          # last record time (turn/end of turn 2 at +1000 ms)
    assert s.wall_s == 1.0
    assert s.turns == 2                                     # plugin / agent-instructions messages are NOT turns
    assert s.assistant_msgs == 8                            # 7 in turn 1 + 1 in turn 2
    assert len(s.tool_calls) == 6                           # ls, grep x4, read_file
    assert s.steps == 14
    assert s.tool_errors == 1
    names = collections.Counter(tc.name for tc in s.tool_calls)
    assert names == {"bash": 5, "read_file": 1}
    # loop: the same (name, args_hash) 4 times, consecutive
    hashes = collections.Counter((tc.name, tc.args_hash) for tc in s.tool_calls)
    assert max(hashes.values()) == 4
    grep_hash = R.args_hash({"command": "grep -rn TODO ."})
    assert hashes[("bash", grep_hash)] == 4
    assert [tc.args_hash for tc in s.tool_calls[1:5]] == [grep_hash] * 4
    assert s.tool_calls[0].args_hash == R.args_hash('{"command":"ls"}')   # str and dict args canonicalize alike
    assert all(tc.args_hash for tc in s.tool_calls)
    # ok flags: only the read_file failed
    assert [tc.ok for tc in s.tool_calls] == [True, True, True, True, True, False]
    assert s.tool_calls[-1].name == "read_file"
    assert all(tc.turn == 1 for tc in s.tool_calls)
    assert all(tc.ts and tc.ts.startswith("2025-08-22T22:00:0") for tc in s.tool_calls)
    # tokens: peak input / summed output across assistant messages
    assert s.max_input_tokens == 9000
    assert s.total_output_tokens == 20 + 15 * 4 + 12 + 40 + 50
    # extra
    assert s.subagent is False
    assert s.extra["delegationDepth"] == 0
    assert s.extra["title"] == "List files and grep TODO"
    assert s.extra["model"] == "deepseek-v4-flash" and s.extra["contextWindow"] == 458752
    assert s.extra["turn_error_ends"] == 1
    assert s.extra["turn_steps"] == [13, 1]
    assert s.to_dict()["tool_calls"] == 6


def test_first_prompt_redacted_and_bounded(tmp_path):
    s = _main(R.iter_sessions(str(build_root(tmp_path))))
    assert s.first_prompt.startswith("List the files in this repo")
    assert "sk-proj-" not in s.first_prompt
    assert "ghp_" not in s.first_prompt
    assert "REDACTED" in s.first_prompt
    assert len(s.first_prompt) <= 500
    assert "<tool output omitted>" not in json.dumps(s.to_dict())   # tool output never enters the record


def test_reasoning_stats(tmp_path):
    """dsh assistant/message 'reasoning' content parts: length-only stats, never the text itself.

    Fixture has 2 reasoning parts: a1/step1 "need the listing" (16 chars) and a7/step7 a 127-char block.
    Visible output ("text" parts) across the whole session: "Let me look." (12) + the a7 text (57) +
    turn 2's "One line." (9) = 78 chars.
    """
    s = _main(R.iter_sessions(str(build_root(tmp_path))))
    assert s.extra["reasoning_msgs"] == 2
    assert s.extra["reasoning_chars_total"] == 16 + 127
    assert s.extra["reasoning_chars_max"] == 127
    assert s.extra["reasoning_ratio"] == 1.83                  # round(143 / 78, 2)
    blob = json.dumps(s.to_dict())
    assert "need the listing" not in blob                      # length measured, text never stored
    assert "Listing and grep both completed" not in blob


def test_reasoning_stats_absent_when_no_reasoning(tmp_path):
    """A session with zero reasoning parts carries no reasoning_* keys (sparse extra, matches the codebase idiom)."""
    recs = list(R.iter_sessions(str(build_root(tmp_path))))
    child = next(r for r in recs if r.session_id.endswith("0002"))   # delegated child: text-only assistant message
    assert "reasoning_msgs" not in child.extra
    assert "reasoning_ratio" not in child.extra


def test_delegation_and_uncompressed(tmp_path):
    recs = list(R.iter_sessions(str(build_root(tmp_path))))
    child = next(r for r in recs if r.session_id.endswith("0002"))
    assert child.subagent is True and child.extra["delegationDepth"] == 1
    assert child.turns == 1 and child.assistant_msgs == 1 and child.steps == 1 and child.tool_calls == []
    assert child.path.endswith("session.jsonl")
    assert child.max_input_tokens == 1200


def test_state_skips_unchanged_and_since_filters(tmp_path):
    root = build_root(tmp_path)
    state, stats = {}, {}
    assert len(list(R.iter_sessions(str(root), state=state, stats=stats))) == 2
    assert len(state) == 2 and stats["skipped_unchanged"] == 0
    assert len(list(R.iter_sessions(str(root), state=state, stats=stats))) == 0
    assert stats["skipped_unchanged"] == 2
    # touch one file → only it is re-read
    p = next(iter(state))
    os.utime(p, (os.stat(p).st_atime, os.stat(p).st_mtime + 5))
    assert [r.path for r in R.iter_sessions(str(root), state=state, stats=stats)] == [p]
    # since in the future → nothing; since in the past → both (tz-aware and naive both accepted)
    assert list(R.iter_sessions(str(root), since=datetime.now(timezone.utc) + timedelta(days=1), stats=stats)) == []
    assert stats["skipped_old"] == 2
    assert len(list(R.iter_sessions(str(root), since=datetime.now() - timedelta(days=1)))) == 2


def test_single_file_root_and_torn_tail(tmp_path):
    root = build_root(tmp_path, delegation_variant=False)
    p = next(Path(root).rglob("session.jsonl.zstd"))
    recs = list(R.iter_sessions(str(p)))
    assert len(recs) == 1 and recs[0].session_id == SESSION_ID
    # torn tail: chop the last 40 bytes of the final frame → decoded prefix still parses
    data = p.read_bytes()
    p.write_bytes(data[:-40])
    recs = list(R.iter_sessions(str(p.parent)))
    assert len(recs) == 1 and recs[0].session_id == SESSION_ID
    assert recs[0].turns >= 1 and recs[0].assistant_msgs >= 1


def test_missing_root_yields_nothing(tmp_path):
    assert list(R.iter_sessions(str(tmp_path / "nope"))) == []


if __name__ == "__main__":
    sys.exit(subprocess.call([sys.executable, "-m", "pytest", "-q", __file__]))
