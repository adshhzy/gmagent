"""Fresh-name regressions use synthetic requests and a temporary persisted draft."""
import pytest

from test_group_formation_participants import setup, send
from gmagent.group_formation.participant_names import suggested_name


@pytest.mark.parametrize("prefix", ["帮我建一个群", "建个群", "创建一个群", "组建一个群"])
def test_group_word_inside_purpose_is_not_an_explicit_name(setup, prefix):
    service, context, _ = setup
    text = prefix + "讨论一句话建群的时延问题"
    saved, _ = send(service, context, text)
    assert saved.purpose == "讨论一句话建群的时延问题"
    assert saved.name_source == "suggested"
    assert saved.display_name == "一句话建群的时延问题群"
    assert service.repository.load(context).model_dump() == saved.model_dump()
    renamed, _ = send(service, context, "群名叫技术排障组", "explicit-name")
    changed, _ = send(service, context, "用途改成讨论接口延迟", "new-purpose")
    assert changed.display_name == renamed.display_name == "技术排障组"
    assert changed.name_source == "explicit"


@pytest.mark.parametrize("text,name", [
    ("建一个接口排障群", "接口排障群"),
    ("帮我创建一个性能分析群", "性能分析群"),
    ("建一个群，群名叫群讨论一句话建群", "群讨论一句话建群"),
])
def test_real_initial_name_remains_explicit(setup, text, name):
    service, context, _ = setup
    saved, _ = send(service, context, text)
    assert saved.display_name == name and saved.name_source == "explicit"


@pytest.mark.parametrize("purpose,expected", [
    ("讨论一句话建群的时延问题", "一句话建群的时延问题群"),
    ("讨论创建协作群的安全流程", "创建协作群的安全流程群"),
    ("建一个群去讨论接口延迟", "接口延迟群"),
])
def test_suggestion_only_strips_a_leading_request_frame(purpose, expected):
    assert suggested_name(purpose) == expected


def test_initial_purpose_plus_members_keeps_name_boundary(setup):
    service, context, _ = setup
    saved, _ = send(service, context, "建一个群讨论一句话建群的时延问题，拉上韩舟")
    assert saved.purpose == "讨论一句话建群的时延问题"
    assert saved.display_name == "一句话建群的时延问题群"
    assert saved.name_source == "suggested"
    assert {p.directory_id for p in saved.participants} == {"owner", "supply"}
