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
    build_intent_skill_payload,
)
from .mock_skill import mock_intent_skill
from .openai_compatible_chat import (
    normalize_intent_schema_aliases,
    normalize_json_output,
)
from .schema import ChatMessage, INTENT_OUTPUT_SCHEMA, IntentResult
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


def build_batch_intent_payload(
    *,
    messages: list[ChatMessage],
    recent_messages: list[ChatMessage],
    task_state_summary: dict[str, Any],
    unresolved_candidates: list[dict[str, Any]],
    prefilter_results: list[dict[str, Any]],
    group_members: list[dict[str, Any]] | None = None,
    external_context: dict[str, Any] | None = None,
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
        }
        for index, message in enumerate(messages)
    ]
    return prefix


async def run_batch_intent_skill(
    payload: dict[str, Any],
    *,
    force_mock: bool,
    model: str,
) -> tuple[BatchIntentResult, dict[str, Any]]:
    schema_repairs: list[str] = []
    result, meta = await run_structured_skill(
        payload,
        instructions=BATCH_INTENT_INSTRUCTIONS,
        output_name="batch_intent_result",
        output_schema=BATCH_INTENT_OUTPUT_SCHEMA,
        parse_output=lambda raw: _parse_batch_intent_output(raw, schema_repairs),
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
    for index, item in enumerate(result.message_results):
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
        repaired = _repair_common_batch_json_syntax(normalized)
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
                    _normalize_null_collection_fields(nested, repair_log)
                    _repair_event_intent_key_count(item, nested, repair_log)
    return BatchIntentResult.model_validate(data)


_EMPTY_COLLECTION_FIELDS = {
    # IntentResult and MessageAct collections.
    "message_acts",
    "task_events",
    "context_links",
    "collaboration_intents",
    "fact_updates",
    "required_capabilities",
    "evidence_message_ids",
    # TaskEvent and structured-task collections.
    "affected_fields",
    "field_mutations",
    "reason_codes",
    "participants",
    "scope",
    "inputs",
    "execution_steps",
    "acceptance_criteria",
    "constraints",
    "dependencies",
    "risks",
    # Field-mutation and user-plan collections.
    "target_fact_ids",
    "assignment_evidence_message_ids",
    "deps",
}


def _normalize_null_collection_fields(
    value: Any,
    repairs: list[str],
    *,
    path: str = "intent_result",
) -> None:
    """Normalize provider ``null`` only where the schema means an empty list.

    Several strict-tool providers still occasionally serialize a default-empty
    array as JSON ``null``.  Treating that representation as an empty collection
    is lossless, unlike inventing a missing object or scalar.  All normalized
    output still passes the complete Pydantic, evidence and ordering validators.
    """
    if isinstance(value, list):
        for index, item in enumerate(value):
            _normalize_null_collection_fields(
                item,
                repairs,
                path=f"{path}[{index}]",
            )
        return
    if not isinstance(value, dict):
        return
    for key, item in list(value.items()):
        field_path = f"{path}.{key}"
        if item is None and key in _EMPTY_COLLECTION_FIELDS:
            value[key] = []
            repairs.append(f"normalized_null_collection:{field_path}")
            continue
        _normalize_null_collection_fields(item, repairs, path=field_path)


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
    """Conservatively repair common tool-argument JSON syntax defects.

    The repaired value is never trusted directly: callers still run the full
    Pydantic model and batch evidence/order validators. This helper only fixes
    syntax that strict tool providers occasionally emit (missing separators,
    trailing commas, or literal quotation marks inside a string value).
    """
    # DeepSeek occasionally omits the outer ``message_result`` terminator while
    # still closing ``gm_agent_decision`` and ``intent_result`` correctly.  The
    # next object then appears where a property name would be required:
    # ``... "confidence": 0.8}}, {"message_id": ...``.  Repair only this exact
    # schema tail; a valid item has three closing braces and therefore cannot
    # match this pattern.
    candidate = re.sub(
        r'("confidence"\s*:\s*(?:0(?:\.\d+)?|1(?:\.0+)?)\s*})'
        r'\s*}\s*]\s*}\s*,(?=\s*{\s*"message_id"\s*:)',
        r'\1}},',
        text,
    )
    candidate = re.sub(
        r'("confidence"\s*:\s*(?:0(?:\.\d+)?|1(?:\.0+)?)\s*})'
        r'\s*}(?=\s*,?\s*{\s*"message_id"\s*:)',
        r'\1}}',
        candidate,
    )
    # DeepSeek occasionally serializes two ``message_results`` items as
    # ``...}} {"message_id":...``: both result objects are otherwise complete,
    # but the array-item comma is missing.  Limit the repair to the exact
    # top-level batch item boundary so nested objects cannot be joined by
    # accident.
    candidate = re.sub(
        r'}\s*(?={\s*"message_id"\s*:)',
        r'},',
        candidate,
    )
    candidate = re.sub(
        r'([}\]"0-9])\s+(?="[^"\\]+"\s*:)',
        r"\1,",
        candidate,
    )
    candidate = re.sub(
        r'\b(true|false|null)\s+(?="[^"\\]+"\s*:)',
        r"\1,",
        candidate,
    )
    candidate = re.sub(
        r'("confidence"\s*:\s*(?:0(?:\.\d+)?|1(?:\.0+)?)\s*})'
        r'\s*}(?=\s*,\s*{"event_type")',
        r"\1",
        candidate,
    )
    # Some strict-tool responses close the final task-event object twice.  If
    # the real array terminator is still present, discard only the duplicate
    # object terminator.  This pattern is deliberately tied to the schema's
    # next property so it cannot rebalance arbitrary malformed JSON.
    candidate = re.sub(
        r'("confidence"\s*:\s*(?:0(?:\.\d+)?|1(?:\.0+)?)\s*})'
        r'\s*}(?=\s*]\s*,\s*"context_links"\s*:)',
        r"\1",
        candidate,
    )
    # A related provider defect emits ``}`` where the task_events array should
    # end.  Replace that one token only at the exact task_events/context_links
    # schema boundary; subsequent Pydantic and evidence validation still run.
    candidate = re.sub(
        r'("confidence"\s*:\s*(?:0(?:\.\d+)?|1(?:\.0+)?)\s*})'
        r'\s*}\s*,\s*\{\s*"context_links"\s*:',
        r'\1], "context_links":',
        candidate,
    )
    candidate = re.sub(
        r'("confidence"\s*:\s*(?:0(?:\.\d+)?|1(?:\.0+)?)\s*})'
        r'\s*}(?=\s*,\s*"context_links"\s*:)',
        r"\1]",
        candidate,
    )
    candidate = re.sub(r",\s*([}\]])", r"\1", candidate)

    output: list[str] = []
    in_string = False
    escaped = False
    length = len(candidate)
    for index, char in enumerate(candidate):
        if not in_string:
            if char == "，":
                output.append(",")
                continue
            if char == "：":
                output.append(":")
                continue
            output.append(char)
            if char == '"':
                in_string = True
            continue
        if escaped:
            output.append(char)
            escaped = False
            continue
        if char == "\\":
            output.append(char)
            escaped = True
            continue
        if char != '"':
            output.append(char)
            continue

        lookahead = index + 1
        while lookahead < length and candidate[lookahead].isspace():
            lookahead += 1
        next_char = candidate[lookahead] if lookahead < length else ""
        if next_char in {"", ":", ",", "，", "：", "}", "]"}:
            output.append(char)
            in_string = False
        else:
            output.append('\\"')
    return _balance_batch_json_delimiters("".join(output))


def _balance_batch_json_delimiters(text: str) -> str:
    """Close only structural JSON delimiters; schema validation remains final."""
    output: list[str] = []
    stack: list[str] = []
    in_string = False
    escaped = False
    opening = {"{": "}", "[": "]"}
    closing = {"}": "{", "]": "["}
    for index, char in enumerate(text):
        if in_string:
            output.append(char)
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
            output.append(char)
            continue
        if char in opening:
            stack.append(char)
            output.append(char)
            continue
        if char not in closing:
            output.append(char)
            continue
        expected_open = closing[char]
        while stack and stack[-1] != expected_open:
            output.append(opening[stack.pop()])
        if stack and stack[-1] == expected_open:
            stack.pop()
            output.append(char)
            continue
        # Ignore only an unmatched trailing closer. Any non-closer suffix keeps
        # the defect visible to json.loads rather than rewriting arbitrary JSON.
        if re.fullmatch(r"[}\]\s]*", text[index:]):
            continue
        output.append(char)
    while stack:
        output.append(opening[stack.pop()])
    return "".join(output)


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
    "BATCH_INTENT_SKILL_NAME",
    "BatchIntentResult",
    "BatchIntentValidationError",
    "build_batch_intent_payload",
    "run_batch_intent_skill",
    "validate_batch_intent_result",
]
