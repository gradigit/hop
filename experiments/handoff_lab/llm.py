"""Thin wrapper around headless `claude -p` for distillation + fidelity probes.

`claude -p --output-format json` emits a JSON ARRAY of events; the final
{"type":"result"} event carries .result (text) and .usage (token counts).
"""
from __future__ import annotations
import json, subprocess


def claude(prompt: str, model: str = "sonnet", system: str | None = None,
           timeout: int = 600, cwd: str = "/tmp") -> dict:
    """Run a one-shot headless Claude call. Returns {text, input_tokens, output_tokens, raw}.

    Runs in /tmp (no project CLAUDE.md) with MCP disabled to avoid network hangs.
    --bare is intentionally NOT used: it breaks subscription auth ("Not logged in").
    """
    cmd = ["claude", "-p", "--output-format", "json", "--model", model,
           "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
           "--permission-mode", "bypassPermissions"]
    if system:
        cmd += ["--append-system-prompt", system]
    proc = subprocess.run(cmd, input=prompt, capture_output=True, text=True,
                          timeout=timeout, cwd=cwd)
    out = proc.stdout.strip()
    if not out:
        return {"text": "", "input_tokens": 0, "output_tokens": 0,
                "error": proc.stderr[-500:] or "empty output", "raw": ""}
    try:
        data = json.loads(out)
    except json.JSONDecodeError:
        # some configs emit a single object instead of an array
        return {"text": out, "input_tokens": 0, "output_tokens": 0, "raw": out[:200]}
    events = data if isinstance(data, list) else [data]
    result = next((e for e in reversed(events) if e.get("type") == "result"), None)
    if result is None:
        result = events[-1]
    usage = result.get("usage", {}) or {}
    text = result.get("result") or result.get("text") or ""
    return {
        "text": text,
        "input_tokens": usage.get("input_tokens", 0) + usage.get("cache_read_input_tokens", 0)
                        + usage.get("cache_creation_input_tokens", 0),
        "uncached_input_tokens": usage.get("input_tokens", 0),
        "output_tokens": usage.get("output_tokens", 0),
        "is_error": result.get("is_error", False),
        "raw": "",
    }
