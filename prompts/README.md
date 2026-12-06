# Codex Collaboration Prompts

This directory contains first-version templates for Claude to hand structured work to Codex.

## Templates

- `implement.md`: Use for new features or behavior changes.
- `refactor.md`: Use for structural improvements that should preserve external behavior.
- `fix.md`: Use for bug fixes with reproduction details and regression coverage.
- `test.md`: Use for adding or improving tests.
- `research.md`: Use for read-only code analysis with evidence.
- `_handoff-footer.md`: Standard final response block consumed by handoff tooling.

## Scripts

- `extract_handoff.py`: Extracts a `===HANDOFF=== ... ===END===` block from Codex output and renders a Markdown summary.
- `check_inbox.py` (in `~/.claude/scripts/`): Reads the teammate inbox and next-actor state, returning a JSON status plus a readable status line.

## Usage

Fill the XML-style placeholders in a template, append the handoff footer requirements, and send the prompt to Codex. After Codex responds, pipe the output through `extract_handoff.py` or check pending teammate state with `check_inbox.py`.
