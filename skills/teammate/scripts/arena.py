#!/usr/bin/env python3
# Derived from claude-codex-teamwork by UIengF, licensed under Apache-2.0
# with the original author's permission (see NOTICE).
# Modifications Copyright 2026 yangchenghan2515.
# SPDX-License-Identifier: Apache-2.0
"""Arena Mode: autonomous debate across multiple Codex instances."""

from __future__ import annotations

import argparse
import dataclasses
import json
import random
import re
import secrets
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any


SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

try:
    from parallel_scheduler import ParallelTaskSpec, run_parallel_build_prompt
except ImportError:  # pragma: no cover - import path fallback for direct execution
    try:
        from parallel_scheduler import ParallelTaskSpec, run_parallel as run_parallel_build_prompt
    except ImportError:
        ParallelTaskSpec = None  # type: ignore[assignment]
        run_parallel_build_prompt = None  # type: ignore[assignment]


SECTION_PATTERN = re.compile(r"^###\s+(.+?)\s*$", re.MULTILINE)


def _normalize_msys_path(path: str) -> str:
    """Convert msys/Git Bash paths like /c/Users/... to C:\\Users\\..., and
    codex-CLI-on-macOS backslash-Unix paths like \\Users\\foo to /Users/foo.

    The second case works around an upstream codex_core quirk: on macOS the
    ParallelTaskResult.output_path is emitted with backslash separators for
    what is really a POSIX path. Without this branch, Path() treats it as a
    relative path, exists() returns False, and arena loses the agent output.
    """
    if not path:
        return path
    if path.startswith("/") and len(path) > 2 and path[2] == "/":
        drive = path[1].upper()
        rest = path[2:].replace("/", "\\")
        return f"{drive}:{rest}"
    if path.startswith("\\") and not path.startswith("\\\\"):
        return path.replace("\\", "/")
    return path


def _read_output_path(output_path: str) -> str:
    """Read Codex output from file path, handling msys path conversion."""
    if not output_path:
        return ""
    normalized = _normalize_msys_path(output_path)
    p = Path(normalized)
    if p.exists():
        try:
            return p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            pass
    # Try original path
    p = Path(output_path)
    if p.exists():
        try:
            return p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            pass
    return ""
OBJECTION_PATTERN = re.compile(
    r"claim:\s*(.+?)\n"
    r"impact:\s*(.+?)\n"
    r"evidence_or_reasoning:\s*(.+?)\n"
    r"resolution_required:\s*(.+?)(?:\n|$)",
    re.DOTALL | re.IGNORECASE,
)


@dataclass
class ArenaRole:
    name: str
    perspective: str
    is_critic: bool


@dataclass
class ArenaAgentSpec:
    agent_id: str
    role: ArenaRole
    opponents: list[str] = field(default_factory=list)


@dataclass
class ArenaConfig:
    task: str
    files: list[str]
    roles: list[ArenaRole]
    max_rounds: int = 2
    timeout: int = 300
    workspace: str | None = None
    read_only: bool = True


@dataclass
class AgentOutput:
    agent_id: str
    role_name: str
    round_num: int
    raw_output: str
    recommended_solution: str = ""
    critique: str = ""
    objections: list[dict[str, str]] = field(default_factory=list)
    revised_solution: str = ""
    objection_responses: list[dict[str, str]] = field(default_factory=list)
    failed: bool = False


@dataclass
class ArenaResult:
    session_id: str
    final_report: str
    agent_outputs: list[AgentOutput]
    blocking_objections: list[dict[str, Any]]
    rounds_completed: int
    elapsed: float


def _slug(value: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9_.-]+", "-", value.strip()).strip("-")
    return slug or "agent"


def _dedupe(items: list, key) -> list:
    seen: set = set()
    kept = []
    for item in items:
        marker = key(item)
        if marker not in seen:
            seen.add(marker)
            kept.append(item)
    return kept


