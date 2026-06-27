"""hop/clone.py — isolated repo copies for parallel agent sessions.

A *fork dir* is an isolated copy of the repo, living BESIDE it at
    <dirname(root)>/.forks/<repo>/<name>
(beside, not inside — so it is never seen by the source repo's `git status`, and cloning
the source never recursively copies sibling forks).

Two isolation modes:
  - **apfs** (default): `cp -Rc` = APFS copy-on-write clone. Instant, ~0 disk until files
    diverge, carries node_modules/.env/build state, and is a FULLY INDEPENDENT git repo.
    Requires src+dst on the same APFS volume (they are, by layout); errors clearly otherwise.
  - **worktree**: `git worktree add` — linked worktree sharing one .git; lighter, cross-platform,
    but does NOT copy node_modules/.env, and shared-.git ref mutations are not isolated (caveat).

Safety (hardened per GATE-B review):
  - fork names are validated (no traversal); destructive ops realpath-confine to .forks/<repo>/.
  - clone is claimed atomically (clone to a unique partial, then rename into place).
  - running from inside a fork is refused (no fork-of-a-fork nesting).
  - the .forks/<repo> dir is chmod 0700 — clones contain verbatim copies of .env/secrets.
  - trash prefers the recoverable macOS `trash`; worktrees use `git worktree remove`.
"""
from __future__ import annotations
import os, re, shutil, subprocess
from dataclasses import dataclass
from pathlib import Path

FORKS_DIRNAME = ".forks"
BRANCH_PREFIX = "fork/"
# letters/digits start, then letters/digits/_/- — no slashes, dots, "..", absolute, or empty.
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")


class ForkError(Exception):
    """User-facing fork failure (bad name, collision, non-APFS, traversal, …)."""


@dataclass
class ForkResult:
    name: str
    path: str          # absolute path of the fork dir
    branch: str        # fork/<name>
    mode: str          # "apfs" | "worktree"
    source_root: str   # absolute path of the repo we forked FROM


def validate_name(name: str) -> str:
    if not name or not _NAME_RE.match(name):
        raise ForkError(
            f"invalid fork name {name!r}: use letters, digits, '-' and '_' only "
            "(no slashes, dots, '..', or leading '-').")
    return name


def _run(argv, cwd=None) -> subprocess.CompletedProcess:
    return subprocess.run(argv, cwd=cwd, capture_output=True, text=True)


def repo_root(cwd: str) -> str | None:
    p = _run(["git", "-C", cwd, "rev-parse", "--show-toplevel"])
    return p.stdout.strip() or None if p.returncode == 0 else None


def is_under_forks(path: str) -> bool:
    """True if any path component is `.forks` (i.e. we're inside an existing fork tree)."""
    return FORKS_DIRNAME in Path(path).resolve().parts


def forks_dir(root: str) -> Path:
    root = os.path.realpath(root)
    return Path(os.path.dirname(root)) / FORKS_DIRNAME / os.path.basename(root)


def same_volume(a: str, b: str) -> bool:
    try:
        return os.stat(a).st_dev == os.stat(b).st_dev
    except OSError:
        return False


def _unique_partial(fdir: Path, name: str) -> Path:
    # non-existent unique sibling name (cp -Rc requires dst to NOT exist)
    return fdir / f".{name}.partial-{os.getpid()}-{os.urandom(3).hex()}"


def apfs_clone(src: str, dst: str) -> None:
    """Atomic-ish APFS COW clone: clone to a unique partial, then rename into place.

    The rename is the atomic claim — two racing same-name forks both clone partials, the
    first rename wins, the second fails on the now-existing non-empty dir (no corruption)."""
    src = os.path.realpath(src)
    dstp = Path(dst)
    fdir = dstp.parent
    fdir.mkdir(parents=True, exist_ok=True)
    if not same_volume(src, str(fdir)):
        raise ForkError(
            f"APFS clone needs src and dst on the same volume ({src} vs {fdir}). "
            "Use --worktree (git worktree) instead.")
    if dstp.exists():
        raise ForkError(f"fork already exists: {dst}")
    partial = _unique_partial(fdir, dstp.name)
    p = _run(["cp", "-Rc", src, str(partial)])
    if p.returncode != 0:
        shutil.rmtree(partial, ignore_errors=True)
        raise ForkError(
            f"APFS clone failed (cp -Rc): {p.stderr.strip()[:200]}. "
            "If this volume isn't APFS, use --worktree.")
    try:
        os.rename(partial, dstp)   # atomic claim; fails if another fork won the race
    except OSError:
        shutil.rmtree(partial, ignore_errors=True)
        raise ForkError(f"fork already exists (lost a concurrent race): {dst}")


def git_worktree(root: str, dst: str, branch: str) -> None:
    p = _run(["git", "-C", root, "worktree", "add", "-b", branch, dst])
    if p.returncode != 0:
        raise ForkError(f"git worktree add failed: {p.stderr.strip()[:200]}")


def _confine(dst: Path, fdir: Path) -> None:
    """Refuse to operate on anything not strictly inside .forks/<repo>/ (anti-traversal)."""
    rdst, rfdir = os.path.realpath(dst), os.path.realpath(fdir)
    if rdst == rfdir or os.path.commonpath([rdst, rfdir]) != rfdir or rdst == os.path.dirname(rdst):
        raise ForkError(f"refusing to operate outside the forks dir: {dst}")


