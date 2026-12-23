#!/usr/bin/env python3
"""apply_lessons.py — apply trace-triage lessons, rebuild rules, and queue human decisions.

Invoked automatically by trace_triage.sh unless --no-apply is given. Existing lesson pages are
never overwritten; the ledger counts each report name once per slug. Generated rules reflect
confidence, recurrence and the universal cap. This script never touches ~/.claude.

CLI:  python3 apply_lessons.py [TRIAGE_FILE] [--wiki DIR] [--rules-dir DIR]
                              [--decisions FILE] [--max-universal N] [--dry-run]
      TRIAGE_FILE defaults to the most recently modified claude-auto/trace-triage/triage-*.md.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from lib.trace_analytics.privacy import is_private_session  # noqa: E402

_SECTION_RX = re.compile(r"^##\s+AUTO-APPLY-SAFE\s*$", re.M | re.I)
_NEXT_H2_RX = re.compile(r"^##\s+\S", re.M)
_ITEM_RX = re.compile(r"^###\s+(.+?)\s*$", re.M)
_SLUG_IN_TITLE_RX = re.compile(r"\(\s*slug:\s*([a-z0-9][a-z0-9-]*)\s*\)", re.I)
_SLUGIFY_RX = re.compile(r"[^a-z0-9]+")
_CONFIDENCE = {"low": 0, "medium": 1, "high": 2}
_SESSION_ID_RX = re.compile(r"(?<![0-9a-f])(?:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|[0-9a-f]{8})(?![0-9a-f])", re.I)
_CASE_RX = re.compile(r"\bsession\s+((?:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|[0-9a-f]{8}))\s+turn\s+([1-9][0-9]*)\b", re.I)
_SOURCE_DATE_RX = re.compile(r"(?:triage|backfill)-(\d{4}-\d{2}-\d{2})")
SCENARIOS = Path(__file__).resolve().parents[1] / "replay/scenarios"


def slugify(title: str) -> str:
    s = _SLUGIFY_RX.sub("-", title.lower()).strip("-")
    return s or "untitled"


def find_latest_triage(wiki: Path) -> Path | None:
    d = wiki / "claude-auto" / "trace-triage"
    cands = sorted(d.glob("triage-*.md"), key=lambda p: p.stat().st_mtime, reverse=True)
    return cands[0] if cands else None


def extract_auto_apply_items(text: str) -> list[tuple[str, str, str]]:
    """Return [(title, slug, body)] for each ### item under the ## AUTO-APPLY-SAFE section."""
    m = _SECTION_RX.search(text)
    if not m:
        return []
    start = m.end()
    nxt = _NEXT_H2_RX.search(text, start)
    section = text[start: nxt.start() if nxt else len(text)]

    items: list[tuple[str, str, str]] = []
    heads = list(_ITEM_RX.finditer(section))
    for i, hm in enumerate(heads):
        title_raw = hm.group(1).strip()
        body_start = hm.end()
        body_end = heads[i + 1].start() if i + 1 < len(heads) else len(section)
        body = section[body_start:body_end].strip("\n")
        sm = _SLUG_IN_TITLE_RX.search(title_raw)
        if sm:
            slug = sm.group(1).lower()
            title = _SLUG_IN_TITLE_RX.sub("", title_raw).strip(" -:")
        else:
            slug = slugify(title_raw)
            title = title_raw
        if body:
            items.append((title, slug, body))
    return items


def sanitize_rule(rule: str) -> str:
    rule = " ".join(rule.replace("`", "").split()).lstrip("#-* ")
    return rule[:240].rstrip()


def parse_cases(body: str) -> list[dict]:
    cases = []
    for session, turn in _CASE_RX.findall(body):
        case = {"session": session.lower(), "turn": int(turn)}
        if case not in cases:
            cases.append(case)
    return cases


