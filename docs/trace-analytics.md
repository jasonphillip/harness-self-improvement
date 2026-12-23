# trace-analytics — ops doc (2026-08-22)

> Working note of 22 August 2026, kept as it was written. `host1` and `host2` are two of my machines. Some paths it names (the `systemd/` units, the wiki) are not in this repository. The current method is in [`method.md`](method.md).

Cross-harness agent-trace analytics. Turns local agent traces into (1) candidate eval cases, (2) failure-mode
evidence for prompt/instruction tuning, (3) harness-efficiency metrics (loops, long turns, error-heavy and
context-heavy sessions). Spec: `lib/trace_analytics/SPEC.md`; frozen record contract: `lib/trace_analytics/model.py`.
Local-only, read-only over the trace stores. **Reports never contain tool output; prompts are redacted and cut to 500 chars.**

## Pieces

| path | role |
|---|---|
| `lib/trace_analytics/core.py` | `analyze()` derived fields + flags (THRESHOLDS, env `TA_*`), `summarize()` → summary.json shape, cache helpers |
| `lib/trace_analytics/redact.py` | ingest-claude-history YAML patterns + generic layer (sk-…, ghp_…, AKIA…, xox…, bearer, `*_API_KEY=`, JWT, PEM, hf_, emails opt-in) |
| `lib/trace_analytics/report.py` | `render_markdown`, `write_candidates`, `write_summary_json`, `render_table` (dry-run) |
| `lib/trace_analytics/reader_claude.py` | `~/.claude/projects/**/*.jsonl` (+ `subagents/`, `workflows/` → subagent=True) |
| `lib/trace_analytics/reader_codex.py` | `~/.codex/sessions/**/rollout-*.jsonl` |
| `lib/trace_analytics/reader_opencode.py`, `reader_dsh.py` | written against the same contract; the CLI imports every reader lazily and prints "reader not available" when one is missing |
| `skills/trace-analytics/scripts/trace_analytics.py` | the CLI (`--format`, `--all-formats`, `--root`, `--since`, `--out`, `--state`, `--candidates`, `--candidate-flags`, `--json`, `--dry-run`, `--no-changelog`, `--no-cache`) |
| `bin/trace-analytics` | shim (resolves repo from real path, miniconda python); `~/bin/trace-analytics` symlink on host1 |
| `systemd/user/trace-analytics.{service,timer}` | weekly, Sun 22:00 ET (before wiki-retro 23:30); installed + enabled on host1 2026-08-22 |
| `tests/test_trace_analytics_core.py` | 13 tests (redaction, flags incl. REASONING_HEAVY + its float threshold, reasoning-totals rollup, env thresholds, both readers end-to-end incl. cache round-trip, cache re-flag under changed thresholds, Codex `exec:` sub-names, report/candidates, CLI dry-run + changelog insertion) |
| `tests/test_reader_dsh.py`, `tests/test_reader_opencode.py` | 8 + 5 tests — dsh/opencode reader contract incl. reasoning-length stats, tokens_reasoning, state replay, `since` filtering |

Outputs (default `~/trace-wiki/claude-auto/trace-analytics/`): `<format>-<YYYY-MM-DD>.md`,
`<format>-<YYYY-MM-DD>.summary.json`, `<format>-summary.json` (latest pointer), `candidates/<format>-<session8>.md`.
State: `~/.local/state/trace-analytics/<format>.json` = `{path: {"mtime", "record"}}` — unchanged files replay from
the cached (already analyzed) record; the report counts them as "replayed from cache". **Replayed records are
re-flagged under the current `TA_*` thresholds** (2026-08-22): `core.analyze` recomputes `flags` from the stored
derived numbers (steps, tool_calls_n, tool_errors, repeated_identical, max_consecutive, longest_turn_steps,
max_input_tokens), so a threshold change takes effect on the next run without `--no-cache`. Cached dicts carry
`cache_version` (= `core.CACHE_VERSION`, now 2); readers re-parse entries with a different version or missing
re-flag inputs (`core.cache_record_ok`). CHANGELOG: one
`- YYYY-MM-DD HH:MM | research | claude-auto/trace-analytics/<file> | …` line inserted at the top of the current
day-section of `~/trace-wiki/CHANGELOG.md` (section created in descending order if absent; never a flat append).

