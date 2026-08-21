from __future__ import annotations

from fastapi.testclient import TestClient

from gmagent.scenarios.api import create_scenario_app
from gmagent.scenarios.service import ScenarioService
from gmagent.scenarios.store import ScenarioStore
from tests.test_scenario_phase_two import admin_actor, schedule_request


def test_phase_two_management_endpoints_validate_install_and_canary(
    tmp_path: object,
) -> None:
    store = ScenarioStore(getattr(tmp_path, "__truediv__")("phase-two-api.db"))
    service = ScenarioService(store=store)
    app = create_scenario_app(service=service, scheduler_enabled=False)
    definition = service.registry.get(
        "meeting.daily_standup",
        "1.0.0",
    ).canonical_payload()
    definition["version"] = "1.1.0"
    definition["title"] = "API 灰度晨会"

    with TestClient(app) as client:
        validation = client.post(
            "/api/v1/scenario-definitions/validate",
            json={"definition": definition},
        )
        assert validation.status_code == 200
        assert validation.json()["valid"] is True

        installed = client.post(
            "/api/v1/scenario-definitions/install",
            json={"definition": definition, "actor": admin_actor()},
        )
        assert installed.status_code == 201
        assert installed.json()["deploymentStatus"] == "draft"

        deployed = client.post(
            "/api/v1/scenario-deployments",
            json={
                "eventId": "api-canary-1",
                "tenantId": "tenant-api",
                "groupKey": "group-api",
                "scenarioType": "meeting.daily_standup",
                "version": "1.1.0",
                "mode": "canary",
                "canaryPercent": 25,
                "actor": admin_actor(),
            },
        )
        assert deployed.status_code == 200
        assert deployed.json()["activeVersion"] == "1.0.0"
        assert deployed.json()["canaryVersion"] == "1.1.0"

        bindings = client.get(
            "/api/v1/scenario-bindings",
            params={"tenantId": "tenant-api"},
        )
        assert bindings.status_code == 200
        assert len(bindings.json()["items"]) == 1

    store.close()


def test_phase_two_schedule_api_creates_and_fires_derived_run(tmp_path: object) -> None:
    store = ScenarioStore(getattr(tmp_path, "__truediv__")("schedule-api.db"))
    service = ScenarioService(store=store)
    app = create_scenario_app(service=service, scheduler_enabled=False)
    request = schedule_request()

    with TestClient(app) as client:
        created = client.post(
            "/api/v1/scenario-schedules",
            json=request.model_dump(mode="json", by_alias=True),
        )
        assert created.status_code == 201
        schedule_id = created.json()["id"]

        tick = client.post(
            "/api/v1/scenario-scheduler/tick",
            json={"now": "2026-08-16T09:01:00+08:00", "limit": 10},
        )
        assert tick.status_code == 200
        assert tick.json()["firedCount"] == 1
        run_id = tick.json()["fired"][0]["runId"]

        run = client.get(f"/api/v1/scenario-runs/{run_id}")
        assert run.status_code == 200
        assert run.json()["triggerSource"] == "schedule"
        assert run.json()["scheduleId"] == schedule_id

        schedule = client.get(f"/api/v1/scenario-schedules/{schedule_id}")
        assert schedule.status_code == 200
        assert schedule.json()["lastRunId"] == run_id

    store.close()

