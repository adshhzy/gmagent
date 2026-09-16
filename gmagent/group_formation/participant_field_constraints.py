"""Checks for explicit, model-proposed field assertions.

No function in this execution module interprets the user's language. A missing
preservation operation is a model omission, not authority for a source regex to
invent an execution guard. The transaction checks the same structured assertion
against the actual stored revision, including execution-derived changes.
"""
from __future__ import annotations

from dataclasses import dataclass


LABELS = {
    "display_name": "群名", "purpose": "群用途", "human_roster": "真人名单",
    "agent_roster": "Agent名单", "agent_policy": "Agent需求",
    "target_humans": "真人目标人数", "max_humans": "真人人数上限",
    "target_agents": "Agent目标人数", "max_agents": "Agent人数上限",
    "target_total_members": "总成员目标人数", "max_total_members": "总成员人数上限",
}
FIELD_GUARD_PROMPT = ""  # Removed host-authored language guards; retained import compatibility.


@dataclass(frozen=True)
class FieldGuard:
    fields: frozenset[str]
    evidence: str
    literal: int | None = None


class FieldConstraintViolation(ValueError):
    def __init__(self, field, evidence):
        self.field, self.evidence = field, evidence
        super().__init__(f"提案要求保持{LABELS[field]}不变，但本轮操作或现状与该断言冲突；本轮名单和配置未修改，请修正提案后重试。")


def source_guards(text):
    """Retired source-inference API. Language cannot create execution guards."""
    return []


def guard_projection(text):
    return []


def quantity_preservation_operation(op, context, draft):
    guards = proposal_guards([op], draft)
    return guards[0] if len(guards) == 1 else None


def constraint_operation(op, guards, draft):
    """Retired semantic-equivalence API; assertions have explicit op modes."""
    return False


def proposal_guards(operations, draft):
    """Losslessly bind explicit protocol fields, without consulting source text."""
    if draft is None:
        return []
    guards = []
    for operation in operations:
        raw = operation.model_dump() if hasattr(operation, "model_dump") else operation
        if not isinstance(raw, dict) or raw.get("value") is not None:
            continue
        field = None
        if raw.get("op") == "set" and raw.get("mode") == "keep":
            field = {"name": "display_name", "purpose": "purpose", "agentPolicy": "agent_policy"}.get(raw.get("target"))
        elif raw.get("op") == "count" and raw.get("mode") in {"keep_max", "keep_target"}:
            stem = {"agent": "agents", "human": "humans", "total": "total_members"}.get(raw.get("target"))
            if stem:
                field = ("max_" if raw["mode"] == "keep_max" else "target_") + stem
        if field:
            guards.append(FieldGuard(frozenset({field}), str(raw.get("evidence", ""))))
    return guards


def _value(draft, field):
    if field == "max_agents":
        return draft.agent_limit
    if field == "human_roster":
        return (frozenset(draft.references), frozenset(p.directory_id for p in draft.participants if p.kind == "human"))
    if field == "agent_roster":
        return frozenset(draft.selected_agent_ids)
    return getattr(draft, field)


def check_guards(guards, prior, after=None, edits=None):
    if prior is None:
        return
    for guard in guards:
        for field in sorted(guard.fields):
            before = _value(prior, field)
            if guard.literal is not None and before != guard.literal:
                raise FieldConstraintViolation(field, guard.evidence)
            if after is not None and _value(after, field) != before:
                raise FieldConstraintViolation(field, guard.evidence)
            if edits is not None and field == "human_roster" and (edits.get("add_references") or edits.get("remove_references")):
                raise FieldConstraintViolation(field, guard.evidence)
            if edits is not None and field == "agent_roster" and (edits.get("selected_agent_proposal")
                    or edits.get("refresh_agents")
                    or (edits.get("agent_policy") is not None and edits["agent_policy"] != prior.agent_policy)):
                raise FieldConstraintViolation(field, guard.evidence)
            if edits is not None and field not in {"human_roster", "agent_roster"}:
                value = edits.get(field)
                if field in edits.get("clear_limits", []):
                    value = 8 if field == "max_agents" else None
                    if value != before:
                        raise FieldConstraintViolation(field, guard.evidence)
                elif value is not None and value != before:
                    raise FieldConstraintViolation(field, guard.evidence)


def rejection_edit(exc):
    from .participants import ParticipantEdit
    return ParticipantEdit(action="clarify", clarification_reason=str(exc),
        semantic_metrics={"rejectionCode": "evidence", "constraintField": exc.field,
                          "constraintEvidence": exc.evidence, "stateConflict": True})


def pending_constraint(context, field, audit=None):
    """Keep a failed batch as non-executable source, never infer missing edits."""
    if field not in LABELS:
        return None
    return {"text": context.text[:1600], "reason": "field_constraint", "messageId": context.message_id,
            "remainingFields": [], "opaque": True}


def resolve_constraint(requirement, context, edit):
    """Resolve legacy explicit fields only through actual accepted edits.

    New opaque batches require structured withdrawal/resubmission. A later field
    edit cannot prove that the rest of an unparsed earlier message is resolved.
    """
    changed = {field for field in LABELS if field not in {"human_roster", "agent_roster"}
               and (getattr(edit, field, None) is not None or field in edit.clear_limits)}
    if edit.add_references or edit.remove_references:
        changed.add("human_roster")
    if edit.selected_agent_proposal is not None or edit.refresh_agents:
        changed.add("agent_roster")
    remaining = set(requirement.get("remainingFields", [])) - changed
    return {**requirement, "remainingFields": sorted(remaining)}, not remaining and not requirement.get("opaque", True)
