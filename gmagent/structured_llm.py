from __future__ import annotations

import asyncio
import os
import time
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any, TypeVar

import httpx

from .bailian_client import DEFAULT_BAILIAN_BASE_URL
from .deepseek_client import (
    DEFAULT_DEEPSEEK_BASE_URL,
    _strict_inference_base_url,
    deepseek_request_overrides,
)
from .model_catalog import (
    BAILIAN_PROVIDER,
    DEEPSEEK_PROVIDER,
    MODELARTS_PROVIDER,
    VOLCENGINE_PROVIDER,
    api_model_name,
    provider_for_model,
)
from .modelarts_client import (
    DEFAULT_MODELARTS_BASE_URL,
    _is_modelarts_transient_error,
    _modelarts_request_overrides,
    _wait_for_modelarts_rate_slot,
)
from .openai_client import (
    _elapsed_ms,
    _empty_usage,
    call_openai_structured_skill,
)
from .openai_compatible_chat import (
    ProviderProtocolError,
    StructuredOutputError,
    call_openai_compatible_structured_skill,
)
from .runtime_policy import ensure_mock_allowed, global_mock_requested
from .provider_response_protocol import protocol_attempt_meta
from .provider_protocol_retry import needs_protocol_feedback, with_protocol_feedback
from .structured_retry import with_structured_retry_feedback
from .volcengine_client import (
    DEFAULT_VOLCENGINE_BASE_URL,
    VOLCENGINE_LIMIT_ERROR_CODE,
    volcengine_request_overrides,
)


T = TypeVar("T")


class StructuredSkillConfigurationError(RuntimeError):
    """A structured skill cannot run because its selected provider is not configured."""


