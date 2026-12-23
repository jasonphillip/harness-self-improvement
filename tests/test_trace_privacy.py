"""Offline checks for private-project egress guards."""
import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

from lib.trace_analytics import corrected, digest, replay, report
from lib.trace_analytics.model import SessionRecord
from lib.trace_analytics.privacy import PrivateSessionError, is_private_session


PROJECTS = (
    ("/home/user/projects/private-project", "-home-user-projects-private-project"),
    ("/Users/user/projects/private-project", "-Users-user-projects-private-project"),
)


@pytest.mark.parametrize("project,slug", PROJECTS)
def test_predicate_candidate_and_corrected(tmp_path, project, slug):
    trace = tmp_path / slug / "session.jsonl"
    rec = SessionRecord("claude", "private-id", str(trace), project="")
    rec.flags = ["LOOP"]
    assert is_private_session(rec)
    assert is_private_session({"cwd": project})
    assert not corrected.eligible(rec)
    assert report.write_candidates(tmp_path / "candidates", [rec]) == []
    assert not list((tmp_path / "candidates").glob("*.md"))
    rec.path = str(tmp_path / "ordinary.jsonl")
    rec.project = project
    assert is_private_session(rec)
    assert report.write_candidates(tmp_path / "candidates", [rec]) == []
    assert not is_private_session(SessionRecord("claude", "safe", str(trace.parent.parent / "safe.jsonl"), project="skills"))


@pytest.mark.parametrize("project,slug", PROJECTS)
def test_claude_digest_refuses_path_and_cwd_without_output(tmp_path, project, slug):
    source = tmp_path / slug / "session.jsonl"
    source.parent.mkdir()
    source.write_text(json.dumps({"type": "user", "cwd": project, "message": {"content": "private"}}) + "\n")
    out = tmp_path / "digest.md"
    with pytest.raises(PrivateSessionError):
        digest.make_digest(source, out)
    assert not out.exists()
    source.rename(tmp_path / "renamed.jsonl")
    with pytest.raises(PrivateSessionError):
        digest.make_digest(tmp_path / "renamed.jsonl", out)
    assert not out.exists()


@pytest.mark.parametrize("project", [p for p, _ in PROJECTS])
def test_codex_digest_refuses_cwd_without_output(tmp_path, project):
    source = tmp_path / "rollout.jsonl"
    source.write_text(json.dumps({"type": "session_meta", "payload": {"cwd": project}}) + "\n")
    out = tmp_path / "digest.md"
    with pytest.raises(PrivateSessionError):
        digest.digest_codex(source, out)
    assert not out.exists()


@pytest.mark.parametrize("project", [p for p, _ in PROJECTS])
def test_judged_batch_never_calls_runner_or_guard(tmp_path, project):
    script = Path(__file__).resolve().parents[1] / "skills/trace-triage/scripts/rule_effect_cli.py"
    spec = importlib.util.spec_from_file_location("private_rule_effect_cli", script)
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)
    class Session:
        session_id = "private-id"
        path = str(tmp_path / "session.jsonl")
        calls = [object()]
        prompts = []
    Session.project = project
    class Guard:
        def check(self, cap):
            pytest.fail("private session reached spend guard")
    def runner(*args, **kwargs):
        pytest.fail("private session reached hosted runner")
    assert cli.judge_sessions([Session()], {"rule": "question"}, cap=1,
                             runner=runner, guard=Guard()) == {"rule": []}


def test_replay_judged_oracle_refuses_private_session(tmp_path):
    def runner(*args, **kwargs):
        pytest.fail("private session reached hosted runner")
    with pytest.raises(PrivateSessionError):
        replay.oracle_judged("private", session={"project": PROJECTS[1][0]}, runner=runner)
    scenario = {"id": "private", "project": PROJECTS[0][0]}
    with pytest.raises(PrivateSessionError):
        replay.run_one(scenario, "run", root=tmp_path, runner=runner)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("project", [p for p, _ in PROJECTS])
def test_shell_skips_private_candidate_before_digest(tmp_path, project):
    wiki = tmp_path / "wiki"
    candidates = wiki / "claude-auto/trace-analytics/candidates"
    candidates.mkdir(parents=True)
    source = tmp_path / "ordinary.jsonl"
    source.write_text("invalid trace\n")
    (candidates / "claude-private.md").write_text(
        f"---\nharness: claude\nproject: {project}\npath: {source}\n---\n")
    script = Path(__file__).resolve().parents[1] / "skills/trace-triage/scripts/trace_triage.sh"
    result = subprocess.run(["bash", str(script), "--engine", "none", "--no-archive"],
                            env={"TRACE_TRIAGE_WIKI": str(wiki), "PATH": "/usr/bin:/bin",
                                 "HOME": str(tmp_path)},
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert "private session" in result.stderr
    assert not list((wiki / "claude-auto/trace-triage/digests").glob("*.md"))
