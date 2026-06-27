# Prior-Art Comparison — hop v0.1.1

Date: 2026-06-28
Depth: refresh pass

## Executive Summary

`hop` is still differentiated, but the competitive landscape moved materially.
Claude Code and Codex now both have stronger native resume/fork/session-management
surfaces than the original June 2026 research assumed, and OpenAI's
`codex-plugin-cc` now overlaps directly with Claude-to-Codex transfer.

The durable niche for `hop` is no longer "resume exists where native tools do not."
It is:

1. **repo-scoped cross-tool recovery**: one command shows Claude and Codex sessions
   for the repo and resumes the newest regardless of tool;
2. **dead-session external recovery**: read transcripts from disk when the source
   agent cannot run a slash command because it is rate-limited;
3. **terminal workflow glue**: Ghostty/cmux/tmux spawning, same-session scheduled
   prompt delivery, and local CLI-first ergonomics;
4. **safe isolated forks**: APFS clone/worktree agent sessions with explicit land/trash
   lifecycle.

## Current Local Baseline

Verified locally on this machine:

| Tool | Version | Relevant session surface |
|---|---:|---|
| Claude Code | 2.1.195 | `--continue`, `--resume`, `--fork-session`, `--worktree`, `--tmux`, `claude agents` |
| Codex CLI | 0.142.0 | `resume`, `fork`, `archive`, `delete`, `unarchive`, `--cd`, `resume --last`, `resume --all` |
| hop | 0.1.1 | `to`, `fork`, `spawn`, `schedule`, `status`, `resume`, `list`, `export` |

Local smoke checks:

- `hop status --cwd .` listed this repo's Codex and Claude sessions together and selected the newest.
- `hop resume --cwd . --dry-run --new --terminal tmux` emitted the expected `codex resume --cd ...` command.
- tmux transport was live-tested in an isolated tmux server:
  - `tmux new-window` adapter wrote `TMUX_NEW_WINDOW_OK`;
  - same-pane scheduled input delivery wrote `TMUX_INPUT_OK`.

## Comparison Matrix

| Prior art | What it covers | Where hop is weaker | Where hop is stronger / different |
|---|---|---|---|
| Claude Code native CLI | Excellent single-tool continuity: continue/resume/fork sessions, worktree isolation, tmux worktree sessions, background agent view. | Native Claude is the right answer if the whole workflow stays in Claude. `hop` should not duplicate Claude's background-agent UI. | `hop` reads both Claude and Codex stores, can switch tools, can recover a dead/rate-limited Claude session externally, and can use APFS clone isolation instead of only git worktrees. |
| Codex CLI native | Strong Codex-local session lifecycle: resume/fork/archive/delete, repo filtering, `--cd`. | Native Codex is better for pure Codex resume/fork. `hop resume` should remain a thin convenience wrapper. | `hop status` answers "was this repo last Claude or Codex?" and `hop to claude` handles Codex-to-Claude, which native Codex does not. |
| `openai/codex-plugin-cc` | Claude plugin with `/codex:transfer`, creating a persistent Codex thread from a Claude Code session and printing `codex resume <id>`. It calls Codex's app-server `externalAgentConfig/import` path and then reads Codex's import ledger to recover the new thread ID. Also has Codex review/task/status/result/cancel commands. | This is serious overlap for Claude-to-Codex transfer and is more native than prompt injection: Codex creates visible turns in a persistent thread. For users already inside healthy Claude Code, it may be the best Claude→Codex transfer path. | It is Claude-plugin initiated, so it does not solve "Claude is rate-limited and cannot run the command" unless the user can manually provide `--source`. It is Claude→Codex only, not Codex→Claude. It does not cover tmux/Ghostty scheduling, repo-wide cross-tool status, or APFS/worktree fork management. |
| `cross_agent_session_resumer` | Multi-provider session conversion via canonical IR, including Claude/Codex/Gemini. | It is closer to "native conversion" than hop and may support more providers. | `hop` is narrower, stdlib-only core, terminal-workflow-oriented, and avoids writing foreign native session DBs for the main handoff path. |
| `agent-session-bridge` | Local-first mirroring between Pi, Claude Code, and Codex; writes compatible mirror entries into target stores, tracks offsets in a registry. | More ambitious native-store sync. Better if a user wants permanent mirrored sessions. | `hop` has less persistent state, less moving machinery, and focuses on one-shot recovery/switch/fork actions. It does not run a registry/sync layer. |
| `cli-continues` | Broad any-to-any session resumer for 16 tools. It scans native stores, builds a unified index, prioritizes current-directory sessions, uses native same-tool resume, and launches cross-tool sessions by injecting generated markdown inline or by `.continues-handoff.md` reference. | This is the strongest direct competitor for cross-tool session handoff. It is much broader than `hop`, has a polished TUI picker, quick `continues claude` / `continues codex 3` resume commands, presets/config, dump/inspect flows, and flag forwarding across tools. | `hop` is narrower but deeper on local terminal workflow: Ghostty/cmux/tmux spawning, same-pane scheduling, same repo "which agent was I using?" status/resume, APFS/worktree fork lifecycle, stdlib-only core, and recovery from source-agent rate limits without needing a plugin command to run. |
| `tmux-claude-session-manager` / `tmux-claude-code` | Strong tmux UX for Claude-only workflows: session pickers, live/waiting/idle status, transcript keyword search, jump/resume in tmux. | hop's tmux status is not yet live-process-aware and has no fzf/keyword transcript search. | hop is cross-tool and repo-scoped; it can also target Codex and recover cross-tool handoffs. |
| `agent-bridge` | Live bridge between Claude Code and Codex using MCP/client + daemon architecture. | Better fit for continuous bidirectional collaboration. | `hop` deliberately avoids daemon state for the core path and works even when the source session is no longer live. |
| GitHub Agent HQ / hosted agents | Multi-agent selection in GitHub UI/mobile/VS Code. | Better for cloud task delegation, PR workflows, and team visibility. | Not a local transcript-resume tool. Does not solve local mosh/tmux session continuity or local private transcript recovery. |

