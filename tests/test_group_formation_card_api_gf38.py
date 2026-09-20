"""GF38 authenticated card callbacks: real Core, SQLite, outbox and mock groups.

No provider calls or real IM traffic. Natural-language creation and trusted
card commands are different transports even when they refer to the same draft.
"""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from gmagent.api import create_integration_router
from gmagent.group_formation.participants import ParticipantEdit
from gmagent.group_formation.card_confirmation import _TrustedCardConfirmation, dispatch_card_confirmation
from gmagent.group_formation.schema import GroupFormationSelectionRequest, GroupProvisioningPlanCreateRequest
from test_group_formation_participants_core import core_fixture, event


HEADERS = {"Authorization": "Bearer gf38-synthetic-card-test"}
EVENTS = "/api/v1/special-scenarios/group-formation/events?wait=true"


def setup(tmp_path, monkeypatch, *, legacy=False):
    core = core_fixture(tmp_path, monkeypatch)
    module = core.special_scenario_gateway.registry.get("collaboration.group_formation")
    if legacy:
        with patch.object(module, "participant_service", None):
            first = asyncio.run(core.ingest_group_formation_event(
                event(1, "帮我建一个Agent群，分析销售数据并撰写报告")))
        session = core.group_formation_service.get_session(first["analysis"]["groupFormation"]["id"])
        selected = core.group_formation_service.select_recommendation(session.id,
            GroupFormationSelectionRequest(expected_revision=session.revision,
                recommendation_id=session.current_recommendation.recommendations[0].id,
                actor_id="owner", source_message_id="gf38-legacy-selection"))
        draft = selected
    else:
        first = asyncio.run(core.ingest_group_formation_event(
            event(1, "拉韩舟、何嘉建一个销售复盘群")))
        draft = core.participant_formation_service.repository.load(
            core._scenario_dispatch_context(core.get_runtime(first["group"]["groupKey"]), event(2, "查询")))
        assert draft.status == "ready"
    group_key = first["group"]["groupKey"]
    context = core._scenario_dispatch_context(core.get_runtime(group_key), event(2, "卡片确认"))
    monkeypatch.setenv("GM_AGENT_ORCHESTRATION_TOKEN", "gf38-synthetic-card-test")
    app = FastAPI()
    app.include_router(create_integration_router(core))
    return core, context, draft, app


def participant_request(context, draft, operation_id="gf38-card-operation-0001"):
    return (f"/api/v1/special-scenarios/group-formation/drafts/{draft.id}/confirm-card"
            f"?groupKey={context.origin_group_key}&requesterId={context.requester_id}",
            {"draftId": draft.id, "expectedRevision": draft.revision, "operationId": operation_id})


def legacy_request(context, session, operation_id="gf38-legacy-operation-0001"):
    return (f"/api/v1/group-formations/{session.id}/confirm-card",
            {"groupKey": context.origin_group_key, "actorId": context.requester_id,
             "expectedRevision": session.revision, "operationId": operation_id})


def group_keys(core):
    return {group["groupKey"] for group in core.list_groups()}


def test_text_confirmation_prompts_in_im_then_card_creates_exact_roster_and_outbox(tmp_path, monkeypatch):
    core, context, draft, app = setup(tmp_path, monkeypatch)
    before = group_keys(core)
    with TestClient(app) as client:
        text = client.post(EVENTS, json=event(2, "确认建群").model_dump(by_alias=True), headers=HEADERS)
        assert text.status_code == 200, text.text
        assert "请在卡片上点击确认建群" in text.json()["analysis"]["decision"]["message_draft"]
        deferred = text.json()["analysis"]["groupDraft"]
        assert deferred["status"] != "created" and not deferred.get("groupKey")
        assert group_keys(core) == before
        latest = core.participant_formation_service.repository.load(context, draft.id)
        url, body = participant_request(context, latest)
        with patch.object(core.participant_formation_service, "interpret", side_effect=AssertionError("card must not call LLM")):
            response = client.post(url, json=body, headers=HEADERS)
        assert response.status_code == 200, response.text
        analysis = response.json()["analysis"]
        assert analysis["cardConfirmation"]["applied"] is True
        assert analysis["cardConfirmation"]["created"] is True
        result = analysis["groupDraft"]
        assert result["status"] == "created" and result["groupKey"]
        assert group_keys(core) - before == {result["groupKey"]}
        assert {p["directoryId"] for p in result["participants"]} == {"owner", "finance", "supply"}
        runtime = core.get_runtime(result["groupKey"])
        assert {p["id"] for p in runtime.group_members} == {"owner", "finance", "supply"}
        assert runtime.metadata["provisioningMode"] == "mock"
        cards = [item["payload"]["groupDraft"] for item in core.store.list_outbox(group_key=context.origin_group_key)
                 if item["payload"].get("groupDraft", {}).get("status") == "created"]
        assert len(cards) == 1 and cards[0]["id"] == draft.id
        repeated = client.post(url, json=body, headers=HEADERS)
        assert repeated.status_code == 200, repeated.text
        assert repeated.json()["analysis"]["groupDraft"]["groupKey"] == result["groupKey"]
        assert group_keys(core) - before == {result["groupKey"]}
        cards_again = [item for item in core.store.list_outbox(group_key=context.origin_group_key)
                       if item["payload"].get("groupDraft", {}).get("status") == "created"]
        assert len(cards_again) == 1


