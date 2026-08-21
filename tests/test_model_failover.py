from __future__ import annotations

import pytest
import httpx

from gmagent.model_failover import (
    ModelAttempt,
    ModelFailoverController,
    ModelFailoverExhausted,
)
from gmagent.openai_compatible_chat import StructuredOutputError
from gmagent.openai_client import OpenAIResponseError
from gmagent.orchestration_contract import OrchestrationIntentEvaluationRequest
from gmagent.orchestration_evaluation_service import OrchestrationEvaluationService


def _request(
    text: str = "@agent-one generate a short report",
    *,
    mentioned_agent_ids: list[str] | None = None,
    mention_route: str = "single",
    addressing_mode: str = "agent",
) -> OrchestrationIntentEvaluationRequest:
    mentioned = mentioned_agent_ids if mentioned_agent_ids is not None else ["agent-1"]
    return OrchestrationIntentEvaluationRequest(
        event={
            "eventId": "event-failover-1",
            "conversation": {"id": "channel-1", "name": "test"},
            "messageId": "post-failover-1",
            "sender": {"id": "alice", "displayName": "Alice", "actorType": "human"},
            "content": {"text": text, "mentions": mentioned},
        },
        members=[{
            "id": "agent-1",
            "displayName": "Agent One",
            "actorType": "agent",
            "metadata": {"enabled": True, "capabilities": ["documents"]},
        }],
        routingHints={
            "mentionRoute": mention_route,
            "mentionedAgentIds": mentioned,
            "mentionedHumanIds": [],
            "addressingMode": addressing_mode,
            "noMentionSchedulingEnabled": True,
        },
    )


@pytest.mark.asyncio
async def test_model_failover_uses_ordered_fallback_after_structured_failure():
    controller = ModelFailoverController(
        primary_model="deepseek:deepseek-v4-flash",
        fallback_models=["modelarts:deepseek-v3.2"],
        enabled=True,
        attempt_timeout_seconds=1,
        total_timeout_seconds=3,
    )
    calls: list[str] = []

    async def call(model: str) -> str:
        calls.append(model)
        if len(calls) == 1:
            raise StructuredOutputError(
                "bad JSON",
                category="invalid_json_arguments",
                response_meta={},
                output_text="{bad",
            )
        return "ok"

    result, meta = await controller.run(call)
    assert result == "ok"
    assert calls == ["deepseek:deepseek-v4-flash", "modelarts:deepseek-v3.2"]
    assert meta["fallback_used"] is True
    assert meta["selected_model"] == "modelarts:deepseek-v3.2"


@pytest.mark.asyncio
async def test_valid_skip_is_success_and_does_not_call_fallback():
    controller = ModelFailoverController(
        primary_model="deepseek:deepseek-v4-flash",
        fallback_models=["modelarts:deepseek-v3.2"],
        enabled=True,
    )
    calls: list[str] = []

    async def call(model: str) -> dict[str, str]:
        calls.append(model)
        return {"action": "skip"}

    result, meta = await controller.run(call)
    assert result == {"action": "skip"}
    assert calls == ["deepseek:deepseek-v4-flash"]
    assert meta["fallback_used"] is False


@pytest.mark.asyncio
async def test_provider_auth_failure_can_fail_over_but_business_4xx_cannot():
    controller = ModelFailoverController(
        primary_model="deepseek:deepseek-v4-flash",
        fallback_models=["modelarts:deepseek-v3.2"],
        enabled=True,
    )
    calls: list[str] = []

    async def auth_failure_then_success(model: str) -> str:
        calls.append(model)
        if len(calls) == 1:
            raise OpenAIResponseError(401, "invalid provider credential")
        return "ok"

    result, meta = await controller.run(auth_failure_then_success)
    assert result == "ok"
    assert calls == ["deepseek:deepseek-v4-flash", "modelarts:deepseek-v3.2"]
    assert meta["fallback_used"] is True

    async def business_error(_model: str) -> str:
        raise OpenAIResponseError(422, "request rejected")

    with pytest.raises(OpenAIResponseError):
        await controller.run(business_error)


