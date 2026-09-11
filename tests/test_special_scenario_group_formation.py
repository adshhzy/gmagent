from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from gmagent.api import create_integration_router
from gmagent.core_service import GMAgentCoreService
from gmagent.integration_schema import IMMessageEvent
from gmagent.scenarios.group_formation_module import (
    GROUP_FORMATION_SCENARIO_TYPE,
)


def _event(event_id: str, message_id: str, text: str) -> IMMessageEvent:
    return IMMessageEvent.model_validate({
        "eventId": event_id,
        "tenantId": "tenant-a",
        "platform": "test-im",
        "conversation": {"id": "special-scenario-room"},
        "messageId": message_id,
        "sender": {"id": "alice", "displayName": "Alice"},
        "content": {"text": text},
        "timestamp": "2026-08-17T10:00:00+08:00",
        "forceMock": True,
    })


def test_group_formation_is_discoverable_special_scenario_module(
    tmp_path: Path,
) -> None:
    core = GMAgentCoreService(db_path=tmp_path / "scenario-module.db")

    modules = core.list_special_scenario_modules()

    assert modules[0] == {
        "schemaVersion": "1.0",
        "scenarioType": GROUP_FORMATION_SCENARIO_TYPE,
        "version": "1.0.0",
        "title": "自然语言 Agent 建群",
        "moduleKind": "interactive",
        "triggerMode": "pre_intent",
        "stateModel": "dedicated",
        "capabilities": [
            "natural_language_trigger",
            "llm_semantic_understanding",
            "agent_recommendation",
            "revisioned_feedback",
            "team_selection",
            "controlled_provisioning",
        ],
        "uiRenderer": "group_formation",
    }
    assert [item["scenarioType"] for item in modules] == [
        "collaboration.group_formation",
        "meeting.daily_standup",
        "report.daily_project_status",
        "report.weekly_project_status",
    ]
    assert all(item["triggerMode"] == "pre_intent" for item in modules)


def test_group_formation_projects_common_scenario_without_using_intent_engine(
    tmp_path: Path,
) -> None:
    core = GMAgentCoreService(db_path=tmp_path / "scenario-dispatch.db")
    runtime = core.ensure_group(
        tenant_id="tenant-a",
        platform="test-im",
        group_id="special-scenario-room",
    )
    original_ingest = runtime.engine.ingest_message

    with patch.object(
        runtime.engine,
        "ingest_message",
        wraps=original_ingest,
    ) as intent_ingest:
        created = asyncio.run(core.ingest_im_event(_event(
            "event-formation",
            "message-formation",
            "帮我拉个 Agent 群分析退款原因并写报告",
        )))
        assert intent_ingest.await_count == 0

        ordinary = asyncio.run(core.ingest_im_event(_event(
            "event-ordinary",
            "message-ordinary",
            "今天是星期几？",
        )))
        assert intent_ingest.await_count == 1

    analysis = created["analysis"]
    projection = analysis["specialScenario"]
    assert projection["scenarioType"] == GROUP_FORMATION_SCENARIO_TYPE
    assert projection["moduleKind"] == "interactive"
    assert projection["phase"] == "formation"
    assert projection["instanceId"] == analysis["groupFormation"]["id"]
    assert analysis["routing"]["route"] == "group_formation"
    assert ordinary["analysis"]["routing"]["route"] != "group_formation"
    outbox = core.store.list_outbox(
        group_key=created["group"]["groupKey"],
        channel="im",
    )
    assert outbox[0]["payload"]["specialScenario"]["instanceId"] == (
        projection["instanceId"]
    )


def test_special_scenario_catalog_and_instance_api_keep_legacy_api(
    tmp_path: Path,
) -> None:
    core = GMAgentCoreService(db_path=tmp_path / "scenario-api.db")
    created = asyncio.run(core.ingest_im_event(_event(
        "event-api",
        "message-api",
        "帮我拉个 Agent 群分析退款原因并写报告",
    )))
    session_id = created["analysis"]["groupFormation"]["id"]
    app = FastAPI()
    app.include_router(create_integration_router(core))

    with TestClient(app) as client:
        catalog = client.get("/api/v1/special-scenarios/modules")
        assert catalog.status_code == 200
        assert catalog.json()["modules"][0]["scenarioType"] == (
            GROUP_FORMATION_SCENARIO_TYPE
        )

        gateway = client.get("/api/v1/special-scenarios/gateway")
        assert gateway.status_code == 200
        assert gateway.json()["maxLLMRefinementsPerMessage"] == 1
        assert gateway.json()["counters"]["messages"] >= 1

        projected = client.get(
            f"/api/v1/special-scenarios/instances/{session_id}",
            params={"scenarioType": GROUP_FORMATION_SCENARIO_TYPE},
        )
        assert projected.status_code == 200
        assert projected.json()["instanceId"] == session_id

        legacy = client.get(f"/api/v1/group-formations/{session_id}")
        assert legacy.status_code == 200
        assert legacy.json()["id"] == session_id


