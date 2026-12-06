import json
from hop import terminals, cli, discover


def test_herdr_build_and_detect(monkeypatch):
    h = terminals.REGISTRY["herdr"]
    argv = h.build("bash /tmp/x.sh", "/repo", "codex→claude", space="sp1")
    assert argv[1:3] == ["run", "--bg"] and "--no-parent" in argv
    assert argv[argv.index("--cwd") + 1] == "/repo"
    assert "herdr.space=sp1" in argv and "hop=codex-to-claude" in argv
    assert argv[-3:] == ["bash", "-lc", "bash /tmp/x.sh"]
    assert not any(a.startswith("herdr.tab=") for a in argv)   # no tab label → Herdr opens a new tab
    monkeypatch.setenv("HC_TERMINAL_ID", "t3")
    monkeypatch.setattr(type(h), "available", lambda self: True)
    assert terminals.detect().name == "herdr"


def test_herdr_spawn_without_space_fails_visibly(monkeypatch):
    h = terminals.REGISTRY["herdr"]
    monkeypatch.setattr(type(h), "_space", lambda self: None)
    res = h.spawn("bash /tmp/x.sh", "/repo")
    assert not res.ok and "cd /repo" in res.detail


def test_tool_shorthand(monkeypatch):
    seen = {}
    monkeypatch.setattr(cli, "cmd_switch", lambda a: seen.setdefault("t", a.target) and 0)
    cli.main(["claude", "--dry-run"])
    assert seen["t"] == "claude"


def test_codex_subagent_marked(tmp_path):
    p = tmp_path / "rollout.jsonl"
    p.write_text(json.dumps({"type": "session_meta", "payload": {
        "id": "abc", "cwd": "/r", "source": {"subagent": {"thread_spawn": {}}}}}) + "\n")
    _, _, meta = discover._peek_codex(str(p))
    assert meta.get("subagent") == "1"
