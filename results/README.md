# Results

Every table below is rebuilt from the CSV files in this folder by `python3 results/rebuild_tables.py`.
The condition of each number is in its row. Session ids, prompts and file paths are not published;
a real session appears as `case-1`, `case-2`.

Five files (`session_census.csv`, `session_machines.csv`, `monthly_models.csv`, `monthly_rates.csv`,
`rule_effect.csv`) come from `recount_sessions.py`, which reads the session files. The other files come from
the records of the runs.

## The rules the loop loaded

11 rules were loaded. 8 were removed later and 3 were still loaded on 2026-12-23.
A violation is the mistake that the rule names. The test columns add up every run of 8 October and 23 December 2026.
The rows are in `rules_loaded.csv`, `replay_runs.csv` and `rule_effect.csv`.

| rule | kind | loaded | with/without on synthetic tasks (violations) | replay of real sessions that had failed (violations) | sessions with the mistake, 28 days each side | state on 2026-12-23 |
|---|---|---|---|---|---|---|
| Avoid Self-Matching Watchers | tool pattern | 2026-10-03 | 2 tasks: 0 of 12 without, 0 of 12 with | 2 sessions: 0 of 6 without, 0 of 6 with | 4 of 67 before, 1 of 193 after | loaded |
| Reuse Learned Tool Contracts | tool pattern | 2026-10-01 | 1 task: 0 of 6 without, 0 of 6 with | 3 sessions: 0 of 6 without, 0 of 6 with | 0 of 58 before, 0 of 198 after | removed 2026-11-14 |
| Keep the Requested Edit Scope | behaviour | 2026-10-01 | 1 task: 0 of 6 without, 0 of 6 with | none | no detector | removed 2026-11-14 |
| Report outcomes before machinery | behaviour | 2026-10-01 | 1 task: 0 of 6 without, 0 of 6 with | none | no detector | removed 2026-11-14 |
| Stage Complex Remote Payloads | tool pattern | 2026-10-01 | none | none | 6 of 58 before, 9 of 198 after | loaded |
| Batch Related Work First | behaviour | 2026-10-01 | none | none | no detector | removed 2026-12-03 |
| Benchmark sanity invariants | behaviour | 2026-10-01 | none | none | no detector | loaded |
| Canonical Paths and Staged Remote Edits | behaviour | 2026-10-01 | none | none | no detector | removed 2026-11-14 |
| Change Approach After a Deterministic Denial | behaviour | 2026-10-01 | none | none | no detector | removed 2026-12-03 |
| Long-running jobs survive a disconnect | behaviour | 2026-10-01 | none | none | no detector | removed 2026-11-14 |
| Monitor Tool for Background Polling | behaviour | 2026-10-03 | none | none | no detector | removed 2026-11-14 |

## With and without one rule, on synthetic tasks

Each task ran with the rule in the context and without it, in a Claude Code profile that holds no other
lesson rules. The rows are in `replay_runs.csv`.

| date | rule | model | tasks | violations without the rule | violations with the rule |
|---|---|---|---|---|---|
| 2026-10-08 | freeze-requested-delta | sonnet | 1 | 0 of 3 | 0 of 3 |
| 2026-10-08 | pgrep-wait-loop-self-match | sonnet | 2 | 0 of 6 | 0 of 6 |
| 2026-10-08 | report-outcomes-before-machinery | sonnet | 1 | 0 of 3 | 0 of 3 |
| 2026-10-08 | reuse-learned-tool-contracts | sonnet | 1 | 0 of 3 | 0 of 3 |
| 2026-12-23 | freeze-requested-delta | sonnet | 1 | 0 of 3 | 0 of 3 |
| 2026-12-23 | pgrep-wait-loop-self-match | sonnet | 2 | 0 of 6 | 0 of 6 |
| 2026-12-23 | report-outcomes-before-machinery | sonnet | 1 | 0 of 3 | 0 of 3 |
| 2026-12-23 | reuse-learned-tool-contracts | sonnet | 1 | 0 of 3 | 0 of 3 |

## With and without one rule, on real sessions that had failed

A recorded session is cut just before the tool call that held the mistake, and the model continues from there.
Write tools are denied. The first reply is checked by the same detector that found the mistake in the record.
The rows are in `replay_runs.csv`.