def create_fork(cwd: str, name: str, mode: str = "apfs") -> ForkResult:
    validate_name(name)
    if mode not in ("apfs", "worktree"):
        raise ForkError(f"unknown isolation mode: {mode}")
    root = repo_root(cwd)
    if not root:
        raise ForkError(f"not inside a git repo: {cwd}")
    if is_under_forks(root):
        raise ForkError(
            "refusing fork-of-a-fork: you are inside an existing fork. "
            "Run `hop fork` from the ORIGINAL repo root.")
    fdir = forks_dir(root)
    dst = fdir / name
    branch = f"{BRANCH_PREFIX}{name}"
    if dst.exists():
        raise ForkError(f"fork {name!r} already exists: {dst}")

    if mode == "apfs":
        apfs_clone(root, str(dst))
        # independent repo → make its own branch; non-fatal if the branch already exists
        b = _run(["git", "-C", str(dst), "switch", "-c", branch])
        if b.returncode != 0:
            _run(["git", "-C", str(dst), "switch", branch])  # reuse if present
    else:
        git_worktree(root, str(dst), branch)

    # .forks/<repo> holds verbatim copies of .env/secrets → owner-only.
    try:
        os.chmod(fdir, 0o700)
    except OSError:
        pass
    return ForkResult(name=name, path=str(dst), branch=branch, mode=mode, source_root=root)


def list_forks(root: str) -> list[ForkResult]:
    fdir = forks_dir(root)
    out: list[ForkResult] = []
    if not fdir.is_dir():
        return out
    for d in sorted(fdir.iterdir()):
        if not d.is_dir() or d.name.startswith("."):
            continue
        b = _run(["git", "-C", str(d), "branch", "--show-current"])
        out.append(ForkResult(name=d.name, path=str(d),
                              branch=b.stdout.strip() or "?", mode="?", source_root=os.path.realpath(root)))
    return out


def fork_path(root: str, name: str) -> str:
    validate_name(name)
    fdir = forks_dir(root)
    dst = fdir / name
    if not dst.is_dir():
        raise ForkError(f"no fork named {name!r}")
    _confine(dst, fdir)
    return str(dst)


def _registered_worktree(root: str, dst) -> bool:
    """True if `dst` is a linked git worktree of `root` (mode B), vs an independent clone (mode A)."""
    wt = _run(["git", "-C", root, "worktree", "list", "--porcelain"]).stdout
    rdst = os.path.realpath(str(dst))
    return any(os.path.realpath(line[len("worktree "):]) == rdst
               for line in wt.splitlines() if line.startswith("worktree "))


def merge_fork(root: str, name: str) -> str:
    """Make the fork's branch reachable from the source repo. Returns the branch name; the
    caller then runs `git merge <branch>` or opens a PR (hop never advances your branch).

    Mode-aware (verified empirically): a WORKTREE fork's branch is ALREADY in the shared .git —
    no transfer, and a `fetch …:branch` would fail (`refusing to fetch into … checked out`). An
    independent APFS CLONE's commits must be fetched in; genuine divergence is reported, not forced."""
    validate_name(name)
    dst = Path(fork_path(root, name))
    b = _run(["git", "-C", str(dst), "branch", "--show-current"]).stdout.strip()
    if not b:
        raise ForkError(f"fork {name!r} is on a detached HEAD")
    if _registered_worktree(root, dst):
        return b   # mode B — already reachable in the shared object store; just `git merge <b>`
    p = _run(["git", "-C", root, "fetch", str(dst), f"{b}:{b}"])   # mode A
    if p.returncode != 0:
        raise ForkError(
            f"could not land fork branch {b!r}: {p.stderr.strip()[:200]} "
            "(source and fork likely diverged — merge or PR it manually).")
    return b


def trash_fork(root: str, name: str, force: bool = False) -> str:
    """Remove a fork. Returns the removed path.

    Safety: a WORKTREE fork is removed via `git worktree remove` WITHOUT --force by default, so
    git refuses if the tree is dirty (uncommitted/untracked work) — pass force=True to override.
    A removed worktree's COMMITTED branch survives in the shared .git (recoverable). An independent
    APFS CLONE is trashed (recoverable via macOS Trash) — but its own .git goes with it, so trashing
    before its branch is landed loses unmerged commits; the CLI should warn in that case."""
    validate_name(name)
    fdir = forks_dir(root)
    dst = fdir / name
    if not dst.is_dir():
        raise ForkError(f"no fork named {name!r}")
    _confine(dst, fdir)
    if _registered_worktree(root, dst):
        args = ["git", "-C", root, "worktree", "remove"] + (["--force"] if force else []) + [str(dst)]
        p = _run(args)
        if p.returncode != 0:
            raise ForkError(
                f"won't remove worktree {name!r}: {p.stderr.strip()[:160]} "
                "— it has uncommitted/untracked changes. Land or discard them, or pass force=True.")
        return str(dst)
    # mode A independent clone — prefer recoverable macOS `trash`, else confined rmtree.
    if shutil.which("trash") and _run(["trash", str(dst)]).returncode == 0:
        return str(dst)
    shutil.rmtree(dst, ignore_errors=True)
    return str(dst)
