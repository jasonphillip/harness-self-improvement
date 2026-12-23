#!/usr/bin/env python3
"""Mine historical Claude and Codex traces once per calendar month, offline except the triage engine."""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))
from lib.trace_analytics import core, reader_claude, reader_codex, report  # noqa: E402
from lib.trace_analytics.privacy import is_private_session  # noqa: E402

SCRIPT = Path(__file__).with_name('trace_triage.sh')
APPLY = Path(__file__).with_name('apply_lessons.py')
MONTH = re.compile(r'20\d\d-(?:0[1-9]|1[0-2])\Z')


def month_range(first: str, last: str):
    if not MONTH.fullmatch(first) or not MONTH.fullmatch(last) or first > last:
        raise ValueError('use an ordered --from/--to range in YYYY-MM format')
    year, month = map(int, first.split('-'))
    while f'{year:04d}-{month:02d}' <= last:
        yield f'{year:04d}-{month:02d}'
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)


def roots():
    override = os.environ.get('TRACE_ARCHIVE_CLAUDE_ROOTS')
    if override is not None:
        claude = [Path(p).expanduser() for p in override.split(',') if p]
    else:
        base = Path.home() / '.corpus/claude-history/raw_jsonl'
        claude = [Path.home() / '.claude/projects', *(base / host for host in
                  ('host0', 'host1', 'laptop', 'winhost'))]
    codex = Path(os.environ.get('TRACE_ARCHIVE_CODEX_ROOT', str(Path.home() / '.codex/sessions'))).expanduser()
    return claude, codex


def record_month(rec):
    for stamp in (rec.started, rec.ended):
        if stamp and MONTH.fullmatch(str(stamp)[:7]):
            return str(stamp)[:7]
    return None


def scan(first: str, last: str):
    """One pass over each root; live copies win by UUID, then historic host order."""
    claude_roots, codex_root = roots()
    by_month = defaultdict(list)
    seen = set()
    sources = [("claude", reader_claude.iter_roots(claude_roots)),
               ("codex", reader_codex.iter_sessions(str(codex_root)))]
    for harness, records in sources:
        for rec in records:
            if rec.subagent or is_private_session(rec) or not rec.session_id:
                continue
            month = record_month(rec)
            if not month or not first <= month <= last:
                continue
            key = (harness, rec.session_id)
            if key in seen:
                continue
            seen.add(key)
            by_month[month].append(rec)
    core.reload_thresholds()
    for records in by_month.values():
        core.analyze(records)
    return by_month


