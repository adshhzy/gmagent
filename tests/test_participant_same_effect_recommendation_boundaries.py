"""GF22 boundaries for sharing first/null with a real Agent count refresh.

These are fixed-proposal compiler tests, not model-accuracy measurements. Wrong
siblings are rejected atomically; no proposal may be dropped or corrected to
obtain a successful prefix. Positive explicit recommendations remain supported.
"""
from copy import deepcopy
from dataclasses import replace

import pytest

from gmagent.group_formation.participant_operations import compile_operations
from test_participant_operation_iteration import compiler, op


def checked(compiler, text, operations, *, unknown_base=False):
    context, draft, resolver = compiler
    # One initial fixture, not a reset between conversation turns.
    draft.max_agents, draft.max_agents_source, draft.target_agents = 8, "explicit", 3
    draft.max_humans, draft.max_total_members = 8, 12
    if unknown_base:
        draft.target_agents = None
        draft.selected_agent_ids = []
        draft.agent_recommendation = None
    original = deepcopy(operations)
    before = draft.model_dump()
    proposal = dict(route="related", draft=1, ask=None, ops=operations)
    edit, mode = compile_operations(proposal, replace(context, text=text), [draft], resolver)
    assert operations == original and draft.model_dump() == before
    assert edit.semantic_metrics["decisionAudit"]["proposedOperations"] == original
    return edit, mode


def assert_rejected(edit):
    assert edit.action == "clarify"
    assert edit.semantic_metrics["decisionAudit"]["effectiveOperations"] == []
    assert edit.semantic_operations == [] and not edit.refresh_agents and not edit.clear_limits
    assert edit.target_agents is None and edit.max_agents is None and edit.agent_policy is None
    assert edit.target_humans is None and edit.target_total_members is None
    assert edit.max_recommendations is None and edit.recommendation_mode is None
    assert edit.display_name is None and not edit.add_references and not edit.remove_references


REJECT_CASES = [
    # Subject/effect mismatch: these do not independently trigger Agent refresh.
    pytest.param("真人需要四个", "human", "exact", 4, None, False, id="human-not-agent"),
    pytest.param("总成员需要六个", "total", "exact", 6, None, False, id="total-not-agent"),
    pytest.param("Agent数量保持不变", "agent", "keep", None, None, False, id="keep-not-refresh"),
    pytest.param("取消Agent上限", "agent", "clear_max", None, None, False, id="clear-cap-not-refresh"),
    pytest.param("取消Agent精确目标", "agent", "clear_target", None, None, False, id="clear-target-not-refresh"),
    pytest.param("Agent目标和上限都取消", "agent", "clear", None, None, False, id="clear-all-not-refresh"),
    pytest.param("Agent还是三个", "agent", "exact", 3, None, False, id="reaffirmed-exact-noop"),
    pytest.param("Agent上限保持8个不变", "agent", "max", 8, None, False, id="reaffirmed-cap-noop"),
    pytest.param("Agent总共零个", "agent", "exact", 0, None, False, id="zero-no-refresh"),
    pytest.param("减少三个Agent", "agent", "delta", -3, None, False, id="delta-result-zero"),
    pytest.param("再加一个Agent", "agent", "delta", 1, None, True, id="unknown-base"),
    # Neither the numeric value nor relation may be repaired by shared effect.
    pytest.param("Agent总共四个", "agent", "exact", 3, None, False, id="wrong-number"),
    pytest.param("再加一个Agent", "agent", "exact", 1, None, False, id="wrong-relation"),
    # Read-only, denied or quoted text cannot donate quantity permission.
    pytest.param("为什么Agent要四个", "agent", "exact", 4, None, False, id="informational"),
    pytest.param("不要加四个Agent", "agent", "exact", 4, None, False, id="negated"),
    pytest.param("如果Agent总共四个", "agent", "exact", 4, "Agent总共四个", False, id="cropped-conditional"),
    pytest.param("他说Agent总共四个", "agent", "exact", 4, "Agent总共四个", False, id="cropped-reported"),
    pytest.param("群名叫「Agent总共四个」", "agent", "exact", 4, "Agent总共四个", False, id="quoted-name-data"),
]


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("text,target,mode,value,evidence,unknown_base", REJECT_CASES)
def test_first_cannot_borrow_nonrefresh_invalid_or_inert_count(
        compiler, reverse, text, target, mode, value, evidence, unknown_base):
    evidence = evidence or text
    operations = [op("count", evidence, target=target, mode=mode, value=value),
                  op("recommend", evidence, mode="first")]
    if reverse:
        operations.reverse()
    edit, _ = checked(compiler, text, operations, unknown_base=unknown_base)
    assert_rejected(edit)


