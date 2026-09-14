"""Synthetic, persistent-state contracts for compound edits and item recovery."""
from dataclasses import replace

import pytest

from formation_contract_assertions import assert_no_execution

from gmagent.group_formation.participant_operations import compile_operations, build_operation_context
from gmagent.group_formation.participants import ParticipantEdit
from gmagent.group_formation.member_editor import update_members
from test_group_formation_participants import setup
from test_participant_name_contracts import seed, submit


def op(name, evidence, *, target=None, mode=None, value=None):
    return dict(op=name, target=target, mode=mode, value=value, evidence=evidence)


def compile_at(service, context, text, operations):
    current = replace(context, text=text, message_id="compound")
    prior = service.repository.load(current)
    edit, mode = compile_operations(dict(route="related", draft=1, ask=None, ops=operations),
        current, [prior], service.resolver)
    return current, prior, edit, mode


@pytest.mark.parametrize("reverse_model_order", [False, True])
def test_modify_then_query_commits_once_and_reports_new_state(setup, reverse_model_order):
    service, context, groups = setup
    seed(service, context)
    operations = [op("members", "拉上杜妍", target="human", mode="add", value=["杜妍"]),
                  op("query", "给我看看名单", mode="status")]
    if reverse_model_order:
        operations.reverse()
    current, prior, edit, mode = compile_at(service, context, "拉上杜妍，然后给我看看名单", operations)
    assert edit.action == "edit" and edit.query_after_edit
    result = service.apply(current, edit, mode, expected_revision=prior.revision, draft_id=prior.id)
    saved = service.repository.load(current)
    assert saved == result and saved.revision == prior.revision + 1
    assert "杜妍" in saved.operation_notice and "更新后" in saved.operation_notice
    assert "未修改名单" not in saved.operation_notice
    assert {p.directory_id for p in saved.participants} == {"owner", "supply", "finance", "qa"}
    assert saved.purpose == prior.purpose and saved.display_name == prior.display_name
    assert not saved.routing_trace.get("readOnly") and not groups
    assert service.apply(current, edit, mode, expected_revision=prior.revision, draft_id=prior.id) == saved


@pytest.mark.parametrize("text,operations", [
    ("先看看名单，再拉上杜妍", [op("query", "看看名单", mode="status"), op("members", "拉上杜妍", target="human", mode="add", value=["杜妍"])]),
    ("如果拉上杜妍，再看看名单", [op("members", "拉上杜妍", target="human", mode="add", value=["杜妍"]), op("query", "看看名单", mode="status")]),
    ("拉上杜妍，看看名单并确认建群", [op("members", "拉上杜妍", target="human", mode="add", value=["杜妍"]), op("query", "看看名单", mode="status"), op("control", "确认建群", mode="create")]),
    ("群名叫「拉上杜妍」，看看名单", [op("members", "拉上杜妍", target="human", mode="add", value=["杜妍"]), op("query", "看看名单", mode="status")]),
])
def test_unsupported_order_and_unsafe_compounds_are_not_partially_applied(setup, text, operations):
    service, context, groups = setup
    seed(service, context)
    current, prior, edit, _ = compile_at(service, context, text, operations)
    assert edit.action == "clarify" and not edit.add_references and not edit.confirm_after_edit
    assert service.repository.load(current) == prior and not groups


def two_pending(service, context):
    seed(service, context)
    submit(service, context, "群名叫" + "甲" * 41, "bad-name-one")
    return submit(service, context, "群名叫" + "乙" * 41 + "，保密级别设为高", "bad-name-two")[0]


def test_numbered_withdrawal_only_removes_that_requirement(setup):
    service, context, groups = setup
    prior = two_pending(service, context)
    identifiers = [p["id"] for p in prior.pending_requirements]
    assert len(set(identifiers)) == 2
    result, _ = submit(service, context, "撤回第2条待处理要求，其他保留", "withdraw-two")
    assert [p["id"] for p in result.pending_requirements] == identifiers[:1]
    assert result.references == prior.references and result.display_name == prior.display_name
    assert not groups and result.status == "needs_input"
    fixed, _ = submit(service, context, "群名改为发布讨论", "fix-one")
    assert not fixed.pending_requirements and fixed.status == "ready" and not groups