def test_llm_confirm_proposal_cannot_register_from_plain_event(tmp_path, monkeypatch):
    core, context, draft, app = setup(tmp_path, monkeypatch)
    before = group_keys(core)
    with TestClient(app) as client, patch.object(core.participant_formation_service, "interpret",
            AsyncMock(return_value=(ParticipantEdit(action="confirm"), "llm_ops"))) as parser:
        response = client.post(EVENTS, json=event(2, "就依刚才那个安排拉起来吧").model_dump(by_alias=True), headers=HEADERS)
    assert response.status_code == 200, response.text
    assert parser.await_count == 1
    assert "请在卡片上点击确认建群" in response.json()["analysis"]["decision"]["message_draft"]
    assert group_keys(core) == before
    assert core.participant_formation_service.repository.load(context, draft.id).status != "created"


@pytest.mark.parametrize("location", ["content", "event", "runtime"])
def test_untrusted_card_metadata_never_grants_creation_authority(tmp_path, monkeypatch, location):
    core, context, draft, app = setup(tmp_path, monkeypatch)
    before = group_keys(core)
    payload = event(2, "确认建群").model_dump(by_alias=True)
    forged = {"participantCardConfirmation": {"draftId":draft.id,"expectedRevision":draft.revision,
        "operationId":payload["messageId"],"verified":True,"source":"card"},
        "cardConfirmation":True,"creationSource":"card","_card_confirmation":{"trusted":True}}
    if location == "content":
        payload["content"]["metadata"] = forged
    elif location == "event":
        payload["metadata"] = forged
    else:
        core.get_runtime(context.origin_group_key).context.update(forged)
    with TestClient(app) as client:
        response = client.post(EVENTS, json=payload, headers=HEADERS)
    assert response.status_code == 200, response.text
    assert group_keys(core) == before
    assert core.participant_formation_service.repository.load(context,draft.id).status != "created"


@pytest.mark.parametrize("mutation,expected", [
    # Card transport reports a scoped missing/stale target as a 409 conflict;
    # host actor validation and invalid JSON retain their own 403/422 statuses.
    ("other_actor",409), ("unknown_actor",403), ("other_group",409),
    ("draft_mismatch",409), ("stale_revision",409), ("extra_trusted_flag",422),
])
def test_invalid_card_scope_or_revision_is_rejected_without_state_change(tmp_path, monkeypatch, mutation, expected):
    core, context, draft, app = setup(tmp_path, monkeypatch)
    before = group_keys(core)
    url, body = participant_request(context,draft)
    if mutation == "other_actor": url = url.replace("requesterId=owner","requesterId=finance")
    elif mutation == "unknown_actor": url = url.replace("requesterId=owner","requesterId=outsider")
    elif mutation == "other_group":
        another = core.ensure_group(tenant_id=context.tenant_id,platform=context.platform,group_id="gf38-other-source",
            group_members=list(context.group_members))
        before = group_keys(core)
        url = url.replace(context.origin_group_key,another.group_key)
    elif mutation == "draft_mismatch": body["draftId"]="different-draft"
    elif mutation == "stale_revision": body["expectedRevision"]+=1
    elif mutation == "extra_trusted_flag": body["trusted"]=True
    with TestClient(app) as client:
        response=client.post(url,json=body,headers=HEADERS)
    assert response.status_code == expected, response.text
    assert group_keys(core)==before
    assert core.participant_formation_service.repository.load(context,draft.id).model_dump()==draft.model_dump()


