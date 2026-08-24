from __future__ import annotations

"""Typed user-expression evidence shared by policy and validators.

The helpers never inspect message text and never decide an action.  They
bridge stored V6.4 trigger fields to the V6.5 fact-only contract while old
snapshots remain readable.
"""

from typing import Any


_LEGACY_TO_V65 = {
    "none": "none",
    "explicit_agent_handoff": "explicit_agent_handoff",
    "explicit_start": "explicit_start_request",
    "explicit_continue": "explicit_continue_request",
    "explicit_no_wait": "explicit_no_wait_request",
    "actual_reschedule": "actual_reschedule_request",
    "deadline_only": "deadline_only",
    "approval_only": "approval_only",
}
_START_EVIDENCE = {
    "explicit_agent_handoff",
    "explicit_start_request",
    "explicit_continue_request",
    "explicit_no_wait_request",
    "actual_reschedule_request",
}


def commitment_evidence(delta: Any) -> frozenset[str]:
    values = {
        str(item)
        for item in (getattr(delta, "commitment_evidence", ()) or ())
        if str(item)
    }
    if values and values != {"none"}:
        return frozenset(values)
    legacy = {
        _LEGACY_TO_V65.get(str(item), str(item))
        for item in (getattr(delta, "execution_triggers", ()) or ())
        if str(item)
    }
    if not legacy:
        singular = str(getattr(delta, "execution_trigger", "none") or "none")
        legacy = {_LEGACY_TO_V65.get(singular, singular)}
    return frozenset(legacy or values or {"none"})


def has_start_request(delta: Any) -> bool:
    return bool(commitment_evidence(delta).intersection(_START_EVIDENCE))


def has_no_wait_request(delta: Any) -> bool:
    return "explicit_no_wait_request" in commitment_evidence(delta)


def has_explicit_agent_handoff(delta: Any) -> bool:
    return (
        getattr(delta, "execution_commitment", "none") == "agent_handoff"
        and "explicit_agent_handoff" in commitment_evidence(delta)
    )


__all__ = [
    "commitment_evidence",
    "has_explicit_agent_handoff",
    "has_no_wait_request",
    "has_start_request",
]
