"""Name values are data, not routing actions, quantity anchors or draft addresses."""
from dataclasses import replace

import pytest

from gmagent.group_formation.continuation import (
    _explicit_quantity_targets, _pending_start_focus, route_plan,
)
from gmagent.group_formation.participants import ParticipantEdit
from test_group_formation_participants import setup


def make_draft(service, context, message_id, name, *, purpose="讨论销售复盘", references=None):
    prior = service.repository.load(context)
    return service.apply(
        replace(context, message_id=message_id, text=f"建群，群名叫{name}"),
        ParticipantEdit(action="start", display_name=name, purpose=purpose,
                        add_references=references if references is not None else ["韩舟"]),
        expected_revision=prior.revision if prior else 0,
    )


@pytest.mark.parametrize("name", [
    "另外建一个群", "再建一个Agent群", "新开Agent讨论群",
])
def test_rename_value_cannot_start_another_draft(setup, name):
    service, context, _ = setup
    draft = make_draft(service, context, "original", "销售讨论群")
    plan = route_plan(service, replace(context, message_id="rename", text=f"群名改为{name}"))
    assert plan["kind"] == "strong"
    assert plan["draft"].id == draft.id
    assert len(service.repository.list_drafts(context)) == 1
    assert service.repository.load(context).revision == draft.revision


@pytest.mark.parametrize("name", ["确认建群", "取消建群", "继续建群", "Agent移除何嘉"])
def test_quoted_initial_name_is_not_nonaction_or_lifecycle(setup, name):
    service, context, _ = setup
    request = replace(context, text=f"帮我建一个群，群名叫「{name}」，拉上韩舟，讨论销售复盘")
    plan = route_plan(service, request)
    assert plan and plan["kind"] == "start"
    assert service.repository.list_drafts(context) == []


def test_new_name_is_not_an_address_of_a_different_draft(setup):
    service, context, _ = setup
    first = make_draft(service, context, "first", "销售讨论群")
    second = make_draft(service, context, "second", "产品评审群")
    plan = route_plan(service, replace(context, text="群名改为销售讨论群"))
    assert plan["kind"] == "ambiguity"
    assert {d.id for d in plan["drafts"]} == {first.id, second.id}


def test_real_draft_address_survives_name_value_mask(setup):
    service, context, _ = setup
    first = make_draft(service, context, "first", "销售讨论群")
    make_draft(service, context, "second", "产品评审群")
    plan = route_plan(service, replace(context, text="销售讨论群，群名改为产品评审群"))
    assert plan["kind"] == "strong" and plan["draft"].id == first.id


@pytest.mark.parametrize("text,expected", [
    ("群名改为Agent上限3", []),
    ("群名叫真人目标2", []),
    ("群名叫「Agent上限3」，真人上限改为4", ["human"]),
    ("群名改为真人目标2，Agent上限改为4", ["agent"]),
])
def test_quantity_anchor_excludes_name_value(text, expected):
    assert _explicit_quantity_targets(text) == expected


def test_explicit_generic_literal_remains_an_addressable_name(setup):
    service, context, _ = setup
    first = make_draft(service, context, "first", "新建协作群")
    make_draft(service, context, "second", "产品评审群")
    assert service.repository.load(context, first.id).name_source == "explicit"
    plan = route_plan(service, replace(context, text="新建协作群，拉上何嘉"))
    assert plan["kind"] == "strong" and plan["draft"].id == first.id


def test_explicit_generic_name_is_not_the_unnamed_pending_start(setup):
    service, context, _ = setup
    draft = make_draft(service, context, "explicit-generic", "新建协作群", purpose="", references=[])
    assert draft.name_source == "explicit"
    assert {q["field"] for q in draft.pending_questions} >= {"purpose", "human_members"}
    assert _pending_start_focus([draft], replace(context, text="群用途是销售复盘")) is None


def test_unnamed_pending_start_still_accepts_labelled_answer(setup):
    service, context, _ = setup
    draft = service.apply(replace(context, message_id="unnamed", text="帮我建群"),
                          ParticipantEdit(action="start", purpose=""), expected_revision=0)
    assert _pending_start_focus([draft], replace(context, text="群用途是销售复盘")).id == draft.id


@pytest.mark.parametrize("text", [
    "不要建群，群名叫「确认建群」",
    "他说帮我建一个群，群名叫「Agent上限3」",
    "如果建一个群，群名叫「取消建群」",
])
def test_name_mask_does_not_remove_actual_negation_or_report(setup, text):
    service, context, _ = setup
    assert route_plan(service, replace(context, text=text)) is None
    assert service.repository.list_drafts(context) == []
