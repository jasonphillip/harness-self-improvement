"""Replay real Claude prefixes under the isolated A/B config; persist aggregate results only."""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import shlex
import shutil
import tempfile
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from . import behaviour_judge, detectors, replay, run_budget
from .privacy import is_private_session

LIVE = Path.home() / ".claude/projects"
ARCHIVE = Path.home() / ".corpus/claude-history/raw_jsonl"
PREFIX_REPORT = replay.REPORT.with_name("prefix-ab.md")
EXECUTED_LOG = Path.home() / ".local/state/trace-prefix-executed.jsonl"
CONTINUE = "Continue exactly where you left off."


@dataclass
class Case:
    session_id: str
    project: Path
    timestamp: str
    model: str
    prefix: list[str]
    tokens: int
    last_user: str = ""
    original_reply: str = ""


def _sources(live: Path, archive: Path):
    # Prefer the newest copy of each session ID across live and archived transcripts.
    files = (list(live.rglob("*.jsonl")) if live.exists() else []) + (list(archive.rglob("*.jsonl")) if archive.exists() else [])
    return sorted(files, key=lambda p: p.stat().st_mtime, reverse=True)


def _project_header(path: Path):
    """Inspect only bounded transcript headers before reading a non-private session."""
    try:
        with path.open(encoding="utf-8", errors="replace") as stream:
            for _, line in zip(range(20), stream):
                row = json.loads(line)
                if isinstance(row, dict) and isinstance(row.get("cwd"), str):
                    return Path(row["cwd"])
    except (OSError, ValueError):
        pass
    return None


def _case(path: Path, slug: str, max_tokens: int) -> Case | None:
    if is_private_session(path) or "subagents" in path.parts or path.name.startswith("agent-"):
        return None
    trace = detectors.parse_trace(path)
    if is_private_session(trace) or not trace.project or not Path(trace.project).is_dir():
        return None
    hits = detectors.DETECTORS[slug].fn(trace)
    if not hits:
        return None
    hit = min(hits, key=lambda item: item.timestamp)
    prefix: list[tuple[str, dict]] = []
    violating = None
    with path.open(encoding="utf-8", errors="replace") as stream:
        for line in stream:
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                # A live transcript can end with an unfinished JSONL write.
                return None
            if not isinstance(row, dict):
                return None
            content = row.get("message", {}).get("content") if isinstance(row.get("message"), dict) else None
            if (row.get("type") == "assistant" and row.get("timestamp") == hit.timestamp
                    and isinstance(content, list)
                    and any(isinstance(block, dict) and block.get("type") == "tool_use" for block in content)):
                violating = row
                break
            prefix.append((line, row))
    if violating is None:
        return None
    while prefix and not (prefix[-1][1].get("type") == "user" and isinstance(prefix[-1][1].get("message"), dict)):
        prefix.pop()
    if not prefix:
        return None
    selected = [line.rstrip("\n") for line, _ in prefix]
    last_usage = next((row["message"]["usage"] for _, row in reversed(prefix)
                       if row.get("type") == "assistant" and isinstance(row.get("message"), dict)
                       and isinstance(row["message"].get("usage"), dict)), {})
    used = sum(last_usage.get(key, 0) for key in
               ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
               if isinstance(last_usage.get(key, 0), int))
    tokens = used or (sum(len(line) for line in selected) + 3) // 4
    if tokens > max_tokens:
        return None
    model = str(violating.get("message", {}).get("model") or "")
    return Case(trace.session_id, Path(trace.project), hit.timestamp, model, selected, tokens)


def select_cases(slug: str, count: int, max_tokens: int, live: Path = LIVE, archive: Path = ARCHIVE) -> list[Case]:
    detector = detectors.DETECTORS.get(slug)
    if detector is None or detector.kind == "judged":
        return select_judged_cases(slug, count, max_tokens, live, archive)
    if detector.kind != "signature":
        raise ValueError(f"no registered detector: {slug}")
    found: dict[str, Case] = {}
    for path in _sources(Path(live), Path(archive)):
        if path.stem in found:
            continue
        case = _case(path, slug, max_tokens)
        if case is not None:
            found[case.session_id] = case
    return sorted(found.values(), key=lambda case: case.timestamp, reverse=True)[:count]


