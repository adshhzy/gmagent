"""Offline I1.4 action protocol contracts, not a model-accuracy measurement."""
import asyncio
from copy import deepcopy
import json

import pytest
from jsonschema import Draft202012Validator

from gmagent.action_protocol import ValidationContext, compile_action_plan
from gmagent.action_protocol.validators.execution_consistency import validate_execution_consistency
from gmagent.domain_contracts import ActionDecision, ActionProposalSet, InteractionProposal
from gmagent.intent_v65 import action_arbiter, action_pipeline, action_revision_v65
from gmagent.intent_v65.action_approval_schema import constrain_approval_schema, validate_action_wire_schema
from gmagent.intent_v65.action_envelope import parse_action_envelope_data
from gmagent.intent_v65.action_revision_schema import scoped_revision_schema
from gmagent.intent_v65.action_schema_execution import execution_actions
from gmagent.intent_v65.action_schema_scope import scoped_action_schema
from gmagent.intent_v65.action_wire_codec_v693 import (
    ROOT_KEYS, PARTICIPATION_KEYS, READINESS_KEYS, INTERACTION_KEYS, EXECUTION_KEYS,
    compact_action_schema,
)
from gmagent.intent_v65.action_wire_v69 import scoped_sparse_action_schema
from gmagent.schema import ChatMessage, UserExecutionPlan, UserPlanSubtask
from test_intent_v65_architecture import _observation, _decision


def _payload():
    return {
        "current_message": {"id": "m1"},
        "group_directory": [{"id": "a1", "actor_type": "agent"}],
        "trusted_action_facts": {"gm_explicitly_addressed": True},
    }


def _wire(*, sparse=False):
    result = {
        "message_id": "m1",
        "participation": {
            "disposition": "act_now", "basis": "explicit_request", "human_coverage": "none",
            "silence_risk": "medium", "interruption_cost": "low", "basis_summary": "需申请",
            "basis_evidence_message_ids": ["m1"], "confidence": 1,
        },
        "work_readiness": [{
            "source_delta_index": 0, "status": "needs_authorization",
            "collaboration_state": "actionable", "gaps": ["执行权限"],
            "evidence_message_ids": ["m1"], "summary": "等待授权", "confidence": 1,
        }],
        "interaction": None,
        "execution": [{
            "proposal_id": "approval-1", "action": "request_approval",
            "source_delta_indexes": [0], "target_agent_refs": [], "effect_level": "none",
            "instruction": None, "evidence_message_ids": ["m1"], "reason_code": "approval", "confidence": 1,
        }],
    }
    if sparse:
        result.pop("message_id")
        for key in ("basis_evidence_message_ids", "confidence"):
            result["participation"].pop(key)
        for key in ("evidence_message_ids", "summary", "confidence"):
            result["work_readiness"][0].pop(key)
        for key in ("proposal_id", "evidence_message_ids", "reason_code", "confidence"):
            result["execution"][0].pop(key)
    return result


def _interaction(action="request_authorization", message="请有权限的负责人确认是否执行。", *, sparse=False):
    result = {
        "action": action, "purpose": {
            "request_authorization": "request_authority", "ask_clarification": "clarify_missing_information",
            "notify_coordination": "coordinate_blocker", "risk_reminder": "warn_risk",
            "direct_answer": "answer_request",
        }[action],
        "timing_basis": "blocking_clarification", "target_scope": "group",
        "source_delta_indexes": [0], "target_agent_refs": [], "message_draft": message,
        "evidence_message_ids": ["m1"], "reason_code": "request", "confidence": 1,
    }
    if sparse:
        for key in ("evidence_message_ids", "reason_code", "confidence"):
            result.pop(key)
    return result


@pytest.mark.parametrize("factory", [scoped_action_schema, scoped_sparse_action_schema, scoped_revision_schema])
@pytest.mark.parametrize("interaction", [None, "blank", "wrong_action", "private", "valid"])
def test_initial_sparse_and_revision_share_conditional_approval_contract(monkeypatch, factory, interaction):
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", "i14")
    sparse = factory is scoped_sparse_action_schema
    schema = factory(_observation(), _payload())
    Draft202012Validator.check_schema(schema)
    data = _wire(sparse=sparse)
    if interaction is not None:
        data["interaction"] = _interaction(
            "direct_answer" if interaction == "wrong_action" else "request_authorization",
            " \n\t " if interaction == "blank" else "请确认是否执行。", sparse=sparse,
        )
        if interaction == "private":
            data["interaction"]["target_scope"] = "private"
    assert Draft202012Validator(schema).is_valid(data) is (interaction in {"valid", "private"})
    original = deepcopy(data)
    validate_action_wire_schema(data, schema, error_prefix="test")
    assert data == original  # no repair, omitted text or changed action


