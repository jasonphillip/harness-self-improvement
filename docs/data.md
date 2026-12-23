# The data I have

This page lists the data behind this repository and the additional data I have, from December 2022 to December 2026.

## The harness

My agent harness is the instructions, skills, hooks and settings that my coding agents run with. I keep it in git, in five repositories with 1,137 commits to 22 December 2026.

| Repository | Commits | First commit | Last commit |
|---|---:|---|---|
| Agent configuration for all my machines | 389 | 6 March 2026 | 21 December 2026 |
| Skills and trace analytics | 285 | 5 March 2026 | 22 December 2026 |
| Orchestrator that directs several smaller hardware repositories | 311 | 1 May 2026 | 4 December 2026 |
| Local-model harness | 81 | 12 August 2026 | 13 October 2026 |
| [`polarfire-agent-skills`](https://github.com/jasonphillip/polarfire-agent-skills), public | 71 | 12 October 2026 | 20 November 2026 |

The [loop in this repository](../README.md) writes harness rules from my coding-agent sessions. It wrote 33 lessons and loaded 11 of them as rules, and 8 of the 11 were removed later. The tests are 84 runs, half with a rule in the agent's context and half without (8 October and 23 December 2026). Each one is a row in [`results/`](../results/README.md).

## Additional data, mostly not used yet

The loop has read one part of this data, the Claude Code and Codex sessions.

| Layer | What it holds | Dates |
|---|---|---|
| Prompts and replies in five tools | 35,008 turns that I typed, with the replies, in ChatGPT, Claude on the web, Gemini, Codex and Claude Code, all on the same projects | 21 December 2022 to 28 October 2026 |
| Raw tool trajectories of two CLI harnesses | 8,086 Claude Code session files (7.4 GB) and 2,515 Codex CLI rollout files (2.2 GB uncompressed), with tool calls, diffs, command output, subagent runs, refused tool calls and my interrupts | 19 October 2025 to 23 December 2026 |
| Artifacts and physical ground truth | software from two contracts, a rated R&D proposal, and the PolarFire SoC FPGA bitstream, programming log and 8-hour board run in [`agent-run-hardware-lab`](https://github.com/jasonphillip/agent-run-hardware-lab) | July 2023 to December 2026 |

The Claude Code files are 3,562 main session files and 4,524 subagent and workflow files, with 198,873 distinct tool calls. They come from DGX Spark 2 (5,154 files), DGX Spark 1 (2,824), a MacBook Air (55) and the Windows FPGA build PC (53). The Codex files hold 40,663 distinct tool calls. I interrupted the agent mid-run at least once in 262 of the Claude Code session files that I started. The same folders hold 859 agent memory files.

## Compared with other records

Several of these records are larger than mine. The table marks five points for each record.

- "Tool calls" means raw CLI tool calls with the human's turns and interrupts.
- "Vendors" means one person who uses the tools of several vendors on the same work.
- "Harness" means the git history of the harness beside the traces.
- "Start" means a start in blue-collar work in December 2022, with long periods, sometimes over a year, of no mentors or coworkers, and one owner of prompts and artifacts.
- "Hardware" means physical ground truth over months, from vendor compiler reports to an eight-hour board log.

| Record | Tool calls | Vendors | Harness | Start | Hardware |
|---|:---:|:---:|:---:|:---:|:---:|
| [SWE-chat](https://huggingface.co/datasets/SALT-NLP/SWE-chat)<br>17,968 real sessions from 707 public repositories | ✅ | ❌ | partly | ❌ | ❌ |
| [AgentPack](https://arxiv.org/abs/2509.21891)<br>1.8 million code edits that agents co-authored | ❌ | ❌ | ❌ | ❌ | ❌ |
| [Open-SWE-Traces](https://arxiv.org/abs/2606.16038)<br>207,489 trajectories that models generated | ❌ | ❌ | ❌ | ❌ | ❌ |
| [Paul Roebuck's study](https://doi.org/10.5281/zenodo.22663627)<br>one person, 2,286 threads in ChatGPT, Claude.ai and Claude Code, December 2022 to July 2026 | ❌ | ✅ | ❌ | partly | ❌ |
| [Study of 19 December 2026](https://arxiv.org/abs/2612.31933)<br>one person, 18.44 GiB of traces from four coding agents, 15 months | ✅ | ✅ | ❌ | ❌ | ❌ |
| One AI lab's own logs<br>my reasoning, because no lab publishes them | ✅ | ❌ | ❌ | ❌ | ❌ |
| This archive | ✅ | ✅ | ✅ | ✅ | ✅ |

A ✅ means that the record's own page states the point. Two cells say "partly". SWE-chat records the instruction files that each session loaded, and Roebuck's record also starts in December 2022. SWE-chat and AgentPack hold tools of several vendors, from many developers. A lab's logs hold the sessions of its own tools.

A search on 23 December 2026 found no public record that has all five points. That was one search and it can have missed work.
