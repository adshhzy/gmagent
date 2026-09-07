from __future__ import annotations

import pytest
from pydantic import ValidationError

from gmagent.engine import GMAgentEngine
from gmagent.direct_reply import delivery_policy_for_execution, select_model_direct_reply
from gmagent.orchestration_contract import (
    ContextPolicy,
    IntentPolicyDecision,
    OrchestrationIntentEvaluationRequest,
)
from gmagent.orchestration_evaluation_service import (
    OrchestrationEvaluationService,
    _IntentAnalysis,
    _decide_execution_policy,
    _preload_recent_messages,
    _primary_task,
    _resolve_named_agent_vocative,
    _select_context_policy,
    _select_context_requirement,
)


def _request(
    text: str,
    *,
    mention_route: str = "none",
    mentioned_agent_ids: list[str] | None = None,
    mentioned_human_ids: list[str] | None = None,
    addressing_mode: str = "none",
    no_mention: bool = True,
    continuation: dict | None = None,
    members: list[dict] | None = None,
    timestamp: str = "2026-09-05T02:30:00Z",
    direct_reply_enabled: bool = True,
    direct_conversation: bool = False,
) -> OrchestrationIntentEvaluationRequest:
    return OrchestrationIntentEvaluationRequest(
        event={
            "eventId": "event-1",
            "conversation": {"id": "channel-1", "name": "test"},
            "messageId": "post-1",
            "sender": {"id": "alice", "displayName": "Alice", "actorType": "human"},
            "content": {"text": text, "mentions": mentioned_agent_ids or []},
            "timestamp": timestamp,
        },
        members=members or [
            {
                "id": "agent-1",
                "displayName": "Test Agent",
                "actorType": "agent",
                "metadata": {"capabilities": ["documents", "analysis"]},
            }
        ],
        routing_hints={
            "mentionRoute": mention_route,
            "mentionedAgentIds": mentioned_agent_ids or [],
            "mentionedHumanIds": mentioned_human_ids or [],
            "addressingMode": addressing_mode,
            "groupIntentRecognitionPolicy": 1 if no_mention else 0,
            "directReplyEnabled": direct_reply_enabled,
            "directConversation": direct_conversation,
        },
        continuation_candidate=continuation,
    )


def _model_execution(
    action: str = "skip",
    *,
    kind: str = "none",
    reason_codes: list[str] | None = None,
    context_mode: str = "current_message_only",
    confidence: float = 0.95,
) -> dict:
    return {
        "action": action,
        "kind": kind,
        "context_mode": context_mode,
        "reason_codes": reason_codes or [f"model_{action}"],
        "reason": "test model execution verdict",
        "confidence": confidence,
    }


def _policy(
    request: OrchestrationIntentEvaluationRequest,
    *,
    intent: dict | None = None,
    model_execution: dict | None = None,
    prefilter: dict | None = None,
    routing: dict | None = None,
    safety: dict | None = None,
):
    return _decide_execution_policy(
        request=request,
        intent=intent or {},
        safety=safety,
        model_execution_decision=(
            model_execution if model_execution is not None else _model_execution()
        ),
        prefilter=prefilter,
        routing=routing,
    )


def test_routing_hints_use_canonical_group_intent_policy():
    request = _request("请生成一份测试报告", no_mention=True)

    assert request.routing_hints.group_intent_recognition_policy == 1


def test_routing_hints_reject_legacy_no_mention_switch():
    with pytest.raises(ValidationError, match="noMentionSchedulingEnabled is not supported"):
        OrchestrationIntentEvaluationRequest(
            event={
                "eventId": "event-legacy",
                "conversation": {"id": "channel-1", "name": "test"},
                "messageId": "post-legacy",
                "sender": {
                    "id": "alice",
                    "displayName": "Alice",
                    "actorType": "human",
                },
                "content": {"text": "请生成一份测试报告", "mentions": []},
            },
            routing_hints={"noMentionSchedulingEnabled": True},
        )


def test_context_requirement_expands_broad_cross_channel_progress_request():
    request = _request("汇总我负责的所有事情进展")
    requirement = _select_context_requirement(
        request.event,
        {
            "context_requirement": {
                "retrieval_scope": "cross_channel",
                "query_class": "status_overview",
                "dimensions": ["status", "blockers"],
                "search_queries": ["负责事项 当前状态 阻塞"],
                "reason_codes": ["broad_responsibility_scope"],
            }
        },
    )

    assert requirement.retrieval_scope == "cross_channel"
    assert requirement.query_class == "status_overview"
    assert requirement.dimensions == ["status", "blockers"]
    assert request.event.content.text in requirement.search_queries


def test_context_requirement_keeps_ordinary_followup_in_current_scope():
    request = _request("把这个文件名改一下")
    requirement = _select_context_requirement(request.event, {})

    assert requirement.retrieval_scope == "current_scope"
    assert requirement.retrieval_strategy == "current_only"