@pytest.mark.parametrize("text", ["Agent总共四个", "再加一个Agent", "真人需要四个", "够用就好"])
def test_standalone_first_does_not_invent_a_missing_count_or_recommendation(compiler, text):
    edit, _ = checked(compiler, text, [op("recommend", text, mode="first")])
    assert_rejected(edit)


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("text,count_evidence,recommend_evidence", [
    ("Agent总共四个，够用就好", "Agent总共四个", "够用就好"),
    ("Agent总共四个，够用就好", "Agent总共四个", "Agent总共四个，够用就好"),
    ("Agent总共四个，真人需要三个", "Agent总共四个", "真人需要三个"),
    ("Agent总共四个，大家需要喝水", "Agent总共四个", "大家需要喝水"),
    ("Agent总共四个，够用就好", "Agent总共四个", "四个"),
])
def test_shared_effect_requires_own_complete_same_clause_quantity_evidence(
        compiler, reverse, text, count_evidence, recommend_evidence):
    operations = [op("count", count_evidence, target="agent", mode="exact", value=4),
                  op("recommend", recommend_evidence, mode="first")]
    if reverse:
        operations.reverse()
    edit, _ = checked(compiler, text, operations)
    assert_rejected(edit)


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("mode,value", [("first", 2), ("more", None), ("refresh", None)])
def test_quantity_only_cannot_change_proposal_count_or_page(compiler, reverse, mode, value):
    text = "Agent总共四个"
    operations = [op("count", text, target="agent", mode="exact", value=4),
                  op("recommend", text, mode=mode, value=value)]
    if reverse:
        operations.reverse()
    edit, _ = checked(compiler, text, operations)
    assert_rejected(edit)


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("invalid", [
    op("set", "群名改为评审组", target="name", value="未经要求的群名"),
    op("members", "Agent总共四个", target="human", mode="keep"),
    op("count", "Agent总共四个", target="agent", mode="delta", value=4),
])
def test_shared_effect_does_not_swallow_invalid_brother_or_execute_name_prefix(compiler, reverse, invalid):
    text = "群名改为评审组，Agent总共四个"
    operations = [op("set", "群名改为评审组", target="name", value="评审组"),
                  op("count", "Agent总共四个", target="agent", mode="exact", value=4),
                  op("recommend", "Agent总共四个", mode="first"), deepcopy(invalid)]
    if reverse:
        operations.reverse()
    edit, _ = checked(compiler, text, operations)
    assert_rejected(edit)


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("text,mode,value,field,expected", [
    ("Agent总共四个", "exact", 4, "target_agents", 4),
    ("再加一个Agent", "delta", 1, "target_agents", 4),
    ("Agent最多四个", "max", 4, "max_agents", 4),
])
def test_valid_shared_first_preserves_both_original_operations_and_null_parameters(
        compiler, reverse, text, mode, value, field, expected):
    operations = [op("count", text, target="agent", mode=mode, value=value),
                  op("recommend", text, mode="first")]
    if reverse:
        operations.reverse()
    edit, route = checked(compiler, text, operations)
    assert route == "llm_ops" and edit.action == "edit" and getattr(edit, field) == expected
    assert edit.refresh_agents and edit.recommendation_mode == "first" and edit.max_recommendations is None
    assert edit.semantic_metrics["decisionAudit"]["effectiveOperations"] == operations
    assert edit.semantic_metrics["decisionAudit"]["noEffectOperationIndices"] == []
    assert edit.semantic_metrics.get("sharedRecommendationEffects")


@pytest.mark.parametrize("text,mode,value", [
    ("推荐合适的Agent", "first", None), ("再给两套Agent方案", "more", 2),
    ("给我换一批Agent方案", "refresh", None),
])
def test_explicit_standalone_recommendations_keep_existing_authority(compiler, text, mode, value):
    operations = [op("recommend", text, mode=mode, value=value)]
    edit, route = checked(compiler, text, operations)
    assert route == "llm_ops" and edit.action == "edit" and edit.refresh_agents
    assert edit.recommendation_mode == mode and edit.max_recommendations == value
    assert edit.semantic_metrics["decisionAudit"]["effectiveOperations"] == operations


@pytest.mark.parametrize("reverse", [False, True])
def test_reaffirmed_count_can_coexist_with_separately_authorized_recommendation(compiler, reverse):
    text = "Agent上限保持8个不变，推荐合适的Agent"
    operations = [op("count", "Agent上限保持8个不变", target="agent", mode="max", value=8),
                  op("recommend", "推荐合适的Agent", mode="first")]
    if reverse:
        operations.reverse()
    edit, route = checked(compiler, text, operations)
    assert route == "llm_ops" and edit.action == "edit" and edit.refresh_agents
    assert edit.max_agents is None and edit.target_agents is None and edit.recommendation_mode == "first"
    assert edit.semantic_metrics["decisionAudit"]["noEffectOperationIndices"] == [1 if reverse else 0]
    assert edit.semantic_metrics["decisionAudit"]["effectiveOperations"] == [
        operation for operation in operations if operation["op"] == "recommend"]


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("mode,word", [("exact", "总共"), ("max", "最多")])
def test_shared_refresh_cannot_claim_an_overwritten_conflicting_quantity_effect(compiler, reverse, mode, word):
    first, second = f"Agent{word}四个", f"Agent{word}五个"
    operations = [op("count", first, target="agent", mode=mode, value=4),
                  op("count", second, target="agent", mode=mode, value=5),
                  op("recommend", second, mode="first")]
    if reverse:
        operations.reverse()
    edit, _ = checked(compiler, first + "，" + second, operations)
    assert_rejected(edit)


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("evidence", ["Agent总共四个", "Agent最多五个"])
def test_independent_target_and_cap_can_share_one_first_refresh(compiler, reverse, evidence):
    text = "Agent总共四个，Agent最多五个"
    operations = [op("count", "Agent总共四个", target="agent", mode="exact", value=4),
                  op("count", "Agent最多五个", target="agent", mode="max", value=5),
                  op("recommend", evidence, mode="first")]
    if reverse:
        operations.reverse()
    edit, route = checked(compiler, text, operations)
    assert route == "llm_ops" and edit.action == "edit"
    assert edit.target_agents == 4 and edit.max_agents == 5 and edit.refresh_agents
    assert edit.recommendation_mode == "first" and edit.max_recommendations is None
    assert edit.semantic_metrics["decisionAudit"]["effectiveOperations"] == operations
