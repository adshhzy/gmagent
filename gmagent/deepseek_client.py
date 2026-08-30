from __future__ import annotations

import os
import re
import time
from typing import Any

import httpx

from .mock_skill import mock_intent_skill
from .openai_client import _empty_usage, _elapsed_ms
from .openai_compatible_chat import (
    StructuredOutputError,
    call_openai_compatible_intent_skill,
)
from .runtime_policy import fallback_to_mock_enabled, resolve_mock_reason
from .schema import IntentResult, empty_intent_result
from .structured_retry import with_structured_retry_feedback


DEFAULT_DEEPSEEK_BASE_URL = "https://api.deepseek.com"


async def run_deepseek_intent_skill(
    payload: dict[str, Any],
    *,
    force_mock: bool = False,
    model: str = "deepseek-v4-flash",
    reasoning_effort: str | None = None,
    timeout_seconds: float | None = None,
) -> tuple[IntentResult, dict[str, Any]]:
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
    attempt_payload = payload
    retry_limit = _structured_output_retry_limit()
    request_overrides = deepseek_request_overrides(reasoning_effort)
    thinking_mode = request_overrides["thinking"]["type"]
    effective_reasoning_effort = request_overrides.get("reasoning_effort")
    structured_output_mode = (
        "named_tool_auto" if thinking_mode == "enabled" else "named_tool"
    )
    thinking_max_output_tokens = (
        _thinking_max_output_tokens() if thinking_mode == "enabled" else None
    )
    try:
        for attempt in range(1, retry_limit + 2):
            try:
                result, response_meta = await call_openai_compatible_intent_skill(
                    attempt_payload,
                    api_key=api_key,
                    base_url=_strict_inference_base_url(
                        os.getenv("DEEPSEEK_BASE_URL", DEFAULT_DEEPSEEK_BASE_URL)
                    ),
                    model=model,
                    provider_label="DeepSeek",
                    timeout_seconds=timeout_seconds
                    or float(os.getenv("DEEPSEEK_TIMEOUT_SECONDS", "90")),
                    request_overrides=request_overrides,
                    structured_output_mode=structured_output_mode,
                    strict_tool_schema=True,
                    max_output_tokens=thinking_max_output_tokens,
                )
                _append_response_usage(attempt_usages, response_meta)
                _append_response_id(response_ids, response_meta)
                attempt_history.append(_successful_attempt(attempt, response_meta))
                response_meta["usage"] = _aggregate_attempt_usage(attempt_usages)
                response_meta["attempt_count"] = attempt
                response_meta["retry_count"] = attempt - 1
                response_meta["attempts"] = attempt_history
                response_meta["response_ids"] = response_ids
                response_meta["thinking_mode"] = thinking_mode
                response_meta["reasoning_effort"] = effective_reasoning_effort
                response_meta["thinking_max_output_tokens"] = (
                    thinking_max_output_tokens
                )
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
                attempt_payload = with_structured_retry_feedback(
                    payload,
                    exc,
                    next_attempt=attempt + 1,
                )
                await _wait_before_retry(attempt)
            except Exception as exc:
                attempt_history.append({
                    "attempt": attempt,
                    "status": "failed",
                    "failure_category": type(exc).__name__,
                    "error": str(exc),
                })
                if attempt > retry_limit or not _is_transient_provider_error(exc):
                    raise
                await _wait_before_retry(attempt)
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
        failure_meta = _failure_meta(
            exc,
            model=model,
            started_at=started_at,
            attempt_history=attempt_history,
            attempt_usages=attempt_usages,
            response_ids=response_ids,
        )
        failure_meta["thinking_mode"] = thinking_mode
        failure_meta["reasoning_effort"] = effective_reasoning_effort
        failure_meta["thinking_max_output_tokens"] = thinking_max_output_tokens
        try:
            setattr(exc, "planner_meta", failure_meta)
        except Exception:  # pragma: no cover - exotic immutable exceptions
            pass
        if fallback_to_mock_enabled():
            # A provider or schema failure must not fabricate task state. Keep the
            # call visible to operators, but return a deterministic no-op result.
            result = empty_intent_result(
                "DeepSeek call failed; state update skipped for safety"
            )
            return result, {
                **failure_meta,
                "fallbackFrom": "deepseek",
                "fallback_from": "deepseek",
                "fallbackMode": "safe_noop",
                "fallback_mode": "safe_noop",
            }
        raise


def _strict_inference_base_url(base_url: str) -> str:
    normalized = base_url.rstrip("/")
    return normalized if normalized.endswith("/beta") else f"{normalized}/beta"


def deepseek_request_overrides(
    reasoning_effort: str | None = None,
) -> dict[str, Any]:
    """Build an explicit, auditable DeepSeek thinking-mode request."""

    try:
        temperature = float(os.getenv("DEEPSEEK_TEMPERATURE", "0"))
    except ValueError as exc:
        raise ValueError("DEEPSEEK_TEMPERATURE must be numeric") from exc
    if not 0 <= temperature <= 2:
        raise ValueError("DEEPSEEK_TEMPERATURE must be between 0 and 2")
    mode = os.getenv("DEEPSEEK_THINKING_MODE", "disabled").strip().casefold()
    if mode not in {"enabled", "disabled"}:
        raise ValueError(
            "DEEPSEEK_THINKING_MODE must be enabled or disabled"
        )
    overrides: dict[str, Any] = {"thinking": {"type": mode}}
    if mode == "enabled":
        effort = str(
            reasoning_effort
            or os.getenv("DEEPSEEK_REASONING_EFFORT", "high")
        ).strip().casefold()
        if effort not in {"low", "high", "max"}:
            raise ValueError(
                "DEEPSEEK_REASONING_EFFORT must be low, high, or max"
            )
        overrides["reasoning_effort"] = effort
    else:
        overrides["temperature"] = temperature
    return overrides


