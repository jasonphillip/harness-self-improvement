"""trace_analytics — cross-harness agent-trace analytics (Claude Code, Codex, OpenCode, dsh).

Public surface: model.SessionRecord/ToolCall (frozen contract), core.analyze/summarize, redact.redact_prompt,
report.render_markdown/write_candidates/write_summary_json, reader_<format>.iter_sessions.
"""
from .model import SessionRecord, ToolCall, HARNESSES  # noqa: F401

__version__ = "0.1.0"
