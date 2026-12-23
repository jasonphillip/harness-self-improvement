# Harness self-improvement

**I built a loop that writes its own harness rules from my coding-agent sessions. When I tested the rules, most of them changed nothing.**

I'll say that first. The loop loaded 11 rules, and one of them shows a drop I can measure. Current models no longer make the mistakes the others were written for, with the rule or without it. The patch proposer I ran on a nightly benchmark named the same patch in seven of its ten proposals. My weekly replay job failed eleven times in a row before I caught it.

What I think is worth your time is the pipeline that showed all of this. It reads real sessions from four harnesses, writes rules, gates them, and replays the failed sessions with and without each rule. I built it alone from August to October 2026, using LLMs, on NVIDIA DGX Spark machines. The replay first ran on 8 October 2026. The closest published study I have found was submitted 15 days later and reports the same result on five cases.

The repository was private until 23 December 2026, when I made it public. The commit history keeps the original dates. The first commit of the loop is dated 22 August 2026.

![Three tracked mistakes per 100 sessions by month, February to October 2026. One rate reached zero in September, before its rule was loaded in October.](docs/media/mistake-rate-by-month.png)

## What did not work

Most rules made no difference I could measure. I resumed five real sessions that had failed between March and July, one step before the mistake. Claude Sonnet made the mistake in 0 of 10 runs without the rule and in 0 of 10 with it, on 8 October and again on 23 December. Five synthetic tasks gave 0 of 30 and 0 of 30. One of the mistakes had already gone from 13.2 sessions per 100 in May to 0.0 in September, before its rule was loaded.

I could not measure the behaviour rules at all. The judge I used reached a precision of 0.18 on 68 labelled hits, and I had set 0.7 as the least I would accept. Thirteen rules still wait for a test.

The proposer repeated itself. A local model read the failures of a nightly Terminal-Bench 2.0 run and wrote ten harness patch proposals. Seven of the first eight named the same target, and none was applied.

The weekly job failed without telling me. Every replay run from 12 October to 21 December ended in an error, and the job still exited 0. It could not find the `claude` program at first, and later the login of its replay profile had expired.

## What worked

| Step | Result | Condition |
|---|---|---|
| Rules written from sessions | 33 written, 11 loaded | 2,073 of my sessions, February to October 2026 |
| Gate before a rule goes live | a planted bad rule was rejected | 2 cases, 2 runs each, Claude Sonnet |
| Mistake rate before and after one rule | 20.0 to 2.1 sessions per 100 | 15 of 75 sessions before and 11 of 515 after, detector precision 0.5, and the model mix changed |
| One rule moved from the instruction file into code | 3 of 46 sessions followed it before, 5 of 8 the week after | DeepSeek-V4-Flash in OpenCode, and 66% to 85% in the 13 weeks since |
| The replay itself | the same five sessions gave the same answer on two dates | 8 October and 23 December 2026 |

The replay is the part I would keep. It showed me which rules I can drop. Every number here is a row in a CSV file under [`results/`](results/README.md), and one script rebuilds the tables. The method and its limits are in [`docs/method.md`](docs/method.md), the dated log is in [`docs/log.md`](docs/log.md), and the source of each idea is in [`docs/prior-work.md`](docs/prior-work.md).

## The pipeline

**Rules from my own sessions.** Readers for four harnesses put each session into one record. Flags select the sessions for review, and a model writes one lesson per repeated mistake. A gate runs an eval suite before a new rule goes live. A detector for each rule counts the mistake before and after. The replay resumes a recorded session one step before the mistake, once with the rule and once without. Code is in [`lib/trace_analytics/`](lib/trace_analytics) and [`skills/trace-triage/`](skills/trace-triage).

**Patches proposed from a nightly benchmark.** For twelve nights a local model ran a Terminal-Bench 2.0 panel. A second local model read the failures and wrote a harness patch proposal on ten of those nights. Seven of the first eight proposals named the same target. After I showed the proposer its own history, the next two named two other targets. No proposal was applied. The proposer and its ten proposals are in [`experiments/terminal-bench-patch-proposer/`](experiments/terminal-bench-patch-proposer).

**Weekly review on a local-model harness.** The review found that the model ended 3 of 46 sessions with the verification line its instructions asked for. I moved that rule into the text the harness appends to every prompt. The weekly numbers since then are in [`results/local_harness_scoreboard.csv`](results/local_harness_scoreboard.csv).

## Run it

It needs Python 3 (tested on 3.13) and the packages in `requirements-dev.txt`.

```bash
python3 -m pytest -q skills/trace-triage tests evals/harness-v1/scripts    # 327 tests
bin/trace-analytics --format claude --root examples/claude-projects --since all --dry-run --no-cache --no-judge
bin/trace-analytics --format claude --since 7d --dry-run --no-judge        # your own Claude Code sessions
python3 results/rebuild_tables.py
```

The with/without test needs Claude Code and a second profile that holds no rules of your own (`CLAUDE_CONFIG_DIR=~/.claude-replay claude`, then `/login`):

```bash
TRACE_WIKI=examples/wiki TRACE_REPLAY_STATE=/tmp/replay.jsonl bin/trace-triage replay --ab --slug freeze-requested-delta --runs 1
```

## Dates

| Date | What |
|---|---|
| 2026-08-19 | weekly review starts on the local-model harness |
| 2026-08-22 | first commit of the loop: session readers for four harnesses |
| 2026-08-25 | nightly Terminal-Bench run starts, and the patch proposer follows on 28 August |
| 2026-10-01 | rules load into the harness automatically |
| 2026-10-03 | gate for new rules |
| 2026-10-07 | a detector per rule, and the before/after report |
| 2026-10-08 | with/without test, and the replay of real failed sessions |
| 2026-12-23 | both replay tests run again, and the repository goes public |

A search on 23 December 2026 found no earlier public record of this replay on one person's real sessions. The closest study it found, [arXiv 2610.32578](https://arxiv.org/abs/2610.32578), was submitted on 23 October 2026 and reports the same result on five cases.

It all ran on three NVIDIA DGX Spark machines (GB10, arm64). The sessions come from Claude Code, Codex CLI, OpenCode and a DeepSeek harness. Claude Sonnet ran the replays, with Claude Opus on two cases. DeepSeek-V4-Flash and Qwen3-30B-A3B ran locally for the benchmark and the proposer. The benchmark is Terminal-Bench 2.0 through Harbor, and its setup has its own repository, [terminal-bench-dgx-spark](https://github.com/jasonphillip/terminal-bench-dgx-spark).

## Data

The sessions are my own work logs. I publish counts, rates and the rule text. Session ids, prompts and file paths stay private.
