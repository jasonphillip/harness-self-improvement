"""trace_analytics.model — the ONE shape every reader must produce (2026-08-22).

A reader is a module exposing:
    iter_sessions(root: str, since: datetime | None = None, state: dict | None = None) -> Iterator[SessionRecord]
It yields one SessionRecord per session (or per session file), newest-first not required.
Readers never copy tool OUTPUT into the record (only names, counts, error flags, and a redacted,
truncated first user prompt). `state` is a mutable dict the CLI persists between runs
(e.g. {"<path>": mtime}) so readers can skip unchanged files.
"""
from __future__ import annotations
from dataclasses import dataclass, field, asdict
from datetime import datetime
from typing import Optional

HARNESSES = ("claude", "codex", "opencode", "dsh")

@dataclass
class ToolCall:
    name: str
    args_hash: str          # sha1 of canonical JSON args (or "" if none) — for repeat detection
    turn: int               # 1-based index of the user turn this call belongs to
    ok: Optional[bool] = None   # False if the tool result was an error; None if unknown
    ts: Optional[str] = None    # ISO timestamp if known
    result_sig: Optional[str] = None  # bounded fingerprint; never stores result text
    is_error_result: bool = False      # raw result marker for immediate-retry detection

@dataclass
class SessionRecord:
    harness: str                       # one of HARNESSES
    session_id: str
    path: str                          # trace file/db pointer (for humans; never copied)
    project: str = ""                  # cwd / project / world
    started: Optional[str] = None      # ISO
    ended: Optional[str] = None        # ISO
    wall_s: Optional[float] = None
    turns: int = 0                     # user prompts (human or driver), excluding tool results
    assistant_msgs: int = 0
    steps: int = 0                     # assistant messages + tool calls (a "step" = one model action)
    tool_calls: list[ToolCall] = field(default_factory=list)
    tool_errors: int = 0
    max_input_tokens: Optional[int] = None    # peak prompt/context size seen (Claude usage, dsh token-meter…)
    total_output_tokens: Optional[int] = None
    first_prompt: str = ""             # redacted + truncated (<=500 chars)
    subagent: bool = False             # sub-agent / child session (Claude subagents, dsh delegation)
    extra: dict = field(default_factory=dict)   # reader-specific, small, no payloads

    # ---- derived (filled by core.analyze, not by readers) ----
    tool_calls_by_name: dict = field(default_factory=dict)
    repeated_identical: int = 0        # max count of the same (name,args_hash) in the session
    longest_turn_steps: int = 0
    flags: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        d = asdict(self); d["tool_calls"] = len(self.tool_calls); return d
