# hop — seamless session handoff between Claude Code and Codex CLI

Switch the agent you're working with **mid-session, in a new terminal tab — carrying your full
conversation forward with zero context pollution** — even when the source agent is rate-limited and
can't act. (Lossless on the conversation; verbose reasoning/tool-output are capped — see "Fidelity & limits".)

```
hop                 # snapshot this session → open a new tab continuing it in the OTHER tool
hop to codex        # … to a specific tool (shorthand: hop codex / hop claude)
hop status          # show this repo's Claude/Codex sessions, models, timestamps, limit state
hop resume          # resume the newest session for this repo (Claude or Codex) in this terminal
hop fork            # native-fork this session into a new tab (same tool, same dir)
hop fork <name>     # ISOLATED fork: clone the repo + fork the chat into a new tab in the clone
hop spawn <name>    # fresh worktree-aware session in a new isolated fork
hop schedule 24.25h "prompt"  # type a prompt into this session later (24h15m)
hop list            # recent sessions across both tools, with ⛔ rate-limit status
hop export          # print the handoff artifact (pipe / inspect)
```

## Why it works (the design, validated by experiment)

- **Deterministic & external.** `hop` reads session transcripts straight off disk
  (`~/.claude/projects/…` and `~/.codex/sessions/…`) and rebuilds them via a canonical IR.
  It needs **zero cooperation from the agent**, so it works precisely when you've hit a limit and
  the agent is dead. Agent skills are an optional extra, never the critical path.
- **Single-consumption injection = zero pollution.** The handoff becomes the new agent's *first
  user message* (not a persistent `CLAUDE.md`/`AGENTS.md` autoload), so it can never rot into
  stale context that re-loads on every future session.
