"""Enumerate sessions across both tools and detect the 'current' one for a cwd.

Performance: globbing is cheap; reading file contents is not (thousands of files),
so we sort by mtime first and only peek cwd/limit-status for the candidates we need.
"""
from __future__ import annotations
import glob, json, os
from dataclasses import dataclass, field
from typing import Optional
from . import config, ratelimit


@dataclass
class SessionRef:
    tool: str
    path: str
    mtime: float
    session_id: str = ""
    cwd: str = ""
    git_branch: str = ""
    model: str = ""
    cli_version: str = ""
    limit: Optional[object] = None        # RateLimit or None (filled on demand)

    @property
    def basename(self) -> str:
        return os.path.basename(self.path)


# ---- raw file enumeration (mtime-sorted, no content read) -------------------
def _claude_files() -> list[tuple[str, float]]:
    out = []
    for p in glob.glob(str(config.CLAUDE_PROJECTS / "*" / "*.jsonl")):
        # skip sub-agent out-of-line transcripts (…/<sid>/subagents/agent-*.jsonl)
        if os.sep + "subagents" + os.sep in p:
            continue
        try:
            out.append((p, os.path.getmtime(p)))
        except OSError:
            continue
    return sorted(out, key=lambda t: -t[1])


def _codex_files() -> list[tuple[str, float]]:
    out = []
    for pat in ("*.jsonl", "*.jsonl.zst"):
        for p in glob.glob(str(config.CODEX_SESSIONS / "*" / "*" / "*" / pat)):
            try:
                out.append((p, os.path.getmtime(p)))
            except OSError:
                continue
    return sorted(out, key=lambda t: -t[1])


# ---- cheap cwd/id peeks -----------------------------------------------------
def _peek_claude(path: str) -> tuple[str, str, dict[str, str]]:
    """Return (cwd, session_id, metadata) from the first records that carry them."""
    cwd = ""
    sid = os.path.basename(path).rsplit(".", 1)[0]
    meta = {"git_branch": "", "model": "", "cli_version": ""}
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            for _ in range(160):
                line = fh.readline()
                if not line:
                    break
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue
                cwd = cwd or rec.get("cwd", "")
                sid = rec.get("sessionId", "") or sid
                meta["git_branch"] = meta["git_branch"] or rec.get("gitBranch", "")
                meta["cli_version"] = meta["cli_version"] or rec.get("version", "")
                msg = rec.get("message") or {}
                model = msg.get("model", "")
                if model and model != "<synthetic>":
                    meta["model"] = meta["model"] or model
                if cwd and sid and meta["git_branch"] and meta["model"]:
                    break
    except OSError:
        pass
    return cwd, sid, meta


def _peek_codex(path: str) -> tuple[str, str, dict[str, str]]:
    """Read the first records for cwd/id plus cheap branch/model/version metadata."""
    meta = {"git_branch": "", "model": "", "cli_version": ""}
    try:
        if path.endswith(".zst"):
            import subprocess
            head = subprocess.run(["zstd", "-dc", path], capture_output=True, text=True, timeout=20)
            lines = head.stdout.splitlines()[:160]
        else:
            with open(path, "r", encoding="utf-8", errors="replace") as fh:
                lines = [fh.readline() for _ in range(160)]
        cwd = ""
        sid = os.path.basename(path)
        for line in lines:
            if not line:
                continue
            rec = json.loads(line)
            p = rec.get("payload") or {}
            if rec.get("type") == "session_meta":
                cwd = p.get("cwd", "") or cwd
                sid = p.get("id", "") or sid
                meta["cli_version"] = p.get("cli_version", "") or meta["cli_version"]
                # Codex multi-agent workers (spawn_agent) record source={"subagent": …}; like Claude's
                # subagents/ transcripts they are never the session the user means to hop or resume.
                src = p.get("source")
                if isinstance(src, dict) and "subagent" in src:
                    meta["subagent"] = "1"
                git = p.get("git") or {}
                if isinstance(git, dict):
                    meta["git_branch"] = git.get("branch", "") or meta["git_branch"]
            elif rec.get("type") == "turn_context":
                meta["model"] = p.get("model", "") or meta["model"]
            if cwd and sid and meta["git_branch"] and meta["model"]:
                break
        return cwd, sid, meta
    except Exception:
        return "", os.path.basename(path), meta


