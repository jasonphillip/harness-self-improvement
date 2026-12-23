# The archive behind this repository

I have kept a private record of my work with LLMs from 21 December 2022 to December 2026. When it starts I was doing blue-collar work and learning data science and coding, and I learned almost all of the technical work on this page inside the recorded sessions. I worked as an independent contractor, so I own both sides of the record. One side is the prompts and the traces, and the other is the code and the hardware that came out of them.

## What the archive holds

| Layer | What it holds | Dates |
|---|---|---|
| Prompts and replies in five tools | 35,008 turns that I typed, with the replies, in ChatGPT, Claude on the web, Gemini, Codex and Claude Code, all on the same projects | 21 December 2022 to 28 October 2026 |
| Raw tool trajectories of two CLI harnesses | 8,086 Claude Code session files (7.4 GB) and 2,515 Codex CLI rollout files (2.2 GB uncompressed), with tool calls, diffs, command output, subagent runs, refused tool calls and my interrupts | 19 October 2025 to 23 December 2026 |
| Git history of the harnesses | 1,147 commits in five harness repositories, with the record of each rule and each replay | 5 March to 23 December 2026 |
| Artifacts and physical ground truth | software from two contracts, a rated R&D proposal, and an FPGA build that ran on the board | July 2023 to December 2026 |

The typed turns are counted in a table of 29 October 2026 that leaves out sessions a script started. ChatGPT has 19,425 turns in 4,779 conversations (21 December 2022 to 20 October 2026). Claude on the web has 4,004 in 612 conversations (2 August 2023 to 17 October 2026). Gemini has 3,065 prompts (31 December 2024 to 17 October 2026). Claude Code has 7,707 in 1,009 sessions (23 February to 28 October 2026). Codex has 807 in 75 sessions (to 28 October 2026), with one session in October 2025 and the rest from February 2026.

I counted the trajectory files on 23 December 2026, and a file stored in two places counts once. The Claude Code files start on 23 February 2026. They are 3,562 main session files and 4,524 subagent and workflow files, with 198,873 distinct tool calls. They come from DGX Spark 2 (5,154 files), DGX Spark 1 (2,824), a MacBook Air (55) and the Windows FPGA build PC (53). The Codex files hold 40,663 distinct tool calls. I interrupted the agent mid-run at least once in 262 of the Claude Code session files that I started. The same folders hold 859 agent memory files.

The [README](../README.md) counts sessions and not files. To 22 December 2026 it finds 5,637 sessions of Claude Code and of Codex on DGX Spark 2. I started 1,254 of them, scripts started 2,964, Claude Code sessions started 854 as Codex runs, and 565 are empty files. The table of typed turns stops on 28 October, so it holds fewer of my sessions.

The five harness repositories are a fleet agent configuration repo (389 commits), a skills and trace-analytics repo (295), a multi-repository hardware orchestrator (311), a local-model harness (81) and the public [`polarfire-agent-skills`](https://github.com/jasonphillip/polarfire-agent-skills) (71). The rule records hold 33 lessons, 11 rules that were loaded, 8 that were removed, and 84 replay runs with and without a rule (8 October and 23 December 2026).

The archive holds four sets of artifacts.

- A production AWS data pipeline that I built on a contract from July to September 2023.
- Software that I delivered as a subcontractor on a defense space optical-navigation program, from May 2024 to July 2025.
- A government aerospace R&D proposal that I submitted on 5 August 2025, with the three outside ratings in the reply of 12 May 2026. It was not selected.
- [`agent-run-hardware-lab`](https://github.com/jasonphillip/agent-run-hardware-lab), with 950 commits from 26 March to 22 December 2026. It holds the Libero SoC build reports, the FlashPro6 programming log of 15 June 2026 and the board log of 2 July 2026, when a PolarFire SoC Icicle Kit completed 95.7 million control iterations in 8.01 hours on replayed synthetic inputs.

## How it differs from public datasets and from one lab's logs

Larger records exist. [SWE-chat](https://huggingface.co/datasets/SALT-NLP/SWE-chat) (COLM 2026) holds 17,968 real coding-agent sessions from 707 public repositories. [AgentPack](https://arxiv.org/abs/2509.21891) holds 1.8 million code edits that agents co-authored in public GitHub projects. [Open-SWE-Traces](https://arxiv.org/abs/2606.16038) holds 207,489 trajectories that models generated, with no human in the run. Two records of one person are large too. [Paul Roebuck's study](https://doi.org/10.5281/zenodo.22663627) covers 2,286 threads in ChatGPT, Claude.ai and Claude Code from 31 December 2022 to 10 July 2026. The other is a [study of 19 December 2026](https://arxiv.org/abs/2612.31933) that covers 18.44 GiB of traces from four coding agents over 15 months of one practitioner's work.

| | Public datasets of many developers | Records of one person | One lab's own logs | This archive |
|---|---|---|---|---|
| Raw CLI tool calls with the human's interrupts | ✅ SWE-chat | ✅ the 15-month study | ✅ for its own tools | ✅ |
| Several vendors on one engineering problem | partly: SWE-chat has several CLI agents, no chat tools | ✅ | ❌ | ✅ |
| Git history of the harness beside the traces | partly: SWE-chat records the instruction files a session loaded | ❌ | ❌ | ✅ |
| A start in blue-collar work in December 2022, almost no human mentor, one owner of prompts and artifacts | ❌ | partly: Roebuck's record starts in December 2022 | ❌ | ✅ |
| Physical ground truth over months, from vendor compiler reports to an eight-hour board log | ❌ | ❌ | ❌ | ✅ |

A ✅ means that the source's own page states the point, and a ❌ means that it does not. The column for one lab is my reasoning, because no lab publishes its logs. A lab's logs hold the sessions of its own tools and not the other vendors' sessions, the repository of the harness, or what happened on the board.

A search on 23 December 2026 found no public dataset that combines the five points. That was one search and it can have missed work.

## Availability

The raw archive is my private work history. I made it as an independent contractor and I own all of it. The prompts and the traces stay private. I publish the structure and the counts here so that researchers who work on training data for coding agents, on the line between human and agent work, or on harness self-improvement can judge whether a controlled collaboration or an evaluation over the archive is useful to them.
