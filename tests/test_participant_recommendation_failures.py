"""Recommendation errors remain observable without exposing provider payloads."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from gmagent.group_formation import participant_agents
from gmagent.group_formation.preparation_errors import FormationPreparationError
from gmagent.group_formation.schema import GroupBrief
from gmagent.openai_compatible_chat import OpenAICompatibleAPIError


CANARY = "synthetic-private-provider-payload-never-store"


def context():
    return SimpleNamespace(tenant_id="synthetic", platform="test", requester_id="owner",
                           requester_permissions=[])


def service(*, error=None, ranking_error=None):
    response = SimpleNamespace(brief=GroupBrief(goal="synthetic discussion"))
    return SimpleNamespace(recommend_async=AsyncMock(return_value=response, side_effect=error),
                           recommend_brief=Mock(return_value=response, side_effect=ranking_error))


@pytest.mark.parametrize("error,code,retryable,exception_type", [
    (TimeoutError(CANARY), "semantic_timeout", True, "TimeoutError"),
    (httpx.ConnectTimeout(CANARY), "semantic_timeout", True, "ConnectTimeout"),
    (httpx.ReadTimeout(CANARY), "semantic_timeout", True, "ReadTimeout"),
    (httpx.ConnectError(CANARY), "semantic_transport_error", True, "ConnectError"),
    (OpenAICompatibleAPIError("synthetic", 429, CANARY), "semantic_provider_error", True, "OpenAICompatibleAPIError"),
    (OpenAICompatibleAPIError("synthetic", 503, CANARY), "semantic_provider_error", True, "OpenAICompatibleAPIError"),
    (OpenAICompatibleAPIError("synthetic", 401, CANARY), "semantic_provider_error", False, "OpenAICompatibleAPIError"),
    (ValueError(CANARY), "invalid_model_proposal", False, "ValueError"),
    (FormationPreparationError("semantic_timeout", retryable=True), "semantic_timeout", True, "FormationPreparationError"),
    (FormationPreparationError("llm_constraint_conflicts_with_explicit_source"), "semantic_contract_rejected", False, "FormationPreparationError"),
    (FormationPreparationError(CANARY), "invalid_model_proposal", False, "FormationPreparationError"),
    (RuntimeError(CANARY), "recommendation_internal_error", False, "RuntimeError"),
])
def test_interpretation_failure_is_structured_not_silent(error, code, retryable, exception_type):
    formation = service(error=error)
    with pytest.raises(RuntimeError) as raised:
        asyncio.run(participant_agents.ParticipantAgentResolver(formation).recommend(
            context(), "synthetic goal", 3, target_count=2))
    failure = raised.value
    assert isinstance(failure, participant_agents.ParticipantRecommendationError)
    detail = failure.public_detail()
    assert detail == {"schemaVersion": "participant-recommendation-failure/1",
        "stage": "interpretation", "code": code, "retryable": retryable,
        "exceptionType": exception_type, "latencyMs": detail["latencyMs"]}
    assert isinstance(detail["latencyMs"], int) and detail["latencyMs"] >= 0
    assert CANARY not in json.dumps(detail) and CANARY not in str(failure)
    formation.recommend_async.assert_awaited_once()
    formation.recommend_brief.assert_not_called()


def test_unknown_exception_class_name_is_not_persisted_as_free_text():
    error_type = type(CANARY, (RuntimeError,), {})
    with pytest.raises(RuntimeError) as raised:
        asyncio.run(participant_agents.ParticipantAgentResolver(service(error=error_type(CANARY))).recommend(
            context(), "synthetic goal", 3))
    assert raised.value.public_detail()["exceptionType"] == "Exception"
    assert CANARY not in json.dumps(raised.value.public_detail())


def test_ranking_failure_is_not_misreported_as_language_or_capacity_failure():
    formation = service(ranking_error=ValueError(CANARY))
    with pytest.raises(RuntimeError) as raised:
        asyncio.run(participant_agents.ParticipantAgentResolver(formation).recommend(
            context(), "synthetic goal", 3, target_count=2))
    detail = raised.value.public_detail()
    assert detail["stage"] == "ranking" and detail["code"] == "recommendation_internal_error"
    assert detail["exceptionType"] == "ValueError" and not detail["retryable"]
    assert CANARY not in json.dumps(detail)


def test_request_validation_fails_before_paying_for_model():
    formation = service()
    with pytest.raises(RuntimeError) as raised:
        asyncio.run(participant_agents.ParticipantAgentResolver(formation).recommend(
            context(), "synthetic goal", 3, max_recommendations=0))
    assert raised.value.public_detail()["stage"] == "request"
    assert raised.value.public_detail()["code"] == "request_invalid"
    formation.recommend_async.assert_not_called()


@pytest.mark.parametrize("target", [0, 4])
def test_infeasible_explicit_target_has_quantity_failure_not_none(target):
    formation = service()
    with pytest.raises(RuntimeError) as raised:
        asyncio.run(participant_agents.ParticipantAgentResolver(formation).recommend(
            context(), "synthetic goal", 3, target_count=target))
    assert raised.value.public_detail()["code"] == "quantity_conflict"
    formation.recommend_async.assert_not_called()


def test_cancellation_is_not_hidden_as_business_failure():
    formation = service(error=asyncio.CancelledError())
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(participant_agents.ParticipantAgentResolver(formation).recommend(
            context(), "synthetic goal", 3))


def test_success_and_cached_brief_do_not_gain_failure_metadata_or_modify_original():
    formation = service()
    prior = SimpleNamespace(brief=GroupBrief(goal="original", required_capabilities=[{"id": "software_development"}]))
    original = prior.brief.model_dump()
    result = asyncio.run(participant_agents.ParticipantAgentResolver(formation).recommend(
        context(), "synthetic goal", 3, target_count=2, reuse_brief=True, prior_recommendation=prior))
    assert result is formation.recommend_brief.return_value
    assert prior.brief.model_dump() == original
    formation.recommend_async.assert_not_called()
    assert formation.recommend_brief.call_args.args[0].required_capabilities == prior.brief.required_capabilities
