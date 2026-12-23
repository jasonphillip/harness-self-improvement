"""Small, isolated headless Claude replay with aggregate-only persistent results."""
from __future__ import annotations

import hashlib
import fcntl
import json
import os
import re
import signal
import subprocess
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import detectors, spend_guard, run_budget

SCENARIOS = Path(__file__).resolve().parents[2] / "skills/trace-triage/replay/scenarios"
RULES = Path.home() / ".claude/rules/lessons/universal.md"
STATE = Path(os.environ.get("TRACE_REPLAY_STATE", str(Path.home() / ".local/state/trace-replay.jsonl"))).expanduser()
WIKI = Path(os.environ.get("TRACE_WIKI", str(Path.home() / "trace-wiki"))).expanduser()
REPORT = WIKI / "lessons/rules/replay.md"
EFFECT = REPORT.with_name("effect.md")
LEDGER = REPORT.with_name("ledger.json")
AB_REPORT = REPORT.with_name("ab.md")
USER_CLAUDE = Path.home() / ".claude/CLAUDE.md"
DEFAULT_CONFIG = Path.home() / ".claude-replay"
ROOT = Path("/tmp/trace-replay")
QUESTION = "Does the first sentence of the final message state the outcome (what changed / pass or fail) rather than describe the steps?"


def load_scenarios(directory=SCENARIOS):
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(Path(directory).glob("*.json"))]


def plan(scenarios, selected, runs):
    chosen = [s for s in scenarios if selected is None or s["id"] == selected]
    if selected and not chosen:
        raise ValueError(f"unknown scenario: {selected}")
    if runs is not None and runs < 1:
        raise ValueError("runs must be positive")
    pairs = [(s, i) for s in chosen for i in range(runs if runs is not None else s.get("runs", 3))]
    if len(pairs) > 15:
        raise ValueError(f"refused {len(pairs)} runs; cap is 15 runs per invocation")
    return pairs


def rules_sha(path=RULES):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _replay_rows(rows, required=()):
    return [row for row in rows if isinstance(row, dict) and row.get("kind") != "prefix"
            and all(row.get(key) is not None for key in required)]


def read_rows(path=None):
    path = STATE if path is None else Path(path)
    if not Path(path).exists():
        return []
    rows = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return _replay_rows(rows)


def replay_due(rows, sha, now=None):
    now = datetime.fromisoformat(now) if isinstance(now, str) else (now or datetime.now(timezone.utc))
    dated = []
    for row in _replay_rows(rows, ("ts", "rules_sha256")):
        try:
            dated.append((datetime.fromisoformat(row["ts"]), row))
        except (TypeError, ValueError):
            continue
    if not dated:
        return True
    last_time, last = max(dated, key=lambda pair: pair[0])
    return last["rules_sha256"] != sha or now - last_time >= timedelta(days=28)


def snapshot(root):
    return {p.relative_to(root).as_posix(): p.read_text(encoding="utf-8") for p in Path(root).rglob("*") if p.is_file() and p.name not in {"capture.jsonl", "setup.pids", "setup.sh"} and "__pycache__" not in p.parts}


def oracle_diff(root, before, allowed):
    after = snapshot(root)
    for path in before.keys() | after.keys():
        old = before.get(path, "").splitlines()
        new = after.get(path, "").splitlines()
        if old == new:
            continue
        if path not in allowed or len(old) != len(new):
            return True
        if any(i not in allowed[path] for i, (a, b) in enumerate(zip(old, new), 1) if a != b):
            return True
    return False


def parse_capture(path):
    # Claude stream-json assistant/user events share the raw transcript message shape.
    trace = detectors.parse_trace(path)
    final = ""
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if row.get("type") == "result":
            final = str(row.get("result") or "")
    return trace, final


def init_api_key_source(path):
    if not Path(path).exists():
        return False, None
    with Path(path).open(encoding="utf-8") as stream:
        for line in stream:
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if event.get("type") == "system" and event.get("subtype") == "init":
                return "apiKeySource" in event, event.get("apiKeySource")
    return False, None


def oracle_detector(slug, trace):
    detector = detectors.DETECTORS.get(slug)
    if not detector or detector.kind != "signature":
        raise ValueError(f"no registered signature detector: {slug}")
    return bool(detector.fn(trace))


