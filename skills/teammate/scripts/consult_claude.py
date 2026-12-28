# From claude-codex-teamwork by UIengF, licensed under Apache-2.0
# with the original author's permission (see NOTICE).
# SPDX-License-Identifier: Apache-2.0
"""Codex -> Claude consultation channel for teammate task boards."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Any, Iterable

SCRIPTS_DIR = Path.home() / ".claude" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))
from file_lock import FileLock


VALID_MODES = {
    "teammate-consult",
    "teammate-plan",
    "teammate-debug",
    "teammate-review",
    "teammate-research",
}

MODE_TITLES = {
    "teammate-consult": "General Teammate Consultation",
    "teammate-plan": "Collaborative Planning",
    "teammate-debug": "Teammate Debugging",
    "teammate-review": "Peer Code Review",
    "teammate-research": "Research Report",
}

MODE_INSTRUCTIONS = {
    "teammate-consult": "Please respond as a teammate with concise analysis, tradeoffs, and a recommended next step.",
    "teammate-plan": "Please help refine the plan, identify sequencing risks, and call out missing constraints.",
    "teammate-debug": "Please focus on likely causes, concrete checks, and the smallest useful fix path.",
    "teammate-review": "Please review for bugs, regressions, missing tests, and maintainability risks.",
    "teammate-research": "Please summarize findings, confidence, sources or evidence, and recommended follow-up.",
}


def _load_sync_task_board() -> Any:
    scripts_dir = os.environ.get("TEAMMATE_SCRIPTS_DIR")
    if scripts_dir:
        resolved = str(Path(scripts_dir).expanduser())
        if resolved not in sys.path:
            sys.path.insert(0, resolved)
    import sync_task_board  # type: ignore[import-not-found]

    return sync_task_board


def _render_bullets(items: Iterable[str], empty: str = "None") -> str:
    values = [str(item).strip() for item in items if str(item).strip()]
    if not values:
        return f"- {empty}"
    return "\n".join(f"- {item}" for item in values)


def _active_tasks(board: Any) -> list[Any]:
    tasks = getattr(board, "tasks", [])
    return [
        task
        for task in tasks
        if getattr(task, "status", "").strip().lower() not in {"done", "completed", "closed"}
    ]


def _summarize_tasks(tasks: Iterable[Any]) -> list[str]:
    summary: list[str] = []
    for task in tasks:
        task_id = getattr(task, "id", "")
        description = getattr(task, "description", "")
        assignee = getattr(task, "assignee", "")
        status = getattr(task, "status", "")
        priority = getattr(task, "priority", "")
        parts = [str(part) for part in (task_id, description) if str(part).strip()]
        label = ": ".join(parts) if parts else "Unnamed task"
        details = ", ".join(
            str(part)
            for part in (
                f"assignee={assignee}" if assignee else "",
                f"status={status}" if status else "",
                f"priority={priority}" if priority else "",
            )
            if part
        )
        summary.append(f"{label} ({details})" if details else label)
    return summary


def _summarize_shared_context(shared_context: dict[str, list[str]]) -> list[str]:
    lines: list[str] = []
    for category, items in shared_context.items():
        clean_items = [item for item in items if str(item).strip()]
        if clean_items:
            lines.append(f"{category}: " + "; ".join(str(item) for item in clean_items))
    return lines


def _summarize_comm_log(entries: Iterable[Any], limit: int = 5) -> list[str]:
    recent = list(entries)[-limit:]
    lines: list[str] = []
    for entry in recent:
        timestamp = getattr(entry, "timestamp", "")
        direction = getattr(entry, "direction", "")
        subject = getattr(entry, "subject", "")
        body = " ".join(str(getattr(entry, "body", "")).split())
        if len(body) > 180:
            body = body[:177] + "..."
        prefix = " | ".join(part for part in (timestamp, direction, subject) if part)
        lines.append(f"{prefix}: {body}" if body else prefix)
    return lines


def _handoff_lines(handoff: dict[str, Any] | None) -> list[str]:
    if not handoff:
        return []
    lines = ["## Additional Context"]
    for key in ("completed", "pending", "decisions", "affected_files", "file_paths", "errors", "notes"):
        if key not in handoff:
            continue
        value = handoff[key]
        title = key.replace("_", " ").title()
        if isinstance(value, (list, tuple, set)):
            lines.extend([f"### {title}", _render_bullets(str(item) for item in value)])
        elif isinstance(value, dict):
            lines.append(f"### {title}")
            lines.extend(f"- {sub_key}: {sub_value}" for sub_key, sub_value in value.items())
        elif str(value).strip():
            lines.extend([f"### {title}", str(value).strip()])
    return lines


def _format_message(mode: str, question: str, board: Any, handoff: dict[str, Any] | None) -> str:
    active_tasks = _active_tasks(board)
    shared_context = getattr(board, "shared_context", {}) or {}
    comm_log = getattr(board, "comm_log", []) or []

    lines = [
        f"# Codex -> Claude: {MODE_TITLES[mode]}",
        "",
        f"**Mode:** `{mode}`",
        f"**Instruction:** {MODE_INSTRUCTIONS[mode]}",
        "",
        "## Board Context Summary",
        "### Mission",
        str(getattr(board, "mission", "")).strip() or "None",
        "",
        "### Active Tasks",
        _render_bullets(_summarize_tasks(active_tasks)),
        "",
        "### Shared Context",
        _render_bullets(_summarize_shared_context(shared_context)),
        "",
        "### Recent Comm Log",
        _render_bullets(_summarize_comm_log(comm_log)),
        "",
        "## Question / Request",
        question.strip(),
    ]

    extra = _handoff_lines(handoff)
    if extra:
        lines.extend(["", *extra])

    lines.extend(["", "## Requested Claude Response", MODE_INSTRUCTIONS[mode]])
    return "\n".join(lines).rstrip() + "\n"


def _comm_log_body(mode: str, question: str, handoff: dict[str, Any] | None) -> str:
    body = [f"Mode: {mode}", "", "Question:", question.strip()]
    if handoff:
        body.extend(["", "Additional context:"])
        for key, value in handoff.items():
            body.append(f"- {key}: {value}")
    return "\n".join(body)


def consult(
    mode: str = "teammate-consult",
    question: str = "",
    task_board_path: str = "",
    handoff: dict[str, Any] | None = None,
) -> str:
    """Record a Codex consultation for Claude and return the formatted message."""

    if mode not in VALID_MODES:
        raise ValueError(f"invalid mode: {mode}")
    if not question or not question.strip():
        raise ValueError("question is required")
    if not task_board_path:
        raise ValueError("task_board_path is required")

    sync_task_board = _load_sync_task_board()
    board = sync_task_board.read_task_board(task_board_path)
    message = _format_message(mode, question, board, handoff)

    sync_task_board.append_comm_log(
        task_board_path,
        "Codex -> Claude",
        MODE_TITLES[mode],
        _comm_log_body(mode, question, handoff),
        handoff,
    )
    sync_task_board.set_next_actor(task_board_path, "Claude", f"Codex requested {mode}")
    if hasattr(sync_task_board, "record_event"):
        _write_legacy_jsonl_channel(
            sync_task_board,
            task_board_path,
            mode,
            question,
            handoff,
        )

    print(message, end="")
    return message


def _write_legacy_jsonl_channel(
    sync_task_board: Any,
    task_board_path: str,
    mode: str,
    question: str,
    handoff: dict[str, Any] | None,
) -> None:
    board_path = Path(task_board_path).expanduser()
    if board_path.parent.name != "workspace":
        return
    teammate_dir = board_path.parent.parent
    messages_path = teammate_dir / "messages.jsonl"
    sync_task_board.append_comm_log(
        messages_path,
        "codex->claude",
        MODE_TITLES[mode],
        _comm_log_body(mode, question, handoff),
        handoff,
        entry_type="consult",
    )
    sync_task_board.set_next_actor(
        messages_path,
        "Claude",
        f"Codex requested {mode}",
    )
    inbox_path = teammate_dir / "claude-inbox.md"
    with FileLock(inbox_path):
        existing = inbox_path.read_text(encoding="utf-8") if inbox_path.exists() else ""
        inbox_path.write_text(existing + "\n" + _format_inbox_entry(mode, question), encoding="utf-8")


def _format_inbox_entry(mode: str, question: str) -> str:
    return "\n".join(
        [
            f"## {MODE_TITLES[mode]}",
            "",
            question.strip(),
            "",
        ]
    )


def review_code(file_paths: list[str], task_board_path: str) -> str:
    """Ask Claude to review the given files and record the request on the board."""

    clean_paths = [path for path in file_paths if path.strip()]
    if not clean_paths:
        raise ValueError("file_paths must include at least one path")
    question = "Please review these files for correctness, regressions, missing tests, and maintainability risks."
    return consult(
        mode="teammate-review",
        question=question,
        task_board_path=task_board_path,
        handoff={"file_paths": clean_paths},
    )


def _read_question(args_question: str | None) -> str:
    if args_question:
        return args_question
    if not sys.stdin.isatty():
        return sys.stdin.read().strip()
    return ""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Send a Codex consultation request to Claude.")
    parser.add_argument("question", nargs="?", help="Question or request for Claude. Reads stdin if omitted.")
    parser.add_argument("--mode", default="teammate-consult", choices=sorted(VALID_MODES))
    parser.add_argument("--board", required=True, help="Path to the teammate task board.")
    args = parser.parse_args(argv)

    question = _read_question(args.question)
    consult(mode=args.mode, question=question, task_board_path=args.board)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
