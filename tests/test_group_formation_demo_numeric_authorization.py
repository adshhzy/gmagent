"""Source authorization regression for literal headcount edits in the demo.

No provider calls or persistent mutations: typed changes must still prove the
field, value and polarity against the user's whole source clause.
"""
import json

import pytest

from gmagent.group_formation.feedback import explicit_member_count_operations
from gmagent.group_formation.protocol import (
    ProtocolRejection, ScalarChange, evaluate_change_authorization, parse_protocol,
)


def change(field, value, evidence):
    return ScalarChange(kind="scalar", field=field, op="set", value=value, evidence=evidence)


@pytest.mark.parametrize("source,field,value", [
    ("人数上限调整为 3 位。", "constraints.maxAgents", 3),
    ("人数上限改为3", "constraints.maxAgents", 3),
    ("人数上限设为三", "constraints.maxAgents", 3),
    ("请把人数上限设置为 4", "constraints.maxAgents", 4),
    ("团队人数上限调整到三位Agent", "constraints.maxAgents", 3),
    ("人数下限调整为 2 位。", "constraints.minAgents", 2),
    ("人数下限设为2", "constraints.minAgents", 2),
    ("成员数上限改到四", "constraints.maxAgents", 4),
    ("上限改为3位", "constraints.maxAgents", 3),
    ("把负责解释材料的团队人数上限设为3位", "constraints.maxAgents", 3),
])
def test_explicit_headcount_assignment_authorized_with_optional_unit(source, field, value):
    result = evaluate_change_authorization(change(field, value, source), source)
    assert result.allowed, result.reason_code
    operations = explicit_member_count_operations(source)
    assert {(operation.path, operation.value) for operation in operations} == {(field, value)}


@pytest.mark.parametrize("source,wrong_field", [
    ("人数上限调整为 3 位。", "constraints.minAgents"),
    ("人数上限改为3", "constraints.minAgents"),
    ("团队人数上限设为三位Agent", "constraints.minAgents"),
    ("人数下限调整为 3 位。", "constraints.maxAgents"),
    ("人数下限改为3", "constraints.maxAgents"),
])
def test_one_bound_cannot_authorize_the_opposite_bound(source, wrong_field):
    assert not evaluate_change_authorization(change(wrong_field, 3, source), source).allowed


@pytest.mark.parametrize("source,evidence", [
    ("不要把人数上限设为3", "人数上限设为3"),
    ("别将人数上限调整为3位", "人数上限调整为3位"),
    ("不是要把人数上限定为3", "人数上限定为3"),
    ("不准把人数上限放宽至3", "人数上限放宽至3"),
    ("人数上限设为3可以吗？", "人数上限设为3"),
    ("解释人数上限调整为3位有什么影响", "人数上限调整为3位"),
    ("假设人数上限改为3", "人数上限改为3"),
    ("经理说人数上限设为3", "人数上限设为3"),
    ("仅作引用：人数上限调整为3", "人数上限调整为3"),
    ("人数上限设为3，等我确认后再执行", "人数上限设为3"),
])
def test_negation_consultation_and_reported_commands_are_not_edits(source, evidence):
    assert not evaluate_change_authorization(change("constraints.maxAgents", 3, evidence), source).allowed


@pytest.mark.parametrize("source", [
    "预算上限调整为3元", "方案数量设为3", "团队推荐3个方案", "人数上限改为3元",
    "人数上限改为3套方案", "人数上限改为3.5", "人数上限改为30", "上限改为3",
    "人数上限，预算改为3元", "人数上限设为2位，预算为3元",
])
def test_number_of_money_options_or_another_clause_cannot_become_headcount(source):
    assert not evaluate_change_authorization(change("constraints.maxAgents", 3, source), source).allowed


def test_same_clause_budget_and_member_count_are_not_cross_bound():
    source = "人数上限调整为3位和预算设为4元"
    assert evaluate_change_authorization(change("constraints.maxAgents", 3, source), source).allowed
    assert not evaluate_change_authorization(change("constraints.maxAgents", 4, source), source).allowed


def test_mixed_message_keeps_positive_field_local_without_authorizing_negative_bound():
    source = "不要改预算，人数上限调整为3位"
    assert evaluate_change_authorization(change("constraints.maxAgents", 3, "人数上限调整为3位"), source).allowed
    assert not evaluate_change_authorization(change("constraints.minAgents", 3, "人数上限调整为3位"), source).allowed


def test_protocol_rejects_entire_delta_if_upper_bound_smuggles_a_minimum():
    source = "人数上限调整为3位"
    raw = {"action": "update", "confidence": .99, "changes": [
        change("constraints.maxAgents", 3, source).model_dump(),
        change("constraints.minAgents", 3, source).model_dump(),
    ]}
    with pytest.raises(ProtocolRejection):
        parse_protocol(json.dumps(raw), mode="active_session_feedback", source_text=source)