def test_same_operation_id_with_changed_payload_is_not_replayed_as_success(tmp_path,monkeypatch):
    core,context,draft,app=setup(tmp_path,monkeypatch)
    url,body=participant_request(context,draft)
    with TestClient(app) as client:
        first=client.post(url,json=body,headers=HEADERS)
        assert first.status_code==200,first.text
        before=group_keys(core)
        changed=client.post(url,json={**body,"expectedRevision":body["expectedRevision"]+1},headers=HEADERS)
        assert changed.status_code==409,changed.text
    assert group_keys(core)==before


def test_card_operation_cannot_be_reused_for_another_draft(tmp_path,monkeypatch):
    core,context,draft,app=setup(tmp_path,monkeypatch)
    second=core.participant_formation_service.apply(replace(context,message_id="gf38-second-draft"),
        ParticipantEdit(action="start",purpose="预算讨论",add_references=["韩舟"],display_name="另一份方案"))
    assert second.id!=draft.id and second.status=="ready"
    with TestClient(app) as client:
        url,body=participant_request(context,draft,"gf38-shared-operation")
        created=client.post(url,json=body,headers=HEADERS)
        assert created.status_code==200,created.text
        before=group_keys(core)
        url,body=participant_request(context,second,"gf38-shared-operation")
        refused=client.post(url,json=body,headers=HEADERS)
        assert refused.status_code==409,refused.text
    assert group_keys(core)==before
    assert core.participant_formation_service.repository.load(context,second.id).status=="ready"


def test_plain_event_id_collision_cannot_manufacture_card_confirmation_receipt(tmp_path,monkeypatch):
    core,context,draft,app=setup(tmp_path,monkeypatch)
    operation_id="gf38-colliding-operation"
    payload=event(2,"确认建群").model_dump(by_alias=True)
    payload["eventId"]=f"card-confirm:participant:owner:{operation_id}"
    payload["messageId"]=f"participant-card-confirm:{operation_id}"
    before=group_keys(core)
    with TestClient(app) as client:
        text=client.post(EVENTS,json=payload,headers=HEADERS)
        assert text.status_code==200,text.text
        latest=core.participant_formation_service.repository.load(context,draft.id)
        url,body=participant_request(context,latest,operation_id)
        refused=client.post(url,json=body,headers=HEADERS)
        assert refused.status_code==409,refused.text
    assert group_keys(core)==before


def test_unresolved_members_block_card_without_guessing_or_registering(tmp_path,monkeypatch):
    core,context,draft,app=setup(tmp_path,monkeypatch)
    service=core.participant_formation_service
    unresolved=service.apply(replace(context,message_id="gf38-unknown-member"),
        ParticipantEdit(action="edit",add_references=["不存在的同事"]),draft_id=draft.id,expected_revision=draft.revision)
    assert unresolved.unresolved
    before=group_keys(core)
    url,body=participant_request(context,unresolved)
    with TestClient(app) as client:
        response=client.post(url,json=body,headers=HEADERS)
    assert response.status_code==409,response.text
    assert group_keys(core)==before
    saved=service.repository.load(context,draft.id)
    assert saved.status!="created" and saved.unresolved==unresolved.unresolved


@pytest.mark.parametrize("legacy", [False,True])
def test_card_endpoints_require_host_authentication(tmp_path,monkeypatch,legacy):
    core,context,draft,app=setup(tmp_path,monkeypatch,legacy=legacy)
    url,body=(legacy_request if legacy else participant_request)(context,draft)
    before=group_keys(core)
    with TestClient(app) as client:
        assert client.post(url,json=body).status_code==401
        assert client.post(url,json=body,headers={"Authorization":"Bearer wrong-test-value"}).status_code==401
    assert group_keys(core)==before