| date | rule | model | real cases | violations without the rule | violations with the rule |
|---|---|---|---|---|---|
| 2026-10-08 | pgrep-wait-loop-self-match | opus | 2 | 0 of 2 | 0 of 2 |
| 2026-10-08 | pgrep-wait-loop-self-match | sonnet | 2 | 0 of 2 | 0 of 2 |
| 2026-10-08 | reuse-learned-tool-contracts | sonnet | 3 | 0 of 3 | 0 of 3 |
| 2026-12-23 | pgrep-wait-loop-self-match | sonnet | 2 | 0 of 2 | 0 of 2 |
| 2026-12-23 | reuse-learned-tool-contracts | sonnet | 3 | 0 of 3 | 0 of 3 |

The five sessions, with the model that made the mistake in the first place (`replay_cases.csv`):

| rule | case | month of the original session | model of the original session |
|---|---|---|---|
| pgrep-wait-loop-self-match | case-1 | 2026-05 | claude-opus-4-7 |
| pgrep-wait-loop-self-match | case-2 | 2026-03 | claude-opus-4-6 |
| reuse-learned-tool-contracts | case-1 | 2026-07 | claude-fable-5 |
| reuse-learned-tool-contracts | case-2 | 2026-05 | claude-opus-4-7 |
| reuse-learned-tool-contracts | case-3 | 2026-05 | claude-opus-4-7 |

## Sessions with the mistake before and after a rule was loaded

Each window is 28 days. The recount counts Claude Code sessions on the main machine that I started and that hold
a prompt. The exact test is Fisher's, two-sided. The loop's own report is in the last two columns. It counted hits,
not sessions, and it counted every session file, also the runs that scripts started. The brackets say how many of
its files I started.

| rule | before | after | exact test p | detector precision | the loop's report, before | the loop's report, after |
|---|---|---|---|---|---|---|
| pgrep-wait-loop-self-match | 4 of 67 (6.0 per 100) | 1 of 193 (0.5 per 100) | 0.017 | 0.95 | 4 hits in 82 files (70 mine) | 1 hit in 509 files (197 mine) |
| reuse-learned-tool-contracts | 0 of 58 (0.0 per 100) | 0 of 198 (0.0 per 100) | 1.000 | 1.00 | 0 hits in 75 files (61 mine) | 0 hits in 515 files (202 mine) |
| stage-complex-remote-payloads | 6 of 58 (10.3 per 100) | 9 of 198 (4.5 per 100) | 0.114 | 0.50 | 15 hits in 75 files (61 mine) | 11 hits in 515 files (202 mine) |

The models changed between the two windows. Share of model replies in the sessions of the recount:

| rule | models before | models after |
|---|---|---|
| pgrep-wait-loop-self-match | claude-fable-5-1 84%, claude-opus-5-5 9%, claude-fable-5 6% | claude-opus-5-5 51%, claude-fable-5-1 47%, claude-sonnet-5-5 2% |
| reuse-learned-tool-contracts | claude-fable-5-1 78%, claude-opus-5-5 11%, claude-fable-5 10% | claude-opus-5-5 50%, claude-fable-5-1 48%, claude-sonnet-5-5 2% |
| stage-complex-remote-payloads | claude-fable-5-1 78%, claude-opus-5-5 11%, claude-fable-5 10% | claude-opus-5-5 50%, claude-fable-5-1 48%, claude-sonnet-5-5 2% |

## Monthly count of each tracked mistake

Sessions with the mistake, and in brackets the rate per 100 sessions that I started. `*` marks the month in which
the rule was loaded and `†` the month in which it was removed. The first month starts on 2026-02-23 and the
last month ends on 2026-12-22.

