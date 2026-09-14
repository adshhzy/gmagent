"""Equivalent model proposals must preserve source authority and prior state."""
import asyncio
import json
from dataclasses import replace

import pytest

from formation_contract_assertions import assert_no_execution

from test_participant_operation_iteration import compiler, compile_, op
from test_group_formation_participants import setup
from test_participant_name_contracts import seed, submit


@pytest.mark.parametrize("text", ["拉两个合适的Agent", "拉两个Agent", "安排两个Agent", "给群安排两个合适的Agent"])
@pytest.mark.parametrize("policy_first", [True, False])
def test_explicit_assignment_with_policy_matches_count_only(compiler, text, policy_first):
    count = op("count", text, target="agent", mode="exact", value=2)
    policy = op("set", text, target="agentPolicy", value="requested")
    reference = compile_(compiler, text, [count])
    actual = compile_(compiler, text, [policy, count] if policy_first else [count, policy])
    assert reference.action == actual.action == "edit"
    for field in ("target_agents", "max_agents", "agent_policy", "refresh_agents", "target_humans", "display_name", "purpose"):
        assert getattr(actual, field) == getattr(reference, field), field
    assert actual.target_agents == 2 and actual.refresh_agents


@pytest.mark.parametrize("text,evidence", [
    ("不要拉两个合适的Agent", "拉两个合适的Agent"),
    ("如果拉两个合适的Agent", "拉两个合适的Agent"),
    ("他说拉两个合适的Agent", "拉两个合适的Agent"),
    ("等评审通过后再拉两个合适的Agent", "拉两个合适的Agent"),
    ("群名叫「拉两个合适的Agent」", "拉两个合适的Agent"),
    ("拉两个真人，Agent最近很火", "拉两个真人，Agent最近很火"),
    ("安排两个真人，Agent最近很火", "安排两个真人，Agent最近很火"),
    ("拉两个真人参加Agent技术培训", "拉两个真人参加Agent技术培训"),
    ("Agent上限改成两个", "Agent上限改成两个"),
    ("拉两个合适的Agent需要多少预算", "拉两个合适的Agent需要多少预算"),
])
def test_inclusion_requires_a_current_direct_agent_request(compiler, text, evidence):
    before = compiler[1].model_dump()
    edit = compile_(compiler, text, [op("set", evidence, target="agentPolicy", value="requested")])
    assert edit.action == "clarify" and edit.agent_policy is None and not edit.refresh_agents
    assert compiler[1].model_dump() == before


@pytest.mark.parametrize("mode,number,field,expected", [("delta", 1, "target_agents", 4), ("max", 2, "max_agents", 2)])
def test_assignment_fix_does_not_conflate_increment_or_cap(compiler, mode, number, field, expected):
    text = "再增加一个Agent" if mode == "delta" else "Agent上限改成两个"
    edit = compile_(compiler, text, [op("count", text, target="agent", mode=mode, value=number)])
    assert edit.action == "clarify" and getattr(edit, field) is None
    context, draft, resolver = compiler
    # Independent legal fixtures for delta and ceiling; never reset a replay turn.
    allowed = draft.model_copy(update={"max_agents": 8} if mode == "delta" else {"target_agents": None})
    edit = compile_((context, allowed, resolver), text, [op("count", text, target="agent", mode=mode, value=number)])
    assert edit.action == "edit" and getattr(edit, field) == expected
    assert edit.target_agents is None if mode == "max" else edit.max_agents is None


def test_valid_policy_cannot_hide_an_ungrounded_sibling(compiler):
    text = "拉两个合适的Agent"
    edit = compile_(compiler, text, [op("set", text, target="agentPolicy", value="requested"),
        op("count", text, target="agent", mode="exact", value=3)])
    assert edit.action == "clarify" and edit.target_agents is None and edit.agent_policy is None


@pytest.mark.parametrize("protect", ["名单先留着", "名单暂时不动", "成员名单保持不变", "真人名单先别动"])
@pytest.mark.parametrize("control_first", [True, False])
def test_roster_protection_does_not_erase_an_explicit_pause(compiler, protect, control_first):
    text = protect + "，暂时别建群，我还要核对"
    pause = op("control", "暂时别建群", mode="pause")
    query = op("query", protect, mode="status")
    edit = compile_(compiler, text, [pause, query] if control_first else [query, pause])
    assert_no_execution(edit)


@pytest.mark.parametrize("text", ["看看名单，暂时别建群", "看看当前方案，先不确认建群"])
def test_actual_review_remains_a_query_not_a_pause(compiler, text):
    query, defer = text.split("，")
    edit = compile_(compiler, text, [op("query", query, mode="status"), op("control", defer, mode="pause")])
    assert_no_execution(edit)


@pytest.mark.parametrize("text", ["如果名单先留着，暂时别建群", "他说名单先留着，暂时别建群",
    "名单先留着，不要暂停建群", "群名叫「名单先留着」，暂时别建群"])
def test_protection_normalization_does_not_supply_control_authority(compiler, text):
    edit = compile_(compiler, text, [op("query", "名单先留着", mode="status"),
        op("control", "暂时别建群" if "暂时别建群" in text else "暂停建群", mode="pause")])
    assert edit.action == "clarify" and not edit.confirm_after_edit


def test_preserving_roster_cannot_silently_remove_a_person(compiler):
    text = "名单先留着，去掉黄挺"
    edit = compile_(compiler, text, [op("query", "名单先留着", mode="status"),
        op("members", "去掉黄挺", target="human", mode="remove", value=["黄挺"])])
    assert edit.action == "clarify" and not edit.remove_references


