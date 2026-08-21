from __future__ import annotations

import asyncio
import json

import gmagent.openai_client as openai_client
from gmagent.prompt_cache import (
    aggregate_call_cache_usage,
    build_prompt_cache_diagnostics,
    extract_call_cache_usage,
    normalize_cache_usage,
    serialize_prompt_payload,
)


def _diagnostics(payload: dict) -> dict:
    return build_prompt_cache_diagnostics(
        payload,
        model="gpt-5.4-mini",
        instructions="stable instructions",
        output_name="test_contract",
        output_schema={
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    )


def test_prompt_serialization_preserves_intentional_order_without_whitespace() -> None:
    payload = {
        "skill": "intent",
        "group_members": [{"id": "member-1"}],
        "current_message": {"id": "m1"},
    }

    encoded = serialize_prompt_payload(payload)

    assert encoded == (
        '{"skill":"intent","group_members":[{"id":"member-1"}],'
        '"current_message":{"id":"m1"}}'
    )


def test_prompt_cache_key_ignores_turn_delta_but_changes_with_roster() -> None:
    first = {
        "skill": "intent",
        "group_members": [{"id": "member-1"}],
        "available_agents": [{"id": "agent-1"}],
        "current_message": {"id": "m1", "text": "first"},
    }
    second = {
        **first,
        "current_message": {"id": "m2", "text": "second"},
    }
    other_group = {
        **second,
        "available_agents": [{"id": "agent-2"}],
    }

    assert _diagnostics(first)["prompt_cache_key"] == _diagnostics(second)["prompt_cache_key"]
    assert _diagnostics(first)["prompt_cache_key"] != _diagnostics(other_group)["prompt_cache_key"]


def test_cache_usage_normalizes_provider_specific_fields() -> None:
    deepseek = normalize_cache_usage(
        {
            "prompt_cache_hit_tokens": 4352,
            "prompt_cache_miss_tokens": 5226,
        },
        input_tokens=9578,
    )
    openai = normalize_cache_usage(
        {
            "input_tokens_details": {
                "cached_tokens": 1920,
                "cache_write_tokens": 128,
            },
        },
        input_tokens=2006,
    )
    bailian = normalize_cache_usage(
        {
            "prompt_tokens_details": {
                "cached_tokens": 2048,
                "cache_creation_input_tokens": 256,
            },
        },
        input_tokens=3019,
    )

    assert deepseek == {
        "cache_read_tokens": 4352,
        "cache_write_tokens": 0,
        "cache_miss_tokens": 5226,
        "cache_hit_ratio": 0.454375,
    }
    assert openai["cache_read_tokens"] == 1920
    assert openai["cache_write_tokens"] == 128
    assert openai["cache_miss_tokens"] == 86
    assert bailian["cache_read_tokens"] == 2048
    assert bailian["cache_write_tokens"] == 256
    assert bailian["cache_miss_tokens"] == 971


def test_persisted_openai_cache_usage_is_extracted_from_raw_details() -> None:
    usage = extract_call_cache_usage({
        "input_tokens": 1000,
        "output_tokens": 100,
        "total_tokens": 1100,
        "usage": {
            "input_tokens": 1000,
            "output_tokens": 100,
            "raw": {
                "input_tokens_details": {
                    "cached_tokens": 600,
                    "cache_write_tokens": 128,
                },
            },
        },
    })

    assert usage == {
        "input_tokens": 1000,
        "output_tokens": 100,
        "cache_read_tokens": 600,
        "cache_write_tokens": 128,
        "cache_miss_tokens": 400,
        "cache_hit_ratio": 0.6,
        "cache_metrics_observed": True,
        "cache_hit": True,
    }


def test_cache_aggregate_distinguishes_zero_hit_from_missing_telemetry() -> None:
    summary = aggregate_call_cache_usage([
        {
            "input_tokens": 1000,
            "usage": {
                "raw": {
                    "prompt_cache_hit_tokens": 600,
                    "prompt_cache_miss_tokens": 400,
                },
            },
        },
        {
            "input_tokens": 500,
            "usage": {
                "raw": {
                    "prompt_tokens_details": {"cached_tokens": 0},
                },
            },
        },
        {
            "input_tokens": 250,
            "usage": {"raw": {"provider_did_not_return_cache_metrics": True}},
        },
    ])

    assert summary["input_tokens"] == 1750
    assert summary["cache_read_tokens"] == 600
    assert summary["cache_miss_tokens"] == 900
    assert summary["cache_metrics_observed_calls"] == 2
    assert summary["cache_hit_calls"] == 1
    assert summary["cache_hit_ratio"] == 0.4
    assert summary["cache_request_hit_rate"] == 0.5
    assert summary["cache_telemetry_coverage"] == 0.666667


def test_persisted_provider_attempt_cache_usage_is_observable() -> None:
    summary = aggregate_call_cache_usage([{
        "input_tokens": 8440,
        "output_tokens": 1109,
        "cache_read_tokens": 5888,
        "cache_miss_tokens": 2552,
        "usage": {
            "input_tokens": 8440,
            "output_tokens": 1109,
            "cache_read_tokens": 5888,
            "cache_miss_tokens": 2552,
        },
        "attempts": [{
            "usage": {
                "raw": {
                    "prompt_tokens": 8440,
                    "prompt_cache_hit_tokens": 5888,
                    "prompt_cache_miss_tokens": 2552,
                },
            },
        }],
    }])

    assert summary["cache_metrics_observed_calls"] == 1
    assert summary["cache_hit_calls"] == 1
    assert summary["cache_read_tokens"] == 5888
    assert summary["cache_hit_ratio"] == 0.69763


def test_normalized_positive_cache_read_is_observable_without_raw_usage() -> None:
    summary = aggregate_call_cache_usage([{
        "input_tokens": 5796,
        "output_tokens": 1466,
        "cache_read_tokens": 4864,
        "cache_write_tokens": 0,
        "cache_miss_tokens": 932,
        "usage": {
            "input_tokens": 5796,
            "output_tokens": 1466,
            "cache_read_tokens": 4864,
            "cache_write_tokens": 0,
            "cache_miss_tokens": 932,
        },
    }])

    assert summary["cache_metrics_observed_calls"] == 1
    assert summary["cache_hit_calls"] == 1
    assert summary["cache_read_tokens"] == 4864
    assert summary["cache_hit_ratio"] == 0.839199


def test_openai_request_sends_stable_prompt_cache_key(monkeypatch) -> None:
    captured: dict = {}

    class FakeResponse:
        status_code = 200
        text = ""

        @staticmethod
        def json() -> dict:
            return {
                "id": "resp-cache",
                "output_text": "{}",
                "usage": {
                    "input_tokens": 1500,
                    "output_tokens": 2,
                    "total_tokens": 1502,
                    "input_tokens_details": {"cached_tokens": 1024},
                },
            }

    class FakeClient:
        def __init__(self, *, timeout: float) -> None:
            captured["timeout"] = timeout

        async def __aenter__(self) -> "FakeClient":
            return self

        async def __aexit__(self, *args) -> None:
            return None

        async def post(self, url: str, *, headers: dict, json: dict) -> FakeResponse:
            captured["url"] = url
            captured["headers"] = headers
            captured["body"] = json
            return FakeResponse()

    monkeypatch.setattr(openai_client.httpx, "AsyncClient", FakeClient)
    payload = {
        "skill": "intent",
        "group_members": [{"id": "member-1"}],
        "available_agents": [{"id": "agent-1"}],
        "current_message": {"id": "m1"},
    }

    result, meta = asyncio.run(openai_client.call_openai_structured_skill(
        payload,
        api_key="test",
        model="gpt-5.4-mini",
        reasoning_effort="low",
        timeout_seconds=10,
        instructions="stable instructions",
        output_name="test_contract",
        output_schema={
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
        parse_output=json.loads,
    ))

    assert result == {}
    assert captured["body"]["prompt_cache_key"] == meta["prompt_cache_key"]
    assert meta["prompt_cache_key_sent"] is True
    assert captured["body"]["input"][1]["content"] == serialize_prompt_payload(payload)
    assert meta["usage"]["cache_read_tokens"] == 1024
    assert meta["usage"]["cache_hit_ratio"] == 0.682667
