"""Canonical intermediate representation (IR) for agent sessions.

Both Claude Code JSONL and Codex rollout JSONL parse into this neutral shape.
Renderers (full / hybrid / summary) consume the IR. This is the design probe
for the production tool's canonical-IR core.
"""
from __future__ import annotations
from dataclasses import dataclass, field
from typing import Any, Optional


@dataclass
class ToolCall:
    id: str
    name: str
    input: dict[str, Any]


@dataclass
class ToolResult:
    tool_call_id: str
    text: str
    is_error: bool = False
    truncated: bool = False


@dataclass
class Message:
    role: str                       # "user" | "assistant" | "system"
    text: str = ""                  # concatenated visible text blocks
    thinking: str = ""              # assistant reasoning (Claude thinking / Codex reasoning)
    tool_calls: list[ToolCall] = field(default_factory=list)
    tool_results: list[ToolResult] = field(default_factory=list)
    timestamp: Optional[str] = None
    meta: dict[str, Any] = field(default_factory=dict)   # is_compact_summary, synthetic, etc.

    @property
    def is_empty(self) -> bool:
        return not (self.text or self.thinking or self.tool_calls or self.tool_results)


@dataclass
class RateLimit:
    tool: str
    kind: str                       # "weekly" | "session" | "usage" | "unknown"
    reached: bool
    detail: str = ""
    resets_at: Optional[int] = None         # epoch seconds (Codex) when known
    primary_used_pct: Optional[float] = None
    secondary_used_pct: Optional[float] = None


@dataclass
class Session:
    tool: str                       # "claude" | "codex"
    session_id: str
    path: str
    cwd: str = ""
    git_branch: str = ""
    model: str = ""
    cli_version: str = ""
    messages: list[Message] = field(default_factory=list)
    compaction_count: int = 0
    rate_limit: Optional[RateLimit] = None
    raw_line_count: int = 0

    # ---- convenience metrics ----
    @property
    def turn_count(self) -> int:
        return sum(1 for m in self.messages if not m.is_empty)

    @property
    def user_turns(self) -> int:
        # user turns that carry actual prompts (not just tool results)
        return sum(1 for m in self.messages if m.role == "user" and m.text.strip())

    @property
    def tool_call_count(self) -> int:
        return sum(len(m.tool_calls) for m in self.messages)

    def char_size(self) -> int:
        total = 0
        for m in self.messages:
            total += len(m.text) + len(m.thinking)
            for tc in m.tool_calls:
                total += len(tc.name) + len(str(tc.input))
            for tr in m.tool_results:
                total += len(tr.text)
        return total
