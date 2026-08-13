from __future__ import annotations

import json
import hashlib
import re
import time
from collections.abc import Callable
from typing import Any, TypeVar

import httpx

from .intent_skill import INTENT_SKILL_INSTRUCTIONS
from .llm_io_logging import emit_llm_io
from .fact_semantics import repair_composable_conflict_groups
from .execution_decision_normalizer import normalize_model_execution_decision
from .openai_client import _normalize_usage
from .prompt_cache import (
    build_prompt_cache_diagnostics,
    serialize_prompt_payload,
)
from .schema import (
    INTENT_OUTPUT_SCHEMA,
    IntentResult,
    canonical_task_affected_field,
)


T = TypeVar("T")


class StructuredOutputError(ValueError):
    """A provider responded, but its structured payload could not be trusted."""

    def __init__(
        self,
        message: str,
        *,
        category: str,
        response_meta: dict[str, Any],
        output_text: str,
        error_position: int | None = None,
    ) -> None:
        super().__init__(message)
        self.category = category
        self.response_meta = response_meta
        self.output_length = len(output_text)
        self.output_sha256 = hashlib.sha256(output_text.encode("utf-8")).hexdigest()
        # Kept only on the in-memory exception so the single-message recovery
        # lane can reuse a parseable semantic payload.  Logs and persisted
        # diagnostics continue to expose only length/hash/excerpt.
        self.output_text = output_text
        self.error_position = error_position
        self.error_context_excerpt = _error_context_excerpt(
            output_text,
            error_position,
        )


_REASON_CODES = {
    "explicit_task_request", "explicit_deliverable", "explicit_owner",
    "explicit_execution_plan",
    "explicit_deadline", "explicit_constraint", "explicit_risk",
    "explicit_decision", "explicit_cancellation", "existing_candidate_match",
    "existing_task_match", "single_target_match", "proposal_only",
    "authorized_decision", "unauthorized_sensitive_change", "competing_values",
    "requires_human_confirmation", "missing_required_fields",
    "insufficient_evidence", "duplicate_or_no_change", "acknowledgement_only",
    "risk_or_blocker", "consensus_reached", "agent_handoff_requested",
    "agent_task_runnable", "collaboration_value", "recent_intervention_exists",
    "prefilter_only", "context_reference", "downstream_dependency_impact",
    "explicit_task_formation", "explicit_task_confirmation", "self_commitment",
    "system_planning_requested", "system_planning_defaulted",
    "natural_execution_commitment", "group_autonomy_policy",
    "autonomous_suggestion", "autonomous_safe_execution",
    "cross_scope_bundle", "child_bundle_merge", "social_or_non_task",
    "joke_or_banter", "harassment_or_threat", "mixed_noise_and_task_fact",
    "no_state_change",
}
_REASON_CODE_ALIASES = {
    "author_has_decision_authority": "authorized_decision",
    "decision_authority_confirmed": "authorized_decision",
    "deliverable_defined": "explicit_deliverable",
    "task_scope_clear": "explicit_deliverable",
    "deadline_defined": "explicit_deadline",
    "owner_defined": "explicit_owner",
    "ready_for_agent": "agent_task_runnable",
}
_TASK_DESCRIPTION_LIST_FIELDS = {
    "participants", "scope", "inputs", "execution_steps",
    "acceptance_criteria", "constraints", "dependencies", "risks",
}
_TASK_DESCRIPTION_TEXT_FIELDS = {
    "title", "objective", "deliverable", "owner", "deadline",
}
_FIELD_MUTATION_FIELDS = {
    "scope", "inputs", "execution_steps", "acceptance_criteria",
    "constraints", "dependencies", "risks",
}
_FIELD_MUTATION_ALIASES = {
    "dependency": "dependencies",
    "risk": "risks",
}
_INTERNAL_POLICIES = {
    "ignore", "observe", "await_confirmation", "commit", "clarify", "sync",
    "remind", "escalate", "dispatch_agent", "suggest_agent",
}
_EXTERNAL_ACTIONS = {
    "none", "group_message", "private_message", "dispatch_agent",
    "suggest_agent", "escalate",
}


