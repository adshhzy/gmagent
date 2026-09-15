"""N1.2 opens the Arbiter, not permission or a replacement semantic action."""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path
import subprocess
from types import ModuleType

import pytest
from jsonschema import Draft202012Validator

from gmagent.action_protocol import ValidationContext
from gmagent.action_protocol.validators.execution_authority import (
    validate_execution_authority,
)
from gmagent.domain_contracts import ExecutionProposal, SemanticObservation
from gmagent.intent_v65.action_arbitration_gate import action_arbitration_reason
from gmagent.intent_v65.action_envelope import parse_action_envelope_data
from gmagent.intent_v65.action_schema_scope import scoped_action_schema
from gmagent.oneshot_entry.action_boundary import agent_interaction_reason


BASELINE = "fb1451c1ecf4270c7d9c849205a56a458d9febad"


def observation(*, service="work_execution", commitment="request_only",
                evidence=(), followup="none", coverage="fully_covered"):
    return SemanticObservation.model_validate({
        "message_id": "m1", "execution_followup": followup,
        "message_acts": [{
            "act_type": "request", "semantic_kind": "task_update",
            "requested_service": service, "durability": "durable",
            "evidence_message_ids": ["m1"],
        }],
        "task_deltas": [{
            "intent_key": "poem", "event_type": "update",
            "link_type": "task", "link_id": "task-1",
            "work_relation": "same_work", "task_kind": "general",
            "operation": "propose_update", "confidence": 1.0,
            "formation_signal": "task_proposed",
            "execution_commitment": commitment,
            "commitment_evidence": evidence, "delivery_coverage": coverage,
            "field_ops": [{
                "field": "constraints", "operation": "add",
                "value": "别超过十个字", "evidence_message_ids": ["m1"],
            }],
        }],
    })


def payload(*, refs=(), authority=False):
    return {
        "group_directory": [
            {"id": "agent-writer", "name": "文案助手", "actor_type": "agent"},
            {"id": "human-1", "name": "小王", "actor_type": "human"},
        ],
        "trusted_action_facts": {
            "active_execution_work_refs": list(refs),
            "refreshable_execution_work_refs": list(refs),
            "gm_explicitly_addressed": False, "explicit_agent_refs": [],
            "actor_has_decision_authority": authority,
        },
        "collaboration_context": {"current_exclusive_changes": []},
    }


@pytest.fixture(scope="module")
def original_functions():
    """Read original functions, not a regenerated expected-output snapshot."""
    root = Path(__file__).resolve().parents[1]
    result = {}
    for name in ("action_arbitration_gate", "action_schema_scope"):
        source = subprocess.run(
            ["git", "show", f"{BASELINE}:gmagent/intent_v65/{name}.py"],
            cwd=root, check=True, capture_output=True, encoding="utf-8",
        ).stdout
        module = ModuleType(f"gmagent.intent_v65._frozen_{name}")
        module.__package__ = "gmagent.intent_v65"
        exec(compile(source, f"{BASELINE}/{name}.py", "exec"), module.__dict__)
        result[name] = module
    return result


@pytest.mark.parametrize("service", ["agent_execution", "work_execution"])
@pytest.mark.parametrize("signal", ["commitment_only", "evidence_only"])
def test_handoff_signal_opens_arbiter_despite_service_and_coverage(
    monkeypatch, service, signal,
):
    monkeypatch.setenv("GM_AGENT_ONESHOT_ENTRY_VERSION", "n1")
    obs = observation(
        service=service,
        commitment="agent_handoff" if signal == "commitment_only" else "request_only",
        evidence=("explicit_agent_handoff",) if signal == "evidence_only" else (),
    )
    assert action_arbitration_reason(obs, action_payload=payload()) == (
        "agent_execution_request"
    )


@pytest.mark.parametrize("reference", ["task:task-1", "intent:poem", "work:poem"])
def test_exact_active_lineage_opens_followup_interaction_not_second_execution(
    monkeypatch, reference,
):
    monkeypatch.setenv("GM_AGENT_ONESHOT_ENTRY_VERSION", "n1")
    obs = observation(service="work_change", followup="compatible_update")
    context = payload(refs=(reference,))
    assert action_arbitration_reason(obs, action_payload=context) == (
        "active_agent_compatible_update"
    )
    schema = scoped_action_schema(obs, context)
    assert schema["properties"]["interaction"]["anyOf"][0]["type"] == "object"
    assert "act_now" in schema["properties"]["participation"]["properties"][
        "disposition"
    ]["enum"]
    assert schema["properties"]["execution"]["maxItems"] == 0


@pytest.mark.parametrize("refs", [(), ("task:other",), ("candidate:task-1",),
                                  ("intent:not-poem",)])
def test_unknown_or_wrong_lineage_does_not_open_followup(monkeypatch, refs):
    monkeypatch.setenv("GM_AGENT_ONESHOT_ENTRY_VERSION", "n1")
    obs = observation(service="work_change", followup="compatible_update")
    assert agent_interaction_reason(obs, payload(refs=refs)) is None
    assert action_arbitration_reason(obs, action_payload=payload(refs=refs)) is None


