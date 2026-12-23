import json
from datetime import datetime, timezone

import pytest

from lib.trace_analytics import core, reader_claude, spend_guard, corrected, report
from lib.trace_analytics.model import SessionRecord


def _trace(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(row) for row in rows) + "\n")
    return reader_claude.parse_file(path)


def test_human_signals_from_synthetic_trace(tmp_path):
    rows = [
        {"type": "system", "permissionMode": "default"},
        {"type": "user", "message": {"content": "Build this"}},
        {"type": "assistant", "message": {"id": "a", "content": [
            {"type": "text", "text": "I changed the file"},
            {"type": "tool_use", "id": "t", "name": "Edit", "input": {"file_path": "a.py"}}],
            "usage": {"input_tokens": 20, "cache_read_input_tokens": 100, "output_tokens": 5}}},
        {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t",
            "content": "Permission denied", "is_error": True}]}},
        {"type": "user", "message": {"content": "[Request interrupted by user"}},
        {"type": "user", "message": {"content": "No, I said change the other file"}},
    ]
    rec = _trace(tmp_path / "main.jsonl", rows)
    assert rec.extra["interrupted"] == 1
    assert rec.extra["denied"] == 1
    assert rec.extra["permission_mode"] == "default"
    assert rec.extra["noncached_tokens"] == 25
    assert rec.extra["corrected_prefilter"] == 1
    assert len(reader_claude.collect_correction_hits(tmp_path / "main.jsonl")) == 1


def test_denial_requires_rejection_context(tmp_path):
    rows = [{"type": "user", "message": {"content": [{"type": "tool_result",
             "content": "The article discussed denied claims", "is_error": False}]}},
            {"type": "user", "message": {"content": [{"type": "tool_result",
             "content": "hook blocked execution", "is_error": False}]}}]
    assert _trace(tmp_path / "main.jsonl", rows).extra["denied"] == 1


def test_revert_and_verified_done_gate(tmp_path):
    rows = [{"type": "assistant", "message": {"id": "edit", "content": [
                {"type": "tool_use", "name": "Edit", "input": {"file_path": "a.py"}}]}},
            {"type": "assistant", "message": {"id": "restore", "content": [
                {"type": "tool_use", "name": "Bash", "input": {"command": "git restore a.py"}}]}},
            {"type": "system", "content": "verified_done_gate passed"}]
    rec = _trace(tmp_path / "main.jsonl", rows)
    assert rec.extra["reverted"] is True
    assert rec.extra["verified_done"] is True
    core.analyze([rec]); core.apply_human_signals([rec])
    assert core.summarize([rec])["session_outcomes"]["distribution"] == {"reverted": 1}


@pytest.mark.parametrize("prompt,hit", [
    ("No, I asked for the other file", True), ("No. Undo that", True),
    ("that's not what I wanted", True), ("you didnt change it", True),
    ("No", False), ("No thanks", False), ("Again, please", True),
])
def test_prefilter(prompt, hit):
    assert reader_claude.is_correction_prefilter(prompt) is hit


def test_subagent_and_health_excluded(tmp_path):
    rows = [{"type": "user", "message": {"content": "Wrong, revert it"}}]
    sub = _trace(tmp_path / "subagents" / "agent-1.jsonl", rows)
    health = _trace(tmp_path / "-home-user-projects-private-project" / "x.jsonl", rows)
    assert sub.extra["corrected_prefilter"] == 0
    assert health.extra["corrected_prefilter"] == 0
    assert reader_claude.collect_correction_hits(tmp_path / "subagents" / "agent-1.jsonl") == []


def test_p90_main_30_day_and_human_flag():
    records = []
    for i in range(10):
        r = SessionRecord("claude", str(i), "x", started="2026-10-06T00:00:00Z")
        r.extra["noncached_tokens"] = 10 * (i + 1)
        records.append(r)
    sub = SessionRecord("claude", "sub", "x", subagent=True, started="2026-10-06T00:00:00Z")
    sub.extra["noncached_tokens"] = 100000
    old = SessionRecord("claude", "old", "x", started="2026-08-01T00:00:00Z")
    old.extra["noncached_tokens"] = 200000
    records += [sub, old]
    threshold = core.apply_human_signals(records, now=datetime(2026, 10, 7, tzinfo=timezone.utc))
    assert threshold == 91
    assert "COST_HEAVY" in records[9].extra["signals"]
    assert sub.extra["signals"]["COST_HEAVY"] == 0
    records[0].extra.update(interrupted=1, corrected=1, corrected_status="judged")
    core.apply_human_signals(records, now=datetime(2026, 10, 7, tzinfo=timezone.utc))
    assert "HUMAN_CORRECTED" in records[0].flags
    weekly = records[8:10]
    assert core.apply_human_signals(weekly, now=datetime(2026, 10, 7, tzinfo=timezone.utc),
                                    cohort_records=records) == 91