async def call_openai_compatible_intent_skill(
    payload: dict[str, Any],
    *,
    api_key: str,
    base_url: str,
    model: str,
    provider_label: str,
    timeout_seconds: float,
    request_overrides: dict[str, Any] | None = None,
    structured_output_mode: str = "json_schema",
    strict_tool_schema: bool = False,
) -> tuple[IntentResult, dict[str, Any]]:
    schema_repairs: list[str] = []
    result, response_meta = await call_openai_compatible_structured_skill(
        payload,
        api_key=api_key,
        base_url=base_url,
        model=model,
        provider_label=provider_label,
        timeout_seconds=timeout_seconds,
        instructions=INTENT_SKILL_INSTRUCTIONS,
        output_name="gm_agent_intent_result_v2",
        output_schema=INTENT_OUTPUT_SCHEMA,
        tool_name="emit_gm_agent_intent_result_v2",
        tool_description="Return the GM Agent intent analysis for the current message.",
        parse_output=lambda text: _parse_intent_output(text, schema_repairs),
        request_overrides=request_overrides,
        structured_output_mode=structured_output_mode,
        strict_tool_schema=strict_tool_schema,
    )
    return result, {**response_meta, "schema_repairs": schema_repairs}


async def call_openai_compatible_structured_skill(
    payload: dict[str, Any],
    *,
    api_key: str,
    base_url: str,
    model: str,
    provider_label: str,
    timeout_seconds: float,
    instructions: str,
    output_name: str,
    output_schema: dict[str, Any],
    parse_output: Callable[[str], T],
    tool_name: str | None = None,
    tool_description: str = "Return the requested structured result.",
    request_overrides: dict[str, Any] | None = None,
    structured_output_mode: str = "json_schema",
    strict_tool_schema: bool = False,
) -> tuple[T, dict[str, Any]]:
    """Call an OpenAI-compatible chat endpoint with a caller-owned schema."""
    cache_diagnostics = build_prompt_cache_diagnostics(
        payload,
        model=model,
        instructions=instructions,
        output_name=output_name,
        output_schema=output_schema,
    )
    request_body: dict[str, Any] = {
        "model": model,
        "messages": [
            {"role": "system", "content": instructions},
            {"role": "user", "content": serialize_prompt_payload(payload)},
        ],
    }
    selected_tool_name = tool_name or f"emit_{output_name}"
    if structured_output_mode == "named_tool":
        request_body.update({
            "tools": [{
                "type": "function",
                "function": {
                    "name": selected_tool_name,
                    "description": tool_description,
                    "parameters": output_schema,
                    **({"strict": True} if strict_tool_schema else {}),
                },
            }],
            # ModelArts V2 currently requires the OpenAI-compatible nested shape.
            "tool_choice": {
                "type": "function",
                "function": {"name": selected_tool_name},
            },
        })
    elif structured_output_mode == "json_schema":
        request_body["response_format"] = {
            "type": "json_schema",
            "json_schema": {
                "name": output_name,
                "schema": output_schema,
                "strict": True,
            },
        }
    else:
        raise ValueError(f"unsupported structured output mode: {structured_output_mode}")
    request_body.update(request_overrides or {})

    endpoint = f"{base_url.rstrip('/')}/chat/completions"
    started = time.perf_counter()
    try:
        async with httpx.AsyncClient(timeout=timeout_seconds) as client:
            response = await client.post(
                endpoint,
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
                json=request_body,
            )
    except Exception as exc:
        emit_llm_io(
            phase=f"gmagent.{output_name}",
            provider=provider_label.lower(),
            model=model,
            request_body=request_body,
            response_body=None,
            duration_ms=int((time.perf_counter() - started) * 1000),
            status="transport_error",
            error=f"{type(exc).__name__}: {exc}",
        )
        raise

    if response.status_code >= 400:
        emit_llm_io(
            phase=f"gmagent.{output_name}",
            provider=provider_label.lower(),
            model=model,
            request_body=request_body,
            response_body={"raw": response.text[:4000]},
            duration_ms=int((time.perf_counter() - started) * 1000),
            status=response.status_code,
            error=f"provider HTTP {response.status_code}",
        )
        raise RuntimeError(
            f"{provider_label} API {response.status_code}: {response.text[:600]}"
        )

    body = response.json()
    output_text = (
        extract_tool_call_arguments(body, selected_tool_name)
        if structured_output_mode == "named_tool"
        else extract_chat_output_text(body)
    )
    if not output_text:
        expected = "named tool arguments" if structured_output_mode == "named_tool" else "assistant JSON"
        raise RuntimeError(f"{provider_label} response did not contain {expected}")
    response_meta = {
        "response_id": body.get("id"),
        "usage": _normalize_usage(body.get("usage")),
        "finish_reason": _finish_reason(body),
        "structured_output_mode": structured_output_mode,
        "strict_tool_schema": strict_tool_schema,
        **cache_diagnostics,
        "prompt_cache_key_sent": False,
    }
    try:
        result = parse_output(output_text)
    except json.JSONDecodeError as exc:
        emit_llm_io(
            phase=f"gmagent.{output_name}", provider=provider_label.lower(), model=model,
            request_body=request_body, response_body=body,
            duration_ms=int((time.perf_counter() - started) * 1000), status=response.status_code,
            error=str(exc),
        )
        raise StructuredOutputError(
            f"invalid structured JSON: {exc}",
            category="invalid_json_arguments",
            response_meta=response_meta,
            output_text=output_text,
            error_position=exc.pos,
        ) from exc
    except Exception as exc:
        emit_llm_io(
            phase=f"gmagent.{output_name}", provider=provider_label.lower(), model=model,
            request_body=request_body, response_body=body,
            duration_ms=int((time.perf_counter() - started) * 1000), status=response.status_code,
            error=str(exc),
        )
        raise StructuredOutputError(
            f"structured output schema validation failed: {exc}",
            category="schema_validation_error",
            response_meta=response_meta,
            output_text=output_text,
        ) from exc

    emit_llm_io(
        phase=f"gmagent.{output_name}",
        provider=provider_label.lower(),
        model=model,
        request_body=request_body,
        response_body=body,
        parsed_output=(result.model_dump() if hasattr(result, "model_dump") else result),
        duration_ms=int((time.perf_counter() - started) * 1000),
        status=response.status_code,
    )
    return result, response_meta


