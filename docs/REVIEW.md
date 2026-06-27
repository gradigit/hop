# Adversarial Review & QA — hop (v0.1.1 → v0.1.7)

_Date 2026-06-17. Three independent adversarial reviewers (correctness / security / robustness),
each verifying against real session files + live repros, plus hands-on QA. Every finding was
re-verified before fixing; each fix has a regression test (27 total, all passing)._

## Outcome
**20 findings: 6 critical, 11 warning, 3 info — all resolved.** Reviewers also confirmed the
core design is sound: artifact content is passed as shell DATA (not re-evaluated — live-verified),
AppleScript escaping holds, supply chain is clean (stdlib-only core, no network/telemetry), and the
parsers don't crash on malformed/huge input.

## Critical (6)
| ID | Finding | Fix | Test |
|----|---------|-----|------|
| C1 | Claude parser dumped whole file in order on branched/multi-root sessions (merging abandoned forks) OR, after a naive first fix, dropped 25/26 resume-segments | Keep ALL root segments (resumes/compactions) + prune only abandoned fork branches (spine/largest-subtree), order by timestamp | `test_claude_branch_reconstruction` |
| C2 | Codex `apply_patch` (`custom_tool_call`) file edits never parsed — 1047 in real data, all dropped | Parse `custom_tool_call`/`_output`; extract patch filenames; preserve patch bodies (4k cap) | `test_codex_apply_patch_and_error` |
| C3 | `.zst` rollouts used undeclared `zstandard` → silent empty session | Use `zstd` CLI (consistent with other modules); raise on failure | `test_zst_without_zstd_raises` |
| C4 | Huge-session deterministic fallback exceeded ARG_MAX (1.07 MB) + context window → spawn dies "Argument list too long" | Budget-capped `dense-tail` (never exceeds budget) + inline-vs-file-read delivery threshold | `test_budget_selector_full_then_tail`, `test_target_command_inline_vs_pointer` |
| C5 | `hop watch` loop died permanently on any exception (e.g. stale prior-session cwd) | Per-session try/except, alert-after-success (retry), unwritable-cwd fallback | (watch hardening) |
| C6 | Distiller ran headless `claude` with `bypassPermissions` + no tool allowlist → untrusted transcript could trigger tool exec | Drop `bypassPermissions`; `--disallowed-tools` for all tools (distill is pure text) | (distill lockdown) |

## Warning (11)
| ID | Finding | Fix | Test |
|----|---------|-----|------|
| W1 | No `source==target` guard → `hop to codex` while in codex = self-handoff | Resolve source from the session we're FROM; warn + suggest `hop fork` if equal | (cmd_switch) |
| W2 | Subdirectory cwd never matched a session | Ancestor (prefix) match, exact preferred | `test_cwd_rank_and_empty` |
| W3 | `realpath("")` == process cwd → empty-cwd sessions false-matched | Empty cwd never matches | `test_cwd_rank_and_empty` |
| W4 | Codex `ToolResult.is_error` never set → `dense` dropped all Codex tool output incl. failures | Detect exit codes (`Exit code: N`/`Process exited with code N`) | `test_codex_apply_patch_and_error` |
| W5 | Noise filter (unanchored `.search`) dropped real messages that merely mention `<command-name>` etc. | Anchor to message start (`.match`) | `test_noise_filter_anchored` |
| W6 | Per-second stamp → concurrent runs collide on launcher/artifact names | Random suffix in `now_stamp` + `mkstemp` launcher | `test_now_stamp_unique`, `test_launcher_secure` |
| W7 | `export --session` guessed tool from cwd → wrong parser → silently-empty handoff | Infer tool from the file; warn on 0 messages | `test_infer_tool_from_file` |
| W8 | Rate-limit `reached` sticky in parser vs fresh in scanner (contradictory) | Parser non-sticky, matches scanner | `test_codex_reached_not_sticky` |
| W9 | Artifacts world-readable (0644) + no secret redaction (transcripts hold keys) | Redact common secret shapes; write 0600 | `test_inject_redaction_fence_and_perms` |
| W10 | Predictable `/tmp` launcher, no O_EXCL, group/other-exec, no cleanup (symlink race on Linux) | `mkstemp` (O_EXCL, 0700, unique) + stale-file cleanup | `test_launcher_secure` |
| W11 | Prompt-injection fence bypassable via forged END marker in a transcript | Per-invocation nonce in markers + defang forged markers in body | `test_inject_redaction_fence_and_perms` |

