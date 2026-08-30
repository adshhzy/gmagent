from __future__ import annotations

import asyncio

import httpx
import json
import pytest

import gmagent.deepseek_client as deepseek_client
import gmagent.modelarts_client as modelarts_client
import gmagent.openai_client as openai_client
import gmagent.volcengine_client as volcengine_client
from gmagent.bailian_client import _extract_chat_output_text
from gmagent.deepseek_client import _strict_inference_base_url
from gmagent.engine import GMAgentEngine
from gmagent.intent_skill import INTENT_SKILL_INSTRUCTIONS
from gmagent.model_catalog import (
    BAILIAN_DISCOVERED_MODEL_COUNT,
    BAILIAN_MODELS,
    BAILIAN_VERIFIED_ACCESSIBLE_MODELS,
    DEEPSEEK_DISCOVERED_MODEL_COUNT,
    DEEPSEEK_MODELS,
    DEEPSEEK_VERIFIED_ACCESSIBLE_MODELS,
    DEFAULT_GM_MODEL,
    MODELARTS_DISCOVERED_MODEL_COUNT,
    MODELARTS_MODELS,
    MODELARTS_VERIFIED_ACCESSIBLE_MODELS,
    VOLCENGINE_DISCOVERED_MODEL_COUNT,
    VOLCENGINE_MODELS,
    VOLCENGINE_VERIFIED_ACCESSIBLE_MODELS,
    api_model_name,
    build_model_options,
    configured_volcengine_models,
    default_available_models,
    is_model_accessible,
    provider_for_model,
)
from gmagent.message_act_skill import (
    MessageActBatchResult,
    MessageActItem,
    _parse_output as _parse_message_act_output,
)
from gmagent.openai_compatible_chat import (
    OpenAICompatibleAPIError,
    StructuredOutputError,
    _parse_intent_output,
    _parse_task_delta_output,
    extract_tool_call_arguments,
    normalize_intent_schema_aliases,
    normalize_json_output,
)
from gmagent.schema import MessageAct, empty_intent_result


def test_operational_prohibitions_are_not_prompted_as_harassment() -> None:
    assert "别自动修复" in INTENT_SKILL_INSTRUCTIONS
    assert "不得触发安全提醒" in INTENT_SKILL_INSTRUCTIONS


def test_task_delta_parser_is_strict_and_retains_native_contract() -> None:
    raw = json.dumps({
        "schema_version": "3.0",
        "is_task_related": True,
        "message_role_in_task": "new_task",
        "task_deltas": [{
            "event_type": "create",
            "operation": "propose_update",
            "link_type": "new_intent",
            "link_id": None,
            "formation_signal": "task_proposed",
            "field_ops": [{
                "field": "title",
                "operation": "set",
                "value": "支付异常排查",
                "semantic_key": "title",
                "conflict_key": None,
                "target_fact_ids": [],
                "evidence_message_ids": ["m1"],
                "reason": "明确任务",
            }],
            "user_execution_plan": None,
            "evidence_message_ids": ["m1"],
            "reason_codes": ["explicit_task_request"],
            "reason_summary": "用户要求排查",
            "confidence": 0.95,
        }],
        "context_links": [],
        "collaboration_signal": {
            "kind": "none",
            "target_user": None,
            "target_scope": "agent_only",
            "urgency": "low",
            "reason_codes": [],
            "reason": "",
            "confidence": 1,
        },
        "execution_decision": {
            "action": "skip",
            "request_target": "unspecified",
            "addressing_basis": "none",
            "kind": "none",
            "context_mode": "full_context",
            "retrieval_scope": "current_scope",
            "retrieval_query": "",
            "reason_codes": [],
            "reason": "",
            "confidence": 1,
        },
    }, ensure_ascii=False)

    result = _parse_task_delta_output(raw)
    assert result.task_events[0].task_description.title == "支付异常排查"
    assert result.canonical_task_deltas[0]["field_ops"][0]["field"] == "title"

    missing_advisory_confidence = json.loads(raw)
    del missing_advisory_confidence["task_deltas"][0]["confidence"]
    confidence_repairs: list[str] = []
    recovered_confidence = _parse_task_delta_output(
        json.dumps(missing_advisory_confidence, ensure_ascii=False),
        confidence_repairs,
    )
    assert recovered_confidence.canonical_task_deltas[0]["confidence"] == 0.75
    assert confidence_repairs == [
        "defaulted_advisory_confidence:intent_result.task_deltas[0].confidence",
        "structural_work_relation_default:task_deltas[0]:independent_work",
    ]

    concatenated_repairs: list[str] = []
    concatenated = _parse_task_delta_output(
        raw + json.dumps({"provider_trace": "ignored"}),
        concatenated_repairs,
    )
    assert concatenated.canonical_task_deltas[0]["field_ops"][0]["field"] == "title"
    assert concatenated_repairs == [
        "structural_work_relation_default:task_deltas[0]:independent_work",
        "trimmed_trailing_output_after_valid_task_delta_json"
    ]

    selected_repairs: list[str] = []
    selected = _parse_task_delta_output(
        json.dumps({"draft": True}) + raw,
        selected_repairs,
    )
    assert selected.canonical_task_deltas[0]["field_ops"][0]["field"] == "title"
    assert selected_repairs == [
        "structural_work_relation_default:task_deltas[0]:independent_work",
        "selected_unique_valid_task_delta_json_from_concatenated_output:2"
    ]

    with pytest.raises(json.JSONDecodeError, match="Ambiguous multiple valid"):
        _parse_task_delta_output(raw + raw)

    punctuation_repairs: list[str] = []
    missing_property_separator = raw.replace(
        '"is_task_related": true, "message_role_in_task"',
        '"is_task_related": true "message_role_in_task"',
        1,
    )
    repaired = _parse_task_delta_output(
        missing_property_separator,
        punctuation_repairs,
    )
    assert repaired.task_events[0].task_description.title == "支付异常排查"
    assert "repaired_common_structured_json_syntax" in punctuation_repairs

    semicolon_repairs: list[str] = []
    semicolon_separator = raw.replace(
        '"is_task_related": true,',
        '"is_task_related": true;',
        1,
    )
    assert semicolon_separator != raw
    semicolon_repaired = _parse_task_delta_output(
        semicolon_separator,
        semicolon_repairs,
    )
    assert semicolon_repaired.task_events[0].task_description.title == "支付异常排查"
    assert "repaired_common_structured_json_syntax" in semicolon_repairs

    misplaced = json.loads(raw)
    sole_delta = misplaced["task_deltas"][0]
    for field_name in (
        "evidence_message_ids",
        "reason_codes",
        "reason_summary",
        "confidence",
    ):
        misplaced[field_name] = sole_delta.pop(field_name)
    misplaced_repairs: list[str] = []
    misplaced_result = _parse_task_delta_output(
        json.dumps(misplaced, ensure_ascii=False),
        misplaced_repairs,
    )
    assert misplaced_result.canonical_task_deltas[0]["reason_summary"] == "用户要求排查"
    assert {
        item.split(":", 1)[0] for item in misplaced_repairs
    } >= {"unique_task_delta_root_field_projection"}

    ambiguous_misplaced = json.loads(raw)
    ambiguous_misplaced["task_deltas"].append(
        dict(ambiguous_misplaced["task_deltas"][0])
    )
    ambiguous_misplaced["confidence"] = 0.8
    with pytest.raises(ValueError, match="Extra inputs are not permitted"):
        _parse_task_delta_output(
            json.dumps(ambiguous_misplaced, ensure_ascii=False),
        )

    balanced_repairs: list[str] = []
    missing_final_delimiters = raw[:-2]
    balanced = _parse_task_delta_output(
        missing_final_delimiters,
        balanced_repairs,
    )
    assert balanced.task_events[0].task_description.title == "支付异常排查"
    assert "repaired_common_structured_json_syntax" in balanced_repairs

    premature_task_delta_close = raw.replace(
        '], "user_execution_plan"',
        ']], "user_execution_plan"',
        1,
    ).replace(
        '}, "context_links"',
        ', "context_links"',
        1,
    )
    delimiter_repairs: list[str] = []
    delimiter_repaired = _parse_task_delta_output(
        premature_task_delta_close,
        delimiter_repairs,
    )
    assert delimiter_repaired.task_events[0].task_description.title == "支付异常排查"
    assert "repaired_common_structured_json_syntax" in delimiter_repairs

    invalid = json.loads(raw)
    invalid["task_deltas"][0]["field_ops"][0]["operation"] = "append"
    with pytest.raises(ValueError):
        _parse_task_delta_output(json.dumps(invalid, ensure_ascii=False))

    canonical = json.loads(raw)
    canonical["task_deltas"][0]["field_ops"][0]["operation"] = "add"
    canonical["task_deltas"][0]["operation"] = "commit_update"
    canonical["task_deltas"][0]["reason_codes"].append("state_title_match")
    canonical["context_links"] = [{
        "link_type": "candidate",
        "link_id": "candidate-1",
        "task_title": "支付异常排查",
        "relation": "references",
        "reason_codes": ["existing_candidate_match", "state_title_match"],
        "confidence": 0.9,
    }, {
        "link_type": "candidate",
        "link_id": None,
        "task_title": "无法定位的引用",
        "relation": "references",
        "reason_codes": ["state_title_match"],
        "confidence": 0.5,
    }]
    canonical["execution_decision"]["addressing_basis"] = "explicit_owner"
    repairs: list[str] = []
    normalized = _parse_task_delta_output(
        json.dumps(canonical, ensure_ascii=False),
        repairs,
    )
    assert normalized.canonical_task_deltas[0]["field_ops"][0]["operation"] == "set"
    assert normalized.canonical_task_deltas[0]["operation"] == "require_confirmation"
    assert "state_title_match" in normalized.canonical_task_deltas[0]["reason_codes"]
    assert "state_title_match" in normalized.canonical_context_links[0]["reason_codes"]
    assert "state_title_match" not in normalized.context_links[0].reason_codes
    assert normalized.canonical_context_links[1]["link_id"] is None
    assert len(normalized.context_links) == 1
    assert normalized.execution_decision.addressing_basis == "none"
    assert any(value.startswith("scalar_upsert_alias:") for value in repairs)
    assert any(value.startswith("lifecycle_boundary:") for value in repairs)
    assert "execution_skip_basis_alias:explicit_owner->none" not in repairs
    assert normalized.execution_decision.action == "skip"


