"""Ghostty adapter — AppleScript surface-configuration spawn (validated live, E5b)."""
from __future__ import annotations
import os, subprocess


def _as_str(s: str) -> str:
    return s.replace("\\", "\\\\").replace('"', '\\"')


class Ghostty:
    name = "ghostty"

    def detect(self) -> bool:
        return (os.environ.get("TERM_PROGRAM", "").lower() == "ghostty"
                or "GHOSTTY_RESOURCES_DIR" in os.environ
                or "GHOSTTY_BIN_DIR" in os.environ)

    def available(self) -> bool:
        return (os.path.isdir("/Applications/Ghostty.app")
                or os.path.exists(os.path.expanduser("~/Applications/Ghostty.app")))

    def _script(self, exec_cmd: str, cwd: str) -> str:
        return (
            'tell application "Ghostty"\n'
            '  set cfg to new surface configuration\n'
            f'  set command of cfg to "{_as_str(exec_cmd)}"\n'
            f'  set initial working directory of cfg to "{_as_str(cwd)}"\n'
            '  try\n'
            '    set t to new tab with configuration cfg in front window\n'
            '  on error\n'
            '    set t to new window with configuration cfg\n'
            '  end try\n'
            '  return (id of t) as text\n'
            'end tell\n'
        )

    def build(self, exec_cmd: str, cwd: str, title: str = "hop") -> list[str]:
        return ["osascript", "-e", self._script(exec_cmd, cwd)]

    def spawn(self, exec_cmd: str, cwd: str, title: str = "hop"):
        from . import SpawnResult
        argv = self.build(exec_cmd, cwd, title)
        try:
            p = subprocess.run(argv, capture_output=True, text=True, timeout=30)
            ok = p.returncode == 0
            return SpawnResult(ok, self.name,
                               (p.stdout or p.stderr).strip()[:200], argv)
        except Exception as e:  # pragma: no cover
            return SpawnResult(False, self.name, str(e), argv)
