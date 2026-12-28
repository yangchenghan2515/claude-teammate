#!/usr/bin/env python3
# From claude-codex-teamwork by UIengF, licensed under Apache-2.0
# with the original author's permission (see NOTICE).
# SPDX-License-Identifier: Apache-2.0
"""Startup diagnostics for the teammate skill installation.

The checks are intentionally local and cheap: required files, writable runtime
directories, task-board parsing, Python syntax, and command availability.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import platform
import py_compile
import shutil
import subprocess
import sys
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable, Iterable, Sequence


Status = str


@dataclass
class CheckResult:
    name: str
    status: Status
    detail: str
    fix: str = ""


class StartupDiagnostics:
    def __init__(
        self,
        home: Path | None = None,
        board_path: Path | None = None,
        skip_commands: bool = False,
        command_lookup: Callable[[str], str | None] | None = None,
        command_runner: Callable[[Sequence[str]], subprocess.CompletedProcess[str]] | None = None,
    ) -> None:
        self.home = (home or Path.home()).expanduser()
        self.claude_dir = self.home / ".claude"
        self.codex_dir = self.home / ".codex"
        self.scripts_dir = self.claude_dir / "scripts"
        self.teammate_dir = self.claude_dir / "skills" / "teammate"
        self.codex_skill_dir = self.claude_dir / "skills" / "codex"
        self.codex_teammate_dir = self.codex_dir / "skills" / "codex-teammate"
        self.prompts_dir = self.claude_dir / "prompts"
        self.board_path = (
            board_path.expanduser()
            if board_path
            else self.teammate_dir / "workspace" / "task-board.md"
        )
        self.skip_commands = skip_commands
        self.command_lookup = command_lookup or shutil.which
        self.command_runner = command_runner or self._default_command_runner

    def _default_command_runner(self, cmd: Sequence[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=10)

    def run(self) -> list[CheckResult]:
        results: list[CheckResult] = []
        results.extend(self.check_required_paths())
        results.append(self.check_python_version())
        results.extend(self.check_python_files())
        results.append(self.check_task_board())
        results.extend(self.check_writable_paths())
        results.extend(self.check_commands())
        return results

    def _path_result(self, name: str, path: Path, kind: str, critical: bool = True) -> CheckResult:
        ok = path.is_dir() if kind == "directory" else path.is_file()
        if ok:
            return CheckResult(name, "pass", str(path))
        status = "fail" if critical else "warn"
        return CheckResult(
            name,
            status,
            f"missing {kind}: {path}",
            "Run the teammate installer or restore the missing file.",
        )

    def check_required_paths(self) -> list[CheckResult]:
        required: list[tuple[str, Path, str, bool]] = [
            ("claude config directory", self.claude_dir, "directory", True),
            ("codex config directory", self.codex_dir, "directory", False),
            ("workflow script", self.scripts_dir / "codex_workflow.py", "file", True),
            ("prompt composer", self.scripts_dir / "compose_prompt.py", "file", True),
            ("file lock helper", self.scripts_dir / "file_lock.py", "file", True),
            ("teammate skill", self.teammate_dir / "SKILL.md", "file", True),
            ("startup diagnostics script", Path(__file__).resolve(), "file", True),
            ("codex ask bridge", self.codex_skill_dir / "scripts" / "ask_codex.sh", "file", True),
            ("codex-side teammate skill", self.codex_teammate_dir / "SKILL.md", "file", False),
            ("task board", self.board_path, "file", True),
            ("handoff footer", self.prompts_dir / "_handoff-footer.md", "file", True),
            ("serial prompt", self.prompts_dir / "serial.md", "file", False),
            ("serial zh prompt", self.prompts_dir / "serial-zh.md", "file", False),
        ]
        return [self._path_result(name, path, kind, critical) for name, path, kind, critical in required]

    def check_python_version(self) -> CheckResult:
        version = sys.version_info
        detail = f"{version.major}.{version.minor}.{version.micro}"
        if (version.major, version.minor) >= (3, 12):
            return CheckResult("python version", "pass", detail)
        return CheckResult(
            "python version",
            "fail",
            detail,
            "Install Python 3.12+ and ensure this script runs with that interpreter.",
        )

    def check_python_files(self) -> list[CheckResult]:
        files = [
            self.scripts_dir / "codex_workflow.py",
            self.scripts_dir / "compose_prompt.py",
            self.teammate_dir / "scripts" / "preflight.py",
            self.teammate_dir / "scripts" / "sync_task_board.py",
            self.teammate_dir / "scripts" / "parallel_scheduler.py",
            self.teammate_dir / "scripts" / "arena.py",
            Path(__file__).resolve(),
        ]
        results: list[CheckResult] = []
        for path in files:
            if not path.exists():
                results.append(
                    CheckResult(
                        f"python syntax: {path.name}",
                        "fail",
                        f"missing file: {path}",
                        "Run the teammate installer or restore the missing file.",
                    )
                )
                continue
            try:
                py_compile.compile(str(path), doraise=True)
                results.append(CheckResult(f"python syntax: {path.name}", "pass", str(path)))
            except py_compile.PyCompileError as exc:
                results.append(
                    CheckResult(
                        f"python syntax: {path.name}",
                        "fail",
                        str(exc),
                        "Fix the syntax error before starting teammate workflows.",
                    )
                )
        return results

    def check_task_board(self) -> CheckResult:
        if not self.board_path.exists():
            return CheckResult(
                "task board parse",
                "fail",
                f"missing file: {self.board_path}",
                "Create the task board or rerun the teammate installer.",
            )

        sync_path = self.teammate_dir / "scripts" / "sync_task_board.py"
        try:
            if not sync_path.exists():
                raise FileNotFoundError(sync_path)
            spec = importlib.util.spec_from_file_location(
                "_teammate_startup_sync_task_board",
                sync_path,
            )
            if spec is None or spec.loader is None:
                raise ImportError(f"could not load module spec for {sync_path}")

            old_path = list(sys.path)
            if str(self.scripts_dir) not in sys.path:
                sys.path.insert(0, str(self.scripts_dir))
            if str(sync_path.parent) not in sys.path:
                sys.path.insert(0, str(sync_path.parent))
            module = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = module
            spec.loader.exec_module(module)
            read_task_board = module.read_task_board

            board = read_task_board(self.board_path)
            actor = board.next_actor.actor or "(none)"
            mode = board.mode or "(none)"
            detail = f"mode={mode}; next_actor={actor}; tasks={len(board.tasks)}"
            if actor not in {"", "Claude", "Codex"}:
                return CheckResult(
                    "task board parse",
                    "warn",
                    detail,
                    "Use set_next_actor() to normalize Next Actor to Claude or Codex.",
                )
            return CheckResult("task board parse", "pass", detail)
        except Exception as exc:
            return CheckResult(
                "task board parse",
                "fail",
                f"{type(exc).__name__}: {exc}",
                "Inspect task-board.md formatting and sync_task_board.py imports.",
            )
        finally:
            sys.modules.pop("_teammate_startup_sync_task_board", None)
            if "old_path" in locals():
                sys.path[:] = old_path

    def check_writable_paths(self) -> list[CheckResult]:
        paths = [
            ("teammate runtime writable", self.teammate_dir / ".runtime"),
            ("teammate workspace writable", self.teammate_dir / "workspace"),
        ]
        results: list[CheckResult] = []
        for name, path in paths:
            try:
                path.mkdir(parents=True, exist_ok=True)
                with tempfile.NamedTemporaryFile(
                    "w",
                    encoding="utf-8",
                    dir=path,
                    prefix=".startup-diagnostic-",
                    delete=False,
                ) as handle:
                    handle.write("ok\n")
                    temp_path = Path(handle.name)
                temp_path.unlink()
                results.append(CheckResult(name, "pass", str(path)))
            except Exception as exc:
                results.append(
                    CheckResult(
                        name,
                        "fail",
                        f"{type(exc).__name__}: {exc}",
                        "Fix directory permissions before starting teammate workflows.",
                    )
                )
        return results

    def check_commands(self) -> list[CheckResult]:
        if self.skip_commands:
            return [CheckResult("command checks", "warn", "skipped by --skip-commands")]

        checks: list[tuple[str, bool]] = [
            ("codex", True),
            ("jq", True),
        ]
        if platform.system() == "Windows":
            checks.append(("bash", True))

        return [self._check_command(command, critical) for command, critical in checks]

    def _check_command(self, command: str, critical: bool) -> CheckResult:
        resolved = self.command_lookup(command)
        if not resolved:
            if command == "bash" and os.environ.get("CODEX_BASH"):
                candidate = Path(os.environ["CODEX_BASH"])
                if candidate.is_file():
                    resolved = str(candidate)
            if not resolved:
                status = "fail" if critical else "warn"
                return CheckResult(
                    f"command: {command}",
                    status,
                    "not found in PATH",
                    f"Install {command} or add it to PATH.",
                )

        version_detail = resolved
        version_args = {
            "codex": [resolved, "--version"],
            "jq": [resolved, "--version"],
            "bash": [resolved, "--version"],
        }.get(command)
        if version_args:
            try:
                completed = self.command_runner(version_args)
                output = (completed.stdout or completed.stderr or "").strip().splitlines()
                suffix = f"; {output[0]}" if output else ""
                version_detail = f"{resolved}{suffix}"
                if completed.returncode != 0:
                    return CheckResult(
                        f"command: {command}",
                        "fail",
                        f"{version_detail}; exit={completed.returncode}",
                        f"Verify the {command} installation.",
                    )
            except Exception as exc:
                return CheckResult(
                    f"command: {command}",
                    "fail",
                    f"{resolved}; {type(exc).__name__}: {exc}",
                    f"Verify the {command} installation.",
                )
        return CheckResult(f"command: {command}", "pass", version_detail)


def summarize(results: Iterable[CheckResult]) -> dict[str, int]:
    counts = {"pass": 0, "warn": 0, "fail": 0}
    for result in results:
        counts[result.status] = counts.get(result.status, 0) + 1
    return counts


def render_text(results: list[CheckResult]) -> str:
    counts = summarize(results)
    lines = [
        "Teammate startup diagnostics",
        f"Summary: pass={counts.get('pass', 0)} warn={counts.get('warn', 0)} fail={counts.get('fail', 0)}",
        "",
    ]
    for result in results:
        marker = {"pass": "PASS", "warn": "WARN", "fail": "FAIL"}.get(result.status, result.status.upper())
        lines.append(f"[{marker}] {result.name}: {result.detail}")
        if result.fix:
            lines.append(f"       fix: {result.fix}")
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Diagnose teammate startup prerequisites.")
    parser.add_argument("--home", type=Path, default=Path.home(), help="Home directory to inspect.")
    parser.add_argument("--board", type=Path, default=None, help="Task board path override.")
    parser.add_argument("--json", action="store_true", help="Emit JSON instead of human-readable text.")
    parser.add_argument("--skip-commands", action="store_true", help="Skip PATH command checks.")
    parser.add_argument("--strict-warnings", action="store_true", help="Exit non-zero when warnings are present.")
    args = parser.parse_args(argv)

    diagnostics = StartupDiagnostics(
        home=args.home,
        board_path=args.board,
        skip_commands=args.skip_commands,
    )
    results = diagnostics.run()
    counts = summarize(results)

    if args.json:
        payload = {
            "ok": counts.get("fail", 0) == 0 and (not args.strict_warnings or counts.get("warn", 0) == 0),
            "summary": counts,
            "results": [asdict(result) for result in results],
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(render_text(results))

    if counts.get("fail", 0) > 0:
        return 1
    if args.strict_warnings and counts.get("warn", 0) > 0:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
