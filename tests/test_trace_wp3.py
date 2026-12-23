"""WP3 coverage and sanitizer regression tests using synthetic traces only."""
import json

from lib.trace_analytics import core, corrected, digest, reader_claude, report, rule_effect
from lib.trace_analytics.model import SessionRecord


def _claude(path, sid, cwd):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"type": "user", "sessionId": sid, "cwd": cwd,
                                "message": {"content": "task"}}) + "\n")


def test_claude_roots_dedup_and_mac_project(tmp_path):
    local = tmp_path / "local"
    mac = tmp_path / "mac"
    _claude(local / "-home-user-projects-skills" / "a.jsonl", "same-id", "/home/user/projects/skills")
    _claude(mac / "-Users-user-projects-skills" / "a.jsonl", "same-id", "/Users/user/projects/skills")
    _claude(mac / "-Users-user-projects-other" / "b.jsonl", "mac-id", "/Users/user/projects/other")
    records = list(reader_claude.iter_roots([str(local), str(mac)], state={}))
    assert len(records) == 2
    assert records[0].path.startswith(str(local))
    assert {r.project for r in records} == {"skills", "other"}
    assert {r.extra["host"] for r in records} == {"host1", "laptop"}
    summary = core.summarize(records, harness="claude")
    assert summary["host_sessions"] == {"host1": 1, "laptop": 1}
    assert "host1 1, laptop 1, winhost 0" in report.render_markdown(summary, records)


def test_codex_digest_drops_nonerror_output_reasoning_and_token(tmp_path):
    token = "sk-proj-" + "A" * 36
    source = tmp_path / "rollout-test.jsonl"
    rows = [
        {"type": "session_meta", "payload": {"id": "codex-id", "cwd": "/tmp/skills"}},
        {"type": "response_item", "payload": {"type": "reasoning", "summary": "secret reasoning"}},
        {"type": "event_msg", "payload": {"type": "user_message", "message": "Please inspect"}},
        {"type": "response_item", "payload": {"type": "function_call", "name": "exec_command", "arguments": "{}", "call_id": "x"}},
        {"type": "response_item", "payload": {"type": "function_call_output", "call_id": "x", "output": "success private output"}},
        {"type": "response_item", "payload": {"type": "function_call", "name": "exec_command", "arguments": "{}", "call_id": "y"}},
        {"type": "response_item", "payload": {"type": "function_call_output", "call_id": "y", "output": "Error: " + token}},
    ]
    source.write_text("".join(json.dumps(r) + "\n" for r in rows))
    out = tmp_path / "digest.md"
    digest.digest_codex(source, out)
    body = out.read_text()
    assert "harness: codex" in body and "project: /tmp/skills" in body
    assert "secret reasoning" not in body and "success private output" not in body and token not in body
    assert "<REDACTED:openai_key>" in body


def test_no_hit_status_without_judge_call():
    rec = SessionRecord("claude", "id", "/tmp/id.jsonl", project="skills")
    rec.extra["corrected_prefilter"] = 0
    assert corrected.judge([rec]) == 0
    assert rec.extra["corrected_status"] == "no-hit"
    summary = core.summarize([rec], harness="claude")
    assert "judged 0, no-hit 1, excluded 0 (subagent/private-project), unjudged 0" in report.render_markdown(summary, [rec])


def test_effect_too_early_and_model_mix():
    assert rule_effect.verdict(10, 0, 100, 19, after_days=20) == "too early"
    assert rule_effect.verdict(10, 0, 100, 20, after_days=13) == "too early"
    assert rule_effect.verdict(10, 0, 100, 20, after_days=14) == "helping"
    assert rule_effect.format_model_mix({"a": 70, "b": 20, "c": 10, "d": 5, "<synthetic>": 100}) == "a 67%, b 19%, c 10%"