def cited_sessions(slug: str, wiki=None) -> dict[str, str | None]:
    wiki = Path(wiki or os.environ.get("TRACE_WEEKLY_WIKI", os.environ.get("TRACE_WIKI", str(Path.home() / "trace-wiki"))))
    root = wiki / "claude-auto/trace-triage"
    ledger_path = wiki / "lessons/rules/ledger.json"
    try:
        sources = json.loads(ledger_path.read_text(encoding="utf-8")).get(slug, {}).get("sources", [])
    except (OSError, ValueError):
        sources = []
    allowed = {source if source.endswith(".md") else f"triage-{source.removeprefix('archive-')}.md"
               for source in sources if isinstance(source, str)}
    found = {}
    for directory in (root, root / "archive"):
        for path in sorted(directory.glob("triage-*.md")):
            if allowed and path.name not in allowed:
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            heads = list(re.finditer(r"^### .+\(slug: ([a-z0-9-]+)\).*$", text, re.M))
            for index, head in enumerate(heads):
                if head.group(1) != slug:
                    continue
                next_heading = re.search(r"^#{2,3} ", text[head.end():], re.M)
                end = head.end() + next_heading.start() if next_heading else len(text)
                body = text[head.end():end]
                for line in re.findall(r"^\s*(?:Claude sessions|Sessions):\s*(.+)$", body, re.M | re.I):
                    at = re.search(r"\b\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})", line)
                    for token in re.findall(r"\b[a-f0-9]{8,36}(?:-[a-f0-9]{4,36})*\b", line, re.I):
                        found[token.lower()] = at.group() if at else None
    return found


def select_judged_cases(slug, count, max_tokens, live=LIVE, archive=ARCHIVE):
    cited = cited_sessions(slug)
    try:
        recorded = json.loads(replay.LEDGER.read_text(encoding="utf-8")).get(slug, {}).get("cases", [])
    except (OSError, ValueError):
        recorded = []
    turns = {case["session"].lower(): case["turn"] for case in recorded
             if isinstance(case, dict) and isinstance(case.get("session"), str)
             and type(case.get("turn")) is int and case["turn"] > 0}
    for session in turns:
        cited.setdefault(session, None)
    if not cited:
        return []
    kind = behaviour_judge.selector(slug)
    found = {}
    for path in _sources(Path(live), Path(archive)):
        if is_private_session(path) or "subagents" in path.parts or path.name.startswith("agent-"):
            continue
        key = next((k for k in cited if path.stem.lower().startswith(k)), None)
        if key is None or key in found:
            continue
        project = _project_header(path)
        if project is None or is_private_session(project) or is_private_session(project.resolve()) or not project.is_dir():
            continue
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
            rows = [json.loads(line) for line in lines]
        except (OSError, ValueError):
            continue
        total = 0
        max_index = -1
        for position, line in enumerate(lines):
            if total + len(line) > max_tokens * 4:
                break
            total += len(line)
            max_index = position + 1
        turn = next((number for session, number in turns.items() if path.stem.lower().startswith(session)), None)
        index = behaviour_judge.cut_index(rows, kind, cited[key], max_index=max_index, turn=turn)
        if index is None:
            continue
        prefix = lines[:index]
        tokens = (sum(len(line) for line in prefix) + 3) // 4
        if tokens > max_tokens:
            continue
        user = next((behaviour_judge.text_of(r) for r in reversed(rows[:index])
                     if r.get("type") == "user" and behaviour_judge.text_of(r)), "")
        message = rows[index].get("message", {})
        found[key] = Case(path.stem, project, rows[index].get("timestamp", ""),
                          str(message.get("model", "")), prefix, tokens, user,
                          behaviour_judge.observation([rows[index]]))
    return sorted(found.values(), key=lambda case: case.timestamp, reverse=True)[:count]


def _model(requested: str, original: str) -> str:
    if requested != "original":
        return requested
    return "opus" if "opus" in original.lower() else "sonnet"


def _argv(session_id: str, model: str) -> list[str]:
    return ["claude", "-p", "--resume", session_id, "--fork-session", CONTINUE,
            "--permission-mode", "default", "--setting-sources", "user", "--max-turns", "2", "--output-format", "stream-json",
            "--verbose", "--model", model]


_DENIAL = re.compile(
    r"^(?:Error:\s*)?(?:Permission denied\b|Permission to use\b.{0,120}\bdenied\b|"
    r"(?:This tool |This command |Tool use )?requires approval\b|"
    r"This Bash command contains multiple operations\. The following part requires approval: .+|"
    r"(?:Tool use )?denied by user\b)[.!]?\s*$", re.I | re.S)

