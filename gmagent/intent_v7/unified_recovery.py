from __future__ import annotations

"""Strict per-message fallback for the unified V7.3 observation call."""

from copy import deepcopy
from typing import Any

from ..intent_shared.semantic_contracts import UnifiedSemanticBatch
from ..llm_call_meta import combine_llm_call_meta
from ..openai_compatible_chat import StructuredOutputError
from ..structured_retry import with_structured_retry_feedback
from .unified_provider import invoke_unified_native_provider


async def run_unified_native_observer(
    payload: dict[str, Any],
    *,
    force_mock: bool,
    model: str,
) -> tuple[UnifiedSemanticBatch, dict[str, Any]]:
    metas: list[dict[str, Any]] = []
    try:
        result, meta = await invoke_unified_native_provider(
            payload, force_mock=force_mock, model=model, retry_limit=2,
        )
    except StructuredOutputError as exc:
        meta = _failure_meta(exc, model)
        result = UnifiedSemanticBatch(message_results=[])
    metas.append(meta)
    observations = {item.message_id: item for item in result.message_results}
    initial_valid = len(observations)
    invalid = {
        str(item.get("message_id") or ""): dict(item)
        for item in result.invalid_message_results
        if item.get("message_id")
    }
    expected = [
        str(item.get("message_id") or "")
        for item in payload.get("messages") or [] if isinstance(item, dict)
    ]
    initial_invalid = [
        deepcopy(invalid.get(message_id) or {
            "message_id": message_id,
            "category": "missing_unified_native_observation",
            "error": "provider did not return a valid observation",
        })
        for message_id in expected if message_id not in observations
    ]
    unresolved = {item["message_id"]: item for item in initial_invalid}
    for message in payload.get("messages") or []:
        message_id = str(message.get("message_id") or "")
        if message_id in observations:
            continue
        single = deepcopy(payload)
        single["messages"] = [deepcopy(message)]
        diagnostic = unresolved[message_id]
        single["structured_retry_feedback"] = {
            "failure_category": diagnostic.get("category"),
            "validation_error": str(diagnostic.get("error") or "")[:1200],
            "instruction": (
                "Correct only this contract violation. Preserve supported "
                "semantics and return one complete schema-valid message result."
            ),
        }
        for attempt in range(2):
            try:
                recovered, retry_meta = await invoke_unified_native_provider(
                    single, force_mock=force_mock, model=model, retry_limit=0,
                )
            except StructuredOutputError as exc:
                retry_meta = _failure_meta(exc, model)
                recovered = UnifiedSemanticBatch(message_results=[])
                single = with_structured_retry_feedback(
                    single, exc, next_attempt=attempt + 2,
                )
            retry_meta["serial_fallback_for_message_id"] = message_id
            retry_meta["serial_recovery_attempt"] = attempt + 1
            metas.append(retry_meta)
            item = next(
                (value for value in recovered.message_results
                 if value.message_id == message_id),
                None,
            )
            if item is not None:
                observations[message_id] = item
                unresolved.pop(message_id, None)
                break
            failure = next(iter(recovered.invalid_message_results), None)
            if failure:
                unresolved[message_id] = {
                    **dict(failure), "message_id": message_id,
                }
                single["structured_retry_feedback"] = {
                    "failure_category": failure.get("category"),
                    "validation_error": str(failure.get("error") or "")[:1200],
                    "instruction": (
                        "Correct only this contract violation and return one "
                        "complete schema-valid message result."
                    ),
                }

    ordered = [observations[item] for item in expected if item in observations]
    combined = combine_llm_call_meta(metas)
    actual_calls = (
        0 if combined.get("used_mock") or combined.get("usedMock")
        else len(combined.get("attempts") or metas)
    )
    combined.update({
        "semantic_contract_version": "7.3",
        "pipeline": "unified_native_observer_v73",
        "semantic_source": "native_observation",
        "unified_provider_call_count": actual_calls,
        "provider_call_count": actual_calls,
        "semantic_invocation_count": len(metas),
        "serial_fallback_count": sum(
            bool(item.get("serial_fallback_for_message_id")) for item in metas
        ),
        "initial_valid_message_count": initial_valid,
        "initial_invalid_message_count": len(initial_invalid),
        "initial_invalid_message_observations": initial_invalid,
        "recovered_message_count": max(0, len(observations) - initial_valid),
        "unresolved_message_count": len(unresolved),
        "unresolved_message_observations": list(unresolved.values()),
        "legacy_postprocessors_executed": 0,
        "separate_task_contract_compiler_applied": False,
    })
    return UnifiedSemanticBatch(
        message_results=ordered,
        invalid_message_results=list(unresolved.values()),
    ), combined


def _failure_meta(
    exc: StructuredOutputError, model: str,
) -> dict[str, Any]:
    existing = getattr(exc, "planner_meta", None)
    if isinstance(existing, dict):
        return deepcopy(existing)
    return {
        "model": model,
        "attempt_count": 1,
        "retry_count": 0,
        "attempts": [{
            "attempt": 1, "status": "failed",
            "failure_category": exc.category, "error": str(exc),
        }],
        "usage": deepcopy(exc.response_meta.get("usage") or {}),
        **deepcopy(exc.response_meta),
    }


__all__ = ["run_unified_native_observer"]
