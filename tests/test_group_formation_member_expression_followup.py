"""Live-demo follow-up: literal Agent bounds and member-sized solution requests."""
from types import SimpleNamespace

import pytest

from gmagent.group_formation.feedback import (
    explicit_member_count_operations,
    feedback_has_complete_rule_coverage,
    parse_feedback_patch,
)
from gmagent.group_formation.protocol import ScalarChange, evaluate_change_authorization
from gmagent.group_formation.schema import GroupBrief


@pytest.fixture
def current():
    return SimpleNamespace(
        brief=GroupBrief(goal="销售复盘", constraints={"minAgents": 1, "maxAgents": 4}),
        recommendations=[],
    )


def _authorized(source, field, value, evidence=None):
    return evaluate_change_authorization(
        ScalarChange(kind="scalar", field=field, op="set", value=value,
                     evidence=evidence or source), source,
    ).allowed


@pytest.mark.parametrize("source,field,value", [
    ("现在把Agent上限改为2个", "constraints.maxAgents", 2),
    ("请把 Agent 的上限调整为 ２ 个", "constraints.maxAgents", 2),
    ("智能体上限设为三", "constraints.maxAgents", 3),
    ("成员上限降低到两位", "constraints.maxAgents", 2),
    ("助手上限放宽至4位", "constraints.maxAgents", 4),
    ("机器人下限设为2个", "constraints.minAgents", 2),
    ("Agent 下限改到一位", "constraints.minAgents", 1),
])
def test_bare_member_subject_has_one_explicit_bound(source, field, value, current):
    operations = explicit_member_count_operations(source)
    assert {(item.path, item.value) for item in operations} == {(field, value)}
    patch = parse_feedback_patch(source, current=current, recommendation_revision=1)
    assert {(item.path, item.value) for item in patch.operations} == {(field, value)}
    assert not patch.ambiguous_references
    assert feedback_has_complete_rule_coverage(source, current=current, recommendation_revision=1)
    assert _authorized(source, field, value)
    opposite = "constraints.minAgents" if field.endswith("maxAgents") else "constraints.maxAgents"
    assert not _authorized(source, opposite, value)


@pytest.mark.parametrize("source,value", [
    ("给我一个4个成员的方案", 4),
    ("给我一个四个成员的方案。", 4),
    ("请推荐一个 4 位 Agent 的方案", 4),
    ("提供一套四人方案", 4),
    ("我想要一个由4名智能体组成的团队", 4),
    ("来一个恰好两位助手的小组", 2),
    ("给我一个 ４ 个成员的组合", 4),
])
def test_member_modified_solution_request_sets_exact_headcount(source, value, current):
    expected = {("constraints.minAgents", value), ("constraints.maxAgents", value)}
    assert {(item.path, item.value) for item in explicit_member_count_operations(source)} == expected
    patch = parse_feedback_patch(source, current=current, recommendation_revision=1)
    assert {(item.path, item.value) for item in patch.operations} == expected
    assert not patch.ambiguous_references
    assert feedback_has_complete_rule_coverage(source, current=current, recommendation_revision=1)
    for field in ("constraints.minAgents", "constraints.maxAgents"):
        assert _authorized(source, field, value)
        assert not _authorized(source, field, 1)
    assert not _authorized(source, "maxRecommendations", value)
    assert not _authorized(source, "maxRecommendations", 1)


@pytest.mark.parametrize("source", [
    "不要给我一个4个成员的方案", "别推荐一个4个成员的方案",
    "我不需要一个4个成员的方案", "我没有要求给我一个4个成员的方案",
    "不是要一个4个成员的方案", "如果给我一个4个成员的方案会怎么样",
    "假设给我一个4个成员的方案", "给我一个4个成员的方案可以吗？",
    "经理说给我一个4个成员的方案", "仅作引用：给我一个4个成员的方案",
    "给我一个4个成员的方案，等我确认后再执行",
])
def test_member_request_does_not_bypass_source_authorization(source, current):
    for field in ("constraints.minAgents", "constraints.maxAgents"):
        assert not _authorized(source, field, 4)
    assert not feedback_has_complete_rule_coverage(source, current=current, recommendation_revision=1)


@pytest.mark.parametrize("source", [
    "不要把Agent上限改为2个", "Agent上限不需要改为2个",
    "如果把Agent上限改为2个", "把Agent上限改为2个可以吗？",
    "同事说把Agent上限改为2个", "Agent上限改为2元", "Agent上限改为2个方案",
    "Agent上限改为2.5个", "Agent上限改为20个", "Agent上限改为零个",
    "预算上限改为2元", "方案上限改为2个",
])
def test_bare_member_subject_does_not_weaken_numeric_or_polarity_boundaries(source, current):
    assert not _authorized(source, "constraints.maxAgents", 2)
    assert not feedback_has_complete_rule_coverage(source, current=current, recommendation_revision=1)


@pytest.mark.parametrize("source", [
    "给我一个40元预算的方案", "给我一个4个方案的比较",
    "给我一个4个选项的方案", "给我一个4个角色的方案",
    "给我一个4.5个成员的方案", "给我一个40个成员的方案",
])
def test_other_noun_phrase_numbers_are_not_member_counts(source):
    assert not explicit_member_count_operations(source)
    assert not _authorized(source, "constraints.minAgents", 4)
    assert not _authorized(source, "constraints.maxAgents", 4)


def test_literal_member_request_does_not_swallow_new_semantic_responsibility(current):
    source = "给我一个4个成员的方案，并增加一个负责销售归因的分工"
    assert not feedback_has_complete_rule_coverage(source, current=current, recommendation_revision=1)


def test_member_and_budget_slots_remain_distinct():
    source = "给我一个4个成员的方案，预算上限2元"
    assert _authorized(source, "constraints.maxAgents", 4, "给我一个4个成员的方案")
    assert not _authorized(source, "constraints.maxAgents", 2)
    assert not _authorized(source, "constraints.maxEstimatedCost", 4)


def test_bounded_solution_description_does_not_become_exact():
    source = "给我一个最多4个成员的方案"
    assert not any(item.operation == "set_min_agents"
                   for item in explicit_member_count_operations(source))
    assert not _authorized(source, "constraints.minAgents", 4)


@pytest.mark.parametrize("source,value", [
    ("改成恰好2位 Agent", 2), ("请改为正好三位成员", 3),
    ("固定为4个成员", 4), ("现在调整为恰好两个人", 2),
])
def test_explicit_exact_size_resolution_is_atomic_and_authorized(source, value, current):
    expected = {("constraints.minAgents", value), ("constraints.maxAgents", value)}
    patch = parse_feedback_patch(source, current=current, recommendation_revision=1)
    assert {(item.path, item.value) for item in patch.operations} == expected
    assert not patch.ambiguous_references
    assert feedback_has_complete_rule_coverage(source, current=current, recommendation_revision=1)
    for field in ("constraints.minAgents", "constraints.maxAgents"):
        assert _authorized(source, field, value)
