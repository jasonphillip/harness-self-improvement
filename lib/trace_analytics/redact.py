"""trace_analytics.redact — secret redaction for prompts that land in reports.

Reuses the ingest-claude-history pattern set (skills/ingest-claude-history/config/redact_patterns.yml)
when it is importable/readable, and always adds a generic layer (sk-…, ghp_…, AKIA…, xox…, bearer
tokens, *_API_KEY=…, optional emails). Markers stay searchable: `<REDACTED:kind>`.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Iterable

_HERE = Path(__file__).resolve()
_REPO = _HERE.parents[2]
_INGEST_PATTERNS = _REPO / "skills" / "ingest-claude-history" / "config" / "redact_patterns.yml"

# (name, compiled regex, replacement). Generic layer — applied after the ingest rules.
_GENERIC: list[tuple[str, re.Pattern, str]] = [
    ("env_api_key_assignment",
     re.compile(r'\b([A-Z][A-Z0-9_]*?(?:_API_KEY|_TOKEN|_SECRET|_PASSWORD|_PAT))[=:][\s"\']*[^\s"\']+'),
     r"\1=<REDACTED:env_secret>"),
    ("anthropic_key_bare", re.compile(r"sk-ant-[A-Za-z0-9_-]{20,}"), "<REDACTED:anthropic_key>"),
    ("openai_key_bare", re.compile(r"sk-(?:proj-|svcacct-)?[A-Za-z0-9_-]{20,}"), "<REDACTED:openai_key>"),
    ("github_pat", re.compile(r"gh[pousr]_[A-Za-z0-9]{30,}"), "<REDACTED:github_token>"),
    ("github_fine_grained", re.compile(r"github_pat_[A-Za-z0-9_]{30,}"), "<REDACTED:github_token>"),
    ("aws_access_key_id", re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"), "<REDACTED:aws_key>"),
    ("slack_token", re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}"), "<REDACTED:slack_token>"),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_-]{30,}"), "<REDACTED:google_key>"),
    ("bearer_token", re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._~+/=-]{16,}"), r"\1 <REDACTED:bearer>"),
    ("jwt", re.compile(r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"), "<REDACTED:jwt>"),
    ("private_key_block",
     re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]+?-----END [A-Z ]*PRIVATE KEY-----"),
     "<REDACTED:private_key_block>"),
    ("hf_token", re.compile(r"\bhf_[A-Za-z0-9]{30,}"), "<REDACTED:hf_token>"),
    ("tavily_exa_like", re.compile(r"\b(?:tvly|exa)-[A-Za-z0-9_-]{20,}"), "<REDACTED:api_key>"),
]
_EMAIL = ("email", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"), "<REDACTED:email>")

_ingest_rules: list[tuple[str, re.Pattern, str]] | None = None


def _load_ingest_rules() -> list[tuple[str, re.Pattern, str]]:
    """Load the ingest-claude-history YAML rule set; empty list if unavailable (yaml missing, file gone)."""
    global _ingest_rules
    if _ingest_rules is not None:
        return _ingest_rules
    rules: list[tuple[str, re.Pattern, str]] = []
    try:
        import yaml  # type: ignore
        raw = yaml.safe_load(_INGEST_PATTERNS.read_text())
        for entry in raw.get("patterns", []):
            rules.append((entry["name"], re.compile(entry["regex"]), entry["replacement"]))
    except Exception:
        rules = []
    _ingest_rules = rules
    return rules


def rules(emails: bool = False) -> list[tuple[str, re.Pattern, str]]:
    out = list(_load_ingest_rules()) + list(_GENERIC)
    if emails:
        out.append(_EMAIL)
    return out


def redact(text: str, emails: bool = False, counts: dict | None = None) -> str:
    """Replace secrets in `text` with searchable markers. Never raises on odd input."""
    if not text:
        return ""
    if not isinstance(text, str):
        text = str(text)
    out = text
    for name, rx, repl in rules(emails=emails):
        if counts is None:
            out = rx.sub(repl, out)
        else:
            out, n = rx.subn(repl, out)
            if n:
                counts[name] = counts.get(name, 0) + n
    return out


def redact_prompt(text: str, limit: int = 500, emails: bool = False) -> str:
    """Redact, collapse whitespace, and truncate (<= limit chars) — the only prompt form reports carry."""
    t = redact(text or "", emails=emails)
    t = re.sub(r"\s+", " ", t).strip()
    if len(t) > limit:
        t = t[: limit - 1].rstrip() + "…"
    return t


def redact_many(texts: Iterable[str], **kw) -> list[str]:
    return [redact(t, **kw) for t in texts]
