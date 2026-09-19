from copy import deepcopy
from dataclasses import replace
import asyncio
import json

import pytest

from gmagent.group_formation.participant_operations import build_operation_context, compile_operations
from scripts.evaluate_participant_operations import fixture_context
from scripts.evaluate_participant_decision_profiles import prepare_case


@pytest.mark.parametrize("profile", [None, "baseline", "requester_v1"])
def test_requester_generation_context_is_opt_in_and_does_not_mutate_facts(profile):
    from gmagent.group_formation.participant_generation_profiles import requester_context
    source = {"text": "只留我和黄挺", "requesterRef": "p2", "people": [{"ref": "p2", "name": "合成发起人"}]}
    original = deepcopy(source)
    projected = requester_context(source) if profile is None else requester_context(source, profile)
    assert projected == (original if profile == "requester_v1" else {k: v for k, v in original.items() if k != "requesterRef"})
    projected["people"][0]["name"] = "只改副本"
    assert source == original


def test_unknown_requester_context_profile_is_an_explicit_configuration_error():
    from gmagent.group_formation.participant_generation_profiles import requester_context
    source = {"requesterRef": "p2"}
    with pytest.raises(ValueError, match="unsupported_participant_requester_context"):
        requester_context(source, "typo")
    assert source == {"requesterRef": "p2"}


@pytest.mark.parametrize("profile", [None, "baseline", "requester_v1"])
@pytest.mark.parametrize("model_control", [False, True])
def test_actual_interpret_dispatch_uses_selected_requester_context_without_repairing_proposal(
        tmp_path, monkeypatch, profile, model_control):
    from gmagent.group_formation.participants import ParticipantFormationService
    from gmagent.integration_store import IntegrationStore
    context, drafts, resolver = fixture_context(dict(id="requester-dispatch", text="请看看目前草稿怎么样", fixture="human"))
    service = ParticipantFormationService(IntegrationStore(tmp_path / "requester.sqlite3"))
    projected_facts = build_operation_context(context, drafts, resolver)
    original_facts = deepcopy(projected_facts)
    original_drafts = [d.model_dump() for d in drafts]
    monkeypatch.setattr("gmagent.group_formation.participant_operations.build_operation_context",
                        lambda *args: projected_facts)
    for name in ("GM_PARTICIPANT_GENERATION_PROFILE", "GM_PARTICIPANT_LIFECYCLE_GUIDANCE"):
        monkeypatch.setenv(name, "baseline")
    monkeypatch.setenv("GM_PARTICIPANT_OPERATION_PROTOCOL", "legacy")
    if profile is None:
        monkeypatch.delenv("GM_PARTICIPANT_REQUESTER_CONTEXT", raising=False)
    else:
        monkeypatch.setenv("GM_PARTICIPANT_REQUESTER_CONTEXT", profile)
    output = {"route": "related", "draft": 1, "ask": None, "ops": [{
        "op": "control" if model_control else "query", "target": None,
        "mode": "create" if model_control else "status", "value": None, "evidence": context.text}]}
    original_output = deepcopy(output)
    calls = []
    async def caller(payload, **kwargs):
        calls.append(deepcopy(payload))
        assert payload is not projected_facts
        return kwargs["parse_output"](json.dumps(output, ensure_ascii=False)), {}
    monkeypatch.setattr("gmagent.group_formation.participants.run_structured_skill", caller)
    edit, mode = asyncio.run(service.interpret(context, drafts[0], route_candidates=drafts))
    assert len(calls) == 1 and mode == "llm_ops"
    assert calls[0] == (original_facts if profile == "requester_v1" else
                       {k: v for k, v in original_facts.items() if k != "requesterRef"})
    assert projected_facts == original_facts and output == original_output
    assert [d.model_dump() for d in drafts] == original_drafts
    assert edit.semantic_metrics["decisionAudit"]["proposedOperations"] == output["ops"]
    assert edit.semantic_operations == output["ops"]
    assert edit.action == ("confirm" if model_control else "query")
    # Intentionally wrong create on a query verifies fidelity, not correctness.
    assert service.repository.list_drafts(context) == []  # Parsing never applies it.


