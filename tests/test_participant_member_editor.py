"""Card commands consume real persisted prior state and share final creation checks."""
import asyncio
from dataclasses import replace
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from gmagent.api import create_integration_router
from gmagent.group_formation.member_editor import candidates, update_members
from gmagent.group_formation.participants import ParticipantEdit
from test_group_formation_participants_core import core_fixture, event


def setup(tmp_path, monkeypatch, text="拉韩舟、何嘉建一个销售复盘群"):
    core = core_fixture(tmp_path, monkeypatch)
    result = asyncio.run(core.ingest_group_formation_event(event(1, text)))
    runtime = core.get_runtime(result["group"]["groupKey"])
    context = core._scenario_dispatch_context(runtime, event(2, "编辑成员"))
    return core, context, core.participant_formation_service.repository.load(context)


def command(context, draft, **kwargs):
    return {"draftId": draft.id, "operationId": context.message_id,
            "expectedRevision": draft.revision, **kwargs}


def edit(service, context, draft, **kwargs):
    context = replace(context, message_id=f"member-edit-{draft.revision}")
    return update_members(service, context, command(context, draft, **kwargs))


def test_atomic_humans_and_custom_agents_confirm_exact_roster(tmp_path, monkeypatch):
    core, context, draft = setup(tmp_path, monkeypatch)
    service = core.participant_formation_service
    agents = candidates(service, context, draft.id, kind="agent")["items"]
    assert len(agents) >= 2
    with patch.object(service, "interpret", side_effect=AssertionError("no LLM")):
        changed = edit(service, context, draft, add=[{"kind":"human", "id":"qa"},
            *({"kind":"agent", "id":a["id"]} for a in agents[:2])], remove=[{"kind":"human", "id":"finance"}])
    assert changed.revision == draft.revision + 1
    assert changed.display_name == draft.display_name and changed.purpose == draft.purpose
    assert changed.agent_selection_mode == "custom"
    assert changed.custom_agent_summary is not None
    assert {p.directory_id for p in changed.participants} == {"owner", "supply", "qa", *(a["id"] for a in agents[:2])}
    smaller = edit(service, context, changed, remove=[{"kind":"agent", "id":agents[0]["id"]}])
    final = service.apply(replace(context, message_id="editor-confirm"), ParticipantEdit(action="confirm"),
        expected_revision=smaller.revision, draft_id=draft.id)
    assert final.status == "created"
    assert {p.directory_id for p in final.participants} == {p.directory_id for p in smaller.participants}
    assert len(core.get_runtime(final.group_key).group_members) == len(final.participants)


@pytest.mark.parametrize("batch,error", [
    ({"remove":[{"kind":"human","id":"owner"}]}, "requester_cannot"),
    ({"add":[{"kind":"human","id":"outside"}]}, "human_not_available"),
    ({"add":[{"kind":"human","id":"qa"},{"kind":"agent","id":"invented"}]}, "已选 Agent"),
    ({"add":[{"kind":"human","id":"qa"}],"remove":[{"kind":"human","id":"qa"}]}, "invalid_batch"),
    ({"removeReferences":["not-in-draft"]}, "member_not_in_draft"),
    ({}, "member_edit_empty"),
])
def test_invalid_batch_has_no_partial_write(tmp_path, monkeypatch, batch, error):
    core, context, draft = setup(tmp_path, monkeypatch)
    with pytest.raises(ValueError, match=error):
        edit(core.participant_formation_service, context, draft, **batch)
    assert core.participant_formation_service.repository.load(context).model_dump() == draft.model_dump()


def test_revision_idempotency_and_scope(tmp_path, monkeypatch):
    core, context, draft = setup(tmp_path, monkeypatch)
    service = core.participant_formation_service
    context = replace(context, message_id="member-edit-idempotency")
    raw = command(context, draft, remove=[{"kind":"human","id":"finance"}])
    first = update_members(service, context, raw)
    assert update_members(service, context, raw) == first
    with pytest.raises(ValueError, match="operation_id_reused"):
        update_members(service, context, {**raw, "remove":[]})
    with pytest.raises(ValueError, match="draft_revision_conflict"):
        update_members(service, replace(context, message_id="member-edit-new-message"),
            {**raw, "operationId":"member-edit-new-message"})
    for scope in [replace(context, origin_group_key="other"), replace(context, requester_id="finance")]:
        with pytest.raises(ValueError, match="draft_not_found"):
            candidates(service, scope, draft.id)
    assert service.repository.load(context).revision == first.revision


