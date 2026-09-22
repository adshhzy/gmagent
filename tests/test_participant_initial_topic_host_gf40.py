"""GF40 scope and host tests; all state and fixed model output are synthetic."""
import asyncio
from copy import deepcopy
from dataclasses import replace
import json

import pytest

from gmagent.group_formation.participants import ParticipantEdit
from gmagent.group_formation.service import GroupFormationService
from gmagent.scenarios.group_formation_module import GroupFormationScenarioModule
from test_group_formation_participants import setup
from test_participant_operation_iteration import op


def module_for(service):
    return GroupFormationScenarioModule(
        GroupFormationService(None, store=service.repository.store), None,
        participant_service=service,
    )


def seed_existing(service, base, dialogue="active"):
    draft = service.apply(base, ParticipantEdit(action="start", purpose="原有目的",
        display_name="新品复盘群", add_references=["韩舟"]))
    if dialogue == "paused":
        draft = service.apply(replace(base, message_id="seed-pause"),
            ParticipantEdit(action="pause"), draft_id=draft.id, expected_revision=draft.revision)
    return draft


def output_for(text):
    return {"route": "related", "draft": None, "ask": None, "ops": [
        op("control", text, mode="start"),
        op("set", text, target="name", value="新品复盘群"),
        op("set", text, target="purpose", value="新品复盘"),
    ]}


def install_provider(monkeypatch, output):
    calls = []

    async def provider(payload, **kwargs):
        calls.append(deepcopy(payload))
        if isinstance(output, Exception):
            raise output
        return kwargs["parse_output"](json.dumps(output, ensure_ascii=False)), {}

    monkeypatch.setenv("GM_PARTICIPANT_OPERATION_PROTOCOL", "legacy")
    monkeypatch.setenv("GM_PARTICIPANT_MAX_ACTIVE_DRAFTS", "2")
    monkeypatch.setattr("gmagent.group_formation.participants.run_structured_skill", provider)
    return calls


@pytest.mark.parametrize("dialogue", ["active", "paused"])
@pytest.mark.parametrize("anchored", [False, True])
def test_existing_title_repeat_keeps_prior_fast_path_without_new_llm(setup, monkeypatch, dialogue, anchored):
    service, base, registrations = setup
    prior = seed_existing(service, base, dialogue)
    before = service.repository.load(base, prior.id).model_dump()
    context = replace(base, text="帮我建个新品复盘群", message_id="repeat-title",
        external_context={"participantReply": {"draftId": prior.id, "revision": prior.revision}} if anchored else {})
    calls = install_provider(monkeypatch, TimeoutError("must not call model"))
    edit, complete = service.parse(context, prior)
    assert complete, "The first-request-only condition must not broaden existing-draft parsing."
    assert edit.display_name == prior.display_name and edit.purpose is None
    interpreted, mode = asyncio.run(service.interpret(context, prior))
    assert mode == "deterministic" and not calls
    assert interpreted.model_dump() == edit.model_dump()
    assert service.repository.load(base, prior.id).model_dump() == before
    assert not registrations


@pytest.mark.parametrize("dialogue", ["active", "paused"])
def test_host_correlated_title_repeat_does_not_reclassify_existing_flow(setup, monkeypatch, dialogue):
    service, base, registrations = setup
    prior = seed_existing(service, base, dialogue)
    context = replace(base, text="帮我建个新品复盘群", message_id="correlated-repeat",
        external_context={"participantReply": {"draftId": prior.id, "revision": prior.revision}})
    calls = install_provider(monkeypatch, TimeoutError("must not call model"))
    module = module_for(service)
    claim = module.precheck(context)
    assert claim.action == "participant_draft" and claim.parameters["kind"] == "strong"
    response = asyncio.run(module.handle_async(context, claim))
    assert response is not None and response.route == "group_formation" and not calls
    after = service.repository.load(context, prior.id)
    assert after.purpose == prior.purpose and after.display_name == prior.display_name
    assert after.references == prior.references and len(service.repository.list_drafts(context)) == 1
    assert not registrations


