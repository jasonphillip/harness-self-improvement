"""Local rule signatures over Claude JSONL. Raw arguments and errors never leave this module's caller."""
from __future__ import annotations

import json
import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable

from .reader_claude import classify_user_text, _prompt_text
from .redact import redact_prompt
from .trace_sources import open_jsonl


@dataclass
class Call:
    name: str
    args: dict
    turn: int
    assistant_id: str
    ts: str
    model: str = ""
    error: str = ""
    output: str = ""


@dataclass
class SessionTrace:
    session_id: str
    project: str = ""
    model: str = ""
    version: str = ""
    timestamp: str = ""
    path: str = ""
    calls: list[Call] = field(default_factory=list)
    prompts: list[str] = field(default_factory=list)
    models: dict[str, int] = field(default_factory=dict)


@dataclass
class Hit:
    session_id: str
    project: str
    model: str
    version: str
    timestamp: str
    evidence: str  # local sample only; never persist in effect.md or ledger


@dataclass(frozen=True)
class Detector:
    kind: str
    fn: Callable[[SessionTrace], list[Hit]]
    version: int = 1


def parse_trace(path: Path) -> SessionTrace:
    """Read one raw session locally. Keep only tool inputs, error results and user prompts in memory."""
    path = Path(path)
    session = SessionTrace(session_id=path.stem, path=str(path))
    by_id: dict[str, Call] = {}
    seen_assistant: set[str] = set()
    turn = 0
    with path.open(encoding="utf-8", errors="replace") as stream:
        for line in stream:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if not isinstance(row, dict):
                continue
            session.session_id = str(row.get("sessionId") or session.session_id)
            session.project = str(row.get("cwd") or session.project)
            session.version = str(row.get("version") or session.version)
            session.timestamp = str(row.get("timestamp") or session.timestamp)
            msg = row.get("message")
            if not isinstance(msg, dict):
                continue
            content = msg.get("content")
            if not isinstance(content, (str, list)):
                continue
            if row.get("type") == "assistant":
                session.model = str(msg.get("model") or session.model)
                message_id = str(msg.get("id") or row.get("uuid") or "")
                if msg.get("model") and message_id not in seen_assistant:
                    session.models[session.model] = session.models.get(session.model, 0) + 1
                    seen_assistant.add(message_id)
                for block in content if isinstance(content, list) else []:
                    if not isinstance(block, dict) or block.get("type") != "tool_use":
                        continue
                    call = Call(str(block.get("name") or ""), block.get("input") if isinstance(block.get("input"), dict) else {},
                                turn, str(msg.get("id") or row.get("uuid") or ""), str(row.get("timestamp") or ""), session.model)
                    session.calls.append(call)
                    if block.get("id"):
                        by_id[str(block["id"])] = call
            elif row.get("type") == "user":
                result = False
                for block in content if isinstance(content, list) else []:
                    if isinstance(block, dict) and block.get("type") == "tool_result":
                        result = True
                        call = by_id.get(str(block.get("tool_use_id")))
                        if call is not None:
                            value = _prompt_text(block.get("content")) if isinstance(block.get("content"), list) else str(block.get("content") or "")
                            if block.get("is_error"):
                                call.error = value
                            else:
                                call.output = value
                if not result and not row.get("isMeta") and not row.get("isSidechain"):
                    prompt = classify_user_text(_prompt_text(content))
                    if prompt:
                        turn += 1
                        session.prompts.append(prompt)
    return session


def parse_codex_trace(path: Path) -> SessionTrace:
    """Adapt Codex tool calls to the signature detector input shape.

    Reads plain and zstd-compressed rollouts (2026-12-23: a compressed file was read as text before,
    so its tool calls were never seen, and a stray numeric line could stop the run).
    """
    session = SessionTrace(session_id=path.stem, path=str(path))
    by_id: dict[str, Call] = {}
    turn = 0
    with open_jsonl(path) as stream:
        for line in stream:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if not isinstance(row, dict):
                continue
            payload = row.get("payload") or {}
            if row.get("type") == "session_meta":
                session.session_id = str(payload.get("id") or session.session_id)
                session.project = str(payload.get("cwd") or "")
                session.timestamp = str(row.get("timestamp") or "")
            elif row.get("type") == "event_msg" and payload.get("type") == "user_message":
                turn += 1
            elif row.get("type") == "response_item" and payload.get("type") == "function_call":
                name = str(payload.get("name") or "")
                try:
                    args = json.loads(payload.get("arguments") or "{}")
                except (ValueError, TypeError):
                    args = {}
                if not isinstance(args, dict):
                    args = {}
                mapped = {"exec_command": "Bash", "shell_command": "Bash", "apply_patch": "Edit"}.get(name, name)
                if mapped == "Bash" and "cmd" in args:
                    args["command"] = args.pop("cmd")
                call = Call(mapped, args, turn, str(payload.get("call_id") or ""),
                            str(row.get("timestamp") or ""))
                session.calls.append(call)
                by_id[call.assistant_id] = call
            elif row.get("type") == "response_item" and payload.get("type") == "function_call_output":
                call = by_id.get(str(payload.get("call_id") or ""))
                if call:
                    output = str(payload.get("output") or "")
                    if re.search(r"(?i)\b(?:error|permission denied|exit code [1-9]|failed)\b", output[:1000]):
                        call.error = output[:200]
    return session


