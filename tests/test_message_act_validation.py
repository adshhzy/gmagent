from __future__ import annotations

import asyncio
import json

import pytest

from gmagent.message_act_skill import (
    MESSAGE_FACT_SCHEMA,
    MESSAGE_ACT_INSTRUCTIONS,
    MessageActBatchResult,
    MessageActItem,
    PrimaryActAnalysis,
    recover_message_act_semantics,
    repair_message_act_result,
    _parse_output,
    run_message_act_skill,
    validate_message_act_result,
)
from gmagent.schema import MessageAct, ModelExecutionDecision
from gmagent.openai_compatible_chat import StructuredOutputError


def _payload(text: str = "结果是公众号成交率更高") -> dict:
    return {
        "messages": [{
            "message_id": "m-current",
            "sequence": 3,
            "current_message": {"id": "m-current", "text": text},
        }],
        "recent_messages": [{"id": "m-recent", "text": "上一条"}],
        "goal_state_summary": {
            "goal_tracks": [{
                "id": "goal-query",
                "semantic_kind": "informational_query",
                "evidence_message_ids": ["m-historical"],
            }]
        },
    }


def test_message_fact_schema_exposes_nullable_canonical_task_field() -> None:
    assert "task_field" in MESSAGE_FACT_SCHEMA["required"]
    assert MESSAGE_FACT_SCHEMA["properties"]["task_field"]["anyOf"][1] == {
        "type": "null"
    }


def test_decision_primary_act_represents_non_execution_task_confirmation() -> None:
    result = MessageActBatchResult(
        schema_version="1.0",
        message_results=[MessageActItem(
            message_id="m-current",
            sequence=3,
            primary_act_analysis=PrimaryActAnalysis(
                primary_act="decision",
                predicate="确认",
                object="既有任务口径",
                immediate_execution=False,
                evidence_spans=["口径就按这些"],
            ),
            message_acts=[MessageAct(
                act_type="confirm",
                semantic_kind="task_update",
                operation="confirm",
                link_type="goal",
                link_id="goal-query",
                goal="既有任务口径",
                requested_effect="reversible",
                durability="durable",
                evidence_message_ids=["m-current"],
                confidence=0.95,
            )],
            execution_decision=ModelExecutionDecision(
                action="skip",
                request_target="unspecified",
                addressing_basis="none",
                kind="none",
                reason_codes=["no_agent_request"],
                reason="确认任务但没有直接要求 Agent 执行",
                confidence=0.9,
            ),
        )],
    )

    validate_message_act_result(_payload("口径就按这些"), result)
    assert result.message_results[0].primary_act_analysis.primary_act == "decision"


def test_named_immediate_agent_dispatch_cannot_be_downgraded_to_advice() -> None:
    payload = _payload("@GM 请立即派 测试用例助手 执行。")
    payload["available_agents"] = [{"id": "test-agent", "name": "测试用例助手"}]
    result = MessageActBatchResult(
        schema_version="1.0",
        message_results=[MessageActItem(
            message_id="m-current",
            sequence=3,
            primary_act_analysis=PrimaryActAnalysis(
                primary_act="execution_advice_request",
                predicate="派发",
                object="测试用例助手",
                immediate_execution=False,
                evidence_spans=["请立即派 测试用例助手 执行"],
            ),
            message_acts=[MessageAct(
                act_type="request",
                semantic_kind="durable_work",
                operation="confirm",
                link_type="goal",
                link_id="goal-query",
                requested_effect="reversible",
                durability="durable",
                evidence_message_ids=["m-current"],
                confidence=0.95,
            )],
            execution_decision=ModelExecutionDecision(
                action="skip",
                request_target="agent",
                addressing_basis="explicit_agent_mention",
                kind="advice",
                confidence=0.9,
            ),
        )],
    )

    with pytest.raises(
        ValueError,
        match="explicit_agent_execution_misclassified_as_advice:m-current",
    ):
        validate_message_act_result(payload, result)


