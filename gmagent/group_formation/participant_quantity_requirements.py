"""Field-scoped non-executable quantity reminders; never a replay planner."""
from __future__ import annotations

from copy import deepcopy

from .participant_quantities import FIELDS


FIELD_SUBJECT = {field: subject for subject, fields in FIELDS.items() for field in fields}


def valid_slot(slot):
    if not isinstance(slot, dict) or set(slot) != {"field", "relation", "value", "evidence"}:
        return False
    field, mode, value = slot["field"], slot["relation"], slot["value"]
    if (not isinstance(field, str) or field not in FIELD_SUBJECT or not isinstance(mode, str)
            or not isinstance(slot["evidence"], str) or not slot["evidence"].strip()):
        return False
    modes = {"max", "clear_max"} if field.startswith("max_") else {"exact", "delta", "clear_target"}
    if mode not in modes:
        return False
    if mode.startswith("clear_"):
        return value is None
    return (type(value) is int and abs(value) <= (8 if FIELD_SUBJECT[field] == "agent" else 10000)
            and (value != 0 if mode == "delta" else value >= (0 if FIELD_SUBJECT[field] == "agent" else 1)))


def from_state_rejection(context, edit):
    """Project only a fully validated but state-rejected *original* proposal.

    A schema/evidence rejection supplies no typed facts. Mixed batches stay in
    the opaque-text channel. GF-31: the source is data, not a second language
    parser; only the already validated operation fields establish scope.
    """
    metrics = edit.semantic_metrics
    audit = metrics.get("decisionAudit", {})
    if (not isinstance(audit, dict) or edit.action != "clarify" or metrics.get("stateConflict") is not True
            or audit.get("outcome") != "rejected" or audit.get("proposedRoute") != "related"
            or audit.get("proposedAsk") is not None or audit.get("effectiveOperations") != []):
        return None
    operations = audit.get("proposedOperations")
    if not isinstance(operations, list) or not operations or len(context.text) > 1600:
        return None
    from .participant_operations import _integer
    slots = []
    for op in operations:
        if (not isinstance(op, dict) or op.get("op") != "count" or op.get("target") not in FIELDS
                or op.get("mode") not in {"exact", "delta", "max", "clear_max", "clear_target"}):
            return None
        evidence = op.get("evidence")
        if not isinstance(evidence, str) or evidence not in context.text:
            return None
        mode = op["mode"]
        field = FIELDS[op["target"]][1 if mode in {"max", "clear_max"} else 0]
        if mode.startswith("clear_") and op.get("value") is not None:
            return None
        value = None if mode.startswith("clear_") else _integer(op.get("value"))
        slot = {"field": field, "relation": mode, "value": value, "evidence": evidence}
        if not valid_slot(slot):
            return None
        slots.append(slot)
    if len({s["field"] for s in slots}) != len(slots):
        return None
    return {"text": context.text.strip(), "reason": "count", "messageId": context.message_id,
            "quantityTargets": sorted({FIELD_SUBJECT[s["field"]] for s in slots}),
            "quantityRequirements": slots}


def changed_fields(edit):
    # Semantic labels alone are not effects. Read only the accepted edit fields;
    # repository rollback protects resolution if later execution fails.
    return {field for field in FIELD_SUBJECT
            if getattr(edit, field, None) is not None or field in edit.clear_limits}


def resolve_scoped(requirement, edit):
    slots = requirement.get("quantityRequirements")
    if (not isinstance(slots, list) or not slots or not all(valid_slot(s) for s in slots)
            or len({s["field"] for s in slots}) != len(slots)
            or requirement.get("quantityTargets") != sorted({FIELD_SUBJECT[s["field"]] for s in slots})
            or requirement.get("opaque") is True):
        return requirement, False
    answered = changed_fields(edit)
    remaining = [deepcopy(s) for s in slots if s["field"] not in answered]
    if len(remaining) == len(slots):
        return requirement, False
    return {**requirement, "quantityRequirements": remaining,
            "quantityTargets": sorted({FIELD_SUBJECT[s["field"]] for s in remaining})}, not remaining


def legacy_fields(text):
    """Legacy text has no machine-declared field scope (GF-31).

    Kept as an inert compatibility helper. Resolving such a record requires an
    explicitly addressed pending ID; historical prose is never parsed here.
    """
    return set()
