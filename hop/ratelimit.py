"""Deterministic rate-limit / usage-exhaustion detection from on-disk session logs.

Lightweight tail-scanners (don't full-parse) for `hop list` + detection.
Markers verified in research/FINDINGS.md §2:
  Claude: synthetic assistant record isApiErrorMessage=true, apiErrorStatus=429
  Codex : event_msg type=error codex_error_info=usage_limit_exceeded  (hard cap)
          + every token_count carries rate_limits{primary,secondary:{used_percent,resets_at}}
"""
from __future__ import annotations
import json
from typing import Optional
from .canonical import RateLimit


def _read_lines(path: str, limit: int | None = None) -> list[str]:
    try:
        if path.endswith(".zst"):
            import subprocess
            out = subprocess.run(["zstd", "-dc", path], capture_output=True, text=True, timeout=30)
            lines = out.stdout.splitlines()
        else:
            with open(path, "r", encoding="utf-8", errors="replace") as fh:
                lines = fh.read().splitlines()
    except Exception:
        return []
    return lines[-limit:] if limit else lines


def reached_from_rate_limits(rl: dict) -> bool:
    """Is this Codex rate_limits snapshot exhausted? Handles BOTH schemas:
    - window-based plans: primary/secondary used_percent >= 100
    - credits-based plans (e.g. 'premium'): windows are null and credits depleted
    - explicit rate_limit_reached_type set
    """
    if not isinstance(rl, dict):
        return False
    if rl.get("rate_limit_reached_type"):
        return True
    has_window = False
    for w in ("primary", "secondary"):
        win = rl.get(w)
        if isinstance(win, dict):
            has_window = True
            if (win.get("used_percent") or 0) >= 100:
                return True
    cr = rl.get("credits")
    if isinstance(cr, dict) and not cr.get("unlimited") and cr.get("has_credits") is False:
        bal = str(cr.get("balance", "")).strip()
        # credits-based exhaustion only when there's no usable window signal
        if not has_window and bal in ("0", "0.0", ""):
            return True
    return False


def scan_claude(path: str, tail: int = 400) -> Optional[RateLimit]:
    for line in reversed(_read_lines(path, tail)):
        if '"isApiErrorMessage"' not in line:
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        if rec.get("isApiErrorMessage") and rec.get("apiErrorStatus") == 429:
            text = ""
            for b in ((rec.get("message") or {}).get("content") or []):
                if isinstance(b, dict) and b.get("type") == "text":
                    text += b.get("text", "")
            kind = "weekly" if "weekly" in text.lower() else (
                "session" if "session" in text.lower() else "unknown")
            return RateLimit(tool="claude", kind=kind, reached=True, detail=text)
    return None


def scan_codex(path: str, tail: int = 600) -> Optional[RateLimit]:
    lines = _read_lines(path, tail)
    rl: Optional[RateLimit] = None
    hard_cap = False
    hard_detail = ""
    # walk forward so the LAST token_count wins (most recent quota)
    for line in lines:
        if '"token_count"' in line and '"rate_limits"' in line:
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            r = (rec.get("payload") or {}).get("rate_limits")
            if isinstance(r, dict):
                prim = r.get("primary") or {}
                sec = r.get("secondary") or {}
                cr = r.get("credits") or {}
                detail = f"plan={r.get('plan_type') or r.get('limit_id')}"
                if cr.get("has_credits") is False and not cr.get("unlimited"):
                    detail += f" credits={cr.get('balance')}"
                rl = RateLimit(
                    tool="codex", kind="usage",
                    reached=reached_from_rate_limits(r),
                    resets_at=sec.get("resets_at") or prim.get("resets_at"),
                    primary_used_pct=prim.get("used_percent"),
                    secondary_used_pct=sec.get("used_percent"),
                    detail=detail)
        elif '"usage_limit_exceeded"' in line:
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if (rec.get("payload") or {}).get("codex_error_info") == "usage_limit_exceeded":
                hard_cap = True
                hard_detail = (rec.get("payload") or {}).get("message", "")
    if hard_cap:
        if rl is None:
            rl = RateLimit(tool="codex", kind="usage", reached=True, detail=hard_detail)
        else:
            rl.reached = True
            rl.detail = hard_detail or rl.detail
    return rl


def status(path: str, tool: str) -> Optional[RateLimit]:
    return scan_claude(path) if tool == "claude" else scan_codex(path)


def worst_pct(rl: Optional[RateLimit]) -> float:
    if rl is None:
        return 0.0
    return max(rl.primary_used_pct or 0.0, rl.secondary_used_pct or 0.0)