## Mapping notes (verified on host1 traces 2026-08-22)

Claude Code JSONL: one assistant *message* (`message.id`) spans several lines (thinking / text / tool_use) →
`assistant_msgs` counts distinct ids; `steps` = assistant msgs + tool_use blocks; `tool_errors` = tool_result blocks
with `is_error: true` matched to their tool_use id; `max_input_tokens` = max(input + cache_read + cache_creation);
`total_output_tokens` = sum(output_tokens) per distinct message. Turn = user line that is a real prompt (not isMeta,
not a tool_result line, not `<local-command-caveat>`/`<bash-input>` echoes, not a builtin slash command such as
`/clear`, non-empty after stripping `<system-reminder>` blocks, not a sidechain line inside a main-session file).
Sub-agent files: `session_id` = agentId, `extra.parent_session` = the parent sessionId. Cross-check on the 44 MB
an earlier session: reader = full json.loads pass (1619 tool_use / 1372 assistant msgs / 75 errors).
Full-store pass (960 files, 848 MB) = 2.3 s because bulk tool_result lines without `"is_error":true` are counted
without parsing.

Codex rollouts: `{timestamp, type, payload}`; turn = `event_msg.user_message` paired with the preceding
`response_item.message(role=user)` (either may be missing in older files; Codex boilerplate blocks — AGENTS.md
injection, `<environment_context>`, `<codex_internal_context>`, "# Files mentioned by the user" — are ignored);
tool call = `function_call` / `custom_tool_call` / `web_search_call` / `tool_search_call` / `image_generation_call` /
`local_shell_call` (args hashed from the JSON `arguments`/`input`); tool error = `exec_command_end.exit_code != 0`,
`patch_apply_end.success == false`, or a call output whose head says `exited with code N` (N≠0) / starts with
"Error"/"Traceback"; tokens from `token_count.info` (max last input; max cumulative output). Gaps: MCP-tool errors
inside outputs are not detected (ok=None), no sub-agent model, no per-call duration.

## Verification run (host1, 2026-08-22)

```
$ trace-analytics --format claude --since 30d --dry-run
[claude] root=/home/user/.claude/projects since=30d files_seen=286 sessions=286 flagged=230 elapsed=1.0s
$ trace-analytics --format claude --since all --dry-run --no-cache
[claude] files_seen=960 sessions=960 flagged=611 elapsed=2.3s   totals: turns=2308 steps=47016 calls=26578 errors=817
$ trace-analytics --format claude --since 7d
/home/user/trace-wiki/claude-auto/trace-analytics/claude-2026-08-22.md
[claude] sessions=105 steps=10167 calls=5682 errors=142 flagged=84 candidates=84 elapsed=0.4s
$ trace-analytics --format codex --since 7d
[codex] sessions=7 steps=116 calls=85 errors=0 flagged=3 candidates=3
$ trace-analytics --format claude --root ~/.claude/projects/-home-user-projects-example --since 30d --dry-run
[claude] files_seen=72 sessions=72 (cached 38) flagged=58
```

Top of `claude-2026-08-22.md` (7d): 105 sessions (74 sub-agent), 9 projects; totals 307 turns / 4,485 assistant
msgs / 10,167 steps / 5,682 tool calls / 142 errors (2.5 %) / 274 h wall / peak ctx 736,880 / 3.98 M output tokens.
Flags: LONG_TURN 84, CONTEXT_HEAVY 72, MANY_STEPS 60, ERROR_HEAVY 14, LOOP 0 → 84 candidates. Tool histogram:
Bash 3,827 · Read 377 · mcp__exa__web_search_exa 360 · Edit 342 · Write 198 · … (35 distinct tools).
Tests: `python3 tests/test_trace_analytics_core.py` → ALL PASSED (9). Timer: `systemctl --user list-timers | grep trace`
→ `Sun 2026-08-23 22:03:49 EDT trace-analytics.timer → trace-analytics.service` (enabled).

