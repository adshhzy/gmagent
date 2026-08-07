from __future__ import annotations

import asyncio

import pytest

from gmagent.engine import GMAgentEngine
from gmagent.orchestration_contract import (
    OrchestrationIntentEvaluationRequest,
    OrchestrationIntentEvaluationResponse,
)
from gmagent.orchestration_evaluation_service import (
    OrchestrationEvaluationService,
    _evaluate_execution_need,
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
            "noMentionSchedulingEnabled": False,
        },
    )


@pytest.mark.asyncio
async def test_social_chat_returns_false():
    service = OrchestrationEvaluationService(force_mock=True)
    response = await service.evaluate(_request("收到，谢谢！"))
    assert response.needs_agent_execution is False
    assert response.execution_kind == "none"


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
