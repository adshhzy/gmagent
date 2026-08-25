from __future__ import annotations

"""Typed detection of an upstream-observed ambiguous work identity.

Ambiguity is evidence supplied to the Action Arbiter, not an automatic order
to interrupt the group.  The Arbiter may ask when the user needs GM to choose
a target, or stay silent while humans are already resolving the reference.
"""

from .contracts import SemanticObservation


def has_blocking_reference_ambiguity(
    observation: SemanticObservation,
) -> bool:
    """Use typed candidate links; never infer ambiguity from natural language."""

    candidates = {
        (item.link_type, item.link_id)
        for item in observation.context_links
        if item.relation == "asks_about" and item.link_id
    }
    return len(candidates) >= 2


__all__ = ["has_blocking_reference_ambiguity"]
