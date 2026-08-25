from __future__ import annotations

import asyncio
import copy
from pathlib import Path
from unittest.mock import patch

from gmagent.core_service import GMAgentCoreService
from gmagent.special_scenario_batching import SpecialScenarioBatchPreflight
from gmagent.integration_schema import IMMessageEvent
from gmagent.scenarios.status_collection_trigger import (
    CompactStatusTriggerInterpreter,
)


class RecordingScenarioClient:
    def __init__(self) -> None:
        self.started: list[dict] = []
        self.scheduled: list[dict] = []

    def start_run(self, payload: dict) -> dict:
        self.started.append(copy.deepcopy(payload))
        return self._run_response(payload)

    async def start_run_async(self, payload: dict) -> dict:
        return self.start_run(payload)

    def create_schedule(self, payload: dict) -> dict:
        self.scheduled.append(copy.deepcopy(payload))
        return {
            "id": "scenario_schedule_test",
            "scenarioType": payload["scenarioType"],
            "status": "active",
            "nextFireAt": "2026-08-22T09:00:00+08:00",
            "revision": 1,
        }

    async def create_schedule_async(self, payload: dict) -> dict:
        return self.create_schedule(payload)

    @staticmethod
    def _run_response(payload: dict) -> dict:
        agents = [
            item
            for item in payload["groupMembers"]
            if item["actorType"] == "agent"
        ]
        return {
            "duplicate": False,
            "run": {
                "id": "scenario_run_test",
                "scenarioType": payload["scenarioType"],
                "status": "collecting",
                "revision": 1,
                "participants": [
                    {"memberId": item["id"]} for item in agents
                ],
            },
            "executionDispatchOutboxId": "outbox_scenario_test",
            "executionPlan": {"graph": {"nodes": []}},
        }


def _event(
    event_id: str,
    text: str,
    *,
    force_mock: bool = False,
) -> IMMessageEvent:
    return IMMessageEvent.model_validate({
        "eventId": event_id,
        "tenantId": "tenant-a",
        "platform": "test-im",
        "conversation": {
            "id": "project-room",
            "metadata": {
                "timezone": "Asia/Shanghai",
                "project": {
                    "id": "project-screen-v1",
                    "name": "屏幕项目",
                },
            },
        },
        "messageId": f"message-{event_id}",
        "sender": {
            "id": "alice",
            "displayName": "Alice",
            "actorType": "human",
            "roles": ["project_owner"],
        },
        "content": {"text": text},
        "members": [
            {
                "id": "alice",
                "displayName": "Alice",
                "actorType": "human",
                "roles": ["project_owner"],
            },
            {
                "id": "agent-backend",
                "displayName": "BackendAgent",
                "actorType": "agent",
                "roles": ["developer"],
                "metadata": {
                    "projectIds": ["project-screen-v1"],
                    "execution": {
                        "backend": "hermes",
                        "agent_key": "backend",
                    },
                },
            },
            {
                "id": "agent-coordinator",
                "displayName": "CoordinatorAgent",
                "actorType": "agent",
                "roles": ["delivery_coordinator"],
                "metadata": {
                    "projectIds": ["project-screen-v1"],
                    "execution": {
                        "backend": "hermes",
                        "agent_key": "coordinator",
                    },
                },
            },
        ],
        "timestamp": "2026-08-21T09:00:00+08:00",
        "forceMock": force_mock,
    })


def _core(
    tmp_path: Path,
    client: RecordingScenarioClient,
    *,
    interpreter: CompactStatusTriggerInterpreter | None = None,
) -> GMAgentCoreService:
    return GMAgentCoreService(
        db_path=tmp_path / "special-gateway.db",
        scenario_command_client=client,
        scenario_trigger_interpreter=(
            interpreter or CompactStatusTriggerInterpreter(enabled=False)
        ),
    )


