from __future__ import annotations

"""Provider-neutral single-call semantic extraction."""

import json
import os
from copy import deepcopy
from typing import Any

from pydantic import ValidationError

from ...mock_skill import mock_intent_skill
from ...openai_compatible_chat import StructuredOutputError, normalize_json_output
from ...structured_llm import run_structured_skill
from ...structured_output_normalizer import repair_common_structured_json_syntax
from ...task_delta_contract import (
    CollaborationSignal,
    canonicalize_task_delta_transport_aliases,
    legacy_to_intent_delta,
)
from .contracts import (
    UNIFIED_INTENT_OUTPUT_SCHEMA,
    UnifiedIntentBatch,
    UnifiedMessageObservation,
    UnifiedTaskDelta,
)
from .prompt import UNIFIED_INTENT_INSTRUCTIONS


_TASK_KIND_AS_MESSAGE_ACT = {
    "general": "durable_work",
    "simple_query": "informational_query",
    "calendar_change": "one_shot_action",
    "document_generation": "transformation_request",
    "data_analysis": "transformation_request",
    "research": "transformation_request",
    "incident_response": "durable_work",
    "external_publish": "privileged_action",
    "access_operation": "privileged_action",
    "coordination_project": "coordination",
    "multi_agent_project": "durable_work",
}


async def run_unified_intent_skill(
    payload: dict[str, Any],
    *,
    force_mock: bool,
    model: str,
) -> tuple[UnifiedIntentBatch, dict[str, Any]]:
    result, primary_meta = await _run_unified_once(
        payload,
        force_mock=force_mock,
        model=model,
        retry_limit=_transport_retry_limit(),
    )
    metas = [primary_meta]
    observations = {item.message_id: item for item in result.message_results}
    unresolved = {
        str(item.get("message_id") or ""): dict(item)
        for item in result.invalid_message_results
        if str(item.get("message_id") or "")
    }
    input_messages = [
        item for item in payload.get("messages") or [] if isinstance(item, dict)
    ]

    # A malformed observation must not roll back valid siblings in a micro-
    # batch. Retry only the failed message once with the same stable contract
    # and its minimal context. There is no semantic merge or local inference.
    for message_payload in input_messages:
        message_id = str(message_payload.get("message_id") or "")
        if message_id in observations:
            continue
        single_payload = deepcopy(payload)
        single_payload["messages"] = [deepcopy(message_payload)]
        issue = unresolved.get(message_id)
        if issue:
            single_payload["structured_retry_feedback"] = {
                "message_id": message_id,
                "category": str(
                    issue.get("category") or "message_schema_validation"
                ),
                "validation_error": str(issue.get("error") or "")[:1600],
                "instruction": (
                    "上一输出的该消息观察未通过类型校验。请保留原消息的全部"
                    "语义，重新输出一个完整且符合 schema 的 observation；不要"
                    "用空数组规避校验，也不要增加 schema 外字段。"
                ),
            }
        serial_result, serial_meta = await _run_unified_once(
            single_payload,
            force_mock=force_mock,
            model=model,
            retry_limit=0,
        )
        serial_meta["serial_fallback_for_message_id"] = message_id
        metas.append(serial_meta)
        recovered = next(
            (
                item
                for item in serial_result.message_results
                if item.message_id == message_id
            ),
            None,
        )
        if recovered is not None:
            observations[message_id] = recovered
            unresolved.pop(message_id, None)
            continue
        diagnostic = next(
            (
                dict(item)
                for item in serial_result.invalid_message_results
                if str(item.get("message_id") or "") == message_id
            ),
            {
                "message_id": message_id,
                "category": "missing_observation_after_serial_fallback",
                "error": "provider did not return a valid observation",
            },
        )
        unresolved[message_id] = diagnostic

    ordered = [
        observations[message_id]
        for message_id in (
            str(item.get("message_id") or "") for item in input_messages
        )
        if message_id in observations
    ]
    result = UnifiedIntentBatch(
        message_results=ordered,
        invalid_message_results=list(unresolved.values()),
    )
    meta = _combine_unified_call_meta(metas)
    actual_call_count = 0 if meta.get("used_mock") or meta.get("usedMock") else sum(
        int(item.get("attempt_count") or 1) for item in metas
    )
    meta.update({
        "intent_contract_version": "3.0",
        "semantic_contract_version": "5.2",
        "semantic_source": "unified_observation",
        "cross_contract_retry_count": 0,
        "message_act_provider_call_count": 0,
        "task_delta_provider_call_count": 0,
        "unified_provider_call_count": actual_call_count,
        "semantic_invocation_count": len(metas),
        "serial_fallback_count": max(0, len(metas) - 1),
        "unresolved_message_observations": list(unresolved.values()),
    })
    return result, meta


