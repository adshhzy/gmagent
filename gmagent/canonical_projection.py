from __future__ import annotations

"""Compatibility projection from canonical reducer state to runtime records.

This adapter is intentionally mechanical.  It does not inspect chat text,
infer work identity, decide authorization, form a task, select an Agent or emit
an effect.  Its only job is to make the canonical reducer's accepted facts
visible through the existing Candidate/Task DTOs while those DTOs are still in
use by the UI, planner and dispatcher.
"""

from copy import deepcopy
from typing import Any

from .schema import FieldMutation, TaskEvent
from .task_delta_reducer import CanonicalTaskProjection


_SCALAR_FIELDS = (
    "title", "objective", "deliverable", "owner", "deadline", "priority",
)
_COLLECTION_FIELDS = {
    "participants": "participants",
    "scope": "scope",
    "inputs": "inputs",
    "execution_steps": "execution_steps",
    "acceptance_criteria": "acceptance_criteria",
    "constraints": "constraints",
    "dependency": "dependencies",
    "risk": "risks",
}
_DELTA_TO_RUNTIME_COLLECTION = {
    "participants": "participants",
    "scope": "scope",
    "inputs": "inputs",
    "execution_steps": "execution_steps",
    "acceptance_criteria": "acceptance_criteria",
    "constraints": "constraints",
    "dependency": "dependencies",
    "risk": "risks",
}
_DELTA_TO_AFFECTED_FIELD = {
    "dependency": "dependency",
    "risk": "risk",
}