def test_explicit_standup_rule_short_circuits_intent_without_llm(
    tmp_path: Path,
) -> None:
    client = RecordingScenarioClient()
    interpreter = CompactStatusTriggerInterpreter(enabled=False)
    core = _core(tmp_path, client, interpreter=interpreter)
    event = _event(
        "standup-explicit",
        "现在发起屏幕项目晨会，让各 Agent 汇报昨天到现在的进展",
    )
    runtime = core.ensure_group(
        tenant_id=event.tenant_id,
        platform=event.platform,
        group_id=event.conversation.id,
    )

    with patch.object(
        runtime.engine,
        "ingest_message",
        wraps=runtime.engine.ingest_message,
    ) as intent_ingest:
        response = asyncio.run(core.ingest_im_event(event))

    assert intent_ingest.await_count == 0
    assert interpreter.calls == 0
    assert len(client.started) == 1
    payload = client.started[0]
    assert payload["scenarioType"] == "meeting.daily_standup"
    assert payload["parameters"]["project"]["id"] == "project-screen-v1"
    assert payload["parameters"]["timeWindow"]["raw"] == "过去 24 小时"
    assert payload["idempotencyKey"].endswith(
        ":meeting.daily_standup:start"
    )
    assert response["analysis"]["specialScenario"]["scenarioType"] == (
        "meeting.daily_standup"
    )
    assert response["analysis"]["routing"]["route"] == (
        "special_scenario_status_collection"
    )
    assert response["analysis"]["specialScenarioOutcome"] == "handled"

    info = core.special_scenario_gateway_info()
    assert info["counters"]["messages"] == 1
    assert info["counters"]["llmRefinements"] == 0
    assert info["rates"]["llmRefinementsPerMessage"] == 0


def test_explicit_agent_mentions_select_only_mentioned_participants(
    tmp_path: Path,
) -> None:
    client = RecordingScenarioClient()
    core = _core(tmp_path, client)

    asyncio.run(core.ingest_im_event(_event(
        "standup-mentioned-agent",
        "现在发起屏幕项目晨会，请 @BackendAgent 汇报昨天进展",
    )))

    parameters = client.started[0]["parameters"]
    assert parameters["participantScope"] == "selected_agents"
    assert parameters["participantIds"] == ["agent-backend"]


def test_weak_status_candidate_uses_one_compact_llm_refinement(
    tmp_path: Path,
) -> None:
    client = RecordingScenarioClient()
    interpreter = CompactStatusTriggerInterpreter(enabled=True)
    core = _core(tmp_path, client, interpreter=interpreter)

    response = asyncio.run(core.ingest_im_event(_event(
        "standup-semantic",
        "屏幕项目晨会同步昨天进展",
        force_mock=True,
    )))

    assert interpreter.calls == 1
    assert core.special_scenario_gateway.metrics["llmRefinements"] == 1
    assert len(client.started) == 1
    assert response["analysis"]["specialScenario"]["scenarioType"] == (
        "meeting.daily_standup"
    )
    assert interpreter.last_request_character_count < 8_000


def test_status_questions_and_negations_fall_back_to_generic_intent(
    tmp_path: Path,
) -> None:
    client = RecordingScenarioClient()
    core = _core(tmp_path, client)
    runtime = core.ensure_group(
        tenant_id="tenant-a",
        platform="test-im",
        group_id="project-room",
    )

    with patch.object(
        runtime.engine,
        "ingest_message",
        wraps=runtime.engine.ingest_message,
    ) as intent_ingest:
        question = asyncio.run(core.ingest_im_event(_event(
            "standup-question",
            "屏幕项目晨会几点开？",
            force_mock=True,
        )))
        negated = asyncio.run(core.ingest_im_event(_event(
            "standup-negated",
            "今天不要开屏幕项目晨会",
            force_mock=True,
        )))

    assert intent_ingest.await_count == 2
    assert question["analysis"].get("routing", {}).get("route") != (
        "special_scenario_status_collection"
    )
    assert negated["analysis"].get("routing", {}).get("route") != (
        "special_scenario_status_collection"
    )
    assert client.started == []