def _parse_intent_output(
    output_text: str,
    schema_repairs: list[str],
) -> IntentResult:
    try:
        normalized_json = normalize_json_output(output_text)
        data = json.loads(normalized_json)
        return IntentResult.model_validate(
            normalize_intent_schema_aliases(data, repairs=schema_repairs)
        )
    except json.JSONDecodeError as exc:
        if exc.msg != "Extra data":
            raise

    # Some providers occasionally concatenate a second JSON value to otherwise
    # valid tool arguments. Accept the first value only when it independently
    # satisfies the complete IntentResult schema.
    text = _unwrap_json_output(output_text)
    start = text.find("{")
    if start < 0:
        raise json.JSONDecodeError("Expecting value", text, 0)
    first_value, end = json.JSONDecoder().raw_decode(text, start)
    if not text[end:].strip():
        raise json.JSONDecodeError("Expecting extra data", text, end)
    result = IntentResult.model_validate(
        normalize_intent_schema_aliases(first_value, repairs=schema_repairs)
    )
    _record_repair(schema_repairs, "trimmed_trailing_output_after_valid_intent_json")
    return result


def _finish_reason(body: dict[str, Any]) -> str | None:
    choices = body.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        return None
    value = choices[0].get("finish_reason")
    return str(value) if value is not None else None


