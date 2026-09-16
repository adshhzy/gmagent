"""Offline lifecycle affordances; model quality is measured separately."""
from __future__ import annotations

import asyncio
from copy import deepcopy
import json
from pathlib import Path
import subprocess
from types import ModuleType

import pytest
from jsonschema import Draft202012Validator

from gmagent.domain_contracts import SemanticObservation
from gmagent.action_protocol import ValidationContext, compile_action_plan
from gmagent.intent_v65 import action_arbiter, action_deliberation
from gmagent.intent_v65 import action_revision_v65
from gmagent.intent_v65.action_arbitration_gate import action_arbitration_reason
from gmagent.intent_v65.action_payload_builder import build_action_arbiter_payload
from gmagent.intent_v65.action_schema_scope import scoped_action_schema
from gmagent.intent_v65.action_wire_v69 import scoped_sparse_action_schema, project_sparse_action
from gmagent.intent_v65.action_revision_v65 import INSTRUCTIONS as REVISION_INSTRUCTIONS
from gmagent.intent_v65.action_arbiter_prompt_v65 import ACTION_ARBITER_V69_INSTRUCTIONS
from gmagent.lifecycle_contract import selected_version
from gmagent.lifecycle_contract.facts import (
    acknowledgement_delta_indexes, attach_lifecycle_facts, lifecycle_action_scope,
)
from gmagent.lifecycle_contract.prompt import _LEGACY_FRAGMENTS, lifecycle_instructions
from gmagent.schema import ChatMessage


BASELINE = "19e2cdcc"


@pytest.fixture(autouse=True)
def isolated_flags(monkeypatch):
    monkeypatch.setenv("GM_AGENT_ONESHOT_ENTRY_VERSION", "legacy")
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", "legacy")
    monkeypatch.setenv("GM_AGENT_ACTION_WIRE_VERSION", "6.9")


def observation(followup="compatible_update"):
    return SemanticObservation.model_validate({
        "message_id": "m1", "execution_followup": followup,
        "message_acts": [{
            "act_type": "refine", "semantic_kind": "task_update",
            "requested_service": "work_change", "durability": "durable",
            "evidence_message_ids": ["m1"],
        }],
        "task_deltas": [{
            "intent_key": "poem", "event_type": "update",
            "link_type": "task", "link_id": "task-1", "work_relation": "same_work",
            "task_kind": "general", "formation_signal": "task_confirmed",
            "operation": "propose_update", "confidence": 1.0,
            "evidence_message_ids": ["m1"],
            "execution_commitment": "none", "delivery_coverage": "fully_covered",
            "field_ops": [{"field": "constraints", "operation": "add",
                           "value": "别超过十个字", "evidence_message_ids": ["m1"]}],
        }],
    })


def payload(obs=None, *, status="ready_to_dispatch", linked=True):
    obs = obs or observation()
    ref = "task:task-1" if linked else "task:other"
    facts = {
        "actor_has_decision_authority": True, "actor_owned_work_refs": [ref],
        "explicit_agent_refs": [], "gm_explicitly_addressed": False,
        "active_execution_work_refs": [ref] if status not in {"failed", "completed"} else [],
        "refreshable_execution_work_refs": [ref] if status == "ready_to_dispatch" else [],
        "execution_envelopes": [{
            "agent_task_id": "agent-task-1", "status": status,
            "source_work_refs": [ref], "target_agent": "文案助手", "revision": 1,
            "available_operations": ["retry"] if status == "failed" else ["compatible_update"],
            **({"result": {"summary": "证书链过期导致验签失败",
                            "artifact_url": "artifact://report-1"}}
               if status == "completed" else {}),
        }],
    }
    message = ChatMessage(id="m1", author="小王", text="再短一点，别超过十个字",
                          timestamp="2026-09-16T10:00:00Z")
    return build_action_arbiter_payload(message, obs, [], [
        {"id": "agent-writer", "name": "文案助手", "actor_type": "agent"},
        {"id": "human-1", "name": "小王", "actor_type": "human"},
    ], [{"type": "task", "id": "task-1", "title": "祝福语",
         "acceptance_criteria": ["全部关键路径验证通过"]}], "auto_authorized", facts)


