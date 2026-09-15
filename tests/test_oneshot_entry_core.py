"""Offline IM/SQLite integration, with only the model transport substituted.

Synthetic directory and temporary database; no live IM or provider calls.
The real wire parser, pipeline, authorization, effects, outbox and database
commit/reload paths all run. This is not a semantic accuracy measurement.
"""

import asyncio
from copy import deepcopy
import json

from gmagent.core_service import ContextProvider, GMAgentCoreService
from gmagent.integration_schema import IMMessageEvent
from gmagent.scenarios.module_runtime import SpecialScenarioGateway


REQUEST = {
    "instruction": "为读书会写一段六十字以内的欢迎词，语气轻松，不使用英文。",
    "agent_ref": "synthetic-writer-1", "capability_ids": ["text_creation"],
    "evidence_message_ids": ["synthetic-m1"],
}
RECEIPT = "好的，任务已创建并进入待派发队列，将由文案助手小墨处理。"


def _event(*, event_id="synthetic-event-1", message_id="synthetic-m1", text=None):
    return IMMessageEvent.model_validate({
        "eventId": event_id, "tenantId": "offline-synthetic",
        "platform": "offline-im", "conversation": {"id": "reading-club", "name": "合成读书会"},
        "messageId": message_id,
        "sender": {"id": "synthetic-human-1", "displayName": "林小禾", "actorType": "human", "roles": ["owner"]},
        "members": [
            {"id": "synthetic-human-1", "displayName": "林小禾", "actorType": "human", "roles": ["owner"]},
            {"id": "synthetic-human-2", "displayName": "陈知远", "actorType": "human", "roles": ["member"]},
            {"id": "synthetic-writer-1", "displayName": "文案助手小墨", "actorType": "agent",
             "metadata": {"capabilities": [{"id": "text_creation"}]}},
        ],
        "content": {"text": text or REQUEST["instruction"]},
        "timestamp": "2026-09-15T14:00:00+08:00", "forceMock": True,
    })


def _core(path):
    return GMAgentCoreService(
        db_path=path, default_group_members=[], context_provider=ContextProvider(),
        special_scenario_gateway=SpecialScenarioGateway(),
    )


def _install_model_boundary(monkeypatch):
    monkeypatch.setenv("GM_AGENT_ENVIRONMENT", "development")
    monkeypatch.setenv("GM_AGENT_ONESHOT_ENTRY_VERSION", "n1")
    monkeypatch.setenv("GM_AGENT_INTENT_PIPELINE_VERSION", "6.5")
    monkeypatch.setenv("GM_AGENT_SEMANTIC_WIRE_VERSION", "6.9")
    monkeypatch.setenv("GM_AGENT_ACTION_WIRE_VERSION", "6.9")
    monkeypatch.setenv("GM_AGENT_TASK_FORMATION_POLICY", "auto_authorized")
    calls = []

    async def observer(payload, **kwargs):
        calls.append(deepcopy(payload))
        assert kwargs["force_mock"] is True
        assert kwargs["output_name"] == "gm_agent_observer_narrow_n1"
        raw = {"message_results": [{"message_index": 0, "new_one_shot": deepcopy(REQUEST)}]}
        parsed = kwargs["parse_output"](json.dumps(raw, ensure_ascii=False))
        return parsed, {"provider": "offline-boundary", "used_mock": True,
                        "attempt_count": 1, "provider_call_count": 0, "usage": {}}

    async def unexpected(*args, **kwargs):
        raise AssertionError("This NEW one-shot fixture must not call another model boundary")

    monkeypatch.setattr("gmagent.oneshot_entry.provider.run_structured_skill", observer)
    monkeypatch.setattr("gmagent.oneshot_entry.provider.invoke_regular_recovery", unexpected)
    monkeypatch.setattr("gmagent.intent_v65.action_arbiter.run_structured_skill", unexpected)
    monkeypatch.setattr("gmagent.intent_v65.action_revision_v65.run_structured_skill", unexpected)
    monkeypatch.setattr("httpx.AsyncClient.send", unexpected)
    return calls


def _assert_committed(core, group_key):
    # Read the SQLite record directly, not the cached RuntimeStateStore.
    snapshot = core.store.load_group(group_key)["snapshot"]
    assert len(snapshot["tasks"]) == len(snapshot["agentTasks"]) == 1
    task, envelope = snapshot["tasks"][0], snapshot["agentTasks"][0]
    assert envelope["source_task_id"] == task["id"]
    assert envelope["source_task_revision"] == task["revision"]
    assert task["oneshot_request"] == envelope["oneshot_request"] == REQUEST
    assert envelope["status"] == "ready_to_dispatch"
    assert envelope["persistence"] == "durable"
    assert envelope["target_agent"] == "文案助手小墨"
    assert snapshot["llmCalls"][-1]["llm_proposal"] == {"oneshot_request": REQUEST}
    assert snapshot["llmCalls"][-1]["action_arbiter_count"] == 0
    assert snapshot["decisions"][-1]["message_draft"] == RECEIPT
    assert snapshot["decisions"][-1]["should_speak"] is True
    im = core.store.list_outbox(group_key=group_key, channel="im")
    assert len(im) == 1
    assert im[0]["eventType"] == "gm.collaboration.requested"
    assert im[0]["payload"]["content"] == RECEIPT
    task_outbox = core.store.list_outbox(group_key=group_key, channel="task")
    by_type = {entry["eventType"]: entry for entry in task_outbox}
    assert len(task_outbox) == 2
    assert set(by_type) == {"gm.task.upserted", "gm.agent-task.dispatch-requested"}
    assert by_type["gm.task.upserted"]["payload"]["task"]["id"] == task["id"]
    dispatch = by_type["gm.agent-task.dispatch-requested"]["payload"]
    assert dispatch["sourceMessageId"] == "synthetic-m1"
    assert dispatch["requiresHumanConfirmation"] is False
    assert dispatch["agentTask"]["source_task_id"] == task["id"]
    assert dispatch["agentTask"]["oneshot_request"] == REQUEST
    return snapshot, im, task_outbox


