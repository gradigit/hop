"""Deterministically assemble HYBRID + SUMMARY artifacts from LLM-produced
distillations (older_summary.txt, full_distill.txt) written by the workflow.

Usage: assemble.py <label>   (label must have meta.json in _out/<label>/)
"""
from __future__ import annotations
import json, os, sys
import claude_parser, codex_parser, render, tokens

OUT = os.path.join(os.path.dirname(__file__), "_out")


def main(label: str, suffix: str = ""):
    d = os.path.join(OUT, label)
    meta = json.load(open(os.path.join(d, "meta.json")))
    parser = claude_parser if meta["tool"] == "claude" else codex_parser
    sess = parser.parse(meta["path"])

    older_summary = open(os.path.join(d, f"older_summary{suffix}.txt")).read().strip()
    full_distill = open(os.path.join(d, f"full_distill{suffix}.txt")).read().strip()

    hybrid = render.render_hybrid(sess, older_summary, recent_turns=meta.get("recent_turns", 14))
    summary = render.render_summary(sess, full_distill)

    with open(os.path.join(d, f"hybrid{suffix}.md"), "w") as f: f.write(hybrid)
    with open(os.path.join(d, f"summary{suffix}.md"), "w") as f: f.write(summary)

    meta[f"tok_hybrid{suffix}"] = tokens.count(hybrid)
    meta[f"tok_summary{suffix}"] = tokens.count(summary)
    with open(os.path.join(d, "meta.json"), "w") as f: json.dump(meta, f, indent=2)
    print(f"[{label}{suffix}] assembled: tok_full={meta['tok_full']:,} "
          f"tok_hybrid{suffix}={meta[f'tok_hybrid{suffix}']:,} "
          f"tok_summary{suffix}={meta[f'tok_summary{suffix}']:,}")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else "")