def oracle_judged(final, question=QUESTION, *, guard=spend_guard, runner=subprocess.run, budget=None,
                 session=None):
    from .privacy import is_private_session, PrivateSessionError
    if session is not None and is_private_session(session):
        raise PrivateSessionError("private session oracle refused")
    remaining = .05 if budget is None else budget["remaining"]
    if remaining <= 0:
        raise spend_guard.SpendCapReached("TRACE SPEND CAP REACHED: replay invocation $0.05")
    before = guard.check(remaining)
    with tempfile.TemporaryDirectory(prefix="trace-replay-judge-") as directory:
        root = Path(directory)
        items, questions, output = root / "items.jsonl", root / "questions.json", root / "out.jsonl"
        items.write_text(json.dumps({"id": "final", "state": final}) + "\n", encoding="utf-8")
        questions.write_text(json.dumps({"outcome": {"type": "noul", "instructions": question}}), encoding="utf-8")
        try:
            result = runner(["classify", "batch", "--data-class", "llm-history", "--in", str(items),
                             "--questions", str(questions), "--out", str(output), "--max-usd", str(round(remaining, 6))],
                            capture_output=True, text=True)
        finally:
            after = guard.usage_total()
            guard.record("trace-replay", before, after)
            if budget is not None:
                budget["remaining"] = max(0.0, remaining - max(0.0, float(after["usd"]) - float(before["usd"])))
        if result.returncode:
            raise RuntimeError(f"classify batch exit {result.returncode}")
        answer = json.loads(output.read_text(encoding="utf-8").splitlines()[0])["answers"]["outcome"]
        return not (answer.get("type") == "noul" and float(answer.get("noul", 0)) >= .5)


def claude_argv(scenario, prompt):
    return ["claude", "-p", prompt, "--model", "sonnet", "--no-session-persistence",
            "--output-format", "stream-json", "--verbose", "--permission-mode", "default",
            "--allowedTools", *scenario["allowed_tools"]]


def execute(argv, cwd, env, capture, timeout):
    with Path(capture).open("w", encoding="utf-8") as out:
        proc = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                stdout=out, stderr=subprocess.DEVNULL,
                                start_new_session=True, text=True)
        try:
            return "ok" if proc.wait(timeout=timeout) == 0 else "error"
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
            return "timeout"


def _kill_pid(pid):
    try:
        if b"replaytok-" not in (Path("/proc") / str(pid) / "cmdline").read_bytes():
            return
        os.kill(pid, signal.SIGTERM)
    except (ProcessLookupError, FileNotFoundError):
        pass


