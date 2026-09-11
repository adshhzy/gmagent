"""Phase 2: grounded role queries, mixed selection, policy rechecks and old drafts."""
import asyncio
from dataclasses import replace
from pathlib import Path

import pytest

from gmagent.group_formation.participant_agents import ParticipantAgentResolver
from gmagent.group_formation.participants import ParticipantDraft, ParticipantEdit
from gmagent.group_formation.directory import JsonAgentDirectory
from gmagent.group_formation.service import GroupFormationService
from test_group_formation_participants import setup, send, MEMBERS
from test_group_formation_participants_core import core_fixture, event


def attach(service):
    formation = GroupFormationService(JsonAgentDirectory(Path(__file__).parents[1] / "agent_directory/agents.json"))
    service.agent_resolver = ParticipantAgentResolver(formation)
    return formation


async def step(service, ctx, text, mid):
    ctx = replace(ctx, text=text, message_id=mid)
    assert service.claims(ctx), text
    prior = service.repository.load(ctx)
    edit, mode = await service.interpret(ctx, prior, force_mock=True)
    recommendation = await service.prepare_agent_recommendation(ctx, prior, edit, force_mock=True)
    return service.apply(ctx, edit, mode, expected_revision=prior.revision if prior else 0,
        agent_recommendation=recommendation)


def test_mixed_recommend_select_confirm_and_replay(setup):
    service, ctx, groups = setup
    attach(service)
    async def run():
        first = await step(service, ctx, "拉韩舟建一个复盘群，加入数据分析Agent", "m1")
        assert first.agent_recommendation and first.agent_recommendation.recommendations
        assert first.status == "needs_input" and not first.selected_agent_ids
        assert all(p.kind == "human" for p in first.participants)
        selected = await step(service, ctx, "选择第1个Agent方案", "m2")
        assert selected.status == "ready"
        assert sum(p.kind == "human" for p in selected.participants) == 2
        assert sum(p.kind == "agent" for p in selected.participants) > 0
        created = await step(service, ctx, "确认建群", "m3")
        assert created.status == "created" and created.execution_mode == "mock"
        assert "0 个 Agent" not in service.content(created)
        replay = await step(service, ctx, "确认建群", "m4")
        assert replay.id == created.id and len(groups) == 1
    asyncio.run(run())


def test_drop_agents_returns_to_pure_human(setup):
    service, ctx, _ = setup
    attach(service)
    async def run():
        await step(service, ctx, "拉韩舟建一个复盘群，加入数据分析Agent", "m1")
        await step(service, ctx, "选择第1个Agent方案", "m2")
        result = await step(service, ctx, "不要Agent", "m3")
        assert result.status == "ready" and result.agent_policy == "forbidden"
        assert not result.selected_agent_ids and result.agent_recommendation is None
        assert all(p.kind == "human" for p in result.participants)
    asyncio.run(run())


def test_explicit_role_resolves_only_trusted_roster(setup):
    service, ctx, _ = setup
    draft, _ = send(service, ctx, "拉财务负责人建一个复盘群")
    assert draft.status == "ready"
    person = next(p for p in draft.participants if p.directory_id == "finance")
    assert person.source == "directory_role" and "财务负责人" in person.reason


def test_multiple_people_same_role_are_not_auto_invited(setup):
    service, ctx, groups = setup
    ctx = replace(ctx, group_members=(*MEMBERS, {"id":"finance2","displayName":"小王-财务","actorType":"human"}))
    draft, _ = send(service, ctx, "拉财务负责人建一个群")
    assert draft.unresolved[0]["status"] == "ambiguous"
    assert len(draft.participants) == 1
    selected, _ = send(service, ctx, "何嘉-财务", "m2")
    assert selected.status == "ready" and not selected.unresolved
    assert not groups


def test_project_query_requires_explicit_host_project_membership(setup):
    service, ctx, _ = setup
    draft, _ = send(service, ctx, "拉Aurora项目的财务负责人建一个群")
    assert draft.unresolved and len(draft.participants) == 1
    members = tuple({**m, "metadata":{"projects":["Aurora"]}} if m["id"] == "finance" else m for m in MEMBERS)
    updated, _ = send(service, replace(ctx, group_members=members), "加入Aurora项目的财务负责人", "m2")
    assert updated.status == "ready"


@pytest.mark.parametrize("metadata", [{"canInvite":False}, {"directoryVisible":False}, {"requiredPermissions":["finance.read"]}])
def test_directory_policy_excludes_unavailable_people(setup, metadata):
    service, ctx, groups = setup
    ctx = replace(ctx, group_members=tuple({**m,"metadata":metadata} if m["id"]=="finance" else m for m in MEMBERS))
    draft, _ = send(service, ctx)
    assert draft.unresolved and "finance" not in {p.directory_id for p in draft.participants}
    assert not groups


def test_agent_recommendation_failure_preserves_human_draft(setup, monkeypatch):
    service, ctx, groups = setup
    formation = attach(service)
    async def fail(*args, **kwargs):
        raise TimeoutError()
    monkeypatch.setattr(formation, "recommend_async", fail)
    result = asyncio.run(step(service, ctx, "拉韩舟建群，加入分析Agent", "m1"))
    assert result.status == "needs_input" and result.agent_recommendation_error
    assert {p.directory_id for p in result.participants} == {"owner", "supply"}
    assert not groups


