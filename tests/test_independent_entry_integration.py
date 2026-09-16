"""Offline I1 integration: real parsing, Core, SQLite and outbox, fake transport.

These checks establish engineering boundaries, not model semantic accuracy.
No test contacts a provider, an IM relay or an Agent execution service.
"""

import asyncio
from copy import deepcopy
import json

import pytest

from gmagent.intent_application_service import GMAgentEngineV65
from gmagent.oneshot_entry import enabled as old_entry_enabled
from test_oneshot_entry_core import REQUEST, RECEIPT, _assert_committed, _core, _event


def _setup(monkeypatch):
    monkeypatch.setenv("GM_AGENT_ENVIRONMENT", "development")
    monkeypatch.setenv("GM_AGENT_ONESHOT_ENTRY_VERSION", "legacy")
    monkeypatch.setenv("GM_AGENT_INDEPENDENT_ENTRY_VERSION", "i1b")
    monkeypatch.setenv("GM_AGENT_INTENT_PIPELINE_VERSION", "6.5")
    monkeypatch.setenv("GM_AGENT_SEMANTIC_WIRE_VERSION", "6.9")
    monkeypatch.setenv("GM_AGENT_ACTION_WIRE_VERSION", "6.9")
    monkeypatch.setenv("GM_AGENT_TASK_FORMATION_POLICY", "auto_authorized")
    assert old_entry_enabled() is False

    async def forbidden(*args, **kwargs):
        raise AssertionError("Unexpected external call or legacy union/gate path")

    monkeypatch.setattr("httpx.AsyncClient.send", forbidden)
    monkeypatch.setattr("gmagent.oneshot_entry.provider.run_structured_skill", forbidden)
    monkeypatch.setattr("gmagent.intent_v65.provider_transport.run_structured_skill", forbidden)
    monkeypatch.setattr("gmagent.intent_v65.action_arbiter.run_structured_skill", forbidden)
    monkeypatch.setattr("gmagent.intent_v65.action_revision_v65.run_structured_skill", forbidden)


def _intake(monkeypatch, choose=None):
    calls = []

    async def invoke(payload, **kwargs):
        calls.append(deepcopy(payload))
        assert kwargs["output_name"] == "gm_agent_independent_entry_i1"
        assert kwargs["force_mock"] is True
        raw = choose(payload) if choose else {"message_results": [
            {"message_index": 0, "new_one_shot": deepcopy(REQUEST)},
        ]}
        return kwargs["parse_output"](json.dumps(raw, ensure_ascii=False)), {
            "provider": "offline-boundary", "used_mock": True,
            "attempt_count": 1, "provider_call_count": 0, "usage": {},
        }

    monkeypatch.setattr("gmagent.independent_entry.provider.run_structured_skill", invoke)
    return calls


def _batch_engine():
    engine = GMAgentEngineV65()
    engine.set_group_members([
        {"id": "synthetic-human-1", "name": "合成测试用户", "actorType": "human",
         "decisionAuthority": True},
        {"id": "synthetic-writer-1", "name": "文案助手小墨", "actorType": "agent",
         "metadata": {"capabilities": [{"id": "text_creation"}]}},
    ])
    return engine


def test_independent_request_commits_formal_task_agent_task_and_named_receipt(tmp_path, monkeypatch):
    _setup(monkeypatch)
    calls = _intake(monkeypatch)
    core = _core(tmp_path / "independent-entry.sqlite3")
    response = asyncio.run(core.ingest_im_event(_event()))
    assert response["analysis"]["oneshot_entry_committed"] is True
    assert len(calls) == 1
    assert calls[0]["messages"][0]["current_message"]["id"] == "synthetic-m1"
    assert calls[0]["policy_context"] == {"formation_policy": "auto_authorized"}
    _assert_committed(core, response["group"]["groupKey"])
    assert old_entry_enabled() is False


