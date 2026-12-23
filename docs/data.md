# The data I have

My record of working with LLMs runs from December 2022 to December 2026.

## Starting point and progression

I started in December 2022, and I came from blue-collar work. I worked as an independent contractor and I hold the IP. I had no coworkers to ask, and I learned the technical material inside the recorded LLM sessions. At times I went over a year without talking to outside specialists, because of government proposal policy.

- From December 2022 to mid 2023 I was in data science school, where I learned statistics, machine learning, Python and R.
- From July to September 2023 I built a production AWS data pipeline for an asset manager.
- From May 2024 to July 2025 I built AI software for a satellite star tracker.
- From summer 2025 to December 2026 I built a quantum sensor controller on an FPGA. The work holds a simulator, edge ML models, a multi-repository orchestrator and headless automation of the vendor toolchain on Windows, driven from Linux. The PolarFire SoC FPGA bitstream, the JTAG programming log and the 8-hour board run are in [`agent-run-hardware-lab`](https://github.com/jasonphillip/agent-run-hardware-lab).

## The harness

My agent harness is the instructions, skills, hooks and settings that my coding agents run with. I keep it in git, in five repositories with 1,137 commits to 22 December 2026.

| Repository | Commits | First commit | Last commit |
|---|---:|---|---|
| Agent configuration for all my machines | 389 | 6 March 2026 | 21 December 2026 |
| Skills and trace analytics | 285 | 5 March 2026 | 22 December 2026 |
| Orchestrator that directs several smaller hardware repositories | 311 | 1 May 2026 | 4 December 2026 |
| Local-model harness | 81 | 12 August 2026 | 13 October 2026 |
| [`polarfire-agent-skills`](https://github.com/jasonphillip/polarfire-agent-skills), public | 71 | 12 October 2026 | 20 November 2026 |

The [loop in this repository](../README.md) writes harness rules from my coding-agent sessions. It wrote 33 lessons, which are draft rules, and loaded 11 of them as rules. Of the 11, 8 were removed later. The tests are 84 runs, half with a rule in the agent's context and half without (8 October and 23 December 2026). Each one is a row in [`results/`](../results/README.md).

## Prompts, trajectories and artifacts

I typed 35,008 turns in five tools, and the record holds the replies.

| Tool | Turns I typed | In | First | Last |
|---|---:|---|---|---|
| ChatGPT | 19,425 | 4,779 conversations | 21 December 2022 | 20 October 2026 |
| Claude on the web | 4,004 | 612 conversations | 2 August 2023 | 17 October 2026 |
| Gemini | 3,065 | one record per prompt | 31 December 2024 | 17 October 2026 |
| Claude Code | 7,707 | 1,009 sessions | 23 February 2026 | 28 October 2026 |
| Codex | 807 | 75 sessions | 19 October 2025 | 28 October 2026 |

The table counts the sessions that I started, to the dates in the last column.

The record holds 8,086 Claude Code `.jsonl` session files (7.4 GB) from 23 February to 23 December 2026. They are 3,562 main session files and 4,524 subagent and workflow files, with 198,873 distinct tool calls. They come from two NVIDIA DGX Spark machines, DGX Spark 2 (5,154 files) and DGX Spark 1 (2,824), from a MacBook Air (55) and from the Windows FPGA build PC (53). I interrupted the agent mid-run at least once in 262 of the session files that I started.

The record also holds 2,515 Codex CLI rollout files (2.2 GB uncompressed) from 19 October 2025 to 23 December 2026, with 40,663 distinct tool calls. It holds 859 agent memory files.

The artifacts of the four stages run from December 2022 to December 2026. They are the school notebooks and a capstone project, the notes and notebooks of the AWS pipeline, the star tracker notebooks and code, and the FPGA work in `agent-run-hardware-lab` (950 commits from 26 March to 22 December 2026).

The raw prompts and traces are my private work history. This page lists what the record holds.
