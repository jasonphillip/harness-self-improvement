"""A/B admission tests use scratch ledgers and approved scenario fixtures."""
import importlib.util
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location("apply_lessons_gate", HERE / "scripts/apply_lessons.py")
apply = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(apply)


def _run(tmp_path, *, scenario=False, ab=None, prefix_ab=None, promoted=False, cap=12, no_gate=False):
    wiki = tmp_path / "wiki"
    rules = wiki / "lessons/rules"
    rules.mkdir(parents=True)
    row = {"title": "Rule", "rule": "Check the result.", "scope": "universal", "paths": [],
           "confidence": "high", "seen": 1, "cited": 1, "first_seen": "2026-10-01",
           "last_seen": "2026-10-01", "sources": ["triage-2026-10-01.md"],
           "promoted": promoted, "promoted_date": "2026-10-01" if promoted else None,
           "state": "promoted" if promoted else "pending", "evicted": None,
           "rule_changed_at": "2026-10-01T00:00:00+00:00"}
    if ab is not None:
        row["ab"] = {"verdict": ab, "ts": "2026-10-02T00:00:00+00:00"}
    if prefix_ab is not None:
        row["prefix_ab"] = {"verdict": prefix_ab, "ts": "2026-10-02T00:00:00+00:00"}
    (rules / "ledger.json").write_text(json.dumps({"check-result": row}))
    scenario_dir = tmp_path / "scenarios"
    scenario_dir.mkdir()
    if scenario:
        (scenario_dir / "test.json").write_text(json.dumps({"id": "test", "slug": "check-result"}))
    triage = tmp_path / "triage-2026-10-08.md"
    triage.write_text("# Triage\n")
    args = [str(triage), "--wiki", str(wiki), "--scenarios-dir", str(scenario_dir),
            "--max-universal", str(cap)]
    if no_gate:
        args.append("--no-ab-gate")
    assert apply.main(args) == 0
    return json.loads((rules / "ledger.json").read_text())["check-result"], (rules / "pending.md").read_text()


@pytest.mark.parametrize("scenario,ab,reason", [
    (False, None, "needs scenario"), (True, None, "awaiting A/B"),
    (True, "no effect", "A/B: no effect"),
    (True, "scenario too easy", "A/B: scenario too easy"),
    (True, "unclear", "A/B: unclear"),
])
def test_pending_reasons(tmp_path, scenario, ab, reason):
    row, pending = _run(tmp_path, scenario=scenario, ab=ab)
    assert row["state"] == "pending" and row["pending_reason"] == reason
    assert reason in pending


def test_helps_promotes_and_cap_waits(tmp_path):
    row, _ = _run(tmp_path / "a", scenario=True, ab="helps")
    assert row["promoted"] and row["state"] == "promoted"
    row, _ = _run(tmp_path / "b", scenario=True, ab="helps", cap=0)
    assert row["state"] == "pending" and row["pending_reason"] == "cap full"


def test_prefix_helps_admits_even_if_scenario_ab_does_not(tmp_path):
    row, _ = _run(tmp_path, scenario=True, ab="scenario too easy", prefix_ab="helps")
    assert row["promoted"] and row["state"] == "promoted"


def test_old_ab_waits_and_grandfathered_row_stays(tmp_path):
    row, _ = _run(tmp_path / "a", scenario=True, ab="helps")
    row["promoted"] = False
    row["rule_changed_at"] = "2026-10-03T00:00:00+00:00"
    rules = tmp_path / "a/wiki/lessons/rules"
    (rules / "ledger.json").write_text(json.dumps({"check-result": row}))
    assert apply.main([str(tmp_path / "a/triage-2026-10-08.md"), "--wiki", str(tmp_path / "a/wiki"),
                       "--scenarios-dir", str(tmp_path / "a/scenarios")]) == 0
    stale = json.loads((rules / "ledger.json").read_text())["check-result"]
    assert stale["state"] == "pending" and stale["pending_reason"] == "awaiting A/B"
    old, _ = _run(tmp_path / "b", promoted=True)
    assert old["state"] == "promoted"


def test_no_ab_gate_restores_promotion(tmp_path):
    row, _ = _run(tmp_path, no_gate=True)
    assert row["promoted"]
