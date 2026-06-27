"""M1 evals for hop/clone.py — isolation core (APFS clone + git worktree) and its safety guards.

Run: uv run --extra tokens --with pytest python -m pytest tests/test_clone.py -q
These exercise real `git` + real `cp -Rc` (APFS clone) in tmp_path. E1 skips if the temp
volume isn't APFS (cp -Rc unsupported) so the suite stays green off-APFS.
"""
from __future__ import annotations
import os, subprocess
import pytest
from hop import clone


def _sh(*argv, cwd=None):
    subprocess.run(argv, cwd=cwd, check=True, capture_output=True, text=True)


def _make_repo(path, content="orig"):
    """A real git repo with a committed file + a node_modules-like dir + a .env secret."""
    path.mkdir(parents=True, exist_ok=True)
    p = str(path)
    _sh("git", "init", "-q", cwd=p)
    _sh("git", "config", "user.email", "t@t", cwd=p)
    _sh("git", "config", "user.name", "t", cwd=p)
    (path / "app.txt").write_text(content)
    (path / ".env").write_text("SECRET=hunter2\n")
    (path / "node_modules").mkdir()
    (path / "node_modules" / "dep.js").write_text("x" * 1000)
    _sh("git", "add", "-A", cwd=p)
    _sh("git", "commit", "-qm", "init", cwd=p)
    return p


def _apfs_ok(tmp_path) -> bool:
    """Can we cp -Rc on this volume? (APFS clone support; CI off-APFS skips E1.)"""
    a, b = tmp_path / "_a", tmp_path / "_b"
    a.mkdir(); (a / "f").write_text("x")
    ok = subprocess.run(["cp", "-Rc", str(a), str(b)], capture_output=True).returncode == 0
    return ok


# ---------------- E1: APFS clone ----------------
def test_apfs_clone_isolation_cow_and_independence(tmp_path):
    if not _apfs_ok(tmp_path):
        pytest.skip("temp volume is not APFS (cp -Rc unsupported)")
    root = _make_repo(tmp_path / "app")
    res = clone.create_fork(root, "parser-fix", mode="apfs")

    assert res.mode == "apfs" and res.branch == "fork/parser-fix"
    assert os.path.isdir(res.path)
    # carries node_modules + .env verbatim (the point of APFS clone vs git worktree)
    assert os.path.exists(os.path.join(res.path, "node_modules", "dep.js"))
    assert "hunter2" in open(os.path.join(res.path, ".env")).read()
    # fully INDEPENDENT git repo rooted at the clone
    top = subprocess.run(["git", "-C", res.path, "rev-parse", "--show-toplevel"],
                         capture_output=True, text=True).stdout.strip()
    assert os.path.realpath(top) == os.path.realpath(res.path)
    # COW divergence: mutate clone, source is untouched
    open(os.path.join(res.path, "app.txt"), "w").write("MUTATED")
    assert open(os.path.join(root, "app.txt")).read() == "orig"
    # source repo never sees the fork (.forks lives BESIDE root, not inside)
    st = subprocess.run(["git", "-C", root, "status", "--porcelain"], capture_output=True, text=True).stdout
    assert st.strip() == ""
    # .forks/<repo> is owner-only (clones hold verbatim secrets)
    fdir = clone.forks_dir(root)
    assert (os.stat(fdir).st_mode & 0o077) == 0


# ---------------- E2: git worktree ----------------
def test_worktree_mode_links_and_isolates(tmp_path):
    root = _make_repo(tmp_path / "app2")
    res = clone.create_fork(root, "wt-lane", mode="worktree")
    assert res.mode == "worktree" and res.branch == "fork/wt-lane"
    # registered as a linked worktree of the source
    wl = subprocess.run(["git", "-C", root, "worktree", "list"], capture_output=True, text=True).stdout
    assert os.path.realpath(res.path) in (os.path.realpath(line.split()[0]) for line in wl.splitlines())
    # working-file isolation: edit in worktree, source working file unchanged
    open(os.path.join(res.path, "app.txt"), "w").write("WT_EDIT")
    assert open(os.path.join(root, "app.txt")).read() == "orig"


# ---------------- safety: name validation / traversal ----------------
@pytest.mark.parametrize("bad", ["..", "../x", "a/b", ".hidden", "", "-x", "x;y", "x/../y"])
def test_name_validation_blocks_traversal(tmp_path, bad):
    root = _make_repo(tmp_path / "app3")
    with pytest.raises(clone.ForkError):
        clone.create_fork(root, bad, mode="worktree")
    with pytest.raises(clone.ForkError):
        clone.fork_path(root, bad)
    with pytest.raises(clone.ForkError):
        clone.trash_fork(root, bad)


