"""Routing isolation; synthetic, offline and without dispatch side effects."""
import asyncio
from copy import deepcopy

import pytest

from gmagent.intent_v65.contracts import UnifiedIntentBatchV65, SemanticObservation
from gmagent.openai_compatible_chat import StructuredOutputError


def _payload():
    return {
        "messages": [
            {"message_id": f"m{i}", "current_message": {"id": f"m{i}", "text": "原始输入",
             "timestamp": "2026-09-16T00:00:00Z", "author_type": "human"},
             "work_candidates": [{"work_ref": "task:t1"}]} for i in range(2)
        ],
        "formation_history": [{"id": "earlier", "text": "原始历史"}],
        "policy_context": {"formation_policy": "auto_authorized"},
        "work_items": [{"type": "task", "id": "t1", "status": "running"}],
        "group_directory": [{"id": "a", "actor_type": "agent"}],
        "future_extension": {"must_not_be_lost": True},
    }


def _meta(count=1):
    return {"provider_call_count": count, "semantic_invocation_count": 1,
            "attempts": [{"attempt": 1}], "usage": {"input_tokens": 100, "output_tokens": 10},
            "latency_ms": 20, "retry_count": 0}


@pytest.mark.parametrize("handoff", [["m0", "m1"], ["m1"], []])
def test_exact_handoff_context_and_exclusive_new_requests(monkeypatch, handoff):
    from gmagent.independent_entry import planner
    from gmagent.independent_entry.wire import IntakeResult
    original = _payload()
    captured = []
    requests = {message["message_id"]: {"instruction": "untouched"}
                for message in original["messages"] if message["message_id"] not in handoff}

    async def intake(payload, **kwargs):
        assert payload == original
        return IntakeResult(requests=requests, handoff_ids=handoff), _meta()

    async def legacy(payload, **kwargs):
        captured.append(deepcopy(payload))
        # A callee modifying its own input cannot corrupt caller snapshots.
        payload["future_extension"]["must_not_be_lost"] = False
        return UnifiedIntentBatchV65(message_results=[SemanticObservation(message_id=x) for x in handoff]), _meta(2)

    monkeypatch.setattr(planner, "run_intake", intake)
    monkeypatch.setattr(planner, "run_v65_intent_planner", legacy)
    payload = deepcopy(original)
    batch, meta = asyncio.run(planner.run_independent_planner(payload, force_mock=False, model="offline"))
    assert payload == original
    assert [o.message_id for o in batch.message_results] == handoff
    assert meta["oneshot_requests"] == requests
    assert meta["provider_call_count"] == (3 if handoff else 1)
    assert meta["usage"]["input_tokens"] == (200 if handoff else 100)
    assert meta["usage"]["output_tokens"] == (20 if handoff else 10)
    assert meta["independent_entry_call_count"] == 1
    assert meta["retry_count"] == 0  # An added stage is not a retry.
    if handoff:
        expected = deepcopy(original)
        expected["messages"] = [m for m in original["messages"] if m["message_id"] in handoff]
        assert captured == [expected]
    else:
        assert captured == []


def test_invalid_intake_never_becomes_handoff_or_partial_success(monkeypatch):
    from gmagent.independent_entry import planner

    async def intake(*args, **kwargs):
        raise StructuredOutputError("invalid batch", category="independent_entry_invalid",
                                    output_text="raw rejected proposal", response_meta={})

    async def legacy(*args, **kwargs):
        pytest.fail("Rejected proposal must not turn into successful handoff")

    monkeypatch.setattr(planner, "run_intake", intake)
    monkeypatch.setattr(planner, "run_v65_intent_planner", legacy)
    with pytest.raises(StructuredOutputError):
        asyncio.run(planner.run_independent_planner(_payload(), force_mock=False, model="offline"))


def test_old_chain_failure_preserves_intake_cost_and_rejection(monkeypatch):
    from gmagent.independent_entry import planner
    from gmagent.independent_entry.wire import IntakeResult

    async def intake(*args, **kwargs):
        return IntakeResult(requests={}, handoff_ids=["m0", "m1"]), _meta()

    async def legacy(*args, **kwargs):
        error = RuntimeError("old chain failed")
        error.planner_meta = {**_meta(), "failure_category": "provider_failure"}
        raise error

    monkeypatch.setattr(planner, "run_intake", intake)
    monkeypatch.setattr(planner, "run_v65_intent_planner", legacy)
    with pytest.raises(RuntimeError) as caught:
        asyncio.run(planner.run_independent_planner(_payload(), force_mock=False, model="offline"))
    assert caught.value.planner_meta["usage"]["input_tokens"] == 200
    assert caught.value.planner_meta["failure_category"] == "provider_failure"


def test_i1_does_not_enable_n1_action_gate_or_scope(monkeypatch):
    from gmagent.oneshot_entry import enabled
    monkeypatch.setenv("GM_AGENT_ONESHOT_ENTRY_VERSION", "legacy")
    monkeypatch.setenv("GM_AGENT_INDEPENDENT_ENTRY_VERSION", "i1b")
    assert enabled() is False


def test_handoff_preserves_actual_legacy_prompt_schema_tool_payload_and_budget(monkeypatch):
    import json
    from gmagent.intent_v65.pipeline import SemanticObservationPipelineV65
    from gmagent.schema import ChatMessage

    monkeypatch.setenv("GM_AGENT_ONESHOT_ENTRY_VERSION", "legacy")
    monkeypatch.setenv("GM_AGENT_SEMANTIC_WIRE_VERSION", "6.9")
    monkeypatch.setenv("GM_AGENT_PROTOCOL_COMPAT_ENABLED", "1")
    captured = []

    async def observer(payload, **kwargs):
        stable = {k: v for k, v in kwargs.items() if k not in {"parse_output", "mock_factory"}}
        captured.append(json.dumps({"payload": payload, **stable}, sort_keys=True, ensure_ascii=False))
        return UnifiedIntentBatchV65(message_results=[SemanticObservation(message_id="stable-m")]), _meta()

    async def intake(payload, **kwargs):
        parsed = kwargs["parse_output"](json.dumps({"message_results": [{"message_index": 0, "handoff": True}]}))
        return parsed, _meta()

    monkeypatch.setattr("gmagent.intent_v65.provider_transport.run_structured_skill", observer)
    monkeypatch.setattr("gmagent.independent_entry.provider.run_structured_skill", intake)
    message = ChatMessage.model_validate({"id": "stable-m", "groupId": "synthetic",
        "author": "林小禾", "authorId": "human", "timestamp": "2026-09-16T00:00:00Z",
        "text": "上线时间存在冲突，大家一起看看怎么协调。"})
    kwargs = dict(messages=[message], recent_messages=[], tasks={}, candidates=[], goals=[],
                  group_members=[{"id": "human", "name": "林小禾", "actorType": "human"}],
                  model="deepseek-v4-flash", force_mock=False, formation_policy="auto_authorized")
    pipeline = SemanticObservationPipelineV65()
    monkeypatch.setenv("GM_AGENT_INDEPENDENT_ENTRY_VERSION", "off")
    before = asyncio.run(pipeline.analyze(**kwargs))
    monkeypatch.setenv("GM_AGENT_INDEPENDENT_ENTRY_VERSION", "i1b")
    after = asyncio.run(pipeline.analyze(**kwargs))
    assert len(captured) == 2 and captured[0] == captured[1]
    assert before.items[0].observation == after.items[0].observation
    assert after.items[0].oneshot_request is None
    assert after.shared_meta["independent_entry_call_count"] == 1
