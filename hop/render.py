"""Render canonical-IR sessions into handoff artifacts.

Strategies (fidelity validated in experiments/RESULTS.md §E2):
  full    — cleaned verbatim transcript (tool outputs capped). 100% recall. Deterministic.
  dense   — keep ALL text/thinking + tool-call names/args + ERROR results; DROP successful
            tool-output bodies. Deterministic, no LLM, much smaller than full, high recall.
            (This is the rate-limit-safe fallback when full exceeds budget.)
  extract — LLM-produced exhaustive extraction (~98% recall @ ~3k tok). Needs an LLM.
  hybrid  — extract + last-N turns verbatim.

The budget selector picks full → dense → extract so the deterministic path always works
even when the source agent is rate-limited and no LLM is reachable.
"""
from __future__ import annotations
import re
from .canonical import Session, Message, ToolResult
from . import tokens, config

# Anchored to message START so a real message that merely *mentions* a marker
# (common in meta/tooling work) is NOT dropped — only true wrapper messages are.
_NOISE = [
    re.compile(r"^\s*<local-command-caveat>"),
    re.compile(r"^\s*<command-name>"),
    re.compile(r"^\s*<command-message>"),
    re.compile(r"^\s*<permissions instructions>"),
    re.compile(r"^\s*<system-reminder>"),
    re.compile(r"^\s*#?\s*AGENTS\.md instructions for "),
    re.compile(r"^\s*# AGENTS\.md"),
    re.compile(r"^\s*<INSTRUCTIONS>\s*<!-- BEGIN COMPOUND CODEX"),
]
_RESULT_CAP = 2000   # tool-output body cap in FULL (generous: keep real command output)
_THINK_CAP = 1500    # reasoning/thinking cap in FULL (conclusions are in the text anyway)
_INPUT_CAP = 400
_PATCH_CAP = 4000   # apply_patch bodies are the actual file edits — keep most of them

# Sub-agent (Agent/Task) results are synthesized, one-shot REPORTS — not reproducible like raw
# command output (rerun `ls` and you get it back; you can't cheaply regenerate a delegated
# investigation). So they get a much larger cap AND survive the dense fallback. Real-corpus
# measurement: median Agent result ≈ 9.4k chars (p90 ≈ 20k); the old 2k cap clipped ~78% of them.
_AGENT_RESULT_CAP = 12000
_AGENT_TOOLS = {"agent", "task"}   # Claude sub-agent delegation (modern "Agent", legacy "Task")


def _is_noise(m: Message) -> bool:
    if m.role == "developer":
        return True
    head = str(m.text or "")[:200]   # defensive: tolerate a non-str text rather than crash
    return any(p.match(head) for p in _NOISE)


_PATCH_FILE_RE = re.compile(r"^\*\*\* (?:Update|Add|Delete|Move to) File:\s*(.+?)\s*$", re.M)


def _patch_files(raw: str) -> list[str]:
    """Extract file paths from an apply_patch body (`*** Update File: <path>` lines)."""
    if not isinstance(raw, str) or "*** " not in raw:
        return []
    return _PATCH_FILE_RE.findall(raw)


def clean_messages(session: Session) -> list[Message]:
    return [m for m in session.messages if not _is_noise(m) and not m.is_empty]


def _short(s: str, n: int) -> str:
    s = (s or "").strip().replace("\n", " ")
    return s if len(s) <= n else s[: n - 1] + "…"


def _clip_report(s: str, n: int) -> str:
    """Length-cap a high-value report PRESERVING newlines, keeping BOTH head and tail.
    Sub-agent reports often put their synthesis/recommendations at the end, so a head-only
    clip would drop the conclusion; we keep ~60% head + ~40% tail with an elision marker."""
    s = (s or "").strip()
    if len(s) <= n:
        return s
    head = (n * 3) // 5
    tail = max(0, n - head - 40)
    return f"{s[:head]}\n…[{len(s) - head - tail} chars elided]…\n{s[-tail:]}"


def _tool_names_by_id(session: Session) -> dict[str, str]:
    """Map tool_call_id -> tool name (lowercased). A ToolResult lives in a later message than
    its originating ToolCall, so to know which tool produced a result we resolve it via id."""
    out: dict[str, str] = {}
    for m in session.messages:
        for tc in m.tool_calls:
            if tc.id:
                out[tc.id] = (tc.name or "").lower()
    return out


