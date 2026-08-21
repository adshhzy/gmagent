from __future__ import annotations

from typing import Any

from .bailian_client import run_bailian_intent_skill
from .deepseek_client import run_deepseek_intent_skill
from .model_catalog import (
    BAILIAN_PROVIDER,
    DEEPSEEK_PROVIDER,
    MODELARTS_PROVIDER,
    VOLCENGINE_PROVIDER,
    api_model_name,
    provider_for_model,
)
from .modelarts_client import run_modelarts_intent_skill
from .openai_client import run_intent_skill as run_openai_intent_skill
from .schema import IntentResult
from .volcengine_client import run_volcengine_intent_skill


async def run_intent_skill(
    payload: dict[str, Any],
    *,
    force_mock: bool = False,
    model: str,
    reasoning_effort: str | None = None,
    timeout_seconds: float | None = None,
) -> tuple[IntentResult, dict[str, Any]]:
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
    if provider == VOLCENGINE_PROVIDER:
        return await run_volcengine_intent_skill(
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
