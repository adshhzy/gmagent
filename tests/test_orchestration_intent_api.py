from __future__ import annotations

import asyncio

import pytest

from gmagent.engine import GMAgentEngine
from gmagent.orchestration_contract import (
    OrchestrationIntentEvaluationRequest,
    OrchestrationIntentEvaluationResponse,
    OrchestrationIntentDecisionResponse,
)
from gmagent.orchestration_evaluation_service import (
    OrchestrationEvaluationService,
    _evaluate_execution_need,
    _is_normative_statement_without_execution_request,
    _preload_recent_messages,
    _select_context_policy,
)


def _request(
    text: str,
    *,
    event_id: str = "event-1",
    mentions: list[str] | None = None,
    mention_route: str | None = None,
    mentioned_agent_ids: list[str] | None = None,
    mentioned_human_ids: list[str] | None = None,
    addressing_mode: str | None = None,
    recent: list[dict] | None = None,
    no_mention_scheduling_enabled: bool = False,
) -> OrchestrationIntentEvaluationRequest:
    if mention_route is None:
        mention_route = "multi" if mentions else "none"
    if mentioned_agent_ids is None:
        mentioned_agent_ids = mentions or []
    if mentioned_human_ids is None:
        mentioned_human_ids = []
    if addressing_mode is None:
        if mentioned_agent_ids and mentioned_human_ids:
            addressing_mode = "mixed"
        elif mentioned_agent_ids:
            addressing_mode = "agent"
        elif mentioned_human_ids:
            addressing_mode = "human_only"
        else:
            addressing_mode = "none"
    return OrchestrationIntentEvaluationRequest(
        event={
            "schemaVersion": "1.0",
            "eventId": event_id,
            "eventType": "message.created",
            "conversation": {"id": "channel-1", "name": "测试"},
            "messageId": "post-1",
            "sender": {"id": "user-1", "displayName": "alice", "actorType": "human"},
            "content": {"text": text, "mentions": mentions or []},
            "timestamp": "2026-08-04T10:00:00+08:00",
        },
        recent_messages=recent or [],
        members=[],
        routing_hints={
            "mentionRoute": mention_route,
            "mentionedAgentIds": mentioned_agent_ids,
            "mentionedHumanIds": mentioned_human_ids,
            "addressingMode": addressing_mode,
            "noMentionSchedulingEnabled": no_mention_scheduling_enabled,
        },
    )


@pytest.mark.asyncio
async def test_social_chat_returns_false():
    service = OrchestrationEvaluationService(force_mock=True)
    response = await service.evaluate(_request("收到，谢谢！"))
    assert response.needs_agent_execution is False
    assert response.execution_kind == "none"


@pytest.mark.asyncio
async def test_v2_returns_minimal_authoritative_skip_contract():
    service = OrchestrationEvaluationService(force_mock=True)
    response = await service.decide(_request("蓝区上线规范：项目材料统一使用中文。"))
    assert isinstance(response, OrchestrationIntentDecisionResponse)
    assert response.action == "skip"
    assert response.execution is None
    payload = response.model_dump(by_alias=True)
    assert set(payload) == {"schemaVersion", "decisionId", "action", "execution", "safety"}


@pytest.mark.asyncio
async def test_v2_returns_execution_directive_for_explicit_agent_request():
    service = OrchestrationEvaluationService(force_mock=True)
    response = await service.decide(
        _request("@bot1 帮忙生成报告", mentions=["bot-1"], mention_route="single")
    )
    assert response.action == "execute_agent"
    assert response.execution is not None
    assert response.execution.kind in {"query", "one_shot", "durable"}


@pytest.mark.asyncio
async def test_v2_safety_escalation_is_a_final_skip_decision(monkeypatch):
    service = OrchestrationEvaluationService(force_mock=True)

    async def fake_evaluate(request, *, request_id=None, endpoint=None):
        return OrchestrationIntentEvaluationResponse(
            needs_agent_execution=True,
            execution_kind="durable",
            confidence=0.98,
            reason_codes=["harassment_or_threat"],
            safety={"action": "escalate", "reason": "requires human review"},
            context_policy={"mode": "full_context", "reasonCodes": []},
        )

    monkeypatch.setattr(service, "evaluate", fake_evaluate)
    response = await service.decide(_request("unsafe request"))
    assert response.action == "skip"
    assert response.execution is None
    assert response.safety == {"action": "escalate", "reason": "requires human review"}