def test_context_requirement_treats_named_copy_delivery_as_historical_lookup():
    request = _request("\u628a\u9524\u5b50\u624b\u673a\u65b0\u54c1\u53d1\u5e03\u4f1a\u7684\u6587\u6848\u53d1\u6211\u4e00\u4e0b")
    requirement = _select_context_requirement(request.event, {})

    assert requirement.retrieval_scope == "cross_channel"
    assert requirement.retrieval_strategy == "current_then_cross"
    assert requirement.query_type == "deliverable_lookup"
    assert requirement.expected_evidence == "text_or_artifact"


def test_context_requirement_uses_cross_only_for_fact_told_elsewhere():
    request = _request("\u6211\u5728\u5176\u4ed6\u5730\u65b9\u544a\u8bc9\u4f60\u7684\u6211\u7684\u751f\u65e5\u662f\u591a\u5c11")
    requirement = _select_context_requirement(
        request.event,
        {"context_requirement": {"retrieval_scope": "current_scope"}},
    )

    assert requirement.retrieval_scope == "cross_channel"
    assert requirement.retrieval_strategy == "cross_only"
    assert requirement.source_scope == "auto"
    assert requirement.source_hint == "other"
    assert requirement.query_type == "personal_fact_lookup"
    assert requirement.expected_evidence == "fact"
    assert requirement.search_queries[1] == "\u751f\u65e5"
    assert "explicit_external_history_source" in requirement.reason_codes


def test_context_requirement_uses_current_then_cross_for_unspecified_history():
    request = _request("上次我告诉你的电子屏项目最近进展是什么？")
    requirement = _select_context_requirement(request.event, {})

    assert requirement.retrieval_scope == "cross_channel"
    assert requirement.retrieval_strategy == "current_then_cross"
    assert requirement.source_scope == "auto"
    assert requirement.query_class == "historical_lookup"


def test_context_requirement_recognizes_english_historical_conversations():
    request = _request("summarize ORION evidence from my historical conversations")
    requirement = _select_context_requirement(request.event, {})

    assert requirement.retrieval_scope == "cross_channel"
    assert requirement.retrieval_strategy == "current_then_cross"
    assert requirement.source_scope == "auto"
    assert requirement.query_class == "historical_lookup"


def test_context_requirement_uses_local_first_for_implicit_work_record_lookup():
    request = _request("我们最终的技术选型是什么？")
    requirement = _select_context_requirement(request.event, {})

    assert requirement.retrieval_strategy == "current_then_cross"
    assert requirement.source_scope == "auto"
    assert requirement.query_class == "historical_lookup"


def test_context_requirement_limits_explicit_named_channel():
    request = _request("给我在电子屏群聊里用户提到的蓝区上线规范，不要文档里的")
    requirement = _select_context_requirement(request.event, {})

    assert requirement.retrieval_strategy == "cross_only"
    assert requirement.source_scope == "channel"
    assert requirement.source_channel_names == ["电子屏"]
    assert requirement.query_class == "channel_content"
    assert requirement.content_scope == "human_messages_only"
    assert not any("项目进展" in query for query in requirement.search_queries[1:])


def test_context_requirement_requests_all_duplicate_named_channels() -> None:
    request = _request("两个测试群2分别聊了什么")
    requirement = _select_context_requirement(request.event, {})

    assert requirement.source_channel_names == ["测试群2"]
    assert requirement.source_channel_mode == "all_matches"
    assert requirement.retrieval_strategy == "cross_only"
    assert requirement.query_class == "channel_content"


def test_context_requirement_limits_explicit_slug_channel_without_preposition():
    request = _request(
        "Find COSMOS_HOT_EVIDENCE in xhot-123 channel; answer only from that channel"
    )
    requirement = _select_context_requirement(request.event, {})

    assert requirement.retrieval_strategy == "cross_only"
    assert requirement.source_scope == "channel"
    assert requirement.source_channel_names == ["xhot-123"]


def test_context_requirement_limits_explicit_direct_message():
    request = _request("查一下我在私聊里告诉你的蓝区上线规范")
    requirement = _select_context_requirement(request.event, {})

    assert requirement.retrieval_strategy == "cross_only"
    assert requirement.source_scope == "direct"
    assert requirement.source_channel_names == []