def _error_context_excerpt(
    output_text: str,
    error_position: int | None,
    *,
    radius: int = 120,
) -> str:
    if not output_text:
        return ""
    position = error_position if isinstance(error_position, int) else len(output_text)
    start = max(0, position - radius)
    end = min(len(output_text), position + radius)
    relative = max(0, min(position - start, end - start))
    excerpt = (
        output_text[start : start + relative]
        + "<<<JSON_ERROR>>>"
        + output_text[start + relative : end]
    )
    return re.sub(r"[\r\n\t]+", " ", excerpt).strip()


def extract_chat_output_text(body: dict[str, Any]) -> str:
    choices = body.get("choices")
    if not isinstance(choices, list) or not choices:
        return ""
    message = choices[0].get("message") if isinstance(choices[0], dict) else None
    if not isinstance(message, dict):
        return ""
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, dict):
        return json.dumps(content, ensure_ascii=False)
    if isinstance(content, list):
        text_parts = [
            part.get("text", "")
            for part in content
            if isinstance(part, dict) and isinstance(part.get("text"), str)
        ]
        return "".join(text_parts)
    return ""


def extract_tool_call_arguments(body: dict[str, Any], tool_name: str) -> str:
    choices = body.get("choices")
    if not isinstance(choices, list) or not choices:
        return ""
    message = choices[0].get("message") if isinstance(choices[0], dict) else None
    if not isinstance(message, dict):
        return ""
    tool_calls = message.get("tool_calls")
    if isinstance(tool_calls, dict):
        tool_calls = [tool_calls]
    if not isinstance(tool_calls, list):
        return ""
    for tool_call in tool_calls:
        function = tool_call.get("function") if isinstance(tool_call, dict) else None
        if not isinstance(function, dict) or function.get("name") != tool_name:
            continue
        arguments = function.get("arguments")
        if isinstance(arguments, str):
            return arguments
        if isinstance(arguments, dict):
            return json.dumps(arguments, ensure_ascii=False)
    return ""


def normalize_json_output(output_text: str) -> str:
    """Remove common compatibility wrappers without changing the JSON payload."""
    text = _unwrap_json_output(output_text)

    try:
        json.loads(text)
        return text
    except json.JSONDecodeError:
        start = text.find("{")
        end = text.rfind("}")
        if start >= 0 and end > start:
            candidate = text[start : end + 1]
            json.loads(candidate)
            return candidate
        raise


def _unwrap_json_output(output_text: str) -> str:
    text = output_text.strip()
    fenced = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", text, flags=re.DOTALL | re.IGNORECASE)
    return fenced.group(1).strip() if fenced else text