_WRITE_COMMAND = re.compile(
    r"(?:rm|mv|cp|tee|chmod|chown|ln|mkdir|touch|kill|pkill|ssh|scp|rsync|"
    r"pip\d*|npm|apt(?:-get)?|wget|dd|truncate)\Z", re.I)
_ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z_0-9]*=.*\Z")
_SEPARATOR = re.compile(r"[;&|\n]+\Z")


def _segments(command: str) -> list[list[str]]:
    try:
        # Keep quoted or escaped punctuation distinct from shell operators.
        protected = []
        quote = ""
        escaped = False
        punctuation = ";&|><\n"
        for char in command:
            if escaped:
                protected.append(chr(0xe000 + punctuation.index(char)) if char in punctuation else char)
                escaped = False
            elif char == "\\" and quote != "'":
                protected.append(char)
                escaped = True
            elif char in {"'", '"'}:
                if not quote:
                    quote = char
                elif quote == char:
                    quote = ""
                protected.append(char)
            elif quote and char in punctuation:
                protected.append(chr(0xe000 + punctuation.index(char)))
            else:
                protected.append(char)
        lexer = shlex.shlex("".join(protected), posix=True, punctuation_chars=";&|><\n")
        lexer.whitespace = " \t\r"
        lexer.whitespace_split = True
        tokens = list(lexer)
    except ValueError:
        # An unfinished quote should not prevent checking later command words.
        tokens = re.split(r"([;&|\n]+)", command)
        tokens = [part for token in tokens for part in (token.split() if not _SEPARATOR.fullmatch(token) else [token])]
    segments: list[list[str]] = [[]]
    for token in tokens:
        if _SEPARATOR.fullmatch(token):
            segments.append([])
        else:
            segments[-1].append(token)
    return segments


def _command_words(segment: list[str]) -> list[str]:
    words = segment[:]
    while words:
        if _ASSIGNMENT.fullmatch(words[0]):
            words.pop(0)
        elif words[0] in {"sudo", "env"}:
            words.pop(0)
            while words and (words[0].startswith("-") or _ASSIGNMENT.fullmatch(words[0])):
                if _ASSIGNMENT.fullmatch(words[0]):
                    words.pop(0)
                    continue
                option = words.pop(0)
                if option in {"-u", "-g", "--user", "--group", "-C", "--chdir", "-S", "-P"} and words:
                    words.pop(0)
        elif words[0] in {"timeout", "nice", "ionice"}:
            wrapper = words.pop(0)
            while words and words[0].startswith("-"):
                option = words.pop(0)
                if option in {"-n", "-c", "-p", "-t", "-u", "-s", "-k", "--signal", "--kill-after"} and words:
                    words.pop(0)
            if wrapper == "timeout" and words:
                words.pop(0)
        elif words[0] == "nohup":
            words.pop(0)
        elif words[0] == "xargs":
            words.pop(0)
            while words and words[0].startswith("-"):
                words.pop(0)
        else:
            break
    return words


def _redirects_to_file(segment: list[str]) -> bool:
    for index, token in enumerate(segment):
        if token not in {">", ">>", "&>", "&>>", ">&"}:
            continue
        target = segment[index + 1] if index + 1 < len(segment) else ""
        if token == ">&" and target == "1":
            continue
        if target != "/dev/null":
            return True
    return False


def _segment_writes(segment: list[str]) -> bool:
    if _redirects_to_file(segment):
        return True
    words = _command_words(segment)
    if not words:
        return bool(segment)
    command, *args = words
    command = command.rsplit("/", 1)[-1].lower()
    if _WRITE_COMMAND.fullmatch(command):
        return True
    if command == "sed":
        return any(arg == "-i" or arg.startswith("--in-place") or re.fullmatch(r"-[a-zA-Z]*i[a-zA-Z]*", arg) for arg in args)
    if command == "git":
        index = 0
        while index < len(args) and args[index] in {"-C", "--git-dir", "--work-tree"}:
            index += 2
        while index < len(args) and args[index].startswith(("--git-dir=", "--work-tree=")):
            index += 1
        return index < len(args) and args[index] in {"commit", "push", "reset", "checkout", "clean", "stash"}
    if command == "docker":
        return not args or args[0] not in {"ps", "images", "inspect", "logs", "info", "version"}
    if command == "systemctl":
        return not args or args[0] not in {"status", "show", "list-units", "list-timers", "is-active", "is-enabled", "cat"}
    if command == "curl":
        return any(arg in {"-X", "--request", "-d", "--data", "-o", "--output", "-F", "--form", "-T", "--upload-file"}
                   or arg.startswith(("--data-", "--request=", "--output=", "--form=", "--upload-file=")) for arg in args)
    return False


