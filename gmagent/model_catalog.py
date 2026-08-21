from __future__ import annotations

import os
from typing import Any

from .openai_client import DEFAULT_AVAILABLE_MODELS as OPENAI_MODELS


MODELARTS_PROVIDER = "modelarts"
BAILIAN_PROVIDER = "bailian"
DEEPSEEK_PROVIDER = "deepseek"
VOLCENGINE_PROVIDER = "volcengine"
OPENAI_PROVIDER = "openai"
MODELARTS_MODEL_PREFIX = f"{MODELARTS_PROVIDER}:"
DEEPSEEK_MODEL_PREFIX = f"{DEEPSEEK_PROVIDER}:"
BAILIAN_MODEL_PREFIX = f"{BAILIAN_PROVIDER}:"
VOLCENGINE_MODEL_PREFIX = f"{VOLCENGINE_PROVIDER}:"
OPENAI_MODEL_PREFIX = f"{OPENAI_PROVIDER}:"
DEFAULT_GM_MODEL = f"{DEEPSEEK_MODEL_PREFIX}deepseek-v4-flash"

# Queried from https://api.deepseek.com/models for the configured official key.
DEEPSEEK_DISCOVERED_MODEL_COUNT = 2
DEEPSEEK_MODELS = [
    "deepseek-v4-pro",
    "deepseek-v4-flash",
]
DEEPSEEK_VERIFIED_ACCESSIBLE_MODELS = set(DEEPSEEK_MODELS)

# Volcengine Ark endpoint verified with the configured Beijing API key.
VOLCENGINE_DISCOVERED_MODEL_COUNT = 1
VOLCENGINE_MODELS = [
    "deepseek-v4-flash-ga-260731",
]
VOLCENGINE_VERIFIED_ACCESSIBLE_MODELS = set(VOLCENGINE_MODELS)


def configured_volcengine_models() -> list[str]:
    """Return Ark Model IDs/Endpoint IDs explicitly enabled for this process.

    Ark's paid and free-trial traffic use the same inference API.  The control
    plane decides whether a model consumes trial quota or postpaid tokens, so
    the runtime only needs an account-enabled Model ID or Endpoint ID.  Keep
    the last live-probed model as a default and allow operators to add or
    replace account-specific identifiers without changing source code.
    """

    configured: list[str] = []
    for value in os.getenv("VOLCENGINE_ARK_MODELS", "").split(","):
        normalized = _volcengine_api_model_name(value, allow_unprefixed=True)
        if normalized:
            configured.append(normalized)

    selected = _volcengine_api_model_name(os.getenv("GM_AGENT_MODEL", ""))
    if selected:
        configured.append(selected)

    for value in os.getenv("GM_AGENT_AVAILABLE_MODELS", "").split(","):
        normalized = _volcengine_api_model_name(value)
        if normalized:
            configured.append(normalized)

    return _unique([*VOLCENGINE_MODELS, *configured])


def _volcengine_api_model_name(
    value: str,
    *,
    allow_unprefixed: bool = False,
) -> str:
    normalized = str(value or "").strip()
    if not normalized:
        return ""
    if normalized.startswith(VOLCENGINE_MODEL_PREFIX):
        return normalized[len(VOLCENGINE_MODEL_PREFIX) :].strip()
    # Dedicated Ark configuration accepts raw Model IDs and Endpoint IDs.
    if allow_unprefixed:
        return normalized
    return ""

# Queried from https://api.modelarts-maas.com/v2/models for the configured key.
MODELARTS_DISCOVERED_MODEL_COUNT = 15

# Ten recent text-generation models that passed a real inference probe.
MODELARTS_MODELS = [
    "deepseek-v4-pro",
    "deepseek-v4-flash",
    "glm-5.1",
    "kimi-k2.6",
    "glm-5",
    "deepseek-v3.2",
    "deepseek-v3.1-terminus",
    "qwen3-235b-a22b",
    "qwen3-30b-a3b",
    "longcat-flash-chat",
]
MODELARTS_VERIFIED_ACCESSIBLE_MODELS = set(MODELARTS_MODELS)

# Queried from the Bailian deployable-model API for the configured Beijing account.
BAILIAN_DISCOVERED_MODEL_COUNT = 60

