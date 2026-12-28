# From claude-codex-teamwork by UIengF, licensed under Apache-2.0
# with the original author's permission (see NOTICE).
# SPDX-License-Identifier: Apache-2.0
"""Query task board history on-demand without reading the entire file."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

# Ensure teammate scripts dir is importable when called from Git Bash
_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from sync_task_board import CommLogEntry, TaskBoard, read_task_board

DEFAULT_BOARD = Path.home() / ".claude" / "skills" / "teammate" / "workspace" / "task-board.md"

DIRECTION_MAP = {
    "claude": "Claude -> Codex",
    "codex": "Codex -> Claude",
}


def _match_direction(entry: CommLogEntry, direction: str) -> bool:
    mapped = DIRECTION_MAP.get(direction.lower(), direction)
    return mapped.lower() in entry.direction.lower()


def _match_search(entry: CommLogEntry, query: str) -> bool:
    q = query.lower()
    return q in entry.subject.lower() or q in entry.body.lower()


def _summary(entry: CommLogEntry, idx: int) -> str:
    handoff_tag = " [handoff]" if entry.handoff else ""
    body_preview = entry.body.strip().split("\n")[0][:80]
    return f"[{idx}] {entry.timestamp} | {entry.direction} | {entry.subject}{handoff_tag} | {body_preview}"


def _full_entry(entry: CommLogEntry, idx: int) -> str:
    lines = [f"#{idx} [{entry.timestamp}] {entry.direction}", f"Subject: {entry.subject}", ""]
    lines.append(entry.body.strip())
    if entry.handoff:
        h = entry.handoff
        lines.append("")
        lines.append("Handoff:")
        if h.completed:
            lines.append("  Completed: " + ", ".join(h.completed))
        if h.pending:
            lines.append("  Pending: " + ", ".join(h.pending))
        if h.decisions:
            lines.append("  Decisions: " + ", ".join(h.decisions))
    return "\n".join(lines)


def _format_context(board: TaskBoard) -> str:
    lines = []
    for category, items in board.shared_context.items():
        lines.append(f"### {category}")
        if items:
            for item in items:
                lines.append(f"- {item}")
        else:
            lines.append("- None")
        lines.append("")
    return "\n".join(lines).strip()


def _to_json(entry: CommLogEntry, idx: int) -> dict:
    d = {"index": idx, "timestamp": entry.timestamp, "direction": entry.direction, "subject": entry.subject}
    if entry.handoff:
        d["handoff"] = {
            "completed": entry.handoff.completed,
            "pending": entry.handoff.pending,
            "decisions": entry.handoff.decisions,
        }
    return d


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Query task board history on-demand.")
    p.add_argument("--board", "-b", default=str(DEFAULT_BOARD), help="Task board path")
    p.add_argument("--last", "-n", type=int, default=5, help="Show last N entries (default: 5)")
    p.add_argument("--index", "-i", type=int, help="Show specific entry by 1-based index")
    p.add_argument("--direction", "-d", help="Filter: 'claude' or 'codex'")
    p.add_argument("--search", "-s", help="Case-insensitive keyword search in subject/body")
    p.add_argument("--context", "-c", action="store_true", help="Show Shared Context (Decisions/Discoveries/Conventions)")
    p.add_argument("--full", "-f", action="store_true", help="Show full entry body instead of summary")
    p.add_argument("--json", "-j", action="store_true", dest="json_out", help="Output as JSON")
    args = p.parse_args(argv)

    board_path = Path(args.board).expanduser()
    if not board_path.exists():
        print(f"Board not found: {board_path}", file=sys.stderr)
        return 1

    board = read_task_board(board_path)

    # --context mode
    if args.context:
        print(_format_context(board))
        return 0

    entries = board.comm_log
    if not entries:
        print("No entries in Communication Log.")
        return 0

    # Apply filters
    if args.direction:
        entries = [e for e in entries if _match_direction(e, args.direction)]
    if args.search:
        entries = [e for e in entries if _match_search(e, args.search)]

    if not entries:
        print("No matching entries.")
        return 0

    # --index mode (1-based, applied after filters)
    if args.index is not None:
        idx = args.index
        if idx < 1 or idx > len(entries):
            print(f"Index out of range: {idx} (available: 1-{len(entries)})", file=sys.stderr)
            return 1
        entry = entries[idx - 1]
        if args.json_out:
            print(json.dumps(_to_json(entry, idx), ensure_ascii=False, indent=2))
        elif args.full:
            print(_full_entry(entry, idx))
        else:
            print(_summary(entry, idx))
        return 0

    # --last N mode
    entries = entries[-args.last:]
    start_idx = len(board.comm_log) - len(entries) + 1

    if args.json_out:
        data = [_to_json(e, start_idx + i) for i, e in enumerate(entries)]
        print(json.dumps(data, ensure_ascii=False, indent=2))
    elif args.full:
        for i, e in enumerate(entries):
            print(_full_entry(e, start_idx + i))
            if i < len(entries) - 1:
                print("\n" + "=" * 60 + "\n")
    else:
        for i, e in enumerate(entries):
            print(_summary(e, start_idx + i))

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
