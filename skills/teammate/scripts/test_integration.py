# From claude-codex-teamwork by UIengF, licensed under Apache-2.0
# with the original author's permission (see NOTICE).
# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import io
import json
import tempfile
import unittest
import unittest.mock
from contextlib import redirect_stdout
from pathlib import Path

import consult_claude
from sync_task_board import HandoffBlock, append_comm_log, load_routing_history, read_task_board, record_event


class IntegrationTests(unittest.TestCase):
    def write_board(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            "\n".join(
                [
                    "## Mission",
                    "Coordinate a Codex to Claude consultation cycle.",
                    "",
                    "## Active Tasks",
                    "| ID | Description | Assignee | Status | Priority |",
                    "| --- | --- | --- | --- | --- |",
                    "| T-001 | Rewrite teammate tests | Codex | in_progress | High |",
                    "",
                    "## Shared Context",
                    "The board is backed by JSONL side files.",
                ]
            ),
            encoding="utf-8",
        )

    def test_codex_to_claude_consultation_cycle(self) -> None:
        with tempfile.TemporaryDirectory() as temp_name:
            board_path = Path(temp_name) / "workspace" / "task-board.md"
            messages_path = Path(temp_name) / "messages.jsonl"
            self.write_board(board_path)

            with redirect_stdout(io.StringIO()):
                request = consult_claude.consult(
                    mode="teammate-consult",
                    question="Please review the lightweight test rewrite approach.",
                    task_board_path=str(board_path),
                    handoff={
                        "completed": ["Replaced legacy DB assumptions"],
                        "pending": ["Claude review"],
                        "file_paths": ["test_integration.py"],
                    },
                )

            after_request = read_task_board(messages_path)
            self.assertIn("Please review the lightweight test rewrite approach.", request)
            self.assertEqual(len(after_request.comm_log), 1)
            self.assertEqual(after_request.comm_log[0].direction, "codex->claude")
            self.assertEqual(after_request.next_actor["actor"], "Claude")
            self.assertTrue((Path(temp_name) / "claude-inbox.md").exists())

            append_comm_log(
                messages_path,
                "claude->codex",
                "Consultation Response",
                "The JSONL cycle is sufficient; include routing history coverage.",
            )

            append_comm_log(
                messages_path,
                "handoff",
                "Handoff",
                "Codex can finish verification.",
                handoff=HandoffBlock(
                    completed=["Captured Claude response"],
                    pending=["Finalize tests"],
                    decisions=["Keep the integration cycle file-based"],
                    affected_files=["test_integration.py"],
                    notes="Codex can finish verification.",
                ),
            )

            final_board = read_task_board(messages_path)
            self.assertEqual(len(final_board.comm_log), 3)
            self.assertEqual(final_board.comm_log[1].direction, "claude->codex")
            self.assertEqual(final_board.comm_log[2].direction, "handoff")
            self.assertIsNotNone(final_board.comm_log[2].handoff)
            self.assertIn("Captured Claude response", final_board.comm_log[2].handoff.completed)

    def test_recorded_events_share_the_jsonl_board_file(self) -> None:
        with tempfile.TemporaryDirectory() as temp_name:
            messages_path = Path(temp_name) / "messages.jsonl"

            with unittest.mock.patch.dict(
                "os.environ",
                {"TEAMMATE_MESSAGES_PATH": str(messages_path)},
            ):
                record_event("codex", "task_updated", {"task_type": "testing", "status": "done"})

            append_comm_log(messages_path, "codex->claude", "Question", "Review test coverage.")

            history = load_routing_history(messages_path)
            board = read_task_board(messages_path)
            self.assertEqual(len(history), 1)
            self.assertEqual(history[0]["payload"]["task_type"], "testing")
            self.assertEqual(len(board.comm_log), 1)
            self.assertEqual(board.comm_log[0].subject, "Question")


if __name__ == "__main__":
    unittest.main()