## Updated Positioning

The old framing "seamless session handoff between Claude Code and Codex CLI" is still
true, but the sharper positioning is:

> `hop` is a local, transcript-backed session recovery and routing CLI for people who
> use Claude Code and Codex interchangeably across terminal tabs, tmux panes, forks,
> and rate-limit resets.

This avoids overclaiming against native resume/fork features and highlights what the
native tools still do not combine:

- cross-tool repo status in one table;
- newest-session resume regardless of source tool;
- external recovery when the source agent cannot execute a plugin/skill;
- same-terminal scheduled prompt delivery;
- terminal-adapter spawning and fork lifecycle.

## Gaps / Roadmap From Prior Art

1. **Native Codex import for Claude→Codex**: `codex-plugin-cc` proves Codex exposes
   an app-server method that can import a Claude JSONL into a persistent Codex thread.
   Add `hop to codex --native-import` as an opt-in path when Codex supports it, while
   keeping prompt/file injection as the portable fallback.
2. **Close the `continues` gap deliberately**: do not chase all 16 adapters right now,
   but copy the parts that matter for our user: polished current-repo picker/status,
   `--reference` mode, `--debug-prompt`, explicit presets, and command preview.
3. **Live tmux process status**: tmux prior art can show working/waiting/idle. `hop status`
   currently reports transcript recency and rate-limit state, not live pane state. Add
   optional `hop status --live` that inspects tmux panes/processes and, where safe, screen
   content.
4. **Keyword transcript search**: `tmux-claude-code` supports keyword resume for Claude
   transcripts. Add `hop status --search <terms>` across Claude and Codex stores.
5. **Better Codex-native metadata**: `codex resume --all` and `session_index.jsonl` can drift.
   Keep direct transcript scanning as the source of truth, but show index/name when present.
6. **Separate "status" semantics**: rename/label current `hop status` as "last transcript
   activity" if live status is added, to avoid implying a process is still running.

## Code-Level Findings: `continues`

`continues` is not just a handoff-document generator. The inspected version is
`continues` 4.1.1, a Node >=22.5 CLI with `continues` and `cont` bins. Its command
surface includes an interactive picker, `list`, `resume <session-id>`, `scan`,
`rebuild`, `dump`, `inspect`, and per-tool quick resume commands.

Mechanically:

- It scans many native session stores and caches a unified index in
  `~/.continues/sessions.jsonl` with a 5-minute TTL plus an environment fingerprint,
  so `CLAUDE_CONFIG_DIR`, `CODEX_HOME`, and similar storage-path changes invalidate
  the cache.
- Claude discovery reads `~/.claude/projects` or `CLAUDE_CONFIG_DIR/projects`,
  resolves the Claude project slug from cwd, scans UUID `.jsonl` files, and extracts
  `sessionId`, cwd, branch, first user message, first/last timestamps, byte count,
  and original path.
- Codex discovery reads `CODEX_HOME` or `~/.codex/sessions` plus
  `~/.codex/archived_sessions`, scans `rollout-*.jsonl`, extracts `session_meta`,
  cwd, branch, git SHA, first user message, and last transcript timestamp.
- Same-tool resume is native: Claude becomes `claude --resume <id>`, Codex becomes
  `codex resume <id>`, and equivalent adapter commands exist for other tools.
- Cross-tool resume is not native import. It extracts a markdown context, writes
  `.continues-handoff.md` into the project cwd and a backup under `~/.continues`,
  then either injects the full markdown inline or passes a compact prompt telling the
  target to read `.continues-handoff.md`.
- For Codex targets it prepends reasoning-summary defaults unless the user already
  supplied equivalent `-c` config overrides:
  `model_reasoning_effort="high"`, `model_reasoning_summary="detailed"`, and
  `model_supports_reasoning_summaries=true`.
- Its picker prioritizes sessions whose cwd matches the current directory. If exactly
  one current-directory session exists, it auto-selects it and can go straight to
  native same-tool resume or prompt for the target tool.

Implication for `hop`: `continues` owns the broad any-to-any/TUI niche better than
`hop` should try to. `hop` should compete where it already has specific leverage:
dead-session external recovery, same terminal/pane behavior, schedule-on-reset,
isolated forks, and a smaller dependency/runtime surface.

