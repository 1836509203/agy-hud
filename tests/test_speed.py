"""Unit tests for token output speed estimation and HUD rendering."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from agy_hud.config import load_config
from agy_hud.render import render_hud
from agy_hud.speed import estimate_token_speed, format_token_speed
from agy_hud.transcript import TranscriptSummary
from agy_hud.width import strip_ansi


class TestTokenSpeed(unittest.TestCase):
    def test_format_token_speed(self) -> None:
        self.assertEqual(format_token_speed(None), "")
        self.assertEqual(format_token_speed(0.0), "")
        self.assertEqual(format_token_speed(6.44), "6.4 tok/s")
        self.assertEqual(format_token_speed(68.4), "68 tok/s")
        self.assertEqual(format_token_speed(1250.0), "1.2k tok/s")

    def test_burst_speed_excludes_idle_and_tool_time(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "speed.json"

            def payload(tokens: int, state: str) -> dict:
                return {
                    "conversation_id": "conv-1",
                    "agent_state": state,
                    "context_window": {"total_output_tokens": tokens},
                }

            # Initial idle poll -> no speed yet
            self.assertIsNone(estimate_token_speed(payload(1000, "idle"), now_ts=100.0, state_path=state_path))

            # User idle for 300s, then turn starts (thinking)
            self.assertIsNone(estimate_token_speed(payload(1000, "thinking"), now_ts=400.0, state_path=state_path))
            # Still thinking 2s later, no output tokens yet
            self.assertIsNone(estimate_token_speed(payload(1000, "thinking"), now_ts=402.0, state_path=state_path))
            # Turn finishes at 405s with +350 tokens -> 350 / 5.0 = 70 tok/s
            spd1 = estimate_token_speed(payload(1350, "tool_use"), now_ts=405.0, state_path=state_path)
            self.assertIsNotNone(spd1)
            self.assertAlmostEqual(spd1, 70.0, places=2)

            # Tool runs for 20s -> speed preserved, tool time excluded
            spd_tool = estimate_token_speed(payload(1350, "tool_use"), now_ts=425.0, state_path=state_path)
            self.assertAlmostEqual(spd_tool, 70.0, places=2)

            # Turn 2 starts at 426s, streams +100 tokens by 428s -> 50 tok/s
            self.assertAlmostEqual(
                estimate_token_speed(payload(1350, "working"), now_ts=426.0, state_path=state_path),
                70.0,
                places=2,
            )
            spd2 = estimate_token_speed(payload(1450, "streaming"), now_ts=428.0, state_path=state_path)
            self.assertAlmostEqual(spd2, 50.0, places=2)

            # Continues streaming +200 more by 430s (total +300 over 4s) -> 75 tok/s
            spd3 = estimate_token_speed(payload(1650, "idle"), now_ts=430.0, state_path=state_path)
            self.assertAlmostEqual(spd3, 75.0, places=2)

    def test_render_hud_shows_and_hides_token_speed(self) -> None:
        cfg = load_config(Path("/nonexistent"))
        cfg["language"] = "zh-Hans"
        data = {
            "cwd": "/tmp/demo",
            "model": {"id": "Gemini 4 Neon (High)", "display_name": "Gemini 4 Neon (High)"},
            "context_window": {
                "total_input_tokens": 200000,
                "total_output_tokens": 50000,
                "context_window_size": 1000000,
                "used_percentage": 25.0,
                "current_usage": {"input_tokens": 5000, "cache_read_input_tokens": 195000},
            },
            "quota": {
                "gemini-5h": {"remaining_fraction": 0.85, "reset_in_seconds": 3600},
                "gemini-weekly": {"remaining_fraction": 0.70, "reset_in_seconds": 86400},
            },
            "terminal_width": 150,
        }
        lines_on = [
            strip_ansi(ln)
            for ln in render_hud(
                data,
                cfg,
                transcript_summary=TranscriptSummary(),
                use_git_override=True,
                token_speed_override=68.4,
                use_speed_override=True,
            )
        ]
        self.assertTrue(any("68 tok/s" in ln for ln in lines_on), lines_on)

        cfg["display"]["showTokenSpeed"] = False
        lines_off = [
            strip_ansi(ln)
            for ln in render_hud(
                data,
                cfg,
                transcript_summary=TranscriptSummary(),
                use_git_override=True,
                token_speed_override=68.4,
                use_speed_override=True,
            )
        ]
        self.assertFalse(any("tok/s" in ln for ln in lines_off), lines_off)


if __name__ == "__main__":
    unittest.main()
