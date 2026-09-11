"""Regression: request 2 Agents, select a team, remove one, then create."""
import asyncio
from dataclasses import replace

import pytest

from gmagent.group_formation.participants import ParticipantEdit
from gmagent.group_formation.member_editor import update_members
from gmagent.group_formation.continuation import route_plan
from test_participant_member_editor import setup, edit, command
from test_group_formation_participants_core import event


def with_two_agents(tmp_path, monkeypatch, strict=False):
    core, context, draft = setup(tmp_path, monkeypatch, "建一个Agent群，规划产品发布会")
    service = core.participant_formation_service
    target_context = replace(context, message_id="set-agent-target", text="必须恰好两个Agent" if strict else "加两个Agent")
    operation = ParticipantEdit(action="edit", target_agents=2, refresh_agents=True,
        semantic_operations=[{"op":"count", "target":"agent", "mode":"exact", "value":2,"evidence":target_context.text}])
    recommendation = asyncio.run(service.prepare_agent_recommendation(target_context, draft, operation, force_mock=True))
    draft = service.apply(target_context, operation, agent_recommendation=recommendation,
        expected_revision=draft.revision, draft_id=draft.id)
    draft = service.apply(replace(context, message_id="select-two"), ParticipantEdit(action="edit", selected_agent_proposal=1),
        expected_revision=draft.revision, draft_id=draft.id)
    assert len(draft.selected_agent_ids) == 2
    return core, context, draft


def test_ordinary_target_tracks_manual_roster_then_bare_create(tmp_path, monkeypatch):
    core, context, draft = with_two_agents(tmp_path, monkeypatch)
    service = core.participant_formation_service
    assert draft.agent_target_policy == "ordinary"
    old = draft.selected_agent_ids[:]
    draft = edit(service, context, draft, remove=[{"kind":"agent", "id":old[1]}])
    assert draft.target_agents == 1 and draft.max_agents == 3
    assert draft.status == "ready" and draft.selected_agent_ids == [old[0]]
    assert any(row["from"] == 2 and row["to"] == 1 for row in draft.agent_target_history)
    creation_context = replace(context, message_id="bare-create", text="建群")
    plan = route_plan(service, creation_context)
    assert plan["kind"] == "strong" and plan["draft"].id == draft.id
    result, complete = service.parse(creation_context, draft)
    assert complete and result.action == "confirm"
    created = service.apply(creation_context, result, expected_revision=draft.revision, draft_id=draft.id)
    assert created.status == "created" and created.selected_agent_ids == [old[0]]


def test_strict_target_requires_explicit_alignment_and_preserves_hard_caps(tmp_path, monkeypatch):
    core, context, draft = with_two_agents(tmp_path, monkeypatch, strict=True)
    service = core.participant_formation_service
    draft = edit(service, context, draft, remove=[{"kind":"agent", "id":draft.selected_agent_ids[1]}])
    assert draft.target_agents == 2 and draft.agent_target_policy == "strict" and draft.status == "needs_input"
    draft = service.apply(replace(context,message_id="strict-confirm"), ParticipantEdit(action="confirm"),
        expected_revision=draft.revision, draft_id=draft.id)
    assert draft.status == "needs_input" and not draft.group_key
    align_context = replace(context,message_id="align-explicitly")
    draft = update_members(service, align_context, command(align_context,draft,action="align_agent_target"))
    assert draft.target_agents == 1 and draft.status == "ready" and draft.max_agents == 3


@pytest.mark.parametrize("proof,strict", [(True,False),(True,True),(False,False)])
def test_legacy_recovery_requires_scoped_source_evidence(tmp_path,monkeypatch,proof,strict):
    core, context, draft = with_two_agents(tmp_path,monkeypatch,strict=strict)
    service = core.participant_formation_service
    def old_version(prior):
        prior.agent_target_policy = "legacy"
        prior.agent_target_history = []
        prior.agent_selection_mode = "custom"
        prior.selected_agent_recommendation_id = None
        prior.selected_agent_ids = prior.selected_agent_ids[:1]
        prior.parser_mode = "member_editor"
        prior.source_message_ids.append("old-version-edit")
        prior.revision += 1
        service._resolve(prior,context)
        prior.status = "needs_input"
        return prior
    draft = service.repository.mutate(replace(context,message_id="old-version-edit"),old_version,draft_id=draft.id)
    service.source_text_lookup = lambda ctx,mid: ("必须恰好两个Agent" if strict else "加两个Agent") if proof and mid == "set-agent-target" else None
    result = service.apply(replace(context,message_id="legacy-confirm"),ParticipantEdit(action="confirm"),
        expected_revision=draft.revision,draft_id=draft.id)
    if proof and not strict:
        assert result.status == "created" and result.target_agents == 1
    else:
        assert result.status == "needs_input" and result.target_agents == 2


def test_ordinary_manual_zero_can_create_pure_human_group(tmp_path,monkeypatch):
    core,context,draft = with_two_agents(tmp_path,monkeypatch)
    service = core.participant_formation_service
    draft = edit(service,context,draft,add=[{"kind":"human","id":"supply"}],
        remove=[{"kind":"agent","id":identifier} for identifier in draft.selected_agent_ids])
    assert draft.target_agents == 0 and draft.agent_policy == "not_requested"
    result = service.apply(replace(context,message_id="confirm-zero"),ParticipantEdit(action="confirm"),
        expected_revision=draft.revision,draft_id=draft.id)
    assert result.status == "created" and all(p.kind == "human" for p in result.participants)


