from __future__ import annotations

"""Bounded per-message recovery for V6 semantic observations."""

from copy import deepcopy
from typing import Any

from ..openai_compatible_chat import StructuredOutputError
from ..structured_retry import with_structured_retry_feedback
from .call_aggregation import combine_call_meta
from .contracts import UnifiedIntentBatchV6
from .provider_transport import invoke_v6_provider, transport_retry_limit
from .retry_guidance import (
    build_contract_retry_feedback,
    diagnostic_fingerprint,
)
SERIAL_RECOVERY_LIMIT = 3
REPEATED_DIAGNOSTIC_LIMIT = 2


async def run_v6_intent_planner(
    payload: dict[str, Any],
    *,
    force_mock: bool,
    model: str,
) -> tuple[UnifiedIntentBatchV6, dict[str, Any]]:
    result, primary_metas, batch_recovery_count = await _invoke_primary(
        payload, force_mock=force_mock, model=model,
    )
    metas = list(primary_metas)
    observations = {item.message_id: item for item in result.message_results}
    initial_valid_count = len(observations)
    messages = [
        item for item in payload.get("messages") or [] if isinstance(item, dict)
    ]
    expected_ids = {str(item.get("message_id") or "") for item in messages}
    initial_invalid = [
        deepcopy(item) for item in result.invalid_message_results
        if str(item.get("message_id") or "") in expected_ids
    ]
    extraneous_invalid = [
        deepcopy(item) for item in result.invalid_message_results
        if str(item.get("message_id") or "") not in expected_ids
    ]
    unresolved = {
        str(item.get("message_id") or ""): dict(item)
        for item in initial_invalid
    }

    for message_payload in messages:
        message_id = str(message_payload.get("message_id") or "")
        if message_id in observations:
            continue
        single_payload = deepcopy(payload)
        single_payload["messages"] = [deepcopy(message_payload)]
        diagnostic = unresolved.get(message_id)
        repeated_error_count = 1
        previous_fingerprint = (
            diagnostic_fingerprint(diagnostic) if diagnostic else ""
        )
        if diagnostic:
            single_payload["structured_retry_feedback"] = (
                build_contract_retry_feedback(
                    message_id,
                    diagnostic,
                    recovery_attempt=1,
                    repeated_error_count=repeated_error_count,
                )
            )
        for recovery_attempt in range(SERIAL_RECOVERY_LIMIT):
            recovered, retry_meta = await invoke_v6_provider(
                single_payload,
                force_mock=force_mock,
                model=model,
                retry_limit=0,
            )
            retry_meta["serial_fallback_for_message_id"] = message_id
            retry_meta["serial_recovery_attempt"] = recovery_attempt + 1
            metas.append(retry_meta)
            item = next(
                (
                    value
                    for value in recovered.message_results
                    if value.message_id == message_id
                ),
                None,
            )
            if item is not None:
                observations[message_id] = item
                unresolved.pop(message_id, None)
                break
            diagnostic = _unresolved_diagnostic(recovered, message_id)
            unresolved[message_id] = diagnostic
            fingerprint = diagnostic_fingerprint(diagnostic)
            if fingerprint == previous_fingerprint:
                repeated_error_count += 1
            else:
                repeated_error_count = 1
                previous_fingerprint = fingerprint
            if repeated_error_count >= REPEATED_DIAGNOSTIC_LIMIT:
                retry_meta["recovery_stopped_reason"] = (
                    "repeated_contract_diagnostic"
                )
                break
            single_payload["structured_retry_feedback"] = (
                build_contract_retry_feedback(
                    message_id,
                    diagnostic,
                    recovery_attempt=recovery_attempt + 2,
                    repeated_error_count=repeated_error_count,
                )
            )

    ordered = [
        observations[message_id]
        for message_id in (
            str(item.get("message_id") or "") for item in messages
        )
        if message_id in observations
    ]
    combined = combine_call_meta(metas)
    actual_calls = (
        0
        if combined.get("used_mock") or combined.get("usedMock")
        else sum(int(item.get("attempt_count") or 1) for item in metas)
    )
    combined.update({
        "semantic_contract_version": "6.0",
        "pipeline": "proposal_v6",
        "semantic_source": "observation",
        "unified_provider_call_count": actual_calls,
        "provider_call_count": actual_calls,
        "semantic_invocation_count": len(metas),
        "serial_fallback_count": sum(
            bool(item.get("serial_fallback_for_message_id")) for item in metas
        ),
        "top_level_structured_recovery_count": batch_recovery_count,
        "initial_valid_message_count": initial_valid_count,
        "initial_invalid_message_count": len(initial_invalid),
        "initial_invalid_message_observations": initial_invalid,
        "ignored_extraneous_message_count": len(extraneous_invalid),
        "ignored_extraneous_message_observations": extraneous_invalid,
        "recovered_message_count": max(0, len(observations) - initial_valid_count),
        "unresolved_message_count": len(unresolved),
        "unresolved_message_observations": list(unresolved.values()),
        "legacy_postprocessors_executed": 0,
    })
    return UnifiedIntentBatchV6(
        message_results=ordered,
        invalid_message_results=list(unresolved.values()),
    ), combined