async def _run_unified_once(
    payload: dict[str, Any],
    *,
    force_mock: bool,
    model: str,
    retry_limit: int,
) -> tuple[UnifiedIntentBatch, dict[str, Any]]:
    canonicalizations: list[str] = []

    def parse_output(raw: str) -> UnifiedIntentBatch:
        return _parse_unified_output_partial(
            raw,
            payload,
            canonicalizations,
        )

    result, meta = await run_structured_skill(
        payload,
        instructions=UNIFIED_INTENT_INSTRUCTIONS,
        output_name="gm_agent_unified_intent_v5_2",
        output_schema=UNIFIED_INTENT_OUTPUT_SCHEMA,
        parse_output=parse_output,
        model=model,
        force_mock=force_mock,
        mock_factory=_mock_unified_result,
        tool_description=(
            "Return one lossless semantic observation for every input message."
        ),
        retry_limit=retry_limit,
        retry_structured_output=True,
    )
    if canonicalizations:
        meta["transport_canonicalizations"] = list(
            dict.fromkeys(canonicalizations)
        )
    if result.invalid_message_results:
        attempts = [
            dict(item) for item in meta.get("attempts") or []
            if isinstance(item, dict)
        ]
        if attempts:
            attempts[-1].update({
                "status": "failed",
                "failure_category": "message_schema_validation",
                "invalid_message_results": deepcopy(
                    result.invalid_message_results
                ),
            })
            meta["attempts"] = attempts
    return result, meta


def validate_unified_result(
    payload: dict[str, Any],
    result: UnifiedIntentBatch,
) -> None:
    input_messages = [
        item for item in payload.get("messages") or [] if isinstance(item, dict)
    ]
    expected = [str(item.get("message_id") or "") for item in input_messages]
    actual = [item.message_id for item in result.message_results]
    if expected != actual:
        raise ValueError(
            "unified_message_coverage_or_order_mismatch: "
            f"expected={expected!r} actual={actual!r}"
        )
    input_position = {message_id: index for index, message_id in enumerate(expected)}
    for observation in result.message_results:
        _validate_unified_observation(
            payload,
            observation,
            input_position=input_position,
        )