def test_context_requirement_keeps_mixed_group_and_direct_sources_open():
    request = _request(
        "@zqq_hermes \u8bf7\u6c47\u603b\u4f60\u8d1f\u8d23\u7684\u6240\u6709\u4e8b\u60c5\u8fdb\u5c55\uff0c"
        "\u91cd\u70b9\u5305\u62ec\u5317\u8fb0\u3001\u5357\u661f\u548c\u6211\u5728\u79c1\u804a\u91cc\u8bf4\u7684\u91c7\u8d2d\u5408\u540c\uff1b"
        "\u4e5f\u770b\u770b\u5176\u4ed6\u76f8\u5173\u7fa4\u804a\u3002"
    )
    requirement = _select_context_requirement(request.event, {})

    assert requirement.retrieval_scope == "cross_channel"
    assert requirement.retrieval_strategy == "current_plus_cross"
    assert requirement.source_scope == "auto"
    assert requirement.source_channel_names == []
    assert "mixed_group_and_requester_direct_sources" in requirement.reason_codes


def test_channel_name_extraction_does_not_cross_clause_punctuation():
    request = _request(
        "\u6211\u5728\u79c1\u804a\u91cc\u8bf4\u7684\u91c7\u8d2d\u5408\u540c\uff1b"
        "\u4e5f\u770b\u770b\u5176\u4ed6\u76f8\u5173\u7fa4\u804a"
    )
    requirement = _select_context_requirement(request.event, {})

    assert requirement.source_scope == "auto"
    assert requirement.source_channel_names == []


@pytest.mark.parametrize(
    "text",
    [
        "请告诉我现在群里都有哪些需求",
        "###123&& 帮我统计一下群里的所有需求～～～",
    ],
)
def test_current_channel_history_aggregation_requires_full_context(text: str):
    request = _request(text)
    policy = _select_context_policy(
        request.event,
        "query",
        {"effect": "read_only"},
        requested_mode="current_message_only",
    )

    assert policy.mode == "full_context"
    assert "current_channel_history_aggregation" in policy.reason_codes


def test_context_requirement_detects_chinese_broad_scope_without_model_help():
    request = _request(
        "\u6c47\u603b\u4f60\u8d1f\u8d23\u7684\u6240\u6709\u4e8b\u60c5\u8fdb\u5c55"
    )
    requirement = _select_context_requirement(
        request.event,
        {
            "retrieval_scope": "current_scope",
            "retrieval_query": "\u5f53\u524d\u5bf9\u8bdd",
        },
    )

    assert requirement.retrieval_scope == "cross_channel"
    assert requirement.query_class == "responsibility_overview"
    assert "explicit_broad_responsibility_request" in requirement.reason_codes
    assert any("\u9879\u76ee\u8fdb\u5c55" in query for query in requirement.search_queries)


@pytest.mark.parametrize(
    "text",
    [
        "明天上午的大会议室有人预订了吗？",
        "咖啡机今天是不是没有咖啡豆了？",
        "周末园区停车场是不是维护？",
    ],
)
def test_ordinary_group_questions_do_not_authorize_agent_execution(text: str):
    decision, kind = _policy(_request(text))
    assert decision.execution_action == "skip"
    assert decision.reason_codes == ["model_skip"]
    assert kind == "none"


@pytest.mark.parametrize(
    "text",
    [
        "上线前要有全量功能测试报告。",
        "上线前要构建监控看板和告警能力。",
        "上线前要做完压力测试和稳定性测试。",
        "上线前部署架构要具备无损升级能力。",
        "上线必须整改完安全红线类风险项。",
    ],
)
def test_normative_statements_are_state_only(text: str):
    intent = {
        "task_events": [{"operation": "propose_update"}],
        "gm_agent_decision": {"action": "silence"},
    }
    decision, kind = _policy(_request(text), intent=intent)
    assert decision.state_action == "propose"
    assert decision.communication_action == "silence"
    assert decision.execution_action == "skip"
    assert kind == "none"


def test_task_event_and_legacy_model_dispatch_cannot_override_model_skip():
    intent = {
        "message_acts": [{"act_type": "question", "semantic_kind": "business_lookup"}],
        "task_events": [{"operation": "create"}],
        "gm_agent_decision": {"action": "create_agent_task", "external_action": "dispatch_agent"},
    }
    decision, _ = _policy(_request("咖啡机今天是不是没有咖啡豆了？"), intent=intent)
    assert decision.state_action == "record"
    assert decision.execution_action == "skip"


def test_explicit_no_mention_request_authorizes_execution():
    request = _request("帮我总结上面讨论的上线规范，输出 Excel 表格")
    intent = {"message_acts": [{"semantic_kind": "transformation_request"}]}
    decision, kind = _policy(
        request,
        intent=intent,
        model_execution=_model_execution(
            "execute_agent",
            kind="durable",
            context_mode="full_context",
            reason_codes=["explicit_execution_request"],
        ),
    )
    assert decision.execution_action == "execute"
    assert decision.reason_codes == ["explicit_execution_request"]
    assert kind == "durable"