@pytest.mark.asyncio
async def test_v2_preserves_primary_task_event_identity_in_execution_task(monkeypatch):
    service = OrchestrationEvaluationService(force_mock=True)

    async def fake_evaluate(request, *, request_id=None, endpoint=None):
        return OrchestrationIntentEvaluationResponse(
            needs_agent_execution=True,
            execution_kind="task_update",
            confidence=0.99,
            primary_task={"title": "更新上一份工作簿"},
            primary_task_event={
                "operation": "commit_update",
                "link_type": "goal",
                "link_id": "source-job-1",
                "task_id": "source-task-1",
            },
            context_policy={"mode": "full_context", "reasonCodes": []},
        )

    monkeypatch.setattr(service, "evaluate", fake_evaluate)
    response = await service.decide(_request("更新上一份工作簿"))
    payload = response.model_dump(by_alias=True)

    assert set(payload) == {"schemaVersion", "decisionId", "action", "execution", "safety"}
    assert payload["action"] == "execute_agent"
    assert payload["execution"]["task"] == {
        "title": "更新上一份工作簿",
        "operation": "commit_update",
        "link_type": "goal",
        "link_id": "source-job-1",
        "task_id": "source-task-1",
    }


@pytest.mark.asyncio
async def test_executable_message_act_is_not_suppressed_by_gm_silence():
    """GM silence controls GM speech, not downstream Agent execution."""
    service = OrchestrationEvaluationService(force_mock=True)
    response = await service.evaluate(_request("create report"))
    assert response.needs_agent_execution is True
    assert response.execution_kind == "one_shot"
    assert response.confidence >= 0.5
    assert response.reason_codes == ["executable_message_act"]
    assert response.context_policy.mode == "current_message_only"


@pytest.mark.asyncio
async def test_task_returns_true_with_primary_task():
    service = OrchestrationEvaluationService(force_mock=True)
    response = await service.evaluate(
        _request(
            "@bot1 @bot2 帮忙分析数据并生成报告",
            mentions=["bot-1", "bot-2"],
        )
    )
    assert response.needs_agent_execution is True


@pytest.mark.asyncio
async def test_stateless_no_persistence(tmp_path):
    from gmagent.integration_store import IntegrationStore

    store = IntegrationStore(tmp_path / "state.db")
    # Evaluation must not write messages/tasks/outbox to the store.
    before = store.list_outbox()
    service = OrchestrationEvaluationService(force_mock=True)
    await service.evaluate(_request("@bot1 建个文档", mentions=["bot-1"]))
    after = store.list_outbox()
    assert len(before) == len(after) == 0


@pytest.mark.asyncio
async def test_concurrent_calls_isolated():
    service = OrchestrationEvaluationService(force_mock=True)
    responses = await asyncio.gather(
        service.evaluate(_request("收到，谢谢！", event_id="a")),
        service.evaluate(_request("@bot1 建个文档", event_id="b", mentions=["bot-1"])),
        service.evaluate(_request("分析数据", event_id="c")),
    )
    # concurrent evaluations must not leak state across calls
    assert responses[0].needs_agent_execution is False
    assert responses[1].needs_agent_execution is True


@pytest.mark.asyncio
async def test_human_mention_with_none_route_not_execution():
    # @bob 在吗 with mentionRoute=none and no mentioned agents must NOT execute
    service = OrchestrationEvaluationService(force_mock=True)
    response = await service.evaluate(
        _request(
            "@bob 在吗",
            mention_route="none",
            mentioned_agent_ids=[],
            mentioned_human_ids=["bob"],
        )
    )
    assert response.needs_agent_execution is False
    assert response.execution_kind == "none"


@pytest.mark.asyncio
async def test_human_mention_please_look_not_execution():
    # @bob 请看一下 with mentionRoute=none must NOT execute
    service = OrchestrationEvaluationService(force_mock=True)
    response = await service.evaluate(
        _request(
            "@bob 请看一下",
            mention_route="none",
            mentioned_agent_ids=[],
            mentioned_human_ids=["bob"],
        )
    )
    assert response.needs_agent_execution is False


@pytest.mark.asyncio
async def test_structured_agent_mention_executes():
    # @gm @codex with mentionRoute=multi and mentioned agents must execute
    service = OrchestrationEvaluationService(force_mock=True)
    response = await service.evaluate(
        _request(
            "@gm @codex 帮忙分析销售数据",
            mentions=["gm", "codex"],
            mention_route="multi",
            mentioned_agent_ids=["gm", "codex"],
        )
    )
    assert response.needs_agent_execution is True


@pytest.mark.asyncio
async def test_text_mention_but_hints_none_not_execution():
    # Text has @ but routing_hints say none -> hints win, no execution
    service = OrchestrationEvaluationService(force_mock=True)
    response = await service.evaluate(
        _request(
            "@bob 在吗 帮忙看下",
            mentions=["bob"],
            mention_route="none",
            mentioned_agent_ids=[],
            mentioned_human_ids=["bob"],
        )
    )
    assert response.needs_agent_execution is False


@pytest.mark.asyncio
async def test_human_mention_look_verb_with_none_route_not_execution():
    # "请看一下" is a task-ish verb but @bob with mentionRoute=none must not
    # promote to an Agent execution (regression: routed_to_task used to win).
    service = OrchestrationEvaluationService(force_mock=True)
    response = await service.evaluate(
        _request(
            "@bob 请看一下",
            mentions=["bob"],
            mention_route="none",
            mentioned_agent_ids=[],
            mentioned_human_ids=["bob"],
        )
    )
    assert response.needs_agent_execution is False
    assert response.execution_kind == "none"