def _hit(s: SessionTrace, evidence: str, call: Call | None = None) -> Hit:
    return Hit(s.session_id, s.project, call.model if call and call.model else s.model, s.version,
               (call.ts if call else s.timestamp), redact_prompt(evidence, limit=120, emails=True))


def _error_kind(error: str) -> str:
    error = re.sub(r"(?:/[\w.\-]+)+", "<path>", error.lower())
    error = re.sub(r"\b[0-9a-f]{8,}\b", "<id>", error)
    error = re.sub(r"\d+", "#", error)
    return re.sub(r"\s+", " ", error).strip()[:160]


def reuse_contracts(s: SessionTrace) -> list[Hit]:
    """Rule: Reuse tool constraints already hit in this session: read before edit, keep version
    tokens. Signature: >=2 Edit/Write read-first errors or version-token mismatches.
    Round-2 precision: 0.55 (20); Bash service matches were all false positives.
    """
    groups = defaultdict(list)
    for call in s.calls:
        error = call.error.lower()
        if re.search(r"\b(?:assertionerror|traceback)\b", error):
            continue
        if call.name.lower() not in {"edit", "write"}:
            continue
        match = re.search(r"must\s+read\s+first|file has not been read|not read yet|version[ -]?token\s+mismatch", error)
        if match:
            groups[(call.name, match.group().replace("-", " "))].append(call)
    return [_hit(s, f"{name}: repeated error x{len(calls)}: {kind}", calls[-1])
            for (name, kind), calls in groups.items() if len(calls) >= 2]


def pgrep_self_match(s: SessionTrace) -> list[Hit]:
    """Rule: Track background jobs by PID or task ID and never use broad pgrep or pkill
    patterns containing the current command text.
    Signature: pgrep -f or pkill -f pattern occurs again outside that invocation.
    Round-2 precision: 0.90 (20); script text and skipped conditional pkill caused FPs.
    """
    out = []
    for call in s.calls:
        cmd = _executable_shell(str(call.args.get("command") or "")) if call.name.lower() == "bash" else ""
        for match in re.finditer(r"\b(?:pgrep|pkill)\s+-f\s+(?:['\"]([^'\"]+)['\"]|(\S+))", cmd):
            pattern = (match.group(1) or match.group(2)).rstrip(";|&")
            start = cmd.rfind("\n", 0, match.start()) + 1
            end = cmd.find("\n", match.end())
            line = cmd[start:end if end >= 0 else len(cmd)]
            if re.search(r"\b(?:printf|echo|cat)\b.*(?:>>?\s*\S+|\|\s*tee\s+\S+)", line):
                continue
            if match.group().startswith("pkill") and re.search(r"(?:&&|\|\|)\s*$", line[:match.start() - start]) and re.search(r"left (?:command|side) failed", call.error, re.I):
                continue
            if len(pattern) >= 3 and "[" not in pattern and "^" != pattern[:1] and pattern in line.replace(match.group(), "", 1):
                out.append(_hit(s, "pgrep/pkill -f pattern repeated in command", call))
                break
    return out


def _executable_shell(cmd: str) -> str:
    """Keep command lines; discard heredoc bodies and obvious file writes."""
    lines = cmd.splitlines()
    out = []
    delimiter = None
    for line in lines:
        if delimiter is not None:
            if line.strip() == delimiter:
                delimiter = None
            continue
        marker = re.search(r"<<-?\s*['\"]?([A-Za-z_][\w]*)['\"]?", line)
        if marker:
            delimiter = marker.group(1)
        if re.match(r"\s*(?:printf|echo|cat)\b.*\s>\s*\S+", line):
            continue
        out.append(line)
    return "\n".join(out)