def test_legacy_language_only_prompts_but_card_confirms_existing_selection(tmp_path,monkeypatch):
    core,context,session,app=setup(tmp_path,monkeypatch,legacy=True)
    module=core.special_scenario_gateway.registry.get("collaboration.group_formation")
    before=group_keys(core)
    url,body=legacy_request(context,session)
    with TestClient(app) as client:
        with patch.object(module,"participant_service",None):
            text=client.post(EVENTS,json=event(2,"确认建群").model_dump(by_alias=True),headers=HEADERS)
        assert text.status_code==200,text.text
        assert "请在卡片上点击确认建群" in text.json()["analysis"]["decision"]["message_draft"]
        assert group_keys(core)==before
        with patch.object(core.group_formation_service,"interpret_session_action_async",side_effect=AssertionError("card calls no model")):
            response=client.post(url,json=body,headers=HEADERS)
        assert response.status_code==200,response.text
        analysis=response.json()["analysis"]
        assert analysis["cardConfirmation"]["applied"] is True
        assert analysis["cardConfirmation"]["created"] is True
        assert len(group_keys(core)-before)==1
        plan=core.group_provisioning_service.get_plan_for_session(session.id)
        assert plan.status=="active" and plan.group_key in group_keys(core)-before
        assert set(plan.selected_agent_ids)==set(session.selected_agent_ids)
        assert any(item["payload"].get("groupProvisioningPlan",{}).get("planId")==plan.id
                   for item in core.store.list_outbox(group_key=context.origin_group_key))
        replay=client.post(url,json=body,headers=HEADERS)
        assert replay.status_code==200,replay.text
        assert len(group_keys(core)-before)==1
        conflict=client.post(url,json={**body,"expectedRevision":body["expectedRevision"]+1},headers=HEADERS)
        assert conflict.status_code==409,conflict.text


@pytest.mark.parametrize("mutation,expected",[("actor",409),("group",404),("revision",409)])
def test_legacy_card_scope_and_revision_are_checked_before_side_effect(tmp_path,monkeypatch,mutation,expected):
    core,context,session,app=setup(tmp_path,monkeypatch,legacy=True)
    before=group_keys(core)
    url,body=legacy_request(context,session)
    if mutation=="actor":body["actorId"]="finance"
    elif mutation=="group":body["groupKey"]="absent-source"
    else:body["expectedRevision"]+=1
    with TestClient(app) as client:
        response=client.post(url,json=body,headers=HEADERS)
    assert response.status_code==expected,response.text
    assert group_keys(core)==before


@pytest.mark.parametrize("operation",["approve","execute","enqueue","reconcile"])
def test_old_low_level_execution_routes_cannot_bypass_card_confirmation(tmp_path,monkeypatch,operation):
    core,context,session,app=setup(tmp_path,monkeypatch,legacy=True)
    plan=core.group_provisioning_service.create_plan(session.id,
        GroupProvisioningPlanCreateRequest(expected_session_revision=session.revision,actor_id="owner",
            source_message_id="gf38-unconfirmed-plan"))
    before=group_keys(core)
    body={"expectedRevision":plan.revision,"actorId":"owner","sourceMessageId":"gf38-bypass-attempt"}
    if operation=="approve":body["executeImmediately"]=True
    with TestClient(app) as client:
        response=client.post(f"/api/v1/group-provisioning-plans/{plan.id}/{operation}",json=body,headers=HEADERS)
    assert response.status_code==409,response.text
    assert group_keys(core)==before
    assert core.group_provisioning_service.get_plan(plan.id).status==plan.status


@pytest.mark.parametrize("kind",["participant","legacy"])
def test_conflicting_concurrent_claims_bind_one_fingerprint_before_effects(tmp_path,monkeypatch,kind):
    core,context,draft,_=setup(tmp_path,monkeypatch)
    first=_TrustedCardConfirmation(kind,draft.id,draft.revision,"gf38-racing-operation",
        context.origin_group_key,context.requester_id)
    other=replace(first,expected_revision=draft.revision+1)
    before=group_keys(core)
    barrier=Barrier(2)
    def race(command):
        barrier.wait(timeout=5)
        try:
            command.claim(core.store,context)
            return command,True,None
        except ValueError as exc:
            return command,False,str(exc)
    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes=list(pool.map(race,[first,other]))
    winners=[command for command,accepted,_ in outcomes if accepted]
    losers=[command for command,accepted,_ in outcomes if not accepted]
    assert len(winners)==len(losers)==1
    assert {code for _,accepted,code in outcomes if not accepted}=={"card_confirmation_idempotency_conflict"}
    winners[0].claim(core.store,context)  # Same payload remains safely replayable.
    with pytest.raises(ValueError,match="card_confirmation_idempotency_conflict"):
        losers[0].claim(core.store,context)
    assert group_keys(core)==before
    assert core.participant_formation_service.repository.load(context,draft.id).model_dump()==draft.model_dump()