def test_card_withdrawal_is_atomic_scoped_idempotent_and_does_not_edit_members(setup):
    service, context, groups = setup
    prior = two_pending(service, context)
    request = replace(context, message_id="withdraw-card-1", text="")
    command = dict(action="withdraw_requirements", draftId=prior.id, expectedRevision=prior.revision,
        operationId=request.message_id, requirementIds=[prior.pending_requirements[1]["id"]])
    result = update_members(service, request, command)
    assert len(result.pending_requirements) == 1
    assert result.references == prior.references and result.participants == prior.participants
    assert result.revision == prior.revision + 1 and not groups
    assert update_members(service, request, command) == result
    stale = {**command, "operationId": "withdraw-card-2"}
    with pytest.raises(ValueError, match="draft_revision_conflict"):
        update_members(service, replace(request, message_id=stale["operationId"]), stale)
    changed = {**command, "requirementIds": [prior.pending_requirements[0]["id"]]}
    with pytest.raises(ValueError, match="operation_id_reused"):
        update_members(service, request, changed)
    assert service.repository.load(context) == result


@pytest.mark.parametrize("extra", [{"add": [{"kind": "human", "id": "qa"}]},
    {"requirementIds": ["pqr_missing"]}, {"requirementIds": []}])
def test_bad_withdrawal_batch_has_no_side_effect(setup, extra):
    service, context, _ = setup
    prior = two_pending(service, context)
    request = replace(context, message_id="bad-withdrawal", text="")
    command = dict(action="withdraw_requirements", draftId=prior.id, expectedRevision=prior.revision,
        operationId=request.message_id, requirementIds=[prior.pending_requirements[0]["id"]])
    with pytest.raises(ValueError):
        update_members(service, request, {**command, **extra})
    assert service.repository.load(context) == prior


def test_item_id_survives_name_partial_resolution(setup):
    service, context, _ = setup
    seed(service, context)
    rejected, _ = submit(service, context, "群名叫" + "甲" * 41 + "，拉上杜妍，保密级别设为高", "compound-name")
    identifier = rejected.pending_requirements[0]["id"]
    fixed, _ = submit(service, context, "群名改为发布讨论", "fixed-name")
    assert fixed.pending_requirements[0]["id"] == identifier
    assert not fixed.pending_requirements[0]["namePending"]
    assert fixed.pending_requirements[0]["references"] == ["杜妍"] and fixed.pending_requirements[0]["opaque"]


def test_query_context_exposes_current_question_identity_and_pending_item_count(setup):
    service, context, _ = setup
    prior = two_pending(service, context)
    before = prior.model_dump()
    payload = build_operation_context(replace(context, text="第二条待处理要求是什么"), [prior], service.resolver)
    projected = payload["drafts"][0]
    assert projected["pendingAmendmentCount"] == 2
    assert all(q["id"] and q["revision"] == prior.revision for q in projected["questions"])
    assert all(set(p) == {"text", "reason"} for p in projected["pendingAmendments"])
    assert prior.model_dump() == before


@pytest.mark.parametrize("stale", [False, True])
def test_purpose_answer_binds_only_current_question(setup, stale):
    service, context, _ = setup
    prior, _ = submit(service, context, "帮我建一个群", "empty-purpose")
    if stale:
        prior.pending_questions = [{"field": "purpose", "revision": prior.revision - 1}]
    current = replace(context, text="主要是协调下周发布的事", message_id="purpose-answer")
    edit, mode = compile_operations(dict(route="related", draft=1, ask=None,
        ops=[op("set", current.text, target="purpose", value="协调下周发布的事")]), current, [prior], service.resolver)
    assert edit.action == ("clarify" if stale else "edit")
    if not stale:
        result = service.apply(current, edit, mode, expected_revision=prior.revision)
        assert result.purpose == "协调下周发布的事" and result.agent_policy == "not_requested"


