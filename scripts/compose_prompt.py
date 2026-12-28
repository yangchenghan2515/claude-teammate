# From claude-codex-teamwork by UIengF, licensed under Apache-2.0
# with the original author's permission (see NOTICE).
# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from typing import Dict, Iterable, List, Optional


VALID_TEMPLATES = {"implement", "refactor", "fix", "test", "research", "serial"}
VALID_INTENTS = {"implement", "refactor", "fix", "test", "research"}


def prompt_dir() -> Path:
    return Path.home() / ".claude" / "prompts"


def read_text(path: Path, label: str) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise FileNotFoundError(f"{label} not found: {path}")
    except OSError as exc:
        raise RuntimeError(f"failed to read {label}: {path}") from exc


def template_path(name: str, use_zh: bool) -> Path:
    suffix = "-zh" if use_zh else ""
    path = prompt_dir() / f"{name}{suffix}.md"
    if not path.exists():
        language = "Chinese" if use_zh else "English"
        available = ", ".join(sorted(item.name for item in prompt_dir().glob("*.md")))
        raise FileNotFoundError(
            f"{language} template for '{name}' does not exist: {path}\n"
            f"Available templates in {prompt_dir()}: {available or 'none'}"
        )
    return path


def render_list(values: Iterable[str], empty: str = "None") -> str:
    clean = [value.strip() for value in values if value and value.strip()]
    if not clean:
        return empty
    return "\n".join(f"- {value}" for value in clean)


def context_lines(args: argparse.Namespace) -> List[str]:
    repo = args.repo.strip() if args.repo else "Not specified"
    files = render_list(args.files or [])
    refs = render_list(args.refs or [])
    constraints = args.constraints.strip() if args.constraints else "Follow repository instructions and task scope."
    return [
        f"- Repo: {repo}",
        "- Relevant files:",
        files,
        "- References:",
        refs,
        f"- Constraints: {constraints}",
    ]


def replacements(args: argparse.Namespace) -> Dict[str, str]:
    task = args.task.strip()
    refs = render_list(args.refs or [])
    files = render_list(args.files or [])
    return {
        "task": task,
        "repo": args.repo.strip() if args.repo else "Not specified",
        "files": files,
        "refs": refs,
        "references": refs,
        "constraints": args.constraints.strip() if args.constraints else "Follow repository instructions and task scope.",
        "context": "\n".join(context_lines(args)),
    }


def replace_placeholders(text: str, values: Dict[str, str]) -> str:
    for key, value in values.items():
        text = text.replace("{{" + key + "}}", value)
    return text


def replace_tag_body(text: str, tag: str, body: str) -> str:
    pattern = re.compile(rf"(<{tag}>\s*)(.*?)(\s*</{tag}>)", flags=re.DOTALL)
    if not pattern.search(text):
        return text
    return pattern.sub(lambda match: f"{match.group(1)}\n{body.strip()}\n{match.group(3)}", text, count=1)


def fill_template(text: str, args: argparse.Namespace) -> str:
    values = replacements(args)
    text = replace_placeholders(text, values)
    text = replace_tag_body(text, "task", values["task"])
    text = replace_tag_body(text, "context", values["context"])
    return text.rstrip()


def consult_instructions(mode: str) -> str:
    board_path = Path.home() / ".claude" / "skills" / "teammate" / "workspace" / "task-board.md"
    return "\n".join(
        [
            "## Consult Channel",
            "",
            "If you are blocked, need a decision, or need Claude to review a tradeoff, ask through this channel:",
            "",
            "```bash",
            "python ~/.claude/skills/teammate/scripts/consult_claude.py \\",
            f"  --mode {mode} \\",
            f"  --board \"{board_path}\" \\",
            '  "Your question or request"',
            "```",
            "",
            "Use the consult channel only for questions that materially affect correctness, scope, or implementation direction.",
        ]
    )


def compose(args: argparse.Namespace) -> str:
    if args.name not in VALID_TEMPLATES:
        valid = ", ".join(sorted(VALID_TEMPLATES))
        raise ValueError(f"unknown template '{args.name}'. Expected one of: {valid}")

    actual_name = args.name
    if args.name == "serial" and args.intent:
        if args.intent not in VALID_INTENTS:
            valid = ", ".join(sorted(VALID_INTENTS))
            raise ValueError(f"unknown serial intent '{args.intent}'. Expected one of: {valid}")
        actual_name = args.intent

    body = fill_template(read_text(template_path(actual_name, args.zh), "template"), args)
    footer = read_text(prompt_dir() / "_handoff-footer.md", "handoff footer").rstrip()
    return "\n\n".join([body, footer, consult_instructions(args.mode)]).rstrip() + "\n"


def write_output(path: Path, content: str) -> None:
    path = path.expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8", newline="\n")


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Compose a Codex prompt from a ~/.claude prompt template.")
    parser.add_argument("name", help="Template name: serial, implement, refactor, fix, test, or research.")
    parser.add_argument("--intent", choices=sorted(VALID_INTENTS), default=None, help="Intent used by the serial template.")
    parser.add_argument("--task", "-t", required=True, help="Task description.")
    parser.add_argument("--files", "-f", action="append", default=[], help="Relevant file path. Can be repeated.")
    parser.add_argument("--repo", "-r", default="", help="Repository name or root.")
    parser.add_argument("--refs", "-R", action="append", default=[], help="Reference information. Can be repeated.")
    parser.add_argument("--constraints", "-C", default="", help="Additional constraints.")
    parser.add_argument("--zh", action="store_true", help="Use the Chinese template variant, e.g. implement-zh.md.")
    parser.add_argument("--output", "-o", help="Write the composed prompt to this file instead of stdout.")
    parser.add_argument("--mode", "-m", default="teammate-consult", help="consult_claude.py mode for the appended consult channel.")
    args = parser.parse_args(argv)

    try:
        content = compose(args)
        if args.output:
            write_output(Path(args.output), content)
        else:
            sys.stdout.buffer.write(content.encode("utf-8"))
        return 0
    except (FileNotFoundError, RuntimeError, ValueError) as exc:
        print(f"compose_prompt.py: error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
