from __future__ import annotations

import json
import hashlib
import os
import re
import time
from collections.abc import Callable
from copy import deepcopy
from typing import Any, TypeVar

import httpx

from .intent_skill import INTENT_SKILL_INSTRUCTIONS, TASK_DELTA_SKILL_INSTRUCTIONS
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
from .task_delta_contract import (
    INTENT_DELTA_OUTPUT_SCHEMA,
    IntentDeltaResult,
    canonicalize_task_delta_transport_aliases,
    intent_delta_to_legacy,
)
from .structured_output_normalizer import (
    normalize_structured_output_defaults,
    repair_common_structured_json_syntax,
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


class OpenAICompatibleAPIError(RuntimeError):
    """A provider returned a non-success OpenAI-compatible HTTP response."""

    def __init__(
        self,
        provider_label: str,
        status_code: int,
        response_text: str,
    ) -> None:
        self.provider_label = provider_label
        self.status_code = status_code
        self.response_text = response_text
        self.error_code = _provider_error_code(response_text)
        super().__init__(
            f"{provider_label} API {status_code}: {response_text[:600]}"
        )


_REASON_CODES = {
    "explicit_task_request", "explicit_deliverable", "explicit_owner",
    "explicit_execution_plan",
    "explicit_deadline", "explicit_constraint", "explicit_risk",
    "explicit_decision", "explicit_cancellation", "existing_candidate_match",
    "existing_task_match", "proposal_only",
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
    max_output_tokens: int | None = None,
) -> tuple[IntentResult, dict[str, Any]]:
    schema_repairs: list[str] = []
    transport_canonicalizations: list[str] = []
    contract_version = os.getenv(
        "GM_AGENT_INTENT_CONTRACT_VERSION",
        "3.0",
    ).strip()
    use_v3 = contract_version != "2.0"
    result, response_meta = await call_openai_compatible_structured_skill(
        payload,
        api_key=api_key,
        base_url=base_url,
        model=model,
        provider_label=provider_label,
        timeout_seconds=timeout_seconds,
        instructions=(
            TASK_DELTA_SKILL_INSTRUCTIONS if use_v3 else INTENT_SKILL_INSTRUCTIONS
        ),
        output_name=(
            "gm_agent_intent_delta_v3" if use_v3 else "gm_agent_intent_result_v2"
        ),
        output_schema=(INTENT_DELTA_OUTPUT_SCHEMA if use_v3 else INTENT_OUTPUT_SCHEMA),
        tool_name=(
            "emit_gm_agent_intent_delta_v3"
            if use_v3
            else "emit_gm_agent_intent_result_v2"
        ),
        tool_description="Return the GM Agent intent analysis for the current message.",
        parse_output=(
            lambda text: _parse_task_delta_output(
                text,
                transport_canonicalizations,
            )
            if use_v3
            else _parse_intent_output(text, schema_repairs)
        ),
        request_overrides=request_overrides,
        structured_output_mode=structured_output_mode,
        strict_tool_schema=strict_tool_schema,
        max_output_tokens=max_output_tokens,
    )
    return result, {
        **response_meta,
        "schema_repairs": schema_repairs,
        "transport_canonicalizations": transport_canonicalizations,
        "intent_contract_version": "3.0" if use_v3 else "2.0",
    }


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
    max_output_tokens: int | None = None,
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
    if max_output_tokens is not None:
        request_body["max_tokens"] = int(max_output_tokens)
    selected_tool_name = tool_name or f"emit_{output_name}"
    if structured_output_mode in {"named_tool", "named_tool_auto"}:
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
        })
        if structured_output_mode == "named_tool":
            # ModelArts V2 and DeepSeek non-thinking mode support the explicit
            # OpenAI-compatible nested shape. DeepSeek thinking mode only
            # accepts automatic tool selection.
            request_body["tool_choice"] = {
                "type": "function",
                "function": {"name": selected_tool_name},
            }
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
        raise OpenAICompatibleAPIError(
            provider_label,
            response.status_code,
            response.text[:4000],
        )

    body = response.json()
    choices = body.get("choices") or []
    message = (
        choices[0].get("message") or {}
        if choices and isinstance(choices[0], dict)
        else {}
    )
    response_meta = {
        "response_id": body.get("id"),
        "usage": _normalize_usage(body.get("usage")),
        "finish_reason": _finish_reason(body),
        "structured_output_mode": structured_output_mode,
        "strict_tool_schema": strict_tool_schema,
        "reasoning_content_length": len(str(
            message.get("reasoning_content") or ""
        )),
        "assistant_content_length": len(str(message.get("content") or "")),
        "tool_call_count": len(message.get("tool_calls") or []),
        **cache_diagnostics,
        "prompt_cache_key_sent": False,
    }
    output_text = (
        extract_tool_call_arguments(body, selected_tool_name)
        if structured_output_mode in {"named_tool", "named_tool_auto"}
        else extract_chat_output_text(body)
    )
    if not output_text and structured_output_mode == "named_tool_auto":
        output_text = extract_chat_output_text(body)
    if not output_text:
        expected = (
            "named tool arguments or assistant JSON"
            if structured_output_mode == "named_tool_auto"
            else "named tool arguments"
            if structured_output_mode == "named_tool"
            else "assistant JSON"
        )
        raise StructuredOutputError(
            f"{provider_label} response did not contain {expected}",
            category="missing_structured_output",
            response_meta=response_meta,
            output_text=str(message.get("content") or ""),
        )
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
    except StructuredOutputError as exc:
        # The skill parser already classified the failure and retained the
        # precise JSON error position.  Preserve that information so bounded
        # retry feedback points the provider at the actual malformed region.
        # Wrapping it as a generic schema error used to discard both signals.
        exc.response_meta = {**response_meta, **exc.response_meta}
        emit_llm_io(
            phase=f"gmagent.{output_name}", provider=provider_label.lower(), model=model,
            request_body=request_body, response_body=body,
            duration_ms=int((time.perf_counter() - started) * 1000), status=response.status_code,
            error=str(exc),
        )
        raise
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