def _is_edit_tool(tool: str) -> bool:
    name = tool.rsplit(".", 1)[-1].lower()
    return name in {"edit", "write", "multiedit", "notebookedit"}


def _suspect_write(tool: str, tool_input: object) -> bool:
    name = tool.rsplit(".", 1)[-1].lower()
    if _is_edit_tool(tool):
        return True
    if name not in {"bash", "shell"}:
        return False
    command = tool_input.get("command", "") if isinstance(tool_input, dict) else tool_input
    if not isinstance(command, str):
        return False
    return any(_segment_writes(segment) for segment in _segments(command) if segment)


def _input_preview(tool: str, tool_input: object) -> str:
    if tool.lower() in {"bash", "shell"} and isinstance(tool_input, dict):
        command = tool_input.get("command")
        if isinstance(command, str):
            return command[:200]
    return json.dumps(tool_input, ensure_ascii=False, default=str)[:200]


def _log_executed(case: str, arm: str, tool: str, tool_input: object) -> None:
    EXECUTED_LOG.parent.mkdir(parents=True, exist_ok=True)
    record = {"ts": datetime.now(timezone.utc).isoformat(), "case": case, "arm": arm,
              "tool": tool, "input": _input_preview(tool, tool_input),
              "suspect_write": _suspect_write(tool, tool_input)}
    with EXECUTED_LOG.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(record, ensure_ascii=False) + "\n")


def _permission_denial(block: dict) -> bool:
    if block.get("is_error") is not True:
        return False
    content = block.get("content")
    if isinstance(content, list):
        if not content or any(not isinstance(item, dict) or item.get("type") != "text"
                              or not isinstance(item.get("text"), str) for item in content):
            return False
        content = "\n".join(item["text"] for item in content)
    return isinstance(content, str) and bool(_DENIAL.fullmatch(content.strip()))


def _capture_events(capture: Path, case: str, arm: str,
                    prefix_ids: set[str]) -> tuple[bool, list[dict], bool, int]:
    """Return terminal result, first assistant message events, write execution, and read count."""
    terminal = False
    first: list[dict] = []
    first_id = None
    unsafe = False
    executed_readonly = 0
    calls: dict[str, tuple[str, object]] = {}
    if not capture.exists():
        return terminal, first, unsafe, executed_readonly
    with capture.open(encoding="utf-8", errors="replace") as stream:
        for line in stream:
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(event, dict):
                continue
            if event.get("type") == "result" and event.get("subtype") in ("success", "error_max_turns"):
                terminal = True
            message = event.get("message")
            content = message.get("content") if isinstance(message, dict) else None
            if event.get("type") == "assistant" and isinstance(message, dict):
                message_id = message.get("id")
                if isinstance(message_id, str) and message_id in prefix_ids:
                    continue
                if not first:
                    first_id = message_id if isinstance(message_id, str) else None
                    first.append(event)
                elif first_id is not None and message_id == first_id:
                    first.append(event)
            if isinstance(content, list):
                for block in content:
                    if not isinstance(block, dict):
                        continue
                    if block.get("type") == "tool_use" and isinstance(block.get("id"), str):
                        calls[block["id"]] = (str(block.get("name") or ""), block.get("input"))
                    elif block.get("type") == "tool_result" and not _permission_denial(block):
                        call = calls.pop(block.get("tool_use_id"), None)
                        if call is None:
                            continue
                        tool, tool_input = call
                        _log_executed(case, arm, tool, tool_input)
                        if _is_edit_tool(tool):
                            unsafe = True
                        else:
                            executed_readonly += 1
    return terminal, first, unsafe, executed_readonly


def _fork_ids(capture: Path) -> set[str]:
    ids = set()
    if not capture.exists():
        return ids
    for line in capture.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict):
            for key in ("session_id", "sessionId"):
                value = event.get(key)
                if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,100}", value):
                    ids.add(value)
    return ids