def _validate_unified_observation(
    payload: dict[str, Any],
    observation: UnifiedMessageObservation,
    *,
    input_position: dict[str, int] | None = None,
) -> None:
    input_messages = [
        item for item in payload.get("messages") or [] if isinstance(item, dict)
    ]
    positions = input_position or {
        str(item.get("message_id") or ""): index
        for index, item in enumerate(input_messages)
    }
    if observation.message_id not in positions:
        raise ValueError(
            f"unified_unknown_message_id:{observation.message_id}"
        )
    historical_ids = {
        str(item.get("id") or "")
        for item in payload.get("recent_messages") or []
        if isinstance(item, dict)
    }
    allowed_refs = {
        (str(item.get("type") or ""), str(item.get("id") or ""))
        for item in payload.get("work_items") or []
        if isinstance(item, dict) and item.get("id")
    }
    current_position = positions[observation.message_id]
    allowed_evidence = {
        *historical_ids,
        *[
            message_id
            for message_id, position in positions.items()
            if position <= current_position
        ],
    }
    for delta in observation.task_deltas:
        if observation.message_id not in delta.evidence_message_ids:
            raise ValueError(
                f"task_delta_missing_current_evidence:{observation.message_id}"
            )
        unknown_evidence = set(delta.evidence_message_ids) - allowed_evidence
        if unknown_evidence:
            raise ValueError(
                "task_delta_unknown_or_future_evidence:"
                + ",".join(sorted(unknown_evidence))
            )
        if delta.link_type in {"goal", "candidate", "task"} and (
            delta.link_type,
            str(delta.link_id or ""),
        ) not in allowed_refs:
            raise ValueError(
                "task_delta_reference_outside_context:"
                f"{delta.link_type}:{delta.link_id}"
            )
    for act in observation.message_acts:
        if observation.message_id not in act.evidence_message_ids:
            raise ValueError(
                f"message_act_missing_current_evidence:{observation.message_id}"
            )
        unknown_evidence = set(act.evidence_message_ids) - allowed_evidence
        if unknown_evidence:
            raise ValueError(
                "message_act_unknown_or_future_evidence:"
                + ",".join(sorted(unknown_evidence))
            )
    signal = observation.collaboration_signal
    if signal.kind != "none":
        if observation.message_id not in signal.evidence_message_ids:
            raise ValueError(
                "collaboration_signal_missing_current_evidence:"
                + observation.message_id
            )
        unknown_evidence = set(signal.evidence_message_ids) - allowed_evidence
        if unknown_evidence:
            raise ValueError(
                "collaboration_signal_unknown_or_future_evidence:"
                + ",".join(sorted(unknown_evidence))
            )


def _parse_unified_output(
    raw: str,
    canonicalizations: list[str],
) -> UnifiedIntentBatch:
    try:
        text = normalize_json_output(raw)
    except (json.JSONDecodeError, ValueError):
        text = repair_common_structured_json_syntax(raw)
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise StructuredOutputError(
            f"invalid unified intent JSON: {exc}",
            category="invalid_json",
            response_meta={},
            output_text=raw,
            error_position=exc.pos,
        ) from exc
    _canonicalize_unified_transport(data, canonicalizations)
    try:
        return UnifiedIntentBatch.model_validate(data)
    except ValidationError as exc:
        raise StructuredOutputError(
            f"invalid unified intent schema: {exc}",
            category="schema_validation_failed",
            response_meta={},
            output_text=raw,
        ) from exc


def _parse_unified_output_partial(
    raw: str,
    payload: dict[str, Any],
    canonicalizations: list[str],
) -> UnifiedIntentBatch:
    """Validate observations independently so one item cannot poison a batch."""

    try:
        text = normalize_json_output(raw)
    except (json.JSONDecodeError, ValueError):
        text = repair_common_structured_json_syntax(raw)
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise StructuredOutputError(
            f"invalid unified intent JSON: {exc}",
            category="invalid_json",
            response_meta={},
            output_text=raw,
            error_position=exc.pos,
        ) from exc
    _canonicalize_unified_transport(data, canonicalizations)
    if isinstance(data, dict):
        _canonicalize_context_reference_types(
            data,
            payload,
            canonicalizations,
        )
    if not isinstance(data, dict):
        raise StructuredOutputError(
            "invalid unified intent schema: root must be an object",
            category="schema_validation_failed",
            response_meta={},
            output_text=raw,
        )
    extra_root = set(data).difference({"schema_version", "message_results"})
    if extra_root:
        raise StructuredOutputError(
            "invalid unified intent schema: unexpected root fields "
            + ",".join(sorted(extra_root)),
            category="schema_validation_failed",
            response_meta={},
            output_text=raw,
        )
    if data.get("schema_version") != "5.2" or not isinstance(
        data.get("message_results"),
        list,
    ):
        raise StructuredOutputError(
            "invalid unified intent schema: expected schema_version 5.2 "
            "and message_results array",
            category="schema_validation_failed",
            response_meta={},
            output_text=raw,
        )

    expected_ids = {
        str(item.get("message_id") or "")
        for item in payload.get("messages") or []
        if isinstance(item, dict)
    }
    positions = {
        str(item.get("message_id") or ""): index
        for index, item in enumerate(payload.get("messages") or [])
        if isinstance(item, dict)
    }
    valid: list[UnifiedMessageObservation] = []
    invalid: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, raw_item in enumerate(data["message_results"]):
        raw_message_id = (
            str(raw_item.get("message_id") or "")
            if isinstance(raw_item, dict)
            else ""
        )
        try:
            observation = UnifiedMessageObservation.model_validate(raw_item)
            if observation.message_id not in expected_ids:
                raise ValueError(
                    f"unified_unknown_message_id:{observation.message_id}"
                )
            if observation.message_id in seen:
                raise ValueError(
                    f"unified_duplicate_message_id:{observation.message_id}"
                )
            _validate_unified_observation(
                payload,
                observation,
                input_position=positions,
            )
        except (ValidationError, ValueError) as exc:
            invalid.append({
                "message_id": raw_message_id,
                "item_index": index,
                "category": "message_schema_validation",
                "error": str(exc),
            })
            continue
        seen.add(observation.message_id)
        valid.append(observation)
    return UnifiedIntentBatch(
        message_results=valid,
        invalid_message_results=invalid,
    )


