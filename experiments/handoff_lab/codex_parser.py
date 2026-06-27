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
from canonical import Session, Message, ToolCall, ToolResult, RateLimit


def _load_lines(path: str) -> list[dict]:
    raw: bytes
    if path.endswith(".zst"):
        try:
            import zstandard
            with open(path, "rb") as fh:
                raw = zstandard.ZstdDecompressor().stream_reader(fh).read()
        except Exception:
            return []
        text = raw.decode("utf-8", "replace")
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
                    prim = (rl.get("primary") or {})
                    sec = (rl.get("secondary") or {})
                    reached = (prim.get("used_percent", 0) or 0) >= 100 or \
                              (sec.get("used_percent", 0) or 0) >= 100
                    sess.rate_limit = RateLimit(
                        tool="codex",
                        kind="usage",
                        reached=bool(reached or sess.rate_limit and sess.rate_limit.reached),
                        resets_at=sec.get("resets_at") or prim.get("resets_at"),
                        primary_used_pct=prim.get("used_percent"),
                        secondary_used_pct=sec.get("used_percent"),
                        detail=f"plan={rl.get('plan_type')}")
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
                sess.messages.append(Message(
                    role="user", timestamp=ts,
                    tool_results=[ToolResult(tool_call_id=payload.get("call_id", ""),
                                             text=str(out_text))]))
            continue

    if not sess.session_id:
        base = os.path.basename(path)
        sess.session_id = base
    return sess


if __name__ == "__main__":
    import sys
    s = parse(sys.argv[1])
    print(f"tool={s.tool} id={str(s.session_id)[:8]} model={s.model}")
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
