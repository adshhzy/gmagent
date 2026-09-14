from __future__ import annotations

"""Offline batch sequencing tests; provider and effect boundaries are doubles.

These establish mechanical isolation, not LLM follow-up accuracy. The store is
real, so refreshed inference must consume the preceding persisted state.
"""

import asyncio
from copy import deepcopy

import pytest

from gmagent.intent_application_service import GMAgentEngineV65
from gmagent.intent_shared.cost_router import CostRoute
from gmagent.intent_shared.prefilter import PrefilterResult
from gmagent.intent_v65.contracts import SemanticObservation
from gmagent.intent_v65.pipeline import PipelineBatchV65, PipelineItemV65


def _messages() -> list[dict]:
    return [
        {"id": f"batch-n1-m{i}", "groupId": "batch-n1-group", "author": "测试用户",
         "text": text, "metadata": {"sequence": i}}
        for i, text in enumerate(("写一段欢迎文案", "缩短到三十字", "当前进度如何"), 1)
    ]


def _item(message, *, request: dict | None = None) -> PipelineItemV65:
    return PipelineItemV65(
        message=message,
        prefilter=PrefilterResult(should_analyze=True, reason="offline_fixture"),
        route=CostRoute(mode="semantic", context_budget="standard", reason_codes=()),
        observation=None if request is not None else SemanticObservation(message_id=message.id),
        meta={"provider_call_count": 0, "used_mock": True},
        oneshot_request=deepcopy(request),
    )


def _install_boundaries(monkeypatch, engine, *, first_mode: str = "committed",
                        fail_refresh: bool = False):
    analyzed, applied = [], []
    stale_request = {"instruction": "STALE: must not execute after prior commit"}

    async def analyze(**kwargs):
        analyzed.append(deepcopy(kwargs))
        if len(analyzed) > 1 and fail_refresh:
            raise RuntimeError("offline refresh failure")
        messages = kwargs["messages"]
        items = [
            _item(message, request=(
                {"instruction": "create first real test task"}
                if index == 0 and first_mode != "legacy" else stale_request
                if index > 0 and first_mode == "committed" else None
            ))
            for index, message in enumerate(messages)
        ] if len(analyzed) == 1 else [_item(message) for message in messages]
        return PipelineBatchV65(items=items, shared_meta={"used_mock": True}, provider_called=False)

    async def apply(item, *, batch_work_refs):
        applied.append(item)
        if len(applied) == 1 and first_mode == "committed":
            task = {"id": "task-n1-fixed", "title": "欢迎文案", "status": "running",
                    "source_message_id": item.message.id}
            engine.store.tasks[task["id"]] = task
            engine.store.agent_tasks.append({
                "id": "agent-task-n1-fixed", "source_task_id": task["id"],
                "message_id": item.message.id, "status": "running",
            })
            return {"oneshot_entry_committed": True,
                    "merge_result": {"mergeActions": [{"task_id": task["id"]}]}}
        if len(applied) == 1 and first_mode == "rejected":
            return {"oneshot_entry_committed": False, "model": {"failure_category": "entry_rejected"}}
        return {"merge_result": {"mergeActions": []}}

    monkeypatch.setattr(engine.intent_pipeline_v6, "analyze", analyze)
    monkeypatch.setattr(engine, "_apply_item", apply)
    return analyzed, applied, stale_request


def test_committed_entry_refreshes_remaining_items_with_real_state_and_stable_ids(monkeypatch):
    monkeypatch.setenv("GM_AGENT_ONESHOT_ENTRY_VERSION", "n1")
    engine = GMAgentEngineV65()
    analyzed, applied, stale_request = _install_boundaries(monkeypatch, engine)
    raw = _messages()
    result = asyncio.run(engine.ingest_message_batch(raw, force_mock=True, batch_id="batch-fixed"))

    assert [[m.id for m in call["messages"]] for call in analyzed] == [
        [m["id"] for m in raw], [raw[1]["id"]], [raw[2]["id"]],
    ]
    assert analyzed[0]["tasks"] == {}
    assert analyzed[0]["agent_tasks"] == []
    for call in analyzed[1:]:
        assert set(call["tasks"]) == {"task-n1-fixed"}
        assert call["agent_tasks"][0]["source_task_id"] == "task-n1-fixed"
        assert call["tasks"]["task-n1-fixed"]["source_message_id"] == raw[0]["id"]
    assert [m.id for m in analyzed[1]["recent_messages"]] == [raw[0]["id"]]
    assert [m.id for m in analyzed[2]["recent_messages"]] == [raw[0]["id"], raw[1]["id"]]
    assert [item.message.id for item in applied] == [m["id"] for m in raw]
    assert all(item.oneshot_request is None for item in applied[1:])
    assert [m["id"] for m in engine.store.messages] == [m["id"] for m in raw]
    assert len(engine.store.tasks) == len(engine.store.agent_tasks) == 1
    assert result["batchId"] == "batch-fixed"
    for projected in result["items"][1:]:
        superseded = projected["analysis"]["superseded_batch_inference"]
        assert superseded["reason"] == "new_oneshot_task_committed"
        assert superseded["oneshot_request"] == stale_request
        assert superseded["observation"] is None


@pytest.mark.parametrize("entry_version", ["legacy", "n1"])
@pytest.mark.parametrize("first_mode", ["legacy", "rejected"])
def test_ordinary_or_rejected_entry_does_not_refresh_batch(monkeypatch, entry_version, first_mode):
    monkeypatch.setenv("GM_AGENT_ONESHOT_ENTRY_VERSION", entry_version)
    engine = GMAgentEngineV65()
    analyzed, applied, _ = _install_boundaries(monkeypatch, engine, first_mode=first_mode)
    raw = _messages()
    result = asyncio.run(engine.ingest_message_batch(raw, force_mock=True))

    assert len(analyzed) == 1
    assert [item.message.id for item in applied] == [m["id"] for m in raw]
    assert all("superseded_batch_inference" not in item["analysis"] for item in result["items"])
    assert engine.store.tasks == {}
    assert engine.store.agent_tasks == []
    assert [m["id"] for m in engine.store.messages] == [m["id"] for m in raw]


def test_refresh_exception_rolls_back_entire_batch(monkeypatch):
    monkeypatch.setenv("GM_AGENT_ONESHOT_ENTRY_VERSION", "n1")
    engine = GMAgentEngineV65()
    before = deepcopy(engine.store.snapshot())
    analyzed, applied, _ = _install_boundaries(monkeypatch, engine, fail_refresh=True)
    with pytest.raises(RuntimeError, match="offline refresh failure"):
        asyncio.run(engine.ingest_message_batch(_messages(), force_mock=True))
    assert len(analyzed) == 2
    assert len(applied) == 1
    assert engine.store.snapshot() == before