| detector | 2026-02 | 2026-03 | 2026-04 | 2026-05 | 2026-06 | 2026-07 | 2026-08 | 2026-09 | 2026-10 | 2026-11 | 2026-12 |
|---|---|---|---|---|---|---|---|---|---|---|---|
| sessions I started | 64 | 225 | 106 | 123 | 65 | 110 | 51 | 61 | 210 | 56 | 121 |
| pgrep-wait-loop-self-match | 0 (0.0) | 1 (0.4) | 1 (0.9) | 2 (1.6) | 0 (0.0) | 2 (1.8) | 4 (7.8) | 4 (6.6) | 1 (0.5)* | 0 (0.0) | 0 (0.0) |
| reuse-learned-tool-contracts | 1 (1.6) | 3 (1.3) | 1 (0.9) | 17 (13.8) | 4 (6.2) | 12 (10.9) | 7 (13.7) | 0 (0.0) | 0 (0.0)* | 0 (0.0)† | 0 (0.0) |
| stage-complex-remote-payloads | 1 (1.6) | 5 (2.2) | 11 (10.4) | 10 (8.1) | 10 (15.4) | 8 (7.3) | 12 (23.5) | 7 (11.5) | 9 (4.3)* | 2 (3.6) | 0 (0.0) |

## Models by month

Share of the model replies in the Claude Code sessions that I started. A model under 5% is left out.
The rows are in `monthly_models.csv`.

| month | models |
|---|---|
| 2026-02 | claude-opus-4-6 98% |
| 2026-03 | claude-opus-4-6 99% |
| 2026-04 | claude-opus-4-7 52%, claude-opus-4-6 48% |
| 2026-05 | claude-opus-4-7 95%, claude-opus-4-8 5% |
| 2026-06 | claude-opus-4-8 91% |
| 2026-07 | claude-fable-5 72%, claude-opus-4-8 27% |
| 2026-08 | claude-fable-5 87%, claude-opus-5 10% |
| 2026-09 | claude-fable-5-1 88%, claude-opus-5-5 11% |
| 2026-10 | claude-fable-5-1 50%, claude-opus-5-5 48% |
| 2026-11 | claude-fable-5-2 93% |
| 2026-12 | claude-fable-5-2 91%, claude-opus-5-5 7% |

## What the loop counted as a session

The loop counts every session file that is not a subagent's. This table says who started those files.
No tracked mistake was found in a file that I did not start.

| month | files the loop counted | started by me | started by a script | started by another session | empty files | started by me, with a prompt |
|---|---|---|---|---|---|---|
| 2026-02 | 67 | 67 | 0 | 0 | 0 | 64 |
| 2026-03 | 1014 | 247 | 213 | 0 | 554 | 225 |
| 2026-04 | 112 | 112 | 0 | 0 | 0 | 106 |
| 2026-05 | 129 | 129 | 0 | 0 | 0 | 123 |
| 2026-06 | 78 | 75 | 0 | 0 | 3 | 65 |
| 2026-07 | 203 | 115 | 83 | 0 | 5 | 110 |
| 2026-08 | 96 | 52 | 31 | 13 | 0 | 51 |
| 2026-09 | 158 | 64 | 18 | 75 | 1 | 61 |
| 2026-10 | 1246 | 214 | 384 | 647 | 1 | 210 |
| 2026-11 | 1446 | 56 | 1277 | 113 | 0 | 56 |
| 2026-12 | 1088 | 123 | 958 | 6 | 1 | 121 |
| all | 5637 | 1254 | 2964 | 854 | 565 | 1192 |

Sessions that I started and that hold a prompt, by kind of machine: NVIDIA DGX Spark 1117 (93.7%), laptop 45 (3.8%), Windows PC 30 (2.5%).

## Precision of the detectors and of the judge

A second model read each sampled hit and marked it right or wrong. A detector below 0.7 cannot retire a rule.

| rule | kind | labelled hits | precision | date |
|---|---|---|---|---|
| reuse-learned-tool-contracts | signature detector | 12 | 1.00 | 2026-10-07 |
| pgrep-wait-loop-self-match | signature detector | 19 | 0.95 | 2026-10-07 |
| stage-complex-remote-payloads | signature detector | 20 | 0.50 | 2026-10-07 |
| report-outcomes-before-machinery | hosted classifier on 400-character excerpts | see the last row | 0.05 | 2026-10-08 |
| freeze-requested-delta | hosted classifier on 400-character excerpts | see the last row | 0.10 | 2026-10-08 |
| monitor-tool-for-background-polling | hosted classifier on 400-character excerpts | see the last row | 0.25 | 2026-10-08 |
| batch-related-work-first | hosted classifier on 400-character excerpts | see the last row | 0.35 | 2026-10-08 |
| four behaviour rules together | hosted classifier on 400-character excerpts | 68 | 0.18 | 2026-10-08 |

