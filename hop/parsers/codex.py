"""Parse a Codex CLI rollout .jsonl (or .jsonl.zst) into the canonical IR.

Schema verified against real files (research/FINDINGS.md §1):
- Each line = RolloutLine {timestamp, flattened RolloutItem (type+payload)}.
- type: session_meta | turn_context | response_item | event_msg | compacted | inter_agent_communication
- response_item (source of truth for replay), OpenAI Responses shape:
    message {role, content:[{type:input_text|output_text, text}]}
    reasoning {summary:[...]/content}
    function_call {name, arguments(json string), call_id}
    function_call_output {call_id, output}
- rate limits in event_msg payload.type==token_count -> rate_limits{primary,secondary,...}
- hard cap: event_msg payload.type==error, codex_error_info==usage_limit_exceeded
"""
from __future__ import annotations
import json, os
from typing import Any, Optional
from ..canonical import Session, Message, ToolCall, ToolResult, RateLimit


def _load_lines(path: str) -> list[dict]:
    raw: bytes
    if path.endswith(".zst"):
        # Use the `zstd` CLI (consistent with discover/ratelimit; keeps core dep-free).
        import shutil, subprocess
        if not shutil.which("zstd"):
            raise RuntimeError(
                f"{path} is a compressed (.zst) rollout but the `zstd` CLI is not installed; "
                "install zstd or pass an uncompressed session")
        p = subprocess.run(["zstd", "-dc", path], capture_output=True, text=True, timeout=60)
        if p.returncode != 0:
            raise RuntimeError(f"zstd failed to decompress {path}: {p.stderr[-200:]}")
        text = p.stdout
    else:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
    out = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out


_EXIT_RE = __import__("re").compile(r"(?:Process exited with code|Exit code:?)\s*(\d+)", __import__("re").I)


def _is_error_output(text: str) -> bool:
    """Codex tool outputs encode status as 'Process exited with code N' / 'Exit code: N'."""
    m = _EXIT_RE.search(text or "")
    return bool(m) and m.group(1) != "0"


def _content_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for b in content:
            if isinstance(b, dict):
                # input_text / output_text / text
                parts.append(b.get("text") or b.get("output") or "")
            else:
                parts.append(str(b))
        return "\n".join(p for p in parts if p)
    return str(content)


def _reasoning_text(payload: dict) -> str:
    # reasoning items carry summary[] (each {type:summary_text, text}) and/or content
    parts = []
    for key in ("summary", "content"):
        v = payload.get(key)
        if isinstance(v, list):
            for b in v:
                if isinstance(b, dict):
                    parts.append(b.get("text", ""))
                else:
                    parts.append(str(b))
        elif isinstance(v, str):
            parts.append(v)
    return "\n".join(p for p in parts if p)


def parse(path: str) -> Session:
    records = _load_lines(path)
    sess = Session(tool="codex", session_id="", path=path, raw_line_count=len(records))

    # function_call outputs are separate records, linked by call_id -> attach to
    # the assistant message that emitted the call (we emit a synthetic user msg
    # carrying the tool result, mirroring Claude's structure).
    pending_calls: dict[str, ToolCall] = {}

    for rec in records:
        rtype = rec.get("type")
        payload = rec.get("payload") or {}
        ts = rec.get("timestamp")

        if rtype == "session_meta":
            sess.session_id = payload.get("id", "") or sess.session_id
            sess.cwd = payload.get("cwd", "") or sess.cwd
            sess.cli_version = payload.get("cli_version", "") or sess.cli_version
            git = payload.get("git") or {}
            if isinstance(git, dict):
                sess.git_branch = git.get("branch", "") or sess.git_branch
            continue

        if rtype == "turn_context":
            sess.model = payload.get("model", "") or sess.model
            continue

        if rtype == "event_msg":
            pt = payload.get("type")
            if pt == "token_count":
                rl = payload.get("rate_limits")
                if isinstance(rl, dict):
                    from ..ratelimit import reached_from_rate_limits
                    prim = (rl.get("primary") or {})
                    sec = (rl.get("secondary") or {})
                    cr = rl.get("credits") or {}
                    detail = f"plan={rl.get('plan_type') or rl.get('limit_id')}"
                    if cr.get("has_credits") is False and not cr.get("unlimited"):
                        detail += f" credits={cr.get('balance')}"
                    # "reached" reflects the LATEST token_count (matches scan_codex); handles
                    # both window-based (used_percent>=100) and credits-based (balance 0) plans.
                    sess.rate_limit = RateLimit(
                        tool="codex",
                        kind="usage",
                        reached=reached_from_rate_limits(rl),
                        resets_at=sec.get("resets_at") or prim.get("resets_at"),
                        primary_used_pct=prim.get("used_percent"),
                        secondary_used_pct=sec.get("used_percent"),
                        detail=detail)
            elif pt == "error" and payload.get("codex_error_info") == "usage_limit_exceeded":
                if sess.rate_limit is None:
                    sess.rate_limit = RateLimit(tool="codex", kind="usage", reached=True)
                else:
                    sess.rate_limit.reached = True
                sess.rate_limit.detail = payload.get("message", sess.rate_limit.detail)
            continue

        if rtype == "compacted":
            sess.compaction_count += 1
            sess.messages.append(Message(role="system", text="[--- context compacted here ---]",
                                         timestamp=ts, meta={"compact_boundary": True}))
            continue

        if rtype == "response_item":
            pt = payload.get("type")
            if pt == "message":
                role = payload.get("role", "user")
                text = _content_text(payload.get("content"))
                if text.strip():
                    sess.messages.append(Message(role=role, text=text, timestamp=ts))
            elif pt == "reasoning":
                rt = _reasoning_text(payload)
                if rt.strip():
                    sess.messages.append(Message(role="assistant", thinking=rt, timestamp=ts))
            elif pt == "function_call":
                args = payload.get("arguments")
                if isinstance(args, str):
                    try:
                        args = json.loads(args)
                    except Exception:
                        args = {"_raw": args}
                tc = ToolCall(id=payload.get("call_id", ""),
                              name=payload.get("name", ""),
                              input=args if isinstance(args, dict) else {"_raw": args})
                sess.messages.append(Message(role="assistant", tool_calls=[tc], timestamp=ts))
            elif pt == "function_call_output":
                out_text = payload.get("output")
                if isinstance(out_text, dict):
                    out_text = out_text.get("content") or json.dumps(out_text)
                out_text = str(out_text)
                sess.messages.append(Message(
                    role="user", timestamp=ts,
                    tool_results=[ToolResult(tool_call_id=payload.get("call_id", ""),
                                             text=out_text, is_error=_is_error_output(out_text))]))
            elif pt == "custom_tool_call":
                # Codex file edits (apply_patch) arrive here; input is the raw patch string.
                tc = ToolCall(id=payload.get("call_id", ""),
                              name=payload.get("name", ""),
                              input={"_raw": payload.get("input", "")})
                sess.messages.append(Message(role="assistant", tool_calls=[tc], timestamp=ts))
            elif pt == "custom_tool_call_output":
                out_text = payload.get("output")
                if isinstance(out_text, dict):
                    out_text = out_text.get("content") or json.dumps(out_text)
                out_text = str(out_text)
                sess.messages.append(Message(
                    role="user", timestamp=ts,
                    tool_results=[ToolResult(tool_call_id=payload.get("call_id", ""),
                                             text=out_text, is_error=_is_error_output(out_text))]))
            continue

    if not sess.session_id:
        base = os.path.basename(path)
        sess.session_id = base
    return sess
