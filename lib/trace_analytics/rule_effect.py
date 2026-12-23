"""Per-rule before/after counts. Reports contain aggregates only."""
from __future__ import annotations

from collections import Counter
from datetime import date, datetime, timedelta, timezone


def verdict(before_hits: int, after_hits: int, before_sessions: int, after_sessions: int,
            *, after_days: int | None = None) -> str:
    if after_days is not None and (after_days < 14 or after_sessions < 20):
        return "too early"
    if before_hits == after_hits == 0:
        return "no signal"
    if before_hits < 5 or before_sessions == 0 or after_sessions == 0:
        return "insufficient data"
    before_rate = before_hits / before_sessions
    after_rate = after_hits / after_sessions
    if after_rate <= .5 * before_rate:
        return "helping"
    if after_rate >= before_rate:
        return "not helping"
    return "unclear"


def evictable_effect(row: dict) -> bool:
    effect = row.get("effect") or {}
    return (row.get("precision") is not None and float(row["precision"]) >= .7
            and effect.get("verdict") == "not helping" and effect.get("before_hits", 0) >= 5)


def _day(value: str) -> date:
    return date.fromisoformat(value[:10])


def compute(row: dict, sessions: list, hits: list, today: date) -> dict:
    promoted = _day(row["promoted_date"])
    before_start = promoted - timedelta(days=28)
    after_end = min(today + timedelta(days=1), promoted + timedelta(days=28))
    before = [s for s in sessions if before_start <= _day(s.timestamp) < promoted]
    after = [s for s in sessions if promoted <= _day(s.timestamp) < after_end]
    ids_before = {s.session_id for s in before}
    ids_after = {s.session_id for s in after}
    bh = sum(h.session_id in ids_before for h in hits)
    ah = sum(h.session_id in ids_after for h in hits)
    bn, an = len(ids_before), len(ids_after)
    def mix(records):
        counts = Counter()
        for session in records:
            counts.update(session.models or {session.model or "unknown": 1})
        return dict(sorted(counts.items()))
    return {"before_hits": bh, "before_sessions": bn, "after_hits": ah, "after_sessions": an,
            "before_rate": round(100 * bh / bn, 3) if bn else None,
            "after_rate": round(100 * ah / an, 3) if an else None,
            "before_model_mix": mix(before), "after_model_mix": mix(after),
            "before_window": [before_start.isoformat(), promoted.isoformat()],
            "after_window": [promoted.isoformat(), after_end.isoformat()],
            "verdict": verdict(bh, ah, bn, an, after_days=(today - promoted).days)}


def format_model_mix(mix: dict) -> str:
    counts = {name: int(n) for name, n in mix.items() if name != "<synthetic>" and int(n) > 0}
    total = sum(counts.values())
    return ", ".join(f"{name} {round(100 * n / total)}%" for name, n in
                     sorted(counts.items(), key=lambda item: (-item[1], item[0]))[:3]) if total else "none"


def summary(ledger: dict, today: date) -> str:
    groups = Counter((row.get("effect") or {}).get("verdict", "insufficient data")
                     for row in ledger.values() if row.get("state") == "promoted")
    pending = sum(row.get("state") == "pending" for row in ledger.values())
    evicted = sum(row.get("state") == "evicted" and row.get("evicted") and
                  _day(row["evicted"]) >= today - timedelta(days=7) for row in ledger.values())
    return (f"helping: {groups['helping']}\nnot helping: {groups['not helping']}\n"
            f"not yet measurable: {groups['too early'] + groups['insufficient data'] + groups['no signal'] + groups['unclear']} "
            f"(too early {groups['too early']}, insufficient {groups['insufficient data']}, "
            f"no signal {groups['no signal'] + groups['unclear']})\n"
            f"pending: {pending}\nevicted this week: {evicted}\n")


def render(ledger: dict, today: date, replay_rates=None) -> str:
    replay_rates = replay_rates or {}
    lines = [f"# Rule effect — {today.isoformat()}", "", "Counts cover 28 days before and up to 28 days after promotion.",
             "Rates are hits per 100 sessions. Model mix counts assistant messages; model and version changes can confound comparisons.", "",
             "| Rule | Before hits / sessions | Before / 100 | Before model mix | After hits / sessions | After / 100 | After model mix | Precision | Status | Verdict | Replay |",
             "|---|---:|---:|---|---:|---:|---|---:|---|---|---:|"]
    for slug, row in sorted(ledger.items()):
        if row.get("state") != "promoted":
            continue
        e = row.get("effect") or {}
        rate = lambda key: "n/a" if e.get(key) is None else str(e[key])
        mix = lambda key: format_model_mix(e.get(key) or {})
        precision = row.get("precision")
        status = "advisory" if precision is None or precision < .7 else "calibrated"
        if e.get("status") == "unmeasured":
            status += "; unmeasured"
        lines.append(f"| {slug} | {e.get('before_hits', 0)} / {e.get('before_sessions', 0)} | {rate('before_rate')} | {mix('before_model_mix')} | {e.get('after_hits', 0)} / {e.get('after_sessions', 0)} | {rate('after_rate')} | {mix('after_model_mix')} | {precision if precision is not None else 'null'} | {status} | {e.get('verdict', 'insufficient data')} | {replay_rates.get(slug, '—')} |")
    return "\n".join(lines) + "\n"