def test_cross_module_conflict_clarifies_without_side_effect(
    tmp_path: Path,
) -> None:
    client = RecordingScenarioClient()
    core = _core(tmp_path, client)

    response = asyncio.run(core.ingest_im_event(_event(
        "formation-standup-conflict",
        "帮我建个 Agent 群并发起屏幕项目晨会",
    )))

    analysis = response["analysis"]
    assert analysis["routing"]["route"] == "special_scenario_clarification"
    assert analysis["specialScenario"]["status"] == "needs_input"
    assert client.started == []
    assert core.special_scenario_gateway.metrics["ambiguous"] == 1


def test_daily_schedule_rule_calls_independent_schedule_branch(
    tmp_path: Path,
) -> None:
    client = RecordingScenarioClient()
    core = _core(tmp_path, client)

    response = asyncio.run(core.ingest_im_event(_event(
        "daily-schedule",
        "每天18点自动生成屏幕项目日报",
    )))

    assert client.started == []
    assert len(client.scheduled) == 1
    schedule = client.scheduled[0]
    assert schedule["scenarioType"] == "report.daily_project_status"
    assert schedule["recurrence"] == {
        "cadence": "daily",
        "localTime": "18:00",
        "timezone": "Asia/Shanghai",
        "daysOfWeek": [],
        "windowPolicy": "previous_calendar_day",
    }
    assert response["analysis"]["specialScenario"]["phase"] == "schedule"


def test_explicit_status_without_trusted_project_is_clarified_not_executed(
    tmp_path: Path,
) -> None:
    client = RecordingScenarioClient()
    core = _core(tmp_path, client)
    event = _event("missing-project", "现在发起另一个项目晨会")
    event.conversation.metadata = {"timezone": "Asia/Shanghai"}
    for member in event.members:
        member.metadata.pop("projectIds", None)

    response = asyncio.run(core.ingest_im_event(event))

    assert response["analysis"]["specialScenario"]["status"] == "needs_input"
    assert response["analysis"]["specialScenario"]["attributes"][
        "missingFields"
    ] == ["project"]
    assert client.started == []


def test_explicit_named_project_runs_without_structured_project_catalog(
    tmp_path: Path,
) -> None:
    client = RecordingScenarioClient()
    core = _core(tmp_path, client)
    event = _event("text-project", "现在发起电子屏项目晨会")
    event.conversation.metadata = {"timezone": "Asia/Shanghai"}
    for member in event.members:
        member.metadata.pop("projectIds", None)

    response = asyncio.run(core.ingest_im_event(event))

    assert len(client.started) == 1
    assert client.started[0]["parameters"]["project"]["name"] == "电子屏项目"
    assert response["analysis"]["specialScenario"]["status"] == "collecting"


def test_status_scenario_timeout_can_be_extended_for_shared_runtime(
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.setenv("GM_SCENARIO_REPORT_TIMEOUT_SECONDS", "600")
    client = RecordingScenarioClient()
    core = _core(tmp_path, client)
    event = _event("extended-timeout", "现在发起电子屏项目晨会")
    event.conversation.metadata = {"timezone": "Asia/Shanghai"}
    for member in event.members:
        member.metadata.pop("projectIds", None)

    asyncio.run(core.ingest_im_event(event))

    assert client.started[0]["parameters"]["reportTimeoutSeconds"] == 600


def test_status_candidate_is_kept_out_of_generic_intent_micro_batch() -> None:
    reason = SpecialScenarioBatchPreflight.batch_ineligibility_reason([
        _event("batch-special-1", "现在发起屏幕项目晨会"),
        _event("batch-special-2", "普通聊天消息"),
    ])

    assert reason == "special_scenario_requires_strict_serial"
