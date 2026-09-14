"""GF-23: declare complete effects; never repair a model's semantic decision."""
import asyncio
from copy import deepcopy
from dataclasses import replace
import json

import pytest

from gmagent.group_formation.participant_operations import build_operation_context, compile_operations
from gmagent.group_formation.participant_typed_protocol import parse_typed_result
from gmagent.group_formation.participants import ParticipantDraft, ParticipantEdit, ParticipantFormationService
from gmagent.integration_store import IntegrationStore
from scripts.evaluate_participant_operations import fixture_context
from test_participant_operation_iteration import op


def fixture(tmp_path):
    context, _, _ = fixture_context(dict(id="fresh", text="建群分析技术趋势", fixture="start"))
    service = ParticipantFormationService(IntegrationStore(tmp_path / "isolated.sqlite3"))
    draft = service.apply(context, ParticipantEdit(action="start", purpose="分析技术趋势"))
    return service, context, draft


def proposal(service, context, draft, text, ops):
    context = replace(context, text=text, message_id="turn-" + str(draft.revision + 1))
    original = dict(route="related", draft=1, ask=None, ops=ops)
    saved = deepcopy(original)
    edit, mode = compile_operations(original, context, [draft], service.resolver)
    assert original == saved
    if edit.action != "clarify":
        assert edit.semantic_metrics["decisionAudit"]["effectiveOperations"] == ops
    return context, edit, mode


@pytest.mark.parametrize("count", [1, 3, 4, 8])
def test_fresh_exact_target_is_not_limited_by_recommendation_default(tmp_path, count):
    service, context, draft = fixture(tmp_path)
    assert draft.max_agents == 3 and draft.agent_limit == 8 and draft.max_agents_source == "default"
    text = f"Agent总共{count}个"
    context, edit, mode = proposal(service, context, draft, text,
        [op("count", text, target="agent", mode="exact", value=count)])
    assert edit.target_agents == count and edit.max_agents is None
    service.apply(context, edit, mode, expected_revision=draft.revision)
    saved = service.repository.load(context)
    assert saved.target_agents == count and saved.max_agents == 3 and saved.agent_limit == 8
    assert saved.max_agents_source == "default" and not saved.external_group_id


@pytest.mark.parametrize("source", ["legacy", "explicit"])
def test_old_or_explicit_cap_is_not_guessed_away(tmp_path, source):
    service, context, draft = fixture(tmp_path)
    draft.max_agents, draft.max_agents_source = 3, source
    _, edit, _ = proposal(service, context, draft, "Agent总共四个",
        [op("count", "Agent总共四个", target="agent", mode="exact", value=4)])
    assert edit.action == "clarify" and edit.target_agents is None


def test_old_json_without_provenance_is_conservative(tmp_path):
    _, _, draft = fixture(tmp_path)
    data = draft.model_dump()
    data.pop("max_agents_source")
    data["max_agents"] = 3
    assert ParticipantDraft.model_validate(data).max_agents_source == "legacy"


@pytest.mark.parametrize("target", [None, 2, 4, 8])
def test_recommender_uses_default_size_only_without_a_target(tmp_path, target):
    service, context, draft = fixture(tmp_path)
    seen = []
    class Resolver:
        async def recommend(self, context, purpose, maximum, **kwargs):
            seen.append((maximum, kwargs.get("target_count")))
            return None
    service.agent_resolver = Resolver()
    edit = ParticipantEdit(action="edit", agent_policy="requested", refresh_agents=True, target_agents=target)
    asyncio.run(service.prepare_agent_recommendation(context, draft, edit))
    assert seen == [(target if target is not None else 3, target)]


def test_explicit_limit_survives_reload_and_projects_provenance(tmp_path):
    service, context, draft = fixture(tmp_path)
    text = "Agent上限三个"
    context, edit, mode = proposal(service, context, draft, text,
        [op("count", text, target="agent", mode="max", value=3)])
    service.apply(context, edit, mode, expected_revision=draft.revision)
    saved = service.repository.load(context)
    assert saved.max_agents == 3 and saved.max_agents_source == "explicit"
    projected = build_operation_context(context, [saved], service.resolver)
    assert projected["drafts"][0]["counts"]["maxAgentSource"] == "explicit"
    _, edit, _ = proposal(service, context, saved, "Agent总共四个",
        [op("count", "Agent总共四个", target="agent", mode="exact", value=4)])
    assert edit.action == "clarify"


