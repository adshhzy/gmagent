"""Domain guidance goes into the model input, never rewrites its decision."""
from gmagent.group_formation.llm_interpreter import (
    GROUP_FORMATION_LLM_INSTRUCTIONS, recommendation_instructions,
)


def test_technical_latency_gets_bounded_domain_guidance():
    base = GROUP_FORMATION_LLM_INSTRUCTIONS
    result = recommendation_instructions(base, "讨论一句话建群的时延瓶颈，推荐两个Agent")
    assert result.startswith(base)
    assert "software_development" in result and "business_diagnosis" in result
    assert len(result) - len(base) <= 250
    assert "目录" in result and "模型" in result


def test_ordinary_business_request_prompt_is_unchanged():
    base = GROUP_FORMATION_LLM_INSTRUCTIONS
    assert recommendation_instructions(base, "销售复盘，分析营收并写报告") == base