def test_explicit_request_with_normative_context_authorizes_execution():
    request = _request(
        "请依据之前的 SCREENV1、GATE30、ROLLBACK5 和蓝区上线规范，"
        "结合当前频道信息生成《电子屏V1上线作战表.xlsx》。"
        "表格覆盖上线前检查、灰度发布、全量发布、监控观察和回滚五个阶段，"
        "并把文件上传。"
    )
    intent = {
        "message_acts": [{"semantic_kind": "one_shot_action"}],
        "task_events": [{"operation": "require_confirmation"}],
    }
    decision, kind = _policy(
        request,
        intent=intent,
        model_execution=_model_execution(
            "execute_agent",
            kind="durable",
            context_mode="full_context",
            reason_codes=["explicit_execution_request"],
        ),
    )
    assert decision.execution_action == "execute"
    assert decision.reason_codes == ["explicit_execution_request"]
    assert kind == "durable"


def test_generic_agent_vocative_with_concrete_deliverable_authorizes_execution():
    request = _request(
        "agent, 看看大家SCREENV1相关的项目讨论提到哪些要求，"
        "帮忙总结输出到文档电子屏SCREENV1.txt里"
    )
    intent = {
        "message_acts": [
            {
                "act_type": "request",
                "semantic_kind": "transformation_request",
            }
        ]
    }
    decision, kind = _policy(
        request,
        intent=intent,
        model_execution=_model_execution(
            "execute_agent",
            kind="durable",
            context_mode="full_context",
            reason_codes=["explicit_agent_vocative_request"],
        ),
    )
    assert decision.execution_action == "execute"
    assert decision.reason_codes == ["explicit_agent_vocative_request"]
    assert kind == "durable"


def test_channel_agent_name_vocative_authorizes_execution():
    request = _request("Test Agent：看看上面的要求并生成文档")
    decision, kind = _policy(
        request,
        model_execution=_model_execution(
            "execute_agent",
            kind="durable",
            context_mode="full_context",
            reason_codes=["explicit_agent_vocative_request"],
        ),
    )
    assert decision.execution_action == "execute"
    assert decision.reason_codes == ["explicit_agent_vocative_request"]
    assert kind == "durable"


def test_casual_look_statement_without_agent_or_deliverable_still_skips():
    decision, kind = _policy(_request("大家看看这个新椅子，颜色还不错"))
    assert decision.execution_action == "skip"
    assert decision.reason_codes == ["model_skip"]
    assert kind == "none"


def test_object_request_for_existing_file_authorizes_execution():
    decision, kind = _policy(
        _request(
            "把电子屏项目 SCREENV1.txt 文件发我一下，"
            "我想看看我们之前讨论的内容是不是都实现了"
        ),
        model_execution=_model_execution(
            "execute_agent",
            kind="task_update",
            context_mode="full_context",
            reason_codes=["explicit_execution_request"],
        ),
    )
    assert decision.execution_action == "execute"
    assert decision.reason_codes == ["explicit_execution_request"]
    assert kind == "task_update"


def test_object_statement_without_deliverable_still_skips():
    decision, kind = _policy(_request("把温度调高一度看看"))
    assert decision.execution_action == "skip"
    assert decision.reason_codes == ["model_skip"]
    assert kind == "none"


def test_executable_message_act_becomes_structured_primary_task():
    task = _primary_task(
        {
            "message_acts": [
                {
                    "act_type": "request",
                    "semantic_kind": "transformation_request",
                    "goal": "总结群内SCREENV1相关要求",
                    "fact_updates": [
                        {"key": "deliverable", "value": "电子屏SCREENV1.txt"}
                    ],
                    "required_capabilities": ["general_execution"],
                    "evidence_message_ids": ["post-1"],
                }
            ]
        }
    )
    assert task == {
        "title": "总结群内SCREENV1相关要求",
        "objective": "总结群内SCREENV1相关要求",
        "deliverable": "电子屏SCREENV1.txt",
        "required_capabilities": ["general_execution"],
        "evidence_message_ids": ["post-1"],
    }


def test_explicit_agent_mention_authorizes_execution_even_for_question():
    request = _request(
        "@test-agent 明天会议室有人预订吗？",
        mention_route="single",
        mentioned_agent_ids=["agent-1"],
        addressing_mode="agent",
    )
    decision, kind = _policy(request)
    assert decision.execution_action == "execute"
    assert decision.reason_codes == ["explicit_agent_mention"]
    assert kind == "durable"


def test_human_mention_never_selects_an_agent():
    request = _request(
        "@bob 帮忙生成报告",
        mentioned_human_ids=["bob"],
        addressing_mode="human_only",
    )
    decision, kind = _policy(request)
    assert decision.execution_action == "skip"
    assert decision.reason_codes == ["human_mention_only"]
    assert kind == "none"


