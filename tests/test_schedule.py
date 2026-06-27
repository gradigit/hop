from __future__ import annotations

import os
import stat

from hop import cli, schedule


def _args(*argv):
    return cli.build_parser().parse_args(["schedule", *argv])


def test_parse_duration_decimal_and_compound():
    assert schedule.parse_duration("24.25h") == 24 * 3600 + 15 * 60
    assert schedule.parse_duration("1d2h30m") == 24 * 3600 + 2 * 3600 + 30 * 60
    assert schedule.parse_duration("45s") == 45


def test_capture_cmux_delivery(monkeypatch):
    monkeypatch.setattr(schedule, "_cmux_bin", lambda env=None: "/bin/cmux")
    env = {"CMUX_WORKSPACE_ID": "workspace-1", "CMUX_SURFACE_ID": "surface-2", "PATH": "/bin"}
    d = schedule.capture_delivery("auto", env)
    assert d == {
        "kind": "cmux",
        "bin": "/bin/cmux",
        "workspace": "workspace-1",
        "surface": "surface-2",
        "window": "",
    }


def test_deliver_cmux_sends_text_then_enter(monkeypatch):
    calls = []
    monkeypatch.setattr(schedule, "_run_checked", lambda argv, **kw: calls.append(argv))
    schedule.deliver_input("finish queued work", {
        "kind": "cmux",
        "bin": "/bin/cmux",
        "workspace": "w1",
        "surface": "s2",
    })
    assert calls == [
        ["/bin/cmux", "send", "--workspace", "w1", "--surface", "s2", "finish queued work"],
        ["/bin/cmux", "send-key", "--workspace", "w1", "--surface", "s2", "enter"],
    ]


def test_deliver_tmux_literal_text_then_enter(monkeypatch):
    calls = []
    monkeypatch.setattr(schedule, "_run_checked", lambda argv, **kw: calls.append(argv))
    schedule.deliver_input("hello; rm -rf nope", {"kind": "tmux", "bin": "/bin/tmux", "pane": "%7"})
    assert calls == [
        ["/bin/tmux", "send-keys", "-t", "%7", "-l", "hello; rm -rf nope"],
        ["/bin/tmux", "send-keys", "-t", "%7", "Enter"],
    ]


def test_capture_ghostty_delivery_from_env(monkeypatch):
    monkeypatch.setattr(schedule, "_ghostty_available", lambda: True)
    env = {"TERM_PROGRAM": "ghostty", "GHOSTTY_TERMINAL_ID": "term-123"}
    assert schedule.capture_delivery("auto", env) == {"kind": "ghostty", "terminal_id": "term-123"}


def test_deliver_ghostty_reads_prompt_from_tempfile(monkeypatch, tmp_path):
    scripts = []

    class _P:
        returncode = 0
        stdout = ""
        stderr = ""

    def fake_osascript(script):
        scripts.append(script)
        return _P()

    monkeypatch.setattr(schedule, "_run_osascript", fake_osascript)
    schedule.deliver_input("hello \"quoted\"\nsecond", {"kind": "ghostty", "terminal_id": "term-123"})
    assert len(scripts) == 1
    assert 'set targetID to "term-123"' in scripts[0]
    assert "input text msg to targetTerm" in scripts[0]
    assert 'send key "enter" to targetTerm' in scripts[0]
    assert "hello \"quoted\"" not in scripts[0]  # prompt travels via temp file, not script interpolation


def test_schedule_dry_run_same_session_cmux(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("CMUX_WORKSPACE_ID", "workspace-1")
    monkeypatch.setenv("CMUX_SURFACE_ID", "surface-2")
    monkeypatch.setattr(schedule, "_cmux_bin", lambda env=None: "/bin/cmux")
    assert cli.cmd_schedule(_args("24.25h", "resume", "work", "--cwd", str(tmp_path), "--dry-run")) == 0
    out = capsys.readouterr().out
    assert "same-session via cmux" in out
    assert "resume work" in out


def test_schedule_refuses_same_session_without_injection_backend(monkeypatch, tmp_path, capsys):
    monkeypatch.delenv("CMUX_WORKSPACE_ID", raising=False)
    monkeypatch.delenv("CMUX_SURFACE_ID", raising=False)
    monkeypatch.delenv("TMUX_PANE", raising=False)
    monkeypatch.delenv("TERM_PROGRAM", raising=False)
    monkeypatch.delenv("GHOSTTY_RESOURCES_DIR", raising=False)
    monkeypatch.delenv("GHOSTTY_BIN_DIR", raising=False)
    monkeypatch.delenv("GHOSTTY_TERMINAL_ID", raising=False)
    assert cli.cmd_schedule(_args("1m", "later", "--cwd", str(tmp_path), "--dry-run")) == 2
    assert "same-session scheduling needs cmux, tmux, or Ghostty" in capsys.readouterr().err


def test_schedule_hop_dry_run_needs_no_same_pane_backend(monkeypatch, tmp_path, capsys):
    monkeypatch.delenv("CMUX_WORKSPACE_ID", raising=False)
    monkeypatch.delenv("TMUX_PANE", raising=False)
    assert cli.cmd_schedule(_args("--hop", "--to", "codex", "1h", "resume", "--cwd", str(tmp_path), "--dry-run")) == 0
    assert "hop to codex" in capsys.readouterr().out


def test_schedule_fork_dry_run_autonames(monkeypatch, tmp_path, capsys):
    monkeypatch.delenv("CMUX_WORKSPACE_ID", raising=False)
    monkeypatch.delenv("TMUX_PANE", raising=False)
    assert cli.cmd_schedule(_args("--fork", "1h", "resume", "--cwd", str(tmp_path), "--dry-run")) == 0
    assert "fork scheduled-" in capsys.readouterr().out


def test_schedule_writes_private_job_and_gitignore(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("CMUX_WORKSPACE_ID", "workspace-1")
    monkeypatch.setenv("CMUX_SURFACE_ID", "surface-2")
    monkeypatch.setattr(schedule, "_cmux_bin", lambda env=None: "/bin/cmux")
    monkeypatch.setattr(schedule, "spawn_runner", lambda path: 12345)
    assert cli.cmd_schedule(_args("1h", "resume", "--cwd", str(tmp_path))) == 0
    out = capsys.readouterr().out
    assert "runner pid: 12345" in out
    jobs = list((tmp_path / ".hop" / "schedules").glob("*.json"))
    assert len(jobs) == 1
    assert stat.S_IMODE(os.stat(jobs[0]).st_mode) == 0o600
    assert (tmp_path / ".hop" / ".gitignore").read_text() == "*\n"


def test_fork_command_can_carry_initial_prompt():
    cmd = cli._isolated_chat_command("claude", "/clone", "SID", "/bin/claude", initial_prompt="do later")
    assert cmd == "/bin/claude --resume SID --fork-session 'do later'"
