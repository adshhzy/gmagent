"""Synthetic contracts: language relations, evidence scope and minimal edits."""
from dataclasses import replace

import pytest

from formation_contract_assertions import assert_no_execution

from test_participant_operation_iteration import compiler, compile_, op
from test_group_formation_participants import setup
from test_participant_name_contracts import seed, submit
from gmagent.group_formation.participant_operations import compile_operations


@pytest.mark.parametrize("text,target,value", [
    ("真人顶多四位", "human", 4),
    ("所有成员加起来不要多于六个", "total", 6),
    ("Agent最多两名", "agent", 2),
    ("Agent不能超过三个", "agent", 3),
])
def test_cap_phrasings_are_not_exact_targets(compiler, text, target, value):
    edit = compile_(compiler, text, [op("count", text, target=target, mode="max", value=value)])
    if target == "agent" and value < compiler[1].target_agents:
        assert edit.action == "clarify" and edit.max_agents is None
        context, draft, resolver = compiler
        allowed = draft.model_copy(update={"target_agents": None})
        edit = compile_((context, allowed, resolver), text, [op("count", text, target=target, mode="max", value=value)])
    assert edit.action == "edit"
    assert getattr(edit, {"agent":"max_agents", "human":"max_humans", "total":"max_total_members"}[target]) == value
    assert getattr(edit, {"agent":"target_agents", "human":"target_humans", "total":"target_total_members"}[target]) is None


@pytest.mark.parametrize("text", ["每套安排两名Agent", "给一些三个Agent的方案", "Agent固定配三位"])
def test_assignment_in_team_size_clause(compiler, text):
    value = 2 if "两" in text else 3
    edit = compile_(compiler, text, [op("count", text, target="agent", mode="exact", value=value)])
    assert edit.action == "edit" and edit.target_agents == value


@pytest.mark.parametrize("text", ["拉两个合适的Agent", "推荐两个Agent", "配两个Agent"])
def test_explicit_assignment_can_normalize_a_model_delta(compiler, text):
    edit = compile_(compiler, text, [op("count", text, target="agent", mode="delta", value=2)])
    assert_no_execution(edit)


@pytest.mark.parametrize("text,evidence", [
    ("说回群里的Agent，减一个就行", "群里的Agent，减一个"),
    ("说回群里的Agent，减一个就行", "减一个"),
    ("Agent上限还是五个，实际数量减一名", "Agent上限还是五个，实际数量减一名"),
])
def test_quantity_topic_does_not_donate_its_cap_or_historical_number(compiler, text, evidence):
    compiler[1].max_agents = 5
    edit = compile_(compiler, text, [op("count", evidence, target="agent", mode="delta", value=-1)])
    assert edit.action == "edit" and edit.target_agents == 2 and edit.max_agents is None


@pytest.mark.parametrize("text", ["群就叫发布对齐小组", "这个群就叫发布对齐小组"])
def test_spoken_name_is_grounded_and_independent(compiler, text):
    edit = compile_(compiler, text, [op("set", text, target="name", value="发布对齐小组")])
    assert edit.action == "edit" and edit.display_name == "发布对齐小组"
    assert edit.purpose is None and edit.agent_policy is None


@pytest.mark.parametrize("text", ["黄挺先不来了，换成何嘉", "黄挺这次先不带了，换成何嘉"])
def test_adjacent_replacement_is_one_grounded_edit(compiler, text):
    edit = compile_(compiler, text, [op("members", text, target="human", mode="replace", value=["黄挺","何嘉"])])
    assert edit.action == "edit" and edit.remove_references == ["huang"] and edit.add_references == ["he"]


def test_preserve_one_person_while_removing_another(compiler):
    text = "查勇保留，黄挺这次先不带了"
    edit = compile_(compiler, text, [op("members", "查勇保留", target="human", mode="keep", value=["查勇"]),
        op("members", "黄挺这次先不带了", target="human", mode="remove", value=["黄挺"])])
    assert_no_execution(edit)


@pytest.mark.parametrize("text", ["机器人一个也不要", "Agent一个都不要"])
def test_policy_exclusion_is_not_a_count_command(compiler, text):
    edit = compile_(compiler, text, [op("set", text, target="agentPolicy", value="forbidden")])
    assert edit.action == "edit" and edit.agent_policy == "forbidden" and not edit.refresh_agents
    assert edit.target_agents is None and edit.max_humans is None


