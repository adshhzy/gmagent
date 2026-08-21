from __future__ import annotations

import copy
import json
import os
import re
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from .batch_envelope import canonicalize_batch_envelope
from .intent_skill import (
    INTENT_SKILL_INSTRUCTIONS,
    TASK_DELTA_SKILL_INSTRUCTIONS,
    build_intent_skill_payload,
)
from .mock_skill import mock_intent_skill
from .openai_compatible_chat import normalize_intent_schema_aliases, normalize_json_output
from .schema import ChatMessage, INTENT_OUTPUT_SCHEMA, IntentResult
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
from .structured_llm import run_structured_skill


BATCH_INTENT_SKILL_NAME = "gm_agent_group_chat_batch_intent_skill"

BATCH_INTENT_INSTRUCTIONS = (
    INTENT_SKILL_INSTRUCTIONS
    + """

批量增量识别补充规则：
- 输入中的 messages 是同一群组按 sequence、timestamp、id 稳定排序的一段新消息。一次完成整批判断，
  但必须为每条消息分别输出一个 message_results 项，不能把多条消息压缩成一条总意图。
- event_intent_keys 与该条消息的 task_events 按下标一一对应。每个键是本批内的语义归属键；
  属于同一任务轨迹的事件必须使用相同键，不同任务或互不依赖的意图必须使用不同键。
  键只用于批内投影，不是 task/candidate ID；无 task_events 时必须为 []。
- 每条 intent_result 只表达该条消息带来的增量。按输入顺序理解前面消息对后面消息的指代影响，
  但不得把后面消息的决定、授权、否定或约束倒灌到前面消息。
- task_event.evidence_message_ids 必须包含本条 message_id；可以额外引用输入 recent_messages 或本批
  中更早的消息，不得引用不存在或更晚的消息。
- message_id、sequence 必须与输入逐项完全一致，不得遗漏、重复、合并或编造消息。
- 对非任务消息仍返回独立 intent_result，event_intent_keys 使用 []。
""".strip()
)

BATCH_TASK_DELTA_INSTRUCTIONS = (
    TASK_DELTA_SKILL_INSTRUCTIONS
    + """

批量增量识别补充规则：
- messages 是同群按 sequence、timestamp、id 稳定排序的新消息；每条必须独立输出 message_result，不得合并。
- event_intent_keys 与该条的 task_deltas 按下标一一对应；同一轨迹用同键，独立任务用不同键。
  它仅是批内归属键，不是 task/candidate ID；无 task_deltas 时必须 []。
- 每个 intent_result 只表达该条消息的增量；可用更早消息解析指代，不得把后续裁决倒灌给前文。
- task_delta.evidence_message_ids 必须含本条 message_id；可引用 recent_messages 或本批更早消息，不得引用不存在/更晚消息。
- 每个 message 项的 task_projection_required=true 时，该项 task_deltas 至少一项；这只要求保存任务状态，
  不代表允许发言或执行。身份未形成时使用 new_intent 和有证据的 title，不得用空引用规避。
- message_id、sequence 与输入逐项完全一致，不得遗漏、重复或编造。非任务消息也返回独立结果。
""".strip()
)


class BatchMessageIntent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message_id: str
    sequence: int | None = None
    event_intent_keys: list[str] = Field(default_factory=list)
    intent_result: IntentResult


class BatchIntentResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: str = Field(pattern=r"^3\.0$")
    message_results: list[BatchMessageIntent]


