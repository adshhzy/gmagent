"""GF36: exercise precheck/refine/apply against a disposable repository."""
import asyncio
from copy import deepcopy
from dataclasses import replace
import json

import pytest

from gmagent.group_formation.continuation import route_plan
from gmagent.group_formation.participants import ParticipantFormationService, ParticipantEdit
from gmagent.group_formation.service import GroupFormationService
from gmagent.integration_store import IntegrationStore
from gmagent.scenarios.group_formation_module import GroupFormationScenarioModule
from scripts.evaluate_participant_operations import fixture_context
from scripts.evaluate_participant_conversations import _seed, RecommendationStub


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv("GM_PARTICIPANT_OPERATION_PROTOCOL", "legacy")
    monkeypatch.setenv("GM_PARTICIPANT_MAX_ACTIVE_DRAFTS", "2")
    monkeypatch.setenv("GM_GROUP_PROVISIONING_MODE", "mock")
    monkeypatch.setenv("GM_AGENT_ENVIRONMENT", "test")
    context, drafts, _ = fixture_context(dict(id="gf36", text="", fixture="human", draftAgeSeconds=0,
        draftOverrides={"dialogueState": "paused", "pendingQuestions": [], "nameSource": "explicit"}))
    calls = []
    store = IntegrationStore(tmp_path / "isolated.sqlite3")
    def register(draft):
        calls.append(draft.model_dump(mode="json", by_alias=True))
        return "mock-created-" + draft.id
    service = ParticipantFormationService(store, registrar=register, agent_resolver=RecommendationStub())
    _seed(service, context, drafts)
    module = GroupFormationScenarioModule(GroupFormationService(None, store=store), None, participant_service=service)
    return context, service, module, calls


def proposal(text, op="query", mode="status", *, draft=1):
    return {"route": "related", "draft": draft, "ask": None,
            "ops": [{"op": op, "target": None, "mode": mode, "value": None, "evidence": text}]}


def drive(setup, monkeypatch, text, output, before_handle=None):
    base, service, module, registrations = setup
    context = replace(base, text=text)
    calls = []
    original = deepcopy(output)
    async def caller(payload, **kwargs):
        calls.append(deepcopy(payload))
        if isinstance(output, Exception):
            raise output
        if isinstance(output, ParticipantEdit):
            return output, {}
        return kwargs["parse_output"](json.dumps(output, ensure_ascii=False)), {}
    monkeypatch.setattr("gmagent.group_formation.participants.run_structured_skill", caller)
    async def run():
        claim = module.precheck(context)
        assert claim is not None
        refined = await module.refine(context, claim) if claim.requires_llm else claim
        if before_handle:
            before_handle(refined)
        result = await module.handle_async(context, refined) if refined else None
        return claim, refined, result
    claim, refined, result = asyncio.run(run())
    if not isinstance(output, (Exception, ParticipantEdit)):
        assert output == original
    return context, calls, claim, refined, result


@pytest.mark.parametrize("dialogue", ["active", "paused", "expired"])
def test_start_word_collision_reaches_one_parser_and_query_is_readonly(setup, monkeypatch, dialogue):
    base, service, _, registrations = setup
    draft = service.repository.load(base)
    draft.dialogue_state = "active" if dialogue == "expired" else dialogue
    if dialogue == "expired":
        draft.last_related_at -= 3600
    service.repository.mutate(replace(base, message_id="state"), lambda _: draft)
    before = service.repository.load(base).model_dump()
    text = "先给我看看刚才暂停的那个建群草稿"
    _, calls, claim, refined, result = drive(setup, monkeypatch, text, proposal(text))
    assert claim.requires_llm and claim.parameters["routeReason"] == "single_draft_start_collision"
    assert len(calls) == 1 and result is not None
    assert refined.parameters["preparedEdit"].action == "query"
    assert service.repository.load(base).model_dump() == before
    assert registrations == []


@pytest.mark.parametrize("mode,action,new_count,created", [
    ("resume", "show", 1, 0), ("start", "start", 2, 0), ("create", "confirm", 1, 1)])
