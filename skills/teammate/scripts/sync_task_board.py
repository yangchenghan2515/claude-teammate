# From claude-codex-teamwork by UIengF, licensed under Apache-2.0
# with the original author's permission (see NOTICE).
# SPDX-License-Identifier: Apache-2.0
"""Structured Markdown task board reader/writer for teammate coordination."""

from __future__ import annotations

import os
import json
import re
import sys
import tempfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Optional

from state_machine import can_write, state_from_string, validate_transition

SCRIPTS_DIR = Path.home() / ".claude" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))
from file_lock import FileLock


DEFAULT_VERSION = "1.0"
SHARED_CONTEXT_CATEGORIES = ("Decisions", "Discoveries", "Conventions")
MAX_COMM_LOG_ENTRIES = 50
TOP_LEVEL_SECTIONS = {
    "Mission",
    "Protocol State",
    "Active Tasks",
    "Communication Log",
    "Shared Context",
    "Next Actor",
}


@dataclass
class Task:
    id: str
    description: str
    assignee: str
    status: str
    priority: str


@dataclass
class HandoffBlock:
    completed: list[str] = field(default_factory=list)
    pending: list[str] = field(default_factory=list)
    decisions: list[str] = field(default_factory=list)
    affected_files: list[str] = field(default_factory=list)
    notes: str = ""


@dataclass
class CommLogEntry:
    timestamp: str
    direction: str
    subject: str
    body: str
    handoff: Optional[HandoffBlock] = None


@dataclass
class NextActor:
    actor: str = ""
    reason: str = ""
    last_updated: str = ""

    def __getitem__(self, key: str) -> str:
        aliases = {"actor": "actor", "reason": "reason", "last_updated": "last_updated"}
        if key not in aliases:
            raise KeyError(key)
        return getattr(self, aliases[key])


@dataclass
class TaskBoard:
    version: str = DEFAULT_VERSION
    mission: str = ""
    mode: str = "PLAN"
    current_step: int = 0
    step_owner: str = ""
    frozen_plan_version: str = ""
    acceptance_criteria: list[str] = field(default_factory=list)
    open_decisions: list[str] = field(default_factory=list)
    risks_blockers: list[str] = field(default_factory=list)
    tasks: list[Task] = field(default_factory=list)
    comm_log: list[CommLogEntry] = field(default_factory=list)
    shared_context: dict[str, list[str]] = field(
        default_factory=lambda: {category: [] for category in SHARED_CONTEXT_CATEGORIES}
    )
    next_actor: NextActor = field(default_factory=NextActor)


def _now_timestamp() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _get_board_state(board_path: str | os.PathLike[str]) -> str:
    """Return the board protocol state used for ownership checks."""

    board = read_task_board(board_path)
    return board.mode or "PLAN"


def _ensure_can_write(board_path: str | os.PathLike[str], actor: str) -> None:
    state = _get_board_state(board_path)
    if not can_write(state, actor, "board"):
        raise PermissionError(f"{actor} cannot write board in {state} mode")


def _legacy_next_actor_path(board_path: str | os.PathLike[str]) -> Path:
    path = Path(board_path).expanduser()
    if path.parent.name == "workspace":
        return path.parent.parent / "next-actor.json"
    return path.parent / "next-actor.json"


def _write_next_actor_projection(
    board_path: str | os.PathLike[str], next_actor: NextActor
) -> None:
    projection = {
        "next_actor": next_actor.actor,
        "actor": next_actor.actor,
        "reason": next_actor.reason,
        "last_updated": next_actor.last_updated,
    }
    path = _legacy_next_actor_path(board_path)
    with FileLock(path):
        path.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write_text(path, json.dumps(projection, ensure_ascii=False, indent=2) + "\n")


def _default_shared_context() -> dict[str, list[str]]:
    return {category: [] for category in SHARED_CONTEXT_CATEGORIES}