- **FULL-first, high-fidelity.** By default `hop` sends the full cleaned transcript — **every
  user/assistant message verbatim, file edits (incl. Codex `apply_patch`) preserved, abandoned/
  rewound attempts kept as "what was tried" context** — when it fits a token budget. Reasoning
  traces and long tool *outputs* are capped (they're verbose and reproducible). For huge sessions
  it falls back to a deterministic DENSE transcript, then a budget-capped tail, or an LLM
  **extraction** (~98% recall at ~3k tokens) if available. See "Fidelity & limits" below.
- **Real new tab.** A terminal-adapter layer opens an actual new tab in your repo (Ghostty
  validated; Herdr (incl. the Windows app over WSL2), WezTerm/kitty/iTerm2/tmux/Apple Terminal supported).

See `docs/MASTER-PLAN.md` for the architecture, `experiments/RESULTS.md` for the data, and
`docs/PRIOR-ART-COMPARISON.md` for the current prior-art matrix.

## Install

```fish
# from a local checkout (zero third-party runtime deps; tiktoken optional)
uv tool install .
# or with precise token accounting:
uv tool install --with tiktoken .

# from GitHub:
uv tool install --with tiktoken git+https://github.com/gradigit/hop.git
```

`hop` is then on your PATH. (Dev: `uv run --extra tokens python -m hop …` from the repo.)

### Ghostty one-time permission
The first time `hop` opens a tab, macOS asks to allow controlling Ghostty (Automation/AppleScript).
Approve it (System Settings → Privacy & Security → Automation). This is a standard TCC prompt.

## Usage

```fish
# You're in Claude, hit your weekly limit (or just want Codex). From the repo:
hop                       # → opens a Codex tab continuing exactly where you were

hop to claude             # force the target
hop --strategy extract    # tiny ~3k-token handoff (needs an LLM; ~98% recall)
hop --strategy full       # force full transcript
hop --no-llm              # never call an LLM (fully deterministic: full→dense)
hop --dry-run             # show what it would spawn, without opening a tab
hop --no-spawn            # write the handoff file + print the continue command

hop status                # which Claude/Codex sessions exist for this repo?
hop resume                # exec the newest one in this terminal/pane
hop resume --new --terminal tmux  # open it in a new tmux window instead

hop fork                  # branch this session into a parallel tab (native fork + tab)
hop schedule 24.25h "pick up where we left off"   # queue a same-session prompt for later

hop list                  # see all live sessions; ⛔ marks ones that hit their rate limit
```

When a session hits its limit, you see it in the terminal (or at a glance in `hop list`) — just
run `hop to <other>` in that repo. There is intentionally **no background watcher daemon**: it would
mostly duplicate what's already on your screen, and a stdlib-only notification can't even brand
itself (`osascript` notifications show up as "Script Editor"). The deterministic core handles the
hard part (reading the dead session off disk) regardless.

## Flags
`--strategy {auto,full,dense,extract,hybrid}` · `--budget <tokens>` (default 90k) ·
`--model <m>` · `--terminal <adapter>` · `--no-llm` · `--next "<focus>"` (explicit next focus) ·
`--session <id-prefix>` (disambiguate when multiple sessions are active in one repo) ·
`--dry-run` · `--no-spawn` · `--cwd <dir>` · `--source {claude,codex}` ·
`--yolo`/`--no-yolo` (see Permissions)

## Finding and resuming repo sessions
When you enter a repo and do not remember whether the work was last in Claude or Codex, run:

```fish
hop status
```

It scans local transcript files for sessions whose recorded cwd matches the repo, an ancestor, or a
subdirectory,
then shows the newest matches across both tools: session id, last-used time, model, branch, cwd,
rate-limit state, and the terminal adapter hop would use for `--new` launches. The newest repo
session is marked with `*`.

```fish
hop resume                         # continue the newest repo session in this terminal/pane
hop resume --tool claude            # only consider Claude sessions
hop resume --session 019ef58c       # pick a specific id prefix
hop resume --next "continue tests"  # send an immediate starting prompt
hop resume --new --terminal tmux    # open in a new tmux window
```

Default `hop resume` uses `exec`, so the `hop` process becomes `claude --resume …` or
`codex resume …` in the same shell, which fits SSH/mosh/tmux workflows. Use `--new` when you want a
separate terminal tab/window; inside tmux, the existing adapter opens a new tmux window.

## Scheduling a prompt for reset time
When a session is out of usage and you know when it resets, queue the next user prompt from inside
the agent shell:

```fish
hop schedule 24.25h "continue with the queued fix"       # 24 hours + 15 minutes
hop schedule 90m "rerun the failing check"
hop schedule --at-reset --prompt "continue"              # if the session file has a reset timestamp
hop schedule --hop --to codex 24.25h "continue in Codex" # intentionally opens the normal hop target
hop schedule --fork --fork-name retry 24.25h "continue"  # intentionally opens an isolated fork
hop schedule ls
```

Default scheduling sends the prompt back into the **same terminal session** using a real input API:
Ghostty AppleScript (`input text` + `send key enter`), cmux (`send` + `send-key enter`), or tmux
(`send-keys`). If hop cannot identify one of those targets, it refuses same-session scheduling instead
of pretending that writing to `/dev/tty` would become agent input. Use `--hop` or `--fork` when you want
a new terminal/session at fire time. Scheduled jobs are private JSON files under `.hop/schedules/` plus
a detached Python sleeper; they survive the shell command exiting, but they are not a reboot-proof
launchd queue.

### Permissions (YOLO) — opt-in
Spawned sessions keep normal permission prompts by default. Pass `--yolo`, or set `HOP_YOLO=1`, to
launch with permission prompts bypassed (`claude --dangerously-skip-permissions` /
`codex --dangerously-bypass-approvals-and-sandbox`). Precedence is flag → `HOP_YOLO` env → safe
default. This bypasses approvals **including same-dir handoffs into your real repo** (`hop`/`hop to`),
not just isolated clones, so keep it explicit.

## From inside an agent session
Both Claude Code and Codex have shell mode via `!` — so from within a session you run
`!hop to codex`, `!hop fork <name>`, `!hop spawn <name>`, etc. hop reconstructs from the transcript on
disk, so it needs **no cooperation from the live agent** (works even when it's rate-limited). The
spawned tab runs the agent via a `bash` launcher (`cd` into the target dir → agent → on exit, drops to
your `$SHELL` so the tab stays open).

For usage-limit waits, `!hop schedule 24.25h "prompt"` queues a prompt back into the same Ghostty,
cmux, or tmux terminal without opening a new window. `--hop` and `--fork` are the explicit exceptions:
they run the normal handoff or isolated-fork flow at fire time and therefore may open a new tab/window.

If several sessions are active in the same repo, `hop` uses the most recent and **warns** with the
alternatives; pick a specific one with `--session <id-prefix>` (see `hop list`). The handoff framing
is deliberately minimal — it tells the new agent it's resuming prior context (data, not instructions)
and nothing about *how* to behave (no "proceed"/"ask first"); use `--next "..."` to give explicit
direction.

## Isolated forks — parallel agents in one repo
When you want to branch work into a parallel agent session *without* the two clobbering each
other's files, `hop fork <name>` gives you isolation **and** carries the primed conversation:

```fish
hop fork parser-fix         # APFS copy-on-write clone of the repo + fork THIS chat into a tab in the clone
hop fork parser-fix --worktree   # use a git worktree instead of an APFS clone
hop spawn audit             # a FRESH session in a new isolated fork, told (factually) where it is + sibling forks
hop fork ls                 # list this repo's forks
hop fork merge parser-fix   # make the fork's branch reachable from the source (then `git merge` / open a PR)
hop fork trash parser-fix   # remove a fork (refuses to nuke uncommitted worktree changes; prefers macOS Trash)
```

- **Which agent.** `hop fork <name>` / `hop spawn <name>` launch the tool you're currently in
  (auto-detected), or pick one explicitly with **`--claude` / `--codex`** (or `--agent claude|codex`;
  `--source` still works as an alias).
- **Isolation primitive.** Default is an **APFS `cp -Rc` clone** — an instant copy-on-write copy of
  the *whole* working dir (incl. `node_modules`/`.env`/build state), ~0 disk until files diverge, a
  fully independent git repo. `--worktree` uses a linked `git worktree` (lighter; shares `.git`).
  Forks live *beside* the repo at `../.forks/<repo>/<name>` (chmod 0700 — clones hold verbatim secrets).
- **Isolated by design (no cached-mode footgun).** The forked agent runs **in the clone** (`cwd=clone`),
  so every edit naturally lands in the fork — no guard hooks, no writes leaking into your real tree.
  (A cache-preserving "launch-in-place" mode was evaluated and **deliberately deferred**: it can only
  hit the prompt cache by running in the original dir, where a relative-path command can corrupt the
  source — see `docs/REVIEW.md`. Cost of isolation: Claude re-ingests the conversation once; Codex
  forks are cold regardless.)
- **Merge is mode-aware.** A worktree fork's branch is already in the shared `.git` (just `git merge`);
  an independent clone's branch is fetched in. `hop fork merge` only makes the branch *reachable* — it
  never advances your branch; you `git merge`/PR it yourself.

## Security
Stdlib-only core, **no third-party runtime deps, no network calls, no telemetry**. Reads only local
session files; writes only handoff artifacts (under `.hop/`, git-ignored, single-consumption) and
spawns local terminal tabs. Handoff content is injected with factual framing fenced as "prior
session context", so a hostile string inside a transcript is not treated as a new instruction.

## Fidelity & limits (be honest about what transfers)
The reconstruction is **lossless on the conversation**: every user + assistant message is kept
verbatim, in file order (the true write sequence; timestamps are non-monotonic and not used for
ordering), deduped, with content-bearing attachments (pasted files, queued prompts) recovered and
harness noise (hook output, tool/skill/agent listings, reminders) dropped. **Resumed and forked
sessions are self-contained in the one file hop reads** (verified: Claude/Codex `resume` appends
in place; `fork` copies the full history into the new file) — so a handoff of a resumed/forked
session is complete. What is **capped or omitted** by design:
- **Reasoning/`thinking`** capped (~1.5k chars/turn) and **tool-output bodies** capped (~2k chars)
  in FULL — the decisions/results that matter are in the message text; raw outputs are reproducible.
- **Sub-agent (Agent/Task) results ARE captured** in the main transcript and treated as
  high-value: they're synthesized, non-reproducible reports, so they get a **generous ~12k-char
  cap** (vs ~2k for raw command output), a newline-preserving **head+tail** clip (a report's
  conclusion often trails its body), and they **survive the DENSE fallback** (kept like errors,
  not dropped as "successful tool output"). Only their internal step-by-step traces live in
  separate files and are not inlined.
- **Images** become `[image]` placeholders (visual content not transferred).
- If the source session was **compacted**, its pre-compaction detail is already the tool's summary
  (lossy at the source, before `hop`).
- Secrets are **best-effort redacted**; artifacts are written `0600`.
- Large handoffs use a compact file-read pointer instead of passing the whole context as one argv;
  this avoids Linux's per-argument `E2BIG` / "Argument list too long" failure.

Possible-confusion notes: the handoff arrives as one user-role message (each line tagged
`[USER]`/`[ASSISTANT]`); rewound/abandoned attempts appear chronologically (later state supersedes);
re-handing-off a session that was itself a handoff nests the prior context (fenced + nonce-marked).

## Status
v0.1.1 — **handoff** is mature/validated: FULL = lossless-on-messages (~100% fact-recall in probes),
~98% extract, **live claude→codex generation verified**, codex→claude continuation, `hop list` flags
exhausted sessions incl. credits-based plans, `hop status`/`hop resume` recover the right repo
harness quickly, sub-agent reports get a ~6× cap, and `hop schedule` queues reset-time prompts back
into Ghostty/cmux/tmux sessions. **93 unit tests.**

**Isolated forks (`hop fork <name>` / `hop spawn`)** are built + unit-tested — with
explicit agent choice (`--claude`/`--codex`/`--agent`) and opt-in permission bypass (`--yolo` /
`HOP_YOLO=1`) — behind an
adversarial design review (`docs/REVIEW.md`). Live-validated: APFS clone + worktree + mode-aware
merge/prune (real `git`/`cp -Rc` evals); the **cmux adapter** — its `workspace create --focus true …`
command runs from inside a real cmux workspace (the `--focus` flag fixes cmux #4090's unfocused-command
drop), with an app-bundle binary fallback and `CMUX_WORKSPACE_ID` detection precedence; and the
prompt-cache cost (measured headless: an isolated *different-dir* fork costs **no more** than a same-dir
fork — one conversation re-ingest either way — so isolation adds no cache penalty, and the dramatic
"same-dir = free" effect did not reproduce outside a freshly-warmed interactive session); and the
literal **end-to-end** — a real `hop spawn` clones the repo, opens a tab, and a fresh agent boots
*inside the clone* (verified from its session: `cwd`=clone, `gitBranch`=`fork/<name>`) with the
injected worktree context, then `hop fork trash` removes the clone + its session dir. `--dry-run`/
`--no-spawn` show exactly what it will do before it does it.
