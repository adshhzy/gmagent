"""Typed answer evidence is supplied by the model and survives unchanged."""
import asyncio
from copy import deepcopy
import json
from pathlib import Path

import pytest

from gmagent.action_protocol import ValidationContext, compile_action_plan
from gmagent.action_protocol.contracts import ActionPlan
from gmagent.domain_contracts import ActionProposalSet, InteractionProposal
from gmagent.intent_v65 import action_arbiter
from gmagent.intent_v65.action_arbiter_prompt_v65 import ACTION_ARBITER_V69_INSTRUCTIONS
from gmagent.intent_v65.action_wire_codec_v693 import ROOT_KEYS, PARTICIPATION_KEYS, INTERACTION_KEYS
from gmagent.intent_v65.answer_grounding import validate_answer_grounding
from gmagent.intent_v65.action_revision_schema import scoped_revision_schema
from gmagent.intent_v65.action_schema_scope import scoped_action_schema
from gmagent.intent_v65.context_answer_contract import INSTRUCTIONS, instructions
from gmagent.intent_v65.contracts import SemanticObservation
from gmagent.intent_v65.schema_validation import validate_schema_data


@pytest.fixture
def fixture(monkeypatch):
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", "i14")
    monkeypatch.setenv("GM_AGENT_ONESHOT_ENTRY_VERSION", "legacy")
    monkeypatch.setenv("GM_AGENT_ACTION_WIRE_VERSION", "6.9")
    value = json.loads((Path(__file__).parent / "fixtures/i14r4_context_answer_archived.json").read_text(encoding="utf-8"))
    return value, SemanticObservation.model_validate(value["observation"])


def parse_once(monkeypatch, fixture, raw):
    a, obs = fixture
    async def replay(payload, **kwargs):
        assert INSTRUCTIONS in kwargs["instructions"]
        return kwargs["parse_output"](json.dumps(raw, ensure_ascii=False)), {}
    monkeypatch.setattr(action_arbiter, "run_structured_skill", replay)
    return asyncio.run(action_arbiter.arbitrate_action(a["payload"], obs, model="offline", force_mock=False))[0]


def annotated(a, mode):
    raw = deepcopy(a["raw"])
    raw["interaction"]["answer_evidence"] = {"mode": mode}
    if mode == "provided_context":
        raw["interaction"]["answer_evidence"]["message_ids"] = [a["payload"]["recent_messages"][0]["id"]]
    return raw


@pytest.mark.parametrize("mode", ["provided_context", "unverified"])
def test_model_authored_evidence_survives_parser_compiler_and_storage(fixture, monkeypatch, mode):
    a, obs = fixture; raw = annotated(a, mode); before = deepcopy(raw)
    decision = parse_once(monkeypatch, fixture, raw)
    proposal = decision.proposals.interaction
    assert proposal.message_draft == a["raw"]["interaction"]["message_draft"]
    assert proposal.answer_evidence.model_dump(mode="json") == raw["interaction"]["answer_evidence"]
    plan = compile_action_plan(obs, ValidationContext(
        message_id=obs.message_id, group_id="synthetic-context-report", author=a["payload"]["current_message"]["author"],
        group_members=tuple(a["group_members"]), work_items=tuple(a["payload"]["work_items"]),
    ), decision=decision)
    assert plan.status == "ACCEPT" and plan.interaction == proposal and not plan.execution_actions
    restored = ActionPlan.model_validate_json(plan.model_dump_json())
    assert restored.interaction == proposal
    assert raw == before


def test_original_without_model_evidence_is_rejected_not_enriched(fixture, monkeypatch):
    a, _ = fixture; before = deepcopy(a["raw"])
    with pytest.raises(ValueError, match="answer_evidence"):
        parse_once(monkeypatch, fixture, a["raw"])
    assert a["raw"] == before


@pytest.mark.parametrize("value", [None, {"mode":"unverified", "message_ids":["invented"]},
    {"mode":"provided_context", "message_ids":[]}, {"mode":"live_verified"}])
def test_invalid_evidence_union_rejected(fixture, monkeypatch, value):
    a, _ = fixture; raw = deepcopy(a["raw"]); raw["interaction"]["answer_evidence"] = value
    with pytest.raises(ValueError): parse_once(monkeypatch, fixture, raw)


