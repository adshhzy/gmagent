"""GF39: failed read-only queries must not manufacture business blockers.

All people, persisted drafts and registrar effects are synthetic. Tests inject
declared operations to verify execution/protocol behavior, not LLM accuracy.
"""
from copy import deepcopy
from dataclasses import replace

import pytest

from gmagent.group_formation.participant_operations import compile_operations
from gmagent.group_formation.participant_pending import pending_requirement
from gmagent.group_formation.participants import ParticipantEdit
from test_group_formation_participants import setup
from test_participant_operation_iteration import op
from test_participant_pending_lifecycle_gf32 import seed_failure
from test_participant_pending_quantity_completion_gf33 import recommendation


def compile_proposal(service, context, prior, operations):
    proposal = dict(route="related", draft=1, ask=None, ops=operations)
    original = deepcopy(proposal)
    edit, mode = compile_operations(proposal, context, [prior], service.resolver)
    assert proposal == original
    assert edit.semantic_metrics["decisionAudit"]["proposedOperations"] == operations
    return edit, mode


@pytest.mark.parametrize("query_mode", ["why", "compare", "status", "candidates"])
@pytest.mark.parametrize("indices", [99, [99]])
def test_missing_proposal_query_does_not_block_subsequent_card_creation(setup, query_mode, indices):
    service, context, registrations = setup
    prior = service.apply(context, ParticipantEdit(action="start", purpose="合成恢复测试",
        display_name="恢复测试群", add_references=["韩舟"]))
    assert prior.status == "ready" and not prior.pending_requirements
    original = prior.model_dump()
    for repeat in range(2):
        current = replace(context, text="看看第99个方案", message_id=f"missing-query-{repeat}")
        operations = [op("query", current.text, mode=query_mode, value=indices)]
        edit, mode = compile_proposal(service, current, prior, operations)
        assert edit.action == "clarify"
        assert pending_requirement(current, edit) is None
        response = service.apply(current, edit, mode, expected_revision=prior.revision, draft_id=prior.id)
        assert response.routing_trace["decisionAudit"]["outcome"] == "rejected"
        assert response.routing_trace["decisionAudit"]["effectiveOperations"] == []
        assert response.routing_trace["decisionAudit"]["proposedOperations"] == operations
        # Failed reads do not renew TTL, increment revision or add opaque work.
        assert service.repository.load(context, prior.id).model_dump() == original
    query_context = replace(context, text="看看名单", message_id="status-after-failed-reads")
    edit, mode = compile_proposal(service, query_context, prior, [op("query", query_context.text, mode="status")])
    response = service.apply(query_context, edit, mode, expected_revision=prior.revision, draft_id=prior.id)
    assert response.status == "ready" and not response.pending_requirements
    assert service.repository.load(context, prior.id).model_dump() == original
    created = service.confirm_from_card(context, draft_id=prior.id, expected_revision=prior.revision,
                                        operation_id="after-query-card")
    assert created.status == "created" and len(registrations) == 1
    assert {person.directory_id for person in created.participants} == {"owner", "supply"}


@pytest.mark.parametrize("indices", [99, [99]])
def test_failed_query_preserves_existing_pending_record_then_explicit_recovery(setup, indices):
    service, context, registrations = setup
    prior = seed_failure(service, context, source="群名改成项目组")
    original = prior.model_dump()
    pending_id = prior.pending_requirements[0]["id"]
    current = replace(context, text="解释第99个方案", message_id="query-with-pending")
    edit, mode = compile_proposal(service, current, prior, [op("query", current.text, mode="why", value=indices)])
    service.apply(current, edit, mode, expected_revision=prior.revision, draft_id=prior.id)
    assert service.repository.load(context, prior.id).model_dump() == original

    current = replace(context, text="群名改成项目组，补齐这条要求", message_id="resolve-after-failed-query")
    operations = [op("set", "群名改成项目组", target="name", value="项目组"),
        op("resolve_pending", "补齐这条要求", mode="complete", value=[pending_id, 1])]
    edit, mode = compile_proposal(service, current, prior, operations)
    saved = service.apply(current, edit, mode, expected_revision=prior.revision, draft_id=prior.id)
    assert saved.display_name == "项目组" and not saved.pending_requirements
    assert saved.routing_trace["pendingResolutionAudit"][0]["originalRequirement"] == original["pending_requirements"][0]
    assert not registrations
    created = service.confirm_from_card(context, draft_id=saved.id, expected_revision=saved.revision,
                                        operation_id="after-explicit-recovery")
    assert created.status == "created" and len(registrations) == 1


