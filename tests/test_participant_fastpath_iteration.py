"""Fast-path completeness and lifecycle routing regression contracts."""
from dataclasses import replace

import pytest

from gmagent.group_formation.continuation import route_plan
from test_group_formation_participants import setup, send


@pytest.mark.parametrize("text", [
    "拉两个Agent", "增加一个Agent", "Agent最多放四个吧", "Agent就配两个",
    "给我两套Agent方案就够了，每套还是两个Agent", "给三个方案",
    "用途改成智能驾驶方案评审，给我重新推荐Agent",
    "用途还是销售复盘，不用换", "不要删韩舟，去掉何嘉就行",
    "把他去掉吧", "群名单", "群名和名单都不要改", "群名不能改",
])
def test_incomplete_or_scoped_language_reaches_semantic_parser(setup, text):
    service, context, _ = setup
    draft, _ = send(service, context)
    edit, complete = service.parse(replace(context, text=text), draft)
    assert not complete
    if text == "群名单":
        assert edit.display_name is None


@pytest.mark.parametrize("text,reference", [("还要拉上林工", "林工"), ("拉上林工吧", "林工"),
                                         ("去掉何嘉就行", "何嘉")])
def test_literal_unknown_names_and_simple_particles_remain_exact(setup, text, reference):
    service, context, groups = setup
    draft, _ = send(service, context)
    edit, complete = service.parse(replace(context, text=text), draft)
    assert complete
    refs = edit.remove_references if text.startswith("去掉") else edit.add_references
    assert refs == [reference]
    if reference == "林工":
        plan = route_plan(service, replace(context, text=text))
        assert plan["kind"] == "strong" and plan["draft"].id == draft.id
        changed = service.apply(replace(context, text=text, message_id="unknown"), edit)
        assert "林工" in changed.references
        assert any(item["reference"] == "林工" for item in changed.unresolved)
        blocked = service.apply(replace(context, text="确认建群", message_id="confirm"),
                                service.parse(replace(context, text="确认建群"), changed)[0])
        assert blocked.status != "created" and not groups


@pytest.mark.parametrize("text", ["建群这事先放一放吧", "建群先放一放，我去开个会"])
def test_lifecycle_is_continuation_not_competing_new_request(setup, text):
    service, context, _ = setup
    draft, _ = send(service, context)
    plan = route_plan(service, replace(context, text=text))
    assert plan["kind"] == "strong" and plan["draft"].id == draft.id
    edit, complete = service.parse(replace(context, text=text), draft)
    if "，" in text:
        assert not complete
    else:
        assert complete and edit.action == "pause"


def test_lifecycle_does_not_choose_between_two_unaddressed_drafts(setup):
    service, context, _ = setup
    send(service, context)
    send(service, context, "另外建一个项目协调群", "second")
    assert route_plan(service, replace(context, text="建群这事先放一放吧"))["kind"] == "ambiguity"


@pytest.mark.parametrize("text", ["Agent上限改为3", "人数上限改为2人", "群名：发布评审"])
def test_complete_simple_fields_stay_on_zero_llm_path(setup, text):
    service, context, _ = setup
    draft, _ = send(service, context)
    assert service.parse(replace(context, text=text), draft)[1]


def test_rename_connector_is_not_part_of_name(setup):
    service, context, _ = setup
    draft, _ = send(service, context)
    edit, complete = service.parse(replace(context, text="群名也改成驾驶评审室"), draft)
    assert complete and edit.display_name == "驾驶评审室"


def test_initial_group_quantifier_is_not_a_member_count(setup):
    service, context, _ = setup
    edit, complete = service.parse(replace(context, text="建一个LLM辅助智能驾驶讨论群"), None)
    assert complete and edit.action == "start"
    assert edit.display_name == "LLM辅助智能驾驶讨论群" and edit.agent_policy is None


def test_paused_roster_question_is_addressable_without_resuming_or_writing(setup):
    service, context, _ = setup
    draft, _ = send(service, context)
    paused, _ = send(service, context, "暂停建群", "paused")
    plan = route_plan(service, replace(context, text="现在名单里有哪些人？"))
    assert plan["kind"] == "strong" and plan["draft"].id == draft.id
    assert service.repository.load(context).model_dump() == paused.model_dump()