def test_bailian_catalog_keeps_verified_models() -> None:
    assert len(BAILIAN_MODELS) == 10
    assert BAILIAN_DISCOVERED_MODEL_COUNT == 60
    assert BAILIAN_VERIFIED_ACCESSIBLE_MODELS == {
        "glm-5.1", "glm-5.2", "deepseek-v4-flash-0731"
    }
    assert is_model_accessible("glm-5.1") is True
    assert is_model_accessible("deepseek-v4-pro") is False
    assert provider_for_model("glm-5.1") == "bailian"
    assert provider_for_model("gpt-5.4-mini") == "openai"
    assert provider_for_model("bailian:glm-5.1") == "bailian"
    assert provider_for_model("openai:gpt-5-mini") == "openai"
    assert api_model_name("bailian:glm-5.1") == "glm-5.1"
    assert api_model_name("openai:gpt-5-mini") == "gpt-5-mini"
    assert is_model_accessible("bailian:glm-5.1") is True
    assert provider_for_model("bailian:deepseek-v4-flash-0731") == "bailian"
    assert is_model_accessible("bailian:deepseek-v4-flash-0731") is True
    assert is_model_accessible("openai:gpt-5-mini") is True


def test_deepseek_official_catalog_defaults_to_flash_model() -> None:
    assert DEFAULT_GM_MODEL == "deepseek:deepseek-v4-flash"
    assert DEEPSEEK_MODELS == ["deepseek-v4-pro", "deepseek-v4-flash"]
    assert DEEPSEEK_DISCOVERED_MODEL_COUNT == 2
    assert DEEPSEEK_VERIFIED_ACCESSIBLE_MODELS == set(DEEPSEEK_MODELS)
    assert provider_for_model(DEFAULT_GM_MODEL) == "deepseek"
    assert api_model_name(DEFAULT_GM_MODEL) == "deepseek-v4-flash"
    assert is_model_accessible(DEFAULT_GM_MODEL) is True
    assert _strict_inference_base_url("https://api.deepseek.com") == (
        "https://api.deepseek.com/beta"
    )

    options = build_model_options([DEFAULT_GM_MODEL])
    assert options == [{
        "id": "deepseek:deepseek-v4-flash",
        "label": "deepseek-v4-flash",
        "api_model": "deepseek-v4-flash",
        "provider": "deepseek",
        "is_default": True,
        "accessible": True,
        "access_status": "verified",
    }]


def test_volcengine_catalog_exposes_verified_ark_model() -> None:
    model = "volcengine:deepseek-v4-flash-ga-260731"
    assert VOLCENGINE_MODELS == ["deepseek-v4-flash-ga-260731"]
    assert VOLCENGINE_DISCOVERED_MODEL_COUNT == 1
    assert VOLCENGINE_VERIFIED_ACCESSIBLE_MODELS == set(VOLCENGINE_MODELS)
    assert provider_for_model(model) == "volcengine"
    assert api_model_name(model) == "deepseek-v4-flash-ga-260731"
    assert is_model_accessible(model) is True


def test_volcengine_catalog_accepts_configured_paid_model_and_endpoint(
    monkeypatch,
) -> None:
    monkeypatch.setenv(
        "VOLCENGINE_ARK_MODELS",
        "doubao-seed-2-0-lite-260215,ep-20260814-paid",
    )

    assert configured_volcengine_models() == [
        "deepseek-v4-flash-ga-260731",
        "doubao-seed-2-0-lite-260215",
        "ep-20260814-paid",
    ]
    paid_model = "volcengine:doubao-seed-2-0-lite-260215"
    endpoint = "volcengine:ep-20260814-paid"
    assert paid_model in default_available_models()
    assert endpoint in default_available_models()
    assert is_model_accessible(paid_model) is True
    assert is_model_accessible(endpoint) is True
    assert build_model_options([endpoint])[0]["access_status"] == (
        "configured_unverified"
    )


def test_volcengine_intent_uses_ark_chat_completions(monkeypatch) -> None:
    captured = {}

    async def fake_call(payload, **kwargs):
        captured.update(kwargs)
        return empty_intent_result("ok"), {"response_id": "ark-response"}

    monkeypatch.setenv("VOLCENGINE_ARK_API_KEY", "test-key")
    monkeypatch.setattr(
        volcengine_client,
        "call_openai_compatible_intent_skill",
        fake_call,
    )

    result, meta = asyncio.run(volcengine_client.run_volcengine_intent_skill(
        {},
        model="deepseek-v4-flash-ga-260731",
    ))

    assert result.gm_agent_decision.reason == "ok"
    assert meta["provider"] == "volcengine"
    assert meta["used_mock"] is False
    assert captured["base_url"] == "https://ark.cn-beijing.volces.com/api/v3"
    assert captured["structured_output_mode"] == "named_tool"
    assert captured["strict_tool_schema"] is True
    assert captured["request_overrides"] == {
        "temperature": 0.0,
        "thinking": {"type": "disabled"},
    }


