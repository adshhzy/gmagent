"""Contradictory routing and lossless shapes cannot create new authority."""
import asyncio
import json
import time
from dataclasses import replace
from types import SimpleNamespace

import pytest

from formation_contract_assertions import assert_no_execution
from pydantic import ValidationError

from gmagent.group_formation.participant_operations import compile_operations, parse_operation_result
from test_participant_operation_iteration import compiler, op
from test_group_formation_participants import setup
from test_participant_name_contracts import seed


def unrelated(**changes):
    return {"route": "unrelated", "draft": None, "ops": [], "ask": None, **changes}


def guarded(compiler, text, **changes):
    context, draft, resolver = compiler
    draft.last_related_at = time.time()
    return compile_operations(unrelated(**changes), replace(context, text=text), [draft], resolver)[0]


@pytest.mark.parametrize("text,target,cap", [
    ("再增加一个Agent", 4, 4), ("加入两个Agent", 5, 5),
    ("请再拉一个合适的Agent吧", 4, 4), ("减少一个Agent", 2, None),
    ("拉两个合适的Agent", 2, None), ("Agent总共要两个", 2, None),
    ("Agent上限调整为四个", None, 4), ("Agent最多两个", None, 2),
])
def test_whole_explicit_count_overrides_empty_unrelated_only(compiler, text, target, cap):
    before = compiler[1].model_dump()
    edit = guarded(compiler, text)
    assert_no_execution(edit, action="ignore")
    assert edit.semantic_metrics["decisionAudit"]["proposedRoute"] == "unrelated"
    before["last_related_at"] = compiler[1].last_related_at
    assert compiler[1].model_dump() == before


@pytest.mark.parametrize("text", [
    "不要再增加一个Agent", "如果再增加一个Agent", "他说再增加一个Agent",
    "再增加一个Agent了吗", "再增加一个Agent？", "再增加一个Agent的话会怎样",
    "群名叫再增加一个Agent", "再增加一个Agent，拉上何嘉", "再增加一个Agent并建群",
    "再增加一个Agent负责起草预算", "再增加一个Agent但别改名单", "再增加一个Agent到四个",
    "Agent预算再增加一元", "Agent每天增加一个用户", "再增加一个", "总共两个",
    "两套Agent方案", "再增加九个Agent", "Agent最多两个再拉何嘉", "今天阳光不错",
])
def test_guard_never_discards_tail_or_borrows_history(compiler, text):
    edit = guarded(compiler, text)
    assert edit.action == "ignore" and edit.target_agents is None and not edit.refresh_agents


@pytest.mark.parametrize("field,value", [
    ("tenant_id", "other"), ("platform", "other"), ("origin_group_key", "other"),
    ("requester_id", "other"), ("dialogue_state", "paused"),
    ("agent_policy", "not_requested"), ("agent_policy", "forbidden"),
    ("status", "created"), ("status", "cancelled"), ("status", "blocked"),
    ("last_related_at", 1), ("last_related_at", time.time() + 3600),
])
def test_guard_requires_current_actor_scope_and_live_draft(compiler, field, value):
    context, draft, resolver = compiler
    draft.last_related_at = time.time()
    setattr(draft, field, value)
    edit, _ = compile_operations(unrelated(), replace(context, text="再增加一个Agent"), [draft], resolver)
    assert edit.action == "ignore"


def test_multiple_drafts_or_nonempty_model_batch_are_not_reinterpreted(compiler):
    context, draft, resolver = compiler
    draft.last_related_at = time.time()
    edit, _ = compile_operations(unrelated(), replace(context, text="再增加一个Agent"),
                                 [draft, draft.model_copy(update={"id": "d2"})], resolver)
    assert edit.action == "ignore"
    assert_no_execution(guarded(compiler, "再增加一个Agent", draft=2), action="ignore")
    for changes in ({"ask": "identity"}, {"ops": [op("control", "建吧", mode="create")]}):
        assert_no_execution(guarded(compiler, "再增加一个Agent", **changes))


def test_unknown_base_remains_a_question_and_never_uses_cap(compiler):
    compiler[1].target_agents = None
    edit = guarded(compiler, "再增加一个Agent")
    assert_no_execution(edit, action="ignore")


def test_selection_singleton_int_keeps_raw_proposal():
    operations = [op("select", "选方案三", value=[3])]
    parsed = parse_operation_result(json.dumps({"route": "related", "draft": 1, "ops": operations, "ask": None}))
    assert parsed.ops[0].value == 3 and parsed._raw_operations == operations and parsed._raw_schema_valid
    assert parsed._format_repairs == ["ops.0.value:unwrap_selection_index"]


