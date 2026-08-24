from __future__ import annotations

import os
import time
from typing import Any

from .bailian_client import run_bailian_intent_skill
from .deepseek_client import run_deepseek_intent_skill
from .generic_llm import run_generic_intent_skill
from .llm_config import current_llm_target, resolve_configured_target
from .mock_skill import mock_intent_skill
from .model_catalog import (
    BAILIAN_PROVIDER,
    DEEPSEEK_PROVIDER,
    MODELARTS_PROVIDER,
    api_model_name,
    provider_for_model,
)
from .modelarts_client import run_modelarts_intent_skill
from .openai_client import run_intent_skill as run_openai_intent_skill
from .openai_client import _elapsed_ms, _empty_usage
from .runtime_policy import ensure_mock_allowed, global_mock_requested
from .schema import IntentResult


async def run_intent_skill(
    payload: dict[str, Any],
    *,
    force_mock: bool = False,
    model: str,
    reasoning_effort: str | None = None,
    timeout_seconds: float | None = None,
) -> tuple[IntentResult, dict[str, Any]]:
    generic_target = current_llm_target() or resolve_configured_target(model)
    if generic_target is not None:
        ensure_mock_allowed(force_mock=force_mock)
        if force_mock or global_mock_requested():
            started_at = time.perf_counter()
            return mock_intent_skill(payload), {
                "provider": "mock",
                "model": "local-heuristic",
                "usedMock": True,
                "used_mock": True,
                "reason": "explicit_mock",
                "latency_ms": _elapsed_ms(started_at),
                "usage": _empty_usage(),
            }
        timeout = timeout_seconds or float(
            os.getenv(
                "GM_AGENT_LLM_REQUEST_TIMEOUT_SECONDS",
                os.getenv(
                    "GM_AGENT_LLM_ATTEMPT_TIMEOUT_SECONDS",
                    os.getenv("GM_AGENT_MODEL_ATTEMPT_TIMEOUT_SECONDS", "90"),
                ),
            )
        )
        return await run_generic_intent_skill(
            payload,
            target=generic_target,
            timeout_seconds=timeout,
        )

    provider = provider_for_model(model)
    actual_model = api_model_name(model)
    if provider == DEEPSEEK_PROVIDER:
        return await run_deepseek_intent_skill(
            payload,
            force_mock=force_mock,
            model=actual_model,
            reasoning_effort=reasoning_effort,
            timeout_seconds=timeout_seconds,
        )
    if provider == MODELARTS_PROVIDER:
        return await run_modelarts_intent_skill(
            payload,
            force_mock=force_mock,
            model=actual_model,
            reasoning_effort=reasoning_effort,
            timeout_seconds=timeout_seconds,
        )
    if provider == BAILIAN_PROVIDER:
        return await run_bailian_intent_skill(
            payload,
            force_mock=force_mock,
            model=actual_model,
            reasoning_effort=reasoning_effort,
            timeout_seconds=timeout_seconds,
        )
    return await run_openai_intent_skill(
        payload,
        force_mock=force_mock,
        model=actual_model,
        reasoning_effort=reasoning_effort,
        timeout_seconds=timeout_seconds,
    )