def action_raw(*, reply=True, retry=False, query=False):
    return {
        "participation": {
            "disposition": "act_now" if reply or retry else "silent",
            "basis": "explicit_request" if reply or retry else "no_added_value",
            "human_coverage": "none" if reply or retry else "not_applicable",
            "silence_risk": "high" if reply else "low", "interruption_cost": "low",
            "basis_summary": "说明接收和执行的真实边界" if reply else "已有执行继续处理",
        },
        "work_readiness": [] if query else [{
            "source_delta_index": 0, "status": "ready",
            "collaboration_state": "actionable" if retry else "executing", "gaps": [],
        }],
        "interaction": {
            "action": "direct_answer", "purpose": "answer_request",
            "timing_basis": "explicit_user_question", "target_scope": "group",
            "source_delta_indexes": [] if query else [0], "target_agent_refs": [],
            "message_draft": "将按原任务重新排队，尚未执行完成。" if retry else "要求收到了；运行中的任务尚未收到这项修改。",
        } if reply else None,
        "execution": [{
            "action": "dispatch_agent", "source_delta_indexes": [0],
            "target_agent_refs": ["agent-writer"], "effect_level": "internal_reversible",
            "instruction": None,
        }] if retry else [],
    }


@pytest.fixture(scope="module")
def frozen_modules():
    root = Path(__file__).resolve().parents[1]
    modules = {}
    for name in ("action_arbitration_gate", "action_schema_scope", "action_payload_builder"):
        source = subprocess.run(["git", "show", f"{BASELINE}:gmagent/intent_v65/{name}.py"],
                                cwd=root, check=True, capture_output=True, encoding="utf-8").stdout
        module = ModuleType(f"gmagent.intent_v65._frozen_i11_{name}")
        module.__package__ = "gmagent.intent_v65"
        exec(compile(source, f"{BASELINE}/{name}.py", "exec"), module.__dict__)
        modules[name] = module
    return modules


def test_version_default_and_invalid_are_explicit(monkeypatch):
    monkeypatch.delenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION")
    assert selected_version() == "legacy"
    assert selected_version(" I12 ") == "i12"
    with pytest.raises(ValueError, match="legacy or i12"):
        selected_version("latest")


@pytest.mark.parametrize("mode,linked", [("legacy", True), ("i12", False)])
def test_no_scope_keeps_frozen_payload_gate_schema_and_prompt_bytes(
    monkeypatch, frozen_modules, mode, linked,
):
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", mode)
    obs, current = observation(), payload(linked=linked)
    assert "lifecycle_contract" not in current["trusted_action_facts"]
    old = frozen_modules["action_payload_builder"].build_action_arbiter_payload
    current_builder = globals()["build_action_arbiter_payload"]
    monkeypatch.setitem(globals(), "build_action_arbiter_payload", old)
    frozen = payload(obs, linked=linked)
    monkeypatch.setitem(globals(), "build_action_arbiter_payload", current_builder)
    assert json.dumps(current, ensure_ascii=False) == json.dumps(frozen, ensure_ascii=False)
    assert scoped_action_schema(obs, current) == frozen_modules["action_schema_scope"].scoped_action_schema(obs, current)
    assert action_arbitration_reason(obs, action_payload=current) == frozen_modules["action_arbitration_gate"].action_arbitration_reason(obs, action_payload=current)
    assert lifecycle_instructions(ACTION_ARBITER_V69_INSTRUCTIONS, obs, current) is ACTION_ARBITER_V69_INSTRUCTIONS
    assert lifecycle_instructions(REVISION_INSTRUCTIONS, obs, current) is REVISION_INSTRUCTIONS