@pytest.mark.parametrize("text", ["叶衡就选研发那个", "研发那个"])
def test_role_answer_disambiguates_only_actual_pending_candidates(setup, text):
    service, context, _ = setup
    context = replace(context, group_members=(*context.group_members,
        {"id": "ye-dev", "displayName": "叶衡-研发", "aliases": ["叶衡"], "actorType": "human", "metadata": {"jobTitle": "研发"}},
        {"id": "ye-fin", "displayName": "叶衡-财务", "aliases": ["叶衡"], "actorType": "human", "metadata": {"jobTitle": "财务"}}))
    seed(service, context)
    prior, _ = submit(service, context, "拉上叶衡", "ambiguous-name")
    assert prior.unresolved
    current = replace(context, text=text, message_id="role-answer")
    payload = build_operation_context(current, [prior], service.resolver)
    ref = next(p["ref"] for p in payload["people"] if p["name"] == "叶衡-研发")
    edit, mode = compile_operations(dict(route="related", draft=1, ask=None,
        ops=[op("members", text, target="human", mode="add", value=[ref])]), current, [prior], service.resolver)
    assert edit.action == "edit" and edit.add_references == ["ye-dev"]
    result = service.apply(current, edit, mode, expected_revision=prior.revision)
    assert not result.unresolved and "ye-dev" in {p.directory_id for p in result.participants}
    assert "ye-fin" not in {p.directory_id for p in result.participants}


def test_fourth_pending_item_is_not_lost_by_context_cropping(setup):
    service, context, _ = setup
    prior = two_pending(service, context)
    for i in range(3, 6):
        prior.pending_requirements.append({"id": f"item-{i}", "text": f"合成要求{i}", "reason": "opaque"})
    payload = build_operation_context(replace(context, text="第4条待处理要求是什么意思"), [prior], service.resolver)
    projected = payload["drafts"][0]
    assert projected["pendingAmendmentCount"] == 5
    assert projected["pendingAmendments"][0]["text"] == "合成要求4"
    assert len(projected["pendingAmendments"]) == 3


@pytest.mark.parametrize("text", ["不要撤回第2条待处理要求", "他说撤回第2条待处理要求", "如果撤回第2条待处理要求", "第二个不要了"])
def test_quoted_negative_or_ambiguous_withdrawal_is_not_a_fast_command(setup, text):
    service, context, _ = setup
    prior = two_pending(service, context)
    edit, _ = service.parse(replace(context, text=text), prior)
    assert not edit.withdraw_requirement_ids and not edit.discard_pending_requirement
    assert service.repository.load(context) == prior


def test_legacy_member_command_fingerprint_unchanged():
    import hashlib
    import json
    from gmagent.group_formation.member_editor import MemberEditorCommand, command_fingerprint
    command = MemberEditorCommand(draftId="draft", operationId="old-retry", expectedRevision=2,
        add=[{"kind": "human", "id": "person"}])
    legacy = command.model_dump(exclude={"requirement_ids"})
    assert command_fingerprint(command) == hashlib.sha256(json.dumps(legacy, sort_keys=True).encode()).hexdigest()


@pytest.mark.parametrize("person,accepted", [("何嘉", True), ("杜妍", False)])
def test_wide_model_evidence_is_split_before_member_grounding(setup, person, accepted):
    service, context, _ = setup
    seed(service, context)
    text = "拉上何嘉，然后看看杜妍是否在名单里"
    current, prior, edit, _ = compile_at(service, context, text, [
        op("members", text, target="human", mode="add", value=[person]),
        op("query", "然后看看杜妍是否在名单里", mode="status")])
    assert edit.action == ("edit" if accepted else "clarify")
    assert service.repository.load(current) == prior


def test_purpose_full_answer_is_normalized_without_truncating_business_topic(setup):
    service, context, _ = setup
    prior, _ = submit(service, context, "帮我建一个群", "empty-purpose")
    text = "主要是协调下周发布的事"
    current = replace(context, text=text, message_id="purpose-full-answer")
    edit, _ = compile_operations(dict(route="related", draft=1, ask=None,
        ops=[op("set", text, target="purpose", value=text)]), current, [prior], service.resolver)
    assert edit.action == "edit" and edit.purpose == text


@pytest.mark.parametrize("text", ["要是协调下周发布的事就建群", "如果主要是协调下周发布的事", "他说主要是协调下周发布的事"])
def test_real_conditions_and_reports_still_do_not_answer_a_question(setup, text):
    service, context, _ = setup
    prior, _ = submit(service, context, "帮我建一个群", "empty-purpose")
    current = replace(context, text=text, message_id="non-answer")
    edit, _ = compile_operations(dict(route="related", draft=1, ask=None,
        ops=[op("set", text, target="purpose", value="协调下周发布的事")]), current, [prior], service.resolver)
    assert edit.action == "clarify" and service.repository.load(current) == prior


