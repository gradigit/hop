# hop — guide for AI agents working on this repo

`hop` hands off a coding session between **Claude Code and Codex CLI**: it reads session
transcripts straight off disk, rebuilds them via a canonical IR, and launches the other tool in a
new terminal tab with the prior context as its first message. It can also **fork/clone the repo +
chat into an isolated parallel session** (`hop fork <name>` / `hop spawn`). Python, **stdlib-only core**.

Authoritative docs: `README.md` (usage + fidelity limits) · `docs/REVIEW.md` (current state, audit,
what was removed & why) · `docs/PRIOR-ART-COMPARISON.md` (current prior-art matrix) ·
`docs/MASTER-PLAN.md` (as-planned design, historical) ·
`experiments/RESULTS.md` + `research/FINDINGS.md` (the data behind the design).

## Commands (this machine uses `uv`; bare `python3`/`pytest` are intercepted — always use `uv run`)
- Tests:    `uv run --extra tokens --with pytest python -m pytest tests/ -q`
- Run CLI:  `uv run --extra tokens python -m hop <args>`  (or the installed `hop <args>`)
- Status:   `uv run --extra tokens python -m hop status`  (repo-scoped Claude/Codex session picker)
- Resume:   `uv run --extra tokens python -m hop resume`  (exec newest repo session in this terminal)
- Schedule: `uv run --extra tokens python -m hop schedule 24.25h "prompt"`  (same-session delivery needs Ghostty/cmux/tmux input APIs)
- Install:  `uv tool install --with tiktoken .`  — **bump the version first** to force a
  clean reinstall; `uv tool` caches the build by version, so `--force` alone can reuse stale code.
- One-off:  `uv run --extra tokens python3 -c "..."`

## Layout
- `hop/canonical.py` — IR: `Session` / `Message` / `ToolCall` / `ToolResult` / `RateLimit`
- `hop/parsers/claude.py` — Claude JSONL → IR (file-order reconstruction, attachments, 429 marker)
- `hop/parsers/codex.py` — Codex rollout → IR (`apply_patch`/`custom_tool_call`, `is_error`, credits)
- `hop/render.py` — `full`/`dense`/`extract`/`hybrid` renderers + budget selector (`select_and_render`)
- `hop/inject.py` — single-consumption handoff message (neutral framing, secret redaction, 0600)
- `hop/terminals/` — new-tab adapters (`cmux` first when inside cmux, then `ghostty` default; wezterm/kitty/iterm2/tmux/apple/generic)
- `hop/clone.py` — isolated repo forks: APFS `cp -Rc` clone (default) or `git worktree`; mode-aware merge; name-validated/realpath-confined ls/path/merge/trash
- `hop/schedule.py` — delayed prompt queue: Ghostty/cmux/tmux same-pane input, or scheduled `--hop` / `--fork`
- `hop/ratelimit.py` — on-disk exhaustion detection (powers `⛔` in `hop list`)
- `hop/discover.py` — session enumeration + current-session/status metadata (exact, ancestor, and repo-contained cwd matching)
- `hop/distill.py` — LLM extraction fallback (granted **no tools**, no `bypassPermissions`)
- `hop/cli.py` — command surface: `hop` · `hop to <tool>` · `hop status` · `hop resume` · `hop fork [<name>] [--worktree]` · `hop spawn <name>` · `hop schedule <delay> <prompt>` · `hop fork ls|path|merge|trash` · `hop list` · `hop export`  (agent via `--claude`/`--codex`/`--agent`/`--source`; permission bypass opt-in via `--yolo`/`HOP_YOLO=1`)
- `tests/test_hop.py` (core parser/render/inject/terminal) · `tests/test_clone.py` (fork isolation: APFS/worktree/merge/trash) · `tests/test_cli_fork.py` (fork CLI + YOLO + agent-choice) · `tests/test_spawn.py` (`hop spawn`) · `tests/test_schedule.py` (`hop schedule`) · `tests/test_status_resume.py` (`hop status`/`hop resume`) — **89 tests**

