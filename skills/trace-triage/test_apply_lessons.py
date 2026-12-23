"""Lesson pipeline: scratch wikis only, with stub engines for the shell integration."""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

from tests.test_trace_triage_archive import DATE, SCRIPT as TRIAGE_SCRIPT, World

SCRIPT = TRIAGE_SCRIPT.with_name("apply_lessons.py")
SPEC = importlib.util.spec_from_file_location("apply_lessons", SCRIPT)
apply = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(apply)


def item(slug="check-errors", confidence="high", scope="universal", paths="-", rule="Check errors before retrying."):
    return (f"### Check errors (slug: {slug})\n"
            f"meta: confidence={confidence}; sessions=3; scope={scope}; paths={paths}; rule={rule}\n"
            "Sessions: abcdef12, 1234abcd, deadbeef\n"
            "\nWhy: Blind retries fail again.\nHow to apply: Read the error first.\n")


def report(root, body, name="triage-2026-10-01.md", decisions=""):
    path = root / name
    path.write_text(f"# Trace triage\n\n## AUTO-APPLY-SAFE\n{body}\n## NEEDS-OWNER\n{decisions}\n## NOISE\n")
    return path


def run(wiki, path=None, *args):
    argv = [sys.executable, str(SCRIPT)]
    if path is not None:
        argv.append(str(path))
    result = subprocess.run([*argv, "--wiki", str(wiki), "--no-ab-gate", *map(str, args)], capture_output=True, text=True,
                            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
    assert result.returncode == 0, result.stderr
    return result


def ledger(wiki):
    return json.loads((wiki / "lessons/rules/ledger.json").read_text())


def snapshot(root):
    return {str(p.relative_to(root)): (p.read_bytes(), p.stat().st_mtime_ns)
            for p in root.rglob("*") if p.is_file()}


def test_meta_parsing(tmp_path):
    path = report(tmp_path, item(scope="paths", paths="src/**/*.py, tests/*.py", rule="Read errors; then retry."))
    items = apply.extract_auto_apply_items(path.read_text())
    assert len(items) == 1
    title, slug, body = items[0]
    assert (title, slug) == ("Check errors", "check-errors")
    assert apply.parse_meta(body) == {"confidence": "high", "sessions": 3, "scope": "paths",
                                     "paths": ["src/**/*.py", "tests/*.py"], "rule": "Read errors; then retry.",
                                     "present": True}


def test_turn_cases_deduplicate_and_keep_latest(tmp_path):
    wiki = tmp_path / "wiki"
    first = item() + "Evidence: session abcdef12 turn 2; session abcdef12 turn 2; session deadbeef turn 4\n"
    run(wiki, report(tmp_path, first))
    assert ledger(wiki)["check-errors"]["cases"] == [
        {"session": "abcdef12", "turn": 2}, {"session": "deadbeef", "turn": 4}]
    second = item() + "Evidence: " + "; ".join(f"session abcdef12 turn {n}" for n in range(3, 14))
    run(wiki, report(tmp_path, second, "triage-2026-10-02.md"))
    assert [c["turn"] for c in ledger(wiki)["check-errors"]["cases"]] == list(range(4, 14))


def test_low_skipped(tmp_path):
    wiki = tmp_path / "wiki"
    result = run(wiki, report(tmp_path, item(confidence="low")))
    assert not (wiki / "lessons/check-errors.md").exists()
    assert ledger(wiki) == {}
    assert "0 lessons written, 0 cited, 0 promoted, 0 pending, 0 evictable, " \
           "0 evicted, 0 downgraded-confidence, 1 skipped-low" in result.stdout


def test_codex_only_queues_repo_agents_decision(tmp_path):
    wiki = tmp_path / "wiki"
    body = item() + "harness: codex\nrepo: /home/user/projects/skills\n"
    run(wiki, report(tmp_path, body))
    row = ledger(wiki)["check-errors"]
    assert row["state"] == "reference"
    assert row["target"] == "/home/user/projects/skills/AGENTS.md"
    assert "Check errors before retrying." not in (wiki / "lessons/rules/universal.md").read_text()
    assert "add to /home/user/projects/skills/AGENTS.md: Check errors before retrying." in (wiki / "DECISIONS.md").read_text()


def test_mixed_sources_promote_claude_and_queue_codex(tmp_path):
    wiki = tmp_path / "wiki"
    body = item() + "harness: codex\nrepo: /home/user/projects/skills\nClaude sessions: abcdef12, 1234abcd, deadbeef\n"
    run(wiki, report(tmp_path, body))
    row = ledger(wiki)["check-errors"]
    assert row["state"] == "promoted"
    assert "Check errors before retrying." in (wiki / "lessons/rules/universal.md").read_text()
    assert "add to /home/user/projects/skills/AGENTS.md: Check errors before retrying." in (wiki / "DECISIONS.md").read_text()


def test_high_universal_promoted_on_first_sight(tmp_path):
    wiki = tmp_path / "wiki"
    result = run(wiki, report(tmp_path, item()))
    today = date.today().isoformat()
    assert ledger(wiki)["check-errors"] == {
        "title": "Check errors", "rule": "Check errors before retrying.", "scope": "universal", "paths": [],
        "confidence": "high", "seen": 1, "first_seen": today, "last_seen": today,
        "sources": ["triage-2026-10-01.md"], "promoted": True, "evicted": None,
        "cited": 1, "promoted_date": today, "state": "promoted", "detector": None,
        "precision": None, "effect": None,
    }
    lines = (wiki / "lessons/rules/universal.md").read_text().splitlines()
    assert lines[0].startswith("<!--") and lines[1].endswith("-->")
    assert lines[2:] == [f"- Check errors before retrying. (check-errors; seen 1; last {today})"]
    assert result.stdout.splitlines()[-1] == (
        "applied: 1 lessons written, 1 cited, 1 promoted, 0 pending, 0 evictable, "
        "0 evicted, 0 downgraded-confidence, 0 skipped-low, 0 decisions queued")
    assert not list((wiki / "lessons/rules").glob(".ledger-*"))


def test_medium_needs_second_report_and_existing_page_is_preserved(tmp_path):
    wiki = tmp_path / "wiki"
    first = report(tmp_path, item(confidence="medium"))
    run(wiki, first)
    assert ledger(wiki)["check-errors"]["state"] == "candidate"
    pending = (wiki / "lessons/rules/pending.md").read_text()
    assert "## Candidates" in pending and "check-errors" in pending
    page = wiki / "lessons/check-errors.md"
    original = (page.read_bytes(), page.stat().st_mtime_ns)
    assert not ledger(wiki)["check-errors"]["promoted"]
    run(wiki, first)
    assert ledger(wiki)["check-errors"]["seen"] == 1
    second = report(tmp_path, item(confidence="medium", rule="Read the error before retrying."), "triage-2026-10-08.md")
    run(wiki, second)
    row = ledger(wiki)["check-errors"]
    assert row["seen"] == 2 and row["promoted"]
    assert row["sources"] == [first.name, second.name]
    # same scope: the first wording stays in force (no weekly rewording of a loaded rule)
    assert row["rule"] == "Check errors before retrying."
    assert (page.read_bytes(), page.stat().st_mtime_ns) == original


def test_candidate_migration_is_idempotent():
    row = {"scope": "universal", "promoted": False, "evicted": None, "confidence": "medium",
           "cited": 1, "seen": 1, "sources": [], "first_seen": "2026-10-01"}
    apply.migrate_row(row)
    first = dict(row)
    apply.migrate_row(row)
    assert row == first and row["state"] == "candidate"


def test_same_report_twice_changes_no_content_or_mtime(tmp_path):
    wiki = tmp_path / "wiki"
    path = report(tmp_path, item() + item(slug="path-rule", scope="paths", paths="*.py"),
                  decisions="- Approve the hardware purchase.")
    run(wiki, path)
    before = snapshot(wiki)
    result = run(wiki, path)
    assert snapshot(wiki) == before
    assert result.stdout.strip() == (
        "applied: 0 lessons written, 0 cited, 2 promoted, 0 pending, 0 evictable, "
        "0 evicted, 0 downgraded-confidence, 0 skipped-low, 0 decisions queued")


def test_highest_confidence_and_one_source_per_slug(tmp_path):
    wiki = tmp_path / "wiki"
    path = report(tmp_path, item(confidence="medium") + item())
    preview = run(wiki, path, "--dry-run")
    result = run(wiki, path)
    assert preview.stdout.splitlines()[-1] == result.stdout.splitlines()[-1]
    assert ledger(wiki)["check-errors"]["seen"] == 1
    assert ledger(wiki)["check-errors"]["confidence"] == "high"
    run(wiki, report(tmp_path, item(confidence="medium"), "triage-2026-10-08.md"))
    assert ledger(wiki)["check-errors"]["confidence"] == "high"
    assert ledger(wiki)["check-errors"]["seen"] == 2


def test_cap_keeps_existing_rules_and_queues_new_rule(tmp_path):
    wiki = tmp_path / "wiki"
    initial = report(tmp_path, "".join(item(slug=slug) for slug in ("frequent", "recent", "a-old")))
    run(wiki, initial)
    result = run(wiki, report(tmp_path, item(slug="new-rule"), "triage-2026-10-08.md"),
                 "--max-universal", "3")
    assert "0 evicted" in result.stdout and "1 pending" in result.stdout
    assert ledger(wiki)["new-rule"]["state"] == "pending"
    assert {slug for slug, row in ledger(wiki).items() if row["promoted"]} == {"frequent", "recent", "a-old"}


def test_paths_frontmatter_and_rebuild_removes_stale_rule(tmp_path):
    wiki = tmp_path / "wiki"
    run(wiki, report(tmp_path, item(scope="paths", paths='src/**/*.py, **/a:b[0].py')))
    path = wiki / "lessons/rules/paths-check-errors.md"
    assert path.read_text() == (
        '---\npaths:\n  - "src/**/*.py"\n  - "**/a:b[0].py"\n---\n\n'
        f"- Check errors before retrying. (check-errors; seen 1; last {date.today().isoformat()})\n")
    run(wiki, report(tmp_path, item(scope="reference"), "triage-2026-10-08.md"))
    assert not path.exists()
    assert not ledger(wiki)["check-errors"]["promoted"]


def test_old_format_writes_reference_only(tmp_path):
    wiki = tmp_path / "wiki"
    path = report(tmp_path, "### Old lesson (slug: old-lesson)\nWhy: A useful habit.\n")
    run(wiki, path)
    assert (wiki / "lessons/old-lesson.md").exists()
    row = ledger(wiki)["old-lesson"]
    assert row["confidence"] == "medium" and row["scope"] == "reference" and not row["promoted"]


def test_dry_run_creates_nothing_and_preserves_existing_files(tmp_path):
    wiki = tmp_path / "wiki"
    path = report(tmp_path, item(), decisions="- Approve spending.")
    before = snapshot(tmp_path)
    run(wiki, path, "--dry-run")
    assert snapshot(tmp_path) == before and not wiki.exists()
    run(wiki, path)
    second = report(tmp_path, item(slug="new-rule"), "triage-2026-10-08.md", "- Publish the report.")
    before = snapshot(wiki)
    run(wiki, second, "--dry-run", "--max-universal", "0")
    assert snapshot(wiki) == before


def test_decisions_append_idempotently_and_continue_daily_numbers(tmp_path):
    wiki = tmp_path / "wiki"
    wiki.mkdir()
    today = date.today().isoformat()
    decisions = wiki / "DECISIONS.md"
    decisions.write_text(f"# Decisions\n\n## Pending\n- [ ] {today}-2: Existing decision.\n\n"
                         f"## Done\n- [x] {today}-7: Approve spending.\n")
    path = report(tmp_path, "", decisions="- Approve spending.\n- Publish the report.\n* Change permissions.\n")
    result = run(wiki, path)
    text = decisions.read_text()
    pending, done = text.split("## Done")
    assert f"- [ ] {today}-8: Publish the report. ({path.stem})" in pending
    assert f"- [ ] {today}-9: Change permissions. ({path.stem})" in pending
    assert done == f"\n- [x] {today}-7: Approve spending.\n"
    assert "2 decisions queued" in result.stdout
    before = snapshot(wiki)
    run(wiki, path)
    assert snapshot(wiki) == before


def test_missing_pending_heading_and_wrapped_decision(tmp_path):
    wiki = tmp_path / "wiki"
    wiki.mkdir()
    (wiki / "DECISIONS.md").write_text("# Decisions\n\n## Done\nKeep this text.\n")
    path = report(tmp_path, "", decisions="- Publish the report\n  after approval.\n- Publish the report after approval.")
    result = run(wiki, path)
    text = (wiki / "DECISIONS.md").read_text()
    assert "## Done\nKeep this text." in text
    assert "## Pending\n" in text and text.count("Publish the report after approval.") == 1
    assert "1 decisions queued" in result.stdout


@pytest.mark.parametrize(("raw", "expected"), [
    ("  ### -* `Read`\n\t the   error.  ", "Read the error."),
    ("x" * 300, "x" * 240), ("# -*- ```", ""),
])
def test_sanitizer(raw, expected):
    assert apply.sanitize_rule(raw) == expected


def test_empty_sanitized_rule_never_promotes(tmp_path):
    wiki = tmp_path / "wiki"
    run(wiki, report(tmp_path, item(rule="# -* ```")))
    assert not ledger(wiki)["check-errors"]["promoted"]


def test_output_overrides_and_latest_report(tmp_path):
    wiki = tmp_path / "wiki"
    reports = wiki / "claude-auto/trace-triage"
    reports.mkdir(parents=True)
    old = report(reports, item(slug="old"), "triage-2026-10-08.md")
    newest = report(reports, item(), decisions="- Approve spending.")
    os.utime(old, (1, 1))
    os.utime(newest, (2, 2))
    rules = tmp_path / "custom-rules"
    decisions = tmp_path / "custom-decisions.md"
    run(wiki, None, "--rules-dir", rules, "--decisions", decisions)
    assert (rules / "ledger.json").exists() and decisions.exists()
    assert (wiki / "lessons/check-errors.md").exists() and not (wiki / "lessons/old.md").exists()
    assert not (wiki / "lessons/rules").exists() and not (wiki / "DECISIONS.md").exists()


def shell_world(tmp_path):
    world = World(str(tmp_path))
    world.candidate("abcdef12")
    path = report(tmp_path, item(), decisions="- Approve spending.")
    (tmp_path / "bin/codex").write_text('''#!/usr/bin/env bash
out=""
while [[ $# -gt 0 ]]; do case "$1" in -o) out="$2"; shift 2 ;; *) shift ;; esac; done
cat > /dev/null
cat "$STUB_REPORT" > "$out"
''')
    world.env["STUB_REPORT"] = str(path)
    (world.wiki / "CHANGELOG.md").write_text(f"# Changelog\n\n## {DATE}\n- Existing entry.\n")
    return world


def test_shell_auto_applies_and_logs_summary(tmp_path):
    world = shell_world(tmp_path)
    result = subprocess.run([str(TRIAGE_SCRIPT)], env=world.env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert ledger(world.wiki)["check-errors"]["state"] == "pending"
    assert ledger(world.wiki)["check-errors"]["pending_reason"] == "needs scenario"
    summary = next(line for line in result.stdout.splitlines() if line.startswith("applied:"))
    log = (world.wiki / "CHANGELOG.md").read_text()
    assert summary in log.split(f"## {DATE}\n")[1].splitlines()[0]
    assert "trace-triage weekly automated run" in log and "- Existing entry." in log
    assert (world.wiki / "DECISIONS.md").exists()


def test_shell_no_apply_and_help(tmp_path):
    world = shell_world(tmp_path)
    result = world.run("--no-apply")
    assert result.returncode == 0, result.stderr
    assert not (world.wiki / "lessons").exists() and not (world.wiki / "DECISIONS.md").exists()
    assert "applied:" not in result.stdout
    assert (world.out / f"triage-{DATE}.md").exists()
    help_result = world.run("--help")
    assert help_result.returncode == 0 and "--no-apply" in help_result.stdout


def test_shell_apply_failure_is_nonfatal(tmp_path):
    world = shell_world(tmp_path)
    rules = world.wiki / "lessons/rules"
    rules.mkdir(parents=True)
    (rules / "ledger.json").write_text("broken JSON")
    result = world.run()
    assert result.returncode == 0, result.stderr
    assert "apply_lessons.py failed" in result.stderr
    assert (world.out / f"triage-{DATE}.md").exists()
    assert (world.archive / "claude-abcdef12.md").exists()
    assert (rules / "ledger.json").read_text() == "broken JSON"


def test_shell_prompt_includes_bounded_slug_catalog(tmp_path):
    world = World(str(tmp_path))
    world.candidate("abcdef12")
    lessons = world.wiki / "lessons"
    lessons.mkdir()
    for i in range(100):
        path = lessons / f"lesson-{i:03d}.md"
        path.write_text(f"# Existing lesson {i}: {'title ' * 10}\n")
        os.utime(path, (1_700_000_000 + i, 1_700_000_000 + i))  # higher number = newer
    result = world.run("--engine", "none")
    assert result.returncode == 0, result.stderr
    catalog = result.stdout.split("at most 8,000 characters), then the decision list:\n")[1].split(
        "\nDecision list")[0]
    # newest first; when the cap binds the oldest lessons drop out
    assert 0 < len(catalog) <= 8000 and "lesson-099: Existing lesson 99" in catalog
    assert "lesson-000" not in catalog
    assert "Decision list (already asked; do not repeat):" in result.stdout
    assert "Cite an existing slug only" in result.stdout and "meta: confidence=" in result.stdout
    assert not (lessons / "rules").exists()


def test_metaless_repeat_keeps_rule_in_force(tmp_path):
    """A later report that repeats a slug without a meta line must not blank the promoted rule."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("apply_lessons", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    wiki = tmp_path / "wiki"
    tdir = wiki / "claude-auto" / "trace-triage"
    tdir.mkdir(parents=True)
    first = tdir / "triage-2026-01-01.md"
    first.write_text("## AUTO-APPLY-SAFE\n\n### Keep It (slug: keep-it)\n"
                     "meta: confidence=high; sessions=4; scope=universal; paths=-; rule=Keep the rule.\n"
                     "Sessions: abcdef12, 1234abcd, deadbeef\n\nWhy: x\n",
                     encoding="utf-8")
    second = tdir / "triage-2026-01-08.md"
    second.write_text("## AUTO-APPLY-SAFE\n\n### Keep It (slug: keep-it)\n\nWhy: seen again\n", encoding="utf-8")
    assert mod.main([str(first), "--wiki", str(wiki), "--no-ab-gate"]) == 0
    assert mod.main([str(second), "--wiki", str(wiki), "--no-ab-gate"]) == 0
    import json
    row = json.loads((wiki / "lessons/rules/ledger.json").read_text(encoding="utf-8"))["keep-it"]
    assert row["rule"] == "Keep the rule." and row["scope"] == "universal"
    assert row["seen"] == 2 and row["promoted"] is True
    assert "Keep the rule." in (wiki / "lessons/rules/universal.md").read_text(encoding="utf-8")


def test_none_bullet_is_not_a_decision_and_rule_wording_is_stable(tmp_path):
    wiki = tmp_path / "wiki"
    tdir = wiki / "claude-auto" / "trace-triage"
    tdir.mkdir(parents=True)
    block = ("## AUTO-APPLY-SAFE\n\n### Keep It (slug: keep-it)\n"
             "meta: confidence=high; sessions=4; scope=universal; paths=-; rule={rule}\n"
             "Sessions: abcdef12, 1234abcd, deadbeef\n\nWhy: x\n\n"
             "## NEEDS-OWNER\n\n- none\n")
    first = tdir / "triage-2026-01-01.md"
    first.write_text(block.format(rule="First wording."), encoding="utf-8")
    second = tdir / "triage-2026-01-08.md"
    second.write_text(block.format(rule="Second wording."), encoding="utf-8")
    assert apply.main([str(first), "--wiki", str(wiki), "--no-ab-gate"]) == 0
    assert apply.main([str(second), "--wiki", str(wiki), "--no-ab-gate"]) == 0
    row = json.loads((wiki / "lessons/rules/ledger.json").read_text(encoding="utf-8"))["keep-it"]
    assert row["rule"] == "First wording." and row["seen"] == 2
    assert not (wiki / "DECISIONS.md").exists() or "none" not in (wiki / "DECISIONS.md").read_text(encoding="utf-8").lower().split("## pending")[-1]


REAL_LEDGER = Path(os.environ.get("TRACE_REAL_LEDGER", "/nonexistent/ledger.json"))


@pytest.mark.skipif(not REAL_LEDGER.exists(), reason="set TRACE_REAL_LEDGER to check a live ledger")
def test_migrate_real_ledger_copy_idempotently(tmp_path):
    wiki = tmp_path / "wiki"
    rules = wiki / "lessons/rules"
    rules.mkdir(parents=True)
    shutil.copyfile(REAL_LEDGER, rules / "ledger.json")
    before = ledger(wiki)
    promoted_before = {s for s, row in before.items() if row["promoted"]}
    path = report(tmp_path, "", "triage-2026-10-07.md")
    run(wiki, path)
    rows = ledger(wiki)
    assert {s for s, row in rows.items() if row["promoted"]} == promoted_before
    for slug, old in before.items():
        row = rows[slug]
        assert row["seen"] == row["cited"] == old["seen"]
        assert row["promoted_date"] == (min(source.removeprefix("triage-").removeprefix("backfill-")[:10]
                                             for source in old["sources"]) if old["promoted"] else None)
        assert row["state"] == ("promoted" if old["promoted"] else "reference" if old["scope"] == "reference"
                                else "pending" if old["confidence"] == "high" or old["cited"] >= 2
                                else "candidate")
        assert (row["detector"], row["precision"], row["effect"]) == (
            old.get("detector"), old.get("precision"), old.get("effect"))
    first = (rules / "ledger.json").read_bytes()
    run(wiki, path)
    assert (rules / "ledger.json").read_bytes() == first


def test_archive_only_universal_needs_ab_even_without_gate(tmp_path):
    wiki = tmp_path / "wiki"
    path = report(tmp_path, item(slug="archive-rule"))
    run(wiki, path)
    rows = ledger(wiki)
    row = rows["archive-rule"]
    row.update(sources=["archive-2026-09", "archive-2026-10"], promoted=False,
               promoted_date=None, state="pending")
    ledger_file = wiki / "lessons/rules/ledger.json"
    ledger_file.write_text(json.dumps(rows))
    empty = report(tmp_path, "", "triage-2026-10-08.md")

    run(wiki, empty)
    pending = ledger(wiki)["archive-rule"]
    assert pending["state"] == "pending" and not pending["promoted"]
    assert "archive-rule" not in (wiki / "lessons/rules/universal.md").read_text()

    pending["prefix_ab"] = {"verdict": "helps", "ts": f"{date.today().isoformat()}T12:00:00+00:00"}
    ledger_file.write_text(json.dumps({"archive-rule": pending}))
    run(wiki, empty)
    promoted = ledger(wiki)["archive-rule"]
    assert promoted["state"] == "promoted" and promoted["promoted"]
    assert "archive-rule" in (wiki / "lessons/rules/universal.md").read_text()


def test_young_rule_never_evicted_even_with_bad_effect(tmp_path):
    wiki = tmp_path / "wiki"
    first = report(tmp_path, item(slug="young"))
    run(wiki, first)
    rows = ledger(wiki)
    rows["young"]["effect"] = {"before_hits": 8, "before_sessions": 20,
                               "after_hits": 10, "after_sessions": 20,
                               "verdict": "not helping", "computed": date.today().isoformat()}
    rows["young"]["precision"] = 0.9
    (wiki / "lessons/rules/ledger.json").write_text(json.dumps(rows))
    run(wiki, report(tmp_path, item(slug="incoming"), "triage-2026-10-08.md"), "--max-universal", "1")
    assert ledger(wiki)["young"]["state"] == "promoted"
    assert ledger(wiki)["incoming"]["state"] == "pending"


def test_evictable_requires_all_d2_conditions(tmp_path):
    wiki = tmp_path / "wiki"
    run(wiki, report(tmp_path, item(slug="old")))
    rows = ledger(wiki)
    old = rows["old"]
    old["promoted_date"] = (date.today() - timedelta(days=29)).isoformat()
    old["effect"] = {"before_hits": 5, "before_sessions": 20, "after_hits": 6,
                     "after_sessions": 20, "verdict": "not helping", "computed": date.today().isoformat()}
    old["precision"] = 0.7
    ledger_file = wiki / "lessons/rules/ledger.json"
    incoming = report(tmp_path, item(slug="new"), "triage-2026-10-08.md")
    for field, value in (("precision", 0.69), ("effect.before_hits", 4), ("effect.verdict", "helping")):
        changed = json.loads(json.dumps(rows))
        if field.startswith("effect."):
            changed["old"]["effect"][field.split(".")[1]] = value
        else:
            changed["old"][field] = value
        ledger_file.write_text(json.dumps(changed))
        run(wiki, incoming, "--max-universal", "1")
        assert ledger(wiki)["old"]["state"] == "promoted"
        assert ledger(wiki)["new"]["state"] == "pending"
    ledger_file.write_text(json.dumps(rows))
    result = run(wiki, incoming, "--max-universal", "1")
    assert "1 evicted" in result.stdout
    assert ledger(wiki)["old"]["state"] == "evicted"
    assert ledger(wiki)["new"]["state"] == "promoted"


def test_high_requires_three_distinct_ids_and_pending_file(tmp_path):
    wiki = tmp_path / "wiki"
    body = item(slug="short").replace("abcdef12, 1234abcd, deadbeef", "abcdef12, abcdef12, deadbeef")
    result = run(wiki, report(tmp_path, body))
    assert ledger(wiki)["short"]["confidence"] == "medium"
    assert ledger(wiki)["short"]["state"] == "candidate"
    assert "1 downgraded-confidence" in result.stdout
    pending = (wiki / "lessons/rules/pending.md").read_text()
    assert "short" in pending and "Check errors before retrying." in pending
    assert "cited 1" in pending and "first_seen" in pending


def test_migration_preserves_effect_fields(tmp_path):
    wiki = tmp_path / "wiki"
    run(wiki, report(tmp_path, item()))
    rows = ledger(wiki)
    effect = {"before_hits": 5, "before_sessions": 12, "after_hits": 3,
              "after_sessions": 12, "verdict": "helping", "computed": date.today().isoformat()}
    rows["check-errors"].update(detector="retry-shape", precision=0.85, effect=effect)
    (wiki / "lessons/rules/ledger.json").write_text(json.dumps(rows))
    run(wiki, report(tmp_path, "", "triage-2026-10-08.md"))
    row = ledger(wiki)["check-errors"]
    assert (row["detector"], row["precision"], row["effect"]) == ("retry-shape", 0.85, effect)
