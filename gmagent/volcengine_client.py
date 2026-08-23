from __future__ import annotations

import asyncio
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
from .schema import IntentResult
from .structured_retry import with_structured_retry_feedback


DEFAULT_VOLCENGINE_BASE_URL = "https://ark.cn-beijing.volces.com/api/v3"
VOLCENGINE_LIMIT_ERROR_CODE = "SetLimitExceeded"


async def run_volcengine_intent_skill(
    payload: dict[str, Any],
    *,
    force_mock: bool = False,
    model: str = "deepseek-v4-flash-ga-260731",
    reasoning_effort: str | None = None,
    timeout_seconds: float | None = None,
) -> tuple[IntentResult, dict[str, Any]]:
    """Run intent recognition through Volcengine Ark's OpenAI-compatible API."""
    del reasoning_effort  # Intent extraction deliberately disables thinking.
    started_at = time.perf_counter()
    api_key = os.getenv("VOLCENGINE_ARK_API_KEY") or os.getenv("ARK_API_KEY")
    mock_reason = resolve_mock_reason(
        force_mock=force_mock,
        api_key=api_key,
        credential_name="VOLCENGINE_ARK_API_KEY/ARK_API_KEY",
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

    attempts: list[dict[str, Any]] = []
    attempt_usages: list[dict[str, Any]] = []
    attempt_payload = payload
    try:
        retry_limit = _volcengine_structured_retry_limit()
        for attempt in range(1, retry_limit + 2):
            try:
                result, response_meta = await call_openai_compatible_intent_skill(
                    attempt_payload,
                    api_key=api_key,
                    base_url=os.getenv(
                        "VOLCENGINE_ARK_BASE_URL",
                        DEFAULT_VOLCENGINE_BASE_URL,
                    ),
                    model=model,
                    provider_label="Volcengine Ark",
                    timeout_seconds=timeout_seconds
                    or float(os.getenv("VOLCENGINE_ARK_TIMEOUT_SECONDS", "90")),
                    request_overrides=volcengine_request_overrides(),
                    structured_output_mode="named_tool",
                    # Ark accepts the OpenAI-compatible strict function flag.
                    # Prefer provider-side contract enforcement; the local
                    # decoder remains a fail-closed compatibility boundary.
                    strict_tool_schema=True,
                )
                if isinstance(response_meta.get("usage"), dict):
                    attempt_usages.append(response_meta["usage"])
                attempts.append({
                    "attempt": attempt,
                    "status": "succeeded",
                    "response_id": response_meta.get("response_id"),
                    "schema_repairs": response_meta.get("schema_repairs") or [],
                    "transport_canonicalizations": response_meta.get(
                        "transport_canonicalizations"
                    ) or [],
                })
                response_meta["attempt_count"] = attempt
                response_meta["retry_count"] = attempt - 1
                response_meta["attempts"] = attempts
                response_meta["usage"] = _aggregate_attempt_usage(attempt_usages)
                if attempt > 1:
                    response_meta["schema_repairs"] = list(dict.fromkeys([
                        *(response_meta.get("schema_repairs") or []),
                        "structured_output_retry_succeeded",
                    ]))
                break
            except StructuredOutputError as exc:
                if isinstance(exc.response_meta.get("usage"), dict):
                    attempt_usages.append(exc.response_meta["usage"])
                attempts.append({
                    "attempt": attempt,
                    "status": "failed",
                    "failure_category": exc.category,
                    "error": str(exc),
                    "response_id": exc.response_meta.get("response_id"),
                    "output_length": exc.output_length,
                    "output_sha256": exc.output_sha256,
                    "error_context_excerpt": exc.error_context_excerpt,
                })
                if attempt > retry_limit:
                    setattr(exc, "attempts", attempts)
                    setattr(exc, "attempt_usage", _aggregate_attempt_usage(attempt_usages))
                    raise
                attempt_payload = with_structured_retry_feedback(
                    payload,
                    exc,
                    next_attempt=attempt + 1,
                )
                await asyncio.sleep(_volcengine_retry_backoff_seconds(attempt))
        else:  # pragma: no cover - the loop returns or raises
            raise RuntimeError("Volcengine structured output retry loop exhausted")
        return result, {
            "provider": "volcengine",
            "model": model,
            "usedMock": False,
            "used_mock": False,
            "latency_ms": _elapsed_ms(started_at),
            **response_meta,
        }
    except Exception as exc:
        failure_meta = volcengine_failure_meta(
            exc,
            model=model,
            started_at=started_at,
        )
        if fallback_to_mock_enabled():
            result = mock_intent_skill(payload)
            return result, {
                **failure_meta,
                "provider": "mock",
                "model": "local-heuristic",
                "usedMock": True,
                "used_mock": True,
                "fallbackFrom": "volcengine",
                "fallback_from": "volcengine",
                "error": str(exc),
                "latency_ms": _elapsed_ms(started_at),
                "usage": _empty_usage(),
            }
        try:
            setattr(exc, "planner_meta", failure_meta)
        except (AttributeError, TypeError):
            pass
        raise


def volcengine_request_overrides() -> dict[str, Any]:
    """Build optional Ark request fields shared by intent and structured calls."""

    try:
        temperature = float(os.getenv("VOLCENGINE_ARK_TEMPERATURE", "0"))
    except ValueError as exc:
        raise ValueError("VOLCENGINE_ARK_TEMPERATURE must be numeric") from exc
    if not 0 <= temperature <= 2:
        raise ValueError("VOLCENGINE_ARK_TEMPERATURE must be between 0 and 2")
    overrides: dict[str, Any] = {"temperature": temperature}
    send_thinking_disabled = os.getenv(
        "VOLCENGINE_ARK_SEND_THINKING_DISABLED",
        "true",
    ).strip().casefold() not in {"0", "false", "no", "off"}
    if send_thinking_disabled:
        overrides["thinking"] = {"type": "disabled"}

    service_tier = os.getenv("VOLCENGINE_ARK_SERVICE_TIER", "").strip().casefold()
    if service_tier:
        if service_tier not in {"auto", "default"}:
            raise ValueError("VOLCENGINE_ARK_SERVICE_TIER must be auto or default")
        overrides["service_tier"] = service_tier
    return overrides


def _volcengine_structured_retry_limit() -> int:
    try:
        # One correction attempt was insufficient in long multi-track chats:
        # the first retry can fix syntax while still violating an identity
        # invariant.  Two bounded retries match the official DeepSeek lane and
        # keep production fail-closed without enabling mock fallback.
        value = int(os.getenv("VOLCENGINE_ARK_STRUCTURED_RETRIES", "2"))
    except ValueError:
        value = 2
    return max(0, min(value, 3))


def _volcengine_retry_backoff_seconds(attempt: int) -> float:
    try:
        base = float(os.getenv("VOLCENGINE_ARK_RETRY_BACKOFF_SECONDS", "0.25"))
    except ValueError:
        base = 0.25
    return max(0.0, min(base * (2 ** max(0, attempt - 1)), 4.0))


def _aggregate_attempt_usage(usages: list[dict[str, Any]]) -> dict[str, Any]:
    if not usages:
        return _empty_usage()
    input_tokens = sum(int(item.get("input_tokens") or 0) for item in usages)
    cache_read_tokens = sum(int(item.get("cache_read_tokens") or 0) for item in usages)
    return {
        "input_tokens": input_tokens,
        "output_tokens": sum(int(item.get("output_tokens") or 0) for item in usages),
        "total_tokens": sum(int(item.get("total_tokens") or 0) for item in usages),
        "cache_read_tokens": cache_read_tokens,
        "cache_write_tokens": sum(int(item.get("cache_write_tokens") or 0) for item in usages),
        "cache_miss_tokens": sum(int(item.get("cache_miss_tokens") or 0) for item in usages),
        "cache_hit_ratio": (
            round(cache_read_tokens / input_tokens, 6)
            if input_tokens > 0
            else 0.0
        ),
        "raw": {"attempts": [item.get("raw") or {} for item in usages]},
    }


def volcengine_failure_meta(
    exc: BaseException,
    *,
    model: str,
    started_at: float | None = None,
) -> dict[str, Any]:
    error_code = str(getattr(exc, "error_code", "") or "").strip() or None
    http_status = getattr(exc, "status_code", None)
    inference_limit = (
        error_code == VOLCENGINE_LIMIT_ERROR_CODE
        or VOLCENGINE_LIMIT_ERROR_CODE.casefold() in str(exc).casefold()
    )
    error_text = str(exc).casefold()
    balance_exhausted = http_status == 402 or any(
        marker in error_text for marker in (
            "insufficient balance", "insufficient credit",
            "accountoverdueerror", "overdue balance",
        )
    )
    quota_blocked = inference_limit or balance_exhausted
    structured = isinstance(exc, StructuredOutputError)
    attempts = list(getattr(exc, "attempts", []) or [])
    response_meta = exc.response_meta if structured else {}
    return {
        "provider": "volcengine",
        "model": model,
        "intent_contract_version": os.getenv(
            "GM_AGENT_INTENT_CONTRACT_VERSION",
            "3.0",
        ).strip(),
        "usedMock": False,
        "used_mock": False,
        "callFailed": True,
        "call_failed": True,
        "failure_category": (
            "account_inference_limit"
            if inference_limit
            else "account_balance_exhausted"
            if balance_exhausted
            else exc.category
            if structured
            else "provider_api_error"
        ),
        "provider_response_received": structured or http_status is not None,
        "http_status": http_status,
        "error_code": error_code,
        "quota_blocked": quota_blocked,
        "operator_action_required": quota_blocked,
        "operator_action": (
            "Open Ark Model Activation, then raise or close the model's "
            "Safety Experience Mode inference limit."
            if inference_limit
            else "Recharge the provider API account before retrying."
            if balance_exhausted
            else None
        ),
        "response_id": response_meta.get("response_id"),
        "attempt_count": max(1, len(attempts)),
        "retry_count": max(0, len(attempts) - 1),
        "attempts": attempts,
        "error_context_excerpt": (
            exc.error_context_excerpt if structured else None
        ),
        "output_length": exc.output_length if structured else None,
        "output_sha256": exc.output_sha256 if structured else None,
        "latency_ms": (
            _elapsed_ms(started_at) if started_at is not None else None
        ),
        "usage": getattr(exc, "attempt_usage", None) or _empty_usage(),
    }