@pytest.mark.parametrize("text,selected,create", [("按方案三建群吧", 3, True),
    ("选方案三", 3, False), ("选方案二", None, False), ("不要选方案三", None, False),
    ("他说选方案三", None, False)])
def test_selection_repair_still_requires_number_and_independent_creation(compiler, text, selected, create):
    context, draft, resolver = compiler
    draft.agent_recommendation = SimpleNamespace(recommendations=[
        SimpleNamespace(id=str(i), agents=[object()] * 3) for i in range(3)])
    operations = [op("select", text, value=[3])]
    if create:
        operations.append(op("control", "建群吧", mode="create"))
    parsed = parse_operation_result(json.dumps({"route": "related", "draft": 1, "ops": operations}))
    edit, _ = compile_operations(parsed, replace(context, text=text), [draft], resolver)
    assert edit.selected_agent_proposal == selected and edit.confirm_after_edit == create


@pytest.mark.parametrize("value", [[1, 2], ["3"], [True], [[3]], []])
def test_non_integer_or_multiple_selection_values_are_not_unwrapped(value):
    raw = json.dumps({"route": "related", "ops": [op("select", "选方案三", value=value)]})
    try:
        parsed = parse_operation_result(raw)
    except ValidationError:
        return
    assert parsed.ops[0].value == value and not parsed._format_repairs


@pytest.mark.parametrize("values", [[["黄挺"], ["何嘉"]], [["何嘉"], ["黄挺"]]])
def test_split_singletons_are_only_shape_not_replacement_roles(compiler, values):
    operations = [op("members", "把黄挺换成何嘉", target="human", mode="replace", value=values)]
    parsed = parse_operation_result(json.dumps({"route": "related", "draft": 1, "ops": operations, "ask": None}))
    context, draft, resolver = compiler
    edit, _ = compile_operations(parsed, replace(context, text="把黄挺换成何嘉"), [draft], resolver)
    if values[0] == ["何嘉"]:
        assert_no_execution(edit)
    else:
        assert edit.remove_references == ["huang"] and edit.add_references == ["he"]
    assert parsed._raw_operations == operations and not parsed._raw_schema_valid


@pytest.mark.parametrize("values", [[["p1", "黄挺"], ["p2", "何嘉"]], [["黄挺"], []], [["黄挺"], [True]]])
def test_nested_identity_pairs_or_missing_values_still_fail(values):
    with pytest.raises(ValidationError):
        parse_operation_result(json.dumps({"route": "related", "ops": [
            op("members", "把黄挺换成何嘉", target="human", mode="replace", value=values)]}))


def test_guard_flows_through_interpreter_persistence_and_idempotency(setup, monkeypatch):
    service, context, groups = setup
    prior = seed(service, context)
    requested = replace(context, text="拉两个合适的Agent", message_id="guard-seed-agents")
    first, _ = compile_operations({"route": "related", "draft": 1, "ops": [
        op("count", requested.text, target="agent", mode="exact", value=2)]}, requested, [prior], service.resolver)
    prior = service.apply(requested, first, draft_id=prior.id, expected_revision=prior.revision)
    async def model(*args, **kwargs):
        return kwargs["parse_output"](json.dumps(unrelated())), {"usage": {"input_tokens": 50, "output_tokens": 20}}
    monkeypatch.setattr("gmagent.group_formation.participants.run_structured_skill", model)
    current = replace(context, text="再增加一个Agent", message_id="guard-count")
    edit, mode = asyncio.run(service.interpret(current, prior, route_candidates=[prior]))
    assert_no_execution(edit, action="ignore")
    assert edit.semantic_metrics["proposedRoute"] == "unrelated" and edit.semantic_metrics["proposedOperations"] == []
    saved = service.apply(current, edit, mode, expected_revision=prior.revision, draft_id=prior.id)
    assert saved == service.repository.load(current) and saved.target_agents == 2
    assert saved.participants == prior.participants and saved.purpose == prior.purpose
    assert service.apply(current, edit, mode, expected_revision=prior.revision, draft_id=prior.id) == saved
    assert not groups and service.continuation_metrics["llmCalls"] == 1