class _BatchMessageTaskDelta(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message_id: str
    sequence: int | None = None
    event_intent_keys: list[str] = Field(default_factory=list)
    intent_result: IntentDeltaResult


class _BatchTaskDeltaResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: str = Field(pattern=r"^4\.0$")
    message_results: list[_BatchMessageTaskDelta]


class BatchIntentValidationError(ValueError):
    """The provider returned a valid JSON shape with unsafe batch semantics."""


_NESTED_INTENT_SCHEMA = copy.deepcopy(INTENT_OUTPUT_SCHEMA)
_INTENT_DEFS = _NESTED_INTENT_SCHEMA.pop("$defs", {})
BATCH_INTENT_OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["schema_version", "message_results"],
    "properties": {
        "schema_version": {"type": "string", "enum": ["3.0"]},
        "message_results": {
            "type": "array",
            "minItems": 1,
            "maxItems": 12,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "message_id",
                    "sequence",
                    "event_intent_keys",
                    "intent_result",
                ],
                "properties": {
                    "message_id": {"type": "string"},
                    "sequence": {"type": ["integer", "null"]},
                    "event_intent_keys": {
                        "type": "array",
                        "items": {"type": "string", "minLength": 1, "maxLength": 120},
                    },
                    "intent_result": _NESTED_INTENT_SCHEMA,
                },
            },
        },
    },
    "$defs": _INTENT_DEFS,
}

_NESTED_DELTA_SCHEMA = copy.deepcopy(INTENT_DELTA_OUTPUT_SCHEMA)
_DELTA_DEFS = _NESTED_DELTA_SCHEMA.pop("$defs", {})
BATCH_TASK_DELTA_OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["schema_version", "message_results"],
    "properties": {
        "schema_version": {"type": "string", "enum": ["4.0"]},
        "message_results": {
            "type": "array",
            "minItems": 1,
            "maxItems": 12,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "message_id",
                    "sequence",
                    "event_intent_keys",
                    "intent_result",
                ],
                "properties": {
                    "message_id": {"type": "string"},
                    "sequence": {"type": ["integer", "null"]},
                    "event_intent_keys": {
                        "type": "array",
                        "items": {"type": "string", "minLength": 1, "maxLength": 120},
                    },
                    "intent_result": _NESTED_DELTA_SCHEMA,
                },
            },
        },
    },
    "$defs": _DELTA_DEFS,
}