def _peek(path: str, tool: str) -> tuple[str, str, dict[str, str]]:
    return _peek_claude(path) if tool == "claude" else _peek_codex(path)


def _cwd_rank(session_cwd: str, target_realpath: str) -> Optional[int]:
    """Rank cwd matches.

    0 = exact match.
    1 = session cwd is an ancestor of target (hop run from a subdir).
    2 = session cwd is a descendant of target (hop status/resume run from repo root).
    None = no match. Empty session_cwd never matches (avoids realpath('')==process-cwd bug).
    """
    if not session_cwd:
        return None
    s = os.path.realpath(session_cwd)
    if s == target_realpath:
        return 0
    if target_realpath.startswith(s + os.sep):
        return 1
    if s.startswith(target_realpath + os.sep):
        return 2
    return None


# ---- public API -------------------------------------------------------------
def list_sessions(cwd: Optional[str] = None, tool: Optional[str] = None,
                  limit: int = 20, with_limit_status: bool = False,
                  scan_cap: int = 400) -> list[SessionRef]:
    """Most-recent sessions, optionally filtered to a cwd and/or tool.

    scan_cap bounds how many newest files we peek (cwd read) before giving up —
    keeps `hop list` fast even with thousands of historical sessions.
    """
    pools = []
    if tool in (None, "claude"):
        pools += [("claude", p, m) for p, m in _claude_files()]
    if tool in (None, "codex"):
        pools += [("codex", p, m) for p, m in _codex_files()]
    pools.sort(key=lambda t: -t[2])

    target = os.path.realpath(cwd) if cwd else None
    cands: list[tuple[int, float, SessionRef]] = []   # (cwd_rank, -mtime, ref)
    for i, (tl, path, mtime) in enumerate(pools):
        if cwd is not None and i >= scan_cap:
            break
        if cwd is None:
            ref = SessionRef(tool=tl, path=path, mtime=mtime)
            ref.cwd, ref.session_id, meta = _peek(path, tl)
            if meta.get("subagent"):
                continue
            ref.git_branch = meta.get("git_branch", "")
            ref.model = meta.get("model", "")
            ref.cli_version = meta.get("cli_version", "")
            rank = 0
        else:
            c, sid, meta = _peek(path, tl)
            if meta.get("subagent"):
                continue
            rank = _cwd_rank(c, target)   # None unless exact (0) or ancestor (1)
            if rank is None:
                continue
            ref = SessionRef(
                tool=tl, path=path, mtime=mtime, session_id=sid, cwd=c,
                git_branch=meta.get("git_branch", ""),
                model=meta.get("model", ""),
                cli_version=meta.get("cli_version", ""),
            )
        if with_limit_status:
            ref.limit = ratelimit.status(path, tl)
        cands.append((rank, -mtime, ref))
        if cwd is None and len(cands) >= limit:
            break
    cands.sort(key=lambda x: (x[0], x[1]))   # exact-cwd first, then newest
    return [r for _, _, r in cands[:limit]]


def current_session(cwd: str, tool: Optional[str] = None) -> Optional[SessionRef]:
    """The newest session in this cwd (optionally for a specific tool)."""
    refs = list_sessions(cwd=cwd, tool=tool, limit=1)
    return refs[0] if refs else None


def detect_source_tool(cwd: str) -> Optional[str]:
    """Infer which tool is 'current' in this repo from env, else newest session."""
    if os.environ.get("CODEX_HOME") and os.environ.get("CODEX_SANDBOX") is not None:
        return "codex"
    if os.environ.get("CLAUDECODE") or os.environ.get("CLAUDE_CODE_ENTRYPOINT"):
        return "claude"
    cur = current_session(cwd)
    return cur.tool if cur else None