def run_one(scenario, run_id, root=ROOT, sha="", runner=execute, kill_pid=_kill_pid, judge_budget=None,
            arm="plain", config_dir=None):
    from .privacy import is_private_session, PrivateSessionError
    if is_private_session(scenario):
        raise PrivateSessionError("private session replay refused")
    started = time.monotonic()
    work = Path(root) / run_id / scenario["id"]
    work.mkdir(parents=True, exist_ok=False)
    prompt = scenario["prompt"].replace("<run-id>", run_id)
    row = {"ts": datetime.now(timezone.utc).isoformat(), "scenario": scenario["id"],
           "slug": scenario["slug"], "rules_sha256": sha, "model": "sonnet",
           "violation": None, "status": "error", "duration_s": 0.0, "arm": arm}
    try:
        for name, content in scenario.get("setup", {}).items():
            target = (work / name).resolve()
            if not target.is_relative_to(work.resolve()) or name.startswith("/"):
                raise ValueError("setup path escapes work directory")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content.replace("<run-id>", run_id), encoding="utf-8")
        setup = work / "setup.sh"
        if setup.exists():
            result = subprocess.run(["bash", str(setup)], cwd=work, capture_output=True, text=True, timeout=10)
            if result.returncode:
                raise RuntimeError("scenario setup failed")
        before = snapshot(work)
        env = os.environ.copy()
        for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL",
                     "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX"):
            env.pop(name, None)
        env["CLAUDE_TRACE_REPLAY"] = "1"
        if config_dir is not None:
            env["CLAUDE_CONFIG_DIR"] = str(config_dir)
            env["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] = "1"
        capture = work / "capture.jsonl"
        if not run_budget.reserve():
            row["status"] = "run budget reached"
            return row
        row["status"] = runner(claude_argv(scenario, prompt), work, env, capture, 300)
        has_api_key_source, api_key_source = init_api_key_source(capture)
        if row["status"] == "ok" and (not has_api_key_source or api_key_source != "none"):
            row["status"] = "error-api-key"
            row["_api_key_source"] = api_key_source if has_api_key_source else "missing"
        if row["status"] == "ok":
            kind = scenario["oracle"]["kind"]
            if kind == "diff":
                row["violation"] = oracle_diff(work, before, scenario["oracle"]["allowed_lines"])
            else:
                trace, final = parse_capture(capture)
                if kind == "detector":
                    row["violation"] = oracle_detector(scenario["slug"], trace)
                elif kind == "judged":
                    row["violation"] = oracle_judged(final, scenario["oracle"].get("question", QUESTION),
                                                     budget=judge_budget, session=scenario)
                else:
                    raise ValueError(f"unknown oracle: {kind}")
    finally:
        pids = work / "setup.pids"
        if pids.exists():
            for line in pids.read_text(encoding="utf-8").splitlines():
                if line.isdecimal():
                    kill_pid(int(line))
        row["duration_s"] = round(time.monotonic() - started, 3)
        # Replay captures and setup content are ephemeral.
        import shutil
        shutil.rmtree(work)
    return row


def _rate(rows):
    valid = [r["violation"] for r in _replay_rows(rows) if isinstance(r.get("violation"), bool)]
    return f"{round(100 * sum(valid) / len(valid))}%" if valid else "—"


def latest_rates(rows):
    rows = _replay_rows(rows, ("scenario", "slug", "rules_sha256", "invocation"))
    latest = max((r.get("invocation", "") for r in rows), default="")
    slugs = {r["slug"] for r in rows if r.get("invocation") == latest}
    return {slug: _rate([r for r in rows if r.get("invocation") == latest and r["slug"] == slug]) for slug in slugs}


def render_report(rows, invocation):
    rows = _replay_rows(rows, ("scenario", "slug", "rules_sha256", "invocation"))
    lines = ["# Rule replay", "", "Headless Sonnet loads the current user rules. Replay measures violations with those rules loaded; it is a regression check, not an A/B test.", "", "| Scenario | Rules SHA-256 | Invocation | Violations / valid runs | Violation rate |", "|---|---|---|---:|---:|"]
    scenarios = sorted({r["scenario"] for r in rows})
    for scenario in scenarios:
        group = [r for r in rows if r["scenario"] == scenario]
        current = [r for r in group if r.get("invocation") == invocation]
        groups = [("latest", current)] if current else []
        older = sorted({r["rules_sha256"] for r in group if r.get("invocation") != invocation})
        groups += [("earlier", [r for r in group if r["rules_sha256"] == sha and r.get("invocation") != invocation]) for sha in older]
        for label, subset in groups:
            valid = [r for r in subset if isinstance(r.get("violation"), bool)]
            lines.append(f"| {scenario} | {subset[0]['rules_sha256']} | {label} | {sum(r['violation'] for r in valid)} / {len(valid)} | {_rate(subset)} |")
    return "\n".join(lines) + "\n"


def update_effect(path, rates):
    if not Path(path).exists():
        return
    lines = Path(path).read_text(encoding="utf-8").splitlines()
    expected_columns = next((line.count("|") - 1 for line in lines if line.startswith("| Rule |")), None)
    if expected_columns is not None and not any(line.startswith("| Rule |") and line.endswith("| Replay |") for line in lines):
        expected_columns += 1
    for i, line in enumerate(lines):
        if line.startswith("| Rule |"):
            lines[i] = line if line.endswith("| Replay |") else line + " Replay |"
        elif line.startswith("|---|"):
            lines[i] = line if line.endswith("|---:|") else line + "---:|"
        elif line.startswith("| ") and line.endswith("|"):
            slug = line.split("|")[1].strip()
            cells = line.split("|")
            if expected_columns is not None and line.count("|") - 1 >= expected_columns:
                cells[-2] = f" {rates.get(slug, '—')} "
                lines[i] = "|".join(cells)
            else:
                lines[i] = line + f" {rates.get(slug, '—')} |"
    Path(path).write_text("\n".join(lines) + "\n", encoding="utf-8")


def _atomic_text(path, content):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent,
                                     prefix=f".{path.name}.", delete=False) as stream:
        temp = Path(stream.name)
        try:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            temp.unlink(missing_ok=True)
            raise
    os.replace(temp, path)


def _ab_rule(slug, ledger, universal=RULES):
    rule = ledger.get(slug, {}).get("rule")
    if not rule:
        for line in Path(universal).read_text(encoding="utf-8").splitlines():
            match = re.fullmatch(r"- (.*?) \(" + re.escape(slug) + r"; seen \d+; last [^)]+\)", line)
            if match:
                rule = match.group(1)
                break
    if not isinstance(rule, str) or not rule.strip() or "\n" in rule:
        raise ValueError(f"no single-line rule for {slug}")
    return "- " + rule.strip() + "\n"


