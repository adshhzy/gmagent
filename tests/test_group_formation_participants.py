"""Participant draft release gate; all identities and effects are local fixtures."""
from __future__ import annotations

import asyncio
from dataclasses import replace

import pytest

from gmagent.group_formation.participants import (
    ParticipantEdit, ParticipantFormationService, ParticipantDraft,
)
from gmagent.integration_store import IntegrationStore
from gmagent.scenarios.module_runtime import ScenarioDispatchContext


MEMBERS = (
    {"id": "owner", "displayName": "梁清-新品负责人", "actorType": "human"},
    {"id": "supply", "displayName": "韩舟-供应链", "actorType": "human"},
    {"id": "finance", "displayName": "何嘉-财务", "actorType": "human"},
    {"id": "qa", "displayName": "杜妍-品控", "actorType": "human"},
)


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv("GM_GROUP_PROVISIONING_MODE", "mock")
    monkeypatch.setenv("GM_AGENT_ENVIRONMENT", "development")
    store = IntegrationStore(tmp_path / "test.sqlite3")
    groups = {}
    def register(draft):
        groups[draft.external_group_id] = draft.model_dump()
        return "grp_" + draft.id
    service = ParticipantFormationService(store, registrar=register)
    context = ScenarioDispatchContext(tenant_id="tenant", platform="im", origin_group_key="source",
        requester_id="owner", requester_name="梁清", requester_type="human", requester_permissions=(),
        message_id="m1", text="拉韩舟、何嘉建一个销售复盘群", group_members=MEMBERS)
    return service, context, groups


def send(service, context, text=None, message_id=None):
    context = replace(context, text=text or context.text, message_id=message_id or context.message_id)
    assert service.claims(context)
    prior = service.repository.load(context)
    edit, complete = service.parse(context, prior)
    assert complete, edit
    return service.apply(context, edit), context


def test_named_humans_modify_shrink_resume_confirm_restart(setup):
    service, ctx, groups = setup
    first, _ = send(service, ctx)
    assert first.status == "ready"
    assert {p.directory_id for p in first.participants} == {"owner", "supply", "finance"}
    assert all(p.kind == "human" for p in first.participants)
    shrunk, _ = send(service, ctx, "人数上限改为2人", "m2")
    assert shrunk.max_humans == 2 and shrunk.status == "needs_input"
    assert len(shrunk.participants) == 3  # never silently drop named humans
    assert not service.claims(replace(ctx, text="今天天气怎么样"))
    resumed, _ = send(service, ctx, "回到建群流程", "m3")
    assert resumed.revision == shrunk.revision
    removed, _ = send(service, ctx, "去掉何嘉", "m4")
    assert removed.status == "ready" and len(removed.participants) == 2
    created, confirmation = send(service, ctx, "确认建群", "m5")
    assert created.status == "created" and created.execution_mode == "mock"
    assert created.group_key and len(groups) == 1
    assert all(p.invitation_status == "added" for p in created.participants)
    replay, _ = send(service, confirmation)
    assert replay.id == created.id and len(groups) == 1
    restarted = ParticipantFormationService(service.repository.store, registrar=service.registrar)
    again, _ = send(restarted, ctx, "确认建群", "m6")
    assert again.id == created.id and len(groups) == 1


def test_purpose_only_never_injects_agents(setup):
    service, ctx, groups = setup
    draft, _ = send(service, ctx, "帮我建一个销售复盘群，基于我提供的销售数据做分析，并撰写复盘报告。")
    assert draft.status == "needs_input"
    assert draft.agent_policy == "not_requested"
    assert [p.kind for p in draft.participants] == ["human"]
    assert "准备邀请谁" in service.content(draft)
    blocked, _ = send(service, ctx, "确认建群", "m2")
    assert blocked.status != "created" and not groups


def test_unknown_name_not_silently_dropped(setup):
    service, ctx, groups = setup
    draft, _ = send(service, ctx, "拉韩舟、张三建一个群")
    assert draft.unresolved[0]["reference"] == "张三"
    blocked, _ = send(service, ctx, "确认建群", "m2")
    assert blocked.status == "needs_input" and not groups


def test_duplicate_names_require_exact_identity(setup):
    service, ctx, groups = setup
    ctx = replace(ctx, group_members=(*MEMBERS, {"id":"other", "displayName":"何嘉-研发", "actorType":"human"}))
    draft, _ = send(service, ctx)
    assert draft.unresolved[0]["status"] == "ambiguous"
    assert len(draft.unresolved[0]["candidates"]) == 2
    send(service, ctx, "去掉何嘉", "m2")
    selected, _ = send(service, ctx, "加入何嘉-财务", "m3")
    assert selected.status == "ready"
    assert "other" not in {p.directory_id for p in selected.participants}


@pytest.mark.parametrize("text", [
    "如果帮我建一个群会怎么样", "如何拉韩舟建一个群", "不要帮我建群",
    "他说拉韩舟建一个群", "以后帮我建群", "不要帮我建一个Agent群用于销售分析", "今天天气不错",
])
def test_nonrequests_not_claimed(setup, text):
    service, ctx, _ = setup
    assert not service.claims(replace(ctx, text=text))


