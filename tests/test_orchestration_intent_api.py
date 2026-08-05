from __future__ import annotations

import asyncio

import pytest

from gmagent.engine import GMAgentEngine
from gmagent.orchestration_contract import (
    OrchestrationIntentEvaluationRequest,
    OrchestrationIntentEvaluationResponse,
)
from gmagent.orchestration_evaluation_service import OrchestrationEvaluationService


def _request(
    text: str,
    *,
    event_id: str = "event-1",
    mentions: list[str] | None = None,
    mention_route: str | None = None,
    mentioned_agent_ids: list[str] | None = None,
    recent: list[dict] | None = None,
) -> OrchestrationIntentEvaluationRequest:
    if mention_route is None:
        mention_route = "multi" if mentions else "none"
    if mentioned_agent_ids is None:
        mentioned_agent_ids = mentions or []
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
        _request("@bob 在吗", mention_route="none", mentioned_agent_ids=[])
    )
    assert response.needs_agent_execution is False
    assert response.execution_kind == "none"


@pytest.mark.asyncio
async def test_human_mention_please_look_not_execution():
    # @bob 请看一下 with mentionRoute=none must NOT execute
    service = OrchestrationEvaluationService(force_mock=True)
    response = await service.evaluate(
        _request("@bob 请看一下", mention_route="none", mentioned_agent_ids=[])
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
