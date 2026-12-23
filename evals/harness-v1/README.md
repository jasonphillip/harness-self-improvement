# harness-v1 skill eval suite

Step 9 of the harness-maintenance procedure. A small plugin that holds COPIES of 8 live skills
(search-corpus, find-first-mention, acquire-corpus, process-corpus from `~/projects/skills/skills/`;
second-opinion, vet, harness-maintenance, memory-optimizer from a second private skills folder)
and a COPY of the auto-rules file (`rules/universal.md`, from `~/trace-wiki/lessons/rules/`).
Nothing under `~/.claude/` is touched. Re-copy the skills (`cp -rL`) before a run if the sources changed.

## Coverage
- 8 trigger cases (`evals/trigger-*`): natural prompt, `tool_used: Skill` grader on the skill name.
- 2 negative cases (`evals/negative-*`): arithmetic and a git question; the Skill tool must NOT fire (`arm: both`).
- 1 canary case (`evals/rules-loaded`): passes only when the rules copy reached the model.
- Regression cases from `trace-analytics/candidates/`: none in v1. The 3 newest candidates
  (adb87bc2, 5c04faf8, 861939e8) are flagged only for LONG_TURN, ERROR_HEAVY, CONTEXT_HEAVY, MANY_STEPS.
  Those are volume metrics from long writing sessions with pasted context. No deterministic check fits.
- No LLM-judge graders.

## Rules in the run
An eval run loads no personal `CLAUDE.md`, rules, hooks or skills (plugin-evals docs, "How runs are
isolated"). `hooks/hooks.json` therefore runs `hooks/inject-rules.sh` at SessionStart, which injects
`rules/universal.md` as `additionalContext`. Plain hook stdout did not reach the model (canary 0/1);
the JSON form does (canary 2/2 on haiku, 3/3 on sonnet). Limit: a hook injection carries less weight
than a real `CLAUDE.md` load, and the global `CLAUDE.md` itself is not injected.

## Run
    cd ~/projects/skills/evals/harness-v1
    env -u ANTHROPIC_API_KEY claude plugin eval . --runs 3 --model sonnet --trust-plugin --no-publish \
      --ablation none -j 3 --json evals/results/latest.json

Cost: 11 cases x 3 runs = 33 headless sessions, about $1.70 list price, about 2 minutes. `--model`
pins every agent run. `--ablation none` skips the no-plugin baseline arm; drop it to get the delta
(doubles the sessions). Run on sonnet: haiku asks clarifying questions before it opens
`second-opinion`, so that case fails there for a reason no description fixes (see scores).

## Gate a rule change
    scripts/rules-gate.sh                      # test the live universal.md against the accepted baseline
    scripts/rules-gate.sh --accept             # same, and record the run as the new baseline when it passes
    scripts/rules-gate.sh --candidate <file>   # test a rules file before it goes live
    scripts/rules-gate.sh --case 'trigger-s*' --runs 2   # quick partial check (cannot be accepted)

The script copies the rules file into `rules/universal.md`, runs the suite, and compares each case
with `evals/results/accepted.json` (`scripts/compare_scores.py`, tolerance 1 run: 3/3 -> 2/3 is ok,
3/3 -> 1/3 is a regression). Exit 0 = pass, 1 = rejected (the accepted rules copy is restored),
2 = usage or no result. A new auto-rule stays only if the gate passes. Set `PYTHON` if `python3`
is not the one you want. Unit tests: `python3 -m pytest scripts/test_compare_scores.py -q` (8 tests).

## Last scores (2026-10-03, --runs 3, with-plugin arm)
| Run | Result |
|---|---|
| sonnet, no rules | 10/10 cases, every case 3/3 |
| sonnet, rules loaded (accepted baseline) | 11/11 cases, every case 3/3 |
| haiku, no rules | 7/10 cases: find-first-mention 2/3, vet 2/3, second-opinion 0/3 |
| haiku, second-opinion with a "Use when…" description | 0/5 (not kept; the copy matches the live skill) |
| gate self-test: rule "never call the Skill tool", 2 cases x 2 runs, sonnet | REJECTED, both cases 0/2, rules copy restored |

The first run of the day (haiku, --runs 1) showed three misses. Two were noise. The third is haiku
answering with questions first. `max_turns` 4-8 still ends some runs with a run error after the skill
fired; the score counts.

## Add a case
1. `claude plugin eval init --bare <name>` writes `evals/<name>/prompt.md` + `graders/criteria.md`.
2. Replace the prompt body. Keep `allowed_tools` with `Skill`; delete the placeholder llm grader.
3. Add `graders/<x>.md` with `type: tool_used`, `tool: Skill`, `input_match` on the skill name
   (copy `evals/trigger-vet/graders/skill-fired.md`). Copy the skill into `skills/` if new.
4. Test with `--case <name> --runs 1`.
5. After a new case passes, run `scripts/rules-gate.sh --accept` so the baseline includes it.
