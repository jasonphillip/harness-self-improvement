"""Local spend gate for trace classification. No transcript content enters the ledger."""
from __future__ import annotations

import json
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

# Owner decision 2026-10-07: $5/day and $20/week outer ceilings; lower pipeline caps.
CAPS = {"weekly_run": 1.0, "backfill_run": 3.0, "rolling_day": 2.0, "rolling_week": 8.0}
LEDGER = Path.home() / ".local/state/trace-spend.jsonl"


class SpendCapReached(RuntimeError):
    pass


def usage_total() -> dict:
    result = subprocess.run(["classify", "usage", "--json"], capture_output=True, text=True, check=True)
    return json.loads(result.stdout)


def _rows(path: Path):
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            row = json.loads(line)
            ts = datetime.fromisoformat(row["ts"].replace("Z", "+00:00"))
            yield ts, max(0.0, float(row["delta"]))
        except (ValueError, KeyError, TypeError):
            continue


def check(run_cap_usd: float, *, usage_fn=usage_total, ledger_path=LEDGER, now=None) -> dict:
    """Return the pre-run usage snapshot, or refuse before sending anything."""
    now = now or datetime.now(timezone.utc)
    ledger_path = Path(ledger_path)
    day = sum(delta for ts, delta in _rows(ledger_path) if now - timedelta(days=1) <= ts <= now)
    week = sum(delta for ts, delta in _rows(ledger_path) if now - timedelta(days=7) <= ts <= now)
    if not 0 < run_cap_usd <= CAPS["backfill_run"] or day >= CAPS["rolling_day"] or week >= CAPS["rolling_week"]:
        message = (f"TRACE SPEND CAP REACHED: day=${day:.4f}/{CAPS['rolling_day']:.2f} "
                   f"week=${week:.4f}/{CAPS['rolling_week']:.2f} run_cap=${run_cap_usd:.2f}")
        print(message)
        raise SpendCapReached(message)
    return usage_fn()


def record(job: str, before: dict, after: dict, *, ledger_path=LEDGER, now=None) -> dict:
    now = now or datetime.now(timezone.utc)
    start, end = float(before["usd"]), float(after["usd"])
    row = {"ts": now.isoformat(), "job": job, "usd_before": start, "usd_after": end,
           "delta": round(max(0.0, end - start), 6)}
    ledger_path = Path(ledger_path)
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    with ledger_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, separators=(",", ":")) + "\n")
    return row
