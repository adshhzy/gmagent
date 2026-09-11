"""Name/value isolation contracts from the September 12 group-name audit.

All state transitions use the preceding persisted draft in a temporary SQLite
repository. These are offline parser/state contracts, not LLM accuracy results.
Existing frozen conversation gold and regression baselines remain untouched.
"""
from dataclasses import replace

import pytest

from test_group_formation_participants import setup


SEED = "建一个群去讨论产品发布会，拉上韩舟和何嘉"


def submit(service, context, text, message_id):
    current = replace(context, text=text, message_id=message_id)
    prior = service.repository.load(current)
    edit, complete = service.parse(current, prior)
    assert complete, (text, edit)
    result = service.apply(current, edit)
    persisted = service.repository.load(current, result.id)
    assert persisted.model_dump() == result.model_dump()
    return persisted, edit


def seed(service, context):
    return submit(service, context, SEED, "name-seed")[0]


def non_name_state(draft):
    """Business fields a name-only edit has no authority to alter."""
    fields = (
        "purpose", "references", "participants", "unresolved", "agent_policy",
        "agent_selection_mode", "selected_agent_ids", "agent_recommendation",
        "max_agents", "max_humans", "max_total_members", "target_agents",
        "target_humans", "target_total_members", "pending_requirements",
    )
    data = draft.model_dump()
    return {field: data[field] for field in fields}


@pytest.mark.parametrize("text,expected", [
    ("群名改为发布评审室", "发布评审室"),
    ("群名也改成发布评审室", "发布评审室"),
    ("群名改成发布评审室吧", "发布评审室"),
    ("群名叫发布评审室就行", "发布评审室"),
    ("群名叫「发布评审室」", "发布评审室"),
    ("群名叫‘发布评审室’", "发布评审室"),
    ("群名叫\"发布评审室\"", "发布评审室"),
    ("群名叫「发布评审室吧」", "发布评审室吧"),
])
def test_explicit_rename_and_particles_preserve_other_business_state(setup, text, expected):
    service, context, _ = setup
    before = seed(service, context)
    changed, edit = submit(service, context, text, "rename")
    assert edit.action == "edit"
    assert changed.id == before.id
    assert changed.display_name == expected
    assert changed.name_source == "explicit"
    assert non_name_state(changed) == non_name_state(before)


@pytest.mark.parametrize("separator", ["，", ",", "\n", "；", ";"])
def test_compound_name_purpose_and_member_changes_are_distinct(setup, separator):
    service, context, _ = setup
    before = seed(service, context)
    text = separator.join(["群名改为发布评审室", "用途改成协调新品发布", "拉上杜妍"])
    changed, _ = submit(service, context, text, "compound")
    assert changed.id == before.id
    assert changed.display_name == "发布评审室"
    assert changed.name_source == "explicit"
    assert changed.purpose == "协调新品发布"
    assert {person.directory_id for person in changed.participants} == {"owner", "supply", "finance", "qa"}
    assert changed.agent_policy == before.agent_policy


@pytest.mark.parametrize("name", [
    "Agent创新营", "纯真人实验室", "不要Agent讨论群", "邀请杜妍", "移除韩舟",
    "Agent上限改为1", "最多2人", "加入两个Agent", "取消建群", "继续建群", "确认建群",
])
def test_unquoted_name_value_is_never_a_member_agent_count_or_lifecycle_command(setup, name):
    service, context, groups = setup
    before = seed(service, context)
    changed, edit = submit(service, context, "群名叫" + name, "name-is-data")
    assert edit.action == "edit"
    assert not edit.refresh_agents and not edit.add_references and not edit.remove_references
    assert changed.id == before.id and changed.status == before.status
    assert changed.display_name == name
    assert changed.name_source == "explicit"
    assert non_name_state(changed) == non_name_state(before)
    assert not groups


@pytest.mark.parametrize("name", ["邀请杜妍，加入两个Agent", "假如明天", "取消建群；上限改为1"])
def test_quoted_name_punctuation_and_modality_are_literal_data(setup, name):
    service, context, groups = setup
    before = seed(service, context)
    changed, edit = submit(service, context, f"群名叫「{name}」", "quoted-name-is-data")
    assert edit.action == "edit"
    assert changed.display_name == name
    assert non_name_state(changed) == non_name_state(before)
    assert not groups


@pytest.mark.parametrize("text,expected", [
    ("帮我建一个叫发布会筹备的群", "发布会筹备"),
    ("建一个群，群名叫A组", "A组"),
    ("建一个群,群名叫A组", "A组"),
    ("建一个群\n群名叫A组", "A组"),
])
def test_initial_explicit_name_is_not_an_invented_purpose(setup, text, expected):
    service, context, _ = setup
    changed, _ = submit(service, context, text, "fresh-named-draft")
    assert changed.display_name == expected
    assert changed.name_source == "explicit"
    assert any(question["field"] == "purpose" for question in changed.pending_questions)
    assert changed.agent_policy == "not_requested"


@pytest.mark.parametrize("explicit_name", ["新建协作群", "群", "一个群", "个群", "产品发布室"])
def test_later_purpose_change_keeps_even_an_explicit_default_looking_name(setup, explicit_name):
    service, context, _ = setup
    seed(service, context)
    named, _ = submit(service, context, "群名叫" + explicit_name, "explicit-default-name")
    changed, _ = submit(service, context, "用途改成协调新品发布", "purpose-only")
    assert changed.id == named.id
    assert changed.display_name == explicit_name
    assert changed.name_source == "explicit"
    assert changed.purpose == "协调新品发布"
    assert changed.references == named.references


def test_name_limit_accepts_40_but_clarifies_41_without_truncating_or_partial_edit(setup):
    service, context, _ = setup
    before = seed(service, context)
    accepted, _ = submit(service, context, "群名改为" + "甲" * 40, "name-limit-40")
    assert accepted.display_name == "甲" * 40
    assert accepted.purpose == before.purpose
    rejected, edit = submit(service, context, "群名改为" + "乙" * 41 + "，拉上杜妍", "name-limit-41")
    assert edit.action == "clarify"
    assert rejected.display_name == accepted.display_name
    assert rejected.purpose == accepted.purpose
    assert rejected.references == accepted.references
    assert {person.directory_id for person in rejected.participants} == {person.directory_id for person in accepted.participants}


def test_rename_does_not_drop_an_unresolved_person_from_the_previous_turn(setup):
    service, context, _ = setup
    seed(service, context)
    unresolved, _ = submit(service, context, "拉上林工", "unknown-person")
    renamed, _ = submit(service, context, "群名改为发布评审室吧", "rename-after-unresolved")
    assert renamed.display_name == "发布评审室"
    assert renamed.references == unresolved.references
    assert renamed.unresolved == unresolved.unresolved
    assert renamed.status == "needs_input"


@pytest.mark.parametrize("text", [
    "他说群名叫发布评审室", "如果群名改成发布评审室", "不要把群名改成发布评审室", "群名别改成发布评审室",
])
def test_reported_conditional_or_negated_rename_does_not_take_fastpath_authority(setup, text):
    service, context, _ = setup
    before = seed(service, context)
    current = replace(context, text=text, message_id="non-command-name")
    edit, complete = service.parse(current, before)
    assert not complete or edit.action in {"query", "clarify", "ignore"}
    assert service.repository.load(current).model_dump() == before.model_dump()
