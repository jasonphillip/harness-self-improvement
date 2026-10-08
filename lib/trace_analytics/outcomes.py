"""Read local Stop-hook decisions for the trace analytics outcome study."""
from __future__ import annotations

import json
from pathlib import Path


DEFAULT_ROOT = Path.home() / ".local/state/claude-outcomes"

DECISION_LABELS = {
    "pass-verified": "completed-verified",
    "pass-no-verify": "completed-unverified",
    "blocked": "claimed-unverified",
}


def read_decisions(root: str | Path = DEFAULT_ROOT) -> dict[str, str]:
    """Return the final Stop decision per session in file and line order."""
    decisions: dict[str, str] = {}
    for path in sorted(Path(root).glob("*.jsonl")):
        with path.open(encoding="utf-8") as stream:
            for line in stream:
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue  # An active Stop hook may leave a partial final line.
                if isinstance(row, dict) and isinstance(row.get("session_id"), str) and row.get("decision") in (
                    *DECISION_LABELS, "not-a-claim", "loop-exit"
                ):
                    decisions[row["session_id"]] = row["decision"]
    return decisions