def test_confirmation_only_matches_an_existing_formation_session(
    tmp_path: Path,
) -> None:
    core = GMAgentCoreService(db_path=tmp_path / "confirmation-boundary.db")
    runtime = core.ensure_group(
        tenant_id="tenant-a",
        platform="test-im",
        group_id="special-scenario-room",
    )
    assert core._group_formation_analysis(
        runtime,
        _event("event-confirm-none", "message-confirm-none", "确认建群"),
    ) is None
    assert core._group_formation_analysis(
        runtime,
        _event("event-confirm-generic", "message-confirm-generic", "确认创建"),
    ) is None

    created = asyncio.run(core.ingest_im_event(_event(
        "event-create-confirmation",
        "message-create-confirmation",
        "帮我拉个 Agent 群分析退款原因",
    )))
    assert created["analysis"]["groupFormation"]["status"] == (
        "awaiting_selection"
    )
    clarification = core._group_formation_analysis(
        runtime,
        _event("event-confirm-early", "message-confirm-early", "确认建群"),
    )
    assert clarification is not None
    assert clarification["routing"]["reasonCodes"] == [
        "group_provisioning_selection_required"
    ]


def test_explicit_fresh_group_request_does_not_mutate_active_session(
    tmp_path: Path,
) -> None:
    core = GMAgentCoreService(db_path=tmp_path / "fresh-session.db")
    first = asyncio.run(core.ingest_im_event(_event(
        "event-first-group",
        "message-first-group",
        "帮我拉个 Agent 群分析退款原因",
    )))
    first_session = first["analysis"]["groupFormation"]

    second = asyncio.run(core.ingest_im_event(_event(
        "event-second-group",
        "message-second-group",
        "另外帮我建一个 Agent 群调研竞品并写报告",
    )))
    second_session = second["analysis"]["groupFormation"]

    assert second["analysis"]["routing"]["route"] == "group_formation"
    assert second_session["id"] != first_session["id"]
    assert second_session["revision"] == 1
    persisted_first = core.group_formation_service.get_session(
        first_session["id"]
    )
    assert persisted_first.revision == 1


def test_standalone_dispatch_miss_does_not_invoke_generic_intent(
    tmp_path: Path,
) -> None:
    core = GMAgentCoreService(db_path=tmp_path / "standalone-miss.db")
    runtime = core.ensure_group(
        tenant_id="tenant-a",
        platform="test-im",
        group_id="special-scenario-room",
    )

    with patch.object(
        runtime.engine,
        "ingest_message",
        wraps=runtime.engine.ingest_message,
    ) as intent_ingest:
        result = asyncio.run(core.ingest_group_formation_event(_event(
            "event-standalone-miss",
            "message-standalone-miss",
            "今天是星期几？",
        )))

    assert result["handled"] is False
    assert result["scenarioType"] == GROUP_FORMATION_SCENARIO_TYPE
    assert intent_ingest.await_count == 0
    assert core.state(runtime.group_key)["messages"] == []


def test_selection_and_colloquial_confirmation_can_create_group_in_one_turn(
    tmp_path: Path,
) -> None:
    core = GMAgentCoreService(db_path=tmp_path / "select-confirm.db")
    created = asyncio.run(core.ingest_group_formation_event(_event(
        "event-select-confirm-create",
        "message-select-confirm-create",
        "帮我拉个 Agent 群分析退款原因并写报告",
    )))
    assert len(
        created["analysis"]["groupFormation"]["currentRecommendation"][
            "recommendations"
        ]
    ) >= 2

    confirmed = asyncio.run(core.ingest_group_formation_event(_event(
        "event-select-confirm",
        "message-select-confirm",
        "按第二套直接建群吧",
    )))

    assert confirmed["handled"] is True
    assert confirmed["analysis"]["routing"]["route"] == "group_provisioning"
    assert confirmed["analysis"]["groupProvisioning"]["status"] == "active"


def test_trusted_attachment_summary_can_trigger_standalone_formation(
    tmp_path: Path,
) -> None:
    core = GMAgentCoreService(db_path=tmp_path / "attachment-summary.db")
    payload = _event(
        "event-attachment-summary",
        "message-attachment-summary",
        "请根据附件帮我建一个 Agent 群",
    ).model_dump(by_alias=True)
    payload["content"]["attachments"] = [{"id": "prd-1", "type": "document"}]
    payload["content"]["metadata"] = {
        "trustedAttachmentSummaries": [
            "PRD 要求分析退款上涨原因、核对数据并输出改进报告"
        ],
    }

    result = asyncio.run(core.ingest_group_formation_event(
        IMMessageEvent.model_validate(payload)
    ))

    assert result["handled"] is True
    assert result["analysis"]["routing"]["route"] == "group_formation"


def test_standalone_group_formation_llm_does_not_hold_runtime_lock(
    tmp_path: Path,
) -> None:
    async def exercise() -> None:
        core = GMAgentCoreService(db_path=tmp_path / "outside-lock.db")
        runtime = core.ensure_group(
            tenant_id="tenant-a",
            platform="test-im",
            group_id="special-scenario-room",
        )
        original = core.group_formation_service.create_session_async
        started = asyncio.Event()
        release = asyncio.Event()

        async def delayed(*args, **kwargs):
            started.set()
            await release.wait()
            return await original(*args, **kwargs)

        with patch.object(
            core.group_formation_service,
            "create_session_async",
            side_effect=delayed,
        ):
            task = asyncio.create_task(core.ingest_group_formation_event(_event(
                "event-outside-lock",
                "message-outside-lock",
                "帮我拉个 Agent 群分析退款原因并写报告",
            )))
            await asyncio.wait_for(started.wait(), timeout=1)
            await asyncio.wait_for(runtime.lock.acquire(), timeout=0.2)
            runtime.lock.release()
            release.set()
            result = await asyncio.wait_for(task, timeout=2)
        assert result["handled"] is True

    asyncio.run(exercise())