def project_canonical_state_to_runtime_record(
    record: dict[str, Any],
    canonical_state: CanonicalTaskProjection | dict[str, Any],
    *,
    record_type: str,
) -> dict[str, Any]:
    """Mutate one already-identified runtime record from canonical typed state."""

    state = (
        canonical_state
        if isinstance(canonical_state, CanonicalTaskProjection)
        else CanonicalTaskProjection.model_validate(canonical_state)
    )
    if record_type not in {"candidate", "task"}:
        return {
            "projected": False,
            "reason": "unsupported_runtime_record_type",
            "record_type": record_type,
        }

    target = record
    event: dict[str, Any] | None = None
    if record_type == "candidate":
        event = record.setdefault("event", {})
        target = event.setdefault("task_description", {})

    changed_fields: list[str] = []
    # Only reducer-committed state belongs on runtime records. The raw
    # observation carried by TaskEvent is not an alternative write path.
    before_business = deepcopy(record.get("business_state"))
    if state.business_state is not None:
        record["business_state"] = deepcopy(state.business_state)
    else:
        record.pop("business_state", None)
    if before_business != record.get("business_state"):
        changed_fields.append("business_state")
    for field in _SCALAR_FIELDS:
        before = target.get(field)
        if field in state.scalar_values:
            target[field] = state.scalar_values[field]
        elif field == "title" and record_type == "task":
            # A runtime Task must always retain a display identity even when
            # an update-only canonical projection contains no title command.
            # This is a DTO invariant, not a semantic title inference.
            target[field] = before or "未命名任务"
        elif field == "priority":
            # StructuredTaskDescription exposes ``normal`` as a mandatory DTO
            # default even when the canonical reducer has no explicit priority
            # fact. Preserve that compatibility shape without inventing a
            # canonical fact or changing reducer provenance.
            target[field] = "normal"
        else:
            target.pop(field, None)
        if before != target.get(field):
            changed_fields.append(field)

    for field, runtime_field in _COLLECTION_FIELDS.items():
        before = deepcopy(target.get(runtime_field) or [])
        after = [
            fact.value
            for fact in state.collection_facts.get(field, [])
            if fact.active
        ]
        target[runtime_field] = after
        if before != after:
            changed_fields.append(runtime_field)

    # Runtime consumers (prompt context, UI and audit API) must address the
    # same fact identities that the authoritative reducer accepts on the next
    # turn.  Leaving StateMerger-generated IDs here creates a split namespace:
    # an explicit ``target_fact_ids`` supersede can be valid in the prompt yet
    # miss the canonical fact during reduction.  This is a DTO projection, not
    # a second fact store.
    before_field_items = deepcopy(record.get("field_items") or [])
    canonical_field_items = [
        {
            "id": fact.id,
            "field": _COLLECTION_FIELDS.get(field, field),
            "semantic_key": fact.semantic_key,
            "value_mode": (
                "exclusive" if fact.conflict_key else "additive"
            ),
            "conflict_group": fact.conflict_key,
            "value": fact.value,
            "status": "active" if fact.active else "superseded",
            "operation": "add",
            "source_message_id": (
                fact.evidence_message_ids[-1]
                if fact.evidence_message_ids else None
            ),
            "evidence_message_ids": list(fact.evidence_message_ids),
            "supersedes": [],
            "authority": "canonical_task_delta_reducer",
        }
        for field, facts in state.collection_facts.items()
        for fact in facts
    ]
    record["field_items"] = canonical_field_items
    if before_field_items != canonical_field_items:
        changed_fields.append("field_items")

    canonical_evidence = list(dict.fromkeys([
        *[
            evidence_id
            for facts in state.collection_facts.values()
            for fact in facts
            if fact.active
            for evidence_id in fact.evidence_message_ids
            if str(evidence_id).strip()
        ],
        *[
            str(evidence_id)
            for entry in state.audit_log
            if isinstance(entry, dict)
            and str(entry.get("kind") or "") in {
                "accepted_operation",
                "accepted_lifecycle",
                "accepted_user_execution_plan",
                "accepted_business_state",
                "derived_display_identity",
            }
            for evidence_id in entry.get("evidence_message_ids") or []
            if str(evidence_id).strip()
        ],
    ]))
    evidence_target = event if event is not None else record
    before_evidence = list(evidence_target.get("evidence_message_ids") or [])
    after_evidence = list(dict.fromkeys([
        *before_evidence,
        *canonical_evidence,
    ]))
    evidence_target["evidence_message_ids"] = after_evidence
    if before_evidence != after_evidence:
        changed_fields.append("evidence_message_ids")

    before_plan = deepcopy(
        record.get("user_execution_plan")
        or (event or {}).get("user_execution_plan")
    )
    if state.user_execution_plan is None:
        record.pop("user_execution_plan", None)
        if event is not None:
            event.pop("user_execution_plan", None)
    else:
        record["user_execution_plan"] = deepcopy(state.user_execution_plan)
        if event is not None:
            event["user_execution_plan"] = deepcopy(state.user_execution_plan)
    if before_plan != state.user_execution_plan:
        changed_fields.append("user_execution_plan")

    if event is not None and target.get("title"):
        event["task_title"] = target["title"]

    before_status = str(record.get("status") or "")
    if state.lifecycle == "cancelled":
        record["status"] = "ignored" if record_type == "candidate" else "cancelled"
        record["is_runnable"] = False
        record["suggestion_ready"] = False
        record["dispatch_ready"] = False
        if record_type == "candidate":
            record["trackState"] = "rejected"
            record["track_state"] = "rejected"
    elif state.lifecycle == "blocked":
        record["status"] = "pending" if record_type == "candidate" else "blocked"
        record["is_runnable"] = False
        record["suggestion_ready"] = False
        record["dispatch_ready"] = False
        if record_type == "candidate":
            record["trackState"] = "blocked"
            record["track_state"] = "blocked"
    elif before_status in {"ignored", "cancelled", "blocked"}:
        record["status"] = "pending" if record_type == "candidate" else "active"
        if record_type == "candidate":
            record["trackState"] = "pending_new_intent"
            record["track_state"] = "pending_new_intent"
    if before_status != str(record.get("status") or ""):
        changed_fields.append("status")

    record["revision"] = state.revision
    record["canonical_projection_revision"] = state.revision
    record["canonical_competing_operations"] = [
        item.model_dump(mode="json")
        for item in state.competing_operations
        if item.active
    ]
    record["has_unresolved_conflicts"] = bool(
        state.unresolved_conflict_keys
    )
    record["canonical_unresolved_conflict_keys"] = list(
        state.unresolved_conflict_keys
    )

    return {
        "projected": True,
        "record_type": record_type,
        "record_id": record.get("id"),
        "revision": state.revision,
        "changed_fields": list(dict.fromkeys(changed_fields)),
        "unresolved_conflict_keys": list(state.unresolved_conflict_keys),
    }