def test_same_input_different_model_decisions_are_not_reinterpreted(setup, monkeypatch, mode, action, new_count, created):
    base, service, _, registrations = setup
    before = service.repository.load(base)
    text = "先给我看看刚才暂停的那个建群草稿"
    _, calls, _, refined, _ = drive(setup, monkeypatch, text,
        proposal(text, "control", mode, draft=None if mode == "start" else 1))
    assert len(calls) == 1
    assert refined.parameters["preparedEdit"].action == action
    drafts = service.repository.list_drafts(base)
    assert len(drafts) == new_count and len(registrations) == created
    if mode == "start":
        latest = service.repository.load(base)
        assert latest.id != before.id and latest.purpose != before.purpose
        assert {p.directory_id for p in latest.participants} == {"owner"}
        assert service.repository.load(base, before.id).model_dump() == before.model_dump()
    elif mode == "resume":
        latest = service.repository.load(base)
        assert latest.id == before.id and latest.dialogue_state == "active"
        assert latest.purpose == before.purpose and latest.references == before.references
    else:
        assert registrations[0]["id"] == before.id
        assert {p["directoryId"] for p in registrations[0]["participants"]} == {"owner", "huang", "cha"}


def test_unrelated_falls_through_without_writes_or_lease_extension(setup, monkeypatch):
    base, service, _, registrations = setup
    before = service.repository.load(base).model_dump()
    _, calls, _, refined, result = drive(setup, monkeypatch, "建群这个词是什么意思",
        {"route": "unrelated", "draft": None, "ask": None, "ops": []})
    assert len(calls) == 1 and refined is None and result is None
    assert service.repository.load(base).model_dump() == before and not registrations


@pytest.mark.parametrize("output", [TimeoutError(), {"route": "related", "draft": 1, "ops": [{"op": "bogus"}]}])
def test_parse_failure_is_not_unrelated_and_never_registers(setup, monkeypatch, output):
    base, service, _, registrations = setup
    before = service.repository.load(base)
    _, calls, _, refined, result = drive(setup, monkeypatch, "先给我看看刚才暂停的那个建群草稿", output)
    assert len(calls) == 1 and refined is not None and result is not None
    after = service.repository.load(base)
    assert after.purpose == before.purpose and after.participants == before.participants
    assert after.model_dump() == before.model_dump()
    assert len(service.repository.list_drafts(base)) == 1 and not registrations


@pytest.mark.parametrize("ask", ["draft", "control", "too_complex"])
def test_unaddressed_clarification_does_not_bind_pending_to_old_draft(setup, monkeypatch, ask):
    base, service, _, _ = setup
    before = service.repository.load(base).model_dump()
    output = {"route": "ambiguous", "draft": None, "ask": ask, "ops": []}
    _, calls, _, refined, result = drive(setup, monkeypatch, "先给我看看刚才暂停的那个建群草稿", output)
    assert len(calls) == 1 and refined.action == "participant_ambiguity"
    assert service.repository.load(base).model_dump() == before
    audit = result.compatibility_payload["participantDecisionRejection"]
    assert audit["proposedRoute"] == "ambiguous" and audit["executedOperations"] == []
    assert audit["rejectionCode"] == "unbound_start_collision"


def test_multiple_drafts_still_require_disambiguation(setup):
    base, service, _, _ = setup
    first = service.repository.load(base)
    second = first.model_copy(update={"id": "draft-second", "display_name": "别的草稿"}, deep=True)
    service.repository.mutate(replace(base, message_id="second"), lambda _: second)
    plan = route_plan(service, replace(base, text="先给我看看刚才暂停的那个建群草稿"))
    assert plan["kind"] == "ambiguity"


@pytest.mark.parametrize("text", ["谢谢", "今天午饭吃什么好"])
def test_dormant_chitchat_does_not_enter_new_branch(setup, text):
    base, service, _, _ = setup
    assert route_plan(service, replace(base, text=text)) is None


def test_foreign_card_is_rejected_before_model(setup):
    base, service, _, _ = setup
    context = replace(base, text="看看建群草稿", external_context={"participantReply": {"draftId": "foreign"}})
    assert route_plan(service, context)["kind"] == "ambiguity"


def test_legacy_adapter_start_is_not_changed_into_edit(setup, monkeypatch):
    base, service, _, _ = setup
    output = ParticipantEdit(action="start", purpose="新主题")
    _, calls, _, refined, _ = drive(setup, monkeypatch, "先给我看看刚才暂停的那个建群草稿", output)
    assert len(calls) == 1 and output.action == "start"
    assert refined.parameters["preparedEdit"].action == "start"
    assert len(service.repository.list_drafts(base)) == 2


