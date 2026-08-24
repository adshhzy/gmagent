from __future__ import annotations

import os
import time
from typing import Any

from .mock_skill import mock_intent_skill
from .openai_client import _empty_usage, _elapsed_ms
from .openai_compatible_chat import (
    StructuredOutputError,
    call_openai_compatible_intent_skill,
)
from .runtime_policy import fallback_to_mock_enabled, resolve_mock_reason
from .schema import IntentResult, empty_intent_result


DEFAULT_DEEPSEEK_BASE_URL = "https://api.deepseek.com"


async def run_deepseek_intent_skill(
    payload: dict[str, Any],
    *,
    force_mock: bool = False,
    model: str = "deepseek-v4-flash",
    reasoning_effort: str | None = None,
    timeout_seconds: float | None = None,
) -> tuple[IntentResult, dict[str, Any]]:
    del reasoning_effort  # Structured extraction runs in non-thinking mode.
    started_at = time.perf_counter()
    api_key = os.getenv("DEEPSEEK_API_KEY")
    mock_reason = resolve_mock_reason(
        force_mock=force_mock,
        api_key=api_key,
        credential_name="DEEPSEEK_API_KEY",
    )
    if mock_reason:
        result = mock_intent_skill(payload)
        return result, {
            "provider": "mock",
            "model": "local-heuristic",
            "usedMock": True,
            "used_mock": True,
            "reason": mock_reason,
            "latency_ms": _elapsed_ms(started_at),
            "usage": _empty_usage(),
        }

    attempt_history: list[dict[str, Any]] = []
    attempt_usages: list[dict[str, Any]] = []
    response_ids: list[str] = []
    retry_limit = _structured_output_retry_limit()
    try:
        for attempt in range(1, retry_limit + 2):
            try:
                result, response_meta = await call_openai_compatible_intent_skill(
                    payload,
                    api_key=api_key,
                    base_url=_strict_inference_base_url(
                        os.getenv("DEEPSEEK_BASE_URL", DEFAULT_DEEPSEEK_BASE_URL)
                    ),
                    model=model,
                    provider_label="DeepSeek",
                    timeout_seconds=timeout_seconds
                    or float(os.getenv("DEEPSEEK_TIMEOUT_SECONDS", "90")),
                    request_overrides={"thinking": {"type": "disabled"}},
                    structured_output_mode="named_tool",
                    strict_tool_schema=True,
                )
                _append_response_usage(attempt_usages, response_meta)
                _append_response_id(response_ids, response_meta)
                attempt_history.append(_successful_attempt(attempt, response_meta))
                response_meta["usage"] = _aggregate_attempt_usage(attempt_usages)
                response_meta["attempt_count"] = attempt
                response_meta["retry_count"] = attempt - 1
                response_meta["attempts"] = attempt_history
                response_meta["response_ids"] = response_ids
                if attempt > 1:
                    repairs = list(response_meta.get("schema_repairs") or [])
                    repairs.append("structured_output_retry_succeeded")
                    response_meta["schema_repairs"] = list(dict.fromkeys(repairs))
                break
            except StructuredOutputError as exc:
                _append_response_usage(attempt_usages, exc.response_meta)
                _append_response_id(response_ids, exc.response_meta)
                attempt_history.append(_failed_attempt(attempt, exc))
                if attempt > retry_limit:
                    raise
        else:  # pragma: no cover - loop always returns or raises
            raise RuntimeError("DeepSeek structured output retry loop exhausted")

        return result, {
            "provider": "deepseek",
            "model": model,
            "usedMock": False,
            "used_mock": False,
            "latency_ms": _elapsed_ms(started_at),
            **response_meta,
        }
    except Exception as exc:
        if fallback_to_mock_enabled():
            # A provider or schema failure must not fabricate task state. Keep the
            # call visible to operators, but return a deterministic no-op result.
            result = empty_intent_result(
                "DeepSeek call failed; state update skipped for safety"
            )
            structured_failure = isinstance(exc, StructuredOutputError)
            failure_meta = exc.response_meta if structured_failure else {}
            return result, {
                "provider": "deepseek",
                "model": model,
                "usedMock": False,
                "used_mock": False,
                "callFailed": True,
                "call_failed": True,
                "fallbackFrom": "deepseek",
                "fallback_from": "deepseek",
                "fallbackMode": "safe_noop",
                "fallback_mode": "safe_noop",
                "failure_category": (
                    exc.category if structured_failure else "provider_api_error"
                ),
                "provider_response_received": structured_failure,
                "response_id": failure_meta.get("response_id"),
                "response_ids": response_ids,
                "finish_reason": failure_meta.get("finish_reason"),
                "attempt_count": max(1, len(attempt_history)),
                "retry_count": max(0, len(attempt_history) - 1),
                "attempts": attempt_history,
                "error_context_excerpt": (
                    exc.error_context_excerpt if structured_failure else None
                ),
                "output_length": exc.output_length if structured_failure else None,
                "output_sha256": exc.output_sha256 if structured_failure else None,
                "error": str(exc),
                "latency_ms": _elapsed_ms(started_at),
                "usage": _aggregate_attempt_usage(attempt_usages),
            }
        raise


