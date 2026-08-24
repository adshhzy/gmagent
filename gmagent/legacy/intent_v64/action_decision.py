from __future__ import annotations

"""Compatibility facade for the V6.2 single Action Arbiter."""

from .action_arbiter import (
    ACTION_ARBITER_INSTRUCTIONS as ACTION_DECISION_INSTRUCTIONS,
    ACTION_ARBITER_SCHEMA as ACTION_DECISION_SCHEMA,
    ActionArbiterDecision as ActionDecision,
    arbitrate_action as decide_actions,
    build_action_arbiter_payload as build_action_decision_payload,
    needs_action_arbitration as needs_action_decision,
)

__all__ = [
    "ACTION_DECISION_INSTRUCTIONS",
    "ACTION_DECISION_SCHEMA",
    "ActionDecision",
    "build_action_decision_payload",
    "decide_actions",
    "needs_action_decision",
]
