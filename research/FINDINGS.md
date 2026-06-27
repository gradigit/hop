# Phase 1 Findings — Seamless Claude ↔ Codex Session Handoff

_Date: 2026-06-17. Sources: 9-agent research+recon workflow, verified against this machine's actual binaries and session files. Raw evaluator output is intentionally kept out of the public repository._

## 0. The core architectural constraint (decides everything)

When you hit a rate limit, **the agent can no longer act** — it cannot run a `/handoff` skill. Therefore the handoff core **must be a deterministic, external process that reads session transcripts straight off disk.** Both tools flush the full transcript to disk continuously, so even a dead/rate-limited/unprompted session has 100% of its context recoverable with zero agent cooperation. Agent skills are an *optional enhancement layer*, never the critical path.

**Corollary (confirmed empirically):** persistent autoload hooks are the wrong delivery mechanism because autoloading handoff context every session causes stale-context pollution. Handoff artifacts must be **single-consumption**: loaded once into the target session, then made inert (archived/deleted).

## 1. Session storage formats (verified against real files)

### Claude Code (v2.1.179)
- Path: `~/.claude/projects/<slugified-cwd>/<session-id>.jsonl`. **Dir-name slug is lossy** (`/` and `_` both → `-`); the true `cwd` must be read from the `.cwd` field inside records, never derived from the dir name.
- Conversation nodes: `user`, `assistant` (also `attachment`, `system`, `progress`). Threaded by `uuid`/`parentUuid` (singly-linked list, root `parentUuid=null`). **Order by the parentUuid chain, NOT timestamps** (timestamps are non-monotonic due to async sidecar records).
- Sidecar/metadata records (no uuid, not part of convo tree): `last-prompt`, `started`, `result`, `ai-title`, `permission-mode`, `mode`, `pr-link`, `file-history-snapshot`, `queue-operation`, `agent-name`.
- `assistant.message.content[]` blocks: `text`, `tool_use` {id,name,input}, `thinking` {thinking,signature}. `user.message.content` is a string OR array of blocks: `tool_result` {tool_use_id,content,is_error}, `image`, `text`, `document`. Pairing: `tool_result.tool_use_id == tool_use.id`; user tool_result also carries a parsed `.toolUseResult`.
- **Sub-agent transcripts are out-of-line**: `<project>/<session-id>/subagents/agent-<id>.jsonl` (isSidechain=true). Not inlined into the main transcript.
- **Compaction**: `system` record `subtype:compact_boundary` (with `logicalParentUuid`, `compactMetadata`), immediately followed by a `user` record `isCompactSummary=true` whose content string starts "This session is being continued from a previous conversation…".
- Large outputs are inlined (one record was 636 KB); truncation flagged via `toolUseResult.truncated`.

### Codex CLI (v0.139.0; sessions written by 0.136–0.140-alpha)
- Path: `~/.codex/sessions/YYYY/MM/DD/rollout-<ISO-ts>-<uuid>.jsonl`. Cold files compressed to `.jsonl.zst`. Index: `~/.codex/session_index.jsonl` ({id, thread_name, updated_at}).
- Each line = `RolloutLine` {timestamp, flattened `RolloutItem` (type+payload)}. 6 variants: `session_meta`, `turn_context`, `response_item`, `event_msg`, `compacted`, `inter_agent_communication`.
- `session_meta.payload`: id, forked_from_id, parent_thread_id, cwd, originator, cli_version, git, model_provider…
- `response_item.payload` (OpenAI Responses shape, linked by `call_id`): `message` {role, content: input_text/output_text}, `reasoning`, `function_call` {name,arguments,call_id}, `function_call_output` {call_id,output}.
- `event_msg.payload` types: `task_started`, `task_complete`, `token_count`, `agent_message`, `user_message`. **Source of truth for replay = `response_item` records** (event_msg largely duplicates for UI).
- AGENTS.md is injected at startup as a user-role `message` response_item (per-dir; `project_doc_max_bytes=131072` in this config).

