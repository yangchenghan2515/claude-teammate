# Derived from claude-codex-teamwork by UIengF, licensed under Apache-2.0
# with the original author's permission (see NOTICE).
# Modifications Copyright 2026 yangchenghan2515.
# SPDX-License-Identifier: Apache-2.0
"""Preflight check for /teammate: reads board, confirms next actor.

Usage:
    python3 preflight.py --workspace DIR [--read-only] [board_path]
    python3 preflight.py --check|--wait-visible --workspace DIR [--read-only]

Outputs JSON with next_actor and board status. Exit 0 on success,
exit 1 if board can't be read (fail-open, caller decides how to handle).

Also reports whether the Codex model teammate dispatches with is stale. The pin
is the `model="..."` default in skills/codex/scripts/ask_codex.sh; if that is
empty, $CODEX_HOME/config.toml's `model` (default ~/.codex). Stale = the pin is
no longer a visible model, or a visible model of the same tier (slug suffix,
e.g. `-astra`) has a lower `priority` in models_cache.json, which the Codex CLI
refreshes from the server on each run. Detection only: it never rewrites the
pin; the user decides whether to switch. Errors here never change the exit code.

Concurrency (2026-11-25): the board's Next Actor is only a log.
Who is running comes from the process table: every Codex dispatch made by
ask_codex.sh shows up as `codex exec --cd <dir> --skip-git-repo-check ...
--sandbox <mode>`. --workspace (required) names the directory the next dispatch
will run in; `conflicts` lists running dispatches it must not overlap.
--check and --wait-visible are for ask_codex.sh and stay on the 3.9 stdlib
(they return before sync_task_board or tomllib is imported).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

ASK_CODEX = Path.home() / ".claude" / "skills" / "codex" / "scripts" / "ask_codex.sh"


def model_check(ask_codex: Path = ASK_CODEX) -> dict:
    codex_home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    try:
        import tomllib  # 3.11+; imported here so --check runs on /usr/bin/python3

        m = re.search(r'^model="([^"]*)"', ask_codex.read_text(encoding="utf-8"), re.M)
        pinned = m.group(1) if m else ""
        if not pinned:
            with open(codex_home / "config.toml", "rb") as f:
                pinned = tomllib.load(f).get("model", "")
        cache = json.loads((codex_home / "models_cache.json").read_text(encoding="utf-8"))
        listed = {m["slug"]: m.get("priority", 10**9) for m in cache.get("models", [])
                  if m.get("visibility") == "list" and m.get("slug")}
        tier = pinned.rsplit("-", 1)[-1]
        same_tier = [s for s in listed if s.rsplit("-", 1)[-1] == tier] or list(listed)
        top = min(same_tier, key=listed.get)
    except Exception as exc:
        return {"model_check_error": f"{type(exc).__name__}: {exc}"}
    return {
        "codex_model": pinned,
        "codex_top_model": top,
        "codex_model_cache_fetched_at": cache.get("fetched_at", ""),
        # No pin means the CLI picks its own default; nothing to compare against.
        "codex_model_update_available": bool(pinned) and pinned != top,
    }


_CD = re.compile(r" --cd (.+?) --skip-git-repo-check")
_SANDBOX = re.compile(r" --sandbox (\S+)")


def parse_dispatches(ps_text: str) -> list[dict]:
    """Codex dispatches in `ps -axww -o pid=,command=` output.

    A line counts when one of its first two words is an executable named
    codex (or the npm wrapper codex.js) followed by `exec`: the real binary and a `bash .../codex` stub
    both match; the `script ...` and `bash -c "cd ... && codex exec"` wrapper
    lines do not. The directory is everything between ` --cd ` and
    ` --skip-git-repo-check` (ps does not quote, so paths may hold spaces).
    """
    found = []
    for line in ps_text.splitlines():
        pid, _, cmd = line.strip().partition(" ")
        words = cmd.split(" ")
        if not pid.isdigit() or not any(
            os.path.basename(words[i]) in ("codex", "codex.js") and words[i + 1] == "exec"
            for i in range(min(2, len(words) - 1))
        ):
            continue
        cd, sandbox = _CD.search(cmd), _SANDBOX.search(cmd)
        found.append({
            "pid": int(pid),
            "workspace": os.path.realpath(cd.group(1)) if cd else "",
            # --cd without --sandbox counts as write mode
            "read_only": bool(sandbox) and sandbox.group(1) == "read-only",
        })
    return found


def find_conflicts(active: list[dict], workspace: str, read_only: bool) -> list[dict]:
    """Rule: both write and the dirs overlap, or the dirs are equal and one writes."""
    ws = os.path.realpath(workspace)
    hits = []
    for a in active:
        aw = a["workspace"]
        if not aw:  # quota probe, `exec resume`: no --cd, never conflicts
            continue
        same = aw == ws
        overlap = os.path.commonpath([aw, ws]) in (aw, ws)
        if (overlap and not read_only and not a["read_only"]) or (
            same and not (read_only and a["read_only"])
        ):
            hits.append(a)
    return hits


def ps_text() -> str:
    # ps prints non-ASCII paths as M-dM-8... under LC_ALL=C or a non-UTF-8 LANG,
    # which would silently miss conflicts in 中文 dirs; pin a UTF-8 locale.
    out = subprocess.run(
        ["ps", "-axww", "-o", "pid=,command="],
        capture_output=True, check=True, env={**os.environ, "LC_ALL": "en_US.UTF-8"},
    ).stdout
    return out.decode("utf-8", "replace")


def wait_visible(workspace: str, known: set[int], limit: float = 5.0, step: float = 0.2) -> None:
    """Return once a Codex dispatch whose pid is not in `known` shows up in workspace.

    `known` comes from the --check run just before launch, so a codex that
    starts faster than this poller is still recognised as the new one.
    """
    ws = os.path.realpath(workspace)
    before = known
    deadline = time.monotonic() + limit
    while time.monotonic() < deadline:
        if any(d["pid"] not in before and d["workspace"] == ws for d in parse_dispatches(ps_text())):
            return
        time.sleep(step)


USAGE = (
    "usage: python3 ~/.claude/skills/teammate/scripts/preflight.py "
    "--workspace <dir the dispatch will cd into> [--read-only] [board_path]"
)


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="teammate preflight", usage=USAGE)
    parser.add_argument("board", nargs="?", default="")
    parser.add_argument("--workspace")
    parser.add_argument("--read-only", action="store_true")
    parser.add_argument("--check", action="store_true", help="conflict check only; exit 4 on conflict")
    parser.add_argument("--wait-visible", action="store_true", help="wait (<=5 s) until the new dispatch is in ps")
    parser.add_argument("--known", default="", help="--wait-visible: pids --check printed (space-separated)")
    args = parser.parse_args(argv)
    if not args.workspace:
        print("preflight: --workspace is required (the directory the dispatch will cd into).\n" + USAGE, file=sys.stderr)
        return 2
    if not os.path.isdir(args.workspace):
        print(f"preflight: --workspace is not a directory: {args.workspace}", file=sys.stderr)
        return 2

    if args.wait_visible:
        wait_visible(args.workspace, {int(x) for x in args.known.split()})
        return 0
    active = parse_dispatches(ps_text())
    conflicts = find_conflicts(active, args.workspace, args.read_only)
    if args.check:
        for c in conflicts:
            print(f"[CONFLICT] pid={c['pid']} workspace={c['workspace']} read_only={c['read_only']}", file=sys.stderr)
        print(" ".join(str(a["pid"]) for a in active))  # --known for --wait-visible
        return 4 if conflicts else 0

    board_arg = args.board or str(Path.home() / ".claude" / "skills" / "teammate" / "workspace" / "task-board.md")
    scripts_dir = Path(__file__).resolve().parent
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))
    dispatch_fields = {"active_dispatches": active, "conflicts": conflicts}

    try:
        from sync_task_board import read_task_board

        board = read_task_board(board_arg)
        next_actor = board.next_actor.actor.strip()
        next_reason = board.next_actor.reason.strip()
        payload = {
            "next_actor": next_actor or "",
            "next_actor_reason": next_reason or "",
            "board_ok": True,
            **dispatch_fields,
            **model_check(),
        }
        print(json.dumps(payload))  # ASCII-only: survives a non-UTF-8 stdout
    except Exception as exc:
        payload = {
            "next_actor": "",
            "next_actor_reason": f"board read failed: {exc}",
            "board_ok": False,
            **dispatch_fields,
            **model_check(),
        }
        print(json.dumps(payload))  # ASCII-only: survives a non-UTF-8 stdout
        return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
