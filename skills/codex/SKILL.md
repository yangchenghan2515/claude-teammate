---
name: codex
description: Internal support directory for the teammate skill (holds scripts/ask_codex.sh, which ~/.claude/scripts/codex_workflow.py calls). Not a route for work; send Codex tasks through the teammate skill.
allowed-tools: Read
metadata:
  author: yangchenghan2515
  upstream: claude-codex-teamwork by UIengF (offline)
  source: community
  risk: medium
---

# codex (support directory)

This directory exists for `scripts/ask_codex.sh`; `~/.claude/scripts/codex_workflow.py` calls it by this path, so keep the directory. For Codex work on the Claude side, use the teammate skill. The Codex-side collaboration instructions live in `~/.codex/skills/codex-teammate/SKILL.md`.
