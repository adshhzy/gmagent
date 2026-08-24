from __future__ import annotations

"""Isolate malformed provider output from semantic message recovery."""

from copy import deepcopy
from typing import Any, Awaitable, Callable

from ..openai_compatible_chat import StructuredOutputError
from ..structured_retry import with_structured_retry_feedback
from .call_aggregation import combine_call_meta
from .contracts import UnifiedIntentBatchV65
from .provider_transport import transport_retry_limit

ProviderCall = Callable[..., Awaitable[tuple[UnifiedIntentBatchV65, dict[str, Any]]]]


async def invoke_primary(
    payload: dict[str, Any],
    *,
    invoke_provider: ProviderCall,
    force_mock: bool,
    model: str,
) -> tuple[UnifiedIntentBatchV65, list[dict[str, Any]], int]:
    """Retry malformed JSON once, then expose per-message diagnostics."""

    try:
        result, meta = await invoke_provider(
            payload, force_mock=force_mock, model=model,
            retry_limit=transport_retry_limit(),
        )
        return result, [meta], 0
    except StructuredOutputError as first:
        first_meta = failure_meta(first, model)
        retry_payload = with_structured_retry_feedback(
            payload,
            first,
            next_attempt=int(first_meta.get("attempt_count") or 1) + 1,
        )
        try:
            result, recovered_meta = await invoke_provider(
                retry_payload, force_mock=force_mock, model=model, retry_limit=0,
            )
        except StructuredOutputError as final:
            final_meta = failure_meta(final, model)
            final_meta["retry_count"] = int(
                final_meta.get("retry_count") or 0
            ) + 1
            invalid = [
                transport_diagnostic(
                    str(item.get("message_id") or ""), final,
                )
                for item in payload.get("messages") or []
                if isinstance(item, dict)
            ]
            return UnifiedIntentBatchV65(
                message_results=[], invalid_message_results=invalid,
            ), [first_meta, final_meta], 1
        recovered_meta["top_level_structured_recovery"] = True
        recovered_meta["retry_count"] = int(
            recovered_meta.get("retry_count") or 0
        ) + 1
        return result, [first_meta, recovered_meta], 1


def failure_meta(exc: StructuredOutputError, model: str) -> dict[str, Any]:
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


def transport_diagnostic(
    message_id: str,
    exc: StructuredOutputError,
) -> dict[str, Any]:
    return {
        "message_id": message_id,
        "category": "transport_structured_output",
        "error": str(exc),
    }


__all__ = ["failure_meta", "invoke_primary", "transport_diagnostic"]
