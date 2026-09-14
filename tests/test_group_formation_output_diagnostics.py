from __future__ import annotations

import json

import pytest
from pydantic import BaseModel, ValidationError

from gmagent.group_formation.output_diagnostics import OutputParseRecorder, safe_provider_metadata
from gmagent.group_formation.protocol import parse_protocol


def test_unobserved_output_is_not_claimed_as_schema_success():
    recorder = OutputParseRecorder(json.loads, "feedback.v2")
    data = recorder.observation()
    assert data["parse_attempted"] is False
    assert data["parse_success"] is None
    assert data["schema_valid"] is None


def test_success_records_lengths_not_output_or_secret_content():
    recorder = OutputParseRecorder(json.loads, "feedback.v2")
    raw = '{"private": "user-secret-value"}'
    assert recorder.parse(raw) == {"private": "user-secret-value"}
    data = recorder.observation()
    assert data["schema_valid"] is True
    assert data["output_character_count"] == len(raw)
    assert len(data["output_sha256"]) == 64
    assert "user-secret-value" not in json.dumps(data)


def test_syntax_failure_does_not_log_error_doc():
    recorder = OutputParseRecorder(json.loads, "feedback.v2")
    with pytest.raises(json.JSONDecodeError):
        recorder.parse('{"private": secret-value}')
    data = recorder.observation()
    assert data["parse_success"] is False
    assert data["failure_category"] == "structured_output_parse"
    assert data["error_position"] is not None
    assert "secret-value" not in json.dumps(data)


def test_schema_failure_does_not_log_input_or_exception_message():
    class Output(BaseModel):
        count: int

    recorder = OutputParseRecorder(lambda text: Output.model_validate_json(text), "feedback.v2")
    with pytest.raises(ValidationError):
        recorder.parse('{"count": "secret-value"}')
    data = recorder.observation()
    assert data["syntax_valid"] is True
    assert data["schema_valid"] is False
    assert data["validation_locations"][0]["location"] == ["count"]
    assert "secret-value" not in json.dumps(data)


def test_repaired_syntax_cannot_pass_first_output_schema_metric():
    recorder = OutputParseRecorder(lambda _: {"count": 2}, "feedback.v2")
    assert recorder.parse('{"count": 2,}') == {"count": 2}
    assert recorder.observation()["parse_success"] is True
    assert recorder.observation()["schema_valid"] is False
    assert recorder.observation()["failure_category"] == "structured_output_repaired"


def test_provider_observation_whitelists_fields():
    safe = safe_provider_metadata({"finish_reason": "length", "response_id": "chatcmpl-test",
                                   "error_context_excerpt": "secret", "attempts": [{"input": "secret"}]})
    assert safe == {"finish_reason": "length", "response_id": "chatcmpl-test"}
    assert safe_provider_metadata({}) == {"finish_reason": None, "response_id": None}


def protocol_recorder(source):
    return OutputParseRecorder(lambda text: parse_protocol(text, mode="active_session_feedback", source_text=source), "v2:feedback")


def protocol_output(**overrides):
    return json.dumps({"action": "update", "confidence": .9, "selectionNumber": None, "response": None,
                       "changes": [{"field": "constraints.maxEstimatedCost", "op": "set", "value": 20, "evidence": "预算20元"}],
                       **overrides}, ensure_ascii=False)


@pytest.mark.parametrize("source,raw,expected", [
    ("预算20元", '{"action":', (False, None, None, None, "syntax")),
    ("预算20元", protocol_output(confidence="high"), (True, False, None, None, "core_schema")),
    ("预算20元", protocol_output(action="confirm"), (True, True, False, None, "business_contract")),
    ("我再看看", protocol_output(), (True, True, True, False, "authorization")),
])
def test_layered_failure_metrics_do_not_conflate_syntax_types_contract_and_authorization(source, raw, expected):
    recorder = protocol_recorder(source)
    with pytest.raises(ValueError):
        recorder.parse(raw)
    observed = recorder.observation()
    assert tuple(observed[field] for field in ("syntax_valid", "core_schema_valid", "business_contract_valid", "authorization_valid", "failure_phase")) == expected
    assert observed["schema_valid"] is False
    assert observed["parse_success"] is False
    assert observed["rejection_reason_codes"]
    assert source not in json.dumps(observed, ensure_ascii=False)


