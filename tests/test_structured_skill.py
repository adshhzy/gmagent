from __future__ import annotations

import asyncio
from datetime import datetime

import httpx
import pytest

import gmagent.structured_llm as structured_llm
from gmagent.openai_compatible_chat import (
    OpenAICompatibleAPIError,
    StructuredOutputError,
)
from gmagent.structured_llm import (
    StructuredSkillConfigurationError,
    run_structured_skill,
)
from gmagent.task_decomposition_schema import TASK_PLAN_OUTPUT_SCHEMA, TaskPlanDraft
from gmagent.task_decomposition_skill import mock_task_plan, parse_task_plan_output


def _payload() -> dict:
    return {
        "task": {"title": "生成报告"},
        "available_agents": [{
            "id": "agent-report",
            "name": "ReportAgent",
            "capabilities": [{"id": "report", "name": "报告生成"}],
        }],
        "planning_constraints": {},
    }


def test_generic_structured_skill_uses_explicit_mock_factory() -> None:
    result, meta = asyncio.run(run_structured_skill(
        _payload(),
        instructions="test",
        output_name="gmagent_task_plan_v1",
        output_schema=TASK_PLAN_OUTPUT_SCHEMA,
        parse_output=parse_task_plan_output,
        model="gpt-test",
        force_mock=True,
        mock_factory=mock_task_plan,
    ))

    assert isinstance(result, TaskPlanDraft)
    assert result.mode == "single_agent"
    assert meta["provider"] == "mock"
    assert meta["used_mock"] is True
    started_at = datetime.fromisoformat(meta["started_at"].replace("Z", "+00:00"))
    completed_at = datetime.fromisoformat(meta["completed_at"].replace("Z", "+00:00"))
    assert completed_at >= started_at
    assert meta["latency_ms"] >= 0


