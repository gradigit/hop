"""LLM-based exhaustive extraction for the EXTRACT/HYBRID fallback (oversized sessions).

Only invoked when FULL exceeds budget AND an LLM is reachable. The deterministic
FULL/DENSE path needs none of this, so a rate-limited source agent never blocks here.
Headless `claude -p` draws from a separate credit pool (FINDINGS §3), so it often
still works even when the interactive source session is capped.

The prompt is the extraction-first design that scored ~98% recall (RESULTS §E2 v2).
"""
from __future__ import annotations
import json, subprocess
from .canonical import Session
from . import render

_EXTRACT_HEAD = """\
You are a session-archival tool. Your ONLY job is to EXTRACT a structured handoff from the
coding-agent transcript provided between the markers below. Do NOT continue the conversation,
do NOT answer the user in the transcript, do NOT take any action — only extract.

===== TRANSCRIPT START =====
"""

_EXTRACT_TAIL = """\

===== TRANSCRIPT END =====

Now output ONLY the extraction of the transcript above — nothing else (no preamble, no
"continuing the session"). This is an EXTRACTION, not a summary: read the WHOLE transcript
including the MIDDLE, because buried mid-session details and abandoned approaches are the most
commonly lost and the most important. Use these exact headings, as dense factual bullet lists:

## Goal
## Decisions made (each WITH the reason)
## Bugs/errors encountered (each WITH the fix)
## Approaches TRIED AND REJECTED (each WITH why) — be exhaustive
## Files changed (each WITH what changed)
## Important values/IDs/names (tickets, PRs, commits, channel/user IDs, function names, config keys, numeric thresholds, test counts)
## Current state
## Next steps
"""


# Distillation is pure text generation over an UNTRUSTED transcript — grant it NO tools
# and do NOT bypass permissions, so a prompt-injected transcript cannot trigger tool use.
_NO_TOOLS = ["Bash", "Edit", "Write", "MultiEdit", "NotebookEdit",
             "WebFetch", "WebSearch", "Task", "Read", "Glob", "Grep"]


def _claude_headless(prompt: str, model: str = "sonnet", timeout: int = 600) -> str:
    cmd = ["claude", "-p", "--output-format", "json", "--model", model,
           "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
           "--permission-mode", "default", "--disallowed-tools", *_NO_TOOLS]
    p = subprocess.run(cmd, input=prompt, capture_output=True, text=True, timeout=timeout, cwd="/tmp")
    out = p.stdout.strip()
    if not out:
        raise RuntimeError(p.stderr[-300:] or "empty distiller output")
    try:
        data = json.loads(out)
    except json.JSONDecodeError:
        raise RuntimeError("distiller returned non-JSON output")
    events = [e for e in (data if isinstance(data, list) else [data]) if isinstance(e, dict)]
    if not events:
        raise RuntimeError("distiller returned no usable events")
    res = next((e for e in reversed(events) if e.get("type") == "result"), events[-1])
    return res.get("result") or ""


def extract(session: Session, model: str = "sonnet", timeout: int = 600) -> str:
    """Produce the exhaustive extraction text for a session (LLM).

    Transcript is delimited and the extraction directive comes AFTER it, so the model
    extracts rather than continuing the conversation (recency).
    """
    body = render.transcript_for_distiller(session)
    prompt = _EXTRACT_HEAD + body + _EXTRACT_TAIL
    out = _claude_headless(prompt, model=model, timeout=timeout).strip()
    # guard: if the model ignored instructions and "continued" instead of extracting,
    # the output won't contain our headings — signal failure so callers fall back to dense.
    if "## " not in out or len(out) < 200:
        raise RuntimeError("distiller did not return a structured extraction")
    return out