def _split_sections(markdown: str) -> dict[str, str]:
    sections: dict[str, str] = {}
    matches = [
        match
        for match in re.finditer(r"^##\s+(.+?)\s*$", markdown, re.MULTILINE)
        if match.group(1).strip() in TOP_LEVEL_SECTIONS
    ]
    for index, match in enumerate(matches):
        title = match.group(1).strip()
        start = match.end()
        end = matches[index + 1].start() if index + 1 < len(matches) else len(markdown)
        sections[title] = markdown[start:end].strip("\n")
    return sections


def _parse_version(markdown: str) -> str:
    match = re.search(r"^Version:\s*(.+?)\s*$", markdown, re.MULTILINE)
    if not match:
        return DEFAULT_VERSION
    return match.group(1).strip() or DEFAULT_VERSION


def _escape_table_cell(value: str) -> str:
    return value.replace("\\", "\\\\").replace("|", r"\|").replace("\n", " ")


def _split_table_row(row: str) -> list[str]:
    cells: list[str] = []
    current: list[str] = []
    escaped = False
    text = row.strip()
    if text.startswith("|"):
        text = text[1:]
    if text.endswith("|"):
        text = text[:-1]
    for char in text:
        if escaped:
            current.append(char)
            escaped = False
        elif char == "\\":
            escaped = True
        elif char == "|":
            cells.append("".join(current).strip())
            current = []
        else:
            current.append(char)
    cells.append("".join(current).strip())
    return [cell.replace(r"\|", "|").replace("\\\\", "\\") for cell in cells]


def _parse_tasks(section: str) -> list[Task]:
    tasks: list[Task] = []
    for line in section.splitlines():
        stripped = line.strip()
        if not stripped.startswith("|"):
            continue
        cells = _split_table_row(stripped)
        if len(cells) < 5:
            continue
        if cells[0].lower() == "id" or set(cells[0]) <= {"-"}:
            continue
        if all(set(cell.replace(":", "")) <= {"-"} for cell in cells[:5]):
            continue
        tasks.append(
            Task(
                id=cells[0],
                description=cells[1],
                assignee=cells[2],
                status=cells[3],
                priority=cells[4],
            )
        )
    return tasks


def _parse_bullet_list(text: str, heading: str) -> list[str]:
    pattern = rf"^\*\*{re.escape(heading)}:\*\*\s*$"
    lines = text.splitlines()
    start: Optional[int] = None
    for index, line in enumerate(lines):
        if re.match(pattern, line.strip()):
            start = index + 1
            break
    if start is None:
        return []

    items: list[str] = []
    for line in lines[start:]:
        stripped = line.strip()
        if re.match(r"^\*\*.+?:\*\*\s*$", stripped):
            break
        if stripped.startswith("- "):
            item = stripped[2:].strip()
            if item.lower() != "none":
                items.append(item)
    return items


def _parse_notes(text: str) -> str:
    lines = text.splitlines()
    start: Optional[int] = None
    for index, line in enumerate(lines):
        if line.strip() == "**Notes:**":
            start = index + 1
            break
    if start is None:
        return ""

    collected: list[str] = []
    for line in lines[start:]:
        if re.match(r"^\*\*.+?:\*\*\s*$", line.strip()):
            break
        collected.append(line.rstrip())
    notes = "\n".join(collected).strip()
    return "" if notes.lower() == "none" else notes


def _parse_handoff(section: str) -> Optional[HandoffBlock]:
    if not section.strip():
        return None
    return HandoffBlock(
        completed=_parse_bullet_list(section, "Completed"),
        pending=_parse_bullet_list(section, "Pending"),
        decisions=_parse_bullet_list(section, "Decisions"),
        affected_files=_parse_bullet_list(section, "Affected Files"),
        notes=_parse_notes(section),
    )


