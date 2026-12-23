# Method and limits

This page says how each number in [`results/`](../results/README.md) was produced and what it can't show.

## The record

The sessions are my own work. The rule loop read my Claude Code and Codex CLI sessions. The readers for OpenCode and DeepSeek Harness (`dsh`) run each week on a second machine, on sessions of local models, and the OpenCode numbers go to the weekly review of the local-model harness.

The loop calls every session file that is not a subagent's a main session. By that rule there are 5,637 main sessions from 23 February to 22 December 2026. I started 1,254 of them. A script started 2,964 as batch jobs, eval runs, judge runs and timers. Another session started 854, and all of those are Codex runs that a Claude Code session started. The other 565 files are empty. No tracked mistake was found in a file that I did not start.

The tables in `results/` count the sessions that I started and that hold at least one prompt: 1,192 sessions. [`results/recount_sessions.py`](../results/recount_sessions.py) makes that count. Claude Code writes how a session was started into the file (`entrypoint`). Older files have no such field, and for those the script reads the first line. On the 550 files that carry both signals the two agree every time. [`lib/trace_analytics/origin.py`](../lib/trace_analytics/origin.py) holds the rule and its test.

Projects on a private list never reach a hosted model.

## From a session to a rule

1. A reader turns each session file into one record with its turns, steps, tool calls, errors and context size. Tool output is never stored. Prompts are cut to 500 characters and secrets are replaced.
2. Flags mark the sessions to review. A flag is a repeated call, a long turn, many errors, a large context, many steps or a correction from me.
3. Once a week a model reads a digest of each flagged session and writes lessons. A lesson needs three sessions behind it to count as high confidence.
4. The wording of a rule is frozen when it is first recorded. No model rewrites the rule file.
5. At most 12 rules are loaded at once.
6. Since 8 October 2026 a lesson loads only after a with/without test shows that it helps. Until then it waits as pending. No lesson has passed, so no rule has loaded since 3 October.

On 8 October the loop also reviewed every stored session since February, month by month: 2,063 main sessions by its own rule, 915 flagged, 374 read as digests.

## The gate

An eval suite of 11 cases runs 3 times per case before a changed rule file is accepted. A case may drop by one run against the accepted baseline. A larger drop rejects the file and restores the last accepted copy. As a self-test I gave the gate the rule "never call the Skill tool". The gate rejected it, with both test cases at 0 of 2.

## Before and after

A detector is a fixed pattern over the recorded tool calls of a session. Three of the eleven loaded rules have one. For each of them the tables count the sessions with a hit in the 28 days before the rule was loaded and in the 28 days after, over the Claude Code sessions on the main machine that I started. A second model read up to 20 hits per detector and marked each one right or wrong, which gives the precision of the detector. A detector under 0.7 is advisory and can't retire a rule. The exact test is Fisher's, two-sided.

The loop has its own before/after report, and that report was wrong in two ways. It counted hits, and the 15 hits before the rule were in 6 sessions. It counted every main session. I had started 61 of its 75 files in the window before and 202 of its 515 files in the window after. For one rule it printed 20.0 per 100 before and 2.1 after, and the verdict "helping". The recount gives 6 of 58 sessions before and 9 of 198 after. The report in the code still counts that way. `results/rule_effect.csv` holds both counts.

## With and without one rule

Each synthetic task starts from a few files and a prompt. It runs in a second Claude Code profile that holds my global instruction file and no lesson rules. In the "with" arm one rule line is added. The arms alternate, with 3 runs each and at most 30 runs in one call. A run counts only when it used the subscription login and ended normally. The check is a detector on the tool calls, a diff of the files against the lines that may change, or one judged question about the final message.

## Replay of real sessions that had failed

The detector of a rule finds past sessions with the mistake. A case is such a session under 120,000 tokens. The replay copies the session up to the tool call that held the mistake, without that call, and lets the model continue in the second profile, once with the rule and once without. Every write tool is denied. The same detector checks the first reply. Read-only commands that ran during a replay are logged.

The five cases are sessions of March, May and July 2026. Claude Opus 4.6, Claude Opus 4.7 and Claude Fable 5 made the mistakes then. On 8 October 2026 the five cases ran on Claude Sonnet, and two of them also on Claude Opus. On 23 December 2026 the same five cases ran on Claude Sonnet (`claude-sonnet-5-5`).

## Judges for behaviour rules

A rule about wording or planning has no tool pattern. I tried two judges for such rules. A hosted text classifier that read 400-character excerpts reached a precision of 0.18 on 68 hits that a second model had labelled. Claude as a judge on one rule had 1 of 5 positives confirmed. Both are under 0.7, so these rules have no count in real sessions. Thirteen lessons wait as pending.

## The two other loops

The nightly benchmark is Terminal-Bench 2.0 through Harbor, with a rotating 12-task panel, DeepSeek-V4-Flash as the model and OpenCode as the agent. Twelve nights have valid verifiers, eleven with 12 trials and one with 8. On the three nights before them the verifier crashed in 29 of 30 trials, and those nights are not in the result file. The proposer is Qwen3-30B-A3B. It reads digests of the failed and the solved runs and writes one proposal, and it wrote ten of them. No proposal was applied, so no score change belongs to a proposal.

On the local-model harness a check runs each time the model stops. It passes when the last message holds a verification line. A weekly review counts the checks that passed, runs 7 eval cases and lets a local model propose lessons. A lesson needs my approval. Seventeen lessons are proposed and none was approved after August. Fifteen of the seventeen repeat one theme.

## Limits

- The record is one person, one set of machines and one way of working.
- The counts are small: five real cases and five synthetic tasks. With 0 mistakes in 10 runs, a true rate of up to about 26% can't be ruled out at 95% confidence. With 0 in 30 runs the bound is about 10%.
- No test had a mistake in either arm. Such a test can show that a rule was not needed there. It can't show what the rule does when a model would make the mistake.
- The replays ran on Claude Sonnet, and on Claude Opus for two cases. Other models made the first mistakes, and Claude Fable 5.1 and Claude Opus 5.5 wrote most of the replies in my own sessions of October. The replay did not test Fable 5.1.
- The replay runs in the current Claude Code version. A mistake can go away because the tool changed, not the model.
- Valid replay runs exist for two days only. The weekly job started the replay on 11 other days and every one of those runs ended in an error.
- The two windows of the before/after count hold different model mixes and different Claude Code versions. I also changed my instruction file in those weeks.
- My sessions are not independent draws, so the exact test understates the uncertainty.
- The detector of one rule is right half the time (20 labelled hits).
- Detectors exist only for rules with a tool pattern. That is 3 of the 11 loaded rules.
- The first month of the monthly table holds 6 days and the last month 22 days.
- One test, `test_weekly_order_and_ab_failure_is_nonfatal`, can fail while a replay is running on the same machine.

## Data

The sessions are my own work logs. Published here are counts, rates, the rule text and per-run rows without ids. Prompts, tool output, session ids, file paths, the session digests and the weekly review reports stay private. Nobody else can rerun the real-session replay or the recount for that reason. Anyone can run the synthetic tasks and the example sessions.
