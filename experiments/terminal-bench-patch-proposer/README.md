# Patch proposer on a nightly Terminal-Bench run

From 2026-08-25 to 2026-09-09 a 12-task Terminal-Bench 2.0 panel ran each night against a local model
(DeepSeek-V4-Flash served on NVIDIA DGX Spark machines, with OpenCode as the agent). After each night a
second local model (Qwen3-30B-A3B) read the failed and the solved runs and wrote one harness patch
proposal. A proposal names one target, the patch, the mechanism, a test plan and a risk.

- `harness_patch_proposer.py`: the proposer. It only writes a proposal file. It never edits a config.
- `proposals/`: the ten proposals, 2026-08-28 to 2026-09-06, as the model wrote them.
- `LEDGER.md`: the outcome of each proposal.
- The scores per night are in `results/bench_scores.csv` and the targets per night in `results/patch_proposals.csv`.

The first version named `retry_policy` on seven nights. The second version (2026-09-04) shows the model
its last five proposals, bans the last three targets, shows the verifier output and requires a quote
from it. The two proposals after that change name two other targets. No proposal was applied.

The benchmark setup and the evidence bundles are in a separate repository:
https://github.com/jasonphillip/terminal-bench-dgx-spark
