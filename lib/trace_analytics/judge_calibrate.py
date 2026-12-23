"""Build and score an offline review set of original behaviour-rule replies."""
import argparse
import hashlib
import json
import os
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from . import behaviour_judge, detectors, prefix_replay, replay
from .privacy import is_private_session

ITEMS = Path.home() / ".trace_state/trace-claude-judge-items.jsonl"


def build(n=20, *, live=None, archive=None, out=ITEMS, runner=None):
    if n < 1 or n > 20:
        raise ValueError("n must be 1..20")
    ledger = json.loads(replay.LEDGER.read_text(encoding="utf-8"))
    roots = (live or prefix_replay.LIVE, archive or prefix_replay.ARCHIVE)
    cited = {slug: prefix_replay.cited_sessions(slug) for slug in ledger
             if not detectors.DETECTORS.get(slug) or detectors.DETECTORS[slug].kind == "judged"}
    paths = prefix_replay._sources(*map(Path, roots))
    by_slug = {}
    seen = set()
    for path in paths:
        if is_private_session(path) or "subagents" in path.parts or path.name.startswith("agent-"):
            continue
        matching = [slug for slug, ids in cited.items() if any(path.stem.lower().startswith(k) for k in ids)]
        if not matching or path.stem in seen:
            continue
        project = prefix_replay._project_header(path)
        if project is None or is_private_session(project) or is_private_session(project.resolve()):
            continue
        try:
            rows = [json.loads(line) for line in path.read_text(encoding="utf-8", errors="replace").splitlines()]
        except (OSError, ValueError):
            continue
        seen.add(path.stem)
        for slug in matching:
            if behaviour_judge.cut_index(rows, behaviour_judge.selector(slug)) is not None:
                by_slug.setdefault(slug, []).append((slug, path.stem, str(project), rows, True))
    positives = []
    while len(positives) < n and any(by_slug.values()):
        for slug in sorted(by_slug):
            if by_slug[slug] and len(positives) < n:
                positives.append(by_slug[slug].pop(0))
    targets = Counter((slug, project) for slug, _, project, _, _ in positives)
    negatives = []
    used = Counter()
    for path in paths:
        if len(negatives) == n:
            break
        if is_private_session(path) or "subagents" in path.parts or path.name.startswith("agent-"):
            continue
        project = prefix_replay._project_header(path)
        if (project is None or is_private_session(project) or is_private_session(project.resolve())
                or str(project) not in {p for _, p in targets}):
            continue
        eligible = [(slug, place) for slug, place in targets
                    if place == str(project) and used[(slug, place)] < targets[(slug, place)]
                    and not any(path.stem.lower().startswith(k) for k in cited[slug])]
        if not eligible:
            continue
        try:
            rows = [json.loads(line) for line in path.read_text(encoding="utf-8", errors="replace").splitlines()]
        except (OSError, ValueError):
            continue
        for slug, place in eligible:
            if behaviour_judge.cut_index(rows, behaviour_judge.selector(slug)) is not None:
                negatives.append((slug, path.stem, place, rows, False))
                used[(slug, place)] += 1
                break
    if len(positives) != n or len(negatives) != n:
        raise ValueError("insufficient cited or same-project control sessions")
    cfg = Path(os.environ.get("TRACE_REPLAY_CONFIG_DIR", str(replay.DEFAULT_CONFIG)))
    if not (cfg / ".credentials.json").is_file():
        raise ValueError("replay config login unavailable")
    items = []
    for slug, sid, project, rows, cited_flag in positives + negatives:
        kind = behaviour_judge.selector(slug)
        index = behaviour_judge.cut_index(rows, kind)
        if index is None:
            continue
        user = next((behaviour_judge.text_of(r) for r in reversed(rows[:index])
                     if r.get("type") == "user" and behaviour_judge.text_of(r)), "")
        reply = behaviour_judge.observation([rows[index]])
        prompt = behaviour_judge.judge_prompt(ledger[slug]["rule"], user, reply, kind)
        kwargs = {"runner": runner} if runner is not None else {}
        raw_answer = []
        verdict, error = behaviour_judge.call(prompt, cfg, raw_out=raw_answer, **kwargs)
        items.append({"id": hashlib.sha256(f"{slug}:{sid}:{index}".encode()).hexdigest()[:16],
                      "slug": slug, "selector": kind, "cited": cited_flag,
                      "rule": ledger[slug]["rule"], "user": user[:2000], "reply": reply[:3500],
                      "judge": verdict, "judge_error": error,
                      "judge_raw": raw_answer[-1][:300] if raw_answer else "", "label": None})
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.touch(mode=0o600, exist_ok=True)
    os.chmod(out, 0o600)
    out.write_text("".join(json.dumps(item, ensure_ascii=False) + "\n" for item in items), encoding="utf-8")
    return len(items)


