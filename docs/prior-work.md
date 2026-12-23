# Prior work

The loop is an assembly of published ideas. This page names the source of each one, then the work that appeared next to it.

## Ideas this loop took

| Idea | Source | Date |
|---|---|---|
| Rules as separate items with counters, changed by small edits | Agentic Context Engineering, [arXiv 2510.04618](https://arxiv.org/abs/2510.04618) | 6 October 2025 |
| Test a change before it is adopted | GEPA, [arXiv 2507.19457](https://arxiv.org/abs/2507.19457) | 25 July 2025 |
| No model rewrites the rule file | Useful Memories Become Faulty When Continuously Updated by LLMs, [arXiv 2605.12978](https://arxiv.org/abs/2605.12978) | 13 May 2026 |
| Fixed detectors over recorded tool calls | [Trace2Eval](https://github.com/ydnyshhh/trace2eval) | May 2026 |
| A failed session becomes a regression case | [Decoding AI](https://www.decodingai.com/p/transform-agent-traces-into-regression-cases) | 29 September 2026, read 7 October |
| A local model reads its own failures and proposes harness edits | Self-Harness, [arXiv 2606.09498](https://arxiv.org/abs/2606.09498) | 8 June 2026 |
| State machines from session traces (`fsm/`) | Automata from Agent Traces, [arXiv 2608.23670](https://arxiv.org/abs/2608.23670) | 24 August 2026 |

My notes of 7 October 2026 also list the Chronicle repository as a search result. Chronicle replays recorded runs to test a code change ([arXiv 2609.20625](https://arxiv.org/abs/2609.20625), 17 September 2026).

## Work with the same result

- [arXiv 2610.32578](https://arxiv.org/abs/2610.32578), submitted 23 October 2026. A six-week study of one person's repository. Five past failures were replayed in clean clones with and without their fixes. On the newest model the agent finished four of the five tasks. In three of those four the failure did not happen, with the fix or without it. The fourth failure came back without its check, and the check stopped it.
- [arXiv 2602.11988](https://arxiv.org/abs/2602.11988), 12 February 2026. Context files did not generally raise task success in two settings and raised cost by over 20%.
- A [post of 22 September 2026](https://dev.to/untactit/i-grew-my-agent-instruction-file-from-90kb-to-147kb-violations-did-not-drop-the-8-rules-i-moved-1ckk) by one operator. Rule violations did not drop as the instruction file grew, and the rules moved into code did hold.

## Work on a proposer that narrows

- HarnessBank, [arXiv 2607.13683](https://arxiv.org/abs/2607.13683), 15 July 2026.
- Multi-Task Self-Evolving Harnesses, [arXiv 2609.38372](https://arxiv.org/abs/2609.38372), 29 September 2026.

## Work on how to check such claims

- [arXiv 2610.27610](https://arxiv.org/abs/2610.27610), 20 October 2026. Of 90 studies of self-improving systems, 60% test on tasks that were not used for selection and 22% repeat the full loop two or more times.
- [arXiv 2611.07624](https://arxiv.org/abs/2611.07624), 5 November 2026. All sixteen evolved agents in the study gained some tasks and lost others they had solved before.

## The search

A search on 23 December 2026 found no earlier public record of two parts of this loop on one person's real sessions. The first part is the mistake rate per rule from fixed detectors, before and after the rule was loaded (built 7 October 2026). The second part is the replay of a real failed session from the step before the mistake, with and without the rule (run 8 October 2026). That was one search and it can have missed work.
