from __future__ import annotations

"""Business observation commit inside the already-authorized V6 effect."""

from copy import deepcopy
from datetime import datetime
from typing import Any

from ..mutation_authorization import compile_mutation_authorization
from ..schema import ChatMessage
from ..task_delta_contract import TaskDelta
from ..task_delta_reducer import CanonicalTaskProjection, reduce_authorized_task_commands


def available_business_evidence(messages: list[dict[str, Any]], current: ChatMessage) -> set[str]:
    """Use present, nonwithdrawn, nonfuture records, not model-supplied IDs."""
    result: set[str] = set()
    try:
        current_time = datetime.fromisoformat(current.timestamp.replace("Z", "+00:00"))
    except (ValueError, TypeError, OverflowError):
        return result
    records = [*messages, current.model_dump(by_alias=True)]
    withdrawn: set[str] = set()
    for record in records:
        if not isinstance(record, dict):
            continue
        message_id = str(record.get("id") or "")
        metadata = record.get("metadata") if isinstance(record.get("metadata"), dict) else {}
        unavailable_statuses = {"withdrawn", "deleted", "retracted", "recalled"}
        if any(record.get(flag) or metadata.get(flag) for flag in ("withdrawn", "deleted", "is_withdrawn", "is_deleted")) or any(str(value or "").lower() in unavailable_statuses for value in (record.get("status"), metadata.get("lifecycleStatus"))):
            withdrawn.add(message_id)
            continue
        try:
            observed = datetime.fromisoformat(str(record.get("timestamp") or "").replace("Z", "+00:00"))
            if observed.tzinfo is not None and current_time.tzinfo is not None and observed <= current_time and str(record.get("text") or "").strip():
                result.add(message_id)
        except (ValueError, TypeError, OverflowError):
            continue
    return result.difference(withdrawn)


def project_business_state(
    store: Any,
    record: dict[str, Any],
    delta: TaskDelta,
    message: ChatMessage,
    *,
    record_type: str,
    new_identity: bool,
) -> None:
    """Narrow bridge: never replace V6 field/lifecycle/dispatch semantics."""
    if delta.business_state is None:
        return
    work_key = f"{record_type}:{record['id']}"
    business_revision = int(((record.get("business_state") or {}).get("commit") or {}).get("revision") or 0)
    # The plan already resolved identity. Only business observations travel
    # through this extra gate; accepted field operations remain owned by V6.
    raw = delta.model_dump(mode="json", include=set(TaskDelta.model_fields))
    raw.update({
        "link_type": "new_intent" if new_identity else record_type,
        "link_id": None if new_identity else record["id"],
        "work_relation": "independent_work" if new_identity else "same_work",
        "parent_link_type": None, "parent_link_id": None,
        "event_type": "update", "formation_signal": "none",
        "operation": "propose_update", "execution_commitment": "none",
        "field_ops": [], "user_execution_plan": None,
    })
    batch = compile_mutation_authorization(
        message=message,
        deltas=[TaskDelta.model_validate(raw)],
        runtime_records={work_key: {**record, "revision": business_revision}},
        group_members=store.group_members,
        available_evidence_message_ids=available_business_evidence(store.messages, message),
    )
    command = batch.commands[0]
    # Business observation revisions are independent of execution-spec CAS.
    # A new brief must not suspend running work or release queued work.
    command.expected_revision = business_revision
    previous = store.canonical_work_projections.get(work_key) or {}
    seed = CanonicalTaskProjection.model_validate(deepcopy(previous))
    seed.business_state = deepcopy(record.get("business_state"))
    seed.revision = command.expected_revision
    reduced = reduce_authorized_task_commands(seed, [command])
    if reduced.business_state is not None:
        record["business_state"] = deepcopy(reduced.business_state)
    new_audit = reduced.audit_log[len(seed.audit_log):]
    latest_verdict = new_audit[-1] if new_audit else {}
    record["business_state_last_verdict"] = {
        "command_id": command.command_id,
        "verdict": "accepted" if latest_verdict.get("kind") == "accepted_business_state" else "rejected",
        "reason_codes": list(latest_verdict.get("reason_codes") or ([] if new_audit else ["replayed_business_command"])),
    }
    # This bridge owns only business observations and their commit audit.
    # Preserve every other canonical field, including legacy projections.
    committed = seed.model_dump(mode="json")
    committed.update({
        "business_state": deepcopy(reduced.business_state),
        "revision": int(previous.get("revision") or 0),
        "processed_command_ids": list(reduced.processed_command_ids),
        "audit_log": deepcopy(reduced.audit_log),
    })
    store.canonical_work_projections[work_key] = committed