def test_explicit_continuation_authorizes_existing_task_update():
    request = _request(
        "继续修改上一份表格",
        continuation={"source_job_id": "job-1", "artifacts": [{"name": "report.xlsx"}]},
    )
    decision, kind = _policy(
        request,
        model_execution=_model_execution(
            "execute_agent",
            kind="task_update",
            context_mode="full_context",
            reason_codes=["explicit_task_continuation"],
        ),
    )
    assert decision.execution_action == "execute"
    assert decision.reason_codes == ["explicit_task_continuation"]
    assert kind == "task_update"


def test_domain_specific_follow_up_updates_existing_artifact():
    request = _request(
        "上线规范里面需要再增加1条，上线必须整改完安全红线类风险项",
        continuation={"source_job_id": "job-1", "artifacts": [{"name": "上线规范.xlsx"}]},
    )
    decision, kind = _policy(
        request,
        model_execution=_model_execution(
            "execute_agent",
            kind="task_update",
            context_mode="full_context",
            reason_codes=["explicit_task_continuation"],
        ),
    )
    assert decision.execution_action == "execute"
    assert decision.reason_codes == ["explicit_task_continuation"]
    assert kind == "task_update"


def test_prefilter_hard_skip_vetoes_model_execution():
    decision, kind = _policy(
        _request("收到"),
        model_execution=_model_execution("execute_agent", kind="query"),
        prefilter={"hardSkip": True},
        routing={"route": "drop"},
    )
    assert decision.execution_action == "skip"
    assert decision.reason_codes == ["prefilter_hard_skip"]
    assert kind == "none"


def test_request_words_cannot_override_model_skip():
    decision, kind = _policy(
        _request("请依据上线规范生成报告.xlsx"),
        model_execution=_model_execution(
            "skip",
            reason_codes=["human_conversation_only"],
        ),
    )
    assert decision.execution_action == "skip"
    assert decision.reason_codes == ["human_conversation_only"]
    assert kind == "none"


def test_no_mention_disabled_vetoes_model_execution():
    decision, kind = _policy(
        _request("生成报告", no_mention=False),
        model_execution=_model_execution("execute_agent", kind="durable"),
    )
    assert decision.execution_action == "skip"
    assert decision.reason_codes == ["no_mention_scheduling_disabled"]
    assert kind == "none"


def test_safety_escalation_vetoes_model_execution():
    decision, kind = _policy(
        _request("执行危险操作"),
        model_execution=_model_execution("execute_agent", kind="durable"),
        safety={"action": "escalate"},
    )
    assert decision.execution_action == "reject"
    assert decision.reason_codes == ["safety_escalation"]
    assert kind == "none"


@pytest.mark.asyncio
async def test_v2_contract_exposes_single_policy_decision():
    service = OrchestrationEvaluationService(force_mock=True)
    response = await service.decide(_request("帮我生成一份测试报告"))
    assert response.action == "execute_agent"
    assert response.policy.execution_action == "execute"
    assert response.execution is not None
    assert response.model_dump(by_alias=True)["schemaVersion"] == "2.1"


def test_named_agent_vocative_resolves_unique_channel_member():
    request = _request(
        "质量agent，请告诉我现在是什么时间",
        no_mention=False,
        members=[
            {
                "id": "quality-bot-id",
                "displayName": "质量agent",
                "actorType": "agent",
                "metadata": {
                    "enabled": True,
                    "aliases": ["质量agent", "agent-quality-001"],
                },
            },
            {
                "id": "document-bot-id",
                "displayName": "文档agent",
                "actorType": "agent",
            },
        ],
    )

    resolution = _resolve_named_agent_vocative(request)

    assert resolution.matched is True
    assert resolution.agent_ids == ("quality-bot-id",)
    assert resolution.resolved_alias == "质量agent"


def test_named_agent_vocative_rejects_ambiguous_channel_name():
    members = [
        {
            "id": bot_id,
            "displayName": "质量agent",
            "actorType": "agent",
        }
        for bot_id in ("quality-bot-a", "quality-bot-b")
    ]
    resolution = _resolve_named_agent_vocative(
        _request("质量agent：检查测试结果", members=members)
    )

    assert resolution.matched is False
    assert resolution.invalid_reason == "named_agent_ambiguous"


def test_named_agent_vocative_is_not_arbitrary_substring_match():
    resolution = _resolve_named_agent_vocative(
        _request(
            "我们讨论一下质量agent化方案",
            members=[{
                "id": "quality-bot-id",
                "displayName": "质量agent",
                "actorType": "agent",
            }],
        )
    )

    assert resolution.matched is False


def test_named_agent_authorization_bypasses_generic_no_mention_switch():
    decision, kind = _decide_execution_policy(
        request=_request(
            "质量agent，请告诉我现在是什么时间",
            no_mention=False,
        ),
        intent={},
        safety=None,
        model_execution_decision=_model_execution(
            "execute_agent",
            kind="query",
        ),
        named_agent_authorized=True,
    )

    assert decision.execution_action == "execute"
    assert kind == "query"


