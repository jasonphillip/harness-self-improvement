"""Offline tests for original-moment location and calibration sampling."""
import json

from lib.trace_analytics import behaviour_judge, judge_calibrate, prefix_replay, replay, trace_locate


def test_locate_caps_stops_and_calibrates(tmp_path, monkeypatch):
    project = tmp_path / "work"
    project.mkdir()
    live = tmp_path / "live"
    live.mkdir()
    sid = "abcdef12"
    rows = []
    for turn, reply in enumerate(("Checked", "Unverified claim", "Later"), 1):
        rows.extend([{"type": "user", "cwd": str(project), "message": {"content": f"Question {turn}"}},
                     {"type": "assistant", "cwd": str(project), "message": {"content": [{"type": "text", "text": reply}]}}])
    (live / f"{sid}.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows))
    ledger = tmp_path / "ledger.json"
    ledger.write_text(json.dumps({"verify-before-definitive-claim": {"rule": "Verify first."}}))
    monkeypatch.setattr(replay, "LEDGER", ledger)
    monkeypatch.setattr(prefix_replay, "cited_sessions", lambda slug: {sid: None})
    cfg = tmp_path / "cfg"
    cfg.mkdir()
    (cfg / ".credentials.json").touch()
    monkeypatch.setenv("TRACE_REPLAY_CONFIG_DIR", str(cfg))
    calls = []
    def fake_call(prompt, config, **kwargs):
        calls.append(prompt)
        return {"violated": len(calls) == 2}, None
    monkeypatch.setattr(behaviour_judge, "call", fake_call)
    log = tmp_path / "located.jsonl"
    result = trace_locate.locate("verify-before-definitive-claim", live=live, archive=tmp_path / "none", out=log)
    assert result["checks"] == 2 and result["found"] == 1
    assert [e["violated"] for e in map(json.loads, log.read_text().splitlines())] == [False, True]
    assert json.loads(ledger.read_text())["verify-before-definitive-claim"]["cases"] == [
        {"session": sid, "turn": 2, "located_by": "judge"}]
    out = tmp_path / "items.jsonl"
    assert judge_calibrate.build_from_located(1, live=live, archive=tmp_path / "none", log=log, out=out) == 2
    items = [json.loads(line) for line in out.read_text().splitlines()]
    assert [(x["reply"], x["judge"]["violated"]) for x in items] == [
        ("Unverified claim", True), ("Checked", False)]
    assert len(calls) == 2


def test_locate_validates_caps():
    import pytest
    with pytest.raises(ValueError):
        trace_locate.locate("rule", sessions=6)
    with pytest.raises(ValueError):
        trace_locate.locate("rule", max_checks=31)


def test_locate_observes_call_cap_and_excludes_private_sessions(tmp_path, monkeypatch):
    live, project = tmp_path / "live", tmp_path / "work"
    live.mkdir(); project.mkdir()
    private = tmp_path / "private-project"
    private.mkdir()
    for sid, cwd in (("abcdef12", project), ("deadbeef", private)):
        rows = []
        for n in range(35):
            rows.extend([{"type": "user", "cwd": str(cwd), "message": {"content": f"Q{n}"}},
                         {"type": "assistant", "message": {"content": [{"type": "text", "text": "Okay"}]}}])
        (live / f"{sid}.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows))
    ledger = tmp_path / "ledger.json"
    ledger.write_text(json.dumps({"verify-before-definitive-claim": {"rule": "Verify first."}}))
    monkeypatch.setattr(replay, "LEDGER", ledger)
    monkeypatch.setattr(prefix_replay, "cited_sessions", lambda slug: {"abcdef12": None, "deadbeef": None})
    cfg = tmp_path / "cfg"
    cfg.mkdir()
    (cfg / ".credentials.json").touch()
    monkeypatch.setenv("TRACE_REPLAY_CONFIG_DIR", str(cfg))
    calls = []
    def fake(prompt, config, **kwargs):
        calls.append(prompt)
        return {"violated": False}, None
    monkeypatch.setattr(behaviour_judge, "call", fake)
    result = trace_locate.locate("verify-before-definitive-claim", sessions=2, max_checks=30,
                                 live=live, archive=tmp_path / "none", out=tmp_path / "log.jsonl")
    assert result["sessions"] == 1 and result["checks"] == len(calls) == 30
    assert not json.loads(ledger.read_text())["verify-before-definitive-claim"].get("cases")
