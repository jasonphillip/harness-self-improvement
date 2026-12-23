# Harness self-improvement

**I built a loop that writes its own harness rules from my coding-agent sessions. After four months I can't show that one of its rules helped.**

I'll say that first. The loop loaded 11 rules in October 2026. I tested four of them with the rule and without it, and the mistake did not happen either way. Two of the mistakes I could count became rarer after their rules were loaded, but the mix of models in my sessions changed in the same weeks. By December I had removed eight of the eleven rules. The loop's own report called one rule helpful, and its numbers were wrong. The patch proposer I ran on a nightly benchmark named the same target in seven of its ten proposals. My weekly replay job failed eleven times in a row before I caught it.

What I think is worth your time is the pipeline that showed all of this. It has readers for four harnesses, and each week it wrote rules from my Claude Code and Codex CLI sessions. It gates each change of the rule file. It replays a session that had failed from just before the mistake, with the rule and without it. I built it alone from August to October 2026, using LLMs, on NVIDIA DGX Spark machines. The replay first ran on 8 October 2026. The closest published study I have found was submitted 15 days later. It replayed five past failures, and in three of the four that finished the failure did not come back, with the fix or without it.

The code was private until 23 December 2026, when I published this repository. The commit history keeps the original dates. The first commit of the loop is dated 22 August 2026.

![Sessions with each of three tracked mistakes per 100 sessions I started, by month, February to December 2026. The rules were loaded on 1 and 3 October. One mistake was already at zero in September.](docs/media/mistake-rate-by-month.png)

Two of the three mistakes became rarer after the rules were loaded. I don't credit the rules for that. Claude Opus 5.5 went from a tenth to a half of the model replies in my sessions in the same weeks. The third mistake was at zero a month before its rule was loaded, and it stayed at zero after I removed the rule. The chart starts in February because my stored sessions start on 23 February 2026. The loop was built from August and ran its detectors back over those sessions.

## The eleven rules

| Rule | Mistakes without the rule / with the rule | Sessions with the mistake, before / after | On 23 December |
|---|---|---|---|
| Avoid self-matching watchers | 0 of 18 / 0 of 18 | 4 of 67 / 1 of 193 (6.0 and 0.5 per 100) | loaded |
| Reuse learned tool contracts | 0 of 12 / 0 of 12 | 0 of 58 / 0 of 198 | removed 14 November |
| Keep the requested edit scope | 0 of 6 / 0 of 6 | no detector | removed 14 November |
| Report outcomes before machinery | 0 of 6 / 0 of 6 | no detector | removed 14 November |
| Stage complex remote payloads | not tested | 6 of 58 / 9 of 198 (10.3 and 4.5 per 100) | loaded |
| Benchmark sanity invariants | not tested | no detector | loaded |
| Five other rules | not tested | no detector | removed 14 November (three) and 3 December (two) |

The second column adds up every run of 8 October and 23 December, on synthetic tasks and on real sessions that had failed. The third column counts the sessions I started in the 28 days before the rule was loaded and in the 28 days after. Each rule is a row in [`results/README.md`](results/README.md).

## What did not work

No test showed that a rule helped. I took five real sessions in which the agent had made a tracked mistake between March and July. I cut each session just before the mistaken tool call and let Claude Sonnet continue from there, once with the rule and once without it. Sonnet made the mistake in 0 of 10 runs without the rule and in 0 of 10 with it. Half of those runs are from 8 October and half from 23 December. Five synthetic tasks gave 0 of 30 and 0 of 30. A test with no mistake in either arm can't show that a rule helps. It shows that the rule was not needed at that point.

The loop's own report was wrong. It called one rule helpful, with 20.0 mistakes per 100 sessions before and 2.1 after. It had counted hits and not sessions. It had also counted every run that a script started as a session. By the loop's rule there were 5,637 sessions from 23 February to 22 December. I started 1,254 of them. Scripts and other sessions started the rest, or the files were empty, and no tracked mistake was in any of those. Counted over the sessions I started, that rule goes from 6 of 58 sessions to 9 of 198. Chance alone gives a difference of that size about one time in nine, and its detector is right half the time. I found this on 23 December, when I checked the numbers for this page.

One count did fall by more than chance explains. The self-matching mistake was in 4 of 67 sessions before its rule was loaded and in 1 of 193 after, and chance gives that about one time in sixty. I still can't credit the rule. The mix of models changed in the same weeks. In the replay of the two real sessions with that mistake, the model did not repeat it without the rule.

I could not count the behaviour rules in real sessions. The judge I used reached a precision of 0.18 on 68 labelled hits, and I had set 0.7 as the least I would accept. Thirteen more lessons wait. A lesson now loads only after a with/without test shows that it helps, and none has passed.

The proposer repeated itself. A local model read the failures of a nightly Terminal-Bench 2.0 run and wrote ten harness patch proposals. Seven in a row named the same target, and five of those asked for the same change, five retries in place of three with a backoff. No proposal was applied.

The weekly job failed without telling me. Every replay run from 12 October to 21 December ended in an error, and the job still exited 0. It could not find the `claude` program at first, and later the login of its replay profile had expired. In the same weeks the step that writes a test task for each waiting lesson failed on every lesson.

## What worked

