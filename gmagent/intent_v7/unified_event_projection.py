from __future__ import annotations

"""Mechanical projection of V7.3 work identities and message acts."""

from typing import Any

from ..domain_contracts import ObservedTaskDelta
from ..schema import MessageAct
from ..task_delta_contract import IntentContextLink
from .unified_commitment import project_lifecycle_commitment


def project_observed_delta(
    raw: dict[str, Any],
    message_id: str,
    *,
    event_type: str,
    link_type: str,
    link_id: str | None,
    parent_type: str | None,
    parent_id: str | None,
) -> ObservedTaskDelta:
    evidence = list(dict.fromkeys([
        message_id,
        *(str(value) for value in raw.get("prior_evidence_message_ids") or []),
    ]))
    return ObservedTaskDelta.model_validate({
        "event_type": event_type,
        "operation": "propose_update",
        "link_type": link_type,
        "link_id": link_id,
        "work_relation": (
            "child_work" if parent_id
            else "independent_work" if link_type == "new_intent"
            else "same_work"
        ),
        "parent_link_type": parent_type,
        "parent_link_id": parent_id,
        "task_kind": raw["task_kind"],
        "required_capabilities": raw.get("required_capabilities") or [],
        **project_lifecycle_commitment(raw["lifecycle_commitment"]),
        "delivery_coverage": raw.get("delivery_coverage") or "not_applicable",
        "field_ops": [],
        "user_execution_plan": raw.get("user_execution_plan"),
        "evidence_message_ids": evidence,
        "reason_codes": ["explicit_cancellation"] if event_type == "cancel" else [],
        "reason_summary": "",
        "confidence": raw["confidence"],
        "intent_key": raw["intent_key"],
        "task_fact_authority": "native_v7",
    })


def append_message_act(
    values: list[MessageAct], raw: dict[str, Any], message_id: str,
) -> None:
    act = MessageAct.model_validate({
        **raw,
        "evidence_message_ids": [message_id],
        "confidence": 1.0,
    })
    if act not in values:
        values.append(act)


def project_context_link(
    raw: dict[str, Any], payload: dict[str, Any],
) -> IntentContextLink:
    link_type, link_id = split_required_ref(
        raw["work_ref"], allow_session=True,
    )
    return IntentContextLink.model_validate({
        "link_type": link_type,
        "link_id": link_id,
        "relation": raw["relation"],
        "confidence": raw["confidence"],
        "task_title": _work_titles(payload).get((link_type, link_id), ""),
        "reason_codes": [],
    })


def split_optional_ref(value: Any) -> tuple[str | None, str | None]:
    if value is None:
        return None, None
    return split_required_ref(value)


def split_required_ref(
    value: Any, *, allow_session: bool = False,
) -> tuple[str, str]:
    link_type, separator, link_id = str(value).partition(":")
    allowed = {"candidate", "task"}
    if allow_session:
        allowed.add("session_execution")
    if not separator or link_type not in allowed or not link_id:
        raise ValueError(f"invalid_work_ref:{value}")
    return link_type, link_id


def message_id_for_index(payload: dict[str, Any], index: Any) -> str:
    messages = payload.get("messages") or []
    if not isinstance(index, int) or index < 0 or index >= len(messages):
        return ""
    item = messages[index]
    return str(item.get("message_id") or "") if isinstance(item, dict) else ""


def _work_titles(payload: dict[str, Any]) -> dict[tuple[str, str], str]:
    result = {
        (str(item.get("type") or ""), str(item.get("id") or "")):
        str(item.get("title") or "")
        for collection in ("work_items", "active_work_index")
        for item in payload.get(collection) or []
        if isinstance(item, dict)
    }
    result.update({
        ("session_execution", str(item.get("message_id"))):
        str(item.get("title") or "")
        for item in payload.get("session_agent_executions") or []
        if isinstance(item, dict) and item.get("message_id")
    })
    return result


__all__ = [
    "append_message_act", "message_id_for_index", "project_context_link",
    "project_observed_delta", "split_optional_ref", "split_required_ref",
]