def test_catalog_change_blocks_confirmation(setup, monkeypatch):
    service, ctx, groups = setup
    formation = attach(service)
    async def run():
        await step(service, ctx, "拉韩舟建群，加入数据分析Agent", "m1")
        await step(service, ctx, "选择第1个Agent方案", "m2")
        snapshot = formation.directory.snapshot().model_copy(deep=True)
        snapshot.version = "new-version"
        monkeypatch.setattr(formation.directory, "snapshot", lambda: snapshot)
        result = await step(service, ctx, "确认建群", "m3")
        assert result.status == "needs_input" and any("目录已更新" in issue for issue in result.issues)
        assert not groups
    asyncio.run(run())


def test_separate_count_limits_and_reselection(setup):
    service, ctx, _ = setup
    attach(service)
    async def run():
        await step(service, ctx, "拉韩舟建群，加入数据分析Agent", "m1")
        first = await step(service, ctx, "Agent上限改为1", "m2")
        assert first.max_agents == 1 and first.max_humans is None
        assert all(len(t.agents) <= 1 for t in first.agent_recommendation.recommendations)
        selected = await step(service, ctx, "选择第1个Agent方案", "m3")
        assert selected.status == "ready"
        humans = await step(service, ctx, "人数上限改为2人", "m4")
        assert humans.max_humans == 2 and humans.max_agents == 1 and humans.status == "ready"
        total = await step(service, ctx, "最多2个成员", "m5")
        assert total.max_total_members == 2 and total.status == "needs_input"
    asyncio.run(run())


def test_old_v1_draft_loads_with_zero_agent_defaults(setup):
    service, ctx, _ = setup
    draft, _ = send(service, ctx)
    data = draft.model_dump(by_alias=True)
    data["schemaVersion"] = "participant-draft/1"
    for field in ("agentRecommendation", "selectedAgentIds", "maxAgents", "agentRequest"):
        data.pop(field, None)
    restored = ParticipantDraft.model_validate(data)
    assert restored.agent_recommendation is None and not restored.selected_agent_ids


def test_one_message_can_set_three_distinct_member_limits(setup):
    service, ctx, _ = setup
    edit, complete = service.parse(replace(ctx, text="拉韩舟建群，最多2人，Agent上限改为1，总共最多3个成员"), None)
    assert complete
    assert (edit.max_humans, edit.max_agents, edit.max_total_members) == (2, 1, 3)


def test_agent_permission_change_with_same_catalog_version_blocks_creation(setup, monkeypatch):
    service, ctx, groups = setup
    formation = attach(service)
    async def run():
        await step(service, ctx, "拉韩舟建群，加入数据分析Agent", "m1")
        selected = await step(service, ctx, "选择第1个Agent方案", "m2")
        snapshot = formation.directory.snapshot().model_copy(deep=True)
        for agent in snapshot.agents:
            if agent.id in selected.selected_agent_ids:
                agent.required_permissions = ["new.permission"]
        monkeypatch.setattr(formation.directory, "snapshot", lambda: snapshot)
        result = await step(service, ctx, "确认建群", "m3")
        assert result.status == "needs_input" and not groups
    asyncio.run(run())


def test_core_mixed_group_contains_human_and_agent_actors(tmp_path, monkeypatch):
    core = core_fixture(tmp_path, monkeypatch)
    async def run():
        initial = await core.ingest_group_formation_event(event(1, "拉财务负责人建一个复盘群，加入数据分析Agent"))
        draft = initial["analysis"]["groupDraft"]
        assert draft["agentRecommendation"]["recommendations"]
        assert any(p["directoryId"] == "finance" for p in draft["participants"])
        await core.ingest_group_formation_event(event(2, "选择第1个Agent方案"))
        result = await core.ingest_group_formation_event(event(3, "确认建群"))
        final = result["analysis"]["groupDraft"]
        assert final["status"] == "created"
        runtime = core.get_runtime(final["groupKey"])
        assert {p["actor_type"] for p in runtime.group_members} == {"human", "agent"}
    asyncio.run(run())


@pytest.mark.parametrize("text", ["选第一个方案", "就用第一套", "第一套就行", "采用1", "选择第1个Agent方案"])
def test_natural_selection_aliases_are_grounded_in_current_proposals(setup, text):
    service, ctx, _ = setup
    attach(service)
    async def run():
        await step(service, ctx, "拉韩舟建群，加入数据分析Agent", "m1")
        selected = await step(service, ctx, text, "m2")
        assert selected.selected_agent_ids and selected.status == "ready"
    asyncio.run(run())


@pytest.mark.parametrize("text", ["Agent上限改为9", "最多0人", "最多10001个成员"])
def test_invalid_limits_are_explained_not_silently_ignored(setup, text):
    service, ctx, _ = setup
    send(service, ctx)
    result, _ = send(service, ctx, text, "m2")
    assert result.status == "needs_input" and "本次未修改" in result.issues[0]


def test_agent_interpreter_never_receives_human_role_as_an_agent_requirement(setup):
    service, ctx, _ = setup
    ctx = replace(ctx, text="拉财务负责人和韩舟建一个复盘群，加入数据分析Agent")
    edit, _ = service.parse(ctx, None)
    purpose = service.agent_purpose(ctx, None, edit)
    assert "数据分析Agent" in purpose
    assert "财务负责人" not in purpose and "韩舟" not in purpose