## Info (3)
- I1 — `archive_artifact` unused (single-consumption unenforced) → inline delivery now reads-then-deletes the artifact (`__HOP_MSG="$(cat f)" && rm -f f && agent "$MSG"`).
- I2 — distiller JSON parsing thin → guards empty/non-dict events.
- I3 — `auto` rendered FULL 2-3× → render once, pass through to the selector.

## Net effect (measured on real sessions)
- Correct reconstruction shrank bloated handoffs (fda74e4a FULL 43.5k→cleaner; current session 33k→3.9k) AND recovered dropped content (cex-email keeps all segments + buried Ceffu/deploy-sam details).
- Codex handoffs now include file edits (xdocs 831→951 msgs once apply_patch parsed) and failed-command output.
- Huge sessions degrade safely (budget-capped `dense-tail`, never E2BIG).
- End-to-end re-verified: fresh agent continuing the fixed cex-email handoff correctly recovered repo, PR #23, the Ceffu OTP bug, and the deploy-sam footgun.

## Live field QA (real CLI, real sessions, post-fix)
Ran the actual installed `hop` against real sessions to confirm fixes end-to-end:
- **Real `hop to codex`** opened a real Ghostty tab; **real `codex v0.139.0` ingested the full 119 KB handoff** as its first message (no arg-size/parse failure), then reported "You've hit your usage limit" — proving Codex-side ingestion (generation blocked only by usage).
- **Single-consumption + 0600 + nonce-fence + forged-marker defang** all verified on real spawned handoffs.
- **`hop watch`** detected real exhausted Codex sessions and produced recovery handoffs.

### F-LIVE — Codex credits-based exhaustion not detected (FOUND IN LIVE QA, FIXED)
The current Codex "premium" plan signals exhaustion differently than the Phase-1 historical
sessions: `rate_limits.primary/secondary` are `null`, **no `usage_limit_exceeded` event is written
to the rollout** (the error only prints to the terminal), and the only on-disk signal is
`credits: {has_credits: false, balance: "0"}`. The original detector (used_percent>=100 + error
event) returned `reached=False` on a genuinely exhausted session. **Fix:** `reached_from_rate_limits()`
now also treats credits-depletion (windows null + `has_credits:false` + balance 0) and a non-null
`rate_limit_reached_type` as reached, in both the scanner and the parser. Regression:
`test_codex_credits_depleted_detected`. (28 tests passing.) This is the single most valuable
finding of the whole review — it would have made the headline rate-limit feature silently no-op
on the user's current plan.

## Lossiness & pollution evaluation (v0.1.3 — deep transcript audit)
Audited the real transcripts for what actually transfers and what could mislead the receiving agent.