async def run_structured_skill(
    payload: dict[str, Any],
    *,
    instructions: str,
    output_name: str,
    output_schema: dict[str, Any],
    parse_output: Callable[[str], T],
    model: str,
    force_mock: bool = False,
    mock_factory: Callable[[dict[str, Any]], T] | None = None,
    reasoning_effort: str | None = None,
    timeout_seconds: float | None = None,
    tool_description: str = "Return the executable task decomposition plan.",
    retry_limit: int | None = None,
    retry_structured_output: bool = True,
    retry_payload_builder: (
        Callable[[dict[str, Any], BaseException, int], dict[str, Any]] | None
    ) = None,
    max_output_tokens: int | None = None,
) -> tuple[T, dict[str, Any]]:
    """Run any strict JSON skill through the existing provider catalog.

    Intent recognition remains wrapped by ``run_intent_skill``. This function is
    the provider-neutral entry point for new structured skills such as task
    decomposition.
    """
    started_at = time.perf_counter()
    started_at_utc = _utc_now_iso()
    ensure_mock_allowed(force_mock=force_mock)
    if force_mock or global_mock_requested():
        if mock_factory is None:
            raise StructuredSkillConfigurationError(
                f"structured skill {output_name} has no mock implementation"
            )
        completed_at_utc = _utc_now_iso()
        return mock_factory(payload), {
            "provider": "mock",
            "model": "local-task-planner",
            "usedMock": True,
            "used_mock": True,
            "started_at": started_at_utc,
            "completed_at": completed_at_utc,
            "latency_ms": _elapsed_ms(started_at),
            "usage": _empty_usage(),
        }

    provider = provider_for_model(model)
    actual_model = api_model_name(model)
    api_key = _api_key(provider)
    if not api_key:
        raise StructuredSkillConfigurationError(
            f"{_api_key_label(provider)} is not set for structured skill {output_name}"
        )

    attempts: list[dict[str, Any]] = []
    effective_retry_limit = (
        _structured_retry_limit()
        if retry_limit is None
        else max(0, min(int(retry_limit), 3))
    )
    attempt_payload = payload
    failed_usage: dict[str, Any] = {}
    for attempt in range(1, effective_retry_limit + 2):
        try:
            result, response_meta = await _call_provider(
                attempt_payload,
                provider=provider,
                api_key=api_key,
                model=actual_model,
                instructions=instructions,
                output_name=output_name,
                output_schema=output_schema,
                parse_output=parse_output,
                reasoning_effort=reasoning_effort,
                timeout_seconds=timeout_seconds,
                tool_description=tool_description,
                max_output_tokens=max_output_tokens,
            )
            attempts.append({
                "attempt": attempt,
                "status": "succeeded",
                "response_id": response_meta.get("response_id"),
                "usage_available": response_meta.get("usage_available", True),
            })
            if failed_usage:
                response_meta = {
                    **response_meta,
                    "usage": _combine_usage(
                        failed_usage, response_meta.get("usage") or {},
                    ),
                }
            response_meta = {**response_meta, **_attempt_usage_meta(attempts)}
            completed_at_utc = _utc_now_iso()
            return result, {
                "provider": provider,
                "model": actual_model,
                "usedMock": False,
                "used_mock": False,
                "started_at": started_at_utc,
                "completed_at": completed_at_utc,
                "latency_ms": _elapsed_ms(started_at),
                "attempt_count": attempt,
                "retry_count": attempt - 1,
                "attempts": attempts,
                "max_output_tokens": max_output_tokens,
                **response_meta,
            }
        except StructuredOutputError as exc:
            attempt_usage = exc.response_meta.get("usage") or {}
            failed_usage = _combine_usage(failed_usage, attempt_usage)
            attempts.append({
                "attempt": attempt,
                "status": "failed",
                "failure_category": exc.category,
                "error": str(exc),
                "response_id": exc.response_meta.get("response_id"),
                "output_length": exc.output_length,
                "output_sha256": exc.output_sha256,
                "error_position": exc.error_position,
                "error_context_excerpt": exc.error_context_excerpt,
                "usage": attempt_usage,
                "usage_available": exc.response_meta.get("usage_available", bool(attempt_usage)),
            })
            if not retry_structured_output or attempt > effective_retry_limit:
                _attach_failure_meta(
                    exc,
                    provider=provider,
                    model=actual_model,
                    started_at=started_at,
                    started_at_utc=started_at_utc,
                    attempt=attempt,
                    attempts=attempts,
                    response_meta={
                        **exc.response_meta,
                        "usage": failed_usage,
                        **_attempt_usage_meta(attempts),
                    },
                )
                raise
            attempt_payload = (
                retry_payload_builder(payload, exc, attempt + 1)
                if retry_payload_builder is not None
                else with_structured_retry_feedback(
                    payload,
                    exc,
                    next_attempt=attempt + 1,
                )
            )
            await asyncio.sleep(_retry_backoff_seconds(attempt))
        except Exception as exc:
            protocol_meta = exc.response_meta if isinstance(exc, ProviderProtocolError) else {}
            if protocol_meta:
                failed_usage = _combine_usage(failed_usage, protocol_meta.get("usage") or {})
            attempts.append({
                "attempt": attempt,
                "status": "failed",
                "failure_category": exc.category if protocol_meta else type(exc).__name__,
                "error": str(exc),
                "usage_available": protocol_meta.get("usage_available", False),
                **({"provider_protocol": protocol_meta} if protocol_meta else {}),
            })
            if (
                (_is_transient_provider_error(provider, exc)
                 or (retry_structured_output and needs_protocol_feedback(exc)))
                and attempt <= effective_retry_limit
            ):
                if needs_protocol_feedback(exc):
                    attempt_payload = with_protocol_feedback(
                        attempt_payload, exc, next_attempt=attempt + 1,
                    )
                    attempts[-1]["retry_strategy"] = "provider_protocol_feedback"
                await asyncio.sleep(_retry_backoff_seconds(attempt))
                continue
            _attach_failure_meta(
                exc,
                provider=provider,
                model=actual_model,
                started_at=started_at,
                started_at_utc=started_at_utc,
                attempt=attempt,
                attempts=attempts,
                # A timeout has no known usage, not zero usage. Preserve the
                # billed counters already observed on earlier failed attempts.
                response_meta={**protocol_meta, "usage": failed_usage,
                               "usage_available": protocol_meta.get("usage_available", False),
                               **_attempt_usage_meta(attempts)},
            )
            raise

    raise RuntimeError("structured skill retry loop exhausted")  # pragma: no cover


