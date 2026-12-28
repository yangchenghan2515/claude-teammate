# From claude-codex-teamwork by UIengF, licensed under Apache-2.0
# with the original author's permission (see NOTICE).
# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from file_lock import FileLock


def default_bus_dir() -> Path:
    return Path.home() / ".claude" / "skills" / "teammate"


def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def read_text(path: Path) -> str:
    try:
        if path.exists() and path.is_file():
            return path.read_text(encoding="utf-8-sig")
    except OSError:
        return ""
    return ""


def read_json(path: Path) -> Dict[str, Any]:
    try:
        if path.exists() and path.is_file():
            data = json.loads(path.read_text(encoding="utf-8-sig"))
            return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}
    return {}


def has_content(text: str) -> bool:
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if set(stripped) <= {"-", "="}:
            continue
        return True
    return False


def paths(bus_dir: Path) -> Dict[str, Path]:
    return {
        "dir": bus_dir,
        "inbox": bus_dir / "claude-inbox.md",
        "messages": bus_dir / "messages.jsonl",
        "next_actor": bus_dir / "next-actor.json",
    }


def load_state(bus_dir: Path) -> Dict[str, Any]:
    all_paths = paths(bus_dir)
    inbox = read_text(all_paths["inbox"])
    next_actor = read_json(all_paths["next_actor"])
    return {
        "paths": all_paths,
        "inbox": inbox,
        "next_actor": next_actor,
        "pending": has_content(inbox) or str(next_actor.get("actor", "")).lower() == "claude",
    }


def render_state(state: Dict[str, Any]) -> str:
    next_actor = state["next_actor"] or {}
    lines = [
        "# Codex Inbox",
        "",
        f"- Inbox: `{state['paths']['inbox']}`",
        f"- Messages: `{state['paths']['messages']}`",
        f"- Next actor: `{next_actor.get('actor', 'unknown') or 'unknown'}`",
        f"- Reason: {next_actor.get('reason', 'None') or 'None'}",
        f"- Pending: {'yes' if state['pending'] else 'no'}",
        "",
        "## Pending Consultation",
        "",
    ]
    inbox = state["inbox"].strip()
    lines.append(inbox if inbox else "_No pending inbox content._")
    return "\n".join(lines).rstrip() + "\n"


def append_jsonl(path: Path, entry: Dict[str, Any]) -> None:
    with FileLock(path):
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps(entry, ensure_ascii=False, separators=(",", ":")) + "\n")
            handle.flush()
            os.fsync(handle.fileno())


def write_next_actor(path: Path, actor: str, reason: str) -> None:
    with FileLock(path):
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"actor": actor, "reason": reason, "updated_at": now_iso()}
        path.write_text(json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")


def clear_inbox(path: Path) -> None:
    with FileLock(path):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("", encoding="utf-8", newline="\n")


def write_reply(state: Dict[str, Any], reply: str, mode: str) -> None:
    sys.path.insert(0, str(Path.home() / ".claude" / "skills" / "teammate" / "scripts"))
    from sync_task_board import set_next_actor

    entry = {
        "timestamp": now_iso(),
        "direction": "claude->codex",
        "subject": f"Claude response ({mode})",
        "body": reply.strip(),
    }
    append_jsonl(state["paths"]["messages"], entry)
    set_next_actor(
        state["paths"]["messages"],
        "Codex",
        f"Claude replied via respond_codex.py ({mode})",
        actor="claude",
    )
    clear_inbox(state["paths"]["inbox"])


def continue_prompt(reply: str) -> str:
    return "\n".join(
        [
            "Claude replied to your pending consultation. Continue the previous Codex task using this guidance:",
            "",
            reply.strip(),
            "",
            "After continuing, finish with the required `===HANDOFF===` block.",
        ]
    )


def invoke_codex(prompt: str) -> int:
    command = ["claude", "-p", f"/codex:rescue {prompt}"]
    try:
        completed = subprocess.run(command, check=False)
        return int(completed.returncode)
    except FileNotFoundError:
        print("respond_codex.py: warning: `claude` command not found; run this manually:", file=sys.stderr)
        print(f"/codex:rescue {prompt}")
        return 127


def prompt_for_reply() -> str:
    if not sys.stdin.isatty():
        return sys.stdin.read().strip()
    print("Enter Claude reply. Finish with Ctrl+Z then Enter on Windows, or Ctrl+D on Unix:", file=sys.stderr)
    return sys.stdin.read().strip()


def main(argv: Optional[List[str]] = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(description="Read and reply to Codex teammate consultations.")
    parser.add_argument("--read", "-r", action="store_true", help="Read-only mode. Show inbox status without replying.")
    parser.add_argument("--reply", "-R", help="Reply text to send to Codex.")
    parser.add_argument("--continue", "-c", dest="continue_codex", action="store_true", help="Invoke `/codex:rescue` after replying.")
    parser.add_argument("--mode", "-m", default="teammate-consult", help="Consult mode label for the reply subject.")
    parser.add_argument("--bus-dir", default=str(default_bus_dir()), help="Directory containing claude-inbox.md, messages.jsonl, and next-actor.json.")
    args = parser.parse_args(argv)

    bus_dir = Path(args.bus_dir).expanduser()
    state = load_state(bus_dir)
    print(render_state(state), end="")

    if args.read:
        return 0

    reply = args.reply if args.reply is not None else prompt_for_reply()
    if not reply.strip():
        print("respond_codex.py: error: reply is required unless --read is used", file=sys.stderr)
        return 2

    write_reply(state, reply, args.mode)
    print(f"\nReply written to `{state['paths']['messages']}` and inbox cleared.")

    if args.continue_codex:
        return invoke_codex(continue_prompt(reply))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
