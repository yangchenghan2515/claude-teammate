# From claude-codex-teamwork by UIengF, licensed under Apache-2.0
# with the original author's permission (see NOTICE).
# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import argparse
import re
import sys
from collections import OrderedDict
from pathlib import Path
from typing import Iterable, List, Optional


SECTION_ALIASES = {
    "completed": "Completed",
    "complete": "Completed",
    "done": "Completed",
    "summary": "Completed",
    "完成": "Completed",
    "已完成": "Completed",
    "pending": "Pending",
    "todo": "Pending",
    "remaining": "Pending",
    "待办": "Pending",
    "待处理": "Pending",
    "decisions": "Decisions",
    "decision": "Decisions",
    "决定": "Decisions",
    "决策": "Decisions",
    "files": "Files",
    "file": "Files",
    "affected files": "Files",
    "files affected": "Files",
    "文件": "Files",
    "相关文件": "Files",
    "risks": "Risks",
    "risk": "Risks",
    "风险": "Risks",
    "questions": "Questions",
    "question": "Questions",
    "asks": "Questions",
    "疑问": "Questions",
    "问题": "Questions",
}

SECTION_ORDER = ("Completed", "Pending", "Decisions", "Files", "Risks", "Questions")
SECTION_HEADER_NAMES = sorted(SECTION_ALIASES, key=len, reverse=True)
SECTION_HEADER_PATTERN = re.compile(
    r"(?<![A-Za-z0-9_-])(?P<header>"
    + "|".join(re.escape(name) for name in SECTION_HEADER_NAMES)
    + r")\s*[:：]",
    flags=re.IGNORECASE,
)


def read_input(argv: List[str]) -> str:
    if argv:
        candidate = " ".join(argv)
        path = Path(candidate).expanduser()
        if len(argv) == 1 and path.exists() and path.is_file():
            return path.read_text(encoding="utf-8")
        return candidate
    return sys.stdin.read()


def extract_handoff(text: str) -> str:
    match = re.search(r"===HANDOFF===\s*(.*?)\s*===END===", text, flags=re.IGNORECASE | re.DOTALL)
    return match.group(1).strip() if match else ""


def canonical_section(raw_name: str) -> Optional[str]:
    normalized = raw_name.strip().strip("#*` ").lower()
    return SECTION_ALIASES.get(normalized)


def empty_sections() -> OrderedDict[str, List[str]]:
    return OrderedDict((name, []) for name in SECTION_ORDER)


def split_inline_sections(line: str) -> List[str]:
    matches = [match for match in SECTION_HEADER_PATTERN.finditer(line) if canonical_section(match.group("header"))]
    if len(matches) <= 1:
        return [line]

    parts: List[str] = []
    for index, match in enumerate(matches):
        start = match.start()
        end = matches[index + 1].start() if index + 1 < len(matches) else len(line)
        part = line[start:end].strip()
        if part:
            parts.append(part)
    return parts or [line]


def iter_logical_lines(block: str) -> Iterable[str]:
    for raw_line in block.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        for part in split_inline_sections(line):
            yield part


def parse_sections(block: str) -> OrderedDict[str, List[str]]:
    sections = empty_sections()
    current: Optional[str] = None

    for line in iter_logical_lines(block):
        header_match = re.match(r"^([A-Za-z\u4e00-\u9fff _-]+)\s*[:：]\s*(.*)$", line)
        if header_match:
            maybe_section = canonical_section(header_match.group(1))
            if maybe_section:
                current = maybe_section
                remainder = header_match.group(2).strip()
                if remainder:
                    add_item(sections[current], remainder)
                continue

        if current:
            add_item(sections[current], line)

    return sections


def add_item(items: List[str], value: str) -> None:
    cleaned = re.sub(r"^[-*]\s*", "", value).strip()
    if cleaned and cleaned.lower() not in {"none", "n/a", "无", "暂无"}:
        items.append(cleaned)


def fallback_block(text: str, tail_lines: int = 80) -> str:
    lines = [line.rstrip() for line in text.splitlines() if line.strip()]
    tail = "\n".join(lines[-tail_lines:])

    sections = parse_sections(tail)
    if any(sections[name] for name in SECTION_ORDER):
        return tail

    fallback = empty_sections()
    summary_markers = (
        "changed",
        "created",
        "updated",
        "fixed",
        "implemented",
        "modified",
        "completed",
        "done",
        "已",
        "完成",
        "创建",
        "修改",
        "修复",
        "实现",
    )
    question_markers = ("?", "？", "question", "blocked", "need", "需要", "疑问", "问题", "阻塞")

    for line in lines[-20:]:
        cleaned = re.sub(r"^[-*]\s*", "", line.strip())
        lowered = cleaned.lower()
        if any(marker in lowered for marker in question_markers):
            fallback["Questions"].append(cleaned)
        elif any(marker in lowered for marker in summary_markers):
            fallback["Completed"].append(cleaned)

    rendered: List[str] = []
    for section, items in fallback.items():
        if items:
            rendered.append(f"{section}:")
            rendered.extend(f"- {item}" for item in items)
    return "\n".join(rendered)


def has_items(sections: OrderedDict[str, List[str]]) -> bool:
    return any(sections[name] for name in SECTION_ORDER)


def render_markdown(sections: OrderedDict[str, List[str]], source: str) -> str:
    lines = ["## Handoff Summary", ""]
    questions = sections.get("Questions", [])
    if questions:
        lines.extend(["### Questions Need Reply", *[f"- {item}" for item in questions], ""])

    if source == "fallback":
        lines.extend(["> No explicit `===HANDOFF===` block found; parsed likely summary from the tail of the output.", ""])

    for name, items in sections.items():
        lines.append(f"### {name}")
        if items:
            lines.extend(f"- {item}" for item in items)
        else:
            lines.append("- None")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description="Extract a structured Codex handoff block.")
    parser.add_argument("text", nargs="*", help="Codex output text, or a single path to a UTF-8 text file.")
    args = parser.parse_args()

    source = read_input(args.text)
    block = extract_handoff(source)
    origin = "handoff"
    if not block:
        block = fallback_block(source)
        origin = "fallback"

    sections = parse_sections(block)
    if not has_items(sections):
        print("## Handoff Summary\n\nNo handoff block found.")
        return 1

    print(render_markdown(sections, origin), end="")
    return 0 if origin == "handoff" else 1


if __name__ == "__main__":
    raise SystemExit(main())