# Ten recent text-generation models selected from that account's 60-model catalog.
# GLM-5.1 is intentionally first because it is the default model for this workload.
BAILIAN_MODELS = [
    "glm-5.1",
    "glm-5.2",
    "qwen3.7-plus-2026-05-26",
    "kimi-k2.6",
    "qwen3.7-max-2026-05-20",
    "deepseek-v4-flash-0731",
    "deepseek-v4-pro",
    "qwen3.6-flash-2026-04-16",
    "qwen3.6-35b-a3b",
    "qwen3.5-plus-2026-04-20",
]
BAILIAN_VERIFIED_ACCESSIBLE_MODELS = {
    "glm-5.1",
    "glm-5.2",
    "deepseek-v4-flash-0731",
}


def provider_for_model(model: str) -> str:
    if model.startswith(DEEPSEEK_MODEL_PREFIX):
        return DEEPSEEK_PROVIDER
    if model.startswith(MODELARTS_MODEL_PREFIX):
        return MODELARTS_PROVIDER
    if model.startswith(BAILIAN_MODEL_PREFIX):
        return BAILIAN_PROVIDER
    if model.startswith(VOLCENGINE_MODEL_PREFIX):
        return VOLCENGINE_PROVIDER
    if model.startswith(OPENAI_MODEL_PREFIX):
        return OPENAI_PROVIDER
    return BAILIAN_PROVIDER if model in BAILIAN_MODELS else OPENAI_PROVIDER


def api_model_name(model: str) -> str:
    for prefix in (
        DEEPSEEK_MODEL_PREFIX,
        MODELARTS_MODEL_PREFIX,
        BAILIAN_MODEL_PREFIX,
        VOLCENGINE_MODEL_PREFIX,
        OPENAI_MODEL_PREFIX,
    ):
        if model.startswith(prefix):
            return model[len(prefix) :]
    return model


def is_model_accessible(model: str) -> bool:
    provider = provider_for_model(model)
    if provider == DEEPSEEK_PROVIDER:
        return api_model_name(model) in DEEPSEEK_VERIFIED_ACCESSIBLE_MODELS
    if provider == MODELARTS_PROVIDER:
        return api_model_name(model) in MODELARTS_VERIFIED_ACCESSIBLE_MODELS
    if provider == BAILIAN_PROVIDER:
        return api_model_name(model) in BAILIAN_VERIFIED_ACCESSIBLE_MODELS
    if provider == VOLCENGINE_PROVIDER:
        return api_model_name(model) in set(configured_volcengine_models())
    return True


def default_available_models(configured_openai_models: list[str] | None = None) -> list[str]:
    deepseek_models = [f"{DEEPSEEK_MODEL_PREFIX}{model}" for model in DEEPSEEK_MODELS]
    modelarts_models = [f"{MODELARTS_MODEL_PREFIX}{model}" for model in MODELARTS_MODELS]
    volcengine_models = [
        f"{VOLCENGINE_MODEL_PREFIX}{model}"
        for model in configured_volcengine_models()
    ]
    return _unique([
        *deepseek_models,
        *modelarts_models,
        *volcengine_models,
        *(configured_openai_models or OPENAI_MODELS),
        *BAILIAN_MODELS,
    ])


def build_model_options(models: list[str]) -> list[dict[str, Any]]:
    return [
        {
            "id": model,
            "label": api_model_name(model),
            "api_model": api_model_name(model),
            "provider": provider_for_model(model),
            "is_default": model == DEFAULT_GM_MODEL,
            "accessible": is_model_accessible(model),
            "access_status": _model_access_status(model),
        }
        for model in models
    ]


def _model_access_status(model: str) -> str:
    if not is_model_accessible(model):
        return "model_access_denied"
    if (
        provider_for_model(model) == VOLCENGINE_PROVIDER
        and api_model_name(model) not in VOLCENGINE_VERIFIED_ACCESSIBLE_MODELS
    ):
        return "configured_unverified"
    return "verified"


def _unique(values: list[str]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for value in values:
        normalized = str(value or "").strip()
        if normalized and normalized not in seen:
            result.append(normalized)
            seen.add(normalized)
    return result
