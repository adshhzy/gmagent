"""GF40 initial-topic handoff; fixed proposals are not model-accuracy evidence.

The whole original utterance reaches the existing parser once. Later turns use
the real saved predecessor, and only a separate card callback may register.
"""
import asyncio
from copy import deepcopy
from dataclasses import replace
import json

import pytest

from gmagent.group_formation.participants import ParticipantEdit
from test_group_formation_participants import setup
from test_participant_operation_iteration import op


IMPLICIT_TOPICS = [
    ("帮我建个新品复盘群", "新品复盘群", "新品复盘"),
    ("建一个LLM辅助智能驾驶讨论群", "LLM辅助智能驾驶讨论群", "LLM辅助智能驾驶讨论"),
    ("创建一个采购协调群", "采购协调群", "采购协调"),
    ("组建一个质量复盘群", "质量复盘群", "质量复盘"),
    ("帮我建个销售分析群，拉上韩舟", "销售分析群", "销售分析"),
    ("建一个新品复盘群，人数上限为3人", "新品复盘群", "新品复盘"),
]


def model_result(operations, *, route="related", draft=None):
    return {"route": route, "draft": draft, "ask": None, "ops": operations}


def install_model(monkeypatch, service, context, output):
    calls = []
    original = deepcopy(output)

    async def caller(payload, **kwargs):
        calls.append((deepcopy(payload), kwargs))
        # The shortcut proposal is not persisted before semantic interpretation.
        assert service.repository.load(context) is None
        if isinstance(output, Exception):
            raise output
        return kwargs["parse_output"](json.dumps(output, ensure_ascii=False)), {}

    monkeypatch.setenv("GM_PARTICIPANT_OPERATION_PROTOCOL", "legacy")
    monkeypatch.setenv("GM_PARTICIPANT_GENERATION_PROFILE", "baseline")
    monkeypatch.setenv("GM_PARTICIPANT_LIFECYCLE_GUIDANCE", "baseline")
    monkeypatch.setenv("GM_PARTICIPANT_REQUESTER_CONTEXT", "baseline")
    monkeypatch.setenv("GM_PARTICIPANT_OPERATION_MAX_OUTPUT_TOKENS", "1024")
    monkeypatch.setattr("gmagent.group_formation.participants.run_structured_skill", caller)
    return calls, original


@pytest.mark.parametrize("text,name,purpose", IMPLICIT_TOPICS)
def test_implicit_initial_topic_is_not_claimed_complete_by_title_only(setup, text, name, purpose):
    service, base, registrations = setup
    context = replace(base, text=text)
    edit, complete = service.parse(context, None)
    assert not complete, "An implicit title cannot prove the topic was handled."
    # Pre-parser does not solve the missing semantic slot itself.
    assert edit.display_name == name and edit.purpose is None
    assert service.repository.load(context) is None and not registrations