def test_message_act_prompt_rejects_recency_only_goal_binding() -> None:
    assert "精确 Goal 绑定必须同时满足" in MESSAGE_ACT_INSTRUCTIONS
    assert "销售复盘改期" in MESSAGE_ACT_INSTRUCTIONS
    assert "禁止以最近一条任务兜底" in MESSAGE_ACT_INSTRUCTIONS


def test_parse_normalizes_epistemic_status_as_a_separate_fact() -> None:
    repairs: list[str] = []
    parsed = _parse_output(json.dumps({
        "schema_version": "1.0",
        "message_results": [{
            "message_id": "m-current",
            "sequence": 3,
            "message_acts": [{
                "act_type": "request",
                "semantic_kind": "informational_query",
                "operation": "open",
                "link_type": "new_goal",
                "link_id": None,
                "goal_key": "deepseek_v4_release",
                "goal": "核验 DeepSeek V4 正式版是否发布",
                "fact_updates": [{
                    "key": "event_claim",
                    "value": "听说 DeepSeek V4 正式版已发布",
                    "epistemic_status": "unverified",
                }],
                "requested_effect": "read_only",
                "durability": "session",
                "required_capabilities": [],
                "evidence_message_ids": ["m-current"],
                "confidence": 0.9,
            }],
        }],
    }, ensure_ascii=False), repairs)

    facts = parsed.message_results[0].message_acts[0].fact_updates
    assert [(fact.key, fact.value) for fact in facts] == [
        ("event_claim", "听说 DeepSeek V4 正式版已发布"),
        ("epistemic_status", "unverified"),
    ]
    assert repairs == ["normalized_fact_epistemic_status:m-current"]


def test_parse_projects_answer_primary_act_to_fact_update_without_retry() -> None:
    canonicalizations: list[str] = []
    parsed = _parse_output(json.dumps({
        "schema_version": "1.0",
        "message_results": [{
            "message_id": "m-current",
            "sequence": 3,
            "primary_act_analysis": {
                "primary_act": "answer",
                "predicate": "提供",
                "object": "租户信息",
                "modifiers": [],
                "immediate_execution": False,
                "evidence_spans": ["测试租户 tenant-sandbox"],
            },
            "message_acts": [{
                "act_type": "answer",
                "semantic_kind": "diagnostic_request",
                "operation": "resolve",
                "link_type": "goal",
                "link_id": "goal-query",
                "goal_key": "access_help",
                "goal": "提供权限排查所需信息",
                "fact_updates": [{
                    "key": "tenant",
                    "value": "tenant-sandbox",
                    "task_field": "null",
                }],
                "requested_effect": "read_only",
                "durability": "session",
                "required_capabilities": [],
                "evidence_message_ids": ["m-current"],
                "confidence": 0.95,
            }],
            "execution_decision": {
                "action": "skip",
                "request_target": "human_group",
                "addressing_basis": "group_human_question",
                "kind": "none",
                "context_mode": "full_context",
                "reason_codes": [],
                "reason": "human answer",
                "confidence": 0.95,
            },
        }],
    }, ensure_ascii=False), canonicalizations)

    assert parsed.message_results[0].primary_act_analysis.primary_act == "fact_update"
    assert "primary_act_alias:answer->fact_update:m-current" in canonicalizations
    assert parsed.message_results[0].message_acts[0].fact_updates[0].task_field is None
    assert "task_field_null_alias:m-current" in canonicalizations


def test_parse_projects_inform_primary_act_to_fact_update_without_retry() -> None:
    canonicalizations: list[str] = []
    parsed = _parse_output(json.dumps({
        "schema_version": "1.0",
        "message_results": [{
            "message_id": "m-current",
            "sequence": 3,
            "primary_act_analysis": {
                "primary_act": "inform",
                "predicate": "提供",
                "object": "租户信息",
                "modifiers": [],
                "immediate_execution": False,
                "evidence_spans": ["测试租户 tenant-sandbox"],
            },
            "message_acts": [{
                "act_type": "answer",
                "semantic_kind": "diagnostic_request",
                "operation": "resolve",
                "link_type": "goal",
                "link_id": "goal-query",
                "goal_key": "access_help",
                "goal": "提供权限排查所需信息",
                "fact_updates": [{"key": "tenant", "value": "tenant-sandbox"}],
                "requested_effect": "read_only",
                "durability": "session",
                "required_capabilities": [],
                "evidence_message_ids": ["m-current"],
                "confidence": 0.95,
            }],
            "execution_decision": {
                "action": "skip",
                "request_target": "human_group",
                "addressing_basis": "group_human_question",
                "kind": "none",
                "context_mode": "full_context",
                "reason_codes": [],
                "reason": "human answer",
                "confidence": 0.95,
            },
        }],
    }, ensure_ascii=False), canonicalizations)

    assert parsed.message_results[0].primary_act_analysis.primary_act == "fact_update"
    assert "primary_act_alias:inform->fact_update:m-current" in canonicalizations


