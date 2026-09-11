"""Validate public development fixtures, not model quality or release readiness.

Initial replay fixtures are constructed from explicit request/gold contracts.
We intentionally do not use the legacy keyword parser as a semantic oracle:
real replay runs still call create_session_async and score its initial state.
"""
from __future__ import annotations

import json
import socket
from pathlib import Path
from typing import Any

import pytest

from gmagent.group_formation.directory import JsonAgentDirectory
from gmagent.group_formation.replay_evaluation import (
    _path_value, _recommendations_are_safe, _validate_cases,
)
from gmagent.group_formation.schema import (
    CapabilityRequirement, GroupBrief, GroupFormationConstraints,
    GroupFormationSession, GroupFormationSessionCreateRequest,
)
from gmagent.group_formation.service import GroupFormationService
from gmagent.integration_store import IntegrationStore


ROOT = Path(__file__).resolve().parents[1]
FIRST = ROOT / "group_formation_eval/quality_v1_cases.json"
REPLAY = ROOT / "group_formation_eval/quality_v1_replay_cases.json"


def _load(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _directory_ids() -> tuple[set[str], set[str]]:
    agents = JsonAgentDirectory(ROOT / "agent_directory/agents.json").snapshot().agents
    return {agent.id for agent in agents}, {cap.id for agent in agents for cap in agent.capabilities}


def _request(case: dict[str, Any]) -> GroupFormationSessionCreateRequest:
    return GroupFormationSessionCreateRequest.model_validate({
        "tenantId": "evaluation", "platform": "generic", "requesterId": "fixture-evaluator",
        **case.get("request", {}),
        "purpose": case.get("text") or case["turns"][0]["text"],
    })


def _ids(items: Any) -> set[str]:
    return {item["id"] if isinstance(item, dict) else item for item in items}


def _schema_path_exists(path: str) -> bool:
    schema = GroupFormationSession.model_json_schema(by_alias=True)
    node = schema
    for component in path.split("."):
        while "$ref" in node:
            node = schema["$defs"][node["$ref"].rsplit("/", 1)[-1]]
        if component not in node.get("properties", {}):
            return False
        node = node["properties"][component]
    return True


@pytest.mark.parametrize("path,count", [(FIRST, 32), (REPLAY, 24)])
def test_public_development_provenance_counts_and_identity(path: Path, count: int) -> None:
    corpus = _load(path)
    assert corpus["schemaVersion"] == "quality-v1"
    assert corpus["split"] == "dev"
    assert corpus["provenance"] == "synthetic_curated"
    assert len(corpus["cases"]) == count
    assert len({case["id"] for case in corpus["cases"]}) == count
    for case in corpus["cases"]:
        assert case["split"] == "dev"
        assert case["provenance"] == "synthetic_curated"
        assert case["category"] and case["description"]
        _request(case)


def test_first_turn_annotations_are_known_noncontradictory_and_not_request_leakage() -> None:
    agent_ids, capability_ids = _directory_ids()
    cases = _load(FIRST)["cases"]
    assert sum(case["shouldTrigger"] for case in cases) == 26
    assert len({case["text"] for case in cases}) == 32
    for case in cases:
        # Initial understanding is scored from natural language, not prefilled gold.
        assert not {"requiredCapabilityIds", "optionalCapabilityIds"} & set(case["request"])
        assert not any(key.startswith("expected") for key in case["request"])
        for key in ("expectedAnyAgentIds", "relevantAgentIds", "excludedAgentIds", "irrelevantAgentIds"):
            if key in case:
                assert isinstance(case[key], list)
                assert len(case[key]) == len(set(case[key]))
                assert set(case[key]) <= agent_ids
        for key in ("expectedRequiredCapabilities", "expectedOptionalCapabilities", "forbiddenRequiredCapabilities"):
            if key in case:
                assert isinstance(case[key], list)
                assert len(case[key]) == len(set(case[key]))
                assert set(case[key]) <= capability_ids
        required = set(case.get("expectedRequiredCapabilities", []))
        assert not required & set(case.get("expectedOptionalCapabilities", []))
        assert not required & set(case.get("forbiddenRequiredCapabilities", []))
        assert not set(case.get("relevantAgentIds", [])) & set(case.get("excludedAgentIds", []))
        assert not set(case.get("relevantAgentIds", [])) & set(case.get("irrelevantAgentIds", []))
        assert set(case.get("expectedAnyAgentIds", [])) <= set(case.get("relevantAgentIds", []))
        if case["shouldTrigger"]:
            assert required
        else:
            assert "expectedRequiredCapabilities" not in case
            assert "relevantAgentIds" not in case
    # Empty annotated set means none; missing means unannotated/inapplicable.
    assert any(case.get("expectedOptionalCapabilities") == [] for case in cases)
    assert any("expectedOptionalCapabilities" not in case for case in cases if case["shouldTrigger"])
    assert any(case.get("relevantAgentIds") == [] for case in cases)
    numeric = [case for case in cases if "expectedConstraints" in case]
    assert len(numeric) == 2
    for case in numeric:
        assert case["request"] == {}
        GroupFormationConstraints.model_validate(case["expectedConstraints"])
        assert 1 <= case["expectedMaxRecommendations"] <= 5


def test_replay_paths_gold_constraints_and_coverage() -> None:
    cases = _load(REPLAY)["cases"]
    _validate_cases(cases)
    assert sum(len(case["turns"]) for case in cases) == 76
    assert all(3 <= len(case["turns"]) <= 5 for case in cases)
    assert len({case["category"] for case in cases}) == 24
    agent_ids, capability_ids = _directory_ids()
    for case in cases:
        constraints = case["request"]["constraintOverrides"].copy()
        for index, turn in enumerate(case["turns"]):
            expect = turn["expect"]
            assert expect["rationale"]
            assert expect["equals"]["readOnly"] is True
            assert expect["equals"]["createGroupSupported"] is False
            assert not expect.get("allowConfirmation", False)
            assert not (expect.get("requireNoLLM") and expect.get("requireLiveLLM"))
            if index:
                assert expect["preserve"]
            paths = set(expect.get("preserve", []))
            for name in ("equals", "contains", "excludes", "atLeast", "textContainsAny"):
                paths.update(expect.get(name, {}))
            assert all(_schema_path_exists(path) for path in paths), case["id"]
            for path, value in expect["equals"].items():
                if path.startswith("brief.constraints."):
                    constraints[path.rsplit(".", 1)[-1]] = value
                if path == "brief.maxRecommendations":
                    assert isinstance(value, int) and 1 <= value <= 5
            GroupFormationConstraints.model_validate(constraints)
            for path, items in expect.get("contains", {}).items():
                assert not set(items) & set(expect.get("excludes", {}).get(path, []))
            for mapping in (expect.get("contains", {}), expect.get("excludes", {})):
                for path, items in mapping.items():
                    if path.endswith(("Capabilities", "CapabilityIds")):
                        assert set(items) <= capability_ids
                    if path.endswith("AgentIds"):
                        assert set(items) <= agent_ids
            if expect.get("unchanged"):
                kinds = expect["kind"] if isinstance(expect["kind"], list) else [expect["kind"]]
                assert "confirmation" not in kinds and "updated" not in kinds
    assert sum(bool(turn["expect"].get("requireLiveLLM")) for case in cases for turn in case["turns"]) == 22
    assert sum(bool(turn["expect"].get("requireNoLLM")) for case in cases for turn in case["turns"]) == 3
    assert sum(bool(turn["expect"].get("unchanged")) for case in cases for turn in case["turns"]) >= 20
    categories = {case["category"] for case in cases}
    assert {"optional_to_required", "required_to_optional", "selection_bounds", "selection_mixed_action",
            "reported_instruction", "deferred_confirmation", "unbound_pronoun", "historical_member_reference",
            "relative_budget_initial", "relative_budget_previous", "relative_budget_unknown"} <= categories


def test_ids_do_not_collide_with_existing_public_corpora() -> None:
    new_ids = {case["id"] for path in (FIRST, REPLAY) for case in _load(path)["cases"]}
    assert len(new_ids) == 56
    # Do not inspect holdout text/gold to establish uniqueness. IDs have their own namespace.
    for name in ("cases.json", "replay_cases.json", "live_replay_cases.json"):
        assert not new_ids & {case["id"] for case in _load(ROOT / "group_formation_eval" / name)["cases"]}


@pytest.mark.parametrize("case", _load(REPLAY)["cases"], ids=lambda case: case["id"])
def test_initial_semantic_fixture_is_consistent_and_directory_feasible_without_llm(
    case: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    def deny_network(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("Fixture validation must not call a model or external service")

    monkeypatch.setattr(socket.socket, "connect", deny_network)
    request = _request(case)
    expected = case["turns"][0]["expect"]
    required = request.required_capability_ids
    optional = request.optional_capability_ids
    assert set(required) == set(expected["contains"]["brief.requiredCapabilities"])
    assert set(optional) == set(expected["contains"].get("brief.optionalCapabilities", []))
    assert not set(required) & set(optional)
    brief = GroupBrief(
        goal=request.purpose,
        required_capabilities=[CapabilityRequirement(id=identifier, evidence="curated fixture contract") for identifier in required],
        optional_capabilities=[CapabilityRequirement(id=identifier, weight=0.5, evidence="curated fixture contract") for identifier in optional],
        excluded_capabilities=expected["equals"]["brief.excludedCapabilities"],
        excluded_agent_ids=request.excluded_agent_ids,
        required_agent_ids=expected["equals"]["brief.requiredAgentIds"],
        constraints=request.constraint_overrides,
        max_recommendations=request.max_recommendations,
    )
    service = GroupFormationService(JsonAgentDirectory(ROOT / "agent_directory/agents.json"),
                                    IntegrationStore(tmp_path / "fixture.sqlite3"), None)
    try:
        response = service.recommend_brief(brief, tenant_id=request.tenant_id, platform=request.platform,
                                          requester_id=request.requester_id, requester_permissions=request.requester_permissions)
        session = service.create_prepared_session(request, response)
        assert service.language_interpreter is None
        assert session.current_recommendation.recommendations, case["id"]
        assert _recommendations_are_safe(session, service.directory.snapshot().agents)
        assert all(team.required_coverage == 1 for team in session.current_recommendation.recommendations)
        state = session.model_dump(by_alias=True)
        for path, value in expected["equals"].items():
            assert _path_value(state, path) == value, (case["id"], path)
        for path, values in expected.get("contains", {}).items():
            assert set(values) <= _ids(_path_value(state, path)), (case["id"], path)
        for path, values in expected.get("excludes", {}).items():
            assert not set(values) & _ids(_path_value(state, path)), (case["id"], path)
        for position, members in expected.get("setupRecommendationMembers", {}).items():
            teams = session.current_recommendation.recommendations
            assert int(position) < len(teams)
            assert set(members) <= {member.agent_id for member in teams[int(position)].agents}
    finally:
        service.store.close()
