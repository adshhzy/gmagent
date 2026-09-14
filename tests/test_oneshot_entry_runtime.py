from copy import deepcopy

import pytest

from gmagent.application.action_orchestrator import build_validation_context, build_work_items
from gmagent.application.execution_envelope import execution_envelopes
from gmagent.intent_shared.cost_router import CostRoute
from gmagent.intent_shared.prefilter import PrefilterResult
from gmagent.intent_v65.pipeline import PipelineItemV65
from gmagent.oneshot_entry.runtime import apply_request
from gmagent.runtime.state_store import RuntimeStateStore
from gmagent.schema import ChatMessage


def _fixture(**message_overrides):
    members = [
        {"id": "u1", "name": "小白", "actorType": "human", "decisionAuthority": True},
        {"id": "agent-text", "name": "写作助手", "actorType": "agent",
         "metadata": {"capabilities": [{"id": "text_creation"}, {"id": "translation"}]}},
    ]
    store = RuntimeStateStore(group_members=members, formation_policy="auto_authorized")
    message = ChatMessage(**{
        "id": "m1", "groupId": "g1", "author": "小白", "authorId": "u1",
        "authorType": "human", "text": "请写一段欢迎词。", "timestamp": "2026-09-15T10:00:00+08:00",
        **message_overrides,
    })
    store.add_message(message)
    request = {"instruction": "请写一段欢迎词。", "agent_ref": "agent-text",
               "capability_ids": ["text_creation"], "evidence_message_ids": ["m1"]}
    item = PipelineItemV65(
        message, PrefilterResult(True, "test"),
        CostRoute("semantic", "standard", ("test",)), None,
        {"provider": "offline-stub", "provider_call_count": 1, "semantic_invocation_count": 1},
        oneshot_request=deepcopy(request),
    )
    context = build_validation_context(
        store=store, message=message, batch_work_refs={}, group_members=members,
        formation_policy="auto_authorized", work_items=build_work_items(store),
    )
    return store, item, context, request


def test_creates_durable_linked_task_and_envelope_with_only_post_commit_receipt():
    store, item, context, request = _fixture()
    result = apply_request(request, item, store, context, store.snapshot)
    assert result["oneshot_entry_committed"] is True
    assert len(store.tasks) == len(store.agent_tasks) == 1
    task = next(iter(store.tasks.values()))
    envelope = store.agent_tasks[0]
    assert envelope["source_task_id"] == task["id"]
    assert envelope["source_task_revision"] == task["revision"]
    assert envelope["persistence"] == "durable"
    assert envelope["formal_task_required"] is True
    assert envelope["status"] == "ready_to_dispatch"
    assert envelope["target_agent_id"] == request["agent_ref"]
    assert envelope["target_agent"] == "写作助手"
    assert task["objective"] == envelope["objective"] == request["instruction"]
    assert task["is_runnable"] is True
    assert store.candidates == store.goal_tracks == store.intervention_obligations == []
    assert result["llm_proposal"] == {"oneshot_request": request}
    assert result["action_decision"] is None
    assert result["model"]["action_arbiter_count"] == 0
    assert result["model"]["provider_call_count"] == 1
    receipt = result["merge_result"]["decision"]["message_draft"]
    assert receipt == "好的，任务已创建并进入待派发队列，将由写作助手处理。"
    assert store.decisions[-1]["should_speak"] is True
    assert store.llm_calls[-1]["llm_proposal"] == result["llm_proposal"]
    assert store.llm_calls[-1]["action_decision"] is None
    assert store.llm_calls[-1]["effective_outcome"]["visible_interaction"]["message_draft"] == receipt
    restored = RuntimeStateStore()
    restored.restore(result["snapshot"])
    facts = execution_envelopes(restored)[0]
    assert facts["source_work_refs"] == [f"task:{task['id']}"]
    assert facts["status"] == "ready_to_dispatch"
    assert "result" not in facts
    assert "cancel" in facts["available_operations"]
    assert restored.tasks[task["id"]]["oneshot_request"] == request