@pytest.mark.asyncio
async def test_v2_contract_returns_named_agent_target_id():
    service = OrchestrationEvaluationService(force_mock=True)
    response = await service.decide(
        _request(
            "质量agent，请告诉我现在是什么时间",
            no_mention=False,
            members=[{
                "id": "quality-bot-id",
                "displayName": "质量agent",
                "actorType": "agent",
                "metadata": {"enabled": True},
            }],
        )
    )

    assert response.action == "direct_reply"
    assert response.execution is None
    assert response.reply_owner_agent_id == "quality-bot-id"
    assert response.direct_reply is not None
    assert response.direct_reply.kind == "time"


@pytest.mark.asyncio
async def test_explicit_greeting_returns_one_deterministic_direct_reply():
    service = OrchestrationEvaluationService(force_mock=True)
    response = await service.decide(
        _request(
            "@Test Agent 你好",
            mention_route="single",
            mentioned_agent_ids=["agent-1"],
            addressing_mode="agent",
            no_mention=False,
        )
    )

    assert response.action == "direct_reply"
    assert response.execution is None
    assert response.reply_owner_agent_id == "agent-1"
    assert response.direct_reply is not None
    assert response.direct_reply.kind == "greeting"
    assert response.delivery_policy.opening_ack is False


@pytest.mark.asyncio
async def test_private_identity_question_direct_replies_from_single_conversation_agent():
    service = OrchestrationEvaluationService(force_mock=True)
    response = await service.decide(
        _request("你是谁", no_mention=False, direct_conversation=True)
    )

    assert response.action == "direct_reply"
    assert response.reply_owner_agent_id == "agent-1"
    assert response.direct_reply is not None
    assert response.direct_reply.kind == "identity"
    assert response.direct_reply.text == (
        "我是Test Agent，一个 AI Agent。有什么可以帮你？"
    )
    assert "群里" not in response.direct_reply.text


@pytest.mark.asyncio
async def test_private_identity_question_uses_public_agents_identity():
    service = OrchestrationEvaluationService(force_mock=True)
    response = await service.decide(
        _request(
            "你是谁",
            no_mention=False,
            direct_conversation=True,
            members=[{
                "id": "assistant-bot",
                "displayName": "项目助手",
                "actorType": "agent",
                "metadata": {
                    "publicIdentity": {
                        "type": "ai_agent",
                        "platform": "Agents",
                        "description": "企业项目协作助手",
                        "capabilities": ["项目分析", "文档处理"],
                    }
                },
            }],
        )
    )

    assert response.action == "direct_reply"
    assert response.reply_owner_agent_id == "assistant-bot"
    assert response.direct_reply is not None
    assert response.direct_reply.text == (
        "我是项目助手，一个由 Agents 平台提供的 AI Agent，企业项目协作助手。"
    )
    assert "群里" not in response.direct_reply.text


@pytest.mark.asyncio
async def test_named_agent_weekday_preserves_hard_reply_owner():
    service = OrchestrationEvaluationService(force_mock=True)
    response = await service.decide(
        _request(
            "质量agent，今天星期几？",
            no_mention=False,
            members=[{
                "id": "quality-bot-id",
                "displayName": "质量agent",
                "actorType": "agent",
                "metadata": {"enabled": True},
            }],
            timestamp="2026-09-05T02:30:00Z",
        )
    )

    assert response.action == "direct_reply"
    assert response.reply_owner_agent_id == "quality-bot-id"
    assert response.direct_reply is not None
    assert response.direct_reply.kind == "weekday"
    assert response.direct_reply.text == "今天是星期六。"


@pytest.mark.asyncio
async def test_named_agent_greeting_without_separator_is_direct_addressing():
    service = OrchestrationEvaluationService(force_mock=True)
    response = await service.decide(
        _request(
            "小艺你好",
            no_mention=False,
            members=[{
                "id": "art-bot-id",
                "displayName": "小艺",
                "actorType": "agent",
                "metadata": {"enabled": True},
            }],
        )
    )

    assert response.action == "direct_reply"
    assert response.reply_owner_agent_id == "art-bot-id"
    assert response.direct_reply is not None
    assert response.direct_reply.kind == "greeting"


@pytest.mark.asyncio
async def test_nomention_arithmetic_uses_single_agent_without_creating_task():
    service = OrchestrationEvaluationService(force_mock=True)
    response = await service.decide(_request("计算 21 * 2", no_mention=True))

    assert response.action == "direct_reply"
    assert response.reply_owner_agent_id == "agent-1"
    assert response.direct_reply is not None
    assert response.direct_reply.text == "结果是 42。"