@pytest.mark.parametrize("approval_index", [0, 1])
def test_any_approval_in_multi_execution_requires_visible_interaction(monkeypatch, approval_index):
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", "i14")
    schema = scoped_action_schema(_observation(), _payload())
    data = _wire()
    data["execution"] *= 2
    data["execution"] = deepcopy(data["execution"])
    data["execution"][1 - approval_index] = {**data["execution"][1 - approval_index], "action": "decompose_task"}
    assert not Draft202012Validator(schema).is_valid(data)
    data["interaction"] = _interaction()
    assert Draft202012Validator(schema).is_valid(data)
    data["execution"] = []
    data["interaction"] = None
    data["participation"]["disposition"] = "silent"
    assert Draft202012Validator(schema).is_valid(data)


def test_compact_wire_condition_uses_compact_nested_keys(monkeypatch):
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", "i14")
    schema = compact_action_schema(scoped_sparse_action_schema(_observation(), _payload()))
    data = _wire(sparse=True)
    data["interaction"] = _interaction(sparse=True)
    alias = lambda value, names: {names.get(key, key): item for key, item in value.items()}
    data["participation"] = alias(data["participation"], PARTICIPATION_KEYS)
    data["work_readiness"] = [alias(item, READINESS_KEYS) for item in data["work_readiness"]]
    data["execution"] = [alias(item, EXECUTION_KEYS) for item in data["execution"]]
    data["interaction"] = alias(data["interaction"], INTERACTION_KEYS)
    data = alias(data, ROOT_KEYS)
    Draft202012Validator.check_schema(schema)
    assert Draft202012Validator(schema).is_valid(data)
    data["i"] = None
    assert not Draft202012Validator(schema).is_valid(data)
    data["e"] = []
    assert Draft202012Validator(schema).is_valid(data)


def test_parser_still_rejects_invalid_enum_and_unrelated_schema_errors(monkeypatch):
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", "i14")
    schema = scoped_action_schema(_observation(), _payload())
    data = _wire()
    data["execution"][0]["action"] = "invented_action"
    with pytest.raises(ValueError, match="test"):
        validate_action_wire_schema(data, schema, error_prefix="test")
    data = _wire()
    schema.setdefault("allOf", []).append({"properties": {"message_id": {"const": "different"}}})
    with pytest.raises(ValueError, match="different"):
        validate_action_wire_schema(data, schema, error_prefix="test")


@pytest.mark.parametrize("version", ["legacy", "i12", "i13"])
def test_older_version_schema_unchanged_and_still_accepts_parseable_original(monkeypatch, version):
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", version)
    schema = scoped_action_schema(_observation(), _payload())
    original = deepcopy(schema)
    constrain_approval_schema(schema)
    assert schema == original and "allOf" not in schema
    assert Draft202012Validator(schema).is_valid(_wire())


@pytest.mark.parametrize("message,scope", [(" \n\t", "group"), (None, "group"), ("请确认", "agent_only")])
def test_compiler_rejects_nonvisible_approval_without_rewriting_model(monkeypatch, message, scope):
    interaction = InteractionProposal.model_validate({**_interaction(message=message), "target_scope": scope})
    approval = _decision().proposals.execution[0].model_copy(update={"action": "request_approval"})
    decision = ActionDecision(message_id="m1", proposals=ActionProposalSet(interaction=interaction, execution=(approval,)))
    original = decision.model_dump(mode="json")
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", "i14")
    assert validate_execution_consistency(approval, decision)[0].code == "APPROVAL_REQUEST_REQUIRES_VISIBLE_INTERACTION"
    assert decision.model_dump(mode="json") == original
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", "i13")
    assert validate_execution_consistency(approval, decision) == ()