@pytest.mark.parametrize("existing", [False, True])
def test_host_explicit_new_passes_none_and_invokes_single_existing_parser(setup, monkeypatch, existing):
    service, base, registrations = setup
    prior = seed_existing(service, base, "paused") if existing else None
    before = prior.model_dump() if prior else None
    text = "另外建个新品复盘群" if existing else "帮我建个新品复盘群"
    context = replace(base, text=text, message_id="host-new")
    calls = install_provider(monkeypatch, output_for(text))
    interpretation_inputs = []
    original_interpret = service.interpret

    async def inspect_interpret(context, draft, **kwargs):
        interpretation_inputs.append(draft)
        return await original_interpret(context, draft, **kwargs)

    monkeypatch.setattr(service, "interpret", inspect_interpret)
    module = module_for(service)
    claim = module.precheck(context)
    assert claim.action == "participant_draft" and claim.parameters["kind"] == "start"
    response = asyncio.run(module.handle_async(context, claim))
    assert response is not None and response.route == "group_formation"
    assert interpretation_inputs == [None] and len(calls) == 1
    saved = service.repository.load(context)
    assert saved.purpose == "新品复盘" and saved.display_name == "新品复盘群"
    assert len(service.repository.list_drafts(context)) == 1 + int(existing)
    if prior:
        assert saved.id != prior.id
        assert service.repository.load(context, prior.id).model_dump() == before
    assert not registrations


def test_host_uses_prepared_edit_without_second_parse_or_model_call(setup, monkeypatch):
    service, base, registrations = setup
    context = replace(base, text="帮我建个新品复盘群", message_id="prepared-initial")
    output = output_for(context.text)
    calls = install_provider(monkeypatch, output)
    module = module_for(service)
    # Exercise the existing semantic-initial refine contract explicitly. The
    # ordinary lexical start is independently covered by the production test.
    claim = replace(module.precheck(context), action="participant_initial", requires_llm=True)
    refined = asyncio.run(module.refine(context, claim))
    assert refined is not None and refined.parameters["kind"] == "start"
    prepared = refined.parameters["preparedEdit"]
    assert prepared.purpose == "新品复盘" and len(calls) == 1
    assert service.repository.load(context) is None

    async def forbidden(*args, **kwargs):
        pytest.fail("The prepared semantic proposal must not be parsed twice.")

    monkeypatch.setattr(service, "interpret", forbidden)
    response = asyncio.run(module.handle_async(context, refined))
    assert response.route == "group_formation" and len(calls) == 1
    saved = service.repository.load(context)
    assert saved.purpose == "新品复盘" and saved.display_name == "新品复盘群"
    assert prepared.semantic_metrics["decisionAudit"]["proposedOperations"] == output["ops"]
    assert not registrations


@pytest.mark.parametrize("existing", [False, True])
@pytest.mark.parametrize("failure", ["timeout", "invalid_schema", "unrelated", "missing_start"])
def test_strong_initial_failure_is_owned_without_partial_save_or_generic_fallback(setup, monkeypatch, existing, failure):
    service, base, registrations = setup
    prior = seed_existing(service, base, "paused") if existing else None
    before = [d.model_dump() for d in service.repository.list_drafts(base)]
    text = "另外建个新品复盘群" if existing else "帮我建个新品复盘群"
    context = replace(base, text=text, message_id="failed-host-new")
    output = output_for(text)
    if failure == "timeout":
        output = TimeoutError("synthetic parser timeout")
    elif failure == "invalid_schema":
        output["ops"].append({"op": "nonexistent"})
    elif failure == "unrelated":
        output = {"route": "unrelated", "draft": None, "ask": None, "ops": []}
    else:
        output["ops"] = output["ops"][1:]
    calls = install_provider(monkeypatch, output)
    module = module_for(service)
    claim = module.precheck(context)
    assert claim.action == "participant_draft" and claim.parameters["kind"] == "start"
    response = asyncio.run(module.handle_async(context, claim))
    assert len(calls) == 1 and response is not None
    assert response.route == "group_formation" and response.outcome == "needs_clarification"
    assert response.decision.state_effect == "none"
    assert [d.model_dump() for d in service.repository.list_drafts(context)] == before
    assert not registrations
    if prior:
        assert service.repository.load(context, prior.id).purpose == "原有目的"