@pytest.mark.asyncio
async def test_bare_nomention_greeting_is_not_direct_replied():
    service = OrchestrationEvaluationService(force_mock=True)
    response = await service.decide(_request("你好", no_mention=True))

    assert response.action != "direct_reply"


@pytest.mark.asyncio
async def test_direct_reply_hint_disables_deterministic_fast_path():
    service = OrchestrationEvaluationService(force_mock=True)
    response = await service.decide(
        _request(
            "@Test Agent 你好",
            mention_route="single",
            mentioned_agent_ids=["agent-1"],
            addressing_mode="agent",
            no_mention=False,
            direct_reply_enabled=False,
        )
    )

    assert response.action != "direct_reply"


def test_query_execution_suppresses_opening_ack_without_becoming_direct_reply():
    policy = delivery_policy_for_execution("query")

    assert policy.mode == "single_final"
    assert policy.opening_ack is False
    assert policy.progress_visible is False


def test_model_can_fill_rule_gap_with_one_general_direct_reply():
    selection = select_model_direct_reply(
        _request(
            "@Test Agent 请简短解释 TCP 三次握手",
            mention_route="single",
            mentioned_agent_ids=["agent-1"],
            addressing_mode="agent",
            no_mention=False,
        ),
        target_agent_ids=("agent-1",),
        routing_source="explicit_agent_mention",
        model_execution_decision={
            "action": "direct_reply",
            "request_target": "agent",
            "addressing_basis": "explicit_agent_mention",
            "confidence": 0.97,
            "direct_reply_candidate": {
                "kind": "general_qa",
                "text": "TCP 三次握手用于确认双方收发能力并同步初始序列号。",
                "language": "zh",
                "requires_external_data": False,
                "requires_context": False,
                "confidence": 0.96,
            },
        },
    )

    assert selection is not None
    assert selection.owner_agent_id == "agent-1"
    assert selection.reply.decision_source == "model"
    assert selection.reply.answer_source == "model"
    assert selection.reply.kind == "general_qa"


def test_model_arithmetic_reply_recomputes_natural_language_expression():
    selection = select_model_direct_reply(
        _request(
            "Agent, calculate 43 * 17 and reply in one English sentence. "
            "MODEL_DIRECT_1788751808575",
        ),
        target_agent_ids=(),
        routing_source="none",
        model_execution_decision={
            "action": "direct_reply",
            "request_target": "agent",
            "addressing_basis": "agent_vocative",
            "confidence": 0.98,
            "direct_reply_candidate": {
                "kind": "arithmetic",
                # Deliberately wrong: arithmetic output must be recomputed
                # from the user's expression, never trusted from model text.
                "text": "The result is 700.",
                "language": "en",
                "requires_external_data": False,
                "requires_context": False,
                "confidence": 0.99,
            },
        },
    )

    assert selection is not None
    assert selection.reply.text == "The result is 731."
    assert selection.reply.answer_source == "deterministic"


def test_model_classified_identity_uses_trusted_agent_identity():
    selection = select_model_direct_reply(
        _request(
            "能简单介绍一下自己不",
            no_mention=False,
            direct_conversation=True,
            members=[{
                "id": "assistant-bot",
                "displayName": "Project Assistant",
                "actorType": "agent",
                "metadata": {"publicIdentity": {"platform": "Agents"}},
            }],
        ),
        target_agent_ids=("assistant-bot",),
        routing_source="direct_conversation",
        model_execution_decision={
            "action": "direct_reply",
            "request_target": "agent",
            "addressing_basis": "explicit_assistant_request",
            "confidence": 0.98,
            "direct_reply_candidate": {
                "kind": "identity",
                "text": "我是群里的机器人。",
                "language": "zh",
                "requires_external_data": False,
                "requires_context": False,
                "confidence": 0.98,
            },
        },
    )

    assert selection is not None
    assert selection.reply.answer_source == "deterministic"
    assert selection.reply.text.startswith("我是Project Assistant，一个由 Agents 平台提供的 AI Agent")
    assert "群里" not in selection.reply.text


@pytest.mark.parametrize(
    ("candidate_overrides", "message"),
    [
        ({"requires_external_data": True}, "今天北京天气怎么样"),
        ({"requires_context": True}, "总结上面的文件"),
        ({"confidence": 0.50}, "解释 TCP 三次握手"),
        ({}, "帮忙调研一下 AI 发展趋势"),
    ],
)
def test_model_direct_reply_rejects_tool_context_and_low_confidence(
    candidate_overrides,
    message,
):
    candidate = {
        "kind": "general_qa",
        "text": "不能直接发布的候选答案。",
        "language": "zh",
        "requires_external_data": False,
        "requires_context": False,
        "confidence": 0.98,
        **candidate_overrides,
    }
    selection = select_model_direct_reply(
        _request(message, no_mention=True),
        target_agent_ids=(),
        routing_source="none",
        model_execution_decision={
            "action": "direct_reply",
            "request_target": "agent",
            "addressing_basis": "explicit_assistant_request",
            "confidence": 0.98,
            "direct_reply_candidate": candidate,
        },
    )

    assert selection is None