def test_volcengine_retries_one_structured_output_failure(monkeypatch) -> None:
    calls = 0
    payloads: list[dict] = []

    async def flaky_call(payload, **kwargs):
        nonlocal calls
        calls += 1
        payloads.append(payload)
        if calls == 1:
            raise StructuredOutputError(
                "ambiguous output",
                category="invalid_json_arguments",
                response_meta={
                    "response_id": "ark-invalid",
                    "usage": {
                        "input_tokens": 100,
                        "output_tokens": 20,
                        "total_tokens": 120,
                        "cache_read_tokens": 80,
                    },
                },
                output_text="{}{}",
                error_position=2,
            )
        return empty_intent_result("ok"), {
            "response_id": "ark-valid",
            "usage": {
                "input_tokens": 100,
                "output_tokens": 10,
                "total_tokens": 110,
                "cache_read_tokens": 100,
            },
        }

    monkeypatch.setenv("VOLCENGINE_ARK_API_KEY", "test-key")
    monkeypatch.setenv("VOLCENGINE_ARK_RETRY_BACKOFF_SECONDS", "0")
    monkeypatch.setattr(
        volcengine_client,
        "call_openai_compatible_intent_skill",
        flaky_call,
    )

    result, meta = asyncio.run(volcengine_client.run_volcengine_intent_skill({}))

    assert result.gm_agent_decision.reason == "ok"
    assert calls == 2
    assert meta["retry_count"] == 1
    assert meta["attempt_count"] == 2
    assert meta["usage"]["total_tokens"] == 230
    assert "structured_output_retry_succeeded" in meta["schema_repairs"]
    assert "structured_retry_feedback" not in payloads[0]
    assert payloads[1]["structured_retry_feedback"]["attempt"] == 2
    assert (
        payloads[1]["structured_retry_feedback"]["failure_category"]
        == "invalid_json_arguments"
    )


def test_volcengine_defaults_to_two_bounded_structured_retries(monkeypatch) -> None:
    monkeypatch.delenv("VOLCENGINE_ARK_STRUCTURED_RETRIES", raising=False)

    assert volcengine_client._volcengine_structured_retry_limit() == 2


def test_volcengine_request_overrides_support_plain_token_inference(
    monkeypatch,
) -> None:
    monkeypatch.setenv("VOLCENGINE_ARK_SEND_THINKING_DISABLED", "false")
    monkeypatch.setenv("VOLCENGINE_ARK_SERVICE_TIER", "default")

    assert volcengine_client.volcengine_request_overrides() == {
        "temperature": 0.0,
        "service_tier": "default"
    }


def test_volcengine_limit_error_requires_operator_action(monkeypatch) -> None:
    async def fail_call(payload, **kwargs):
        raise OpenAICompatibleAPIError(
            "Volcengine Ark",
            429,
            '{"error":{"code":"SetLimitExceeded","message":"paused"}}',
        )

    monkeypatch.setenv("VOLCENGINE_ARK_API_KEY", "test-key")
    monkeypatch.setenv("GM_AGENT_FALLBACK_TO_MOCK", "0")
    monkeypatch.setattr(
        volcengine_client,
        "call_openai_compatible_intent_skill",
        fail_call,
    )

    try:
        asyncio.run(volcengine_client.run_volcengine_intent_skill({}))
    except OpenAICompatibleAPIError as exc:
        meta = exc.planner_meta
    else:
        raise AssertionError("expected account inference limit")

    assert meta["http_status"] == 429
    assert meta["error_code"] == "SetLimitExceeded"
    assert meta["failure_category"] == "account_inference_limit"
    assert meta["quota_blocked"] is True
    assert meta["operator_action_required"] is True


def test_volcengine_overdue_error_requires_operator_action(monkeypatch) -> None:
    async def fail_call(payload, **kwargs):
        raise OpenAICompatibleAPIError(
            "Volcengine Ark",
            403,
            '{"error":{"code":"AccountOverdueError",'
            '"message":"account has an overdue balance"}}',
        )

    monkeypatch.setenv("VOLCENGINE_ARK_API_KEY", "test-key")
    monkeypatch.setenv("GM_AGENT_FALLBACK_TO_MOCK", "0")
    monkeypatch.setattr(
        volcengine_client,
        "call_openai_compatible_intent_skill",
        fail_call,
    )

    with pytest.raises(OpenAICompatibleAPIError) as captured:
        asyncio.run(volcengine_client.run_volcengine_intent_skill({}))

    meta = captured.value.planner_meta
    assert meta["failure_category"] == "account_balance_exhausted"
    assert meta["quota_blocked"] is True
    assert meta["operator_action_required"] is True


def test_bailian_deepseek_v4_disables_thinking_without_reasoning_effort(
    monkeypatch,
) -> None:
    captured = {}

    async def fake_call(payload, **kwargs):
        captured.update(kwargs)
        return empty_intent_result("ok"), {"response_id": "bailian-response"}

    from gmagent import bailian_client

    monkeypatch.setattr(
        bailian_client,
        "call_openai_compatible_intent_skill",
        fake_call,
    )
    asyncio.run(bailian_client._call_bailian_chat_completions(
        {},
        api_key="test-key",
        model="deepseek-v4-flash-0731",
        reasoning_effort="none",
        timeout_seconds=30,
    ))

    assert captured["request_overrides"] == {"enable_thinking": False}


def test_deepseek_defaults_to_two_structured_output_retries(monkeypatch) -> None:
    monkeypatch.delenv("DEEPSEEK_STRUCTURED_OUTPUT_RETRIES", raising=False)
    assert deepseek_client._structured_output_retry_limit() == 2

    monkeypatch.setenv("DEEPSEEK_STRUCTURED_OUTPUT_RETRIES", "9")
    assert deepseek_client._structured_output_retry_limit() == 3


def test_deepseek_structured_decisions_default_to_zero_temperature(
    monkeypatch,
) -> None:
    monkeypatch.delenv("DEEPSEEK_TEMPERATURE", raising=False)
    assert deepseek_client.deepseek_request_overrides() == {
        "temperature": 0.0,
        "thinking": {"type": "disabled"},
    }

    monkeypatch.setenv("DEEPSEEK_TEMPERATURE", "0.25")
    assert deepseek_client.deepseek_request_overrides()["temperature"] == 0.25


def test_deepseek_thinking_mode_is_explicit_and_typed(monkeypatch) -> None:
    monkeypatch.setenv("DEEPSEEK_THINKING_MODE", "enabled")
    monkeypatch.setenv("DEEPSEEK_REASONING_EFFORT", "high")

    assert deepseek_client.deepseek_request_overrides() == {
        "thinking": {"type": "enabled"},
        "reasoning_effort": "high",
    }
    assert deepseek_client.deepseek_request_overrides("max")[
        "reasoning_effort"
    ] == "max"

    monkeypatch.setenv("DEEPSEEK_THINKING_MODE", "sometimes")
    with pytest.raises(ValueError, match="enabled or disabled"):
        deepseek_client.deepseek_request_overrides()


