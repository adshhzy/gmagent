from __future__ import annotations

from gmagent.group_member_policy import (
    explicitly_addressed_agents,
    explicitly_addressed_humans,
    resolve_agent_reference,
    resolve_human_reference,
)
from gmagent.action_protocol.helpers import has_decision_authority


def test_human_reference_resolves_unique_directory_suffix() -> None:
    members = [
        {"name": "增长-杨", "actor_type": "human"},
        {"name": "分析-袁", "actor_type": "human"},
    ]

    assert resolve_human_reference(members, "袁") == "分析-袁"


def test_directory_suffix_fails_closed_when_ambiguous() -> None:
    members = [
        {"name": "分析一组-小王", "actor_type": "human"},
        {"name": "分析二组-小王", "actor_type": "human"},
    ]

    assert resolve_human_reference(members, "小王") is None


def test_explicit_directory_alias_is_supported() -> None:
    members = [
        {
            "name": "退款处置统筹助手",
            "actor_type": "agent",
            "aliases": ["退款助手"],
        }
    ]

    assert resolve_agent_reference(members, "退款助手") == "退款处置统筹助手"


def test_human_only_directory_rejects_invented_legacy_agent() -> None:
    members = [{"name": "分析-袁", "actor_type": "human"}]

    assert resolve_agent_reference(members, "analyst-funnel-agent") is None


def test_absent_legacy_directory_keeps_agent_suffix_compatibility() -> None:
    assert resolve_agent_reference([], "legacy-report-agent") == (
        "legacy-report-agent"
    )


def test_directory_prefix_is_not_treated_as_person_alias() -> None:
    members = [{"name": "业务负责人-许总", "actor_type": "human"}]

    assert resolve_human_reference(members, "业务负责人") is None


def test_human_addressee_requires_at_or_trusted_im_mention() -> None:
    members = [{"id": "u1", "name": "产品-小王", "actorType": "human"}]

    assert explicitly_addressed_humans(
        members, "产品-小王负责数据"
    ) == ()
    assert explicitly_addressed_humans(
        members, "@产品-小王 你看一下"
    ) == ("产品-小王",)
    assert explicitly_addressed_humans(
        members, "你看一下", mentions=["u1"]
    ) == ("产品-小王",)


def test_agent_addressee_accepts_trusted_im_mention_metadata() -> None:
    members = [{"id": "a1", "name": "报告助手", "actorType": "agent"}]

    assert explicitly_addressed_agents(
        members, "请处理一下", mentions=["a1"]
    ) == ("报告助手",)


def test_agent_name_in_assignment_is_not_an_explicit_im_addressee() -> None:
    members = [{"id": "a1", "name": "报告助手", "actorType": "agent"}]

    assert explicitly_addressed_agents(
        members, "第一阶段由报告助手整理材料"
    ) == ()
    assert explicitly_addressed_agents(
        members, "@报告助手 请开始整理材料"
    ) == ("报告助手",)


def test_requester_role_has_task_formation_authority_but_intern_does_not() -> None:
    assert has_decision_authority({"name": "需求方", "role": "requester"})
    assert not has_decision_authority({"name": "实习生", "role": "intern"})
