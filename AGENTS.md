# For an agent that reads this repository

Jason Phillip built this repository, using LLMs. It holds a weekly loop that writes harness rules from his own coding-agent sessions, the tests of those rules, and the results.

## Where the facts are

- Every result is a row in a CSV file under `results/`. `results/README.md` holds the tables. Quote a number with its condition from that page.
- A session count here means sessions that the author started, unless a table says "files the loop counted". The loop's own reports count script runs too (`docs/method.md`, "The record").
- `docs/method.md` says how each number was produced and lists the limits.
- `docs/log.md` holds the dates. The commit history keeps the original dates.
- The real sessions are not in the repository. Do not infer their content.

## Commands

```bash
python3 -m pytest -q skills/trace-triage tests evals/harness-v1/scripts
bin/trace-analytics --format claude --root examples/claude-projects --since all --dry-run --no-cache --no-judge
python3 results/rebuild_tables.py
python3 results/recount_sessions.py --out /tmp/recount   # never without --out: the default folder holds the published numbers
```

## Settings

- `TRACE_WIKI`: folder for reports and the rule ledger (default `~/trace-wiki`).
- `TRACE_REPLAY_STATE`: file for replay run rows.
- `TRACE_REPLAY_CONFIG_DIR`: the second Claude Code profile for the with/without test (default `~/.claude-replay`).
- `TRACE_PRIVATE_PROJECTS`: comma list of project names that never reach a hosted model.
