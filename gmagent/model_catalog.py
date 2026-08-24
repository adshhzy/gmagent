from __future__ import annotations

from typing import Any

from .llm_config import load_llm_config
from .openai_client import DEFAULT_AVAILABLE_MODELS as OPENAI_MODELS


MODELARTS_PROVIDER = "modelarts"
BAILIAN_PROVIDER = "bailian"
DEEPSEEK_PROVIDER = "deepseek"
OPENAI_PROVIDER = "openai"
GENERIC_PROVIDER = "generic"
MODELARTS_MODEL_PREFIX = f"{MODELARTS_PROVIDER}:"
DEEPSEEK_MODEL_PREFIX = f"{DEEPSEEK_PROVIDER}:"
BAILIAN_MODEL_PREFIX = f"{BAILIAN_PROVIDER}:"
OPENAI_MODEL_PREFIX = f"{OPENAI_PROVIDER}:"
DEFAULT_GM_MODEL = f"{DEEPSEEK_MODEL_PREFIX}deepseek-v4-flash"

# Queried from https://api.deepseek.com/models for the configured official key.
DEEPSEEK_DISCOVERED_MODEL_COUNT = 2
DEEPSEEK_MODELS = [
    "deepseek-v4-pro",
    "deepseek-v4-flash",
]
DEEPSEEK_VERIFIED_ACCESSIBLE_MODELS = set(DEEPSEEK_MODELS)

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
    "deepseek-v4-flash",
    "deepseek-v4-pro",
    "qwen3.6-flash-2026-04-16",
    "qwen3.6-35b-a3b",
    "qwen3.5-plus-2026-04-20",
]
BAILIAN_VERIFIED_ACCESSIBLE_MODELS = {"glm-5.1", "glm-5.2"}


def provider_for_model(model: str) -> str:
    generic = load_llm_config()
    if generic is not None and any(target.model == model for target in generic.targets):
        return GENERIC_PROVIDER
    if model.startswith(DEEPSEEK_MODEL_PREFIX):
        return DEEPSEEK_PROVIDER
    if model.startswith(MODELARTS_MODEL_PREFIX):
        return MODELARTS_PROVIDER
    if model.startswith(BAILIAN_MODEL_PREFIX):
        return BAILIAN_PROVIDER
    if model.startswith(OPENAI_MODEL_PREFIX):
        return OPENAI_PROVIDER
    return BAILIAN_PROVIDER if model in BAILIAN_MODELS else OPENAI_PROVIDER


def api_model_name(model: str) -> str:
    for prefix in (
        DEEPSEEK_MODEL_PREFIX,
        MODELARTS_MODEL_PREFIX,
        BAILIAN_MODEL_PREFIX,
        OPENAI_MODEL_PREFIX,
    ):
        if model.startswith(prefix):
            return model[len(prefix) :]
    return model


def is_model_accessible(model: str) -> bool:
    provider = provider_for_model(model)
    if provider == GENERIC_PROVIDER:
        return True
    if provider == DEEPSEEK_PROVIDER:
        return api_model_name(model) in DEEPSEEK_VERIFIED_ACCESSIBLE_MODELS
    if provider == MODELARTS_PROVIDER:
        return api_model_name(model) in MODELARTS_VERIFIED_ACCESSIBLE_MODELS
    if provider == BAILIAN_PROVIDER:
        return api_model_name(model) in BAILIAN_VERIFIED_ACCESSIBLE_MODELS
    return True


def default_available_models(configured_openai_models: list[str] | None = None) -> list[str]:
    generic = load_llm_config()
    generic_models = [target.model for target in generic.targets] if generic else []
    if generic is not None:
        return _unique(generic_models)
    deepseek_models = [f"{DEEPSEEK_MODEL_PREFIX}{model}" for model in DEEPSEEK_MODELS]
    modelarts_models = [f"{MODELARTS_MODEL_PREFIX}{model}" for model in MODELARTS_MODELS]
    return _unique([
        *deepseek_models,
        *modelarts_models,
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
            "access_status": (
                "verified" if is_model_accessible(model) else "model_access_denied"
            ),
        }
        for model in models
    ]


def _unique(values: list[str]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for value in values:
        normalized = str(value or "").strip()
        if normalized and normalized not in seen:
            result.append(normalized)
            seen.add(normalized)
    return result