def _parse_comm_log(section: str) -> list[CommLogEntry]:
    entries: list[CommLogEntry] = []
    matches = list(
        re.finditer(r"^###\s+\[(.+?)\]\s+(.+?)\s*$", section, re.MULTILINE)
    )
    for index, match in enumerate(matches):
        try:
            timestamp = match.group(1).strip()
            direction = match.group(2).strip()
            start = match.end()
            end = matches[index + 1].start() if index + 1 < len(matches) else len(section)
            content = section[start:end].strip("\n")
            subject_match = re.search(r"^\*\*Subject:\*\*\s*(.*?)\s*$", content, re.MULTILINE)
            subject = subject_match.group(1).strip() if subject_match else ""
            body_start = subject_match.end() if subject_match else 0
            body_and_handoff = content[body_start:].strip("\n")
            handoff_match = re.search(r"^####\s+Handoff\s*$", body_and_handoff, re.MULTILINE)
            if handoff_match:
                body = body_and_handoff[: handoff_match.start()].strip()
                handoff = _parse_handoff(body_and_handoff[handoff_match.end() :].strip())
            else:
                body = body_and_handoff.strip()
                handoff = None
            entries.append(
                CommLogEntry(
                    timestamp=timestamp,
                    direction=direction,
                    subject=subject,
                    body=body,
                    handoff=handoff,
                )
            )
        except Exception:
            continue
    return entries


def _parse_shared_context(section: str) -> dict[str, list[str]]:
    context = _default_shared_context()
    matches = list(re.finditer(r"^###\s+(.+?)\s*$", section, re.MULTILINE))
    for index, match in enumerate(matches):
        category = match.group(1).strip()
        start = match.end()
        end = matches[index + 1].start() if index + 1 < len(matches) else len(section)
        items = []
        for line in section[start:end].splitlines():
            stripped = line.strip()
            if stripped.startswith("- "):
                item = stripped[2:].strip()
                if item.lower() != "none":
                    items.append(item)
        context[category] = items
    return context


def _parse_next_actor(section: str) -> NextActor:
    values = {"Next": "", "Reason": "", "Last Updated": ""}
    for line in section.splitlines():
        match = re.match(r"^-\s+\*\*(Next|Reason|Last Updated):\*\*\s*(.*?)\s*$", line.strip())
        if match:
            values[match.group(1)] = match.group(2).strip()
    return NextActor(
        actor=values["Next"],
        reason=values["Reason"],
        last_updated=values["Last Updated"],
    )


def _parse_protocol_state(section: str) -> dict[str, object]:
    values: dict[str, object] = {
        "mode": "PLAN",
        "current_step": 0,
        "step_owner": "",
        "frozen_plan_version": "",
        "acceptance_criteria": [],
        "open_decisions": [],
        "risks_blockers": [],
    }
    scalar_fields = {
        "Mode": "mode",
        "Current Step": "current_step",
        "Step Owner": "step_owner",
        "Frozen Plan Version": "frozen_plan_version",
    }
    list_fields = {
        "Acceptance Criteria": "acceptance_criteria",
        "Open Decisions": "open_decisions",
        "Risks Blockers": "risks_blockers",
    }
    lines = section.splitlines()
    index = 0
    while index < len(lines):
        stripped = lines[index].strip()
        scalar_match = re.match(
            r"^-\s+\*\*(Mode|Current Step|Step Owner|Frozen Plan Version):\*\*\s*(.*?)\s*$",
            stripped,
        )
        if scalar_match:
            key = scalar_fields[scalar_match.group(1)]
            value = scalar_match.group(2).strip()
            if key == "current_step":
                try:
                    values[key] = int(value)
                except ValueError:
                    values[key] = 0
            elif key == "frozen_plan_version" and value.lower() == "(none)":
                values[key] = ""
            else:
                values[key] = value
            index += 1
            continue

        list_match = re.match(
            r"^-\s+\*\*(Acceptance Criteria|Open Decisions|Risks Blockers):\*\*\s*$",
            stripped,
        )
        if list_match:
            key = list_fields[list_match.group(1)]
            items: list[str] = []
            index += 1
            while index < len(lines):
                item_line = lines[index].strip()
                if re.match(r"^-\s+\*\*.+?:\*\*", item_line):
                    break
                if item_line.startswith("- "):
                    item = item_line[2:].strip()
                    if item.lower() != "none":
                        items.append(item)
                index += 1
            values[key] = items
            continue
        index += 1
    return values


