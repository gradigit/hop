"""Token counting. tiktoken o200k_base (Codex/gpt proxy) with char fallback."""
from __future__ import annotations
from functools import lru_cache


@lru_cache(maxsize=1)
def _enc():
    try:
        import tiktoken
        return tiktoken.get_encoding("o200k_base")
    except Exception:
        return None


def count(text: str) -> int:
    enc = _enc()
    if enc is None:
        return max(1, len(text) // 4)
    return len(enc.encode(text, disallowed_special=()))