def test_deepseek_thinking_budget_is_bounded(monkeypatch) -> None:
    monkeypatch.setenv("DEEPSEEK_THINKING_MAX_OUTPUT_TOKENS", "12288")
    assert deepseek_client._thinking_max_output_tokens() == 12288

    monkeypatch.setenv("DEEPSEEK_THINKING_MAX_OUTPUT_TOKENS", "2048")
    with pytest.raises(ValueError, match="between 4096 and 32768"):
        deepseek_client._thinking_max_output_tokens()


def test_openai_transport_schema_removes_conditionals_without_mutation() -> None:
    source = {
        "type": "object",
        "properties": {
            "value": {
                "type": "string",
                "allOf": [{
                    "if": {"const": "a"},
                    "then": {"maxLength": 1},
                }],
            },
        },
    }

    transport, removed = openai_client._openai_transport_schema(source)

    assert "allOf" in source["properties"]["value"]
    assert "allOf" not in transport["properties"]["value"]
    assert removed == ["$.properties.value.allOf"]

    one_of, conversions = openai_client._openai_transport_schema({
        "oneOf": [{"type": "string"}, {"type": "null"}],
    })
    assert "oneOf" not in one_of
    assert one_of["anyOf"] == [{"type": "string"}, {"type": "null"}]
    assert conversions == ["$.oneOf->anyOf"]

    unique_items_source = {
        "type": "array",
        "items": {"type": "string"},
        "uniqueItems": True,
    }
    unique_items, relaxations = openai_client._openai_transport_schema(
        unique_items_source,
    )
    assert "uniqueItems" in unique_items_source
    assert "uniqueItems" not in unique_items
    assert relaxations == ["$.uniqueItems"]


def test_openai_retries_transient_errors_before_success(monkeypatch) -> None:
    attempts = 0

    async def fake_call(*args, **kwargs):
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise openai_client.OpenAIResponseError(520, "temporary edge failure")
        return empty_intent_result("ok"), {
            "response_id": "resp_ok",
            "usage": {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2},
        }

    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setenv("OPENAI_TRANSIENT_RETRIES", "2")
    monkeypatch.setenv("OPENAI_RETRY_BACKOFF_SECONDS", "0")
    monkeypatch.setattr(openai_client, "_call_openai_responses", fake_call)

    result, meta = asyncio.run(openai_client.run_intent_skill({}, model="gpt-test"))

    assert result.gm_agent_decision.reason == "ok"
    assert attempts == 3
    assert meta["attempt_count"] == 3
    assert meta["retry_count"] == 2
    assert "call_failed" not in meta


def test_openai_final_failure_returns_safe_noop(monkeypatch) -> None:
    async def fake_call(*args, **kwargs):
        raise openai_client.OpenAIResponseError(520, "temporary edge failure")

    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setenv("GM_AGENT_ENVIRONMENT", "development")
    monkeypatch.setenv("GM_AGENT_FALLBACK_TO_MOCK", "1")
    monkeypatch.setenv("OPENAI_TRANSIENT_RETRIES", "1")
    monkeypatch.setenv("OPENAI_RETRY_BACKOFF_SECONDS", "0")
    monkeypatch.setattr(openai_client, "_call_openai_responses", fake_call)

    result, meta = asyncio.run(openai_client.run_intent_skill({}, model="gpt-test"))

    assert result.task_events == []
    assert meta["provider"] == "openai"
    assert meta["used_mock"] is False
    assert meta["call_failed"] is True
    assert meta["fallback_mode"] == "safe_noop"
    assert meta["attempt_count"] == 2


def test_modelarts_catalog_keeps_latest_models() -> None:
    assert len(MODELARTS_MODELS) == 10
    assert MODELARTS_DISCOVERED_MODEL_COUNT == 15
    assert len(MODELARTS_VERIFIED_ACCESSIBLE_MODELS) == 10
    assert is_model_accessible("modelarts:deepseek-v3.2") is True


def test_engine_exposes_provider_aware_model_config(monkeypatch) -> None:
    monkeypatch.setenv("GM_AGENT_MODEL", "glm-5.1")
    monkeypatch.setenv("DASHSCOPE_API_KEY", "test-key")
    engine = GMAgentEngine()

    config = engine.get_model_config()

    assert config["current_model"] == "glm-5.1"
    assert config["current_provider"] == "bailian"
    assert config["api_key_configured"] is True
    assert config["provider_status"]["bailian"]["catalog_model_count"] == 60
    assert config["provider_status"]["bailian"]["verified_accessible_count"] == 3
    assert len([
        option for option in config["model_options"]
        if option["provider"] == "bailian"
    ]) == 10


def test_engine_exposes_modelarts_config(monkeypatch) -> None:
    monkeypatch.setenv("GM_AGENT_MODEL", "modelarts:deepseek-v4-pro")
    monkeypatch.setenv("MODELARTS_API_KEY", "test-key")
    engine = GMAgentEngine()

    config = engine.get_model_config()

    assert config["current_model"] == "modelarts:deepseek-v4-pro"
    assert config["current_model_name"] == "deepseek-v4-pro"
    assert config["current_provider"] == "modelarts"
    assert config["api_key_configured"] is True
    assert config["provider_status"]["modelarts"]["catalog_model_count"] == 15
    assert config["provider_status"]["modelarts"]["verified_accessible_count"] == 10
    assert len([
        option for option in config["model_options"]
        if option["provider"] == "modelarts"
    ]) == 10


def test_engine_exposes_deepseek_official_config(monkeypatch) -> None:
    monkeypatch.setenv("GM_AGENT_MODEL", "deepseek:deepseek-v4-pro")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    engine = GMAgentEngine()

    config = engine.get_model_config()

    assert config["current_model"] == "deepseek:deepseek-v4-pro"
    assert config["current_model_name"] == "deepseek-v4-pro"
    assert config["current_provider"] == "deepseek"
    assert config["api_key_configured"] is True
    assert config["provider_status"]["deepseek"]["catalog_model_count"] == 2
    assert config["provider_status"]["deepseek"]["verified_accessible_count"] == 2
    assert len([
        option for option in config["model_options"]
        if option["provider"] == "deepseek"
    ]) == 2


def test_engine_exposes_volcengine_ark_config(monkeypatch) -> None:
    model = "volcengine:deepseek-v4-flash-ga-260731"
    monkeypatch.setenv("GM_AGENT_MODEL", model)
    monkeypatch.setenv("VOLCENGINE_ARK_API_KEY", "test-key")
    monkeypatch.setenv("VOLCENGINE_ARK_API_KEY_NAME", "test-key-name")
    engine = GMAgentEngine()

    config = engine.get_model_config()

    assert config["current_model"] == model
    assert config["current_provider"] == "volcengine"
    assert config["api_key_configured"] is True
    assert config["provider_status"]["volcengine"]["catalog_model_count"] == 1
    assert config["provider_status"]["volcengine"]["api_key_name"] == "test-key-name"
    assert len([
        option for option in config["model_options"]
        if option["provider"] == "volcengine"
    ]) == 1


