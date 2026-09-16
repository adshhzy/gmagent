"""A failed retry cannot erase prior billed usage or claim unknown cost is zero."""
import asyncio
from copy import deepcopy

import pytest

from gmagent import structured_llm as skills
from gmagent.openai_compatible_chat import StructuredOutputError
from gmagent.provider_response_protocol import ProviderProtocolError


KNOWN = {"input_tokens": 100, "output_tokens": 10, "total_tokens": 110,
         "cache_read_tokens": 40, "cache_miss_tokens": 60}
SUCCESS_USAGE = {"input_tokens": 20, "output_tokens": 2, "total_tokens": 22}


def structure_error():
    return StructuredOutputError(
        "offline schema failure", category="schema_invalid", output_text="{}",
        response_meta={"usage": deepcopy(KNOWN), "usage_available": True},
    )


@pytest.fixture
def runner(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-usage-only")
    monkeypatch.setenv("GM_AGENT_MOCK", "0")
    monkeypatch.setenv("GM_AGENT_MOCK_LLM", "0")
    monkeypatch.setattr(skills, "_retry_backoff_seconds", lambda _: 0)
    pending, calls = [], []

    async def provider(payload, **kwargs):
        calls.append(deepcopy(payload))
        assert pending, "No unbudgeted attempt allowed"
        outcome = pending.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return {"value": "unchanged"}, {"usage": deepcopy(SUCCESS_USAGE), "usage_available": True}

    monkeypatch.setattr(skills, "_call_provider", provider)

    def run(outcomes):
        pending.extend(outcomes)
        return asyncio.run(skills.run_structured_skill(
            {"message": "unchanged input"}, instructions="unchanged instruction",
            output_name="usage_only_test", output_schema={"type": "object"},
            parse_output=lambda raw: raw, model="deepseek:deepseek-v4-flash",
            retry_limit=len(outcomes) - 1,
        ))

    return run, calls


@pytest.mark.parametrize("terminal", [TimeoutError, ValueError])
def test_structure_failure_then_generic_error_retains_known_cost(runner, terminal):
    run, calls = runner
    with pytest.raises(terminal) as caught:
        run([structure_error(), terminal("offline terminal failure")])
    meta = caught.value.planner_meta
    assert len(calls) == meta["attempt_count"] == 2
    assert meta["usage"]["total_tokens"] == 110
    assert meta["usage"]["cache_read_tokens"] == 40
    assert meta["usage"]["cache_miss_tokens"] == 60
    assert meta["usage_available"] is False
    assert meta["usage_complete"] is False and meta["usage_unknown_attempts"] == [2]
    assert meta["attempts"][0]["usage"] == KNOWN


def test_transport_failure_then_success_does_not_claim_complete_cost(runner):
    run, calls = runner
    result, meta = run([TimeoutError("offline timeout"), "success"])
    assert result == {"value": "unchanged"}
    assert len(calls) == meta["attempt_count"] == 2
    assert calls[0] == calls[1]  # Transport retries still resend unchanged input.
    assert meta["usage_available"] is True and meta["usage"]["total_tokens"] == 22
    assert meta["usage_complete"] is False and meta["usage_unknown_attempts"] == [1]


def test_known_structure_failure_and_success_sum_without_unknown_cost(runner):
    run, calls = runner
    _, meta = run([structure_error(), "success"])
    assert len(calls) == 2 and meta["usage"]["total_tokens"] == 132
    assert meta["usage_complete"] is True and meta["usage_unknown_attempts"] == []


def test_two_known_structure_failures_retain_all_cost(runner):
    run, calls = runner
    with pytest.raises(StructuredOutputError) as caught:
        run([structure_error(), structure_error()])
    meta = caught.value.planner_meta
    assert len(calls) == 2 and meta["usage"]["total_tokens"] == 220
    assert meta["usage_complete"] is True and meta["usage_unknown_attempts"] == []


def test_first_transport_failure_has_unknown_usage_not_observed_zero(runner):
    run, calls = runner
    with pytest.raises(TimeoutError) as caught:
        run([TimeoutError("offline timeout")])
    meta = caught.value.planner_meta
    assert len(calls) == 1 and meta["usage_available"] is False
    assert meta["usage_complete"] is False and meta["usage_unknown_attempts"] == [1]


def test_known_protocol_failure_still_aggregates_and_retains_protocol_audit(runner):
    run, calls = runner
    protocol = ProviderProtocolError("provider_invalid_arguments", {
        "usage": {"input_tokens": 3, "output_tokens": 2, "total_tokens": 5},
        "usage_available": True,
    })
    with pytest.raises(ProviderProtocolError) as caught:
        run([structure_error(), protocol])
    meta = caught.value.planner_meta
    assert len(calls) == 2 and meta["usage"]["total_tokens"] == 115
    assert meta["protocol_failure_count"] == 1 and meta["usage_complete"] is True
    assert meta["attempts"][1]["provider_protocol"] == protocol.response_meta
