"""Bounded model-format repair never supplies evidence or execution authority."""
import asyncio
import json
from dataclasses import replace

import pytest
from pydantic import ValidationError

from gmagent.group_formation.participant_operations import parse_operation_result, compile_operations
from test_participant_operation_iteration import compiler, compile_, op
from test_group_formation_participants import setup
from test_participant_name_contracts import seed, submit


def payload(operations):
    return dict(route="related", draft=1, ask=None, ops=operations)


@pytest.mark.parametrize("names", [["黄挺", "何嘉"], ["p1", "p2"]])
def test_one_wrapped_replacement_pair_has_lossless_audit(names):
    original = payload([op("members", "把黄挺换成何嘉", target="human", mode="replace", value=[names])])
    parsed = parse_operation_result(json.dumps(original, ensure_ascii=False))
    assert parsed.ops[0].value == names
    assert parsed._raw_operations == original["ops"]
    assert parsed._format_repairs == ["ops.0.value:unwrap_replacement_pair"]
    assert not parsed._raw_schema_valid
    assert "_format_repairs" not in parsed.model_dump()


@pytest.mark.parametrize("operations", [
    [op("remove", "去掉黄挺", target="human", mode="remove", value=["黄挺"])],
    [op("members", ["把黄挺换成何嘉"], target="human", mode="replace", value=["黄挺", "何嘉"])],
])
def test_exact_format_aliases_preserve_all_supplied_information(compiler, operations):
    parsed = parse_operation_result(json.dumps(payload(operations), ensure_ascii=False))
    assert parsed._format_repairs and parsed._raw_operations == operations
    ctx, draft, resolver = compiler
    text = "去掉黄挺" if operations[0]["op"] == "remove" else "把黄挺换成何嘉"
    edit, _ = compile_operations(parsed, replace(ctx, text=text), [draft], resolver)
    assert edit.action == "edit" and edit.remove_references == ["huang"]


@pytest.mark.parametrize("overrides", [
    {"value": [["黄挺", "何嘉"], ["查勇", "何嘉"]]},
    {"value": [[["黄挺", "何嘉"]]]}, {"value": [["黄挺"]]},
    {"value": [{"ref": "p1", "name": "何嘉"}, {"ref": "p2", "name": "黄挺"}]},
    {"value": [["p1", "黄挺"], ["p2", "何嘉"]]},
    {"op": "remove", "mode": "add"}, {"op": "remove", "target": "agent", "mode": "remove"},
    {"evidence": None}, {"evidence": ["把黄挺", "换成何嘉"]},
    {"evidence": {"text": "把黄挺换成何嘉"}}, {"extra": "ignored?"},
    {"target": {"id": "human"}, "value": [["黄挺", "何嘉"]]},
])
def test_ambiguous_or_missing_data_is_never_filled_or_discarded(overrides):
    operation = op("members", "把黄挺换成何嘉", target="human", mode="replace", value=["黄挺", "何嘉"])
    with pytest.raises(ValidationError):
        parse_operation_result(json.dumps(payload([{**operation, **overrides}]), ensure_ascii=False))


@pytest.mark.parametrize("text", ["不要把黄挺换成何嘉", "如果把黄挺换成何嘉", "他说把黄挺换成何嘉",
    "群名叫「把黄挺换成何嘉」", "把查勇换成何嘉"])
def test_repaired_shape_does_not_authorize_an_ungrounded_edit(compiler, text):
    ctx, draft, resolver = compiler
    original = draft.model_dump()
    parsed = parse_operation_result(json.dumps(payload([
        op("members", "把黄挺换成何嘉", target="human", mode="replace", value=[["黄挺", "何嘉"]])]), ensure_ascii=False))
    edit, _ = compile_operations(parsed, replace(ctx, text=text), [draft], resolver)
    assert edit.action == "clarify" and not edit.add_references and not edit.remove_references
    assert draft.model_dump() == original


def test_invalid_sibling_keeps_the_whole_model_batch_atomic():
    operations = [op("members", "把黄挺换成何嘉", target="human", mode="replace", value=[["黄挺", "何嘉"]]),
                  op("count", "加一个", target="agent", mode="delta", value=True)]
    with pytest.raises(ValidationError):
        parse_operation_result(json.dumps(payload(operations), ensure_ascii=False))


