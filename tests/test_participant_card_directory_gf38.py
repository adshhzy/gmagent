"""Explicit GF38 migration of objective checks from text to card confirmation.

Old frozen tests remain unchanged. Real previous states and current catalog
policies are used; no original-language inference or injected model repairs.
"""
import asyncio
from dataclasses import replace

import pytest

from gmagent.group_formation.participants import ParticipantEdit
from test_group_formation_participants import setup  # noqa: F401 -- shared fixture
from test_group_formation_mixed_participants import attach, step


@pytest.mark.parametrize("catalog_change", ["version", "permission"])
def test_card_rechecks_live_agent_catalog_after_readonly_language_handoff(setup, monkeypatch, catalog_change):
    service, context, registrations = setup
    formation = attach(service)
    async def prepare():
        await step(service, context, "拉韩舟建群，加入数据分析Agent", "gf38-directory-start")
        return await step(service, context, "选择第1个Agent方案", "gf38-directory-select")
    prior = asyncio.run(prepare())
    snapshot = formation.directory.snapshot().model_copy(deep=True)
    if catalog_change == "version":
        snapshot.version = "gf38-new-version"
    else:
        for agent in snapshot.agents:
            if agent.id in prior.selected_agent_ids:
                agent.required_permissions = ["synthetic.ungranted.permission"]
    monkeypatch.setattr(formation.directory, "snapshot", lambda: snapshot)
    response = service.apply(replace(context, message_id="gf38-directory-language"), ParticipantEdit(action="confirm"),
        expected_revision=prior.revision, draft_id=prior.id)
    assert "请在卡片上点击确认建群" in service.content(response)
    assert service.repository.load(context).model_dump() == prior.model_dump()
    final = service.confirm_from_card(context, draft_id=prior.id,
        expected_revision=prior.revision, operation_id="gf38-directory-card")
    assert final.status == "needs_input" and not final.group_key and not registrations
    assert final.routing_trace["creationGate"]["status"] == "validation_blocked"
    assert final.routing_trace["executionAudit"]["executedActions"] == []


def test_custom_agent_revocation_is_checked_on_card_without_dropping_selected_id(tmp_path, monkeypatch):
    from test_participant_member_editor import setup as prepare, edit
    from gmagent.group_formation.member_editor import candidates
    core, context, draft = prepare(tmp_path, monkeypatch)
    service = core.participant_formation_service
    directory = service.agent_resolver.service.directory
    identifier = candidates(service, context, draft.id, kind="agent")["items"][0]["id"]
    prior = edit(service, context, draft, add=[{"kind":"agent", "id":identifier}])
    snapshot = directory.snapshot().model_copy(deep=True)
    next(agent for agent in snapshot.agents if agent.id == identifier).required_permissions = ["synthetic.ungranted"]
    monkeypatch.setattr(directory, "snapshot", lambda: snapshot)
    final = service.confirm_from_card(context, draft_id=prior.id,
        expected_revision=prior.revision, operation_id="gf38-custom-revoked-card")
    assert final.status == "needs_input" and not final.group_key
    assert final.selected_agent_ids == [identifier]
    assert final.routing_trace["executionAudit"]["executedActions"] == []