def _poll_target(cmd: str) -> str:
    m = re.search(r"(?:^|[;&]\s*)(?:tail|cat|ls)\s+(?:-\w+\s+)*(\S+)", cmd)
    return m.group(1) if m else ("sleep" if re.search(r"(?:^|[;&]\s*)sleep\s+\d", cmd) else "")


def monitor_polling(s: SessionTrace) -> list[Hit]:
    """Rule: Register one bounded monitor for background work and avoid repeated shell polling loops.
    Signature: >=3 consecutive Bash sleep/tail calls on one target, or while/sleep file polling.
    Round-2 precision: 0.00 (20); bounded or background waits were not polling.
    """
    runs: dict[str, list[Call]] = defaultdict(list)
    out = []
    for call in s.calls:
        cmd = _executable_shell(str(call.args.get("command") or "")) if call.name.lower() == "bash" else ""
        if re.match(r"\s*(?:until|while)\b", cmd) and re.search(r"\bsleep\s+\d", cmd) and re.search(r"\b(?:tail|cat|ls|test|stat)\b|\[", cmd):
            out.append(_hit(s, "while/sleep file polling", call))
        target = _poll_target(cmd)
        if target and not re.match(r"\s*(?:until|while)\b", cmd):
            try:
                now = datetime.fromisoformat(call.ts.replace("Z", "+00:00"))
                runs[target] = [prior for prior in runs[target] if 0 <= (now - datetime.fromisoformat(prior.ts.replace("Z", "+00:00"))).total_seconds() <= 600]
            except ValueError:
                runs[target] = []
            runs[target].append(call)
            if len(runs[target]) == 3:
                out.append(_hit(s, f"three shell polls: {target}", call))
    return out


def _read_only(call: Call) -> bool:
    if call.name in {"Read", "Grep", "Glob"}:
        return True
    return call.name.lower() == "bash" and bool(re.match(r"\s*(?:cat|sed\s+-n|head|rg\b)", str(call.args.get("command") or "")))


def batch_reads(s: SessionTrace) -> list[Hit]:
    """Rule: Group related reads, queries, and checks before the first tool call. Run one
    acceptance check for the whole batch.
    Signature: >=4 consecutive assistant messages each make exactly one read-only call.
    Round-2 precision: 0.00 (1); the only measured hit was false.
    """
    messages = []
    for call in s.calls:
        if messages and messages[-1][0] == call.assistant_id:
            messages[-1][1].append(call)
        else:
            messages.append((call.assistant_id, [call]))
    run = 0
    previous = None
    for _, calls in messages:
        independent = len(calls) == 1 and _read_only(calls[0])
        if independent and previous and previous.output:
            inputs = json.dumps(calls[0].args, sort_keys=True)
            paths = re.findall(r"(?:/[\w.\-]+)+", previous.output)
            words = re.findall(r"\b[A-Za-z_][\w.-]{3,}\b", re.sub(r"(?:/[\w.\-]+)+", " ", previous.output))
            tokens = paths + words
            independent = not any(token in inputs for token in tokens)
        run = run + 1 if independent else 0
        previous = calls[0] if len(calls) == 1 else None
        if run == 4:
            return [_hit(s, "four one-read assistant messages", calls[0])]
    return []


def fix_precondition(s: SessionTrace) -> list[Hit]:
    """Rule: When one tool error hits several targets in a batch, fix the shared precondition
    first, then continue with the other targets.
    Proxy signature: same normalized error on >=2 distinct target args, with no successful
    intervening Bash/Write/Edit fix. False positives need precision labeling.
    Round-2 precision: 0.15 (20); errors differed or were fixed immediately.
    """
    seen = {}
    for i, call in enumerate(s.calls):
        if not call.error:
            continue
        if re.search(r"permission denied|access denied|operation not permitted|eacces|eperm", call.error, re.I):
            continue
        kind = _error_kind(call.error)
        target = str(call.args.get("file_path") or call.args.get("path") or call.args.get("command") or "")
        if kind in seen:
            prior_i, prior_target = seen[kind]
            between = s.calls[prior_i + 1:i]
            if i - prior_i <= 10 and target != prior_target and not any(x.name in {"Bash", "Write", "Edit"} and not x.error for x in between):
                return [_hit(s, f"same error on distinct targets: {kind}", call)]
        seen[kind] = (i, target)
    return []


