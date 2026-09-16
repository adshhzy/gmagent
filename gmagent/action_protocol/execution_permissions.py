from __future__ import annotations

"""Explicit execution grants from the trusted IM member directory only.

``decision_authority=False`` is often an adapter default, not a deny.  A
model's ``new_intent`` classification is not proof that its author owns work.
The optional metadata policy is intentionally separate from both concepts.
"""

from typing import Any, Literal

from ..group_member_policy import member_actor_type
from .helpers import has_decision_authority

ExecutionPolicy = Literal["inherited", "own_requests", "denied"]


def trusted_execution_policy(member: dict[str, Any] | None) -> ExecutionPolicy:
    if not isinstance(member, dict):
        return "inherited"
    metadata = member.get("metadata")
    if not isinstance(metadata, dict) or "execution_authority" not in metadata:
        return "inherited"
    # Explicit invalid policy values fail closed, including booleans.  No
    # aliases, role guessing, message text, or LLM output can grant permission.
    value = metadata["execution_authority"]
    return "own_requests" if value == "own_requests" else "denied"


def can_start_new_own_request(member: dict[str, Any] | None) -> bool:
    """Permit an isolated low-risk request, not somebody else's existing work."""
    if not isinstance(member, dict) or member_actor_type(member) != "human":
        return False
    policy = trusted_execution_policy(member)
    if policy == "denied":
        return False
    return policy == "own_requests" or has_decision_authority(member)


__all__ = ["can_start_new_own_request", "trusted_execution_policy"]
