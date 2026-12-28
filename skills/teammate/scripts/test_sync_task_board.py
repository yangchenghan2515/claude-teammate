# From claude-codex-teamwork by UIengF, licensed under Apache-2.0
# with the original author's permission (see NOTICE).
# SPDX-License-Identifier: Apache-2.0
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from sync_task_board import (
    CommLogEntry,
    HandoffBlock,
    NextActor,
    Task,
    TaskBoard,
    add_shared_context,
    add_task,
    append_comm_log,
    get_protocol_state,
    read_task_board,
    set_current_step,
    set_mode,
    set_next_actor,
    set_protocol_field,
    update_task,
    write_task_board,
)


class SyncTaskBoardTests(unittest.TestCase):
    def make_board_path(self, temp_dir: tempfile.TemporaryDirectory[str]) -> Path:
        return Path(temp_dir.name) / "task-board.md"

    def test_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as temp_name:
            path = Path(temp_name) / "task-board.md"
            board = TaskBoard(
                version="1.0",
                mission="Ship the teammate task board.",
                tasks=[
                    Task(
                        id="T-001",
                        description="Implement parser and writer",
                        assignee="Codex",
                        status="In Progress",
                        priority="High",
                    )
                ],
                comm_log=[
                    CommLogEntry(
                        timestamp="2026-05-10T01:02:03",
                        direction="Claude -> Codex",
                        subject="Implementation",
                        body="Please build the board sync script.",
                        handoff=HandoffBlock(
                            completed=["Design reviewed"],
                            pending=["Implement tests"],
                            decisions=["Use Markdown as source of truth"],
                            affected_files=["sync_task_board.py"],
                            notes="Keep it standard library only.",
                        ),
                    )
                ],
                shared_context={
                    "Decisions": ["Use atomic writes"],
                    "Discoveries": ["Comm log is capped"],
                    "Conventions": ["Task IDs are stable"],
                },
                next_actor=NextActor(
                    actor="Codex",
                    reason="Implementation is pending",
                    last_updated="2026-05-10T01:02:03",
                ),
            )

            write_task_board(path, board)
            loaded = read_task_board(path)

            self.assertEqual(loaded.version, board.version)
            self.assertEqual(loaded.mission, board.mission)
            self.assertEqual(loaded.tasks, board.tasks)
            self.assertEqual(loaded.comm_log, board.comm_log)
            self.assertEqual(loaded.shared_context, board.shared_context)
            self.assertEqual(loaded.next_actor, board.next_actor)

    def test_append_comm_log(self) -> None:
        with tempfile.TemporaryDirectory() as temp_name:
            path = Path(temp_name) / "task-board.md"
            write_task_board(path, TaskBoard())

            append_comm_log(
                path,
                "Claude -> Codex",
                "Subject line",
                "Body text",
            )

            loaded = read_task_board(path)
            self.assertEqual(len(loaded.comm_log), 1)
            self.assertEqual(loaded.comm_log[0].direction, "Claude -> Codex")
            self.assertEqual(loaded.comm_log[0].subject, "Subject line")
            self.assertEqual(loaded.comm_log[0].body, "Body text")

    def test_comm_log_body_can_contain_unknown_markdown_heading(self) -> None:
        with tempfile.TemporaryDirectory() as temp_name:
            path = Path(temp_name) / "task-board.md"
            path.write_text(
                "\n".join(
                    [
                        "# Task Board",
                        "Version: 1.0",
                        "",
                        "## Mission",
                        "Keep parser stable.",
                        "",
                        "## Communication Log",
                        "### [2026-05-11T01:02:03] Claude -> Codex",
                        "**Subject:** Parser regression",
                        "",
                        "Body before heading.",
                        "## Nested Heading From Message",
                        "Body after heading.",
                        "",
                        "## Next Actor",
                        "- **Next:** Codex",
                        "- **Reason:** Continue",
                        "- **Last Updated:** 2026-05-11T01:02:04",
                        "",
                    ]
                ),
                encoding="utf-8",
            )

            loaded = read_task_board(path)

            self.assertEqual(len(loaded.comm_log), 1)
            self.assertIn("## Nested Heading From Message", loaded.comm_log[0].body)
            self.assertEqual(loaded.next_actor.actor, "Codex")

    def test_concurrent_jsonl_appends_preserve_all_messages(self) -> None:
        with tempfile.TemporaryDirectory() as temp_name:
            path = Path(temp_name) / "messages.jsonl"

            def write(index: int) -> None:
                append_comm_log(path, "codex->claude", f"subject-{index}", f"body-{index}")

            with ThreadPoolExecutor(max_workers=8) as executor:
                list(executor.map(write, range(40)))

            loaded = read_task_board(path)
            subjects = {entry.subject for entry in loaded.comm_log}
            self.assertEqual(len(loaded.comm_log), 40)
            self.assertEqual(subjects, {f"subject-{index}" for index in range(40)})

    def test_update_task(self) -> None:
        with tempfile.TemporaryDirectory() as temp_name:
            path = Path(temp_name) / "task-board.md"
            write_task_board(
                path,
                TaskBoard(
                    tasks=[
                        Task(
                            id="T-001",
                            description="Initial task",
                            assignee="Claude",
                            status="Pending",
                            priority="Medium",
                        )
                    ]
                ),
            )

            update_task(path, "T-001", assignee="Codex", status="Done")

            loaded = read_task_board(path)
            self.assertEqual(loaded.tasks[0].assignee, "Codex")
            self.assertEqual(loaded.tasks[0].status, "Done")

    def test_set_next_actor(self) -> None:
        with tempfile.TemporaryDirectory() as temp_name:
            path = Path(temp_name) / "task-board.md"
            write_task_board(path, TaskBoard())

            set_next_actor(path, "Claude", "Review implementation")

            loaded = read_task_board(path)
            self.assertEqual(loaded.next_actor.actor, "Claude")
            self.assertEqual(loaded.next_actor.reason, "Review implementation")
            self.assertTrue(loaded.next_actor.last_updated)
            projection = path.with_name("next-actor.json")
            self.assertTrue(projection.exists())
            self.assertIn('"next_actor": "Claude"', projection.read_text(encoding="utf-8"))

    def test_add_shared_context(self) -> None:
        with tempfile.TemporaryDirectory() as temp_name:
            path = Path(temp_name) / "task-board.md"
            write_task_board(path, TaskBoard())

            add_shared_context(path, "Decisions", "Prefer standard library")

            loaded = read_task_board(path)
            self.assertIn("Prefer standard library", loaded.shared_context["Decisions"])

    def test_protocol_state_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as temp_name:
            path = Path(temp_name) / "task-board.md"
            board = TaskBoard(
                mode="EXECUTE",
                current_step=3,
                step_owner="codex",
                frozen_plan_version="v1",
                acceptance_criteria=["Tests pass"],
                open_decisions=["Choose reviewer"],
                risks_blockers=["Parser drift"],
            )

            write_task_board(path, board)
            loaded = read_task_board(path)

            self.assertEqual(loaded.mode, "EXECUTE")
            self.assertEqual(loaded.current_step, 3)
            self.assertEqual(loaded.step_owner, "codex")
            self.assertEqual(loaded.frozen_plan_version, "v1")
            self.assertEqual(loaded.acceptance_criteria, ["Tests pass"])
            self.assertEqual(loaded.open_decisions, ["Choose reviewer"])
            self.assertEqual(loaded.risks_blockers, ["Parser drift"])

    def test_protocol_helpers(self) -> None:
        with tempfile.TemporaryDirectory() as temp_name:
            path = Path(temp_name) / "task-board.md"
            write_task_board(path, TaskBoard())

            set_mode(path, "EXECUTE", "Start implementation")
            set_current_step(path, 2, "codex")
            set_protocol_field(path, "acceptance_criteria", ["Run pytest"])

            state = get_protocol_state(path)
            self.assertEqual(state["mode"], "EXECUTE")
            self.assertEqual(state["current_step"], 2)
            self.assertEqual(state["step_owner"], "codex")
            self.assertEqual(state["acceptance_criteria"], ["Run pytest"])

            with self.assertRaises(ValueError):
                set_mode(path, "PLAN", "Cannot skip review from execute")

    def test_board_mutators_enforce_actor_ownership(self) -> None:
        with tempfile.TemporaryDirectory() as temp_name:
            path = Path(temp_name) / "task-board.md"
            write_task_board(
                path,
                TaskBoard(
                    mode="REVIEW",
                    tasks=[
                        Task(
                            id="T-001",
                            description="Review task",
                            assignee="Claude",
                            status="Pending",
                            priority="Medium",
                        )
                    ],
                ),
            )

            with self.assertRaises(PermissionError):
                append_comm_log(path, "Codex -> Claude", "Subject", "Body", actor="codex")
            with self.assertRaises(PermissionError):
                add_task(path, "T-002", actor="codex")
            with self.assertRaises(PermissionError):
                update_task(path, "T-001", actor="codex", status="Done")
            with self.assertRaises(PermissionError):
                set_next_actor(path, "Codex", "Not allowed", actor="codex")
            with self.assertRaises(PermissionError):
                add_shared_context(path, "Decisions", "Not allowed", actor="codex")
            with self.assertRaises(PermissionError):
                set_mode(path, "EXECUTE", "Not allowed", actor="codex")
            with self.assertRaises(PermissionError):
                set_current_step(path, 1, "codex", actor="codex")
            with self.assertRaises(PermissionError):
                set_protocol_field(path, "step_owner", "codex", actor="codex")


if __name__ == "__main__":
    unittest.main()
