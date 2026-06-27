"""Paths, defaults, and small helpers. Stdlib-only."""
from __future__ import annotations
import os
from pathlib import Path

HOME = Path.home()
CLAUDE_DIR = Path(os.environ.get("CLAUDE_CONFIG_DIR", HOME / ".claude"))
CLAUDE_PROJECTS = CLAUDE_DIR / "projects"
CODEX_DIR = Path(os.environ.get("CODEX_HOME", HOME / ".codex"))
CODEX_SESSIONS = CODEX_DIR / "sessions"
CODEX_SESSION_INDEX = CODEX_DIR / "session_index.jsonl"

# Where single-consumption handoff artifacts are written (inside the target repo).
HANDOFF_DIRNAME = ".hop"

# Budget: choose FULL when its token count fits under this; else fall back to DENSE/EXTRACT.
# ~45% of a 200k context window leaves ample working room in the new session.
DEFAULT_BUDGET_TOKENS = 90_000

# How many trailing turns HYBRID keeps verbatim.
DEFAULT_RECENT_TURNS = 16

# Codex proactive rate-limit warning threshold (used_percent on either window).
CODEX_WARN_PCT = 90.0

VALID_TOOLS = ("claude", "codex")


# Deliver the handoff inline (`"$(cat file)"`) only when the first-message argv
# will be safely below platform limits. Linux has a per-argument MAX_ARG_STRLEN
# of 128 KiB, so a single large prompt arg can fail even when total ARG_MAX has
# room. Above this, fall back to a compact "read this file" pointer.
SAFE_INLINE_BYTES = 96_000


def now_stamp(epoch: float | None = None) -> str:
    """Unique-ish stamp: per-second time + random suffix so concurrent `hop`
    runs never collide on the launcher / .hop artifact filename."""
    import datetime, secrets
    if epoch is None:
        epoch = __import__("time").time()
    base = datetime.datetime.fromtimestamp(epoch).strftime("%Y%m%d-%H%M%S")
    return f"{base}-{secrets.token_hex(3)}"