def test_clear_one_kind_preserves_another_limit(compiler):
    compiler[1].max_humans = 4
    text = "只把Agent的人数限制撤掉，真人四位的线照旧"
    edit = compile_(compiler, text, [op("count", "只把Agent的人数限制撤掉", target="agent", mode="clear"),
        op("count", "真人四位的线照旧", target="human", mode="max", value=4)])
    assert edit.action == "edit" and edit.max_agents == 8
    assert edit.max_humans is None and edit.target_humans is None
    assert edit.clear_limits == ["target_agents"]


@pytest.mark.parametrize("text,operation", [
    ("如果拉两个Agent", op("count", "拉两个Agent", target="agent", mode="delta", value=2)),
    ("不要拉两个Agent", op("count", "拉两个Agent", target="agent", mode="delta", value=2)),
    ("再拉两个Agent", op("count", "再拉两个Agent", target="agent", mode="exact", value=2)),
    ("Agent最近很火，减一个", op("count", "Agent最近很火，减一个", target="agent", mode="delta", value=-1)),
    ("真人顶多四位", op("count", "真人顶多四位", target="agent", mode="max", value=4)),
    ("群就叫「拉两个Agent」", op("count", "拉两个Agent", target="agent", mode="delta", value=2)),
    ("别让黄挺不来了，换成何嘉", op("members", "黄挺不来了，换成何嘉", target="human", mode="replace", value=["黄挺","何嘉"])),
    ("真人四位的线照旧", op("count", "真人四位的线照旧", target="human", mode="max", value=5)),
])
def test_new_phrasings_do_not_bypass_authorization(compiler, text, operation):
    before = compiler[1].model_dump()
    edit = compile_(compiler, text, [operation])
    assert edit.action == "clarify"
    assert compiler[1].model_dump() == before
    assert not edit.add_references and not edit.remove_references and not edit.confirm_after_edit


def test_unique_quantity_followup_is_version_bound_and_never_creates(setup):
    service, context, groups = setup
    prior = seed(service, context)
    current = replace(context, text="来两个Agent", message_id="unclear-count")
    edit, mode = compile_operations(dict(route="related", draft=1, ask="count", ops=[]),
        current, [prior], service.resolver)
    pending = service.apply(current, edit, mode, expected_revision=prior.revision)
    assert pending.pending_requirements[0]["repair"] == {"field":"agent_count", "missing":"relation", "value":2}
    assert pending.pending_questions[-1]["requirementId"] == pending.pending_requirements[0]["id"]
    unchanged, _ = submit(service, context, "群名改为发布小组", "rename")
    assert unchanged.pending_requirements and unchanged.target_agents is None
    answer = replace(context, text="总共两个", message_id="answer-count")
    resolved, complete = service.parse(answer, unchanged)
    assert complete and resolved.target_agents == 2
    saved = service.apply(answer, resolved, expected_revision=unchanged.revision)
    assert service.repository.load(answer) == saved and not saved.pending_requirements
    assert saved.display_name == "发布小组" and saved.purpose == prior.purpose and not groups
    stale = unchanged.model_copy(deep=True)
    stale.revision += 1
    from gmagent.group_formation.participant_quantities import answer_operation
    from gmagent.group_formation.participant_operations import _integer
    assert answer_operation(answer, stale, _integer) is None


@pytest.mark.parametrize("text", ["不要来两个Agent", "如果来两个Agent", "他说来两个Agent", "来两个Agent，拉上未知甲"])
def test_quantity_slot_does_not_discard_opaque_or_nonassertive_content(setup, text):
    from gmagent.group_formation.participant_quantities import repair_slot
    from gmagent.group_formation.participant_operations import _integer
    assert repair_slot(text, _integer) is None


@pytest.mark.parametrize("separator", ["，", ",", "\n"])
def test_fastpath_caps_keep_current_clause_subject(setup, separator):
    service, context, _ = setup
    prior = seed(service, context)
    text = "真人最多四位" + separator + "总成员最多六位"
    edit, complete = service.parse(replace(context, text=text), prior)
    assert complete and edit.max_humans == 4 and edit.max_total_members == 6
    assert edit.target_humans is None and edit.target_total_members is None


def test_per_team_assignment_and_proposal_count_are_distinct(compiler):
    text = "每套两个Agent，来三套方案"
    edit = compile_(compiler, text, [op("count", "每套两个Agent", target="agent", mode="exact", value=2),
        op("recommend", "来三套方案", mode="first", value=3)])
    assert edit.action == "edit" and edit.target_agents == 2 and edit.max_recommendations == 3


