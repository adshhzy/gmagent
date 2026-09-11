"""IM-boundary tests for trusted replies, semantic edits and safe fallthrough."""
from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, patch

import pytest

from gmagent.group_formation.participants import ParticipantEdit
from gmagent.group_formation.continuation import reply_binding, route_plan
from gmagent.integration_schema import IMMessageEvent
from test_group_formation_participants_core import core_fixture, event


def message(index, text, *, reply=None, requester="owner", group="people-source", live_parse=False):
    payload = event(index, text).model_dump(by_alias=True)
    payload["conversation"]["id"] = group
    payload["content"]["replyToMessageId"] = reply
    if requester != "owner":
        payload["sender"] = {"id": requester, "displayName": "何嘉", "actorType": "human"}
    payload["forceMock"] = not live_parse
    return IMMessageEvent.model_validate(payload)


def card_id(core, response):
    rows = core.store.list_outbox(group_key=response["group"]["groupKey"], status=None)
    candidates = [row for row in rows if row["id"] in response["emittedOutboxIds"]
                  and row["payload"].get("groupDraft")]
    assert len(candidates) == 1
    return "im:" + candidates[0]["id"]


def stored(core, response, original_event, draft_id=None):
    runtime = core.get_runtime(response["group"]["groupKey"])
    context = core._scenario_dispatch_context(runtime, original_event)
    return core.participant_formation_service.repository.load(context, draft_id)


def test_trusted_current_card_reply_resolves_draft_and_edits_members(tmp_path, monkeypatch):
    core = core_fixture(tmp_path, monkeypatch)

    async def run():
        start = message(1, "拉韩舟、何嘉建一个销售复盘群")
        first = await core.ingest_group_formation_event(start)
        draft = first["analysis"]["groupDraft"]
        answer = message(2, "去掉何嘉", reply=card_id(core, first))
        runtime = core.get_runtime(first["group"]["groupKey"])
        context = core._scenario_dispatch_context(runtime, answer)
        assert context.external_context["participantReply"]["draftId"] == draft["id"]
        assert context.external_context["participantReply"]["revision"] == draft["revision"]
        result = await core.ingest_group_formation_event(answer)
        updated = result["analysis"]["groupDraft"]
        assert updated["id"] == draft["id"] and updated["revision"] > draft["revision"]
        assert {p["directoryId"] for p in updated["participants"]} == {"owner", "supply"}

    asyncio.run(run())


def test_old_card_confirmation_does_not_execute_or_change_current_revision(tmp_path, monkeypatch):
    core = core_fixture(tmp_path, monkeypatch)

    async def run():
        start = message(1, "拉韩舟、何嘉建一个销售复盘群")
        first = await core.ingest_group_formation_event(start)
        old_card = card_id(core, first)
        latest = await core.ingest_group_formation_event(message(2, "去掉何嘉"))
        before = stored(core, latest, start).model_dump()
        result = await core.ingest_group_formation_event(message(3, "确认建群", reply=old_card))
        current = result["analysis"]["groupDraft"]
        assert current["status"] != "created" and not current["groupKey"]
        assert any("旧版" in item for item in current["issues"])
        assert stored(core, latest, start).model_dump() == before

    asyncio.run(run())


@pytest.mark.parametrize("foreign_scope", ["actor", "group"])
def test_foreign_card_cannot_mutate_either_requesters_local_draft(tmp_path, monkeypatch, foreign_scope):
    core = core_fixture(tmp_path, monkeypatch)

    async def run():
        original_event = message(1, "拉韩舟、何嘉建一个销售复盘群")
        original = await core.ingest_group_formation_event(original_event)
        requester = "finance" if foreign_scope == "actor" else "owner"
        group = "other-source" if foreign_scope == "group" else "people-source"
        local_event = message(2, "拉韩舟建一个成本复盘群", requester=requester, group=group)
        local = await core.ingest_group_formation_event(local_event)
        original_before = stored(core, original, original_event).model_dump()
        local_before = stored(core, local, local_event).model_dump()
        attempted = message(3, "去掉韩舟", requester=requester, group=group, reply=card_id(core, original))
        await core.ingest_group_formation_event(attempted)
        assert stored(core, original, original_event).model_dump() == original_before
        assert stored(core, local, local_event).model_dump() == local_before

    asyncio.run(run())


