"""Offline, aggregate-only history of global CLAUDE.md rules."""
from __future__ import annotations

import json
import re
import subprocess
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

from . import detectors
from .privacy import is_private_session
from .redact import redact_prompt


@dataclass(frozen=True)
class RuleLine:
    day: date
    commit: str
    text: str


def words(value: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", value.lower()))


def overlap(left: str, right: str) -> float:
    a, b = words(left), words(right)
    return len(a & b) / len(a | b) if a and b else 0.0


def logical_lines(raw: list[str]) -> list[str]:
    result = []
    for raw_line in raw:
        line = raw_line.strip()
        if not line or line.startswith(("#", "|", "```", ">", "---")):
            continue
        line = re.sub(r"^(?:[-*+]\s+|\d+[.)]\s+)", "", line)
        is_bullet = bool(re.match(r"^(?:[-*+]\s+|\d+[.)]\s+)", line if raw_line[:1] != " " else raw_line.lstrip()))
        if raw_line[:1].isspace() and result and not is_bullet:
            result[-1] += " " + line
        else:
            result.append(line)
    return result


def extract_lines(repo: Path, file: str) -> list[RuleLine]:
    """Read git patch history, preserving first introduction and skipping moves/rewraps."""
    result = subprocess.run(["git", "-C", str(repo), "log", "--follow", "--root",
                             "-p", "--format=@@COMMIT@@%H%x09%cs", "--", file],
                            check=True, capture_output=True, text=True)
    commits = []
    current = None
    sign = None
    for line in result.stdout.splitlines():
        if line.startswith("@@COMMIT@@"):
            if current:
                commits.append(current)
            commit, stamp = line[len("@@COMMIT@@"):].split("\t", 1)
            current = [commit, date.fromisoformat(stamp), [], []]
            sign = None
        elif line.startswith("@@ "):
            sign = True
        elif sign and current:
            if line.startswith("+++") or line.startswith("---"):
                continue
            if line.startswith("+"):
                current[2].append(line[1:])
            elif line.startswith("-"):
                current[3].append(line[1:])
            elif line.startswith("diff --git"):
                sign = None
    if current:
        commits.append(current)
    commits.reverse()
    seen: list[str] = []
    rows = []
    for commit, day, added, removed in commits:
        old = logical_lines(removed)
        for line in logical_lines(added):
            if max((overlap(line, previous) for previous in [*seen, *old]), default=0) >= .9:
                continue
            rows.append(RuleLine(day, commit, line))
            seen.append(line)
    return sorted(rows, key=lambda row: (row.day, row.commit, row.text))


def map_line(line: str, ledger: dict, overrides: dict[str, str]) -> tuple[str, str]:
    lower = re.sub(r"[^a-z0-9]+", " ", line.lower()).strip()
    for phrase, slug in overrides.items():
        normalized = re.sub(r"[^a-z0-9]+", " ", phrase.lower()).strip()
        if normalized and normalized in lower:
            if slug in detectors.DETECTORS and detectors.DETECTORS[slug].kind == "signature":
                return slug, "detector"
            if slug in ledger:
                return slug, "lesson"
    candidates = []
    for slug, detector in detectors.DETECTORS.items():
        if detector.kind == "signature":
            rule = ledger.get(slug, {})
            score = max(overlap(line, slug.replace("-", " ")),
                        overlap(line, str(rule.get("rule", ""))),
                        overlap(line, str(rule.get("title", ""))))
            candidates.append((score, slug, "detector"))
    for slug, row in ledger.items():
        score = max(overlap(line, slug.replace("-", " ")),
                    overlap(line, str(row.get("rule", ""))),
                    overlap(line, str(row.get("title", ""))))
        candidates.append((score, slug, "lesson"))
    score, slug, kind = max(candidates, default=(0, "", ""), key=lambda c: (c[0], c[2] == "detector"))
    return (slug, kind) if score >= .25 else ("no measure", "none")


def verdict(before_hits: int, after_hits: int, before_n: int, after_n: int) -> str:
    if before_hits < 5 or not before_n or not after_n:
        return "too little data (< 5 before-hits)"
    before, after = before_hits / before_n, after_hits / after_n
    if after < before:
        return "dropped"
    return "rose" if after > before else "no drop"


def _mix(sessions: list) -> str:
    counts = Counter()
    for session in sessions:
        counts.update(session.models or {session.model or "unknown": 1})
    name, n = counts.most_common(1)[0] if counts else ("none", 0)
    return f"{name} {100*n/sum(counts.values()):.0f}%" if n else "none"


def measure_detector(day: date, sessions: list, hit_ids: set[str]) -> dict:
    unique = {}
    for session in sessions:
        if not is_private_session(session):
            unique.setdefault(session.session_id, session)
    before = [s for s in unique.values() if day - timedelta(days=28) <= date.fromisoformat(s.timestamp[:10]) < day]
    after = [s for s in unique.values() if day <= date.fromisoformat(s.timestamp[:10]) < day + timedelta(days=28)]
    bh, ah = sum(s.session_id in hit_ids for s in before), sum(s.session_id in hit_ids for s in after)
    return {"before": (bh, len(before)), "after": (ah, len(after)),
            "before_mix": _mix(before), "after_mix": _mix(after),
            "verdict": verdict(bh, ah, len(before), len(after))}


def citation_proxy(day: date, row: dict) -> tuple[int, int]:
    months = {date.fromisoformat(source[8:] + "-01") for source in row.get("sources", [])
              if re.fullmatch(r"archive-20\d\d-(?:0[1-9]|1[0-2])", source)}
    return (sum(day - timedelta(days=28) <= month < day for month in months),
            sum(day <= month < day + timedelta(days=28) for month in months))


def render(rows: list[RuleLine], ledger: dict, overrides: dict, sessions: list, hits: dict,
           first_month: str, last_month: str) -> str:
    lines = ["# Global CLAUDE.md rule history", "",
             "Before/after around the date each CLAUDE.md line was added; many changes overlap, so this is a hint, not proof.",
             "", "Detector rates are hit sessions per 100 main sessions in each 28-day window. After starts on the commit date.",
             "Citation proxy counts archive month tags whose first day falls in each window; it is not a session rate.",
             "Model mix is the top assistant model by message share in each window. Git dates are commit dates.", "",
             "| Date | Commit | Added line | Match | Before | After | Verdict | Confounds |",
             "|---|---|---|---|---:|---:|---|---|"]
    for row in rows:
        slug, kind = map_line(row.text, ledger, overrides)
        nearby = sum(other is not row and abs((other.day - row.day).days) <= 7 for other in rows)
        if kind == "detector":
            value = measure_detector(row.day, sessions, hits.get(slug, set()))
            before = f"{100*value['before'][0]/value['before'][1]:.2f} ({value['before'][0]}/{value['before'][1]})" if value['before'][1] else "— (0/0)"
            after = f"{100*value['after'][0]/value['after'][1]:.2f} ({value['after'][0]}/{value['after'][1]})" if value['after'][1] else "— (0/0)"
            verdict_text = value["verdict"]
            mix = f"{value['before_mix']} → {value['after_mix']}"
        elif kind == "lesson":
            b, a = citation_proxy(row.day, ledger[slug])
            before, after, verdict_text = f"{b} month(s)", f"{a} month(s)", "proxy only"
            mix = measure_detector(row.day, sessions, set())
            mix = f"{mix['before_mix']} → {mix['after_mix']}"
        else:
            before = after = "—"
            verdict_text = "too little data (< 5 before-hits)"
            mix = measure_detector(row.day, sessions, set())
            mix = f"{mix['before_mix']} → {mix['after_mix']}"
        safe = redact_prompt(row.text, limit=100, emails=True)
        safe = re.sub(r"(?<!\w)(?:~?/[^\s`;,)]*|[A-Za-z]:\\[^\s`;,)]*)", "[path]", safe)
        safe = re.sub(r"\b(?:\d{1,3}\.){3}\d{1,3}\b", "[address]", safe)
        safe = re.sub(r"(?i)\b(?:user|macuser)\b", "[user]", safe)
        short = safe[:100].replace("|", "\\|")
        lines.append(f"| {row.day} | `{row.commit}` | {short} | {slug} | {before} | {after} | {verdict_text} | top model {mix}; other lines ±7d: {nearby} |")
    lines += ["", "## Monthly signature rates", "", "Rates are hit sessions per 100 main sessions across all roots; UUIDs are deduplicated.", "",
              "| Month | Main sessions | " + " | ".join(sorted(hits)) + " |",
              "|---|---:|" + "|".join("---:" for _ in hits) + "|"]
    month = date.fromisoformat(first_month + "-01")
    last = date.fromisoformat(last_month + "-01")
    while month <= last:
        key = month.isoformat()[:7]
        subset = {s.session_id: s for s in sessions if not is_private_session(s) and s.timestamp[:7] == key}
        n = len(subset)
        cells = [f"{100*sum(sid in hits[slug] for sid in subset)/n:.2f}" if n else "—" for slug in sorted(hits)]
        lines.append(f"| {key} | {n} | " + " | ".join(cells) + " |")
        month = date(month.year + (month.month == 12), month.month % 12 + 1, 1)
    return "\n".join(lines) + "\n"
