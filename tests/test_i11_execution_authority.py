"""Trusted execution grants; no model decision rewriting or paid calls."""
from copy import deepcopy

import pytest

from gmagent.action_protocol import ValidationContext
from gmagent.action_protocol.execution_permissions import (
    can_start_new_own_request, trusted_execution_policy,
)
from gmagent.action_protocol.validators.execution_authority import validate_execution_authority
from gmagent.domain_contracts import ExecutionProposal, ObservedTaskDelta
from gmagent.intent_shared.directory_member import member_view
from gmagent.oneshot_entry.runtime import apply_request
from test_oneshot_entry_runtime import _fixture


def _member(policy=None, role="member"):
    result = {"id": "u1", "name": "小白", "actor_type": "human",
              "role": role, "decision_authority": False}
    if policy is not None:
        result["metadata"] = {"execution_authority": policy}
    return result


def _check(member, *, owner=None, explicit=False, effect="internal_reversible",
           action="dispatch_agent", author="小白", new=True):
    work = ({"type": "task", "id": "t1", "owner": owner},) if owner else ()
    context = ValidationContext(
        message_id="m1", group_id="g1", author=author, formation_policy="auto_authorized",
        group_members=(member, {"id": "a1", "name": "写作助手", "actor_type": "agent"}),
        work_items=work, explicit_agent_refs=("a1",) if explicit else (),
    )
    delta = ObservedTaskDelta.model_validate({
        "intent_key": "poem", "event_type": "create" if new else "update",
        "link_type": "new_intent" if new else "task", "link_id": None if new else "t1",
        "work_relation": "independent_work" if new else "same_work",
        "task_kind": "document_generation", "operation": "propose_update", "confidence": 1.0,
        "formation_signal": "task_confirmed", "execution_commitment": "agent_handoff" if explicit else "request_only",
        "commitment_evidence": ["explicit_agent_handoff" if explicit else "explicit_start_request"],
        "delivery_coverage": "fully_covered", "field_ops": [{
            "field": "title", "operation": "set", "value": "写一首诗", "evidence_message_ids": ["m1"],
        }] if new else [],
    })
    proposal = ExecutionProposal(
        proposal_id="e1", action=action, source_delta_indexes=(0,), target_agent_refs=("a1",),
        effect_level=effect, evidence_message_ids=("m1",), reason_code="test", confidence=1.0,
    )
    before = (deepcopy(context.model_dump()), deepcopy(delta.model_dump()), deepcopy(proposal.model_dump()))
    errors = validate_execution_authority(
        proposal, context, source_commitments=(delta.execution_commitment,),
        source_deltas=(delta,), resolved_work_ref="task:t1" if owner else None,
    )
    assert before == (context.model_dump(), delta.model_dump(), proposal.model_dump())
    return errors


@pytest.mark.parametrize("role", ["intern", "member"])
@pytest.mark.parametrize("explicit", [False, True])
def test_new_intent_is_not_proof_of_ownership_or_execution_permission(role, explicit):
    errors = _check(_member(role=role), explicit=explicit)
    assert [error.code for error in errors] == ["AGENT_DISPATCH_REQUIRES_EXECUTION_AUTHORITY"]


@pytest.mark.parametrize("explicit", [False, True])
def test_default_false_member_retains_trusted_existing_own_work_permission(explicit):
    assert _check(_member(), owner="小白", new=False, explicit=explicit) == ()


@pytest.mark.parametrize("explicit", [False, True])
def test_explicit_own_request_grant_permits_new_internal_work(explicit):
    assert _check(_member("own_requests"), explicit=explicit) == ()


@pytest.mark.parametrize("explicit", [False, True])
def test_own_request_grant_does_not_grant_somebody_elses_existing_work(explicit):
    assert _check(_member("own_requests"), owner="另一位负责人", new=False, explicit=explicit)


@pytest.mark.parametrize("action", ["decompose_task", "dispatch_execution_graph"])
def test_own_request_grant_does_not_grant_multi_agent_graph_authority(action):
    assert _check(_member("own_requests"), explicit=True, action=action)


@pytest.mark.parametrize("effect", ["external_reversible", "privileged", "destructive"])
@pytest.mark.parametrize("explicit", [False, True])
def test_own_request_grant_does_not_grant_high_risk_or_external_effects(effect, explicit):
    assert _check(_member("own_requests"), explicit=explicit, effect=effect)


@pytest.mark.parametrize("action", ["dispatch_agent", "decompose_task", "dispatch_execution_graph", "invoke_agent", "stop_execution"])
def test_explicit_execution_deny_overrides_manager_and_owner(action):
    member = _member("none", role="decision_maker")
    member["decision_authority"] = True
    assert not can_start_new_own_request(member)
    assert _check(member, owner="小白", new=False, explicit=True, action=action)


def test_denied_actor_can_still_propose_approval_without_execution():
    assert _check(_member("none"), action="request_approval") == ()


def test_unknown_actor_cannot_borrow_somebody_elses_grant():
    assert _check(_member("own_requests"), author="另一个人")


@pytest.mark.parametrize("value", [False, True, None, 1, {}, ["own_requests"], "OWN_REQUESTS", "yes"])
def test_malformed_explicit_permission_fails_closed_and_is_not_cleaned(value):
    member = _member(role="decision_maker")
    member["metadata"] = {"execution_authority": value}
    before = deepcopy(member)
    assert trusted_execution_policy(member) == "denied"
    assert not can_start_new_own_request(member)
    assert member_view(member)["execution_authority"] == value
    assert member == before


def test_default_false_is_not_deny_and_legacy_compact_directory_is_unchanged():
    member = _member()
    assert trusted_execution_policy(member) == "inherited"
    assert not can_start_new_own_request(member)
    assert member_view(member) == {
        "id": "u1", "name": "小白", "actor_type": "human", "role": "member",
        "capability_ids": [], "formation_authority": False,
    }
    member["role"] = "requester"
    assert can_start_new_own_request(member)
    assert "execution_authority" not in member_view(member)


@pytest.mark.parametrize("actor_type", ["agent", "system", "unknown"])
def test_grant_never_turns_nonhuman_into_requester(actor_type):
    member = _member("own_requests")
    member["actor_type"] = actor_type
    assert not can_start_new_own_request(member)


@pytest.mark.parametrize("policy,allowed", [("own_requests", True), ("none", False), (None, False)])
def test_oneshot_runtime_uses_same_grant_and_has_atomic_rejection(policy, allowed):
    store, item, context, request = _fixture()
    members = deepcopy(list(context.group_members))
    members[0] = _member(policy)
    context = context.model_copy(update={"group_members": members})
    before = store.snapshot()
    if allowed:
        result = apply_request(request, item, store, context, store.snapshot)
        assert result["oneshot_entry_committed"] is True
        assert len(store.tasks) == len(store.agent_tasks) == 1
    else:
        with pytest.raises(ValueError, match="ONESHOT_EXECUTION_NOT_AUTHORIZED"):
            apply_request(request, item, store, context, store.snapshot)
        assert store.snapshot() == before


def test_explicit_deny_is_not_overridden_by_oneshot_administrator_role():
    store, item, context, request = _fixture()
    members = deepcopy(context.group_members)
    members[0]["metadata"] = {"execution_authority": "none"}
    context = context.model_copy(update={"group_members": members})
    before = store.snapshot()
    with pytest.raises(ValueError, match="ONESHOT_EXECUTION_NOT_AUTHORIZED"):
        apply_request(request, item, store, context, store.snapshot)
    assert store.snapshot() == before
