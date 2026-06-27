from __future__ import annotations

import json
import os

from hop import cli, config, terminals


def _write_jsonl(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w") as f:
        for row in rows:
            f.write(json.dumps(row) + "\n")


def _fake_stores(monkeypatch, tmp_path):
    claude_dir = tmp_path / "home" / ".claude" / "projects"
    codex_dir = tmp_path / "home" / ".codex" / "sessions"
    monkeypatch.setattr(config, "CLAUDE_PROJECTS", claude_dir)
    monkeypatch.setattr(config, "CODEX_SESSIONS", codex_dir)
    return claude_dir, codex_dir


def _claude_session(claude_dir, sid: str, cwd: str, mtime: int, model: str = "claude-opus-4-8"):
    path = claude_dir / "repo" / f"{sid}.jsonl"
    _write_jsonl(path, [
        {"type": "user", "uuid": "u1", "parentUuid": None, "sessionId": sid,
         "cwd": cwd, "gitBranch": "main", "version": "2.1.177",
         "timestamp": "2026-06-28T00:00:00Z",
         "message": {"role": "user", "content": "build status command"}},
        {"type": "assistant", "uuid": "a1", "parentUuid": "u1", "sessionId": sid,
         "cwd": cwd, "gitBranch": "main",
         "message": {"role": "assistant", "model": model,
                     "content": [{"type": "text", "text": "ok"}]}},
    ])
    os.utime(path, (mtime, mtime))
    return path


def _codex_session(codex_dir, sid: str, cwd: str, mtime: int, model: str = "gpt-5.3-codex"):
    path = codex_dir / "2026" / "06" / "28" / f"rollout-2026-06-28T00-00-00-{sid}.jsonl"
    _write_jsonl(path, [
        {"timestamp": "2026-06-28T00:00:00Z", "type": "session_meta",
         "payload": {"id": sid, "cwd": cwd, "cli_version": "0.140.0",
                     "git": {"branch": "feat/status"}}},
        {"timestamp": "2026-06-28T00:00:01Z", "type": "turn_context",
         "payload": {"model": model}},
        {"timestamp": "2026-06-28T00:00:02Z", "type": "response_item",
         "payload": {"type": "message", "role": "user",
                     "content": [{"type": "input_text", "text": "continue"}]}},
    ])
    os.utime(path, (mtime, mtime))
    return path


def _repo_sessions(monkeypatch, tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    claude_dir, codex_dir = _fake_stores(monkeypatch, tmp_path)
    _claude_session(claude_dir, "CLAUDE123456", str(repo), 100)
    _codex_session(codex_dir, "CODEX123456", str(repo), 200)
    return repo


def test_status_lists_repo_sessions_with_model_and_resume_hint(monkeypatch, tmp_path, capsys):
    repo = _repo_sessions(monkeypatch, tmp_path)
    monkeypatch.setattr(cli.terminals, "detect", lambda: type("A", (), {"name": "tmux"})())

    args = cli.build_parser().parse_args(["status", "--cwd", str(repo)])
    assert cli.cmd_status(args) == 0

    out = capsys.readouterr().out
    assert "Terminal adapter: tmux" in out
    assert "* codex" in out
    assert "CODEX12345" in out
    assert "gpt-5.3-codex" in out
    assert "feat/status" in out
    assert "claude" in out and "claude-opus-4-8" in out
    assert "hop resume --tool codex --session CODEX12345" in out


def test_resume_dry_run_uses_newest_repo_session_across_tools(monkeypatch, tmp_path, capsys):
    repo = _repo_sessions(monkeypatch, tmp_path)
    monkeypatch.setattr(cli, "_bin_for", lambda tool: f"/bin/{tool}")

    args = cli.build_parser().parse_args(["resume", "--cwd", str(repo), "--dry-run"])
    assert cli.cmd_resume(args) == 0

    out = capsys.readouterr().out
    assert "[dry-run] resume codex session CODEX12345" in out
    assert f"/bin/codex resume --cd {str(repo)} CODEX123456" in out


def test_resume_specific_claude_can_fork_session(monkeypatch, tmp_path, capsys):
    repo = _repo_sessions(monkeypatch, tmp_path)
    monkeypatch.setattr(cli, "_bin_for", lambda tool: f"/bin/{tool}")

    args = cli.build_parser().parse_args([
        "resume", "--cwd", str(repo), "--tool", "claude", "--session", "CLAUDE",
        "--fork-session", "--dry-run",
    ])
    assert cli.cmd_resume(args) == 0

    out = capsys.readouterr().out
    assert "[dry-run] resume claude session CLAUDE1234" in out
    assert "/bin/claude --fork-session --resume CLAUDE123456" in out


def test_resume_new_uses_terminal_adapter(monkeypatch, tmp_path, capsys):
    repo = _repo_sessions(monkeypatch, tmp_path)
    monkeypatch.setattr(cli, "_bin_for", lambda tool: f"/bin/{tool}")
    seen = {}

    def fake_spawn(command, cwd, title="hop", keep_open=True, adapter_name=None, stamp="x"):
        seen.update(command=command, cwd=cwd, title=title, adapter_name=adapter_name)
        return terminals.SpawnResult(True, "tmux", "ok")

    monkeypatch.setattr(cli.terminals, "spawn", fake_spawn)
    args = cli.build_parser().parse_args([
        "resume", "--cwd", str(repo), "--new", "--terminal", "tmux",
    ])
    assert cli.cmd_resume(args) == 0

    assert seen["adapter_name"] == "tmux"
    assert seen["cwd"] == str(repo)
    assert seen["command"].startswith(f"/bin/codex resume --cd {str(repo)} CODEX123456")
    assert "adapter=tmux" in capsys.readouterr().out


def test_status_from_repo_root_includes_subdir_sessions(monkeypatch, tmp_path, capsys):
    repo = tmp_path / "repo"
    subdir = repo / "pkg"
    subdir.mkdir(parents=True)
    claude_dir, _ = _fake_stores(monkeypatch, tmp_path)
    _claude_session(claude_dir, "SUBDIR123456", str(subdir), 300)
    monkeypatch.setattr(cli.terminals, "detect", lambda: type("A", (), {"name": "generic"})())

    args = cli.build_parser().parse_args(["status", "--cwd", str(repo)])
    assert cli.cmd_status(args) == 0

    out = capsys.readouterr().out
    assert "SUBDIR1234" in out
    assert "./pkg" in out
