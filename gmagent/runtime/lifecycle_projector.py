from __future__ import annotations

"""Project accepted state proposals; no policy or natural-language logic."""

import copy
from typing import Any

from ..action_protocol.contracts import ActionPlan
from ..domain_contracts import ObservedTaskDelta, UnifiedMessageObservation
from ..domain_contracts.work_lineage import inherit_work_lineage
from ..schema import ChatMessage
from ..task_delta_projection import project_task_delta
from ..task_readiness import score_task_readiness
from .agent_task_revision import reconcile_agent_task_revisions
from .business_state_projector import project_business_state
from .state_store import RuntimeStateStore, _TASK_FIELDS, _task_record, now_iso


def project_state_actions(
    store: RuntimeStateStore,
    message: ChatMessage,
    observation: UnifiedMessageObservation,
    plan: ActionPlan,
) -> list[dict[str, Any]]:
    actions_by_index: dict[int, dict[str, Any]] = {}
    accepted_verdicts = {
        item.proposal_id: item
        for item in plan.verdicts
        if item.proposal_kind == "state" and item.verdict == "ACCEPT"
    }
    for proposal in plan.state_actions:
        verdict = accepted_verdicts[proposal.proposal_id]
        for delta_index in proposal.source_delta_indexes:
            delta = observation.task_deltas[delta_index]
            result = _project_one(
                store,
                message,
                delta,
                proposal.action,
                verdict.resolved_work_ref,
                plan,
                delta_index,
            )
            actions_by_index[delta_index] = result
    return [
        actions_by_index.get(index, {
            "mode": "not_accepted",
            "delta_index": index,
        })
        for index in range(len(observation.task_deltas))
    ]


def _project_one(
    store: RuntimeStateStore,
    message: ChatMessage,
    delta: ObservedTaskDelta,
    action: str,
    target_work_ref: str | None,
    plan: ActionPlan,
    delta_index: int,
) -> dict[str, Any]:
    if action == "record_candidate":
        candidate_id = f"candidate_{plan.validation_digest[:16]}_{delta_index}"
        existing = next(
            (item for item in store.candidates if item.get("id") == candidate_id),
            None,
        )
        candidate = existing or _candidate_record(
            candidate_id,
            message,
            delta,
        )
        project_business_state(store, candidate, delta, message, record_type="candidate", new_identity=existing is None)
        _apply_delta(candidate, delta, message.id, store.group_members)
        if existing is None:
            store.candidates.append(candidate)
            store.metrics["candidateEvents"] += 1
        return {
            "mode": "candidate",
            "candidate_id": candidate_id,
            "delta_index": delta_index,
            "record_action": "updated" if existing else "created",
        }

    if action == "form_task":
        source_candidate = None
        if str(target_work_ref or "").startswith("candidate:"):
            candidate_id = str(target_work_ref).split(":", 1)[1]
            source_candidate = next(
                (
                    item for item in store.candidates
                    if str(item.get("id") or "") == candidate_id
                ),
                None,
            )
        existing_target = str(
            (source_candidate or {}).get("target_task_id") or ""
        )
        task_id = existing_target or (
            f"task_{plan.validation_digest[:16]}_{delta_index}"
        )
        task = store.tasks.get(task_id) or _task_record(
            task_id,
            str((source_candidate or {}).get("title") or _delta_title(delta)),
        )
        created = task_id not in store.tasks
        if created and source_candidate is not None:
            for key in _TASK_FIELDS:
                if key in source_candidate:
                    task[key] = copy.deepcopy(source_candidate[key])
            task["history"] = copy.deepcopy(
                source_candidate.get("history") or []
            )
            inherit_work_lineage(task, source_candidate)
            if source_candidate.get("business_state") is not None:
                task["business_state"] = copy.deepcopy(source_candidate["business_state"])
        if created:
            task["created_by"] = (
                (source_candidate or {}).get("created_by") or message.author
            )
        project_business_state(store, task, delta, message, record_type="task", new_identity=created and source_candidate is None)
        _apply_delta(task, delta, message.id, store.group_members)
        task["authorization_status"] = "verified"
        store.tasks[task_id] = task
        store.metrics["committedEvents"] += 1
        if created:
            store.metrics["autoPromotedTasks"] += 1
        if source_candidate is not None or (
            delta.link_type == "candidate" and delta.link_id
        ):
            candidate = source_candidate or next(
                (
                    item for item in store.candidates
                    if str(item.get("id") or "") == str(delta.link_id)
                ),
                None,
            )
            if candidate is not None:
                candidate.update({
                    "status": "merged",
                    "target_task_id": task_id,
                    "updated_at": now_iso(),
                })
                task["source_candidate_id"] = candidate.get("id")
        return {
            "mode": "task",
            "task_id": task_id,
            "delta_index": delta_index,
            "record_action": "created" if created else "updated",
        }

    kind, ref_id = str(target_work_ref or "").split(":", 1)
    record = _runtime_record(store, kind, ref_id)
    if record is None:
        raise RuntimeError(f"validated work reference disappeared: {target_work_ref}")
    project_business_state(store, record, delta, message, record_type=kind, new_identity=False)
    business_only = (
        delta.business_state is not None
        and not delta.field_ops
        and delta.user_execution_plan is None
        and action == "update_task"
        and set(delta.required_capabilities).issubset(set(record.get("required_capabilities") or []))
        and delta.task_kind in {"general", record.get("task_kind")}
        and delta.execution_commitment == "none"
    )
    if not business_only:
        _apply_delta(record, delta, message.id, store.group_members)
        reconcile_agent_task_revisions(
            store.agent_tasks,
            source_kind=kind,
            source_id=ref_id,
            source=record,
            message_id=message.id,
            updated_at=now_iso(),
        )
    if action == "cancel_task":
        record["status"] = "ignored" if kind == "candidate" else "cancelled"
    elif action == "block_task":
        record["status"] = "blocked"
    elif action == "complete_task":
        record["status"] = "completed"
    elif action == "resolve_blocker" and record.get("status") == "blocked":
        record["status"] = "active"
    if not business_only and record.get("status") in {"ignored", "cancelled", "completed", "blocked"}:
        record["is_runnable"] = False
        record["suggestion_ready"] = False
        record["dispatch_ready"] = False
    return {
        "mode": kind,
        f"{kind}_id": ref_id,
        "target_task_id": ref_id if kind == "task" else None,
        "delta_index": delta_index,
        "record_action": action,
    }


