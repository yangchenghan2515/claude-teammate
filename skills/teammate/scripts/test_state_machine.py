# From claude-codex-teamwork by UIengF, licensed under Apache-2.0
# with the original author's permission (see NOTICE).
# SPDX-License-Identifier: Apache-2.0
import unittest

from state_machine import State, can_write, get_allowed_actions, state_from_string, validate_transition


class StateMachineTests(unittest.TestCase):
    def test_validate_transition(self) -> None:
        self.assertTrue(validate_transition(State.PLAN, State.EXECUTE))
        self.assertTrue(validate_transition("execute", "review"))
        self.assertFalse(validate_transition(State.PLAN, State.REVIEW))

    def test_can_write(self) -> None:
        self.assertTrue(can_write(State.PLAN, "Claude", "board"))
        self.assertTrue(can_write(State.EXECUTE, "Codex", "workspace"))
        self.assertFalse(can_write(State.REVIEW, "Codex", "steps"))

    def test_get_allowed_actions(self) -> None:
        actions = get_allowed_actions("EXECUTE", "codex")
        self.assertEqual(actions["transitions"], ["REVIEW", "BLOCKED", "PLAN_CHANGE"])
        self.assertEqual(
            actions["writes"],
            {"board": False, "steps": True, "workspace": True},
        )

    def test_state_from_string_rejects_unknown(self) -> None:
        with self.assertRaises(ValueError):
            state_from_string("unknown")


if __name__ == "__main__":
    unittest.main()
