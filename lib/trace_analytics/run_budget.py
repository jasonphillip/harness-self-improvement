"""Atomic weekly cap for headless Claude runs in the trace chain."""
import fcntl
import json
import os
from datetime import datetime
from pathlib import Path

STATE = Path.home() / ".local/state/trace-run-budget.json"


def reserve(count=1, *, path=STATE, week=None):
    if not os.environ.get("TRACE_WEEKLY_BUDGET"):
        return True
    if count < 0 or count > 40:
        return False
    path = Path(os.environ.get("TRACE_RUN_BUDGET_FILE", str(path)))
    path.parent.mkdir(parents=True, exist_ok=True)
    week = week or datetime.now().strftime("%G-W%V")
    with path.open("a+", encoding="utf-8") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        stream.seek(0)
        raw = stream.read()
        try:
            state = json.loads(raw) if raw.strip() else {}
        except ValueError:
            return False
        if not isinstance(state, dict):
            return False
        used = state.get("used", 0) if state.get("week") == week else 0
        if type(used) is not int or not 0 <= used <= 40:
            return False
        if used + count > 40:
            return False
        stream.seek(0)
        stream.truncate()
        json.dump({"week": week, "used": used + count}, stream)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
        return True