def test_recovery_preserves_business_semantics_and_discards_execution_authority() -> None:
    output = json.dumps({
        "schema_version": "1.0",
        "message_results": [{
            "message_id": "m-current",
            "sequence": 3,
            "primary_act_analysis": {
                "primary_act": "execute_request",
                "predicate": "形成",
                "object": "报告",
                "modifiers": [],
                "immediate_execution": True,
                "evidence_spans": ["形成报告"],
            },
            "message_acts": [{
                "act_type": "request",
                "semantic_kind": "durable_work",
                "operation": "open",
                "link_type": "new_goal",
                "link_id": None,
                "goal_key": "report",
                "goal": "形成报告",
                "fact_updates": [],
                "requested_effect": "reversible",
                "durability": "durable",
                "required_capabilities": [],
                "evidence_message_ids": ["m-current"],
                "confidence": 0.9,
            }],
            "execution_decision": {
                "action": "execute_agent",
                "request_target": "human_group",
                "addressing_basis": "group_human_question",
                "kind": "durable",
                "context_mode": "full_context",
                "reason_codes": [],
                "reason": "conflicting projection",
                "confidence": 0.9,
            },
        }],
    }, ensure_ascii=False)
    exc = StructuredOutputError(
        "schema validation failed",
        category="schema_validation_error",
        response_meta={},
        output_text=output,
    )

    recovered, repairs = recover_message_act_semantics(_payload("形成报告"), exc)

    assert recovered is not None
    item = recovered.message_results[0]
    assert item.message_acts[0].semantic_kind == "durable_work"
    assert item.execution_decision.action == "skip"
    assert item.primary_act_analysis.primary_act == "work_request"
    assert "recovered_message_acts_with_execution_fail_closed" in repairs


def test_parse_moves_single_act_fields_misnested_at_message_level() -> None:
    repairs: list[str] = []
    parsed = _parse_output(json.dumps({
        "schema_version": "1.0",
        "message_results": [{
            "message_id": "m-current",
            "sequence": 3,
            "requested_effect": "reversible",
            "durability": "durable",
            "required_capabilities": ["report_generation"],
            "evidence_message_ids": ["m-current"],
            "confidence": 0.91,
            "message_acts": [{
                "act_type": "request",
                "semantic_kind": "durable_work",
                "operation": "open",
                "link_type": "new_goal",
                "link_id": None,
                "goal_key": "report_delivery",
                "goal": "形成并交付报告",
                "fact_updates": [],
            }],
        }],
    }, ensure_ascii=False), repairs)

    act = parsed.message_results[0].message_acts[0]
    assert act.requested_effect == "reversible"
    assert act.durability == "durable"
    assert act.required_capabilities == ["report_generation"]
    assert repairs == ["moved_message_level_act_fields:m-current"]


def _result(act: MessageAct) -> MessageActBatchResult:
    return MessageActBatchResult(
        schema_version="1.0",
        message_results=[MessageActItem(
            message_id="m-current",
            sequence=3,
            message_acts=[act],
            primary_act_analysis=PrimaryActAnalysis(),
        )],
    )


def test_goal_evidence_is_valid_historical_message_act_evidence() -> None:
    result = _result(MessageAct(
        act_type="inform",
        semantic_kind="informational_query",
        operation="refine",
        link_type="goal",
        link_id="goal-query",
        goal_key="channel-result",
        evidence_message_ids=["m-current", "m-historical"],
        confidence=0.9,
    ))

    validate_message_act_result(_payload(), result)