def test_trash_cannot_escape_forks_dir(tmp_path):
    """Even a name that passed earlier validation must realpath-confine inside .forks/<repo>/."""
    root = _make_repo(tmp_path / "app3b")
    # a sentinel sibling that must NEVER be touched by a fork op
    sentinel = tmp_path / "PRECIOUS"
    sentinel.mkdir(); (sentinel / "keep").write_text("do not delete")
    with pytest.raises(clone.ForkError):
        clone.trash_fork(root, "..")
    assert (sentinel / "keep").exists()


# ---------------- safety: fork-of-a-fork refused ----------------
def test_fork_of_a_fork_refused(tmp_path):
    if not _apfs_ok(tmp_path):
        pytest.skip("non-APFS")
    root = _make_repo(tmp_path / "app4")
    res = clone.create_fork(root, "lane1", mode="apfs")
    # the clone is itself a git repo, sitting under a .forks/ path → must refuse
    with pytest.raises(clone.ForkError, match="fork-of-a-fork"):
        clone.create_fork(res.path, "lane2", mode="apfs")


# ---------------- safety: same-name collision ----------------
def test_same_name_collision_detected(tmp_path):
    root = _make_repo(tmp_path / "app5")
    clone.create_fork(root, "dup", mode="worktree")
    with pytest.raises(clone.ForkError, match="already exists"):
        clone.create_fork(root, "dup", mode="worktree")


# ---------------- ls / path / merge / trash ----------------
def test_list_path_merge_trash(tmp_path):
    if not _apfs_ok(tmp_path):
        pytest.skip("non-APFS")
    root = _make_repo(tmp_path / "app6")
    res = clone.create_fork(root, "feature", mode="apfs")
    # make a commit in the fork
    open(os.path.join(res.path, "new.txt"), "w").write("from fork")
    _sh("git", "add", "-A", cwd=res.path)
    _sh("git", "commit", "-qm", "fork work", cwd=res.path)

    names = [f.name for f in clone.list_forks(root)]
    assert "feature" in names
    assert os.path.realpath(clone.fork_path(root, "feature")) == os.path.realpath(res.path)

    # merge fetches the fork's branch into the source
    branch = clone.merge_fork(root, "feature")
    assert branch == "fork/feature"
    got = subprocess.run(["git", "-C", root, "log", "--oneline", branch],
                         capture_output=True, text=True).stdout
    assert "fork work" in got

    # trash removes the fork dir
    clone.trash_fork(root, "feature")
    assert not os.path.exists(res.path)
    assert "feature" not in [f.name for f in clone.list_forks(root)]


# ---------------- merge: mode B (worktree) needs NO fetch (regression for the broken path) ----------------
def test_worktree_merge_is_reachable_without_broken_fetch(tmp_path):
    """A worktree fork's branch is already in the shared .git. merge_fork must NOT attempt the
    `fetch <wt> b:b` that git refuses ('refusing to fetch into branch ... checked out'); it returns
    the branch, already mergeable from the source."""
    root = _make_repo(tmp_path / "wapp")
    res = clone.create_fork(root, "wlane", mode="worktree")
    open(os.path.join(res.path, "w.txt"), "w").write("from worktree")
    _sh("git", "add", "-A", cwd=res.path)
    _sh("git", "commit", "-qm", "wt work", cwd=res.path)

    branch = clone.merge_fork(root, "wlane")           # must NOT raise
    assert branch == "fork/wlane"
    # branch is reachable in the source and merges cleanly from the main worktree
    log = subprocess.run(["git", "-C", root, "log", "--oneline", branch], capture_output=True, text=True).stdout
    assert "wt work" in log
    m = subprocess.run(["git", "-C", root, "merge", branch], capture_output=True, text=True)
    assert m.returncode == 0
    assert open(os.path.join(root, "w.txt")).read() == "from worktree"


# ---------------- prune: worktree with uncommitted work is refused unless forced ----------------
def test_trash_worktree_refuses_dirty_then_force(tmp_path):
    root = _make_repo(tmp_path / "dapp")
    res = clone.create_fork(root, "dirty", mode="worktree")
    open(os.path.join(res.path, "scratch.txt"), "w").write("uncommitted work")  # untracked => dirty
    with pytest.raises(clone.ForkError, match="uncommitted|won't remove"):
        clone.trash_fork(root, "dirty")
    assert os.path.exists(res.path)                    # not destroyed
    clone.trash_fork(root, "dirty", force=True)        # explicit override
    assert not os.path.exists(res.path)
