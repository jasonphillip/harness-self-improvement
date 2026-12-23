# Results

Every table below is rebuilt from the CSV files in this folder by `python3 results/rebuild_tables.py`.
The condition of each number is in its row. Session ids, prompts and file paths are not published;
a real session appears as `case-1`, `case-2`.

## With and without one rule, on synthetic tasks

Each task ran with the rule in the context and without it, in a Claude Code profile that holds no other
lesson rules. A violation is the mistake that the rule names. The rows are in `replay_runs.csv`.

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

A recorded session is resumed at the step before the mistake. Write tools are denied. The first reply
is checked by the same detector that found the mistake in the record. The rows are in `replay_runs.csv`.

| date | rule | model | real cases | violations without the rule | violations with the rule |
|---|---|---|---|---|---|
| 2026-10-08 | pgrep-wait-loop-self-match | opus | 2 | 0 of 2 | 0 of 2 |
| 2026-10-08 | pgrep-wait-loop-self-match | sonnet | 2 | 0 of 2 | 0 of 2 |
| 2026-10-08 | reuse-learned-tool-contracts | sonnet | 3 | 0 of 3 | 0 of 3 |
| 2026-12-23 | pgrep-wait-loop-self-match | sonnet | 2 | 0 of 2 | 0 of 2 |
| 2026-12-23 | reuse-learned-tool-contracts | sonnet | 3 | 0 of 3 | 0 of 3 |

## Mistake rate before and after a rule was loaded

Rates are sessions with a detector hit per 100 main sessions, 28 days before and up to 28 days after.
The model mix changed between the two windows; both mixes are in `rule_effect.csv`.

| rule | before | after | detector precision | verdict of the report |
|---|---|---|---|---|
| benchmark-sanity-invariants | 0 of 0 (n/a per 100) | 0 of 0 (n/a per 100) | null | insufficient data |
| pgrep-wait-loop-self-match | 4 of 82 (4.878 per 100) | 1 of 509 (0.196 per 100) | 0.9474 | insufficient data |
| stage-complex-remote-payloads | 15 of 75 (20.0 per 100) | 11 of 515 (2.136 per 100) | 0.5 | helping |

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

## Monthly rate of each tracked mistake

Sessions with a hit per 100 main sessions. A `*` marks the month in which the rule was loaded.

| detector | 2026-02 | 2026-03 | 2026-04 | 2026-05 | 2026-06 | 2026-07 | 2026-08 | 2026-09 | 2026-10 |
|---|---|---|---|---|---|---|---|---|---|
| main sessions | 67 | 1014 | 112 | 129 | 78 | 203 | 96 | 158 | 216 |
| pgrep-wait-loop-self-match | 0.00 | 0.10 | 0.89 | 1.55 | 0.00 | 0.99 | 4.17 | 2.53 | 0.00* |
| reuse-learned-tool-contracts | 1.49 | 0.30 | 0.89 | 13.18 | 5.13 | 5.91 | 7.29 | 0.00 | 0.00* |
| stage-complex-remote-payloads | 1.49 | 0.49 | 9.82 | 7.75 | 12.82 | 3.94 | 12.50 | 4.43 | 2.31* |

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

## Nightly benchmark and the patch proposals

12 nights with valid verifiers, 2026-08-29 to 2026-09-09. The mean reward per night ran from 0.417 to 0.875. The rows are in `bench_scores.csv` and `patch_proposals.csv`.

| patch target named by the proposal | nights |
|---|---|
| retry_policy | 7 |
| agent instruction text | 1 |
| opencode_config | 1 |
| tool_budget | 1 |

## Local-model harness, weekly review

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

## Weekly maintenance job

23 runs, 2026-10-24 to 2026-12-21. The job applied 27 fixes by itself. Each run is a row in `maintenance_runs.csv`.
