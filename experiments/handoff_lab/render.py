"""Render canonical IR sessions into handoff artifacts via three strategies:

  FULL    — verbatim-ish transcript (every turn, tool calls + truncated results).
            Approximates the "max fidelity / native-resume" payload.
  HYBRID  — structured state header + extracted facts + last-N turns verbatim
            + an LLM summary of the older portion. (literature's predicted winner)
  SUMMARY — a single LLM-distilled handoff doc (no verbatim history).

FULL and the HYBRID skeleton/state-extraction are deterministic. The summary
text for HYBRID/SUMMARY is produced by an LLM (passed in by the driver), so the
renderers stay pure/testable.
"""
from __future__ import annotations
import re
from canonical import Session, Message

# ---- noise filtering --------------------------------------------------------
_NOISE_PATTERNS = [
    re.compile(r"<local-command-caveat>"),
    re.compile(r"<command-name>"),
    re.compile(r"<command-message>"),
    re.compile(r"^\s*<permissions instructions>"),
    re.compile(r"BEGIN COMPOUND CODEX"),
    re.compile(r"AGENTS\.md instructions for "),
    re.compile(r"^# AGENTS\.md"),
    re.compile(r"<system-reminder>"),
]
_TOOL_RESULT_CAP = 600      # chars per tool result in FULL
_TOOL_INPUT_CAP = 400


def _is_noise(m: Message) -> bool:
    head = (m.text or "")[:200]
    for p in _NOISE_PATTERNS:
        if p.search(head):
            return True
    # codex developer-role framing
    if m.role == "developer":
        return True
    return False


def clean_messages(session: Session) -> list[Message]:
    return [m for m in session.messages if not _is_noise(m) and not m.is_empty]


# ---- structured state extraction (deterministic) ----------------------------
_FILE_TOOLS = {"Read", "Edit", "Write", "NotebookEdit", "MultiEdit"}


def _short(s: str, n: int) -> str:
    s = (s or "").strip().replace("\n", " ")
    return s if len(s) <= n else s[: n - 1] + "…"


def extract_state(session: Session) -> dict:
    files: dict[str, int] = {}
    commands: list[str] = []
    user_prompts: list[str] = []
    for m in clean_messages(session):
        if m.role == "user" and m.text.strip():
            user_prompts.append(_short(m.text, 240))
        for tc in m.tool_calls:
            inp = tc.input or {}
            fp = inp.get("file_path") or inp.get("path") or inp.get("notebook_path")
            if fp:
                files[fp] = files.get(fp, 0) + 1
            name = (tc.name or "").lower()
            if name in ("bash", "exec_command", "shell") or "command" in inp:
                cmd = inp.get("command") or inp.get("cmd") or ""
                if isinstance(cmd, list):
                    cmd = " ".join(map(str, cmd))
                if cmd:
                    commands.append(_short(str(cmd), 160))
    ranked_files = sorted(files.items(), key=lambda kv: -kv[1])
    return {
        "files": [f for f, _ in ranked_files],
        "file_hits": ranked_files,
        "commands": commands,
        "first_goal": user_prompts[0] if user_prompts else "",
        "recent_prompts": user_prompts[-5:],
        "all_prompts": user_prompts,
    }


# ---- FULL -------------------------------------------------------------------
def render_full(session: Session) -> str:
    lines = [_header(session), "", "## Full transcript", ""]
    for m in clean_messages(session):
        lines.append(_render_msg_full(m))
    return "\n".join(l for l in lines if l is not None)


def _render_msg_full(m: Message) -> str:
    if m.meta.get("compact_boundary"):
        return "\n— — — [context compacted] — — —\n"
    out = []
    tag = {"user": "USER", "assistant": "ASSISTANT", "system": "SYSTEM"}.get(m.role, m.role.upper())
    if m.thinking:
        out.append(f"[{tag} · thinking] {_short(m.thinking, 500)}")
    if m.text:
        out.append(f"[{tag}] {m.text.strip()}")
    for tc in m.tool_calls:
        inp = _short(str(tc.input), _TOOL_INPUT_CAP)
        out.append(f"[{tag} → {tc.name}] {inp}")
    for tr in m.tool_results:
        err = " ERROR" if tr.is_error else ""
        trunc = " …(truncated)" if tr.truncated else ""
        out.append(f"[tool result{err}] {_short(tr.text, _TOOL_RESULT_CAP)}{trunc}")
    return "\n".join(out)


# ---- HYBRID -----------------------------------------------------------------
def render_hybrid(session: Session, older_summary: str, recent_turns: int = 14) -> str:
    state = extract_state(session)
    msgs = clean_messages(session)
    recent = msgs[-recent_turns:]
    lines = [_header(session), ""]
    lines.append("## Where this left off (original goal)")
    lines.append(state["first_goal"] or "(none captured)")
    lines.append("")
    if state["files"]:
        lines.append("## Files touched (most-used first)")
        for f in state["files"][:25]:
            lines.append(f"- {f}")
        lines.append("")
    lines.append("## Summary of earlier work")
    lines.append(older_summary.strip() or "(no earlier work)")
    lines.append("")
    lines.append(f"## Last {len(recent)} turns (verbatim)")
    for m in recent:
        lines.append(_render_msg_full(m))
    return "\n".join(lines)


# ---- SUMMARY ----------------------------------------------------------------
def render_summary(session: Session, distilled: str) -> str:
    return "\n".join([_header(session), "", distilled.strip()])


# ---- shared -----------------------------------------------------------------
def _header(session: Session) -> str:
    rl = ""
    if session.rate_limit and session.rate_limit.reached:
        rl = f" · prior session hit {session.rate_limit.kind} limit"
    return (
        f"# Handoff context (from {session.tool} session {str(session.session_id)[:8]}{rl})\n"
        f"Repo: {session.cwd}  ·  branch: {session.git_branch}  ·  model: {session.model}"
    )


# ---- text used to feed an LLM distiller -------------------------------------
def transcript_for_distiller(session: Session, cap_result: int = 300) -> str:
    """A compact but complete linear transcript to hand to an LLM summarizer."""
    out = []
    for m in clean_messages(session):
        if m.meta.get("compact_boundary"):
            out.append("[context compacted]")
            continue
        tag = m.role
        if m.thinking:
            out.append(f"{tag}(thinking): {_short(m.thinking, 300)}")
        if m.text:
            out.append(f"{tag}: {_short(m.text, 1200)}")
        for tc in m.tool_calls:
            out.append(f"{tag}→{tc.name}: {_short(str(tc.input), 200)}")
        for tr in m.tool_results:
            out.append(f"result: {_short(tr.text, cap_result)}")
    return "\n".join(out)
