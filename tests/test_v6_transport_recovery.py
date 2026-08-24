from __future__ import annotations

import asyncio

import pytest

pytestmark = pytest.mark.skip(reason="V6.4 batch envelope replaced by V6.5 fact-only envelope")

import gmagent.intent_v6.recovery as recovery
from gmagent.intent_v6.contracts import (
    UnifiedIntentBatchV6,
    UnifiedMessageObservationV6,
)
from gmagent.openai_compatible_chat import StructuredOutputError
from gmagent.schema import MessageAct


def test_full_batch_gets_one_final_retry_after_malformed_json(monkeypatch) -> None:
    calls: list[dict] = []

    async def invoke(payload, **_kwargs):
        calls.append(payload)
        if len(calls) == 1:
            raise StructuredOutputError(
                "invalid structured JSON",
                category="invalid_json_arguments",
                response_meta={"usage": {"input_tokens": 3}},
                output_text="{",
            )
        return UnifiedIntentBatchV6(message_results=[
            UnifiedMessageObservationV6(
                message_id="m1",
                message_acts=[MessageAct(
                    act_type="social",
                    evidence_message_ids=["m1"],
                    confidence=1,
                )],
            ),
        ]), {
            "attempt_count": 1,
            "retry_count": 0,
            "attempts": [{"attempt": 1, "status": "succeeded"}],
            "usage": {"input_tokens": 4},
        }

    monkeypatch.setattr(recovery, "invoke_v6_provider", invoke)
    result, meta = asyncio.run(recovery.run_v6_intent_planner(
        {"messages": [{"message_id": "m1"}]},
        force_mock=False,
        model="deepseek:deepseek-v4-flash",
    ))

    assert [item.message_id for item in result.message_results] == ["m1"]
    assert len(calls) == 2
    assert "structured_retry_feedback" not in calls[0]
    assert calls[1]["structured_retry_feedback"]["attempt"] == 2
    assert meta["provider_call_count"] == 2
    assert meta["retry_count"] == 1
    assert meta["top_level_structured_recovery_count"] == 1
    assert meta["serial_fallback_count"] == 0


def test_per_message_contract_recovery_has_three_bounded_attempts() -> None:
    assert recovery.SERIAL_RECOVERY_LIMIT == 3


def test_malformed_batch_isolated_then_recovered_per_message(monkeypatch) -> None:
    calls: list[dict] = []

    async def invoke(payload, **_kwargs):
        calls.append(payload)
        if len(calls) <= 2:
            raise StructuredOutputError(
                "invalid V6 JSON",
                category="invalid_json",
                response_meta={"usage": {"input_tokens": 2}},
                output_text="{",
            )
        return UnifiedIntentBatchV6(message_results=[
            UnifiedMessageObservationV6(
                message_id="m1",
                message_acts=[MessageAct(
                    act_type="social",
                    evidence_message_ids=["m1"],
                    confidence=1,
                )],
            ),
        ]), {
            "attempt_count": 1,
            "retry_count": 0,
            "attempts": [{"attempt": 1, "status": "succeeded"}],
            "usage": {},
        }

    monkeypatch.setattr(recovery, "invoke_v6_provider", invoke)
    result, meta = asyncio.run(recovery.run_v6_intent_planner(
        {"messages": [{"message_id": "m1"}]},
        force_mock=False,
        model="deepseek:deepseek-v4-flash",
    ))

    assert [item.message_id for item in result.message_results] == ["m1"]
    assert len(calls) == 3
    assert calls[2]["structured_retry_feedback"]["category"] == (
        "transport_structured_output"
    )
    assert meta["top_level_structured_recovery_count"] == 1
    assert meta["serial_fallback_count"] == 1
    assert meta["unresolved_message_count"] == 0


def test_malformed_single_message_never_escapes_recovery_boundary(
    monkeypatch,
) -> None:
    calls: list[dict] = []

    async def invoke(payload, **_kwargs):
        calls.append(payload)
        raise StructuredOutputError(
            "invalid V6 JSON",
            category="invalid_json",
            response_meta={},
            output_text="{",
        )

    monkeypatch.setattr(recovery, "invoke_v6_provider", invoke)
    result, meta = asyncio.run(recovery.run_v6_intent_planner(
        {"messages": [{"message_id": "m1"}]},
        force_mock=False,
        model="deepseek:deepseek-v4-flash",
    ))

    assert result.message_results == []
    assert result.invalid_message_results[0]["message_id"] == "m1"
    assert len(calls) == 4
    assert meta["unresolved_message_count"] == 1
    assert meta["serial_fallback_count"] == 2


def test_per_message_recovery_stops_after_repeated_diagnostic(monkeypatch) -> None:
    calls: list[dict] = []
    diagnostic = {
        "message_id": "m1",
        "item_index": 0,
        "category": "message_schema_validation",
        "error": "new_intent create requires a title field operation",
        "invalid_observation": {
            "message_id": "m1",
            "message_acts": [],
            "task_deltas": [{"event_type": "create"}],
            "context_links": [],
        },
    }

    async def invoke(payload, **_kwargs):
        calls.append(payload)
        return UnifiedIntentBatchV6(
            message_results=[],
            invalid_message_results=[diagnostic],
        ), {
            "attempt_count": 1,
            "retry_count": 0,
            "attempts": [{"attempt": 1, "status": "succeeded"}],
            "usage": {},
        }

    monkeypatch.setattr(recovery, "invoke_v6_provider", invoke)
    result, meta = asyncio.run(recovery.run_v6_intent_planner(
        {"messages": [{"message_id": "m1"}]},
        force_mock=False,
        model="deepseek:deepseek-v4-flash",
    ))

    assert result.message_results == []
    assert len(calls) == 3
    assert calls[1]["structured_retry_feedback"]["error_code"] == (
        "new_intent_create_missing_title"
    )
    assert calls[1]["structured_retry_feedback"]["rejected_observation"] == (
        diagnostic["invalid_observation"]
    )
    assert meta["serial_fallback_count"] == 2


def test_extraneous_historical_observations_are_audited_not_retried(monkeypatch) -> None:
    current = UnifiedMessageObservationV6(
        message_id="m2",
        message_acts=[MessageAct(
            act_type="inform", evidence_message_ids=["m2"], confidence=1,
        )],
    )
    extra = {
        "message_id": "m1", "category": "message_schema_validation",
        "error": "unknown_message_id:m1",
    }

    async def invoke(_payload, **_kwargs):
        return UnifiedIntentBatchV6(
            message_results=[current], invalid_message_results=[extra],
        ), {
            "attempt_count": 1, "retry_count": 0,
            "attempts": [{"attempt": 1, "status": "succeeded"}],
            "usage": {},
        }

    monkeypatch.setattr(recovery, "invoke_v6_provider", invoke)
    result, meta = asyncio.run(recovery.run_v6_intent_planner(
        {"messages": [{"message_id": "m2"}]},
        force_mock=False,
        model="deepseek:deepseek-v4-flash",
    ))

    assert [item.message_id for item in result.message_results] == ["m2"]
    assert meta["initial_invalid_message_count"] == 0
    assert meta["unresolved_message_count"] == 0
    assert meta["ignored_extraneous_message_count"] == 1