def test_engine_exposes_configured_volcengine_paid_endpoint(monkeypatch) -> None:
    model = "volcengine:ep-20260814-paid"
    monkeypatch.setenv("GM_AGENT_MODEL", model)
    monkeypatch.setenv("VOLCENGINE_ARK_MODELS", "ep-20260814-paid")
    monkeypatch.setenv("VOLCENGINE_ARK_API_KEY", "test-key")
    engine = GMAgentEngine()

    config = engine.get_model_config()
    status = config["provider_status"]["volcengine"]

    assert config["current_model"] == model
    assert status["billing_mode"] == "token_payg"
    assert status["base_url"] == "https://ark.cn-beijing.volces.com/api/v3"
    assert status["configured_model_count"] == 2
    endpoint_option = next(
        option for option in config["model_options"] if option["id"] == model
    )
    assert endpoint_option["accessible"] is True
    assert endpoint_option["access_status"] == "configured_unverified"


def test_engine_rejects_verified_access_denied_bailian_model(monkeypatch) -> None:
    monkeypatch.setenv("GM_AGENT_MODEL", "glm-5.1")
    engine = GMAgentEngine()

    try:
        engine.set_model("deepseek-v4-pro")
    except ValueError as exc:
        assert str(exc) == "model_access_denied"
    else:
        raise AssertionError("expected model_access_denied")


def test_extracts_openai_compatible_chat_content() -> None:
    body = {
        "choices": [
            {
                "message": {
                    "role": "assistant",
                    "content": '{"schema_version":"2.0"}',
                }
            }
        ]
    }

    assert _extract_chat_output_text(body) == '{"schema_version":"2.0"}'


def test_extracts_named_tool_arguments() -> None:
    body = {
        "choices": [{
            "message": {
                "tool_calls": [{
                    "type": "function",
                    "function": {
                        "name": "emit_gm_agent_intent_result_v2",
                        "arguments": '{"schema_version":"2.0"}',
                    },
                }],
            },
        }],
    }

    assert extract_tool_call_arguments(
        body, "emit_gm_agent_intent_result_v2"
    ) == '{"schema_version":"2.0"}'


def test_extracts_named_tool_arguments_from_modelarts_object_shape() -> None:
    body = {
        "choices": [{
            "message": {
                "tool_calls": {
                    "type": "function",
                    "function": {
                        "name": "emit_gm_agent_intent_result_v2",
                        "arguments": {"schema_version": "2.0"},
                    },
                },
            },
        }],
    }

    assert extract_tool_call_arguments(
        body, "emit_gm_agent_intent_result_v2"
    ) == '{"schema_version": "2.0"}'


def test_normalizes_fenced_compatible_json() -> None:
    output = "```json\n{\"schema_version\":\"2.0\"}\n```"

    assert normalize_json_output(output) == '{"schema_version":"2.0"}'


def test_accepts_first_complete_intent_json_when_provider_appends_another_value() -> None:
    expected = empty_intent_result("safe result")
    output = (
        json.dumps(expected.model_dump(), ensure_ascii=False)
        + json.dumps({"unexpected_second_value": True})
    )
    repairs: list[str] = []

    result = _parse_intent_output(output, repairs)

    assert result.gm_agent_decision.reason == "safe result"
    assert repairs == ["trimmed_trailing_output_after_valid_intent_json"]


def test_accepts_unique_complete_intent_after_invalid_draft_json() -> None:
    expected = empty_intent_result("final safe result")
    output = (
        json.dumps({"draft": True}, ensure_ascii=False)
        + json.dumps(expected.model_dump(), ensure_ascii=False)
    )
    repairs: list[str] = []

    result = _parse_intent_output(output, repairs)

    assert result.gm_agent_decision.reason == "final safe result"
    assert repairs == [
        "selected_unique_valid_intent_json_from_concatenated_output:2"
    ]


def test_rejects_two_complete_concatenated_intent_results_as_ambiguous() -> None:
    first = empty_intent_result("first")
    second = empty_intent_result("second")
    output = (
        json.dumps(first.model_dump(), ensure_ascii=False)
        + json.dumps(second.model_dump(), ensure_ascii=False)
    )

    with pytest.raises(json.JSONDecodeError, match="Ambiguous multiple valid"):
        _parse_intent_output(output, [])


def test_repairs_premature_root_close_before_execution_decision() -> None:
    expected = empty_intent_result("safe repaired result")
    output = json.dumps(expected.model_dump(), ensure_ascii=False)
    broken = output.replace(
        '], "context_links"',
        ']}, "context_links"',
        1,
    )
    assert broken != output
    repairs: list[str] = []

    result = _parse_intent_output(broken, repairs)

    assert result.gm_agent_decision.reason == "safe repaired result"
    assert "repaired_common_structured_json_syntax" in repairs


def test_accepts_first_complete_message_act_json_when_provider_appends_value() -> None:
    expected = MessageActBatchResult(
        schema_version="1.0",
        message_results=[MessageActItem(
            message_id="m-compound",
            sequence=None,
            message_acts=[MessageAct(
                act_type="request",
                semantic_kind="durable_work",
                operation="open",
                link_type="new_goal",
                goal_key="insight_agent_design",
                goal="设计洞察 Agent",
                requested_effect="reversible",
                durability="durable",
                evidence_message_ids=["m-compound"],
                confidence=0.95,
            )],
        )],
    )
    output = (
        json.dumps(expected.model_dump(), ensure_ascii=False)
        + json.dumps({"unexpected_second_value": True})
    )
    repairs: list[str] = []

    result = _parse_message_act_output(output, repairs)

    assert result.message_results[0].message_acts[0].semantic_kind == "durable_work"
    assert repairs == [
        "normalized_business_request_primary_act:m-compound",
        "trimmed_trailing_output_after_valid_message_act_json"
    ]


def test_full_intent_normalizer_repairs_redundant_execution_conflicts_fail_closed() -> None:
    repairs: list[str] = []
    normalized = normalize_intent_schema_aliases({
        "task_events": [{"reason_codes": []}],
        "message_acts": [{"semantic_kind": "durable_work"}],
        "execution_decision": {
            "action": "skip",
            "request_target": "unspecified",
            "addressing_basis": "none",
            "kind": "durable",
        },
    }, repairs=repairs)

    assert normalized["execution_decision"]["action"] == "skip"
    assert normalized["execution_decision"]["kind"] == "none"
    assert "cleared_execution_kind_for_skip:intent" in repairs


def test_full_intent_normalizer_infers_invalid_execution_kind_from_message_acts() -> None:
    repairs: list[str] = []
    normalized = normalize_intent_schema_aliases({
        "task_events": [{"reason_codes": []}],
        "message_acts": [{"semantic_kind": "durable_work"}],
        "execution_decision": {
            "action": "execute_agent",
            "request_target": "agent",
            "addressing_basis": "explicit_agent_mention",
            "kind": "suggest_agent",
        },
    }, repairs=repairs)

    assert normalized["execution_decision"]["action"] == "execute_agent"
    assert normalized["execution_decision"]["kind"] == "durable"
    assert "replaced_invalid_agent_execution_kind:intent" in repairs


def test_full_intent_normalizer_maps_observe_action_to_non_outward_hold() -> None:
    repairs: list[str] = []
    normalized = normalize_intent_schema_aliases({
        "message_acts": [],
        "task_events": [],
        "gm_agent_decision": {
            "action": "observe",
            "external_action": "none",
            "internal_policy": "observe",
        },
    }, repairs=repairs)

    assert normalized["gm_agent_decision"]["action"] == "hold"
    assert normalized["gm_agent_decision"]["external_action"] == "none"
    assert "aliased_gm_action:observe->hold" in repairs