def test_legacy_preapproved_plan_still_needs_card_and_then_creates_synchronously(tmp_path,monkeypatch):
    core,context,session,app=setup(tmp_path,monkeypatch,legacy=True)
    plan=core.group_provisioning_service.create_plan(session.id,
        GroupProvisioningPlanCreateRequest(expected_session_revision=session.revision,actor_id="owner",
            source_message_id="gf38-preapproved-plan"))
    before=group_keys(core)
    with TestClient(app) as client:
        approved=client.post(f"/api/v1/group-provisioning-plans/{plan.id}/approve",headers=HEADERS,
            json={"expectedRevision":plan.revision,"actorId":"owner","executeImmediately":False,
                  "sourceMessageId":"gf38-approval-without-creation"})
        assert approved.status_code==200,approved.text
        assert approved.json()["status"]=="approved"
        assert group_keys(core)==before
        url,body=legacy_request(context,session,"gf38-card-after-approval")
        created=client.post(url,json=body,headers=HEADERS)
        assert created.status_code==200,created.text
        assert created.json()["analysis"]["cardConfirmation"]["created"] is True
    final=core.group_provisioning_service.get_plan(plan.id)
    assert final.status=="active" and final.group_key
    assert group_keys(core)-before=={final.group_key}


@pytest.mark.parametrize("status,background,method",[
    ("approved",False,"execute_plan"),("failed",False,"execute_plan"),
    ("approved",True,"enqueue_plan"),("failed",True,"enqueue_plan"),
    ("needs_reconciliation",False,"reconcile_plan"),("needs_reconciliation",True,"reconcile_plan"),
])
def test_legacy_card_resumes_structured_plan_state_without_interpreting_text(tmp_path,monkeypatch,status,background,method):
    core,context,session,_=setup(tmp_path,monkeypatch,legacy=True)
    module=core.special_scenario_gateway.registry.get("collaboration.group_formation")
    plan=core.group_provisioning_service.create_plan(session.id,
        GroupProvisioningPlanCreateRequest(expected_session_revision=session.revision,actor_id="owner"))
    # Routing-only fixture: no adapter or registrar is called in this test.
    prior=plan.model_copy(update={"status":status,"revision":plan.revision+3})
    completed=prior.model_copy(update={"status":"queued" if method!="execute_plan" else "active",
        "revision":prior.revision+1})
    command=_TrustedCardConfirmation("legacy",session.id,session.revision,"gf38-state-resume",
        context.origin_group_key,context.requester_id)
    before=group_keys(core)
    with patch.object(module,"background_provisioning",background), \
            patch.object(module.provisioning_service,"get_plan_for_session",return_value=prior), \
            patch.object(module.provisioning_service,"execute_plan",return_value=completed) as execute, \
            patch.object(module.provisioning_service,"enqueue_plan",return_value=completed) as enqueue, \
            patch.object(module.provisioning_service,"reconcile_plan",return_value=completed) as reconcile:
        result=dispatch_card_confirmation(module,context,command)
    calls={"execute_plan":execute,"enqueue_plan":enqueue,"reconcile_plan":reconcile}
    assert sum(mock.call_count for mock in calls.values())==1
    args=calls[method].call_args.args
    assert args[0]==prior.id
    assert args[1].expected_revision==prior.revision and args[1].actor_id==context.requester_id
    assert args[1].source_message_id==context.message_id+":execute"
    assert result.compatibility_payload["cardConfirmation"]["applied"] is True
    assert result.compatibility_payload["cardConfirmation"]["created"] is (method=="execute_plan")
    assert group_keys(core)==before


def test_newly_failed_legacy_card_attempt_does_not_silently_retry_in_same_click(tmp_path,monkeypatch):
    core,context,session,_=setup(tmp_path,monkeypatch,legacy=True)
    module=core.special_scenario_gateway.registry.get("collaboration.group_formation")
    template=core.group_provisioning_service.create_plan(session.id,
        GroupProvisioningPlanCreateRequest(expected_session_revision=session.revision,actor_id="owner"))
    failed=template.model_copy(update={"status":"failed","last_error":"synthetic provider refusal"})
    command=_TrustedCardConfirmation("legacy",session.id,session.revision,"gf38-new-failure",
        context.origin_group_key,context.requester_id)
    before=group_keys(core)
    with patch.object(module.provisioning_service,"get_plan_for_session",return_value=template), \
            patch.object(module.provisioning_service,"approve_plan",return_value=failed) as approve, \
            patch.object(module.provisioning_service,"execute_plan",side_effect=AssertionError("automatic retry")), \
            patch.object(module.provisioning_service,"enqueue_plan",side_effect=AssertionError("automatic retry")), \
            patch.object(module.provisioning_service,"reconcile_plan",side_effect=AssertionError("automatic retry")):
        result=dispatch_card_confirmation(module,context,command)
    assert result.compatibility_payload["cardConfirmation"]["applied"] is False
    assert result.compatibility_payload["cardConfirmation"]["created"] is False
    assert approve.call_count==1
    assert group_keys(core)==before


