#!/usr/bin/env python3
"""apply_lessons.py — idempotently (by slug) copy AUTO-APPLY-SAFE lesson blocks from a
trace-triage report into wiki/lessons/<slug>.md.

Standalone, deliberate step — NOT invoked by trace_triage.sh or the weekly timer. The weekly run
only writes the triage report + a CHANGELOG line ("applies nothing itself" per that script's own
docstring); promoting an AUTO-APPLY-SAFE block into a real lesson file is a separate, explicit
action a human or a reviewing session takes after reading the report.

Idempotent by slug: a lesson file that already exists at wiki/lessons/<slug>.md is left untouched
(never overwritten) — re-running against the same or a later triage report is always safe.

CLI:  python3 apply_lessons.py [TRIAGE_FILE] [--wiki DIR] [--dry-run]
      TRIAGE_FILE defaults to the most recently modified claude-auto/trace-triage/triage-*.md.
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

_SECTION_RX = re.compile(r"^##\s+AUTO-APPLY-SAFE\s*$", re.M | re.I)
_NEXT_H2_RX = re.compile(r"^##\s+\S", re.M)
_ITEM_RX = re.compile(r"^###\s+(.+?)\s*$", re.M)
_SLUG_IN_TITLE_RX = re.compile(r"\(\s*slug:\s*([a-z0-9][a-z0-9-]*)\s*\)", re.I)
_SLUGIFY_RX = re.compile(r"[^a-z0-9]+")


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


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("triage_file", nargs="?", help="triage-<date>.md; default: most recent")
    ap.add_argument("--wiki", default=str(Path.home() / "trace-wiki"))
    ap.add_argument("--dry-run", action="store_true", help="report what would be written, write nothing")
    a = ap.parse_args(argv)

    wiki = Path(a.wiki).expanduser()
    triage_path = Path(a.triage_file).expanduser() if a.triage_file else find_latest_triage(wiki)
    if not triage_path or not triage_path.is_file():
        print(f"no triage file found (looked in {wiki / 'claude-auto/trace-triage'})", file=sys.stderr)
        return 2

    text = triage_path.read_text(encoding="utf-8")
    items = extract_auto_apply_items(text)
    if not items:
        print(f"{triage_path.name}: no ## AUTO-APPLY-SAFE items found (nothing to do)")
        return 0

    lessons_dir = wiki / "lessons"
    written = skipped = 0
    for title, slug, body in items:
        dest = lessons_dir / f"{slug}.md"
        if dest.exists():
            print(f"skip (slug already exists): {dest.name}")
            skipped += 1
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
            lessons_dir.mkdir(parents=True, exist_ok=True)
            dest.write_text(content, encoding="utf-8")
            print(f"wrote: {dest.name}")
        written += 1

    verb = "would write" if a.dry_run else "written"
    print(f"done: {written} {verb}, {skipped} already present (untouched)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