def test_full_intent_normalizer_maps_update_context_relation_to_reference() -> None:
    repairs: list[str] = []
    normalized = normalize_intent_schema_aliases({
        "message_acts": [],
        "task_events": [],
        "context_links": [{
            "link_type": "candidate",
            "link_id": "candidate-1",
            "task_title": "发布检查单",
            "relation": "updates",
            "reason_codes": [],
            "confidence": 0.9,
        }],
    }, repairs=repairs)

    assert normalized["context_links"][0]["relation"] == "references"
    assert (
        "aliased_context_link_relation:updates->references:0" in repairs
    )


def test_full_intent_parser_normalizes_nullable_execution_retrieval_defaults() -> None:
    expected = empty_intent_result("safe result").model_dump()
    expected["execution_decision"] = {
        "action": "skip",
        "request_target": "unspecified",
        "addressing_basis": "none",
        "kind": "none",
        "context_mode": "current_message_only",
        "retrieval_scope": None,
        "retrieval_query": None,
        "reason_codes": [],
        "reason": "no retrieval needed",
        "confidence": 0.9,
    }
    repairs: list[str] = []

    result = _parse_intent_output(
        json.dumps(expected, ensure_ascii=False),
        repairs,
    )

    assert result.execution_decision.retrieval_scope == "current_scope"
    assert result.execution_decision.retrieval_query == ""
    assert any("execution_decision.retrieval_scope" in item for item in repairs)
    assert any("execution_decision.retrieval_query" in item for item in repairs)


def test_repairs_unambiguous_missing_json_property_delimiter() -> None:
    expected = empty_intent_result("safe delimiter repair")
    output = json.dumps(expected.model_dump(), ensure_ascii=False)
    broken = output.replace(
        '", "is_task_related"',
        '" "is_task_related"',
        1,
    )
    repairs: list[str] = []

    result = _parse_intent_output(broken, repairs)

    assert result.gm_agent_decision.reason == "safe delimiter repair"
    assert "repaired_common_structured_json_syntax" in repairs


def test_normalizes_modelarts_schema_aliases() -> None:
    data = {
        "task_events": [{
            "affected_fields": ["task_description", "dependencies", "risks"],
            "reason_codes": ["author_has_decision_authority", "custom_code"],
            "task_description": {
                "constraints": [{"value": "必须附官网来源", "status": "active"}],
                "participants": [{"name": "Alice"}],
                "deliverable": ["中文对比表", "三点采购建议"],
            },
        }],
        "collaboration_intents": [{
            "reason_codes": ["task_scope_clear", "deliverable_defined"],
        }],
        "gm_agent_decision": {
            "action": "suggest_agent",
            "internal_policy": None,
            "external_action": None,
            "reason_codes": ["ready_for_agent"],
        },
    }

    assert normalize_intent_schema_aliases(data) == {
        "task_events": [{
            "affected_fields": ["dependency", "risk"],
            "reason_codes": ["authorized_decision"],
            "task_description": {
                "constraints": ["必须附官网来源"],
                "participants": ["Alice"],
                "deliverable": "中文对比表；三点采购建议",
                "title": "未命名任务",
                "priority": "normal",
            },
        }],
        "collaboration_intents": [{
            "reason_codes": ["explicit_deliverable"],
        }],
        "gm_agent_decision": {
            "action": "suggest_agent_task",
            "internal_policy": "suggest_agent",
            "external_action": "suggest_agent",
            "reason_codes": ["agent_task_runnable"],
        },
    }


def test_normalizes_block_state_message_roles() -> None:
    repairs: list[str] = []
    data = {"message_role_in_task": "unblock", "task_events": []}

    normalized = normalize_intent_schema_aliases(data, repairs=repairs)

    assert normalized["message_role_in_task"] == "report_progress"
    assert repairs == ["aliased_message_role:unblock->report_progress"]


def test_normalizes_common_task_acceptance_role_alias() -> None:
    repairs: list[str] = []
    data = {"message_role_in_task": "accept_task", "task_events": []}

    normalized = normalize_intent_schema_aliases(data, repairs=repairs)

    assert normalized["message_role_in_task"] == "decision"
    assert repairs == ["aliased_message_role:accept_task->decision"]


def test_normalizes_outward_clarification_action_used_as_message_role() -> None:
    repairs: list[str] = []
    data = {"message_role_in_task": "ask_clarification", "task_events": []}

    normalized = normalize_intent_schema_aliases(data, repairs=repairs)

    assert normalized["message_role_in_task"] == "ask_help"
    assert repairs == ["aliased_message_role:ask_clarification->ask_help"]


def test_normalizes_lossless_task_event_type_alias() -> None:
    repairs: list[str] = []
    data = {
        "task_events": [{
            "event_type": "approval",
            "affected_fields": [],
            "reason_codes": [],
            "task_description": {},
        }],
    }

    normalized = normalize_intent_schema_aliases(data, repairs=repairs)

    assert normalized["task_events"][0]["event_type"] == "approval_required"
    assert repairs == ["aliased_task_event_type:approval->approval_required"]


def test_normalizes_collaboration_alias_and_drops_unusable_context_link() -> None:
    repairs: list[str] = []
    data = {
        "task_events": [],
        "context_links": [
            {
                "link_type": "task",
                "link_id": None,
                "task_title": "支付故障",
                "reason_codes": [],
            },
            {
                "link_type": "candidate",
                "link_id": "candidate-1",
                "task_title": "支付故障",
                "reason_codes": ["task_scope_clear"],
            },
        ],
        "collaboration_intents": [{
            "intent_type": "risk_reminder",
            "reason_codes": ["risk_or_blocker"],
        }],
    }

    normalized = normalize_intent_schema_aliases(data, repairs=repairs)

    assert normalized["context_links"] == [{
        "link_type": "candidate",
        "link_id": "candidate-1",
        "task_title": "支付故障",
        "reason_codes": ["explicit_deliverable"],
    }]
    assert normalized["collaboration_intents"][0]["intent_type"] == "remind"
    assert repairs == [
        "dropped_invalid_context_link:0",
        "aliased_collaboration_intent:risk_reminder->remind",
    ]


def test_normalizes_agent_suggestion_collaboration_alias() -> None:
    repairs: list[str] = []
    data = {
        "task_events": [],
        "collaboration_intents": [{
            "intent_type": "suggest_agent",
            "reason_codes": [],
        }],
    }

    normalized = normalize_intent_schema_aliases(data, repairs=repairs)

    assert normalized["collaboration_intents"][0]["intent_type"] == "assign"
    assert repairs == [
        "aliased_collaboration_intent:suggest_agent->assign",
    ]


def test_normalizes_scalar_fields_out_of_field_mutations() -> None:
    repairs: list[str] = []
    data = {
        "task_events": [{
            "task_description": {
                "title": "竞品价格调研",
                "deliverable": "一页对比表",
                "deadline": None,
            },
            "field_mutations": [
                {
                    "field": "deliverable",
                    "operation": "set",
                    "value": "一页对比表",
                },
                {
                    "field": "deadline",
                    "operation": "set",
                    "value": "明天 10 点前",
                },
                {
                    "field": "dependency",
                    "operation": "add",
                    "value": "公开价格页",
                },
            ],
        }],
    }

    normalized = normalize_intent_schema_aliases(data, repairs=repairs)

    event = normalized["task_events"][0]
    assert event["task_description"]["deliverable"] == "一页对比表"
    assert event["task_description"]["deadline"] == "明天 10 点前"
    assert [item["field"] for item in event["field_mutations"]] == ["dependencies"]
    assert repairs == [
        "deduplicated_scalar_field_mutation:deliverable",
        "moved_scalar_field_mutation:deadline",
        "aliased_field_mutation:dependency->dependencies",
    ]


