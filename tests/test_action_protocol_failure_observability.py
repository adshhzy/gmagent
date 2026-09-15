"""Terminal call diagnostics must not alter the frozen Arbiter decision flow."""
import asyncio
from copy import deepcopy

import httpx
import pytest

from gmagent.action_protocol import ValidationContext, compile_action_plan
from gmagent.domain_contracts import SemanticObservation, UnifiedMessageObservation
from gmagent.intent_v65 import action_deliberation as deliberation
from gmagent.intent_v65.action_envelope import ActionDecisionEnvelope
from gmagent.provider_response_protocol import ProviderProtocolError
from gmagent.openai_compatible_chat import StructuredOutputError
from gmagent.runtime.call_observability import record_llm_call
from gmagent.runtime.state_store import RuntimeStateStore
from gmagent.schema import ChatMessage


def observer_meta():
    return {"provider": "deepseek", "model": "test", "latency_ms": 10,
            "usage": {"input_tokens": 100, "output_tokens": 10, "total_tokens": 110},
            "attempts": [{"attempt": 1, "status": "succeeded"}],
            "provider_call_count": 1, "semantic_invocation_count": 1,
            "attempt_count": 1, "retry_count": 0}


@pytest.fixture
def run(monkeypatch):
    async def forbid_network(*args, **kwargs):
        raise AssertionError("This test must never reach the network")

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", forbid_network)
    monkeypatch.setattr(deliberation, "build_action_arbiter_payload", lambda *args: {})
    monkeypatch.setattr(deliberation, "action_arbitration_reason", lambda *args: "test_required")

    def invoke(provider, meta):
        monkeypatch.setattr(deliberation, "arbitrate_action", provider)
        return asyncio.run(deliberation.deliberate_actions(
            message=None, observation=SemanticObservation(message_id="m1"),
            provider_required=True, call_meta=meta, recent_messages=[],
            recent_interventions=[], group_members=[], work_items=[],
            open_obligations=[], formation_policy="assisted", runtime_facts={}, model="test"))
    return invoke


def record(meta, action_result):
    observation = UnifiedMessageObservation(message_id="m1")
    plan = compile_action_plan(observation, ValidationContext(
        message_id="m1", group_id="g1", author="tester"))
    decision = {"action": "silence", "external_action": "none", "should_speak": False}
    before = deepcopy(decision)
    store = RuntimeStateStore()
    call = record_llm_call(store, ChatMessage(
        id="m1", groupId="g1", author="tester", text="test",
        timestamp="2026-09-15T00:00:00Z"), observation,
        observation.to_compatibility_intent_result(), plan, meta, [], [], decision, {},
        action_decision=action_result.decision)
    assert decision == before and not call["should_speak"]
    assert call["gm_action"] == "silence" and call["agent_task_ids"] == []
    assert call["llm_proposal"]["interaction"] is None
    assert call["llm_proposal"]["execution"] == []
    return call


@pytest.mark.parametrize("usage_known", [True, False])
@pytest.mark.parametrize("failure_type", ["protocol", "structured"])
def test_failure_records_all_physical_attempts_and_cost_without_new_action(run, usage_known, failure_type):
    response_meta = {
        "http_status": 200, "response_body_length": 73,
        "response_body_sha256": "a" * 64, "json_decode_status": "decoded",
        "response_body_type": "dict", "usage_available": usage_known,
    }
    error = (ProviderProtocolError("provider_invalid_tool_calls", response_meta)
             if failure_type == "protocol" else StructuredOutputError(
                 "Schema mismatch", category="schema_validation_failed",
                 response_meta=response_meta, output_text="{}"))
    error.planner_meta = {**error.response_meta, "provider": "deepseek", "model": "test",
        "attempt_count": 2, "retry_count": 1, "latency_ms": 20,
        "usage_complete": usage_known,
        "usage": {"input_tokens": 40, "output_tokens": 4, "total_tokens": 44} if usage_known else {},
        "attempts": [{"attempt": n, "status": "failed", "failure_category": error.category,
                      "provider_protocol": error.response_meta} for n in (1, 2)]}
    original_error_meta = deepcopy(error.planner_meta)

    async def failed(*args, **kwargs):
        raise error

    meta = observer_meta()
    result = run(failed, meta)
    assert result.decision_count == 0
    assert result.decision == ActionDecisionEnvelope(message_id="m1")
    assert meta["provider_call_count"] == meta["attempt_count"] == 3
    assert meta["semantic_invocation_count"] == 2 and meta["retry_count"] == 1
    assert meta["latency_ms"] == 30
    assert meta["usage"]["total_tokens"] == (154 if usage_known else 110)
    assert [a["attempt"] for a in meta["attempts"]] == [1, 2, 3]
    assert all(a["semantic_phase"] == "action_arbiter" for a in meta["attempts"][1:])
    assert meta["action_call_failure"]["diagnostics"] == original_error_meta
    assert error.planner_meta == original_error_meta
    call = record(meta, result)
    assert call["call_failed"] is True and call["callFailed"] is True
    assert call["failure_category"] == error.category
    assert call["failure_phase"] == "action_arbiter"
    assert call["action_call_failure"]["type"] == type(error).__name__
    assert call["action_call_failure"]["diagnostics"]["http_status"] == 200
    assert call["action_call_failure"]["usage_complete"] is usage_known
    assert call["provider_call_count"] == call["attempt_count"] == 3
    assert call["total_tokens"] == (154 if usage_known else 110)
    meta["action_call_failure"]["diagnostics"]["http_status"] = 999
    assert call["action_call_failure"]["diagnostics"]["http_status"] == 200


def test_successful_empty_decision_still_records_success(run):
    decision = ActionDecisionEnvelope(message_id="m1")

    async def succeeded(*args, **kwargs):
        return decision, {"usage": {"total_tokens": 22}, "latency_ms": 20,
                          "attempt_count": 1, "attempts": [{"attempt": 1, "status": "succeeded"}]}

    meta = observer_meta()
    result = run(succeeded, meta)
    assert result.decision is decision and result.decision_count == 1
    assert "action_call_failure" not in meta
    call = record(meta, result)
    assert call["call_failed"] is False and call["callFailed"] is False
    assert call["failure_category"] is None and call["failure_phase"] is None
    assert call["attempt_count"] == 2 and call["total_tokens"] == 132


def test_unknown_failure_is_failed_without_fabricating_cost_or_protocol_category(run):
    async def failed(*args, **kwargs):
        raise RuntimeError("provider_invalid_tool_calls")

    meta = observer_meta()
    result = run(failed, meta)
    assert result.decision_count == 0 and result.decision == ActionDecisionEnvelope(message_id="m1")
    assert meta["attempt_count"] == 1
    assert meta["usage"]["total_tokens"] == 110
    assert meta["action_call_failure"] == {
        "type": "RuntimeError", "category": "RuntimeError", "phase": "action_arbiter",
        "usage_complete": False, "diagnostics": None}
    assert record(meta, result)["call_failed"] is True


@pytest.mark.parametrize("error_field", ["action_arbiter_error", "action_decision_error"])
def test_legacy_terminal_error_marker_cannot_record_success(error_field):
    from gmagent.intent_v65.action_deliberation import DeliberationResult

    meta = observer_meta()
    meta[error_field] = "Legacy failure without planner metadata"
    call = record(meta, DeliberationResult(ActionDecisionEnvelope(message_id="m1")))
    assert call["call_failed"] is True and call["callFailed"] is True
    assert call["total_tokens"] == 110 and call["attempt_count"] == 1
