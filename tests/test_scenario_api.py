from __future__ import annotations

from fastapi.testclient import TestClient

from gmagent.scenarios.api import create_scenario_app
from gmagent.scenarios.service import ScenarioService
from gmagent.scenarios.store import ScenarioStore
from tests.test_scenario_service import start_request


def test_standalone_scenario_api_does_not_require_core_or_intent_engine(
    tmp_path: object,
) -> None:
    store = ScenarioStore(getattr(tmp_path, "__truediv__")("scenario-api.db"))
    service = ScenarioService(store=store)
    app = create_scenario_app(service=service)

    with TestClient(app) as client:
        health = client.get("/health")
        assert health.status_code == 200
        assert health.json()["intentIntegration"] is False

        definitions = client.get("/api/v1/scenario-definitions")
        assert definitions.status_code == 200
        assert definitions.json()["items"][0]["id"] == "meeting.daily_standup"

        started = client.post(
            "/api/v1/scenario-runs",
            json=start_request().model_dump(mode="json", by_alias=True),
        )
        assert started.status_code == 201
        body = started.json()
        assert body["run"]["status"] == "collecting"
        assert len(body["emittedCommandIds"]) == 2

        outbox = client.get(
            "/api/v1/scenario-outbox",
            params={"runId": body["run"]["id"], "status": "pending"},
        )
        assert outbox.status_code == 200
        assert len(outbox.json()["items"]) == 2

        fetched = client.get(f"/api/v1/scenario-runs/{body['run']['id']}")
        assert fetched.status_code == 200
        assert fetched.json()["sopVersion"] == "1.0.0"

    store.close()


def test_scenario_api_returns_structured_authorization_error(tmp_path: object) -> None:
    store = ScenarioStore(getattr(tmp_path, "__truediv__")("scenario-auth.db"))
    app = create_scenario_app(service=ScenarioService(store=store))

    with TestClient(app) as client:
        response = client.post(
            "/api/v1/scenario-runs",
            json=start_request(requester_authorized=False).model_dump(
                mode="json",
                by_alias=True,
            ),
        )

    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "scenario_not_authorized"
    store.close()


def test_scenario_api_bearer_token_protects_private_routes(
    tmp_path: object,
    monkeypatch: object,
) -> None:
    monkeypatch.setenv("GM_SCENARIO_API_BEARER_TOKEN", "scenario-secret")
    store = ScenarioStore(getattr(tmp_path, "__truediv__")("scenario-token.db"))
    app = create_scenario_app(service=ScenarioService(store=store))

    with TestClient(app) as client:
        health = client.get("/health")
        unauthorized = client.get("/api/v1/scenario-definitions")
        authorized = client.get(
            "/api/v1/scenario-definitions",
            headers={"Authorization": "Bearer scenario-secret"},
        )

    assert health.status_code == 200
    assert unauthorized.status_code == 401
    assert unauthorized.json()["detail"]["code"] == "scenario_api_unauthorized"
    assert authorized.status_code == 200
    store.close()
