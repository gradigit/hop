"""M2 evals: `hop fork` CLI wiring over the M1 clone core (dispatch, isolated create, manage).

No live tab spawn — uses --no-spawn / --dry-run and monkeypatched binaries.
Run: uv run --extra tokens --with pytest python -m pytest tests/test_cli_fork.py -q
"""
from __future__ import annotations
import os, subprocess
import pytest
from hop import cli, clone


def _sh(*a, cwd=None):
    subprocess.run(a, cwd=cwd, check=True, capture_output=True, text=True)


def _repo(p):
    p.mkdir(parents=True, exist_ok=True); s = str(p)
    _sh("git", "init", "-q", cwd=s); _sh("git", "config", "user.email", "t@t", cwd=s)
    _sh("git", "config", "user.name", "t", cwd=s)
    (p / "f.txt").write_text("x"); _sh("git", "add", "-A", cwd=s); _sh("git", "commit", "-qm", "i", cwd=s)
    return s


def _apfs(tmp_path):
    a, b = tmp_path / "_a", tmp_path / "_b"; a.mkdir(); (a / "f").write_text("x")
    return subprocess.run(["cp", "-Rc", str(a), str(b)], capture_output=True).returncode == 0


def _args(*argv):
    return cli.build_parser().parse_args(["fork", *argv])


# ---------------- dispatch routing ----------------
def test_dispatch_no_tokens_is_native(monkeypatch):
    seen = {}
    monkeypatch.setattr(cli, "_cmd_fork_native", lambda a: seen.setdefault("native", True) or 0)
    cli.cmd_fork(_args())
    assert seen.get("native")


def test_dispatch_verb_routes_to_manage(tmp_path, capsys):
    root = _repo(tmp_path / "r")
    assert cli.cmd_fork(_args("ls", "--cwd", root)) == 0
    assert "no forks" in capsys.readouterr().out


# ---------------- isolated create (no live spawn) ----------------
def test_create_no_spawn_claude_builds_fork_session_cmd(monkeypatch, tmp_path, capsys):
    if not _apfs(tmp_path):
        pytest.skip("non-APFS")
    root = _repo(tmp_path / "r2")
    monkeypatch.setattr(cli.discover, "detect_source_tool", lambda cwd: "claude")
    monkeypatch.setattr(cli.discover, "current_session",
                        lambda cwd, tool=None: type("R", (), {"session_id": "TESTSID-0000"})())
    monkeypatch.setattr(cli, "_bin_for", lambda t: "/usr/bin/" + t)
    assert cli.cmd_fork(_args("mylane", "--cwd", root, "--no-spawn")) == 0
    out = capsys.readouterr().out
    assert "Forked repo" in out
    assert "--resume TESTSID-0000 --fork-session" in out      # isolated chat-fork command
    assert os.path.isdir(clone.fork_path(root, "mylane"))      # clone actually created
    # launched IN the clone (cwd=clone => isolated; the printed `cd` targets the fork dir)
    assert clone.fork_path(root, "mylane") in out


def test_create_rejects_bad_name(capsys, tmp_path):
    root = _repo(tmp_path / "r2b")
    assert cli.cmd_fork(_args("..", "--cwd", root, "--no-spawn")) == 2
    assert "invalid fork name" in capsys.readouterr().err


def test_create_dry_run_makes_nothing(monkeypatch, tmp_path, capsys):
    root = _repo(tmp_path / "r2c")
    monkeypatch.setattr(cli.discover, "detect_source_tool", lambda cwd: "codex")
    monkeypatch.setattr(cli.discover, "current_session", lambda cwd, tool=None: None)
    monkeypatch.setattr(cli, "_bin_for", lambda t: "/usr/bin/" + t)
    assert cli.cmd_fork(_args("ghost", "--cwd", root, "--dry-run")) == 0
    assert "[dry-run]" in capsys.readouterr().out
    assert not (clone.forks_dir(root) / "ghost").exists()      # dry-run created no clone


# ---------------- chat-command construction ----------------
def test_isolated_chat_command_codex_uses_cd():
    assert cli._isolated_chat_command("codex", "/clone/p", "SID", "/bin/codex") == "/bin/codex fork SID --cd /clone/p"


def test_isolated_chat_command_fresh_when_no_session():
    assert cli._isolated_chat_command("claude", "/clone/p", None, "/bin/claude") == "/bin/claude"


# ---------------- manage: path / merge / trash ----------------
def test_manage_path_and_trash(tmp_path, capsys):
    if not _apfs(tmp_path):
        pytest.skip("non-APFS")
    root = _repo(tmp_path / "r3")
    res = clone.create_fork(root, "f1", mode="apfs")
    assert cli.cmd_fork(_args("path", "f1", "--cwd", root)) == 0
    assert os.path.realpath(res.path) in capsys.readouterr().out
    assert cli.cmd_fork(_args("trash", "f1", "--cwd", root)) == 0
    assert "Removed fork" in capsys.readouterr().out
    assert not os.path.exists(res.path)