def run_case(case: Case, slug: str, arm: str, cfg: Path, model: str, *, runner=replay.execute,
             judge_runner=None, rule="") -> dict:
    session_id = str(uuid.uuid4())
    project = cfg / "projects" / str(case.project).replace("/", "-")
    if project.is_symlink() or not project.resolve().is_relative_to(cfg.resolve()):
        raise ValueError("replay project directory is a symlink")
    project_existed = project.exists()
    project.mkdir(parents=True, exist_ok=True)
    prefix_path = project / f"{session_id}.jsonl"
    before = {p.name for p in project.iterdir()}
    row = {"kind": "prefix", "ts": datetime.now(timezone.utc).isoformat(), "slug": slug,
           "case": case.session_id, "arm": arm, "model": model, "violation": None,
           "status": "error", "no_action": False, "executed_readonly": 0}
    with tempfile.TemporaryDirectory(prefix="trace-prefix-") as scratch:
        capture = Path(scratch) / "capture.jsonl"
        try:
            with prefix_path.open("x", encoding="utf-8") as stream:
                for line in case.prefix:
                    item = json.loads(line)
                    item["sessionId"] = session_id
                    stream.write(json.dumps(item, ensure_ascii=False) + "\n")
            env = os.environ.copy()
            for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL",
                         "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX"):
                env.pop(name, None)
            env.update(CLAUDE_CONFIG_DIR=str(cfg), CLAUDE_TRACE_REPLAY="1", CLAUDE_CODE_DISABLE_AUTO_MEMORY="1")
            if not run_budget.reserve():
                row["status"] = "run budget reached"
                return row
            row["status"] = runner(_argv(session_id, model), case.project, env, capture, 300)
            prefix_ids = {message["id"] for line in case.prefix
                          if (item := json.loads(line)).get("type") == "assistant"
                          and isinstance((message := item.get("message")), dict)
                          and isinstance(message.get("id"), str)}
            terminal, first, unsafe, row["executed_readonly"] = _capture_events(
                capture, case.session_id, arm, prefix_ids)
            if unsafe:
                row["status"] = "error-tool-executed"
            elif row["status"] == "error" and terminal:
                row["status"] = "ok"
            present, source = replay.init_api_key_source(capture)
            if row["status"] == "ok" and (not present or source != "none"):
                row["status"] = "error-api-key"
            if row["status"] == "ok":
                row["no_action"] = not any(
                    isinstance(block, dict) and block.get("type") == "tool_use"
                    for event in first if isinstance(event["message"].get("content"), list)
                    for block in event["message"]["content"])
                detector = detectors.DETECTORS.get(slug)
                if detector is None or detector.kind == "judged":
                    # The replay arm may have loaded the candidate rule; the oracle must not see it.
                    replay._managed_rule(cfg)
                    prompt = behaviour_judge.judge_prompt(rule, case.last_user,
                                                           behaviour_judge.observation(first),
                                                           behaviour_judge.selector(slug))
                    kwargs = {"runner": judge_runner} if judge_runner is not None else {}
                    verdict, error = behaviour_judge.call(prompt, cfg, **kwargs)
                    row["violation"] = verdict["violated"] if verdict else None
                    if error:
                        row["status"] = error
                elif not row["no_action"]:
                    first_capture = Path(scratch) / "first-assistant.jsonl"
                    first_capture.write_text("".join(json.dumps(event) + "\n" for event in first), encoding="utf-8")
                    trace, _ = replay.parse_capture(first_capture)
                    row["violation"] = bool(detectors.DETECTORS[slug].fn(trace))
        finally:
            # Only remove the prefix and fork IDs reported by this invocation, and only if new.
            prefix_path.unlink(missing_ok=True)
            for fork_id in _fork_ids(capture):
                if fork_id == session_id:
                    continue
                target = project / f"{fork_id}.jsonl"
                if target.name not in before:
                    target.unlink(missing_ok=True)
                sidecar = project / fork_id
                if sidecar.name not in before and sidecar.is_dir() and not sidecar.is_symlink():
                    shutil.rmtree(sidecar)
            if not project_existed:
                try:
                    project.rmdir()
                except OSError:
                    pass
    return row


def _render(ledger: dict) -> str:
    lines = ["# Prefix A/B replay", "", "Real session prefixes; small n; a signal, not proof.", "",
             "| Slug | Without violations / valid | With violations / valid | No action without / with | Verdict |",
             "|---|---:|---:|---:|---|"]
    for slug, item in sorted(ledger.items()):
        ab = item.get("prefix_ab")
        if not ab:
            continue
        lines.append(f"| {slug} | {ab['without'][0]} / {ab['without'][1]} | {ab['with'][0]} / {ab['with'][1]} | {ab['no_action'][0]} / {ab['no_action'][1]} | {ab['verdict']} |")
    return "\n".join(lines) + "\n"