def test_im_entry_commits_linked_work_request_receipt_and_task_outbox_to_sqlite(tmp_path, monkeypatch):
    calls = _install_model_boundary(monkeypatch)
    core = _core(tmp_path / "synthetic.sqlite3")
    result = asyncio.run(core.ingest_im_event(_event()))
    assert result["duplicate"] is False
    assert result["analysis"]["oneshot_entry_committed"] is True
    assert len(calls) == 1
    assert calls[0]["messages"][0]["current_message"]["id"] == "synthetic-m1"
    assert {member["name"] for member in calls[0]["group_directory"]} == {
        "林小禾", "陈知远", "文案助手小墨",
    }
    _assert_committed(core, result["group"]["groupKey"])


def test_im_entry_survives_service_rebuild_and_duplicate_event_cannot_redispatch(tmp_path, monkeypatch):
    calls = _install_model_boundary(monkeypatch)
    db_path = tmp_path / "synthetic.sqlite3"
    core = _core(db_path)
    event = _event()
    first = asyncio.run(core.ingest_im_event(event))
    group_key = first["group"]["groupKey"]
    before = _assert_committed(core, group_key)
    restored = _core(db_path)
    assert restored.state(group_key)["tasks"] == before[0]["tasks"]
    assert restored.state(group_key)["agentTasks"] == before[0]["agentTasks"]
    assert _assert_committed(restored, group_key) == before
    duplicate = asyncio.run(restored.ingest_im_event(event))
    assert duplicate["duplicate"] is True
    assert duplicate["emittedOutboxIds"] == first["emittedOutboxIds"]
    assert _assert_committed(restored, group_key) == before
    assert len(calls) == 1


def test_later_status_query_uses_original_observer_and_arbiter_with_committed_work(tmp_path, monkeypatch):
    calls = _install_model_boundary(monkeypatch)
    db_path = tmp_path / "synthetic.sqlite3"
    core = _core(db_path)
    first = asyncio.run(core.ingest_im_event(_event()))
    key = first["group"]["groupKey"]
    before = core.store.load_group(key)["snapshot"]
    task_id = before["tasks"][0]["id"]
    core = _core(db_path)  # Consume actual SQLite state, never a gold reset.
    observed, arbitrated = [], []
    status_text = "欢迎词任务还在待派发状态，文案助手小墨尚未返回结果。"

    async def observer(payload, **kwargs):
        observed.append(deepcopy(payload))
        assert task_id in {work["id"] for work in payload["work_items"]}
        raw = {"message_results": [{
            "message_index": 0, "execution_followup": "status_query", "task_deltas": [],
            "message_acts": [{"act_type": "question", "semantic_kind": "informational_query",
                              "requested_service": "information", "durability": "immediate"}],
            "context_links": [{"link_type": "task", "link_id": task_id,
                               "relation": "asks_about", "confidence": 1.0}],
        }]}
        # used_mock=False intentionally exercises the real Arbiter cost gate;
        # both model transports and HTTP send are intercepted offline.
        return kwargs["parse_output"](json.dumps(raw, ensure_ascii=False)), {
            "provider": "offline-boundary", "used_mock": False, "attempt_count": 1, "usage": {},
        }

    async def arbiter(payload, **kwargs):
        arbitrated.append(deepcopy(payload))
        assert kwargs["output_name"] == "gm_agent_action_arbiter_v69"
        facts = payload["trusted_action_facts"]["execution_envelopes"]
        assert len(facts) == 1 and facts[0]["source_work_refs"] == [f"task:{task_id}"]
        assert facts[0]["status"] == "ready_to_dispatch" and "result" not in facts[0]
        raw = {
            "participation": {"disposition": "act_now", "basis": "answerable_question",
                              "human_coverage": "none", "silence_risk": "low",
                              "interruption_cost": "low", "basis_summary": "依据真实执行队列回答状态。"},
            "work_readiness": [], "execution": [],
            "interaction": {"action": "direct_answer", "purpose": "answer_request",
                            "timing_basis": "explicit_user_question", "target_scope": "group",
                            "source_delta_indexes": [], "target_agent_refs": [], "message_draft": status_text},
        }
        return kwargs["parse_output"](json.dumps(raw, ensure_ascii=False)), {
            "provider": "offline-boundary", "used_mock": False, "attempt_count": 1, "usage": {},
        }

    monkeypatch.setattr("gmagent.oneshot_entry.provider.run_structured_skill", observer)
    monkeypatch.setattr("gmagent.intent_v65.action_arbiter.run_structured_skill", arbiter)
    followup = _event(event_id="synthetic-event-2", message_id="synthetic-m2", text="刚才的欢迎词任务进度如何？")
    response = asyncio.run(core.ingest_im_event(followup))
    assert len(calls) == len(observed) == len(arbitrated) == 1
    assert response["analysis"]["model"]["action_arbiter_count"] == 1
    assert response["analysis"]["action_plan"]["status"] == "ACCEPT"
    after = core.store.load_group(key)["snapshot"]
    assert after["tasks"] == before["tasks"] and after["agentTasks"] == before["agentTasks"]
    assert len(core.store.list_outbox(group_key=key, channel="task")) == 2
    assert [entry["payload"]["content"] for entry in core.store.list_outbox(group_key=key, channel="im")] == [RECEIPT, status_text]
