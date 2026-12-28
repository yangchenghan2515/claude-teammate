# From claude-codex-teamwork by UIengF, licensed under Apache-2.0
# with the original author's permission (see NOTICE).
# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import io
import sys
import types
import unittest
from contextlib import redirect_stdout
from unittest import mock

import consult_claude


class Task:
    def __init__(self, id: str, description: str, assignee: str, status: str, priority: str):
        self.id = id
        self.description = description
        self.assignee = assignee
        self.status = status
        self.priority = priority


class Entry:
    def __init__(self, timestamp: str, direction: str, subject: str, body: str):
        self.timestamp = timestamp
        self.direction = direction
        self.subject = subject
        self.body = body


class Board:
    mission = "Ship teammate bridge"
    tasks = [
        Task("T1", "Implement consult channel", "Codex", "in_progress", "high"),
        Task("T2", "Closed task", "Claude", "done", "low"),
    ]
    shared_context = {
        "Decisions": ["Use standard library only"],
        "Discoveries": ["sync_task_board owns persistence"],
    }
    comm_log = [
        Entry("2026-05-10T00:00:00", "Claude -> Codex", "Handoff", "Please implement consult_claude.py"),
    ]


def make_sync_module() -> types.SimpleNamespace:
    return types.SimpleNamespace(
        read_task_board=mock.Mock(return_value=Board()),
        append_comm_log=mock.Mock(),
        set_next_actor=mock.Mock(),
    )


class ConsultClaudeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.sync_module = make_sync_module()
        self.module_patch = mock.patch.dict(sys.modules, {"sync_task_board": self.sync_module})
        self.module_patch.start()
        self.addCleanup(self.module_patch.stop)

    def test_consult_writes_comm_log_and_sets_next_actor(self) -> None:
        output = io.StringIO()
        with redirect_stdout(output):
            message = consult_claude.consult(
                mode="teammate-consult",
                question="How should we structure this?",
                task_board_path="board.md",
            )

        self.sync_module.read_task_board.assert_called_once_with("board.md")
        self.sync_module.append_comm_log.assert_called_once()
        args = self.sync_module.append_comm_log.call_args.args
        self.assertEqual(args[0], "board.md")
        self.assertEqual(args[1], "Codex -> Claude")
        self.assertIn("General Teammate Consultation", args[2])
        self.assertIn("How should we structure this?", args[3])
        self.sync_module.set_next_actor.assert_called_once_with(
            "board.md",
            "Claude",
            "Codex requested teammate-consult",
        )
        self.assertIn("**Mode:** `teammate-consult`", message)
        self.assertEqual(output.getvalue(), message)

    def test_modes_have_distinct_output_format(self) -> None:
        outputs = {}
        for mode in ("teammate-plan", "teammate-debug", "teammate-review", "teammate-research"):
            with self.subTest(mode=mode):
                with redirect_stdout(io.StringIO()):
                    outputs[mode] = consult_claude.consult(
                        mode=mode,
                        question="What should Claude do?",
                        task_board_path="board.md",
                        handoff={"errors": ["boom"], "file_paths": ["a.py"]},
                    )

        self.assertIn("Collaborative Planning", outputs["teammate-plan"])
        self.assertIn("Teammate Debugging", outputs["teammate-debug"])
        self.assertIn("Peer Code Review", outputs["teammate-review"])
        self.assertIn("Research Report", outputs["teammate-research"])
        self.assertIn("boom", outputs["teammate-debug"])
        self.assertIn("a.py", outputs["teammate-review"])

    def test_invalid_mode_raises_value_error(self) -> None:
        with self.assertRaises(ValueError):
            consult_claude.consult(mode="invalid", question="Question", task_board_path="board.md")


if __name__ == "__main__":
    unittest.main()
