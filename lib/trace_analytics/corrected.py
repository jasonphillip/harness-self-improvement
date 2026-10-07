"""Bounded correction judge and offline calibration plumbing."""
from __future__ import annotations

import json
import subprocess
import tempfile
from pathlib import Path

from . import spend_guard
from .reader_claude import collect_correction_hits

THRESHOLD = Path.home() / ".trace_state/trace-corrected-threshold.json"
QUESTION = {"corrected": {"type": "noul", "instructions":
            "Is the user correcting or rejecting what the assistant just did? yes/no"}}


def eligible(record) -> bool:
    return (record.harness == "claude" and not record.subagent and
            "-home-user-projects-private-project" not in Path(record.path).parts and
            "private-project" not in record.project)


def load_threshold(path=THRESHOLD):
    try:
        value = json.loads(Path(path).read_text())["threshold"]
        return float(value) if value is not None else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def sample(records, out, *, count=30):
    rows = []
    for rec in records:
        if not eligible(rec):
            continue
        for hit in collect_correction_hits(Path(rec.path)):
            rows.append({"id": f"{rec.session_id}:{len(rows)}", "state": hit["state"][:400]})
            if len(rows) >= count:
                break
        if len(rows) >= count:
            break
    path = Path(out)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")
    return len(rows)


def judge(records, *, run_cap=1.0, runner=subprocess.run, guard=spend_guard, threshold_path=THRESHOLD):
    hits = []
    by_id = {}
    for rec in records:
        if not eligible(rec):
            continue
        rec.extra["corrected"] = 0
        rec.extra["corrected_status"] = "no-hit" if not rec.extra.get("corrected_prefilter") else "unjudged"
        if not rec.extra.get("corrected_prefilter"):
            continue
        for hit in collect_correction_hits(Path(rec.path)):
            ident = f"{rec.session_id}:{len(hits)}"
            hits.append({"id": ident, "state": hit["state"][:400]})
            by_id[ident] = rec
    if not hits:
        return 0
    before = guard.check(run_cap)
    threshold = load_threshold(threshold_path)
    with tempfile.TemporaryDirectory(prefix="trace-corrected-") as directory:
        root = Path(directory)
        items, questions, output = root / "items.jsonl", root / "q.json", root / "out.jsonl"
        items.write_text("".join(json.dumps(row) + "\n" for row in hits), encoding="utf-8")
        questions.write_text(json.dumps(QUESTION), encoding="utf-8")
        try:
            result = runner(["classify", "batch", "--data-class", "llm-history", "--in", str(items),
                             "--questions", str(questions), "--out", str(output), "--max-usd", str(run_cap)],
                            capture_output=True, text=True)
        finally:
            guard.record("trace-corrected", before, guard.usage_total())
        if result.returncode:
            raise RuntimeError(f"classify batch exit {result.returncode}")
        for line in output.read_text(encoding="utf-8").splitlines():
            row = json.loads(line)
            rec = by_id.get(str(row.get("id")))
            answer = (row.get("answers") or {}).get("corrected")
            if rec is None or not isinstance(answer, dict) or answer.get("type") != "noul":
                continue
            rec.extra["corrected_status"] = "judged" if threshold is not None else "uncalibrated"
            probability = float(answer.get("noul", 0))
            if probability >= .5 and (threshold is None or max(probability, 1 - probability) >= threshold):
                rec.extra["corrected"] += 1
    return len(hits)


def calibrate(labeled_path, *, runner=subprocess.run, guard=spend_guard, threshold_path=THRESHOLD,
              run_cap=1.0):
    """Labeled JSONL rows need id, label, state; existing answers may be supplied."""
    labeled_path = Path(labeled_path)
    rows = [json.loads(line) for line in labeled_path.read_text().splitlines() if line.strip()]
    with tempfile.TemporaryDirectory(prefix="trace-calibrate-") as directory:
        root = Path(directory)
        labels, results = root / "labels.jsonl", root / "results.jsonl"
        labels.write_text("".join(json.dumps({"id": r["id"], "label": r["label"]}) + "\n" for r in rows))
        if all("answers" in r for r in rows):
            results.write_text("".join(json.dumps({"id": r["id"], "answers": r["answers"]}) + "\n" for r in rows))
        else:
            items, questions = root / "items.jsonl", root / "q.json"
            items.write_text("".join(json.dumps({"id": r["id"], "state": str(r["state"])[:400]}) + "\n" for r in rows))
            questions.write_text(json.dumps(QUESTION))
            before = guard.check(run_cap)
            try:
                batch = runner(["classify", "batch", "--data-class", "llm-history", "--in", str(items),
                                "--questions", str(questions), "--out", str(results), "--max-usd", str(run_cap)],
                               capture_output=True, text=True)
            finally:
                guard.record("trace-corrected-calibration", before, guard.usage_total())
            if batch.returncode:
                raise RuntimeError(f"classify batch exit {batch.returncode}")
        proc = runner(["classify", "calibrate", "--results", str(results), "--labels", str(labels),
                       "--question", "corrected", "--json"], capture_output=True, text=True)
        if proc.returncode:
            raise RuntimeError(f"classify calibrate exit {proc.returncode}")
        result = json.loads(proc.stdout)
        answers_by_id = {str(r["id"]): r.get("answers", {}) for r in
                         (json.loads(line) for line in results.read_text().splitlines() if line.strip())}
    tp = fp = fn = 0
    threshold = result.get("threshold")
    for row in rows:
        answer = answers_by_id.get(str(row["id"]), {}).get("corrected")
        if not isinstance(answer, dict):
            continue
        p = float(answer["noul"])
        predicted = p >= .5 and (threshold is None or max(p, 1 - p) >= threshold)
        actual = str(row["label"]).lower() in {"yes", "true", "1"}
        tp += predicted and actual
        fp += predicted and not actual
        fn += not predicted and actual
    result.update(precision=tp / (tp + fp) if tp + fp else None,
                  recall=tp / (tp + fn) if tp + fn else None)
    path = Path(threshold_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"threshold": threshold, "n": len(rows),
                                "precision": result["precision"], "recall": result["recall"]}) + "\n")
    return result
