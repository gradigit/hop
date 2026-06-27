# Contributing

Thanks for helping improve `hop`.

## Development

Use `uv` from the repo root:

```fish
uv run --extra tokens --with pytest python -m pytest tests/ -q
uv run --extra tokens python -m hop --help
```

The runtime core is intentionally stdlib-only. `tiktoken` is optional and used
only for more precise token counting.

## Design Constraints

- Preserve deterministic transcript reconstruction from disk.
- Keep handoff injection single-use and out of persistent `AGENTS.md` /
  `CLAUDE.md` autoload paths.
- Do not add network calls or telemetry to the core runtime.
- Keep permission-bypass behavior opt-in.
- Treat local transcripts, `.hop/`, and `.forks/` as potentially sensitive.

## Pull Requests

Include focused tests for parser, renderer, terminal, fork, and scheduler changes.
For terminal automation changes, prefer command-construction unit tests plus a
short note describing any live validation you ran.
