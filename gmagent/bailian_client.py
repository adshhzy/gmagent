from __future__ import annotations

import os
import time
from typing import Any

from .mock_skill import mock_intent_skill
from .openai_compatible_chat import (
    call_openai_compatible_intent_skill,
    extract_chat_output_text as _extract_chat_output_text,
)
from .openai_client import _empty_usage, _elapsed_ms
from .runtime_policy import fallback_to_mock_enabled, resolve_mock_reason
from .schema import IntentResult


DEFAULT_BAILIAN_BASE_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1"


async def run_bailian_intent_skill(
    payload: dict[str, Any],
    *,
    force_mock: bool = False,
    model: str = "glm-5.1",
    reasoning_effort: str | None = None,
    timeout_seconds: float | None = None,
) -> tuple[IntentResult, dict[str, Any]]:
    started_at = time.perf_counter()
    api_key = os.getenv("DASHSCOPE_API_KEY") or os.getenv("BAILIAN_API_KEY")
    mock_reason = resolve_mock_reason(
        force_mock=force_mock,
        api_key=api_key,
        credential_name="DASHSCOPE_API_KEY/BAILIAN_API_KEY",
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
        result, response_meta = await _call_bailian_chat_completions(
            payload,
            api_key=api_key,
            model=model,
            reasoning_effort=reasoning_effort or "none",
            timeout_seconds=timeout_seconds
            or float(os.getenv("BAILIAN_TIMEOUT_SECONDS", "60")),
        )
        return result, {
            "provider": "bailian",
            "model": model,
            "usedMock": False,
            "used_mock": False,
            "latency_ms": _elapsed_ms(started_at),
            **response_meta,
        }
    except Exception as exc:
        if fallback_to_mock_enabled():
            result = mock_intent_skill(payload)
            return result, {
                "provider": "mock",
                "model": "local-heuristic",
                "usedMock": True,
                "used_mock": True,
                "fallbackFrom": "bailian",
                "fallback_from": "bailian",
                "error": str(exc),
                "latency_ms": _elapsed_ms(started_at),
                "usage": _empty_usage(),
            }
        raise


async def _call_bailian_chat_completions(
    payload: dict[str, Any],
    *,
    api_key: str,
    model: str,
    reasoning_effort: str,
    timeout_seconds: float,
) -> tuple[IntentResult, dict[str, Any]]:
    request_overrides: dict[str, Any] = {}
    if model.startswith(("glm-", "qwen", "deepseek-v4")):
        # Bailian documents structured output for these hybrid models in non-thinking mode.
        request_overrides["enable_thinking"] = False
    if model.startswith("glm-"):
        request_overrides["reasoning_effort"] = reasoning_effort

    base_url = os.getenv("BAILIAN_BASE_URL", DEFAULT_BAILIAN_BASE_URL).rstrip("/")
    return await call_openai_compatible_intent_skill(
        payload,
        api_key=api_key,
        base_url=base_url,
        model=model,
        provider_label="Bailian",
        timeout_seconds=timeout_seconds,
        request_overrides=request_overrides,
    )