def test_repair_flows_through_real_interpreter_cas_and_persistence(setup, monkeypatch):
    service, context, groups = setup
    prior = seed(service, context)
    original = payload([op("members", "把韩舟换成杜妍", target="human", mode="replace", value=[["韩舟", "杜妍"]])])
    async def model(*args, **kwargs):
        return kwargs["parse_output"](json.dumps(original, ensure_ascii=False)), {"usage": {"input_tokens": 50, "output_tokens": 45}}
    monkeypatch.setattr("gmagent.group_formation.participants.run_structured_skill", model)
    current = replace(context, text="把韩舟换成杜妍", message_id="format-replace")
    edit, mode = asyncio.run(service.interpret(current, prior, route_candidates=[prior]))
    assert edit.action == "edit"
    assert edit.semantic_metrics["proposedOperations"] == original["ops"]
    assert edit.semantic_metrics["formatRepairs"] and not edit.semantic_metrics["rawSchemaValid"]
    result = service.apply(current, edit, mode, expected_revision=prior.revision, draft_id=prior.id)
    saved = service.repository.load(current)
    assert saved == result and saved.revision == prior.revision + 1
    assert {p.directory_id for p in saved.participants} == {"owner", "qa", "finance"}
    assert saved.purpose == prior.purpose and saved.display_name == prior.display_name and not groups
    assert service.apply(current, edit, mode, expected_revision=prior.revision, draft_id=prior.id) == saved
    renamed, _ = submit(service, context, "群名改为交付讨论组", "format-name")
    assert renamed.participants == saved.participants and renamed.purpose == prior.purpose


@pytest.mark.parametrize("text,value", [
    ("就是为了协调下周发布的事", "为了协调下周发布的事"),
    ("这个群就是为了协调下周发布的事", "为了协调下周发布的事"),
    ("我们主要用来协调下周发布的事", "用来协调下周发布的事"),
])
def test_complete_purpose_with_partial_intro_is_not_a_truncated_topic(compiler, text, value):
    draft = compiler[1]
    draft.purpose = ""
    draft.pending_questions = [{"field": "purpose", "revision": draft.revision}]
    edit = compile_(compiler, text, [op("set", text, target="purpose", value=value)])
    assert edit.action == "edit" and edit.purpose == "协调下周发布的事"
    assert edit.display_name is None and not edit.add_references


@pytest.mark.parametrize("text,value,current", [
    ("就是为了协调下周发布的事", "为了协调下周", True),
    ("就是为了协调下周发布的事", "为了协调下周发布的事", False),
    ("如果就是为了协调下周发布的事", "为了协调下周发布的事", True),
    ("就是为了协调下周发布的事，拉上何嘉", "为了协调下周发布的事", True),
])
def test_purpose_recovery_requires_current_question_and_entire_topic(compiler, text, value, current):
    draft = compiler[1]
    draft.purpose = ""
    draft.pending_questions = [{"field": "purpose", "revision": draft.revision if current else draft.revision - 1}]
    edit = compile_(compiler, text, [op("set", text, target="purpose", value=value)])
    assert edit.action == "clarify" and edit.purpose is None


@pytest.mark.parametrize("clause", ["先不确认建群", "建群的事等我确认", "暂时不要创建群"])
def test_deferring_creation_does_not_pause_current_readonly_review(compiler, clause):
    text = "看看名单，" + clause
    edit = compile_(compiler, text, [op("query", "看看名单", mode="status"), op("control", clause, mode="pause")])
    assert edit.action == "query" and edit.query_kind == "status" and not edit.confirm_after_edit


@pytest.mark.parametrize("clause", ["暂停建群流程", "晚点再建", "不要不确认建群"])
def test_real_pause_or_double_negative_is_not_dropped(compiler, clause):
    edit = compile_(compiler, "看看名单，" + clause,
        [op("query", "看看名单", mode="status"), op("control", clause, mode="pause")])
    assert edit.action == "clarify"


@pytest.mark.parametrize("text", ["现在还有哪些人", "看一下我的建群名单", "他们两个先别动，让我看看最终名单"])
def test_readonly_continuation_preserves_persisted_draft(setup, text):
    service, context, _ = setup
    prior = seed(service, context)
    current = replace(context, text=text, message_id="format-readonly")
    edit, complete = service.parse(current, prior)
    assert complete and edit.action == "query" and edit.query_kind == "status"
    service.apply(current, edit)
    assert service.repository.load(current) == prior


@pytest.mark.parametrize("text", ["核对好了，回到建群流程", "我核对好了，继续建群流程"])
def test_acknowledged_resume_keeps_people_and_does_not_create(setup, text):
    service, context, groups = setup
    seed(service, context)
    prior, _ = submit(service, context, "暂停建群", "format-pause")
    assert prior.dialogue_state == "paused"
    result, _ = submit(service, context, text, "format-resume")
    assert result.dialogue_state == "active" and result.participants == prior.participants
    assert result.purpose == prior.purpose and result.display_name == prior.display_name and not groups


@pytest.mark.parametrize("text", ["他说核对好了，回到建群流程", "核对好了，回到建群流程并建吧",
    "别核对好了就回到建群流程", "看一下我的建群名单，再拉何嘉", "他们两个先别动，让我看看最终名单再删韩舟"])
def test_extended_phrases_do_not_discard_unhandled_tail(setup, text):
    service, context, _ = setup
    prior = seed(service, context)
    edit, complete = service.parse(replace(context, text=text), prior)
    assert not complete
    assert service.repository.load(context) == prior