async def _call_provider(
    payload: dict[str, Any],
    *,
    provider: str,
    api_key: str,
    model: str,
    instructions: str,
    output_name: str,
    output_schema: dict[str, Any],
    parse_output: Callable[[str], T],
    reasoning_effort: str | None,
    timeout_seconds: float | None,
    tool_description: str,
    max_output_tokens: int | None,
) -> tuple[T, dict[str, Any]]:
    if provider not in {
        DEEPSEEK_PROVIDER,
        MODELARTS_PROVIDER,
        BAILIAN_PROVIDER,
        VOLCENGINE_PROVIDER,
    }:
        return await call_openai_structured_skill(
            payload,
            api_key=api_key,
            model=model,
            reasoning_effort=reasoning_effort
            or os.getenv("GM_AGENT_REASONING_EFFORT", "low"),
            timeout_seconds=timeout_seconds
            or float(os.getenv("GM_AGENT_TIMEOUT_SECONDS", "30")),
            instructions=instructions,
            output_name=output_name,
            output_schema=output_schema,
            parse_output=parse_output,
            max_output_tokens=max_output_tokens,
        )

    base_url: str
    provider_label: str
    request_overrides: dict[str, Any]
    structured_output_mode = "json_schema"
    strict_tool_schema = False
    if provider == DEEPSEEK_PROVIDER:
        base_url = _strict_inference_base_url(
            os.getenv("DEEPSEEK_BASE_URL", DEFAULT_DEEPSEEK_BASE_URL)
        )
        provider_label = "DeepSeek"
        request_overrides = deepseek_request_overrides()
        structured_output_mode = "named_tool"
        strict_tool_schema = True
        default_timeout = float(os.getenv("DEEPSEEK_TIMEOUT_SECONDS", "90"))
    elif provider == MODELARTS_PROVIDER:
        base_url = os.getenv("MODELARTS_BASE_URL", DEFAULT_MODELARTS_BASE_URL)
        provider_label = "ModelArts"
        request_overrides = _modelarts_request_overrides(model)
        structured_output_mode = "named_tool"
        default_timeout = float(os.getenv("MODELARTS_TIMEOUT_SECONDS", "90"))
    elif provider == VOLCENGINE_PROVIDER:
        base_url = os.getenv(
            "VOLCENGINE_ARK_BASE_URL",
            DEFAULT_VOLCENGINE_BASE_URL,
        )
        provider_label = "Volcengine Ark"
        request_overrides = volcengine_request_overrides()
        structured_output_mode = "named_tool"
        # Ark supports the OpenAI-compatible strict function flag. V6 used to
        # omit it in the generic structured-skill path even though the legacy
        # provider adapter enabled it, leaving deep enum constraints advisory.
        strict_tool_schema = True
        default_timeout = float(
            os.getenv("VOLCENGINE_ARK_TIMEOUT_SECONDS", "90")
        )
    else:
        base_url = os.getenv("BAILIAN_BASE_URL", DEFAULT_BAILIAN_BASE_URL)
        provider_label = "Bailian"
        request_overrides = {}
        if model.startswith(("glm-", "qwen", "deepseek-v4")):
            request_overrides["enable_thinking"] = False
        if model.startswith("glm-"):
            request_overrides["reasoning_effort"] = reasoning_effort or "none"
        default_timeout = float(os.getenv("BAILIAN_TIMEOUT_SECONDS", "60"))

    if provider == MODELARTS_PROVIDER:
        await _wait_for_modelarts_rate_slot()
    return await call_openai_compatible_structured_skill(
        payload,
        api_key=api_key,
        base_url=base_url,
        model=model,
        provider_label=provider_label,
        timeout_seconds=timeout_seconds or default_timeout,
        instructions=instructions,
        output_name=output_name,
        output_schema=output_schema,
        tool_name=f"emit_{output_name}",
        tool_description=tool_description,
        parse_output=parse_output,
        request_overrides=request_overrides,
        structured_output_mode=structured_output_mode,
        strict_tool_schema=strict_tool_schema,
        max_output_tokens=max_output_tokens,
    )


def _api_key(provider: str) -> str | None:
    if provider == DEEPSEEK_PROVIDER:
        return os.getenv("DEEPSEEK_API_KEY")
    if provider == MODELARTS_PROVIDER:
        return os.getenv("MODELARTS_API_KEY") or os.getenv("HUAWEI_MODELARTS_API_KEY")
    if provider == BAILIAN_PROVIDER:
        return os.getenv("DASHSCOPE_API_KEY") or os.getenv("BAILIAN_API_KEY")
    if provider == VOLCENGINE_PROVIDER:
        return os.getenv("VOLCENGINE_ARK_API_KEY") or os.getenv("ARK_API_KEY")
    return os.getenv("OPENAI_API_KEY")


def _api_key_label(provider: str) -> str:
    return {
        DEEPSEEK_PROVIDER: "DEEPSEEK_API_KEY",
        MODELARTS_PROVIDER: "MODELARTS_API_KEY",
        BAILIAN_PROVIDER: "DASHSCOPE_API_KEY",
        VOLCENGINE_PROVIDER: "VOLCENGINE_ARK_API_KEY",
    }.get(provider, "OPENAI_API_KEY")


