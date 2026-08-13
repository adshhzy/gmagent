from __future__ import annotations

import asyncio

import httpx
import json

import gmagent.deepseek_client as deepseek_client
import gmagent.modelarts_client as modelarts_client
import gmagent.openai_client as openai_client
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
    api_model_name,
    build_model_options,
    is_model_accessible,
    provider_for_model,
)
from gmagent.message_act_skill import (
    MessageActBatchResult,
    MessageActItem,
    _parse_output as _parse_message_act_output,
)
from gmagent.openai_compatible_chat import (
    StructuredOutputError,
    _parse_intent_output,
    extract_tool_call_arguments,
    normalize_intent_schema_aliases,
    normalize_json_output,
)
from gmagent.schema import MessageAct, empty_intent_result


def test_operational_prohibitions_are_not_prompted_as_harassment() -> None:
    assert "别自动修复" in INTENT_SKILL_INSTRUCTIONS
    assert "不得触发安全提醒" in INTENT_SKILL_INSTRUCTIONS


def test_bailian_catalog_keeps_verified_models() -> None:
    assert len(BAILIAN_MODELS) == 10
    assert BAILIAN_DISCOVERED_MODEL_COUNT == 60
    assert BAILIAN_VERIFIED_ACCESSIBLE_MODELS == {"glm-5.1", "glm-5.2"}
    assert is_model_accessible("glm-5.1") is True
    assert is_model_accessible("deepseek-v4-pro") is False
    assert provider_for_model("glm-5.1") == "bailian"
    assert provider_for_model("gpt-5.4-mini") == "openai"
    assert provider_for_model("bailian:glm-5.1") == "bailian"
    assert provider_for_model("openai:gpt-5-mini") == "openai"
    assert api_model_name("bailian:glm-5.1") == "glm-5.1"
    assert api_model_name("openai:gpt-5-mini") == "gpt-5-mini"
    assert is_model_accessible("bailian:glm-5.1") is True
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


def test_deepseek_defaults_to_two_structured_output_retries(monkeypatch) -> None:
    monkeypatch.delenv("DEEPSEEK_STRUCTURED_OUTPUT_RETRIES", raising=False)
    assert deepseek_client._structured_output_retry_limit() == 2

    monkeypatch.setenv("DEEPSEEK_STRUCTURED_OUTPUT_RETRIES", "9")
    assert deepseek_client._structured_output_retry_limit() == 3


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
    assert config["provider_status"]["bailian"]["verified_accessible_count"] == 2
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


def test_does_not_guess_missing_json_delimiter() -> None:
    broken = '{"schema_version":"2.0" "is_task_related":false}'

    try:
        _parse_intent_output(broken, [])
    except json.JSONDecodeError as exc:
        assert "delimiter" in str(exc)
    else:
        raise AssertionError("expected malformed JSON to remain invalid")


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
        "dropped_scalar_field_mutation:deliverable",
        "moved_scalar_field_mutation:deadline",
        "aliased_field_mutation:dependency->dependencies",
    ]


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
