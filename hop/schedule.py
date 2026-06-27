"""Delayed prompt scheduling for hop.

The default scheduler target is the current terminal pane/surface. That is only
safe when the terminal exposes a real input-injection API (Ghostty, cmux, or
tmux). Writing to /dev/tty would only print text; it would not become stdin for
the agent.
"""
from __future__ import annotations

import datetime as _dt
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Any

from . import config


class ScheduleError(RuntimeError):
    pass


_DURATION_RE = re.compile(r"\s*(\d+(?:\.\d+)?)([smhdw])", re.I)
_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 7 * 86400}
_CMUX_BUNDLED = "/Applications/cmux.app/Contents/Resources/bin/cmux"
_ENV_KEYS = (
    "PATH", "HOME", "SHELL", "TERM", "TERM_PROGRAM",
    "GHOSTTY_RESOURCES_DIR", "GHOSTTY_BIN_DIR", "GHOSTTY_TERMINAL_ID",
    "CMUX_WORKSPACE_ID", "CMUX_SURFACE_ID", "CMUX_WINDOW_ID",
    "TMUX", "TMUX_PANE",
)


def parse_duration(spec: str) -> float:
    """Parse durations like `24.25h`, `24h15m`, `90m`, or `1d2h30m`."""
    text = (spec or "").strip()
    if not text:
        raise ScheduleError("duration is required")
    pos = 0
    total = 0.0
    saw = False
    while pos < len(text):
        m = _DURATION_RE.match(text, pos)
        if not m:
            raise ScheduleError(f"invalid duration {spec!r}; use forms like 24.25h, 90m, 1d2h")
        total += float(m.group(1)) * _UNITS[m.group(2).lower()]
        pos = m.end()
        saw = True
    if not saw or total <= 0:
        raise ScheduleError("duration must be greater than zero")
    return total


def format_due(ts: float) -> str:
    return _dt.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")


def schedules_dir(cwd: str) -> Path:
    root = Path(cwd) / config.HANDOFF_DIRNAME
    return root / "schedules"


def _job_path(cwd: str, job_id: str) -> Path:
    return schedules_dir(cwd) / f"{job_id}.json"


def _write_json_private(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    gitignore = path.parent.parent / ".gitignore"
    if not gitignore.exists():
        try:
            gitignore.write_text("*\n", encoding="utf-8")
        except OSError:
            pass
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, sort_keys=True)
        f.write("\n")


def write_job(cwd: str, job: dict[str, Any]) -> Path:
    path = _job_path(cwd, job["id"])
    _write_json_private(path, job)
    return path


def read_job(path: str | Path) -> dict[str, Any]:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def list_jobs(cwd: str) -> list[dict[str, Any]]:
    out = []
    for path in sorted(schedules_dir(cwd).glob("*.json")):
        try:
            job = read_job(path)
            job["_path"] = str(path)
            out.append(job)
        except Exception:
            continue
    return out


def _cmux_bin(env: dict[str, str] | None = None) -> str | None:
    path = shutil.which("cmux", path=(env or os.environ).get("PATH"))
    if path:
        return path
    return _CMUX_BUNDLED if os.path.exists(_CMUX_BUNDLED) else None


def _as_applescript_str(s: str) -> str:
    return s.replace("\\", "\\\\").replace('"', '\\"')


def _run_osascript(script: str) -> subprocess.CompletedProcess:
    return subprocess.run(["osascript", "-e", script], capture_output=True, text=True)


def _ghostty_available() -> bool:
    return (
        os.path.isdir("/Applications/Ghostty.app")
        or os.path.isdir(os.path.expanduser("~/Applications/Ghostty.app"))
    ) and shutil.which("osascript") is not None


def _ghostty_tty() -> str:
    for fd in (0, 1, 2):
        try:
            return os.ttyname(fd)
        except OSError:
            pass
    return ""


def _ghostty_terminal_id(env: dict[str, str] | None = None) -> str:
    env = env or os.environ
    if env.get("GHOSTTY_TERMINAL_ID"):
        return env["GHOSTTY_TERMINAL_ID"]
    tty = _ghostty_tty()
    if tty:
        script = (
            'tell application "Ghostty"\n'
            f'  set targetTTY to "{_as_applescript_str(tty)}"\n'
            '  repeat with term in terminals\n'
            '    if tty of term is targetTTY then return id of term\n'
            '  end repeat\n'
            'end tell\n'
        )
    else:
        # Agent shell commands may run without a TTY. In that case, the best Ghostty can
        # expose is the focused surface in the front window at schedule time.
        script = (
            'tell application "Ghostty"\n'
            '  return id of focused terminal of selected tab of front window\n'
            'end tell\n'
        )
    p = _run_osascript(script)
    if p.returncode != 0 or not (p.stdout or "").strip():
        raise ScheduleError(f"could not identify Ghostty terminal: {(p.stderr or p.stdout).strip()[:200]}")
    return p.stdout.strip()


