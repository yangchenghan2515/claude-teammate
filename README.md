# claude-teammate

English | [简体中文](README.zh-CN.md)

A Claude Code skill that asks another vendor's model to check Claude's work.

- **Codex CLI** (can run commands): execution-style review of finished changes (run the tests, build boundary and malformed inputs, check that bad input is rejected), a blind second opinion on high-risk decisions (`arena`), and cross-vendor research.
- **Gemini through the Antigravity CLI `agy`** (read-only): review and second opinions on a filtered copy of your workspace. It uses your Google AI subscription login by default.

Claude keeps the implementation work. This skill is only for a second, independent check.

> [!NOTE]
> `SKILL.md` and most comments are written in Chinese. Claude reads them fine. The skill also triggers on English requests such as "ask Codex to run an execution review".

## Requirements

- [Claude Code](https://docs.claude.com/en/docs/claude-code)
- [Codex CLI](https://github.com/openai/codex), logged in, on your `PATH`
- Python 3.11 or newer as `python3` (pytest only for the test suite)
- `bash`, `jq`, `git`
- For the Gemini path only: the Antigravity CLI `agy` (log in once by running `agy` in a terminal) and [`gitleaks`](https://github.com/gitleaks/gitleaks)

Tested on macOS.

## Install

The repository mirrors the layout under `~/.claude/` and `~/.codex/`. Copy each part into place:

```bash
git clone https://github.com/yangchenghan2515/claude-teammate.git
cd claude-teammate
mkdir -p ~/.claude/skills ~/.claude/scripts ~/.claude/prompts ~/.codex/skills
cp -R skills/teammate skills/codex ~/.claude/skills/
cp scripts/*.py ~/.claude/scripts/
cp prompts/* ~/.claude/prompts/
cp -R codex-skills/codex-teammate ~/.codex/skills/
mkdir -p ~/.claude/skills/teammate/workspace
cp ~/.claude/skills/teammate/templates/task-board-template.md ~/.claude/skills/teammate/workspace/task-board.md
```

Check the install:

```bash
python3 ~/.claude/skills/teammate/scripts/startup_diagnostics.py
```

`fail=0` means the install is complete. A warning about `Next Actor` on a fresh task board is expected.

Two settings to review before the first run:

1. **Codex model.** The model is pinned in `~/.claude/skills/codex/scripts/ask_codex.sh` (`model="..."`). Set it to a model your Codex account can use. To override it for one run, set `CODEX_MODEL=<model>`.
2. **Sandbox.** `codex_workflow.py` needs network access and writes state under `~/.claude/`, so the Claude Code Bash sandbox blocks it. Allow this one script in `~/.claude/settings.json` (`sandbox.excludedCommands` and `permissions.allow`, narrowed to the script path).

## Use

In Claude Code, type `/teammate` or ask in plain words, for example:

- "Have Codex run an execution review of this change."
- "Get a blind second opinion from Codex on this design."
- "Ask Gemini for a read-only review of `src/`."

Claude runs a preflight check, dispatches the task, verifies the result against the sources, and reports three parts: what was asked, what Codex or Gemini said, and Claude's own assessment.

Before anything goes to Gemini, `ask_gemini.py --dry-run` lists the files that would be sent. Likely secret files, symlinks and agent config folders are never sent, and a gitleaks hit stops the run.

## Tests

```bash
cd ~/.claude/skills/teammate/scripts && python3 -m pytest -q
python3 ~/.claude/scripts/codex_workflow_test.py
python3 ~/.claude/skills/teammate/scripts/ask_gemini_selftest.py
python3 -I ~/.claude/skills/codex/scripts/ask_codex_selftest.py   # about 1.5 min, uses a stub codex
```

## Layout

```
skills/teammate/        the skill: SKILL.md, ARCHITECTURE.md, scripts/, templates/
skills/codex/           support folder for scripts/ask_codex.sh (the Codex dispatch bridge)
scripts/                codex_workflow.py and helpers (install to ~/.claude/scripts/)
prompts/                prompt templates (install to ~/.claude/prompts/)
codex-skills/           the Codex-side skill (install to ~/.codex/skills/)
```

## Known limitations

- **Codex sees the whole workspace.** Nothing is filtered before Codex reads files, so `.env` and other secrets in the workspace can reach OpenAI. In write mode Codex runs commands without asking and can read files outside the workspace. For untrusted code or code with secrets, review a snapshot that holds only the needed files, with `--read-only`.
- **The Gemini filter is a denylist.** It blocks likely secret file names, some sensitive folders and gitleaks hits. Data that matches none of these (for example personal data in plain text) is still sent. Check the `--dry-run` list.
- **Output from Codex and Gemini is untrusted.** It can carry instructions planted in the reviewed code. SKILL.md tells Claude to treat it as data.
- `codex_workflow.py` does not limit `--workspace`, the number of arena rounds or parallel workers.
- Running `git diff` on an untrusted `.git` folder (from an archive, not a normal clone) can run that repository's configured filters.

## Provenance and license

This project is derived from `claude-codex-teamwork` by UIengF. That repository is now offline. A copy without a license file remains at [Charlesaitime/claude-codex-teamwork](https://github.com/Charlesaitime/claude-codex-teamwork). The upstream license could not be determined.

- New files and all modifications by `yangchenghan2515` are licensed under the [Apache License 2.0](LICENSE). The `LICENSE` file covers only these parts, not the upstream code.
- Upstream code keeps its original author's rights. Each source file's header says which case applies. See [NOTICE](NOTICE).
- If you redistribute this work, keep `NOTICE` and the file headers.

If you are the original author and have licensing concerns, please open an issue.

Not affiliated with Anthropic, OpenAI or Google.