def test_evaluator_separates_raw_validity_from_repaired_workflow_success():
    from test_participant_conversations_evaluation import evaluate, scenario, turn
    operations = [op("members", "把黄挺换成何嘉", target="human", mode="replace", value=[["黄挺", "何嘉"]])]
    result = evaluate(scenario(turn("把黄挺换成何嘉", output=payload(operations),
        fields={"removeReferences": ["huang"], "addReferences": ["finance"]},
        state={"humanIds": ["owner", "cha", "finance"]}), fixture="human"))
    row = result["turns"][0]
    assert row["passed"] and row["schemaValid"] and not row["rawSchemaValid"]
    assert json.loads(row["rawOutput"])["ops"] == operations and row["formatRepairs"]
    assert result["summary"]["rawSchemaValidTurns"] == 0
    assert result["summary"]["formatRepairedPassedTurns"] == 1


@pytest.mark.parametrize("text,values", [
    ("把黄挺换成何嘉", ["何嘉", "黄挺"]),
    ("黄挺先不来了，换成何嘉", ["何嘉", "黄挺"]),
    ("用何嘉替换黄挺", ["何嘉", "黄挺"]),
    ("把黄挺换成何嘉", ["黄挺", "何嘉"]),
])
def test_replacement_roles_are_proved_by_source_not_array_order(compiler, text, values):
    edit = compile_(compiler, text, [op("members", text, target="human", mode="replace", value=values)])
    assert edit.action == "edit" and edit.remove_references == ["huang"] and edit.add_references == ["he"]
    if values[0] == "何嘉":
        assert "replacement_order_by_evidence" in edit.semantic_metrics["normalizations"]
        assert edit.semantic_operations[0]["value"] == ["黄挺", "何嘉"]


@pytest.mark.parametrize("text,values", [
    ("把黄挺换成何嘉", ["黄挺", "黄挺"]),
    ("把黄挺换成何嘉", ["何嘉", "查勇"]),
    ("黄挺先算了，聊聊何嘉的工作", ["黄挺", "何嘉"]),
    ("不要把黄挺换成何嘉", ["何嘉", "黄挺"]),
    ("把黄挺换成何嘉或查勇", ["何嘉", "黄挺"]),
])
def test_missing_ambiguous_or_negated_replacement_roles_are_not_invented(compiler, text, values):
    edit = compile_(compiler, text, [op("members", text, target="human", mode="replace", value=values)])
    assert edit.action == "clarify" and not edit.add_references and not edit.remove_references


@pytest.mark.parametrize("field", ["name", "purpose"])
def test_literal_null_field_value_is_data_not_missing(field):
    parsed = parse_operation_result(json.dumps(payload([op("set", "改为null", target=field, value="null")])))
    assert parsed.ops[0].value == "null" and not parsed._format_repairs


def test_whole_collective_pronoun_does_not_turn_policy_exclusion_into_question(compiler):
    text = "算了，不需要Agent，只保留我们几个人"
    edit = compile_(compiler, text, [op("set", text, target="agentPolicy", value="forbidden")])
    assert edit.action == "edit" and edit.agent_policy == "forbidden" and not edit.refresh_agents


@pytest.mark.parametrize("text", ["我们几个人为什么不需要Agent", "如果不需要Agent，只保留我们几个人",
    "他说不需要Agent，只保留我们几个人"])
def test_collective_policy_still_checks_modality(compiler, text):
    edit = compile_(compiler, text, [op("set", text, target="agentPolicy", value="forbidden")])
    assert edit.action == "clarify" and edit.agent_policy is None


@pytest.mark.parametrize("mode", ["pause", "cancel"])
def test_continue_review_is_not_cancel_even_if_model_calls_it_cancel(compiler, mode):
    text = "别建，我还想比较一下方案"
    edit = compile_(compiler, text, [op("control", "别建", mode=mode),
        op("query", "我还想比较一下方案", mode="compare")])
    assert edit.action == "query" and edit.query_kind == "compare"


def test_comma_width_only_uses_a_unique_existing_source_span(compiler):
    text = "真人最多两位，包括我"
    edit = compile_(compiler, text, [op("count", "真人最多两位,包括我", target="human", mode="max", value=2)])
    assert edit.action == "edit" and edit.max_humans == 2
    assert edit.semantic_operations[0]["evidence"] == text
    assert "evidence_comma_width" in edit.semantic_metrics["normalizations"]


@pytest.mark.parametrize("text,evidence", [
    ("真人最多两位，包括我", "真人最多三位,包括我"),
    ("真人最多两位，包括我", "真人最多两位;包括我"),
    ("如果真人最多两位，包括我", "真人最多两位,包括我"),
    ("真人最多两位，包括我。真人最多两位，包括我", "真人最多两位,包括我"),
])
def test_evidence_repair_does_not_change_tokens_modality_or_guess_occurrence(compiler, text, evidence):
    edit = compile_(compiler, text, [op("count", evidence, target="human", mode="max", value=2)])
    assert edit.action == "clarify" and edit.max_humans is None
