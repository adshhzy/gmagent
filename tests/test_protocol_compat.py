"""Protocol repairs may restore representation, never choose model semantics."""

from copy import deepcopy
import json

import pytest

from gmagent.protocol_compat import normalize_protocol_output


def observation():
    return {"message_results": [{
        "message_index": 0,
        "message_acts": [],
        "task_deltas": [],
        "context_links": [],
    }]}


def action(disposition="silent"):
    return {
        "participation": {"disposition": disposition},
        "work_readiness": [],
        "interaction": None,
        "execution": [],
    }


@pytest.mark.parametrize("kind,factory", [
    ("observation", observation), ("action", action),
])
def test_canonical_output_is_unchanged_and_json_round_trips(kind, factory):
    original = factory()
    result = normalize_protocol_output(json.dumps(original), kind=kind)
    assert result.data == original
    assert json.loads(result.json_text) == original
    assert not result.changes
    json.dumps(result.as_audit(), allow_nan=False)


@pytest.mark.parametrize("wrapper", [
    lambda value: "```json\n" + value + "\n```",
    lambda value: "```\n" + value + "\n```",
    lambda value: " \n```json\n" + value + "\n```\n ",
    json.dumps,
])
@pytest.mark.parametrize("kind,factory", [
    ("observation", observation), ("action", action),
])
def test_whole_document_representation_wrapper_is_lossless(wrapper, kind, factory):
    original = factory()
    result = normalize_protocol_output(wrapper(json.dumps(original)), kind=kind)
    assert result.data == original
    assert result.changes
    again = normalize_protocol_output(result.json_text, kind=kind)
    assert again.data == original
    assert not again.changes


@pytest.mark.parametrize("raw", [
    'Here is the proposal: {"message_results": []}',
    '{"message_results": []} Done.',
    '{"message_results": []} {"message_results": []}',
    '```json\n{"message_results": []}\n```\nThe answer is above.',
    '```json\n{"message_results": []}\n```\n```json\n{}\n```',
    '{"message_results": [],}',
    '{"message_results": [',
])
def test_does_not_extract_or_reconstruct_json_from_ambiguous_text(raw):
    with pytest.raises(ValueError):
        normalize_protocol_output(raw, kind="observation")


@pytest.mark.parametrize("tail", ["]", "}", "]]", "}}", "}]", "}}}}", "}]]]"])
@pytest.mark.parametrize("wrapped", [False, True])
def test_only_redundant_closers_after_one_complete_root_are_removed(tail, wrapped):
    expected = observation()
    expected["message_results"][0]["context_links"] = [{"link_type": "candidate", "link_id": None}]
    raw = json.dumps(expected) + tail
    if wrapped:
        raw = "```json\n" + raw + "\n```"
    result = normalize_protocol_output(raw, kind="observation")
    assert result.data == expected
    assert {"path": "$", "rule": "redundant_closing_delimiters", "removed": tail} in result.changes
    assert not normalize_protocol_output(result.json_text, kind="observation").changes


@pytest.mark.parametrize("raw", [
    '{"message_results": []}}}}}}',
    '{"message_results": []}{}',
    '{"message_results": []}}{}',
    '{"message_results": []}] trailing business text',
    '{"message_results": []}] 2',
    '{"message_results": []}] null',
    '{"message_results": []}] "second value"',
    '{"message_results": [{"message_index": 0}]',
    '{"message_results": [] "next_field": true}}',
    '{"message_results": [],}}',
    '{"message_results": [], "message_results": [{}]}}',
    '{"message_results": [{"link_id": "c1", "link_id": "c2"}]}}',
    'true}',
    'null]',
    '"business text"}',
])
def test_closer_tolerance_never_discards_values_or_repairs_incomplete_json(raw):
    with pytest.raises(ValueError):
        normalize_protocol_output(raw, kind="observation")


@pytest.mark.parametrize("raw", [
    '{"message_results": [], "message_results": [{}]}',
    '{"message_results": [{"message_index": 0, "message_index": 1}]}',
    '{"message_results": [{"context_links": [{"link_id": null, "link_id": "c1"}]}]}',
    r'{"message_results": [], "\u006dessage_results": [{}]}',
])
def test_duplicate_keys_are_rejected_instead_of_last_value_winning(raw):
    with pytest.raises(ValueError):
        normalize_protocol_output(raw, kind="observation")


@pytest.mark.parametrize("raw", [
    json.dumps({"participation": '{"disposition": "silent", "disposition": "act_now"}'}),
    json.dumps('{"execution": [], "execution": [{"action": "start_agent_task"}]}'),
])
def test_duplicate_keys_inside_encoded_json_are_also_rejected(raw):
    with pytest.raises(ValueError):
        normalize_protocol_output(raw, kind="action")


@pytest.mark.parametrize("token", ["NaN", "Infinity", "-Infinity", "1e9999"])
def test_nonfinite_numbers_are_not_accepted_as_json(token):
    with pytest.raises(ValueError):
        normalize_protocol_output(
            '{"message_results": [{"confidence": ' + token + ' }]}',
            kind="observation",
        )