def test_explicit_group_name_updates_older_draft_without_touching_newer_draft(tmp_path, monkeypatch):
    core = core_fixture(tmp_path, monkeypatch)

    async def run():
        origin = message(1, "拉韩舟、何嘉建一个销售复盘群")
        first = await core.ingest_group_formation_event(origin)
        first_id = first["analysis"]["groupDraft"]["id"]
        second = await core.ingest_group_formation_event(message(2, "另外拉韩舟、何嘉建一个成本复盘群"))
        second_id = second["analysis"]["groupDraft"]["id"]
        second_before = stored(core, second, origin, second_id).model_dump()
        result = await core.ingest_group_formation_event(message(3, "销售复盘群，去掉何嘉"))
        updated = result["analysis"]["groupDraft"]
        assert updated["id"] == first_id != second_id
        assert {p["directoryId"] for p in updated["participants"]} == {"owner", "supply"}
        assert stored(core, second, origin, second_id).model_dump() == second_before

    asyncio.run(run())


def test_semantic_agent_choice_is_one_llm_edit_and_never_creates_group(tmp_path, monkeypatch):
    core = core_fixture(tmp_path, monkeypatch)
    calls = []

    async def choose(request, **kwargs):
        calls.append(request)
        return ParticipantEdit(action="edit",
            selected_agent_proposal=1, selection_evidence="数据分析"), {}

    monkeypatch.setattr("gmagent.group_formation.participants.run_structured_skill", choose)

    async def run():
        first = await core.ingest_group_formation_event(message(1, "拉韩舟建一个复盘群，加入数据分析Agent"))
        original = first["analysis"]["groupDraft"]
        proposal = original["agentRecommendation"]["recommendations"][0]
        result = await core.ingest_group_formation_event(message(2, "就用第一套能做数据分析的那个", live_parse=True))
        selected = result["analysis"]["groupDraft"]
        assert selected["selectedAgentRecommendationId"] == proposal["id"]
        assert selected["selectedAgentIds"] == [agent["agentId"] for agent in proposal["agents"]]
        assert selected["status"] == "ready" and selected["groupKey"] is None
        assert all(p["invitationStatus"] == "not_sent" for p in selected["participants"])
        assert len(calls) == 1
        assert selected["agentRecommendation"] == original["agentRecommendation"]

    asyncio.run(run())


def test_llm_cannot_convert_semantic_choice_into_creation_authority(tmp_path, monkeypatch):
    core = core_fixture(tmp_path, monkeypatch)

    async def overreach(request, **kwargs):
        return ParticipantEdit(action="confirm"), {}

    monkeypatch.setattr("gmagent.group_formation.participants.run_structured_skill", overreach)

    async def run():
        start = message(1, "拉韩舟、何嘉建一个销售复盘群")
        first = await core.ingest_group_formation_event(start)
        result = await core.ingest_group_formation_event(message(2, "就照刚才讨论的来吧", live_parse=True))
        updated = result["analysis"]["groupDraft"]
        assert updated["status"] != "created" and not updated["groupKey"]
        assert {p["directoryId"] for p in updated["participants"]} == {"owner", "supply", "finance"}
        assert all(p["invitationStatus"] == "not_sent" for p in updated["participants"])

    asyncio.run(run())


def test_parser_timeout_is_uncertain_not_a_proof_of_unrelated_chat(tmp_path, monkeypatch):
    core = core_fixture(tmp_path, monkeypatch)
    calls = []

    async def timeout(request, **kwargs):
        calls.append(request)
        raise asyncio.TimeoutError()

    monkeypatch.setattr("gmagent.group_formation.participants.run_structured_skill", timeout)

    async def run():
        start = message(1, "拉韩舟、何嘉建一个销售复盘群")
        first = await core.ingest_group_formation_event(start)
        before = stored(core, first, start).model_dump()
        fallback = AsyncMock(return_value={"fallback": True})
        with patch.object(core, "ingest_im_event", fallback):
            weak = await core.ingest_group_formation_event(
                message(2, "午饭就吃面条吧", live_parse=True), fallback_to_core=True)
        assert weak["handled"] is True
        assert weak["analysis"]["groupDraft"]["routingTrace"]["failureCategory"] == "TimeoutError"
        assert fallback.await_count == 0
        assert stored(core, first, start).model_dump() == before
        with patch.object(core, "ingest_im_event", side_effect=AssertionError("strong failure must stay in formation")):
            strong = await core.ingest_group_formation_event(
                message(3, "那几位先等等，我还要想一想", reply=card_id(core, first), live_parse=True),
                fallback_to_core=True,
            )
        assert strong["handled"] is True
        final = stored(core, first, start)
        assert final.status != "created" and final.group_key is None
        assert [p.model_dump() for p in final.participants] == before["participants"]
        assert final.last_related_at == before["last_related_at"]
        assert len(calls) == 2

    asyncio.run(run())