def test_unknown_historical_message_act_evidence_still_fails_closed() -> None:
    result = _result(MessageAct(
        act_type="inform",
        semantic_kind="informational_query",
        operation="refine",
        link_type="goal",
        link_id="goal-query",
        goal_key="channel-result",
        evidence_message_ids=["m-current", "m-invented"],
        confidence=0.9,
    ))

    with pytest.raises(ValueError, match="unknown_act_evidence"):
        validate_message_act_result(_payload(), result)


def test_repairs_blank_key_and_resolves_reported_information_result() -> None:
    result = _result(MessageAct(
        act_type="inform",
        semantic_kind="informational_query",
        operation="refine",
        link_type="goal",
        link_id="goal-query",
        goal_key=None,
        required_capabilities=["audience_research"],
        evidence_message_ids=["m-current"],
        confidence=0.9,
    ))
    repairs: list[str] = []

    repair_message_act_result(_payload("去年数据粗看完了：公众号成交率更高。"), result, repairs)

    act = result.message_results[0].message_acts[0]
    assert act.act_type == "answer"
    assert act.operation == "resolve"
    assert act.required_capabilities == []
    assert "removed_inferred_capabilities_from_query_reply:m-current" in repairs
    assert "resolved_information_query_from_result_report:m-current" in repairs


def test_batch_envelope_restores_server_sequence_and_order() -> None:
    payload = {
        **_payload(),
        "messages": [
            {
                "message_id": "m-1",
                "sequence": 9,
                "current_message": {"id": "m-1", "text": "第一条"},
            },
            {
                "message_id": "m-2",
                "sequence": 11,
                "current_message": {"id": "m-2", "text": "第二条"},
            },
        ],
    }
    result = MessageActBatchResult(
        schema_version="1.0",
        message_results=[
            MessageActItem(message_id="m-2", sequence=11, message_acts=[]),
            MessageActItem(message_id="m-1", sequence=11, message_acts=[]),
        ],
    )
    repairs: list[str] = []

    repair_message_act_result(payload, result, repairs)
    validate_message_act_result(payload, result)

    assert [item.message_id for item in result.message_results] == ["m-1", "m-2"]
    assert [item.sequence for item in result.message_results] == [9, 11]
    assert "message_act_envelope:restored_input_order" in repairs
    assert "message_act_envelope:restored_sequence:m-1" in repairs


def test_provider_parser_repairs_blank_new_goal_key_before_validation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_structured_skill(_payload: dict, **kwargs):
        assert kwargs["retry_limit"] == 1
        raw = json.dumps({
            "schema_version": "1.0",
            "message_results": [{
                "message_id": "m-current",
                "sequence": 3,
                "message_acts": [{
                    "act_type": "request",
                    "semantic_kind": "business_lookup",
                    "operation": "open",
                    "link_type": "new_goal",
                    "link_id": None,
                    "goal_key": "",
                    "goal": "查询订单",
                    "fact_updates": [],
                    "requested_effect": "read_only",
                    "durability": "session",
                    "required_capabilities": [],
                    "evidence_message_ids": ["m-current"],
                    "confidence": 0.9,
                }],
            }],
        })
        return kwargs["parse_output"](raw), {}

    monkeypatch.setattr(
        "gmagent.message_act_skill.run_structured_skill",
        fake_structured_skill,
    )

    result, meta = asyncio.run(run_message_act_skill(
        _payload("帮我查询订单"),
        force_mock=False,
        model="deepseek:deepseek-v4-flash",
    ))

    act = result.message_results[0].message_acts[0]
    assert act.goal_key == "business_lookup-m-current-1"
    assert meta["semantic_normalizations"] == [
        "filled_blank_goal_key:m-current:1"
    ]
    assert "schema_repairs" not in meta