def build_batch_intent_payload(
    *,
    messages: list[ChatMessage],
    recent_messages: list[ChatMessage],
    task_state_summary: dict[str, Any],
    unresolved_candidates: list[dict[str, Any]],
    prefilter_results: list[dict[str, Any]],
    group_members: list[dict[str, Any]] | None = None,
    external_context: dict[str, Any] | None = None,
    goal_state_summary: dict[str, Any] | None = None,
    task_projection_required_message_ids: set[str] | None = None,
    work_identity_envelopes: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    if not messages:
        raise ValueError("batch intent payload requires at least one message")
    prefix = build_intent_skill_payload(
        current_message=messages[0],
        recent_messages=recent_messages,
        task_state_summary=task_state_summary,
        unresolved_candidates=unresolved_candidates,
        prefilter_result=prefilter_results[0] if prefilter_results else {},
        group_members=group_members,
        external_context=external_context,
        goal_state_summary=goal_state_summary,
        task_projection_required=False,
        work_identity_envelope={
            "schema_version": "1.0",
            "strict_existing_ref_allowlist": True,
            "eligible_existing_refs": [],
            "eligible_goal_context_refs": [],
            "mode": "per_message",
        },
    )
    prefix["skill"] = BATCH_INTENT_SKILL_NAME
    prefix.pop("prefilter_result", None)
    prefix.pop("current_message", None)
    prefix["messages"] = [
        {
            "message_id": message.id,
            "sequence": _message_sequence(message),
            "current_message": _prompt_message(message),
            "prefilter_result": (
                prefilter_results[index]
                if index < len(prefilter_results)
                else {}
            ),
            "task_projection_required": (
                message.id in (task_projection_required_message_ids or set())
            ),
            "work_identity_envelope": copy.deepcopy(
                (work_identity_envelopes or {}).get(message.id)
                or {
                    "schema_version": "1.0",
                    "strict_existing_ref_allowlist": True,
                    "eligible_existing_refs": [],
                    "eligible_goal_context_refs": [],
                }
            ),
        }
        for index, message in enumerate(messages)
    ]
    prefix["task_projection_required_message_ids"] = sorted(
        task_projection_required_message_ids or set()
    )
    return prefix


async def run_batch_intent_skill(
    payload: dict[str, Any],
    *,
    force_mock: bool,
    model: str,
) -> tuple[BatchIntentResult, dict[str, Any]]:
    schema_repairs: list[str] = []
    transport_canonicalizations: list[str] = []
    use_v3 = (not force_mock) and os.getenv(
        "GM_AGENT_INTENT_CONTRACT_VERSION",
        "3.0",
    ).strip() != "2.0"
    result, meta = await run_structured_skill(
        payload,
        instructions=(
            BATCH_TASK_DELTA_INSTRUCTIONS if use_v3 else BATCH_INTENT_INSTRUCTIONS
        ),
        output_name=(
            "batch_task_delta_result_v4" if use_v3 else "batch_intent_result"
        ),
        output_schema=(
            BATCH_TASK_DELTA_OUTPUT_SCHEMA if use_v3 else BATCH_INTENT_OUTPUT_SCHEMA
        ),
        parse_output=(
            lambda raw: _parse_batch_task_delta_output(
                raw,
                transport_canonicalizations,
            )
            if use_v3
            else _parse_batch_intent_output(raw, schema_repairs)
        ),
        model=model,
        force_mock=force_mock,
        mock_factory=_mock_batch_intent,
        tool_description="Return one incremental intent result for every input message.",
        # A single cached retry is much cheaper than degrading an eight-message
        # cohort into eight serial calls, and protects providers that sometimes
        # return malformed tool arguments despite strict structured output.
        retry_limit=_batch_retry_limit(),
    )
    canonicalize_batch_envelope(
        payload,
        result,
        schema_repairs,
        repair_prefix="batch_intent_envelope",
    )
    if schema_repairs:
        meta["schema_repairs"] = list(schema_repairs)
    if transport_canonicalizations:
        meta["transport_canonicalizations"] = list(
            transport_canonicalizations
        )
    meta["intent_contract_version"] = "3.0" if use_v3 else "2.0"
    try:
        validate_batch_intent_result(payload, result)
    except BatchIntentValidationError as exc:
        setattr(exc, "planner_meta", meta)
        raise
    return result, meta


def _batch_retry_limit() -> int:
    raw = os.getenv("GM_BATCH_INTENT_RETRY_LIMIT", "1").strip()
    try:
        return max(0, min(int(raw), 2))
    except ValueError:
        return 1


def validate_batch_intent_result(
    payload: dict[str, Any],
    result: BatchIntentResult,
) -> None:
    input_items = payload.get("messages")
    if not isinstance(input_items, list) or not input_items:
        raise BatchIntentValidationError("batch_input_messages_missing")
    expected = [
        (
            str(item.get("message_id") or ""),
            item.get("sequence"),
        )
        for item in input_items
        if isinstance(item, dict)
    ]
    actual = [(item.message_id, item.sequence) for item in result.message_results]
    if actual != expected:
        raise BatchIntentValidationError(
            f"message_coverage_or_order_mismatch: expected={expected!r} actual={actual!r}"
        )
    if len({item.message_id for item in result.message_results}) != len(actual):
        raise BatchIntentValidationError("duplicate_message_result")

    recent_ids = {
        str(item.get("id"))
        for item in payload.get("recent_messages", [])
        if isinstance(item, dict) and item.get("id")
    }
    batch_ids = [message_id for message_id, _ in expected]
    allowed_ids = recent_ids | set(batch_ids)
    position = {message_id: index for index, message_id in enumerate(batch_ids)}
    required_projection_ids = {
        str(value)
        for value in payload.get("task_projection_required_message_ids") or []
    }
    for index, item in enumerate(result.message_results):
        if (
            item.message_id in required_projection_ids
            and not item.intent_result.task_events
        ):
            raise BatchIntentValidationError(
                f"required_task_projection_missing:{item.message_id}"
            )
        if len(item.event_intent_keys) != len(item.intent_result.task_events):
            raise BatchIntentValidationError(
                f"event_intent_key_count_mismatch:{item.message_id}"
            )
        if any(not value.strip() for value in item.event_intent_keys):
            raise BatchIntentValidationError(f"blank_event_intent_key:{item.message_id}")
        for event in item.intent_result.task_events:
            evidence = {str(value) for value in event.evidence_message_ids}
            if item.message_id not in evidence:
                raise BatchIntentValidationError(
                    f"current_message_evidence_missing:{item.message_id}"
                )
            unknown = evidence - allowed_ids
            if unknown:
                raise BatchIntentValidationError(
                    f"unknown_evidence:{item.message_id}:{sorted(unknown)!r}"
                )
            future = {
                evidence_id
                for evidence_id in evidence
                if evidence_id in position and position[evidence_id] > index
            }
            if future:
                raise BatchIntentValidationError(
                    f"future_evidence_not_allowed:{item.message_id}:{sorted(future)!r}"
                )
        for act in item.intent_result.message_acts:
            evidence = {str(value) for value in act.evidence_message_ids}
            if item.message_id not in evidence:
                raise BatchIntentValidationError(
                    f"current_message_act_evidence_missing:{item.message_id}"
                )
            unknown = evidence - allowed_ids
            if unknown:
                raise BatchIntentValidationError(
                    f"unknown_act_evidence:{item.message_id}:{sorted(unknown)!r}"
                )
            future = {
                evidence_id
                for evidence_id in evidence
                if evidence_id in position and position[evidence_id] > index
            }
            if future:
                raise BatchIntentValidationError(
                    f"future_act_evidence_not_allowed:{item.message_id}:{sorted(future)!r}"
                )
            if (
                act.semantic_kind != "none"
                and act.link_type != "goal"
                and not str(act.goal_key or "").strip()
            ):
                raise BatchIntentValidationError(
                    f"blank_goal_key:{item.message_id}"
                )


def _parse_batch_intent_output(
    raw: str,
    repairs: list[str] | None = None,
) -> BatchIntentResult:
    repair_log = repairs if repairs is not None else []
    try:
        normalized = normalize_json_output(raw)
    except json.JSONDecodeError:
        # ``normalize_json_output`` intentionally validates before returning.
        # Keep its wrapper stripping behavior for valid outputs, but retain a
        # malformed tool argument here so the narrow batch-only syntax repair
        # below gets a chance to recover it.
        normalized = raw.strip()
        fenced = re.fullmatch(
            r"```(?:json)?\s*(.*?)\s*```",
            normalized,
            flags=re.DOTALL | re.IGNORECASE,
        )
        if fenced:
            normalized = fenced.group(1).strip()
        start = normalized.find("{")
        end = normalized.rfind("}")
        if start >= 0 and end > start:
            normalized = normalized[start : end + 1]
    try:
        data = json.loads(normalized)
    except json.JSONDecodeError as original_error:
        repaired = repair_common_structured_json_syntax(
            normalized,
            repair_missing_property_separators=True,
        )
        if repaired == normalized:
            raise
        try:
            data = json.loads(repaired)
        except json.JSONDecodeError as repaired_error:
            # Report the remaining defect after conservative repairs. Returning
            # the original position hides whether the known defect was fixed
            # and makes provider-specific diagnostics misleading.
            raise repaired_error from original_error
        repair_log.append("repaired_common_batch_json_syntax")
    if isinstance(data, dict):
        results = data.get("message_results")
        if isinstance(results, list):
            for item in results:
                if not isinstance(item, dict):
                    continue
                nested = item.get("intent_result")
                if isinstance(nested, dict):
                    normalize_intent_schema_aliases(nested, repairs=repair_log)
                    normalize_structured_output_defaults(
                        nested,
                        repair_log,
                        path="intent_result",
                    )
                    _repair_event_intent_key_count(item, nested, repair_log)
    return BatchIntentResult.model_validate(data)


def _parse_batch_task_delta_output(
    raw: str,
    canonicalizations: list[str] | None = None,
) -> BatchIntentResult:
    """Strict v3 batch boundary followed by a deterministic legacy adapter."""

    log = canonicalizations if canonicalizations is not None else []
    normalized = normalize_json_output(raw)
    data = json.loads(normalized)
    if isinstance(data, dict):
        for item in data.get("message_results") or []:
            if not isinstance(item, dict):
                continue
            nested = item.get("intent_result")
            canonicalize_task_delta_transport_aliases(nested, log)
    parsed = _BatchTaskDeltaResult.model_validate(data)
    return BatchIntentResult(
        schema_version="3.0",
        message_results=[
            BatchMessageIntent(
                message_id=item.message_id,
                sequence=item.sequence,
                event_intent_keys=item.event_intent_keys,
                intent_result=intent_delta_to_legacy(item.intent_result),
            )
            for item in parsed.message_results
        ],
    )


def _repair_event_intent_key_count(
    item: dict[str, Any],
    intent_result: dict[str, Any],
    repairs: list[str],
) -> None:
    """Repair only the batch-local projection key cardinality.

    Missing keys are made message-local so the repair can never invent a
    cross-message task merge. Existing keys remain unchanged and all task
    events still pass the normal schema, evidence and ordering validators.
    """
    events = intent_result.get("task_events")
    keys = item.get("event_intent_keys")
    if not isinstance(events, list) or not isinstance(keys, list):
        return
    event_count = len(events)
    if len(keys) == event_count:
        return
    message_id = str(item.get("message_id") or "message").strip() or "message"
    repaired = [str(value) for value in keys[:event_count] if str(value).strip()]
    while len(repaired) < event_count:
        repaired.append(f"{message_id}:local-event:{len(repaired) + 1}")
    item["event_intent_keys"] = repaired
    repairs.append(f"repaired_event_intent_key_count:{message_id}")


def _repair_common_batch_json_syntax(text: str) -> str:
    """Backward-compatible alias for the shared structured JSON repair."""

    return repair_common_structured_json_syntax(
        text,
        repair_missing_property_separators=True,
    )


def _mock_batch_intent(payload: dict[str, Any]) -> BatchIntentResult:
    results: list[BatchMessageIntent] = []
    for item in payload.get("messages", []):
        current_message = item.get("current_message", {})
        mock_payload = {
            **payload,
            "current_message": current_message,
            "prefilter_result": item.get("prefilter_result", {}),
        }
        mock_payload.pop("messages", None)
        intent_result = mock_intent_skill(mock_payload)
        results.append(
            BatchMessageIntent(
                message_id=str(item.get("message_id") or current_message.get("id") or ""),
                sequence=item.get("sequence"),
                event_intent_keys=[
                    f"intent-{len(results) + 1}-{event_index + 1}"
                    for event_index, _ in enumerate(intent_result.task_events)
                ],
                intent_result=intent_result,
            )
        )
    return BatchIntentResult(schema_version="3.0", message_results=results)


def _prompt_message(message: ChatMessage) -> dict[str, Any]:
    return {
        "id": message.id,
        "groupId": message.group_id,
        "author": message.author,
        "authorId": message.author_id,
        "authorType": message.author_type,
        "text": message.text,
        "timestamp": message.timestamp,
        "mentions": message.mentions,
        "replyToMessageId": message.reply_to_message_id,
        "threadId": message.thread_id,
    }


def _message_sequence(message: ChatMessage) -> int | None:
    value = message.metadata.get("sequence")
    return value if isinstance(value, int) else None


__all__ = [
    "BATCH_INTENT_OUTPUT_SCHEMA",
    "BATCH_TASK_DELTA_OUTPUT_SCHEMA",
    "BATCH_INTENT_SKILL_NAME",
    "BatchIntentResult",
    "BatchIntentValidationError",
    "build_batch_intent_payload",
    "run_batch_intent_skill",
    "validate_batch_intent_result",
]
