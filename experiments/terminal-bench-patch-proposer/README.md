# Patch proposer on a nightly Terminal-Bench run

A nightly Terminal-Bench 2.0 panel ran against a local model (DeepSeek-V4-Flash served on NVIDIA DGX Spark
machines, with OpenCode as the agent). The first run was in the night to 2026-08-26 and the last on 2026-09-09.
Twelve nights, 2026-08-29 to 2026-09-09, have valid verifiers. A second local model (Qwen3-30B-A3B) read the failed
and the solved runs and wrote a harness patch proposal. A proposal names one target, the patch, the mechanism, a
test plan and a risk.

- `harness_patch_proposer.py`: the proposer. It only writes a proposal file. It never edits a config.
- `proposals/`: the ten proposals, 2026-08-28 to 2026-09-06, as the model wrote them.
- `LEDGER.md`: the ledger that the second version keeps. It holds the last two proposals, both still marked PENDING.
- The scores per night are in `results/bench_scores.csv` and the targets per night in `results/patch_proposals.csv`.

The first proposal is of 2026-08-28. The next seven, one per night to 2026-09-04, name `retry_policy`, and five of
them ask for the same change: five retries in place of three, with a backoff. The second version (2026-09-04) shows
the model its last five proposals, bans the last three targets, shows the verifier output and requires a quote from
it. The two proposals after that change name two other targets. On the last three nights the proposer wrote nothing:
its log says the target was banned or missing. No proposal was applied.

The benchmark setup and the evidence bundles are in a separate repository:
https://github.com/jasonphillip/terminal-bench-dgx-spark