def test_independent_request_survives_rebuild_and_duplicate_cannot_redispatch(tmp_path, monkeypatch):
    _setup(monkeypatch)
    calls = _intake(monkeypatch)
    path = tmp_path / "independent-entry.sqlite3"
    core = _core(path)
    event = _event()
    first = asyncio.run(core.ingest_im_event(event))
    key = first["group"]["groupKey"]
    before = _assert_committed(core, key)
    restored = _core(path)
    assert _assert_committed(restored, key) == before
    duplicate = asyncio.run(restored.ingest_im_event(event))
    assert duplicate["duplicate"] is True
    assert duplicate["emittedOutboxIds"] == first["emittedOutboxIds"]
    assert _assert_committed(restored, key) == before
    assert len(calls) == 1


def test_unauthorized_request_is_recorded_rejected_not_handoff_or_partial_success(tmp_path, monkeypatch):
    _setup(monkeypatch)
    calls = _intake(monkeypatch)
    event = _event()
    event.sender.roles = ["member"]
    event.members[0].roles = ["member"]
    core = _core(tmp_path / "unauthorized.sqlite3")
    response = asyncio.run(core.ingest_im_event(event))
    analysis = response["analysis"]
    assert len(calls) == 1
    assert analysis["processing_status"] == "rejected"
    assert analysis["oneshot_entry_committed"] is False
    assert analysis["llm_proposal"] == {"oneshot_request": REQUEST}
    assert analysis["decision"]["action"] == "processing_failed"
    assert "ONESHOT_EXECUTION_NOT_AUTHORIZED" in analysis["decision"]["reason"]
    key = response["group"]["groupKey"]
    snapshot = core.store.load_group(key)["snapshot"]
    assert snapshot["tasks"] == snapshot["agentTasks"] == []
    assert core.store.list_outbox(group_key=key, channel="im") == []
    assert core.store.list_outbox(group_key=key, channel="task") == []


def test_followup_handoff_uses_unchanged_legacy_calls_with_real_prior_sqlite_state(tmp_path, monkeypatch):
    _setup(monkeypatch)
    intake_calls = _intake(monkeypatch, lambda payload: {"message_results": [
        {"message_index": 0, **(
            {"new_one_shot": deepcopy(REQUEST)}
            if payload["messages"][0]["current_message"]["id"] == "synthetic-m1"
            else {"handoff": True}
        )},
    ]})
    path = tmp_path / "followup.sqlite3"
    core = _core(path)
    first = asyncio.run(core.ingest_im_event(_event()))
    key = first["group"]["groupKey"]
    before = core.store.load_group(key)["snapshot"]
    task_id = before["tasks"][0]["id"]
    core = _core(path)
    observed, arbitrated = [], []
    answer = "欢迎词任务还在待派发状态，文案助手小墨尚未返回结果。"

    async def observer(payload, **kwargs):
        observed.append(deepcopy(payload))
        assert task_id in {work["id"] for work in payload["work_items"]}
        assert kwargs["output_name"] != "gm_agent_observer_narrow_n1"
        raw = {"message_results": [{
            "message_index": 0, "execution_followup": "status_query", "task_deltas": [],
            "message_acts": [{"act_type": "question", "semantic_kind": "informational_query",
                              "requested_service": "information", "durability": "immediate"}],
            "context_links": [{"link_type": "task", "link_id": task_id,
                               "relation": "asks_about", "confidence": 1.0}],
        }]}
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
                            "source_delta_indexes": [], "target_agent_refs": [], "message_draft": answer},
        }
        return kwargs["parse_output"](json.dumps(raw, ensure_ascii=False)), {
            "provider": "offline-boundary", "used_mock": False, "attempt_count": 1, "usage": {},
        }

    monkeypatch.setattr("gmagent.intent_v65.provider_transport.run_structured_skill", observer)
    monkeypatch.setattr("gmagent.intent_v65.action_arbiter.run_structured_skill", arbiter)
    response = asyncio.run(core.ingest_im_event(_event(
        event_id="synthetic-event-2", message_id="synthetic-m2", text="刚才的欢迎词任务进度如何？",
    )))
    assert len(intake_calls) == 2 and len(observed) == len(arbitrated) == 1
    assert task_id in {work["id"] for work in intake_calls[-1]["work_items"]}
    assert response["analysis"]["action_plan"]["status"] == "ACCEPT"
    after = core.store.load_group(key)["snapshot"]
    assert after["tasks"] == before["tasks"] and after["agentTasks"] == before["agentTasks"]
    assert len(core.store.list_outbox(group_key=key, channel="task")) == 2
    assert [row["payload"]["content"] for row in core.store.list_outbox(group_key=key, channel="im")] == [RECEIPT, answer]
    assert old_entry_enabled() is False


