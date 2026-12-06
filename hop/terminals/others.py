"""Other terminal adapters: WezTerm, kitty, iTerm2, tmux, Apple Terminal, generic.

All take a simple `exec_cmd` (e.g. `bash /tmp/hop-launch-x.sh`) and open a new tab.
build() returns the argv (testable); spawn() runs it.
"""
from __future__ import annotations
import os, shlex, shutil, subprocess


def _run(name, argv, timeout=30):
    from . import SpawnResult
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
        return SpawnResult(p.returncode == 0, name, (p.stdout or p.stderr).strip()[:200], argv)
    except Exception as e:  # pragma: no cover
        return SpawnResult(False, name, str(e), argv)


class Cmux:
    """cmux (manaflow-ai) — a Ghostty-based macOS terminal purpose-built for parallel agents,
    driven by its CLI (`cmux new-workspace --cwd X --command Y`) or a unix socket. It runs INSIDE
    a host terminal, so GHOSTTY_*/TERM_PROGRAM are also set when in cmux — therefore this adapter
    is registered BEFORE Ghostty so an in-cmux session routes to cmux, not the host terminal (GATE-B).

    Validated against cmux 0.64.16 (live): the argv is `cmux workspace create --focus true --cwd X
    --command Y`. `--focus true` is the #4090 fix — `create` defaults to focus=false and cmux drops
    `--command` (sent text+Enter after creation) for UNFOCUSED workspaces, so an unfocused spawn would
    open an empty shell with the agent never started; focusing guarantees it runs (and matches hop's
    "switch into the new tab" UX). `workspace create` acts in the CALLER's window ($CMUX_WORKSPACE_ID),
    so hop must be invoked from INSIDE cmux; from outside, the socket RPC fails VISIBLY (broken pipe →
    returncode≠0), so hop reports the failure rather than silently dropping the handoff.

    STILL PENDING (E7): the end-to-end spawn of an agent into a new workspace, run from INSIDE a cmux
    session (where CMUX_WORKSPACE_ID gives a caller window). The socket lives at
    ~/.local/state/cmux/cmux.sock (not /tmp/cmux.sock)."""
    name = "cmux"
    # cmux does not always install a PATH shim (verified on 0.64.16: no /usr/local/bin/cmux), so
    # fall back to the app-bundle binary. cmux is macOS-only, so the fixed bundle path is safe.
    _BUNDLED = "/Applications/cmux.app/Contents/Resources/bin/cmux"
    def _bin(self): return shutil.which("cmux") or (self._BUNDLED if os.path.exists(self._BUNDLED) else None)
    def detect(self): return "CMUX_WORKSPACE_ID" in os.environ or "CMUX_SURFACE_ID" in os.environ
    def available(self): return self._bin() is not None
    def build(self, exec_cmd, cwd, title="hop"):
        return [self._bin() or "cmux", "workspace", "create", "--focus", "true",
                "--cwd", cwd, "--command", exec_cmd]
    def spawn(self, exec_cmd, cwd, title="hop"): return _run(self.name, self.build(exec_cmd, cwd, title))


class Herdr:
    """Herdr (herdr.dev) via herdr-core's `hc` CLI. Works on Linux/macOS and inside WSL2 when the
    Windows Herdr app runs its terminals in the distro. Herdr's app shows an hc terminal when it
    carries `herdr.space=<id>`; with no `herdr.tab` label it gets a NEW TAB in that space. So we read
    the caller terminal's space label ($HC_TERMINAL_ID) and start the launcher there. `--no-parent`
    keeps the new agent alive independently of the terminal hop was run from."""
    name = "herdr"
    def _bin(self): return shutil.which("hc") or shutil.which("herdr-core")
    def detect(self): return bool(os.environ.get("HC_TERMINAL_ID"))
    def available(self): return self._bin() is not None
    def _space(self):
        tid = os.environ.get("HC_TERMINAL_ID")
        if not tid or not self._bin():
            return None
        try:
            import json
            p = subprocess.run([self._bin(), "get", tid, "--json"], capture_output=True, text=True, timeout=10)
            return (json.loads(p.stdout).get("labels") or {}).get("herdr.space")
        except Exception:
            return None
    def build(self, exec_cmd, cwd, title="hop", space=None):
        argv = [self._bin() or "hc", "run", "--bg", "--no-parent", "--no-notify", "--cwd", cwd,
                "--label", f"hop={title.replace('→', '-to-')}"]
        if space:
            argv += ["--label", f"herdr.space={space}"]
        return argv + ["bash", "-lc", exec_cmd]
    def spawn(self, exec_cmd, cwd, title="hop"):
        from . import SpawnResult
        space = self._space()
        argv = self.build(exec_cmd, cwd, title, space)
        if not space:
            return SpawnResult(False, self.name,
                               "this hc terminal has no herdr.space label (not shown in the Herdr app); "
                               f"run in a new tab instead:\n  cd {cwd} && {exec_cmd}", argv)
        return _run(self.name, argv)


