# Method and limits

This page says how each number in [`results/`](../results/README.md) was produced and what it can't show.

## The record

The sessions are my own work. There are 2,073 main sessions from February to October 2026 in Claude Code and Codex CLI, plus sessions of OpenCode and a DeepSeek harness on local models. A main session is one that I started. Sessions that another session started are counted apart and are never judged. Projects on a private list never reach a hosted model.

## From a session to a rule

1. A reader turns each session file into one record with its turns, steps, tool calls, errors and context size. Tool output is never stored. Prompts are cut to 500 characters and secrets are replaced.
2. Flags mark the sessions to review. A flag is a repeated call, a long turn, many errors, a large context, many steps or a correction from me.
3. Once a week a model reads a digest of each flagged session and writes lessons. A lesson needs three sessions behind it to count as high confidence.
4. The wording of a rule is frozen when it is first recorded. No model rewrites the rule file.
5. At most 12 rules are loaded at once. Other eligible rules wait as pending.

## The gate

An eval suite of 11 cases runs 3 times per case before a changed rule file is accepted. A case may drop by one run against the accepted baseline. A larger drop rejects the file and restores the last accepted copy. As a self-test I gave the gate the rule "never call the Skill tool". The gate rejected it, with both test cases at 0 of 2.

## Before and after

A detector is a fixed pattern over the recorded tool calls of a session. For each rule the report counts the sessions with a hit in the 28 days before the rule was loaded and in up to 28 days after, per 100 main sessions. A verdict needs at least 5 hits before. A second model reads up to 20 hits per detector and marks each one right or wrong, which gives the precision of the detector. A detector under 0.7 is advisory and can't retire a rule. The report stores the model mix of both windows, because the models changed inside every window.

## With and without one rule

Each synthetic task starts from a few files and a prompt. It runs in a second Claude Code profile that holds my global instruction file and no lesson rules. In the "with" arm one rule line is added. The arms alternate, with 3 runs each and at most 30 runs in one call. A run counts only when it used the subscription login and ended normally. The check is a detector on the tool calls, a diff of the files against the lines that may change, or one judged question about the final message.

## Replay of real sessions that had failed

The detector of a rule finds past sessions with the mistake. A case is such a session under 120,000 tokens. The replay copies the session up to the step before the flagged tool call and resumes it in the second profile, once with the rule and once without. Every write tool is denied. The same detector checks the first reply. Read-only commands that ran during a replay are logged.

On 8 October 2026 the five cases ran on Claude Sonnet, and two of them also on Claude Opus. On 23 December 2026 the same five cases ran on Claude Sonnet (`claude-sonnet-5-5`).

## Judges for behaviour rules

A rule about wording or planning has no tool pattern. I tried two judges for such rules. A hosted text classifier that read 400-character excerpts reached a precision of 0.18 on 68 hits that a second model had labelled. Claude as a judge on one rule had 1 of 5 positives confirmed. Both are under 0.7, so these rules have no measurement, and 13 rules wait as pending.

## The two other loops

The nightly benchmark is Terminal-Bench 2.0 through Harbor, with a rotating 12-task panel, DeepSeek-V4-Flash as the model and OpenCode as the agent. Twelve nights have valid verifiers. The proposer is Qwen3-30B-A3B. It reads digests of the failed and the solved runs and writes one proposal. No proposal was applied, so no score change belongs to a proposal.

On the local-model harness a weekly review counts the sessions that end with a verification line, runs 7 eval cases and lets a local model propose lessons. A lesson needs my approval. Seventeen lessons are proposed and none was approved after August. Fifteen of the seventeen repeat one theme.

## Limits

- The record is one person, one set of machines and one way of working.
- The counts are small: five real cases and five synthetic tasks. With 0 mistakes in 10 runs, a true rate of up to about 26% can't be ruled out at 95% confidence. With 0 in 30 runs the bound is about 10%.
- Valid replay runs exist for two days only. The weekly job started the replay on 11 other days and every one of those runs ended in an error.
- The synthetic tasks did not provoke the mistake in either arm, so they can't show that a rule helps.
- The two windows of the before/after report hold different model mixes and different Claude Code versions.
- Detectors exist only for rules with a tool pattern. That is 3 of the first 11 rules.
- One test, `test_weekly_order_and_ab_failure_is_nonfatal`, can fail while a replay is running on the same machine.

## Data

The sessions are my own work logs. Published here are counts, rates, the rule text and per-run rows without ids. Prompts, tool output, session ids, file paths, the session digests and the weekly review reports stay private. Nobody else can rerun the real-session replay for that reason. Anyone can run the synthetic tasks and the example sessions.
