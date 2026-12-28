# Derived from claude-codex-teamwork by UIengF, licensed under Apache-2.0
# with the original author's permission (see NOTICE).
# Modifications Copyright 2026 yangchenghan2515.
# SPDX-License-Identifier: Apache-2.0
import dataclasses
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import arena
from arena import (
    AgentOutput,
    ArenaConfig,
    ArenaRole,
    ArenaSession,
    parse_objections,
    parse_output,
)


class TestArenaRole(unittest.TestCase):
    def test_role_serialization(self):
        role = ArenaRole("architect", "design", False)
        restored = ArenaRole(**dataclasses.asdict(role))
        self.assertEqual(role, restored)

    def test_critic_flag(self):
        critic = ArenaRole("critic", "find flaws", True)
        self.assertTrue(critic.is_critic)
        self.assertFalse(ArenaRole("builder", "build", False).is_critic)


class TestPromptBuilding(unittest.TestCase):
    def setUp(self):
        roles = [
            ArenaRole("architect", "design coherence", False),
            ArenaRole("critic", "correctness gaps", True),
        ]
        self.session = ArenaSession(ArenaConfig("Implement feature", ["a.py"], roles), session_id="arena-test")

    def test_round1_contains_role(self):
        prompt = self.session._build_round1_prompt(self.session.agents[0])
        self.assertIn("architect", prompt)
        self.assertIn("design coherence", prompt)
        self.assertIn("Opponent role", prompt)

    def test_round1_contains_output_format(self):
        prompt = self.session._build_round1_prompt(self.session.agents[0])
        self.assertIn("### Recommended Solution", prompt)
        self.assertIn("### Role-Specific Analysis", prompt)
        self.assertIn("claim:", prompt)
        self.assertIn("resolution_required:", prompt)

    def test_round2_contains_snapshot(self):
        outputs = [
            AgentOutput(
                "agent-0",
                "architect",
                1,
                "raw",
                recommended_solution="Use scheduler.",
            )
        ]
        prompt = self.session._build_round2_prompt(self.session.agents[1], outputs)
        self.assertIn("Round 1 snapshot JSON", prompt)
        self.assertIn("Use scheduler", prompt)
        self.assertIn("### Revised Solution", prompt)


class TestObjectionParsing(unittest.TestCase):
    def test_parse_single_objection(self):
        text = """claim: Missing timeout handling
impact: Can hang
evidence_or_reasoning: No timeout is passed
resolution_required: Add timeout
"""
        objections = parse_objections(text)
        self.assertEqual(len(objections), 1)
        self.assertEqual(objections[0]["claim"], "Missing timeout handling")

    def test_parse_multiple_objections(self):
        text = """claim: A
impact: B
evidence_or_reasoning: C
resolution_required: D
claim: E
impact: F
evidence_or_reasoning: G
resolution_required: H
"""
        objections = parse_objections(text)
        self.assertEqual(len(objections), 2)
        self.assertEqual(objections[1]["claim"], "E")

    def test_parse_no_objections(self):
        self.assertEqual(parse_objections("No blockers."), [])


class TestSectionParsing(unittest.TestCase):
    def test_parse_recommended_solution(self):
        raw = """### Recommended Solution
Reuse parallel scheduler.

### Critique of Opponent
claim: Risk
impact: Medium
evidence_or_reasoning: Because
resolution_required: Fix
"""
        output = parse_output("agent-0", "architect", 1, raw)
        self.assertEqual(output.recommended_solution, "Reuse parallel scheduler.")
        self.assertEqual(len(output.objections), 1)

    def test_parse_empty_sections(self):
        output = parse_output("agent-0", "architect", 1, "plain text")
        self.assertEqual(output.recommended_solution, "")
        self.assertEqual(output.revised_solution, "")
        self.assertEqual(output.objections, [])