def _canonicalize_context_reference_types(
    data: dict[str, Any],
    payload: dict[str, Any],
    canonicalizations: list[str],
) -> None:
    """Repair only an exact-ID type mismatch against the supplied allowlist.

    Providers occasionally return ``link_type=task`` with an unchanged
    ``goal_*`` ID.  The ID is exact and unique; its type is transport metadata
    already present in ``work_items``. Correcting that type is deterministic
    and does not infer or relink work identity.
    """

    by_id: dict[str, str] = {}
    ambiguous: set[str] = set()
    for item in payload.get("work_items") or []:
        if not isinstance(item, dict):
            continue
        ref_id = str(item.get("id") or "")
        ref_type = str(item.get("type") or "")
        if not ref_id or ref_type not in {"goal", "candidate", "task"}:
            continue
        if ref_id in by_id and by_id[ref_id] != ref_type:
            ambiguous.add(ref_id)
        by_id[ref_id] = ref_type
    for result in data.get("message_results") or []:
        if not isinstance(result, dict):
            continue
        references = [
            delta
            for delta in result.get("task_deltas") or []
            if isinstance(delta, dict)
        ]
        signal = result.get("collaboration_signal")
        if isinstance(signal, dict):
            references.append({
                "link_id": signal.get("work_ref_id"),
                "link_type": signal.get("work_ref_type"),
                "_signal": signal,
            })
        for reference in references:
            ref_id = str(reference.get("link_id") or "")
            current = str(reference.get("link_type") or "")
            expected = by_id.get(ref_id)
            if (
                not expected
                or ref_id in ambiguous
                or current not in {"goal", "candidate", "task"}
                or current == expected
            ):
                continue
            signal_target = reference.get("_signal")
            if isinstance(signal_target, dict):
                signal_target["work_ref_type"] = expected
            else:
                reference["link_type"] = expected
            canonicalizations.append(
                f"normalized_exact_context_reference_type:{current}->{expected}"
            )


