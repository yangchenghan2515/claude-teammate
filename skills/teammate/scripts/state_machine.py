# From claude-codex-teamwork by UIengF, licensed under Apache-2.0
# with the original author's permission (see NOTICE).
# SPDX-License-Identifier: Apache-2.0
"""State machine rules for teammate collaboration protocol."""

from __future__ import annotations

import enum


class State(enum.Enum):
    PLAN = "PLAN"
    EXECUTE = "EXECUTE"
    REVIEW = "REVIEW"
    BLOCKED = "BLOCKED"
    PLAN_CHANGE = "PLAN_CHANGE"


TRANSITIONS = {
    State.PLAN: [State.EXECUTE, State.BLOCKED],
    State.EXECUTE: [State.REVIEW, State.BLOCKED, State.PLAN_CHANGE],
    State.REVIEW: [State.PLAN, State.EXECUTE, State.BLOCKED],
    State.BLOCKED: [State.PLAN],
    State.PLAN_CHANGE: [State.PLAN, State.EXECUTE],
}


OWNERSHIP = {
    State.PLAN: {"board": "both", "steps": "both", "workspace": "none"},
    State.EXECUTE: {"board": "claude", "steps": "codex", "workspace": "codex"},
    State.REVIEW: {"board": "claude", "steps": "none", "workspace": "none"},
    State.BLOCKED: {"board": "both", "steps": "none", "workspace": "none"},
    State.PLAN_CHANGE: {"board": "both", "steps": "none", "workspace": "none"},
}


def state_from_string(s: str) -> State:
    """Parse a protocol state name."""

    normalized = s.strip().upper()
    try:
        return State(normalized)
    except ValueError as exc:
        raise ValueError(f"unknown protocol state: {s}") from exc


def validate_transition(from_state: State | str, to_state: State | str) -> bool:
    """Return whether the state transition is explicitly allowed."""

    source = state_from_string(from_state) if isinstance(from_state, str) else from_state
    target = state_from_string(to_state) if isinstance(to_state, str) else to_state
    return target in TRANSITIONS.get(source, [])


def can_write(state: State | str, actor: str, target: str) -> bool:
    """Return whether actor may write the target in the given state."""

    protocol_state = state_from_string(state) if isinstance(state, str) else state
    actor_name = actor.strip().lower()
    target_name = target.strip().lower()
    owner = OWNERSHIP.get(protocol_state, {}).get(target_name)
    if owner is None:
        raise ValueError(f"unknown write target: {target}")
    if owner == "both":
        return actor_name in {"claude", "codex"}
    if owner == "none":
        return False
    return actor_name == owner


def get_allowed_actions(state: State | str, actor: str) -> dict[str, object]:
    """Return transitions and write targets currently available to actor."""

    protocol_state = state_from_string(state) if isinstance(state, str) else state
    return {
        "transitions": [next_state.value for next_state in TRANSITIONS[protocol_state]],
        "writes": {
            target: can_write(protocol_state, actor, target)
            for target in OWNERSHIP[protocol_state]
        },
    }


__all__ = [
    "State",
    "TRANSITIONS",
    "OWNERSHIP",
    "validate_transition",
    "can_write",
    "get_allowed_actions",
    "state_from_string",
]