async def _invoke_primary(
    payload: dict[str, Any],
    *,
    force_mock: bool,
    model: str,
) -> tuple[UnifiedIntentBatchV6, list[dict[str, Any]], int]:
    """Add one final full-batch retry if the transport exhausts malformed JSON."""

    try:
        result, meta = await invoke_v6_provider(
            payload, force_mock=force_mock, model=model,
            retry_limit=transport_retry_limit(),
        )
        return result, [meta], 0
    except StructuredOutputError as first:
        first_meta = _failure_meta(first, model)
        retry_payload = with_structured_retry_feedback(
            payload,
            first,
            next_attempt=int(first_meta.get("attempt_count") or 1) + 1,
        )
        try:
            result, recovered_meta = await invoke_v6_provider(
                retry_payload, force_mock=force_mock, model=model, retry_limit=0,
            )
        except StructuredOutputError as final:
            final_meta = _failure_meta(final, model)
            final_meta["retry_count"] = int(final_meta.get("retry_count") or 0) + 1
            combined = combine_call_meta([first_meta, final_meta])
            combined["top_level_structured_recovery_count"] = 1
            final.planner_meta = {**combined, "error": str(final)}
            raise
        recovered_meta["top_level_structured_recovery"] = True
        recovered_meta["retry_count"] = int(
            recovered_meta.get("retry_count") or 0
        ) + 1
        return result, [first_meta, recovered_meta], 1


def _failure_meta(exc: StructuredOutputError, model: str) -> dict[str, Any]:
    existing = getattr(exc, "planner_meta", None)
    if isinstance(existing, dict):
        return deepcopy(existing)
    response = deepcopy(exc.response_meta)
    return {
        "model": model,
        "attempt_count": 1,
        "retry_count": 0,
        "attempts": [{
            "attempt": 1,
            "status": "failed",
            "failure_category": exc.category,
            "error": str(exc),
        }],
        "usage": response.get("usage") or {},
        **response,
    }


def _unresolved_diagnostic(
    recovered: UnifiedIntentBatchV6,
    message_id: str,
) -> dict[str, Any]:
    return next(
        (
            dict(value)
            for value in recovered.invalid_message_results
            if str(value.get("message_id") or "") == message_id
        ),
        {
            "message_id": message_id,
            "category": "missing_observation_after_serial_fallback",
            "error": "provider did not return a valid V6 observation",
        },
    )
__all__ = [
    "REPEATED_DIAGNOSTIC_LIMIT",
    "SERIAL_RECOVERY_LIMIT",
    "combine_call_meta",
    "run_v6_intent_planner",
]
