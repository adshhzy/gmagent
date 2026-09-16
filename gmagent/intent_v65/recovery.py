from __future__ import annotations

"""Bounded per-message recovery for V6 semantic observations."""

from copy import deepcopy
from typing import Any

from ..openai_compatible_chat import StructuredOutputError
from .call_aggregation import combine_call_meta
from .contracts import UnifiedIntentBatchV65
from .provider_transport import invoke_v65_provider
from .retry_guidance import (
    build_contract_retry_feedback,
    diagnostic_fingerprint,
)
from .semantic_identity_recovery import identity_options, recovery_payload
from .transport_recovery import (
    failure_meta,
    invoke_primary,
    transport_diagnostic,
)
SERIAL_RECOVERY_LIMIT = 3
REPEATED_DIAGNOSTIC_LIMIT = 3


async def run_v65_intent_planner(
    payload: dict[str, Any],
    *,
    force_mock: bool,
    model: str,
) -> tuple[UnifiedIntentBatchV65, dict[str, Any]]:
    return await _run_intent_planner(
        payload,
        force_mock=force_mock,
        model=model,
        invoke_provider=invoke_v65_provider,
        batch_type=UnifiedIntentBatchV65,
        contract_version="6.5",
    )


async def _run_intent_planner(
    payload: dict[str, Any],
    *,
    force_mock: bool,
    model: str,
    invoke_provider: Any,
    batch_type: Any,
    contract_version: str,
) -> tuple[Any, dict[str, Any]]:
    result, primary_metas, batch_recovery_count = await invoke_primary(
        payload,
        invoke_provider=invoke_provider,
        force_mock=force_mock,
        model=model,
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
        diagnostic = unresolved.get(message_id)
        single_payload = recovery_payload(
            payload, message_payload, diagnostic,
        )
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
                    identity_options=identity_options(payload),
                    payload=single_payload,
                )
            )
        for recovery_attempt in range(SERIAL_RECOVERY_LIMIT):
            try:
                recovered, retry_meta = await invoke_provider(
                    single_payload,
                    force_mock=force_mock,
                    model=model,
                    retry_limit=0,
                )
            except StructuredOutputError as exc:
                retry_meta = failure_meta(exc, model)
                diagnostic = transport_diagnostic(message_id, exc)
                recovered = batch_type(
                    message_results=[],
                    invalid_message_results=[diagnostic],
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
            single_payload = recovery_payload(
                payload, message_payload, diagnostic,
            )
            single_payload["structured_retry_feedback"] = (
                build_contract_retry_feedback(
                    message_id,
                    diagnostic,
                    recovery_attempt=recovery_attempt + 2,
                    repeated_error_count=repeated_error_count,
                    identity_options=identity_options(payload),
                    payload=single_payload,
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
        "semantic_contract_version": contract_version,
        "pipeline": (
            "semantic_observation_v65"
            if contract_version == "6.5" else "proposal_v6"
        ),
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
        "initial_invalid_error_counts": _diagnostic_counts(initial_invalid),
        "initial_invalid_message_observations": initial_invalid,
        "ignored_extraneous_message_count": len(extraneous_invalid),
        "ignored_extraneous_message_observations": extraneous_invalid,
        "recovered_message_count": max(0, len(observations) - initial_valid_count),
        "unresolved_message_count": len(unresolved),
        "unresolved_error_counts": _diagnostic_counts(unresolved.values()),
        "unresolved_message_observations": list(unresolved.values()),
        "legacy_postprocessors_executed": 0,
    })
    return batch_type(
        message_results=ordered,
        invalid_message_results=list(unresolved.values()),
    ), combined


def _unresolved_diagnostic(
    recovered: UnifiedIntentBatchV65,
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


def _diagnostic_counts(items) -> dict[str, int]:
    """Expose bounded contract codes without persisting provider prose."""

    counts: dict[str, int] = {}
    for item in items:
        parts = diagnostic_fingerprint(dict(item)).split("|", 2)
        code = parts[1] if len(parts) > 1 else "unknown_contract_error"
        counts[code] = counts.get(code, 0) + 1
    return counts
__all__ = [
    "REPEATED_DIAGNOSTIC_LIMIT",
    "SERIAL_RECOVERY_LIMIT",
    "combine_call_meta",
    "run_v65_intent_planner",
]