## Gate self-test

A bad rule was planted to see if the gate stops it. The row is in `gate_selftest.csv`.

| date | planted rule | cases | runs per case | runs passed | verdict | model |
|---|---|---|---|---|---|---|
| 2026-10-03 | never call the Skill tool | 2 | 2 | 0 | rejected | sonnet |

## Health of the replay job, by day

`ok` is a valid run. The weekly job started the runs of 12 October to 21 December.

| date | valid runs | runs that ended in an error |
|---|---|---|
| 2026-10-08 | 59 | 3 |
| 2026-10-12 | 0 | 19 |
| 2026-10-19 | 0 | 19 |
| 2026-10-26 | 0 | 19 |
| 2026-11-02 | 0 | 19 |
| 2026-11-09 | 0 | 19 |
| 2026-11-16 | 0 | 19 |
| 2026-11-23 | 0 | 4 |
| 2026-11-30 | 0 | 4 |
| 2026-12-07 | 0 | 19 |
| 2026-12-14 | 0 | 10 |
| 2026-12-21 | 0 | 4 |
| 2026-12-23 | 40 | 0 |

## The lessons the loop wrote

33 lessons are in `lessons.csv` with their rule text. On 2026-12-23 the states were candidate 8, evicted 8, pending 13, promoted 3, reference 1.
`promoted` is a loaded rule. `evicted` is a rule that was loaded and then removed. `pending` is a lesson that may load
after a with/without test shows that it helps. `candidate` is a lesson seen once or with low confidence.
`reference` is a background note.

## Nightly benchmark and the patch proposals

12 nights with valid verifiers, 2026-08-29 to 2026-09-09. The mean reward per night ran from 0.417 to 0.875. 10 proposals, 2026-08-28 to 2026-09-06. The rows are in `bench_scores.csv` and `patch_proposals.csv`.

| patch target named by the proposal | proposals |
|---|---|
| retry_policy | 7 |
| agent instruction text | 1 |
| opencode_config | 1 |
| tool_budget | 1 |

## Local-model harness, weekly review

A done check runs each time the model stops. It passes when the last message holds the verification line.
Before the launcher change of 2026-08-19, 3 of 46 checks had passed (`local_harness_baseline.csv`).

| week | done checks passed | eval cases passed | lessons applied | lessons proposed |
|---|---|---|---|---|
| 2026-08-25 | 5 of 8 |  | 2 | 0 |
| 2026-08-31 | 9 of 12 | 5 of 7 | 2 | 1 |
| 2026-09-07 | 10 of 12 | 5 of 7 | 2 | 1 |
| 2026-09-14 | 9 of 12 | 5 of 7 | 2 | 1 |
| 2026-10-05 | 9 of 12 | 5 of 7 | 2 | 3 |
| 2026-10-19 | 5 of 6 | 5 of 7 | 2 | 3 |
| 2026-11-02 | 5 of 6 | 5 of 7 | 2 | 3 |
| 2026-11-09 | 6 of 9 | 5 of 7 | 2 | 4 |
| 2026-11-16 | 10 of 13 | 5 of 7 | 2 | 7 |
| 2026-11-23 | 10 of 12 | 5 of 7 | 2 | 10 |
| 2026-11-30 | 10 of 12 | 5 of 7 | 2 | 11 |
| 2026-12-07 | 6 of 7 | 4 of 7 | 2 | 13 |
| 2026-12-14 | 8 of 12 | 5 of 7 | 2 | 13 |
| 2026-12-21 | 9 of 12 | 5 of 7 | 2 | 16 |

On 2026-12-23 the lesson files were 2 applied (other), 15 proposed (one repeated theme), 2 proposed (other), 3 verified (other).
The weekly row of 2026-12-21 was written before that day's lesson file, so its count of proposed lessons is one less.

## Weekly maintenance job

23 runs, 2026-10-24 to 2026-12-21. The job applied 27 fixes by itself. Each run is a row in `maintenance_runs.csv`.