def _is_agent_result(tr: ToolResult, tool_names: dict[str, str] | None) -> bool:
    return bool(tool_names) and tool_names.get(tr.tool_call_id, "") in _AGENT_TOOLS


# ---- structured state (deterministic) --------------------------------------
def extract_state(session: Session) -> dict:
    files: dict[str, int] = {}
    commands: list[str] = []
    prompts: list[str] = []
    errors: list[str] = []
    for m in clean_messages(session):
        if m.role == "user" and m.text.strip():
            prompts.append(_short(m.text, 240))
        for tc in m.tool_calls:
            inp = tc.input or {}
            fp = inp.get("file_path") or inp.get("path") or inp.get("notebook_path")
            if fp:
                files[fp] = files.get(fp, 0) + 1
            # Codex apply_patch: filenames live in the raw patch text
            for pf in _patch_files(inp.get("_raw", "")):
                files[pf] = files.get(pf, 0) + 1
            if (tc.name or "").lower() in ("bash", "exec_command", "shell") or "command" in inp:
                cmd = inp.get("command") or inp.get("cmd") or ""
                if isinstance(cmd, list):
                    cmd = " ".join(map(str, cmd))
                if cmd:
                    commands.append(_short(str(cmd), 160))
        for tr in m.tool_results:
            if tr.is_error and tr.text.strip():
                errors.append(_short(tr.text, 200))
    return {
        "files": [f for f, _ in sorted(files.items(), key=lambda kv: -kv[1])],
        "commands": commands, "errors": errors,
        "first_goal": prompts[0] if prompts else "",
        "prompts": prompts,
    }


# ---- message renderers ------------------------------------------------------
def _render_msg(m: Message, drop_results: bool = False, result_cap: int = _RESULT_CAP,
                tool_names: dict[str, str] | None = None) -> str:
    if m.meta.get("compact_boundary"):
        return "\n— — — [context compacted] — — —\n"
    tag = {"user": "USER", "assistant": "ASSISTANT", "system": "SYSTEM"}.get(m.role, m.role.upper())
    out = []
    if m.thinking:
        out.append(f"[{tag}·thinking] {_short(m.thinking, _THINK_CAP)}")
    if m.text:
        out.append(f"[{tag}] {m.text.strip()}")
    for tc in m.tool_calls:
        inp = tc.input or {}
        if isinstance(inp, dict) and "_raw" in inp:   # apply_patch / raw tool input
            out.append(f"[{tag}→{tc.name}]\n{_short(str(inp.get('_raw', '')), _PATCH_CAP)}")
        else:
            out.append(f"[{tag}→{tc.name}] {_short(str(inp), _INPUT_CAP)}")
    for tr in m.tool_results:
        agent = _is_agent_result(tr, tool_names)
        trunc = " …(truncated)" if tr.truncated else ""
        if tr.is_error:
            out.append(f"[tool ERROR] {_short(tr.text, _AGENT_RESULT_CAP if agent else result_cap)}")
        elif agent:
            # Non-reproducible synthesized report → big cap, newline-preserving, kept even in dense.
            out.append(f"[sub-agent result] {_clip_report(tr.text, _AGENT_RESULT_CAP)}{trunc}")
        elif not drop_results:
            out.append(f"[tool result] {_short(tr.text, result_cap)}{trunc}")
    return "\n".join(out)


def _header(session: Session, strategy: str) -> str:
    rl = ""
    if session.rate_limit and session.rate_limit.reached:
        rl = f" · prior session hit {session.rate_limit.kind} limit"
    return (
        f"# Handed-off session context (from {session.tool} · {strategy} · "
        f"{str(session.session_id)[:8]}{rl})\n"
        f"Repo: {session.cwd}  ·  branch: {session.git_branch}  ·  prior model: {session.model}\n"
    )


def render_full(session: Session) -> str:
    tn = _tool_names_by_id(session)
    body = "\n".join(_render_msg(m, tool_names=tn) for m in clean_messages(session))
    return _header(session, "full") + "\n## Full transcript\n\n" + body


def render_dense(session: Session) -> str:
    tn = _tool_names_by_id(session)
    body = "\n".join(_render_msg(m, drop_results=True, tool_names=tn) for m in clean_messages(session))
    note = ("\n## Transcript (reasoning + tool calls; successful tool OUTPUTS omitted, "
            "errors + sub-agent reports kept)\n\n")
    return _header(session, "dense") + note + body