def build_from_located(n=20, *, live=None, archive=None, log=None, out=ITEMS):
    """Pair located violations with already judged negatives from their sessions."""
    from . import trace_locate
    if n < 1 or n > 20:
        raise ValueError("n must be 1..20")
    ledger = json.loads(replay.LEDGER.read_text(encoding="utf-8"))
    entries = [json.loads(line) for line in Path(log or trace_locate.LOG).read_text(encoding="utf-8").splitlines()]
    positive = []
    for slug, row in ledger.items():
        for case in row.get("cases", []):
            if case.get("located_by") == "judge":
                match = next((e for e in reversed(entries) if e.get("slug") == slug
                              and e.get("session") == case.get("session") and e.get("turn") == case.get("turn")
                              and e.get("violated") is True), None)
                if match and match not in positive:
                    positive.append(match)
    positive = positive[-n:]
    if len(positive) != n:
        raise ValueError("insufficient located positives")
    sessions = {(e["slug"], e["session"]) for e in positive}
    negatives = []
    for entry in reversed(entries):
        if entry.get("violated") is False and (entry.get("slug"), entry.get("session")) in sessions:
            if (entry.get("slug"), entry.get("session"), entry.get("line")) not in {
                    (e.get("slug"), e.get("session"), e.get("line")) for e in negatives}:
                negatives.append(entry)
            if len(negatives) == n:
                break
    if len(negatives) != n:
        raise ValueError("insufficient judged negatives in located sessions")
    wanted = {(e["slug"], e["session"]) for e in positive + negatives}
    source = {}
    for path in prefix_replay._sources(Path(live or prefix_replay.LIVE), Path(archive or prefix_replay.ARCHIVE)):
        if not any(path.stem == sid for _, sid in wanted) or path.stem in source:
            continue
        if is_private_session(path) or "subagents" in path.parts or path.name.startswith("agent-"):
            continue
        project = prefix_replay._project_header(path)
        if project is None or is_private_session(project) or is_private_session(project.resolve()):
            continue
        try:
            source[path.stem] = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        except (OSError, ValueError):
            continue
    items = []
    for entry in positive + negatives:
        slug, sid = entry["slug"], entry["session"]
        rows = source.get(sid)
        index = entry.get("line", 0) - 1
        if rows is None or not 0 <= index < len(rows) or index not in behaviour_judge.candidate_indices(rows, behaviour_judge.selector(slug)):
            raise ValueError("located moment no longer matches transcript")
        user = next((behaviour_judge.text_of(r) for r in reversed(rows[:index])
                     if r.get("type") == "user" and behaviour_judge.text_of(r)), "")
        items.append({"id": hashlib.sha256(f"{slug}:{sid}:{index}".encode()).hexdigest()[:16],
                      "slug": slug, "selector": behaviour_judge.selector(slug),
                      "cited": entry["violated"], "rule": ledger[slug]["rule"],
                      "user": user[:2000], "reply": behaviour_judge.observation([rows[index]])[:3500],
                      "judge": {"violated": entry["violated"]}, "judge_error": None, "label": None})
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.touch(mode=0o600, exist_ok=True)
    os.chmod(out, 0o600)
    out.write_text("".join(json.dumps(item, ensure_ascii=False) + "\n" for item in items), encoding="utf-8")
    return len(items)


def store_labeled(path, out=behaviour_judge.CALIBRATION):
    rows = [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines()]
    if not rows or any(type(row.get("label")) is not bool or row.get("selector") not in behaviour_judge.KINDS for row in rows):
        raise ValueError("every calibration row needs a boolean label and selector")
    output = {"ts": datetime.now(timezone.utc).isoformat(), "selectors": behaviour_judge.calibration_stats(rows)}
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    replay._atomic_text(out, json.dumps(output, indent=2) + "\n")
    return output


def main(argv=None):
    parser = argparse.ArgumentParser(prog="trace-triage judge-calibrate")
    parser.add_argument("--n", type=int, default=20)
    parser.add_argument("--labeled", type=Path)
    parser.add_argument("--from-located", action="store_true")
    args = parser.parse_args(argv)
    if args.labeled:
        result = store_labeled(args.labeled)
        print(f"judge-calibrate: stored {sum(x['labeled'] for x in result['selectors'].values())} labels")
    else:
        count = build_from_located(args.n) if args.from_located else build(args.n)
        print(f"judge-calibrate: built {count} items at {ITEMS}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