_warn = __import__("warnings").warn


def read_task_board(path: str | os.PathLike[str], fail_closed: bool = False) -> TaskBoard:
    """Read a task board Markdown file.

    By default (fail_closed=False), failed sections silently degrade to defaults
    so the system keeps running if part of the board is malformed.

    When fail_closed=True, critical sections (Protocol State, Next Actor) raise
    on parse failure so callers like the guard can detect board corruption.
    """

    board_path = Path(path).expanduser()
    if not board_path.exists():
        if fail_closed:
            raise FileNotFoundError(f"Task board not found: {board_path}")
        return TaskBoard()
    if board_path.suffix.lower() == ".jsonl":
        return _read_jsonl_board(board_path)

    markdown = board_path.read_text(encoding="utf-8")
    board = TaskBoard(version=_parse_version(markdown))
    sections = _split_sections(markdown)

    try:
        board.mission = sections.get("Mission", "").strip()
    except Exception as exc:
        _warn(f"Failed to parse mission: {exc}")
        board.mission = ""

    try:
        protocol_state = _parse_protocol_state(sections.get("Protocol State", ""))
        board.mode = str(protocol_state["mode"] or "PLAN")
        board.current_step = int(protocol_state["current_step"])
        board.step_owner = str(protocol_state["step_owner"])
        board.frozen_plan_version = str(protocol_state["frozen_plan_version"])
        board.acceptance_criteria = list(protocol_state["acceptance_criteria"])
        board.open_decisions = list(protocol_state["open_decisions"])
        board.risks_blockers = list(protocol_state["risks_blockers"])
    except Exception as exc:
        msg = f"Failed to parse protocol state: {exc}"
        if fail_closed:
            raise ValueError(msg) from exc
        _warn(msg)
        board.mode = "PLAN"
        board.current_step = 0
        board.step_owner = ""
        board.frozen_plan_version = ""
        board.acceptance_criteria = []
        board.open_decisions = []
        board.risks_blockers = []

    try:
        board.tasks = _parse_tasks(sections.get("Active Tasks", ""))
    except Exception as exc:
        _warn(f"Failed to parse tasks: {exc}")
        board.tasks = []

    try:
        board.comm_log = _parse_comm_log(sections.get("Communication Log", ""))
    except Exception as exc:
        _warn(f"Failed to parse comm log: {exc}")
        board.comm_log = []

    try:
        board.shared_context = _parse_shared_context(sections.get("Shared Context", ""))
    except Exception as exc:
        _warn(f"Failed to parse shared context: {exc}")
        board.shared_context = _default_shared_context()

    try:
        board.next_actor = _parse_next_actor(sections.get("Next Actor", ""))
    except Exception as exc:
        msg = f"Failed to parse next actor: {exc}"
        if fail_closed:
            raise ValueError(msg) from exc
        _warn(msg)
        board.next_actor = NextActor()

    return board


def _render_list(items: list[str]) -> str:
    if not items:
        return "- None"
    return "\n".join(f"- {item}" for item in items)


def _render_handoff(handoff: HandoffBlock) -> str:
    return "\n".join(
        [
            "#### Handoff",
            "**Completed:**",
            _render_list(handoff.completed),
            "",
            "**Pending:**",
            _render_list(handoff.pending),
            "",
            "**Decisions:**",
            _render_list(handoff.decisions),
            "",
            "**Affected Files:**",
            _render_list(handoff.affected_files),
            "",
            "**Notes:**",
            handoff.notes.strip() or "None",
        ]
    )