def capture_delivery(kind: str = "auto", env: dict[str, str] | None = None) -> dict[str, str]:
    env = env or os.environ
    if kind not in ("auto", "cmux", "tmux", "ghostty"):
        raise ScheduleError(f"unknown delivery backend {kind!r}")
    if kind in ("auto", "cmux") and (
        env.get("CMUX_WORKSPACE_ID") or env.get("CMUX_SURFACE_ID")
    ):
        binp = _cmux_bin(env)
        if not binp:
            raise ScheduleError("cmux delivery requested, but cmux binary was not found")
        return {
            "kind": "cmux",
            "bin": binp,
            "workspace": env.get("CMUX_WORKSPACE_ID", ""),
            "surface": env.get("CMUX_SURFACE_ID", ""),
            "window": env.get("CMUX_WINDOW_ID", ""),
        }
    if kind in ("auto", "tmux") and env.get("TMUX_PANE"):
        binp = shutil.which("tmux", path=env.get("PATH"))
        if not binp:
            raise ScheduleError("tmux delivery requested, but tmux binary was not found")
        return {"kind": "tmux", "bin": binp, "pane": env["TMUX_PANE"]}
    if kind in ("auto", "ghostty") and (
        env.get("TERM_PROGRAM", "").lower() == "ghostty"
        or env.get("GHOSTTY_RESOURCES_DIR")
        or env.get("GHOSTTY_BIN_DIR")
        or env.get("GHOSTTY_TERMINAL_ID")
    ):
        if not _ghostty_available():
            raise ScheduleError("ghostty delivery requested, but Ghostty/osascript was not found")
        return {"kind": "ghostty", "terminal_id": _ghostty_terminal_id(env)}
    if kind != "auto":
        raise ScheduleError(f"{kind} delivery requested, but this is not a {kind} session")
    raise ScheduleError(
        "same-session scheduling needs cmux, tmux, or Ghostty input injection; use --hop or --fork "
        "to intentionally open a new session instead"
    )


def captured_env(env: dict[str, str] | None = None) -> dict[str, str]:
    env = env or os.environ
    return {k: env[k] for k in _ENV_KEYS if k in env}


