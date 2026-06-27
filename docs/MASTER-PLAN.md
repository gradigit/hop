# Master Plan — Seamless Claude ↔ Codex Session Handoff

> **STATUS (post-build): this is the as-PLANNED design, kept as a record.** It shipped as `hop`
> (see README.md). Several things changed during build + adversarial review — notably the `watch`
> daemon and the `session_kind` heuristic were **removed**, and the handoff framing was simplified.
> For the authoritative current state, see **docs/REVIEW.md** and **README.md**, not this file.

_Status: DRAFT pending v2 fallback data + user sign-off. Date 2026-06-17._

## 1. What the data decided

| Question | Verdict | Evidence |
|---|---|---|
| Where does the handoff logic live? | **External, deterministic, off-disk.** Agent skills are an optional enhancement, never the critical path. | Rate-limited agent can't act; transcript is always on disk (E0). |
| Naive full-transcript replay? | **Infeasible** (688k–1.15M tokens). | E1 |
| Best fidelity strategy? | **FULL cleaned transcript = 100% recall** at 32–83k tok. Distillation loses 15–25% (buried mid-details, failed-approaches). | E2 |
| Is FULL "polluting"? | **No.** Pollution = stale *persistent autoload* (your disabled hook). Single-consumption injection solves it regardless of size. | Recon (disabled hook), methodology |
| Native-format conversion (true resume)? | **Reject.** Prompt-injection gives equal fidelity (100%), version-robust, symmetric, no DB-corruption risk. | E2 + schema-drift findings |
| Native Codex import? | **Absent in 0.139.0.** Must build the bridge. | CLI probe |
| New-tab spawn? | **Ghostty AppleScript works** (validated live); terminal-adapter layer for portability. | E5b |
| Rate-limit detection from disk? | **Yes, both tools.** Codex proactive (used_percent), Claude reactive (429 record). | Recon §2 |
| Build vs adopt? | **Build self-contained.** No tool solves the real pain; closest converters have supply-chain red flags. | Research §6 |

## 2. Architecture

```
                    ┌─────────────────────────────────────────────┐
                    │  swap CLI  (Python 3, stdlib-only core)      │
                    └─────────────────────────────────────────────┘
   reads disk             core engine                 writes / spawns
 ┌──────────────┐   ┌──────────────────────┐     ┌──────────────────────┐
 │ ~/.claude/   │──▶│ parsers → canonical  │     │ injection: target     │
 │  projects/   │   │   IR (claude/codex)  │──▶  │ agent's FIRST message │
 │ ~/.codex/    │   │ renderers: full /    │     │ (single-consumption)  │
 │  sessions/   │   │   hybrid (adaptive)  │     │ terminal-adapter:     │
 └──────────────┘   │ budget selector      │     │ spawn new TAB (cwd)   │
                    │ rate-limit detector  │     └──────────────────────┘
                    └──────────────────────┘
```

### Components
1. **Parsers** (proven): `claude_parser`, `codex_parser` → canonical IR. Read dead/rate-limited sessions off disk. Handle compaction, sub-agent out-of-line files, .zst (via `zstd` CLI for cold files).
2. **Renderers** (validated E2): `full` (cleaned verbatim, adaptive tool-output caps) = 100% recall; `extract` = **whole-session exhaustive extraction** (decisions/bugs/failed-approaches/values, each with reasons) = ~98% recall @ ~3k tok; `hybrid` = `extract` + last-N turns verbatim (adds verbatim live working-state for seamless continuation, ~5-6k tok). NOTE: extraction must cover the WHOLE session, not just the "older" part — buried mid-session failed-approaches are the main loss vector.
3. **Budget selector**: choose **FULL if `tok(full) ≤ BUDGET`** (default ≤ ~45% of target context, e.g. 90k tok — covers nearly all real sessions; our 3 were 32–83k). Else fall back to **HYBRID** (extract + recent verbatim). Always surface the choice + recall estimate + what was compressed (no silent truncation).
4. **Injection (single-consumption)**: handoff becomes the target agent's first user message.
   - Primary: launch `<target> "<handoff>"` (positional prompt). Symmetric for both tools.
   - For huge payloads / clean shell: write `.handoff/incoming-<ts>.md`, launch `<target> "Continue this handed-off session. Full context: @.handoff/incoming-<ts>.md"`, and (Claude) an optional SessionStart hook that read-then-archives. Never persistent autoload.
   - Framing: factual ("The prior session did X… current state is Y…"), NOT imperative (avoids prompt-injection defenses); ends with the explicit next step.
