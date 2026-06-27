"""Parse a Claude Code session .jsonl into the canonical IR.

Schema verified against real files (research/FINDINGS.md §1):
- Conversation nodes: type user/assistant, threaded by uuid/parentUuid.
- Order by the parentUuid chain (timestamps are non-monotonic). We reconstruct
  the *main line to the final state*: take the conversation leaf with the latest
  timestamp, walk parentUuid back to a root, reverse.
- assistant.message.content[]: text / tool_use / thinking
- user.message.content: string OR array of tool_result / image / text / document
- compaction: system subtype=compact_boundary, followed by user isCompactSummary
- rate limit: assistant record with isApiErrorMessage=true, apiErrorStatus=429
"""
from __future__ import annotations
import json
from typing import Any, Optional
from ..canonical import Session, Message, ToolCall, ToolResult, RateLimit

# Indexed for chain reconstruction. `attachment` is included so it keeps parentUuid
# chains connected (else real messages parented to attachments become false roots);
# most attachment subtypes are harness noise and render to nothing — but a few carry
# real user content (file/queued_command/edited_text_file) that we recover.
CONV_TYPES = {"user", "assistant", "system", "attachment"}

# attachment subtypes that carry real conversation content (everything else = harness noise)
_CONTENT_ATTACHMENTS = {"file", "queued_command", "edited_text_file", "nested_memory"}