@pytest.mark.parametrize("indices", [None, 1, [1]])
@pytest.mark.parametrize("query_mode", ["why", "compare", "status", "candidates"])
def test_readonly_proof_matches_existing_accepted_query_parameter_shapes(setup, indices, query_mode):
    service, context, _ = setup
    prior = service.apply(context, ParticipantEdit(action="start", purpose="合成方案查询",
        add_references=["韩舟"], agent_policy="requested", refresh_agents=True), agent_recommendation=recommendation())
    current = replace(context, text="查看当前方案", message_id="existing-query")
    operations = [op("query", current.text, mode=query_mode, value=indices)]
    edit, _ = compile_proposal(service, current, prior, operations)
    assert edit.action == "query"
    audit = deepcopy(edit.semantic_metrics["decisionAudit"])
    audit.update(outcome="rejected", effectiveOperations=[])
    refusal = ParticipantEdit(action="clarify", semantic_metrics={"decisionAudit": audit})
    assert pending_requirement(current, refusal) is None


@pytest.mark.parametrize("indices", [[], 0, -1, [0], [-1], True, [True], "99", ["99"], [99, "x"]])
def test_invalid_query_parameter_shapes_remain_unknown_not_proven_readonly(setup, indices):
    service, context, registrations = setup
    prior = service.apply(context, ParticipantEdit(action="start", purpose="合成协议测试", add_references=["韩舟"]))
    current = replace(context, text="这个请求无法证明完整协议", message_id="invalid-query")
    operations = [op("query", current.text, mode="why", value=indices)]
    edit, mode = compile_proposal(service, current, prior, operations)
    assert edit.action == "clarify" and not edit.semantic_operations
    pending = pending_requirement(current, edit)
    assert pending is not None and pending["opaque"] is True
    saved = service.apply(current, edit, mode, expected_revision=prior.revision, draft_id=prior.id)
    assert saved.pending_requirements[0]["originalText"] == current.text
    assert saved.display_name == prior.display_name and saved.references == prior.references
    assert saved.routing_trace["decisionAudit"]["effectiveOperations"] == [] and not registrations


@pytest.mark.parametrize("variant", ["mixed", "unknown"])
def test_failed_query_shape_cannot_discard_unproven_sibling_or_unknown_proposal(setup, variant):
    service, context, registrations = setup
    prior = service.apply(context, ParticipantEdit(action="start", purpose="合成原子性测试", add_references=["韩舟"]))
    current = replace(context, text="改名项目组并解释第99个方案", message_id="mixed-or-unknown")
    if variant == "mixed":
        operations = [op("set", "改名项目组", target="name", value="项目组"),
            op("query", "解释第99个方案", mode="why", value=99)]
        edit, mode = compile_proposal(service, current, prior, operations)
    else:
        edit, mode = ParticipantEdit(action="clarify", semantic_metrics={"failureCategory": "timeout"}), "llm_unavailable"
    saved = service.apply(current, edit, mode, expected_revision=prior.revision, draft_id=prior.id)
    assert saved.display_name == prior.display_name and saved.references == prior.references
    assert saved.pending_requirements[0]["opaque"] is True
    assert saved.pending_requirements[0]["originalText"] == current.text
    assert not registrations


@pytest.mark.parametrize("variant", ["ask", "route", "missing_audit", "missing_evidence",
    "invalid_target", "invalid_mode", "empty_ops", "extra_field"])
def test_readonly_failure_requires_complete_current_protocol_provenance(setup, variant):
    service, context, _ = setup
    current = replace(context, text="本轮来源", message_id="invalid-query-audit")
    operations = [op("query", current.text, mode="why", value=99)]
    audit = {"outcome": "rejected", "proposedRoute": "related", "proposedAsk": None,
             "effectiveOperations": [], "proposedOperations": operations}
    if variant == "ask":
        audit["proposedAsk"] = "query"
    elif variant == "route":
        audit["proposedRoute"] = "unrelated"
    elif variant == "missing_evidence":
        operations[0]["evidence"] = "不在当前来源中"
    elif variant == "invalid_target":
        operations[0]["target"] = "purpose"
    elif variant == "invalid_mode":
        operations[0]["mode"] = "add"
    elif variant == "empty_ops":
        audit["proposedOperations"] = []
    elif variant == "extra_field":
        operations[0]["unsupported"] = True
    metrics = {"failureCategory": "invalid_protocol"}
    if variant != "missing_audit":
        metrics["decisionAudit"] = audit
    original = deepcopy(metrics)
    edit = ParticipantEdit(action="clarify", semantic_metrics=metrics)
    pending = pending_requirement(current, edit)
    assert pending is not None and pending["opaque"] is True
    assert pending["originalText"] == current.text
    assert edit.semantic_metrics == original