def test_remove_reference_and_preserve_exact_target_pending(tmp_path, monkeypatch):
    core, context, draft = setup(tmp_path, monkeypatch)
    service = core.participant_formation_service
    draft = service.apply(replace(context, message_id="set-requirements"), ParticipantEdit(action="edit",
        add_references=["未找到的人"], target_humans=3), expected_revision=draft.revision, draft_id=draft.id)
    changed = edit(service, context, draft, remove=[{"kind":"human","id":"finance"}], removeReferences=["未找到的人"])
    assert not changed.unresolved
    assert changed.target_humans == 3 and changed.status == "needs_input"
    assert any("真人目标数量为 3" in issue for issue in changed.issues)


def test_http_auth_read_search_actions_outbox_and_replay(tmp_path, monkeypatch):
    core, context, draft = setup(tmp_path, monkeypatch)
    monkeypatch.setenv("GM_AGENT_ORCHESTRATION_TOKEN", "editor-test-token")
    app = FastAPI(); app.include_router(create_integration_router(core))
    base = f"/api/v1/special-scenarios/group-formation/drafts/{draft.id}"
    scope = f"?groupKey={context.origin_group_key}&requesterId=owner"
    headers = {"Authorization":"Bearer editor-test-token"}
    with TestClient(app) as client:
        assert client.get(base + "/candidates" + scope).status_code == 401
        response = client.get(base + "/candidates" + scope + "&query=品控", headers=headers)
        assert response.status_code == 200, response.text
        assert [p["id"] for p in response.json()["items"]] == ["qa"]
        raw = {"draftId":draft.id,"operationId":"editor-http-operation-1","expectedRevision":draft.revision,
               "add":[{"kind":"human","id":"qa"}]}
        response = client.post(base + "/actions" + scope, json=raw, headers=headers)
        assert response.status_code == 200, response.text
        updated = response.json()["analysis"]["groupDraft"]
        assert updated["revision"] == draft.revision + 1
        assert response.json()["analysis"]["memberEdit"]["applied"]
        assert client.post(base + "/actions" + scope, json=raw, headers=headers).status_code == 200
        assert client.post(base + "/actions" + scope, json={**raw,"add":[]}, headers=headers).status_code == 409
        assert core.participant_formation_service.repository.load(context).revision == updated["revision"]
        stale = client.post(base + "/actions" + scope, json={**raw,"operationId":"editor-http-operation-2"}, headers=headers)
        assert stale.status_code == 409, stale.text
        assert stale.json()["detail"]["draft"]["revision"] == updated["revision"]
        assert client.get(base + "/candidates" + scope.replace("requesterId=owner", "requesterId=finance"), headers=headers).status_code == 404
        assert any(item["payload"].get("groupDraft", {}).get("revision") == updated["revision"]
                   for item in core.store.list_outbox(group_key=context.origin_group_key))


def test_manual_selection_survives_language_fields_and_new_recommendations(tmp_path, monkeypatch):
    core, context, draft = setup(tmp_path, monkeypatch, "建一个Agent群，分析销售数据")
    service = core.participant_formation_service
    ids = [a["id"] for a in candidates(service, context, draft.id, kind="agent")["items"][:2]]
    draft = edit(service, context, draft, add=[{"kind":"agent","id":i} for i in ids])
    purpose = draft.purpose
    changed = service.apply(replace(context, message_id="language-rename"), ParticipantEdit(action="edit", display_name="周报共创群"),
        draft_id=draft.id, expected_revision=draft.revision)
    assert changed.purpose == purpose and changed.selected_agent_ids == ids
    refreshed = service.apply(replace(context, message_id="language-refresh"), ParticipantEdit(action="edit", refresh_agents=True),
        agent_recommendation=changed.agent_recommendation, draft_id=draft.id, expected_revision=changed.revision)
    assert refreshed.selected_agent_ids == ids and refreshed.agent_selection_mode == "custom"
    selected = service.apply(replace(context, message_id="language-select"), ParticipantEdit(action="edit", selected_agent_proposal=1),
        draft_id=draft.id, expected_revision=refreshed.revision)
    assert selected.agent_selection_mode == "proposal" and selected.custom_agent_summary is None


def test_unavailable_human_can_be_removed_by_stored_reference(tmp_path, monkeypatch):
    core, context, draft = setup(tmp_path, monkeypatch)
    context = replace(context, group_members=tuple(m for m in context.group_members if m["id"] != "finance"))
    result = edit(core.participant_formation_service, context, draft, remove=[{"kind":"human","id":"finance"}])
    assert result.status == "ready" and not result.unresolved
    assert {p.directory_id for p in result.participants} == {"owner", "supply"}


