from __future__ import annotations

import json

import httpx
import pytest

from gmagent import generic_llm, openai_compatible_chat, structured_llm
from gmagent.engine import GMAgentEngine
from gmagent.generic_llm import clear_protocol_cache, run_generic_intent_skill
from gmagent.llm_config import LLMConfigurationError, LLMTarget, load_llm_config
from gmagent.model_failover import ModelFailoverController, ModelFailoverExhausted
from gmagent.openai_compatible_chat import (
    OpenAICompatibleResponseError,
    StructuredOutputError,
    call_openai_compatible_structured_skill,
)
from gmagent.structured_llm import run_structured_skill
from gmagent.task_decomposition_schema import TASK_PLAN_OUTPUT_SCHEMA
from gmagent.task_decomposition_skill import mock_task_plan, parse_task_plan_output

GENERIC_ENV_NAMES = (
    "GM_AGENT_PRIMARY_LLM_BASE_URL",
    "GM_AGENT_PRIMARY_LLM_API_KEY",
    "GM_AGENT_PRIMARY_LLM_MODEL",
    "GM_AGENT_PRIMARY_LLM_TLS_VERIFY",
    "GM_AGENT_FALLBACK_LLM_BASE_URL",
    "GM_AGENT_FALLBACK_LLM_API_KEY",
    "GM_AGENT_FALLBACK_LLM_MODEL",
    "GM_AGENT_FALLBACK_LLM_TLS_VERIFY",
)


def _clear_generic_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in GENERIC_ENV_NAMES:
        monkeypatch.delenv(name, raising=False)


def _set_same_target_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GM_AGENT_PRIMARY_LLM_BASE_URL", "https://proxy.example/v1")
    monkeypatch.setenv("GM_AGENT_PRIMARY_LLM_API_KEY", "placeholder-test-key")
    monkeypatch.setenv("GM_AGENT_PRIMARY_LLM_MODEL", "intent-model")
    monkeypatch.setenv("GM_AGENT_FALLBACK_LLM_BASE_URL", "https://proxy.example/v1")
    monkeypatch.setenv("GM_AGENT_FALLBACK_LLM_API_KEY", "placeholder-test-key")
    monkeypatch.setenv("GM_AGENT_FALLBACK_LLM_MODEL", "intent-model")


def test_generic_config_is_optional_but_partial_configuration_fails_fast(monkeypatch):
    _clear_generic_env(monkeypatch)
    assert load_llm_config() is None

    monkeypatch.setenv("GM_AGENT_PRIMARY_LLM_BASE_URL", "https://proxy.example/v1")
    with pytest.raises(LLMConfigurationError, match="PRIMARY_LLM_API_KEY"):
        load_llm_config()


def test_generic_config_preserves_identical_primary_and_fallback(monkeypatch):
    _clear_generic_env(monkeypatch)
    _set_same_target_env(monkeypatch)

    config = load_llm_config()
    assert config is not None
    assert len(config.targets) == 2
    assert config.primary.same_endpoint_as(config.fallback)  # type: ignore[arg-type]
    assert config.primary.role == "primary"
    assert config.fallback is not None
    assert config.fallback.role == "fallback"
    assert "placeholder-test-key" not in repr(config.primary)


def test_generic_config_enables_tls_verification_by_default(monkeypatch):
    _clear_generic_env(monkeypatch)
    _set_same_target_env(monkeypatch)

    config = load_llm_config()

    assert config is not None
    assert config.primary.tls_verify is True
    assert config.fallback is not None
    assert config.fallback.tls_verify is True


def test_generic_config_controls_tls_verification_per_slot(monkeypatch):
    _clear_generic_env(monkeypatch)
    _set_same_target_env(monkeypatch)
    monkeypatch.setenv("GM_AGENT_PRIMARY_LLM_TLS_VERIFY", "false")
    monkeypatch.setenv("GM_AGENT_FALLBACK_LLM_TLS_VERIFY", "true")

    config = load_llm_config()

    assert config is not None
    assert config.primary.tls_verify is False
    assert config.fallback is not None
    assert config.fallback.tls_verify is True
    assert not config.primary.same_endpoint_as(config.fallback)


