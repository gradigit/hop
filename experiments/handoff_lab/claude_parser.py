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
from canonical import Session, Message, ToolCall, ToolResult, RateLimit

CONV_TYPES = {"user", "assistant", "system"}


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

    # reconstruct main line: pick the leaf (latest ts among records that are not
    # anyone's parent) and walk back. Fallback to file order if chain is broken.
    chain: list[dict]
    if by_uuid:
        parent_ids = {r.get("parentUuid") for r in ordered_with_uuid}
        leaves = [r for r in ordered_with_uuid if r.get("uuid") not in parent_ids]
        leaf = max(leaves, key=lambda r: r.get("timestamp") or "") if leaves else ordered_with_uuid[-1]
        seen = set()
        rev = []
        cur = leaf
        while cur is not None:
            uid = cur.get("uuid")
            if uid in seen:
                break
            seen.add(uid)
            rev.append(cur)
            cur = by_uuid.get(cur.get("parentUuid"))
        chain = list(reversed(rev))
        # if the chain dropped a lot, the file is multi-root; fall back to file order
        if len(chain) < 0.5 * len(ordered_with_uuid):
            chain = ordered_with_uuid
    else:
        chain = [r for r in records if r.get("type") in CONV_TYPES]

    for rec in chain:
        msg = _parse_record(rec)
        if msg and not msg.is_empty:
            sess.messages.append(msg)

    return sess


if __name__ == "__main__":
    import sys
    s = parse(sys.argv[1])
    print(f"tool={s.tool} id={s.session_id[:8]} model={s.model}")
    print(f"cwd={s.cwd} branch={s.git_branch} cli={s.cli_version}")
    print(f"raw_lines={s.raw_line_count} messages={len(s.messages)} "
          f"turns={s.turn_count} user_turns={s.user_turns} "
          f"tool_calls={s.tool_call_count} compactions={s.compaction_count}")
    print(f"char_size={s.char_size():,}")
    print(f"rate_limit={s.rate_limit}")
    print("--- first 3 + last 3 messages ---")
    for m in s.messages[:3] + s.messages[-3:]:
        prev = (m.text or m.thinking or (m.tool_calls[0].name if m.tool_calls else "") or
                (m.tool_results[0].text[:60] if m.tool_results else ""))[:90].replace("\n", " ")
        print(f"  [{m.role}] tc={len(m.tool_calls)} tr={len(m.tool_results)} :: {prev}")
