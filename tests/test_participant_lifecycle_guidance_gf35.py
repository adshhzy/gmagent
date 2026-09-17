"""Generation guidance is not an execution-time language classifier."""
from copy import deepcopy
from dataclasses import replace

import pytest

from gmagent.group_formation.participant_operations import (
    OPERATION_PROMPT, PENDING_RESOLUTION_PROMPT, LONG_EVIDENCE_PROMPT,
    build_operation_context, compile_operations, operation_instructions,
)
from test_participant_operations import fixture, operation


@pytest.mark.parametrize("text", ["接着弄刚才那个群吧", "今天吃什么", "另建一个群", "如果继续建群呢"])
def test_paused_guidance_depends_only_on_structured_state(fixture, text):
    context, draft, resolver = fixture
    draft.dialogue_state = "paused"
    payload = build_operation_context(replace(context, text=text), [draft], resolver)
    before = deepcopy(payload)
    instructions = operation_instructions(payload)
    assert "暂停草稿仍存在" in instructions
    assert "查询不恢复" in instructions
    assert "明确另建才start" in instructions
    assert payload == before


@pytest.mark.parametrize("text", ["给我建个调研群", "午饭吃什么", "继续刚才的群", "如果要建群呢"])
def test_empty_context_guidance_does_not_infer_intent(fixture, text):
    context, _, resolver = fixture
    payload = build_operation_context(replace(context, text=text), [], resolver)
    instructions = operation_instructions(payload)
    assert "当前无草稿" in instructions
    assert "draft=null" in instructions
    assert "control/start" in instructions
    assert "闲聊仍unrelated" in instructions


@pytest.mark.parametrize("dialogue", ["active", "expired", "cancelled"])
def test_ordinary_context_retains_byte_identical_instructions(fixture, dialogue):
    context, draft, resolver = fixture
    draft.dialogue_state = dialogue
    payload = build_operation_context(context, [draft], resolver)
    assert operation_instructions(payload) == OPERATION_PROMPT


def test_guidance_composes_without_dropping_pending_or_long_value_contracts():
    payload = {"draftCount": 1, "drafts": [{"dialogue": "paused", "pendingAmendments": [{"id": "x"}]}], "text": "长" * 121}
    result = operation_instructions(payload)
    assert PENDING_RESOLUTION_PROMPT in result and LONG_EVIDENCE_PROMPT in result
    assert "暂停草稿仍存在" in result


def test_missing_start_is_rejected_not_generated_after_model(fixture):
    context, _, resolver = fixture
    text = "帮我建个群，用来讨论接口设计"
    proposal = {"route": "related", "draft": None, "ask": None,
                "ops": [operation("set", "讨论接口设计", target="purpose", value="讨论接口设计")]}
    saved = deepcopy(proposal)
    edit, _ = compile_operations(proposal, replace(context, text=text), [], resolver)
    assert proposal == saved
    assert edit.action == "clarify" and edit.semantic_metrics["rejectionCode"] == "draft"
    assert edit.semantic_metrics["decisionAudit"]["effectiveOperations"] == []


def test_wrong_but_legal_start_is_not_rewritten_as_resume(fixture):
    context, draft, resolver = fixture
    draft.dialogue_state = "paused"
    text = "接着弄刚才那个群吧"
    proposal = {"route": "related", "draft": None, "ask": None,
                "ops": [operation("control", text, mode="start")]}
    saved = deepcopy(proposal)
    edit, _ = compile_operations(proposal, replace(context, text=text), [draft], resolver)
    assert proposal == saved and edit.action == "start"
    assert edit.semantic_metrics["decisionAudit"]["effectiveOperations"] == saved["ops"]


@pytest.mark.parametrize("mode,action", [("resume", "show"), ("start", "start")])
def test_lifecycle_proposals_remain_distinct_and_faithful(fixture, mode, action):
    context, draft, resolver = fixture
    draft.dialogue_state = "paused"
    text = "接着原来的群" if mode == "resume" else "另外开一个新群"
    proposal = {"route": "related", "draft": 1 if mode == "resume" else None, "ask": None,
                "ops": [operation("control", text, mode=mode)]}
    edit, _ = compile_operations(proposal, replace(context, text=text), [draft], resolver)
    assert edit.action == action
    assert edit.semantic_metrics["decisionAudit"]["effectiveOperations"] == proposal["ops"]