def _section_map(text: str) -> dict[str, str]:
    matches = list(SECTION_PATTERN.finditer(text or ""))
    sections: dict[str, str] = {}
    for index, match in enumerate(matches):
        start = match.end()
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        sections[match.group(1).strip().lower()] = text[start:end].strip()
    return sections


def parse_objections(text: str) -> list[dict[str, str]]:
    objections: list[dict[str, str]] = []
    for match in OBJECTION_PATTERN.finditer(text or ""):
        objections.append(
            {
                "claim": match.group(1).strip(),
                "impact": match.group(2).strip(),
                "evidence_or_reasoning": match.group(3).strip(),
                "resolution_required": match.group(4).strip(),
            }
        )
    return objections


def parse_objection_responses(text: str) -> list[dict[str, str]]:
    responses: list[dict[str, str]] = []
    chunks = re.split(r"\n\s*-\s+|\n\s*\d+\.\s+", "\n" + (text or ""))
    pattern = re.compile(
        r"objection:\s*(.+?)\nresponse:\s*(.+?)\nstatus:\s*(.+?)(?:\n|$)",
        re.DOTALL | re.IGNORECASE,
    )
    for chunk in chunks:
        match = pattern.search(chunk)
        if match:
            responses.append(
                {
                    "objection": match.group(1).strip(),
                    "response": match.group(2).strip(),
                    "status": match.group(3).strip(),
                }
            )
    if not responses:
        for match in pattern.finditer(text or ""):
            responses.append(
                {
                    "objection": match.group(1).strip(),
                    "response": match.group(2).strip(),
                    "status": match.group(3).strip(),
                }
            )
    return responses


def parse_output(agent_id: str, role_name: str, round_num: int, raw_output: str) -> AgentOutput:
    sections = _section_map(raw_output)
    output = AgentOutput(agent_id=agent_id, role_name=role_name, round_num=round_num, raw_output=raw_output)
    output.recommended_solution = sections.get("recommended solution", "")
    output.critique = sections.get("critique of opponent", "")
    objection_text = output.critique or raw_output
    output.objections = parse_objections(objection_text)
    output.revised_solution = sections.get("revised solution", "")
    output.objection_responses = parse_objection_responses(sections.get("response to objections", ""))
    return output