def normalize_intent_schema_aliases(
    data: Any,
    *,
    repairs: list[str] | None = None,
) -> Any:
    """Canonicalize common OpenAI-compatible model aliases before strict validation."""
    if not isinstance(data, dict):
        return data

    repair_log = repairs if repairs is not None else []
    raw_role = str(data.get("message_role_in_task") or "")
    normalized_role = {
        "block": "raise_risk",
        "blocked": "raise_risk",
        "unblock": "report_progress",
        "unblocked": "report_progress",
        "accept_task": "decision",
        "task_accepted": "decision",
        "risk_escalation": "raise_risk",
        "progress": "report_progress",
        "clarification": "ask_help",
        "assign": "assign_owner",
        "constraint": "add_constraint",
    }.get(raw_role, raw_role)
    if normalized_role != raw_role:
        data["message_role_in_task"] = normalized_role
        _record_repair(repair_log, f"aliased_message_role:{raw_role}->{normalized_role}")

    for event in data.get("task_events") or []:
        if not isinstance(event, dict):
            continue
        raw_event_type = str(event.get("event_type") or "")
        normalized_event_type = {
            "approval": "approval_required",
        }.get(raw_event_type, raw_event_type)
        if normalized_event_type != raw_event_type:
            event["event_type"] = normalized_event_type
            _record_repair(
                repair_log,
                f"aliased_task_event_type:{raw_event_type}->{normalized_event_type}",
            )
        description = event.get("task_description")
        if isinstance(description, dict):
            for field in _TASK_DESCRIPTION_TEXT_FIELDS:
                if field in description:
                    description[field] = _normalize_text_value(description.get(field))
            if not description.get("title"):
                description["title"] = "未命名任务"
            if description.get("priority") not in {"low", "normal", "high", "urgent"}:
                description["priority"] = "normal"
            for field in _TASK_DESCRIPTION_LIST_FIELDS:
                if field in description:
                    description[field] = _normalize_string_list(description.get(field))
        _normalize_field_mutations(event, description, repair_log)
        fields = event.get("affected_fields")
        if isinstance(fields, list):
            normalized_fields: list[str] = []
            for field in fields:
                canonical = canonical_task_affected_field(field)
                if canonical and canonical not in normalized_fields:
                    normalized_fields.append(canonical)
            event["affected_fields"] = normalized_fields
        _normalize_reason_codes(event)

    normalized_context_links: list[dict[str, Any]] = []
    for index, item in enumerate(data.get("context_links") or []):
        if not isinstance(item, dict):
            _record_repair(repair_log, f"dropped_invalid_context_link:{index}")
            continue
        # Context links are optional evidence aids. A null/missing identity
        # cannot refer to any runtime object and is safer to discard than to
        # invent; canonical task events and MessageActs remain fully validated.
        if (
            item.get("link_type") not in {"candidate", "task"}
            or not str(item.get("link_id") or "").strip()
            or not str(item.get("task_title") or "").strip()
        ):
            _record_repair(repair_log, f"dropped_invalid_context_link:{index}")
            continue
        _normalize_reason_codes(item)
        normalized_context_links.append(item)
    if isinstance(data.get("context_links"), list):
        data["context_links"] = normalized_context_links
    for item in data.get("collaboration_intents") or []:
        if isinstance(item, dict):
            raw_intent_type = str(item.get("intent_type") or "")
            normalized_intent_type = {
                "risk_reminder": "remind",
                "reminder": "remind",
                "clarification": "ask_clarification",
                "sync": "group_sync",
                "summary": "summarize",
                "tool_call": "call_tool",
                # Providers sometimes copy the outward GM action vocabulary
                # into CollaborationIntent.  Both values describe assignment
                # coordination; execution authority still comes exclusively
                # from gm_agent_decision and the normal policy gates.
                "suggest_agent": "assign",
                "dispatch_agent": "assign",
            }.get(raw_intent_type, raw_intent_type)
            if normalized_intent_type != raw_intent_type:
                item["intent_type"] = normalized_intent_type
                _record_repair(
                    repair_log,
                    "aliased_collaboration_intent:"
                    f"{raw_intent_type}->{normalized_intent_type}",
                )
            _normalize_reason_codes(item)

    decision = data.get("gm_agent_decision")
    if isinstance(decision, dict):
        decision["action"] = {
            "suggest_agent": "suggest_agent_task",
            "dispatch_agent": "create_agent_task",
            "clarify": "ask_clarification",
        }.get(decision.get("action"), decision.get("action"))
        normalized_action = decision.get("action")
        internal_policy = {
            "suggest_agent_task": "suggest_agent",
            "create_agent_task": "dispatch_agent",
            "ask_clarification": "clarify",
        }.get(decision.get("internal_policy"), decision.get("internal_policy"))
        if internal_policy == "create_or_update_agent_task":
            internal_policy = {
                "create_agent_task": "dispatch_agent",
                "suggest_agent_task": "suggest_agent",
            }.get(normalized_action, "commit")
        if internal_policy not in _INTERNAL_POLICIES:
            internal_policy = {
                "silence": "ignore",
                "hold": "observe",
                "ask_clarification": "clarify",
                "private_confirm": "await_confirmation",
                "group_sync": "sync",
                "update_task": "commit",
                "create_agent_task": "dispatch_agent",
                "suggest_agent_task": "suggest_agent",
                "risk_reminder": "remind",
                "escalate": "escalate",
            }.get(normalized_action, "ignore")
        decision["internal_policy"] = internal_policy
        external_action = decision.get("external_action")
        if external_action not in _EXTERNAL_ACTIONS:
            decision["external_action"] = {
                "ask_clarification": "group_message",
                "private_confirm": "private_message",
                "group_sync": "group_message",
                "create_agent_task": "dispatch_agent",
                "suggest_agent_task": "suggest_agent",
                "risk_reminder": "group_message",
                "escalate": "escalate",
            }.get(normalized_action, "none")
        _normalize_reason_codes(decision)
    normalize_model_execution_decision(
        data.get("execution_decision"),
        data.get("message_acts"),
        repairs=repair_log,
        evidence_id="intent",
        has_task_events=bool(data.get("task_events")),
    )
    return data


