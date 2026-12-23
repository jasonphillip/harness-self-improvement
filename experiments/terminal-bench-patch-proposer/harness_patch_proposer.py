#!/usr/bin/env python3
"""AutoSaddler-lite harness patch proposer (v2 2026-09-04, PROPOSE-ONLY).

v2 fixes mode collapse (v1 proposed the identical retry_policy patch 7 nights running):
conditions on the last 5 proposals, bans the last 3 patch_targets, shows the model the
verifier failure output, requires a verbatim evidence_quote, ledgers every proposal.

After a bench run with >=2 verifier-valid trials, diagnose the failed valid trajectories
against the solved ones and propose ONE harness-parameter patch (opencode config knobs,
agent-instruction additions, timeout/tool budgets). Adopted rules:
- frontier-retention (JIT-Agent): a patch is only worth proposing if it plausibly improves
  reward WITHOUT raising token cost; say so explicitly.
- bounded repair (JIT): if the last proposal was rejected, propose a repair of it at most
  once before moving on (read the ledger).
- context conditioning (Meta^n): the prompt includes a digest of prior proposals+outcomes.
Proposals land in proposals/ — applied by hand (or a reviewing session); outcome recorded
in proposals/LEDGER.md. Never edits any live config itself.
"""
import glob, json, os, time, urllib.request

B = os.environ.get("BENCH_DIR", os.getcwd())  # folder that holds state/harbor-jobs and proposals/
JOBS = f"{B}/state/harbor-jobs"
PROP = f"{B}/proposals"
ENDPOINT = "http://localhost:8010/v1"
MODEL = "qwen3-30b-a3b"


def latest_job():
    dirs = sorted(glob.glob(f"{JOBS}/*/"), key=os.path.getmtime)
    return dirs[-1].rstrip("/") if dirs else None


def valid_trials(job):
    out = []
    for d in glob.glob(job + "/*/"):
        vt, rw = os.path.join(d, "verifier/test-stdout.txt"), os.path.join(d, "verifier/reward.txt")
        if not os.path.exists(rw):
            continue
        t = open(vt, errors="replace").read() if os.path.exists(vt) else ""
        if "Segmentation fault" in t or "uncaught target signal" in t:
            continue
        try:
            reward = float(open(rw).read().strip())
        except ValueError:
            continue
        out.append((os.path.basename(d.rstrip("/")).split("__")[0], reward, d))
    return out


def verifier_tail(d, cap=800):
    """Why the tests failed — the diagnosis input v1 never showed the model."""
    vt = os.path.join(d, "verifier", "test-stdout.txt")
    if not os.path.exists(vt):
        return "(no verifier output)"
    t = open(vt, errors="replace").read()
    fails = [l for l in t.splitlines() if "FAIL" in l or "Error" in l or "assert" in l.lower()]
    return ("\n".join(fails[-8:]) or t[-cap:])[:cap]


def prior_proposals(n=5):
    """Digest of the last n proposals (target + patch head) — v1 conditioned on an
    empty ledger and re-proposed 'raise max_retries' seven nights running."""
    out = []
    for f in sorted(glob.glob(f"{PROP}/*-harness-patch.md"))[-n:]:
        t = open(f, errors="replace").read()
        tgt = t.split("**patch_target**:", 1)[-1].split("\n", 1)[0].strip() if "**patch_target**" in t else "?"
        pat = t.split("**patch**:", 1)[-1].split("\n", 1)[0].strip()[:150] if "**patch**:" in t else ""
        out.append((os.path.basename(f)[:10], tgt, pat))
    return out


def traj_digest(d, cap=5000):
    tj = os.path.join(d, "agent", "trajectory.json")
    if not os.path.exists(tj):
        return "(no trajectory)"
    try:
        steps = json.load(open(tj)).get("steps", [])
    except Exception:
        return "(unparseable trajectory)"
    lines = []
    for s in steps[-40:]:
        a = str(s.get("action") or s.get("content") or "")[:120].replace("\n", " ")
        lines.append(a)
    return "\n".join(lines)[:cap]


