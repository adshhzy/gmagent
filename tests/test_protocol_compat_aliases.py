"""Compact aliases must never be overwritten by compatibility defaults."""

from copy import deepcopy
import json

import pytest

from gmagent.intent_v65.action_wire_codec_v693 import decode_compact_action_output
from gmagent.intent_v65.compact_wire_schema import decode_object_keys
from gmagent.protocol_compat import normalize_protocol_output


@pytest.mark.parametrize("readiness", [None, [], [{"i": 0, "s": "blocked"}], False, {}])
def test_compact_readiness_is_not_overwritten_by_zero_delta_default(readiness):
    raw = {"p": {"d": "silent"}, "w": readiness, "i": None, "e": []}
    before = deepcopy(raw)
    adapted = normalize_protocol_output(raw, kind="action", task_delta_count=0)
    assert adapted.data == before and raw == before
    assert adapted.changes == []
    decoded = decode_compact_action_output(adapted.data)
    if isinstance(readiness, list) and readiness:
        assert decoded["work_readiness"] == [{"source_delta_index": 0, "status": "blocked"}]
    else:
        assert decoded["work_readiness"] == readiness


@pytest.mark.parametrize("alias,value", [("p", {"d": "silent"}), ("i", None), ("e", []), ("w", [])])
def test_any_compact_root_alias_disables_full_name_defaults(alias, value):
    raw = {alias: value}
    adapted = normalize_protocol_output(raw, kind="action", task_delta_count=0)
    assert adapted.data == raw
    assert adapted.changes == []


def test_compact_wire_still_accepts_a_lossless_whole_json_wrapper():
    raw = {"p": {"d": "silent"}, "w": [], "i": None, "e": []}
    adapted = normalize_protocol_output("```json\n" + json.dumps(raw) + "\n```",
                                        kind="action", task_delta_count=0)
    assert adapted.data == raw
    assert adapted.changes == [{"path": "$", "rule": "single_json_fence"}]


@pytest.mark.parametrize("reverse_order", [False, True])
@pytest.mark.parametrize("left,right", [(None, []), ([], []), ([{"i": 0}], [])])
def test_alias_and_canonical_collisions_reject_even_equal_values(reverse_order, left, right):
    pairs = [("w", left), ("work_readiness", right)]
    raw = dict(reversed(pairs) if reverse_order else pairs)
    before = deepcopy(raw)
    with pytest.raises(ValueError, match="compact_wire_alias_collision:work_readiness"):
        decode_compact_action_output(raw)
    assert raw == before


@pytest.mark.parametrize("raw,field", [
    ({"p": {"d": "silent", "disposition": "act_now"}}, "disposition"),
    ({"i": {"a": "remind", "action": "request_authorization"}}, "action"),
    ({"e": [{"g": ["agent_A"], "target_agent_refs": ["agent_B"]}]}, "target_agent_refs"),
    ({"w": [{"i": 0, "source_delta_index": 1}]}, "source_delta_index"),
])
def test_nested_action_alias_collisions_are_not_silently_resolved(raw, field):
    before = deepcopy(raw)
    with pytest.raises(ValueError, match=f"compact_wire_alias_collision:{field}"):
        decode_compact_action_output(raw)
    assert raw == before


def test_shared_alias_decoder_preserves_unknown_keys_and_rejects_duplicate_spellings():
    assert decode_object_keys({"m": 0, "unknown": "keep"}, {"message_index": "m"}) == {
        "message_index": 0, "unknown": "keep"}
    with pytest.raises(ValueError, match="compact_wire_alias_collision:message_index"):
        decode_object_keys({"m": 0, "message_index": 0}, {"message_index": "m"})


@pytest.mark.parametrize("field,encoded", [
    ("p", '{"disposition":"act_now","disposition":"silent"}'),
    ("i", '{"a":"remind","a":"request_authorization"}'),
    ("w", '[{"i":0,"i":1}]'),
    ("e", '[{"a":"start","a":"cancel"}]'),
])
def test_compact_encoded_containers_cannot_bypass_duplicate_key_detection(field, encoded):
    with pytest.raises(ValueError, match="protocol_duplicate_json_key"):
        normalize_protocol_output({field: encoded}, kind="action", task_delta_count=0)


def test_compact_encoded_aliases_decode_without_defaults_or_semantic_changes():
    raw = {"p": '{"d":"silent"}', "i": "[{\"a\":\"remind\"}]", "w": "[]", "e": "[]"}
    value = normalize_protocol_output(raw, kind="action", task_delta_count=0).data
    assert value == {"p": {"d": "silent"}, "i": {"a": "remind"}, "w": [], "e": []}


@pytest.mark.parametrize("value", [[], {}, ["silent"], {"value": "silent"}])
def test_wrong_disposition_type_is_preserved_for_schema_not_defaulted(value):
    raw = {"participation": {"disposition": value}}
    result = normalize_protocol_output(raw, kind="action")
    assert result.data == raw and result.changes == []
