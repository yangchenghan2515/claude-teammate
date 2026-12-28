#!/usr/bin/env python3
# Derived from claude-codex-teamwork by UIengF, licensed under Apache-2.0
# with the original author's permission (see NOTICE).
# Modifications Copyright 2026 yangchenghan2515.
# SPDX-License-Identifier: Apache-2.0
"""
codex_workflow.py — One-command Claude->Codex workflow with visible collaboration.

Usage:
  python codex_workflow.py serial --intent implement --task "..." --files "path1.py path2.py" [options]
  python codex_workflow.py serial --intent fix       --task "..." --files "buggy.py"
  python codex_workflow.py max                     --task "..." --files "src/"
  python codex_workflow.py parallel --tasks plan.json --max-workers 3
  python codex_workflow.py arena    --task "..." --agents 3 --rounds 2

Workflow:
  1. Compose prompt from template (compose_prompt.py)
  2. Dispatch to Codex via ask_codex.sh
  3. Extract handoff from Codex output
  4. Check teammate inbox for pending consultations
  5. Output structured result with Claude synthesis section

This replaces the old multi-step: compose_prompt -> /codex:rescue -> extract_handoff -> check_inbox.
"""

import argparse
import json
import os
import re
import subprocess
import sys
import time
from dataclasses import asdict
from pathlib import Path

from file_lock import FileLock

HOME = Path.home()
SCRIPTS = HOME / ".claude" / "scripts"
CODEX_ASK = HOME / ".claude" / "skills" / "codex" / "scripts" / "ask_codex.sh"
COMPOSE = SCRIPTS / "compose_prompt.py"
CHECK_INBOX = SCRIPTS / "check_inbox.py"
TEAMMATE = HOME / ".claude" / "skills" / "teammate"
DEFAULT_TASK_BOARD = TEAMMATE / "workspace" / "task-board.md"
MESSAGE_SUBJECT_LIMIT = 500
MESSAGE_BODY_LIMIT = 500000
MODE_ALIASES = {
    "implement": ("serial", "implement"),
    "fix": ("serial", "fix"),
    "refactor": ("serial", "refactor"),
    "test": ("serial", "test"),
    "research": ("serial", "research"),
}
MODES = {"serial", "parallel", "max", "arena", "record-phase"}
INTENTS = {"implement", "fix", "refactor", "test", "research"}


def eprint(*args, **kwargs):
    print(*args, file=sys.stderr, **kwargs)


def run(cmd, timeout=None, **kwargs):
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, **kwargs)
    return result.returncode, result.stdout, result.stderr


def compose_prompt(mode, task, files=None, refs=None, repo="", zh=False, intent=None):
    cmd = [sys.executable, str(COMPOSE), mode, "--task", task]
    if intent:
        cmd += ["--intent", intent]
    for f in (files or []):
        cmd += ["--files", f]
    for r in (refs or []):
        cmd += ["--refs", r]
    if repo:
        cmd += ["--repo", repo]
    if zh:
        cmd += ["--zh"]

    result = subprocess.run(cmd, capture_output=True, text=False, timeout=600000)
    stdout = result.stdout.decode("utf-8", errors="backslashreplace")
    stderr = result.stderr.decode("utf-8", errors="backslashreplace")
    if result.returncode != 0:
        eprint(f"[ERROR] compose_prompt.py failed:\n{stderr}")
        sys.exit(1)
    return stdout


GIT_BASH = None


def _find_bash():
    """Dynamically locate Git Bash on Windows."""
    import shutil
    # 1. Environment variable override
    env_bash = os.environ.get("CODEX_BASH")
    if env_bash and os.path.isfile(env_bash):
        return env_bash
    # 2. PATH lookup
    which_bash = shutil.which("bash")
    if which_bash:
        return which_bash
    # 3. Common Git install paths
    candidates = [
        r"C:\Program Files\Git\bin\bash.exe",
        r"C:\Program Files\Git\usr\bin\bash.exe",
        r"C:\Program Files (x86)\Git\bin\bash.exe",
        r"C:\Program Files (x86)\Git\usr\bin\bash.exe",
    ]
    for p in candidates:
        if os.path.isfile(p):
            return p
    return None