def test_atomic_batch_validated_after_all_declared_fields(tmp_path):
    service, context, draft = fixture(tmp_path)
    draft.max_agents = 3
    draft.max_agents_source = "explicit"
    _, edit, _ = proposal(service, context, draft, "Agent总共四个，上限五个Agent", [
        op("count", "Agent总共四个", target="agent", mode="exact", value=4),
        op("count", "上限五个Agent", target="agent", mode="max", value=5)])
    assert edit.action == "edit" and edit.target_agents == 4 and edit.max_agents == 5


def test_explicit_target_withdrawal_preserves_cap_and_commits_atomically(tmp_path):
    service, context, draft = fixture(tmp_path)
    draft.target_agents = 4
    service.repository.mutate(replace(context, message_id="seed-target"), lambda prior: draft)
    text = "取消Agent精确目标，Agent上限两个"
    context, edit, mode = proposal(service, context, draft, text, [
        op("count", "取消Agent精确目标", target="agent", mode="clear_target"),
        op("count", "Agent上限两个", target="agent", mode="max", value=2)])
    assert edit.action == "edit" and edit.clear_limits == ["target_agents"]
    service.apply(context, edit, mode, expected_revision=draft.revision)
    saved = service.repository.load(context)
    assert saved.max_agents == 2 and saved.target_agents is None


@pytest.mark.parametrize("text", ["Agent上限两个", "别取消Agent目标", "如果取消Agent目标呢"])
def test_target_withdrawal_cannot_borrow_permission(tmp_path, text):
    service, context, draft = fixture(tmp_path)
    _, edit, _ = proposal(service, context, draft, text,
        [op("count", text, target="agent", mode="clear_target")])
    assert edit.action == "clarify"


@pytest.mark.parametrize("text", ["先别建", "别急着建", "先别邀请"])
def test_defer_and_query_are_readonly_without_pausing(tmp_path, text):
    service, context, draft = fixture(tmp_path)
    original = service.repository.load(context).model_dump()
    context, edit, mode = proposal(service, context, draft, "看看名单，" + text, [
        op("query", "看看名单", mode="status"), op("control", text, mode="defer")])
    assert edit.action == "query" and edit.defer_creation
    service.apply(context, edit, mode, expected_revision=draft.revision)
    assert service.repository.load(context).model_dump() == original


def test_defer_and_selection_commit_selection_without_creation(tmp_path):
    service, context, draft = fixture(tmp_path)
    _, seeds, _ = fixture_context(dict(id="p", text="", fixture="mixed"))
    draft.agent_policy, draft.agent_recommendation = "requested", seeds[0].agent_recommendation
    service.repository.mutate(replace(context, message_id="seed-proposals"), lambda prior: draft)
    context, edit, mode = proposal(service, context, draft, "先选第二套，别急着建", [
        op("select", "先选第二套", value=2), op("control", "别急着建", mode="defer")])
    assert edit.action == "edit" and edit.defer_creation and not edit.confirm_after_edit
    service.apply(context, edit, mode, expected_revision=draft.revision)
    saved = service.repository.load(context)
    assert saved.selected_agent_ids == ["data"]
    assert saved.dialogue_state == "active" and not saved.external_group_id


def test_defer_conflicting_with_create_is_atomic_rejection(tmp_path):
    service, context, draft = fixture(tmp_path)
    _, edit, _ = proposal(service, context, draft, "先别建，建群吧", [
        op("control", "先别建", mode="defer"), op("control", "建群吧", mode="create")])
    assert edit.action == "clarify" and not edit.semantic_operations


def test_direct_execute_cannot_bypass_defer_guard(tmp_path):
    service, context, draft = fixture(tmp_path)
    with pytest.raises(ValueError, match="creation_deferred"):
        service.apply(replace(context, message_id="bypass"),
            ParticipantEdit(action="edit", purpose="must not save", defer_creation=True, confirm_after_edit=True))
    assert service.repository.load(context).purpose == draft.purpose