@pytest.mark.asyncio
async def test_contract_response_shape():
    service = OrchestrationEvaluationService(force_mock=True)
    response = await service.evaluate(_request("@bot1 建个文档", mentions=["bot-1"]))
    assert isinstance(response, OrchestrationIntentEvaluationResponse)
    assert response.schema_version == "1.0"
    assert isinstance(response.reason_codes, list)
    assert isinstance(response.diagnostics, dict)


def test_engine_is_in_memory():
    # TaskStateStore is an in-memory dataclass with no DB/persistence handle.
    engine = GMAgentEngine(group_members=[])
    store = engine.store
    assert not hasattr(store, "db")
    assert store.messages == []
    assert store.tasks == {}


def test_recent_message_attachments_are_preserved_in_metadata():
    engine = GMAgentEngine(group_members=[])
    _preload_recent_messages(
        engine,
        [
            {
                "id": "m1",
                "text": "请看附件",
                "author": "alice",
                "attachments": [{"artifact_id": "artifact-1", "name": "brief.pdf"}],
            }
        ],
    )
    assert engine.store.messages[0]["metadata"]["attachments"][0]["artifact_id"] == "artifact-1"


def test_isolated_query_recommends_current_message_only():
    event = _request("请解释什么是 DAG").event
    policy = _select_context_policy(event, "query", {"effect": "read_only"})
    assert policy.mode == "current_message_only"


def test_history_reference_requires_full_context():
    event = _request("继续上面的分析").event
    policy = _select_context_policy(event, "query", {"effect": "read_only"})
    assert policy.mode == "full_context"
    assert "historical_reference" in policy.reason_codes


def test_final_document_reference_requires_full_context():
    event = _request("输出最终上线规范文档").event
    policy = _select_context_policy(event, "query", {"effect": "read_only"})
    assert policy.mode == "full_context"
    assert "historical_reference" in policy.reason_codes


def test_no_mention_inform_does_not_execute_even_when_router_calls_it_task():
    needs_execution, kind = _evaluate_execution_need(
        {
            "message_acts": [
                {
                    "act_type": "inform",
                    "semantic_kind": "business_lookup",
                }
            ],
            "task_events": [],
            "gm_agent_decision": {"action": "silence"},
        },
        {"model": {"routing": {"route": "task_intent"}}},
        routing_hints=_request("通知上写的是地下二层维护").routing_hints,
    )
    assert needs_execution is False
    assert kind == "none"


def test_task_event_without_execution_act_is_state_only():
    needs_execution, kind = _evaluate_execution_need(
        {
            "message_acts": [
                {"act_type": "inform", "semantic_kind": "none", "confidence": 0.9}
            ],
            "task_events": [
                {
                    "event_type": "update",
                    "operation": "propose_update",
                    "task_description": {"title": "蓝区上线规范"},
                }
            ],
            "gm_agent_decision": {"action": "silence", "external_action": "none"},
        },
        {"model": {"routing": {"route": "task_intent"}}},
        routing_hints=_request("蓝区上线规范：项目材料统一使用中文。").routing_hints,
    )
    assert needs_execution is False
    assert kind == "none"


@pytest.mark.parametrize(
    "text",
    [
        "蓝区上线规范：项目材料统一用中文，先给结论，再给行动项，不要先铺大量背景。",
        "蓝区上线规范：日期和时间统一使用 Asia/Shanghai 时区的绝对时间，不能只写‘明天晚上’。",
        "蓝区上线规范：项目执行表必须包含阶段、任务、负责人、计划完成时间、当前状态、依赖项、风险、验收证据和回滚动作。",
        "生产发布应避开周五晚上和法定节假日前一天，发布前必须准备并验证回滚方案。",
        "上线完成必须有端到端测试记录、监控截图或者可访问地址作为验收证据，不能只凭口头确认。",
        "Agent 生成文档、表格或其他文件时必须作为真实附件发回；上传失败就明确说明失败。",
    ],
)
def test_no_mention_normative_statement_is_finally_suppressed(text):
    request = _request(text, no_mention_scheduling_enabled=True)
    assert _is_normative_statement_without_execution_request(
        text,
        routing_hints=request.routing_hints,
    )


def test_no_mention_explicit_request_is_not_suppressed():
    text = "请总结上面的蓝区上线规范，并列出三条行动项。"
    request = _request(text, no_mention_scheduling_enabled=True)
    assert not _is_normative_statement_without_execution_request(
        text,
        routing_hints=request.routing_hints,
    )


def test_no_mention_task_route_executes_when_feature_is_enabled():
    hints = _request("请生成一份上线报告").routing_hints.model_copy(
        update={"no_mention_scheduling_enabled": True}
    )
    needs_execution, kind = _evaluate_execution_need(
        {
            "message_acts": [],
            "task_events": [],
            "gm_agent_decision": {"action": "silence"},
        },
        {"model": {"routing": {"route": "task_intent"}}},
        routing_hints=hints,
    )
    assert needs_execution is True
    assert kind == "query"
