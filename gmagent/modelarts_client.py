from __future__ import annotations

import asyncio
import os
import threading
import time
from typing import Any

from .mock_skill import mock_intent_skill
from .openai_client import _empty_usage, _elapsed_ms
from .openai_compatible_chat import call_openai_compatible_intent_skill
from .runtime_policy import fallback_to_mock_enabled, resolve_mock_reason
from .schema import IntentResult


DEFAULT_MODELARTS_BASE_URL = "https://api.modelarts-maas.com/v2"
_MODELARTS_RATE_GUARD = threading.Lock()
_MODELARTS_LAST_REQUEST_AT = 0.0


async def run_modelarts_intent_skill(
    payload: dict[str, Any],
    *,
    force_mock: bool = False,
    model: str = "deepseek-v4-pro",
    reasoning_effort: str | None = None,
    timeout_seconds: float | None = None,
) -> tuple[IntentResult, dict[str, Any]]:
    del reasoning_effort  # ModelArts V2 uses thinking.type instead.
    started_at = time.perf_counter()
    api_key = os.getenv("MODELARTS_API_KEY") or os.getenv("HUAWEI_MODELARTS_API_KEY")
    mock_reason = resolve_mock_reason(
        force_mock=force_mock,
        api_key=api_key,
        credential_name="MODELARTS_API_KEY/HUAWEI_MODELARTS_API_KEY",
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

    try:
        result, response_meta, rate_limit_retries = await _call_modelarts_with_rate_limit(
            payload,
            api_key=api_key,
            model=model,
            timeout_seconds=(
                timeout_seconds
                or float(os.getenv("MODELARTS_TIMEOUT_SECONDS", "90"))
            ),
        )
        return result, {
            "provider": "modelarts",
            "model": model,
            "usedMock": False,
            "used_mock": False,
            "latency_ms": _elapsed_ms(started_at),
            "rate_limit_retries": rate_limit_retries,
            **response_meta,
            "retry_count": int(response_meta.get("retry_count") or 0)
            + rate_limit_retries,
        }
    except Exception as exc:
        if fallback_to_mock_enabled():
            result = mock_intent_skill(payload)
            return result, {
                "provider": "mock",
                "model": "local-heuristic",
                "usedMock": True,
                "used_mock": True,
                "fallbackFrom": "modelarts",
                "fallback_from": "modelarts",
                "error": str(exc),
                "latency_ms": _elapsed_ms(started_at),
                "usage": _empty_usage(),
            }
        raise


async def _call_modelarts_with_rate_limit(
    payload: dict[str, Any],
    *,
    api_key: str,
    model: str,
    timeout_seconds: float,
) -> tuple[IntentResult, dict[str, Any], int]:
    retry_limit = max(
        0,
        min(
            int(os.getenv("MODELARTS_RATE_LIMIT_RETRIES", "2") or "2"),
            5,
        ),
    )
    retry_delay = max(
        0.0,
        float(os.getenv("MODELARTS_RATE_LIMIT_RETRY_SECONDS", "1.25") or "1.25"),
    )
    retries = 0
    while True:
        await _wait_for_modelarts_rate_slot()
        try:
            result, response_meta = await call_openai_compatible_intent_skill(
                payload,
                api_key=api_key,
                base_url=os.getenv(
                    "MODELARTS_BASE_URL", DEFAULT_MODELARTS_BASE_URL
                ),
                model=model,
                provider_label="ModelArts",
                timeout_seconds=timeout_seconds,
                request_overrides=_modelarts_request_overrides(model),
                structured_output_mode="named_tool",
            )
            return result, response_meta, retries
        except Exception as exc:
            if retries >= retry_limit or not _is_modelarts_rate_limit_error(exc):
                raise
            retries += 1
            if retry_delay:
                await asyncio.sleep(retry_delay * retries)


async def _wait_for_modelarts_rate_slot() -> None:
    global _MODELARTS_LAST_REQUEST_AT
    interval = max(
        0.0,
        float(
            os.getenv("MODELARTS_MIN_REQUEST_INTERVAL_SECONDS", "1.1")
            or "1.1"
        ),
    )
    while True:
        with _MODELARTS_RATE_GUARD:
            now = time.monotonic()
            remaining = interval - (now - _MODELARTS_LAST_REQUEST_AT)
            if remaining <= 0:
                _MODELARTS_LAST_REQUEST_AT = now
                return
        await asyncio.sleep(remaining)


def _is_modelarts_rate_limit_error(exc: BaseException) -> bool:
    text = str(exc).casefold()
    return bool(
        "modelarts api 429" in text
        or "modelarts.81101" in text
        or "too many requests" in text
    )


def _modelarts_request_overrides(model: str) -> dict[str, Any]:
    normalized = model.lower()
    if normalized.startswith(("deepseek-v4", "deepseek-v3.", "glm-")):
        return {"thinking": {"type": "disabled"}}
    return {}
