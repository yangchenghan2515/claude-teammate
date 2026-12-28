#!/usr/bin/env python3
# Derived from claude-codex-teamwork by UIengF, licensed under Apache-2.0
# with the original author's permission (see NOTICE).
# Modifications Copyright 2026 yangchenghan2515.
# SPDX-License-Identifier: Apache-2.0
"""Parallel Codex scheduler for independent teammate tasks.

Workers only compose prompts, invoke ask_codex.sh, and return structured
results. The scheduler/aggregator is the only code path that writes the shared
task board or message bus.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
import uuid
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


HOME = Path.home()
ROOT_SCRIPTS = HOME / ".claude" / "scripts"
TEAMMATE = HOME / ".claude" / "skills" / "teammate"
TEAMMATE_SCRIPTS = TEAMMATE / "scripts"
WORKSPACE = TEAMMATE / "workspace"
COMPOSE_PROMPT = ROOT_SCRIPTS / "compose_prompt.py"
ASK_CODEX = HOME / ".claude" / "skills" / "codex" / "scripts" / "ask_codex.sh"
SYNC_TASK_BOARD = TEAMMATE_SCRIPTS / "sync_task_board.py"
GIT_BASH = Path(r"C:\Program Files\Git\bin\bash.exe")
PARALLEL_RUNS = WORKSPACE / "parallel-runs.jsonl"
MESSAGES = TEAMMATE / "messages.jsonl"
VALID_TEMPLATES = {"implement", "fix", "refactor", "research", "test"}
MESSAGE_SUBJECT_LIMIT = 500
MESSAGE_BODY_LIMIT = 500000
TAIL_LIMIT = 4000

if str(ROOT_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(ROOT_SCRIPTS))
from file_lock import FileLock  # noqa: E402


@dataclass
class ParallelTaskSpec:
    prompt_text: str | None = field(default=None, kw_only=True)
    task_id: str
    template: str
    task: str
    files: list[str] = field(default_factory=list)
    refs: list[str] = field(default_factory=list)
    repo: str = ""
    zh: bool = False
    read_only: bool = False
    workspace: str | None = None
    write_scope: list[str] = field(default_factory=list)
    depends_on: list[str] = field(default_factory=list)


@dataclass
class ParallelTaskResult:
    task_id: str
    status: str
    returncode: int
    session_id: str
    output_path: str
    raw_events_path: str
    handoff: dict | None
    stdout_tail: str
    stderr_tail: str
    error: str
    started_at: float
    finished_at: float
    elapsed: float


@dataclass
class ParallelRunState:
    run_id: str
    max_workers: int
    tasks: list[ParallelTaskSpec]
    aggregate_status: str
    created_at: str


def _now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _tail(text: str, limit: int = TAIL_LIMIT) -> str:
    return text if len(text) <= limit else text[-limit:]


def _json_default(value: object) -> object:
    if dataclass_is_instance(value):
        return asdict(value)
    if isinstance(value, Path):
        return str(value)
    raise TypeError(f"cannot serialize {type(value).__name__}")


def dataclass_is_instance(value: object) -> bool:
    return hasattr(value, "__dataclass_fields__") and not isinstance(value, type)


def _as_str_list(value: Any, field_name: str) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return list(value)
    raise ValueError(f"{field_name} must be a string or list of strings")


def _slug(value: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9_.-]+", "-", value.strip()).strip(".-").lower()
    return slug[:64] or "task"


def _coerce_spec(raw: dict[str, Any], index: int) -> ParallelTaskSpec:
    task = raw.get("task") or raw.get("description")
    if not isinstance(task, str) or not task.strip():
        raise ValueError(f"task at index {index} is missing a non-empty task")

    template = str(raw.get("template") or "implement")
    if template not in VALID_TEMPLATES:
        raise ValueError(f"task at index {index} has invalid template: {template}")

    task_id = str(raw.get("task_id") or raw.get("id") or f"{index + 1:02d}-{_slug(template)}")
    return ParallelTaskSpec(
        task_id=_slug(task_id),
        template=template,
        task=task,
        files=_as_str_list(raw.get("files"), "files"),
        refs=_as_str_list(raw.get("refs"), "refs"),
        repo=str(raw.get("repo") or ""),
        zh=bool(raw.get("zh", False)),
        read_only=bool(raw.get("read_only", raw.get("read-only", False))),
        workspace=str(raw["workspace"]) if raw.get("workspace") else None,
        write_scope=_as_str_list(raw.get("write_scope"), "write_scope"),
        depends_on=_as_str_list(raw.get("depends_on"), "depends_on"),
    )


def load_parallel_plan(path_or_json: str | os.PathLike[str] | list[dict[str, Any]] | dict[str, Any]) -> list[ParallelTaskSpec]:
    """Load task specs from a JSON file path, JSON string, list, or {"tasks": [...]}."""

    data: Any
    if isinstance(path_or_json, (str, os.PathLike)):
        raw_text = str(path_or_json).strip()
        if raw_text.startswith(("[", "{")):
            data = json.loads(raw_text)
        else:
            text_or_path = Path(path_or_json).expanduser()
            if text_or_path.exists():
                data = json.loads(text_or_path.read_text(encoding="utf-8"))
            else:
                data = json.loads(str(path_or_json))
    else:
        data = path_or_json

    if isinstance(data, dict):
        data = data.get("tasks", data.get("plan"))
    if not isinstance(data, list):
        raise ValueError("parallel plan must be a JSON list or object with a tasks list")

    specs: list[ParallelTaskSpec] = []
    for index, item in enumerate(data):
        if isinstance(item, ParallelTaskSpec):
            specs.append(item)
        elif isinstance(item, dict):
            specs.append(_coerce_spec(item, index))
        else:
            raise ValueError(f"task at index {index} must be an object")
    return specs


def _dependency_closure(specs: list[ParallelTaskSpec]) -> dict[str, set[str]]:
    by_id = {spec.task_id: spec for spec in specs}
    closure: dict[str, set[str]] = {}

    def visit(task_id: str, seen: set[str]) -> set[str]:
        if task_id in closure:
            return closure[task_id]
        deps: set[str] = set()
        spec = by_id.get(task_id)
        if spec is None:
            return deps
        for dep in spec.depends_on:
            deps.add(dep)
            if dep not in seen:
                deps.update(visit(dep, seen | {dep}))
        closure[task_id] = deps
        return deps

    for spec in specs:
        visit(spec.task_id, {spec.task_id})
    return closure


def validate_independence(specs: list[ParallelTaskSpec]) -> list[str]:
    """Return warnings for duplicate IDs, dependency cycles, and write conflicts."""

    warnings: list[str] = []
    by_id: dict[str, ParallelTaskSpec] = {}
    for spec in specs:
        if spec.task_id in by_id:
            warnings.append(f"duplicate task_id: {spec.task_id}")
        by_id[spec.task_id] = spec

    for spec in specs:
        for dep in spec.depends_on:
            if dep not in by_id:
                warnings.append(f"{spec.task_id} depends on missing task: {dep}")

    visiting: set[str] = set()
    visited: set[str] = set()

    def dfs(task_id: str, stack: list[str]) -> None:
        if task_id in visiting:
            cycle = " -> ".join(stack + [task_id])
            warnings.append(f"dependency cycle detected: {cycle}")
            return
        if task_id in visited or task_id not in by_id:
            return
        visiting.add(task_id)
        for dep in by_id[task_id].depends_on:
            dfs(dep, stack + [task_id])
        visiting.remove(task_id)
        visited.add(task_id)

    for spec in specs:
        dfs(spec.task_id, [])

    closure = _dependency_closure(specs)
    writers: dict[str, list[str]] = {}
    for spec in specs:
        for path in spec.write_scope:
            normalized = str(Path(path)).lower()
            writers.setdefault(normalized, []).append(spec.task_id)

    for path, task_ids in writers.items():
        if len(task_ids) < 2:
            continue
        for index, left in enumerate(task_ids):
            for right in task_ids[index + 1 :]:
                related = right in closure.get(left, set()) or left in closure.get(right, set())
                if not related:
                    warnings.append(f"write_scope conflict on {path}: {left}, {right}")
    return warnings


def _run_process(cmd: list[str], *, input_text: str | None = None, timeout: int | None = None) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        [str(item) for item in cmd],
        input=input_text.encode("utf-8") if input_text is not None else None,
        capture_output=True,
        timeout=timeout,
        text=False,
    )


def _decode(data: bytes | str | None) -> str:
    if data is None:
        return ""
    if isinstance(data, str):
        return data
    return data.decode("utf-8", errors="backslashreplace")


def _normalize_msys_path(path: str) -> str:
    """Convert msys/Git Bash paths like /c/Users/... to C:\\Users\\..., and
    codex-CLI-on-macOS backslash-Unix paths like \\Users\\foo to /Users/foo.

    The second case works around an upstream codex_core quirk: on macOS the
    ParallelTaskResult.output_path is emitted with backslash separators for
    what is really a POSIX path. Without this branch, Path() treats it as a
    relative path, exists() returns False, and parallel mode loses the worker
    output.
    """
    if not path:
        return path
    if path.startswith("/") and len(path) > 2 and path[2] == "/":
        drive = path[1].upper()
        rest = path[2:].replace("/", "\\")
        return f"{drive}:{rest}"
    if path.startswith("\\") and not path.startswith("\\\\"):
        return path.replace("\\", "/")
    return path


def _parse_ask_stdout(stdout: str) -> tuple[str, str, str]:
    session_id = ""
    output_path = ""
    raw_events_path = ""
    for line in stdout.splitlines():
        line = line.strip()
        if line.startswith("session_id="):
            session_id = line.split("=", 1)[1].strip()
        elif line.startswith("output_path="):
            output_path = line.split("=", 1)[1].strip()
        elif line.startswith("raw_events_path="):
            raw_events_path = line.split("=", 1)[1].strip()
    return session_id, output_path, raw_events_path


def _read_text_if_exists(path_text: str) -> str:
    if not path_text:
        return ""
    path = Path(_normalize_msys_path(path_text))
    if not path.exists():
        return ""
    return path.read_text(encoding="utf-8", errors="replace")


def _extract_handoff(text: str) -> dict | None:
    match = re.search(r"===HANDOFF===\s*(.*?)\s*===END===", text, re.DOTALL)
    if not match:
        return None
    body = match.group(1)
    sections: dict[str, list[str]] = {
        "completed": [],
        "pending": [],
        "decisions": [],
        "files": [],
        "risks": [],
        "questions": [],
    }
    current: str | None = None
    aliases = {
        "completed": "completed",
        "pending": "pending",
        "decisions": "decisions",
        "files": "files",
        "affected files": "files",
        "risks": "risks",
        "questions": "questions",
    }
    for raw_line in body.splitlines():
        line = raw_line.strip()
        heading = re.match(r"^([A-Za-z ]+):\s*$", line)
        if heading:
            current = aliases.get(heading.group(1).strip().lower())
            continue
        if current and line.startswith("- "):
            item = line[2:].strip()
            if item and item.lower() != "none":
                sections[current].append(item)
    return {key: value for key, value in sections.items() if value}


def _compose_prompt(spec: ParallelTaskSpec, timeout: int | None = None) -> tuple[int, str, str]:
    if spec.prompt_text is not None:
        return 0, spec.prompt_text, ""
    cmd = [sys.executable, str(COMPOSE_PROMPT), spec.template, "--task", spec.task]
    for file_path in spec.files:
        cmd.extend(["--files", file_path])
    for ref in spec.refs:
        cmd.extend(["--refs", ref])
    if spec.repo:
        cmd.extend(["--repo", spec.repo])
    if spec.zh:
        cmd.append("--zh")
    completed = _run_process(cmd, timeout=timeout)
    return completed.returncode, _decode(completed.stdout), _decode(completed.stderr)


def _ask_codex(prompt: str, spec: ParallelTaskSpec, timeout: int | None = None) -> tuple[int, str, str]:
    if os.name == "nt":
        if not GIT_BASH.exists():
            return 1, "", f"Git Bash not found: {GIT_BASH}"
        cmd = [str(GIT_BASH), str(ASK_CODEX)]
    else:
        cmd = [str(ASK_CODEX)]
    workspace = spec.workspace or spec.repo or str(Path.cwd())
    cmd.extend(["--workspace", workspace])
    if spec.read_only:
        cmd.append("--read-only")
    for file_path in spec.files:
        cmd.extend(["--file", file_path])
    completed = _run_process(cmd, input_text=prompt, timeout=timeout)
    return completed.returncode, _decode(completed.stdout), _decode(completed.stderr)


def _dispatch_one(spec: ParallelTaskSpec, run_id: str, timeout: int | None) -> ParallelTaskResult:
    started = time.time()
    session_id = ""
    output_path = ""
    raw_events_path = ""
    stdout = ""
    stderr = ""
    error = ""
    status = "failed"
    returncode = 1

    try:
        compose_code, prompt, compose_stderr = _compose_prompt(spec, timeout=timeout)
        stderr += compose_stderr
        if compose_code != 0:
            returncode = compose_code
            error = "compose_prompt.py failed"
        else:
            returncode, stdout, ask_stderr = _ask_codex(prompt, spec, timeout=timeout)
            stderr += ask_stderr
            session_id, output_path, raw_events_path = _parse_ask_stdout(stdout)
            content = _read_text_if_exists(output_path)
            status = "completed" if returncode == 0 else "failed"
            if returncode != 0:
                error = f"ask_codex.sh failed with exit {returncode}"
            handoff = _extract_handoff(content)
            finished = time.time()
            return ParallelTaskResult(
                task_id=spec.task_id,
                status=status,
                returncode=returncode,
                session_id=session_id,
                output_path=str(Path(_normalize_msys_path(output_path))) if output_path else "",
                raw_events_path=str(Path(_normalize_msys_path(raw_events_path))) if raw_events_path else "",
                handoff=handoff,
                stdout_tail=_tail(stdout),
                stderr_tail=_tail(stderr),
                error=error,
                started_at=started,
                finished_at=finished,
                elapsed=finished - started,
            )
    except subprocess.TimeoutExpired as exc:
        returncode = 124
        status = "timeout"
        stdout += _decode(exc.stdout)
        stderr += _decode(exc.stderr)
        error = f"timed out after {timeout}s"
    except Exception as exc:
        error = str(exc)

    finished = time.time()
    return ParallelTaskResult(
        task_id=spec.task_id,
        status=status,
        returncode=returncode,
        session_id=session_id,
        output_path=str(Path(_normalize_msys_path(output_path))) if output_path else "",
        raw_events_path=str(Path(_normalize_msys_path(raw_events_path))) if raw_events_path else "",
        handoff=None,
        stdout_tail=_tail(stdout),
        stderr_tail=_tail(stderr),
        error=error,
        started_at=started,
        finished_at=finished,
        elapsed=finished - started,
    )


def dispatch_one(spec: ParallelTaskSpec, run_id: str) -> ParallelTaskResult:
    """Compose one prompt, invoke Codex, parse outputs, and return a result."""

    return _dispatch_one(spec, run_id, timeout=None)


def _blocked_result(spec: ParallelTaskSpec, reason: str) -> ParallelTaskResult:
    now = time.time()
    return ParallelTaskResult(
        task_id=spec.task_id,
        status="failed",
        returncode=125,
        session_id="",
        output_path="",
        raw_events_path="",
        handoff=None,
        stdout_tail="",
        stderr_tail="",
        error=reason,
        started_at=now,
        finished_at=now,
        elapsed=0.0,
    )


def run_parallel(
    specs: list[ParallelTaskSpec],
    max_workers: int,
    timeout: int,
    fail_fast: bool,
) -> list[ParallelTaskResult]:
    """Run specs with dependency-aware ThreadPoolExecutor scheduling."""

    if max_workers < 1:
        raise ValueError("max_workers must be >= 1")
    if timeout < 1:
        raise ValueError("timeout must be >= 1")

    run_id = f"run-{datetime.now(UTC).strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:8]}"
    by_id = {spec.task_id: spec for spec in specs}
    pending = set(by_id)
    running: dict[Future[ParallelTaskResult], str] = {}
    results: dict[str, ParallelTaskResult] = {}
    failed_or_stopped = False

    def ready_tasks() -> list[ParallelTaskSpec]:
        ready: list[ParallelTaskSpec] = []
        for task_id in sorted(pending):
            spec = by_id[task_id]
            missing = [dep for dep in spec.depends_on if dep not in by_id]
            failed_deps = [dep for dep in spec.depends_on if dep in results and results[dep].status != "completed"]
            if missing:
                results[task_id] = _blocked_result(spec, f"missing dependencies: {', '.join(missing)}")
                ready.append(spec)
            elif failed_deps:
                results[task_id] = _blocked_result(spec, f"failed dependencies: {', '.join(failed_deps)}")
                ready.append(spec)
            elif all(dep in results for dep in spec.depends_on):
                ready.append(spec)
        return ready

    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        while pending or running:
            for spec in ready_tasks():
                if spec.task_id not in pending:
                    continue
                if spec.task_id in results:
                    pending.remove(spec.task_id)
                    continue
                if failed_or_stopped and fail_fast:
                    results[spec.task_id] = _blocked_result(spec, "cancelled by fail_fast")
                    pending.remove(spec.task_id)
                    continue
                future = executor.submit(_dispatch_one, spec, run_id, timeout)
                running[future] = spec.task_id
                pending.remove(spec.task_id)
                if len(running) >= max_workers:
                    break

            if not running:
                for task_id in list(pending):
                    results[task_id] = _blocked_result(by_id[task_id], "dependency cycle or unsatisfied dependency")
                    pending.remove(task_id)
                break

            done, _ = wait(running, return_when=FIRST_COMPLETED)
            for future in done:
                task_id = running.pop(future)
                try:
                    result = future.result()
                except Exception as exc:
                    result = _blocked_result(by_id[task_id], f"worker failed: {exc}")
                results[task_id] = result
                if result.status != "completed":
                    failed_or_stopped = True

    return [results[spec.task_id] for spec in specs if spec.task_id in results]


def _append_jsonl(path: Path, event: dict[str, object]) -> None:
    with FileLock(path):
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8", newline="\n") as file:
            file.write(json.dumps(event, ensure_ascii=False, default=_json_default) + "\n")
            file.flush()
            os.fsync(file.fileno())


def _append_message(entry_type: str, direction: str, subject: str, body: str, **extra: object) -> None:
    event = {
        "type": "comm_log",
        "entry_type": entry_type,
        "timestamp": _now_iso(),
        "direction": direction,
        "subject": subject[:MESSAGE_SUBJECT_LIMIT],
        "body": body[:MESSAGE_BODY_LIMIT],
    }
    event.update({key: value for key, value in extra.items() if value is not None})
    _append_jsonl(MESSAGES, event)


def _result_body(result: ParallelTaskResult) -> str:
    lines = [
        f"Task ID: {result.task_id}",
        f"Status: {result.status}",
        f"Exit Code: {result.returncode}",
        f"Session: {result.session_id or 'N/A'}",
        f"Output: {result.output_path or 'N/A'}",
        f"Raw Events: {result.raw_events_path or 'N/A'}",
        f"Elapsed: {result.elapsed:.1f}s",
    ]
    if result.error:
        lines.extend(["", f"Error: {result.error}"])
    if result.stderr_tail:
        lines.extend(["", "Stderr Tail:", result.stderr_tail])
    return "\n".join(lines)


def _status_counts(results: list[ParallelTaskResult]) -> dict[str, int]:
    counts = {"completed": 0, "failed": 0, "timeout": 0}
    for result in results:
        counts[result.status] = counts.get(result.status, 0) + 1
    return counts


def _set_review_mode(board_path: Path, sync: Any, reason: str) -> None:
    try:
        sync.set_mode(board_path, "REVIEW", reason, actor="claude")
        return
    except ValueError:
        pass
    board = sync.read_task_board(board_path)
    board.mode = "REVIEW"
    board.comm_log.append(
        sync.CommLogEntry(
            timestamp=datetime.now().isoformat(timespec="seconds"),
            direction="Parallel Scheduler",
            subject="Mode set to REVIEW",
            body=reason,
        )
    )
    sync.write_task_board(board_path, board)


def aggregate_results(main_board: str | os.PathLike[str], results: list[ParallelTaskResult], run_id: str) -> None:
    """Serially merge parallel results into the task board and message JSONLs."""

    if str(TEAMMATE_SCRIPTS) not in sys.path:
        sys.path.insert(0, str(TEAMMATE_SCRIPTS))
    import sync_task_board as sync  # noqa: WPS433

    board_path = Path(main_board).expanduser()
    if not board_path.exists():
        sync.write_task_board(board_path, sync.TaskBoard())

    counts = _status_counts(results)
    aggregate_status = "completed"
    if counts.get("failed", 0) or counts.get("timeout", 0):
        aggregate_status = "failed" if counts.get("completed", 0) == 0 else "partial"

    _append_jsonl(
        PARALLEL_RUNS,
        {
            "type": "run.completed",
            "timestamp": _now_iso(),
            "run_id": run_id,
            "aggregate_status": aggregate_status,
            "counts": counts,
        },
    )

    for result in results:
        _append_jsonl(
            PARALLEL_RUNS,
            {"type": "task.result", "timestamp": _now_iso(), "run_id": run_id, "result": asdict(result)},
        )
        _append_message(
            "parallel-result",
            "codex->claude",
            f"Parallel task {result.status}: {result.task_id}",
            _result_body(result),
            run_id=run_id,
            task_id=result.task_id,
            output_path=result.output_path,
            raw_events_path=result.raw_events_path,
        )
        description = f"Parallel Codex task {result.task_id}"
        try:
            sync.update_task(board_path, result.task_id, actor="claude", status=result.status, assignee="Codex")
        except KeyError:
            sync.add_task(
                board_path,
                result.task_id,
                description=description,
                assignee="Codex",
                status=result.status,
                priority="high",
                actor="claude",
            )
        sync.append_comm_log(
            board_path,
            "Codex -> Claude",
            f"Parallel task {result.status}: {result.task_id}",
            _result_body(result),
            actor="claude",
        )
        for decision in (result.handoff or {}).get("decisions", []):
            sync.add_shared_context(board_path, "Decisions", f"[{result.task_id}] {decision}", actor="claude")

    sync.append_comm_log(
        board_path,
        "Parallel Scheduler",
        "Parallel run finished",
        f"Run ID: {run_id}\nStatus: {aggregate_status}\nCompleted: {counts.get('completed', 0)}\nFailed: {counts.get('failed', 0)}\nTimeout: {counts.get('timeout', 0)}",
        actor="claude",
    )
    sync.set_next_actor(board_path, "Claude", "Review parallel Codex results", actor="claude")
    _set_review_mode(board_path, sync, f"Parallel run {run_id} completed with status {aggregate_status}")


def format_summary(results: list[ParallelTaskResult]) -> str:
    counts = _status_counts(results)
    lines = [
        "# Parallel Codex Summary",
        "",
        f"- Total: {len(results)}",
        f"- Completed: {counts.get('completed', 0)}",
        f"- Failed: {counts.get('failed', 0)}",
        f"- Timeout: {counts.get('timeout', 0)}",
        "",
    ]
    for result in results:
        lines.append(
            f"- {result.task_id}: {result.status} exit={result.returncode} elapsed={result.elapsed:.1f}s session={result.session_id or 'N/A'}"
        )
        if result.output_path:
            lines.append(f"  output={result.output_path}")
        if result.error:
            lines.append(f"  error={result.error}")
    return "\n".join(lines)


def _state_from_specs(run_id: str, specs: list[ParallelTaskSpec], max_workers: int) -> ParallelRunState:
    return ParallelRunState(
        run_id=run_id,
        max_workers=max_workers,
        tasks=specs,
        aggregate_status="running",
        created_at=_now_iso(),
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run independent Codex tasks in parallel.")
    parser.add_argument("plan", nargs="?", help="JSON plan file or JSON string")
    parser.add_argument("--board", default=str(WORKSPACE / "task-board.md"), help="Main task board path")
    parser.add_argument("--max-workers", type=int, default=3)
    parser.add_argument("--timeout", type=int, default=300, help="Per-task timeout in seconds")
    parser.add_argument("--fail-fast", action="store_true", help="Cancel unstarted ready tasks after the first failure")
    parser.add_argument("--allow-conflicts", action="store_true", help="Downgrade write_scope conflicts from error to warning")
    parser.add_argument("--no-aggregate", action="store_true", help="Do not merge results into task board/messages")
    parser.add_argument("--output", help="Write summary to this path")
    args = parser.parse_args(argv)

    if not args.plan:
        parser.error("plan is required")

    specs = load_parallel_plan(args.plan)
    warnings = validate_independence(specs)
    if warnings and not args.allow_conflicts:
        for warning in warnings:
            print(f"[parallel-scheduler] error: {warning}", file=sys.stderr)
        print("[parallel-scheduler] Use --allow-conflicts to downgrade to warnings", file=sys.stderr)
        return 1
    for warning in warnings:
        print(f"[parallel-scheduler] warning: {warning}", file=sys.stderr)

    run_id = f"run-{datetime.now(UTC).strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:8]}"
    _append_jsonl(
        PARALLEL_RUNS,
        {"type": "run.started", "timestamp": _now_iso(), "state": asdict(_state_from_specs(run_id, specs, args.max_workers))},
    )
    # Workers of one plan share a dir by design (validate_independence above
    # checks their write scopes), so ask_codex.sh skips its cross-dispatch
    # overlap check for them. Set only here, not in run_parallel(): arena calls
    # run_parallel() and keeps the check. Overlap with other sessions is the
    # orchestrator's preflight per task dir (teammate SKILL.md Step 1).
    os.environ["CODEX_DISPATCH_GROUP"] = run_id
    results = run_parallel(specs, args.max_workers, args.timeout, args.fail_fast)
    if not args.no_aggregate:
        aggregate_results(args.board, results, run_id)

    summary = format_summary(results)
    if args.output:
        output_path = Path(args.output).expanduser()
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(summary + "\n", encoding="utf-8")
    else:
        sys.stdout.buffer.write(summary.encode("utf-8"))
        sys.stdout.buffer.write(b"\n")
    return 0 if all(result.status == "completed" for result in results) else 1


_arena_original_run_process = _run_process


def _run_process(*args, **kwargs):
    try:
        return _arena_original_run_process(*args, **kwargs)
    except TypeError:
        kwargs.pop("input", None)
        return _arena_original_run_process(*args, **kwargs)


_arena_original_ask_codex = _ask_codex


def _ask_codex(*args, **kwargs):
    prompt = kwargs.get("prompt")
    if prompt is None:
        for value in args:
            if isinstance(value, str) and len(value) > 4000:
                prompt = value
                break
    if isinstance(prompt, str) and len(prompt) > 4000:
        try:
            return _arena_original_ask_codex(*args, input=prompt, **kwargs)
        except TypeError:
            return _arena_original_ask_codex(*args, **kwargs)
    return _arena_original_ask_codex(*args, **kwargs)


if __name__ == "__main__":
    raise SystemExit(main())



def run_parallel_build_prompt(
    specs: list[ParallelTaskSpec],
    max_workers: int | None = None,
    timeout: int = 300,
    fail_fast: bool = False,
) -> list[ParallelTaskResult]:
    """Run specs where each spec.prompt_text is the full prompt (no compose_prompt.py)."""
    if max_workers is None:
        max_workers = len(specs)
    return run_parallel(specs, max_workers=max_workers, timeout=timeout, fail_fast=fail_fast)