def _provider_error_code(response_text: str) -> str | None:
    try:
        body = json.loads(response_text)
    except (TypeError, json.JSONDecodeError):
        return None
    if not isinstance(body, dict):
        return None
    error = body.get("error")
    if isinstance(error, dict):
        value = error.get("code")
        return str(value).strip() if value else None
    value = body.get("code")
    return str(value).strip() if value else None


def _parse_intent_output(
    output_text: str,
    schema_repairs: list[str],
) -> IntentResult:
    try:
        normalized_json = normalize_json_output(output_text)
        data = json.loads(normalized_json)
    except json.JSONDecodeError as exc:
        raw = _unwrap_json_output(output_text)
        repaired = repair_common_structured_json_syntax(
            raw,
            repair_missing_property_separators=True,
        )
        if repaired != raw:
            try:
                data = json.loads(repaired)
            except json.JSONDecodeError:
                if exc.msg == "Extra data":
                    return _parse_first_valid_intent_json(output_text, schema_repairs)
                raise exc
            _record_repair(schema_repairs, "repaired_common_structured_json_syntax")
        elif exc.msg == "Extra data":
            return _parse_first_valid_intent_json(output_text, schema_repairs)
        else:
            raise
    normalize_structured_output_defaults(data, schema_repairs, path="intent_result")
    return IntentResult.model_validate(
        normalize_intent_schema_aliases(data, repairs=schema_repairs)
    )