@pytest.mark.parametrize("link_id", ["contract-lookup", "m-open"])
def test_batch_accepts_semantic_link_to_goal_opened_earlier(link_id: str) -> None:
    payload = {
        "messages": [
            {"message_id": "m-open", "sequence": 1},
            {"message_id": "m-refine", "sequence": 2},
        ],
        "recent_messages": [],
        "goal_state_summary": {"goal_tracks": []},
    }
    result = MessageActBatchResult(
        schema_version="1.0",
        message_results=[
            MessageActItem(
                message_id="m-open",
                sequence=1,
                message_acts=[MessageAct(
                    act_type="request",
                    semantic_kind="business_lookup",
                    operation="open",
                    link_type="new_goal",
                    goal_key="contract_lookup",
                    goal="查询合同",
                    evidence_message_ids=["m-open"],
                    confidence=0.9,
                )],
            ),
            MessageActItem(
                message_id="m-refine",
                sequence=2,
                message_acts=[MessageAct(
                    act_type="inform",
                    semantic_kind="business_lookup",
                    operation="refine",
                    link_type="goal",
                    link_id=link_id,
                    goal_key="contract_lookup",
                    goal="查询合同",
                    evidence_message_ids=["m-refine"],
                    confidence=0.85,
                )],
            ),
        ],
    )

    validate_message_act_result(payload, result)


def test_non_work_social_coordination_is_normalized_without_opening_goal() -> None:
    result = _result(MessageAct(
        act_type="request",
        semantic_kind="coordination",
        operation="open",
        link_type="new_goal",
        goal_key="coffee_share",
        goal="楼下咖啡第二杯半价，找人一起拼单",
        requested_effect="none",
        durability="session",
        evidence_message_ids=["m-current"],
        confidence=0.91,
    ))
    repairs: list[str] = []

    repair_message_act_result(
        _payload("楼下咖啡第二杯半价，有没有人一起拼单？"),
        result,
        repairs,
    )

    act = result.message_results[0].message_acts[0]
    assert act.act_type == "social"
    assert act.semantic_kind == "none"
    assert act.link_type == "none"
    assert act.goal_key is None
    assert repairs == ["normalized_non_work_social_coordination:m-current:1"]


def test_work_coordination_is_not_normalized_as_social() -> None:
    result = _result(MessageAct(
        act_type="question",
        semantic_kind="coordination",
        operation="open",
        link_type="new_goal",
        goal_key="release_meeting",
        goal="明天下午开发布复盘会议，确认谁参加",
        requested_effect="none",
        durability="session",
        evidence_message_ids=["m-current"],
        confidence=0.91,
    ))
    repairs: list[str] = []

    repair_message_act_result(
        _payload("明天下午开发布复盘会议，谁一起参加？"),
        result,
        repairs,
    )

    act = result.message_results[0].message_acts[0]
    assert act.semantic_kind == "coordination"
    assert act.link_type == "new_goal"
    assert repairs == []


def test_primary_execute_request_is_repaired_to_work_request_when_execution_skips() -> None:
    result = MessageActBatchResult(
        schema_version="1.0",
        message_results=[MessageActItem(
            message_id="m-current",
            sequence=3,
            primary_act_analysis=PrimaryActAnalysis(
                primary_act="execute_request",
                predicate="给出",
                object="推荐",
                modifiers=[
                    "区分短期试点和长期核心服务",
                    "不要只给一个绝对答案",
                ],
                immediate_execution=True,
                evidence_spans=["给出推荐"],
            ),
            execution_decision=ModelExecutionDecision(
                action="skip",
                request_target="unspecified",
                addressing_basis="none",
                kind="none",
            ),
        )],
    )

    repairs: list[str] = []
    repair_message_act_result(
        _payload("给出推荐前先区分短期试点和长期核心服务，不要只给一个绝对答案。"),
        result,
        repairs,
    )
    validate_message_act_result(_payload(), result)
    assert result.message_results[0].primary_act_analysis.primary_act == "none"
    assert repairs == ["separated_work_request_from_agent_execution:m-current"]


