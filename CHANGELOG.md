# Changelog

## 0.1.1

- Fix Linux launches for medium/large handoffs by lowering the inline prompt
  threshold below Linux's per-argument `MAX_ARG_STRLEN` limit. Larger handoffs
  now use pointer mode instead of failing with `Argument list too long`.

## 0.1.0

Initial public release.

- Add `hop status` to show repo-scoped Claude/Codex sessions with last-used
  time, model, branch, cwd match, terminal adapter, and rate-limit state.
- Add `hop resume` to continue the newest session for the current repo,
  regardless of whether it was a Claude or Codex session. By default it execs
  in the current terminal/pane; `--new` opens through the terminal adapter
  layer, including tmux.
- Add `hop schedule` for delayed prompts, with same-session delivery through
  Ghostty, cmux, or tmux input APIs.
- Add scheduled `--hop` and `--fork` modes for intentionally opening a future
  handoff or isolated fork.
- Keep the console command as `hop` while renaming the Python distribution to
  `seamless-handoff` for PyPI compatibility.
- Make permission-bypass flags opt-in by default.
- Broaden best-effort secret redaction patterns.
- Add MIT license, security policy, and contribution guide.
- Add isolated repo forks and fresh spawned sessions.
- Add cmux terminal support and explicit agent choice.
- Validate fork/spawn behavior with unit and live tests.
- Build the deterministic Claude/Codex transcript parsers, renderers, handoff
  injection, rate-limit detection, terminal launching, and fidelity fixes.
