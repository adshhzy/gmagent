from __future__ import annotations

"""Pure reducer for TaskDelta v3.

This module intentionally contains no natural-language matching, routing,
authorization, intervention, or Agent selection.  Given the same canonical
state and ordered deltas it always returns the same projection and audit log.
"""

import hashlib
import json
from copy import deepcopy
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from .business_state import business_state_snapshot, merge_business_observation

from .mutation_authorization import AuthorizedTaskCommand
from .task_delta_contract import TaskDelta, TaskFieldOperation


class CanonicalFact(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    field: str
    semantic_key: str
    value: str
    conflict_key: str | None = None
    evidence_message_ids: list[str] = Field(default_factory=list)
    active: bool = True


class CanonicalCompetingOperation(BaseModel):
    """A non-authoritative proposal retained outside canonical field values."""

    model_config = ConfigDict(extra="forbid")

    id: str
    command_id: str
    field: str
    operation: str
    semantic_key: str
    value: str | None = None
    conflict_key: str | None = None
    evidence_message_ids: list[str] = Field(default_factory=list)
    reason_codes: list[str] = Field(default_factory=list)
    active: bool = True


class CanonicalTaskProjection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: str = "3.0"
    scalar_values: dict[str, str] = Field(default_factory=dict)
    collection_facts: dict[str, list[CanonicalFact]] = Field(default_factory=dict)
    competing_operations: list[CanonicalCompetingOperation] = Field(
        default_factory=list
    )
    user_execution_plan: dict[str, Any] | None = None
    business_state: dict[str, Any] | None = None
    lifecycle: str = "open"
    revision: int = Field(default=0, ge=0)
    unresolved_conflict_keys: list[str] = Field(default_factory=list)
    applied_operation_ids: list[str] = Field(default_factory=list)
    processed_command_ids: list[str] = Field(default_factory=list)
    audit_log: list[dict[str, Any]] = Field(default_factory=list)

    def stable_hash(self) -> str:
        payload = self.model_dump()
        encoded = json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def reduce_task_deltas(
    state: CanonicalTaskProjection | dict[str, Any] | None,
    deltas: list[TaskDelta | dict[str, Any]],
) -> CanonicalTaskProjection:
    """Apply ordered deltas without mutating the caller-owned state."""

    projection = (
        CanonicalTaskProjection()
        if state is None
        else CanonicalTaskProjection.model_validate(
            state.model_dump() if isinstance(state, CanonicalTaskProjection) else state
        )
    )
    projection = projection.model_copy(deep=True)
    for delta_index, raw_delta in enumerate(deltas):
        delta = (
            raw_delta
            if isinstance(raw_delta, TaskDelta)
            else TaskDelta.model_validate(raw_delta)
        )
        for operation_index, operation in enumerate(delta.field_ops):
            operation_id = _operation_id(delta, operation, delta_index, operation_index)
            if operation_id in projection.applied_operation_ids:
                continue
            before = _current_field_value(projection, operation.field)
            if operation.field in {
                "title", "objective", "deliverable", "owner", "deadline", "priority",
            }:
                _apply_scalar(projection, operation)
            else:
                _apply_collection(projection, operation, operation_id)
            projection.applied_operation_ids.append(operation_id)
            projection.audit_log.append({
                "operation_id": operation_id,
                "field": operation.field,
                "operation": operation.operation,
                "before": before,
                "after": _current_field_value(projection, operation.field),
                "evidence_message_ids": list(operation.evidence_message_ids),
            })
        if delta.user_execution_plan is not None:
            projection.user_execution_plan = deepcopy(
                delta.user_execution_plan.model_dump()
            )
        if delta.event_type == "cancel" or delta.formation_signal == "task_rejected":
            projection.lifecycle = "cancelled"
        elif delta.event_type == "block":
            projection.lifecycle = "blocked"
        elif delta.event_type == "unblock":
            projection.lifecycle = "open"
    _refresh_conflicts(projection)
    return projection


def verify_reducer_replay(
    state: CanonicalTaskProjection | dict[str, Any] | None,
    deltas: list[TaskDelta | dict[str, Any]],
) -> dict[str, Any]:
    """Replay twice and return a compact, persistence-safe verification."""

    first = reduce_task_deltas(state, deltas)
    second = reduce_task_deltas(state, deltas)
    first_hash = first.stable_hash()
    second_hash = second.stable_hash()
    return {
        "deterministic": first_hash == second_hash,
        "first_hash": first_hash,
        "second_hash": second_hash,
        "operation_count": len(first.applied_operation_ids),
        "unresolved_conflict_keys": list(first.unresolved_conflict_keys),
    }


def reduce_authorized_task_commands(
    state: CanonicalTaskProjection | dict[str, Any] | None,
    commands: list[AuthorizedTaskCommand | dict[str, Any]],
) -> CanonicalTaskProjection:
    """Apply only server-authorized commands with revision/CAS semantics."""

    projection = (
        CanonicalTaskProjection()
        if state is None
        else CanonicalTaskProjection.model_validate(
            state.model_dump() if isinstance(state, CanonicalTaskProjection) else state
        )
    ).model_copy(deep=True)
    for raw_command in commands:
        command = (
            raw_command
            if isinstance(raw_command, AuthorizedTaskCommand)
            else AuthorizedTaskCommand.model_validate(raw_command)
        )
        if command.command_id in projection.processed_command_ids:
            continue
        if not command.eligible_for_reducer:
            _record_command_rejection(
                projection,
                command,
                reason="work_identity_not_proven",
            )
            projection.processed_command_ids.append(command.command_id)
            continue
        if command.expected_revision != projection.revision:
            _record_command_rejection(
                projection,
                command,
                reason=(
                    f"revision_conflict:expected={command.expected_revision}:"
                    f"actual={projection.revision}"
                ),
            )
            projection.processed_command_ids.append(command.command_id)
            continue

        changed = False
        for operation_index, operation in enumerate(command.accepted_ops):
            operation_id = _command_operation_id(
                command.command_id,
                "accepted",
                operation_index,
                operation,
            )
            if operation_id in projection.applied_operation_ids:
                continue
            before = _current_field_value(projection, operation.field)
            if operation.field in {
                "title", "objective", "deliverable", "owner", "deadline", "priority",
            }:
                _apply_scalar(projection, operation)
            else:
                _apply_collection(projection, operation, operation_id)
            retired_proposals = _retire_adjudicated_competing_operations(
                projection,
                operation,
                command_id=command.command_id,
                operation_id=operation_id,
            )
            retired_proposals += _retire_resolved_blocking_lifecycle_proposals(
                projection,
                operation,
                command_id=command.command_id,
                operation_id=operation_id,
            )
            projection.applied_operation_ids.append(operation_id)
            after = _current_field_value(projection, operation.field)
            changed = changed or before != after or retired_proposals > 0
            projection.audit_log.append({
                "kind": "accepted_operation",
                "command_id": command.command_id,
                "operation_id": operation_id,
                "field": operation.field,
                "operation": operation.operation,
                "before": before,
                "after": after,
                "evidence_message_ids": list(operation.evidence_message_ids),
            })

        if not str(projection.scalar_values.get("title") or "").strip():
            # A title is the canonical display/index identity, not a second
            # semantic claim.  A newly formed work item, or an older partial
            # projection being completed, may carry only an accepted
            # deliverable/objective delta.  Derive the label from that exact
            # authorized scalar so the projection never falls back to
            # ``未命名任务`` or asks the model to repeat unchanged context on
            # every update.
            for source_field in ("deliverable", "objective"):
                source_value = str(
                    projection.scalar_values.get(source_field) or ""
                ).strip()
                if not source_value:
                    continue
                projection.scalar_values["title"] = source_value
                changed = True
                projection.audit_log.append({
                    "kind": "derived_display_identity",
                    "command_id": command.command_id,
                    "field": "title",
                    "source_field": source_field,
                    "before": None,
                    "after": source_value,
                    "evidence_message_ids": list(
                        command.evidence_message_ids
                    ),
                })
                break

        for operation_index, operation in enumerate(command.competing_ops):
            proposal_id = _command_operation_id(
                command.command_id,
                "competing",
                operation_index,
                operation,
            )
            if not any(item.id == proposal_id for item in projection.competing_operations):
                projection.competing_operations.append(
                    CanonicalCompetingOperation(
                        id=proposal_id,
                        command_id=command.command_id,
                        field=operation.field,
                        operation=operation.operation,
                        semantic_key=operation.semantic_key or operation.field,
                        value=operation.value,
                        conflict_key=(
                            operation.conflict_key
                            or (
                                f"scalar:{operation.field}"
                                if operation.field in {
                                    "title", "objective", "deliverable", "owner",
                                    "deadline", "priority",
                                }
                                else None
                            )
                        ),
                        evidence_message_ids=list(operation.evidence_message_ids),
                        reason_codes=["exclusive_change_requires_authority"],
                    )
                )
                changed = True
            projection.audit_log.append({
                "kind": "competing_operation",
                "command_id": command.command_id,
                "operation_id": proposal_id,
                "field": operation.field,
                "operation": operation.operation,
                "canonical_unchanged": True,
                "evidence_message_ids": list(operation.evidence_message_ids),
            })

        for operation_index, operation in enumerate(command.rejected_ops):
            projection.audit_log.append({
                "kind": "rejected_operation",
                "command_id": command.command_id,
                "operation_id": _command_operation_id(
                    command.command_id,
                    "rejected",
                    operation_index,
                    operation,
                ),
                "field": operation.field,
                "operation": operation.operation,
                "canonical_unchanged": True,
                "evidence_message_ids": list(operation.evidence_message_ids),
            })

        if command.lifecycle_verdict == "accepted" and command.lifecycle_value:
            before_lifecycle = projection.lifecycle
            projection.lifecycle = command.lifecycle_value
            changed = changed or before_lifecycle != projection.lifecycle
            projection.audit_log.append({
                "kind": "accepted_lifecycle",
                "command_id": command.command_id,
                "before": before_lifecycle,
                "after": projection.lifecycle,
                "reason_codes": list(command.lifecycle_reason_codes),
            })
        elif command.lifecycle_verdict == "competing" and command.lifecycle_value:
            proposal_id = _stable_payload_id(
                "proposal",
                {
                    "command_id": command.command_id,
                    "field": "lifecycle",
                    "value": command.lifecycle_value,
                },
            )
            if not any(item.id == proposal_id for item in projection.competing_operations):
                projection.competing_operations.append(
                    CanonicalCompetingOperation(
                        id=proposal_id,
                        command_id=command.command_id,
                        field="lifecycle",
                        operation="set",
                        semantic_key="task.lifecycle",
                        value=command.lifecycle_value,
                        conflict_key="scalar:lifecycle",
                        evidence_message_ids=list(command.evidence_message_ids),
                        reason_codes=list(command.lifecycle_reason_codes),
                    )
                )
                changed = True
            projection.audit_log.append({
                "kind": "competing_lifecycle",
                "command_id": command.command_id,
                "canonical_unchanged": True,
                "proposed": command.lifecycle_value,
            })

        if (
            command.user_execution_plan_verdict == "accepted"
            and command.user_execution_plan is not None
        ):
            before_plan = deepcopy(projection.user_execution_plan)
            projection.user_execution_plan = deepcopy(command.user_execution_plan)
            changed = changed or before_plan != projection.user_execution_plan
            projection.audit_log.append({
                "kind": "accepted_user_execution_plan",
                "command_id": command.command_id,
                "before": before_plan,
                "after": deepcopy(projection.user_execution_plan),
            })
        elif (
            command.user_execution_plan_verdict == "competing"
            and command.user_execution_plan is not None
        ):
            plan_value = json.dumps(
                command.user_execution_plan,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            )
            proposal_id = _stable_payload_id(
                "proposal",
                {
                    "command_id": command.command_id,
                    "field": "user_execution_plan",
                    "value": plan_value,
                },
            )
            if not any(item.id == proposal_id for item in projection.competing_operations):
                projection.competing_operations.append(
                    CanonicalCompetingOperation(
                        id=proposal_id,
                        command_id=command.command_id,
                        field="user_execution_plan",
                        operation="set",
                        semantic_key="task.user_execution_plan",
                        value=plan_value,
                        conflict_key="scalar:user_execution_plan",
                        evidence_message_ids=list(command.evidence_message_ids),
                        reason_codes=["execution_plan_change_requires_authority"],
                    )
                )
                changed = True

        if command.business_state is not None:
            reason = None
            before_business = deepcopy(projection.business_state)
            if command.business_state_verdict == "accepted":
                projection.business_state, reason = merge_business_observation(
                    projection.business_state,
                    command.business_state,
                    {
                        "command_id": command.command_id,
                        "source_message_id": command.source_message_id,
                        "observed_at": command.source_observed_at,
                        "revision": projection.revision + 1,
                        "actor": deepcopy(command.source_actor),
                    },
                )
                changed = changed or before_business != projection.business_state
            projection.audit_log.append({
                "kind": "accepted_business_state" if command.business_state_verdict == "accepted" and reason is None else "rejected_business_state",
                "field": "business_state",
                "command_id": command.command_id,
                "before": business_state_snapshot(before_business),
                "after": business_state_snapshot(projection.business_state),
                "observation": command.business_state.model_dump(mode="json"),
                "reason_codes": [reason] if reason else list(command.business_state_reason_codes),
                "evidence_message_ids": sorted(command.business_state.evidence_ids()),
            })

        projection.processed_command_ids.append(command.command_id)
        if changed:
            projection.revision += 1
        _refresh_conflicts(projection)
    return projection


def verify_authorized_reducer_replay(
    state: CanonicalTaskProjection | dict[str, Any] | None,
    commands: list[AuthorizedTaskCommand | dict[str, Any]],
) -> dict[str, Any]:
    first = reduce_authorized_task_commands(state, commands)
    second = reduce_authorized_task_commands(state, commands)
    first_hash = first.stable_hash()
    second_hash = second.stable_hash()
    return {
        "deterministic": first_hash == second_hash,
        "first_hash": first_hash,
        "second_hash": second_hash,
        "processed_command_count": len(first.processed_command_ids),
        "revision": first.revision,
        "unresolved_conflict_keys": list(first.unresolved_conflict_keys),
    }


def projection_from_runtime_record(
    record: dict[str, Any] | None,
    *,
    record_type: str,
    record_id: str,
) -> CanonicalTaskProjection:
    """Losslessly seed the pure reducer from an existing runtime projection.

    This adapter reads only typed persisted fields.  It deliberately does not
    inspect a source message, infer a semantic key from prose, choose an
    identity, or apply policy. It seeds the native production reducer when a
    persisted canonical projection does not yet exist, such as immediately
    after upgrading a legacy Task record.
    """

    if not isinstance(record, dict):
        return CanonicalTaskProjection()

    projection = CanonicalTaskProjection(
        lifecycle=_runtime_lifecycle(record.get("status")),
        revision=int(record.get("revision") or 0),
        user_execution_plan=deepcopy(
            record.get("user_execution_plan")
            or (record.get("event") or {}).get("user_execution_plan")
        ),
        business_state=deepcopy(record.get("business_state")),
    )
    if record_type == "goal":
        for index, fact in enumerate(record.get("task_facts") or []):
            if not isinstance(fact, dict):
                continue
            _seed_runtime_fact(
                projection,
                field=str(fact.get("field") or ""),
                value=fact.get("value"),
                semantic_key=str(fact.get("semantic_key") or ""),
                evidence_message_ids=[str(fact.get("message_id") or "")],
                fact_id=_runtime_fact_id(record_type, record_id, index, fact),
            )
        return projection

    description = record
    if record_type == "candidate":
        description = (
            (record.get("event") or {}).get("task_description")
            or record.get("task_description")
            or {}
        )
    for field in (
        "title", "objective", "deliverable", "owner", "deadline", "priority",
    ):
        value = description.get(field)
        if value is not None and str(value).strip():
            projection.scalar_values[field] = str(value)
    for field, runtime_field in (
        ("participants", "participants"),
        ("scope", "scope"),
        ("inputs", "inputs"),
        ("execution_steps", "execution_steps"),
        ("acceptance_criteria", "acceptance_criteria"),
        ("constraints", "constraints"),
        ("dependency", "dependencies"),
        ("risk", "risks"),
    ):
        for index, value in enumerate(description.get(runtime_field) or []):
            _seed_runtime_fact(
                projection,
                field=field,
                value=value,
                semantic_key=f"runtime.{field}.{index}",
                evidence_message_ids=list(record.get("evidence_message_ids") or []),
                fact_id=_runtime_fact_id(
                    record_type,
                    record_id,
                    index,
                    {"field": field, "value": value},
                ),
            )
    _refresh_conflicts(projection)
    return projection


def clone_projection_for_formation(
    source: CanonicalTaskProjection | dict[str, Any],
    *,
    source_work_key: str,
) -> CanonicalTaskProjection:
    """Fork typed Goal facts into a fresh Candidate identity.

    Formation is an identity transition, not a request for the model to repeat
    every previously accepted fact.  The new projection inherits only the
    canonical values and active conflicts.  CAS revision and command history
    restart at zero so the first command for the new identity remains valid.
    """

    original = (
        source
        if isinstance(source, CanonicalTaskProjection)
        else CanonicalTaskProjection.model_validate(source)
    )
    seed = CanonicalTaskProjection(
        scalar_values=deepcopy(original.scalar_values),
        collection_facts=deepcopy(original.collection_facts),
        competing_operations=deepcopy(original.competing_operations),
        user_execution_plan=deepcopy(original.user_execution_plan),
        business_state=deepcopy(original.business_state),
        lifecycle=original.lifecycle,
        revision=0,
        unresolved_conflict_keys=list(original.unresolved_conflict_keys),
        audit_log=[
            {
                "kind": "formation_seed",
                "source_work_key": source_work_key,
                "source_revision": original.revision,
                "source_hash": original.stable_hash(),
            },
            *deepcopy(original.audit_log),
        ],
    )
    _refresh_conflicts(seed)
    return seed


def shadow_reduce_task_deltas(
    deltas: list[TaskDelta | dict[str, Any]],
    runtime_records: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Run native deltas per exact work identity without producing effects.

    Existing references are eligible for future authority only when their
    exact typed ID exists in ``runtime_records``.  Missing references remain
    observable and replayable but are explicitly ineligible; the shadow lane
    never turns them into a new task.
    """

    records = runtime_records or {}
    grouped: dict[str, list[tuple[int, TaskDelta]]] = {}
    for index, raw_delta in enumerate(deltas):
        delta = (
            raw_delta
            if isinstance(raw_delta, TaskDelta)
            else TaskDelta.model_validate(raw_delta)
        )
        key = (
            f"new_intent:{index}"
            if delta.link_type == "new_intent"
            else f"{delta.link_type}:{delta.link_id}"
        )
        grouped.setdefault(key, []).append((index, delta))

    work_items: list[dict[str, Any]] = []
    for key, indexed_deltas in grouped.items():
        first = indexed_deltas[0][1]
        exact_existing = first.link_type != "new_intent"
        runtime_record = records.get(key)
        identity_status = (
            "new_identity"
            if not exact_existing
            else "resolved_exact"
            if runtime_record is not None
            else "missing_exact_reference"
        )
        before = projection_from_runtime_record(
            runtime_record,
            record_type=str(first.link_type),
            record_id=str(first.link_id or key),
        )
        ordered_deltas = [delta for _, delta in indexed_deltas]
        after = reduce_task_deltas(before, ordered_deltas)
        replay = verify_reducer_replay(before, ordered_deltas)
        work_items.append({
            "work_key": key,
            "delta_indexes": [index for index, _ in indexed_deltas],
            "identity_status": identity_status,
            "eligible_for_authority": identity_status != "missing_exact_reference",
            "before_hash": before.stable_hash(),
            "after_hash": after.stable_hash(),
            "changed_fields": sorted({
                str(entry.get("field") or "")
                for entry in after.audit_log[len(before.audit_log):]
                if str(entry.get("field") or "")
            }),
            "projection": _materialized_projection(after),
            "replay": replay,
        })
    deterministic = all(
        bool(item["replay"].get("deterministic")) for item in work_items
    )
    return {
        "mode": "native_direct_shadow",
        "effect_authority": False,
        "work_item_count": len(work_items),
        "eligible_work_item_count": sum(
            bool(item["eligible_for_authority"]) for item in work_items
        ),
        "missing_exact_reference_count": sum(
            item["identity_status"] == "missing_exact_reference"
            for item in work_items
        ),
        "deterministic": deterministic,
        "work_items": work_items,
    }


def reduce_authorized_commands_by_work(
    commands: list[AuthorizedTaskCommand | dict[str, Any]],
    runtime_records: dict[str, dict[str, Any]] | None = None,
    canonical_states: dict[str, dict[str, Any]] | None = None,
    formation_seeds: dict[str, CanonicalTaskProjection | dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Reduce authorized commands per exact work identity for production."""

    records = runtime_records or {}
    persisted_states = canonical_states or {}
    seed_states = formation_seeds or {}
    grouped: dict[str, list[AuthorizedTaskCommand]] = {}
    for raw_command in commands:
        command = (
            raw_command
            if isinstance(raw_command, AuthorizedTaskCommand)
            else AuthorizedTaskCommand.model_validate(raw_command)
        )
        grouped.setdefault(command.work_key, []).append(command)

    work_items: list[dict[str, Any]] = []
    for work_key, work_commands in grouped.items():
        first = work_commands[0]
        runtime_record = records.get(work_key)
        before = (
            CanonicalTaskProjection.model_validate(persisted_states[work_key])
            if work_key in persisted_states
            else CanonicalTaskProjection.model_validate(seed_states[work_key])
            if work_key in seed_states
            else projection_from_runtime_record(
                runtime_record,
                record_type=first.resolved_work_ref_type,
                record_id=str(first.resolved_work_ref_id or work_key),
            )
        )
        after = reduce_authorized_task_commands(before, work_commands)
        replay = verify_authorized_reducer_replay(before, work_commands)
        work_items.append({
            "work_key": work_key,
            "comparison_work_key": (
                f"new_intent:{first.source_delta_index}"
                if first.resolved_work_ref_type == "new_intent"
                else work_key
            ),
            "delta_indexes": [item.source_delta_index for item in work_commands],
            "identity_status": first.identity_verdict,
            "formation_seeded": work_key in seed_states,
            "eligible_for_authority": all(
                item.eligible_for_reducer for item in work_commands
            ),
            "before_hash": before.stable_hash(),
            "after_hash": after.stable_hash(),
            "changed_fields": sorted({
                str(entry.get("field") or "")
                for entry in after.audit_log[len(before.audit_log):]
                if str(entry.get("field") or "")
            }),
            "projection": _materialized_projection(after),
            "canonical_state": after.model_dump(mode="json"),
            "replay": replay,
            "command_ids": [item.command_id for item in work_commands],
            "authority_verified": any(
                item.authority_verified for item in work_commands
            ),
            "accepted_operation_count": sum(
                len(item.accepted_ops) for item in work_commands
            ),
            "competing_operation_count": sum(
                len(item.competing_ops) for item in work_commands
            ),
            "rejected_operation_count": sum(
                len(item.rejected_ops) for item in work_commands
            ),
        })
    return {
        "mode": "native_authorized_reducer",
        "effect_authority": True,
        "work_item_count": len(work_items),
        "eligible_work_item_count": sum(
            bool(item["eligible_for_authority"]) for item in work_items
        ),
        "missing_exact_reference_count": sum(
            item["identity_status"] in {
                "missing_exact_reference", "unresolved_identity",
            }
            for item in work_items
        ),
        "deterministic": all(
            bool(item["replay"].get("deterministic")) for item in work_items
        ),
        "work_items": work_items,
    }


def shadow_reduce_authorized_commands(
    commands: list[AuthorizedTaskCommand | dict[str, Any]],
    runtime_records: dict[str, dict[str, Any]] | None = None,
    canonical_states: dict[str, dict[str, Any]] | None = None,
    formation_seeds: dict[str, CanonicalTaskProjection | dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Deprecated read-only wrapper retained for historical comparison tests."""

    result = deepcopy(reduce_authorized_commands_by_work(
        commands,
        runtime_records,
        canonical_states,
        formation_seeds,
    ))
    result["mode"] = "native_authorized_shadow"
    result["effect_authority"] = False
    return result


def compare_reducer_shadows(
    native: dict[str, Any],
    compatibility: dict[str, Any],
) -> dict[str, Any]:
    """Return field-owned differences between native and compatibility lanes."""

    native_items = {
        str(item.get("comparison_work_key") or item.get("work_key")): item
        for item in native.get("work_items") or []
        if isinstance(item, dict)
    }
    compatibility_items = {
        str(item.get("work_key")): item
        for item in compatibility.get("work_items") or []
        if isinstance(item, dict)
    }
    native_keys = set(native_items)
    compatibility_keys = set(compatibility_items)
    differences: list[dict[str, Any]] = []
    for key in sorted(native_keys.intersection(compatibility_keys)):
        native_projection = native_items[key].get("projection") or {}
        compatibility_projection = (
            compatibility_items[key].get("projection") or {}
        )
        for layer in ("facts", "lifecycle", "user_execution_plan"):
            native_value = (
                {
                    "scalar_values": native_projection.get("scalar_values") or {},
                    "collection_values": native_projection.get("collection_values") or {},
                }
                if layer == "facts"
                else native_projection.get(layer)
            )
            compatibility_value = (
                {
                    "scalar_values": compatibility_projection.get("scalar_values") or {},
                    "collection_values": compatibility_projection.get("collection_values") or {},
                }
                if layer == "facts"
                else compatibility_projection.get(layer)
            )
            if native_value != compatibility_value:
                differences.append({
                    "work_key": key,
                    "layer": layer,
                    "native": native_value,
                    "compatibility": compatibility_value,
                })
    if native_keys != compatibility_keys:
        differences.append({
            "layer": "identity",
            "native_only": sorted(native_keys - compatibility_keys),
            "compatibility_only": sorted(compatibility_keys - native_keys),
        })
    return {
        "equivalent": not differences,
        "difference_count": len(differences),
        "differences": differences,
    }


def _runtime_lifecycle(value: Any) -> str:
    status = str(value or "").strip().casefold()
    if status in {"cancelled", "canceled", "rejected", "ignored", "superseded"}:
        return "cancelled"
    if status in {"blocked", "waiting"}:
        return "blocked"
    if status in {"completed", "complete", "resolved", "done"}:
        return "completed"
    return "open"


def _seed_runtime_fact(
    projection: CanonicalTaskProjection,
    *,
    field: str,
    value: Any,
    semantic_key: str,
    evidence_message_ids: list[str],
    fact_id: str,
) -> None:
    normalized_field = {"dependencies": "dependency", "risks": "risk"}.get(
        field,
        field,
    )
    if normalized_field not in {
        "title", "objective", "deliverable", "owner", "deadline", "priority",
        "participants", "scope", "inputs", "execution_steps",
        "acceptance_criteria", "constraints", "dependency", "risk",
    } or value is None or not str(value).strip():
        return
    if normalized_field in {
        "title", "objective", "deliverable", "owner", "deadline", "priority",
    }:
        projection.scalar_values[normalized_field] = str(value)
        return
    projection.collection_facts.setdefault(normalized_field, []).append(
        CanonicalFact(
            id=fact_id,
            field=normalized_field,
            semantic_key=semantic_key or normalized_field,
            value=str(value),
            evidence_message_ids=[
                item for item in dict.fromkeys(evidence_message_ids) if item
            ],
        )
    )


def _runtime_fact_id(
    record_type: str,
    record_id: str,
    index: int,
    fact: dict[str, Any],
) -> str:
    encoded = json.dumps(
        {
            "record_type": record_type,
            "record_id": record_id,
            "index": index,
            "field": fact.get("field"),
            "semantic_key": fact.get("semantic_key"),
            "value": fact.get("value"),
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return f"fact_runtime_{hashlib.sha256(encoded.encode('utf-8')).hexdigest()[:16]}"


def _materialized_projection(state: CanonicalTaskProjection) -> dict[str, Any]:
    return {
        "scalar_values": deepcopy(state.scalar_values),
        "collection_values": {
            field: [fact.value for fact in facts if fact.active]
            for field, facts in sorted(state.collection_facts.items())
        },
        "user_execution_plan": deepcopy(state.user_execution_plan),
        "business_state": deepcopy(state.business_state),
        "lifecycle": state.lifecycle,
        "revision": state.revision,
        "competing_operations": [
            item.model_dump(mode="json")
            for item in state.competing_operations
            if item.active
        ],
        "unresolved_conflict_keys": list(state.unresolved_conflict_keys),
    }


def _apply_scalar(
    state: CanonicalTaskProjection,
    operation: TaskFieldOperation,
) -> None:
    if operation.operation == "remove":
        existing = state.scalar_values.get(operation.field)
        if (
            existing is not None
            and (operation.value is None or existing == operation.value)
        ):
            state.scalar_values.pop(operation.field, None)
        return
    assert operation.value is not None
    state.scalar_values[operation.field] = operation.value


def _apply_collection(
    state: CanonicalTaskProjection,
    operation: TaskFieldOperation,
    operation_id: str,
) -> None:
    facts = state.collection_facts.setdefault(operation.field, [])
    if operation.operation == "remove":
        targets = set(operation.target_fact_ids)
        matched_target = False
        for fact in facts:
            if not fact.active:
                continue
            if targets and fact.id in targets:
                fact.active = False
                matched_target = True
        # During the native/compatibility dual-write migration, prompts expose
        # legacy fact IDs while the canonical reducer persists deterministic
        # operation IDs. Prefer exact IDs, but when the two namespaces do not
        # intersect, resolve through the operation's own typed identity. This
        # is not fuzzy text matching: value and semantic_key are schema fields
        # carried by the authorized mutation itself.
        if not matched_target:
            for fact in facts:
                if not fact.active:
                    continue
                if operation.value is not None and fact.value == operation.value:
                    fact.active = False
                elif (
                    operation.value is None
                    and operation.semantic_key
                    and fact.semantic_key == operation.semantic_key
                ):
                    fact.active = False
        return
    if operation.operation == "set":
        semantic_key = operation.semantic_key or operation.field
        for fact in facts:
            if not fact.active:
                continue
            if operation.conflict_key:
                if fact.conflict_key == operation.conflict_key:
                    fact.active = False
            elif fact.semantic_key == semantic_key:
                fact.active = False
    elif operation.operation == "supersede":
        targets = set(operation.target_fact_ids)
        semantic_key = operation.semantic_key or operation.field
        matched_target = False
        for fact in facts:
            if not fact.active:
                continue
            if targets and fact.id in targets:
                fact.active = False
                matched_target = True
        if not matched_target:
            for fact in facts:
                if not fact.active:
                    continue
                if operation.conflict_key and (
                    fact.conflict_key == operation.conflict_key
                ):
                    fact.active = False
                elif (
                    not operation.conflict_key
                    and fact.semantic_key == semantic_key
                ):
                    fact.active = False
    assert operation.value is not None
    duplicate = next((
        fact
        for fact in facts
        if fact.active
        and fact.value == operation.value
        and fact.semantic_key == operation.semantic_key
        and fact.conflict_key == operation.conflict_key
    ), None)
    if duplicate is not None:
        duplicate.evidence_message_ids = list(dict.fromkeys([
            *duplicate.evidence_message_ids,
            *operation.evidence_message_ids,
        ]))
        return
    facts.append(CanonicalFact(
        id=f"fact_{operation_id[:16]}",
        field=operation.field,
        semantic_key=operation.semantic_key or operation.field,
        value=operation.value,
        conflict_key=operation.conflict_key,
        evidence_message_ids=operation.evidence_message_ids,
    ))


def _refresh_conflicts(state: CanonicalTaskProjection) -> None:
    counts: dict[str, set[str]] = {}
    for facts in state.collection_facts.values():
        for fact in facts:
            if not fact.active or not fact.conflict_key:
                continue
            counts.setdefault(fact.conflict_key, set()).add(fact.value)
    for proposal in state.competing_operations:
        if not proposal.active or not proposal.conflict_key:
            continue
        values = counts.setdefault(proposal.conflict_key, set())
        if proposal.value is not None:
            values.add(proposal.value)
        canonical_field = proposal.field
        if proposal.conflict_key.startswith("scalar:"):
            canonical_field = proposal.conflict_key.split(":", 1)[1]
        canonical_value = (
            state.lifecycle
            if canonical_field == "lifecycle"
            else state.scalar_values.get(canonical_field)
        )
        if canonical_value is not None:
            values.add(str(canonical_value))
    state.unresolved_conflict_keys = sorted(
        key for key, values in counts.items() if len(values) > 1
    )


def _retire_adjudicated_competing_operations(
    state: CanonicalTaskProjection,
    operation: TaskFieldOperation,
    *,
    command_id: str,
    operation_id: str,
) -> int:
    """Close older proposals when an authorized operation adjudicates their slot.

    Competing operations are durable observations, not permanent blockers.  An
    accepted scalar mutation resolves every older proposal for that exact
    scalar slot.  Collection mutations resolve only an explicitly named
    conflict slot (or the same semantic item for replace/remove operations),
    so unrelated additive facts remain untouched.
    """

    scalar_fields = {
        "title", "objective", "deliverable", "owner", "deadline", "priority",
    }
    conflict_keys: set[str] = set()
    if operation.conflict_key:
        conflict_keys.add(str(operation.conflict_key))
    if operation.field in scalar_fields:
        conflict_keys.add(f"scalar:{operation.field}")

    resolves_semantic_item = operation.operation in {
        "set", "supersede", "remove",
    }
    retired = 0
    for proposal in state.competing_operations:
        if not proposal.active:
            continue
        same_conflict_slot = bool(
            proposal.conflict_key
            and proposal.conflict_key in conflict_keys
        )
        same_semantic_item = bool(
            resolves_semantic_item
            and proposal.field == operation.field
            and proposal.semantic_key == (operation.semantic_key or operation.field)
        )
        if not (same_conflict_slot or same_semantic_item):
            continue
        proposal.active = False
        retired += 1
        state.audit_log.append({
            "kind": "resolved_competing_operation",
            "command_id": command_id,
            "operation_id": operation_id,
            "proposal_id": proposal.id,
            "field": proposal.field,
            "conflict_key": proposal.conflict_key,
            "resolution": "accepted_operation_adjudicated_slot",
            "evidence_message_ids": list(operation.evidence_message_ids),
        })
    return retired


def _retire_resolved_blocking_lifecycle_proposals(
    state: CanonicalTaskProjection,
    operation: TaskFieldOperation,
    *,
    command_id: str,
    operation_id: str,
) -> int:
    """Close a typed ``blocked`` observation after its evidence is retracted.

    A domain reviewer may truthfully report a blocker without owning the whole
    task lifecycle. That lifecycle proposal is retained as competing evidence.
    If an authorized remove operation later retracts every active risk or
    dependency fact supported by the same source evidence, the proposal no
    longer represents an unresolved conflict. This uses only typed facts and
    provenance IDs; it never reinterprets chat text.
    """

    if operation.operation != "remove" or operation.field not in {
        "risk", "dependency",
    }:
        return 0
    operation_evidence = set(operation.evidence_message_ids)
    if not operation_evidence:
        return 0

    retired = 0
    for proposal in state.competing_operations:
        if (
            not proposal.active
            or proposal.field != "lifecycle"
            or proposal.value != "blocked"
            or proposal.conflict_key != "scalar:lifecycle"
        ):
            continue
        proposal_evidence = set(proposal.evidence_message_ids)
        if not proposal_evidence.intersection(operation_evidence):
            continue
        remaining_blocker_fact = any(
            fact.active
            and proposal_evidence.intersection(fact.evidence_message_ids)
            for field in ("risk", "dependency")
            for fact in state.collection_facts.get(field, [])
        )
        if remaining_blocker_fact:
            continue
        proposal.active = False
        retired += 1
        state.audit_log.append({
            "kind": "resolved_competing_operation",
            "command_id": command_id,
            "operation_id": operation_id,
            "proposal_id": proposal.id,
            "field": proposal.field,
            "conflict_key": proposal.conflict_key,
            "resolution": "supporting_blocker_facts_retracted",
            "evidence_message_ids": list(operation.evidence_message_ids),
        })
    return retired


def _current_field_value(
    state: CanonicalTaskProjection,
    field: str,
) -> Any:
    if field in state.scalar_values:
        return state.scalar_values[field]
    return [
        fact.value
        for fact in state.collection_facts.get(field, [])
        if fact.active
    ]


def _operation_id(
    delta: TaskDelta,
    operation: TaskFieldOperation,
    delta_index: int,
    operation_index: int,
) -> str:
    payload = {
        "delta_index": delta_index,
        "operation_index": operation_index,
        "link_type": delta.link_type,
        "link_id": delta.link_id,
        "operation": operation.model_dump(),
    }
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _command_operation_id(
    command_id: str,
    lane: str,
    operation_index: int,
    operation: TaskFieldOperation,
) -> str:
    return _stable_payload_id(
        "operation",
        {
            "command_id": command_id,
            "lane": lane,
            "operation_index": operation_index,
            "operation": operation.model_dump(mode="json"),
        },
    )


def _stable_payload_id(prefix: str, payload: dict[str, Any]) -> str:
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return f"{prefix}_{hashlib.sha256(encoded.encode('utf-8')).hexdigest()[:24]}"


def _record_command_rejection(
    state: CanonicalTaskProjection,
    command: AuthorizedTaskCommand,
    *,
    reason: str,
) -> None:
    state.audit_log.append({
        "kind": "rejected_command",
        "command_id": command.command_id,
        "work_key": command.work_key,
        "reason": reason,
        "canonical_unchanged": True,
    })


__all__ = [
    "CanonicalCompetingOperation",
    "CanonicalFact",
    "CanonicalTaskProjection",
    "reduce_authorized_task_commands",
    "reduce_authorized_commands_by_work",
    "reduce_task_deltas",
    "verify_authorized_reducer_replay",
    "verify_reducer_replay",
    "clone_projection_for_formation",
    "projection_from_runtime_record",
    "shadow_reduce_authorized_commands",
    "shadow_reduce_task_deltas",
    "compare_reducer_shadows",
]
