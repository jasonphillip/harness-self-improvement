"""Behavior checks for the score comparison command."""

import json
import subprocess
import sys
from pathlib import Path

import pytest


SCRIPT = Path(__file__).with_name("compare_scores.py")


def result(path, cases, partial=False):
    path.write_text(json.dumps({
        "partial": partial,
        "cases": [{"name": name, "arms": {"with": [
            {"passed": passed} for passed in outcomes
        ]}} for name, outcomes in cases.items()],
    }), encoding="utf-8")
    return path


def invoke(accepted, candidate, *options):
    return subprocess.run(
        [sys.executable, str(SCRIPT), str(accepted), str(candidate), *options],
        capture_output=True, text=True, check=False,
    )


@pytest.mark.parametrize("candidate_runs,code,verdict,gate", [
    ([True, True, True], 0, "ok", "GATE: PASS"),
    ([True, True, False], 0, "ok", "GATE: PASS"),
    ([True, False, False], 1, "REGRESSION", "GATE: FAIL (1 regressions)"),
])
def test_score_changes(tmp_path, candidate_runs, code, verdict, gate):
    accepted = result(tmp_path / "accepted.json", {"alpha": [True] * 3})
    candidate = result(tmp_path / "candidate.json", {"alpha": candidate_runs})
    run = invoke(accepted, candidate)
    assert run.returncode == code
    assert f"alpha\t3/3\t{sum(candidate_runs)}/3\t{verdict}" in run.stdout
    assert run.stdout.splitlines()[-1] == gate


def test_missing_case_fails(tmp_path):
    accepted = result(tmp_path / "accepted.json", {"alpha": [True]})
    candidate = result(tmp_path / "candidate.json", {"beta": [True]})
    run = invoke(accepted, candidate)
    assert run.returncode == 1
    assert "alpha\t1/1\t-\tmissing" in run.stdout
    assert run.stdout.splitlines()[-1] == "GATE: FAIL (1 regressions)"


def test_missing_case_only_common_passes(tmp_path):
    accepted = result(tmp_path / "accepted.json", {"alpha": [True]})
    candidate = result(tmp_path / "candidate.json", {})
    run = invoke(accepted, candidate, "--only-common")
    assert run.returncode == 0
    assert "alpha\t1/1\t-\tskipped" in run.stdout
    assert run.stdout.splitlines()[-1] == "GATE: PASS"


def test_new_case_passes(tmp_path):
    accepted = result(tmp_path / "accepted.json", {})
    candidate = result(tmp_path / "candidate.json", {"beta": [False]})
    run = invoke(accepted, candidate)
    assert run.returncode == 0
    assert "beta\t-\t0/1\tnew" in run.stdout


def test_partial_candidate_exits_two(tmp_path):
    accepted = result(tmp_path / "accepted.json", {})
    candidate = result(tmp_path / "candidate.json", {}, partial=True)
    run = invoke(accepted, candidate)
    assert run.returncode == 2
    assert "partial: true" in run.stderr


def test_unreadable_file_exits_two(tmp_path):
    accepted = result(tmp_path / "accepted.json", {})
    run = invoke(accepted, tmp_path / "missing.json")
    assert run.returncode == 2
    assert "Invalid or unreadable" in run.stderr