def test_generic_config_rejects_invalid_tls_verification_value(monkeypatch):
    _clear_generic_env(monkeypatch)
    _set_same_target_env(monkeypatch)
    monkeypatch.setenv("GM_AGENT_PRIMARY_LLM_TLS_VERIFY", "sometimes")

    with pytest.raises(
        LLMConfigurationError,
        match="GM_AGENT_PRIMARY_LLM_TLS_VERIFY",
    ):
        load_llm_config()


def test_engine_model_config_reports_generic_provider_without_exposing_key(monkeypatch):
    _clear_generic_env(monkeypatch)
    _set_same_target_env(monkeypatch)

    config = GMAgentEngine().get_model_config()
    assert config["current_provider"] == "generic"
    assert config["current_model"] == "intent-model"
    assert config["available_models"] == ["intent-model"]
    assert config["provider_status"]["generic"] == {
        "configured": True,
        "selected_model_count": 2,
        "api_mode": "openai-chat-completions-auto-structured",
    }
    assert "placeholder-test-key" not in repr(config)


@pytest.mark.asyncio
async def test_openai_compatible_transport_receives_tls_verification_setting(
    monkeypatch,
):
    client_options: dict = {}

    class FakeAsyncClient:
        def __init__(self, **kwargs):
            client_options.update(kwargs)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def post(self, endpoint, **kwargs):
            return httpx.Response(
                200,
                request=httpx.Request("POST", endpoint),
                json={
                    "id": "response-test",
                    "choices": [{
                        "message": {"content": '{"result":"ok"}'},
                    }],
                },
            )

    monkeypatch.setattr(
        openai_compatible_chat.httpx,
        "AsyncClient",
        FakeAsyncClient,
    )

    result, _ = await call_openai_compatible_structured_skill(
        {"input": "test"},
        api_key="placeholder-test-key",
        base_url="https://proxy.example/v1",
        model="model-a",
        provider_label="Generic-primary",
        timeout_seconds=1,
        instructions="Return JSON.",
        output_name="test_output",
        output_schema={"type": "object"},
        parse_output=json.loads,
        tls_verify=False,
    )

    assert result == {"result": "ok"}
    assert client_options["verify"] is False


@pytest.mark.asyncio
async def test_identical_target_is_called_twice_after_transient_structured_failure():
    primary = LLMTarget("primary", "https://proxy.example/v1", "test-key", "same-model")
    fallback = LLMTarget("fallback", "https://proxy.example/v1", "test-key", "same-model")
    controller = ModelFailoverController(
        primary_model=primary.model,
        targets=[primary, fallback],
        attempt_timeout_seconds=1,
        total_timeout_seconds=3,
    )
    calls: list[str] = []

    async def invoke(target):
        calls.append(target.role)
        if target.role == "primary":
            raise StructuredOutputError(
                "invalid JSON",
                category="invalid_json_arguments",
                response_meta={},
                output_text="{bad",
            )
        return "ok"

    result, meta = await controller.run(invoke)
    assert result == "ok"
    assert calls == ["primary", "fallback"]
    assert meta["fallback_used"] is False
    assert meta["same_target_retry_used"] is True
    assert meta["selected_role"] == "fallback"