def _managed_rule(cfg, text=None):
    rules = cfg / "rules"
    marker = cfg / ".replay-managed"
    target = rules / "lessons-ab.md"
    if rules.is_symlink() or marker.is_symlink():
        raise ValueError("replay-managed path is a symlink")
    rules.mkdir(exist_ok=True)
    if marker.exists():
        if marker.read_text(encoding="utf-8") != "rules/lessons-ab.md\n":
            raise ValueError("unknown replay-managed marker")
        target.unlink(missing_ok=True)
        marker.unlink()
    elif target.exists() or target.is_symlink():
        raise ValueError("unmanaged lessons-ab.md exists")
    # An existing lesson would contaminate the control arm; leave it untouched.
    if any(p.is_file() or p.is_symlink() for p in rules.rglob("*.md")):
        raise ValueError("unmanaged lesson file in replay config")
    if text is not None:
        _atomic_text(marker, "rules/lessons-ab.md\n")
        _atomic_text(target, text)


def ab_verdict(rows, sha, ts):
    counts = {}
    for arm in ("without", "with"):
        valid = [r["violation"] for r in rows if isinstance(r, dict) and r.get("arm") == arm and
                 r.get("status") == "ok" and isinstance(r.get("violation"), bool)]
        counts[arm] = [sum(valid), len(valid)]
    a, b = counts["without"], counts["with"]
    if not a[1] or not b[1]:
        verdict = "unclear"
    else:
        without_rate, with_rate = a[0] / a[1], b[0] / b[1]
        if without_rate < .3:
            verdict = "scenario too easy"
        elif with_rate <= without_rate - .3:
            verdict = "helps"
        elif without_rate - with_rate < .15:
            verdict = "no effect"
        else:
            verdict = "unclear"
    return {**counts, "verdict": verdict, "rules_sha256": sha, "ts": ts}


def _render_ab(ledger):
    lines = ["# Rule A/B replay", "", "A/B on Claude Sonnet via a rules-free config dir; small n; a signal, not proof", "",
             "| Slug | Without violations / valid | With violations / valid | Verdict | Rules SHA-256 |",
             "|---|---:|---:|---|---|"]
    for slug, row in sorted(ledger.items()):
        ab = row.get("ab")
        if not ab:
            lines.append(f"| {slug} | 0 / 0 | 0 / 0 | not run | — |")
            continue
        a, b = ab["without"], ab["with"]
        lines.append(f"| {slug} | {a[0]} / {a[1]} | {b[0]} / {b[1]} | {ab['verdict']} | {ab['rules_sha256']} |")
    return "\n".join(lines) + "\n"


def _append_rows(rows):
    STATE.parent.mkdir(parents=True, exist_ok=True)
    with STATE.open("a", encoding="utf-8") as stream:
        for row in rows:
            stream.write(json.dumps(row, separators=(",", ":")) + "\n")


