"""Terminal-adapter layer: open a NEW TAB running a command in a given cwd.

We compile the command into a temp launcher .sh (cd + command + optional interactive
shell), so every adapter just runs `bash <launcher>` — no AppleScript/shell escaping hell.

Each adapter exposes:
  name
  detect()  -> bool        # is this the terminal we're running in?
  available() -> bool      # can we actually drive it?
  build(exec_cmd, cwd, title) -> list[str]   # argv to execute (testable, no side effects)
  spawn(exec_cmd, cwd, title) -> SpawnResult  # actually run it
"""
from __future__ import annotations
import os, shlex, subprocess, tempfile
from dataclasses import dataclass
from . import ghostty as _ghostty, others as _others


@dataclass
class SpawnResult:
    ok: bool
    adapter: str
    detail: str = ""
    argv: list | None = None


# registry order = detection preference. cmux is FIRST: it runs inside a host terminal (so
# GHOSTTY_*/TERM_PROGRAM are also set), and CMUX_WORKSPACE_ID is the unambiguous "we're in cmux"
# signal that must win over the host-terminal adapters (GATE-B).
_ADAPTERS = [
    _others.Cmux(),
    _others.Herdr(),   # before tmux/host terminals: HC_TERMINAL_ID is unambiguous
    _ghostty.Ghostty(),
    _others.WezTerm(), _others.Kitty(), _others.ITerm2(),
    _others.Tmux(), _others.AppleTerminal(), _others.Generic(),
]
REGISTRY = {a.name: a for a in _ADAPTERS}


def detect() -> object:
    """Pick the adapter for the current terminal; fall back to generic."""
    for a in _ADAPTERS:
        try:
            if a.detect() and a.available():
                return a
        except Exception:
            continue
    return REGISTRY["generic"]


def get(name: str):
    return REGISTRY.get(name)


def _cleanup_old_launchers(max_age_s: int = 3600) -> None:
    """Best-effort removal of stale launcher scripts we created earlier."""
    import time
    d = tempfile.gettempdir()
    try:
        now = time.time()
        for name in os.listdir(d):
            if name.startswith("hop-launch-") and name.endswith(".sh"):
                p = os.path.join(d, name)
                try:
                    if now - os.path.getmtime(p) > max_age_s:
                        os.unlink(p)
                except OSError:
                    pass
    except OSError:
        pass


def make_launcher(command: str, cwd: str, keep_open: bool, stamp: str) -> str:
    """Write a temp launcher script (unique, owner-only); return its path.

    Uses mkstemp (O_EXCL, 0600) so there is no predictable-name symlink/TOCTOU race,
    and owner-only exec — robust vs all shell/AppleScript escaping issues too.
    """
    shell = os.environ.get("SHELL", "/bin/bash")
    lines = ["#!/bin/bash", f"cd {shlex.quote(cwd)} || exit 1", command]
    if keep_open:
        lines.append(f"exec {shlex.quote(shell)} -i")
    fd, path = tempfile.mkstemp(prefix=f"hop-launch-{stamp}-", suffix=".sh")
    with os.fdopen(fd, "w") as f:
        f.write("\n".join(lines) + "\n")
    os.chmod(path, 0o700)   # owner rwx only (no group/other)
    _cleanup_old_launchers()
    return path


def spawn(command: str, cwd: str, title: str = "hop", keep_open: bool = True,
          adapter_name: str | None = None, stamp: str = "x") -> SpawnResult:
    adapter = REGISTRY.get(adapter_name) if adapter_name else detect()
    if adapter is None:
        return SpawnResult(False, adapter_name or "?", "unknown adapter")
    launcher = make_launcher(command, cwd, keep_open, stamp)
    exec_cmd = f"bash {shlex.quote(launcher)}"
    return adapter.spawn(exec_cmd, cwd, title)