def _strict_inference_base_url(base_url: str) -> str:
    normalized = base_url.rstrip("/")
    return normalized if normalized.endswith("/beta") else f"{normalized}/beta"


def _structured_output_retry_limit() -> int:
    try:
        value = int(os.getenv("DEEPSEEK_STRUCTURED_OUTPUT_RETRIES", "2"))
    except ValueError:
        value = 2
    return max(0, min(value, 3))


def _append_response_usage(
    attempt_usages: list[dict[str, Any]],
    response_meta: dict[str, Any],
) -> None:
    usage = response_meta.get("usage")
    if isinstance(usage, dict):
        attempt_usages.append(usage)


def _append_response_id(
    response_ids: list[str],
    response_meta: dict[str, Any],
) -> None:
    response_id = response_meta.get("response_id")
    if response_id and str(response_id) not in response_ids:
        response_ids.append(str(response_id))


def _aggregate_attempt_usage(attempt_usages: list[dict[str, Any]]) -> dict[str, Any]:
    if not attempt_usages:
        return _empty_usage()
    input_tokens = sum(int(item.get("input_tokens") or 0) for item in attempt_usages)
    cache_read_tokens = sum(
        int(item.get("cache_read_tokens") or 0)
        for item in attempt_usages
    )
    aggregated = {
        "input_tokens": input_tokens,
        "output_tokens": sum(int(item.get("output_tokens") or 0) for item in attempt_usages),
        "total_tokens": sum(int(item.get("total_tokens") or 0) for item in attempt_usages),
        "cache_read_tokens": cache_read_tokens,
        "cache_write_tokens": sum(
            int(item.get("cache_write_tokens") or 0)
            for item in attempt_usages
        ),
        "cache_miss_tokens": sum(
            int(item.get("cache_miss_tokens") or 0)
            for item in attempt_usages
        ),
        "cache_hit_ratio": (
            round(cache_read_tokens / input_tokens, 6)
            if input_tokens > 0
            else 0.0
        ),
        "raw": {"attempts": [item.get("raw") or {} for item in attempt_usages]},
    }
    return aggregated


def _successful_attempt(attempt: int, response_meta: dict[str, Any]) -> dict[str, Any]:
    return {
        "attempt": attempt,
        "status": "succeeded",
        "response_id": response_meta.get("response_id"),
        "finish_reason": response_meta.get("finish_reason"),
        "usage": response_meta.get("usage") or _empty_usage(),
        "schema_repairs": response_meta.get("schema_repairs") or [],
    }


def _failed_attempt(attempt: int, exc: StructuredOutputError) -> dict[str, Any]:
    return {
        "attempt": attempt,
        "status": "failed",
        "failure_category": exc.category,
        "error": str(exc),
        "response_id": exc.response_meta.get("response_id"),
        "finish_reason": exc.response_meta.get("finish_reason"),
        "usage": exc.response_meta.get("usage") or _empty_usage(),
        "error_context_excerpt": exc.error_context_excerpt,
        "output_length": exc.output_length,
        "output_sha256": exc.output_sha256,
    }
