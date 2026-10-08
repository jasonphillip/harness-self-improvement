import importlib.machinery
import importlib.util
import json
from datetime import date
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / "bin" / "skill-proposer"
loader = importlib.machinery.SourceFileLoader("skill_proposer", str(SCRIPT))
spec = importlib.util.spec_from_loader(loader.name, loader)
proposer = importlib.util.module_from_spec(spec)
loader.exec_module(proposer)


def row(rule, verdict="helping", title="Example", source="example.md"):
    return {"rule": rule, "title": title, "effect": {"verdict": verdict},
            "sources": [source], "state": "promoted"}


def test_only_measured_rows_and_top_three_targets(tmp_path):
    skills = tmp_path / "skills"
    for name, words in [("backup", "backup storage recovery"),
                        ("archive", "archive backup restore"),
                        ("copy", "copy backup recovery"),
                        ("unrelated", "calendar meeting schedule")]:
        path = skills / name / "SKILL.md"
        path.parent.mkdir(parents=True)
        path.write_text(f"---\nname: {name}\ndescription: {words}\n---\n# {words}\n")
    lesson = "Backup storage recovery must verify restore"
    ranked = proposer.rank_skills(lesson, skills)
    assert [name for name, _ in ranked] == ["backup", "archive", "copy"]
    assert not proposer.valid_target("unrelated", ranked)
    assert proposer.valid_target("none", ranked)
    assert [r["rule"] for r in proposer.eligible_rows({"a": row("yes"),
        "b": row("no", "not helping"), "c": row("wait", "too early"),
        "d": row("thin", "insufficient data")})] == ["yes", "no"]


def test_overlap_is_symmetric_and_rejected_item_dedupes(tmp_path):
    rule = "verify actual filesystem before backing up to network destination"
    longer = "verify actual filesystem before backing up to network destination and test recovery"
    assert proposer.jaccard(rule, longer) >= 0.6
    assert proposer.jaccard(rule, longer) == proposer.jaccard(longer, rule)
    existing = tmp_path / "universal.md"
    existing.write_text(f"- {longer}\n")
    assert proposer.overlap_reason(rule, [existing], []) == "already-implemented"
    existing.write_text(f"- {rule}\n")
    assert proposer.overlap_reason(longer, [existing], []) == "already-implemented"
    existing.write_text(f"- {rule} (opaque-id; seen 2; last 2026-10-03)\n")
    assert proposer.overlap_reason(rule, [existing], []) == "already-implemented"
    existing.write_text("- unrelated rule\n")
    assert proposer.overlap_reason(rule, [existing], [longer]) == "previously-rejected"
    impact = tmp_path / "SKILL-IMPACT.md"
    impact.write_text(f"| 2026-08-28 | backup | {longer} | example.md | rejected — duplicate | check |\n")
    assert proposer.overlap_reason(rule, [existing], proposer.rejected_items(impact)) == "previously-rejected"


def test_own_rule_exception_keeps_other_dedupe_sources(tmp_path):
    rule = "verify backup restore before use"
    universal = tmp_path / "universal.md"
    paths = tmp_path / "paths-backup.md"
    claude = tmp_path / "CLAUDE.md"
    universal.write_text(f"- {rule}\n")
    paths.write_text(f"- {rule} (example; seen 2)\n")
    claude.write_text("")
    files = [universal, paths, claude]
    assert proposer.overlap_reason(rule, files, [], candidate_slug="example") is None
    paths.write_text(f"- {rule} (other-lesson; seen 2)\n")
    assert proposer.overlap_reason(rule, files, [], candidate_slug="example") == "already-implemented"
    paths.write_text("")
    claude.write_text(f"- {rule}\n")
    assert proposer.overlap_reason(rule, files, [], candidate_slug="example") == "already-implemented"
    claude.write_text("")
    assert proposer.overlap_reason(rule, files, [rule], candidate_slug="example") == "previously-rejected"


def test_gate_date_and_verdict_count(tmp_path):
    ledger = tmp_path / "ledger.json"
    ledger.write_text(json.dumps({str(i): row(str(i)) for i in range(3)}))
    assert not proposer.gate(ledger, date(2026, 12, 1))[0]
    ledger.write_text(json.dumps({str(i): row(str(i), "too early" if i == 2 else "helping") for i in range(3)}))
    assert not proposer.gate(ledger, date(2026, 12, 2))[0]
    ledger.write_text(json.dumps({str(i): row(str(i), "not helping" if i == 2 else "helping") for i in range(3)}))
    assert proposer.gate(ledger, date(2026, 12, 2))[0]