@pytest.mark.parametrize("followup", ["compatible_update", "none"])
def test_exact_update_opens_one_arbiter_but_no_duplicate_execution(monkeypatch, followup):
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", "i12")
    obs = observation(followup)
    context = payload(obs)
    assert action_arbitration_reason(obs, action_payload=context) == "i12_linked_execution_followup"
    schema = scoped_sparse_action_schema(obs, context)
    assert schema["properties"]["execution"]["maxItems"] == 0
    Draft202012Validator(schema).validate(action_raw(reply=True))
    Draft202012Validator(schema).validate(action_raw(reply=False))


def test_existing_envelope_without_typed_current_followup_does_not_expand_scope(monkeypatch):
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", "i12")
    obs = observation("none")
    obs = obs.model_copy(update={"message_acts": [obs.message_acts[0].model_copy(update={
        "act_type": "inform", "requested_service": "none",
    })]})
    context = payload(obs)
    assert lifecycle_action_scope(obs, context) is None
    assert action_arbitration_reason(obs, action_payload=context) is None
    assert lifecycle_instructions(ACTION_ARBITER_V69_INSTRUCTIONS, obs, context) is ACTION_ARBITER_V69_INSTRUCTIONS


@pytest.mark.parametrize("status,mode", [
    ("ready_to_dispatch", "snapshot_refresh_after_validated_commit"),
    ("running", "no_executor_update_acknowledgement"),
])
def test_runtime_capabilities_never_claim_current_commit_or_hot_update(monkeypatch, status, mode):
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", "i12")
    obs, context = observation(), payload(status=status)
    contract = context["trusted_action_facts"]["lifecycle_contract"]
    assert contract["phase"] == "before_plan_commit"
    assert contract["execution_receipts"][0]["source_update_mode"] == mode
    assert contract["execution_receipts"][0]["executor_hot_update_available"] is False
    assert contract["execution_receipts"][0]["result_evidence"] is None
    context["trusted_action_facts"]["execution_envelopes"][0].update(
        source_update_sync="not_applied", pending_source_revision=4,
    )
    assert lifecycle_action_scope(obs, context)["execution_receipts"][0]["source_update_mode"] == "recorded_not_applied"


def test_completed_result_does_not_materialize_acceptance_criteria_as_evidence(monkeypatch):
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", "i12")
    obs = observation("result_query")
    context = payload(obs, status="completed")
    result = context["trusted_action_facts"]["lifecycle_contract"]["execution_receipts"][0]["result_evidence"]
    assert result == {"summary": "证书链过期导致验签失败", "artifact_url": "artifact://report-1"}
    assert context["work_items"][0]["acceptance_criteria"] == ["全部关键路径验证通过"]
    assert "全部关键路径验证通过" not in json.dumps(result, ensure_ascii=False)
    text = lifecycle_instructions(ACTION_ARBITER_V69_INSTRUCTIONS, obs, context)
    assert "work_items.acceptance_criteria 是验收要求" in text


def test_prompt_compiler_replaces_only_frozen_source_fragments(monkeypatch):
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", "i12")
    obs, context = observation(), payload()
    for original in (ACTION_ARBITER_V69_INSTRUCTIONS, REVISION_INSTRUCTIONS):
        updated = lifecycle_instructions(original, obs, context)
        for index, (old, new) in enumerate(_LEGACY_FRAGMENTS):
            present = index < 3 or (index == 3 and original is ACTION_ARBITER_V69_INSTRUCTIONS) or (index == 4 and original is REVISION_INSTRUCTIONS)
            assert original.count(old) == int(present)
            assert old not in updated
            if old in original:
                assert new in updated
        assert "participation=silent/no_added_value、interaction=null" not in updated


def test_payload_projection_and_gate_do_not_mutate_model_observation_or_original_facts(monkeypatch):
    obs, context = observation(), payload()
    before_obs, before_payload = obs.model_dump(mode="json"), deepcopy(context)
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", "i12")
    scoped = attach_lifecycle_facts(context, obs)
    scoped["trusted_action_facts"]["lifecycle_contract"]["execution_receipts"][0]["status"] = "test-only"
    scoped_action_schema(obs, context)
    lifecycle_instructions(ACTION_ARBITER_V69_INSTRUCTIONS, obs, context)
    assert context == before_payload
    assert obs.model_dump(mode="json") == before_obs


