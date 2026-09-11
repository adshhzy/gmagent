"""Count-clear authorization binds to a clause's actual roster subject.

No model call, persistence or invitation runs here. In particular, an Agent's
目标人数 is not authority to remove independently configured human safeguards.
"""
from dataclasses import replace

import pytest

from gmagent.group_formation.participant_operations import compile_operations
from gmagent.group_formation.participant_pending import _quantity_targets
from test_participant_operation_iteration import compiler, op


def _compile(compiler, text, targets):
    context, draft, resolver = compiler
    draft.max_humans = 4
    draft.target_humans = 3
    draft.max_total_members = 7
    draft.target_total_members = 6
    before = draft.model_dump()
    edit, _ = compile_operations({"route": "related", "draft": 1, "ask": None, "ops": [
        op("count", text, target=target, mode="clear") for target in targets
    ]}, replace(context, text=text), [draft], resolver)
    assert draft.model_dump() == before
    return edit


@pytest.mark.parametrize("text", [
    "Agent目标人数和上限都取消，先不限制了",
    "Agent人数上限取消",
    "Agent的目标人数和上限取消",
])
def test_agent_headcount_suffix_does_not_authorize_clearing_human_limits(compiler, text):
    edit = _compile(compiler, text, ["agent", "human"])
    assert edit.action == "clarify"
    assert edit.clear_limits == [] and edit.max_agents is None
    assert edit.max_humans is None and edit.target_humans is None


def test_agent_only_clear_remains_valid_with_human_limits_present(compiler):
    edit = _compile(compiler, "Agent目标人数和上限都取消，先不限制了", ["agent"])
    assert edit.action == "edit" and edit.clear_limits == ["target_agents"] and edit.max_agents == 8
    assert edit.max_humans is None and edit.target_humans is None


@pytest.mark.parametrize("text", [
    "Agent目标人数取消，人数上限也取消",
    "Agent和真人上限都取消",
    "Agent目标人数取消，人类数量上限也取消",
])
def test_explicit_or_separate_human_subject_still_authorizes_both_scopes(compiler, text):
    edit = _compile(compiler, text, ["agent", "human"])
    assert edit.action == "edit"
    assert set(edit.clear_limits) == {"target_agents", "target_humans", "max_humans"}


def test_total_member_limits_are_not_confused_with_humans(compiler):
    text = "Agent目标人数取消，总人数上限也取消"
    edit = _compile(compiler, text, ["agent", "total"])
    assert edit.action == "edit"
    assert set(edit.clear_limits) == {"target_agents", "target_total_members", "max_total_members"}
    wrongly_extended = _compile(compiler, text, ["agent", "total", "human"])
    assert wrongly_extended.action == "clarify" and wrongly_extended.clear_limits == []


@pytest.mark.parametrize("text,expected", [
    ("Agent目标人数和上限都取消，先不限制了", {"agent"}),
    ("Agent人数上限取消", {"agent"}),
    ("Agent目标人数取消，人数上限也取消", {"agent", "human"}),
    ("Agent和真人上限都取消", {"agent", "human"}),
    ("Agent目标人数取消，总人数上限也取消", {"agent", "total"}),
    ("总共要3个Agent", {"agent"}),
    ("总共5人其中2个Agent", {"total", "agent"}),
])
def test_pending_blockers_share_the_clear_operation_subject_meaning(text, expected):
    assert _quantity_targets(text) == expected
