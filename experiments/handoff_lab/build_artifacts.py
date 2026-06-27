"""Produce per-session intermediate files + base token metrics for the benchmark.

For each test session we emit into _out/<label>/:
  full.md             — FULL strategy artifact (deterministic)
  distiller_input.txt — compact linear transcript for the LLM summarizer
  recent.md           — last-N turns verbatim (HYBRID will append after summary)
  state.json          — extracted structured state (files, goal, prompts)
  meta.json           — tool/id/cwd + sizes + tiktoken counts (full, original)
The LLM stages (summary, hybrid, probes, fidelity, judge) run in the workflow,
then assemble.py builds hybrid.md/summary.md and final metrics.
"""
from __future__ import annotations
import json, os, sys
import claude_parser, codex_parser, render, tokens

OUT = os.path.join(os.path.dirname(__file__), "_out")
RECENT_TURNS = 14


def load_sessions() -> list[tuple[str, str, str]]:
    """Read newline-delimited `tool,label,path` triples from the environment."""
    raw = os.environ.get("HOP_BENCHMARK_SESSIONS", "")
    if not raw.strip():
        raise SystemExit(
            "Set HOP_BENCHMARK_SESSIONS to newline-delimited tool,label,path triples."
        )

    sessions = []
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        tool, label, path = line.split(",", 2)
        sessions.append((tool.strip(), label.strip(), path.strip()))
    return sessions


def raw_original_text(tool: str, path: str) -> str:
    """Approximate the 'naive full replay' payload: the raw transcript text."""
    with open(path, "r", encoding="utf-8") as fh:
        return fh.read()


def main():
    os.makedirs(OUT, exist_ok=True)
    index = []
    for tool, label, path in load_sessions():
        sess = (claude_parser if tool == "claude" else codex_parser).parse(path)
        d = os.path.join(OUT, label)
        os.makedirs(d, exist_ok=True)

        full = render.render_full(sess)
        distiller_input = render.transcript_for_distiller(sess)
        msgs = render.clean_messages(sess)
        recent = "\n".join(render._render_msg_full(m) for m in msgs[-RECENT_TURNS:])
        state = render.extract_state(sess)

        with open(os.path.join(d, "full.md"), "w") as f: f.write(full)
        with open(os.path.join(d, "distiller_input.txt"), "w") as f: f.write(distiller_input)
        with open(os.path.join(d, "recent.md"), "w") as f: f.write(recent)
        with open(os.path.join(d, "state.json"), "w") as f: json.dump(state, f, indent=2)

        raw_orig = raw_original_text(tool, path)
        meta = {
            "tool": tool, "label": label, "path": path,
            "session_id": str(sess.session_id), "cwd": sess.cwd,
            "branch": sess.git_branch, "model": sess.model,
            "raw_lines": sess.raw_line_count, "messages": len(sess.messages),
            "user_turns": sess.user_turns, "tool_calls": sess.tool_call_count,
            "compactions": sess.compaction_count,
            "rate_limited": bool(sess.rate_limit and sess.rate_limit.reached),
            "tok_raw_original": tokens.count(raw_orig),
            "tok_full": tokens.count(full),
            "tok_distiller_input": tokens.count(distiller_input),
            "tok_recent": tokens.count(recent),
            "char_full": len(full), "char_raw_original": len(raw_orig),
            "recent_turns": RECENT_TURNS,
        }
        with open(os.path.join(d, "meta.json"), "w") as f: json.dump(meta, f, indent=2)
        index.append(meta)
        print(f"[{label}] {tool} msgs={len(sess.messages)} "
              f"tok_raw={meta['tok_raw_original']:,} tok_full={meta['tok_full']:,} "
              f"tok_distill_in={meta['tok_distiller_input']:,} tok_recent={meta['tok_recent']:,}")

    with open(os.path.join(OUT, "index.json"), "w") as f:
        json.dump(index, f, indent=2)
    print(f"\nWrote intermediates for {len(index)} sessions to {OUT}")


if __name__ == "__main__":
    main()