class ArenaSession:
    def __init__(self, config: ArenaConfig, session_id: str | None = None):
        if not config.roles:
            raise ValueError("ArenaConfig.roles must contain at least one role")
        self.config = config
        self.session_id = session_id or f"arena-{datetime.now():%Y%m%d-%H%M%S}-{secrets.token_hex(4)}"
        self.workspace = Path(config.workspace).resolve() if config.workspace else Path.cwd().resolve()
        self.arena_dir = self.workspace / ".arena" / self.session_id
        self.snapshot_dir = self.arena_dir / "phase_snapshots"
        self.agents = [
            ArenaAgentSpec(agent_id=f"agent-{index}", role=role)
            for index, role in enumerate(config.roles)
        ]
        self._assign_opponents()

    def _assign_opponents(self) -> None:
        ids = [agent.agent_id for agent in self.agents]
        rng = random.Random(self.session_id)
        for agent in self.agents:
            candidates = [agent_id for agent_id in ids if agent_id != agent.agent_id]
            agent.opponents = [rng.choice(candidates)] if candidates else []

    def run(self) -> ArenaResult:
        started = time.time()
        self.snapshot_dir.mkdir(parents=True, exist_ok=True)
        self._write_metadata()
        all_outputs: list[AgentOutput] = []
        rounds_completed = 0
        for round_num in range(1, self.config.max_rounds + 1):
            results = self._run_round(round_num, all_outputs)
            all_outputs.extend(results)
            self._write_snapshot(round_num, results)
            rounds_completed = round_num
        elapsed = time.time() - started
        objections = [obj for output in all_outputs for obj in output.objections]
        result = self._coordinator_merge(all_outputs, objections, elapsed)
        result.rounds_completed = rounds_completed
        self._write_final_report(result)
        return result

    def _run_round(self, round_num: int, all_outputs: list[AgentOutput]) -> list[AgentOutput]:
        if run_parallel_build_prompt is None or ParallelTaskSpec is None:
            raise RuntimeError("parallel_scheduler.run_parallel_build_prompt is unavailable")
        specs = []
        for agent in self.agents:
            prompt = self._build_prompt(agent, round_num, all_outputs)
            spec = self._make_task_spec(agent, round_num, prompt)
            specs.append(spec)
        raw_results = run_parallel_build_prompt(specs, timeout=self.config.timeout)
        return self._normalize_parallel_results(raw_results, round_num)

    def _make_task_spec(self, agent: ArenaAgentSpec, round_num: int, prompt: str) -> Any:
        task_id = f"{agent.agent_id}-round-{round_num}"
        return ParallelTaskSpec(
            task_id=task_id,
            template="research",
            task=self.config.task,
            files=self.config.files,
            read_only=self.config.read_only,
            workspace=str(self.workspace),
            prompt_text=prompt,
        )

    def _normalize_parallel_results(self, raw_results: Any, round_num: int) -> list[AgentOutput]:
        if isinstance(raw_results, dict):
            iterable = raw_results.items()
        else:
            iterable = enumerate(raw_results or [])
        outputs: list[AgentOutput] = []
        by_id = {agent.agent_id: agent for agent in self.agents}
        for key, value in iterable:
            agent_id = str(key)
            if isinstance(key, int):
                agent_id = self.agents[key].agent_id if key < len(self.agents) else f"agent-{key}"
            elif "-round-" in agent_id:
                agent_id = agent_id.split("-round-", 1)[0]
            agent = by_id.get(agent_id)
            role_name = agent.role.name if agent else agent_id
            raw_output = ""
            failed = False
            if isinstance(value, AgentOutput):
                outputs.append(value)
                continue
            if isinstance(value, dict):
                raw_output = str(value.get("output") or value.get("stdout") or value.get("raw_output") or "")
                failed = bool(value.get("failed") or value.get("returncode", 0))
                op = value.get("output_path", "")
                raw_output = _read_output_path(op) or raw_output
            else:
                op = getattr(value, "output_path", "")
                raw_output = _read_output_path(op) or str(value)
                failed = bool(getattr(value, "failed", False) or getattr(value, "returncode", 0))
            parsed = parse_output(agent_id, role_name, round_num, raw_output)
            parsed.failed = failed
            outputs.append(parsed)
        return outputs

    def _build_prompt(self, agent: ArenaAgentSpec, round_num: int, all_outputs: list[AgentOutput]) -> str:
        if round_num <= 1:
            return self._build_round1_prompt(agent)
        return self._build_round2_prompt(agent, all_outputs)

    def _build_round1_prompt(self, agent: ArenaAgentSpec) -> str:
        opponent_roles = self._opponent_role_names(agent)
        files = "\n".join(f"- {path}" for path in self.config.files) or "- None"
        return f"""You are participating in Arena Mode as {agent.role.name}.

Perspective:
{agent.role.perspective}

Task:
{self.config.task}

Relevant files:
{files}

Opponent role(s): {', '.join(opponent_roles) or 'None'}

Return markdown using exactly these sections:
### Recommended Solution
Your concrete proposed implementation or decision.

### Role-Specific Analysis
Analyze the task from your assigned perspective.

### Critique of Opponent
For each blocking objection, use this exact field format:
claim: ...
impact: ...
evidence_or_reasoning: ...
resolution_required: ...

### Summary
Briefly summarize your position.
"""

    def _build_round2_prompt(self, agent: ArenaAgentSpec, all_outputs: list[AgentOutput]) -> str:
        snapshot = [dataclasses.asdict(output) for output in all_outputs]
        opponent_objections = [
            objection
            for output in all_outputs
            if output.round_num == 1 and output.agent_id in agent.opponents
            for objection in output.objections
        ]
        return f"""You are participating in Arena Mode as {agent.role.name}.

Perspective:
{agent.role.perspective}

Task:
{self.config.task}

Round 1 snapshot JSON:
```json
{json.dumps(snapshot, ensure_ascii=False, indent=2)}
```

Opponent objections directed at you:
```json
{json.dumps(opponent_objections, ensure_ascii=False, indent=2)}
```

Return markdown using exactly these sections:
### Revised Solution
Update your proposal after considering the full Round 1 snapshot.

### Response to Objections
For each objection, use this exact field format:
objection: ...
response: ...
status: resolved|unresolved

### Final Summary
Briefly summarize your final position.
"""

    def _opponent_role_names(self, agent: ArenaAgentSpec) -> list[str]:
        role_by_id = {item.agent_id: item.role.name for item in self.agents}
        return [role_by_id[opponent] for opponent in agent.opponents if opponent in role_by_id]

    def _coordinator_merge(
        self,
        all_outputs: list[AgentOutput],
        objections: list[dict[str, str]],
        elapsed: float,
    ) -> ArenaResult:
        round1 = [output for output in all_outputs if output.round_num == 1 and not output.failed]
        round2 = [output for output in all_outputs if output.round_num >= 2 and not output.failed]
        objections = _dedupe(objections, key=lambda obj: tuple(sorted(obj.items())))
        blocking = self._classify_objections(objections, round2)
        candidates = [(output.revised_solution or output.recommended_solution).strip() for output in round2 or round1]
        candidates = [item for item in candidates if item]
        consensus_items = _dedupe(candidates, key=lambda item: item)
        if len(consensus_items) < len(candidates):
            # Distinct roles never produce byte-identical long text on their own.
            print(
                f"[Arena] WARNING: collapsed {len(candidates) - len(consensus_items)} duplicate agent solution(s) in merge; "
                "identical outputs usually mean an infra fault (e.g. output-path collision), not real consensus",
                file=sys.stderr,
            )
        consensus = "\n\n".join(consensus_items) or "No successful agent output was produced."
        report = self._render_final_report(all_outputs, consensus, blocking, elapsed)
        return ArenaResult(
            session_id=self.session_id,
            final_report=report,
            agent_outputs=all_outputs,
            blocking_objections=blocking,
            rounds_completed=0,
            elapsed=elapsed,
        )

    def _classify_objections(
        self,
        objections: list[dict[str, str]],
        round2: list[AgentOutput],
    ) -> list[dict[str, Any]]:
        responses = [response for output in round2 for response in output.objection_responses]
        blocking: list[dict[str, Any]] = []
        for objection in objections:
            claim = objection.get("claim", "")
            matching = [response for response in responses if claim and claim.lower() in response.get("objection", "").lower()]
            if not matching:
                blocking.append({**objection, "status": "unresolved minority report", "response": ""})
                continue
            response_text = " ".join(item.get("response", "") for item in matching)
            status_text = " ".join(item.get("status", "") for item in matching).lower()
            has_new_evidence = bool(re.search(r"\b(new evidence|evidence|confirmed|fixed|changed|updated|accept|agree)\b", response_text + " " + status_text, re.I))
            is_resolved = bool(re.search(r"\bresolved\b", status_text)) and not re.search(r"\bunresolved\b", status_text)
            if is_resolved or has_new_evidence:
                blocking.append({**objection, "status": "resolved", "response": response_text})
            else:
                blocking.append({**objection, "status": "unresolved minority report", "response": response_text})
        return blocking

    def _render_final_report(
        self,
        all_outputs: list[AgentOutput],
        consensus: str,
        blocking: list[dict[str, Any]],
        elapsed: float,
    ) -> str:
        unresolved = [item for item in blocking if item.get("status") != "resolved"]
        lines = [
            f"# Arena Report: {self.session_id}",
            "",
            f"Elapsed: {elapsed:.2f}s",
            f"Rounds completed: {self.config.max_rounds}",
            "",
            "## Consensus / Merged Solution",
            consensus,
            "",
            "## Objection Status",
        ]
        if blocking:
            for item in blocking:
                lines.extend(
                    [
                        f"- {item.get('status', 'unknown')}: {item.get('claim', '')}",
                        f"  Impact: {item.get('impact', '')}",
                    ]
                )
        else:
            lines.append("- None")
        lines.extend(["", "## Minority Reports"])
        if unresolved:
            for item in unresolved:
                lines.append(f"- {item.get('claim', '')}: {item.get('response', '') or item.get('resolution_required', '')}")
        else:
            lines.append("- None")
        lines.extend(["", "## Agent Outputs"])
        for output in all_outputs:
            status = "failed" if output.failed else "ok"
            lines.append(f"- {output.agent_id} ({output.role_name}) round {output.round_num}: {status}")
        return "\n".join(lines).rstrip() + "\n"

    def _write_metadata(self) -> None:
        metadata = {
            "session_id": self.session_id,
            "task": self.config.task,
            "files": self.config.files,
            "roles": [dataclasses.asdict(role) for role in self.config.roles],
            "max_rounds": self.config.max_rounds,
            "timeout": self.config.timeout,
            "workspace": str(self.workspace),
            "read_only": self.config.read_only,
            "agents": [dataclasses.asdict(agent) for agent in self.agents],
        }
        (self.arena_dir / "metadata.json").write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")

    def _write_snapshot(self, round_num: int, results: list[AgentOutput]) -> None:
        payload = [dataclasses.asdict(result) for result in results]
        path = self.snapshot_dir / f"round_{round_num}.json"
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    def _write_final_report(self, result: ArenaResult) -> None:
        (self.arena_dir / "final_report.md").write_text(result.final_report, encoding="utf-8")