def test_manage_trash_bad_name_blocked(tmp_path, capsys):
    root = _repo(tmp_path / "r4")
    assert cli.cmd_fork(_args("trash", "..", "--cwd", root)) == 2
    assert "invalid fork name" in capsys.readouterr().err


# ---------------- agent choice: --claude/--codex/--agent (+ --source alias) ----------------
def test_agent_choice_resolution():
    P = cli.build_parser().parse_args
    nope = "/definitely/not/a/repo"      # detect_source_tool returns None here
    assert cli._resolve_agent(P(["spawn", "x", "--codex"]), nope) == "codex"
    assert cli._resolve_agent(P(["spawn", "x", "--claude"]), nope) == "claude"
    assert cli._resolve_agent(P(["spawn", "x", "--agent", "codex"]), nope) == "codex"
    assert cli._resolve_agent(P(["fork", "x", "--codex"]), nope) == "codex"
    # explicit flag beats the --source alias
    assert cli._resolve_agent(P(["fork", "x", "--source", "claude", "--codex"]), nope) == "codex"
    # back-compat: --source still works
    assert cli._resolve_agent(P(["spawn", "x", "--source", "codex"]), nope) == "codex"
    # nothing specified + nothing detectable → claude
    assert cli._resolve_agent(P(["spawn", "x"]), nope) == "claude"


def test_spawn_codex_flag_builds_codex(monkeypatch, tmp_path, capsys):
    if not _apfs(tmp_path):
        pytest.skip("non-APFS")
    root = _repo(tmp_path / "rc")
    monkeypatch.setattr(cli, "_bin_for", lambda t: "/usr/bin/" + t)
    spawn_args = cli.build_parser().parse_args(["spawn", "lane", "--cwd", root, "--no-spawn", "--codex"])
    assert cli.cmd_spawn(spawn_args) == 0
    out = capsys.readouterr().out
    assert "codex" in out and "Spawned fork" in out


# ---------------- YOLO (default-off; --yolo/--no-yolo + HOP_YOLO) ----------------
def test_yolo_resolution(monkeypatch):
    P = cli.build_parser().parse_args
    monkeypatch.delenv("HOP_YOLO", raising=False)
    assert cli._resolve_yolo(P(["fork", "x"])) is False                 # default OFF
    assert cli._resolve_yolo(P(["fork", "x", "--no-yolo"])) is False
    assert cli._resolve_yolo(P(["fork", "x", "--yolo"])) is True
    monkeypatch.setenv("HOP_YOLO", "0")
    assert cli._resolve_yolo(P(["fork", "x"])) is False
    assert cli._resolve_yolo(P(["fork", "x", "--yolo"])) is True        # flag beats env
    monkeypatch.setenv("HOP_YOLO", "1")
    assert cli._resolve_yolo(P(["fork", "x"])) is True                  # env enables


def test_yolo_in_command_builders():
    cy = "--dangerously-skip-permissions"; ky = "--dangerously-bypass-approvals-and-sandbox"
    # claude isolated chat-fork: flag right after the binary, before --resume
    assert f"{cy} --resume SID --fork-session" in \
        cli._isolated_chat_command("claude", "/clone", "SID", "/bin/claude", cy)
    # codex fork: flag appended after the fork/--cd args (where the fork subcommand accepts it)
    assert cli._isolated_chat_command("codex", "/clone", "SID", "/bin/codex", ky) == \
        f"/bin/codex fork SID --cd /clone {ky}"
    # off → no flag
    assert "dangerously" not in cli._isolated_chat_command("claude", "/clone", "SID", "/bin/claude", "")
    # handoff command carries it too
    t = cli._target_command("claude", "/r/.hop/a.md", None, inline=True, yolo=cy)
    assert t is None or cy in t           # None only if claude not on PATH in the test env


def test_yolo_default_off_then_on_at_cli(monkeypatch, tmp_path, capsys):
    if not _apfs(tmp_path):
        pytest.skip("non-APFS")
    root = _repo(tmp_path / "ry")
    monkeypatch.delenv("HOP_YOLO", raising=False)
    monkeypatch.setattr(cli.discover, "detect_source_tool", lambda cwd: "claude")
    monkeypatch.setattr(cli.discover, "current_session",
                        lambda cwd, tool=None: type("R", (), {"session_id": "SID9"})())
    monkeypatch.setattr(cli, "_bin_for", lambda t: "/usr/bin/" + t)
    cli.cmd_fork(_args("lane", "--cwd", root, "--no-spawn"))                       # default OFF
    assert "--dangerously-skip-permissions" not in capsys.readouterr().out
    cli.cmd_fork(_args("lane2", "--cwd", root, "--no-spawn", "--yolo"))            # opt IN
    assert "--dangerously-skip-permissions" in capsys.readouterr().out