def test_spend_guard_refuses_rolling_caps(tmp_path, capsys):
    ledger = tmp_path / "spend.jsonl"
    now = datetime(2026, 10, 7, 20, tzinfo=timezone.utc)
    spend_guard.record("weekly", {"usd": 10}, {"usd": 12}, ledger_path=ledger, now=now)
    with pytest.raises(spend_guard.SpendCapReached):
        spend_guard.check(1, usage_fn=lambda: {"usd": 12}, ledger_path=ledger, now=now)
    assert capsys.readouterr().out.startswith("TRACE SPEND CAP REACHED:")


def test_spend_guard_week_and_run_cap(tmp_path):
    ledger = tmp_path / "spend.jsonl"
    now = datetime(2026, 10, 7, 20, tzinfo=timezone.utc)
    for days in (1, 2, 3, 4, 5):
        from datetime import timedelta
        spend_guard.record("weekly", {"usd": 1}, {"usd": 2.7}, ledger_path=ledger,
                           now=now - timedelta(days=days))
    with pytest.raises(spend_guard.SpendCapReached):
        spend_guard.check(1, usage_fn=lambda: {"usd": 9}, ledger_path=ledger, now=now)
    with pytest.raises(spend_guard.SpendCapReached):
        spend_guard.check(3.01, usage_fn=lambda: {"usd": 9}, ledger_path=tmp_path / "empty", now=now)


def test_judge_uses_bounded_items_and_excludes_private_sessions(tmp_path, monkeypatch):
    rows = [{"type": "user", "message": {"content": "Start"}},
            {"type": "assistant", "message": {"id": "a", "content": "Changed it"}},
            {"type": "user", "message": {"content": "Wrong, undo it"}}]
    main = _trace(tmp_path / "main.jsonl", rows)
    sub = _trace(tmp_path / "subagents" / "agent-1.jsonl", rows)
    health = _trace(tmp_path / "-home-user-projects-private-project" / "x.jsonl", rows)
    class FakeGuard:
        calls = []
        def check(self, cap):
            self.calls.append(cap)
            return {"usd": 1}
        def usage_total(self):
            return {"usd": 1.01}
        def record(self, *args):
            self.calls.append(args)
    guard = FakeGuard()
    def runner(cmd, **kwargs):
        items = [json.loads(line) for line in open(cmd[cmd.index("--in") + 1])]
        assert len(items) == 1
        assert len(items[0]["state"]) <= 400
        out = cmd[cmd.index("--out") + 1]
        with open(out, "w") as fh:
            fh.write(json.dumps({"id": items[0]["id"], "answers": {"corrected": {"type": "noul", "noul": .93}}}) + "\n")
        return type("Result", (), {"returncode": 0})()
    assert corrected.judge([main, sub, health], runner=runner, guard=guard,
                           threshold_path=tmp_path / "missing.json") == 1
    assert main.extra["corrected"] == 1
    assert main.extra["corrected_status"] == "uncalibrated"
    assert "corrected" not in health.extra
    assert "corrected" not in sub.extra
    assert guard.calls[0] == 1.0


def test_report_signals_outcomes_and_candidate(tmp_path):
    rec = SessionRecord("claude", "main", "synthetic", started="2026-10-06T00:00:00Z")
    rec.extra.update(interrupted=1, denied=2, corrected=1, corrected_status="judged",
                     permission_mode="default", noncached_tokens=100, tool_calls_n=10)
    core.analyze([rec])
    p90 = core.apply_human_signals([rec], now=datetime(2026, 10, 7, tzinfo=timezone.utc))
    summary = core.summarize([rec], harness="claude", extra_meta={"cost_heavy_p90_tokens": p90})
    assert summary["signals"]["DENIED"]["count"] == 2
    assert summary["denials_by_mode"]["default"]["per_100_calls"] == 20
    assert summary["session_outcomes"]["distribution"] == {"corrected": 1}
    assert "HUMAN_CORRECTED" in rec.flags
    assert len(report.write_candidates(tmp_path, [rec])) == 1
    assert "## Session outcomes (study)" in report.render_markdown(summary)


def test_calibration_runs_batch_under_guard_and_saves_threshold(tmp_path):
    labeled = tmp_path / "labeled.jsonl"
    labeled.write_text(json.dumps({"id": "s:0", "state": "Wrong, undo it", "label": "yes"}) + "\n")
    class FakeGuard:
        def __init__(self): self.calls = []
        def check(self, cap): self.calls.append("check"); return {"usd": 1}
        def usage_total(self): return {"usd": 1.001}
        def record(self, *args): self.calls.append("record")
    guard = FakeGuard()
    def runner(cmd, **kwargs):
        if cmd[1] == "batch":
            out = cmd[cmd.index("--out") + 1]
            with open(out, "w") as fh:
                fh.write(json.dumps({"id": "s:0", "answers": {"corrected": {"type": "noul", "noul": .9}}}) + "\n")
            return type("Result", (), {"returncode": 0})()
        return type("Result", (), {"returncode": 0, "stdout": json.dumps({"threshold": .8})})()
    result = corrected.calibrate(labeled, runner=runner, guard=guard,
                                 threshold_path=tmp_path / "threshold.json")
    assert result["precision"] == 1 and result["recall"] == 1
    assert corrected.load_threshold(tmp_path / "threshold.json") == .8
    assert guard.calls == ["check", "record"]