def test_actual_interpret_invalid_requester_profile_never_calls_model_or_executes(tmp_path, monkeypatch):
    from gmagent.group_formation.participants import ParticipantFormationService
    from gmagent.integration_store import IntegrationStore
    context, drafts, _ = fixture_context(dict(id="requester-invalid", text="继续看看草稿", fixture="human"))
    service = ParticipantFormationService(IntegrationStore(tmp_path / "invalid.sqlite3"))
    original_drafts = [d.model_dump() for d in drafts]
    monkeypatch.setenv("GM_PARTICIPANT_REQUESTER_CONTEXT", "typo")
    calls = []
    async def caller(*args, **kwargs):
        calls.append(True)
        raise AssertionError("Invalid profile must fail before model dispatch")
    monkeypatch.setattr("gmagent.group_formation.participants.run_structured_skill", caller)
    edit, mode = asyncio.run(service.interpret(context, drafts[0], route_candidates=drafts))
    assert calls == [] and mode == "llm_unavailable" and edit.action == "clarify"
    assert edit.semantic_operations == [] and edit.semantic_metrics["failureCategory"] == "ValueError"
    assert [d.model_dump() for d in drafts] == original_drafts
    assert service.repository.list_drafts(context) == []


def test_requester_is_bound_to_current_event_not_first_person_or_old_draft():
    context, drafts, resolver = fixture_context(dict(id="requester-context", text="黄挺先留着", fixture="human"))
    before = [d.model_dump() for d in drafts]
    payload = build_operation_context(context, drafts, resolver)
    names = {p["ref"]: p["name"] for p in payload["people"]}
    assert payload["people"][0]["name"] == "黄挺-研发"
    assert names[payload["requesterRef"]] == "梁清-新品负责人"
    other = replace(context, requester_id="cha")
    projected = build_operation_context(other, drafts, resolver)
    assert names[projected["requesterRef"]] == "查勇-算法"
    assert before == [d.model_dump() for d in drafts]


def test_hidden_or_missing_requester_is_not_guessed_from_name_or_position():
    context, drafts, resolver = fixture_context(dict(id="hidden-requester", text="只留下我", fixture="human"))
    for members in (
        tuple(p for p in context.group_members if p["id"] != "owner"),
        tuple({**p, "metadata": {"directoryVisible": False}} if p["id"] == "owner" else p for p in context.group_members),
    ):
        payload = build_operation_context(replace(context, group_members=members), drafts, resolver)
        assert payload["requesterRef"] is None


def test_context_does_not_turn_literal_self_into_a_backend_identity_alias():
    context, drafts, resolver = fixture_context(dict(id="literal-self", text="只留下我和黄挺", fixture="human"))
    assert resolver.resolve("我", context) == []
    payload = {"route": "related", "draft": 1, "ask": None, "ops": [
        {"op": "members", "target": "human", "mode": "keep", "value": ["我", "黄挺"], "evidence": context.text}]}
    original = deepcopy(payload)
    edit, _ = compile_operations(payload, context, drafts, resolver)
    assert payload == original
    assert edit.semantic_metrics["decisionAudit"]["proposedOperations"] == original["ops"]
    assert "我" in edit.add_references  # Still unresolved, never silently changed to owner.


def test_requester_experiment_changes_only_one_context_field_not_the_prompt():
    op = dict(op="members", target="human", mode="preserve", value=["黄挺"])
    case = dict(id="self-pair", text="别删黄挺", fixture="human", repeats=1,
        rawExpected=dict(route="related", draft=1, ask=None, ops=[op]),
        oracle=dict(route="related", draft=1, ask=None, ops=[dict(op, evidence="别删黄挺")]))
    item = prepare_case(case, ["A1", "A2", "S"], compare_self_reference=True)
    assert item["armPayloads"]["A1"] == item["armPayloads"]["A2"]
    assert item["armPayloads"]["A1"] == {k:v for k,v in item["armPayloads"]["S"].items() if k != "requesterRef"}
    assert len(set(item["instructions"].values())) == 1