def render_tail(session: Session, budget_tokens: int) -> str:
    """Deterministic, budget-capped fallback: dense-render the most recent turns that
    fit `budget_tokens`, with an explicit truncation marker (no silent truncation).
    Used when even DENSE exceeds budget and no LLM extraction is available."""
    msgs = clean_messages(session)
    tn = _tool_names_by_id(session)
    header = _header(session, "dense-tail")
    note = ("\n## Transcript TAIL (earlier history truncated to fit budget — "
            "the full transcript remains on disk)\n\n")
    cap = max(500, budget_tokens - 200)   # reserve headroom for header/note/marker
    total = tokens.count(header + note)
    kept: list[str] = []
    for m in reversed(msgs):
        chunk = _render_msg(m, drop_results=True, tool_names=tn)
        t = tokens.count(chunk)
        if kept and total + t > cap:
            break
        kept.append(chunk)
        total += t
    kept.reverse()
    omitted = len(msgs) - len(kept)
    marker = f"[... {omitted} earlier turn(s) omitted to fit the token budget ...]\n\n" if omitted else ""
    return header + note + marker + "\n".join(kept)


def render_hybrid(session: Session, extraction: str, recent_turns: int | None = None) -> str:
    n = recent_turns or config.DEFAULT_RECENT_TURNS
    msgs = clean_messages(session)
    tn = _tool_names_by_id(session)
    recent = "\n".join(_render_msg(m, tool_names=tn) for m in msgs[-n:])
    return (_header(session, "hybrid") +
            "\n## Exhaustive extraction (whole session)\n\n" + extraction.strip() +
            f"\n\n## Last {min(n, len(msgs))} turns (verbatim)\n\n" + recent)


def render_summary(session: Session, extraction: str) -> str:
    return _header(session, "extract") + "\n" + extraction.strip()


def transcript_for_distiller(session: Session, cap_result: int = 300) -> str:
    tn = _tool_names_by_id(session)
    out = []
    for m in clean_messages(session):
        if m.meta.get("compact_boundary"):
            out.append("[context compacted]"); continue
        if m.thinking:
            out.append(f"{m.role}(thinking): {_short(m.thinking, 300)}")
        if m.text:
            out.append(f"{m.role}: {_short(m.text, 1200)}")
        for tc in m.tool_calls:
            out.append(f"{m.role}→{tc.name}: {_short(str(tc.input), 200)}")
        for tr in m.tool_results:
            if _is_agent_result(tr, tn):   # delegated findings — give the distiller more to work with
                out.append(f"sub-agent report: {_short(tr.text, 1500)}")
            else:
                out.append(f"{'error' if tr.is_error else 'result'}: {_short(tr.text, cap_result)}")
    return "\n".join(out)


# ---- budget selector --------------------------------------------------------
def select_and_render(session: Session, strategy: str = "auto",
                      budget: int | None = None, extraction: str | None = None,
                      recent_turns: int | None = None,
                      full: str | None = None, full_tok: int | None = None) -> tuple[str, str, int]:
    """Return (strategy_used, artifact_text, token_count).

    'auto' = FULL-first adaptive: full if it fits budget, else hybrid/extract (if an
    LLM extraction was supplied), else dense (deterministic, rate-limit-safe), else a
    budget-capped dense-tail. Pass `full`/`full_tok` to reuse an already-rendered FULL.
    """
    budget = budget or config.DEFAULT_BUDGET_TOKENS

    def fin(name, text):
        return name, text, tokens.count(text)

    if strategy == "full":
        return fin("full", render_full(session))
    if strategy == "dense":
        return fin("dense", render_dense(session))
    if strategy == "extract":
        if extraction is None:
            return fin("dense", render_dense(session))  # no LLM available → safe fallback
        return fin("extract", render_summary(session, extraction))
    if strategy == "hybrid":
        if extraction is None:
            return fin("dense", render_dense(session))
        return fin("hybrid", render_hybrid(session, extraction, recent_turns))

    # auto
    if full is None:
        full = render_full(session)
    if full_tok is None:
        full_tok = tokens.count(full)
    if full_tok <= budget:
        return "full", full, full_tok
    if extraction is not None:
        hyb = render_hybrid(session, extraction, recent_turns)
        if tokens.count(hyb) <= budget:
            return fin("hybrid", hyb)
        return fin("extract", render_summary(session, extraction))
    dense = render_dense(session)
    if tokens.count(dense) <= budget:
        return fin("dense", dense)
    # huge session, no LLM: cap to a budget-fitting tail (explicitly marked)
    return fin("dense-tail", render_tail(session, budget))
