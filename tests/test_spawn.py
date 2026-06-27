"""M3 evals: `hop spawn` — fresh worktree-aware session in an isolated fork.

Run: uv run --extra tokens --with pytest python -m pytest tests/test_spawn.py -q
"""
from __future__ import annotations
import os, subprocess
import pytest
from hop import cli, clone, inject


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


class _Sib:
    def __init__(self, n, b, p): self.name, self.branch, self.path = n, b, p


# ---------------- spawn message: facts only, no liveness claim (GATE-B H4) ----------------
def test_spawn_message_is_factual_not_live():
    sibs = [_Sib("auth", "fork/auth", "/r/.forks/app/auth"),
            _Sib("ui", "fork/ui", "/r/.forks/app/ui")]
    msg = inject.build_spawn_message("app", "/r/app", "/r/.forks/app/db", "fork/db", "apfs",
                                     sibs, next_hint="migrate the schema")
    assert "/r/.forks/app/db" in msg and "fork/db" in msg          # where you are
    assert "/r/app" in msg                                          # source root
    assert "auth" in msg and "fork/auth" in msg                     # siblings as on-disk facts
    assert "migrate the schema" in msg                              # explicit focus
    # must NOT assert other sessions are live (mtime != liveness)
    low = msg.lower()
    assert "are live" not in low and "is live" not in low and "currently working" not in low


def test_spawn_message_no_siblings():
    msg = inject.build_spawn_message("app", "/r/app", "/r/.forks/app/solo", "fork/solo", "worktree", [])
    assert "No other forks" in msg
    assert "shares .git" in msg                                     # worktree caveat stated


# ---------------- cmd_spawn ----------------
def _args(*argv):
    return cli.build_parser().parse_args(["spawn", *argv])


def test_spawn_creates_fork_and_builds_context(monkeypatch, tmp_path, capsys):
    if not _apfs(tmp_path):
        pytest.skip("non-APFS")
    root = _repo(tmp_path / "r")
    # a pre-existing sibling fork so spawn has something to report
    clone.create_fork(root, "existing", mode="worktree")
    monkeypatch.setattr(cli.discover, "detect_source_tool", lambda cwd: "claude")
    monkeypatch.setattr(cli, "_bin_for", lambda t: "/usr/bin/" + t)
    assert cli.cmd_spawn(_args("newlane", "--cwd", root, "--no-spawn")) == 0
    out = capsys.readouterr().out
    assert "Spawned fork" in out
    assert os.path.isdir(clone.fork_path(root, "newlane"))         # fork created
    assert "fork/newlane" in out


def test_spawn_dry_run_makes_nothing(monkeypatch, tmp_path, capsys):
    root = _repo(tmp_path / "r2")
    monkeypatch.setattr(cli.discover, "detect_source_tool", lambda cwd: "codex")
    monkeypatch.setattr(cli, "_bin_for", lambda t: "/usr/bin/" + t)
    assert cli.cmd_spawn(_args("ghost", "--cwd", root, "--dry-run")) == 0
    assert "[dry-run]" in capsys.readouterr().out
    assert not (clone.forks_dir(root) / "ghost").exists()


def test_spawn_rejects_bad_name(tmp_path, capsys):
    root = _repo(tmp_path / "r3")
    assert cli.cmd_spawn(_args("..", "--cwd", root, "--no-spawn")) == 2
    assert "invalid fork name" in capsys.readouterr().err