@pytest.mark.parametrize("reply", [True, False])
def test_provider_parser_preserves_model_reply_or_silence_without_new_stage(monkeypatch, reply):
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", "i12")
    obs, context, calls = observation(), payload(), []
    raw = action_raw(reply=reply)
    async def fake_call(provider_payload, **kwargs):
        calls.append((deepcopy(provider_payload), kwargs))
        return kwargs["parse_output"](json.dumps(raw, ensure_ascii=False)), {"provider_call_count": 1}
    monkeypatch.setattr(action_arbiter, "run_structured_skill", fake_call)
    result, _ = asyncio.run(action_arbiter.arbitrate_action(context, obs, model="offline", force_mock=False))
    assert len(calls) == 1
    assert calls[0][0]["trusted_action_facts"]["lifecycle_contract"]["phase"] == "before_plan_commit"
    assert result.proposals.execution == ()
    if reply:
        assert result.proposals.interaction.message_draft == raw["interaction"]["message_draft"]
    else:
        assert result.proposals.interaction is None


def test_authorized_retry_schema_and_parser_allow_optional_ack_not_fake_success(monkeypatch):
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", "i12")
    obs = observation("retry")
    delta = obs.task_deltas[0].model_copy(update={
        "event_type": "unblock", "field_ops": [], "execution_commitment": "approver_confirmation",
        "commitment_evidence": ("explicit_start_request",), "delivery_coverage": "not_applicable",
    })
    obs = obs.model_copy(update={"task_deltas": (delta,)})
    context = payload(obs, status="failed")
    for reply in (False, True):
        raw = action_raw(reply=reply, retry=True)
        async def fake_call(provider_payload, **kwargs):
            return kwargs["parse_output"](json.dumps(raw)), {}
        monkeypatch.setattr(action_arbiter, "run_structured_skill", fake_call)
        result, _ = asyncio.run(action_arbiter.arbitrate_action(context, obs, model="offline", force_mock=False))
        assert result.proposals.execution[0].action == "dispatch_agent"
        assert bool(result.proposals.interaction) == reply
        plan = compile_action_plan(obs, ValidationContext(
            message_id="m1", group_id="group-test", author="小王", formation_policy="auto_authorized",
            group_members=({"id": "human-1", "name": "小王", "role": "decision_maker", "decision_authority": True},
                           {"id": "agent-writer", "name": "文案助手", "actor_type": "agent"}),
            work_items=tuple(context["work_items"]),
            execution_envelopes=tuple(context["trusted_action_facts"]["execution_envelopes"]),
        ), decision=result)
        assert plan.status == "ACCEPT", [(v.action, v.violations) for v in plan.verdicts]
        assert plan.execution_actions == result.proposals.execution
        assert plan.interaction == result.proposals.interaction


def test_mixed_existing_update_and_new_work_keeps_independent_execution_affordance(monkeypatch):
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", "i12")
    obs = observation()
    independent = obs.task_deltas[0].model_copy(update={
        "intent_key": "independent", "event_type": "create", "link_type": "new_intent",
        "link_id": None, "work_relation": "independent_work",
    })
    obs = obs.model_copy(update={"task_deltas": (*obs.task_deltas, independent)})
    schema = scoped_action_schema(obs, payload(obs))
    assert schema["properties"]["execution"].get("maxItems") != 0
    actions = {value for variant in schema["properties"]["execution"]["items"]["anyOf"]
               for value in variant["properties"]["action"]["enum"]}
    assert "dispatch_agent" in actions