def test_foreign_or_unprovided_source_rejected(fixture, monkeypatch):
    a, _ = fixture; raw = annotated(a, "provided_context")
    raw["interaction"]["answer_evidence"]["message_ids"] = ["another-group-message"]
    with pytest.raises(ValueError, match="answer_evidence_unknown_message_id"):
        parse_once(monkeypatch, fixture, raw)


def test_evidence_does_not_bypass_explicit_agent_addressee(fixture, monkeypatch):
    a, obs = fixture
    decision = parse_once(monkeypatch, fixture, annotated(a, "unverified"))
    a["payload"]["trusted_action_facts"]["explicit_agent_refs"] = ["agent-exact"]
    a["payload"]["trusted_action_facts"]["gm_explicitly_addressed"] = False
    with pytest.raises(ValueError, match="direct_answer_cannot_replace_explicit_agent_invocation"):
        validate_answer_grounding(decision, obs, a["payload"])


def test_old_envelopes_are_not_enriched_with_null_evidence(fixture):
    from gmagent.intent_v65.action_wire_v69 import project_sparse_action
    a, obs = fixture
    old = project_sparse_action(a["raw"], obs).proposals.interaction
    assert type(old) is InteractionProposal
    assert "answer_evidence" not in old.model_dump()
    assert ActionProposalSet.model_validate_json(ActionProposalSet(interaction=old).model_dump_json()).interaction == old


@pytest.mark.parametrize("version", ["legacy", "i12", "i13"])
def test_legacy_does_not_offer_or_accept_new_wire_field(fixture, monkeypatch, version):
    a, obs = fixture
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", version)
    assert instructions("base", obs, a["payload"]) == "base"
    schema = scoped_action_schema(obs, a["payload"])
    assert "answer_evidence" not in schema["properties"]["interaction"]["anyOf"][0]["properties"]


def test_ordinary_scope_has_no_prompt_or_schema_expansion(fixture):
    a, obs = fixture
    obs = obs.model_copy(update={"message_acts": tuple(act.model_copy(update={"semantic_kind":"task_update"}) for act in obs.message_acts)})
    assert instructions(ACTION_ARBITER_V69_INSTRUCTIONS, obs, a["payload"]) == ACTION_ARBITER_V69_INSTRUCTIONS
    assert "answer_evidence" not in scoped_action_schema(obs, a["payload"])["properties"]["interaction"]["anyOf"][0]["properties"]


def test_silence_remains_a_model_choice(fixture, monkeypatch):
    a, _ = fixture; raw = deepcopy(a["raw"])
    raw["participation"].update(disposition="silent", basis="no_added_value")
    raw["interaction"] = None
    assert parse_once(monkeypatch, fixture, raw).proposals.interaction is None


@pytest.mark.parametrize("wire", ["6.5", "6.9", "6.9.3", "6.9.4"])
def test_all_wire_versions_preserve_evidence(fixture, monkeypatch, wire):
    a, obs = fixture; raw = annotated(a, "provided_context")
    monkeypatch.setenv("GM_AGENT_ACTION_WIRE_VERSION", wire)
    if wire == "6.5":
        from gmagent.intent_v65.action_wire_v69 import project_sparse_action
        decision = project_sparse_action(raw, obs)
        raw = {"message_id":obs.message_id, "participation":{**raw["participation"],
            "basis_evidence_message_ids":[obs.message_id], "confidence":1.0},
            "work_readiness":[], "interaction":decision.proposals.interaction.model_dump(mode="json"), "execution":[]}
        # Full initial/revision schemas share the same optional decision space.
        for factory in (scoped_action_schema, scoped_revision_schema):
            validate_schema_data(raw, factory(obs, a["payload"]), error_prefix="test")
    elif wire == "6.9.3":
        def rename(value, keys): return {keys.get(k,k):v for k,v in value.items()}
        raw["participation"] = rename(raw["participation"], PARTICIPATION_KEYS)
        raw["interaction"] = rename(raw["interaction"], INTERACTION_KEYS)
        raw = rename(raw, ROOT_KEYS)
    elif wire == "6.9.4": raw["participation"]["basis_summary"] = None
    decision = parse_once(monkeypatch, fixture, raw)
    assert decision.proposals.interaction.answer_evidence.mode == "provided_context"