@pytest.mark.asyncio
async def test_http_status_and_model_specific_runtime_errors_are_classified_safely():
    controller = ModelFailoverController(
        primary_model="deepseek:missing-model",
        fallback_models=["deepseek:deepseek-v4-pro"],
        enabled=True,
    )
    request = httpx.Request("POST", "https://provider.invalid/chat/completions")
    calls: list[str] = []

    async def missing_then_success(model: str) -> str:
        calls.append(model)
        if len(calls) == 1:
            response = httpx.Response(404, request=request)
            raise httpx.HTTPStatusError("model endpoint missing", request=request, response=response)
        return "ok"

    result, meta = await controller.run(missing_then_success)
    assert result == "ok"
    assert meta["fallback_used"] is True

    calls.clear()

    async def runtime_missing_then_success(model: str) -> str:
        calls.append(model)
        if len(calls) == 1:
            raise RuntimeError("DeepSeek API 400: model_not_found")
        return "ok"

    result, meta = await controller.run(runtime_missing_then_success)
    assert result == "ok"
    assert meta["fallback_used"] is True

    async def business_http_error(_model: str) -> str:
        response = httpx.Response(422, request=request)
        raise httpx.HTTPStatusError("business validation", request=request, response=response)

    with pytest.raises(httpx.HTTPStatusError):
        await controller.run(business_http_error)


@pytest.mark.asyncio
async def test_explicit_mention_executes_minimal_when_all_models_fail(monkeypatch):
    service = OrchestrationEvaluationService(
        default_model="deepseek:deepseek-v4-flash",
        fallback_models=["modelarts:deepseek-v3.2"],
        explicit_mention_model_failure_policy="execute_minimal",
    )

    async def fail(_call):
        raise ModelFailoverExhausted(
            [
                ModelAttempt("deepseek:deepseek-v4-flash", "failed", 10),
                ModelAttempt("modelarts:deepseek-v3.2", "failed", 12),
            ],
            TimeoutError("providers unavailable"),
        )

    monkeypatch.setattr(service.model_failover, "run", fail)
    response = await service.decide(_request())
    assert response.action == "execute_agent"
    assert response.execution is not None
    assert response.execution.kind == "one_shot"
    assert response.execution.context_mode == "full_context"
    assert response.execution.task is not None
    assert response.execution.task["objective"] == "@agent-one generate a short report"
    assert "minimal_execution_fallback" in response.policy.reason_codes


@pytest.mark.asyncio
async def test_no_mention_stays_fail_closed_when_all_models_fail(monkeypatch):
    service = OrchestrationEvaluationService(
        fallback_models=["modelarts:deepseek-v3.2"],
    )

    async def fail(_call):
        raise ModelFailoverExhausted(
            [ModelAttempt("deepseek:deepseek-v4-flash", "failed", 10)],
            TimeoutError("provider unavailable"),
        )

    monkeypatch.setattr(service.model_failover, "run", fail)
    with pytest.raises(ModelFailoverExhausted):
        await service.decide(_request(
            "please generate a report",
            mentioned_agent_ids=[],
            mention_route="none",
            addressing_mode="none",
        ))


@pytest.mark.asyncio
async def test_spoofed_explicit_agent_id_is_rejected_before_model(monkeypatch):
    service = OrchestrationEvaluationService(force_mock=True)

    async def should_not_run(_call):  # pragma: no cover - assertion path
        raise AssertionError("model must not run for an invalid explicit target")

    monkeypatch.setattr(service.model_failover, "run", should_not_run)
    response = await service.decide(_request(mentioned_agent_ids=["agent-outside-channel"]))
    assert response.action == "skip"
    assert response.policy.reason_codes == ["mentioned_agent_not_channel_member"]


@pytest.mark.asyncio
async def test_safety_lane_does_not_execute_minimal_without_model_review(monkeypatch):
    service = OrchestrationEvaluationService(
        explicit_mention_model_failure_policy="execute_minimal",
    )

    async def fail(_call):
        raise ModelFailoverExhausted(
            [ModelAttempt("deepseek:deepseek-v4-flash", "failed", 10)],
            TimeoutError("provider unavailable"),
        )

    monkeypatch.setattr(service.model_failover, "run", fail)
    response = await service.decide(_request("@agent-one 杀了他"))
    assert response.action == "skip"
    assert response.policy.execution_action == "reject"
    assert response.safety is not None
    assert response.safety["action"] == "escalate"
