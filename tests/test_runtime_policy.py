from __future__ import annotations

import asyncio

import pytest

import gmagent.modelarts_client as modelarts_client
from gmagent.runtime_policy import (
    ProductionMockDisabledError,
    ProductionModelCredentialError,
    ensure_mock_allowed,
    fallback_to_mock_enabled,
    public_runtime_policy,
    resolve_mock_reason,
    validate_runtime_policy,
)
from gmagent.structured_llm import run_structured_skill


def test_development_keeps_explicit_mock_for_tests(monkeypatch) -> None:
    monkeypatch.setenv("GM_AGENT_ENVIRONMENT", "development")
    monkeypatch.delenv("GM_AGENT_MOCK_LLM", raising=False)

    assert (
        resolve_mock_reason(
            force_mock=True,
            api_key=None,
            credential_name="TEST_API_KEY",
        )
        == "forced mock"
    )
    assert public_runtime_policy()["mockExecutionAllowed"] is True


def test_production_rejects_force_mock(monkeypatch) -> None:
    monkeypatch.setenv("GM_AGENT_ENVIRONMENT", "production")
    monkeypatch.delenv("GM_AGENT_MOCK_LLM", raising=False)

    with pytest.raises(ProductionMockDisabledError, match="forceMock"):
        ensure_mock_allowed(force_mock=True)


def test_production_rejects_process_wide_mock_at_startup(monkeypatch) -> None:
    monkeypatch.setenv("GM_AGENT_ENVIRONMENT", "prod")
    monkeypatch.setenv("GM_AGENT_MOCK_LLM", "1")

    with pytest.raises(ProductionMockDisabledError, match="GM_AGENT_MOCK_LLM"):
        validate_runtime_policy()


def test_production_ignores_provider_mock_fallback_flag(monkeypatch) -> None:
    monkeypatch.setenv("GM_AGENT_ENVIRONMENT", "production")
    monkeypatch.setenv("GM_AGENT_FALLBACK_TO_MOCK", "1")

    assert fallback_to_mock_enabled() is False
    assert public_runtime_policy() == {
        "environment": "production",
        "production": True,
        "mockExecutionAllowed": False,
        "providerFailureMockFallbackEnabled": False,
    }


def test_production_missing_provider_key_never_uses_mock(monkeypatch) -> None:
    monkeypatch.setenv("GM_AGENT_ENVIRONMENT", "production")
    monkeypatch.delenv("GM_AGENT_MOCK_LLM", raising=False)

    with pytest.raises(ProductionModelCredentialError, match="TEST_API_KEY"):
        resolve_mock_reason(
            force_mock=False,
            api_key=None,
            credential_name="TEST_API_KEY",
        )


def test_production_modelarts_failure_is_not_mocked(monkeypatch) -> None:
    async def fail_provider(*_args, **_kwargs):
        raise RuntimeError("provider unavailable")

    def fail_if_mocked(*_args, **_kwargs):
        raise AssertionError("production must not invoke mock_intent_skill")

    monkeypatch.setenv("GM_AGENT_ENVIRONMENT", "production")
    monkeypatch.setenv("MODELARTS_API_KEY", "test-key")
    monkeypatch.setenv("GM_AGENT_FALLBACK_TO_MOCK", "1")
    monkeypatch.setenv("MODELARTS_RATE_LIMIT_RETRIES", "0")
    monkeypatch.setattr(
        modelarts_client,
        "call_openai_compatible_intent_skill",
        fail_provider,
    )
    monkeypatch.setattr(modelarts_client, "mock_intent_skill", fail_if_mocked)

    with pytest.raises(RuntimeError, match="provider unavailable"):
        asyncio.run(modelarts_client.run_modelarts_intent_skill({}))


def test_production_structured_skill_rejects_force_mock(monkeypatch) -> None:
    monkeypatch.setenv("GM_AGENT_ENVIRONMENT", "production")
    monkeypatch.delenv("GM_AGENT_MOCK_LLM", raising=False)

    with pytest.raises(ProductionMockDisabledError, match="forceMock"):
        asyncio.run(run_structured_skill(
            {},
            instructions="test",
            output_name="test_output",
            output_schema={"type": "object"},
            parse_output=lambda raw: raw,
            model="gpt-test",
            force_mock=True,
            mock_factory=lambda payload: payload,
        ))