def test_actual_interpreter_assignment_increment_and_name_use_saved_state(setup, monkeypatch):
    service, context, groups = setup
    prior = seed(service, context)
    for index, (text, operations, expected) in enumerate([
        ("拉两个合适的Agent", [op("set", "拉两个合适的Agent", target="agentPolicy", value="requested"),
            op("count", "拉两个合适的Agent", target="agent", mode="exact", value=2)], 2),
        ("再增加一个Agent", [op("count", "再增加一个Agent", target="agent", mode="delta", value=1)], 3),
    ]):
        original = dict(route="related", draft=1, ask=None, ops=operations)
        async def model(*args, **kwargs):
            return kwargs["parse_output"](json.dumps(original, ensure_ascii=False)), {}
        monkeypatch.setattr("gmagent.group_formation.participants.run_structured_skill", model)
        current = replace(context, text=text, message_id=f"policy-chain-{index}")
        edit, mode = asyncio.run(service.interpret(current, prior, route_candidates=[prior]))
        assert edit.action == "edit" and edit.semantic_metrics["proposedOperations"] == operations
        saved = service.apply(current, edit, mode, expected_revision=prior.revision, draft_id=prior.id)
        assert service.repository.load(current) == saved and saved.target_agents == expected
        assert saved.purpose == prior.purpose and saved.display_name == prior.display_name and not groups
        assert saved.participants == prior.participants and saved.max_agents == prior.max_agents
        assert service.apply(current, edit, mode, expected_revision=prior.revision, draft_id=prior.id) == saved
        prior = saved
    renamed, _ = submit(service, context, "群名改为发布评审组", "policy-chain-rename")
    assert renamed.target_agents == 3 and renamed.purpose == prior.purpose and not groups


def test_protect_pause_read_resume_persisted_trajectory(setup, monkeypatch):
    service, context, groups = setup
    prior = seed(service, context)
    operations = [op("control", "暂时别建群", mode="pause"), op("members", "名单先留着", target="human", mode="keep")]
    async def model(*args, **kwargs):
        return kwargs["parse_output"](json.dumps(dict(route="related", draft=1, ask=None, ops=operations), ensure_ascii=False)), {}
    monkeypatch.setattr("gmagent.group_formation.participants.run_structured_skill", model)
    current = replace(context, text="名单先留着，暂时别建群，我还要核对", message_id="protect-pause")
    edit, mode = asyncio.run(service.interpret(current, prior, route_candidates=[prior]))
    assert edit.action == "pause"
    paused = service.apply(current, edit, mode, expected_revision=prior.revision)
    assert service.repository.load(current) == paused and paused.dialogue_state == "paused"
    assert paused.revision == prior.revision + 1 and paused.participants == prior.participants
    review = replace(context, text="看看名单", message_id="protect-query")
    query, complete = service.parse(review, paused)
    assert complete and query.action == "query"
    queried = service.apply(review, query)
    assert service.repository.load(context) == paused and queried.dialogue_state == "paused"
    resumed, _ = submit(service, context, "核对好了，回到建群流程", "protect-resume")
    assert resumed.dialogue_state == "active" and resumed.participants == prior.participants and not groups


@pytest.mark.parametrize("mode,text,evidence", [
    ("pause", "不要暂停建群", "暂停建群"), ("pause", "名单先留着，别暂停建群", "暂停建群"),
    ("resume", "暂时不要恢复建群流程", "恢复建群流程"), ("resume", "名单先留着，不用回到建群流程", "回到建群流程"),
])
def test_short_control_evidence_cannot_discard_its_negation(compiler, mode, text, evidence):
    edit = compile_(compiler, text, [op("control", evidence, mode=mode)])
    assert edit.action == "clarify" and not edit.confirm_after_edit


@pytest.mark.parametrize("target", ["human", "agent", "total"])
@pytest.mark.parametrize("protect", ["名单暂时不动", "成员名单保持不变"])
def test_explicit_roster_protection_is_also_valid_as_null_count_keep(compiler, target, protect):
    text = protect + "，暂时别建群，我还要核对"
    edit = compile_(compiler, text, [op("count", protect, target=target, mode="keep"),
        op("control", "暂时别建群", mode="pause")])
    assert_no_execution(edit)


def test_broad_protection_evidence_must_account_for_every_clause(compiler):
    text = "名单暂时不动，暂时别建群，我还要核对"
    edit = compile_(compiler, text, [op("query", text, mode="status"), op("control", "暂时别建群", mode="pause")])
    assert_no_execution(edit)


@pytest.mark.parametrize("text,operations", [
    ("名单先留着，拉两个Agent", [op("query", "名单先留着", mode="status"), op("count", "拉两个Agent", target="agent", mode="exact", value=2)]),
    ("拉两个Agent，名单先留着", [op("count", "拉两个Agent", target="agent", mode="exact", value=2), op("query", "名单先留着", mode="status")]),
    ("不需要Agent，名单先留着", [op("set", "不需要Agent", target="agentPolicy", value="forbidden"), op("query", "名单先留着", mode="status")]),
    ("名单先留着，暂时别建群", [op("count", "名单先留着", target="human", mode="keep", value=3), op("control", "暂时别建群", mode="pause")]),
    ("真人名单先别动，暂时别建群", [op("count", "真人名单先别动", target="agent", mode="keep"), op("control", "暂时别建群", mode="pause")]),
    ("名单先留着，暂时别建群，再拉何嘉", [op("query", "名单先留着，暂时别建群，再拉何嘉", mode="status"), op("control", "暂时别建群", mode="pause")]),
])
def test_protection_repair_is_not_permission_to_change_roster_or_drop_tail(compiler, text, operations):
    edit = compile_(compiler, text, operations)
    assert edit.action == "clarify" and edit.target_agents is None and not edit.add_references