def _normalize_field_mutations(
    event: dict[str, Any],
    description: Any,
    repairs: list[str],
) -> None:
    """Repair provider schema drift without inventing task facts."""
    mutations = event.get("field_mutations")
    if isinstance(mutations, dict):
        mutations = [mutations]
        _record_repair(repairs, "wrapped_field_mutations_object")
    if not isinstance(mutations, list):
        return

    normalized: list[dict[str, Any]] = []
    for mutation in mutations:
        if not isinstance(mutation, dict):
            _record_repair(repairs, "dropped_invalid_field_mutation")
            continue
        raw_field = str(mutation.get("field") or "")
        field = _FIELD_MUTATION_ALIASES.get(raw_field, raw_field)
        if field in _FIELD_MUTATION_FIELDS:
            if field != raw_field:
                mutation["field"] = field
                _record_repair(repairs, f"aliased_field_mutation:{raw_field}->{field}")
            normalized.append(mutation)
            continue

        moved = _move_scalar_mutation_to_description(mutation, description)
        action = "moved" if moved else "dropped"
        label = raw_field or "missing_field"
        _record_repair(repairs, f"{action}_scalar_field_mutation:{label}")

    for repair in repair_composable_conflict_groups(normalized):
        _record_repair(repairs, repair)
    event["field_mutations"] = normalized


def _move_scalar_mutation_to_description(
    mutation: dict[str, Any],
    description: Any,
) -> bool:
    if not isinstance(description, dict) or mutation.get("operation") == "remove":
        return False
    field = str(mutation.get("field") or "")
    value = mutation.get("value")
    if field in _TASK_DESCRIPTION_TEXT_FIELDS:
        if description.get(field):
            return False
        normalized = _normalize_text_value(value)
        if normalized:
            description[field] = normalized
            return True
    if field == "participants" and not description.get(field):
        normalized_list = _normalize_string_list(value)
        if normalized_list:
            description[field] = normalized_list
            return True
    if field == "priority" and not description.get(field):
        if value in {"low", "normal", "high", "urgent"}:
            description[field] = value
            return True
    return False


def _record_repair(repairs: list[str], repair: str) -> None:
    if repair not in repairs:
        repairs.append(repair)


def _normalize_reason_codes(item: dict[str, Any]) -> None:
    values = item.get("reason_codes")
    if not isinstance(values, list):
        return
    result: list[str] = []
    for value in values:
        canonical = _REASON_CODE_ALIASES.get(str(value), str(value))
        if canonical in _REASON_CODES and canonical not in result:
            result.append(canonical)
    item["reason_codes"] = result


def _normalize_string_list(value: Any) -> list[str]:
    values = value if isinstance(value, list) else [value]
    result: list[str] = []
    preferred_keys = (
        "value", "text", "description", "name", "title", "after", "fact_value",
    )
    for item in values:
        candidates: list[Any]
        if isinstance(item, str):
            candidates = [item]
        elif isinstance(item, dict):
            candidates = [item.get(key) for key in preferred_keys]
        else:
            candidates = []
        for candidate in candidates:
            nested = candidate if isinstance(candidate, list) else [candidate]
            for nested_item in nested:
                text = nested_item.strip() if isinstance(nested_item, str) else ""
                if text and text not in result:
                    result.append(text)
            if any(isinstance(value, (str, list)) and value for value in nested):
                break
    return result


def _normalize_text_value(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        return value.strip() or None
    values = _normalize_string_list(value)
    return "；".join(values) or None
