import pytest


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch):
    """Keep the developer's live terminal/yolo env out of tests (e.g. HOP_YOLO=1 inside Herdr)."""
    for k in ("HOP_YOLO", "HC_TERMINAL_ID", "HOP_DISTILL_MODEL", "TMUX", "CMUX_WORKSPACE_ID",
              "CMUX_SURFACE_ID", "WEZTERM_PANE", "KITTY_WINDOW_ID"):
        monkeypatch.delenv(k, raising=False)