def _apply_delta(
    record: dict[str, Any],
    delta: ObservedTaskDelta,
    message_id: str,
    group_members: list[dict[str, Any]],
) -> None:
    projected = project_task_delta(record, delta)
    record.clear()
    record.update(projected)
    record["revision"] = int(record.get("revision") or 0) + 1
    record["evidence_message_ids"] = list(dict.fromkeys([
        *(record.get("evidence_message_ids") or []),
        *delta.evidence_message_ids,
    ]))
    record["confidence"] = max(
        float(record.get("confidence") or 0),
        float(delta.confidence),
    )
    record["updated_at"] = now_iso()
    record["updated_from_message_id"] = message_id
    record.setdefault("history", []).append({
        "event_type": delta.event_type,
        "message_id": message_id,
        "at": record["updated_at"],
        "source": "v6_action_plan",
        "reason_codes": list(delta.reason_codes),
    })
    readiness = score_task_readiness(record, group_members)
    record.update({
        "readiness_score": int(readiness.get("score") or 0),
        "missing_fields": list(readiness.get("missing_fields") or []),
        "readiness_summary": readiness.get("summary"),
        "is_runnable": bool(readiness.get("is_runnable")),
        "suggestion_ready": bool(readiness.get("is_runnable")),
        "dispatch_ready": bool(readiness.get("is_runnable")),
    })


def _candidate_record(
    candidate_id: str,
    message: ChatMessage,
    delta: ObservedTaskDelta,
) -> dict[str, Any]:
    now = now_iso()
    return {
        "id": candidate_id,
        "work_intent_id": f"work_intent_{candidate_id}",
        "canonical_work_id": f"work_intent_{candidate_id}",
        "is_active_projection": True,
        "status": "pending",
        "group_id": message.group_id,
        "message_id": message.id,
        "origin_message_id": message.id,
        "created_by": message.author,
        "created_at": now,
        "updated_at": now,
        "revision": 0,
        "task_kind": delta.task_kind,
        "required_capabilities": list(delta.required_capabilities),
        "title": _delta_title(delta),
        "objective": None,
        "deliverable": None,
        "owner": None,
        "participants": [],
        "deadline": None,
        "priority": "normal",
        "scope": [],
        "inputs": [],
        "execution_steps": [],
        "user_execution_plan": None,
        "acceptance_criteria": [],
        "constraints": [],
        "dependencies": [],
        "risks": [],
        "field_items": [],
        "evidence_message_ids": [],
        "confidence": 0.0,
        "history": [],
        "formation_signal": delta.formation_signal,
        "promotion_status": "collecting",
        "authorization_status": "unconfirmed",
        "event": {
            "event_type": delta.event_type,
            "task_kind": delta.task_kind,
            "task_description": {"title": _delta_title(delta)},
            "evidence_message_ids": list(delta.evidence_message_ids),
        },
    }


def _runtime_record(
    store: RuntimeStateStore,
    kind: str,
    ref_id: str,
) -> dict[str, Any] | None:
    if kind == "task":
        return store.tasks.get(ref_id)
    records = store.candidates if kind == "candidate" else store.goal_tracks
    return next((item for item in records if str(item.get("id")) == ref_id), None)


def _delta_title(delta: ObservedTaskDelta) -> str:
    return next(
        (
            str(item.value)
            for item in delta.field_ops
            if item.field == "title" and str(item.value or "").strip()
        ),
        "未命名任务",
    )


__all__ = ["project_state_actions"]