## Design principles — do NOT regress these (each was hard-won; see docs/REVIEW.md)
- **Deterministic, external core.** Must work when the source agent is rate-limited and can't act —
  read transcripts off disk; agent skills are optional, never the critical path.
- **Single-consumption injection.** The handoff is the target's FIRST user message (never a
  persistent CLAUDE.md/AGENTS.md autoload); inline mode reads-then-deletes the artifact. This is
  what makes it 0-pollution.
- **Lossless on the conversation.** Keep every user/assistant message, in **file order** (timestamps
  are non-monotonic), deduped; recover content-bearing attachments. Reasoning + tool-output bodies
  are capped (documented in README "Fidelity & limits"), not the messages.
- **Assert only the irreducible** in handoff framing — no session-category claims, no prescriptive
  "proceed/ask first." The receiving agent has full context and decides. (This is why `session_kind`
  and the `watch` daemon were removed — don't re-add machinery that duplicates what the agent/user
  can already see or infer.)
- **Zero third-party runtime deps, no network, no telemetry.** `tiktoken` is an optional extra;
  the `zstd` CLI is used only for compressed `.zst` rollouts.

## Gotchas
- **Codex binary:** the interactive (fish) shell defines a `codex` function; the real binary is
  resolved via `command codex` / `shutil.which` and hop bakes the absolute path into the launcher.
- **`claude --session-id` errors if the UUID already exists** → always mint a fresh one.
- **Ghostty new-tab** needs one-time macOS Automation (TCC) approval on first spawn.
- **Reconstruction order is file order, not timestamp** — changing it will misorder narratives.
- Never commit `.hop/` artifacts (self-gitignored; may contain pre-redaction context).
- **Forks (`hop fork <name>`/`hop spawn`) are macOS-centric:** default isolation is APFS `cp -Rc`
  (instant COW, carries node_modules/.env; same-volume only) → falls to `--worktree` off APFS. Forks
  live BESIDE the repo at `../.forks/<repo>/<name>` (chmod 0700 — they hold verbatim secrets).
- **YOLO is OFF by default** for every spawn/handoff. `--yolo` or `HOP_YOLO=1` opts into
  `claude --dangerously-skip-permissions` / `codex --dangerously-bypass-approvals-and-sandbox`,
  including same-dir handoffs into the real repo.
- **Cached fork mode was deliberately DEFERRED** (GATE-B found a data-loss path: the guard can't stop
  relative-path Bash writes when cwd==real-repo). Ship isolated-only; don't re-add cached mode.
- **cmux:** real socket is `~/.local/state/cmux/cmux.sock`; CLI may not be on PATH → adapter falls
  back to the app bundle binary; uses `cmux workspace create --focus true` (`--focus` fixes bug #4090).
- **Scheduled prompts:** default `hop schedule` only injects into the same session when a reliable
  input API exists (Ghostty AppleScript `input text`/`send key`, cmux `send`/`send-key`, or tmux
  `send-keys`). It refuses unsupported terminals; use `--hop` or `--fork` when opening a future
  tab/session is desired.
- **Repo session recovery:** `hop status` is read-only and transcript-backed; it reports sessions whose
  recorded cwd matches the current repo, an ancestor, or a subdirectory. `hop resume` defaults to
  same-pane `exec`; use `--new --terminal tmux` to open a new tmux window.
- **`merge_fork` is mode-aware:** worktree branch is already in the shared `.git` (no fetch); an APFS
  clone's branch is fetched in. It only makes the branch *reachable* — never advances your branch.
- **Known gap / next:** the budget selector (`config.DEFAULT_BUDGET_TOKENS = 90_000`) is NOT
  target-context-aware (assumes a 200k window; Opus 4.8 = 1M, Codex ~272–400k). Proposed: target-aware
  budgets + an explicit `--reference`/agentic-read mode (write full transcript to a file, inject a
  small pointer).