def merge_cases(old: list, new: list) -> list[dict]:
    """Retain the latest ten distinct moments, preserving extra location fields."""
    result = []
    for case in [*old, *new]:
        if not isinstance(case, dict) or not isinstance(case.get("session"), str) or type(case.get("turn")) is not int:
            continue
        result = [item for item in result if (item["session"], item["turn"]) != (case["session"], case["turn"])]
        result.append(case)
    return result[-10:]


def parse_meta(body: str) -> dict:
    """Parse the contract line; old reports stay reference-only."""
    meta = {"confidence": "medium", "sessions": 0, "scope": "reference", "paths": [], "rule": "",
            "present": False}
    match = re.search(r"^meta:\s*([^\n]*)", body, re.M)
    if not match:
        return meta
    meta["present"] = True
    fields = dict(part.strip().split("=", 1) for part in match.group(1).split(";", 4) if "=" in part)
    confidence = fields.get("confidence", "").strip()
    scope = fields.get("scope", "").strip()
    meta["confidence"] = confidence if confidence in _CONFIDENCE else "low"
    meta["scope"] = scope if scope in {"universal", "paths", "reference"} else "reference"
    try:
        meta["sessions"] = max(0, int(fields.get("sessions", "0")))
    except ValueError:
        pass
    meta["paths"] = [p.strip() for p in fields.get("paths", "").split(",") if p.strip() not in {"", "-"}]
    meta["rule"] = sanitize_rule(fields.get("rule", ""))
    if meta["scope"] == "paths" and not meta["paths"]:
        meta["scope"] = "reference"
    return meta


def migrate_row(row: dict) -> None:
    """Add WP1a fields without changing a preexisting row's promotion decision."""
    row["cited"] = row.get("cited", row.get("seen", 0))
    row["seen"] = row["cited"]  # compatibility alias; both count distinct report citations
    row.setdefault("detector", None)
    row.setdefault("precision", None)
    row.setdefault("effect", None)
    row.setdefault("evicted", None)
    row.setdefault("promoted", False)
    row.setdefault("promoted_date", None)
    if row["promoted"] and not row["promoted_date"]:
        dates = [m.group(1) for source in row.get("sources", [])
                 if (m := _SOURCE_DATE_RX.search(source))]
        row["promoted_date"] = min(dates) if dates else row.get("first_seen")
    sync_state(row)


def sync_state(row: dict) -> None:
    if row["promoted"]:
        row["evicted"] = None
        row["state"] = "promoted"
    elif row["evicted"]:
        row["state"] = "evicted"
    elif row["scope"] == "reference":
        row["state"] = "reference"
    else:
        eligible = (bool(row.get("rule")) and
                    (row.get("confidence") == "high" or
                     (row.get("cited", 0) >= 2 and row.get("confidence") == "medium")))
        row["state"] = "pending" if eligible else "candidate"


