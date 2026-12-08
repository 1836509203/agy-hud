from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agy_hud.transcript import parse_transcript


class TestTranscript(unittest.TestCase):
    def _write_jsonl(self, path: Path, rows: list[dict]) -> None:
        path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")

    def test_running_and_completed_tools_plus_subagent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tpath = Path(tmp) / "transcript.jsonl"
            rows = [
                {"step_index": 0, "type": "USER_INPUT", "status": "DONE", "created_at": "2026-11-19T01:00:00Z"},
                {
                    "step_index": 1,
                    "type": "PLANNER_RESPONSE",
                    "status": "DONE",
                    "created_at": "2026-11-19T01:00:02Z",
                    "tool_calls": [
                        {"name": "read_file", "args": {"Path": '"/home/dev/app/main.py"'}},
                        {"name": "mcp__ctx7__query_docs", "args": {"query": '"statusLine"'}},
                        {
                            "name": "invoke_subagent",
                            "args": {"Role": '"Codebase Researcher"', "Model": '"flash"'},
                        },
                    ],
                },
                {"step_index": 2, "type": "GENERIC", "status": "DONE", "created_at": "2026-11-19T01:00:03Z", "content": "ok"},
                {"step_index": 3, "type": "GENERIC", "status": "DONE", "created_at": "2026-11-19T01:00:04Z", "content": "ok"},
                {
                    "step_index": 4,
                    "type": "GENERIC",
                    "status": "DONE",
                    "created_at": "2026-11-19T01:00:05Z",
                    "content": 'Created subagent: {"conversationId": "11111111-2222-3333-4444-555555555555"}',
                },
                {
                    "step_index": 5,
                    "type": "PLANNER_RESPONSE",
                    "status": "DONE",
                    "created_at": "2026-11-19T01:00:10Z",
                    "tool_calls": [
                        {"name": "run_command", "args": {"toolSummary": '"Run unit tests"'}},
                    ],
                },
            ]
            self._write_jsonl(tpath, rows)

            # Active tool_use: run_command is running, subagent is running
            summary = parse_transcript(
                {"transcript_path": str(tpath), "agent_state": "tool_use"},
                now_ts=1795050020.0,
            )
            self.assertEqual(summary.running_tools, [("run_command", "Run unit tests")])
            self.assertEqual(summary.completed_tools["read_file"], 1)
            self.assertEqual(summary.completed_tools["query_docs"], 1)
            self.assertEqual(summary.completed_tools["invoke_subagent"], 1)
            self.assertEqual(len(summary.agents), 1)
            self.assertEqual(summary.agents[0].role, "Codebase Researcher")
            self.assertEqual(summary.agents[0].model, "flash")
            self.assertEqual(summary.agents[0].status, "running")

            # Add subagent completion message + idle agent state
            rows.append(
                {
                    "step_index": 6,
                    "type": "SYSTEM_MESSAGE",
                    "status": "DONE",
                    "created_at": "2026-11-19T01:00:18Z",
                    "content": "[Message] sender=11111111-2222-3333-4444-555555555555 content=Done",
                }
            )
            self._write_jsonl(tpath, rows)

            summary2 = parse_transcript(
                {"transcript_path": str(tpath), "agent_state": "idle"},
                now_ts=1795050025.0,
            )
            self.assertEqual(summary2.running_tools, [])
            self.assertEqual(summary2.completed_tools["run_command"], 1)
            self.assertEqual(summary2.agents[0].status, "completed")

    def test_subagent_error_restart_kill_and_background_tool_alignment(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tpath = Path(tmp) / "transcript.jsonl"
            rows = [
                {"step_index": 0, "type": "USER_INPUT", "status": "DONE", "created_at": "2026-12-08T02:59:00Z"},
                {
                    "step_index": 1,
                    "type": "PLANNER_RESPONSE",
                    "status": "DONE",
                    "created_at": "2026-12-08T02:59:10Z",
                    "tool_calls": [
                        {"name": "run_command", "args": {"CommandLine": '"npm test"'}},
                        {"name": "invoke_subagent", "args": {"Role": '"Auditor A"'}},
                        {"name": "invoke_subagent", "args": {"Role": '"Auditor B"'}},
                        {"name": "invoke_subagent", "args": {"Role": '"Auditor C"'}},
                    ],
                },
                {
                    "step_index": 2,
                    "type": "GENERIC",
                    "status": "RUNNING",
                    "created_at": "2026-12-08T02:59:11Z",
                    "content": "Tool is running as a background task with task id: conv/task-1",
                },
                {
                    "step_index": 3,
                    "type": "GENERIC",
                    "status": "DONE",
                    "created_at": "2026-12-08T02:59:12Z",
                    "content": 'Created the following subagent:\n{"conversationId": "aaaaaaaa-1111-2222-3333-444444444444"}',
                },
                {
                    "step_index": 4,
                    "type": "GENERIC",
                    "status": "DONE",
                    "created_at": "2026-12-08T02:59:13Z",
                    "content": 'Created the following subagent:\n{"conversationId": "bbbbbbbb-1111-2222-3333-444444444444"}',
                },
                {
                    "step_index": 5,
                    "type": "GENERIC",
                    "status": "DONE",
                    "created_at": "2026-12-08T02:59:14Z",
                    "content": 'Created the following subagent:\n{"conversationId": "cccccccc-1111-2222-3333-444444444444"}',
                },
                {
                    "step_index": 6,
                    "type": "SYSTEM_MESSAGE",
                    "status": "DONE",
                    "created_at": "2026-12-08T03:02:29Z",
                    "content": (
                        '[Message] sender=system content=The subagent Auditor A (research) '
                        'with id "aaaaaaaa-1111-2222-3333-444444444444" encountered an error '
                        'and has either stopped or failed to start execution: RESOURCE_EXHAUSTED'
                    ),
                },
                {
                    "step_index": 7,
                    "type": "PLANNER_RESPONSE",
                    "status": "DONE",
                    "created_at": "2026-12-08T03:03:00Z",
                    "tool_calls": [
                        {
                            "name": "manage_subagents",
                            "args": {
                                "Action": '"kill"',
                                "ConversationIds": '["bbbbbbbb-1111-2222-3333-444444444444"]',
                            },
                        }
                    ],
                },
                {
                    "step_index": 8,
                    "type": "SYSTEM_MESSAGE",
                    "status": "DONE",
                    "created_at": "2026-12-08T03:05:00Z",
                    "content": "[Notice] All your subagents and background tasks have been stopped due to server restart.",
                },
            ]
            self._write_jsonl(tpath, rows)

            summary = parse_transcript(
                {"transcript_path": str(tpath), "agent_state": "idle"},
                now_ts=1796704000.0,
            )
            by_role = {a.role: a for a in summary.agents}
            self.assertEqual(by_role["Auditor A"].conversation_id, "aaaaaaaa-1111-2222-3333-444444444444")
            self.assertEqual(by_role["Auditor A"].status, "failed")
            self.assertEqual(by_role["Auditor B"].conversation_id, "bbbbbbbb-1111-2222-3333-444444444444")
            self.assertEqual(by_role["Auditor B"].status, "completed")
            self.assertEqual(by_role["Auditor C"].conversation_id, "cccccccc-1111-2222-3333-444444444444")
            self.assertEqual(by_role["Auditor C"].status, "failed")


if __name__ == "__main__":
    unittest.main()