@pytest.mark.parametrize("module,function", [(action_arbiter, "arbitrate_action"), (action_revision_v65, "revise_action_decision")])
@pytest.mark.parametrize("wire_version", ["6.5", "6.9"])
def test_provider_noncompliant_approval_is_preserved_for_explicit_compiler_revision(monkeypatch, module, function, wire_version):
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", "i14")
    monkeypatch.setenv("GM_AGENT_ACTION_WIRE_VERSION", wire_version)
    raw = _wire(sparse=wire_version == "6.9" and module is action_arbiter)
    calls = []

    async def fake_provider(payload, **kwargs):
        calls.append(kwargs)
        assert not Draft202012Validator(kwargs["output_schema"]).is_valid(raw)
        return kwargs["parse_output"](json.dumps(raw)), {}

    monkeypatch.setattr(module, "run_structured_skill", fake_provider)
    decision, _ = asyncio.run(getattr(module, function)(
        _payload(), _observation(), model="offline", force_mock=False,
    ))
    assert len(calls) == 1
    assert decision.proposals.interaction is None
    assert decision.proposals.execution[0].action == "request_approval"
    plan = compile_action_plan(_observation(), _context(), decision=decision)
    assert plan.status == "NEEDS_REVISION"
    assert plan.interaction is None and not plan.execution_actions
    assert action_revision_v65.needs_action_revision(plan)


def _context():
    return ValidationContext(
        message_id="m1", group_id="group", author="负责人", formation_policy="auto_authorized",
        group_members=({"id": "owner", "name": "负责人", "actorType": "human", "decisionAuthority": True},),
    )


def test_failed_revision_retains_invalid_approval_not_successful_silence(monkeypatch):
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", "i14")
    decision = parse_action_envelope_data(_wire())
    original = decision.model_dump(mode="json")
    calls = []

    async def failed_revision(payload, observation, **kwargs):
        calls.append(payload)
        assert payload["current_action_decision"] == original
        raise TimeoutError("offline transport failure")

    monkeypatch.setattr(action_pipeline, "revise_action_decision", failed_revision)
    meta = {}
    phase = asyncio.run(action_pipeline.resolve_action_phase(
        message=ChatMessage(id="m1", author="负责人", text="请确认", timestamp="2026-09-17T10:00:00Z"),
        observation=_observation(), context=_context(), provider_required=True,
        call_meta=meta, recent_messages=[], recent_interventions=[], group_members=[],
        work_items=[], open_obligations=[], formation_policy="auto_authorized", model="offline",
        precomputed_decision=decision,
    ))
    assert len(calls) == 1 and "TimeoutError" in meta["action_revision_error"]
    assert phase.plan.status == "NEEDS_REVISION" and not phase.revision_applied
    assert phase.decision.model_dump(mode="json") == original
    assert phase.plan.interaction is None and not phase.plan.execution_actions


@pytest.mark.parametrize("branch", ["authorization", "graph", "suggestion"])
def test_revision_safety_does_not_force_coverage_or_interaction_semantics(monkeypatch, branch):
    observation = _observation()
    payload = _payload()
    payload["trusted_action_facts"] = {"explicit_agent_refs": ["a1"] if branch == "authorization" else []}
    rejected_action, code = "dispatch_agent", "AGENT_DISPATCH_REQUIRES_EXECUTION_AUTHORITY"
    if branch == "graph":
        plan = UserExecutionPlan(mode="user_defined", subtasks=[UserPlanSubtask(
            id="research", label="调研", deliverable="报告", assigned_agent="a1",
            assignment_source="explicit_user", assignment_policy="hard",
        )])
        observation = observation.model_copy(update={"task_deltas": (
            observation.task_deltas[0].model_copy(update={"user_execution_plan": plan}),
        )})
        rejected_action, code = "dispatch_execution_graph", "GRAPH_DISPATCH_REQUIRES_APPROVAL"
    payload.update({
        "semantic_observation": observation.model_dump(mode="json"),
        "current_action_decision": _decision().model_dump(mode="json"),
        "rejected_verdicts": [{"proposal_kind": "execution", "action": rejected_action,
                               "resolved_agent_refs": ["a1"], "violations": [{"code": code}]}],
    })
    original = deepcopy(payload)
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", "i14")
    schema = scoped_revision_schema(observation, payload)
    assert rejected_action not in execution_actions(schema)
    assert schema["properties"]["execution"]["maxItems"] == 0
    participation = schema["properties"]["participation"]["properties"]
    assert "silent" in participation["disposition"]["enum"]
    assert "in_progress" in participation["human_coverage"]["enum"]
    assert {"type": "null"} in schema["properties"]["interaction"]["anyOf"]
    assert len(schema["properties"]["interaction"]["anyOf"][0]["properties"]["action"]["enum"]) > 1
    actions = schema["properties"]["interaction"]["anyOf"][0]["properties"]["action"]["enum"]
    assert ("suggest_agent_task" if branch == "suggestion" else "request_authorization") in actions
    if branch == "graph":
        assert "propose_execution_plan" in actions
    assert "allOf" not in schema  # execution is prohibited after revision
    assert payload == original
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", "i13")
    old = scoped_revision_schema(observation, payload)
    assert old["properties"]["participation"]["properties"]["human_coverage"]["enum"] == ["none"]
    assert old["properties"]["participation"]["properties"]["disposition"]["enum"] == ["act_now"]


