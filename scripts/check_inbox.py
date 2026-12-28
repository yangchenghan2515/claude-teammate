# From claude-codex-teamwork by UIengF, licensed under Apache-2.0
# with the original author's permission (see NOTICE).
# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict


def teammate_dir() -> Path:
    return Path.home() / ".claude" / "skills" / "teammate"


def read_text_if_exists(path: Path) -> str:
    try:
        if path.exists() and path.is_file():
            return path.read_text(encoding="utf-8-sig")
    except OSError:
        return ""
    return ""


def read_json_if_exists(path: Path) -> Dict[str, Any]:
    try:
        if path.exists() and path.is_file():
            data = json.loads(path.read_text(encoding="utf-8-sig"))
            return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}
    return {}


def read_next_actor_from_board(board_path: Path) -> Dict[str, Any]:
    scripts_dir = teammate_dir() / "scripts"
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))
    try:
        from sync_task_board import read_task_board

        next_actor = read_task_board(board_path).next_actor
    except Exception:
        return {}
    if not next_actor.actor:
        return {}
    return {
        "next_actor": next_actor.actor,
        "actor": next_actor.actor,
        "reason": next_actor.reason,
        "last_updated": next_actor.last_updated,
        "source": "task-board",
    }


def has_inbox_content(text: str) -> bool:
    meaningful_lines = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if set(stripped) <= {"-", "="}:
            continue
        meaningful_lines.append(stripped)
    return bool(meaningful_lines)


def is_codex_turn(next_actor: Dict[str, Any]) -> bool:
    values = [
        next_actor.get("next_actor"),
        next_actor.get("actor"),
        next_actor.get("next"),
        next_actor.get("assigned_to"),
    ]
    return any(str(value).strip().lower() == "codex" for value in values if value is not None)


def build_status() -> Dict[str, Any]:
    base_dir = teammate_dir()
    inbox_path = base_dir / "claude-inbox.md"
    next_actor_path = base_dir / "next-actor.json"
    board_path = base_dir / "workspace" / "task-board.md"

    inbox_text = read_text_if_exists(inbox_path)
    board_next_actor = read_next_actor_from_board(board_path)
    legacy_next_actor = read_json_if_exists(next_actor_path)
    next_actor = board_next_actor or legacy_next_actor
    inbox_exists = inbox_path.exists() and inbox_path.is_file()
    next_actor_exists = next_actor_path.exists() and next_actor_path.is_file()
    inbox_has_content = has_inbox_content(inbox_text)
    codex_turn = is_codex_turn(next_actor)
    pending = inbox_has_content or codex_turn

    return {
        "pending": pending,
        "codex_turn": codex_turn,
        "inbox_has_content": inbox_has_content,
        "inbox_path": str(inbox_path),
        "inbox_exists": inbox_exists,
        "task_board_path": str(board_path),
        "task_board_exists": board_path.exists() and board_path.is_file(),
        "next_actor_path": str(next_actor_path),
        "next_actor_exists": next_actor_exists,
        "next_actor": next_actor,
    }


def status_line(status: Dict[str, Any]) -> str:
    if status["pending"]:
        reasons = []
        if status["codex_turn"]:
            reasons.append("next_actor=codex")
        if status["inbox_has_content"]:
            reasons.append("inbox has content")
        return "Codex inbox status: pending (" + ", ".join(reasons) + ")"
    return "Codex inbox status: empty"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Check whether Codex has pending teammate inbox work.")
    parser.add_argument(
        "--human",
        action="store_true",
        help="Print a human-readable status line after the JSON payload.",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    status = build_status()
    print(json.dumps(status, ensure_ascii=False, indent=2))
    if args.human:
        print(status_line(status))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