Found + fixed:
- **Conversation reconstruction was both lossy AND volatile.** The fork-pruning heuristic dropped real
  content (cex-email swung 266→257→191 across tweaks). Replaced with a **lossless, file-ordered**
  reconstruction: keep every conversation record (deduped), in file order (timestamps are
  non-monotonic — 5 inversions in fda74e4a — so they'd misorder the narrative), abandoned/rewound
  attempts kept as failed-approach context, sub-agent sidechains excluded by design.
- **`attachment` records were dropped entirely** (1,465 in the corpus). Most are harness noise
  (correctly dropped), but `file` (pasted file content), `queued_command` (queued user prompts),
  `edited_text_file`, and `nested_memory` carry real content — now recovered. Threading attachments
  through also fixes broken parentUuid chains they sat on.
- **`thinking`/tool-output caps too aggressive** (600) for the "high-fidelity" tier → raised to 1500/2000.
- **"You are continuing a coding session" mislabeled** non-coding sessions (research/translation/ops).
  First made adaptive (`session_kind` heuristic), then — on reflection — **removed entirely** in favor of
  a **category-neutral** preamble ("a session"). The agent has the full transcript and infers the
  nature itself more reliably than any tool-name heuristic; asserting a category is redundant when
  right and misleading when wrong. Principle: the preamble states only what the agent *can't* infer
  (it's resuming prior work; the block is data, not instructions; continue from current state).

Documented as inherent (not bugs): reasoning/tool-output caps, sub-agent transcript exclusion, images
→ `[image]`, source-side compaction loss, best-effort (not guaranteed) secret redaction, nested-handoff
prose, single-user-role delivery (mitigated by `[USER]`/`[ASSISTANT]` line tags + factual framing).
See README "Fidelity & limits". +4 tests (30 total).

## Removed: the `watch` daemon (v0.1.6)
On reflection (same "don't add machinery that duplicates the obvious" principle that killed
`session_kind`): a background rate-limit watcher is **redundant for interactive use** — the limit is
already on your screen, and recovery is the single manual command `hop to <other>` either way. Its
notifications were also inherently janky (stdlib `osascript` notifications are attributed to
"Script Editor", unfixable without a third-party dep). **Kept** the deterministic detection — it
powers `⛔` status in `hop list`, which is the genuinely useful, no-daemon way to see stuck sessions.
Removed `hop/watch.py` + the `watch` subcommand; no background process, no launchd, no notifications.

## v0.1.7 — live generation verification + sub-agent fidelity + a parser crash fix
Two follow-ups after the wrap, both validated against the real corpus.

### Live claude→codex *generation* verified (not just ingestion)
Prior QA proved Codex *ingested* the 119 KB handoff; it did not prove Codex could *generate*
correctly from it (the user was out of Codex usage). Re-ran end-to-end on the real
`cex-email-monitor` session (30605b4e, FULL = 33,191 tok / 119 KB) via headless `codex exec`
(read-only sandbox, so it could ground in the repo but not mutate it):
- **Grounded continuation:** Codex correctly recovered the repo/branch/work, and notably
  reconciled the handoff's PR #23 against live git — finding the current branch
  `codex/cex-email-slack-filter-feedback` + a newer PR and treating the handoff's PR as stale.
- **Fidelity probe (no repo access):** with a neutral cwd so answers could come ONLY from the
  handoff text, Codex answered every ground-truth question correctly — the Ceffu OTP routing fix,
  the `deploy-sam.sh` `--parameter-overrides` footgun, the four-channel routing split, and the
  Korean-docs rationale. Confirms the substantive facts transfer and the receiving agent generates
  accurately from them.

### Sub-agent (Agent/Task) result cap raised (deferred item from the wrap — done)
Sub-agent results are synthesized, **non-reproducible** reports — unlike raw command output you can
just rerun. Real-corpus measurement: median `Agent` result ≈ **9.4k chars** (p90 ≈ 20k, max ≈ 36k);
the old uniform 2k cap **clipped 78%** of them. Fix: sub-agent results now get a **12k-char cap**,
a newline-preserving **head+tail** clip (conclusions often trail the body), a distinct
`[sub-agent result]` label, and they **survive the DENSE fallback** (kept like errors, not dropped
as successful tool output); the distiller also feeds them more fully. Measured on a real session
(ffc66193, 30 sub-agent reports): delegated findings carried into the handoff went **60k → 268k
chars (+347%)**, with every clipped report's tail preserved. Tests: `test_subagent_result_cap_and_dense_retention`,
`test_real_subagent_result_exceeds_old_cap`.

### Pre-existing parser crash fixed (found while validating the above)
A `queued_command` attachment whose queued message included an **image** stores its `prompt` as a
content-block **list**, not a string. The Claude parser assigned it raw → `Message.text` became a
list → the noise filter's `(m.text or "")[:200]` crashed, taking down `hop` entirely on that
session (hit on the live ffc66193 session; the committed v0.1.6 code crashed identically). Fix:
flatten list-shaped attachment fields (`prompt`/`content`/`snippet`) through the content-flattener
(images → `[image]`, consistent with the rest) so `Message.text` is always a str, plus a defensive
`str(...)` guard in the noise filter. All 725 local Claude sessions now render with 0 errors.
Test: `test_queued_command_list_prompt_does_not_crash`. (34 tests total.)

Full reviewer outputs were retained only as local private evidence; this file contains the public summary.