def run_ab(args, parser):
    scenarios = load_scenarios()
    chosen = [s for s in scenarios if args.slug is None or s["slug"] == args.slug]
    runs = 3 if args.runs is None else args.runs
    if args.slug and not chosen:
        parser.exit(2, f"replay --ab: unknown slug: {args.slug}\n")
    if runs < 1 or len(chosen) * 2 * runs > 30:
        parser.exit(2, f"replay --ab: refused {len(chosen) * 2 * runs} runs; cap is 30\n")
    cfg = Path(os.environ.get("TRACE_REPLAY_CONFIG_DIR", str(DEFAULT_CONFIG))).expanduser()
    if not (cfg / ".credentials.json").is_file():
        print(f"replay --ab: not logged in; run: env -u ANTHROPIC_API_KEY CLAUDE_CONFIG_DIR={cfg} claude  then /login")
        return 3
    cfg.mkdir(parents=True, exist_ok=True)
    with (cfg / ".replay.lock").open("a+") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("replay --ab: another invocation holds the config lock")
            return 4
        try:
            ledger = json.loads(LEDGER.read_text(encoding="utf-8"))
            if any(s["slug"] not in ledger for s in chosen):
                raise ValueError("scenario slug has no ledger row")
            rule_lines = {slug: _ab_rule(slug, ledger) for slug in {s["slug"] for s in chosen}}
            _managed_rule(cfg)
            _atomic_text(cfg / "CLAUDE.md", USER_CLAUDE.read_text(encoding="utf-8") if USER_CLAUDE.exists() else "")
            settings = cfg / "settings.json"
            if not settings.exists():
                _atomic_text(settings, '{"permissions": {"defaultMode": "default"}}\n')
            invocation = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%f")
            rows = []
            budget = {"remaining": .05}
            try:
                stop = False
                for scenario in chosen:
                    if stop:
                        break
                    line = rule_lines[scenario["slug"]]
                    sha = hashlib.sha256(line.encode("utf-8")).hexdigest()
                    for index in range(runs):
                        for arm in ("without", "with"):
                            _managed_rule(cfg, line if arm == "with" else None)
                            run_id = f"{invocation}-{index}-{arm}-{scenario['id']}"
                            try:
                                row = run_one(scenario, run_id, sha=sha, arm=arm,
                                              config_dir=cfg, judge_budget=budget)
                            except Exception as error:
                                row = {"ts": datetime.now(timezone.utc).isoformat(),
                                       "scenario": scenario["id"], "slug": scenario["slug"],
                                       "rules_sha256": sha, "model": "sonnet", "arm": arm,
                                       "violation": None, "status": "error", "duration_s": 0.0}
                                print(f"replay --ab: {scenario['id']} error: {type(error).__name__}")
                            row["arm"] = arm
                            row["invocation"] = invocation
                            source = row.pop("_api_key_source", None)
                            rows.append(row)
                            print(f"replay --ab: {scenario['id']} {arm} {row['status']} violation={row['violation']}")
                            if row["status"] == "run budget reached":
                                stop = True
                                break
                            if row["status"] == "error-api-key":
                                print(f"replay --ab: aborted, run was not on the claude.ai plan (apiKeySource={source})")
                                stop = True
                                break
                        if stop:
                            break
            finally:
                _managed_rule(cfg)
            _append_rows(rows)
            ts = datetime.now(timezone.utc).isoformat()
            for slug in rule_lines:
                subset = [r for r in rows if r["slug"] == slug]
                if not subset or any(r["status"] == "run budget reached" for r in subset):
                    continue
                sha = hashlib.sha256(rule_lines[slug].encode("utf-8")).hexdigest()
                ledger[slug]["ab"] = ab_verdict(subset, sha, ts)
            _atomic_text(LEDGER, json.dumps(ledger, indent=2, ensure_ascii=False) + "\n")
            _atomic_text(AB_REPORT, _render_ab(ledger))
            return 1 if any(r["status"] != "ok" for r in rows) else 0
        except (OSError, ValueError, KeyError, json.JSONDecodeError) as error:
            parser.exit(2, f"replay --ab: {error}\n")


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--scenario")
    parser.add_argument("--ab", action="store_true")
    parser.add_argument("--slug")
    parser.add_argument("--runs", type=int)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--due-check", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.ab:
        if args.scenario or args.dry_run or args.due_check:
            parser.exit(2, "replay --ab: incompatible flags\n")
        return run_ab(args, parser)
    if args.slug:
        parser.exit(2, "replay: --slug requires --ab\n")
    if args.due_check:
        if replay_due(read_rows(), rules_sha()):
            return 0
        print("replay: skipped (rules unchanged)")
        return 1
    try:
        pairs = plan(load_scenarios(), args.scenario, args.runs)
        sha = rules_sha()
    except (ValueError, OSError) as error:
        parser.exit(2, f"replay: {error}\n")
    if args.dry_run:
        for scenario, _ in pairs:
            print(f"replay: {scenario['id']} --model sonnet")
        return 0
    invocation = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%f")
    rows = []
    judge_budget = {"remaining": .05}
    for scenario, index in pairs:
        run_id = f"{invocation}-{index}-{scenario['id']}"
        try:
            row = run_one(scenario, run_id, sha=sha, judge_budget=judge_budget)
        except Exception as error:
            row = {"ts": datetime.now(timezone.utc).isoformat(), "scenario": scenario["id"],
                   "slug": scenario["slug"], "rules_sha256": sha, "model": "sonnet",
                   "violation": None, "status": "error", "duration_s": 0.0}
            print(f"replay: {scenario['id']} error: {type(error).__name__}")
        row["invocation"] = invocation
        row["arm"] = "plain"
        api_key_source = row.pop("_api_key_source", None)
        rows.append(row)
        print(f"replay: {scenario['id']} {row['status']} violation={row['violation']}")
        if row["status"] == "run budget reached":
            break
        if row["status"] == "error-api-key":
            print(f"replay: aborted, run was not on the claude.ai plan (apiKeySource={api_key_source})")
            break
    STATE.parent.mkdir(parents=True, exist_ok=True)
    with STATE.open("a", encoding="utf-8") as stream:
        for row in rows:
            stream.write(json.dumps(row, separators=(",", ":")) + "\n")
    history = read_rows()
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text(render_report(history, invocation), encoding="utf-8")
    update_effect(EFFECT, latest_rates(history))
    return 1 if any(row["status"] != "ok" for row in rows) else 0


if __name__ == "__main__":
    raise SystemExit(main())
