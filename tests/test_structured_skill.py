from __future__ import annotations

import asyncio
from datetime import datetime

import pytest

import gmagent.structured_llm as structured_llm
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
        ))

    meta = captured.value.planner_meta
    assert meta["llm_called"] is True
    assert meta["attempt_count"] == 1
    assert meta["attempts"][0]["status"] == "failed"
    assert meta["latency_ms"] >= 0