@pytest.mark.parametrize("text,name,purpose", IMPLICIT_TOPICS[:2])
def test_initial_topic_one_parser_then_real_rename_add_query_and_card(setup, monkeypatch, text, name, purpose):
    service, base, registrations = setup
    context = replace(base, text=text, message_id="topic-start")
    output = model_result([op("control", text, mode="start"),
        op("set", text, target="name", value=name),
        op("set", text, target="purpose", value=purpose)])
    calls, original = install_model(monkeypatch, service, context, output)
    edit, mode = asyncio.run(service.interpret(context, None))
    assert len(calls) == 1 and mode.startswith("llm")
    assert calls[0][0]["text"] == text
    assert calls[0][1]["max_output_tokens"] == 1024
    assert calls[0][1]["retry_limit"] == 0
    assert output == original
    assert edit.semantic_metrics["decisionAudit"]["proposedOperations"] == output["ops"]
    draft = service.apply(context, edit, mode)
    assert draft.display_name == name and draft.purpose == purpose
    assert not registrations and not draft.pending_requirements

    for index, (utterance, expected_name, expected_ids) in enumerate([
        ("群名改为联合工作群", "联合工作群", {"owner"}),
        ("拉上韩舟和何嘉", "联合工作群", {"owner", "supply", "finance"}),
        ("看看名单", "联合工作群", {"owner", "supply", "finance"}),
    ], 1):
        current = replace(context, text=utterance, message_id=f"topic-followup-{index}")
        prior = service.repository.load(current, draft.id)
        before = prior.model_dump()
        next_edit, next_mode = asyncio.run(service.interpret(current, prior))
        assert next_mode == "deterministic" and len(calls) == 1
        draft = service.apply(current, next_edit, next_mode,
                              draft_id=prior.id, expected_revision=prior.revision)
        persisted = service.repository.load(current, prior.id)
        assert persisted.display_name == expected_name and persisted.purpose == purpose
        assert {p.directory_id for p in persisted.participants} == expected_ids
        assert not persisted.pending_requirements and not registrations
        if next_edit.action == "query":
            assert persisted.model_dump() == before

    confirmation = replace(context, text="确认建群", message_id="topic-text-confirm")
    prior = service.repository.load(confirmation, draft.id)
    before = prior.model_dump()
    confirm, confirm_mode = asyncio.run(service.interpret(confirmation, prior))
    response = service.apply(confirmation, confirm, confirm_mode,
                             draft_id=prior.id, expected_revision=prior.revision)
    assert "请在卡片上点击确认建群" in response.operation_notice
    assert service.repository.load(confirmation, prior.id).model_dump() == before
    assert not registrations and len(calls) == 1
    created = service.confirm_from_card(context, draft_id=prior.id,
        expected_revision=prior.revision, operation_id="topic-explicit-card-click")
    assert created.status == "created" and len(registrations) == 1
    registered = next(iter(registrations.values()))
    assert registered["display_name"] == "联合工作群" and registered["purpose"] == purpose
    assert {p["directory_id"] for p in registered["participants"]} == {"owner", "supply", "finance"}
    assert not registered["pending_requirements"]


@pytest.mark.parametrize("text,name,purpose", [
    ("建个群，群名叫A组", "A组", ""),
    ("建个群，群名叫新品复盘群", "新品复盘群", ""),
    ("建个群，群名叫『LLM辅助智能驾驶讨论群』", "LLM辅助智能驾驶讨论群", ""),
    ("建个群", None, ""),
    ("建一个群", None, ""),
    ("建群用于采购协调", None, "采购协调"),
    ("建个群讨论新品复盘", None, "讨论新品复盘"),
    ("建个新品复盘群，讨论新品复盘", "新品复盘群", "讨论新品复盘"),
])
def test_no_global_purpose_requirement_or_extra_call_for_complete_shortcuts(setup, monkeypatch, text, name, purpose):
    service, base, registrations = setup
    context = replace(base, text=text)

    async def forbidden(*args, **kwargs):
        pytest.fail("This complete shortcut must not gain a semantic call.")

    monkeypatch.setattr("gmagent.group_formation.participants.run_structured_skill", forbidden)
    edit, mode = asyncio.run(service.interpret(context, None))
    assert mode == "deterministic" and (edit.purpose or "") == purpose
    if name is not None:
        assert edit.display_name == name and edit.name_source == "explicit"
    draft = service.apply(context, edit, mode)
    assert draft.purpose == purpose and not registrations


def test_explicit_name_only_can_complete_as_human_group_without_purpose(setup, monkeypatch):
    service, base, registrations = setup
    context = replace(base, text="建个群，群名叫新品复盘群，拉上韩舟", message_id="name-only")
    edit, complete = service.parse(context, None)
    assert complete and edit.purpose is None and edit.display_name == "新品复盘群"
    draft = service.apply(context, edit)
    assert draft.purpose == "" and draft.status == "ready"
    created = service.confirm_from_card(context, draft_id=draft.id,
        expected_revision=draft.revision, operation_id="name-only-card")
    assert created.status == "created" and len(registrations) == 1
    assert next(iter(registrations.values()))["purpose"] == ""


