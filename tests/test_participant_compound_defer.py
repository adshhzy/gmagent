"""A separate explanation question does not negate explicit non-creation."""
from copy import deepcopy
from dataclasses import replace

import pytest

from gmagent.group_formation.participant_operations import compile_operations
from scripts.evaluate_participant_operations import fixture_context
from test_participant_operation_iteration import op


@pytest.fixture
def compiler():
    # An indexed explanation requires real existing proposals. The generic
    # operation fixture has none and cannot prove this control/query behavior.
    context, drafts, resolver = fixture_context(dict(id="compound-defer", text="", fixture="mixed"))
    assert len(drafts[0].agent_recommendation.recommendations) >= 2
    return context, drafts[0], resolver


@pytest.mark.parametrize("control", ["别急着建", "先别建群", "先不要邀请"])
@pytest.mark.parametrize("question", ["解释下第二个方案为什么合适", "第二套方案为何合适", "怎么理解第二套方案的优势"])
@pytest.mark.parametrize("reverse", [False, True])
def test_defer_and_separate_explanation_keep_both_operations(compiler, control, question, reverse):
    context, draft, resolver = compiler
    operations = [op("control", control, mode="defer"), op("query", question, mode="why", value=[2])]
    if reverse:
        operations.reverse()
    proposal = dict(route="related", draft=1, ask=None, ops=operations)
    original, before = deepcopy(proposal), draft.model_dump()
    edit, _ = compile_operations(proposal, replace(context, text=control + "，" + question), [draft], resolver)
    assert proposal == original and draft.model_dump() == before
    assert edit.action == "query" and edit.query_kind == "why" and edit.query_proposals == [2]
    assert edit.defer_creation and not edit.confirm_after_edit
    assert edit.semantic_metrics["decisionAudit"]["effectiveOperations"] == operations
    assert edit.semantic_metrics["decisionAudit"]["noEffectOperationIndices"] == []


@pytest.mark.parametrize("source,evidence", [
    ("如果老板批准，先别建群，解释下第二个方案为什么合适", "先别建群"),
    ("老板说，先别建群，解释下第二个方案为什么合适", "先别建群"),
    ("假设先别建群，解释下第二个方案为什么合适", "先别建群"),
    ("是否先别建群，解释下第二个方案为什么合适", "先别建群"),
    ("转述先别建群，解释下第二个方案为什么合适", "先别建群"),
])
def test_defer_never_discards_conditional_reported_or_own_question_qualifiers(compiler, source, evidence):
    context, draft, resolver = compiler
    operations = [op("control", evidence, mode="defer"),
                  op("query", "解释下第二个方案为什么合适", mode="why", value=[2])]
    edit, _ = compile_operations(dict(route="related", draft=1, ask=None, ops=operations),
        replace(context, text=source), [draft], resolver)
    assert edit.action == "clarify" and not edit.semantic_operations
    assert edit.semantic_metrics["decisionAudit"]["proposedOperations"] == operations
    assert edit.semantic_metrics["decisionAudit"]["effectiveOperations"] == []


def test_explanation_cannot_authorize_create_or_replace_defer(compiler):
    context, draft, resolver = compiler
    text = "先别建群，解释下第二个方案为什么合适"
    for mode in ("create", "pause", "cancel"):
        operations = [op("control", "先别建群", mode=mode),
                      op("query", "解释下第二个方案为什么合适", mode="why", value=[2])]
        edit, _ = compile_operations(dict(route="related", draft=1, ask=None, ops=operations),
            replace(context, text=text), [draft], resolver)
        assert edit.action == "clarify" and not edit.semantic_operations