def _load_lines(path: str) -> list[dict]:
    out = []
    with open(path, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return out


def _flatten_tool_result_content(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for b in content:
            if not isinstance(b, dict):
                parts.append(str(b))
                continue
            t = b.get("type")
            if t == "text":
                parts.append(b.get("text", ""))
            elif t == "image":
                parts.append("[image]")
            elif t == "tool_reference":
                parts.append(f"[tool_reference {b.get('name','')}]")
            else:
                parts.append(json.dumps(b)[:200])
        return "\n".join(parts)
    return str(content)


def _parse_record(rec: dict) -> Optional[Message]:
    """Convert one user/assistant/system record into a canonical Message."""
    rtype = rec.get("type")
    ts = rec.get("timestamp")

    if rtype == "system":
        # only compaction boundary is interesting as a marker
        if rec.get("subtype") == "compact_boundary":
            return Message(role="system", text="[--- context compacted here ---]",
                           timestamp=ts, meta={"compact_boundary": True})
        return None

    if rtype == "attachment":
        a = rec.get("attachment") or {}
        at = a.get("type")
        if at not in _CONTENT_ATTACHMENTS:
            return None   # harness noise (hook_success, listings, reminders, …)
        # These fields are usually strings, but a queued_command whose message included an
        # image/structured content stores `prompt` as a content-block LIST (and file/snippet
        # can too). Flatten through the same helper (images → [image]) so Message.text is
        # ALWAYS a str — a raw list here crashes the noise filter downstream.
        if at == "file":
            return Message(role="user", timestamp=ts,
                           text=f"[attached file {a.get('filename') or a.get('displayPath','')}]\n{_flatten_tool_result_content(a.get('content',''))}")
        if at == "queued_command":
            return Message(role="user", text=_flatten_tool_result_content(a.get("prompt", "")), timestamp=ts)
        if at == "edited_text_file":
            return Message(role="user", timestamp=ts,
                           text=f"[edited {a.get('filename','')}]\n{_flatten_tool_result_content(a.get('snippet',''))}")
        if at == "nested_memory":
            return Message(role="system", timestamp=ts,
                           text=f"[project memory {a.get('path') or a.get('displayPath','')}]\n{_flatten_tool_result_content(a.get('content',''))}")
        return None

    msg = rec.get("message") or {}
    role = msg.get("role") or rtype

    # rate-limit synthetic record
    if rec.get("isApiErrorMessage") and rec.get("apiErrorStatus") == 429:
        text = ""
        for b in (msg.get("content") or []):
            if isinstance(b, dict) and b.get("type") == "text":
                text += b.get("text", "")
        return Message(role="assistant", text=text, timestamp=ts,
                       meta={"rate_limit_marker": True})

    content = msg.get("content")
    out = Message(role=role, timestamp=ts)

    if rec.get("isCompactSummary"):
        out.meta["compact_summary"] = True

    if isinstance(content, str):
        out.text = content
        return out

    if isinstance(content, list):
        texts, thinks = [], []
        for b in content:
            if not isinstance(b, dict):
                continue
            bt = b.get("type")
            if bt == "text":
                texts.append(b.get("text", ""))
            elif bt == "thinking":
                thinks.append(b.get("thinking", ""))
            elif bt == "tool_use":
                out.tool_calls.append(ToolCall(
                    id=b.get("id", ""), name=b.get("name", ""), input=b.get("input", {})))
            elif bt == "tool_result":
                tr_text = _flatten_tool_result_content(b.get("content", ""))
                truncated = False
                tur = rec.get("toolUseResult")
                if isinstance(tur, dict):
                    truncated = bool(tur.get("truncated"))
                out.tool_results.append(ToolResult(
                    tool_call_id=b.get("tool_use_id", ""), text=tr_text,
                    is_error=bool(b.get("is_error")), truncated=truncated))
            elif bt == "image":
                texts.append("[image]")
            elif bt == "document":
                texts.append("[document]")
        out.text = "\n".join(t for t in texts if t)
        out.thinking = "\n".join(t for t in thinks if t)
        return out

    return out


def parse(path: str) -> Session:
    records = _load_lines(path)
    sess = Session(tool="claude", session_id="", path=path, raw_line_count=len(records))

    # metadata from the first conversation record that has it
    for rec in records:
        if rec.get("type") in CONV_TYPES:
            sess.session_id = sess.session_id or rec.get("sessionId", "")
            sess.cwd = sess.cwd or rec.get("cwd", "")
            sess.git_branch = sess.git_branch or rec.get("gitBranch", "")
            sess.cli_version = sess.cli_version or rec.get("version", "")
            m = rec.get("message") or {}
            if not sess.model and m.get("model") and m.get("model") != "<synthetic>":
                sess.model = m.get("model", "")
    if not sess.session_id:
        # fall back to filename stem
        import os
        sess.session_id = os.path.basename(path).rsplit(".", 1)[0]

    # index conversation nodes by uuid; collect rate-limit + compaction signals
    by_uuid: dict[str, dict] = {}
    ordered_with_uuid: list[dict] = []
    for rec in records:
        if rec.get("type") not in CONV_TYPES:
            continue
        uid = rec.get("uuid")
        if uid:
            by_uuid[uid] = rec
            ordered_with_uuid.append(rec)
        # rate limit
        if rec.get("isApiErrorMessage") and rec.get("apiErrorStatus") == 429:
            text = ""
            for b in ((rec.get("message") or {}).get("content") or []):
                if isinstance(b, dict) and b.get("type") == "text":
                    text += b.get("text", "")
            kind = "weekly" if "weekly" in text.lower() else (
                "session" if "session" in text.lower() else "unknown")
            sess.rate_limit = RateLimit(tool="claude", kind=kind, reached=True, detail=text)
        if rec.get("type") == "system" and rec.get("subtype") == "compact_boundary":
            sess.compaction_count += 1

    # Reconstruct the conversation chronologically. Design choice for a HANDOFF tool:
    # be MAXIMALLY LOSSLESS. We keep every conversation record (dedup by uuid) and order
    # by timestamp. We deliberately do NOT prune "abandoned"/rewound fork branches —
    # for a handoff those are valuable "what was already tried" context (failed
    # approaches), and heuristic pruning risks dropping real content. Session size is
    # handled downstream by the budget selector, not by silently discarding history.
    # Sub-agent sidechains live in separate files (FINDINGS §1) and are excluded by design;
    # any inline isSidechain record is also skipped here.
    #
    # Order = FILE ORDER (the true append sequence), NOT timestamp: timestamps are
    # non-monotonic for some records (async writes), so sorting by them would misorder
    # the narrative. File order is how the session actually progressed.
    seen_uuid: set = set()
    conv: list[dict] = []
    for r in ordered_with_uuid:   # ordered_with_uuid preserves file order
        if r.get("isSidechain"):
            continue
        u = r.get("uuid")
        if u in seen_uuid:
            continue
        seen_uuid.add(u)
        conv.append(r)
    chain = conv if conv else [r for r in records if r.get("type") in CONV_TYPES]

    for rec in chain:
        msg = _parse_record(rec)
        if msg and not msg.is_empty:
            sess.messages.append(msg)

    return sess
