"""Typed affordance/re-decision checks, not claims of LLM semantic accuracy."""
import asyncio
from copy import deepcopy
import json

import pytest

from gmagent.independent_entry.wire import IntakeWire
from gmagent.independent_entry.provider import run_intake
from gmagent.independent_entry.authorization_i11 import authorized_payload
from gmagent.openai_compatible_chat import StructuredOutputError


def fixture():
    return {"policy_context": {"formation_policy": "auto_authorized"},
        "trusted_new_request_permissions": {"m1": True},
        "group_directory": [
            {"id": "u", "name": "小林", "actor_type": "human", "formation_authority": True},
            {"id": "writer", "actor_type": "agent", "capability_ids": ["creative_writing", "summarization"]},
            {"id": "data", "actor_type": "agent", "capability_ids": ["data_analysis"]}],
        "messages": [{"message_id": "m1", "current_message": {
            "id": "m1", "author_id": "u", "author_type": "human", "text": "帮我写个生日祝福"}}]}


def proposal():
    return {"message_results": [{"message_index": 0, "text_operation": "compose", "new_one_shot": {
        "instruction": "写一个生日祝福", "agent_ref": "writer", "capability_ids": ["creative_writing"],
        "evidence_message_ids": ["m1"]}}]}


def parse(wire, data):
    return wire.parse(json.dumps(data, ensure_ascii=False))


def test_i11_projects_request_without_changing_original_typed_proposal():
    payload, raw = fixture(), proposal()
    before, original = deepcopy(payload), deepcopy(raw)
    wire = IntakeWire(payload, "i11")
    result = parse(wire, raw)
    assert payload == before == wire.payload
    assert raw == original == wire.last_proposal
    assert result.requests["m1"] == raw["message_results"][0]["new_one_shot"]


@pytest.mark.parametrize("change", ["no_authority", "deny_admin", "invalid_grant", "null_grant", "unknown_actor", "agent_author", "assisted", "non_text_only"])
def test_trusted_noneligible_inputs_offer_handoff_but_never_create_or_rewrite(change):
    payload = fixture()
    actor = payload["group_directory"][0]
    if change == "no_authority":
        actor["formation_authority"] = False
    elif change == "deny_admin":
        actor["execution_authority"] = "none"
    elif change == "invalid_grant":
        actor["execution_authority"] = True
    elif change == "null_grant":
        actor["execution_authority"] = None
    elif change == "unknown_actor":
        payload["messages"][0]["current_message"]["author_id"] = "unknown"
    elif change == "agent_author":
        payload["messages"][0]["current_message"]["author_type"] = "agent"
    elif change == "assisted":
        payload["policy_context"]["formation_policy"] = "assisted"
    else:
        payload["group_directory"].pop(1)
    member = {"id": "u", "name": "小林", "decision_authority": actor["formation_authority"]}
    if "execution_authority" in actor:
        member["metadata"] = {"execution_authority": actor["execution_authority"]}
    payload = authorized_payload(payload, [member])
    wire = IntakeWire(payload, "i11")
    raw = proposal()
    with pytest.raises(StructuredOutputError):
        parse(wire, raw)
    assert wire.last_proposal == raw
    assert parse(wire, {"message_results": [{"message_index": 0, "handoff": True}]}).handoff_ids == ["m1"]


def test_explicit_own_request_grant_not_group_authority_needed():
    payload = fixture()
    payload["group_directory"][0].update(formation_authority=False, execution_authority="own_requests")
    payload = authorized_payload(payload, [{"id": "u", "name": "小林", "metadata": {"execution_authority": "own_requests"}}])
    assert parse(IntakeWire(payload, "i11"), proposal()).requests


@pytest.mark.parametrize("member,expected", [
    ({"role": "admin"}, True), ({"role": "incident_commander"}, False),
    ({"formation_authority": True}, False), ({"metadata": {"decision_authority": True}}, True),
    ({"role": "admin", "metadata": {"execution_authority": None}}, False),
])
def test_intake_does_not_confuse_formation_flag_with_submission_permission(member, expected):
    payload = fixture()
    payload["trusted_new_request_permissions"] = {"m1": not expected}
    projected = authorized_payload(payload, [{"id": "u", **member}])
    assert projected["trusted_new_request_permissions"] == {"m1": expected}
    assert payload["trusted_new_request_permissions"] == {"m1": not expected}


def test_missing_trusted_permission_never_falls_back_to_old_formation_flag():
    payload = fixture()
    del payload["trusted_new_request_permissions"]
    with pytest.raises(StructuredOutputError):
        parse(IntakeWire(payload, "i11"), proposal())