def _render_task_table(tasks: list[Task]) -> str:
    rows = [
        "| ID | Description | Assignee | Status | Priority |",
        "| --- | --- | --- | --- | --- |",
    ]
    for task in tasks:
        rows.append(
            "| "
            + " | ".join(
                [
                    _escape_table_cell(task.id),
                    _escape_table_cell(task.description),
                    _escape_table_cell(task.assignee),
                    _escape_table_cell(task.status),
                    _escape_table_cell(task.priority),
                ]
            )
            + " |"
        )
    return "\n".join(rows)


def _render_comm_log(entries: list[CommLogEntry]) -> str:
    rendered: list[str] = []
    for entry in entries:
        rendered.extend(
            [
                f"### [{entry.timestamp}] {entry.direction}",
                f"**Subject:** {entry.subject}",
                "",
                entry.body.strip(),
            ]
        )
        if entry.handoff is not None:
            rendered.extend(["", _render_handoff(entry.handoff)])
        rendered.append("")
    return "\n".join(rendered).strip() or "_No communication yet._"


def _render_shared_context(context: dict[str, list[str]]) -> str:
    categories = list(SHARED_CONTEXT_CATEGORIES)
    categories.extend(category for category in context if category not in categories)
    blocks: list[str] = []
    for category in categories:
        blocks.append(f"### {category}")
        blocks.append(_render_list(context.get(category, [])))
        blocks.append("")
    return "\n".join(blocks).strip()


def _render_protocol_state(board: TaskBoard) -> str:
    return "\n".join(
        [
            f"- **Mode:** {board.mode or 'PLAN'}",
            f"- **Current Step:** {board.current_step}",
            f"- **Step Owner:** {board.step_owner}",
            f"- **Frozen Plan Version:** {board.frozen_plan_version or '(none)'}",
            "- **Acceptance Criteria:**",
            _render_list(board.acceptance_criteria),
            "- **Open Decisions:**",
            _render_list(board.open_decisions),
            "- **Risks Blockers:**",
            _render_list(board.risks_blockers),
        ]
    )


def render_task_board(board: TaskBoard) -> str:
    """Render a task board to the canonical Markdown format."""

    return "\n".join(
        [
            "# Task Board",
            f"Version: {board.version or DEFAULT_VERSION}",
            "",
            "## Mission",
            board.mission.strip(),
            "",
            "## Protocol State",
            _render_protocol_state(board),
            "",
            "## Active Tasks",
            _render_task_table(board.tasks),
            "",
            "## Communication Log",
            _render_comm_log(board.comm_log[-MAX_COMM_LOG_ENTRIES:]),
            "",
            "## Shared Context",
            _render_shared_context(board.shared_context),
            "",
            "## Next Actor",
            f"- **Next:** {board.next_actor.actor}",
            f"- **Reason:** {board.next_actor.reason}",
            f"- **Last Updated:** {board.next_actor.last_updated}",
            "",
        ]
    )


def write_task_board(path: str | os.PathLike[str], board: TaskBoard) -> None:
    """Atomically write a task board Markdown file using tmp + replace."""

    board_path = Path(path).expanduser()
    with FileLock(board_path):
        if board_path.suffix.lower() == ".jsonl":
            _write_jsonl_snapshot(board_path, board)
            return
        board_path.parent.mkdir(parents=True, exist_ok=True)
        content = render_task_board(board)
        tmp_name = ""
        try:
            with tempfile.NamedTemporaryFile(
                "w",
                encoding="utf-8",
                newline="\n",
                dir=board_path.parent,
                prefix=f".{board_path.name}.",
                suffix=".tmp",
                delete=False,
            ) as tmp_file:
                tmp_name = tmp_file.name
                tmp_file.write(content)
                tmp_file.flush()
                os.fsync(tmp_file.fileno())
            os.replace(tmp_name, board_path)
        finally:
            if tmp_name and os.path.exists(tmp_name):
                os.unlink(tmp_name)