def atomic_json(path: Path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile('w', encoding='utf-8', dir=path.parent, prefix='.archive-', delete=False) as stream:
        temp = Path(stream.name)
        json.dump(value, stream, indent=2, sort_keys=True)
        stream.write('\n')
    temp.replace(path)


def summary(wiki: Path, state: dict):
    archive = wiki / 'claude-auto/trace-triage/archive'
    ledger_path = wiki / 'lessons/rules/ledger.json'
    ledger = json.loads(ledger_path.read_text(encoding='utf-8')) if ledger_path.exists() else {}
    ranked = []
    for slug, row in ledger.items():
        months = sorted({source[8:] for source in row.get('sources', [])
                         if re.fullmatch(r'archive-20\d\d-\d\d', source)})
        if months:
            ranked.append((slug, row, months))
    ranked.sort(key=lambda item: (-len(item[2]), item[0]))
    lines = ['# Trace archive mining', '', '## Recurring lessons', '',
             '| Slug | Title | Months cited | First | Last | Ledger state |',
             '|---|---|---:|---|---|---|']
    for slug, row, months in ranked[:15]:
        title = str(row.get('title', '')).replace('|', '\\|').replace('\n', ' ')
        lines.append(f'| {slug} | {title} | {len(months)} | {months[0]} | {months[-1]} | {row.get("state", "candidate")} |')
    lines += ['', '## Months', '', '| Month | Main sessions | Candidates | Digested | Dropped |',
              '|---|---:|---:|---:|---:|']
    for month, counts in sorted(state.get('finished_counts', {}).items()):
        lines.append(f'| {month} | {counts["sessions"]} | {counts["candidates"]} | '
                     f'{counts["digested"]} | {counts["dropped"]} |')
    archive.mkdir(parents=True, exist_ok=True)
    (archive / 'summary.md').write_text('\n'.join(lines) + '\n', encoding='utf-8')


def run_month(month: str, records: list, wiki: Path):
    archive = wiki / 'claude-auto/trace-triage/archive'
    month_dir = archive / month
    candidates = month_dir / 'candidates'
    candidates.mkdir(parents=True, exist_ok=True)
    flagged = sorted((rec for rec in records if rec.flags),
                     key=lambda rec: (-len(rec.flags), -(datetime.fromisoformat(
                         (rec.started or rec.ended).replace('Z', '+00:00')).timestamp() if
                         (rec.started or rec.ended) else 0), rec.session_id))
    written = report.write_candidates(candidates, flagged)
    # The existing shell driver fills its prompt in file mtime order.
    for rank, path in enumerate(written):
        tick = len(written) - rank
        os.utime(path, ns=(tick * 1_000_000_000, tick * 1_000_000_000))
    counts = {'sessions': len(records), 'candidates': len(written), 'digested': 0, 'dropped': 0}
    if not written:
        return counts
    env = {**os.environ, 'TRACE_TRIAGE_WIKI': str(wiki), 'TRACE_TRIAGE_CAND_DIR': str(candidates),
           'TRACE_TRIAGE_OUT_DIR': str(archive), 'TRACE_TRIAGE_DIG_DIR': str(month_dir / 'digests'),
           'TRACE_TRIAGE_DATE_TAG': month}
    result = subprocess.run([str(SCRIPT), '--no-changelog', '--no-apply', '--no-archive'],
                            env=env, text=True, capture_output=True)
    if result.returncode:
        raise RuntimeError(f'triage driver exit {result.returncode}: {result.stderr[-500:]}')
    triage = archive / f'triage-{month}.md'
    if not triage.exists():
        raise RuntimeError('no triage report (all candidate digests failed)')
    report_text = triage.read_text(encoding='utf-8')
    match = re.search(r'in the prompt: (\d+)', report_text)
    counts['digested'] = int(match.group(1)) if match else 0
    counts['dropped'] = max(0, len(written) - counts['digested'])
    applied = subprocess.run([sys.executable, str(APPLY), str(triage), '--wiki', str(wiki)],
                             text=True, capture_output=True, env=env)
    if applied.returncode:
        raise RuntimeError(f'lesson merge exit {applied.returncode}: {applied.stderr[-500:]}')
    return counts


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--from', dest='first', default='2026-02')
    parser.add_argument('--to', dest='last', default='2026-10')
    parser.add_argument('--dry-run', action='store_true')
    args = parser.parse_args(argv)
    try:
        months = list(month_range(args.first, args.last))
    except ValueError as exc:
        parser.error(str(exc))
    wiki = Path(os.environ.get('TRACE_TRIAGE_WIKI', os.environ.get("TRACE_WIKI", str(Path.home() / "trace-wiki"))))
    state_path = Path(os.environ.get('TRACE_ARCHIVE_STATE', str(Path.home() / '.local/state/trace-archive-mine.json')))
    state = json.loads(state_path.read_text(encoding='utf-8')) if state_path.exists() else {}
    done = set(state.get('finished', []))
    needed = months if args.dry_run else [month for month in months if month not in done]
    grouped = scan(needed[0], needed[-1]) if needed else {}
    failures = 0
    for month in months:
        if not args.dry_run and month in done:
            print(f'{month} skipped (finished)')
            continue
        records = grouped.get(month, [])
        count = sum(bool(rec.flags) for rec in records)
        if args.dry_run:
            print(f'{month} sessions={len(records)} candidates={count}')
            continue
        try:
            counts = run_month(month, records, wiki)
            done.add(month)
            state['finished'] = sorted(done)
            state.setdefault('finished_counts', {})[month] = counts
            atomic_json(state_path, state)
            summary(wiki, state)
            print(f'{month} sessions={counts["sessions"]} candidates={counts["candidates"]} '
                  f'digested={counts["digested"]} dropped={counts["dropped"]}')
        except Exception as exc:
            failures += 1
            print(f'{month} FAILED: {type(exc).__name__}: {exc}', file=sys.stderr)
    if not args.dry_run and state.get('finished_counts'):
        try:
            summary(wiki, state)
        except Exception as exc:
            failures += 1
            print(f'summary FAILED: {type(exc).__name__}: {exc}', file=sys.stderr)
    return 1 if failures else 0


if __name__ == '__main__':
    raise SystemExit(main())
