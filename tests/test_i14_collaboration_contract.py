"""I1.4 removes a semantic mandate, not safety checks or the LLM's choices."""
from copy import deepcopy
import json

import pytest

from gmagent.domain_contracts import ActionProposalSet, InteractionProposal
from gmagent.intent_v65 import action_arbiter_prompt_v65 as prompts
from gmagent.intent_v65.action_blocker_consistency import validate_uncovered_blocker_state
from gmagent.intent_v65.action_decision_validation import validate_action_decision
from gmagent.intent_v65.action_no_agent_scope import is_human_only_state_update
from gmagent.intent_v65.action_timing_consistency import validate_collaboration_timing
from gmagent.intent_v65.collaboration_context import build_collaboration_context
from gmagent.intent_v65.collaboration_contract_i14 import _FRAGMENTS, instructions
from gmagent.lifecycle_contract.prompt import lifecycle_instructions
from test_intent_v65_architecture import _decision, _observation


def _blocked_observation():
    observation = _observation()
    delta = observation.task_deltas[0].model_copy(update={
        "event_type": "block", "link_type": "task", "link_id": "t1",
        "work_relation": "same_work", "formation_signal": "task_proposed",
        "execution_commitment": "request_only", "commitment_evidence": ("none",),
        "field_ops": [], "delivery_coverage": "uncovered",
    })
    return observation.model_copy(update={"task_deltas": (delta,)})


def _blocked_decision(*, intervene):
    decision = _decision()
    return decision.model_copy(update={
        "participation": decision.participation.model_copy(update={
            "necessity": "required" if intervene else "none",
            "timing": "now" if intervene else "not_needed",
            "basis": "cross_role_blocker" if intervene else "no_added_value",
            "human_coverage": "none" if intervene else "in_progress",
            "presentation": "group_message" if intervene else "none",
            "preferred_actions": ("notify_coordination",) if intervene else (),
        }),
        "work_readiness": (decision.work_readiness[0].model_copy(update={
            "status": "blocked", "collaboration_state": "actionable" if intervene else "human_closing",
        }),),
        "proposals": ActionProposalSet(interaction=InteractionProposal(
            action="notify_coordination", purpose="coordinate_blocker",
            timing_basis="blocking_clarification", target_scope="group",
            source_delta_indexes=(0,), evidence_message_ids=("m1",),
            message_draft="请确认由谁处理当前阻塞。", reason_code="coordinate_blocker", confidence=0.9,
        ) if intervene else None),
    })


@pytest.mark.parametrize("version", ["legacy", "i12", "i13"])
def test_legacy_blocker_contract_and_prompt_remain_identical(monkeypatch, version):
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", version)
    for name in prompts.__all__:
        base = getattr(prompts, name)
        assert instructions(base, _blocked_observation()) is base
    with pytest.raises(ValueError, match="action_uncovered_block_requires_actionable_collaboration"):
        validate_uncovered_blocker_state(_blocked_decision(intervene=False), _blocked_observation())


@pytest.mark.parametrize("intervene", [False, True])
def test_i14_allows_model_choice_without_mutating_it(monkeypatch, intervene):
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", "i14")
    observation, decision = _blocked_observation(), _blocked_decision(intervene=intervene)
    before = (observation.model_dump(mode="json"), decision.model_dump(mode="json"))
    validate_action_decision(decision, observation, {
        "recent_interventions": [], "group_directory": [],
        "trusted_action_facts": {},
    }, allowed_evidence_message_ids={"m1"})
    assert before == (observation.model_dump(mode="json"), decision.model_dump(mode="json"))


def test_i14_retains_actionable_action_coherence(monkeypatch):
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", "i14")
    decision = _blocked_decision(intervene=True).model_copy(update={"proposals": ActionProposalSet()})
    with pytest.raises(ValueError, match="action_actionable_state_requires_action"):
        validate_collaboration_timing(decision, _blocked_observation(), {})