def project_authorized_commands_to_task_events(
    task_events: list[TaskEvent],
    commands: list[dict[str, Any]],
) -> dict[str, Any]:
    """Expose only reducer-authorized facts to the legacy lifecycle adapter.

    Native TaskDelta is immutable and remains the audit source.  ``TaskEvent``
    is now only a compatibility DTO consumed by ``TaskStateStore`` while its
    Candidate/Task lifecycle code is retained.  Letting rejected or competing
    operations remain in that DTO would allow the compatibility adapter to
    influence Agent selection before the canonical projection overwrote the
    record.  This projection is therefore deliberately mechanical: it reads
    typed authorization verdicts, never message text, and removes every
    unaccepted field from the compatibility event.
    """

    projected: list[dict[str, Any]] = []
    for command in commands:
        if not isinstance(command, dict):
            continue
        try:
            event_index = int(command.get("source_delta_index"))
        except (TypeError, ValueError):
            continue
        if event_index < 0 or event_index >= len(task_events):
            continue

        event = task_events[event_index]
        accepted = [
            item
            for item in command.get("accepted_ops") or []
            if isinstance(item, dict)
        ]
        competing = [
            item
            for item in command.get("competing_ops") or []
            if isinstance(item, dict)
        ]
        rejected = [
            item
            for item in command.get("rejected_ops") or []
            if isinstance(item, dict)
        ]
        touched_fields = {
            str(item.get("field") or "")
            for item in [*accepted, *competing, *rejected]
            if str(item.get("field") or "").strip()
        }
        accepted_fields = {
            str(item.get("field") or "")
            for item in accepted
            if str(item.get("field") or "").strip()
        }
        before_fields = list(event.affected_fields)

        for field in sorted(touched_fields):
            runtime_field = _DELTA_TO_RUNTIME_COLLECTION.get(field)
            field_ops = [
                item for item in accepted
                if str(item.get("field") or "") == field
            ]
            if runtime_field is not None:
                if field == "participants":
                    values = _accepted_current_values(field_ops)
                    event.task_description.participants = values
                    continue
                setattr(
                    event.task_description,
                    runtime_field,
                    _accepted_current_values(field_ops),
                )
                continue
            if field in _SCALAR_FIELDS:
                current = next(
                    (
                        str(item.get("value") or "").strip()
                        for item in reversed(field_ops)
                        if item.get("operation") != "remove"
                        and str(item.get("value") or "").strip()
                    ),
                    None,
                )
                if field == "title":
                    event.task_description.title = current or "未命名任务"
                elif field == "priority":
                    event.task_description.priority = current or "normal"
                else:
                    setattr(event.task_description, field, current)

        event.affected_fields = list(dict.fromkeys([
            *[
                field
                for field in before_fields
                if _affected_to_delta_field(field) not in touched_fields
            ],
            *[
                _DELTA_TO_AFFECTED_FIELD.get(field, field)
                for field in accepted_fields
            ],
        ]))
        event.field_mutations = [
            FieldMutation(
                field=_DELTA_TO_RUNTIME_COLLECTION[field],
                operation=str(item.get("operation") or "add"),
                semantic_key=str(item.get("semantic_key") or field),
                value_mode=(
                    "exclusive" if item.get("conflict_key") else "additive"
                ),
                conflict_group=(
                    str(item.get("conflict_key"))
                    if item.get("conflict_key") else None
                ),
                value=(
                    str(item.get("value"))
                    if item.get("value") is not None else None
                ),
                target_fact_ids=[
                    str(value)
                    for value in item.get("target_fact_ids") or []
                    if str(value).strip()
                ],
                reason=str(item.get("reason") or ""),
                evidence_message_ids=[
                    str(value)
                    for value in item.get("evidence_message_ids") or []
                    if str(value).strip()
                ],
            )
            for item in accepted
            for field in [str(item.get("field") or "")]
            if field in {
                "scope", "inputs", "execution_steps",
                "acceptance_criteria", "constraints", "dependency", "risk",
            }
        ]
        if command.get("user_execution_plan_verdict") != "accepted":
            event.task_description.user_execution_plan = None
            event.affected_fields = [
                field for field in event.affected_fields
                if field != "execution_plan"
            ]
        if (
            command.get("lifecycle_verdict") != "accepted"
            and event.event_type in {
                "cancel", "block", "unblock", "approval_required",
            }
        ):
            event.event_type = "update"

        projected.append({
            "eventIndex": event_index,
            "workKey": command.get("work_key"),
            "acceptedFields": sorted(accepted_fields),
            "competingFields": sorted({
                str(item.get("field") or "") for item in competing
            } - {""}),
            "rejectedFields": sorted({
                str(item.get("field") or "") for item in rejected
            } - {""}),
            "beforeAffectedFields": before_fields,
            "afterAffectedFields": list(event.affected_fields),
        })
    return {
        "projection": "authorized_reducer_compatibility_view",
        "projectedCount": len(projected),
        "events": projected,
    }


def _accepted_current_values(operations: list[dict[str, Any]]) -> list[str]:
    values: list[str] = []
    for operation in operations:
        kind = str(operation.get("operation") or "add")
        value = str(operation.get("value") or "").strip()
        if kind in {"set", "supersede"}:
            values = []
        if kind == "remove":
            if value:
                values = [item for item in values if item != value]
            continue
        if value and value not in values:
            values.append(value)
    return values


def _affected_to_delta_field(field: str) -> str:
    return {"dependency": "dependency", "risk": "risk"}.get(field, field)


__all__ = [
    "project_authorized_commands_to_task_events",
    "project_canonical_state_to_runtime_record",
]