**Schemas are fundamentally incompatible** (Anthropic Messages vs OpenAI Responses) → a bridge is mandatory. No native cross-tool resume.

## 2. Rate-limit / exhaustion detection (deterministic, from disk)

| | Claude Code | Codex CLI |
|---|---|---|
| Reactive marker | synthetic `assistant` record: `{"isApiErrorMessage":true,"apiErrorStatus":429,"error":"rate_limit"}`, text "You've hit your weekly/session limit · resets …" | `event_msg` `{"payload":{"type":"error","codex_error_info":"usage_limit_exceeded"}}` |
| Proactive % | **None on disk** (stats-cache.json has no reset windows). Only knowable after the 429 fires. | **Yes** — every `token_count` event carries `rate_limits` {primary(5h)/secondary(weekly): used_percent, window_minutes, resets_at epoch, credits, rate_limit_reached_type} |
| Reset time | human string + tz label (must be parsed) | clean `resets_at` epoch |
| Detector | `jq 'select(.isApiErrorMessage==true and .apiErrorStatus==429)'` | `jq 'select(.payload.type=="token_count").payload.rate_limits' \| tail -1` |

- **Session enumeration across windows**: rank by file mtime of newest jsonl per Claude project / per Codex rollout.
- **Ambiguity**: absence of an error record + stale mtime ≠ proof of limit (could be user-quit/crash). Only the positive marker proves a limit.
- **Implication**: auto-on-limit is feasible. Codex → proactive (snapshot at e.g. used_percent>90). Claude → reactive (snapshot the instant the 429 record appears). Either way transcript is always on disk.
- NEW (2026-06-15): Claude non-interactive (`claude -p`/SDK) draws from a **separate monthly credit pool**, distinct from interactive 5h/weekly limits — interactive exhaustion may not block headless calls (and vice versa).

## 3. CLI capabilities for handoff (verified via --help on actual binaries)

**Claude** — pre-seed a fresh session: positional `claude "<ctx>"`, stdin pipe `… | claude -p`, `--append-system-prompt[-file]`, `--system-prompt[-file]`, `--add-dir`. Create chosen id: `--session-id <uuid>`. True fork: `claude --resume <id> --fork-session`. Headless: `-p --output-format json|stream-json`, `--input-format stream-json` (undocumented), `--json-schema`, `-n/--name` (sets /resume picker + terminal title). SessionStart hook confirmed live in settings.json (matchers startup|clear|compact); injects via stdout / `additionalContext` / `initialUserMessage`. **Inject context as factual statements, not imperatives** (else trips prompt-injection defense).

**Codex** (must use `command codex` — fish wrapper sets EDITOR) — `codex "<prompt>"`, `codex exec [--json] [-o] [--output-schema] [--ephemeral]` (stdin appended as `<stdin>` block). Resume: `codex resume <id|name|--last>`, true fork: `codex fork <id|--last>`, `codex exec resume`. `notify` hook fires on agent-turn-complete. config: model gpt-5.5, features multi_agent/memories/goals on.

## 4. Terminal new-tab spawning (Ghostty live-tested)

- **Ghostty (current, on this machine)**: no CLI new-tab on macOS; `open -na` = new *window*, non-deterministic, no injection. **AppleScript dictionary (1.3.0) is the deterministic path and was LIVE-TESTED working**: `new tab with configuration cfg in front window` where cfg sets `command`, `initial working directory`, `environment variables`, `initial input`. Also `perform action "new_tab"`. Requires TCC Automation permission.
  - **Open gap**: `initial input` timing into a slow-booting TUI (claude/codex take seconds) — text may arrive before the TUI input is ready. Needs a prompt-ready wait. → prefer passing context via `command`/args, not `initial input`.
