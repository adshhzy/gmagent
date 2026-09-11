"""Suggestion fallbacks never swallow a second operation or another object."""
from dataclasses import replace
import pytest
from test_group_formation_participants import setup, send
from gmagent.group_formation.participant_names import field_value_authorized, name_suggestion_requested


@pytest.mark.parametrize("text", ["帮我起个群名", "这个群名太普通了，帮我起一个贴合发布会主题的名字"])
def test_local_suggestion_uses_purpose_without_llm(setup, text):
    service, ctx, _ = setup
    draft, _ = send(service, ctx, "建一个群用来讨论产品发布会规划")
    edit, complete = service.parse(replace(ctx, text=text), draft)
    assert complete and edit.name_source == "suggested" and "发布" in edit.display_name
    assert edit.purpose is None and not edit.add_references and not edit.refresh_agents


@pytest.mark.parametrize("text", ["帮我起个群名，把人选换成韩舟", "帮我起个群名，保密级别设成高", "帮我起个群名，再加何嘉"])
def test_suggestion_does_not_swallow_compound_requests(setup, text):
    service, ctx, _ = setup
    draft, _ = send(service, ctx, "建一个群用来讨论发布会")
    _, complete = service.parse(replace(ctx, text=text), draft)
    assert not complete


def test_missing_purpose_is_not_inferred_from_explicit_name(setup):
    service, ctx, _ = setup
    draft, _ = send(service, ctx, "建一个群，群名叫发布会筹备组")
    edit, complete = service.parse(replace(ctx, text="帮我起个群名"), draft)
    assert complete and edit.action == "clarify" and edit.display_name is None


@pytest.mark.parametrize("text", ["帮我给新产品起个名字", "请给孩子取个名字", "不要给群起名字"])
def test_non_group_or_negated_naming_is_not_authority(text):
    assert not name_suggestion_requested(text)


def test_negative_business_purpose_is_data_not_a_negated_edit():
    text = "用途改为讨论不要随意泄密的管理要求"
    assert field_value_authorized(text, text, "purpose", "讨论不要随意泄密的管理要求")