class WezTerm:
    name = "wezterm"
    def detect(self): return os.environ.get("TERM_PROGRAM", "").lower() == "wezterm" or "WEZTERM_PANE" in os.environ
    def available(self): return shutil.which("wezterm") is not None
    def build(self, exec_cmd, cwd, title="hop"):
        return ["wezterm", "cli", "spawn", "--cwd", cwd, "--", "bash", "-lc", exec_cmd]
    def spawn(self, exec_cmd, cwd, title="hop"): return _run(self.name, self.build(exec_cmd, cwd, title))


class Kitty:
    name = "kitty"
    def detect(self): return os.environ.get("TERM", "").startswith("xterm-kitty") or "KITTY_WINDOW_ID" in os.environ
    def available(self): return shutil.which("kitty") is not None
    def build(self, exec_cmd, cwd, title="hop"):
        return ["kitty", "@", "launch", "--type=tab", "--cwd", cwd, "--title", title,
                "bash", "-lc", exec_cmd]
    def spawn(self, exec_cmd, cwd, title="hop"): return _run(self.name, self.build(exec_cmd, cwd, title))


class ITerm2:
    name = "iterm2"
    def detect(self): return os.environ.get("TERM_PROGRAM", "") == "iTerm.app"
    def available(self): return os.path.isdir("/Applications/iTerm.app")
    def _script(self, exec_cmd, cwd):
        full = f"cd {shlex.quote(cwd)}; {exec_cmd}".replace("\\", "\\\\").replace('"', '\\"')
        return ('tell application "iTerm2"\n'
                '  tell current window\n'
                '    create tab with default profile\n'
                f'    tell current session to write text "{full}"\n'
                '  end tell\n'
                'end tell\n')
    def build(self, exec_cmd, cwd, title="hop"): return ["osascript", "-e", self._script(exec_cmd, cwd)]
    def spawn(self, exec_cmd, cwd, title="hop"): return _run(self.name, self.build(exec_cmd, cwd, title))


class Tmux:
    name = "tmux"
    def detect(self): return "TMUX" in os.environ
    def available(self): return shutil.which("tmux") is not None
    def build(self, exec_cmd, cwd, title="hop"):
        return ["tmux", "new-window", "-c", cwd, "-n", title, exec_cmd]
    def spawn(self, exec_cmd, cwd, title="hop"): return _run(self.name, self.build(exec_cmd, cwd, title))


class AppleTerminal:
    name = "apple-terminal"
    def detect(self): return os.environ.get("TERM_PROGRAM", "") == "Apple_Terminal"
    def available(self): return os.path.isdir("/System/Applications/Utilities/Terminal.app") or os.path.isdir("/Applications/Utilities/Terminal.app")
    def _script(self, exec_cmd, cwd):
        full = f"cd {shlex.quote(cwd)}; {exec_cmd}".replace("\\", "\\\\").replace('"', '\\"')
        # `do script` with no target opens a new WINDOW (Apple Terminal lacks clean new-tab)
        return f'tell application "Terminal" to do script "{full}"'
    def build(self, exec_cmd, cwd, title="hop"): return ["osascript", "-e", self._script(exec_cmd, cwd)]
    def spawn(self, exec_cmd, cwd, title="hop"): return _run(self.name, self.build(exec_cmd, cwd, title))


class Generic:
    """Fallback: no auto-spawn. Print the command for the user to paste in a new tab."""
    name = "generic"
    def detect(self): return False
    def available(self): return True
    def build(self, exec_cmd, cwd, title="hop"): return ["bash", "-lc", exec_cmd]
    def spawn(self, exec_cmd, cwd, title="hop"):
        from . import SpawnResult
        return SpawnResult(False, self.name,
                           f"No auto-spawn adapter for this terminal. Run in a new tab:\n  cd {cwd} && {exec_cmd}",
                           self.build(exec_cmd, cwd, title))