@pytest.mark.parametrize("invalid", ["future_evidence", "mixed_branch"])
def test_invalid_batch_is_atomic_before_any_task_or_legacy_effect(monkeypatch, invalid):
    _setup(monkeypatch)
    request = deepcopy(REQUEST)
    if invalid == "future_evidence":
        request["evidence_message_ids"].append("synthetic-m2")
    first = {"message_index": 0, "new_one_shot": request}
    if invalid == "mixed_branch":
        first["handoff"] = True
    calls = _intake(monkeypatch, lambda _payload: {"message_results": [
        first, {"message_index": 1, "handoff": True},
    ]})
    engine = _batch_engine()
    before = deepcopy(engine.snapshot())
    messages = [{"id": f"synthetic-m{index}", "groupId": "offline-batch",
                 "author": "合成测试用户", "text": text, "metadata": {"sequence": index}}
                for index, text in enumerate((REQUEST["instruction"], "还有，缩短到三十字。"), 1)]
    expected = "independent_entry_invalid_evidence" if invalid == "future_evidence" else "independent_entry_schema"
    with pytest.raises((ValueError, RuntimeError), match=expected):
        asyncio.run(engine.ingest_message_batch(messages, force_mock=True, batch_id="invalid-i1"))
    assert len(calls) == 1
    assert engine.snapshot() == before
    assert engine.store.tasks == {} and engine.store.agent_tasks == []


def test_mixed_batch_refreshes_handoff_after_new_task_commit_using_real_state(monkeypatch):
    _setup(monkeypatch)
    intake_calls = _intake(monkeypatch, lambda payload: {"message_results": [
        {"message_index": index, **(
            {"new_one_shot": deepcopy(REQUEST)} if item["message_id"] == "synthetic-m1"
            else {"handoff": True}
        )}
        for index, item in enumerate(payload["messages"])
    ]})
    observed = []

    async def observer(payload, **kwargs):
        observed.append(deepcopy(payload))
        raw = {"message_results": [{
            "message_index": 0, "task_deltas": [],
            "message_acts": [{"act_type": "social", "semantic_kind": "none",
                              "requested_service": "none", "durability": "immediate"}],
            "context_links": [],
        }]}
        if "execution_followup" in kwargs["output_schema"]["properties"]["message_results"]["items"]["properties"]:
            raw["message_results"][0]["execution_followup"] = "none"
        return kwargs["parse_output"](json.dumps(raw)), {
            "provider": "offline-boundary", "used_mock": True, "attempt_count": 1, "usage": {},
        }

    monkeypatch.setattr("gmagent.intent_v65.provider_transport.run_structured_skill", observer)
    engine = _batch_engine()
    messages = [{"id": f"synthetic-m{index}", "groupId": "offline-batch",
                 "author": "合成测试用户", "authorId": "synthetic-human-1",
                 "authorType": "human", "text": text, "metadata": {"sequence": index}}
                for index, text in enumerate((REQUEST["instruction"], "还有，缩短到三十字。"), 1)]
    result = asyncio.run(engine.ingest_message_batch(messages, force_mock=True, batch_id="mixed-i1"))
    assert len(intake_calls) == len(observed) == 2
    assert len(engine.store.tasks) == len(engine.store.agent_tasks) == 1
    task_id = next(iter(engine.store.tasks))
    assert observed[0].get("work_items", []) == []
    assert task_id in {work["id"] for work in observed[1]["work_items"]}
    assert task_id in {work["id"] for work in intake_calls[1]["work_items"]}
    assert [item["message_id"] for item in intake_calls[1]["messages"]] == ["synthetic-m2"]
    assert result["items"][1]["analysis"]["superseded_batch_inference"]["reason"] == "new_oneshot_task_committed"
    assert [item["id"] for item in engine.store.messages] == ["synthetic-m1", "synthetic-m2"]