@pytest.mark.parametrize("name", prompts.__all__)
def test_i14_replaces_only_registered_prompt_fragments(monkeypatch, name):
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", "i14")
    base = getattr(prompts, name)
    for old, _new in _FRAGMENTS:
        assert base.count(old) == 1  # Fail loudly if upstream contract text drifts.
    expected = base
    for old, new in _FRAGMENTS:
        expected = expected.replace(old, new)
    actual = instructions(base, _blocked_observation())
    assert actual == expected
    assert "current_message_only_reports_uncovered_block" not in actual
    assert "current_block_has_committed_resolver" not in actual
    assert "action_uncovered_block_requires_actionable_collaboration" not in actual
    assert "blocked 与 human_closing 可以并存" in actual
    assert "无人处理的具体阻塞、未被覆盖的新风险可协调/提醒" in actual


def test_unified_prompt_hook_covers_normal_and_revision_templates(monkeypatch):
    from gmagent.intent_v65.action_revision_v65 import INSTRUCTIONS

    observation = _blocked_observation()
    for base in (prompts.ACTION_ARBITER_V69_INSTRUCTIONS, INSTRUCTIONS):
        monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", "i13")
        assert lifecycle_instructions(base, observation, {}) == base
        monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", "i14")
        compiled = lifecycle_instructions(base, observation, {})
        assert "action_uncovered_block_requires_actionable_collaboration" not in compiled
        assert "blocked 与 human_closing 可以并存" in compiled


def test_mixed_deltas_project_events_not_missing_human_coverage(monkeypatch):
    observation = _blocked_observation()
    observation = observation.model_copy(update={"task_deltas": (
        observation.task_deltas[0],
        observation.task_deltas[0].model_copy(update={
            "event_type": "update", "intent_key": "another_work", "link_id": "t2",
            "execution_commitment": "proposer_commitment",
        }),
    )})
    work = [{"type": "task", "id": "t1", "execution_owner": "安全负责人"}]
    before = observation.model_dump(mode="json"), deepcopy(work)
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", "i13")
    legacy = build_collaboration_context(observation, work, {})
    assert legacy["coverage_facts"] == {
        "linked_execution_owner_present": True,
        "current_block_has_committed_resolver": False,
        "current_message_only_reports_uncovered_block": True,
    }
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", "i14")
    current = build_collaboration_context(observation, work, {})
    assert current["coverage_facts"] == {
        "linked_execution_owner_present": True, "block_delta_indexes": [0],
    }
    assert {k: v for k, v in current.items() if k != "coverage_facts"} == {
        k: v for k, v in legacy.items() if k != "coverage_facts"
    }
    assert before == (observation.model_dump(mode="json"), work)
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", "i13")
    assert json.dumps(build_collaboration_context(observation, work, {})) == json.dumps(legacy)


@pytest.mark.parametrize("version", ["i13", "i14"])
def test_human_only_block_does_not_gain_a_silent_only_gate(monkeypatch, version):
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", version)
    observation = _blocked_observation()
    payload = {"group_directory": [{"actor_type": "human"}],
               "collaboration_context": build_collaboration_context(observation, [], {})}
    assert not is_human_only_state_update(observation, payload)


def test_i14_no_agent_gate_consumes_typed_event_not_stale_legacy_flags(monkeypatch):
    observation = _blocked_observation()
    observation = observation.model_copy(update={"task_deltas": (
        observation.task_deltas[0].model_copy(update={"event_type": "update"}),
    )})
    payload = {"group_directory": [], "collaboration_context": {"coverage_facts": {
        "current_message_only_reports_uncovered_block": True,
        "current_block_has_committed_resolver": False,
    }}}
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", "i13")
    assert not is_human_only_state_update(observation, payload)
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", "i14")
    assert is_human_only_state_update(observation, payload)


def test_non_block_prompt_and_collaboration_facts_are_byte_identical_to_i13(monkeypatch):
    observation = _blocked_observation()
    observation = observation.model_copy(update={"task_deltas": (
        observation.task_deltas[0].model_copy(update={"event_type": "update"}),
    )})
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", "i13")
    before = build_collaboration_context(observation, [], {})
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", "i14")
    for name in prompts.__all__:
        base = getattr(prompts, name)
        assert instructions(base, observation) is base
    assert build_collaboration_context(observation, [], {}) == before