def _parse_task_delta_output(
    output_text: str,
    transport_canonicalizations: list[str] | None = None,
) -> IntentResult:
    """Strictly validate v3 and deterministically expose the legacy view.

    Unlike the compatibility parser, this boundary performs no open-vocabulary
    aliasing, fact reconciliation, or semantic repair.  Contract models may
    use explicitly documented conservative telemetry defaults, but never
    invent task facts or execution authority.  Other schema violations use
    the caller's constrained retry path.
    """

    canonicalizations = (
        transport_canonicalizations
        if transport_canonicalizations is not None
        else []
    )
    try:
        data = json.loads(normalize_json_output(output_text))
    except json.JSONDecodeError as exc:
        if exc.msg == "Extra data":
            try:
                data, selected_index, selected_canonicalizations = (
                    _select_unique_valid_task_delta_json(output_text)
                )
            except json.JSONDecodeError as selection_exc:
                if not selection_exc.msg.startswith("No valid IntentDeltaResult"):
                    raise
                # No complete envelope could be decoded. Fall through to the
                # punctuation-only transport repair below; a decoded but
                # schema-invalid envelope still raises ValueError and never
                # enters repair.
                pass
            else:
                canonicalizations.extend(selected_canonicalizations)
                canonicalizations.append(
                    "trimmed_trailing_output_after_valid_task_delta_json"
                    if selected_index == 0
                    else "selected_unique_valid_task_delta_json_from_concatenated_output:"
                    f"{selected_index + 1}"
                )
                delta_result = IntentDeltaResult.model_validate(data)
                return intent_delta_to_legacy(delta_result)

        raw = _unwrap_json_output(output_text)
        repaired = repair_common_structured_json_syntax(
            raw,
            repair_missing_property_separators=True,
        )
        if repaired == raw:
            raise
        try:
            data = json.loads(normalize_json_output(repaired))
        except json.JSONDecodeError as repaired_exc:
            if repaired_exc.msg != "Extra data":
                raise
            data, selected_index, selected_canonicalizations = (
                _select_unique_valid_task_delta_json(repaired)
            )
            canonicalizations.extend(selected_canonicalizations)
            canonicalizations.append(
                "trimmed_trailing_output_after_repaired_task_delta_json"
                if selected_index == 0
                else "selected_unique_valid_repaired_task_delta_json:"
                f"{selected_index + 1}"
            )
        canonicalizations.append("repaired_common_structured_json_syntax")
    normalize_structured_output_defaults(
        data,
        canonicalizations,
        path="intent_result",
    )
    canonicalize_task_delta_transport_aliases(data, canonicalizations)
    delta_result = IntentDeltaResult.model_validate(data)
    return intent_delta_to_legacy(delta_result)


def _select_unique_valid_task_delta_json(
    output_text: str,
) -> tuple[dict[str, Any], int, list[str]]:
    """Select one complete v3 envelope without repairing task semantics.

    OpenAI-compatible providers can concatenate a draft/tool trace and a final
    JSON value.  We accept the response only when exactly one decoded object
    independently satisfies the entire v3 contract.  Two valid envelopes are
    ambiguous and therefore fail closed.
    """

    text = _unwrap_json_output(output_text)
    decoder = json.JSONDecoder()
    cursor = 0
    decoded_values: list[tuple[int, Any]] = []
    while cursor < len(text):
        start = text.find("{", cursor)
        if start < 0:
            break
        try:
            value, end = decoder.raw_decode(text, start)
        except json.JSONDecodeError:
            cursor = start + 1
            continue
        decoded_values.append((start, value))
        cursor = max(end, start + 1)

    valid_values: list[tuple[int, dict[str, Any], list[str]]] = []
    validation_errors: list[ValueError] = []
    required_envelope = {
        "schema_version",
        "is_task_related",
        "message_role_in_task",
        "task_deltas",
        "context_links",
        "collaboration_signal",
        "execution_decision",
    }
    for index, (_start, value) in enumerate(decoded_values):
        if not isinstance(value, dict) or not required_envelope.issubset(value):
            continue
        candidate = deepcopy(value)
        candidate_canonicalizations: list[str] = []
        normalize_structured_output_defaults(
            candidate,
            candidate_canonicalizations,
            path="intent_result",
        )
        canonicalize_task_delta_transport_aliases(
            candidate,
            candidate_canonicalizations,
        )
        try:
            IntentDeltaResult.model_validate(candidate)
        except ValueError as exc:
            validation_errors.append(exc)
            continue
        valid_values.append((index, candidate, candidate_canonicalizations))

    if len(valid_values) == 1:
        return valid_values[0][1], valid_values[0][0], valid_values[0][2]
    if len(valid_values) > 1:
        second_index = valid_values[1][0]
        raise json.JSONDecodeError(
            "Ambiguous multiple valid IntentDeltaResult values",
            text,
            decoded_values[second_index][0],
        )
    if validation_errors:
        raise validation_errors[0]
    raise json.JSONDecodeError("No valid IntentDeltaResult value", text, 0)