def test_adjacent_withdrawal_does_not_negate_replacement(compiler):
    text = "黄挺不用拉了，换成何嘉"
    edit = compile_(compiler, text, [op("members", text, target="human", mode="replace", value=["黄挺", "何嘉"])])
    assert edit.action == "edit" and edit.remove_references == ["huang"] and edit.add_references == ["he"]


@pytest.mark.parametrize("protect", ["查勇先留着", "别把查勇划掉"])
def test_spoken_protection_is_not_keep_only(compiler, protect):
    text = protect + "，黄挺这轮不用进来了"
    edit = compile_(compiler, text, [op("members", protect, target="human", mode="keep", value=["查勇"]),
        op("members", "黄挺这轮不用进来了", target="human", mode="remove", value=["黄挺"])])
    assert_no_execution(edit)


def test_explicit_self_add_binds_only_authenticated_requester(compiler):
    text = "拉上何嘉，再算我一个"
    edit = compile_(compiler, text, [op("members", text, target="human", mode="add", value=["何嘉", "梁清"])])
    assert edit.action == "edit" and edit.add_references == ["he", "owner"]
    bad = compile_(compiler, "再算我一个", [op("members", "再算我一个", target="human", mode="add", value=["查勇"])])
    assert bad.action == "clarify"


@pytest.mark.parametrize("text", ["现在目标几名、最多几名，给我说清楚就行", "目前都有哪几个人", "现在名单里是哪位何嘉"])
def test_spoken_status_query_never_records_pending_mutation(setup, text):
    service, context, _ = setup
    prior = seed(service, context)
    current = replace(context, text=text, message_id="spoken-query")
    edit, complete = service.parse(current, prior)
    assert complete and edit.action == "query" and edit.query_kind == "status"
    saved = service.apply(current, edit, expected_revision=prior.revision)
    assert service.repository.load(current).model_dump() == prior.model_dump()
    from gmagent.group_formation.participant_pending import pending_requirement
    from gmagent.group_formation.participants import ParticipantEdit
    assert pending_requirement(current, ParticipantEdit(action="clarify", semantic_metrics={"rejectionCode":"count"})) is None


@pytest.mark.parametrize("text", ["目前都有哪几个人，再加一个Agent", "别把查勇划掉，黄挺不用进来了，再换成何嘉", "每套两个Agent，如果来三套方案"])
def test_whole_query_shortcut_does_not_swallow_amendments(setup, text):
    service, context, _ = setup
    prior = seed(service, context)
    edit, complete = service.parse(replace(context, text=text), prior)
    assert not (complete and edit.action == "query")


def _pending_count(service, context, prior, text="来两个Agent", message="uncertain-count"):
    current = replace(context, text=text, message_id=message)
    edit, mode = compile_operations(dict(route="ambiguous", draft=1, ask="count", ops=[]),
        current, [prior], service.resolver)
    return service.apply(current, edit, mode, expected_revision=prior.revision)


def test_cap_does_not_answer_target_question_and_card_edit_does_not_clear_it(setup):
    from gmagent.group_formation.member_editor import update_members
    service, context, groups = setup
    prior = _pending_count(service, context, seed(service, context))
    identifier = prior.pending_requirements[0]["id"]
    capped, _ = submit(service, context, "Agent上限改为4", "cap")
    assert capped.pending_requirements[0]["id"] == identifier and capped.target_agents is None
    current = replace(context, message_id="card-during-question")
    card = update_members(service, current, dict(draftId=capped.id, operationId=current.message_id,
        expectedRevision=capped.revision, add=[{"kind":"human", "id":"qa"}]))
    assert card.pending_requirements[0]["id"] == identifier
    answer = replace(context, text="总共两个", message_id="count-after-card")
    edit, complete = service.parse(answer, card)
    assert complete and edit.target_agents == 2
    saved = service.apply(answer, edit, expected_revision=card.revision)
    assert saved.max_agents == 4 and not saved.pending_requirements and not groups
    assert {p.directory_id for p in saved.participants} >= {"owner", "qa"}
    assert service.apply(answer, edit, expected_revision=card.revision) == saved
    with pytest.raises(ValueError, match="revision_conflict"):
        service.apply(replace(answer, message_id="stale-answer"), edit, expected_revision=card.revision)