- **Ranked for clean scripted tab spawn**: WezTerm (`wezterm cli spawn`, cleanest, returns pane-id) > kitty (`kitty @ launch --type=tab`) > **cmux** (libghostty, agent-native: `new-workspace`, `claude-teams`/`codex-teams`, `send`, `read-screen`; reads your Ghostty config; 22k★ but pre-1.0, GPL/commercial) > zellij/tmux (multiplexer panes, not OS tabs) > iTerm2 > Apple Terminal (fragile).
- **Design implication**: a **terminal-adapter layer** (detect via `$TERM_PROGRAM`/env, use best mechanism per terminal). Ghostty AppleScript adapter ships first (you're on it); cmux/WezTerm as upgrades. Not a hard dependency on any one terminal.

## 5. Methodology (literature)

- Resolve the loss-vs-pollution tension by **separating durable memory (lean autoloaded CLAUDE.md/AGENTS.md) from transient state (single-consumption handoff file kept OUT of the autoload path)**.
- **Hybrid compression wins** (arXiv 2508.21433 "Complexity Trap", JetBrains 2025): recent-verbatim + summarized/masked older beats both full replay (O(N²) cost) and pure summary (lost detail) — ~7-11% cheaper, +~2.6pp solve rate. (Direction high-confidence; exact figures summary-level.)
- AGENTS.md canonical + `ln -s AGENTS.md CLAUDE.md` (or `@AGENTS.md` import) for cross-tool reach. Codex truncates AGENTS.md beyond its byte cap.
- MCP shared-memory servers = heavier alternative (better for teams/multi-machine, worse on simplicity/transparency). File-based is right for single-dev single-machine.

## 6. Existing tools (build-vs-adopt input)

Five mechanism classes exist (mid-2026):
1. **Native-fidelity converters** (write real target session files): `Dicklesworthstone/cross_agent_session_resumer` (casr, Rust, canonical-IR, read-back verify, 88★ — but **curl|bash w/ cache-busting** `?$(date +%s)`); `bohdanpodvirnyi/agent-session-bridge` (TS, parses both stores, 95★, npm, installs runtime assets to `~/.agent-session-bridge/runtime`). **Plus a reported native Codex import (v0.128-0.130) of Claude sessions — medium confidence, secondary source, NOT verified against the 0.139 binary yet.**
2. **Handoff-doc generators**: `yigitkonur/cli-continues` (`npx continues`, 16 tools/240 paths, 1271★, MIT, clean npm) — summary approach.
3. **Shared-memory/MCP**: `memorix` (513★), Mem0.
4. **Live peer messaging**: `fujibee/agmsg` (636★, curl|bash).
5. **MCP invoke-bridges** (one agent calls the other as a tool): tuannvm/codex-mcp-server (490★), etc. — not session handoff.

**Security posture**: the closest-to-our-goal native converters (casr, agent-session-bridge) both have install red flags (curl|bash; opaque runtime assets) and are third-party single-maintainer. None solve the user's actual pain (deterministic rate-limit trigger + true-fork-into-new-tab UX). → Leaning **build self-contained core**, *informed by* casr's canonical-IR design, with optional deep-screen of casr/agent-session-bridge/cli-continues as reference. Final call pending experiment data.

## 7. Open questions for experiments (Phase 2/3)

1. **Fidelity benchmark**: on real sessions, measure token-cost + recall-fidelity + pollution for full vs hybrid vs summary. (Literature predicts hybrid; need our own data.)
2. **Native conversion vs injection-as-prompt**: is forging a resumable target-format session worth the brittleness, or does injecting a hybrid context doc as the initial prompt give equal fidelity with zero pollution + zero schema-drift risk? (Big architectural fork.)
3. `claude --session-id` idempotency if the UUID already exists (deterministic spawn).
4. Ghostty `initial input` timing into a slow TUI (or avoid by passing context via `command`).
5. Verify/locate the reported native Codex Claude-import in the 0.139 binary.
6. Codex resumability of a hand-built rollout (structural validity) — limited by being out of Codex usage; emulate with Claude for the live-continue test.
