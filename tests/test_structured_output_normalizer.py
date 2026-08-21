from gmagent.structured_output_normalizer import normalize_structured_output_defaults


def _delta() -> dict:
    return {
        "event_type": "update",
        "operation": "propose_update",
        "link_type": "new_intent",
        "link_id": None,
        "formation_signal": "none",
        "field_ops": [],
        "evidence_message_ids": ["m-1"],
        "reason_codes": [],
        "reason_summary": "status update",
    }


def test_missing_task_delta_confidence_gets_audited_candidate_safe_default() -> None:
    value = {"task_deltas": [_delta()]}
    repairs: list[str] = []

    normalize_structured_output_defaults(value, repairs, path="intent_result")

    assert value["task_deltas"][0]["confidence"] == 0.75
    assert repairs == [
        "defaulted_advisory_confidence:intent_result.task_deltas[0].confidence"
    ]


def test_explicit_task_delta_confidence_is_preserved() -> None:
    delta = _delta()
    delta["confidence"] = 0.93
    value = {"task_deltas": [delta]}
    repairs: list[str] = []

    normalize_structured_output_defaults(value, repairs)

    assert value["task_deltas"][0]["confidence"] == 0.93
    assert repairs == []


def test_unrelated_object_does_not_receive_confidence() -> None:
    value = {"event_type": "telemetry", "field_ops": []}
    repairs: list[str] = []

    normalize_structured_output_defaults(value, repairs)

    assert "confidence" not in value
    assert repairs == []


def test_null_semantic_key_uses_lossless_empty_string_default() -> None:
    value = {
        "field": "risk",
        "operation": "add",
        "value": "生产白名单未开通",
        "semantic_key": None,
    }
    repairs: list[str] = []

    normalize_structured_output_defaults(value, repairs, path="field_op")

    assert value["semantic_key"] == ""
    assert repairs == ["normalized_null_default:field_op.semantic_key"]