def _parse_first_valid_intent_json(
    output_text: str,
    schema_repairs: list[str],
) -> IntentResult:
    # Some providers occasionally concatenate multiple JSON values.  Select a
    # value only when exactly one independently satisfies the complete
    # IntentResult schema.  This recovers ``draft + final`` provider output
    # without silently choosing between two conflicting, fully valid intents.
    text = _unwrap_json_output(output_text)
    decoder = json.JSONDecoder()
    cursor = 0
    decoded_values: list[tuple[int, Any]] = []
    while cursor < len(text):
        start = text.find("{", cursor)
        if start < 0:
            break
        try:
            value, end = decoder.raw_decode(text, start)
        except json.JSONDecodeError:
            cursor = start + 1
            continue
        decoded_values.append((start, value))
        cursor = max(end, start + 1)
    if not decoded_values:
        raise json.JSONDecodeError("Expecting value", text, 0)

    valid_values: list[tuple[int, IntentResult, list[str]]] = []
    validation_errors: list[ValueError] = []
    for index, (_start, value) in enumerate(decoded_values):
        if not isinstance(value, dict):
            continue
        # Default normalization intentionally makes a sparse single response
        # fail-closed.  In a concatenated response, however, treating an
        # arbitrary metadata/draft object as a second complete intent would
        # create false ambiguity.  Require the semantic envelope that every
        # genuine IntentResult response is prompted to emit before defaults.
        if not {
            "schema_version",
            "is_task_related",
            "message_role_in_task",
            "task_events",
            "gm_agent_decision",
        }.issubset(value):
            continue
        candidate_repairs: list[str] = []
        try:
            normalize_structured_output_defaults(
                value,
                candidate_repairs,
                path="intent_result",
            )
            result = IntentResult.model_validate(
                normalize_intent_schema_aliases(
                    value,
                    repairs=candidate_repairs,
                )
            )
        except ValueError as exc:
            validation_errors.append(exc)
            continue
        valid_values.append((index, result, candidate_repairs))

    if len(valid_values) == 1:
        index, result, candidate_repairs = valid_values[0]
        for repair in candidate_repairs:
            _record_repair(schema_repairs, repair)
        _record_repair(
            schema_repairs,
            "trimmed_trailing_output_after_valid_intent_json"
            if index == 0
            else f"selected_unique_valid_intent_json_from_concatenated_output:{index + 1}",
        )
        return result
    if len(valid_values) > 1:
        raise json.JSONDecodeError(
            "Ambiguous multiple valid IntentResult values",
            text,
            decoded_values[valid_values[1][0]][0],
        )
    if validation_errors:
        raise validation_errors[0]
    raise json.JSONDecodeError("No valid IntentResult value", text, 0)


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
    normalize_structured_output_defaults(
        data,
        repair_log,
        path="intent_result",
    )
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
        # Some OpenAI-compatible providers copy the outward GM action name
        # into the message-role field.  Here both values express that the
        # speaker is requesting clarification; unlike task identity or field
        # content, this mapping is lossless and does not invent semantics.
        "ask_clarification": "ask_help",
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
        if item.get("relation") == "updates":
            # ``updates`` describes a normal reference to the object being
            # changed; it does not establish downstream dependency impact.
            item["relation"] = "references"
            _record_repair(
                repair_log,
                f"aliased_context_link_relation:updates->references:{index}",
            )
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
        raw_action = decision.get("action")
        decision["action"] = {
            "suggest_agent": "suggest_agent_task",
            "dispatch_agent": "create_agent_task",
            "clarify": "ask_clarification",
            # ``observe`` is a provider rendering of the existing non-outward
            # hold/observe policy.  Mapping it to ``hold`` is fail-closed and
            # preserves the intended no-message behavior.
            "observe": "hold",
        }.get(raw_action, raw_action)
        if decision.get("action") != raw_action:
            _record_repair(
                repair_log,
                f"aliased_gm_action:{raw_action}->{decision.get('action')}",
            )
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

        label = raw_field or "missing_field"
        action = _reconcile_scalar_mutation_with_description(
            mutation,
            description,
        )
        if action == "unsupported":
            raise ValueError(
                "unsupported_scalar_field_mutation:"
                f"{label}:{mutation.get('operation') or 'unknown'}"
            )
        _record_repair(repairs, f"{action}_scalar_field_mutation:{label}")

    for repair in repair_composable_conflict_groups(normalized):
        _record_repair(repairs, repair)
    event["field_mutations"] = normalized