def test_typed_defer_and_clear_target_expand_losslessly():
    wire = dict(route="related", draft=1, ask=None, actions=[
        dict(kind="control", mode="defer", evidence="先别建"),
        dict(kind="quantity", target="agent", relation="clear_target", value=None, evidence="取消Agent精确目标")])
    result = parse_typed_result(json.dumps(wire))
    assert [(o.op, o.mode) for o in result.ops] == [("control", "defer"), ("count", "clear_target")]


def test_new_user_cap_is_not_a_noop_of_default_recommendation_size(tmp_path):
    service, context, draft = fixture(tmp_path)
    text = "Agent上限还是三个"
    _, edit, _ = proposal(service, context, draft, text,
        [op("count", text, target="agent", mode="max", value=3)])
    assert edit.action == "edit" and edit.max_agents == 3


def test_diagnostics_do_not_hide_missing_audits_or_rewrite_acceptance():
    from gmagent.group_formation.participant_decision_diagnostics import summarize_decisions
    ops = [op("count", "四个Agent", target="agent", mode="exact", value=4)]
    audit = dict(proposedRoute="related", proposedOperations=ops, effectiveOperations=[], outcome="rejected")
    rows = [dict(id="one", scenarioId="s", turn=1, repeat=1, passed=False, semanticRequested=True,
                 rejectionCode="count", actual={"semanticMetrics":{"decisionAudit":audit}}),
            dict(id="two", repeat=1, passed=False, llmCalled=True, upstreamContaminated=True)]
    before = deepcopy(rows)
    result = summarize_decisions(rows, [dict(id="s", turns=[dict(offlineOutput={"ops":ops})])])
    assert result["buckets"] == {"reference_equivalent_rejection_needs_review":1, "upstream_affected_failure":1}
    assert result["llmTurnsWithoutAudit"] == [dict(id="two", repeat=1)]
    assert result["decisionMeaningViolations"] == [] and rows == before
    audit.update(outcome="validated", effectiveOperations=[{**ops[0], "value":3}])
    assert summarize_decisions(rows, [])["decisionMeaningViolations"] == [dict(id="one", repeat=1)]


@pytest.mark.parametrize("extra", [{"value": 2}, {"target": "human"}])
def test_defer_does_not_ignore_unexpected_parameters(tmp_path, extra):
    service, context, draft = fixture(tmp_path)
    _, edit, _ = proposal(service, context, draft, "先别建", [op("control", "先别建", mode="defer", **extra)])
    assert edit.action == "clarify"


def test_rejected_member_proposal_blocks_old_roster_confirmation(tmp_path, monkeypatch):
    service, context, draft = fixture(tmp_path)
    monkeypatch.setenv("GM_GROUP_PROVISIONING_MODE", "mock")
    monkeypatch.setenv("GM_AGENT_ENVIRONMENT", "development")
    registrations = []
    service.registrar = lambda item: registrations.append(item) or "must-not-register"
    context, edit, mode = proposal(service, context, draft, "再加入何嘉", [
        op("set", "再加入何嘉", target="members", mode="add", value=["p1"])])
    assert edit.action == "clarify" and not edit.semantic_operations
    rejected = service.apply(context, edit, mode, expected_revision=draft.revision)
    saved = service.repository.load(context)
    assert saved.revision > draft.revision
    assert saved.pending_requirements[0]["references"] == ["何嘉"]
    assert not saved.references and not saved.external_group_id
    confirmed = service.apply(replace(context, message_id="after-rejection", text="确认建群"),
                              ParticipantEdit(action="confirm"), expected_revision=rejected.revision)
    assert confirmed.status == "needs_input" and confirmed.pending_requirements
    assert not confirmed.external_group_id and registrations == []


@pytest.mark.parametrize("text", ["如果加入何嘉会怎么样", "看看名单", "不要加入何嘉", "群名叫‘加入何嘉’"])
def test_evidence_rejection_does_not_invent_a_pending_member_command(tmp_path, text):
    from gmagent.group_formation.participant_pending import pending_requirement
    _, context, _ = fixture(tmp_path)
    edit = ParticipantEdit(action="clarify", semantic_metrics={"rejectionCode":"evidence"})
    assert pending_requirement(replace(context, text=text), edit) is None