def test_explicit_agent_start_is_claimed_like_human_start(setup):
    service, ctx, _ = setup
    assert service.claims(replace(ctx, text="帮我建一个Agent群用于销售分析"))


@pytest.mark.parametrize("scope", ["tenant_id", "platform", "origin_group_key", "requester_id"])
def test_scope_isolation(setup, scope):
    service, ctx, groups = setup
    send(service, ctx)
    stranger = replace(ctx, **{scope: "different"}, text="确认建群", message_id="stranger")
    assert service.repository.load(stranger) is None
    assert not service.claims(stranger) and not groups


def test_cancel_and_repeat_confirmation_cannot_create(setup):
    service, ctx, groups = setup
    send(service, ctx)
    cancelled, _ = send(service, ctx, "取消建群", "m2")
    assert cancelled.status == "cancelled"
    after, _ = send(service, ctx, "确认建群", "m3")
    assert after.status == "cancelled" and not groups


@pytest.mark.parametrize("environment,mode", [("production", "mock"), ("development", "http")])
def test_no_real_invitation_adapter_fails_closed(setup, monkeypatch, environment, mode):
    service, ctx, groups = setup
    send(service, ctx)
    monkeypatch.setenv("GM_AGENT_ENVIRONMENT", environment)
    monkeypatch.setenv("GM_GROUP_PROVISIONING_MODE", mode)
    result, _ = send(service, ctx, "确认建群", "m2")
    assert result.status == "blocked" and not groups


def test_roster_change_invalidates_confirmation(setup):
    service, ctx, groups = setup
    send(service, ctx)
    changed = replace(ctx, group_members=MEMBERS[:2])
    result, _ = send(service, changed, "确认建群", "m2")
    assert result.status == "needs_input" and not groups


def test_revision_fence_and_durable_deduplication(setup):
    service, ctx, _ = setup
    first, _ = send(service, ctx)
    duplicate = service.apply(ctx, ParticipantEdit(action="start"), expected_revision=0)
    assert duplicate.id == first.id
    with pytest.raises(ValueError, match="draft_revision_conflict"):
        service.apply(replace(ctx, message_id="m2"), ParticipantEdit(action="confirm"), expected_revision=0)


def test_mixed_request_preserves_people_but_does_not_claim_execution(setup):
    service, ctx, groups = setup
    draft, _ = send(service, ctx, "拉韩舟建一个销售群，加入分析Agent")
    assert draft.agent_policy == "requested" and not groups
    assert draft.status == "needs_input"


def test_llm_failure_keeps_draft_and_clarifies(setup, monkeypatch):
    service, ctx, groups = setup
    send(service, ctx)
    async def fail(*args, **kwargs):
        raise TimeoutError()
    monkeypatch.setattr("gmagent.group_formation.participants.run_structured_skill", fail)
    next_ctx = replace(ctx, text="加入负责这个项目的同事", message_id="m2")
    prior = service.repository.load(ctx)
    edit, mode = asyncio.run(service.interpret(next_ctx, prior))
    assert edit.action == "clarify" and mode == "llm_unavailable"
    result = service.apply(next_ctx, edit, mode)
    assert result.references == prior.references and not groups


def test_llm_never_authorizes_confirmation(setup, monkeypatch):
    service, ctx, groups = setup
    send(service, ctx)
    calls = []
    async def malicious(*args, **kwargs):
        calls.append(args)
        return ParticipantEdit(action="confirm"), {}
    monkeypatch.setattr("gmagent.group_formation.participants.run_structured_skill", malicious)
    # Simple roster status now has a proven read-only fast path. Keep this
    # adversarial test on a semantic query so it actually exercises the guard.
    next_ctx = replace(ctx, text="帮我核对下这份名单是否还漏了谁", message_id="m2")
    edit, mode = asyncio.run(service.interpret(next_ctx, service.repository.load(ctx)))
    assert len(calls) == 1 and edit.action == "clarify"
    assert service.apply(next_ctx, edit, mode).status != "created" and not groups


def test_exact_display_name_answers_ambiguity_without_magic_phrase(setup):
    service, ctx, _ = setup
    ctx = replace(ctx, group_members=(*MEMBERS, {"id":"other", "displayName":"何嘉-研发", "actorType":"human"}))
    send(service, ctx)
    result, _ = send(service, ctx, "何嘉-财务", "m2")
    assert not result.unresolved and result.status == "ready"
    assert "finance" in {p.directory_id for p in result.participants}


def test_engine_roster_format_never_misclassifies_agent_as_human(setup):
    service, ctx, _ = setup
    ctx = replace(ctx, group_members=({"id":"human", "name":"韩舟", "actor_type":"human"},
        {"id":"agent", "name":"机器人", "actor_type":"agent"}))
    candidates = service.resolver.candidates(ctx)
    assert [p["id"] for p in candidates] == ["human"]
    assert candidates[0]["displayName"] == "韩舟"