def test_i11_authority_projection_does_not_enter_or_change_legacy_input(monkeypatch):
    from gmagent.independent_entry import planner
    from gmagent.independent_entry.wire import IntakeResult
    from gmagent.intent_v65.contracts import UnifiedIntentBatchV65
    monkeypatch.setenv("GM_AGENT_INDEPENDENT_ENTRY_VERSION", "i11")
    monkeypatch.setenv("GM_AGENT_ONESHOT_ENTRY_VERSION", "legacy")
    payload = fixture()
    payload.pop("trusted_new_request_permissions")
    original, seen = deepcopy(payload), []

    async def intake(sent, **kwargs):
        assert sent["trusted_new_request_permissions"] == {"m1": True}
        return IntakeResult({}, ["m1"]), {"provider_call_count": 1}

    async def legacy(sent, **kwargs):
        seen.append(deepcopy(sent))
        return UnifiedIntentBatchV65(message_results=[]), {"provider_call_count": 1}

    monkeypatch.setattr(planner, "run_intake", intake)
    monkeypatch.setattr(planner, "run_v65_intent_planner", legacy)
    asyncio.run(planner.run_independent_planner(payload, force_mock=False, model="test",
        group_members=[{"id": "u", "role": "admin"}]))
    assert seen == [original] and payload == original


@pytest.mark.parametrize("change", ["data_agent", "cross_operation", "missing_operation", "extra_operation", "extra_request"])
def test_typed_text_operations_no_cross_capability_or_partial_acceptance(change):
    raw = proposal()
    item = raw["message_results"][0]
    if change == "data_agent":
        item["new_one_shot"].update(agent_ref="data", capability_ids=["data_analysis"])
    elif change == "cross_operation":
        item["text_operation"] = "summarize"
    elif change == "missing_operation":
        item.pop("text_operation")
    elif change == "extra_operation":
        item["text_operation"] = "answer_question"
    else:
        item["handoff"] = True
    with pytest.raises(StructuredOutputError):
        parse(IntakeWire(fixture(), "i11"), raw)


def test_mixed_batch_permissions_bound_to_index_and_atomic():
    payload, raw = fixture(), proposal()
    payload["messages"].append({"message_id": "m2", "current_message": {
        "id": "m2", "author_id": "unknown", "author_type": "human"}})
    raw["message_results"].append({"message_index": 1, "handoff": True})
    wire = IntakeWire(payload, "i11")
    assert parse(wire, raw).handoff_ids == ["m2"]
    raw["message_results"][1] = deepcopy(raw["message_results"][0])
    raw["message_results"][1].update(message_index=1)
    raw["message_results"][1]["new_one_shot"]["evidence_message_ids"] = ["m2"]
    with pytest.raises(StructuredOutputError):
        parse(wire, raw)


@pytest.mark.parametrize("terminal", [False, True])
def test_one_real_provider_redeliberation_preserves_rejected_proposal(monkeypatch, terminal):
    import gmagent.structured_llm as structured
    monkeypatch.setenv("GM_AGENT_ONESHOT_ENTRY_VERSION", "legacy")
    monkeypatch.setenv("GM_AGENT_PROTOCOL_COMPAT_ENABLED", "1")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "isolated-offline-test")
    monkeypatch.setenv("GM_AGENT_MOCK", "0")
    monkeypatch.setattr(structured, "_retry_backoff_seconds", lambda _: 0)
    invalid = proposal()
    invalid["message_results"][0]["new_one_shot"].update(agent_ref="data", capability_ids=["data_analysis"])
    invalid_text = json.dumps(invalid, ensure_ascii=False)
    calls = []

    async def fake_provider(payload, **kwargs):
        calls.append(deepcopy(payload))
        raw = invalid_text if len(calls) == 1 or terminal else json.dumps({"message_results": [{"message_index": 0, "handoff": True}]})
        result = kwargs["parse_output"](raw)
        return result, {"usage": {"input_tokens": 10, "output_tokens": 2, "total_tokens": 12}}

    monkeypatch.setattr(structured, "_call_provider", fake_provider)
    if terminal:
        with pytest.raises(StructuredOutputError) as error:
            asyncio.run(run_intake(fixture(), force_mock=False, model="deepseek:deepseek-v4-flash", version="i11"))
        meta = error.value.planner_meta
        assert meta["independent_entry"]["status"] == "failed"
    else:
        result, meta = asyncio.run(run_intake(fixture(), force_mock=False, model="deepseek:deepseek-v4-flash", version="i11"))
        assert result.handoff_ids == ["m1"] and not result.requests
    assert len(calls) == meta["provider_call_count"] == 2
    assert calls[1]["intake_redecision"]["original_proposal"] == invalid_text
    attempts = meta["protocol_compatibility"]["attempts"]
    assert len(attempts) == 2 and attempts[0]["status"] == "rejected"
    assert attempts[0]["original_output"] == invalid_text
    assert meta["independent_entry"]["semantic_repairs"] == 0