def test_rejects_conflicting_scalar_field_projection_instead_of_dropping_it() -> None:
    repairs: list[str] = []
    data = {
        "task_events": [{
            "task_description": {
                "title": "竞品价格调研",
                "deadline": "明天 10 点前",
            },
            "field_mutations": [{
                "field": "deadline",
                "operation": "set",
                "value": "周五 18 点前",
            }],
        }],
    }

    with pytest.raises(ValueError, match="conflicting_scalar_field_projection:deadline"):
        normalize_intent_schema_aliases(data, repairs=repairs)

    assert not any(
        repair.startswith("dropped_scalar_field_mutation")
        for repair in repairs
    )


def test_preserves_richer_scalar_projection_when_mutation_is_exact_subset() -> None:
    repairs: list[str] = []
    data = {
        "task_events": [{
            "task_description": {
                "title": "企业报表导出排障",
                "deadline": "17:30 前拿到能说清楚的结论（客户 18:00 前要更新）",
            },
            "field_mutations": [{
                "field": "deadline",
                "operation": "set",
                "value": "17:30 前拿到能说清楚的结论",
            }],
        }],
    }

    normalized = normalize_intent_schema_aliases(data, repairs=repairs)

    event = normalized["task_events"][0]
    assert event["task_description"]["deadline"] == (
        "17:30 前拿到能说清楚的结论（客户 18:00 前要更新）"
    )
    assert event["field_mutations"] == []
    assert repairs == ["subsumed_scalar_field_mutation:deadline"]


def test_deduplicates_canonically_equivalent_deadline_projection() -> None:
    repairs: list[str] = []
    data = {
        "task_events": [{
            "task_description": {
                "title": "企业报表导出排障",
                "deadline": (
                    "2026-08-15 17:30（客户六点前要更新，五点半前需拿到可说明的结论）"
                ),
            },
            "field_mutations": [{
                "field": "deadline",
                "operation": "set",
                "value": "2026-08-15 17:30 前拿到能说清楚的结论",
            }],
        }],
    }

    normalized = normalize_intent_schema_aliases(data, repairs=repairs)

    assert normalized["task_events"][0]["field_mutations"] == []
    assert repairs == ["equivalent_scalar_field_mutation:deadline"]


def test_repairs_composable_steps_from_broad_exclusive_group() -> None:
    repairs: list[str] = []
    data = {
        "task_events": [{
            "task_description": {
                "title": "会员画像迁移",
                "execution_steps": [
                    "先迁 5% 会员做 canary",
                    "验证一天后再扩大",
                ],
            },
            "field_mutations": [
                {
                    "field": "execution_steps",
                    "operation": "supersede",
                    "semantic_key": "step_canary_5pct",
                    "value_mode": "exclusive",
                    "conflict_group": "migration_strategy",
                    "value": "先迁 5% 会员做 canary",
                    "target_fact_ids": ["fact_full_cutover"],
                },
                {
                    "field": "execution_steps",
                    "operation": "supersede",
                    "semantic_key": "step_validate_one_day",
                    "value_mode": "exclusive",
                    "conflict_group": "migration_strategy",
                    "value": "验证一天后再扩大",
                    "target_fact_ids": ["fact_immediate_expansion"],
                },
            ],
        }],
    }

    normalized = normalize_intent_schema_aliases(data, repairs=repairs)

    mutations = normalized["task_events"][0]["field_mutations"]
    assert [item["conflict_group"] for item in mutations] == [
        "step_canary_5pct",
        "step_validate_one_day",
    ]
    assert [item["value_mode"] for item in mutations] == ["exclusive", "exclusive"]
    assert repairs == [
        "split_composable_conflict_group:execution_steps:migration_strategy",
    ]


def test_repairs_source_and_target_as_additive_scope_facts() -> None:
    repairs: list[str] = []
    data = {
        "task_events": [{
            "task_description": {
                "title": "会员画像迁移",
                "scope": ["旧仓", "新湖仓"],
            },
            "field_mutations": [
                {
                    "field": "scope",
                    "operation": "add",
                    "semantic_key": "source_system",
                    "value_mode": "exclusive",
                    "conflict_group": "source_target",
                    "value": "旧仓",
                },
                {
                    "field": "scope",
                    "operation": "add",
                    "semantic_key": "target_system",
                    "value_mode": "exclusive",
                    "conflict_group": "source_target",
                    "value": "新湖仓",
                },
            ],
        }],
    }

    normalized = normalize_intent_schema_aliases(data, repairs=repairs)

    mutations = normalized["task_events"][0]["field_mutations"]
    assert [item["value_mode"] for item in mutations] == ["additive", "additive"]
    assert [item["conflict_group"] for item in mutations] == [None, None]
    assert repairs == ["split_composable_conflict_group:scope:source_target"]


def test_preserves_true_exclusive_threshold_alternatives() -> None:
    repairs: list[str] = []
    data = {
        "task_events": [{
            "task_description": {
                "title": "支付告警",
                "constraints": ["拒付率超过 1% 告警", "拒付率超过 2% 告警"],
            },
            "field_mutations": [
                {
                    "field": "constraints",
                    "operation": "add",
                    "semantic_key": "alert.threshold.one",
                    "value_mode": "exclusive",
                    "conflict_group": "alert.threshold",
                    "value": "拒付率超过 1% 告警",
                },
                {
                    "field": "constraints",
                    "operation": "add",
                    "semantic_key": "alert.threshold.two",
                    "value_mode": "exclusive",
                    "conflict_group": "alert.threshold",
                    "value": "拒付率超过 2% 告警",
                },
            ],
        }],
    }

    normalized = normalize_intent_schema_aliases(data, repairs=repairs)

    mutations = normalized["task_events"][0]["field_mutations"]
    assert [item["value_mode"] for item in mutations] == ["exclusive", "exclusive"]
    assert [item["conflict_group"] for item in mutations] == [
        "alert.threshold",
        "alert.threshold",
    ]
    assert repairs == []


def test_deepseek_failure_uses_safe_noop_fallback(monkeypatch) -> None:
    async def fail_call(*args, **kwargs):
        raise ValueError("invalid field_mutations field: deadline")

    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    monkeypatch.setenv("GM_AGENT_FALLBACK_TO_MOCK", "1")
    monkeypatch.setattr(
        deepseek_client,
        "call_openai_compatible_intent_skill",
        fail_call,
    )

    result, meta = asyncio.run(deepseek_client.run_deepseek_intent_skill({}))

    assert result.task_events == []
    assert result.should_gm_agent_speak is False
    assert meta["provider"] == "deepseek"
    assert meta["model"] == "deepseek-v4-flash"
    assert meta["used_mock"] is False
    assert meta["call_failed"] is True
    assert meta["fallback_mode"] == "safe_noop"
    assert "invalid field_mutations" in meta["error"]