## Code-Level Findings: `codex-plugin-cc` Transfer

`/codex:transfer` is narrow but important because it uses a real Codex-native import
path instead of context prompt injection.

Flow from the inspected code:

1. The Claude slash command is deterministic: `commands/transfer.md` disables model
   invocation, allows only `Bash(node:*)`, and runs
   `node "${CLAUDE_PLUGIN_ROOT}/scripts/codex-companion.mjs" transfer "$ARGUMENTS"`.
2. A `SessionStart` hook writes `CODEX_COMPANION_SESSION_ID`,
   `CODEX_COMPANION_TRANSCRIPT_PATH`, and plugin data into `CLAUDE_ENV_FILE`. That is
   how `/codex:transfer` normally knows the current Claude transcript path.
3. `codex-companion.mjs transfer` accepts `--source <claude-jsonl>` and `--json`,
   resolves cwd, resolves the source transcript path, then calls
   `importExternalAgentSession(cwd, { sourcePath })`.
4. `resolveClaudeSessionPath` accepts either `--source` or
   `CODEX_COMPANION_TRANSCRIPT_PATH`, requires a `.jsonl`, resolves real paths, and
   rejects anything outside `~/.claude/projects`.
5. `importExternalAgentSession` opens a direct Codex app-server connection, sends
   `externalAgentConfig/import` with a migration item of `itemType: "SESSIONS"` and
   `details.sessions = [{ path: sourcePath, cwd, title: null }]`, waits for the
   `externalAgentConfig/import/completed` notification, then looks up the imported
   thread ID in `CODEX_HOME/external_agent_session_imports.json` by canonical
   source path plus SHA-256 of the source content.
6. On success it prints a persistent thread ID and `codex resume <threadId>`.
   The tests assert that the resulting Codex thread is non-ephemeral, named from
   Claude's `custom-title`, and contains visible user/assistant turns from the Claude
   JSONL.
7. If Codex lacks the import RPC (`-32601`), it fails with an explicit upgrade message.
   If Codex signals completion but no ledger record exists, it fails visibly instead
   of inventing a thread ID.

Implication for `hop`: this should become an optional backend, not the default core
path. A future `hop to codex --native-import` can call the same Codex app-server RPC
when available and fall back to current injection when unsupported. It must still keep
`hop`'s source-agent-independent path because `codex-plugin-cc` depends on Claude
being healthy enough to run a slash command unless the user manually supplies
`--source`.

## Source Quality Notes

Code-inspection anchors for this pass:

- `cli-continues`: cloned source at `e486cd2` (`chore: remove husky and CI/CD configs`)
- `openai/codex-plugin-cc`: cloned source at `80c31f9` (`fix: bump plugin version to 1.0.5 (#398)`)

- Primary/high-confidence: official Claude docs, official OpenAI Codex docs, local
  `claude --help`, local `codex --help`, local `hop` smoke tests, official OpenAI
  `codex-plugin-cc` repository, and local source inspection of `cli-continues`.
- Medium-confidence: GitHub README pages for independent tools whose code was not
  inspected in this pass. These describe project intent and feature surface but were
  not installed or live-tested here.

## Sources

| Source | URL | Quality | Notes |
|---|---|---|---|
| Claude Code CLI reference | https://code.claude.com/docs/en/cli-reference | Primary | Resume/continue CLI surface |
| Claude Code worktrees | https://code.claude.com/docs/en/worktrees | Primary | Native worktree isolation |
| Claude Code agent view | https://code.claude.com/docs/en/agent-view | Primary | Background agents and limitations |
| Claude Code hooks | https://code.claude.com/docs/en/hooks | Primary | Worktree hooks and lifecycle events |
| Codex CLI docs | https://developers.openai.com/codex/cli | Primary | Codex CLI scope and install |
| Codex AGENTS.md docs | https://developers.openai.com/codex/guides/agents-md | Primary | Codex instruction discovery and 32 KiB default cap |
| OpenAI `codex-plugin-cc` | https://github.com/openai/codex-plugin-cc | Primary project + code-inspected | `/codex:transfer`, app-server import RPC, import ledger behavior |
| `cross_agent_session_resumer` | https://github.com/Dicklesworthstone/cross_agent_session_resumer | GitHub project | Multi-provider native-ish session conversion |
| `agent-session-bridge` | https://github.com/bohdanpodvirnyi/agent-session-bridge | GitHub project | Persistent local mirror/sync approach |
| `cli-continues` | https://github.com/yigitkonur/cli-continues | GitHub project + code-inspected | 16-tool any-to-any resume/handoff, native same-tool resume, injected cross-tool context |
| `tmux-claude-session-manager` | https://github.com/craftzdog/tmux-claude-session-manager | GitHub project | Claude-only tmux session manager |
| `tmux-claude-code` | https://github.com/MaxGhenis/tmux-claude-code | GitHub project | Claude transcript search/resume in tmux |
| `agent-bridge` | https://github.com/quilin-ai/agent-bridge | GitHub project | Live Claude/Codex bridge |