def default_roles(count: int) -> list[ArenaRole]:
    base = [
        ArenaRole("architect", "Focus on design coherence, interfaces, maintainability, and integration risk.", False),
        ArenaRole("critic", "Find correctness gaps, missing evidence, edge cases, and unsafe assumptions.", True),
        ArenaRole("pragmatist", "Prefer simple implementation steps, compatibility, testability, and delivery risk.", False),
        ArenaRole("performance", "Evaluate runtime cost, concurrency, scalability, and resource use.", False),
        ArenaRole("security", "Evaluate security, privacy, data exposure, and abuse resistance.", True),
    ]
    if count <= len(base):
        return base[:count]
    roles = list(base)
    for index in range(len(base), count):
        roles.append(ArenaRole(f"agent-{index}", "Provide an independent engineering review of the task.", False))
    return roles


def roles_from_json(value: str | None, agent_count: int) -> list[ArenaRole]:
    if not value:
        return default_roles(agent_count)
    data = json.loads(value)
    roles = [ArenaRole(**item) for item in data]
    return roles[:agent_count] if agent_count else roles


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run Arena Mode autonomous debate.")
    parser.add_argument("--task", required=True, help="Task description")
    parser.add_argument("--files", nargs="*", default=[], help="Relevant files")
    parser.add_argument("--agents", type=int, default=3, help="Number of agents")
    parser.add_argument("--roles-json", default=None, help="JSON role definitions")
    parser.add_argument("--rounds", type=int, default=2, help="Debate rounds")
    parser.add_argument("--timeout", type=int, default=300, help="Timeout in seconds")
    parser.add_argument("--output", default=None, help="Optional report output path")
    parser.add_argument("--workspace", default=None, help="Working directory")
    args = parser.parse_args(argv)

    roles = roles_from_json(args.roles_json, args.agents)
    config = ArenaConfig(
        task=args.task,
        files=args.files,
        roles=roles,
        max_rounds=args.rounds,
        timeout=args.timeout,
        workspace=args.workspace,
    )
    session = ArenaSession(config)
    result = session.run()
    if args.output:
        Path(args.output).write_text(result.final_report, encoding="utf-8")
    else:
        print(result.final_report)
    # Always print session location to stderr so the user knows where debate artifacts are
    print(f"\n[Arena] Session: {result.session_id}", file=sys.stderr)
    print(f"[Arena] Debate artifacts saved to: {session.arena_dir}", file=sys.stderr)
    print(f"[Arena] Rounds: {result.rounds_completed}, Elapsed: {result.elapsed:.1f}s", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