def test_removing_only_available_execution_keeps_revision_schema_well_formed(monkeypatch):
    from gmagent.intent_v65.action_revision_schema import _remove_execution_actions
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", "i14")
    schema = scoped_action_schema(_observation(), _payload())
    execution = schema["properties"]["execution"]
    execution["items"] = execution["items"]["anyOf"][0]
    execution["items"]["properties"]["action"]["enum"] = ["dispatch_agent"]
    execution["minItems"] = 1
    _remove_execution_actions(schema, {"dispatch_agent"})
    Draft202012Validator.check_schema(schema)
    assert execution["maxItems"] == 0 and "minItems" not in execution
    data = _wire()
    data["execution"] = []
    data["participation"]["disposition"] = "silent"
    assert Draft202012Validator(schema).is_valid(data)


@pytest.mark.parametrize("execution_indexes,interaction_indexes,valid", [
    ((0,), (1,), False), ((0,), (), False), ((0,), (0,), True),
    ((0, 1), (0,), False), ((0, 1), (0, 1), True),
])
def test_i14_visible_approval_must_cover_each_requested_work(monkeypatch, execution_indexes, interaction_indexes, valid):
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", "i14")
    approval = _decision().proposals.execution[0].model_copy(update={
        "action": "request_approval", "source_delta_indexes": execution_indexes,
    })
    interaction = InteractionProposal.model_validate({
        **_interaction(), "source_delta_indexes": interaction_indexes,
    })
    decision = ActionDecision(message_id="m1", proposals=ActionProposalSet(
        interaction=interaction, execution=(approval,),
    ))
    original = decision.model_dump(mode="json")
    violations = validate_execution_consistency(approval, decision)
    assert bool(violations) is not valid
    assert decision.model_dump(mode="json") == original
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", "i13")
    assert validate_execution_consistency(approval, decision) == ()


@pytest.mark.parametrize("compact", [False, True])
@pytest.mark.parametrize("unavailable", ["max_zero", "no_approval", "empty_variants"])
def test_unreachable_approval_condition_is_removed_without_other_schema_changes(monkeypatch, compact, unavailable):
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", "i14")
    schema = scoped_sparse_action_schema(_observation(), _payload())
    if compact:
        schema = compact_action_schema(schema)
    unrelated = {"description": "An unrelated preserved condition"}
    schema["allOf"].append(unrelated)
    execution = schema["properties"]["e" if compact else "execution"]
    action = "a" if compact else "action"
    if unavailable == "max_zero":
        execution["maxItems"] = 0
    elif unavailable == "empty_variants":
        execution["items"]["anyOf"] = []
    else:
        for variant in execution["items"].get("anyOf", [execution["items"]]):
            variant["properties"][action]["enum"] = ["dispatch_agent"]
    expected = deepcopy(schema)
    expected["allOf"] = [unrelated]
    constrain_approval_schema(schema, compact=compact)
    assert schema == expected


@pytest.mark.parametrize("compact", [False, True])
def test_reachable_approval_condition_is_idempotent(monkeypatch, compact):
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", "i14")
    schema = scoped_sparse_action_schema(_observation(), _payload())
    if compact:
        schema = compact_action_schema(schema)
    original = deepcopy(schema)
    constrain_approval_schema(schema, compact=compact)
    assert schema == original and len(schema["allOf"]) == 1


def test_initial_schema_omits_approval_when_not_an_allowed_action(monkeypatch):
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", "i14")
    payload = _payload()
    payload["trusted_action_facts"] = {}
    schema = scoped_action_schema(_observation(), payload)
    assert "request_approval" not in execution_actions(schema)
    assert "allOf" not in schema


def test_optional_graph_authorization_restores_only_missing_affordances(monkeypatch):
    from gmagent.intent_v65.action_revision_affordances import retain_revision_affordances
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", "i14")
    schema = scoped_action_schema(_observation(), _payload())
    original = deepcopy(schema)
    retain_revision_affordances(schema, graph_confirmation=True, authorization_request=False, safe_suggestion=False)
    expected = deepcopy(original)
    expected["properties"]["execution"]["maxItems"] = 0
    actions = expected["properties"]["interaction"]["anyOf"][0]["properties"]["action"]
    actions["enum"] = sorted(set(actions["enum"]) | {"request_authorization", "propose_execution_plan"})
    assert schema == expected  # no forced participation, purpose, target or non-null interaction