def _structured_output_retry_limit() -> int:
    try:
        value = int(os.getenv("DEEPSEEK_STRUCTURED_OUTPUT_RETRIES", "2"))
    except ValueError:
        value = 2
    return max(0, min(value, 3))


def _thinking_max_output_tokens() -> int:
    """Reserve room for both hidden reasoning and the structured answer."""

    try:
        value = int(os.getenv("DEEPSEEK_THINKING_MAX_OUTPUT_TOKENS", "8192"))
    except ValueError as exc:
        raise ValueError(
            "DEEPSEEK_THINKING_MAX_OUTPUT_TOKENS must be an integer"
        ) from exc
    if not 4096 <= value <= 32768:
        raise ValueError(
            "DEEPSEEK_THINKING_MAX_OUTPUT_TOKENS must be between 4096 and 32768"
        )
    return value


def _is_transient_provider_error(exc: BaseException) -> bool:
    if isinstance(exc, (httpx.TransportError, httpx.TimeoutException)):
        return True
    text = str(exc).casefold()
    match = re.search(r"\bapi\s+(\d{3})\b", text)
    if match:
        status = int(match.group(1))
        return status in {408, 409, 425, 429} or status >= 500
    return any(marker in text for marker in (
        "connecterror",
        "connection reset",
        "server disconnected",
        "temporarily unavailable",
        "timed out",
        "timeout",
    ))


def _failure_meta(
    exc: BaseException,
    *,
    model: str,
    started_at: float,
    attempt_history: list[dict[str, Any]],
    attempt_usages: list[dict[str, Any]],
    response_ids: list[str],
) -> dict[str, Any]:
    structured = isinstance(exc, StructuredOutputError)
    response_meta = exc.response_meta if structured else {}
    return {
        "provider": "deepseek",
        "model": model,
        "usedMock": False,
        "used_mock": False,
        "callFailed": True,
        "call_failed": True,
        "failure_category": (
            exc.category if structured else "provider_api_error"
        ),
        "provider_response_received": structured,
        "response_id": response_meta.get("response_id"),
        "response_ids": response_ids,
        "finish_reason": response_meta.get("finish_reason"),
        "structured_output_mode": response_meta.get("structured_output_mode"),
        "thinking_mode": response_meta.get("thinking_mode"),
        "reasoning_effort": response_meta.get("reasoning_effort"),
        "reasoning_content_length": response_meta.get("reasoning_content_length"),
        "assistant_content_length": response_meta.get("assistant_content_length"),
        "tool_call_count": response_meta.get("tool_call_count"),
        "attempt_count": max(1, len(attempt_history)),
        "retry_count": max(0, len(attempt_history) - 1),
        "attempts": attempt_history,
        "error_context_excerpt": (
            exc.error_context_excerpt if structured else None
        ),
        "output_length": exc.output_length if structured else None,
        "output_sha256": exc.output_sha256 if structured else None,
        "error": str(exc),
        "latency_ms": _elapsed_ms(started_at),
        "usage": _aggregate_attempt_usage(attempt_usages),
    }


async def _wait_before_retry(attempt: int) -> None:
    import asyncio

    try:
        base = float(os.getenv("DEEPSEEK_RETRY_BACKOFF_SECONDS", "0.25"))
    except ValueError:
        base = 0.25
    delay = max(0.0, min(base * (2 ** max(0, attempt - 1)), 4.0))
    if delay:
        await asyncio.sleep(delay)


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
        "structured_output_mode": response_meta.get("structured_output_mode"),
        "reasoning_content_length": response_meta.get("reasoning_content_length"),
        "assistant_content_length": response_meta.get("assistant_content_length"),
        "tool_call_count": response_meta.get("tool_call_count"),
        "usage": response_meta.get("usage") or _empty_usage(),
        "schema_repairs": response_meta.get("schema_repairs") or [],
    }


def _failed_attempt(attempt: int, exc: StructuredOutputError) -> dict[str, Any]:
    response_meta = exc.response_meta
    return {
        "attempt": attempt,
        "status": "failed",
        "failure_category": exc.category,
        "error": str(exc),
        "response_id": response_meta.get("response_id"),
        "finish_reason": response_meta.get("finish_reason"),
        "structured_output_mode": response_meta.get("structured_output_mode"),
        "reasoning_content_length": response_meta.get("reasoning_content_length"),
        "assistant_content_length": response_meta.get("assistant_content_length"),
        "tool_call_count": response_meta.get("tool_call_count"),
        "usage": response_meta.get("usage") or _empty_usage(),
        "error_context_excerpt": exc.error_context_excerpt,
        "output_length": exc.output_length,
        "output_sha256": exc.output_sha256,
    }
