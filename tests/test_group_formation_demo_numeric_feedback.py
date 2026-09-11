"""Literal member-bound feedback regression; no model, IM, or intent dependency."""
from types import SimpleNamespace

import pytest

from gmagent.group_formation.feedback import (
    explicit_member_count_operations, feedback_has_complete_rule_coverage, parse_feedback_patch,
)
from gmagent.group_formation.schema import GroupBrief


@pytest.fixture
def current():
    return SimpleNamespace(brief=GroupBrief(goal="销售复盘", constraints={"minAgents": 1, "maxAgents": 2}), recommendations=[])


def _members(text):
    return {(op.operation, op.value) for op in explicit_member_count_operations(text)}


def _patch(text, current):
    return parse_feedback_patch(text, current=current, recommendation_revision=1)


@pytest.mark.parametrize("text,expected", [
    ("人数上限调整为 3 位。", ("set_max_agents", 3)),
    ("人数上限调整为4 位。", ("set_max_agents", 4)),
    ("人数上限调整为 3 位 Agent。", ("set_max_agents", 3)),
    ("人数下限调整为 2 位 Agent。", ("set_min_agents", 2)),
    ("人数上限改为3", ("set_max_agents", 3)),
    ("人数下限设为二", ("set_min_agents", 2)),
    ("团队人数的上限放宽至四个人", ("set_max_agents", 4)),
    ("Agent 数量上限设为 4", ("set_max_agents", 4)),
    ("请 把 人数 上限 调整为 3 位", ("set_max_agents", 3)),
    ("将成员数下限降低到一人", ("set_min_agents", 1)),
    ("上限改为3位", ("set_max_agents", 3)),
    ("下限设为2名Agent", ("set_min_agents", 2)),
    ("名额上限：4", ("set_max_agents", 4)),
    ("人数上限 ３ 位", ("set_max_agents", 3)),
])
def test_explicit_member_bound_variants(text, expected, current):
    assert _members(text) == {expected}
    patch = _patch(text, current)
    assert {(op.operation, op.value) for op in patch.operations} == {expected}
    assert patch.ambiguous_references == []
    assert feedback_has_complete_rule_coverage(text, current=current, recommendation_revision=1)


@pytest.mark.parametrize("text", [
    "人数上限调整为 3.5 位", "人数上限改为3元", "人数上限改为3套方案",
    "人数上限改为3个选项", "人数上限改为0", "人数上限改为9", "人数上限改为九",
    "人数上限改为-1位", "人数上限改为1e3位", "人数上限改为NaN", "人数上限改为三四位",
    "预算上限改为3", "方案上限改为3", "预算 上限改为3位", "上限改为3",
    "人数上限为3个方案", "人数上限为3个选项", "人数定为3个方案",
    "人数上限改为3和4位",
])
def test_no_numeric_prefix_clamping_or_cross_field_inference(text, current):
    assert _members(text) == set()
    assert not feedback_has_complete_rule_coverage(text, current=current, recommendation_revision=1)


@pytest.mark.parametrize("text", [
    "不要把人数上限调整为3位", "人数上限不要调整为3位", "别将人数下限设为2位",
    "我不是要把人数上限改为3", "我没有要求人数上限调整为3位",
    "如果人数上限调整为3位会怎样", "假设人数上限调整为3位",
    "能否把人数上限调整为3位？", "人数上限调整为3位是否合理？",
    "同事说人数上限调整为3位", "转述一下：人数上限调整为3位",
    "示例是‘人数上限调整为3位’", "先别执行，人数上限调整为3位",
    "人数上限调整为3位，但等我确认后再执行",
    "人数上限调整为3位，并增加一个独立负责销售归因的新职责",
])
def test_non_authorizing_or_semantically_incomplete_prose_is_not_atomic(text, current):
    assert not feedback_has_complete_rule_coverage(text, current=current, recommendation_revision=1)


def test_numeric_fields_do_not_borrow_each_others_values(current):
    text = "人数上限调整为3位，方案数改为4套，预算40元。"
    patch = _patch(text, current)
    assert [(op.operation, op.value) for op in patch.operations] == [
        ("set_max_recommendations", 4), ("set_max_agents", 3),
        ("set_max_cost", {"amount": 40.0, "currency": "CNY"}),
    ]
    assert not patch.ambiguous_references


@pytest.mark.parametrize("text", [
    "人数下限设为4位，人数上限设为2位", "人数上限改为3位，人数上限改为4位",
    "至少9位Agent", "要0位Agent",
])
def test_impossible_or_conflicting_bound_assignments_require_clarification(text, current):
    assert _patch(text, current).ambiguous_references
    assert not feedback_has_complete_rule_coverage(text, current=current, recommendation_revision=1)


def test_legacy_card_maximum_remains_atomic_and_never_changes_minimum(current):
    patch = _patch("最多两个", current)
    assert [(op.operation, op.value) for op in patch.operations] == [("set_max_agents", 2)]
    assert feedback_has_complete_rule_coverage("最多两个", current=current, recommendation_revision=1)


def test_two_valid_bound_clauses_preserve_distinct_slots(current):
    text = "人数下限设为2，人数上限调整为4，其他条件不变。"
    patch = _patch(text, current)
    assert {(op.operation, op.value) for op in patch.operations} == {("set_min_agents", 2), ("set_max_agents", 4)}
    assert not patch.ambiguous_references
    assert feedback_has_complete_rule_coverage(text, current=current, recommendation_revision=1)


def test_conjoined_explicit_bound_slots_are_both_extracted(current):
    text = "人数下限设为2位和人数上限设为4位"
    assert _members(text) == {("set_min_agents", 2), ("set_max_agents", 4)}
    assert not _patch(text, current).ambiguous_references
    assert feedback_has_complete_rule_coverage(text, current=current, recommendation_revision=1)