@pytest.mark.parametrize("value", ["做LLM自进化技术分析洞察的", "做LLM自进化技术分析洞察", "LLM自进化技术分析洞察"])
def test_existing_purpose_answer_frames_are_preserved(setup, value):
    service, context, _ = setup
    prior, _ = submit(service, context, "帮我建一个群", "empty-purpose")
    text = "做LLM自进化技术分析洞察的"
    edit, _ = compile_operations(dict(route="related", draft=1, ask=None,
        ops=[op("set", text, target="purpose", value=value)]), replace(context, text=text), [prior], service.resolver)
    assert edit.action == "edit" and edit.purpose == value


def test_http_withdrawal_updates_persistence_outbox_and_preserves_other_requirements(tmp_path, monkeypatch):
    import asyncio
    from unittest.mock import patch
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from gmagent.api import create_integration_router
    from test_participant_member_editor import setup as setup_core
    from test_group_formation_participants_core import event

    core, context, _ = setup_core(tmp_path, monkeypatch)
    for index, letter in enumerate(["甲", "乙"], 20):
        asyncio.run(core.ingest_group_formation_event(event(index, "群名叫" + letter * 41)))
    service = core.participant_formation_service
    draft = service.repository.load(context)
    assert len(draft.pending_requirements) == 2
    monkeypatch.setenv("GM_AGENT_ORCHESTRATION_TOKEN", "synthetic-recovery-token")
    app = FastAPI()
    app.include_router(create_integration_router(core))
    base = f"/api/v1/special-scenarios/group-formation/drafts/{draft.id}/actions"
    scope = f"?groupKey={context.origin_group_key}&requesterId=owner"
    headers = {"Authorization": "Bearer synthetic-recovery-token"}
    command = dict(action="withdraw_requirements", draftId=draft.id, operationId="recovery-http-command",
        expectedRevision=draft.revision, requirementIds=[draft.pending_requirements[1]["id"]])
    with TestClient(app) as client, patch.object(service, "interpret", side_effect=AssertionError("card must not call LLM")):
        assert client.post(base + scope, json=command).status_code == 401
        response = client.post(base + scope, json=command, headers=headers)
        assert response.status_code == 200, response.text
        analysis = response.json()["analysis"]
        assert analysis["memberEdit"]["applied"]
        saved = service.repository.load(context)
        assert analysis["groupDraft"] == saved.model_dump(by_alias=True)
        assert [item["id"] for item in saved.pending_requirements] == [draft.pending_requirements[0]["id"]]
        assert saved.participants == draft.participants and saved.status != "created"
        replay = client.post(base + scope, json=command, headers=headers).json()
        assert replay["duplicate"] and replay["analysis"] == response.json()["analysis"]
        assert service.repository.load(context) == saved
        stale = client.post(base + scope, json={**command,"operationId":"recovery-http-stale"}, headers=headers)
        assert stale.status_code == 409
        assert client.post(base + scope.replace("requesterId=owner", "requesterId=finance"),
            json={**command, "operationId": "recovery-http-other"}, headers=headers).status_code == 404
        outbox = core.store.list_outbox(group_key=context.origin_group_key)
        assert any(item["payload"].get("groupDraft") == saved.model_dump(by_alias=True) for item in outbox)


def test_withdrawal_cannot_be_forged_or_expanded_by_a_typed_edit(setup):
    service, context, _ = setup
    prior = two_pending(service, context)
    current = replace(context, text="撤回第2条待处理要求", message_id="forged-withdraw")
    parsed, complete = service.parse(current, prior)
    assert complete
    with pytest.raises(ValueError, match="withdrawal_not_authorized"):
        service.apply(current, parsed.model_copy(update={"add_references": ["杜妍"]}), draft_id=prior.id)
    with pytest.raises(ValueError, match="withdrawal_not_authorized"):
        service.apply(replace(current, text="查看名单"), parsed, draft_id=prior.id)
    assert service.repository.load(context) == prior


def test_explicit_withdrawal_resumes_unique_dormant_draft_without_llm(setup):
    from gmagent.group_formation.continuation import route_plan
    service, context, _ = setup
    prior = two_pending(service, context)
    submit(service, context, "暂停建群", "pause-recovery")
    current = replace(context, text="撤回第2条待处理要求", message_id="resume-withdraw")
    route = route_plan(service, current)
    assert route["kind"] == "strong" and route["draft"].id == prior.id
    result, _ = submit(service, context, current.text, current.message_id)
    assert result.dialogue_state == "active" and len(result.pending_requirements) == 1