class TestArenaSession(unittest.TestCase):
    def roles(self):
        return [
            ArenaRole("architect", "design", False),
            ArenaRole("critic", "quality", True),
            ArenaRole("pragmatist", "delivery", False),
        ]

    def test_opponent_assignment(self):
        session = ArenaSession(ArenaConfig("task", [], self.roles()), session_id="arena-fixed")
        for agent in session.agents:
            self.assertEqual(len(agent.opponents), 1)
            self.assertNotEqual(agent.agent_id, agent.opponents[0])

    def test_deterministic_opponents(self):
        config = ArenaConfig("task", [], self.roles())
        first = ArenaSession(config, session_id="arena-fixed")
        second = ArenaSession(config, session_id="arena-fixed")
        self.assertEqual(
            [agent.opponents for agent in first.agents],
            [agent.opponents for agent in second.agents],
        )

    def test_full_run_mock(self):
        class FakeSpec:
            def __init__(self, **kwargs):
                self.__dict__.update(kwargs)

        round1 = [
            {"output": "### Recommended Solution\nA\n### Critique of Opponent\nclaim: X\nimpact: Y\nevidence_or_reasoning: Z\nresolution_required: R\n"},
            {"output": "### Recommended Solution\nB\n### Critique of Opponent\n"},
            {"output": "### Recommended Solution\nC\n### Critique of Opponent\n"},
        ]
        round2 = [
            {"output": "### Revised Solution\nA2\n### Response to Objections\nobjection: X\nresponse: New evidence confirms fix\nstatus: resolved\n"},
            {"output": "### Revised Solution\nB2\n### Response to Objections\n"},
            {"output": "### Revised Solution\nC2\n### Response to Objections\n"},
        ]
        with tempfile.TemporaryDirectory() as tmpdir:
            config = ArenaConfig("task", ["file.py"], self.roles(), workspace=tmpdir)
            with mock.patch.object(arena, "ParallelTaskSpec", FakeSpec), mock.patch.object(
                arena,
                "run_parallel_build_prompt",
                side_effect=[round1, round2],
            ):
                result = ArenaSession(config, session_id="arena-fixed").run()
        self.assertEqual(result.rounds_completed, 2)
        self.assertEqual(len(result.agent_outputs), 6)
        self.assertIn("Arena Report", result.final_report)


class TestCoordinatorMerge(unittest.TestCase):
    def session(self):
        return ArenaSession(
            ArenaConfig("task", [], [ArenaRole("architect", "design", False), ArenaRole("critic", "quality", True)]),
            session_id="arena-fixed",
        )

    def test_resolved_objection(self):
        session = self.session()
        objection = {
            "claim": "Missing tests",
            "impact": "Regression risk",
            "evidence_or_reasoning": "No tests mentioned",
            "resolution_required": "Add tests",
        }
        outputs = [
            AgentOutput("agent-0", "architect", 1, "", recommended_solution="A", objections=[objection]),
            AgentOutput(
                "agent-1",
                "critic",
                2,
                "",
                revised_solution="B",
                objection_responses=[
                    {
                        "objection": "Missing tests",
                        "response": "New evidence: test_arena covers it",
                        "status": "resolved",
                    }
                ],
            ),
        ]
        result = session._coordinator_merge(outputs, [objection], 0.1)
        self.assertEqual(result.blocking_objections[0]["status"], "resolved")

    def test_unresolved_minority_report(self):
        session = self.session()
        objection = {
            "claim": "Unsafe merge",
            "impact": "Breaks callers",
            "evidence_or_reasoning": "Unknown API",
            "resolution_required": "Verify API",
        }
        outputs = [
            AgentOutput("agent-0", "architect", 1, "", recommended_solution="A", objections=[objection]),
            AgentOutput(
                "agent-1",
                "critic",
                2,
                "",
                revised_solution="B",
                objection_responses=[
                    {
                        "objection": "Unsafe merge",
                        "response": "I disagree",
                        "status": "unresolved",
                    }
                ],
            ),
        ]
        result = session._coordinator_merge(outputs, [objection], 0.1)
        self.assertEqual(result.blocking_objections[0]["status"], "unresolved minority report")
        self.assertIn("Minority Reports", result.final_report)

    def test_merge_dedupes_identical_agent_outputs(self):
        session = self.session()
        objection = {
            "claim": "Dup claim",
            "impact": "Dup impact",
            "evidence_or_reasoning": "Dup evidence",
            "resolution_required": "Dup fix",
        }
        outputs = [
            AgentOutput(
                f"agent-{index}",
                f"role-{index}",
                1,
                "same raw",
                recommended_solution="Same solution text",
                objections=[dict(objection)],
            )
            for index in range(3)
        ]
        result = session._coordinator_merge(outputs, [dict(objection) for _ in range(3)], 0.1)
        self.assertEqual(result.final_report.count("Same solution text"), 1)
        self.assertEqual(len(result.blocking_objections), 1)

    def test_merge_keeps_distinct_outputs(self):
        session = self.session()
        outputs = [
            AgentOutput("agent-0", "architect", 1, "raw a", recommended_solution="Solution A"),
            AgentOutput("agent-1", "critic", 1, "raw b", recommended_solution="Solution B"),
        ]
        result = session._coordinator_merge(outputs, [], 0.1)
        self.assertIn("Solution A", result.final_report)
        self.assertIn("Solution B", result.final_report)

    def test_agent_failure_handling(self):
        session = self.session()
        outputs = [
            AgentOutput("agent-0", "architect", 1, "", recommended_solution="Keep going"),
            AgentOutput("agent-1", "critic", 1, "error", failed=True),
        ]
        result = session._coordinator_merge(outputs, [], 0.1)
        self.assertIn("Keep going", result.final_report)
        self.assertIn("failed", result.final_report)


if __name__ == "__main__":
    unittest.main()
