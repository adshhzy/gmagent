"""Durable, non-executable records of rejected or unavailable decisions.

GF-31: failure text is opaque data, not permission for a second parser to infer
people, quantities, negation, or unfinished actions. Structured scope may only
come from a fully validated proposal. Unknown and legacy text is retained until
an explicitly addressed withdrawal; it is never replayed on confirmation.
"""
from __future__ import annotations

from copy import deepcopy


def _literal_member_objects(clause):
    """Inert compatibility hook: source prose no longer creates pending people."""
    return None


def _quantity_targets(text):
    """Inert compatibility hook: quantity subjects must be model-declared."""
    return set()


def _agent_quantity_only(clause):
    """Legacy pending prose cannot establish an Agent quantity or count base."""
    return False


def pending_requirement(context, edit):
    """Record failure without turning an error code into a semantic decision.

    Once parsing/validation fails, retain the complete source under one opaque
    record regardless of its wording. This uniform failure policy does not
    classify the source as an add/remove/count request.
    """
    if edit.action != "clarify":
        return None
    metrics = edit.semantic_metrics
    if metrics.get("constraintField"):
        from .participant_field_constraints import pending_constraint
        return pending_constraint(context, metrics["constraintField"], metrics.get("decisionAudit"))
    from .participant_quantity_requirements import from_state_rejection
    structured = from_state_rejection(context, edit)
    if structured is not None:
        return structured
    code = metrics.get("rejectionCode")
    audit = metrics.get("decisionAudit")
    rejected = isinstance(audit, dict) and audit.get("outcome") == "rejected"
    if not (rejected or metrics.get("failureCategory") or code in {
            "name", "identity", "count", "count_base", "proposal", "evidence", "protocol"}):
        return None
    source = context.text.strip()
    if not source:
        return None
    text = source[:1600]
    return {"text": text, "originalText": text, "reason": "unresolved",
            "messageId": context.message_id, "opaque": True,
            "sourceFailureCode": code or metrics.get("failureCategory") or "rejected",
            "sourceTruncated": len(source) > 1600}


def resolve_requirements(requirements, context, edit, resolver):
    """Resolve explicit stored scope from accepted edits, never from new prose.

    The caller runs this inside its revision-checked transaction. An eventual
    execution failure rolls pending changes back with the entire edit.
    Opaque/legacy untyped records require explicit ID withdrawal by the host.
    """
    if getattr(edit, "discard_pending_requirement", False) and len(requirements) == 1:
        return []
    retained = []
    for original in requirements:
        requirement = deepcopy(original)
        if requirement.get("opaque") is True:
            retained.append(requirement)
            continue
        reason = requirement.get("reason")
        resolved = False
        if reason == "field_constraint":
            from .participant_field_constraints import resolve_constraint
            requirement, resolved = resolve_constraint(requirement, context, edit)
        elif reason in {"count", "count_base"} and "quantityRequirements" in requirement:
            from .participant_quantity_requirements import resolve_scoped
            requirement, resolved = resolve_scoped(requirement, edit)
        elif reason == "name" and "namePending" in requirement:
            # Legacy explicit name scope may resolve, but directionless member
            # references or unknown siblings cannot be guessed from prose.
            from .participant_names import MAX_NAME_LENGTH
            if (getattr(edit, "display_name", None) is not None
                    and 1 <= len(edit.display_name.strip()) <= MAX_NAME_LENGTH):
                requirement["namePending"] = False
            resolved = (not requirement["namePending"] and not requirement.get("references")
                        and requirement.get("opaque") is False)
        elif reason == "identity" and requirement.get("references"):
            # A current structured identity answer binds an unresolved reference
            # to a candidate. Generic add/remove cannot infer an old direction.
            answered = {binding.get("reference") for binding in
                        getattr(edit, "semantic_metrics", {}).get("identityQuestionBindings", [])
                        if binding.get("candidateId") in getattr(edit, "add_references", [])}
            remaining = [ref for ref in requirement["references"] if ref not in answered]
            if len(remaining) != len(requirement["references"]):
                requirement["references"] = remaining
                resolved = not remaining
        if not resolved:
            retained.append(requirement)
    return retained