@pytest.mark.parametrize("mode,expected_calls", [("legacy", 0), ("i12", 1)])
def test_pending_refinement_reaches_existing_deliberation_stage_once(monkeypatch, mode, expected_calls):
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", mode)
    obs, context, calls = observation(), payload(), []
    async def fake_call(provider_payload, **kwargs):
        calls.append(provider_payload)
        return kwargs["parse_output"](json.dumps(action_raw())), {"provider_call_count": 1}
    monkeypatch.setattr(action_arbiter, "run_structured_skill", fake_call)
    meta = {}
    result = asyncio.run(action_deliberation.deliberate_actions(
        message=ChatMessage.model_validate(context["current_message"]), observation=obs,
        provider_required=True, call_meta=meta, recent_messages=[], recent_interventions=[],
        group_members=context["group_directory"], work_items=context["work_items"],
        open_obligations=[], formation_policy="auto_authorized",
        runtime_facts=context["trusted_action_facts"], model="offline",
    ))
    assert len(calls) == result.decision_count == expected_calls
    assert meta["action_arbiter_count"] == expected_calls


@pytest.mark.parametrize("mode,followup,linked", [
    ("legacy", "retry", True), ("i12", "retry", False), ("i12", "none", True),
])
def test_ack_permission_cannot_escape_exact_lifecycle_scope(monkeypatch, mode, followup, linked):
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", mode)
    obs = observation(followup)
    context = payload(obs, status="failed", linked=linked)
    indexes = acknowledgement_delta_indexes(obs, context)
    assert not indexes
    with pytest.raises(ValueError, match="both outwardly discussed and executed"):
        project_sparse_action(action_raw(retry=True), obs, acknowledgement_delta_indexes=indexes)


def test_ack_exception_does_not_allow_suggestion_or_unrelated_delta(monkeypatch):
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", "i12")
    obs = observation("retry")
    independent = obs.task_deltas[0].model_copy(update={
        "intent_key": "new-work", "link_type": "new_intent", "link_id": None,
        "event_type": "create", "work_relation": "independent_work",
    })
    obs = obs.model_copy(update={"task_deltas": (*obs.task_deltas, independent)})
    indexes = acknowledgement_delta_indexes(obs, payload(obs, status="failed"))
    assert indexes == {0}
    raw = action_raw(retry=True)
    raw["interaction"].update(action="suggest_agent_task", purpose="confirm_execution")
    with pytest.raises(ValueError, match="suggestion or plan preview"):
        project_sparse_action(raw, obs, acknowledgement_delta_indexes=indexes)
    raw = action_raw(retry=True)
    raw["interaction"]["source_delta_indexes"] = [0, 1]
    raw["execution"][0]["source_delta_indexes"] = [0, 1]
    with pytest.raises(ValueError, match="both outwardly discussed and executed"):
        project_sparse_action(raw, obs, acknowledgement_delta_indexes=indexes)


def test_revision_rich_wire_receives_same_narrow_ack_context(monkeypatch):
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", "i12")
    obs = observation("retry")
    obs = obs.model_copy(update={"task_deltas": (obs.task_deltas[0].model_copy(update={
        "event_type": "unblock", "field_ops": [], "execution_commitment": "approver_confirmation",
        "commitment_evidence": ("explicit_start_request",), "delivery_coverage": "not_applicable",
    }),)})
    context = payload(obs, status="failed")
    raw = action_raw(retry=True)
    raw["message_id"] = "m1"
    raw["participation"].update(basis_evidence_message_ids=["m1"], confidence=1.0)
    for readiness in raw["work_readiness"]:
        readiness.update(evidence_message_ids=["m1"], summary="重试已失败的原执行", confidence=1.0)
    raw["interaction"].update(evidence_message_ids=["m1"], reason_code="answer_request", confidence=1.0)
    raw["execution"][0].update(proposal_id="retry-1", evidence_message_ids=["m1"], reason_code="retry", confidence=1.0)
    calls = []
    async def fake_call(provider_payload, **kwargs):
        calls.append(kwargs)
        return kwargs["parse_output"](json.dumps(raw)), {}
    monkeypatch.setattr(action_revision_v65, "run_structured_skill", fake_call)
    decision, _ = asyncio.run(action_revision_v65.revise_action_decision(context, obs, model="offline", force_mock=False))
    assert len(calls) == 1
    assert decision.proposals.interaction.message_draft == raw["interaction"]["message_draft"]
    assert decision.proposals.execution[0].source_delta_indexes == (0,)
    assert "I1.2 既有执行" in calls[0]["instructions"]