def test_generic_structured_skill_does_not_fabricate_plan_without_provider_key(
    monkeypatch,
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("GM_AGENT_MOCK_LLM", raising=False)

    with pytest.raises(StructuredSkillConfigurationError, match="OPENAI_API_KEY"):
        asyncio.run(run_structured_skill(
            _payload(),
            instructions="test",
            output_name="gmagent_task_plan_v1",
            output_schema=TASK_PLAN_OUTPUT_SCHEMA,
            parse_output=parse_task_plan_output,
            model="gpt-test",
            mock_factory=mock_task_plan,
            retry_limit=0,
        ))


def test_generic_structured_skill_attaches_failed_call_telemetry(
    monkeypatch,
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")

    async def fail_provider(*args, **kwargs):
        raise TimeoutError("provider timed out")

    monkeypatch.setattr(structured_llm, "_call_provider", fail_provider)
    with pytest.raises(TimeoutError) as captured:
        asyncio.run(run_structured_skill(
            _payload(),
            instructions="test",
            output_name="gmagent_task_plan_v1",
            output_schema=TASK_PLAN_OUTPUT_SCHEMA,
            parse_output=parse_task_plan_output,
            model="gpt-test",
            mock_factory=mock_task_plan,
            retry_limit=0,
        ))

    meta = captured.value.planner_meta
    assert meta["llm_called"] is True
    assert meta["attempt_count"] == 1
    assert meta["attempts"][0]["status"] == "failed"
    assert meta["latency_ms"] >= 0


def test_structured_retry_adds_bounded_validator_feedback_to_dynamic_payload(
    monkeypatch,
) -> None:
    payloads: list[dict] = []

    async def invalid_once(payload, **kwargs):
        payloads.append(payload)
        if len(payloads) == 1:
            raise StructuredOutputError(
                "schema validation failed: task_deltas.0 multiple deadline values "
                "[type=value_error, input_value={'large': 'omitted'}]",
                category="schema_validation_error",
                response_meta={},
                output_text="{}",
            )
        return TaskPlanDraft.model_validate({
            "mode": "single_agent",
            "rationale": ["corrected"],
            "subtasks": [{
                "id": "report",
                "label": "生成报告",
                "objective": "生成报告",
                "deliverable": "报告",
                "required_capabilities": ["report"],
                "deps": [],
                "estimated_complexity": "low",
            }],
            "confidence": 1,
        }), {"usage": {"input_tokens": 1, "output_tokens": 1}}

    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setenv("GM_STRUCTURED_SKILL_RETRY_BACKOFF_SECONDS", "0")
    monkeypatch.setattr(structured_llm, "_call_provider", invalid_once)

    result, meta = asyncio.run(run_structured_skill(
        _payload(),
        instructions="test",
        output_name="gmagent_task_plan_v1",
        output_schema=TASK_PLAN_OUTPUT_SCHEMA,
        parse_output=parse_task_plan_output,
        model="gpt-test",
        retry_limit=1,
    ))

    assert result.subtasks[0].id == "report"
    assert "structured_retry_feedback" not in payloads[0]
    feedback = payloads[1]["structured_retry_feedback"]
    assert feedback["attempt"] == 2
    assert feedback["failure_category"] == "schema_validation_error"
    assert "multiple deadline values" in feedback["validation_error"]
    assert "input_value" not in feedback["validation_error"]
    assert meta["retry_count"] == 1


def test_structured_retry_can_use_a_skill_specific_payload_builder(
    monkeypatch,
) -> None:
    payloads: list[dict] = []

    async def invalid_once(payload, **kwargs):
        payloads.append(payload)
        if len(payloads) == 1:
            raise StructuredOutputError(
                "schema validation failed: action_actionable_state_requires_action",
                category="schema_validation_error",
                response_meta={},
                output_text="{}",
            )
        return TaskPlanDraft.model_validate({
            "mode": "single_agent",
            "rationale": ["corrected"],
            "subtasks": [{
                "id": "report", "label": "生成报告", "objective": "生成报告",
                "deliverable": "报告", "required_capabilities": ["report"],
                "deps": [], "estimated_complexity": "low",
            }],
            "confidence": 1,
        }), {"usage": {"input_tokens": 1, "output_tokens": 1}}

    def build_retry(base, error, attempt):
        return {**base, "custom_repair": {
            "attempt": attempt, "error": str(error),
        }}

    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setenv("GM_STRUCTURED_SKILL_RETRY_BACKOFF_SECONDS", "0")
    monkeypatch.setattr(structured_llm, "_call_provider", invalid_once)

    _, meta = asyncio.run(run_structured_skill(
        _payload(), instructions="test", output_name="custom_retry",
        output_schema=TASK_PLAN_OUTPUT_SCHEMA,
        parse_output=parse_task_plan_output, model="gpt-test", retry_limit=1,
        retry_payload_builder=build_retry,
    ))

    assert "structured_retry_feedback" not in payloads[1]
    assert payloads[1]["custom_repair"]["attempt"] == 2
    assert meta["retry_count"] == 1


def test_structured_retry_usage_includes_rejected_provider_output(
    monkeypatch,
) -> None:
    calls = 0

    async def invalid_once(payload, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise StructuredOutputError(
                "invalid first response",
                category="schema_validation_error",
                response_meta={
                    "usage": {
                        "input_tokens": 100,
                        "output_tokens": 40,
                        "total_tokens": 140,
                        "cache_read_tokens": 60,
                    }
                },
                output_text="{}",
            )
        return mock_task_plan(payload), {
            "usage": {
                "input_tokens": 120,
                "output_tokens": 30,
                "total_tokens": 150,
                "cache_read_tokens": 80,
            }
        }

    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setenv("GM_STRUCTURED_SKILL_RETRY_BACKOFF_SECONDS", "0")
    monkeypatch.setattr(structured_llm, "_call_provider", invalid_once)

    _, meta = asyncio.run(run_structured_skill(
        _payload(), instructions="test", output_name="usage_retry",
        output_schema=TASK_PLAN_OUTPUT_SCHEMA,
        parse_output=parse_task_plan_output, model="gpt-test", retry_limit=1,
    ))

    assert meta["usage"]["input_tokens"] == 220
    assert meta["usage"]["output_tokens"] == 70
    assert meta["usage"]["total_tokens"] == 290
    assert meta["usage"]["cache_read_tokens"] == 140
    assert meta["attempts"][0]["usage"]["output_tokens"] == 40


def test_deepseek_structured_skill_retries_transient_transport_failure(
    monkeypatch,
) -> None:
    calls = 0

    async def disconnected_once(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise httpx.ConnectError("temporary connection failure")
        return TaskPlanDraft.model_validate({
            "mode": "single_agent",
            "rationale": ["test"],
            "subtasks": [{
                "id": "report",
                "label": "生成报告",
                "objective": "生成报告",
                "deliverable": "报告",
                "required_capabilities": ["report"],
                "deps": [],
                "estimated_complexity": "low",
            }],
            "confidence": 1,
        }), {"usage": {"input_tokens": 1, "output_tokens": 1}}

    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    monkeypatch.setenv("GM_STRUCTURED_SKILL_RETRY_BACKOFF_SECONDS", "0")
    monkeypatch.setattr(structured_llm, "_call_provider", disconnected_once)

    result, meta = asyncio.run(run_structured_skill(
        _payload(),
        instructions="test",
        output_name="gmagent_task_plan_v1",
        output_schema=TASK_PLAN_OUTPUT_SCHEMA,
        parse_output=parse_task_plan_output,
        model="deepseek:deepseek-v4-flash",
        retry_limit=1,
    ))

    assert result.subtasks[0].id == "report"
    assert calls == 2
    assert meta["retry_count"] == 1
    assert meta["attempts"][0]["failure_category"] == "ConnectError"


def test_deepseek_balance_error_requires_operator_action(monkeypatch) -> None:
    async def fail_provider(*args, **kwargs):
        raise OpenAICompatibleAPIError(
            "DeepSeek",
            402,
            '{"error":{"message":"Insufficient Balance"}}',
        )

    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    monkeypatch.setattr(structured_llm, "_call_provider", fail_provider)

    with pytest.raises(OpenAICompatibleAPIError) as captured:
        asyncio.run(run_structured_skill(
            _payload(),
            instructions="test",
            output_name="gmagent_task_plan_v1",
            output_schema=TASK_PLAN_OUTPUT_SCHEMA,
            parse_output=parse_task_plan_output,
            model="deepseek:deepseek-v4-flash",
            retry_limit=0,
        ))

    meta = captured.value.planner_meta
    assert meta["http_status"] == 402
    assert meta["failure_category"] == "account_balance_exhausted"
    assert meta["quota_blocked"] is True
    assert meta["operator_action_required"] is True


def test_volcengine_overdue_error_requires_operator_action(monkeypatch) -> None:
    async def fail_provider(*args, **kwargs):
        raise OpenAICompatibleAPIError(
            "Volcengine Ark",
            403,
            '{"error":{"code":"AccountOverdueError",'
            '"message":"account has an overdue balance"}}',
        )

    monkeypatch.setenv("VOLCENGINE_ARK_API_KEY", "test-key")
    monkeypatch.setattr(structured_llm, "_call_provider", fail_provider)

    with pytest.raises(OpenAICompatibleAPIError) as captured:
        asyncio.run(run_structured_skill(
            _payload(),
            instructions="test",
            output_name="gmagent_task_plan_v1",
            output_schema=TASK_PLAN_OUTPUT_SCHEMA,
            parse_output=parse_task_plan_output,
            model="volcengine:deepseek-v4-flash-ga-260731",
            retry_limit=0,
        ))

    meta = captured.value.planner_meta
    assert meta["failure_category"] == "account_balance_exhausted"
    assert meta["quota_blocked"] is True
    assert meta["operator_action_required"] is True


def test_volcengine_structured_skill_uses_ark_named_tool_mode(monkeypatch) -> None:
    captured = {}

    async def fake_compatible_call(payload, **kwargs):
        captured.update(kwargs)
        return TaskPlanDraft.model_validate({
            "mode": "single_agent",
            "rationale": ["test"],
            "subtasks": [{
                "id": "report",
                "label": "生成报告",
                "objective": "生成报告",
                "deliverable": "报告",
                "required_capabilities": ["report"],
                "deps": [],
                "estimated_complexity": "low",
            }],
            "confidence": 1,
        }), {"response_id": "ark-response"}

    monkeypatch.setenv("VOLCENGINE_ARK_API_KEY", "test-key")
    monkeypatch.setattr(
        structured_llm,
        "call_openai_compatible_structured_skill",
        fake_compatible_call,
    )

    result, meta = asyncio.run(run_structured_skill(
        _payload(),
        instructions="test",
        output_name="gmagent_task_plan_v1",
        output_schema=TASK_PLAN_OUTPUT_SCHEMA,
        parse_output=parse_task_plan_output,
        model="volcengine:deepseek-v4-flash-ga-260731",
        retry_limit=0,
    ))

    assert result.subtasks[0].id == "report"
    assert meta["provider"] == "volcengine"
    assert captured["base_url"] == "https://ark.cn-beijing.volces.com/api/v3"
    assert captured["structured_output_mode"] == "named_tool"
    assert captured["strict_tool_schema"] is True
    assert captured["request_overrides"] == {
        "temperature": 0.0,
        "thinking": {"type": "disabled"},
    }


def test_bailian_deepseek_structured_skill_omits_unsupported_none_effort(
    monkeypatch,
) -> None:
    captured = {}

    async def fake_compatible_call(payload, **kwargs):
        captured.update(kwargs)
        return TaskPlanDraft.model_validate({
            "mode": "single_agent",
            "rationale": ["test"],
            "subtasks": [{
                "id": "report",
                "label": "生成报告",
                "objective": "生成报告",
                "deliverable": "报告",
                "required_capabilities": ["report"],
                "deps": [],
                "estimated_complexity": "low",
            }],
            "confidence": 1,
        }), {"response_id": "bailian-response"}

    monkeypatch.setenv("DASHSCOPE_API_KEY", "test-key")
    monkeypatch.setattr(
        structured_llm,
        "call_openai_compatible_structured_skill",
        fake_compatible_call,
    )

    asyncio.run(run_structured_skill(
        _payload(),
        instructions="test",
        output_name="gmagent_task_plan_v1",
        output_schema=TASK_PLAN_OUTPUT_SCHEMA,
        parse_output=parse_task_plan_output,
        model="deepseek-v4-flash-0731",
        retry_limit=0,
    ))

    assert captured["request_overrides"] == {"enable_thinking": False}