@pytest.mark.parametrize("value", [float("nan"), float("inf"), -float("inf")])
def test_nonfinite_numbers_in_dict_inputs_are_rejected(value):
    with pytest.raises(ValueError):
        normalize_protocol_output({"message_results": [{"confidence": value}]},
                                  kind="observation")


@pytest.mark.parametrize("key", ["message_acts", "task_deltas", "context_links"])
def test_observation_container_strings_decode_without_changing_their_items(key):
    expected = observation()
    if key == "context_links":
        expected["message_results"][0][key] = [{"link_type": "candidate", "link_id": None}]
    raw = deepcopy(expected)
    raw["message_results"][0][key] = json.dumps(raw["message_results"][0][key])
    result = normalize_protocol_output(raw, kind="observation")
    assert result.data == expected
    assert result.changes


def test_observation_message_results_string_decodes_losslessly():
    expected = observation()
    raw = {"message_results": json.dumps(expected["message_results"])}
    assert normalize_protocol_output(raw, kind="observation").data == expected


@pytest.mark.parametrize("key", ["participation", "work_readiness", "interaction", "execution"])
def test_action_container_strings_decode_without_changing_their_items(key):
    expected = action("act_now")
    expected["interaction"] = {"action": "remind", "message_draft": "提醒"}
    raw = deepcopy(expected)
    raw[key] = json.dumps(raw[key], ensure_ascii=False)
    result = normalize_protocol_output(raw, kind="action")
    assert result.data == expected
    assert result.changes


def test_single_interaction_object_wrapper_preserves_every_field():
    original = action("act_now")
    original["interaction"] = {
        "action": "request_authorization", "purpose": "request_authority",
        "target_agent_refs": ["agent_B", "agent_A"],
        "source_delta_indexes": [1, 0],
        "message_draft": "保持权限要求", "extra_field": "preserve for validation",
    }
    wrapped = deepcopy(original)
    wrapped["interaction"] = [wrapped["interaction"]]
    result = normalize_protocol_output(wrapped, kind="action")
    assert result.data == original
    assert result.changes
    assert wrapped["interaction"] == [original["interaction"]]


@pytest.mark.parametrize("interaction", [[], [None], ["{}"], [{}, {}]])
def test_interaction_wrappers_other_than_one_object_are_not_collapsed(interaction):
    original = action("act_now")
    original["interaction"] = interaction
    result = normalize_protocol_output(original, kind="action")
    assert result.data == original
    assert not result.changes


@pytest.mark.parametrize("disposition", ["silent", "defer", "wait_human"])
@pytest.mark.parametrize("missing", [
    ("interaction",), ("execution",), ("interaction", "execution"),
])
def test_only_explicit_no_action_disposition_completes_empty_action_slots(disposition, missing):
    expected = action(disposition)
    raw = deepcopy(expected)
    for key in missing:
        del raw[key]
    result = normalize_protocol_output(raw, kind="action")
    assert result.data == expected
    assert result.changes
    assert not normalize_protocol_output(result.data, kind="action").changes


@pytest.mark.parametrize("participation", [
    {}, {"disposition": "act_now"}, {"disposition": "unknown"},
    {"disposition": None}, {"disposition": "SILENT"},
])
def test_missing_actions_are_not_inferred_from_incomplete_or_other_dispositions(participation):
    original = {"participation": participation, "work_readiness": []}
    result = normalize_protocol_output(original, kind="action")
    assert result.data == original
    assert not result.changes


@pytest.mark.parametrize("disposition", ["silent", "defer", "wait_human"])
@pytest.mark.parametrize("present_key,present_value,missing_key", [
    ("interaction", {"action": "remind"}, "execution"),
    ("execution", [{"action": "start_agent_task", "target_agent_ref": "agent_B"}], "interaction"),
])
def test_contradictory_no_action_disposition_is_not_repaired_or_partly_completed(
    disposition, present_key, present_value, missing_key,
):
    original = {"participation": {"disposition": disposition},
                "work_readiness": [], present_key: present_value}
    result = normalize_protocol_output(original, kind="action")
    assert result.data == original
    assert missing_key not in result.data
    assert not result.changes


@pytest.mark.parametrize("key,value", [
    ("interaction", {}), ("interaction", ""), ("interaction", False),
    ("interaction", 0), ("interaction", []),
    ("execution", None), ("execution", {}), ("execution", ""),
    ("execution", False), ("execution", 0),
])
def test_malformed_falsey_values_are_not_treated_as_absent(key, value):
    original = {"participation": {"disposition": "silent"}, "work_readiness": [], key: value}
    result = normalize_protocol_output(original, kind="action")
    assert result.data == original
    assert not result.changes


def test_known_zero_task_count_can_complete_missing_readiness():
    original = action()
    del original["work_readiness"]
    result = normalize_protocol_output(original, kind="action", task_delta_count=0)
    assert result.data == action()
    assert result.changes
    assert "work_readiness" not in original