def test_ordinary_work_is_unchanged_and_same_source_version_is_idempotent():
    store, item, context, request = _fixture()
    ordinary = {"id": "old", "title": "正在协作的任务", "status": "active", "revision": 7}
    store.tasks["old"] = deepcopy(ordinary)
    first = apply_request(request, item, store, context, store.snapshot)
    before = store.snapshot()
    restored = RuntimeStateStore()
    restored.restore(before)
    duplicate = apply_request(request, item, restored, context, restored.snapshot)
    assert duplicate["duplicate"] is True
    assert duplicate["merge_result"]["agent_tasks"] == []
    assert duplicate["merge_result"]["decision"] is None
    assert "oneshot_entry_committed" not in duplicate
    assert restored.snapshot() == before
    assert store.tasks["old"] == ordinary
    assert first["snapshot"]["tasks"][0] == ordinary
    with pytest.raises(ValueError, match="ONESHOT_SOURCE_VERSION_CONFLICT"):
        apply_request({**request, "instruction": "改成其他文本。"}, item, restored, context, restored.snapshot)
    assert restored.snapshot() == before


@pytest.mark.parametrize("change,code", [
    ({"agent_ref": "写作助手"}, "AGENT_NOT_IN_DIRECTORY"),
    ({"agent_ref": "invented"}, "AGENT_NOT_IN_DIRECTORY"),
    ({"capability_ids": ["missing"]}, "CAPABILITY_NOT_AVAILABLE"),
    ({"capability_ids": []}, "CAPABILITY_IDS_INVALID"),
    ({"evidence_message_ids": ["unknown", "m1"]}, "EVIDENCE_NOT_GROUNDED"),
    ({"evidence_message_ids": ["unknown"]}, "EVIDENCE_NOT_GROUNDED"),
    ({"instruction": ""}, "INSTRUCTION_INVALID"),
    ({"instruction": "字" * 6001}, "INSTRUCTION_INVALID"),
    ({"action": "cancel"}, "REQUEST_FIELDS_INVALID"),
])
def test_malformed_or_ungrounded_request_has_no_success_or_state_effect(change, code):
    store, item, context, request = _fixture()
    before = store.snapshot()
    with pytest.raises(ValueError, match=code):
        apply_request({**request, **change}, item, store, context, store.snapshot)
    assert store.snapshot() == before


@pytest.mark.parametrize("context_change", [
    {"formation_policy": "manual"}, {"formation_policy": "assisted"},
    {"message_active": False}, {"message_revision": 2},
    {"group_members": ()}, {"author_type": "agent"},
])
def test_context_denial_is_atomic(context_change):
    store, item, context, request = _fixture()
    before = store.snapshot()
    with pytest.raises(ValueError):
        apply_request(request, item, store, context.model_copy(update=context_change), store.snapshot)
    assert store.snapshot() == before


def test_mentions_do_not_grant_authority():
    store, item, context, request = _fixture(mentions=["agent-text"])
    members = deepcopy(context.group_members)
    members[0]["decisionAuthority"] = False
    context = context.model_copy(update={"group_members": members})
    with pytest.raises(ValueError, match="EXECUTION_NOT_AUTHORIZED"):
        apply_request(request, item, store, context, store.snapshot)
    assert not store.tasks and not store.agent_tasks and not store.decisions


def test_effect_failure_rolls_back_task_without_receipt(monkeypatch):
    store, item, context, request = _fixture()
    before, meta_before = store.snapshot(), deepcopy(item.meta)

    def fail(*args, **kwargs):
        assert len(store.tasks) == 1
        raise RuntimeError("injected projector failure")

    monkeypatch.setattr("gmagent.runtime.effect_executor.project_agent_tasks", fail)
    with pytest.raises(RuntimeError, match="injected"):
        apply_request(request, item, store, context, store.snapshot)
    assert store.snapshot() == before
    assert item.meta == meta_before


def test_long_instruction_is_not_truncated_or_reinterpreted():
    store, item, context, request = _fixture()
    request["instruction"] = "字" * 6000
    apply_request(request, item, store, context, store.snapshot)
    assert next(iter(store.tasks.values()))["objective"] == request["instruction"]
    assert store.agent_tasks[0]["objective"] == request["instruction"]


@pytest.mark.parametrize("case", ["duplicate_agent", "human_target", "cross_group_evidence", "mixed_observation"])
def test_directory_and_branch_boundaries_fail_closed(case):
    store, item, context, request = _fixture()
    if case == "duplicate_agent":
        context = context.model_copy(update={"group_members": (*context.group_members, deepcopy(context.group_members[1]))})
    elif case == "human_target":
        request["agent_ref"] = "u1"
    elif case == "cross_group_evidence":
        store.messages.append({"id": "other", "groupId": "g2"})
        request["evidence_message_ids"].append("other")
    else:
        from gmagent.domain_contracts import SemanticObservation
        item.observation = SemanticObservation(message_id="m1")
    before = store.snapshot()
    with pytest.raises(ValueError):
        apply_request(request, item, store, context, store.snapshot)
    assert store.snapshot() == before