@pytest.mark.parametrize("case", ["handoff", "compatible", "human", "empty", "status"])
def test_off_gate_and_schema_are_identical_to_frozen_v696(
    monkeypatch, original_functions, case,
):
    monkeypatch.setenv("GM_AGENT_ONESHOT_ENTRY_VERSION", "legacy")
    options = {
        "handoff": {"commitment": "agent_handoff", "evidence": ("explicit_agent_handoff",)},
        "compatible": {"followup": "compatible_update", "service": "work_change"},
        "human": {"service": "none"},
        "status": {"followup": "status_query"},
    }.get(case, {})
    obs = observation(**options) if case != "empty" else SemanticObservation(message_id="m1")
    context = payload(refs=("task:task-1",))
    assert action_arbitration_reason(obs, action_payload=context) == (
        original_functions["action_arbitration_gate"].action_arbitration_reason(
            obs, action_payload=context,
        )
    )
    assert scoped_action_schema(obs, context) == (
        original_functions["action_schema_scope"].scoped_action_schema(obs, context)
    )


def test_agent_recommendation_alone_is_not_an_execution_handoff(monkeypatch):
    monkeypatch.setenv("GM_AGENT_ONESHOT_ENTRY_VERSION", "n1")
    obs = observation(service="agent_recommendation")
    assert agent_interaction_reason(obs, payload()) is None


def test_human_covered_noop_is_unchanged_when_enabled(monkeypatch, original_functions):
    monkeypatch.setenv("GM_AGENT_ONESHOT_ENTRY_VERSION", "n1")
    obs, context = observation(service="none"), payload()
    assert action_arbitration_reason(obs, action_payload=context) is None
    assert scoped_action_schema(obs, context) == (
        original_functions["action_schema_scope"].scoped_action_schema(obs, context)
    )


def test_scheduling_and_schema_do_not_mutate_observation_or_trusted_payload(monkeypatch):
    monkeypatch.setenv("GM_AGENT_ONESHOT_ENTRY_VERSION", "n1")
    obs = observation(commitment="agent_handoff", evidence=("explicit_agent_handoff",))
    context = payload()
    frozen_obs, frozen_context = obs.model_dump(mode="json"), deepcopy(context)
    action_arbitration_reason(obs, action_payload=context)
    scoped_action_schema(obs, context)
    assert obs.model_dump(mode="json") == frozen_obs
    assert context == frozen_context


def test_authorization_request_schema_and_parser_do_not_grant_dispatch(monkeypatch):
    monkeypatch.setenv("GM_AGENT_ONESHOT_ENTRY_VERSION", "n1")
    obs = observation(commitment="agent_handoff", evidence=("explicit_agent_handoff",))
    schema = scoped_action_schema(obs, payload(authority=False))
    raw = {
        "message_id": "m1",
        "participation": {
            "disposition": "act_now", "basis": "explicit_request",
            "human_coverage": "none", "silence_risk": "high",
            "interruption_cost": "low", "basis_evidence_message_ids": ["m1"],
            "basis_summary": "执行请求需要负责人授权", "confidence": 1.0,
        },
        "work_readiness": [{
            "source_delta_index": 0, "status": "needs_authorization",
            "collaboration_state": "actionable", "gaps": ["执行授权"],
            "evidence_message_ids": ["m1"], "summary": "请负责人确认",
            "confidence": 1.0,
        }],
        "interaction": {
            "action": "request_authorization", "purpose": "request_authority",
            "timing_basis": "explicit_agent_handoff_confirmation", "target_scope": "group",
            "source_delta_indexes": [0], "target_agent_refs": [],
            "evidence_message_ids": ["m1"], "reason_code": "authority_required",
            "message_draft": "请负责人确认是否执行。", "confidence": 1.0,
        },
        "execution": [],
    }
    before = deepcopy(raw)
    Draft202012Validator(schema).validate(raw)
    decision = parse_action_envelope_data(raw)
    assert decision.proposals.interaction.action == "request_authorization"
    assert decision.proposals.interaction.message_draft == raw["interaction"]["message_draft"]
    assert decision.proposals.execution == ()
    assert raw == before

    context = ValidationContext(
        message_id="m1", group_id="group-1", author="普通成员", formation_policy="auto_authorized",
        group_members=(
            {"name": "普通成员", "role": "member", "actor_type": "human", "decision_authority": False},
            {"id": "agent-writer", "name": "文案助手", "actor_type": "agent"},
        ),
        work_items=({"type": "task", "id": "task-1", "execution_owner": "另一位负责人"},),
    )
    proposed_dispatch = ExecutionProposal(
        proposal_id="dispatch-1", action="dispatch_agent", source_delta_indexes=(0,),
        target_agent_refs=("agent-writer",), required_capabilities=(),
        effect_level="internal_reversible", instruction=None,
        evidence_message_ids=("m1",), reason_code="same_request", confidence=1.0,
    )
    assert {violation.code for violation in validate_execution_authority(
        proposed_dispatch, context, source_commitments=("agent_handoff",),
        source_deltas=obs.task_deltas, resolved_work_ref="task:task-1",
    )} == {"AGENT_DISPATCH_REQUIRES_EXECUTION_AUTHORITY"}
