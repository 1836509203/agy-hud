"""Lightweight session-scoped token output speed estimator (tok/s)."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

from agy_hud.config import get_agy_cli_dir

ACTIVE_STATES = frozenset({"thinking", "working", "running", "streaming"})
MAX_TRACKED_SESSIONS = 32
MIN_DT_SECONDS = 0.05
MAX_BURST_SECONDS = 600.0
MAX_UNTRACKED_GAP_SECONDS = 60.0
MIN_VALID_TPS = 0.1
MAX_VALID_TPS = 5000.0


def get_speed_state_path() -> Path:
    env_path = os.environ.get("AGY_HUD_SPEED_STATE", "").strip()
    if env_path:
        return Path(env_path).expanduser()
    return get_agy_cli_dir() / ".agy-hud-speed.json"


def _load_state(path: Path) -> dict[str, dict[str, Any]]:
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            return {
                str(k): v
                for k, v in raw.items()
                if isinstance(v, dict)
            }
    except Exception:
        pass
    return {}


def _save_state(path: Path, state: dict[str, dict[str, Any]]) -> None:
    try:
        if len(state) > MAX_TRACKED_SESSIONS:
            ordered = sorted(
                state.items(),
                key=lambda item: float(item[1].get("last_ts") or 0.0),
                reverse=True,
            )
            state = dict(ordered[:MAX_TRACKED_SESSIONS])

        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=".agy-hud-speed.", suffix=".tmp", dir=str(path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(state, fh, separators=(",", ":"))
            os.replace(tmp_name, path)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
    except Exception:
        pass


def _extract_session_key(data: dict[str, Any]) -> str:
    return str(data.get("conversation_id") or data.get("session_id") or "").strip()


def _extract_output_tokens(data: dict[str, Any]) -> int:
    ctx = data.get("context_window")
    if not isinstance(ctx, dict):
        return 0
    val = ctx.get("total_output_tokens")
    if val is None:
        return 0
    try:
        return max(0, int(val))
    except (TypeError, ValueError):
        return 0


def estimate_token_speed(
    data: dict[str, Any],
    *,
    now_ts: float,
    state_path: Path | None = None,
) -> float | None:
    """Estimate output token speed (tok/s) from cross-refresh output token deltas.

    Tracks generation bursts when agent_state is active so idle and tool-execution
    intervals do not dilute the estimated throughput. Keeps the most recently
    measured speed visible after a turn completes.
    """
    session_key = _extract_session_key(data)
    if not session_key:
        return None

    total_out = _extract_output_tokens(data)
    raw_state = str(data.get("agent_state") or "").strip().lower()
    is_active = raw_state in ACTIVE_STATES

    path = state_path or get_speed_state_path()
    all_states = _load_state(path)
    prev = all_states.get(session_key)

    if not prev:
        all_states[session_key] = {
            "last_ts": now_ts,
            "last_tokens": total_out,
            "last_state": raw_state,
            "burst_start_ts": now_ts if is_active else 0.0,
            "burst_start_tokens": total_out,
            "last_speed": 0.0,
            "last_speed_ts": 0.0,
        }
        _save_state(path, all_states)
        return None

    last_ts = float(prev.get("last_ts") or 0.0)
    last_tokens = int(prev.get("last_tokens") or 0)
    last_state = str(prev.get("last_state") or "")
    burst_start_ts = float(prev.get("burst_start_ts") or 0.0)
    burst_start_tokens = int(prev.get("burst_start_tokens") or last_tokens)
    last_speed = float(prev.get("last_speed") or 0.0)
    last_speed_ts = float(prev.get("last_speed_ts") or 0.0)

    # Guard against clock jumps or duplicate immediate calls
    if now_ts < last_ts:
        last_ts = now_ts
        burst_start_ts = now_ts if is_active else 0.0
        burst_start_tokens = total_out
    elif now_ts - last_ts < 0.001 and total_out == last_tokens and raw_state == last_state:
        return last_speed if last_speed > 0.0 else None

    if total_out < last_tokens:
        # Session reset or counter drop
        burst_start_ts = now_ts if is_active else 0.0
        burst_start_tokens = total_out
        last_speed = 0.0
        last_speed_ts = 0.0
    elif total_out > last_tokens:
        measured: float | None = None
        if burst_start_ts > 0.0 and total_out > burst_start_tokens:
            dt = now_ts - burst_start_ts
            if MIN_DT_SECONDS <= dt <= MAX_BURST_SECONDS:
                measured = (total_out - burst_start_tokens) / dt
        if measured is None and last_ts > 0.0:
            dt = now_ts - last_ts
            if MIN_DT_SECONDS <= dt <= MAX_UNTRACKED_GAP_SECONDS:
                measured = (total_out - last_tokens) / dt
                if is_active and burst_start_ts <= 0.0:
                    burst_start_ts = last_ts
                    burst_start_tokens = last_tokens

        if measured is not None and MIN_VALID_TPS <= measured <= MAX_VALID_TPS:
            last_speed = measured
            last_speed_ts = now_ts

        if not is_active:
            # Turn finished on this poll; close burst so next turn starts fresh
            burst_start_ts = 0.0
            burst_start_tokens = total_out
        elif burst_start_ts <= 0.0:
            burst_start_ts = now_ts
            burst_start_tokens = total_out
    else:
        # total_out == last_tokens
        if is_active:
            if burst_start_ts <= 0.0 or (now_ts - burst_start_ts) > MAX_BURST_SECONDS:
                burst_start_ts = now_ts
                burst_start_tokens = total_out
        else:
            # Idle / tool_use: do not include non-generation time in next burst
            burst_start_ts = 0.0
            burst_start_tokens = total_out

    all_states[session_key] = {
        "last_ts": now_ts,
        "last_tokens": total_out,
        "last_state": raw_state,
        "burst_start_ts": burst_start_ts,
        "burst_start_tokens": burst_start_tokens,
        "last_speed": last_speed,
        "last_speed_ts": last_speed_ts,
    }
    _save_state(path, all_states)
    return last_speed if last_speed > 0.0 else None


def format_token_speed(speed: float | None) -> str:
    """Format token throughput cleanly (e.g. '6.4 tok/s', '68 tok/s', '1.2k tok/s')."""
    if speed is None or speed <= 0.0:
        return ""
    if speed < 10.0:
        return f"{speed:.1f} tok/s"
    if speed < 1000.0:
        return f"{int(round(speed))} tok/s"
    return f"{speed / 1000.0:.1f}k tok/s"