@pytest.mark.parametrize("task_delta_count", [None, 1, 2])
def test_unknown_or_nonzero_task_count_does_not_invent_readiness(task_delta_count):
    original = action()
    del original["work_readiness"]
    result = normalize_protocol_output(original, kind="action", task_delta_count=task_delta_count)
    assert result.data == original
    assert not result.changes


@pytest.mark.parametrize("readiness", [
    None, [{"source_delta_index": 0, "readiness": "needs_authorization"}],
    False, 0, {}, "",
])
def test_zero_task_count_never_overwrites_existing_readiness(readiness):
    original = action()
    original["work_readiness"] = readiness
    result = normalize_protocol_output(original, kind="action", task_delta_count=0)
    assert result.data == original
    assert not result.changes


def test_missing_observer_fields_are_not_assumed_empty():
    original = {"message_results": [{"message_index": 0, "task_deltas": []}]}
    result = normalize_protocol_output(original, kind="observation", task_delta_count=0)
    assert result.data == original
    assert not result.changes


def test_invalid_context_link_and_field_operation_are_preserved_for_atomic_validation():
    original = observation()
    original["message_results"][0].update({
        "context_links": [{"link_type": "candidate", "link_id": None}],
        "task_deltas": [{
            "link_type": "task", "link_id": "task_B",
            "event_type": "update", "execution_commitment": "agent_handoff",
            "field_ops": [
                {"field": "owner", "operation": "add", "value": "person_A"},
                {"field": "execution_owner", "operation": "set", "value": "agent_B"},
                {"field": "participants", "operation": "add", "value": "person_A"},
            ],
        }],
    })
    result = normalize_protocol_output(original, kind="observation")
    assert result.data == original
    assert not result.changes


def test_execution_actions_are_never_generated_dropped_merged_or_retargeted():
    original = action("act_now")
    original["execution"] = [
        {"action": "start_agent_task", "target_agent_ref": "agent_A", "instruction": "first"},
        {"action": "start_agent_task", "target_agent_ref": "agent_A", "instruction": "first"},
        {"action": "update_agent_task", "target_agent_ref": "agent_B", "instruction": "second"},
    ]
    original["work_readiness"] = [{"source_delta_index": 0, "readiness": "needs_authorization"}]
    result = normalize_protocol_output(original, kind="action", task_delta_count=1)
    assert result.data == original
    assert not result.changes


def test_reminder_does_not_imply_missing_execution_is_empty():
    original = action("act_now")
    original["interaction"] = {"action": "remind", "message_draft": "reminder"}
    del original["execution"]
    result = normalize_protocol_output(original, kind="action")
    assert result.data == original
    assert "execution" not in result.data
    assert not result.changes


def test_json_looking_business_text_and_unknown_fields_are_opaque():
    original = action("act_now")
    original["interaction"] = {
        "action": "remind", "message_draft": '{"execution": []}',
        "reason_code": "null", "target_agent_refs": ["007"],
    }
    original["execution"] = [{
        "action": "start_agent_task", "target_agent_ref": "007",
        "instruction": '```json\n{"interaction": null}\n```',
    }]
    original["participation"]["basis_summary"] = '{"disposition": "silent"}'
    original["extra_field"] = '{"participation": {"disposition": "silent"}}'
    original["unknown_object"] = {"execution": "[]", "interaction": "{}",
                                  "participation": '{"disposition": "silent"}'}
    result = normalize_protocol_output(original, kind="action")
    assert result.data == original
    assert not result.changes


def test_field_operation_value_is_not_recursively_decoded():
    original = observation()
    original["message_results"][0]["task_deltas"] = [{"field_ops": [
        {"field": "objective", "operation": "set", "value": '{"task_deltas": []}'},
        {"field": "title", "operation": "set", "value": "null"},
    ]}]
    result = normalize_protocol_output(original, kind="observation")
    assert result.data == original
    assert not result.changes


@pytest.mark.parametrize("kind,factory", [
    ("observation", observation), ("action", action),
])
def test_returned_tree_is_independent_of_caller_owned_input(kind, factory):
    original = factory()
    before = deepcopy(original)
    result = normalize_protocol_output(original, kind=kind)
    if kind == "observation":
        result.data["message_results"][0]["task_deltas"].append({"event_type": "create"})
    else:
        result.data["participation"]["disposition"] = "act_now"
        result.data["execution"].append({"action": "start_agent_task"})
    assert original == before


def test_multiple_representation_repairs_are_idempotent_and_do_not_mutate_input():
    original = {
        "participation": json.dumps({"disposition": "silent", "basis_summary": "already decided"}),
        "extra_field": {"value": '{"execution": []}'},
    }
    before = deepcopy(original)
    first = normalize_protocol_output(original, kind="action", task_delta_count=0)
    second = normalize_protocol_output(first.data, kind="action", task_delta_count=0)
    third = normalize_protocol_output(first.json_text, kind="action", task_delta_count=0)
    assert first.changes
    assert first.data == second.data == third.data
    assert not second.changes and not third.changes
    assert original == before
    assert first.data["extra_field"] == original["extra_field"]
    json.dumps(first.as_audit(), allow_nan=False)