@pytest.mark.asyncio
async def test_identical_target_does_not_repeat_deterministic_auth_failure():
    primary = LLMTarget("primary", "https://proxy.example/v1", "bad-key", "same-model")
    fallback = LLMTarget("fallback", "https://proxy.example/v1", "bad-key", "same-model")
    controller = ModelFailoverController(
        primary_model=primary.model,
        targets=[primary, fallback],
    )
    calls: list[str] = []

    async def invoke(target):
        calls.append(target.role)
        raise OpenAICompatibleResponseError("Generic", 401, "unauthorized")

    with pytest.raises(ModelFailoverExhausted) as captured:
        await controller.run(invoke)
    assert calls == ["primary"]
    assert isinstance(captured.value.last_error, OpenAICompatibleResponseError)
    assert len(captured.value.attempts) == 1


@pytest.mark.asyncio
async def test_distinct_target_fails_over_on_payment_required():
    primary = LLMTarget(
        "primary",
        "https://primary.example/v1",
        "primary-key",
        "primary-model",
    )
    fallback = LLMTarget(
        "fallback",
        "https://fallback.example/v1",
        "fallback-key",
        "fallback-model",
    )
    controller = ModelFailoverController(
        primary_model=primary.model,
        targets=[primary, fallback],
    )
    calls: list[str] = []

    async def invoke(target):
        calls.append(target.role)
        if target.role == "primary":
            raise OpenAICompatibleResponseError(
                "Generic",
                402,
                "insufficient balance",
            )
        return "ok"

    result, meta = await controller.run(invoke)
    assert result == "ok"
    assert calls == ["primary", "fallback"]
    assert meta["fallback_used"] is True
    assert meta["same_target_retry_used"] is False
    assert meta["selected_role"] == "fallback"


@pytest.mark.asyncio
async def test_generic_fallback_presence_overrides_legacy_disable_flag(monkeypatch):
    monkeypatch.setenv("GM_AGENT_MODEL_FAILOVER_ENABLED", "false")
    primary = LLMTarget("primary", "https://proxy.example/v1", "test-key", "same-model")
    fallback = LLMTarget("fallback", "https://proxy.example/v1", "test-key", "same-model")
    controller = ModelFailoverController(
        primary_model=primary.model,
        targets=[primary, fallback],
    )
    calls: list[str] = []

    async def invoke(target):
        calls.append(target.role)
        if target.role == "primary":
            raise TimeoutError("transient timeout")
        return "ok"

    result, meta = await controller.run(invoke)
    assert result == "ok"
    assert calls == ["primary", "fallback"]
    assert meta["same_target_retry_used"] is True


