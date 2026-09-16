from __future__ import annotations

"""Closed-world checks for the isolated NEW textual-request contract."""

from typing import Any

from ..action_protocol.helpers import actor_member
from ..action_protocol.execution_permissions import can_start_new_own_request
from ..group_member_policy import member_actor_type, member_name


def validate_request(request: dict, item: Any, store: Any, context: Any) -> str:
    if item.observation is not None:
        raise ValueError("ONESHOT_MIXED_OBSERVATION_FORBIDDEN")
    fields = {"instruction", "agent_ref", "capability_ids", "evidence_message_ids"}
    if not isinstance(request, dict) or set(request) != fields:
        raise ValueError("ONESHOT_REQUEST_FIELDS_INVALID")
    instruction = request["instruction"]
    if not isinstance(instruction, str) or not instruction.strip() or len(instruction) > 6000:
        raise ValueError("ONESHOT_INSTRUCTION_INVALID")
    reference = request["agent_ref"]
    if not isinstance(reference, str) or not reference or reference != reference.strip():
        raise ValueError("ONESHOT_AGENT_ID_INVALID")
    for field in ("capability_ids", "evidence_message_ids"):
        values = request[field]
        if (
            not isinstance(values, list) or not values
            or any(not isinstance(value, str) or not value.strip() or value != value.strip() for value in values)
            or len(set(values)) != len(values)
        ):
            raise ValueError(f"ONESHOT_{field.upper()}_INVALID")
    message = item.message
    metadata = message.metadata or {}
    for keys, minimum in ((('messageVersion', 'message_version'), 1), (('sequence',), 0)):
        value = next((metadata[k] for k in keys if k in metadata), None)
        if value is not None:
            if isinstance(value, bool) or not isinstance(value, (str, int)):
                raise ValueError("ONESHOT_SOURCE_INTEGER_REQUIRED")
            try:
                parsed = int(value)
            except ValueError as exc:
                raise ValueError("ONESHOT_SOURCE_INTEGER_REQUIRED") from exc
            if parsed < minimum or (isinstance(value, str) and str(parsed) != value):
                raise ValueError("ONESHOT_SOURCE_INTEGER_REQUIRED")
    revision = int(metadata.get("messageVersion") or metadata.get("message_version") or 1)
    if (
        not context.message_active or context.message_id != message.id
        or context.group_id != message.group_id or context.author != message.author
        or context.author_type != message.author_type or context.message_revision != revision
    ):
        raise ValueError("ONESHOT_SOURCE_CONTEXT_INVALID")
    actor = actor_member(context.group_members, message.author_id or message.author)
    if (
        context.author_type != "human" or not actor
        or member_actor_type(actor) != "human"
        or context.formation_policy != "auto_authorized"
        or not can_start_new_own_request(actor)
    ):
        raise ValueError("ONESHOT_EXECUTION_NOT_AUTHORIZED")
    matches = [member for member in context.group_members if member.get("id") == reference]
    if len(matches) != 1 or (matches[0].get("actorType") or matches[0].get("actor_type")) != "agent":
        raise ValueError("ONESHOT_AGENT_NOT_IN_DIRECTORY")
    target = matches[0]
    display = member_name(target)
    if not display or sum(member_name(member) == display for member in context.group_members) != 1:
        raise ValueError("ONESHOT_AGENT_DISPLAY_AMBIGUOUS")
    target_metadata = target.get("metadata") if isinstance(target.get("metadata"), dict) else {}
    available = {
        capability.get("id") if isinstance(capability, dict) else capability
        for capability in [*(target.get("capabilities") or []), *(target_metadata.get("capabilities") or [])]
        if isinstance(capability, str) or (
            isinstance(capability, dict) and isinstance(capability.get("id"), str)
        )
    }
    if not set(request["capability_ids"]).issubset(available):
        raise ValueError("ONESHOT_CAPABILITY_NOT_AVAILABLE")
    evidence = set(request["evidence_message_ids"])
    known = {
        record.get("id") for record in store.messages
        if (record.get("groupId") or record.get("group_id")) == message.group_id
        and str((record.get("metadata") or {}).get("lifecycleStatus") or (record.get("metadata") or {}).get("lifecycle_status") or "active") == "active"
    } | {message.id}
    if message.id not in evidence or not evidence.issubset(known):
        raise ValueError("ONESHOT_EVIDENCE_NOT_GROUNDED")
    return display


__all__ = ["validate_request"]
