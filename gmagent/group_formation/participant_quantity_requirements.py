"""Field-scoped non-executable quantity reminders; never a replay planner."""
from __future__ import annotations

from copy import deepcopy
import re

from .participant_quantities import FIELDS, relation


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
    the existing opaque-text channel: keeping their numeric prefix would lose
    the other unexecuted requests. Stored slots cannot be executed on confirm.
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
    from .participant_pending import _assertive_clauses
    from .participant_operations import _integer
    clauses = _assertive_clauses(context.text)
    source_clauses = [s.strip() for s in re.split(r"[，,；;。！？!?\n]", context.text) if s.strip()]
    if not clauses or clauses != source_clauses:
        return None
    slots, covered = [], set()
    for op in operations:
        if (not isinstance(op, dict) or op.get("op") != "count" or op.get("target") not in FIELDS
                or op.get("mode") not in {"exact", "delta", "max"}):
            return None
        evidence = op.get("evidence")
        if not isinstance(evidence, str) or evidence not in context.text:
            return None
        evidence_clauses = [s.strip() for s in re.split(r"[，,；;。！？!?\n]", evidence) if s.strip()]
        if not evidence_clauses or any(s not in clauses for s in evidence_clauses):
            return None
        mode = op["mode"]
        field = FIELDS[op["target"]][1 if mode == "max" else 0]
        slot = {"field": field, "relation": mode, "value": _integer(op.get("value")), "evidence": evidence}
        if not valid_slot(slot):
            return None
        slots.append(slot)
        covered.update(evidence_clauses)
    if covered != set(clauses) or len({s["field"] for s in slots}) != len(slots):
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
    """Read a provable legacy field boundary without migrating or replaying it.

    Unknown history and compound tails remain pending; a same-subject edit is
    insufficient. This is solely a release restriction, not an action parser.
    """
    from .participant_pending import _assertive_clauses, _quantity_targets
    fields = set()
    clauses = _assertive_clauses(text)
    if not clauses:
        return set()
    for clause in clauses:
        if re.search(r"通知|建群|创建|方案|用途|群名|预算|之前|历史|按.+要求|并|然后|顺便", clause):
            return set()
        subjects = _quantity_targets(clause)
        meaning = relation(clause)
        if len(subjects) != 1 or meaning.blocked:
            return set()
        target, maximum = FIELDS[next(iter(subjects))]
        if meaning.ceiling:
            fields.add(maximum)
        elif meaning.absolute or meaning.assignment or meaning.increase != meaning.decrease:
            fields.add(target)
        else:
            return set()
    return fields