def _reconcile_scalar_mutation_with_description(
    mutation: dict[str, Any],
    description: Any,
) -> str:
    """Reconcile a provider's misplaced scalar projection without losing meaning.

    The v2 contract stores scalar deltas in ``task_description`` and collection
    deltas in ``field_mutations``. Compatible providers sometimes emit the same
    scalar through both channels despite the strict enum. Exact duplicates are
    safe to collapse and an otherwise-empty description field is safe to fill.
    Conflicting values or removals cannot be represented losslessly by v2, so
    they fail validation and use the normal constrained structured retry path.
    """

    if not isinstance(description, dict) or mutation.get("operation") == "remove":
        return "unsupported"
    field = str(mutation.get("field") or "")
    value = mutation.get("value")
    if field in _TASK_DESCRIPTION_TEXT_FIELDS:
        normalized = _normalize_text_value(value)
        if not normalized:
            return "unsupported"
        existing = _normalize_text_value(description.get(field))
        if not existing:
            description[field] = normalized
            return "moved"
        if existing == normalized:
            return "deduplicated"
        if field == "deadline" and _deadline_projection_equivalent(existing, normalized):
            if len(normalized) > len(existing):
                description[field] = normalized
            return "equivalent"
        containment = _lossless_scalar_projection_containment(
            field,
            existing,
            normalized,
        )
        if containment == "description_contains_mutation":
            return "subsumed"
        if containment == "mutation_contains_description":
            description[field] = normalized
            return "moved"
        raise ValueError(
            f"conflicting_scalar_field_projection:{field}:"
            f"description={existing!r}:mutation={normalized!r}"
        )
    if field == "participants":
        normalized_list = _normalize_string_list(value)
        if not normalized_list:
            return "unsupported"
        existing_list = _normalize_string_list(description.get(field))
        if not existing_list:
            description[field] = normalized_list
            return "moved"
        if mutation.get("operation") == "add":
            merged = list(dict.fromkeys([*existing_list, *normalized_list]))
            if merged == existing_list:
                return "deduplicated"
            description[field] = merged
            return "moved"
        if existing_list == normalized_list:
            return "deduplicated"
        raise ValueError(
            "conflicting_scalar_field_projection:participants:"
            f"description={existing_list!r}:mutation={normalized_list!r}"
        )
    if field == "priority":
        if value not in {"low", "normal", "high", "urgent"}:
            return "unsupported"
        existing = description.get(field)
        if not existing:
            description[field] = value
            return "moved"
        if existing == value:
            return "deduplicated"
        raise ValueError(
            "conflicting_scalar_field_projection:priority:"
            f"description={existing!r}:mutation={value!r}"
        )
    return "unsupported"


def _lossless_scalar_projection_containment(
    field: str,
    description_value: str,
    mutation_value: str,
) -> str | None:
    """Recognize a strictly richer duplicate projection, never a fuzzy match."""

    if field not in {"title", "objective", "deliverable", "deadline"}:
        return None
    description_compact = re.sub(
        r"[\s，。；;、（）()【】\[\]]+",
        "",
        description_value.casefold(),
    )
    mutation_compact = re.sub(
        r"[\s，。；;、（）()【】\[\]]+",
        "",
        mutation_value.casefold(),
    )
    if min(len(description_compact), len(mutation_compact)) < 4:
        return None
    if mutation_compact in description_compact:
        return "description_contains_mutation"
    if description_compact in mutation_compact:
        return "mutation_contains_description"
    return None


def _deadline_projection_equivalent(left: str, right: str) -> bool:
    """Compare explicit calendar anchors without guessing paraphrase semantics."""

    date_pattern = re.compile(r"\b\d{4}-\d{1,2}-\d{1,2}\b")
    time_pattern = re.compile(r"\b\d{1,2}[:：]\d{2}\b")
    relative_pattern = re.compile(
        r"今天|明天|后天|本周|这周|下周|周[一二三四五六日天]|"
        r"星期[一二三四五六日天]|月底"
    )
    left_dates = set(date_pattern.findall(left))
    right_dates = set(date_pattern.findall(right))
    left_times = set(time_pattern.findall(left))
    right_times = set(time_pattern.findall(right))
    if not left_times or left_times != right_times:
        return False
    if left_dates or right_dates:
        return bool(left_dates and left_dates == right_dates)
    left_relative = set(relative_pattern.findall(left))
    right_relative = set(relative_pattern.findall(right))
    return bool(left_relative and left_relative == right_relative)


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