def test_capacity_is_rechecked_after_model_without_changing_proposal(setup, monkeypatch):
    base, service, _, registrations = setup
    def concurrent_resume(_):
        current = service.repository.load(base)
        current.dialogue_state = "active"
        service.repository.mutate(replace(base, message_id="concurrent-resume"), lambda _: current)
        monkeypatch.setenv("GM_PARTICIPANT_MAX_ACTIVE_DRAFTS", "1")
    text = "先给我看看刚才暂停的那个建群草稿"
    _, calls, _, refined, result = drive(setup, monkeypatch, text,
        proposal(text, "control", "start", draft=None), before_handle=concurrent_resume)
    assert len(calls) == 1 and result is not None
    assert refined.parameters["preparedEdit"].action == "start"
    assert len(service.repository.list_drafts(base)) == 1 and not registrations
    audit = result.compatibility_payload["participantDecisionRejection"]
    assert audit["proposedAction"] == "start" and audit["rejectionCode"] == "active_draft_limit"
    assert audit["executedOperations"] == [] and audit["approvedOperations"] == []


def test_concurrent_revision_rejects_whole_resume_without_retry(setup, monkeypatch):
    base, service, _, _ = setup
    def concurrent_edit(_):
        current = service.repository.load(base)
        current.revision += 1
        current.display_name = "并发的新名字"
        service.repository.mutate(replace(base, message_id="concurrent-edit"), lambda _: current)
    text = "先给我看看刚才暂停的那个建群草稿"
    _, calls, _, refined, result = drive(setup, monkeypatch, text,
        proposal(text, "control", "resume"), before_handle=concurrent_edit)
    latest = service.repository.load(base)
    assert len(calls) == 1 and result is not None
    assert refined.parameters["preparedEdit"].action == "show"
    assert latest.display_name == "并发的新名字" and latest.dialogue_state == "paused"


def test_initial_claim_does_not_promote_legacy_edit_to_start(setup, monkeypatch):
    base, service, _, _ = setup
    before = service.repository.load(base).model_dump()
    output = ParticipantEdit(action="edit", purpose="模型只有修改没有新建")
    # Exercise the compatibility adapter explicitly, not the pre-model fast path.
    monkeypatch.setattr(service, "parse", lambda *args: (ParticipantEdit(action="edit"), False))
    _, calls, _, _, result = drive(setup, monkeypatch, "另外建个群来共同解决较复杂的长期协作问题可以吗", output)
    assert len(calls) == 1 and output.action == "edit"
    assert service.repository.load(base).model_dump() == before
    audit = result.compatibility_payload["participantDecisionRejection"]
    assert audit["proposedAction"] == "edit" and audit["rejectionCode"] == "initial_start_required"
    assert audit["executedOperations"] == []


def test_initial_model_start_is_not_reclassified_by_original_words(setup, monkeypatch):
    base, service, module, _ = setup
    text = "先给我看看刚才暂停的那个建群草稿"
    context = replace(base, text=text)
    claim = replace(module.precheck(context), action="participant_initial", requires_llm=True)
    proposal_edit = ParticipantEdit(action="start", purpose="模型的提案")
    async def interpret(*args, **kwargs):
        return proposal_edit, "llm"
    monkeypatch.setattr(service, "interpret", interpret)
    async def run():
        refined = await module.refine(context, claim)
        assert refined.action == "participant_draft" and refined.parameters["preparedEdit"] is proposal_edit
        await module.handle_async(context, refined)
    asyncio.run(run())
    assert proposal_edit.action == "start" and len(service.repository.list_drafts(base)) == 2


def test_old_card_is_rejected_without_model_or_registration(setup, monkeypatch):
    base, service, module, registrations = setup
    draft = service.repository.load(base)
    before = draft.model_dump()
    base = replace(base, external_context={"participantReply": {"draftId": draft.id, "revision": draft.revision-1}})
    _, calls, _, _, _ = drive((base, service, module, registrations), monkeypatch,
        "先给我看看刚才暂停的那个建群草稿", proposal("确认建群", "control", "create"))
    assert calls == [] and registrations == []
    assert service.repository.load(base).model_dump() == before
