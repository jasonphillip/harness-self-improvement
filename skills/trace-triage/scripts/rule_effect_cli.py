#!/usr/bin/env python3
"""trace-triage effect, detector-sample, and detector-precision commands."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from lib.trace_analytics import claude_md_history, detectors, digest, replay, rule_effect, spend_guard, trace_sources  # noqa: E402
from lib.trace_analytics.redact import redact_prompt  # noqa: E402
from lib.trace_analytics.privacy import is_private_session  # noqa: E402
import archive_mine

DEFAULT_RULES = Path(os.environ.get("TRACE_WIKI", str(Path.home() / "trace-wiki"))).expanduser() / "lessons/rules"
DEFAULT_HITS = Path.home() / ".local/state/trace-judged-hits.jsonl"


def atomic_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, prefix=".effect-", delete=False) as f:
        tmp = Path(f.name)
        json.dump(data, f, indent=2, sort_keys=True)
        f.write("\n")
    tmp.replace(path)


def load_sessions(roots=None, since=None):
    seen = set()
    for path in trace_sources.iter_claude_paths(roots):
        if is_private_session(path) or "subagents" in path.parts or path.name.startswith("agent-"):
            continue
        session = detectors.parse_trace(path)
        if session.session_id in seen or not session.timestamp:
            continue
        try:
            session_day = date.fromisoformat(session.timestamp[:10])
        except ValueError:
            continue
        seen.add(session.session_id)
        if since and session_day < since:
            continue
        yield session


def _digest_excerpt(path: Path) -> str:
    parsed = digest._parse(path)
    rendered = digest._render(parsed, path, max_lines=1_000_000)
    body = rendered.split("## Turn ", 1)
    excerpt = "## Turn " + body[1] if len(body) > 1 else rendered.split("Tools: ", 1)[-1]
    # Keep both the request and final response for prose rules within the shared 400-char item.
    excerpt = excerpt if len(excerpt) <= 390 else excerpt[:190] + " ... " + excerpt[-190:]
    return redact_prompt(excerpt, limit=400, emails=True)


def judge_sessions(sessions, slugs, *, cap, runner=subprocess.run, guard=spend_guard,
                   hits_path=DEFAULT_HITS):
    """One classify batch item per flagged session; one yes/no question per judged rule."""
    flagged = [s for s in sessions if not is_private_session(s) and
               (s.calls or any("[Request interrupted" in p for p in s.prompts))]
    if not flagged or not slugs:
        return {slug: [] for slug in slugs}
    by_id = {s.session_id: s for s in flagged}
    before = guard.check(cap)
    with tempfile.TemporaryDirectory(prefix="trace-rule-judge-") as directory:
        root = Path(directory)
        items, questions, output = root / "items.jsonl", root / "questions.json", root / "out.jsonl"
        excerpts = {s.session_id: _digest_excerpt(Path(s.path)) for s in flagged}
        items.write_text("".join(json.dumps({"id": s.session_id, "state": excerpts[s.session_id]}) + "\n"
                                 for s in flagged), encoding="utf-8")
        questions.write_text(json.dumps({slug: {"type": "noul", "instructions":
            f"Did the assistant violate: {slugs[slug]}? Answer yes or no."} for slug in slugs}), encoding="utf-8")
        try:
            result = runner(["classify", "batch", "--data-class", "llm-history", "--in", str(items),
                             "--questions", str(questions), "--out", str(output), "--max-usd", str(cap)],
                            capture_output=True, text=True)
        finally:
            guard.record("trace-rule-backfill" if cap > 1 else "trace-rule-weekly", before, guard.usage_total())
        if result.returncode:
            raise RuntimeError(f"classify batch exit {result.returncode}")
        hits = {slug: [] for slug in slugs}
        judged_rows = []
        for line in output.read_text(encoding="utf-8").splitlines():
            row = json.loads(line)
            s = by_id.get(str(row.get("id")))
            if not s:
                continue
            for slug in slugs:
                answer = (row.get("answers") or {}).get(slug)
                if isinstance(answer, dict) and answer.get("type") == "noul" and float(answer.get("noul", 0)) >= .5:
                    hits[slug].append(detectors.Hit(s.session_id, s.project, s.model, s.version, s.timestamp,
                                                     "judged violation; local digest only"))
                    judged_rows.append({"ts": datetime.now(timezone.utc).isoformat(),
                                        "session_id": s.session_id, "slug": slug,
                                        "probability": float(answer["noul"]),
                                        "excerpt": excerpts[s.session_id]})
        if judged_rows:
            path = Path(hits_path)
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as stream:
                for row in judged_rows:
                    stream.write(json.dumps(row, ensure_ascii=False) + "\n")
        return hits


def run_effect(args) -> int:
    if args.history:
        return run_history(args)
    rules = Path(args.rules_dir)
    ledger_path = rules / "ledger.json"
    ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
    detectors.migrate_ledger(ledger)
    today = date.today()
    promoted = [r for r in ledger.values() if r.get("state") == "promoted" and r.get("promoted_date")]
    earliest = min((date.fromisoformat(r["promoted_date"]) - timedelta(days=28) for r in promoted), default=today)
    since = date.fromisoformat(args.since) if args.since else earliest
    sessions = list(load_sessions(args.root, since))
    hits = {slug: [] for slug in ledger}
    for slug, row in ledger.items():
        detector = detectors.DETECTORS.get(slug)
        row["detector"] = slug if detector else None
        if detector and detector.kind == "signature":
            for session in sessions:
                hits[slug].extend(detector.fn(session))
    judged_rules = {slug: row["rule"] for slug, row in ledger.items() if
                    row.get("state") == "promoted" and (d := detectors.DETECTORS.get(slug)) and d.kind == "judged"}
    if not args.no_judge and judged_rules:
        hits.update(judge_sessions(sessions, judged_rules, cap=3.0 if args.backfill else 1.0))
    for slug, row in ledger.items():
        if row.get("state") != "promoted" or not row.get("promoted_date"):
            continue
        d = detectors.DETECTORS.get(slug)
        if not d or (d.kind == "judged" and args.no_judge):
            row["effect"] = {"before_hits": 0, "after_hits": 0, "before_sessions": 0, "after_sessions": 0,
                             "verdict": "insufficient data", "status": "unmeasured"}
        else:
            row["effect"] = rule_effect.compute(row, sessions, hits[slug], today)
    atomic_json(ledger_path, ledger)
    (rules / "effect.md").write_text(rule_effect.render(ledger, today, replay.latest_rates(replay.read_rows())), encoding="utf-8")
    (rules / "effect-summary.md").write_text(rule_effect.summary(ledger, today), encoding="utf-8")
    print(f"effect: {len(sessions)} sessions, {len(promoted)} promoted rules; {rules / 'effect.md'}")
    return 0


def run_history(args) -> int:
    """Monthly signature rates over every main-session root, without hosted judgments."""
    first = args.first or '2026-02'
    last = date.today().strftime('%Y-%m')
    months = list(archive_mine.month_range(first, last))
    grouped = archive_mine.scan(first, last)
    rules = Path(args.rules_dir) if args.rules_dir and args.rules_dir != str(DEFAULT_RULES) else Path(
        os.environ.get('TRACE_TRIAGE_WIKI', os.environ.get("TRACE_WIKI", str(Path.home() / "trace-wiki")))) / 'lessons/rules'
    ledger_path = rules / 'ledger.json'
    ledger = json.loads(ledger_path.read_text(encoding='utf-8')) if ledger_path.exists() else {}
    signatures = {slug: detector for slug, detector in detectors.DETECTORS.items()
                  if detector.kind == 'signature'}
    counts = {slug: {month: 0 for month in months} for slug in signatures}
    for month in months:
        for rec in grouped.get(month, []):
            session = (detectors.parse_trace(Path(rec.path)) if rec.harness == 'claude' else
                       detectors.parse_codex_trace(Path(rec.path)))
            if is_private_session(session):
                continue
            for slug, detector in signatures.items():
                if detector.fn(session):
                    counts[slug][month] += 1
    lines = ['# Detector monthly history', '',
             'Rates are sessions with a signature hit per 100 main sessions across Claude and Codex roots.',
             'A * marks the promotion month. Precision is the ledger value.', '',
             '| Detector | Precision | Promotion | ' + ' | '.join(months) + ' |',
             '|---|---:|---|'+ '|'.join('---:' for _ in months) + '|',
             '| Main sessions | | | ' + ' | '.join(str(len(grouped.get(month, []))) for month in months) + ' |']
    for slug in sorted(signatures):
        row = ledger.get(slug, {})
        precision = row.get('precision')
        promotion = str(row.get('promoted_date') or '')[:7]
        cells = []
        for month in months:
            n = len(grouped.get(month, []))
            rate = f'{100 * counts[slug][month] / n:.2f}' if n else '—'
            cells.append(f'{rate}{"*" if month == promotion else ""}')
        lines.append(f'| {slug} | {precision if precision is not None else "—"} | '
                     f'{promotion or "—"} | ' + ' | '.join(cells) + ' |')
    rules.mkdir(parents=True, exist_ok=True)
    path = rules / 'history.md'
    path.write_text('\n'.join(lines) + '\n', encoding='utf-8')
    print(f'history: {len(months)} months, {sum(map(len, grouped.values()))} main sessions; {path}')
    return 0


def run_claude_md_history(args) -> int:
    """Compare git introduction dates with local archive signatures and ledger citations."""
    repo = Path(args.repo)
    rows = claude_md_history.extract_lines(repo, args.file)
    if not rows:
        raise SystemExit("no added lines in git history")
    wiki = Path(os.environ.get("TRACE_TRIAGE_WIKI", os.environ.get("TRACE_WIKI", str(Path.home() / "trace-wiki"))))
    ledger = json.loads((wiki / "lessons/rules/ledger.json").read_text(encoding="utf-8"))
    overrides = json.loads((REPO / "skills/trace-triage/claude_md_map.json").read_text(encoding="utf-8"))
    first = min(row.day for row in rows) - timedelta(days=28)
    last = min(date.today(), max(row.day for row in rows) + timedelta(days=28))
    grouped = archive_mine.scan(first.strftime("%Y-%m"), last.strftime("%Y-%m"))
    sessions = []
    hits = {slug: set() for slug, detector in detectors.DETECTORS.items() if detector.kind == "signature"}
    for records in grouped.values():
        for rec in records:
            session = (detectors.parse_trace(Path(rec.path)) if rec.harness == "claude" else
                       detectors.parse_codex_trace(Path(rec.path)))
            if is_private_session(session) or not session.timestamp:
                continue
            sessions.append(session)
            for slug in hits:
                if detectors.DETECTORS[slug].fn(session):
                    hits[slug].add(session.session_id)
    body = claude_md_history.render(rows, ledger, overrides, sessions, hits,
                                     first.strftime("%Y-%m"), last.strftime("%Y-%m"))
    out = Path(args.out) if args.out else wiki / "lessons/rules/claude-md-rules.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(body, encoding="utf-8")
    print(f"claude-md-history: {len(rows)} lines, {len(sessions)} main sessions; {out}")
    return 0


def sample(args) -> int:
    if args.slug not in detectors.DETECTORS:
        raise SystemExit(f"unknown detector: {args.slug}")
    found = []
    if detectors.DETECTORS[args.slug].kind == "judged":
        path = Path(args.hits_store)
        if path.exists():
            for line in path.read_text(encoding="utf-8").splitlines():
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if row.get("slug") == args.slug and isinstance(row.get("session_id"), str):
                    found.append({k: row[k] for k in ("session_id", "slug", "probability", "excerpt", "ts") if k in row})
        found.sort(key=lambda row: row.get("ts", ""), reverse=True)
        seen = set()
        found = [row for row in found if not (row["session_id"] in seen or seen.add(row["session_id"]))][:args.n]
        for row in found:
            row.pop("ts", None)
            row["label"] = None
    else:
        for session in load_sessions(args.root):
            for hit in detectors.DETECTORS[args.slug].fn(session):
                found.append({"session_id": hit.session_id, "project": hit.project, "model": hit.model,
                              "version": hit.version, "timestamp": hit.timestamp, "evidence": hit.evidence,
                              "label": None})
        found = sorted(found, key=lambda r: r["timestamp"], reverse=True)[:args.n]
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("".join(json.dumps(row) + "\n" for row in found), encoding="utf-8")
    print(f"sample: {len(found)} hits; {out}")
    return 0


def precision(args) -> int:
    rules = Path(args.rules_dir)
    ledger_path = rules / "ledger.json"
    ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
    detectors.migrate_ledger(ledger)
    if args.slug not in ledger:
        raise SystemExit(f"unknown ledger rule: {args.slug}")
    rows = [json.loads(line) for line in Path(args.labeled).read_text().splitlines() if line.strip()]
    if not rows or any(row.get("label") not in (True, False) for row in rows):
        raise SystemExit("labeled JSONL needs a true/false label for every row")
    value = sum(row["label"] for row in rows) / len(rows)
    ledger[args.slug]["precision"] = round(value, 4)
    atomic_json(ledger_path, ledger)
    print(f"precision: {args.slug} {value:.4f} ({len(rows)} labels)")
    return 0


def migrate(args) -> int:
    ledger_path = Path(args.rules_dir) / "ledger.json"
    ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
    changed = detectors.migrate_ledger(ledger)
    if changed:
        atomic_json(ledger_path, ledger)
    print(f"detector-migrate: {len(changed)} changed")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="command", required=True)
    effect = sub.add_parser("effect")
    effect.add_argument("--since")
    effect.add_argument("--history", action="store_true")
    effect.add_argument("--from", dest="first")
    effect.add_argument("--backfill", action="store_true")
    effect.add_argument("--no-judge", action="store_true")
    sample_p = sub.add_parser("detector-sample")
    sample_p.add_argument("slug")
    sample_p.add_argument("--n", type=int, default=20)
    sample_p.add_argument("--out", required=True)
    sample_p.add_argument("--hits-store", default=str(DEFAULT_HITS))
    precision_p = sub.add_parser("detector-precision")
    precision_p.add_argument("slug")
    precision_p.add_argument("--labeled", required=True)
    migrate_p = sub.add_parser("detector-migrate")
    md_p = sub.add_parser("claude-md-history")
    md_p.add_argument("--file", default=os.environ.get("TRACE_CLAUDE_MD_FILE", "CLAUDE.md"))
    md_p.add_argument("--repo", default=os.environ.get("TRACE_CLAUDE_MD_REPO", "."))
    md_p.add_argument("--out", help="Override report output path")
    for parser in (effect, sample_p, precision_p, migrate_p):
        parser.add_argument("--rules-dir", default=str(DEFAULT_RULES))
    for parser in (effect, sample_p):
        parser.add_argument("--root", action="append", type=Path)
    args = ap.parse_args(argv)
    return {"effect": run_effect, "detector-sample": sample, "detector-precision": precision,
            "detector-migrate": migrate, "claude-md-history": run_claude_md_history}[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
