"""Replay the September 10 failure sequence at the IM boundary, in temp DBs.

The semantic provider is stubbed; routing, draft writes, recommendations, reset
and outbox are real local components. These are not live model-quality scores.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from unittest.mock import patch

import pytest

from gmagent.group_formation.participant_operations import OperationResult
from gmagent.integration_schema import IMMessageEvent
from test_group_formation_participants_core import core_fixture
from test_participant_continuation_integration import message, stored


def utterance(index, text, *, live=False):
    payload = message(index, text, live_parse=live).model_dump(by_alias=True)
    payload["members"].append({"id": "operations", "displayName": "程雨-门店运营", "actorType": "human"})
    payload["timestamp"] = datetime.now(timezone.utc).isoformat()
    return IMMessageEvent.model_validate(payload)


def age_draft(core, response, origin):
    draft = stored(core, response, origin)
    draft.last_related_at -= 600
    payload = draft.model_dump_json(by_alias=True)
    with core.store._connection() as connection:
        connection.execute("UPDATE participant_draft_sessions SET payload_json=? WHERE draft_id=?", (payload, draft.id))
        connection.execute("UPDATE participant_draft_scope SET payload_json=? WHERE scope_key=?", (
            payload, core.participant_formation_service.repository.scope(
                core._scenario_dispatch_context(core.get_runtime(response["group"]["groupKey"]), origin))))


def assert_committed_card(core, response, origin):
    assert response["handled"] is True
    card = response["analysis"]["groupDraft"]
    current = stored(core, response, origin, card["id"]).model_dump(by_alias=True)
    assert card == current
    rows = core.store.list_outbox(group_key=response["group"]["groupKey"], status=None)
    emitted = [row["payload"]["groupDraft"] for row in rows
               if row["id"] in response["emittedOutboxIds"] and row["payload"].get("groupDraft")]
    assert emitted == [current]
    return current


def test_latest_nine_utterances_resume_and_commit_the_real_draft(tmp_path, monkeypatch):
    core = core_fixture(tmp_path, monkeypatch)
    replacements = {
        "Agent的数目增加到4": [{"op": "count", "target": "agent", "mode": "exact", "value": 4}],
        "黄挺和查勇不用拉了，拉韩舟和程雨": [
            {"op": "members", "target": "human", "mode": "remove", "value": ["黄挺", "查勇"], "evidence": "黄挺和查勇不用拉了"},
            {"op": "members", "target": "human", "mode": "add", "value": ["韩舟", "程雨"], "evidence": "拉韩舟和程雨"}],
        "Agent改成2个": [{"op": "count", "target": "agent", "mode": "exact", "value": 2}],
        "再增加两个Agent": [{"op": "count", "target": "agent", "mode": "delta", "value": 2}],
        "改成3个吧": [{"op": "count", "target": "agent", "mode": "exact", "value": 3}],
    }
    calls = []

    async def parse(payload, **kwargs):
        text = payload["text"]
        assert text in replacements, text
        calls.append(text)
        assert kwargs["max_output_tokens"] == 1024 and kwargs["retry_limit"] == 0
        return OperationResult.model_validate({"route": "related", "draft": 1,
            "ops": [{"evidence": text, **operation} for operation in replacements[text]]}), {}

    monkeypatch.setattr("gmagent.group_formation.participants.run_structured_skill", parse)
    original = core.participant_formation_service.prepare_agent_recommendation

    async def mock_recommendation(context, prior, edit, **kwargs):
        return await original(context, prior, edit, force_mock=True)

    monkeypatch.setattr(core.participant_formation_service, "prepare_agent_recommendation", mock_recommendation)

    async def run():
        old_event = utterance(1, "拉韩舟建一个LLM自进化技术分析洞察群")
        old = await core.ingest_group_formation_event(old_event)
        age_draft(core, old, old_event)
        old_snapshot = stored(core, old, old_event).model_dump()
        with patch.object(core, "ingest_im_event", side_effect=AssertionError("formation must not mutate ordinary tasks")):
            ambiguous = await core.ingest_group_formation_event(utterance(2, "帮忙建一个群"), fallback_to_core=True)
            assert ambiguous["handled"] and "groupDraft" not in ambiguous["analysis"]
            fresh_event = utterance(3, "另外建一个…群")
            fresh = await core.ingest_group_formation_event(fresh_event, fallback_to_core=True)
            draft = assert_committed_card(core, fresh, fresh_event)
            assert draft["id"] != old_snapshot["id"]
            assert draft["agentRecommendation"] is None and draft["selectedAgentIds"] == []
            full = await core.ingest_group_formation_event(utterance(4,
                "群名：干，拉黄挺和查勇，讨论下一阶段826SP的事情"), fallback_to_core=True)
            draft = assert_committed_card(core, full, fresh_event)
            assert draft["id"] == fresh["analysis"]["groupDraft"]["id"]
            assert draft["displayName"] == "干" and "826SP" in draft["purpose"]
            assert "LLM自进化" not in draft["purpose"]
            four = await core.ingest_group_formation_event(utterance(5, "Agent的数目增加到4", live=True), fallback_to_core=True)
            assert assert_committed_card(core, four, fresh_event)["targetAgents"] == 4
            replaced = await core.ingest_group_formation_event(utterance(6,
                "黄挺和查勇不用拉了，拉韩舟和程雨", live=True), fallback_to_core=True)
            draft = assert_committed_card(core, replaced, fresh_event)
            assert not {"黄挺", "查勇"}.intersection(draft["references"]) and draft["unresolved"] == []
            assert {p["directoryId"] for p in draft["participants"] if p["kind"] == "human"} == {"owner", "supply", "operations"}
            repeated = await core.ingest_group_formation_event(utterance(7, "拉韩舟和程雨"), fallback_to_core=True)
            draft = assert_committed_card(core, repeated, fresh_event)
            assert {p["directoryId"] for p in draft["participants"] if p["kind"] == "human"} == {"owner", "supply", "operations"}
            assert draft["unresolved"] == []
            two = await core.ingest_group_formation_event(utterance(8, "Agent改成2个", live=True), fallback_to_core=True)
            assert assert_committed_card(core, two, fresh_event)["targetAgents"] == 2
            age_draft(core, two, fresh_event)
            more = await core.ingest_group_formation_event(utterance(9, "再增加两个Agent", live=True), fallback_to_core=True)
            assert assert_committed_card(core, more, fresh_event)["targetAgents"] == 4
            final = await core.ingest_group_formation_event(utterance(10, "改成3个吧", live=True), fallback_to_core=True)
            draft = assert_committed_card(core, final, fresh_event)
            assert draft["targetAgents"] == 3 and draft["groupKey"] is None
            assert draft["selectedAgentIds"] == []
            assert stored(core, old, old_event, old_snapshot["id"]).model_dump() == old_snapshot
            replay = await core.ingest_group_formation_event(utterance(10, "改成3个吧", live=True), fallback_to_core=True)
            assert replay["duplicate"] is True
            assert stored(core, final, fresh_event).revision == draft["revision"]
        assert calls == list(replacements)

    asyncio.run(run())


def test_explicit_formation_refusal_cannot_fall_back_to_generic_success(tmp_path, monkeypatch):
    core = core_fixture(tmp_path, monkeypatch)

    async def unrelated(*args, **kwargs):
        return OperationResult(route="unrelated"), {}

    monkeypatch.setattr("gmagent.group_formation.participants.run_structured_skill", unrelated)

    async def run():
        origin = utterance(1, "拉韩舟建一个复盘群")
        first = await core.ingest_group_formation_event(origin)
        before = stored(core, first, origin).model_dump()
        with patch.object(core, "ingest_im_event", side_effect=AssertionError("strong claim must stay in module")):
            result = await core.ingest_group_formation_event(utterance(2, "再增加两个Agent", live=True), fallback_to_core=True)
        assert result["handled"] and result["emittedOutboxIds"]
        assert any("未修改" in issue for issue in result["analysis"]["groupDraft"]["issues"])
        assert stored(core, first, origin).model_dump() == before

    asyncio.run(run())


def test_simulator_reset_removes_only_origin_drafts_and_old_receipts(tmp_path, monkeypatch):
    core = core_fixture(tmp_path, monkeypatch)

    async def run():
        origin = utterance(1, "拉韩舟建一个复盘群")
        first = await core.ingest_group_formation_event(origin)
        other_event = message(2, "拉韩舟建一个另群", group="unrelated-origin")
        other = await core.ingest_group_formation_event(other_event)
        other_before = stored(core, other, other_event).model_dump()
        await core.reset_group(first["group"]["groupKey"])
        assert stored(core, first, origin) is None
        runtime = core.get_runtime(first["group"]["groupKey"])
        ctx = core._scenario_dispatch_context(runtime, origin)
        assert core.participant_formation_service.repository.load_receipt(ctx, origin.message_id) is None
        assert ctx.external_context["participantResetGeneration"] == 1
        assert stored(core, other, other_event).model_dump() == other_before
        new = await core.ingest_group_formation_event(utterance(3, "帮忙建一个群"))
        assert new["analysis"]["groupDraft"]["revision"] == 1

    asyncio.run(run())


@pytest.mark.parametrize("model_route", ["related", "unrelated", "ambiguous"])
def test_reset_discards_inflight_semantics_without_recreating_card(tmp_path, monkeypatch, model_route):
    core = core_fixture(tmp_path, monkeypatch)

    async def run():
        origin = utterance(1, "拉韩舟建一个复盘群")
        first = await core.ingest_group_formation_event(origin)
        entered, release = asyncio.Event(), asyncio.Event()

        async def delayed(*args, **kwargs):
            entered.set()
            await release.wait()
            return OperationResult.model_validate({"route": model_route, "draft": 1,
                "ops": [{"op": "count", "target": "agent", "mode": "exact", "value": 2,
                         "evidence": "Agent改成2个"}] if model_route == "related" else [],
                "ask": "count" if model_route == "ambiguous" else None}), {}

        monkeypatch.setattr("gmagent.group_formation.participants.run_structured_skill", delayed)
        monkeypatch.setattr(core.participant_formation_service, "prepare_agent_recommendation",
                            lambda *a, **kw: asyncio.sleep(0, result=None))
        with patch.object(core, "ingest_im_event", side_effect=AssertionError("discarded request must not fall through")):
            pending = asyncio.create_task(core.ingest_group_formation_event(
                utterance(2, "Agent改成2个", live=True), fallback_to_core=True))
            await asyncio.wait_for(entered.wait(), 2)
            await core.reset_group(first["group"]["groupKey"])
            release.set()
            result = await pending
        assert result["discarded"] is True and result["emittedOutboxIds"] == []
        assert stored(core, first, origin) is None
        assert core.store.list_outbox(group_key=first["group"]["groupKey"], status=None) == []

    asyncio.run(run())