def test_primary_execute_request_accepts_consistent_execute_agent_decision() -> None:
    result = MessageActBatchResult(
        schema_version="1.0",
        message_results=[MessageActItem(
            message_id="m-current",
            sequence=3,
            primary_act_analysis=PrimaryActAnalysis(
                primary_act="execute_request",
                predicate="给出",
                object="推荐",
                modifiers=[
                    "区分短期试点和长期核心服务",
                    "不要只给一个绝对答案",
                ],
                immediate_execution=True,
                evidence_spans=["给出推荐"],
            ),
            message_acts=[MessageAct(
                act_type="request",
                semantic_kind="informational_query",
                operation="open",
                link_type="new_goal",
                goal_key="short_and_long_term_recommendation",
                goal="分别给出短期试点和长期核心服务推荐",
                requested_effect="read_only",
                evidence_message_ids=["m-current"],
                confidence=0.95,
            )],
            execution_decision=ModelExecutionDecision(
                action="execute_agent",
                request_target="agent",
                addressing_basis="explicit_assistant_request",
                kind="query",
                context_mode="full_context",
            ),
        )],
    )

    validate_message_act_result(
        _payload("给出推荐前先区分短期试点和长期核心服务，不要只给一个绝对答案。"),
        result,
    )


def test_request_act_can_be_repaired_from_constraint_to_work_request() -> None:
    result = MessageActBatchResult(
        schema_version="1.0",
        message_results=[MessageActItem(
            message_id="m-current",
            sequence=3,
            primary_act_analysis=PrimaryActAnalysis(
                primary_act="constraint_update",
                predicate="给出",
                object="推荐",
                immediate_execution=False,
                evidence_spans=["给出推荐"],
            ),
            message_acts=[MessageAct(
                act_type="request",
                semantic_kind="durable_work",
                operation="open",
                link_type="new_goal",
                goal_key="recommendation",
                goal="给出推荐",
                evidence_message_ids=["m-current"],
            )],
            execution_decision=ModelExecutionDecision(
                action="skip",
                request_target="agent",
                addressing_basis="explicit_assistant_request",
            ),
        )],
    )

    with pytest.raises(ValueError, match="primary_act_message_act_conflict"):
        validate_message_act_result(_payload(), result)

    repairs: list[str] = []
    repair_message_act_result(_payload(), result, repairs)
    validate_message_act_result(_payload(), result)
    assert result.message_results[0].primary_act_analysis.primary_act == "work_request"


def test_human_group_request_does_not_authorize_agent_execution() -> None:
    result = MessageActBatchResult(
        schema_version="1.0",
        message_results=[MessageActItem(
            message_id="m-current",
            sequence=3,
            primary_act_analysis=PrimaryActAnalysis(
                primary_act="none",
            ),
            message_acts=[MessageAct(
                act_type="request",
                semantic_kind="coordination",
                operation="open",
                link_type="new_goal",
                goal_key="human_followup",
                goal="Ask the channel owner to follow up.",
                evidence_message_ids=["m-current"],
            )],
            execution_decision=ModelExecutionDecision(
                action="skip",
                request_target="human_group",
                addressing_basis="group_human_question",
            ),
        )],
    )

    validate_message_act_result(_payload(), result)


def test_execution_advice_is_typed_without_authorizing_dispatch() -> None:
    result = MessageActBatchResult(
        schema_version="1.0",
        message_results=[MessageActItem(
            message_id="m-current",
            sequence=3,
            primary_act_analysis=PrimaryActAnalysis(
                primary_act="execution_advice_request",
                predicate="给出",
                object="执行建议",
                immediate_execution=False,
                evidence_spans=["请先给出执行建议"],
            ),
            message_acts=[MessageAct(
                act_type="request",
                semantic_kind="durable_work",
                operation="confirm",
                link_type="goal",
                link_id="goal-existing",
                goal="新用户激活漏斗看板",
                evidence_message_ids=["m-current"],
            )],
            execution_decision=ModelExecutionDecision(
                action="skip",
                request_target="agent",
                addressing_basis="explicit_assistant_request",
                kind="advice",
                context_mode="full_context",
            ),
        )],
    )
    payload = _payload(
        "信息已经齐了，可以交给合适的 Agent 执行，请先给出执行建议。"
    )
    payload["goal_state_summary"] = {
        "goal_tracks": [{
            "id": "goal-existing",
            "status": "open",
            "evidence_message_ids": [],
        }],
    }

    validate_message_act_result(payload, result)