def dispatch_codex(prompt_text, workspace=None, session_id=None, read_only=False):
    if not CODEX_ASK.exists():
        eprint(f"[ERROR] ask_codex.sh not found at {CODEX_ASK}")
        sys.exit(1)

    # On Windows, .sh files need Git Bash; on Unix, execute directly
    import platform
    is_windows = platform.system() == "Windows"

    args = []
    if workspace:
        args += ["--workspace", workspace]
    if session_id:
        args += ["--session", session_id]
    if read_only:
        args += ["--read-only"]

    eprint(f"[codex] Dispatching ...")
    bash_path = GIT_BASH or _find_bash()
    if is_windows and bash_path:
        cmd = [bash_path, str(CODEX_ASK)] + args
    elif is_windows:
        return 1, "", "Git Bash not found. Install Git for Windows or set CODEX_BASH."
    else:
        cmd = [str(CODEX_ASK)] + args

    # Must send prompt as UTF-8 bytes (not text=True) because Python's
    # locale encoding (cp936 on Chinese Windows) would encode Chinese
    # as GBK, which codex cannot read (it requires UTF-8).
    result = subprocess.run(
        cmd, capture_output=True, text=False, timeout=600000,
        input=prompt_text.encode("utf-8"),
    )
    stdout = result.stdout.decode("utf-8", errors="backslashreplace")
    stderr = result.stderr.decode("utf-8", errors="backslashreplace")
    return result.returncode, stdout, stderr


def _contained(path, root, flag):
    """Resolve path (symlinks included) and require it strictly inside root."""
    resolved = Path(path).expanduser().resolve()
    base = Path(root).expanduser().resolve()
    if base not in resolved.parents or resolved.is_dir():
        raise ValueError(f"{flag} must resolve to a file inside {base}, got {resolved}")
    return resolved


def _write_output(path, text, root):
    """Write text to path inside root; if anything fails, print it to stdout and return False.

    Each directory below root is opened with O_NOFOLLOW relative to its
    parent's fd, and the file is recreated as a fresh inode, so a symlink or
    hardlink that a writable Codex run (or a process it left behind) puts in
    the way cannot redirect the write outside root, even mid-walk.
    """
    dir_fd = None
    try:
        base = Path(root).expanduser().resolve()
        rel = _contained(path, base, "--output").relative_to(base)
        base.mkdir(parents=True, exist_ok=True)
        dir_fd = os.open(base, os.O_RDONLY | os.O_DIRECTORY)
        for part in rel.parts[:-1]:
            try:
                os.mkdir(part, dir_fd=dir_fd)
            except FileExistsError:
                pass
            sub_fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=dir_fd)
            os.close(dir_fd)
            dir_fd = sub_fd
        try:  # drop whatever holds the name (old file, symlink, hardlink, FIFO) ...
            os.unlink(rel.name, dir_fd=dir_fd)
        except FileNotFoundError:
            pass
        # ... and create a fresh inode; O_EXCL fails rather than follow anything re-planted.
        fd = os.open(rel.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666, dir_fd=dir_fd)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        return True
    except Exception as exc:  # also covers no dir_fd support (Windows): the result still reaches stdout
        eprint(f"[ERROR] --output not written ({exc}); printing the result instead")
        sys.stdout.buffer.write(text.encode("utf-8") + b"\n")
        return False
    finally:
        if dir_fd is not None:
            os.close(dir_fd)


def parse_codex_output(stdout):
    session_id = None
    output_path = None
    raw_events_path = None
    for line in stdout.splitlines():
        line = line.strip()
        if line.startswith("session_id="):
            session_id = line.split("=", 1)[1].strip()
        elif line.startswith("output_path="):
            output_path = line.split("=", 1)[1].strip()
        elif line.startswith("raw_events_path="):
            raw_events_path = line.split("=", 1)[1].strip()
    return session_id, output_path, raw_events_path