def test_custom_empty_selection_does_not_resurrect_agents(tmp_path, monkeypatch):
    core, context, draft = setup(tmp_path, monkeypatch)
    service = core.participant_formation_service
    identifier = candidates(service, context, draft.id, kind="agent")["items"][0]["id"]
    draft = edit(service, context, draft, add=[{"kind":"agent","id":identifier}])
    draft = edit(service, context, draft, remove=[{"kind":"agent","id":identifier}])
    assert draft.agent_policy == "not_requested" and not draft.selected_agent_ids
    assert draft.custom_agent_summary is None and draft.status == "ready"
    confirmed = service.apply(replace(context, message_id="confirm-humans"), ParticipantEdit(action="confirm"),
        draft_id=draft.id, expected_revision=draft.revision)
    assert confirmed.status == "created" and all(p.kind == "human" for p in confirmed.participants)


def test_pending_requirements_expired_and_reset_fences(tmp_path, monkeypatch):
    core, context, draft = setup(tmp_path, monkeypatch)
    service = core.participant_formation_service
    def seed(prior):
        prior.last_related_at = 1
        prior.pending_requirements = [{"text":"同时还需要外部负责人确认", "reason":"unresolved"}]
        return prior
    context = replace(context, message_id="seed-pending")
    draft = service.repository.mutate(context, seed, draft_id=draft.id, expected_revision=draft.revision)
    changed = edit(service, context, draft, add=[{"kind":"human","id":"qa"}])
    assert changed.last_related_at > 1 and changed.pending_requirements == draft.pending_requirements
    assert changed.status == "needs_input"
    service.repository.reset_group(context.origin_group_key)
    with pytest.raises(ValueError):
        edit(service, context, changed, remove=[{"kind":"human","id":"qa"}])


@pytest.mark.parametrize("status", ["created", "cancelled", "blocked"])
def test_terminal_draft_is_readonly(tmp_path, monkeypatch, status):
    core, context, draft = setup(tmp_path, monkeypatch)
    service = core.participant_formation_service
    def terminal(prior):
        prior.status = status
        return prior
    service.repository.mutate(replace(context, message_id="terminal-state"), terminal, draft_id=draft.id)
    with pytest.raises(ValueError, match="draft_read_only"):
        edit(service, context, draft, add=[{"kind":"human","id":"qa"}])


def test_directory_revocation_is_rechecked_on_apply_and_confirm(tmp_path, monkeypatch):
    core, context, draft = setup(tmp_path, monkeypatch)
    service = core.participant_formation_service
    directory = service.agent_resolver.service.directory
    snapshot = directory.snapshot()
    identifier = candidates(service, context, draft.id, kind="agent")["items"][0]["id"]
    draft = edit(service, context, draft, add=[{"kind":"agent","id":identifier}])
    revoked = snapshot.model_copy(deep=True)
    next(a for a in revoked.agents if a.id == identifier).required_permissions = ["ungranted"]
    monkeypatch.setattr(directory, "snapshot", lambda: revoked)
    assert identifier not in {r["id"] for r in candidates(service, context, draft.id, kind="agent")["items"]}
    confirmed = service.apply(replace(context, message_id="confirm-revoked"), ParticipantEdit(action="confirm"),
        draft_id=draft.id, expected_revision=draft.revision)
    assert confirmed.status == "needs_input" and not confirmed.group_key
    assert confirmed.selected_agent_ids == [identifier]
    # An unavailable Agent remains removable by selected ID despite not being
    # emitted as a validated participant or a picker candidate.
    removed = edit(service, context, confirmed, remove=[{"kind":"agent","id":identifier}])
    assert removed.status == "ready" and removed.selected_agent_ids == []


def test_two_concurrent_commands_only_one_revision_wins(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    core, context, draft = setup(tmp_path, monkeypatch)
    service = core.participant_formation_service
    barrier = Barrier(2)
    def run(identifier):
        request_context = replace(context, message_id="concurrent-edit-" + identifier)
        barrier.wait()
        try:
            result = update_members(service, request_context, command(request_context, draft,
                remove=[{"kind":"human","id":identifier}]))
            return result.revision
        except ValueError as exc:
            return str(exc)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(run, ["finance", "supply"]))
    assert sorted(results, key=str) == sorted([draft.revision + 1, "draft_revision_conflict"], key=str)
    current = service.repository.load(context, draft.id)
    assert current.revision == draft.revision + 1 and len(current.participants) == 2


def test_candidate_queries_are_readonly_paginated_and_filter_permissions(tmp_path, monkeypatch):
    core, context, draft = setup(tmp_path, monkeypatch)
    service = core.participant_formation_service
    restricted = [*context.group_members, {"id":"hidden","displayName":"隐藏人员","metadata":{"canInvite":False}}]
    context = replace(context, group_members=tuple(restricted))
    first = candidates(service, context, draft.id, limit=2)
    second = candidates(service, context, draft.id, offset=first["nextCursor"], limit=2)
    assert {p["id"] for p in first["items"] + second["items"]} == {"owner","supply","finance","qa"}
    assert second["nextCursor"] is None
    assert service.repository.load(context, draft.id) == draft
