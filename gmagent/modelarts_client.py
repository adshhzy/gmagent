from __future__ import annotations

import os
import time
from typing import Any

from .mock_skill import mock_intent_skill
from .openai_client import _empty_usage, _elapsed_ms
from .openai_compatible_chat import call_openai_compatible_intent_skill
from .schema import IntentResult


DEFAULT_MODELARTS_BASE_URL = "https://api.modelarts-maas.com/v2"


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
    if force_mock or os.getenv("GM_AGENT_MOCK_LLM") == "1" or not api_key:
        reason = "forced mock" if force_mock else "MODELARTS_API_KEY is not set"
        result = mock_intent_skill(payload)
        return result, {
            "provider": "mock",
            "model": "local-heuristic",
            "usedMock": True,
            "used_mock": True,
            "reason": reason,
            "latency_ms": _elapsed_ms(started_at),
            "usage": _empty_usage(),
        }

    try:
        result, response_meta = await call_openai_compatible_intent_skill(
            payload,
            api_key=api_key,
            base_url=os.getenv(
                "MODELARTS_BASE_URL", DEFAULT_MODELARTS_BASE_URL
            ),
            model=model,
            provider_label="ModelArts",
            timeout_seconds=timeout_seconds
            or float(os.getenv("MODELARTS_TIMEOUT_SECONDS", "90")),
            request_overrides=_modelarts_request_overrides(model),
            structured_output_mode="named_tool",
        )
        return result, {
            "provider": "modelarts",
            "model": model,
            "usedMock": False,
            "used_mock": False,
            "latency_ms": _elapsed_ms(started_at),
            **response_meta,
        }
    except Exception as exc:
        if os.getenv("GM_AGENT_FALLBACK_TO_MOCK", "1") != "0":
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


def _modelarts_request_overrides(model: str) -> dict[str, Any]:
    normalized = model.lower()
    if normalized.startswith(("deepseek-v4", "deepseek-v3.", "glm-")):
        return {"thinking": {"type": "disabled"}}
    return {}