def test_generic_targets_use_production_defaults_without_optional_env(monkeypatch):
    for name in (
        "GM_AGENT_LLM_ATTEMPT_TIMEOUT_SECONDS",
        "GM_AGENT_LLM_TOTAL_TIMEOUT_SECONDS",
        "GM_AGENT_LLM_CIRCUIT_FAIL_THRESHOLD",
        "GM_AGENT_LLM_CIRCUIT_COOLDOWN_SECONDS",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GM_AGENT_MODEL_ATTEMPT_TIMEOUT_SECONDS", "1")
    monkeypatch.setenv("GM_AGENT_MODEL_TOTAL_TIMEOUT_SECONDS", "2")
    primary = LLMTarget("primary", "https://proxy.example/v1", "test-key", "model-a")
    fallback = LLMTarget("fallback", "https://backup.example/v1", "test-key", "model-b")

    controller = ModelFailoverController(
        primary_model=primary.model,
        targets=[primary, fallback],
    )
    assert controller.attempt_timeout_seconds == 90.0
    assert controller.total_timeout_seconds == 190.0
    assert controller.circuit_fail_threshold == 3
    assert controller.circuit_cooldown_seconds == 60.0


@pytest.mark.asyncio
async def test_protocol_is_negotiated_per_endpoint_and_cached(monkeypatch):
    clear_protocol_cache()
    target = LLMTarget(
        "primary",
        "https://proxy.example/v1",
        "test-key",
        "model-a",
        tls_verify=False,
    )
    modes: list[tuple[str, bool]] = []
    tls_verify_values: list[bool] = []

    async def fake_call(*args, **kwargs):
        mode = kwargs["structured_output_mode"]
        strict = kwargs["strict_tool_schema"]
        modes.append((mode, strict))
        tls_verify_values.append(kwargs["tls_verify"])
        if mode == "json_schema":
            raise OpenAICompatibleResponseError("Generic", 400, "unsupported response_format")
        return "parsed", {"response_id": "response-1"}

    monkeypatch.setattr(generic_llm, "call_openai_compatible_intent_skill", fake_call)
    result, meta = await run_generic_intent_skill({}, target=target, timeout_seconds=1)
    assert result == "parsed"
    assert modes == [("json_schema", False), ("named_tool", True)]
    assert tls_verify_values == [False, False]
    assert meta["protocol_negotiated"] is True

    modes.clear()
    tls_verify_values.clear()
    await run_generic_intent_skill({}, target=target, timeout_seconds=1)
    assert modes == [("named_tool", True)]
    assert tls_verify_values == [False]


@pytest.mark.asyncio
async def test_protocol_disables_thinking_when_tool_choice_requires_it(monkeypatch):
    clear_protocol_cache()
    target = LLMTarget("primary", "https://proxy.example/v1", "test-key", "model-a")
    attempts: list[tuple[str, bool, dict | None]] = []

    async def fake_call(*args, **kwargs):
        mode = kwargs["structured_output_mode"]
        strict = kwargs["strict_tool_schema"]
        overrides = kwargs["request_overrides"]
        attempts.append((mode, strict, overrides))
        if mode == "json_schema":
            raise OpenAICompatibleResponseError(
                "Generic", 400, "unsupported response_format"
            )
        if overrides is None:
            raise OpenAICompatibleResponseError(
                "Generic",
                400,
                "Thinking mode does not support this tool_choice",
            )
        return "parsed", {"response_id": "response-thinking-disabled"}

    monkeypatch.setattr(generic_llm, "call_openai_compatible_intent_skill", fake_call)
    result, meta = await run_generic_intent_skill({}, target=target, timeout_seconds=1)

    assert result == "parsed"
    assert attempts == [
        ("json_schema", False, None),
        ("named_tool", True, None),
        ("named_tool", True, {"thinking": {"type": "disabled"}}),
    ]
    assert meta["protocol_attempts"][-1]["request_profile"] == "thinking_disabled"

    attempts.clear()
    await run_generic_intent_skill({}, target=target, timeout_seconds=1)
    assert attempts == [
        ("named_tool", True, {"thinking": {"type": "disabled"}}),
    ]


@pytest.mark.asyncio
async def test_structured_skill_uses_same_generic_target_as_second_attempt(monkeypatch):
    _clear_generic_env(monkeypatch)
    _set_same_target_env(monkeypatch)
    monkeypatch.setenv("GM_AGENT_ENVIRONMENT", "production")
    calls: list[str] = []

    async def fake_structured(*args, **kwargs):
        target = kwargs["target"]
        calls.append(target.role)
        if target.role == "primary":
            raise StructuredOutputError(
                "bad plan JSON",
                category="invalid_json_arguments",
                response_meta={},
                output_text="{bad",
            )
        return mock_task_plan(args[0]), {"response_id": "response-2"}

    monkeypatch.setattr(structured_llm, "run_generic_structured_skill", fake_structured)
    result, meta = await run_structured_skill(
        {
            "task": {"title": "Create a fictional report"},
            "available_agents": [{"id": "agent-test", "name": "TestAgent"}],
            "planning_constraints": {},
        },
        instructions="test",
        output_name="gmagent_task_plan_v1",
        output_schema=TASK_PLAN_OUTPUT_SCHEMA,
        parse_output=parse_task_plan_output,
        model="ignored-request-model",
        mock_factory=mock_task_plan,
    )
    assert result.mode == "single_agent"
    assert calls == ["primary", "fallback"]
    assert meta["model_failover"]["same_target_retry_used"] is True