@pytest.mark.asyncio
async def test_decide_maps_model_candidate_to_terminal_direct_reply(monkeypatch):
    service = OrchestrationEvaluationService(force_mock=True)

    async def fake_analyze(*_args, **_kwargs):
        return _IntentAnalysis(
            execution_kind="query",
            primary_task={"title": "explain TCP"},
            primary_task_event=None,
            safety=None,
            context_policy=ContextPolicy(mode="current_message_only"),
            policy=IntentPolicyDecision(
                stateAction="none",
                communicationAction="silence",
                executionAction="execute",
                reasonCodes=["model_direct_reply_fallback"],
                confidence=0.97,
            ),
            diagnostics={
                "model_execution_decision": {
                    "action": "direct_reply",
                    "request_target": "agent",
                    "addressing_basis": "explicit_agent_mention",
                    "kind": "none",
                    "confidence": 0.97,
                    "direct_reply_candidate": {
                        "kind": "general_qa",
                        "text": "TCP 三次握手用于确认双方收发能力并同步初始序列号。",
                        "language": "zh",
                        "requires_external_data": False,
                        "requires_context": False,
                        "confidence": 0.96,
                    },
                }
            },
            target_agent_ids=("agent-1",),
            routing_source="explicit_agent_mention",
        )

    monkeypatch.setattr(service, "_analyze", fake_analyze)
    response = await service.decide(
        _request(
            "@Test Agent 请简短解释 TCP 三次握手",
            mention_route="single",
            mentioned_agent_ids=["agent-1"],
            addressing_mode="agent",
            no_mention=False,
        )
    )

    assert response.action == "direct_reply"
    assert response.execution is None
    assert response.reply_owner_agent_id == "agent-1"
    assert response.direct_reply is not None
    assert response.direct_reply.decision_source == "model"
    assert response.delivery_policy.mode == "single_final"
    assert response.delivery_policy.opening_ack is False


def test_authorized_nomention_research_is_promoted_to_durable_execution():
    request = _request("帮忙调研一下AI发展趋势", no_mention=True)
    policy, kind = _policy(
        request,
        intent={
            "message_acts": [{
                "act_type": "request",
                "semantic_kind": "informational_query",
                "required_capabilities": [],
            }],
        },
        model_execution=_model_execution("execute_agent", kind="query"),
    )

    assert policy.execution_action == "execute"
    assert kind == "durable"
    assert "research_workload_promoted_to_durable" in policy.reason_codes
    delivery = delivery_policy_for_execution(kind)
    assert delivery.mode == "ack_then_final"
    assert delivery.opening_ack is True
    assert delivery.progress_visible is True


def test_research_hardening_never_authorizes_group_conversation():
    request = _request("我们昨天调研过AI发展趋势", no_mention=True)
    policy, kind = _policy(
        request,
        intent={
            "message_acts": [{
                "act_type": "inform",
                "semantic_kind": "informational_query",
                "required_capabilities": ["research"],
            }],
        },
        model_execution=_model_execution("skip", kind="none"),
    )

    assert policy.execution_action == "skip"
    assert kind == "none"
    assert "research_workload_promoted_to_durable" not in policy.reason_codes


def test_simple_realtime_query_remains_single_final_execution():
    request = _request("帮忙查一下北京天气", no_mention=True)
    policy, kind = _policy(
        request,
        intent={
            "message_acts": [{
                "act_type": "request",
                "semantic_kind": "realtime_query",
                "required_capabilities": ["weather"],
            }],
        },
        model_execution=_model_execution("execute_agent", kind="query"),
    )

    assert policy.execution_action == "execute"
    assert kind == "query"
    assert delivery_policy_for_execution(kind).opening_ack is False


def test_explicit_no_research_request_remains_single_final_execution():
    request = _request("不要调研，直接简单介绍一下AI", no_mention=True)
    policy, kind = _policy(
        request,
        intent={
            "message_acts": [{
                "act_type": "request",
                "semantic_kind": "informational_query",
                "required_capabilities": [],
            }],
        },
        model_execution=_model_execution("execute_agent", kind="query"),
    )

    assert policy.execution_action == "execute"
    assert kind == "query"
    assert "research_workload_promoted_to_durable" not in policy.reason_codes


def test_recent_message_author_type_is_preserved():
    engine = GMAgentEngine(group_members=[])
    _preload_recent_messages(
        engine,
        [{"id": "m1", "text": "done", "author": "agent", "authorType": "agent"}],
    )
    assert engine.store.messages[-1]["authorType"] == "agent"
