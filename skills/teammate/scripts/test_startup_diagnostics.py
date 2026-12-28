# From claude-codex-teamwork by UIengF, licensed under Apache-2.0
# with the original author's permission (see NOTICE).
# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

import startup_diagnostics
from startup_diagnostics import StartupDiagnostics


class StartupDiagnosticsTests(unittest.TestCase):
    def make_install_tree(self, home: Path) -> None:
        claude = home / ".claude"
        codex = home / ".codex"
        scripts = claude / "scripts"
        teammate = claude / "skills" / "teammate"
        teammate_scripts = teammate / "scripts"
        prompts = claude / "prompts"

        for path in [
            scripts,
            teammate_scripts,
            teammate / "workspace",
            claude / "skills" / "codex" / "scripts",
            codex / "skills" / "codex-teammate",
            prompts,
        ]:
            path.mkdir(parents=True, exist_ok=True)

        for path in [
            scripts / "codex_workflow.py",
            scripts / "compose_prompt.py",
            scripts / "file_lock.py",
            teammate_scripts / "preflight.py",
            teammate_scripts / "parallel_scheduler.py",
            teammate_scripts / "arena.py",
        ]:
            path.write_text("VALUE = 1\n", encoding="utf-8")

        (teammate_scripts / "sync_task_board.py").write_text(
            "\n".join(
                [
                    "class NextActor:",
                    "    actor = 'Claude'",
                    "class Board:",
                    "    mode = 'PLAN'",
                    "    next_actor = NextActor()",
                    "    tasks = []",
                    "def read_task_board(path):",
                    "    return Board()",
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        (teammate / "SKILL.md").write_text("skill\n", encoding="utf-8")
        (claude / "skills" / "codex" / "scripts" / "ask_codex.sh").write_text(
            "#!/usr/bin/env bash\n", encoding="utf-8"
        )
        (codex / "skills" / "codex-teammate" / "SKILL.md").write_text("skill\n", encoding="utf-8")
        (teammate / "workspace" / "task-board.md").write_text("## Active Tasks\n", encoding="utf-8")
        for name in ["_handoff-footer.md", "serial.md", "serial-zh.md"]:
            (prompts / name).write_text("prompt\n", encoding="utf-8")

    def test_clean_install_tree_passes_without_command_checks(self) -> None:
        with tempfile.TemporaryDirectory() as temp_name:
            home = Path(temp_name)
            self.make_install_tree(home)

            results = StartupDiagnostics(home=home, skip_commands=True).run()
            summary = startup_diagnostics.summarize(results)

            self.assertEqual(summary["fail"], 0)
            self.assertEqual(summary["warn"], 1)
            self.assertTrue(any(result.name == "command checks" for result in results))

    def test_missing_required_file_fails(self) -> None:
        with tempfile.TemporaryDirectory() as temp_name:
            home = Path(temp_name)
            self.make_install_tree(home)
            (home / ".claude" / "scripts" / "codex_workflow.py").unlink()

            results = StartupDiagnostics(home=home, skip_commands=True).run()

            self.assertTrue(
                any(
                    result.name == "workflow script" and result.status == "fail"
                    for result in results
                )
            )

    def test_json_output_reports_summary(self) -> None:
        with tempfile.TemporaryDirectory() as temp_name:
            home = Path(temp_name)
            self.make_install_tree(home)
            output = io.StringIO()

            with redirect_stdout(output):
                rc = startup_diagnostics.main(["--home", str(home), "--skip-commands", "--json"])

            payload = json.loads(output.getvalue())
            self.assertEqual(rc, 0)
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["summary"]["fail"], 0)


if __name__ == "__main__":
    unittest.main()