def _combine_unified_call_meta(metas: list[dict[str, Any]]) -> dict[str, Any]:
    if not metas:
        return {}
    combined = deepcopy(metas[0])
    attempts: list[dict[str, Any]] = []
    canonicalizations: list[str] = []
    usage_keys = (
        "input_tokens",
        "output_tokens",
        "total_tokens",
        "cache_read_tokens",
        "cache_write_tokens",
        "cache_miss_tokens",
    )
    usage = {key: 0 for key in usage_keys}
    latency_ms = 0
    next_attempt = 1
    for call_index, meta in enumerate(metas):
        latency_ms += int(meta.get("latency_ms") or 0)
        canonicalizations.extend(
            str(item)
            for item in meta.get("transport_canonicalizations") or []
        )
        for key in usage_keys:
            usage[key] += int((meta.get("usage") or {}).get(key) or 0)
        source_attempts = [
            item for item in meta.get("attempts") or []
            if isinstance(item, dict)
        ]
        for source in source_attempts:
            item = deepcopy(source)
            item["attempt"] = next_attempt
            item["call_index"] = call_index
            if meta.get("serial_fallback_for_message_id"):
                item["serial_fallback_for_message_id"] = meta[
                    "serial_fallback_for_message_id"
                ]
            attempts.append(item)
            next_attempt += 1
    usage["cache_hit_ratio"] = (
        round(usage["cache_read_tokens"] / usage["input_tokens"], 6)
        if usage["input_tokens"]
        else 0.0
    )
    combined.update({
        "latency_ms": latency_ms,
        "attempts": attempts,
        "attempt_count": len(attempts),
        "retry_count": max(0, len(attempts) - 1),
        "usage": usage,
        "transport_canonicalizations": list(dict.fromkeys(canonicalizations)),
        "completed_at": metas[-1].get("completed_at"),
        "response_id": metas[-1].get("response_id"),
    })
    return combined


def _canonicalize_unified_transport(
    data: Any,
    canonicalizations: list[str],
) -> None:
    if not isinstance(data, dict):
        return
    if data.get("schema_version") in {None, "", "v5", "5", "5.0"}:
        data["schema_version"] = "5.2"
        canonicalizations.append("normalized_unified_schema_version")
    message_results = data.get("message_results") or []
    if len(message_results) == 1 and isinstance(message_results[0], dict):
        only_item = message_results[0]
        for misplaced in (
            "message_acts",
            "addressed_agent_ref",
            "task_deltas",
            "context_links",
            "collaboration_signal",
        ):
            if misplaced not in data:
                continue
            if misplaced not in only_item:
                only_item[misplaced] = data.pop(misplaced)
                canonicalizations.append(
                    f"projected_single_message_root_field:{misplaced}"
                )
            elif data.get(misplaced) == only_item.get(misplaced):
                data.pop(misplaced, None)
                canonicalizations.append(
                    f"removed_duplicate_single_message_root_field:{misplaced}"
                )
    for item in message_results:
        if not isinstance(item, dict):
            continue
        # These V5.0 fields duplicate transport metadata or deterministic
        # projections.  They are not semantic inputs in V5.2.
        for deprecated in (
            "sequence",
            "event_intent_keys",
            "execution_decision",
            "is_task_related",
            "message_role_in_task",
        ):
            if deprecated in item:
                item.pop(deprecated, None)
                canonicalizations.append(
                    f"removed_v5_0_redundant_field:{deprecated}"
                )
        for act in item.get("message_acts") or []:
            if not isinstance(act, dict):
                continue
            misplaced_task_kind = str(act.get("semantic_kind") or "")
            canonical_act_kind = _TASK_KIND_AS_MESSAGE_ACT.get(
                misplaced_task_kind
            )
            if canonical_act_kind:
                act["semantic_kind"] = canonical_act_kind
                canonicalizations.append(
                    "normalized_task_kind_in_message_act_semantic_kind:"
                    f"{misplaced_task_kind}->{canonical_act_kind}"
                )
        delta_envelope = {
            "schema_version": "3.0",
            "is_task_related": bool(item.get("task_deltas")),
            "message_role_in_task": "new_task" if item.get("task_deltas") else "irrelevant",
            "task_deltas": item.get("task_deltas") or [],
            "context_links": item.get("context_links") or [],
            "collaboration_signal": item.get("collaboration_signal") or {
                "kind": "none",
                "target_user": None,
                "target_scope": "agent_only",
                "urgency": "low",
                "work_ref_type": "none",
                "work_ref_id": None,
                "task_delta_index": None,
                "blocking_fields": [],
                "evidence_message_ids": [],
                "reason_codes": [],
                "reason": "",
                "confidence": 1.0,
            },
        }
        before = deepcopy(delta_envelope)
        canonicalize_task_delta_transport_aliases(
            delta_envelope,
            canonicalizations,
        )
        for key in ("task_deltas", "context_links", "collaboration_signal"):
            item[key] = delta_envelope[key]
        for delta in item.get("task_deltas") or []:
            if not isinstance(delta, dict):
                continue
            if (
                delta.get("link_type") == "new_intent"
                and delta.get("work_relation") == "same_work"
            ):
                # ``new_intent`` is the identity-bearing field. ``same_work``
                # without an existing ID is an impossible redundant label,
                # not evidence for a different task. Preserve the new identity
                # and make its derived relation explicit.
                delta["work_relation"] = "independent_work"
                canonicalizations.append(
                    "derived_new_intent_work_relation_as_independent"
                )
            raw_kind = str(delta.get("task_kind") or "general").strip()
            allowed = {
                "general", "simple_query", "calendar_change",
                "document_generation", "data_analysis", "research",
                "incident_response", "external_publish", "access_operation",
                "coordination_project", "multi_agent_project",
            }
            if raw_kind not in allowed:
                delta["task_kind"] = "general"
                reasons = list(delta.get("reason_codes") or [])
                reasons.append(f"raw_task_kind:{raw_kind[:80]}")
                delta["reason_codes"] = list(dict.fromkeys(reasons))
                canonicalizations.append(
                    f"preserved_unknown_task_kind_as_general:{raw_kind[:80]}"
                )
        collaboration = item.get("collaboration_signal")
        if isinstance(collaboration, dict):
            ref_type = str(
                collaboration.get("work_ref_type") or "none"
            )
            if (
                ref_type == "task_delta"
                and isinstance(collaboration.get("task_delta_index"), int)
                and collaboration.get("work_ref_id") is not None
            ):
                # task_delta_index is the exact identity in this response;
                # work_ref_id is structurally inapplicable and carries no
                # additional semantic information.
                collaboration["work_ref_id"] = None
                canonicalizations.append(
                    "cleared_redundant_task_delta_work_ref_id"
                )
            if (
                ref_type in {"goal", "candidate", "task"}
                and str(collaboration.get("work_ref_id") or "").strip()
                and collaboration.get("task_delta_index") is not None
            ):
                collaboration["task_delta_index"] = None
                canonicalizations.append(
                    "cleared_redundant_existing_work_task_delta_index"
                )
            if (
                ref_type in {"none", "task_delta"}
                and not str(
                    collaboration.get("work_ref_id") or ""
                ).strip()
                and collaboration.get("work_ref_id") is not None
            ):
                collaboration["work_ref_id"] = None
                canonicalizations.append(
                    "normalized_empty_collaboration_work_ref_id_to_null"
                )
        if before != delta_envelope:
            canonicalizations.append("canonicalized_unified_task_delta_envelope")