def test_multiple_number_slots_do_not_guess_which_requirement_was_answered(setup):
    from gmagent.group_formation.participant_quantities import answer_operation, quantity_questions
    from gmagent.group_formation.participant_operations import _integer
    service, context, _ = setup
    prior = _pending_count(service, context, seed(service, context))
    prior = _pending_count(service, context, prior, "来三个Agent", "uncertain-other")
    assert len(prior.pending_requirements) == 2
    assert quantity_questions(prior) == []
    assert answer_operation(replace(context, text="总共两个"), prior, _integer) is None


def test_count_answer_preserves_other_name_requirement(setup):
    service, context, groups = setup
    prior = _pending_count(service, context, seed(service, context))
    named, _ = submit(service, context, "群名叫" + "甲" * 41, "bad-title-after-count")
    assert len(named.pending_requirements) == 2
    answer = replace(context, text="总共两个", message_id="resolve-only-count")
    edit, complete = service.parse(answer, named)
    assert complete and edit.target_agents == 2
    saved = service.apply(answer, edit, expected_revision=named.revision)
    assert len(saved.pending_requirements) == 1 and saved.pending_requirements[0]["reason"] == "name"
    assert not groups


@pytest.mark.parametrize("number,ok", [(3, True), (4, False)])
def test_numeric_keep_must_match_trusted_count(compiler, number, ok):
    text = f"真人保持{number}位，Agent要两个"
    edit = compile_(compiler, text, [op("count", f"真人保持{number}位", target="human", mode="keep"),
        op("count", "Agent要两个", target="agent", mode="exact", value=2)])
    assert edit.action == ("edit" if ok else "clarify")
    assert edit.target_humans is None


def test_original_humans_keep_plus_add_is_not_keep_only(compiler):
    text = "原有真人都留着，把何嘉也放进名单"
    edit = compile_(compiler, text, [op("members", "原有真人都留着", target="human", mode="keep"),
        op("members", "把何嘉也放进名单", target="human", mode="add", value=["何嘉"])])
    assert edit.action == "edit" and edit.add_references == ["he"] and not edit.remove_references


def test_explicit_unchanged_purpose_is_readonly_not_unrelated(setup):
    service, context, _ = setup
    prior = seed(service, context)
    for text in [f"用途还是{prior.purpose}，不用换", f"用途保持{prior.purpose}不变"]:
        edit, complete = service.parse(replace(context, text=text), prior)
        assert complete and edit.action == "query" and edit.purpose is None
    edit, complete = service.parse(replace(context, text=f"用途还是{prior.purpose}，不用换，拉上杜妍"), prior)
    assert not (complete and edit.action == "query")


def test_null_recommend_extra_on_explicit_team_count_is_redundant(compiler):
    text = "给一些三个Agent的方案"
    edit = compile_(compiler, text, [op("count", text, target="agent", mode="exact", value=3),
        op("recommend", text, mode="first")])
    assert_no_execution(edit)


def test_quantity_answer_is_captured_by_host_without_second_llm(tmp_path, monkeypatch):
    import asyncio
    from unittest.mock import patch
    from test_participant_member_editor import setup as setup_core
    from test_group_formation_participants_core import event
    from gmagent.group_formation.continuation import route_plan
    core, context, prior = setup_core(tmp_path, monkeypatch)
    service = core.participant_formation_service
    pending = _pending_count(service, context, prior)
    answer = event(80, "总共两个")
    runtime = core.get_runtime(context.origin_group_key)
    current = core._scenario_dispatch_context(runtime, answer)
    assert route_plan(service, current)["kind"] == "strong"
    calls_before = service.continuation_metrics["llmCalls"]
    with patch("gmagent.group_formation.participants.run_structured_skill", side_effect=AssertionError("no weak semantic call")):
        result = asyncio.run(core.ingest_group_formation_event(answer))
    saved = service.repository.load(current)
    assert result["handled"] and saved.target_agents == 2 and not saved.pending_requirements
    assert saved.id == pending.id and saved.status != "created"
    assert result["analysis"]["groupDraft"] == saved.model_dump(by_alias=True)
    assert service.continuation_metrics["llmCalls"] == calls_before


def test_quantity_answer_fast_routing_does_not_wake_other_scope_or_expired_draft(setup, monkeypatch):
    from gmagent.group_formation.continuation import route_plan
    service, context, _ = setup
    prior = _pending_count(service, context, seed(service, context))
    current = replace(context, text="总共两个", message_id="quantity-scope")
    assert route_plan(service, replace(current, origin_group_key="other")) is None
    assert route_plan(service, replace(current, requester_id="other")) is None
    monkeypatch.setattr("gmagent.group_formation.continuation.time.time", lambda: prior.last_related_at + 181)
    assert route_plan(service, current) is None