def _normalize_msys_path(path: str) -> str:
    """Convert msys/Git Bash paths like /c/Users/... to C:\\Users\\... (Windows only).

    MUST be a no-op on POSIX (macOS/Linux): absolute paths like
    /Users/x/file.md are already valid, and the old unconditional
    ``path.replace("/", "\\")`` mangled them into "\\Users\\x\\file.md",
    so read_codex_content() could never find the file and every run failed
    with a spurious "Codex output did not contain a structured ===HANDOFF===
    block." The whole Claude<->Codex handoff was broken on macOS because of
    this single line.
    """
    if os.name != "nt":
        return path
    if path.startswith("/") and len(path) > 2 and path[2] == "/":
        drive = path[1].upper()
        rest = path[2:].replace("/", "\\")
        return f"{drive}:{rest}"
    if "/" in path:
        path = path.replace("/", "\\")
    return path


def _recover_codex_text(events_path: str) -> str:
    """Recover Codex's agent message(s) from a raw event / rollout JSONL.

    Defense-in-depth fallback for when the primary output file cannot be read.
    Tolerates both the exec-stream schema (item.completed / .item.text) and the
    session-rollout schema (event_msg / .payload.message), and concatenates all
    agent messages so a ===HANDOFF=== block is recovered wherever it lands.
    """
    try:
        p = Path(_normalize_msys_path(events_path))
        if not p.exists():
            return ""
        texts = []
        for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                o = json.loads(line)
            except Exception:
                continue
            item = o.get("item")
            payload = o.get("payload")
            if o.get("type") == "item.completed" and isinstance(item, dict) and item.get("type") == "agent_message":
                t = item.get("text") or ""
            elif o.get("type") == "event_msg" and isinstance(payload, dict) and payload.get("type") == "agent_message":
                t = payload.get("message") or payload.get("text") or ""
            else:
                t = ""
            if t:
                texts.append(t)
        return "\n".join(texts)
    except Exception:
        return ""


def read_codex_content(output_path):
    if not output_path:
        return ""
    normalized = _normalize_msys_path(output_path)
    p = Path(normalized)
    if p.exists():
        return p.read_text(encoding="utf-8")
    return ""


def extract_handoff(text):
    match = re.search(r"===HANDOFF===\n(.*?)===END===", text, re.DOTALL)
    return match.group(1).strip() if match else None


def validate_postflight(task, template, session_id, handoff, exit_code):
    """Lightweight postflight checks after Codex workflow completes.

    Returns a list of warning strings; empty list means all checks passed.
    """
    warnings = []
    if exit_code != 0:
        warnings.append(f"Codex exited with code {exit_code}")
    if not session_id:
        warnings.append("No Codex session_id captured — output may be incomplete")
    mode = template.split(" ", 1)[0]
    if not handoff and mode == "serial":
        warnings.append(f"Missing structured ===HANDOFF=== block ({template} mode)")
    return warnings


def check_inbox_status():
    ret, stdout, stderr = run([sys.executable, str(CHECK_INBOX)])
    if ret != 0:
        return {"pending": False, "error": stderr}
    try:
        return json.loads(stdout)
    except json.JSONDecodeError:
        return {"pending": False, "error": "failed to parse check_inbox output"}


def _task_id_from(template, task):
    """Derive a stable task ID from template type and task description prefix."""
    import hashlib
    suffix = hashlib.md5(task.encode("utf-8")).hexdigest()[:8]
    return f"{template.replace(' ', '-')}-{suffix}"


def update_task_board(task, template, task_board=None):
    """Update the task board Comm Log after dispatching to Codex."""
    board_path = task_board or DEFAULT_TASK_BOARD
    if not board_path.exists():
        eprint(f"[board] Task board not found at {board_path}, skipping update")
        return

    from datetime import datetime
    board_path_obj = Path(board_path)
    try:
        sys.path.insert(0, str(TEAMMATE / "scripts"))
        from sync_task_board import append_comm_log, set_next_actor, add_task, update_task, set_mode

        body = f"**Template:** {template}\n**Task:** {task}"
        append_comm_log(str(board_path_obj), "Claude -> Codex", f"Dispatched ({template})", body, actor="claude")
        set_next_actor(str(board_path_obj), "Codex", f"Task dispatched via codex_workflow.py ({template})", actor="claude")

        # Create or update a task on the board for visibility
        task_id = _task_id_from(template, task)
        try:
            add_task(str(board_path_obj), task_id, description=task[:80], assignee="Codex", status="in_progress", priority="high", actor="claude")
        except KeyError:
            update_task(str(board_path_obj), task_id, actor="claude", status="in_progress")
        # Advance protocol state to EXECUTE
        try:
            set_mode(str(board_path_obj), "EXECUTE", f"Codex dispatched: {template}", actor="claude")
        except ValueError as exc:
            eprint(f"[board] State transition skipped ({exc})")
        eprint(f"[board] Task board updated (task={task_id}, mode=EXECUTE)")
    except Exception as exc:
        eprint(f"[board] Warning: failed to update task board: {exc}")