## Local-model CoT analytics — policy + mechanics (2026-08-22)

**Policy.** The reasoning (chain-of-thought) in dsh and OpenCode traces is the owner's own
local DeepSeek-V4 (MIT-licensed weights, self-hosted) — analyzing it is allowed and encouraged.
The ONLY restriction is *where*: that content must never enter an Anthropic-Fable/Claude context.
Numeric stats derived from it (a length, a count, a ratio) carry none of the content and are safe
everywhere — in reports, in a Claude session, in this doc. Only the CoT *text* is gated, and
only one path ever renders it: `digest.py --include-reasoning`, and only for `--format dsh|opencode`.

**Numeric stats (readers, always on).** `reader_dsh.py` / `reader_opencode.py` measure every
`reasoning`-type content part's length and immediately discard the text — the length is all that
is ever stored. Per session, in `extra` (sparse: present only when the session actually reasoned):
`reasoning_msgs` (assistant messages that had >=1 reasoning part), `reasoning_chars_total`,
`reasoning_chars_max`, `reasoning_ratio` (= `reasoning_chars_total / max(output_chars_total, 1)`,
where `output_chars_total` is the sum of visible "text"-part chars — the same floor-at-1 pattern
`error_pct` already used for a zero denominator). opencode also gets `tokens_reasoning` (the
session's summed `tokens.reasoning` from each assistant message — a token count, not text; already
present in the message JSON, just not surfaced before). `core.py` rolls these into
`summary["totals"]` the same way (a correctly *weighted* cohort ratio — sum of chars over sum of
implied output chars, not an average of per-session ratios; see `core._reasoning_totals`'s
docstring for why `reasoning_chars_total / reasoning_ratio` recovers each session's output-char
floor exactly) and adds the **REASONING_HEAVY** flag: `reasoning_ratio > TA_REASONING_RATIO`
(default `6.0` — reasoning more than 6x the visible output). `TA_REASONING_RATIO` is the one
threshold kept as a float end-to-end (`core.reload_thresholds` casts by the default's own type),
so a fractional override isn't floored to an int like the step/count thresholds are.
`report.py`'s candidate write-up and `_WHY`/`_CHECK` text cover it like any other flag.

**Content digests (codex/local only).** `lib/trace_analytics/digest.py` gained `make_digest_dsh()`
and `make_digest_opencode()` (same sanitized-digest shape as the original claude-only
`make_digest()`, which is untouched) plus a `--format claude|dsh|opencode` CLI flag (default
`claude`, so every pre-existing invocation is unaffected). `--include-reasoning` renders bounded
CoT excerpts (first/last 200 chars per reasoning block, capped at 150 excerpt lines per digest)
under one clearly marked trailing section, `## reasoning (local model — codex/local analysis
only)` — everything above that marker (prompts, tool calls, errors) is identical to a digest built
without the flag. The CLI **hard-errors** `--include-reasoning` for `--format claude|codex`
(`--verify`, the claude-only leak-shingle check, is similarly rejected for any other format) — the
gate lives in `digest.py` itself, not just in the one caller (`trace_triage.sh`), so any future
caller inherits it. Numeric `reasoning_*` fields are always in a dsh/opencode digest's header,
independent of `--include-reasoning`.

**Triage integration (`skills/trace-triage/scripts/trace_triage.sh`).** dsh/opencode candidates
(previously skipped — "no digest reader for this harness yet") now get a normal digest in the same
assembled prompt as claude candidates, plus — *only when the run could possibly reach codex* — a
SECOND, reasoning-inclusive digest assembled into a separate "Reasoning quality" prompt supplement
asking the engine to also flag CoT loops/rumination, reasoning that contradicts the action taken,
and over-long thinking on trivial steps. Two independent gates keep that supplement off Claude:
(1) it is never even *generated* when `--engine claude` was explicitly requested (`GEN_REASONING`
in step 1), and (2) at dispatch time the `claude -p` call is coded to read only the base prompt
file, never the supplement — true whether `--engine claude` was explicit or reached via the
codex-exec-failed runtime fallback (the supplement exists on disk in that case but is withheld,
and the triage report's header says so explicitly: "SKIPPED THIS RUN — codex exec failed...").
`--engine none` (print-only, no engine call) still prints the supplement, since that output goes
to the owner's own terminal, not a model context.

**Verified 2026-08-22** against real host2 dsh session logs (`host2:~/projects/deepseek/home/sessions/`,
rsynced to a scratch copy — never against the live copy on the second host):
`trace-analytics --format dsh` on a 5-session sample showed `reasoning_msgs=4`,
`reasoning_chars_total=1157`, `reasoning_ratio=1.8` at the totals level and matching non-zero
per-session numbers for the two sessions that actually reasoned. `digest.py --format dsh` on one of
those sessions produced 0 reasoning-section headers / 0 excerpt lines without `--include-reasoning`
and exactly 1 header / 2 excerpt lines (matching `reasoning_msgs=2`) with it. The pre-existing
claude path was re-verified on a real host1 Claude session with 6 genuine `thinking` blocks:
`--verify` → `PASS: 0/1249 forbidden shingles present` — the module-level refactor that let
dsh/opencode reuse the turn-rendering logic (new `_shared_call_line`/`_shared_turn_block`/
`_shared_render_body`, copied from `_render`'s nested helpers) left `_parse`/`_render`/`_verify`
byte-for-byte as they were.

## Known limits / open questions

- The SPEC thresholds flag most of the owner's sessions (CONTEXT_HEAVY >150k hits 72/105; LONG_TURN 84/105) because
  Fable sessions routinely run 400-700k context and 50+ step turns. Candidate = any flagged session (per SPEC), so
  candidate volume is high; use `--candidate-flags LOOP,ERROR_HEAVY` or raise `TA_CTX_TOKENS`/`TA_LONG_TURN` if
  the candidate set should be the rare cases. Threshold retune is the owner's call.
- ERROR_HEAVY pct rule is applied only from 4 calls up (`TA_ERR_PCT_MIN_CALLS`) — a 1-call/1-error session is not
  "error-heavy". This is the one deliberate deviation from the literal SPEC wording.
- Claude sub-agent files are separate sessions (1 turn each); their parent is in `extra.parent_session`, not rolled up.
- Old-format inline sidechains (pre-subagents/ dirs) count their tool calls in the parent but not their prompts as turns.
- Codex shell wrappers get sub-names (2026-08-22): `exec` (custom_tool_call; JS `const r = await
  tools.exec_command({cmd:"…"})`), `exec_command`/`shell` (function_call JSON `cmd`/`command`/`argv`) and
  `local_shell_call` (`action.command[]`) appear in the histogram as `exec:<first-token>` — `exec:git`, `exec:python3`,
  `exec:rg` (leading `VAR=…` skipped, `bash -lc "…"` unwrapped, path basename'd); a JS wrapper calling a non-shell
  tool becomes `exec:<inner>` (`exec:web__run`, `exec:apply_patch`), plain JS with no `tools.X(` call `exec:js`, no
  parsable command `exec:?`. Raw names stay in `extra.raw_tool_names` ({raw: n}); `args_hash` still hashes the raw
  arguments, so repeat detection is unchanged. Field names verified on host1 rollouts 2026-08-22 (25 files:
  `function_call exec_command` → `{"cmd","workdir",…}`; `custom_tool_call exec` → JS string `input`). Still no
  MCP-error detection; Codex sessions spawned by Claude Code are one turn each.
- OpenCode and dsh roots do not exist on host1 (they live on host2); `--all-formats` skips them with a
  "root not found" line. Point `--root` at a synced copy, or run on host2 over SSH.
