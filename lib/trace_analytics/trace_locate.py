"""Locate original behaviour-rule violations in cited sessions."""
from __future__ import annotations

import argparse
import json
import os
from itertools import chain
from pathlib import Path

from . import behaviour_judge, prefix_replay, replay
from .privacy import is_private_session
from .trace_sources import iter_codex_paths, open_jsonl

LOG = Path.home() / ".local/state/trace-locate.jsonl"


def _codex_judge_rows(rows):
    """Map visible Codex events to the Claude-shaped events used by the locator."""
    mapped = []
    for row in rows:
        payload = row.get("payload") or {}
        ts = row.get("timestamp")
        if row.get("type") == "event_msg" and payload.get("type") == "user_message":
            mapped.append({"type": "user", "timestamp": ts, "message": {"content": str(payload.get("message") or "")}})
        elif row.get("type") == "response_item":
            kind = payload.get("type")
            if kind in {"function_call", "custom_tool_call"}:
                mapped.append({"type": "assistant", "timestamp": ts, "message": {"content": [{
                    "type": "tool_use", "name": payload.get("name"), "id": payload.get("call_id")}]}})
            elif kind == "message" and payload.get("role") == "assistant":
                content = payload.get("content") or []
                text = "\n".join(str(b.get("text") or "") for b in content if isinstance(b, dict))
                mapped.append({"type": "assistant", "timestamp": ts, "message": {"content": [{"type": "text", "text": text}]}})
        elif row.get("type") == "event_msg" and payload.get("type") == "item_completed":
            item = payload.get("item") or {}
            if item.get("status") == "failed":
                mapped.append({"type": "user", "timestamp": ts, "message": {"content": [{
                    "type": "tool_result", "is_error": True, "content": "failed"}]}})
    return mapped


def locate(slug, sessions=5, max_checks=30, *, live=None, archive=None, out=LOG, runner=None):
    if not 1 <= sessions <= 5 or not 1 <= max_checks <= 30:
        raise ValueError("sessions must be 1..5 and max-checks must be 1..30")
    ledger = json.loads(replay.LEDGER.read_text(encoding="utf-8"))
    if slug not in ledger or not ledger[slug].get("rule"):
        raise ValueError(f"no behaviour rule: {slug}")
    cfg = Path(os.environ.get("TRACE_REPLAY_CONFIG_DIR", str(replay.DEFAULT_CONFIG)))
    if not (cfg / ".credentials.json").is_file():
        raise ValueError("replay config login unavailable")
    cited = prefix_replay.cited_sessions(slug)
    known = {case.get("session", "").lower() for case in ledger[slug].get("cases", [])
             if isinstance(case, dict) and type(case.get("turn")) is int}
    wanted = {session for session in cited
              if not any(session.startswith(saved) or saved.startswith(session) for saved in known)}
    kind = behaviour_judge.selector(slug)
    checked = found = visited = 0
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.touch(mode=0o600, exist_ok=True)
    os.chmod(out, 0o600)
    seen = set()
    codex_root = Path(os.environ.get("TRACE_CODEX_ROOT", str(Path.home() / ".codex/sessions")))
    paths = chain(prefix_replay._sources(Path(live or prefix_replay.LIVE), Path(archive or prefix_replay.ARCHIVE)),
                  iter_codex_paths([codex_root]))
    for path in paths:
        if visited >= sessions or checked >= 150:
            break
        codex = path.name.startswith("rollout-")
        key = next((session for session in wanted if
                    (session in path.name.lower() if codex else path.stem.lower().startswith(session))), None)
        if key is None or key in seen or is_private_session(path) or "subagents" in path.parts or path.name.startswith("agent-"):
            continue
        project = None if codex else prefix_replay._project_header(path)
        if codex:
            try:
                with open_jsonl(path) as stream:
                    header = next((json.loads(line) for line in stream if '"session_meta"' in line), None)
                cwd = (header or {}).get("payload", {}).get("cwd")
                if not cwd:
                    continue
                project = Path(cwd)
            except (OSError, ValueError):
                continue
        if project is None or is_private_session(project) or is_private_session(project.resolve()):
            continue
        try:
            with open_jsonl(path) as stream:
                rows = [json.loads(line) for line in stream]
        except (OSError, ValueError):
            continue
        if codex:
            rows = _codex_judge_rows(rows)
        seen.add(key)
        visited += 1
        numbers = behaviour_judge.turn_numbers(rows)
        for index in behaviour_judge.candidate_indices(rows, kind)[:max_checks]:
            if checked >= 150:
                break
            user = next((behaviour_judge.text_of(row) for row in reversed(rows[:index])
                         if row.get("type") == "user" and behaviour_judge.text_of(row)), "")
            prompt = behaviour_judge.judge_prompt(ledger[slug]["rule"], user,
                                                   behaviour_judge.observation([rows[index]]), kind)
            kwargs = {"runner": runner} if runner is not None else {}
            verdict, error = behaviour_judge.call(prompt, cfg, **kwargs)
            checked += 1
            moment = {"slug": slug, "session": key if codex else path.stem, "turn": numbers[index],
                      "line": index + 1, "selector": kind,
                      "violated": verdict.get("violated") if verdict else None, "error": error}
            with out.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(moment) + "\n")
            if verdict and verdict["violated"] is True:
                case = {"session": key if codex else path.stem, "turn": numbers[index], "located_by": "judge"}
                from importlib.util import module_from_spec, spec_from_file_location
                script = Path(__file__).resolve().parents[2] / "skills/trace-triage/scripts/apply_lessons.py"
                spec = spec_from_file_location("trace_apply_lessons", script)
                module = module_from_spec(spec)
                spec.loader.exec_module(module)
                ledger[slug]["cases"] = module.merge_cases(ledger[slug].get("cases", []), [case])
                replay._atomic_text(replay.LEDGER, json.dumps(ledger, indent=2, ensure_ascii=False) + "\n")
                found += 1
                break
    return {"sessions": visited, "checks": checked, "found": found, "log": str(out)}


def main(argv=None):
    parser = argparse.ArgumentParser(prog="trace-triage locate")
    parser.add_argument("--slug", required=True)
    parser.add_argument("--sessions", type=int, default=5)
    parser.add_argument("--max-checks", type=int, default=30)
    args = parser.parse_args(argv)
    result = locate(args.slug, args.sessions, args.max_checks)
    print(f"locate: {result['found']} found, {result['checks']} judged, {result['sessions']} sessions; {result['log']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
