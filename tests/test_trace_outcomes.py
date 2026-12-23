import json

from lib.trace_analytics import core, outcomes, report
from lib.trace_analytics.model import SessionRecord


def test_last_stop_decision_and_precedence(tmp_path):
    root = tmp_path / "claude-outcomes"
    root.mkdir()
    (root / "2026-09.jsonl").write_text(json.dumps({"session_id": "a", "decision": "blocked"}) + "\n")
    rows = [
        ("a", "blocked"), ("b", "pass-no-verify"), ("a", "pass-verified"),
        ("c", "blocked"), ("d", "pass-verified"), ("d", "loop-exit"),
        ("e", "pass-verified"), ("f", "pass-no-verify"),
    ]
    (root / "2026-10.jsonl").write_text("".join(json.dumps({"session_id": sid, "decision": decision}) + "\n"
                                               for sid, decision in rows))
    assert outcomes.read_decisions(root) == {"a": "pass-verified", "b": "pass-no-verify",
                                              "c": "blocked", "d": "loop-exit",
                                              "e": "pass-verified", "f": "pass-no-verify"}
    assert outcomes.read_decisions(tmp_path / "absent") == {}
    records = [SessionRecord("claude", sid, "synthetic") for sid in "abcdefg"]
    records[0].extra["reverted"] = True
    records[1].extra.update(corrected=1, corrected_status="judged")
    records[2].extra["interrupted"] = 1
    records[6].extra["interrupted"] = 1
    core.analyze(records)
    core.apply_human_signals(records)
    summary = core.summarize(records, harness="claude", outcome_decisions=outcomes.read_decisions(root))
    assert summary["session_outcomes"]["labels"] == {
        "a": "reverted", "b": "corrected", "c": "claimed-unverified", "d": "unknown",
        "e": "completed-verified", "f": "completed-unverified", "g": "interrupted-only"}


def test_outcome_share_controls_candidates_and_session_rows(tmp_path):
    records = [SessionRecord("claude", str(i), "synthetic", steps=61) for i in range(10)]
    core.analyze(records)
    core.apply_human_signals(records)
    decisions = {str(i): "pass-verified" for i in range(3)}
    summary = core.summarize(records, harness="claude", outcome_decisions=decisions)
    assert summary["session_outcomes"]["labeled_share"] == .3
    assert summary["sessions_table"][0]["outcome"] in {"completed-verified", "unknown"}
    assert all("outcome" in row for row in summary["sessions_table"])
    paths = report.write_candidates(tmp_path / "high", records, summary=summary)
    assert all("outcome: " in open(path).read() for path in paths)
    low = core.summarize(records, harness="claude", outcome_decisions={"0": "pass-verified"})
    assert all("outcome" not in row for row in low["sessions_table"])
    paths = report.write_candidates(tmp_path / "low", records, summary=low)
    assert all("outcome: " not in open(path).read() for path in paths)
    assert "outcomes not used (share 10 % < 30 %)" in report.render_markdown(low)