def test_layered_success_records_equivalent_normalization_without_hiding_business_validation():
    recorder = protocol_recorder("预算20元")
    recorder.parse(protocol_output(action="active_session_feedback", changes=[
        {"field": "constraints.maxEstimatedCost", "op": "set", "value": 20, "evidence": "预算20元"},
    ]))
    observed = recorder.observation()
    assert all(observed[field] is True for field in ("syntax_valid", "core_schema_valid", "business_contract_valid", "authorization_valid", "schema_valid"))
    assert set(observed["normalization_codes"]) == {"redundant_kind_inferred", "equivalent_action_name"}
    assert observed["normalization_count"] == 2
    invalid = protocol_recorder("预算20元")
    with pytest.raises(ValueError):
        invalid.parse(protocol_output(changes=[
            {"field": "constraints.maxEstimatedCost", "op": "set", "value": 20, "evidence": "预算20元"},
            {"field": "anything", "op": "keep", "evidence": ""}]))
    assert invalid.observation()["schema_valid"] is False


def test_unknown_legacy_parser_stages_stay_unknown_and_exception_attributes_are_whitelisted():
    recorder = OutputParseRecorder(json.loads, "v1")
    recorder.parse('{"a":1}')
    assert recorder.observation()["core_schema_valid"] is None
    def unsafe_parser(_):
        error = ValueError("secret-user-text")
        error.protocol_diagnostics = {"failure_phase": "secret", "rejection_reason_codes": ["secret-user-text"],
                                      "normalization_codes": ["secret-user-text"], "core_schema_valid": "yes"}
        raise error
    recorder = OutputParseRecorder(unsafe_parser, "v2")
    with pytest.raises(ValueError):
        recorder.parse("{}")
    assert "secret" not in json.dumps(recorder.observation())


def test_authorization_rejection_records_only_fixed_field_operation_and_code():
    recorder = protocol_recorder("我再看看")
    with pytest.raises(ValueError):
        recorder.parse(protocol_output())
    assert recorder.observation()["authorization_rejections"] == [
        {"change_index": 0, "field": "constraints.maxEstimatedCost", "operation": "set", "reason_code": "evidence_not_in_source"}]
    def malicious(_):
        error = ValueError("private")
        error.protocol_diagnostics = {"authorization_rejections": [
            {"change_index": 0, "field": "private-user-field", "operation": "set", "reason_code": "evidence_not_in_source"},
            {"change_index": 0, "field": "goal", "operation": "set", "reason_code": "evidence_not_in_source", "value": "private-value", "evidence": "private-text"},
        ]}
        raise error
    recorder = OutputParseRecorder(malicious, "v2")
    with pytest.raises(ValueError):
        recorder.parse("{}")
    assert recorder.observation()["authorization_rejections"] == [
        {"change_index": 0, "field": "goal", "operation": "set", "reason_code": "evidence_not_in_source"}]
    assert "private" not in json.dumps(recorder.observation())


def test_cross_field_conflict_diagnostic_has_field_names_but_never_agent_values():
    raw = protocol_output(changes=[
        {"field": "requiredAgentIds", "op": "add", "values": ["private-agent-id"], "evidence": "保留"},
        {"field": "excludedAgentIds", "op": "add", "values": ["private-agent-id"], "evidence": "排除"},
    ])
    recorder = protocol_recorder("保留并排除该成员")
    with pytest.raises(ValueError):
        recorder.parse(raw)
    observed = recorder.observation()
    assert observed["core_schema_valid"] is True
    assert observed["business_contract_valid"] is False
    assert observed["authorization_valid"] is None
    assert observed["contract_rejections"] == [
        {"fields": ["requiredAgentIds", "excludedAgentIds"], "reason_code": "contradictory_agent_membership"}]
    assert "private-agent-id" not in json.dumps(observed)
    from gmagent.group_formation.llm_interpreter import _structured_retry_payload
    retry = _structured_retry_payload({}, observed, next_attempt=2)
    assert retry["structured_retry_feedback"]["contract_conflicts"] == observed["contract_rejections"]
    assert "private-agent-id" not in json.dumps(retry)


def test_offset_authorization_diagnostics_remain_fixed_and_currency_binding_is_observed():
    source = "预算扣掉19.25元"
    change = {"field": "constraints.maxEstimatedCost", "op": "offset", "amount": 19.25,
              "direction": "subtract", "basis": "current", "basisRevision": None, "currency": None,
              "evidence": source}
    recorder = protocol_recorder(source)
    recorder.parse(protocol_output(changes=[change]))
    observed = recorder.observation()
    assert observed["schema_valid"] is True
    assert "source_currency_bound" not in observed["normalization_codes"]
    recorder = protocol_recorder(source)
    with pytest.raises(ValueError):
        recorder.parse(protocol_output(changes=[change | {"amount": 17.25}]))
    observed = recorder.observation()
    assert observed["authorization_rejections"] == [{
        "change_index": 0, "field": "constraints.maxEstimatedCost", "operation": "offset",
        "reason_code": "relative_arithmetic_mismatch"}]
    assert observed["syntax_valid"] and observed["core_schema_valid"] and observed["business_contract_valid"]
    assert observed["authorization_valid"] is False
    assert all(text not in json.dumps(observed, ensure_ascii=False) for text in (source, "19.25", "17.25"))