def _coerce_handoff(handoff: HandoffBlock | dict[str, object] | None) -> Optional[HandoffBlock]:
    if handoff is None:
        return None
    if isinstance(handoff, HandoffBlock):
        return handoff
    if isinstance(handoff, dict):
        return HandoffBlock(
            completed=list(handoff.get("completed", [])),
            pending=list(handoff.get("pending", [])),
            decisions=list(handoff.get("decisions", [])),
            affected_files=list(handoff.get("affected_files", [])),
            notes=str(handoff.get("notes", "")),
        )
    raise TypeError("handoff must be a HandoffBlock, dict, or None")


def append_comm_log(
    board_path: str | os.PathLike[str],
    direction: str,
    subject: str,
    body: str,
    handoff: HandoffBlock | dict[str, object] | None = None,
    entry_type: str | None = None,
    actor: str = "claude",
) -> None:
    with FileLock(board_path):
        _ensure_can_write(board_path, actor)
        if Path(board_path).expanduser().suffix.lower() == ".jsonl":
            entry = {
                "type": "comm_log",
                "timestamp": _now_timestamp(),
                "direction": direction,
                "subject": subject,
                "body": body,
                "handoff": _handoff_to_dict(_coerce_handoff(handoff)),
            }
            if entry_type is not None:
                entry["entry_type"] = entry_type
            _append_jsonl_event(board_path, entry)
            return
        board = read_task_board(board_path)
        board.comm_log.append(
            CommLogEntry(
                timestamp=_now_timestamp(),
                direction=direction,
                subject=subject,
                body=body,
                handoff=_coerce_handoff(handoff),
            )
        )
        board.comm_log = board.comm_log[-MAX_COMM_LOG_ENTRIES:]
        write_task_board(board_path, board)


def add_task(
    board_path: str | os.PathLike[str],
    task_id: str,
    description: str = "",
    assignee: str = "",
    status: str = "pending",
    priority: str = "medium",
    actor: str = "claude",
) -> None:
    """Create a new task on the board. Raises KeyError if task_id already exists."""
    with FileLock(board_path):
        _ensure_can_write(board_path, actor)
        board = read_task_board(board_path)
        for task in board.tasks:
            if task.id == task_id:
                raise KeyError(f"task already exists: {task_id}")
        board.tasks.append(Task(id=task_id, description=description, assignee=assignee, status=status, priority=priority))
        write_task_board(board_path, board)


def update_task(
    board_path: str | os.PathLike[str],
    task_id: str,
    actor: str = "claude",
    **updates: str,
) -> None:
    with FileLock(board_path):
        _ensure_can_write(board_path, actor)
        allowed_fields = {"id", "description", "assignee", "status", "priority"}
        unknown_fields = set(updates) - allowed_fields
        if unknown_fields:
            raise ValueError(f"unknown task fields: {', '.join(sorted(unknown_fields))}")

        board = read_task_board(board_path)
        for task in board.tasks:
            if task.id == task_id:
                for field_name, value in updates.items():
                    setattr(task, field_name, value)
                write_task_board(board_path, board)
                return
        raise KeyError(f"task not found: {task_id}")


def set_next_actor(
    board_path: str | os.PathLike[str],
    next_actor: str,
    reason: str,
    actor: str = "claude",
) -> None:
    with FileLock(board_path):
        _ensure_can_write(board_path, actor)
        updated = _now_timestamp()
        if Path(board_path).expanduser().suffix.lower() == ".jsonl":
            _append_jsonl_event(
                board_path,
                {
                    "type": "next_actor",
                    "actor": next_actor,
                    "reason": reason,
                    "last_updated": updated,
                },
            )
            _write_next_actor_projection(
                board_path,
                NextActor(actor=next_actor, reason=reason, last_updated=updated),
            )
            return
        board = read_task_board(board_path)
        board.next_actor = NextActor(
            actor=next_actor,
            reason=reason,
            last_updated=updated,
        )
        write_task_board(board_path, board)
        _write_next_actor_projection(board_path, board.next_actor)


