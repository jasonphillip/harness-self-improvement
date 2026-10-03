# harness-v1 skill eval suite

Step 9 of the harness-maintenance procedure. A small plugin that holds COPIES of 8 live skills
(search-corpus, find-first-mention, acquire-corpus, process-corpus from `~/projects/skills/skills/`;
second-opinion, vet, harness-maintenance, memory-optimizer from a second private skills folder).
Nothing under `~/.claude/` is touched. Re-copy the skills (`cp -rL`) before a run if the sources changed.

## Coverage
- 8 trigger cases (`evals/trigger-*`): natural prompt, `tool_used: Skill` grader on the skill name.
- 2 negative cases (`evals/negative-*`): arithmetic and a git question; the Skill tool must NOT fire (`arm: both`).
- Regression cases from `trace-analytics/candidates/`: none in v1. The 3 newest candidates
  (adb87bc2, 5c04faf8, 861939e8) are flagged only for LONG_TURN, ERROR_HEAVY, CONTEXT_HEAVY, MANY_STEPS.
  Those are volume metrics from long writing sessions with pasted context. No deterministic check fits.
- No LLM-judge graders.

## Run
    cd ~/projects/skills/evals/harness-v1
    env -u ANTHROPIC_API_KEY claude plugin eval . --runs 1 --model haiku --trust-plugin --no-publish \
      --json evals/results/latest.json

Cost: 10 cases x 1 run x 2 arms = 20 headless sessions, about $0.62 list price. `--model haiku` pins
every agent run. Baseline arm (no plugin) is automatic. The Skill graders count as a plugin-fired
indicator in the baseline comparison. Default is `--runs 3`; use it before trusting a change.

## Last scores (2026-10-03, haiku, --runs 1)
With plugin: 7/10 cases pass (search-corpus, acquire-corpus, process-corpus, harness-maintenance,
memory-optimizer, negative-arithmetic, negative-git). Baseline: 2/10 (the two negatives).
Failed to fire: find-first-mention, second-opinion, vet. Single run, so noisy.
acquire-corpus and memory-optimizer fired but hit max_turns 4 (run error, score still 1).

## Add a case
1. `claude plugin eval init --bare <name>` writes `evals/<name>/prompt.md` + `graders/criteria.md`.
2. Replace the prompt body. Keep `allowed_tools` with `Skill`; delete the placeholder llm grader.
3. Add `graders/<x>.md` with `type: tool_used`, `tool: Skill`, `input_match` on the skill name
   (copy `evals/trigger-vet/graders/skill-fired.md`). Copy the skill into `skills/` if new.
4. Test with `--case <name> --runs 1`.
