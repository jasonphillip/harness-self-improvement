# State machines from session traces

`fsm_traces.py` implements *Automata from Agent Traces* ([arXiv 2608.23670](https://arxiv.org/abs/2608.23670), 24 August 2026). It collapses a set of agent session logs into a compact directly-follows state machine. The method is deterministic, runs in linear time and has no hyperparameters.

I ran it on my own sessions on 28 August 2026.

| Harness | Traces | States | Held-out fitness on the same harness |
|---|---|---|---|
| Claude Code | 935 | 55 | 0.992 |
| Codex CLI | 24 | 131 | 0.630 |
| OpenCode | 14 | 9 | 0.957 |

Replay fitness across harnesses is 0.000 in every direction, because these harnesses share no tool names.

```bash
python3 fsm/fsm_traces.py --help
```