def test_manual_edit_does_not_relax_hard_agent_limit(tmp_path,monkeypatch):
    core,context,draft = with_two_agents(tmp_path,monkeypatch)
    service = core.participant_formation_service
    draft = service.apply(replace(context,message_id="lower-hard-cap"),ParticipantEdit(action="edit",max_agents=1),
        expected_revision=draft.revision,draft_id=draft.id)
    assert draft.max_agents == 1
    # Even an explicit target alignment is not permission to exceed a ceiling.
    draft = edit(service,context,draft,add=[{"kind":"human","id":"qa"}])
    draft = service.apply(replace(context,message_id="confirm-over-cap"),ParticipantEdit(action="confirm"),
        expected_revision=draft.revision,draft_id=draft.id)
    assert draft.status == "needs_input" and any("上限" in issue for issue in draft.issues)


@pytest.mark.parametrize("text",["别建群","他说建群","如果可以就建群","另外建一个群"])
def test_bare_create_fastpath_does_not_swallow_other_speech_acts(tmp_path,monkeypatch,text):
    core,context,draft = with_two_agents(tmp_path,monkeypatch)
    parsed,_ = core.participant_formation_service.parse(replace(context,text=text),draft)
    assert parsed.action != "confirm"


def test_multiple_or_expired_drafts_are_not_implicitly_created(tmp_path,monkeypatch):
    core,context,draft = with_two_agents(tmp_path,monkeypatch)
    service = core.participant_formation_service
    def expire(prior):
        prior.last_related_at = 1
        return prior
    service.repository.mutate(replace(context,message_id="expire"),expire,draft_id=draft.id)
    assert route_plan(service,replace(context,text="建群"))["kind"] == "ambiguity"
    # Explicit confirmation still addresses the sole existing draft.
    assert route_plan(service,replace(context,text="确认建群"))["kind"] == "strong"
    second = draft.model_copy(deep=True, update={"id":"another-active-draft"})
    service.repository.mutate(replace(context,message_id="another-start"),lambda prior: second)
    assert route_plan(service,replace(context,text="建群"))["kind"] == "ambiguity"


def test_live_core_source_lookup_is_actor_and_group_scoped(tmp_path,monkeypatch):
    core,context,draft = setup(tmp_path,monkeypatch)
    assert core._participant_source_text(context,event(1,"test").message_id)
    assert core._participant_source_text(replace(context,requester_id="finance"),event(1,"test").message_id) is None
    assert core._participant_source_text(replace(context,tenant_id="other"),event(1,"test").message_id) is None


def test_new_language_target_beats_older_manual_selection(tmp_path,monkeypatch):
    core,context,draft = with_two_agents(tmp_path,monkeypatch)
    service = core.participant_formation_service
    draft = edit(service,context,draft,remove=[{"kind":"agent","id":draft.selected_agent_ids[1]}])
    assert draft.target_agents == 1
    draft = service.apply(replace(context,message_id="new-count",text="Agent改为两个"),
        ParticipantEdit(action="edit",target_agents=2),expected_revision=draft.revision,draft_id=draft.id)
    draft = service.apply(replace(context,message_id="confirm-new-count"),ParticipantEdit(action="confirm"),
        expected_revision=draft.revision,draft_id=draft.id)
    assert draft.target_agents == 2 and draft.status == "needs_input"


def test_alignment_http_is_revision_scoped_idempotent_and_does_not_create(tmp_path,monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from gmagent.api import create_integration_router
    core,context,draft = with_two_agents(tmp_path,monkeypatch,strict=True)
    service = core.participant_formation_service
    draft = edit(service,context,draft,remove=[{"kind":"agent","id":draft.selected_agent_ids[1]}])
    app = FastAPI()
    app.include_router(create_integration_router(core))
    url = f"/api/v1/special-scenarios/group-formation/drafts/{draft.id}/actions?groupKey={context.origin_group_key}&requesterId=owner"
    raw = {"action":"align_agent_target","draftId":draft.id,"operationId":"align-http-explicit",
           "expectedRevision":draft.revision}
    with TestClient(app) as client:
        invalid = client.post(url,json={**raw,"operationId":"align-http-invalid","add":[{"kind":"human","id":"qa"}]})
        assert invalid.status_code == 409
        assert service.repository.load(context).revision == draft.revision
        response = client.post(url,json=raw)
        assert response.status_code == 200, response.text
        changed = response.json()["analysis"]["groupDraft"]
        assert changed["targetAgents"] == 1 and changed["status"] == "ready" and not changed["groupKey"]
        assert changed["selectedAgentIds"] == draft.selected_agent_ids and changed["maxAgents"] == draft.max_agents
        assert client.post(url,json=raw).status_code == 200
        assert service.repository.load(context).revision == draft.revision + 1
        assert client.post(url,json={**raw,"operationId":"align-http-stale"}).status_code == 409
        assert client.post(url.replace("requesterId=owner","requesterId=finance"),json=raw).status_code == 404