| Step | Result | Condition |
|---|---|---|
| Lessons written from sessions | 33 written, 11 loaded as rules | weekly reviews from August to December 2026, and one review of all stored sessions on 8 October |
| Gate before a rule file goes live | a planted bad rule was rejected | 2 cases, 2 runs each, Claude Sonnet |
| One rule moved from the instruction file into the launcher | 3 of 46 checks passed before, 5 of 8 in the first week after, and 67% to 86% in the 13 weekly reviews since | DeepSeek-V4-Flash in OpenCode, and the launcher appends the rule to every prompt |
| The replay | the same five sessions gave the same answer on two dates | 8 October and 23 December 2026 |
| The recount | it reproduced the loop's numbers, then showed what they had counted | 23 December 2026 |

The replay is the part I would keep. It showed me which rules I can drop. The result numbers on this page are rows in the CSV files under [`results/`](results/README.md), and one script rebuilds the tables there. The method and its limits are in [`docs/method.md`](docs/method.md), the dated log is in [`docs/log.md`](docs/log.md), and the source of each idea is in [`docs/prior-work.md`](docs/prior-work.md).

## The pipeline

**Rules from my own sessions.** Readers for four harnesses put each session into one record. Flags such as a repeated call, many errors or a correction from me mark the sessions that a model reviews each week. The model writes a lesson when a mistake repeats. A gate runs an eval suite before a changed rule file goes live. For a rule with a tool pattern, a detector counts the sessions with the mistake before the rule was loaded and after. The replay resumes a recorded session at the last step before the mistake, once with the rule in the context and once without. Code is in [`lib/trace_analytics/`](lib/trace_analytics) and [`skills/trace-triage/`](skills/trace-triage).

**Patches proposed from a nightly benchmark.** A local model ran a Terminal-Bench 2.0 panel each night, and twelve nights have valid verifiers. A second local model read the failures and wrote the proposals. After the seventh proposal for one target I showed the proposer its own history and banned its last three targets, and the next two proposals named two other targets. The proposer and its ten proposals are in [`experiments/terminal-bench-patch-proposer/`](experiments/terminal-bench-patch-proposer).

**Weekly review on a local-model harness.** A check runs each time the model stops and looks for the verification line that the instructions ask for. The review found that 3 of 46 checks had passed. I moved that rule into the launcher, which now appends it to every prompt. The weekly numbers since then are in [`results/local_harness_scoreboard.csv`](results/local_harness_scoreboard.csv).

## Run it

It needs Python 3 (tested on 3.13) and the packages in `requirements-dev.txt`.

```bash
python3 -m pytest -q skills/trace-triage tests evals/harness-v1/scripts    # 348 tests
bin/trace-analytics --format claude --root examples/claude-projects --since all --dry-run --no-cache --no-judge
bin/trace-analytics --format claude --since 7d --dry-run --no-judge        # your own Claude Code sessions
python3 results/recount_sessions.py --out /tmp/recount                     # who started your sessions
python3 results/rebuild_tables.py
```

The with/without test needs Claude Code and a second profile that holds no rules of your own (`CLAUDE_CONFIG_DIR=~/.claude-replay claude`, then `/login`):

```bash
TRACE_WIKI=examples/wiki TRACE_REPLAY_STATE=/tmp/replay.jsonl bin/trace-triage replay --ab --slug freeze-requested-delta --runs 1
```

## Dates

| Date | What |
|---|---|
| 2026-08-19 | weekly review starts on the local-model harness (its results are here, its code is not) |
| 2026-08-22 | first commit of the loop: session readers for four harnesses |
| 2026-08-25 | nightly Terminal-Bench run is set up, and the patch proposer follows on 28 August |
| 2026-10-01 | rules load into the harness automatically, and nine rules load |
| 2026-10-03 | two more rules load, and the gate for rule changes runs for the first time |
| 2026-10-07 | detectors for the rules with a tool pattern, and the before/after report |
| 2026-10-08 | with/without test, and the replay of real sessions that had failed |
| 2026-11-14 | six rules removed |
| 2026-12-03 | two more rules removed |
| 2026-12-23 | both replay tests run again, the sessions are recounted, and the repository goes public |

A search on 23 December 2026 found no earlier public record of this replay on one person's real sessions. The closest study it found is [arXiv 2610.32578](https://arxiv.org/abs/2610.32578), submitted on 23 October 2026. [`docs/prior-work.md`](docs/prior-work.md) says what it found.

The loops and the local models ran on three NVIDIA DGX Spark machines (GB10, arm64). Of the sessions I started, 94% were recorded on DGX Spark machines and the rest on a laptop and a Windows PC. The rules were written from Claude Code and Codex CLI sessions. The readers for OpenCode and DeepSeek Harness (`dsh`) run each week on a second machine. Claude Sonnet ran the replays, with Claude Opus on two cases. Claude Opus 4.6, Claude Opus 4.7 and Claude Fable 5 had made the mistakes in those five sessions. DeepSeek-V4-Flash and Qwen3-30B-A3B ran locally for the benchmark and the proposer. The benchmark is Terminal-Bench 2.0 through Harbor, and its setup has its own repository, [terminal-bench-dgx-spark](https://github.com/jasonphillip/terminal-bench-dgx-spark).

## Data

The sessions are my own work logs. I publish counts, rates and the rule text. Session ids, prompts and file paths stay private.
