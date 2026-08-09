from __future__ import annotations

import pytest

from gmagent.engine import GMAgentEngine
from gmagent.orchestration_contract import OrchestrationIntentEvaluationRequest
from gmagent.orchestration_evaluation_service import (
    OrchestrationEvaluationService,
    _decide_execution_policy,
    _is_normative_statement_without_execution_request,
    _primary_task,
    _preload_recent_messages,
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
) -> OrchestrationIntentEvaluationRequest:
    return OrchestrationIntentEvaluationRequest(
        event={
            "eventId": "event-1",
            "conversation": {"id": "channel-1", "name": "test"},
            "messageId": "post-1",
            "sender": {"id": "alice", "displayName": "Alice", "actorType": "human"},
            "content": {"text": text, "mentions": mentioned_agent_ids or []},
        },
        members=[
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
            "noMentionSchedulingEnabled": no_mention,
        },
        continuation_candidate=continuation,
    )


def _policy(request: OrchestrationIntentEvaluationRequest, *, intent: dict | None = None):
    return _decide_execution_policy(
        request=request,
        intent=intent or {},
        safety=None,
        normative_statement_only=_is_normative_statement_without_execution_request(
            request.event.content.text,
            routing_hints=request.routing_hints,
        ),
    )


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
    assert decision.reason_codes == ["no_execution_authorization"]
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


def test_task_event_and_model_dispatch_cannot_authorize_execution():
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
    decision, kind = _policy(request, intent=intent)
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
    decision, kind = _policy(request, intent=intent)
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
    decision, kind = _policy(request, intent=intent)
    assert decision.execution_action == "execute"
    assert decision.reason_codes == ["explicit_agent_vocative_request"]
    assert kind == "durable"


def test_channel_agent_name_vocative_authorizes_execution():
    request = _request("Test Agent：看看上面的要求并生成文档")
    decision, kind = _policy(request)
    assert decision.execution_action == "execute"
    assert decision.reason_codes == ["explicit_agent_vocative_request"]
    assert kind == "query"


def test_casual_look_statement_without_agent_or_deliverable_still_skips():
    decision, kind = _policy(_request("大家看看这个新椅子，颜色还不错"))
    assert decision.execution_action == "skip"
    assert decision.reason_codes == ["no_execution_authorization"]
    assert kind == "none"


def test_object_request_for_existing_file_authorizes_execution():
    decision, kind = _policy(
        _request(
            "把电子屏项目 SCREENV1.txt 文件发我一下，"
            "我想看看我们之前讨论的内容是不是都实现了"
        )
    )
    assert decision.execution_action == "execute"
    assert decision.reason_codes == ["explicit_execution_request"]
    assert kind == "query"


def test_object_statement_without_deliverable_still_skips():
    decision, kind = _policy(_request("把温度调高一度看看"))
    assert decision.execution_action == "skip"
    assert decision.reason_codes == ["no_execution_authorization"]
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
    decision, _ = _policy(request)
    assert decision.execution_action == "execute"
    assert decision.reason_codes == ["explicit_task_continuation"]


def test_domain_specific_follow_up_updates_existing_artifact():
    request = _request(
        "上线规范里面需要再增加1条，上线必须整改完安全红线类风险项",
        continuation={"source_job_id": "job-1", "artifacts": [{"name": "上线规范.xlsx"}]},
    )
    decision, _ = _policy(request)
    assert decision.execution_action == "execute"
    assert decision.reason_codes == ["explicit_task_continuation"]


@pytest.mark.asyncio
async def test_v2_contract_exposes_single_policy_decision():
    service = OrchestrationEvaluationService(force_mock=True)
    response = await service.decide(_request("帮我生成一份测试报告"))
    assert response.action == "execute_agent"
    assert response.policy.execution_action == "execute"
    assert response.execution is not None
    assert response.model_dump(by_alias=True)["schemaVersion"] == "2.0"


def test_recent_message_author_type_is_preserved():
    engine = GMAgentEngine(group_members=[])
    _preload_recent_messages(
        engine,
        [{"id": "m1", "text": "done", "author": "agent", "authorType": "agent"}],
    )
    assert engine.store.messages[-1]["authorType"] == "agent"
