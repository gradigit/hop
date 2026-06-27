# Experiment Results

_Lab: `experiments/handoff_lab/`. Date 2026-06-17._

## E0 — Deterministic off-disk parsing (foundation)
Built canonical-IR parsers for **both** tools, tested on real files:
- `claude_parser.py`: reconstructs the main line via the parentUuid chain (verified: 929 records → 503 ordered messages on axis-pm). Handles tool_use/tool_result/thinking, compaction boundaries, and the synthetic 429 rate-limit record.
- `codex_parser.py`: parses rollout `response_item`/`event_msg`, links function_call↔output by call_id, extracts `rate_limits` telemetry. Verified on a 10,946-line / 17-compaction monster and a rate-limited xdocs session.
- **Both parse dead/rate-limited sessions with zero agent cooperation** — confirms the deterministic-external-core architecture.

## E1 — Token cost: naive replay is infeasible; cleaning is dramatic
tiktoken (o200k) counts of the *raw* `.jsonl` ("naive full replay") vs cleaned strategies:

| Session | tool | raw `.jsonl` | FULL (cleaned) | reduction |
|---|---|---|---|---|
| axis-pm | claude | **739,257** | 43,506 | 17× |
| cex-email | claude | **687,588** | 32,129 | 21× |
| xdocs | codex | **1,150,259** | 83,158 | 14× |

- Raw replay (688k–1.15M tok) **cannot fit any context window** — base64 images, full tool outputs, file-history snapshots, thinking signatures, duplicate content.
- Just cleaning + capping tool output → 14–21× smaller. HYBRID (~5k) and SUMMARY (~2k) measured in E2.

## E2 — Fidelity benchmark (fresh-agent recall probes, judged vs ground truth)
Method: per session, generate 10 recall probes (fact / decision / failed-approach / state-next / mid-detail) with a ground-truth answer key from the FULL transcript; a fresh agent answers using ONLY each artifact; a judge scores 0/1/2 vs the key. recall_pct = sum/(2·N)·100.

**v1 (generic distiller):**
| session | FULL | HYBRID | SUMMARY |
|---|---|---|---|
| axis-pm | 100 | 85 | 95 |
| cex-email | 100 | 75 | 85 |
| xdocs | 100 | 90 | 75 |

**v2 (extraction-first distiller — exhaustive decisions/bugs/failed-approaches/values, each with reasons):**
| session | hybrid_v2 (tok) | summary_v2 (tok) |
|---|---|---|
| axis-pm | 100 (5.5k) | **100** (3.0k) |
| cex-email | 80 (4.5k) | **95** (3.5k) |
| xdocs | 95 (4.1k) | **100** (3.1k) |

**Conclusions:**
- **FULL = 100% recall, always** (32–83k tok). 0-loss.
- **Whole-session exhaustive extraction ("summary_v2") = 98.3% avg @ ~3k tok** — near-lossless, 10–27× smaller than FULL, and *beats* recent-verbatim hybrid.
- The v1 losses were a **prompt-quality artifact**, not a fundamental limit: extraction-first recovered nearly all of it.
- Recent-verbatim "hybrid" is NOT the winner here: buried mid-session **failed-approaches** (e.g. the Ceffu OTP-swallow bug) are missed unless the distiller exhaustively extracts the *whole* session. Verbatim-recent adds tokens without adding buried-detail recall.
- Production tiering: **FULL when it fits budget (0-loss); else whole-session exhaustive-extraction + last-N verbatim (≈98% recall + verbatim live state) at ~5-6k tok.**

## E5 — UX mechanics (all validated live)

### E5a — `claude --session-id` idempotency
`claude --session-id <uuid>` **errors if the UUID already exists**: `Error: Session ID … is already in use.`
→ Deterministic spawn must **mint a fresh UUID** for each target session (never reuse).

### E5b — Ghostty deterministic new-tab spawn (LIVE)
AppleScript `new tab with configuration … in front window` succeeded end-to-end:
- ✅ new tab in current window (id returned: `tab-aa28a2400`)
- ✅ `initial working directory` honored (`PWD=/Users/example/Projects/seamless-handoff`)
- ✅ `environment variables` injected (`HO_MARKER` → read back as `handoff_ok_42`)
- ✅ `command` executed; spawned process read a 5,281-byte handoff file
- ✅ tab self-closed (`wait after command = false`, command exited)

**Design decision:** pass the handoff to the spawned agent via the **launched command's argument/file** (`agent "<handoff>"` or `agent "$(cat handoff)"`), NOT Ghostty's `initial input` — this sidesteps the slow-TUI input-timing gap entirely (recon gap #2 → avoided by design).

## E6 — End-to-end continuation tests (the real thing, not just recall)
Beyond recall probes: does a fresh agent given ONLY the `hop` handoff **continue the work correctly**?

### E6a — claude→codex, LIVE through a real spawned tab
`hop` built the FULL handoff (32k tok) → spawned a **real Ghostty tab** (`tab-aa28a1a00`) via the production terminal adapter → a fresh headless Claude in that tab, given only the handoff, answered correctly:
- repo = cex-email-monitor/security-lambda ✓ · open PR = **#23** ✓ · next step = "PR ready for sec-eng review, hand off link" ✓
- correctly named the **failed-approach to avoid**: blank parameter defaults / `deploy-sam.sh` only passing `EnableSchedule` → ping IDs nearly shipped silent (a buried mid-session detail) ✓
- spontaneously surfaced the 4 PR review assumptions. → Deep continuation, not surface recall.

### E6b — codex→claude (cross-tool direction), headless
`hop` built the FULL handoff (83k tok) from the xdocs **Codex** rollout → fresh Claude continued correctly:
- repo /Users/example/xdocs ✓ · branch model-free-okf-handoff ✓
- what `xdocs-nm` is (zero-ML soft-fork, no embeddings/rerankers/BM25/FTS5) ✓
- structural bug fixed (sitemap-only fabricated endpoint hits) ✓ · acceptance floor **0.794** ✓
- even surfaced the real Codex usage-limit blocker. → **Both tools, both directions validated.**

### Resolved recon gaps
- #3 session-id idempotency → fresh UUID required (E5a). ✓
- #2 initial-input timing → avoided by using `command` arg (E5b). ✓
- Native Codex import → **absent in 0.139.0** (no import/migrate/ingest/convert subcommand). Bridge must be built. ✓