def scenario_slugs(directory: Path) -> set[str]:
    slugs = set()
    for path in directory.glob("*.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data.get("slug"), str):
                slugs.add(data["slug"])
        except (ValueError, OSError, AttributeError):
            continue
    return slugs


def archive_only(row: dict) -> bool:
    sources = row.get("sources", [])
    return bool(sources) and all(source.startswith("archive-") for source in sources)


def ab_reason(row: dict, slug: str, scenarios: set[str]) -> str | None:
    if slug not in scenarios and not isinstance(row.get("prefix_ab"), dict):
        return "needs scenario"
    try:
        changed = datetime.fromisoformat(row.get("rule_changed_at") or row["first_seen"])
        changed = changed.replace(tzinfo=changed.tzinfo or timezone.utc)
    except (ValueError, TypeError, KeyError):
        return "awaiting A/B"
    valid = []
    for key in ("ab", "prefix_ab"):
        result = row.get(key)
        if not isinstance(result, dict):
            continue
        try:
            tested = datetime.fromisoformat(result["ts"])
            tested = tested.replace(tzinfo=tested.tzinfo or timezone.utc)
        except (ValueError, TypeError, KeyError):
            continue
        if tested >= changed:
            valid.append(result)
    if any(result.get("verdict") == "helps" for result in valid):
        return None
    if not valid:
        return "awaiting A/B"
    return f"A/B: {valid[-1].get('verdict', 'unclear')}"


def is_evictable(row: dict, today: str) -> bool:
    effect = row.get("effect")
    promoted_date = row.get("promoted_date")
    if not (row["promoted"] and row["scope"] == "universal" and isinstance(effect, dict)
            and promoted_date and effect.get("verdict") == "not helping"):
        return False
    try:
        return (date.fromisoformat(today) - date.fromisoformat(promoted_date) >= timedelta(days=28)
                and float(effect.get("before_hits", 0)) >= 5
                and row.get("precision") is not None and float(row["precision"]) >= 0.7)
    except (TypeError, ValueError):
        return False


def extract_decisions(text: str) -> list[str]:
    match = re.search(r"^##\s+NEEDS-OWNER\s*$", text, re.M | re.I)
    if not match:
        return []
    end = _NEXT_H2_RX.search(text, match.end())
    section = text[match.end():end.start() if end else len(text)]
    bullets = [" ".join(m.group(1).split()) for m in re.finditer(
        r"^[-*]\s+(\S[^\n]*(?:\n[ \t]+\S[^\n]*)*)", section, re.M)]
    # the prompt asks for a literal "- none" when nothing qualifies; that is not a decision
    return [b for b in bullets if b.strip("`().* ").lower() not in {"none", "n/a", "nothing"}]


def queue_decisions(text: str, bullets: list[str], today: str, source: str) -> tuple[str, int]:
    n = max((int(m) for m in re.findall(rf"\b{re.escape(today)}-(\d+):", text)), default=0)
    queued = 0
    for bullet in bullets:
        if bullet in text:
            continue
        n += 1
        line = f"- [ ] {today}-{n}: {bullet} ({source})\n"
        pending = re.search(r"^## Pending[ \t]*$", text, re.M)
        if pending:
            end = _NEXT_H2_RX.search(text, pending.end())
            idx = end.start() if end else len(text)
            text = text[:idx].rstrip("\n") + "\n" + line + "\n" + text[idx:]
        else:
            text = text.rstrip("\n") + "\n\n## Pending\n" + line
        queued += 1
    return text, queued


def queue_sweep(bullets: list[str], source: str, dry_run: bool, store=None) -> int:
    """Put the decisions in the weekly sweep's store, the one queue the owner answers (2026-11-30).

    An item that is still open there is not asked again; the store matches by id.
    """
    if store is None:
        try:
            from lib.weekly_sweep.decisions import Store  # optional module; a file queue needs none
        except ImportError as exc:
            raise SystemExit("--decisions sweep needs a decision-store module; pass a file path instead") from exc
        store = Store()
    rows = []
    for bullet in bullets:
        text = bullet.strip()
        question = text if text.endswith("?") else f"Make this change from the weekly lesson review: {text.rstrip('.')}?"
        rows.append({"id": ("lesson-" + slugify(text))[:100].rstrip("-"), "question": question,
                     "context": f"Proposed by the weekly lesson review ({source}). Yes makes the change in the next sweep run.",
                     "options": ["yes", "no"]})
    if dry_run:
        known = store.fold(expire=False)
        return sum(row["id"] not in known for row in rows)
    return store.ask(rows, source)


def write_changed(path: Path, content: str, dry_run: bool, atomic: bool = False) -> None:
    if path.exists() and path.read_text(encoding="utf-8") == content:
        return
    if dry_run:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    if not atomic:
        path.write_text(content, encoding="utf-8")
        return
    temp = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         prefix=".ledger-", delete=False) as f:
            temp = Path(f.name)
            f.write(content)
        temp.replace(path)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