def test_old_source_message_confirmation_is_revision_fenced(tmp_path, monkeypatch):
    core = core_fixture(tmp_path, monkeypatch)

    async def run():
        start = message(1, "拉韩舟、何嘉建一个销售复盘群")
        first = await core.ingest_group_formation_event(start)
        await core.ingest_group_formation_event(message(2, "去掉何嘉"))
        before = stored(core, first, start).model_dump()
        result = await core.ingest_group_formation_event(message(3, "确认建群", reply=start.message_id))
        current = result["analysis"]["groupDraft"]
        assert any("旧版" in item for item in current["issues"])
        assert current["status"] != "created" and current["groupKey"] is None
        assert stored(core, first, start).model_dump() == before

    asyncio.run(run())


@pytest.mark.parametrize("payload", [
    {"content": "午饭可选面条或者米饭"},
    {"content": "请选择旧版Agent方案", "groupFormationSession": {"sessionId": "gfs_other", "revision": 1}},
])
def test_valid_other_outbox_reply_is_not_captured_by_participant_module(tmp_path, monkeypatch, payload):
    core = core_fixture(tmp_path, monkeypatch)

    async def run():
        start = message(1, "拉韩舟、何嘉建一个销售复盘群")
        first = await core.ingest_group_formation_event(start)
        group_key = first["group"]["groupKey"]
        # Seed a host-authored ordinary/legacy reply in this isolated fixture DB.
        with core.store._connection() as connection:
            connection.execute("""INSERT INTO outbox
                (id,group_key,channel,event_type,payload_json,created_at,updated_at)
                VALUES (?,?,?,?,?,?,?)""", ("out_other_reply", group_key, "im", "gm.reply",
                json.dumps(payload), "2026-09-09T00:00:00Z", "2026-09-09T00:00:00Z"))
        assert reply_binding(core.store, group_key, "im:out_other_reply") == {"kind": "other"}
        reply = message(2, "去掉韩舟", reply="im:out_other_reply")
        runtime = core.get_runtime(group_key)
        context = core._scenario_dispatch_context(runtime, reply)
        assert context.external_context["participantReply"] == {"kind": "other"}
        assert route_plan(core.participant_formation_service, context) is None
        assert core.participant_formation_service.continuation_metrics["llmCalls"] == 0

    asyncio.run(run())


@pytest.mark.parametrize("parsed_action", ["edit", "clarify"])
def test_new_request_llm_edit_creates_separate_draft_but_clarify_does_not(tmp_path, monkeypatch, parsed_action):
    core = core_fixture(tmp_path, monkeypatch)
    calls = []

    async def interpret_new_request(request, **kwargs):
        calls.append(request)
        return (ParticipantEdit(action="edit", add_references=["韩舟"],
                    display_name="数据复盘群", purpose="数据复盘")
                if parsed_action == "edit" else ParticipantEdit(action="clarify")), {}

    monkeypatch.setattr("gmagent.group_formation.participants.run_structured_skill", interpret_new_request)

    async def run():
        start = message(1, "拉韩舟、何嘉建一个销售复盘群")
        first = await core.ingest_group_formation_event(start)
        original_id = first["analysis"]["groupDraft"]["id"]
        before = stored(core, first, start, original_id).model_dump()
        result = await core.ingest_group_formation_event(
            message(2, "另外帮忙建一个数据复盘群，只要韩舟", live_parse=True))
        runtime = core.get_runtime(first["group"]["groupKey"])
        context = core._scenario_dispatch_context(runtime, start)
        drafts = core.participant_formation_service.repository.list_drafts(context)
        assert len(calls) == 1
        assert stored(core, first, start, original_id).model_dump() == before
        if parsed_action == "edit":
            new_draft = result["analysis"]["groupDraft"]
            assert new_draft["id"] != original_id and len(drafts) == 2
            assert {p["directoryId"] for p in new_draft["participants"]} == {"owner", "supply"}
            assert new_draft["purpose"] == "数据复盘" and new_draft["status"] != "created"
        else:
            assert len(drafts) == 1 and drafts[0].id == original_id
            assert result["analysis"].get("groupDraft") is None
            assert result["analysis"]["specialScenarioOutcome"] == "needs_clarification"

    asyncio.run(run())