def test_modelarts_rate_limit_is_retried_without_mock_fallback(monkeypatch) -> None:
    calls = 0

    async def rate_limited_once(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError(
                "ModelArts API 429: ModelArts.81101 Too many requests"
            )
        return empty_intent_result("retry succeeded"), {
            "usage": {
                "input_tokens": 10,
                "output_tokens": 5,
                "total_tokens": 15,
            },
        }

    monkeypatch.setenv("MODELARTS_API_KEY", "test-key")
    monkeypatch.setenv("GM_AGENT_FALLBACK_TO_MOCK", "0")
    monkeypatch.setenv("MODELARTS_MIN_REQUEST_INTERVAL_SECONDS", "0")
    monkeypatch.setenv("MODELARTS_RATE_LIMIT_RETRY_SECONDS", "0")
    monkeypatch.setenv("MODELARTS_RATE_LIMIT_RETRIES", "2")
    monkeypatch.setattr(
        modelarts_client,
        "call_openai_compatible_intent_skill",
        rate_limited_once,
    )

    result, meta = asyncio.run(
        modelarts_client.run_modelarts_intent_skill({})
    )

    assert result.collaboration_intents[0].reason == "retry succeeded"
    assert calls == 2
    assert meta["provider"] == "modelarts"
    assert meta["used_mock"] is False
    assert meta["rate_limit_retries"] == 1
    assert meta["retry_count"] == 1


def test_modelarts_transient_disconnect_is_retried_without_mock_fallback(
    monkeypatch,
) -> None:
    calls = 0

    async def disconnected_once(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise httpx.RemoteProtocolError(
                "Server disconnected without sending a response"
            )
        return empty_intent_result("retry succeeded"), {
            "usage": {
                "input_tokens": 10,
                "output_tokens": 5,
                "total_tokens": 15,
            },
        }

    monkeypatch.setenv("MODELARTS_API_KEY", "test-key")
    monkeypatch.setenv("GM_AGENT_FALLBACK_TO_MOCK", "0")
    monkeypatch.setenv("MODELARTS_MIN_REQUEST_INTERVAL_SECONDS", "0")
    monkeypatch.setenv("MODELARTS_TRANSIENT_RETRY_SECONDS", "0")
    monkeypatch.setenv("MODELARTS_TRANSIENT_RETRIES", "1")
    monkeypatch.setattr(
        modelarts_client,
        "call_openai_compatible_intent_skill",
        disconnected_once,
    )

    result, meta = asyncio.run(modelarts_client.run_modelarts_intent_skill({}))

    assert result.collaboration_intents[0].reason == "retry succeeded"
    assert calls == 2
    assert meta["provider"] == "modelarts"
    assert meta["used_mock"] is False
    assert meta["transient_retries"] == 1
    assert meta["retry_count"] == 1


def test_deepseek_retries_structured_output_once_and_aggregates_usage(monkeypatch) -> None:
    calls = 0

    async def flaky_call(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise StructuredOutputError(
                "invalid structured JSON: Extra data",
                category="invalid_json_arguments",
                response_meta={
                    "response_id": "failed-response",
                    "finish_reason": "tool_calls",
                    "usage": {
                        "input_tokens": 100,
                        "output_tokens": 20,
                        "total_tokens": 120,
                        "raw": {"total_tokens": 120},
                    },
                },
                output_text='{"first":true}{"second":true}',
                error_position=14,
            )
        return empty_intent_result("retry succeeded"), {
            "response_id": "successful-response",
            "finish_reason": "tool_calls",
            "usage": {
                "input_tokens": 100,
                "output_tokens": 30,
                "total_tokens": 130,
                "raw": {"total_tokens": 130},
            },
            "schema_repairs": [],
        }

    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    monkeypatch.setenv("DEEPSEEK_STRUCTURED_OUTPUT_RETRIES", "1")
    monkeypatch.setattr(
        deepseek_client,
        "call_openai_compatible_intent_skill",
        flaky_call,
    )

    result, meta = asyncio.run(deepseek_client.run_deepseek_intent_skill({}))

    assert result.gm_agent_decision.reason == "retry succeeded"
    assert calls == 2
    assert meta["attempt_count"] == 2
    assert meta["retry_count"] == 1
    assert meta["usage"]["total_tokens"] == 250
    assert meta["response_ids"] == ["failed-response", "successful-response"]
    assert meta["attempts"][0]["failure_category"] == "invalid_json_arguments"
    assert "structured_output_retry_succeeded" in meta["schema_repairs"]


def test_deepseek_final_structured_failure_keeps_provider_usage(monkeypatch) -> None:
    calls = 0

    async def malformed_call(*args, **kwargs):
        nonlocal calls
        calls += 1
        raise StructuredOutputError(
            "invalid structured JSON: missing comma",
            category="invalid_json_arguments",
            response_meta={
                "response_id": f"response-{calls}",
                "finish_reason": "tool_calls",
                "usage": {
                    "input_tokens": 80,
                    "output_tokens": 10,
                    "total_tokens": 90,
                    "raw": {"total_tokens": 90},
                },
            },
            output_text='{"broken" true}',
            error_position=10,
        )

    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    monkeypatch.setenv("DEEPSEEK_STRUCTURED_OUTPUT_RETRIES", "1")
    monkeypatch.setenv("GM_AGENT_FALLBACK_TO_MOCK", "1")
    monkeypatch.setattr(
        deepseek_client,
        "call_openai_compatible_intent_skill",
        malformed_call,
    )

    result, meta = asyncio.run(deepseek_client.run_deepseek_intent_skill({}))

    assert result.task_events == []
    assert calls == 2
    assert meta["call_failed"] is True
    assert meta["failure_category"] == "invalid_json_arguments"
    assert meta["provider_response_received"] is True
    assert meta["attempt_count"] == 2
    assert meta["usage"]["total_tokens"] == 180
    assert meta["response_ids"] == ["response-1", "response-2"]
    assert meta["error_context_excerpt"]


def test_deepseek_retries_transient_connect_error(monkeypatch) -> None:
    calls = 0

    async def disconnected_once(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise httpx.ConnectError("temporary connection failure")
        return empty_intent_result("retry succeeded"), {
            "usage": {
                "input_tokens": 10,
                "output_tokens": 5,
                "total_tokens": 15,
            },
        }

    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    monkeypatch.setenv("DEEPSEEK_STRUCTURED_OUTPUT_RETRIES", "1")
    monkeypatch.setenv("DEEPSEEK_RETRY_BACKOFF_SECONDS", "0")
    monkeypatch.setattr(
        deepseek_client,
        "call_openai_compatible_intent_skill",
        disconnected_once,
    )

    result, meta = asyncio.run(deepseek_client.run_deepseek_intent_skill({}))

    assert result.gm_agent_decision.reason == "retry succeeded"
    assert calls == 2
    assert meta["retry_count"] == 1
    assert meta["attempts"][0]["failure_category"] == "ConnectError"


def test_deepseek_terminal_failure_attaches_attempt_telemetry(monkeypatch) -> None:
    async def disconnected(*args, **kwargs):
        raise httpx.ConnectError("provider unavailable")

    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    monkeypatch.setenv("DEEPSEEK_STRUCTURED_OUTPUT_RETRIES", "1")
    monkeypatch.setenv("DEEPSEEK_RETRY_BACKOFF_SECONDS", "0")
    monkeypatch.setenv("GM_AGENT_FALLBACK_TO_MOCK", "0")
    monkeypatch.setattr(
        deepseek_client,
        "call_openai_compatible_intent_skill",
        disconnected,
    )

    try:
        asyncio.run(deepseek_client.run_deepseek_intent_skill({}))
    except httpx.ConnectError as exc:
        meta = exc.planner_meta
    else:
        raise AssertionError("expected terminal provider failure")

    assert meta["call_failed"] is True
    assert meta["attempt_count"] == 2
    assert meta["retry_count"] == 1
    assert len(meta["attempts"]) == 2