5. **Terminal-adapter layer**: detect via `$TERM_PROGRAM`/env; spawn a new TAB running the target in `cwd=repo`. Adapters: `ghostty` (AppleScript — default here), `wezterm` (cli), `kitty` (remote), `tmux`, `iterm2`, `cmux`, fallback (`open -na` / print command for manual paste).
6. **Rate-limit watcher** (optional daemon): poll session mtimes; detect Claude 429 / Codex `usage_limit_exceeded` + proactive Codex `used_percent>threshold`; on trip → auto-export handoff and (opt-in) auto-spawn the other tool's tab. Solves "stuck with dead sessions."

## 3. CLI surface (proposed; name TBD — `swap`)

| Command | Does |
|---|---|
| `swap` | Snapshot current session (auto-detect cwd+newest+tty), pick the *other* tool, spawn a new tab continuing it. The headline switch. |
| `swap to claude\|codex` | Force target tool. |
| `swap fork` | Fork the **same** tool into a new tab (fixes "native fork doesn't open a tab"). |
| `swap --here` | Print/emit handoff for the current window (no spawn) — for piping or manual paste. |
| `swap list` | Enumerate active sessions across both tools (mtime-ranked, with rate-limit status). |
| `swap export <session>` | Emit the handoff artifact for a specific session (full/hybrid). |
| `swap watch [--auto-spawn]` | Run the rate-limit watcher. |

Flags: `--strategy full\|hybrid\|auto`, `--budget N`, `--model`, `--dry-run`, `--terminal <adapter>`.

## 4. Stack & distribution
- **Python 3, stdlib-only core** (json, subprocess, pathlib, argparse). Zero runtime deps → zero supply-chain risk, fully auditable, matches your stack. `tiktoken` optional (graceful char-estimate fallback). `zstd` CLI used only for cold compressed rollouts.
- Small package `swap/` with console entry point; install via `pipx`/`uv tool install` from this local repo (no curl|bash, no remote install).
- Optional Claude skill (`/handoff-swap`) as the *enhancement* layer when usage remains (richer narrative), delegating to the same engine.

## 5. Security posture (self-build)
- No third-party runtime deps; no network calls; no telemetry. Reads only local session files; writes only handoff artifacts + spawns local terminals.
- Handoff artifacts are treated as **untrusted text** when injected: factual framing, clearly fenced as "prior session context," so a malicious string in a transcript can't easily become an instruction to the new agent.
- `.handoff/` artifacts git-ignored by default; single-consumption (archived after load).

## 6. Build phases (Phase 5)
1. Promote `handoff_lab` parsers/renderers into a clean `swap/` package (+ unit tests on real-file fixtures).
2. Budget selector + injection framing + `swap export` / `--here`.
3. Terminal-adapter layer (ghostty first) + `swap` / `swap to` / `swap fork` (spawn).
4. `swap list` + rate-limit detector + `swap watch`.
5. End-to-end validation on the 6 dual-use repos (emulated with fresh Claude where Codex usage is needed); bug-fix loop; docs.

## 7. Open items for user sign-off
- CLI name (`swap` vs `seam` vs `ho` vs `handoff`).
- Watcher: launchd background service vs foreground-only `swap watch`.
- Auto-spawn on rate-limit: opt-in default? (spawns a tab unprompted).