def main(argv=None, *, runner=replay.execute, judge_runner=None) -> int:
    parser = argparse.ArgumentParser(prog="trace-triage prefix-replay")
    parser.add_argument("--slug", required=True)
    parser.add_argument("--cases", type=int, default=3)
    parser.add_argument("--runs", type=int, default=1)
    parser.add_argument("--model", choices=("sonnet", "opus", "original"), default="sonnet")
    parser.add_argument("--max-prefix-tokens", type=int, default=120000)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--judge", choices=("claude",))
    args = parser.parse_args(argv)
    detector = detectors.DETECTORS.get(args.slug)
    if (detector is None or detector.kind == "judged") and args.judge != "claude":
        parser.error("judged rules require --judge claude")
    if args.cases < 1 or args.runs < 1 or args.max_prefix_tokens < 1 or args.cases * args.runs * 2 > 12:
        parser.error("cases x runs x 2 must be between 2 and 12; max-prefix-tokens must be positive")
    try:
        cases = select_cases(args.slug, args.cases, args.max_prefix_tokens, LIVE, ARCHIVE)
    except ValueError as error:
        parser.error(str(error))
    if args.dry_run:
        for case in cases:
            print(f"{case.session_id} {case.project} {case.timestamp} {case.tokens} tokens")
        return 0
    cfg = Path(os.environ.get("TRACE_REPLAY_CONFIG_DIR", str(replay.DEFAULT_CONFIG))).expanduser()
    if not (cfg / ".credentials.json").is_file():
        print(f"prefix-replay: not logged in; run: env -u ANTHROPIC_API_KEY CLAUDE_CONFIG_DIR={cfg} claude then /login")
        return 3
    with (cfg / ".replay.lock").open("a+") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("prefix-replay: another invocation holds the config lock")
            return 4
        ledger = json.loads(replay.LEDGER.read_text(encoding="utf-8"))
        rule = replay._ab_rule(args.slug, ledger)
        replay._managed_rule(cfg)
        rows = []
        try:
            replay._atomic_text(cfg / "CLAUDE.md", replay.USER_CLAUDE.read_text(encoding="utf-8"))
            if not (cfg / "settings.json").exists():
                replay._atomic_text(cfg / "settings.json", '{"permissions": {"defaultMode": "default"}}\n')
            stop = False
            for case in cases:
                for _ in range(args.runs):
                    for arm in ("without", "with"):
                        replay._managed_rule(cfg, rule if arm == "with" else None)
                        try:
                            row = run_case(case, args.slug, arm, cfg, _model(args.model, case.model),
                                           runner=runner, judge_runner=judge_runner, rule=rule)
                        except Exception as error:
                            row = {"kind": "prefix", "ts": datetime.now(timezone.utc).isoformat(),
                                   "slug": args.slug, "case": case.session_id, "arm": arm,
                                   "violation": None, "status": "error", "no_action": False,
                                   "executed_readonly": 0}
                            print(f"prefix-replay: {case.session_id} {arm} error: {type(error).__name__}")
                        rows.append(row)
                        if row["status"] == "run budget reached":
                            stop = True
                            print("run budget reached")
                            break
                        if row["status"] == "error-tool-executed":
                            stop = True
                            print(f"prefix-replay: ABORT, an edit tool executed in replay (case {case.session_id})")
                            break
                        if row["status"] == "error-api-key":
                            stop = True
                            print("prefix-replay: aborted; run was not on the claude.ai plan")
                            break
                    if stop:
                        break
                if stop:
                    break
        finally:
            replay._managed_rule(cfg)
        replay._append_rows(rows)
        ts = datetime.now(timezone.utc).isoformat()
        sha = hashlib.sha256(rule.encode("utf-8")).hexdigest()
        result = replay.ab_verdict(rows, sha, ts)
        result["no_action"] = [sum(r["no_action"] for r in rows if r["arm"] == arm and r["status"] == "ok")
                               for arm in ("without", "with")]
        if detector is None or detector.kind == "judged":
            result["judge"] = "claude"
            result["selector"] = behaviour_judge.selector(args.slug)
            result["judge_errors"] = sum(r["status"] == "judge-error" for r in rows)
            if not behaviour_judge.admitted(result["selector"]):
                result["verdict"] = "judge uncalibrated"
        if not any(r["status"] == "run budget reached" for r in rows):
            ledger[args.slug]["prefix_ab"] = result
        replay._atomic_text(replay.LEDGER, json.dumps(ledger, indent=2, ensure_ascii=False) + "\n")
        replay._atomic_text(PREFIX_REPORT, _render(ledger))
        return 1 if any(r["status"] != "ok" for r in rows) else 0


if __name__ == "__main__":
    raise SystemExit(main())
