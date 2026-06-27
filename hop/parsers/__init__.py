"""Parser dispatch."""
from __future__ import annotations
from ..canonical import Session
from . import claude as _claude
from . import codex as _codex


def parse(path: str, tool: str) -> Session:
    if tool == "claude":
        return _claude.parse(path)
    if tool == "codex":
        return _codex.parse(path)
    raise ValueError(f"unknown tool: {tool}")


parse_claude = _claude.parse
parse_codex = _codex.parse