@pytest.mark.parametrize("old_purpose", ["", "既有独立用途"])
def test_existing_draft_rename_does_not_infer_topic_from_new_name(setup, monkeypatch, old_purpose):
    service, context, registrations = setup
    prior = service.apply(context, ParticipantEdit(action="start", purpose=old_purpose,
        display_name="原来的群", add_references=["韩舟"]))
    current = replace(context, text="群名改为新品复盘群", message_id="existing-rename")

    async def forbidden(*args, **kwargs):
        pytest.fail("An explicit single-field rename keeps its existing shortcut.")

    monkeypatch.setattr("gmagent.group_formation.participants.run_structured_skill", forbidden)
    edit, mode = asyncio.run(service.interpret(current, prior))
    assert mode == "deterministic" and edit.purpose is None
    saved = service.apply(current, edit, mode, draft_id=prior.id, expected_revision=prior.revision)
    assert saved.display_name == "新品复盘群" and saved.purpose == old_purpose
    assert saved.references == prior.references and not registrations


@pytest.mark.parametrize("failure", [TimeoutError(), ValueError("synthetic invalid output")])
def test_failed_initial_model_never_saves_preparser_name_or_infers_purpose(setup, monkeypatch, failure):
    service, base, registrations = setup
    context = replace(base, text="帮我建个新品复盘群")
    calls, _ = install_model(monkeypatch, service, context, failure)
    edit, mode = asyncio.run(service.interpret(context, None))
    assert len(calls) == 1 and edit.action == "clarify" and mode == "llm_unavailable"
    assert edit.display_name is None and edit.purpose is None and not edit.semantic_operations
    saved = service.apply(context, edit, mode)
    assert saved.purpose == "" and saved.display_name != "新品复盘群"
    assert not registrations


@pytest.mark.parametrize("variant", ["omit_purpose", "literal_wrong_fields", "unrelated", "omit_start", "invalid_sibling"])
def test_model_semantics_are_not_corrected_from_initial_rule_guess(setup, monkeypatch, variant):
    service, base, registrations = setup
    text = "建一个LLM辅助智能驾驶讨论群"
    context = replace(base, text=text)
    operations = [op("control", text, mode="start"),
        op("set", text, target="name", value="LLM辅助智能驾驶讨论群")]
    if variant == "literal_wrong_fields":
        # Protocol-valid but semantically wrong. This test verifies fidelity,
        # not correct understanding of the user's intended group purpose.
        operations[1]["value"] = "智能驾驶"
        operations.append(op("set", text, target="purpose", value="LLM"))
    if variant == "omit_start":
        operations = operations[1:]
    if variant == "invalid_sibling":
        operations.append(op("set", text, target="purpose", value=3))
    output = model_result([] if variant == "unrelated" else operations,
                          route="unrelated" if variant == "unrelated" else "related")
    calls, original = install_model(monkeypatch, service, context, output)
    edit, mode = asyncio.run(service.interpret(context, None))
    assert len(calls) == 1 and output == original
    assert edit.semantic_metrics["decisionAudit"]["proposedOperations"] == output["ops"]
    if variant == "unrelated":
        assert edit.action == "ignore" and service.repository.load(context) is None
    elif variant in {"omit_start", "invalid_sibling"}:
        assert edit.action == "clarify" and not edit.semantic_operations
        assert edit.purpose is None and edit.display_name is None
        saved = service.apply(context, edit, mode)
        assert saved.purpose == "" and saved.display_name != "LLM辅助智能驾驶讨论群"
    else:
        saved = service.apply(context, edit, mode)
        if variant == "omit_purpose":
            assert saved.display_name == "LLM辅助智能驾驶讨论群" and saved.purpose == ""
        else:
            assert saved.display_name == "智能驾驶" and saved.purpose == "LLM"
    assert not registrations


def test_force_mock_implicit_topic_does_not_execute_partial_deterministic_title(setup):
    service, base, registrations = setup
    context = replace(base, text="帮我建个新品复盘群")
    edit, mode = asyncio.run(service.interpret(context, None, force_mock=True))
    assert edit.action == "clarify" and mode == "mock_clarification"
    assert edit.purpose is None and edit.display_name is None
    assert service.continuation_metrics["llmCalls"] == 0
    assert service.repository.load(context) is None and not registrations