def add_shared_context(
    board_path: str | os.PathLike[str],
    category: str,
    entry: str,
    actor: str = "claude",
) -> None:
    with FileLock(board_path):
        _ensure_can_write(board_path, actor)
        if Path(board_path).expanduser().suffix.lower() == ".jsonl":
            _append_jsonl_event(
                board_path,
                {"type": "shared_context", "category": category, "entry": entry},
            )
            return
        board = read_task_board(board_path)
        board.shared_context.setdefault(category, []).append(entry)
        write_task_board(board_path, board)


def record_event(actor: str, event_type: str, payload: dict[str, object]) -> None:
    """Append a routing-history event to the teammate JSONL message file."""

    messages_path = Path(
        os.environ.get("TEAMMATE_MESSAGES_PATH", "messages.jsonl")
    ).expanduser()
    _append_jsonl_event(
        messages_path,
        {
            "actor": actor,
            "event_type": event_type,
            "payload": payload,
            "timestamp": _now_timestamp(),
        },
    )


def load_routing_history(path: str | os.PathLike[str]) -> list[dict[str, object]]:
    """Load routing events from a teammate JSONL message file."""

    jsonl_path = Path(path).expanduser()
    if not jsonl_path.exists():
        return []
    events: list[dict[str, object]] = []
    for line in jsonl_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict) and "event_type" in event:
            events.append(event)
    return events


def _read_jsonl_board(path: Path) -> TaskBoard:
    board = TaskBoard()
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(event, dict):
            continue
        event_type = event.get("type")
        if event_type == "comm_log":
            board.comm_log.append(
                CommLogEntry(
                    timestamp=str(event.get("timestamp", "")),
                    direction=str(event.get("direction", "")),
                    subject=str(event.get("subject", "")),
                    body=str(event.get("body", "")),
                    handoff=_coerce_handoff(event.get("handoff")),
                )
            )
        elif event_type == "next_actor":
            board.next_actor = NextActor(
                actor=str(event.get("actor", "")),
                reason=str(event.get("reason", "")),
                last_updated=str(event.get("last_updated", "")),
            )
        elif event_type == "shared_context":
            category = str(event.get("category", "Discoveries"))
            entry = str(event.get("entry", ""))
            if entry:
                board.shared_context.setdefault(category, []).append(entry)
    return board


def _write_jsonl_snapshot(path: Path, board: TaskBoard) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    events: list[dict[str, object]] = []
    events.extend(
        {
            "type": "comm_log",
            "timestamp": entry.timestamp,
            "direction": entry.direction,
            "subject": entry.subject,
            "body": entry.body,
            "handoff": _handoff_to_dict(entry.handoff),
        }
        for entry in board.comm_log
    )
    if board.next_actor.actor or board.next_actor.reason:
        events.append(
            {
                "type": "next_actor",
                "actor": board.next_actor.actor,
                "reason": board.next_actor.reason,
                "last_updated": board.next_actor.last_updated,
            }
        )
    content = "".join(json.dumps(event, ensure_ascii=False) + "\n" for event in events)
    _atomic_write_text(path, content)


def _append_jsonl_event(path: str | os.PathLike[str], event: dict[str, object]) -> None:
    jsonl_path = Path(path).expanduser()
    with FileLock(jsonl_path):
        jsonl_path.parent.mkdir(parents=True, exist_ok=True)
        with jsonl_path.open("a", encoding="utf-8", newline="\n") as file:
            file.write(json.dumps(event, ensure_ascii=False) + "\n")
            file.flush()
            os.fsync(file.fileno())


def _handoff_to_dict(handoff: HandoffBlock | None) -> dict[str, object] | None:
    if handoff is None:
        return None
    return {
        "completed": handoff.completed,
        "pending": handoff.pending,
        "decisions": handoff.decisions,
        "affected_files": handoff.affected_files,
        "notes": handoff.notes,
    }