def new_job(
    *,
    cwd: str,
    due_at: float,
    prompt: str,
    action: str,
    delivery: dict[str, str] | None = None,
    target: str | None = None,
    source: str | None = None,
    agent: str | None = None,
    fork_name: str | None = None,
    terminal: str | None = None,
    yolo: bool | None = None,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    job_id = config.now_stamp()
    return {
        "id": job_id,
        "created_at": time.time(),
        "due_at": due_at,
        "cwd": os.path.abspath(cwd),
        "prompt": prompt,
        "action": action,
        "delivery": delivery or {},
        "target": target,
        "source": source,
        "agent": agent,
        "fork_name": fork_name,
        "terminal": terminal,
        "yolo": yolo,
        "env": captured_env(env),
        "status": "queued",
    }


def spawn_runner(job_path: Path) -> int:
    log_path = job_path.with_suffix(".log")
    with open(log_path, "ab", buffering=0) as log:
        p = subprocess.Popen(
            [sys.executable, "-m", "hop.schedule", "run", str(job_path)],
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    return p.pid


def _run_checked(argv: list[str], *, env: dict[str, str] | None = None, cwd: str | None = None) -> None:
    p = subprocess.run(argv, cwd=cwd, env=env, capture_output=True, text=True)
    if p.returncode != 0:
        detail = (p.stderr or p.stdout or "").strip()
        raise ScheduleError(f"{argv[0]} failed: {detail[:400]}")


def deliver_input(prompt: str, delivery: dict[str, str], env: dict[str, str] | None = None) -> None:
    kind = delivery.get("kind")
    if kind == "cmux":
        base = [delivery.get("bin") or "cmux"]
        selectors: list[str] = []
        if delivery.get("workspace"):
            selectors += ["--workspace", delivery["workspace"]]
        if delivery.get("surface"):
            selectors += ["--surface", delivery["surface"]]
        if delivery.get("window"):
            selectors += ["--window", delivery["window"]]
        _run_checked(base + ["send", *selectors, prompt], env=env)
        _run_checked(base + ["send-key", *selectors, "enter"], env=env)
        return
    if kind == "tmux":
        binp = delivery.get("bin") or "tmux"
        pane = delivery.get("pane")
        if not pane:
            raise ScheduleError("tmux delivery missing pane id")
        _run_checked([binp, "send-keys", "-t", pane, "-l", prompt], env=env)
        _run_checked([binp, "send-keys", "-t", pane, "Enter"], env=env)
        return
    if kind == "ghostty":
        terminal_id = delivery.get("terminal_id")
        if not terminal_id:
            raise ScheduleError("ghostty delivery missing terminal id")
        tmp = tempfile.NamedTemporaryFile("w", encoding="utf-8", delete=False, prefix="hop-ghostty-input-")
        try:
            with tmp:
                tmp.write(prompt)
            script = (
                f'set msg to read POSIX file "{_as_applescript_str(tmp.name)}" as «class utf8»\n'
                'tell application "Ghostty"\n'
                f'  set targetID to "{_as_applescript_str(terminal_id)}"\n'
                '  set targetTerm to missing value\n'
                '  repeat with term in terminals\n'
                '    if id of term is targetID then set targetTerm to term\n'
                '  end repeat\n'
                '  if targetTerm is missing value then error "Ghostty terminal not found: " & targetID\n'
                '  input text msg to targetTerm\n'
                '  send key "enter" to targetTerm\n'
                'end tell\n'
            )
            p = _run_osascript(script)
            if p.returncode != 0:
                raise ScheduleError(f"osascript failed: {(p.stderr or p.stdout).strip()[:400]}")
        finally:
            try:
                os.unlink(tmp.name)
            except OSError:
                pass
        return
    raise ScheduleError(f"unsupported delivery backend {kind!r}")


def _job_env(job: dict[str, Any]) -> dict[str, str]:
    env = os.environ.copy()
    env.update({k: str(v) for k, v in (job.get("env") or {}).items()})
    return env


def build_action_argv(job: dict[str, Any]) -> list[str]:
    action = job.get("action")
    cwd = job["cwd"]
    prompt = job.get("prompt") or ""
    argv = [sys.executable, "-m", "hop"]
    if action == "hop":
        target = job.get("target")
        if target:
            argv += ["to", target]
        argv += ["--cwd", cwd, "--next", prompt]
        if job.get("source"):
            argv += ["--source", job["source"]]
    elif action == "fork":
        name = job.get("fork_name")
        if not name:
            raise ScheduleError("fork action missing fork_name")
        argv += ["fork", name, "--cwd", cwd, "--next", prompt]
        if job.get("agent"):
            argv += ["--agent", job["agent"]]
    else:
        raise ScheduleError(f"unsupported scheduled action {action!r}")
    if job.get("terminal"):
        argv += ["--terminal", job["terminal"]]
    if job.get("yolo") is True:
        argv.append("--yolo")
    elif job.get("yolo") is False:
        argv.append("--no-yolo")
    return argv


def run_job(path: str | Path) -> int:
    path = Path(path)
    job = read_job(path)
    try:
        delay = max(0.0, float(job["due_at"]) - time.time())
        while delay > 0:
            time.sleep(min(delay, 60.0))
            delay = float(job["due_at"]) - time.time()
        job["status"] = "firing"
        _write_json_private(path, job)
        env = _job_env(job)
        if job.get("action") == "input":
            deliver_input(job.get("prompt") or "", job.get("delivery") or {}, env=env)
        else:
            _run_checked(build_action_argv(job), cwd=job["cwd"], env=env)
        job["status"] = "fired"
        job["fired_at"] = time.time()
        _write_json_private(path, job)
        return 0
    except Exception as e:
        job["status"] = "failed"
        job["error"] = str(e)
        job["failed_at"] = time.time()
        try:
            _write_json_private(path, job)
        finally:
            print(f"hop schedule failed: {e}", file=sys.stderr)
        return 1


def main(argv: list[str] | None = None) -> int:
    argv = argv if argv is not None else sys.argv[1:]
    if len(argv) == 2 and argv[0] == "run":
        return run_job(argv[1])
    print("usage: python -m hop.schedule run <job.json>", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