def test_missing_base_question_accepts_current_total_after_readonly_interruption(setup, monkeypatch):
    service, context, groups = setup
    prior = seed(service, context)
    current = replace(context, text="推荐合适的Agent", message_id="guard-first")
    edit, _ = compile_operations({"route": "related", "draft": 1, "ask": None,
        "ops": [op("recommend", current.text, mode="first")]}, current, [prior], service.resolver)
    prior = service.apply(current, edit, draft_id=prior.id, expected_revision=prior.revision)
    assert prior.agent_policy == "requested" and prior.target_agents is None
    current = replace(context, text="再增加一个Agent", message_id="guard-unknown-base")
    rejected, _ = compile_operations(unrelated(), current, [prior], service.resolver)
    assert_no_execution(rejected, action="ignore")
    # A correctly proposed delta with unknown base, not unrelated, may ask.
    edit, mode = compile_operations(dict(route="related", draft=1, ask=None,
        ops=[op("count", current.text, target="agent", mode="delta", value=1)]),
        current, [prior], service.resolver)
    asked = service.apply(current, edit, mode, draft_id=prior.id, expected_revision=prior.revision)
    assert asked.target_agents is None and asked.max_agents == prior.max_agents
    question = next(q for q in asked.pending_questions if q["field"] == "agent_count")
    assert "总共" in question["prompt"] and question["revision"] == asked.revision
    assert question["requirementId"] == asked.pending_requirements[0]["id"]
    query_ctx = replace(context, text="现在还有哪些人", message_id="guard-readonly")
    query, complete = service.parse(query_ctx, asked)
    assert complete and query.action == "query"
    service.apply(query_ctx, query)
    assert service.repository.load(context) == asked
    cap_ctx = replace(context, text="Agent最多四个", message_id="guard-base-cap")
    cap, _ = compile_operations({"route": "related", "draft": 1, "ops": [
        op("count", cap_ctx.text, target="agent", mode="max", value=4)]}, cap_ctx, [asked], service.resolver)
    asked = service.apply(cap_ctx, cap, draft_id=asked.id, expected_revision=asked.revision)
    assert asked.pending_requirements and asked.target_agents is None and asked.max_agents == 4
    assert any(q["field"] == "agent_count" and q["revision"] == asked.revision for q in asked.pending_questions)
    # Base remains unknown: '再加两个' is not an answer to the requested total.
    from gmagent.group_formation.participant_quantities import answer_operation
    from gmagent.group_formation.participant_operations import _integer
    assert answer_operation(replace(context, text="再加两个"), asked, _integer) is None
    async def forbidden_model(*args, **kwargs):
        raise AssertionError("An explicit answer to a current quantity slot needs no second LLM call")
    monkeypatch.setattr("gmagent.group_formation.participants.run_structured_skill", forbidden_model)
    answer_ctx = replace(context, text="总共两个", message_id="guard-total-answer")
    answer, answer_mode = asyncio.run(service.interpret(answer_ctx, asked))
    assert answer.action == "edit" and answer.target_agents == 2 and answer_mode == "deterministic"
    saved = service.apply(answer_ctx, answer, answer_mode, expected_revision=asked.revision, draft_id=asked.id)
    assert saved == service.repository.load(context) and saved.target_agents == 2
    assert not saved.pending_requirements and not groups
    assert saved.participants == asked.participants and saved.purpose == asked.purpose


@pytest.mark.parametrize("text", ["总共两个，直接建群", "总共两个，再拉何嘉", "就按刚才那个数", "两个", "上限两个"])
def test_base_answer_cannot_borrow_number_or_discard_tail(compiler, text):
    from gmagent.group_formation.participant_quantities import answer_operation, quantity_questions
    from gmagent.group_formation.participant_operations import _integer
    context, draft, _ = compiler
    draft.target_agents = None
    draft.pending_requirements = [{"id": "pending1", "reason": "count_base", "text": "再增加一个Agent"}]
    draft.pending_questions = quantity_questions(draft)
    assert answer_operation(replace(context, text=text), draft, _integer) is None


@pytest.mark.parametrize("change", ["stale_question", "different_requirement", "two_slots"])
def test_base_answer_requires_unique_current_question(compiler, change):
    from gmagent.group_formation.participant_quantities import answer_operation, quantity_questions
    from gmagent.group_formation.participant_operations import _integer
    context, draft, _ = compiler
    draft.target_agents = None
    draft.pending_requirements = [{"id": "pending1", "reason": "count_base", "text": "再增加一个Agent"}]
    draft.pending_questions = quantity_questions(draft)
    if change == "stale_question":
        draft.revision += 1
    elif change == "different_requirement":
        draft.pending_questions[0]["requirementId"] = "another"
    else:
        draft.pending_requirements.append({**draft.pending_requirements[0], "id": "pending2"})
    assert answer_operation(replace(context, text="总共两个"), draft, _integer) is None
