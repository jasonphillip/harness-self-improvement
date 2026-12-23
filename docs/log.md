# Dated log

What was built and what was tried, in order. The commit history holds the same dates.

| Date | What happened |
|---|---|
| 2026-08-19 | Weekly review built for the local-model harness. A check runs each time the model stops and looks for the verification line that the instructions ask for. 3 of 46 checks had passed. The rule moved into the launcher, which appends it to every prompt. |
| 2026-08-22 | Session readers for four harnesses, the flags and the weekly review of flagged sessions. |
| 2026-08-25 | Nightly Terminal-Bench 2.0 run set up with 6 tasks. The first run is in the night to 26 August, and the panel goes to 12 tasks that day. |
| 2026-08-28 | 29 of the first 30 trials were invalid because the verifier crashed under emulation. From 29 August the task images are built natively and the verifiers are valid. |
| 2026-08-28 | First harness patch proposal. The first run of a proposer for skill edits gave 3 proposals, and I rejected all three. Two named the wrong skill and one was already in place. |
| 2026-09-04 | Seven proposals in a row named `retry_policy`. The proposer now sees its last five proposals, may not reuse the last three targets, sees the verifier output and must quote it. |
| 2026-09-09 | Last benchmark night: 12 nights with valid verifiers, 10 proposals, none applied. After the two proposals of 5 and 6 September the proposer wrote none. Its log holds three lines that say the target was banned or missing. |
| 2026-10-01 | Lessons load into the harness automatically. A ledger freezes the wording of each rule and holds at most 12 loaded rules, and nine rules load that day. |
| 2026-10-03 | Two more rules load. The gate for rule changes runs for the first time, and a planted bad rule is rejected. The gate is committed the next day. |
| 2026-10-07 | Signals for interrupted, denied and corrected sessions. Pattern detectors for seven rules and the before/after report. After three labelling rounds three detectors stay, with a precision of 1.00, 0.95 and 0.50. The four others score 0.0 to 0.15 and are dropped, and their rules get a judge the next day. |
| 2026-10-08 | A hosted classifier as judge for behaviour rules reaches 0.18 on 68 labelled hits and is switched off. |
| 2026-10-08 | Regression replay: 5 tasks, 3 runs each, 0 violations. Two early runs were billed to an API key (about $0.23). A run now aborts unless it uses the subscription login. |
| 2026-10-08 | With/without test: 30 of 30 runs valid, 0 violations in both arms. From this day a lesson loads only after this test shows that it helps. |
| 2026-10-08 | All stored sessions since February reviewed month by month: 2,063 main sessions by the loop's rule, 915 flagged, 374 read as digests. |
| 2026-10-08 | Replay of real sessions that had failed: 5 cases, 14 runs, 0 violations with the rule and 0 without. |
| 2026-10-08 | Claude as judge for one behaviour rule had 1 of 5 positives confirmed, so I didn't use it. |
| 2026-10-08 | Outcome labels covered 17% of sessions against the 30% the plan needed, so I dropped them. |
| 2026-10-12 to 2026-12-21 | The weekly job runs each Monday. Its replay stage ends in an error on all 11 runs, and the job exits 0. The step that writes a test task for each waiting lesson fails on every lesson. |
| 2026-11-14 | Six rules removed. A weekly maintenance job had asked, and I had said yes on 9 November. Nothing showed that they helped, and one repeated a line of my instruction file. |
| 2026-12-03 | Two more rules removed, after my yes of 30 November. Three rules stay loaded. |
| 2026-12-14 | A maintenance job fixes the path of the weekly job so that it finds the `claude` program. |
| 2026-12-22 | The step that writes test tasks is fixed. Its prompt had not named the answer format. Of the 13 waiting lessons, 11 had no test task, and 9 of those now get one. |
| 2026-12-23 | The login of the replay profile had expired. After a new login both replay tests ran again, with 30 and 10 valid runs and 0 violations. The repository goes public. |
| 2026-12-23 | Correction, the same day. The first front page repeated two numbers of the loop: 2,073 sessions "of mine", and a mistake rate that fell from 20.0 to 2.1 per 100. A recount showed that the loop counts script runs and empty files as sessions and counts hits as sessions. I started 1,254 of the 5,637 files, and that rate is 6 of 58 sessions before and 9 of 198 after. The tables, the chart and the front page now use the recount. Three code errors came out of the same check and are fixed. The Codex detector could not read compressed session files. The repeated-call flag had not fired for OpenCode and DeepSeek Harness sessions since 22 October. The tests of those two readers were missing from this repository. |
