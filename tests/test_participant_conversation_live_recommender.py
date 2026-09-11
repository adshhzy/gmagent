"""Read-only live-recommendation diagnostic adapter; no network calls."""
import asyncio

import pytest

from scripts.evaluate_participant_operations import fixture_context
from scripts.participant_conversation_live_recommender import (
    EvaluationLiveAgentResolver, RecordingInterpreter,
)


def test_real_adapter_has_no_session_store_and_records_catalog_fingerprint(monkeypatch):
    monkeypatch.delenv("GM_AGENT_DIRECTORY_PATH", raising=False)
    resolver = EvaluationLiveAgentResolver()
    assert resolver.service.store is None
    assert len(resolver.catalog_sha256) == 64
    assert resolver.calls == 0 and resolver.records == []


def test_interpreter_records_reported_usage_without_copying_provider_payload(monkeypatch):
    async def fake(self, **kwargs):
        return "parsed", {"provider": "fixture", "model": "fixture-model", "usedMock": False,
                          "usage": {"prompt_tokens": 12, "completion_tokens": 7}}

    monkeypatch.setattr("gmagent.group_formation.llm_interpreter.GroupFormationLLMInterpreter.interpret_request", fake)
    interpreter = RecordingInterpreter()
    result, _ = asyncio.run(interpreter.interpret_request(text="synthetic"))
    assert result == "parsed"
    observed = interpreter.observations[0]
    assert observed["returned"] and observed["totalTokens"] == 19
    assert observed["usedMock"] is False


def test_adapter_records_real_response_and_refuses_mock_flag(monkeypatch):
    monkeypatch.delenv("GM_AGENT_DIRECTORY_PATH", raising=False)
    context, drafts, _ = fixture_context({"id": "synthetic", "text": "synthetic", "fixture": "mixed"})

    async def fake(self, *args, **kwargs):
        return drafts[0].agent_recommendation

    monkeypatch.setattr("gmagent.group_formation.participant_agents.ParticipantAgentResolver.recommend", fake)
    resolver = EvaluationLiveAgentResolver()
    result = asyncio.run(resolver.recommend(context, "purpose", 3, target_count=2, reuse_brief=True))
    assert result is drafts[0].agent_recommendation
    assert resolver.calls == 1 and resolver.records[0]["proposalCounts"] == [1, 1, 1]
    assert resolver.records[0]["targetCount"] == 2
    assert resolver.records[0]["reuseBrief"]
    assert resolver.records[0]["modelCalls"] == []
    with pytest.raises(ValueError, match="cannot request mock"):
        asyncio.run(resolver.recommend(context, "purpose", 3, force_mock=True))
