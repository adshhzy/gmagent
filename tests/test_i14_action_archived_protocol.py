"""Replay frozen synthetic real-model outputs offline; do not call a provider."""
import asyncio
from copy import deepcopy
import json
from pathlib import Path

from jsonschema import Draft202012Validator
import pytest

from gmagent.action_protocol import ValidationContext, compile_action_plan
from gmagent.intent_v65 import action_revision_v65
from gmagent.intent_v65.action_approval_schema import validate_action_wire_schema
from gmagent.intent_v65.action_envelope import parse_action_envelope_data
from gmagent.intent_v65.action_revision_schema import scoped_revision_schema
from gmagent.intent_v65.action_wire_v69 import scoped_sparse_action_schema
from gmagent.intent_v65.contracts import SemanticObservation


FIXTURE = Path(__file__).with_name("fixtures") / "i14_action_protocol_archived_20260917.json"


def _archive():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def test_archived_legal_authorization_passes_without_rewriting_raw_proposal(monkeypatch):
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", "i14")
    archived = _archive()["authorization"]
    payload, raw = archived["payload"], archived["raw"]
    original = deepcopy(archived)
    assert not payload["trusted_action_facts"]["explicit_agent_refs"]
    old_errors = list(Draft202012Validator(archived["schema"]).iter_errors(raw))
    assert len(old_errors) == 1 and list(old_errors[0].path) == ["interaction"]
    observation = SemanticObservation.model_validate(payload["semantic_observation"])
    schema = scoped_revision_schema(observation, payload)
    expected = deepcopy(archived["schema"])
    expected.pop("allOf")
    actions = expected["properties"]["interaction"]["anyOf"][0]["properties"]["action"]
    actions["enum"] = sorted(set(actions["enum"]) | {"request_authorization"})
    assert schema == expected
    Draft202012Validator(schema).validate(raw)
    validate_action_wire_schema(raw, schema, error_prefix="archived")
    assert archived == original


def test_archived_action_purpose_mismatch_still_rejected(monkeypatch):
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", "i14")
    archived = _archive()["authorization"]
    observation = SemanticObservation.model_validate(archived["payload"]["semantic_observation"])
    schema = scoped_revision_schema(observation, archived["payload"])
    with pytest.raises(ValueError, match="archived"):
        validate_action_wire_schema(archived["mismatched_raw"], schema, error_prefix="archived")


def test_archived_revision_does_not_force_authorization_or_allow_rejected_dispatch(monkeypatch):
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", "i14")
    archived = _archive()["authorization"]
    payload = archived["payload"]
    observation = SemanticObservation.model_validate(payload["semantic_observation"])
    schema = scoped_revision_schema(observation, payload)
    silent = deepcopy(archived["raw"])
    silent["interaction"] = None
    silent["participation"].update({"disposition": "silent", "basis": "no_added_value"})
    Draft202012Validator(schema).validate(silent)
    assert parse_action_envelope_data(silent).proposals.interaction is None
    rejected = deepcopy(archived["raw"])
    rejected["execution"] = payload["current_action_decision"]["proposals"]["execution"]
    assert rejected["execution"] and not Draft202012Validator(schema).is_valid(rejected)


def test_archived_authorization_full_revision_parser_and_compiler_keep_original_message(monkeypatch):
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", "i14")
    archived = _archive()["authorization"]
    payload, raw = archived["payload"], archived["raw"]
    observation = SemanticObservation.model_validate(payload["semantic_observation"])
    calls = []

    async def replay_provider(payload, **kwargs):
        calls.append(kwargs["output_schema"])
        return kwargs["parse_output"](json.dumps(raw, ensure_ascii=False)), {}

    monkeypatch.setattr(action_revision_v65, "run_structured_skill", replay_provider)
    decision, _ = asyncio.run(action_revision_v65.revise_action_decision(
        payload, observation, model="offline-replay", force_mock=False,
    ))
    assert len(calls) == 1
    assert decision == parse_action_envelope_data(raw)
    members = tuple({
        "id": member["id"], "name": member["name"], "actorType": member["actor_type"],
        "decisionAuthority": member["formation_authority"], "capabilities": member["capability_ids"],
    } for member in payload["group_directory"])
    context = ValidationContext(
        message_id=observation.message_id, group_id=payload["current_message"]["groupId"],
        author=payload["current_message"]["author"], formation_policy="auto_authorized",
        group_members=members, work_items=tuple(payload["work_items"]),
    )
    plan = compile_action_plan(observation, context, decision=decision)
    assert plan.status == "NEEDS_APPROVAL"  # unauthorized formation stays rejected
    assert [(verdict.action, verdict.verdict) for verdict in plan.verdicts
            if verdict.proposal_kind == "interaction"] == [("request_authorization", "ACCEPT")]
    assert plan.interaction is not None
    assert plan.interaction.action == "request_authorization"
    assert plan.interaction.message_draft == raw["interaction"]["message_draft"]
    assert plan.execution_actions == () and plan.state_actions == ()


@pytest.mark.parametrize("index", [0, 1])
def test_archived_queued_schemas_only_lose_unreachable_approval_condition(monkeypatch, index):
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", "i14")
    fixture = _archive()
    archived = fixture["queued"][index]
    payload = archived["payload"]
    observation = SemanticObservation.model_validate(
        fixture["queued_observations"][payload["current_message"]["id"]],
    )
    assert archived["schema"]["properties"]["execution"]["maxItems"] == 0
    expected = deepcopy(archived["schema"])
    assert len(expected.pop("allOf")) == 1
    schema = scoped_sparse_action_schema(observation, payload)
    assert schema == expected
