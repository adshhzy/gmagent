"""GF37 terminal-race transport: rejected original proposal, no retry or writes."""
from copy import deepcopy
from dataclasses import replace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from gmagent.api import create_integration_router
from gmagent.group_formation.participant_operations import compile_operations
from test_group_formation_participants_core import core_fixture, event


@pytest.mark.parametrize("terminal_status", ["created", "cancelled", "blocked"])
@pytest.mark.parametrize("with_edit", [False, True])
def test_real_async_http_entry_renders_same_revision_terminal_rejection_without_writes(
        terminal_status, with_edit, tmp_path, monkeypatch):
    core = core_fixture(tmp_path, monkeypatch)
    service = core.participant_formation_service
    monkeypatch.setenv("GM_AGENT_ORCHESTRATION_TOKEN", "synthetic-resume-conflict-token")
    app = FastAPI()
    app.include_router(create_integration_router(core))
    url = "/api/v1/special-scenarios/group-formation/events?wait=true"
    headers = {"Authorization": "Bearer synthetic-resume-conflict-token"}
    calls, registrations, originals = [], [], []
    monkeypatch.setattr(service, "registrar", lambda draft: registrations.append(draft.model_dump()))
    with TestClient(app, raise_server_exceptions=False) as client:
        start = client.post(url, headers=headers,
            json=event(1, "拉韩舟、何嘉建一个销售复盘群").model_dump(by_alias=True))
        assert start.status_code == 200, start.text
        runtime = core.get_runtime(start.json()["group"]["groupKey"])
        text = "继续处理原来的草稿，但先别正式创建群"
        if with_edit:
            text += "，群名叫新名字"
        request = event(2, text)
        context = core._scenario_dispatch_context(runtime, request)
        before = service.repository.load(context)
        terminal_snapshot = []

        async def interpreted(actual_context, draft, **kwargs):
            calls.append(actual_context.message_id)
            operations = [
                {"op": "control", "target": None, "mode": mode,
                 "value": None, "evidence": actual_context.text}
                for mode in ("resume", "defer")
            ]
            if with_edit:
                operations.append({"op": "set", "target": "name", "mode": None,
                                   "value": "新名字", "evidence": actual_context.text})
            payload = {"route": "related", "draft": 1, "ask": None, "ops": operations}
            original_payload = deepcopy(payload)
            edit, mode = compile_operations(payload, actual_context, [draft], service.resolver)
            assert edit.action == ("edit" if with_edit else "show")
            assert edit.defer_creation and edit.semantic_operations == operations
            assert payload == original_payload
            # The real interpreter exports these transport observations after
            # compilation. Preserve the same metadata in this model-free stub.
            edit.semantic_metrics.update(proposedRoute="related", proposedOperations=deepcopy(operations))
            originals.append((edit, deepcopy(edit.model_dump()), operations))
            terminal = draft.model_copy(deep=True)
            terminal.status = terminal_status
            competing = replace(actual_context, message_id="synthetic-unversioned-terminal")
            service.repository.mutate(competing, lambda _: terminal, draft_id=draft.id,
                                      expected_revision=draft.revision)
            terminal_snapshot.append(service.repository.load(context, draft.id).model_dump())
            return edit, mode

        monkeypatch.setattr(service, "interpret", interpreted)
        response = client.post(url, headers=headers, json=request.model_dump(by_alias=True))
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["handled"] is True
        audit = body["analysis"]["participantDecisionRejection"]
        assert audit["rejectionCode"] == "draft_not_resumable"
        assert audit["proposedAction"] == ("edit" if with_edit else "show")
        assert audit["proposedRoute"] == "related"
        assert audit["proposedOperations"] == originals[0][2]
        assert audit["approvedOperations"] == audit["executedOperations"] == []
        assert audit["noEffectOperations"] == audit["derivedEffects"] == []
        assert audit["outcome"] == "rejected"
        saved = service.repository.load(context, before.id)
        assert saved.model_dump() == terminal_snapshot[0]
        assert saved.revision == before.revision and saved.status == terminal_status
        assert saved.display_name == before.display_name and saved.purpose == before.purpose
        assert [(p.kind, p.directory_id) for p in saved.participants] == [
            (p.kind, p.directory_id) for p in before.participants]
        assert len(service.repository.list_drafts(context)) == 1
        assert registrations == [] and len(calls) == 1
        assert originals[0][0].model_dump() == originals[0][1]
        # Core event idempotency returns the same refusal; no second model
        # interpretation and no deferred creation is scheduled.
        replay = client.post(url, headers=headers, json=request.model_dump(by_alias=True))
        assert replay.status_code == 200 and replay.json()["duplicate"] is True
        assert replay.json()["analysis"]["participantDecisionRejection"] == audit
        assert len(calls) == 1 and registrations == []
        assert service.repository.load(context, before.id).model_dump() == terminal_snapshot[0]


@pytest.mark.parametrize("failure", ["other_objective_error", "draft_not_resumable_extended"])
def test_resume_conflict_mapping_does_not_swallow_unrelated_value_errors(
        failure, tmp_path, monkeypatch):
    core = core_fixture(tmp_path, monkeypatch)
    service = core.participant_formation_service
    app = FastAPI()
    app.include_router(create_integration_router(core))
    url = "/api/v1/special-scenarios/group-formation/events?wait=true"
    with TestClient(app) as client:
        start = client.post(url, json=event(1, "拉韩舟、何嘉建一个销售复盘群").model_dump(by_alias=True))
        assert start.status_code == 200, start.text
        runtime = core.get_runtime(start.json()["group"]["groupKey"])
        request = event(2, "继续处理原来的草稿，但先别正式创建群")
        context = core._scenario_dispatch_context(runtime, request)
        before = service.repository.load(context)
        async def interpreted(actual_context, draft, **kwargs):
            payload = {"route": "related", "draft": 1, "ask": None, "ops": [
                {"op": "control", "target": None, "mode": mode,
                 "value": None, "evidence": actual_context.text}
                for mode in ("resume", "defer")]}
            return compile_operations(payload, actual_context, [draft], service.resolver)
        monkeypatch.setattr(service, "interpret", interpreted)
        def fail_apply(*args, **kwargs):
            raise ValueError(failure)
        monkeypatch.setattr(service, "apply", fail_apply)
        with pytest.raises(ValueError, match="^" + failure + "$"):
            client.post(url, json=request.model_dump(by_alias=True))
        assert service.repository.load(context, before.id).model_dump() == before.model_dump()
