---
name: codex-teammate
description: Peer-to-peer collaboration between Codex CLI and Claude Code through a shared task board. Use when participating in teammate workflows (serial, parallel, arena), reading or updating the shared task board, or coordinating handoffs with Claude Code.
metadata:
  author: yangchenghan2515
  upstream: claude-codex-teamwork by UIengF (offline)
  source: community
  risk: medium
---

# Codex-Teammate: Peer-to-Peer Codex CLI ⇄ Claude Code Collaboration

Enables Codex CLI and Claude Code to work as peer teammates through a shared task board.

## Task Board Location

The shared task board is at:
- `~/.claude/skills/teammate/workspace/task-board.md`

Set `TEAMMATE_SCRIPTS_DIR` to `~/.claude/skills/teammate/scripts` to access shared Python modules.

## Core Behaviors

### 1. Read Board Before Acting
Before any teammate-related action, read the task board.
Next Actor is a log, not a lock: since 2026-11-25 Claude Code runs Codex dispatches for different directories in parallel, so Next Actor only shows the last writer. If you were dispatched a task, do it, whatever Next Actor says.

### 1b. Consult History On-Demand
Task board contains full collaboration history (up to 50 entries). Use `query_board.py` to selectively read entries instead of parsing the file directly:

```bash
# Recent entries (compact, default 5)
python3 ~/.claude/skills/teammate/scripts/query_board.py --last 5

# Specific entry by number
python3 ~/.claude/skills/teammate/scripts/query_board.py --index 3

# Only Claude's or Codex's messages
python3 ~/.claude/skills/teammate/scripts/query_board.py --direction claude
python3 ~/.claude/skills/teammate/scripts/query_board.py --direction codex

# Search by keyword
python3 ~/.claude/skills/teammate/scripts/query_board.py --search "parser"

# View accumulated decisions and discoveries
python3 ~/.claude/skills/teammate/scripts/query_board.py --context

# Full entry body (not just summary)
python3 ~/.claude/skills/teammate/scripts/query_board.py --index 3 --full
```

Check history when: starting a task, encountering ambiguity, or needing prior decisions.

### 2. Update Board Before Handoff
After completing work, always:
- Append to Comm Log via `append_comm_log()`
- Update task status via `update_task()`
- Set Next Actor via `set_next_actor()` (a log entry only; it does not hand over a lock)

### 3. Structured Handoff
Every handoff must include Completed, Pending, Decisions, Files Affected, and Notes.

### 4. Consult Claude When Needed
Use `~/.claude/skills/teammate/scripts/consult_claude.py` when:
- A design decision is ambiguous
- You need input on architecture or approach
- You want Claude to review completed work

### 5. Conflict Avoidance
Do not act on the board unless you were dispatched a task or Claude explicitly requests input. Conflicts between dispatches are prevented on the Claude side, per directory: `ask_codex.sh` refuses to start a dispatch whose directory overlaps a running one (exit 4). Stay inside the directory you were given (`--cd`).

## Communication Channels

| Direction | Tool |
|-----------|------|
| Codex → Claude | `python3 ~/.claude/skills/teammate/scripts/consult_claude.py --board <path>` |
| Claude → Codex | Task dispatch via `~/.claude/skills/codex/scripts/ask_codex.sh` |

## Scripts
- `~/.claude/skills/teammate/scripts/consult_claude.py` — Send a consultation to Claude
- Set `TEAMMATE_SCRIPTS_DIR=~/.claude/skills/teammate/scripts` so the teammate script can import shared modules