def _mock_unified_result(payload: dict[str, Any]) -> UnifiedIntentBatch:
    results: list[UnifiedMessageObservation] = []
    for index, item in enumerate(payload.get("messages") or []):
        current = deepcopy(item.get("current_message") or {})
        legacy = mock_intent_skill({
            "current_message": current,
            "recent_messages": payload.get("recent_messages") or [],
        })
        delta = legacy_to_intent_delta(legacy)
        task_deltas = [
            UnifiedTaskDelta.model_validate({
                **task_delta.model_dump(),
                "intent_key": f"work_{index}_{delta_index}",
            })
            for delta_index, task_delta in enumerate(delta.task_deltas)
        ]
        results.append(UnifiedMessageObservation(
            message_id=str(item.get("message_id") or current.get("id") or ""),
            message_acts=deepcopy(legacy.message_acts),
            task_deltas=task_deltas,
            context_links=deepcopy(delta.context_links),
            collaboration_signal=deepcopy(delta.collaboration_signal),
        ))
    return UnifiedIntentBatch(message_results=results)


def _transport_retry_limit() -> int:
    value = os.getenv("GM_AGENT_V5_TRANSPORT_RETRY_LIMIT", "1").strip()
    try:
        return max(0, min(int(value), 1))
    except ValueError:
        return 1


__all__ = [
    "run_unified_intent_skill",
    "validate_unified_result",
]