def _append_jsonl(entry_type, direction, subject, body, **extra_fields):
    """Append a message to messages.jsonl for dashboard consumption."""
    from datetime import datetime, timezone
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    msg_path = TEAMMATE / "messages.jsonl"
    entry = {
        "type": "comm_log",
        "entry_type": entry_type,
        "timestamp": ts,
        "direction": direction,
        "subject": subject[:MESSAGE_SUBJECT_LIMIT],
        "body": body[:MESSAGE_BODY_LIMIT],
    }
    entry.update({k: v for k, v in extra_fields.items() if v is not None})
    try:
        with FileLock(msg_path):
            msg_path.parent.mkdir(parents=True, exist_ok=True)
            with open(msg_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
                f.flush()
                os.fsync(f.fileno())
    except Exception as exc:
        eprint(f"[messages] Warning: failed to write messages.jsonl: {exc}")


def append_consult_jsonl(subject, body, **extra_fields):
    """Record a Codex -> Claude consultation for dashboard filtering."""
    _append_jsonl("consult", "codex->claude", subject, body, **extra_fields)


def record_phase(phase_type, subject, body, task_board=None):
    """Record a Claude working phase (independent work, synthesis, etc.) to messages.jsonl and task board."""
    if phase_type not in ("claude-working", "synthesis", "review"):
        eprint(f"[record] Warning: unknown phase_type '{phase_type}'")
    _append_jsonl(phase_type, "claude->codex", subject, body)
    # Also append to task-board.md comm_log for dashboard overview
    board_path = task_board or DEFAULT_TASK_BOARD
    if board_path.exists():
        try:
            sys.path.insert(0, str(TEAMMATE / "scripts"))
            from sync_task_board import append_comm_log
            append_comm_log(str(board_path), "Claude -> Codex", subject, body)
        except Exception as exc:
            eprint(f"[record] Warning: failed to update task board comm_log: {exc}")
    eprint(f"[record] Phase recorded: {phase_type} — {subject}")


def build_sections(prompt, codex_content, handoff, inbox):
    sections = []

    # Section 1: Claude's prompt
    sections.append(("1. Claude's Design & Prompt", "claude-prompt", prompt.strip()))

    # Section 2: Codex's response
    if codex_content:
        sections.append(("2. Codex's Implementation", "codex-response", codex_content.strip()))
    else:
        sections.append(("2. Codex's Implementation", "codex-response", "_No Codex output captured._"))

    # Section 3: Handoff
    if handoff:
        sections.append(("3. Handoff Summary", "handoff", handoff))
    else:
        sections.append(("3. Handoff Summary", "handoff", "_No structured handoff found._"))

    # Section 4: Inbox status
    inbox_note = "No pending consultations."
    if inbox.get("pending"):
        inbox_note = "**Pending consultation from Codex** - check claude-inbox.md"
    sections.append(("4. Inbox Status", "inbox", inbox_note))

    return sections


def format_result(task, template, session_id, sections):
    lines = []
    lines.append("# Claude <-> Codex Collaboration Result")
    lines.append("")
    lines.append(f"- **Task:** {task}")
    lines.append(f"- **Template:** {template}")
    lines.append(f"- **Codex Session:** {session_id or 'N/A'}")
    lines.append("")
    lines.append("---")
    lines.append("")

    for title, tag, body in sections:
        lines.append(f"## {title}")
        lines.append("")
        if tag in ("claude-prompt", "codex-response", "handoff"):
            lines.append("```")
            lines.append(body)
            lines.append("```")
        else:
            lines.append(body)
        lines.append("")
        lines.append("---")
        lines.append("")

    # Section 5: Claude Synthesis (template for Claude to fill)
    lines.append("## 5. Claude Synthesis & Review")
    lines.append("")
    lines.append("*Fill this section after reviewing Codex's output above.*")
    lines.append("")
    lines.append("### What was accomplished")
    lines.append("- ")
    lines.append("")
    lines.append("### Key decisions")
    lines.append("- ")
    lines.append("")
    lines.append("### Files changed")
    lines.append("- ")
    lines.append("")
    lines.append("### Review notes")
    lines.append("- ")
    lines.append("")
    lines.append("### Next steps")
    lines.append("- ")
    lines.append("")

    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(
        description="One-command Claude->Codex workflow with synthesis."
    )
    parser.add_argument(
        "template",
        metavar="{serial,parallel,max,arena,record-phase}",
        help=(
            "Workflow mode: serial, parallel, max, arena, or record-phase. "
            "Deprecated aliases still work: implement, fix, refactor, test, research."
        ),
    )
    parser.add_argument("--task", "-t", default=None, help="Task description (required for all modes except record-phase)")
    parser.add_argument("--intent", choices=sorted(INTENTS), default=None, help="Serial intent: implement, fix, refactor, test, or research")
    parser.add_argument("--files", "-f", nargs="*", default=[], help="Relevant files")
    parser.add_argument("--refs", "-R", nargs="*", default=[], help="Reference info")
    parser.add_argument("--repo", "-r", default="", help="Repository path/name")
    parser.add_argument("--workspace", "-w", default=None, help="Codex workspace dir")
    parser.add_argument("--board", "-b", default=str(DEFAULT_TASK_BOARD), help="Task board path")
    parser.add_argument("--zh", action="store_true", help="Use Chinese template")
    parser.add_argument("--read-only", action="store_true", help="Read-only mode")
    parser.add_argument("--reasoning", default=None, help="Codex reasoning effort for every dispatch (e.g. medium/high/xhigh/max); default: ~/.codex/config.toml")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Only compose prompt, don't dispatch",
    )
    parser.add_argument(
        "--output", "-o",
        default=None,
        help="Save full result to this file instead of stdout",
    )
    parser.add_argument("--subject", default=None, help="Subject for record-phase (used when template=record-phase)")
    parser.add_argument("--body", default=None, help="Body/details for record-phase (used when template=record-phase)")

    # Parallel mode arguments
    parser.add_argument("--tasks", default=None, help="JSON plan file for parallel execution (switches to parallel mode)")
    parser.add_argument("--max-workers", type=int, default=3, help="Max concurrent Codex instances (parallel mode)")
    parser.add_argument("--timeout", type=int, default=300, help="Per-task timeout in seconds (parallel and arena modes)")
    parser.add_argument("--fail-fast", action="store_true", help="Cancel remaining tasks on first failure (parallel mode)")

    # Arena mode arguments
    parser.add_argument("--agents", type=int, default=3, help="Arena agent count")
    parser.add_argument("--roles-json", default=None, help="JSON role definitions for Arena")
    parser.add_argument("--rounds", type=int, default=2, help="Arena debate rounds")

    args = parser.parse_args()
    task_board = Path(args.board).expanduser()
    if args.reasoning:
        # Inherited by ask_codex.sh in every subprocess (dispatch, arena, parallel).
        os.environ["CODEX_REASONING"] = args.reasoning

    if args.template in MODE_ALIASES:
        mapped_mode, mapped_intent = MODE_ALIASES[args.template]
        if args.intent and args.intent != mapped_intent:
            parser.error(f"deprecated alias '{args.template}' cannot be combined with --intent {args.intent}")
        eprint(f"[deprecation] '{args.template}' is deprecated. Use 'serial --intent {mapped_intent}' instead.")
        args.template = mapped_mode
        args.intent = mapped_intent

    if args.template not in MODES:
        valid = ", ".join(sorted(MODES | set(MODE_ALIASES)))
        parser.error(f"invalid mode '{args.template}'. Expected one of: {valid}")

    if args.template != "serial" and args.intent:
        parser.error("--intent is only valid with serial mode or deprecated serial aliases")

    if args.template == "max":
        args.intent = "research"
        args.read_only = True

    # settings.json runs this command without a prompt, so --board and --output
    # are untrusted: the board stays in the teammate workspace, the output in
    # the Codex workspace (--workspace, else the cwd).
    if args.workspace:  # resolve once: the --output check and Codex both get this exact dir
        args.workspace = os.path.realpath(os.path.expanduser(args.workspace))
    out_root = args.workspace or "."
    try:
        task_board = _contained(task_board, DEFAULT_TASK_BOARD.parent, "--board")
        output = _contained(args.output, out_root, "--output") if args.output else None
    except (ValueError, OSError, RuntimeError) as exc:  # RuntimeError: symlink loop, unknown ~user
        parser.error(str(exc))

    mode_label = args.template
    if args.intent:
        mode_label = f"{args.template} --intent {args.intent}"

    # Parallel mode: delegate to parallel_scheduler
    if args.template == "parallel" or args.tasks:
        if not args.tasks:
            parser.error("parallel mode requires --tasks plan.json")
        if output:
            parser.error("--output is not used with --tasks; the summary goes to stdout")
        sys.path.insert(0, str(TEAMMATE / "scripts"))
        from parallel_scheduler import load_parallel_plan, main as parallel_main
        try:
            specs = load_parallel_plan(args.tasks)
        except ValueError as exc:
            parser.error(f"--tasks: {exc}")
        # Each task's own workspace/read_only is what runs (--workspace and
        # --read-only never reach the scheduler). Freeze the resolved dir per task.
        for s in specs:
            s.workspace = os.path.realpath(s.workspace or s.repo or ".")
        parallel_argv = [
            json.dumps([asdict(s) for s in specs]),
            "--board", str(task_board),
            "--max-workers", str(args.max_workers),
            "--timeout", str(args.timeout),
        ]
        if args.fail_fast:
            parallel_argv.append("--fail-fast")
        return parallel_main(parallel_argv)

    # Handle record-phase: log a Claude working phase without dispatching to Codex
    if args.template == "record-phase":
        subject = args.subject or args.task or "(no subject)"
        body = args.body or args.task or ""
        record_phase("claude-working", subject, body, task_board=task_board)
        return 0

    # Handle arena: multi-agent autonomous debate
    if args.template == "arena":
        sys.path.insert(0, str(TEAMMATE / "scripts"))
        from arena import ArenaConfig, ArenaRole, ArenaSession, default_roles
        import json as _json
        roles = default_roles(args.agents)
        if args.roles_json:
            roles = [ArenaRole(**item) for item in _json.loads(args.roles_json)][: args.agents]
        config = ArenaConfig(
            task=args.task or "",
            files=args.files,
            roles=roles,
            max_rounds=args.rounds,
            timeout=args.timeout,
            workspace=args.workspace,
            read_only=True,
        )
        session = ArenaSession(config)
        result = session.run()
        if output:
            if not _write_output(output, result.final_report, out_root):
                return 1
            eprint(f"Arena report saved to: {output}")
        else:
            sys.stdout.buffer.write(result.final_report.encode("utf-8"))
            sys.stdout.buffer.write(b"\n")
        eprint(f"Arena session: {result.session_id}")
        eprint(f"Debate artifacts: {session.arena_dir}")
        eprint(f"Rounds: {result.rounds_completed}, Elapsed: {result.elapsed:.1f}s")
        return 0

    # Validate required args for non-record-phase modes
    if not args.task:
        parser.error("the following arguments are required: --task/-t")

    if args.template == "serial" and not args.intent:
        parser.error("serial mode requires --intent implement|fix|refactor|test|research")

    start = time.time()

    # Step 1
    eprint("=" * 50)
    eprint("Step 1/4: Composing prompt...")
    eprint("=" * 50)
    prompt_mode = "serial" if args.template == "max" else args.template
    prompt = compose_prompt(prompt_mode, args.task, args.files, args.refs, args.repo, args.zh, intent=args.intent)
    eprint(f"Prompt composed ({len(prompt)} chars)")

    if args.dry_run:
        print(prompt)
        return 0

    # Step 2
    eprint()
    eprint("=" * 50)
    eprint("Step 2/4: Dispatching to Codex...")
    eprint("=" * 50)

    # Update task board and messages before dispatch
    update_task_board(args.task, mode_label, task_board=task_board)
    _append_jsonl("dispatch", "claude->codex", f"Dispatched ({mode_label})", prompt)

    # The baton is now on Codex (set by update_task_board above). Guard the
    # dispatch+read window: a crash here (e.g. an exception raised before any
    # terminal result is recorded) must never strand the baton on Codex with
    # the board falsely stuck in EXECUTE. On any abnormal exit, hand the baton
    # back to Claude, then re-raise so behaviour is otherwise unchanged.
    try:
        t_dispatch_start = time.time()
        ret, codex_stdout, codex_stderr = dispatch_codex(
            prompt, args.workspace, read_only=args.read_only
        )
        t_dispatch_end = time.time()
        eprint(f"[timing] python_dispatch_elapsed={t_dispatch_end - t_dispatch_start:.3f}s")
        # Forward bash timing lines, and ask_codex.sh's "[WARN] conflict check
        # unavailable" (the dispatch ran without the overlap check), to stderr
        for line in (codex_stderr or "").splitlines():
            if "[timing]" in line or "[WARN]" in line:
                eprint(line)

        session_id, codex_output_path, raw_events_path = parse_codex_output(codex_stdout)
        codex_content = read_codex_content(codex_output_path)
    except BaseException as exc:
        try:
            sys.path.insert(0, str(TEAMMATE / "scripts"))
            from sync_task_board import set_next_actor
            set_next_actor(str(task_board), "Claude", f"Dispatch aborted: {type(exc).__name__}", actor="claude")
        except Exception:
            pass
        raise

    if ret != 0:
        body = f"Exit Code: {ret}\nStderr: {codex_stderr or ''}"
        _append_jsonl(
            "response",
            "codex->claude",
            f"Codex failed ({mode_label})",
            body,
            output_path=codex_output_path,
            raw_events_path=raw_events_path,
        )
        try:
            sys.path.insert(0, str(TEAMMATE / "scripts"))
            from sync_task_board import set_next_actor, append_comm_log
            body_br = body.replace("\n", "\n\n")
            append_comm_log(str(task_board), "Codex -> Claude", f"Codex failed ({mode_label})", body_br, actor="claude")
            set_next_actor(str(task_board), "Claude", f"Codex failed (exit {ret})", actor="claude")
        except Exception as exc:
            eprint(f"[board] Warning: failed to update board after Codex failure: {exc}")
        eprint(f"[ERROR] Codex failed (exit {ret})")
        if codex_stderr:
            eprint(codex_stderr)
        sys.exit(1)

    # ---- Validate that Codex genuinely produced a usable result ----
    # A zero exit code is necessary but NOT sufficient: only after the response
    # is non-empty AND a handoff is present do we record a completion and hand
    # the baton back to Claude with a success reason. Any earlier "completed"
    # write let an empty/handoff-less run masquerade as success.
    def _abort_to_claude(subject, body, exit_code):
        """Record a Codex-side failure, return the baton to Claude, and exit."""
        _append_jsonl(
            "response", "codex->claude", subject, body,
            output_path=codex_output_path, raw_events_path=raw_events_path,
        )
        try:
            sys.path.insert(0, str(TEAMMATE / "scripts"))
            from sync_task_board import set_next_actor, append_comm_log
            append_comm_log(str(task_board), "Codex -> Claude", subject, body.replace("\n", "\n\n"), actor="claude")
            set_next_actor(str(task_board), "Claude", subject, actor="claude")
        except Exception as exc:
            eprint(f"[board] Warning: failed to restore baton after failure: {exc}")
        eprint(f"[ERROR] {subject}")
        sys.exit(exit_code)

    # Gate 1: empty / placeholder response (defends in depth even if a zero exit
    # slips through, e.g. script(1) not propagating codex's real status).
    stripped = (codex_content or "").strip()
    if not stripped or stripped == "(no response from codex)":
        _abort_to_claude(
            f"Codex produced no response ({mode_label})",
            f"Exit code was {ret} but no Codex response was captured.\nStderr: {codex_stderr or ''}",
            1,
        )

    # Step 3 — extract handoff BEFORE recording completion, so a run with no
    # ===HANDOFF=== block is a failure rather than a false "completed".
    eprint()
    eprint("=" * 50)
    eprint("Step 3/4: Extracting handoff...")
    eprint("=" * 50)
    handoff = extract_handoff(codex_content) if codex_content else None
    if not handoff and raw_events_path:
        # Fallback: the primary output file may be unreadable; recover the
        # handoff from the raw event log so a plan Codex actually produced is
        # never lost (and we surface the real text, not a hard failure).
        recovered = _recover_codex_text(raw_events_path)
        if recovered:
            if not codex_content:
                codex_content = recovered
            handoff = extract_handoff(recovered)
            if handoff:
                eprint("[recovery] handoff recovered from raw event log "
                       "(primary output file was unreadable)")
    eprint(f"Handoff: {'found' if handoff else 'not found'}")
    # Gate 2: no handoff -> hard failure (baton restored, task NOT completed).
    if not handoff:
        _abort_to_claude(
            f"Missing handoff (hard failure) ({mode_label})",
            "Codex output did not contain a structured ===HANDOFF=== block. All modes require handoff.",
            2,
        )

    # ---- All gates passed: record a genuine completion ----
    response_body = codex_content or ""
    _append_jsonl(
        "response",
        "codex->claude",
        f"Codex completed ({mode_label})",
        response_body,
        output_path=codex_output_path,
        raw_events_path=raw_events_path,
    )
    try:
        sys.path.insert(0, str(TEAMMATE / "scripts"))
        from sync_task_board import set_next_actor, append_comm_log, update_task, set_mode
        body_fmt = response_body.replace("\n", "\n\n")
        append_comm_log(str(task_board), "Codex -> Claude", f"Codex completed ({mode_label})", body_fmt, actor="claude")
        set_next_actor(str(task_board), "Claude", f"Codex completed ({mode_label})", actor="claude")
        # Mark task completed and advance protocol state
        task_id = _task_id_from(mode_label, args.task)
        try:
            update_task(str(task_board), task_id, actor="claude", status="completed")
        except KeyError:
            pass
        try:
            set_mode(str(task_board), "REVIEW", f"Codex completed: {mode_label}", actor="claude")
        except ValueError as exc:
            eprint(f"[board] State transition skipped ({exc})")
    except Exception as exc:
        eprint(f"[board] Warning: failed to update board after Codex success: {exc}")
    eprint(f"Codex completed. Session: {session_id or 'unknown'}")

    # Step 4
    eprint()
    eprint("=" * 50)
    eprint("Step 4/4: Checking inbox...")
    eprint("=" * 50)
    inbox = check_inbox_status()
    eprint(f"Inbox pending: {inbox.get('pending', False)}")

    # Postflight
    eprint()
    eprint("=" * 50)
    eprint("Postflight: Running lightweight validation...")
    eprint("=" * 50)
    postflight_warnings = validate_postflight(args.task, mode_label, session_id, handoff, ret)
    if postflight_warnings:
        for w in postflight_warnings:
            eprint(f"[postflight] {w}")
            _append_jsonl("postflight", "system", "Validation warning", w)
    else:
        eprint("[postflight] All checks passed")

    # Build result
    sections = build_sections(prompt, codex_content, handoff, inbox)
    result = format_result(args.task, mode_label, session_id, sections)

    elapsed = time.time() - start
    eprint()
    eprint(f"Workflow completed in {elapsed:.1f}s")
    eprint(f"Session: {session_id or 'N/A'}")

    if output:
        if not _write_output(output, result, out_root):
            return 1
        eprint(f"Result saved to: {output}")
    else:
        sys.stdout.buffer.write(result.encode("utf-8"))
        sys.stdout.buffer.write(b"\n")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
