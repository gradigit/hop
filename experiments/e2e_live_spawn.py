"""E2E: hop builds a handoff -> spawns a REAL Ghostty tab -> a fresh headless Claude
receives the handoff and continues, writing its answer to a file we verify.

Proves the full delivery+continuation path end-to-end (not just recall).
"""
import os, sys, time, shlex
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "hop"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from hop.parsers import parse as parse_session
from hop import render, inject, terminals

SESSION = os.environ.get("HOP_E2E_SESSION")
CWD = os.environ.get("HOP_E2E_CWD")
PROOF = "/tmp/hop_e2e_proof.json"
HANDOFF = "/tmp/hop_e2e_handoff.md"

if not SESSION or not CWD:
    raise SystemExit("Set HOP_E2E_SESSION and HOP_E2E_CWD before running this live experiment.")

s = parse_session(SESSION, "claude")
used, artifact, tok = render.select_and_render(s, "full", budget=90000)
msg = inject.build_message(artifact, "claude")
open(HANDOFF, "w").write(msg)
print(f"handoff: strategy={used} tok={tok:,} bytes={len(msg):,}")

# fresh headless claude continuation task (recall + act): answer grounded ONLY in handoff
question = ("\\n\\nYou are continuing this session. Based ONLY on the handoff above, answer as JSON "
            "with keys: repo, open_pr_number, immediate_next_step, one_failed_approach_you_should_avoid.")
try:
    os.remove(PROOF)
except OSError:
    pass

# command run inside the spawned tab: real fresh claude -p, output to PROOF
inner = (
    f'claude -p "$(cat {shlex.quote(HANDOFF)}){question}" '
    f'--output-format json --model haiku --strict-mcp-config --mcp-config \'{{"mcpServers":{{}}}}\' '
    f'> {shlex.quote(PROOF)} 2>/tmp/hop_e2e_err.txt'
)
res = terminals.spawn(inner, cwd=CWD, title="hop-e2e", keep_open=False, stamp="e2e")
print(f"spawn ok={res.ok} adapter={res.adapter} detail={res.detail[:80]}")

# wait for the spawned fresh claude to answer
for i in range(60):
    if os.path.exists(PROOF) and os.path.getsize(PROOF) > 0:
        break
    time.sleep(2)
print(f"waited {i*2}s; proof exists={os.path.exists(PROOF)} size={os.path.getsize(PROOF) if os.path.exists(PROOF) else 0}")