def rebuild_rules(ledger: dict, rules_dir: Path, dry_run: bool) -> None:
    universal = "<!-- Generated by apply_lessons.py; do not edit.\nRebuilt from ledger.json. -->\n"
    generated = {}
    pending = "<!-- Generated by apply_lessons.py; do not edit. -->\n# Pending lessons\n\n"
    candidates = ""
    for slug, row in sorted(ledger.items()):
        if row["state"] == "pending" and row["rule"]:
            pending += (f"- {slug} | {row['title']} | {sanitize_rule(row['rule'])} | "
                        f"cited {row['cited']} | first_seen {row['first_seen']} | "
                        f"{row.get('pending_reason', 'cap full')}\n")
        if row["state"] == "candidate" and row["rule"]:
            candidates += (f"- {slug} | {row['title']} | {sanitize_rule(row['rule'])} | "
                           f"cited {row['cited']} | first_seen {row['first_seen']}\n")
        if not row["promoted"]:
            continue
        bullet = f"- {sanitize_rule(row['rule'])} ({slug}; seen {row['seen']}; last {row['last_seen']})\n"
        if row["scope"] == "universal":
            universal += bullet
        elif row["scope"] == "paths":
            paths = "".join(f"  - {json.dumps(p, ensure_ascii=False)}\n" for p in row["paths"])
            generated[f"paths-{slug}.md"] = f"---\npaths:\n{paths}---\n\n{bullet}"
    generated["universal.md"] = universal
    generated["pending.md"] = pending + "\n## Candidates\n" + candidates
    for name, content in generated.items():
        write_changed(rules_dir / name, content, dry_run)
    for path in rules_dir.glob("paths-*.md"):
        if path.name not in generated and not dry_run:
            path.unlink()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("triage_file", nargs="?", help="triage-<date>.md; default: most recent")
    ap.add_argument("--wiki", default=os.environ.get("TRACE_WIKI", str(Path.home() / "trace-wiki")))
    ap.add_argument("--rules-dir", help="default: <wiki>/lessons/rules")
    ap.add_argument("--decisions", help="a file path, or the word 'sweep' for the weekly sweep's decision store; "
                                        "default: <wiki>/DECISIONS.md")
    ap.add_argument("--max-universal", type=int, default=12)
    ap.add_argument("--dry-run", action="store_true", help="report what would be written, write nothing")
    ap.add_argument("--no-ab-gate", action="store_true", help="restore eligibility-only promotion")
    ap.add_argument("--scenarios-dir", type=Path, default=SCENARIOS)
    a = ap.parse_args(argv)
    if a.max_universal < 0:
        ap.error("--max-universal must be nonnegative")

    wiki = Path(a.wiki).expanduser()
    rules_dir = Path(a.rules_dir).expanduser() if a.rules_dir else wiki / "lessons/rules"
    to_sweep = a.decisions == "sweep"
    decisions_path = Path(a.decisions).expanduser() if a.decisions and not to_sweep else wiki / "DECISIONS.md"
    triage_path = Path(a.triage_file).expanduser() if a.triage_file else find_latest_triage(wiki)
    if not triage_path or not triage_path.is_file():
        print(f"no triage file found (looked in {wiki / 'claude-auto/trace-triage'})", file=sys.stderr)
        return 2
    archive_match = re.fullmatch(r"triage-(\d{4}-\d{2})\.md", triage_path.name)
    archive_source = f"archive-{archive_match.group(1)}" if archive_match else None

    text = triage_path.read_text(encoding="utf-8")
    items = extract_auto_apply_items(text)
    lessons_dir = wiki / "lessons"
    ledger_path = rules_dir / "ledger.json"
    ledger = json.loads(ledger_path.read_text(encoding="utf-8")) if ledger_path.exists() else {}
    scenarios = scenario_slugs(a.scenarios_dir)
    for row in ledger.values():
        migrate_row(row)
    today = date.today().isoformat()
    written = skipped_low = evicted = downgraded = 0
    grew = set()
    written_slugs = set()
    codex_decisions = []
    for title, slug, body in items:
        meta = parse_meta(body)
        codex_source = bool(re.search(r"^harness:\s*codex\s*$", body, re.M | re.I))
        claude_source = bool(re.search(r"^Claude sessions:\s*\S", body, re.M | re.I))
        claude_ids_line = re.search(r"^Claude sessions:\s*(.*)$", body, re.M | re.I)
        repo_match = re.search(r"^repo:\s*(/[^\n]+)", body, re.M)
        project_match = re.search(r"^(?:project|path):\s*([^\n]+)", body, re.M)
        target = str(Path(repo_match.group(1).strip()) / "AGENTS.md") if codex_source and repo_match else None
        if codex_source and target and meta["rule"]:
            codex_decisions.append(f"add to {target}: {meta['rule']}")
        confidence_body = claude_ids_line.group(1) if codex_source and claude_ids_line else body
        if meta["confidence"] == "high" and len({s.lower() for s in _SESSION_ID_RX.findall(confidence_body)}) < 3:
            meta["confidence"] = "medium"
            downgraded += 1
        if meta["confidence"] == "low":
            skipped_low += 1
            continue
        if slug not in ledger:
            ledger[slug] = {"title": title, "rule": "", "scope": "reference", "paths": [],
                            "confidence": "medium", "seen": 0, "cited": 0, "first_seen": today,
                            "last_seen": today, "sources": [], "promoted": False, "evicted": None,
                            "promoted_date": None, "state": "reference", "detector": None,
                            "precision": None, "effect": None}
        row = ledger[slug]
        parsed_cases = parse_cases(body)
        if parsed_cases or "cases" in row:
            row["cases"] = merge_cases(row.get("cases", []), parsed_cases)
        if is_private_session(body) or is_private_session({
                "project": project_match.group(1) if project_match else None,
                "path": repo_match.group(1) if repo_match else None}):
            row["private"] = True
        source_harnesses = set(row.get("source_harnesses", ["claude"] if row.get("sources") else []))
        source_harnesses.update((["codex"] if codex_source else []) + (["claude"] if claude_source or not codex_source else []))
        if codex_source or "source_harnesses" in row:
            row["source_harnesses"] = sorted(source_harnesses)
        if target:
            row["target"] = target
        codex_only = source_harnesses == {"codex"}
        if codex_only:
            meta["scope"] = "reference"
        source = archive_source or triage_path.name
        if source not in row["sources"]:
            row.update(title=title, cited=row["cited"] + 1, last_seen=today)
            row["seen"] = row["cited"]
            # A repeat with no meta line (old-format block, or the engine dropped it) counts as
            # recurrence but must not blank a rule that is already in force. An explicit meta line
            # always wins, including a demotion to scope=reference.
            if meta["present"]:
                # Same scope and a rule already recorded: keep the wording. A weekly rewording of
                # an always-loaded rule is churn (ACE: patch, do not rewrite); only seen/last move.
                if not (row["rule"] and meta["scope"] == row["scope"]):
                    if row["rule"] and row["rule"] != meta["rule"]:
                        row["rule_changed_at"] = datetime.now(timezone.utc).isoformat()
                    row.update(rule=meta["rule"], scope=meta["scope"], paths=meta["paths"])
            row["sources"].append(source)
            grew.add(slug)
        row["confidence"] = max(row["confidence"], meta["confidence"], key=_CONFIDENCE.get)
        if codex_only:
            row.update(scope="reference", promoted=False, state="reference")
        dest = lessons_dir / f"{slug}.md"
        if dest.exists() or slug in written_slugs:
            continue
        content = (
            f"# {title}\n\n"
            f"`source: trace-triage automated run — {triage_path.name}. Machine-drafted by the "
            f"weekly engine, not yet human-reviewed; verify before treating as settled doctrine.`\n\n"
            f"{body}\n"
        )
        if a.dry_run:
            print(f"would write: {dest.name} ({len(content)} chars)")
        else:
            write_changed(dest, content, False)
            print(f"wrote: {dest.name}")
        written += 1
        written_slugs.add(slug)

    for slug, row in ledger.items():
        row["rule"] = sanitize_rule(row["rule"])
        eligible = (row["scope"] != "reference" and bool(row["rule"]) and
                    (row["confidence"] == "high" or
                     (row["cited"] >= 2 and _CONFIDENCE[row["confidence"]] >= _CONFIDENCE["medium"])))
        if not eligible:
            row["promoted"] = False
            row.pop("pending_reason", None)
        elif row["promoted"]:
            row.pop("pending_reason", None)
        elif archive_source:
            row["pending_reason"] = ab_reason(row, slug, scenarios) or "awaiting A/B"
        elif archive_only(row) and (reason := ab_reason(row, slug, scenarios)):
            row["pending_reason"] = reason
        elif not a.no_ab_gate and (reason := ab_reason(row, slug, scenarios)):
            row["pending_reason"] = reason
        elif not archive_source and row["scope"] == "paths" and (not row["evicted"] or slug in grew):
            row["promoted"] = True
            row["evicted"] = None
            row.pop("pending_reason", None)
        elif row["evicted"] and slug in grew:
            row["evicted"] = None  # a new citation makes the old eviction eligible for review
        sync_state(row)

    universal_count = sum(row["promoted"] and row["scope"] == "universal" for row in ledger.values())
    candidates = sorted((slug for slug, row in ledger.items()
                         if row["state"] == "pending" and row["scope"] == "universal" and row["rule"]
                         and not archive_source
                         and ((a.no_ab_gate and not archive_only(row))
                              or ab_reason(row, slug, scenarios) is None)
                         and (row["confidence"] == "high" or row["cited"] >= 2)),
                        key=lambda slug: (ledger[slug]["first_seen"], slug))
    for index, slug in enumerate(candidates):
        if universal_count >= a.max_universal:
            victim = next((name for name in sorted(ledger)
                           if is_evictable(ledger[name], today)), None)
            if victim is None:
                for waiting in candidates[index:]:
                    ledger[waiting]["pending_reason"] = "cap full"
                break
            ledger[victim].update(promoted=False, evicted=today)
            sync_state(ledger[victim])
            universal_count -= 1
            evicted += 1
        ledger[slug]["promoted"] = True
        ledger[slug].pop("pending_reason", None)
        ledger[slug]["evicted"] = None
        ledger[slug]["promoted_date"] = ledger[slug]["promoted_date"] or today
        sync_state(ledger[slug])
        universal_count += 1

    for row in ledger.values():
        if row["promoted"] and not row["promoted_date"]:
            row["promoted_date"] = today
        sync_state(row)
    evictable = sum(is_evictable(row, today) for row in ledger.values())
    pending = sum(row["state"] == "pending" for row in ledger.values())

    if to_sweep:
        queued = queue_sweep(extract_decisions(text) + codex_decisions, triage_path.stem, a.dry_run)
    else:
        decisions = decisions_path.read_text(encoding="utf-8") if decisions_path.exists() else "# Decisions\n"
        decisions, queued = queue_decisions(decisions, extract_decisions(text) + codex_decisions, today, triage_path.stem)
        if queued:
            write_changed(decisions_path, decisions, a.dry_run)
    write_changed(ledger_path, json.dumps(ledger, indent=2, ensure_ascii=False, sort_keys=True) + "\n",
                  a.dry_run, atomic=True)
    rebuild_rules(ledger, rules_dir, a.dry_run)
    promoted = sum(row["promoted"] for row in ledger.values())
    print(f"applied: {written} lessons written, {len(grew)} cited, {promoted} promoted, "
          f"{pending} pending, {evictable} evictable, {evicted} evicted, "
          f"{downgraded} downgraded-confidence, {skipped_low} skipped-low, {queued} decisions queued")
    return 0


if __name__ == "__main__":
    sys.exit(main())