def main():
    os.makedirs(PROP, exist_ok=True)
    job = latest_job()
    if not job:
        return print("no jobs")
    vt = valid_trials(job)
    if len(vt) < 2:
        return print(f"only {len(vt)} valid trials — skip (need >=2)")
    solved = [x for x in vt if x[1] > 0]
    failed = [x for x in vt if x[1] == 0]
    ledger_p = f"{PROP}/LEDGER.md"
    ledger = open(ledger_p, errors="replace").read()[-3000:] if os.path.exists(ledger_p) else "(empty)"
    prior = prior_proposals()
    banned = sorted({t for _, t, _ in prior[-3:]})
    prior_txt = "\n".join(f"- {dt} target={t}: {pat}" for dt, t, pat in prior) or "(none)"
    prompt = (
        "You are a harness-improvement proposer for an opencode agent driving a local "
        "DeepSeek model on Terminal-Bench tasks. Below: digests of verifier-VALID "
        "trajectories (solved and failed) from the latest run, plus the proposal ledger "
        "(never re-propose rejected items; you may repair the most recent rejection once).\n"
        "Propose exactly ONE patch to the HARNESS (agent instruction text, opencode config "
        "knob, tool budget, retry policy — never model weights). Frontier rule: the patch "
        "must plausibly raise reward WITHOUT raising token cost; state the mechanism.\n"
        f"ALREADY PROPOSED (do NOT repeat these; patch_target must not be any of {banned}):\n"
        f"{prior_txt}\n"
        "Ground the diagnosis in the VERIFIER OUTPUT below — quote one line of it verbatim "
        "in evidence_quote. 'Transient resource exhaustion' without a quoted line is not a diagnosis.\n"
        'STRICT JSON: {"patch_target": "...", "patch": "concrete change text", '
        '"evidence_quote": "verbatim line from a failed trial below", '
        '"mechanism": "why this converts the observed failure into success", '
        '"eval_plan": "how the nightly panel will show it worked", "risk": "..."}\n\n'
        f"SOLVED ({[t for t,_,_ in solved]}):\n"
        + "\n---\n".join(traj_digest(d) for _, _, d in solved[:2])
        + f"\n\nFAILED ({[t for t,_,_ in failed]}):\n"
        + "\n---\n".join(f"VERIFIER:\n{verifier_tail(d)}\nTRAJECTORY:\n{traj_digest(d, 3000)}"
                           for _, _, d in failed[:3])
        + f"\n\nLEDGER:\n{ledger}")
    body = json.dumps({"model": MODEL, "temperature": 0.2, "max_tokens": 700,
                       "chat_template_kwargs": {"enable_thinking": False},
                       "messages": [{"role": "user", "content": prompt}]}).encode()
    req = urllib.request.Request(ENDPOINT + "/chat/completions", data=body,
                                 headers={"Content-Type": "application/json"})
    def ask(b):
        rq = urllib.request.Request(ENDPOINT + "/chat/completions", data=b,
                                    headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(rq, timeout=300) as r:
            txt = json.load(r)["choices"][0]["message"]["content"]
        return json.loads(txt[txt.find("{"):txt.rfind("}") + 1])
    obj = ask(body)
    if obj.get("patch_target") in banned or not obj.get("evidence_quote"):
        retry = json.loads(body); retry["messages"][0]["content"] += (
            f"\n\nREJECTED: target '{obj.get('patch_target')}' is banned or evidence_quote missing. "
            "Propose a DIFFERENT patch_target with a verbatim evidence_quote, or return "
            '{"patch_target": "none", "patch": "no novel proposal"}.')
        obj = ask(json.dumps(retry).encode())
    if obj.get("patch_target") in banned or obj.get("patch_target") in (None, "none"):
        return print("no novel proposal (target banned/none) — nothing written")
    out = f"{PROP}/{time.strftime('%F-%H%M')}-harness-patch.md"
    with open(out, "w") as f:
        f.write(f"# Harness patch proposal ({os.path.basename(job)}) — PROPOSE-ONLY\n\n")
        for k in ("patch_target", "patch", "evidence_quote", "mechanism", "eval_plan", "risk"):
            f.write(f"**{k}**: {obj.get(k)}\n\n")
    if not os.path.exists(ledger_p):
        open(ledger_p, "w").write("# Harness-patch ledger (proposal | outcome | evidence)\n\n")
    with open(ledger_p, "a") as f:                       # v2: every proposal enters the ledger
        f.write(f"- {time.strftime('%F')} | {obj.get('patch_target')} | PENDING | {os.path.basename(out)}\n")
    print(f"proposal -> {out}")


if __name__ == "__main__":
    main()