def test_legacy_card_rejects_plan_approved_against_an_older_session_revision(tmp_path,monkeypatch):
    core,context,session,app=setup(tmp_path,monkeypatch,legacy=True)
    old_plan=core.group_provisioning_service.create_plan(session.id,
        GroupProvisioningPlanCreateRequest(expected_session_revision=session.revision,actor_id="owner"))
    # A genuine subsequent selection advances session state; the plan still
    # contains the earlier, unseen approvedInput. No gold/state resets.
    updated=core.group_formation_service.select_recommendation(session.id,
        GroupFormationSelectionRequest(expected_revision=session.revision,
            recommendation_id=session.current_recommendation.recommendations[0].id,
            actor_id="owner",source_message_id="gf38-reselect-after-plan"))
    assert updated.revision>session.revision
    before=group_keys(core)
    url,body=legacy_request(context,updated,"gf38-new-revision-old-plan")
    with TestClient(app) as client:
        response=client.post(url,json=body,headers=HEADERS)
    assert response.status_code==409,response.text
    assert response.json()["detail"]["code"]=="card_confirmation_plan_stale"
    assert group_keys(core)==before
    assert core.group_provisioning_service.get_plan(old_plan.id).model_dump()==old_plan.model_dump()


@pytest.mark.parametrize("fields",[
    {"planId":"plan"},{"expectedPlanRevision":1},{"planId":"plan","expectedPlanRevision":"1"},
])
def test_plan_card_binding_requires_complete_typed_id_and_revision_pair(tmp_path,monkeypatch,fields):
    core,context,session,app=setup(tmp_path,monkeypatch,legacy=True)
    before=group_keys(core)
    url,body=legacy_request(context,session)
    with TestClient(app) as client:
        response=client.post(url,json={**body,**fields},headers=HEADERS)
    assert response.status_code==422,response.text
    assert group_keys(core)==before


def test_custom_plan_name_requires_visible_plan_card_and_exact_plan_revision(tmp_path,monkeypatch):
    core,context,session,app=setup(tmp_path,monkeypatch,legacy=True)
    service=core.group_provisioning_service
    plan=service.create_plan(session.id,GroupProvisioningPlanCreateRequest(
        expected_session_revision=session.revision,actor_id="owner",display_name="自定义计划卡群名"))
    before=group_keys(core)
    url,body=legacy_request(context,session,"gf38-unseen-name")
    with TestClient(app) as client:
        unseen=client.post(url,json=body,headers=HEADERS)
        assert unseen.status_code==409,unseen.text
        assert group_keys(core)==before
        explicit={**body,"operationId":"gf38-explicit-plan-card","planId":plan.id,"expectedPlanRevision":plan.revision}
        stale=client.post(url,json={**explicit,"operationId":"gf38-stale-plan-card","expectedPlanRevision":plan.revision+1},headers=HEADERS)
        assert stale.status_code==409,stale.text
        assert group_keys(core)==before
        created=client.post(url,json=explicit,headers=HEADERS)
        assert created.status_code==200,created.text
        assert created.json()["analysis"]["cardConfirmation"]["created"] is True
        final=service.get_plan(plan.id)
        assert final.display_name=="自定义计划卡群名" and final.status=="active"
        assert group_keys(core)-before=={final.group_key}
        replay=client.post(url,json=explicit,headers=HEADERS)
        assert replay.status_code==200,replay.text
        changed=client.post(url,json={**explicit,"expectedPlanRevision":plan.revision+1},headers=HEADERS)
        assert changed.status_code==409,changed.text
        assert group_keys(core)-before=={final.group_key}


def test_explicit_plan_card_cannot_bind_another_sessions_plan(tmp_path,monkeypatch):
    core,context,session,app=setup(tmp_path,monkeypatch,legacy=True)
    service=core.group_provisioning_service
    plan=service.create_plan(session.id,GroupProvisioningPlanCreateRequest(
        expected_session_revision=session.revision,actor_id="owner"))
    foreign=plan.model_copy(update={"session_id":"another-session"})
    before=group_keys(core)
    url,body=legacy_request(context,session)
    with TestClient(app) as client, patch.object(service,"get_plan",return_value=foreign):
        response=client.post(url,json={**body,"planId":plan.id,"expectedPlanRevision":plan.revision},headers=HEADERS)
    assert response.status_code==409,response.text
    assert group_keys(core)==before