def test_all_dropped_creates_log_but_no_proposal(tmp_path):
    skills = tmp_path / "skills"
    target = skills / "backup" / "SKILL.md"
    target.parent.mkdir(parents=True)
    target.write_text("---\nname: backup\ndescription: backup restore\n---\n# Backup\n")
    lessons = tmp_path / "lessons"
    lessons.mkdir()
    (lessons / "example.md").write_text("# Backup restore\n")
    universal = tmp_path / "universal.md"
    universal.write_text("- verify backup restore before use (another-lesson; seen 2)\n")
    impact = tmp_path / "SKILL-IMPACT.md"
    impact.write_text("| date | skill | proposal | source | outcome | evidence |\n")
    proposals = tmp_path / "proposals"
    logs = tmp_path / "logs"
    data = {"example": row("verify backup restore before use")}
    calls = []

    def fake_engine(prompt):
        calls.append(prompt)
        return json.dumps({"skill": "backup", "change": "change", "rationale": "reason"}), "fake"

    result = proposer.run(data, skills, lessons, [universal], impact, proposals, logs,
                          fake_engine, date(2026, 12, 2))
    assert result == 0
    assert not calls
    assert not list(proposals.glob("*"))
    assert "already-implemented" in next(logs.glob("*")).read_text()


def test_own_universal_rule_moves_unless_target_already_has_it(tmp_path):
    skills = tmp_path / "skills"
    target = skills / "backup" / "SKILL.md"
    target.parent.mkdir(parents=True)
    target.write_text("---\nname: backup\ndescription: backup restore\n---\n# Backup\n")
    lessons = tmp_path / "lessons"
    lessons.mkdir()
    (lessons / "example.md").write_text("# Backup restore\n")
    rule = "verify backup restore before use"
    universal = tmp_path / "universal.md"
    universal.write_text(f"- {rule} (example; seen 2; last 2026-10-03)\n")
    impact = tmp_path / "SKILL-IMPACT.md"
    impact.write_text("")
    proposals = tmp_path / "proposals"
    logs = tmp_path / "logs"
    calls = []

    def fake_engine(prompt):
        calls.append(prompt)
        return json.dumps({"skill": "backup", "change": "Move rule", "rationale": "Grounded"}), "fake"

    args = ({"example": row(rule)}, skills, lessons, [universal], impact, proposals, logs)
    assert proposer.run(*args, fake_engine, date(2026, 12, 2)) == 1
    assert len(calls) == 1
    assert "source lesson: example" in (proposals / "2026-12-02-proposals.md").read_text()

    target.write_text(target.read_text() + f"\n- {rule}\n")
    assert proposer.run(*args, fake_engine, date(2026, 12, 2)) == 0
    assert len(calls) == 2
    assert "already-implemented" in sorted(logs.glob("*"))[-1].read_text()


def test_engine_target_outside_top_three_is_logged(tmp_path):
    skills = tmp_path / "skills"
    for name, words in [("backup", "backup restore"), ("archive", "backup storage"),
                        ("copy", "backup copy"), ("wrong", "calendar meeting")]:
        path = skills / name / "SKILL.md"
        path.parent.mkdir(parents=True)
        path.write_text(f"---\nname: {name}\ndescription: {words}\n---\n# {words}\n")
    lessons = tmp_path / "lessons"
    lessons.mkdir()
    (lessons / "example.md").write_text("backup restore storage copy")
    impact = tmp_path / "SKILL-IMPACT.md"
    impact.write_text("")
    proposals = tmp_path / "proposals"
    logs = tmp_path / "logs"
    def fake_engine(prompt):
        assert "wrong" not in prompt
        return json.dumps({"skill": "wrong", "change": "change", "rationale": "reason"}), "fake"
    proposer.run({"example": row("backup restore storage copy")}, skills, lessons, [], impact,
                 proposals, logs, fake_engine, date(2026, 12, 2))
    assert not list(proposals.glob("*"))
    assert "no-target" in next(logs.glob("*")).read_text()
