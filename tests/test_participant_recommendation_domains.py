"""Initial recommendation grounding guidance; no semantic answer is repaired."""
import asyncio
from copy import deepcopy
import json
from pathlib import Path

import pytest

from gmagent.group_formation import llm_interpreter as interpreter_module
from gmagent.group_formation.directory import JsonAgentDirectory
from gmagent.group_formation.llm_interpreter import (
    GroupFormationLLMInterpreter, LLMGroupFormationAnalysis, enrich_brief_with_llm,
    _request_character_count,
)
from gmagent.group_formation.schema import GroupBrief


ROOT = Path(__file__).parents[1]


@pytest.mark.parametrize("protocol", ["v1", "v2"])
def test_initial_prompt_distinguishes_technical_from_operating_diagnosis(monkeypatch, protocol):
    observed = []
    async def fake(payload, **kwargs):
        observed.append((deepcopy(payload), kwargs))
        return LLMGroupFormationAnalysis(decision="start_group_formation", confidence=.9,
            goal="API latency", required_capability_ids=["software_development"]), {"usedMock": True}
    monkeypatch.setattr(interpreter_module, "run_structured_skill", fake)
    monkeypatch.setattr(interpreter_module, "configured_protocol", lambda: protocol)
    payload = {"mode": "initial_request", "message": "讨论接口响应变慢的原因", "agents": []}
    _, meta = asyncio.run(GroupFormationLLMInterpreter(enabled=True, model="synthetic")._run(payload, force_mock=True))
    transmitted, kwargs = observed[0]
    instructions = kwargs["instructions"]
    assert "software_development" in instructions
    assert "business_diagnosis" in instructions
    assert "技术性能与业务经营" in instructions
    assert "时延/性能排障" in instructions and "物流延误、经营效率" in instructions
    assert "目录实际存在" in instructions
    expected_chars = len(instructions) + len(json.dumps(kwargs["output_schema"], ensure_ascii=False, separators=(",", ":"))) + len(json.dumps(transmitted, ensure_ascii=False, separators=(",", ":")))
    assert meta["request_character_count"] == expected_chars
    if protocol == "v1":
        assert _request_character_count(payload) == expected_chars
        assert len(instructions) <= 3400
    assert len(observed) == 1


@pytest.mark.parametrize("protocol", ["v1", "v2"])
def test_feedback_prompt_is_not_broadened_by_initial_domain_guidance(monkeypatch, protocol):
    observed = []
    async def fake(payload, **kwargs):
        observed.append(kwargs)
        return LLMGroupFormationAnalysis(decision="explain_recommendation", confidence=.9), {"usedMock": True}
    monkeypatch.setattr(interpreter_module, "run_structured_skill", fake)
    monkeypatch.setattr(interpreter_module, "configured_protocol", lambda: protocol)
    asyncio.run(GroupFormationLLMInterpreter(enabled=True, model="synthetic")._run(
        {"mode": "active_session_feedback", "message": "为什么这样推荐"}, force_mock=True))
    expected = interpreter_module.V2_INSTRUCTIONS if protocol == "v2" else interpreter_module.GROUP_FORMATION_LLM_INSTRUCTIONS
    assert observed[0]["instructions"] == expected


@pytest.mark.parametrize("goal,capability", [
    ("讨论模型推理接口的时延瓶颈", "software_development"),
    ("分析门店转化率下滑并改进经营", "business_diagnosis"),
    # The last case is a deliberately poor but well-formed model decision: the
    # backend must not replace it. Its semantic quality belongs in live evals.
    ("讨论模型推理接口的时延瓶颈", "business_diagnosis"),
])
def test_capability_decisions_are_not_replaced_by_domain_rules(goal, capability):
    snapshot = JsonAgentDirectory(ROOT / "agent_directory/agents.json").snapshot()
    baseline = GroupBrief(goal=goal)
    analysis = LLMGroupFormationAnalysis(decision="start_group_formation", confidence=.9,
        goal=goal, required_capability_ids=[capability])
    original = analysis.model_dump()
    brief = enrich_brief_with_llm(baseline, analysis, {"llm_called": True}, snapshot)
    assert analysis.model_dump() == original
    assert [item.id for item in brief.required_capabilities] == [capability]


def test_existing_directory_has_engineering_support_but_not_invented_performance_agent():
    snapshot = JsonAgentDirectory(ROOT / "agent_directory/agents.json").snapshot()
    engineering = next(agent for agent in snapshot.agents if agent.id == "agent-engineer")
    assert "接口" in engineering.description
    assert "software_development" in {cap.id for cap in engineering.capabilities}
    assert not any(agent.id == "agent-performance" for agent in snapshot.agents)
