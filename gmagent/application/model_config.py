from __future__ import annotations

"""Environment-backed model selection and public configuration view."""

import copy
import os
from typing import Any

from ..model_catalog import (
    DEFAULT_GM_MODEL,
    api_model_name,
    build_model_options,
    configured_volcengine_models,
    default_available_models,
    provider_for_model,
)


def load_available_models() -> list[str]:
    configured = [
        item.strip()
        for item in os.getenv("GM_AGENT_AVAILABLE_MODELS", "").split(",")
        if item.strip()
    ]
    return default_available_models(configured or None)


def initial_model(models: list[str]) -> str:
    selected = os.getenv("GM_AGENT_MODEL", DEFAULT_GM_MODEL).strip()
    selected = selected or DEFAULT_GM_MODEL
    if selected not in models:
        models.insert(0, selected)
    return selected


def load_formation_policy() -> str:
    value = os.getenv("GM_AGENT_TASK_FORMATION_POLICY", "assisted").strip().lower()
    return value if value in {"manual", "assisted", "auto_authorized"} else "assisted"


def model_config_view(
    *,
    selected_model: str,
    available_models: list[str],
    formation_policy: str,
) -> dict[str, Any]:
    provider = provider_for_model(selected_model)
    options = build_model_options(available_models)
    return {
        "pipeline_version": "6.5",
        "pipelineVersion": "6.5",
        "current_model": selected_model,
        "currentModel": selected_model,
        "current_model_name": api_model_name(selected_model),
        "currentModelName": api_model_name(selected_model),
        "current_provider": provider,
        "currentProvider": provider,
        "default_model": DEFAULT_GM_MODEL,
        "defaultModel": DEFAULT_GM_MODEL,
        "available_models": available_models,
        "availableModels": available_models,
        "model_options": options,
        "modelOptions": options,
        "api_key_configured": provider_configured(provider),
        "apiKeyConfigured": provider_configured(provider),
        "task_formation_policy": formation_policy,
        "taskFormationPolicy": formation_policy,
        "volcengineConfiguredModels": configured_volcengine_models(),
    }


def provider_configured(provider: str) -> bool:
    variables = {
        "deepseek": ("DEEPSEEK_API_KEY",),
        "modelarts": ("MODELARTS_API_KEY", "HUAWEI_MODELARTS_API_KEY"),
        "bailian": ("DASHSCOPE_API_KEY", "BAILIAN_API_KEY"),
        "volcengine": ("VOLCENGINE_ARK_API_KEY", "ARK_API_KEY"),
        "openai": ("OPENAI_API_KEY",),
    }
    return any(os.getenv(name) for name in variables.get(provider, ()))


def failure_meta(exc: BaseException, model: str) -> dict[str, Any]:
    attached = getattr(exc, "planner_meta", None)
    return {
        **(copy.deepcopy(attached) if isinstance(attached, dict) else {}),
        "provider": provider_for_model(model),
        "model": api_model_name(model),
        "semantic_contract_version": "6.5",
        "pipeline": "semantic_observation_plus_action_decision_v65",
        "failure_category": getattr(exc, "category", "provider_failure"),
        "error": str(exc),
        "used_mock": False,
    }


__all__ = [
    "failure_meta",
    "initial_model",
    "load_available_models",
    "load_formation_policy",
    "model_config_view",
    "provider_configured",
]
