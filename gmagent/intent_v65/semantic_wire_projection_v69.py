from __future__ import annotations

"""Lossless sparse-wire projection into the stable V6.5 domain contract."""

from typing import Any

from ..domain_contracts import ObservedTaskDelta, SemanticObservation
from ..schema import MessageAct
from ..task_delta_contract import IntentContextLink, TaskFieldOperation


def project_sparse_observation(
    raw: dict[str, Any],
    payload: dict[str, Any],
) -> SemanticObservation:
    message_id = _message_id(payload, int(raw["message_index"]))
    acts = tuple(
        MessageAct.model_validate({
            **item,
            "evidence_message_ids": [message_id],
            "confidence": 1.0,
        })
        for item in raw.get("message_acts") or []
    )
    deltas = tuple(
        _project_delta(item, message_id, payload)
        for item in raw.get("task_deltas") or []
    )
    titles = _work_titles(payload)
    links = tuple(
        IntentContextLink.model_validate({
            **item,
            "task_title": titles.get(
                (str(item["link_type"]), str(item.get("link_id") or "")),
                "",
            ),
            "reason_codes": [],
        })
        for item in raw.get("context_links") or []
    )
    return SemanticObservation(
        message_id=message_id,
        execution_followup=raw.get("execution_followup") or "none",
        message_acts=acts,
        task_deltas=deltas,
        context_links=links,
    )


def _project_delta(
    raw: dict[str, Any],
    message_id: str,
    payload: dict[str, Any],
) -> ObservedTaskDelta:
    parent = raw.get("parent")
    evidence = list(dict.fromkeys([
        message_id,
        *(str(item) for item in raw.get("prior_evidence_message_ids") or []),
    ]))
    from ..lifecycle_contract.instruction_wire import projected_operations
    operations = [
        TaskFieldOperation.model_validate({
            "field": item["field"],
            "operation": item["operation"],
            "value": item.get("value"),
            "semantic_key": item["field"],
            "conflict_key": None,
            "target_fact_ids": [],
            "evidence_message_ids": evidence,
            "reason": item.get("projection_contract", ""),
        })
        for item in projected_operations(raw, payload)
    ]
    link_type = str(raw["link_type"])
    return ObservedTaskDelta.model_validate({
        "event_type": raw["event_type"],
        "operation": "propose_update",
        "link_type": link_type,
        "link_id": raw.get("link_id"),
        "work_relation": (
            "child_work" if parent
            else "independent_work" if link_type == "new_intent"
            else "same_work"
        ),
        "parent_link_type": parent.get("link_type") if parent else None,
        "parent_link_id": parent.get("link_id") if parent else None,
        "task_kind": raw["task_kind"],
        "required_capabilities": raw.get("required_capabilities") or [],
        "formation_signal": raw["formation_signal"],
        "execution_commitment": raw["execution_commitment"],
        "commitment_evidence": raw.get("commitment_evidence") or [],
        "delivery_coverage": raw.get("delivery_coverage") or "not_applicable",
        "field_ops": operations,
        "user_execution_plan": raw.get("user_execution_plan"),
        "evidence_message_ids": evidence,
        "reason_codes": ["explicit_cancellation"] if raw["event_type"] == "cancel" else [],
        "reason_summary": "",
        "confidence": raw["confidence"],
        "intent_key": raw["intent_key"],
    })


def _work_titles(payload: dict[str, Any]) -> dict[tuple[str, str], str]:
    values: dict[tuple[str, str], str] = {}
    items = [*(payload.get("work_items") or []), *(payload.get("active_work_index") or [])]
    for item in items:
        if not isinstance(item, dict):
            continue
        key = (str(item.get("type") or ""), str(item.get("id") or ""))
        values.setdefault(key, str(item.get("title") or ""))
    for item in payload.get("session_agent_executions") or []:
        if isinstance(item, dict) and item.get("message_id"):
            values[("session_execution", str(item["message_id"]))] = str(item.get("title") or "")
    return values


def _message_id(payload: dict[str, Any], index: int) -> str:
    messages = payload.get("messages") or []
    if index < 0 or index >= len(messages):
        raise ValueError(f"unknown_message_index:{index}")
    value = messages[index]
    if not isinstance(value, dict):
        raise ValueError(f"invalid_message_index:{index}")
    message_id = str(value.get("message_id") or "")
    if not message_id:
        raise ValueError(f"missing_message_id_for_index:{index}")
    return message_id


__all__ = ["project_sparse_observation"]