def _structured_retry_limit() -> int:
    try:
        value = int(os.getenv("GM_STRUCTURED_SKILL_RETRIES", "1"))
    except ValueError:
        value = 1
    return max(0, min(value, 3))


def _attempt_usage_meta(attempts: list[dict[str, Any]]) -> dict[str, Any]:
    unknown = [row["attempt"] for row in attempts if not row.get("usage_available", False)]
    return {
        **protocol_attempt_meta(attempts),
        "usage_complete": not unknown,
        "usage_unknown_attempts": unknown,
    }


def _combine_usage(
    left: dict[str, Any],
    right: dict[str, Any],
) -> dict[str, Any]:
    keys = (
        "input_tokens", "output_tokens", "total_tokens", "cache_read_tokens",
        "cache_write_tokens", "cache_miss_tokens",
    )
    combined = {
        key: int(left.get(key) or 0) + int(right.get(key) or 0)
        for key in keys
    }
    combined["cache_hit_ratio"] = (
        round(combined["cache_read_tokens"] / combined["input_tokens"], 6)
        if combined["input_tokens"] else 0.0
    )
    return combined


def _retry_backoff_seconds(attempt: int) -> float:
    try:
        base = float(os.getenv("GM_STRUCTURED_SKILL_RETRY_BACKOFF_SECONDS", "0.25"))
    except ValueError:
        base = 0.25
    return max(0.0, min(base * (2 ** max(0, attempt - 1)), 4.0))


def _is_transient_provider_error(provider: str, exc: BaseException) -> bool:
    if isinstance(exc, ProviderProtocolError):
        return exc.category != "provider_refusal" and not needs_protocol_feedback(exc)
    if provider == MODELARTS_PROVIDER and _is_modelarts_transient_error(exc):
        return True
    if isinstance(exc, (httpx.TransportError, httpx.TimeoutException, TimeoutError)):
        return True
    text = str(exc).casefold()
    return any(marker in text for marker in (
        "connection reset",
        "server disconnected",
        "temporarily unavailable",
        "timed out",
        "timeout",
    ))


def _attach_failure_meta(
    exc: BaseException,
    *,
    provider: str,
    model: str,
    started_at: float,
    started_at_utc: str,
    attempt: int,
    attempts: list[dict[str, Any]],
    response_meta: dict[str, Any],
) -> None:
    error_code = str(getattr(exc, "error_code", "") or "").strip() or None
    http_status = getattr(exc, "status_code", None)
    error_text = str(exc).casefold()
    volcengine_limit = (
        provider == VOLCENGINE_PROVIDER
        and (
            error_code == VOLCENGINE_LIMIT_ERROR_CODE
            or VOLCENGINE_LIMIT_ERROR_CODE.casefold() in error_text
        )
    )
    balance_exhausted = http_status == 402 or any(
        marker in error_text
        for marker in (
            "insufficient balance", "insufficient credit",
            "accountoverdueerror", "overdue balance",
        )
    )
    quota_blocked = volcengine_limit or balance_exhausted
    meta = {
        "provider": provider,
        "model": model,
        "usedMock": False,
        "used_mock": False,
        "started_at": started_at_utc,
        "completed_at": _utc_now_iso(),
        "latency_ms": _elapsed_ms(started_at),
        "attempt_count": attempt,
        "retry_count": max(0, attempt - 1),
        "attempts": list(attempts),
        "llm_called": True,
        "failure_category": (
            "account_inference_limit"
            if volcengine_limit
            else "account_balance_exhausted"
            if balance_exhausted
            else type(exc).__name__
        ),
        "provider_response_received": http_status is not None,
        "http_status": http_status,
        "error_code": error_code,
        "quota_blocked": quota_blocked,
        "operator_action_required": quota_blocked,
        "operator_action": (
            "Open Ark Model Activation, then raise or close the model's "
            "Safety Experience Mode inference limit."
            if volcengine_limit
            else "Recharge the provider API account before retrying."
            if balance_exhausted
            else None
        ),
        **response_meta,
    }
    if not isinstance(meta.get("usage"), dict):
        meta["usage"] = _empty_usage()
    try:
        setattr(exc, "planner_meta", meta)
    except (AttributeError, TypeError):
        return


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