def _atomic_write_text(path: Path, content: str) -> None:
    tmp_name = ""
    try:
        with tempfile.NamedTemporaryFile(
            "w",
            encoding="utf-8",
            newline="\n",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as tmp_file:
            tmp_name = tmp_file.name
            tmp_file.write(content)
            tmp_file.flush()
            os.fsync(tmp_file.fileno())
        os.replace(tmp_name, path)
    finally:
        if tmp_name and os.path.exists(tmp_name):
            os.unlink(tmp_name)


def set_mode(
    board_path: str | os.PathLike[str],
    mode: str,
    reason: str,
    actor: str = "claude",
) -> None:
    """Set protocol mode after validating the state transition."""

    with FileLock(board_path):
        _ensure_can_write(board_path, actor)
        board = read_task_board(board_path)
        current_state = state_from_string(board.mode or "PLAN")
        next_state = state_from_string(mode)
        if current_state != next_state and not validate_transition(current_state, next_state):
            raise ValueError(f"invalid protocol transition: {current_state.value} -> {next_state.value}")
        board.mode = next_state.value
        board.comm_log.append(
            CommLogEntry(
                timestamp=_now_timestamp(),
                direction="Protocol",
                subject=f"Mode changed to {next_state.value}",
                body=reason,
            )
        )
        board.comm_log = board.comm_log[-MAX_COMM_LOG_ENTRIES:]
        write_task_board(board_path, board)


def set_current_step(
    board_path: str | os.PathLike[str],
    step_num: int,
    owner: str,
    actor: str = "claude",
) -> None:
    """Update protocol step tracking."""

    if step_num < 0:
        raise ValueError("step_num must be non-negative")
    with FileLock(board_path):
        _ensure_can_write(board_path, actor)
        board = read_task_board(board_path)
        board.current_step = step_num
        board.step_owner = owner
        write_task_board(board_path, board)


def get_protocol_state(board_path: str | os.PathLike[str]) -> dict[str, object]:
    """Read protocol fields from a task board."""

    board = read_task_board(board_path)
    return {
        "mode": board.mode,
        "current_step": board.current_step,
        "step_owner": board.step_owner,
        "frozen_plan_version": board.frozen_plan_version,
        "acceptance_criteria": list(board.acceptance_criteria),
        "open_decisions": list(board.open_decisions),
        "risks_blockers": list(board.risks_blockers),
    }


def set_protocol_field(
    board_path: str | os.PathLike[str],
    field: str,
    value: object,
    actor: str = "claude",
) -> None:
    """Update one protocol field."""

    with FileLock(board_path):
        _ensure_can_write(board_path, actor)
        allowed_fields = {
            "mode",
            "current_step",
            "step_owner",
            "frozen_plan_version",
            "acceptance_criteria",
            "open_decisions",
            "risks_blockers",
        }
        if field not in allowed_fields:
            raise ValueError(f"unknown protocol field: {field}")
        if field == "mode":
            set_mode(board_path, str(value), "Protocol field update", actor=actor)
            return
        board = read_task_board(board_path)
        if field == "current_step":
            coerced_value = int(value)
        elif field in {"acceptance_criteria", "open_decisions", "risks_blockers"}:
            if isinstance(value, str):
                coerced_value = [value]
            else:
                coerced_value = list(value)  # type: ignore[arg-type]
        else:
            coerced_value = str(value)
        setattr(board, field, coerced_value)
        write_task_board(board_path, board)


__all__ = [
    "Task",
    "HandoffBlock",
    "CommLogEntry",
    "NextActor",
    "TaskBoard",
    "read_task_board",
    "write_task_board",
    "append_comm_log",
    "update_task",
    "set_next_actor",
    "add_shared_context",
    "set_mode",
    "set_current_step",
    "get_protocol_state",
    "set_protocol_field",
    "record_event",
    "load_routing_history",
    "render_task_board",
]