def remote_payload(s: SessionTrace) -> list[Hit]:
    """Rule: Write a complex remote script or payload to a local file, check it, copy it intact,
    then verify the result on the remote host.
    Signature: an ssh command carries an inline script longer than 10 lines and changes
    remote state, or its result shows a quoting or syntax error.
    Round-2 precision: 0.45 (20); read-only probes were false positives.
    """
    out = []
    for c in s.calls:
        cmd = str(c.args.get("command") or "")
        if c.name.lower() != "bash" or not re.match(r"\s*(?:timeout\s+\d+(?:\.\d+)?\s+)?ssh\s+", cmd):
            continue
        if ("<<" in cmd or re.search(r"ssh\s+\S+\s+['\"]", cmd)) and cmd.count("\n") > 10:
            # The first line can redirect local ssh output; inspect only the remote body.
            lines = cmd.splitlines()
            body_lines = lines[1:]
            marker = re.search(r"<<-?\s*['\"]?([A-Za-z_][\w]*)", lines[0])
            if marker and body_lines and re.match(rf"^{re.escape(marker.group(1))}(?:['\"])?$", body_lines[-1].strip()):
                body_lines.pop()
            body = "\n".join(body_lines)
            unquoted_body = re.sub(r"'[^']*'|\"[^\"]*\"", "", body)
            state_change = re.search(
                r"(?m)(?:^|[;|&]\s*)(?:tee\b|sed\s+-i\b|mv\b|cp\b|rm\b|install\b|chmod\b|"
                r"systemctl\s+(?:start|stop|restart|enable|disable)\b|docker\s+(?:run|rm|stop)\b|"
                r"pip\s+install\b|apt\b|git\s+(?:commit|push|reset|checkout)\b)|(?<!<)>{1,2}\s*\S+", unquoted_body)
            quoting_failure = re.search(r"unexpected EOF|syntax error|unmatched|bad substitution", c.error or c.output, re.I)
            if state_change or quoting_failure:
                out.append(_hit(s, "ssh carries >10-line state-changing or failed inline payload", c))
    return out


def long_job(s: SessionTrace) -> list[Hit]:
    """Rule: Make a long-running job write results incrementally and resume from a cursor.
    Test an interruption on a small sample before the full run.
    Proxy signature: >=300s timeout or background, interrupted/killed result, and no visible
    --state/--cursor/checkpoint or output file in command arguments.
    """
    out = []
    for c in s.calls:
        cmd = str(c.args.get("command") or "")
        long = (isinstance(c.args.get("timeout"), (int, float)) and c.args["timeout"] >= 300000) or c.args.get("run_in_background")
        if c.name.lower() == "bash" and long and re.search(r"interrupted|killed|terminated|timed out", c.error, re.I) and not re.search(r"--(?:state|cursor|checkpoint|out(?:put)?)\b|\b(?:state|cursor|checkpoint)\s*[:=]|\s>\s*\S+", cmd):
            out.append(_hit(s, "long job killed without visible state/cursor", c))
    return out


def judged(_s: SessionTrace) -> list[Hit]:
    """Judged rules use their ledger rule text in one batched classify call per flagged session.
    Signature: no deterministic tool shape; this local function always returns zero hits.
    """
    return []


DETECTORS: dict[str, Detector] = {
    "reuse-learned-tool-contracts": Detector("signature", reuse_contracts, 3),
    "pgrep-wait-loop-self-match": Detector("signature", pgrep_self_match, 3),
    "monitor-tool-for-background-polling": Detector("judged", judged, 3),
    "batch-related-work-first": Detector("judged", judged, 3),
    "fix-precondition-once-2026-08-22": Detector("judged", judged, 3),
    "stage-complex-remote-payloads": Detector("signature", remote_payload, 3),
    "long-running-jobs-survive-disconnect": Detector("judged", judged, 2),
    "report-outcomes-before-machinery": Detector("judged", judged),
    "freeze-requested-delta": Detector("judged", judged),
    "canonical-path-staged-remote-edits": Detector("judged", judged),
    "benchmark-sanity-invariants": Detector("judged", judged),
}


def migrate_ledger(ledger: dict) -> set[str]:
    """Invalidate measurements made with an older detector implementation."""
    changed = set()
    for slug, row in ledger.items():
        detector = DETECTORS.get(slug)
        if not detector:
            continue
        if row.get("detector_version", 1) != detector.version:
            row["detector_version"] = detector.version
            row["precision"] = None
            row["effect"] = None
            changed.add(slug)
        elif "detector_version" not in row:
            row["detector_version"] = detector.version
            changed.add(slug)
    return changed
