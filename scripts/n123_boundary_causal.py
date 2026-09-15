"""Offline boundary counterfactuals over frozen N123 physical requests.

Never invokes a provider, changes an observation, or regenerates a golden score.
The two counterfactuals hold the recorded observation and action payload fixed;
they toggle only the N1 feature flag used by the typed scheduling/schema hook.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def deny_network(*args, **kwargs):
    raise AssertionError("offline_causal_audit_network_forbidden")


socket.create_connection = deny_network
socket.socket.connect = deny_network
socket.socket.connect_ex = deny_network

from gmagent.intent_v65.action_arbitration_gate import action_arbitration_reason
from gmagent.intent_v65.action_noop_scope import no_action_scope_reason
from gmagent.intent_v65.action_wire_v69 import scoped_sparse_action_schema
from gmagent.intent_v65.collaboration_context import _linked_work_items
from gmagent.intent_v65.contracts import SemanticObservation
from gmagent.oneshot_entry.action_boundary import agent_interaction_reason
import jsonschema


def read(path):
    return json.loads(path.read_text("utf-8-sig"))


def rows(path):
    return [json.loads(line) for line in path.read_text("utf-8").splitlines() if line]


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                    separators=(",", ":")).encode()).hexdigest()


def changes(a, b, path=""):
    if type(a) is not type(b):
        return [{"path": path, "before": a, "after": b}]
    if isinstance(a, dict):
        result = []
        for key in sorted(a.keys() | b.keys()):
            if key not in a or key not in b:
                result.append({"path": f"{path}/{key}", "before": a.get(key),
                               "after": b.get(key)})
            else:
                result.extend(changes(a[key], b[key], f"{path}/{key}"))
        return result
    if isinstance(a, list):
        if len(a) != len(b):
            return [{"path": path, "before": a, "after": b}]
        return [item for i, (x, y) in enumerate(zip(a, b))
                for item in changes(x, y, f"{path}/{i}")]
    return [] if a == b else [{"path": path, "before": a, "after": b}]


@contextmanager
def switch(value):
    old = os.environ.get("GM_AGENT_ONESHOT_ENTRY_VERSION")
    os.environ["GM_AGENT_ONESHOT_ENTRY_VERSION"] = value
    try:
        yield
    finally:
        if old is None:
            os.environ.pop("GM_AGENT_ONESHOT_ENTRY_VERSION", None)
        else:
            os.environ["GM_AGENT_ONESHOT_ENTRY_VERSION"] = old


def source_checks():
    """Only load unchanged frozen boundary code, never patched observability."""
    checked = {}
    # gmagent.__init__ imports the engine transitively, but this script never
    # calls it. Only these committed post-run observability modules may differ.
    imported_not_invoked = {
        "gmagent/intent_v65/action_deliberation.py",
        "gmagent/runtime/call_observability.py",
    }
    for module in list(sys.modules.values()):
        source = getattr(module, "__file__", None)
        if not source:
            continue
        path = Path(source).resolve()
        if path.suffix != ".py" or not path.is_relative_to(ROOT / "gmagent"):
            continue
        relative = path.relative_to(ROOT).as_posix()
        old = subprocess.check_output(["git", "show", f"399a49d8:{relative}"], cwd=ROOT)
        current = path.read_bytes()
        equal = old.replace(b"\r\n", b"\n") == current.replace(b"\r\n", b"\n")
        assert equal or relative in imported_not_invoked, relative
        checked[relative] = {"frozen_sha256": hashlib.sha256(old).hexdigest(),
                             "frozen_equal": equal,
                             "not_invoked": relative in imported_not_invoked}
    return checked


def response_tools(row):
    value = (row.get("response") or {}).get("choices") or []
    calls = (value[0].get("message") or {}).get("tool_calls") if value else []
    calls = [calls] if isinstance(calls, dict) else (calls or [])
    result = []
    for call in calls:
        function = call.get("function") or {}
        raw = function.get("arguments")
        try:
            parsed = json.loads(raw) if isinstance(raw, str) else raw
            error = None
        except ValueError as exc:
            parsed, error = None, str(exc)
        result.append({"name": function.get("name"), "raw_arguments": raw,
                       "parsed": parsed, "json_error": error})
    return result


def first_payload(row):
    return json.loads(next(message["content"] for message in row["request"]["messages"]
                           if message["role"] == "user"))


def full_scope_payload(provider_payload, observation):
    """Restore one omitted technical mirror used by covered-active scope.

    Provider compaction preserves work_items/trusted facts/exclusive changes.
    linked_work_facts is the exact ID join and field projection of those items,
    not a new semantic inference. Enforce round-trip equality of the actual
    sent Schema below before accepting any counterfactual result.
    """
    payload = deepcopy(provider_payload)
    linked_fields = ("type", "id", "title", "status", "owner", "accountable_owner",
                     "execution_owner", "deadline", "has_unresolved_conflicts", "conflicts")
    payload.setdefault("collaboration_context", {})["linked_work_facts"] = [
        {key: item.get(key) for key in linked_fields if item.get(key) not in (None, "", [], {})}
        for item in _linked_work_items(observation, payload.get("work_items") or [])
    ]
    return payload


def counterfactual(observation, payload, obligations, row, arm):
    outcomes, schemas = {}, {}
    for mode in ("legacy", "n1"):
        with switch(mode):
            schema = scoped_sparse_action_schema(observation, payload)
            schemas[mode] = schema
            outcomes[mode] = {
                "gate": action_arbitration_reason(observation, obligations, payload),
                "boundary_hook_reason": agent_interaction_reason(observation, payload),
                "noop_scope_reason": no_action_scope_reason(observation, payload),
                "schema_sha256": digest(schema),
            }
    measured = "n1" if arm == "N1" else "legacy"
    sent = row["request"]["tools"][0]["function"]["parameters"]
    assert schemas[measured] == sent, (row["sequence"], changes(schemas[measured], sent)[:3])
    return {"schema_exactly_reproduced": True, "switch": outcomes,
            "schema_changes_legacy_to_n1": changes(schemas["legacy"], schemas["n1"])}, schemas


def validity(raw_tools, schema):
    if len(raw_tools) != 1:
        return {"provider_envelope_valid": False,
                "individual_tools": [{"name": tool["name"],
                    "schema_errors": [error.message for error in
                        jsonschema.Draft202012Validator(schema).iter_errors(tool["parsed"])]
                    if tool["parsed"] is not None else [tool["json_error"]]}
                    for tool in raw_tools]}
    tool = raw_tools[0]
    if tool["json_error"]:
        return {"provider_envelope_valid": True, "json_error": tool["json_error"]}
    return {"provider_envelope_valid": True, "schema_errors": [
        {"path": list(error.absolute_path), "error": error.message}
        for error in jsonschema.Draft202012Validator(schema).iter_errors(tool["parsed"])]}


def audit(run_root, output):
    result = {"schema": "n123-boundary-counterfactual.1", "frozen_commit": "399a49d8",
              "llm_calls_performed": 0, "source_checks": source_checks(), "cases": {},
              "limits": ["Counterfactual gates hold each arm's observed state and observation fixed; they do not predict alternative LLM outputs.",
                         "No gold or original scores are changed; latest observability-only patch is not treated as measured.",
                         "No Arbiter payload is invented where that arm skipped the call."]}
    for short in ("c13", "c14"):
        case_result = {"arms": {}}
        indexed = {}
        for arm in ("OFF", "N1"):
            directory = run_root / arm / short
            raw = {row["sequence"]: row for row in rows(directory / "transport_raw_io.jsonl")}
            network = {row["sequence"]: row for row in rows(directory / "network_audit.jsonl")}
            assert network.keys() == raw.keys()
            messages = rows(directory / "message_effects.jsonl")
            records, previous = [], {}
            for index, message in enumerate(messages, 1):
                snapshot = message["snapshot_after_ingest_before_fixture_human_action"]
                call = snapshot["llm_calls"][-1]
                observation = SemanticObservation.model_validate(call["semantic_observation"])
                requests = [raw[seq] for seq in range(message["first_request_sequence"],
                                                      message["last_request_sequence"] + 1)]
                observers = [row for row in requests if "arbiter" not in row["request"]["tools"][0]["function"]["name"]]
                arbiters = [row for row in requests if "arbiter" in row["request"]["tools"][0]["function"]["name"]]
                record = {"message_index": index, "runtime_message_id": observation.message_id,
                    "input": message["input"], "physical_sequences": [row["sequence"] for row in requests],
                    "measured_gate": call.get("action_arbitration_reason"),
                    "measured_skip": call.get("action_arbiter_skip_reason"),
                    "observation": call["semantic_observation"],
                    "observer_raw": [{"sequence": row["sequence"], "tools": response_tools(row),
                        "request_sha256": digest(row["request"]),
                        "system_sha256": digest(row["request"]["messages"][0]["content"]),
                        "tool_schema_sha256": digest(row["request"]["tools"])} for row in observers],
                    "arbiter_sequences": [row["sequence"] for row in arbiters],
                    "preceding_state": {key: deepcopy(previous.get(key) or []) for key in
                        ("tasks", "candidates", "agent_tasks", "intervention_obligations", "decisions")},
                    "actual_effect": {key: call.get(key) for key in (
                        "external_action", "should_speak", "message_draft", "action_arbiter_error")}}
                if arbiters:
                    first = arbiters[0]
                    provider_payload = first_payload(first)
                    payload = full_scope_payload(provider_payload, observation)
                    cf, schemas = counterfactual(observation, payload,
                        previous.get("intervention_obligations") or [], first, arm)
                    record["counterfactual"] = cf
                    record["arbiter_first_payload"] = provider_payload
                    record["arbiter_system_sha256"] = digest(first["request"]["messages"][0]["content"])
                    record["arbiter_attempts"] = [{"sequence": row["sequence"],
                        "system_sha256": digest(row["request"]["messages"][0]["content"]),
                        "schema_sha256": digest(row["request"]["tools"][0]["function"]["parameters"]),
                        "raw_tools": response_tools(row),
                        "validity_fixed_legacy_schema": validity(response_tools(row), schemas["legacy"]),
                        "validity_fixed_n1_schema": validity(response_tools(row), schemas["n1"])}
                        for row in arbiters]
                records.append(record)
                previous = snapshot
            indexed[arm] = (records, raw)
            added = [item for item in records if item.get("counterfactual") and
                     item["counterfactual"]["switch"]["legacy"]["gate"] is None and
                     item["counterfactual"]["switch"]["n1"]["gate"] is not None]
            added_sequences = [sequence for item in added for sequence in item["arbiter_sequences"]]
            case_result["arms"][arm] = {"physical_requests": len(raw),
                "fixed_observation_hook_opens_messages": [item["message_index"] for item in added],
                "physical_arbiter_requests_on_hook_opened_messages": sum(len(item["arbiter_sequences"]) for item in added),
                "hook_opened_physical_sequences": added_sequences,
                "observed_cost_of_hook_opened_calls": {
                    "tokens": {field: sum(network[sequence]["usage"].get(field, 0) for sequence in added_sequences)
                               for field in ("prompt_tokens", "completion_tokens", "total_tokens")},
                    "http_duration_ms": sum(network[sequence]["duration_ms"] for sequence in added_sequences),
                    "final_visible_actions": sum(item["actual_effect"]["external_action"] != "none" for item in added),
                    "note": "Observed spent cost on directly opened stages, not a predicted full rerun saving."},
                "messages": records}
        comparisons = []
        for left, right in zip(indexed["OFF"][0], indexed["N1"][0]):
            assert left["input"] == right["input"]
            a = indexed["OFF"][1][left["observer_raw"][0]["sequence"]]["request"]
            b = indexed["N1"][1][right["observer_raw"][0]["sequence"]]["request"]
            entry = {"message_index": left["message_index"],
                "observer_first_system_equal": a["messages"][0]["content"] == b["messages"][0]["content"],
                "observer_old_system_is_verbatim_substring_of_n1": a["messages"][0]["content"] in b["messages"][0]["content"],
                "observer_system_character_lengths": {"OFF": len(a["messages"][0]["content"]),
                                                       "N1": len(b["messages"][0]["content"])},
                "observer_first_request_equal": a == b,
                "observer_first_request_diff_paths": [item["path"] for item in changes(a, b)],
                "observation_changes": changes(left["observation"], right["observation"])}
            if left.get("arbiter_first_payload") and right.get("arbiter_first_payload"):
                entry.update({"arbiter_system_equal": left["arbiter_system_sha256"] == right["arbiter_system_sha256"],
                    "arbiter_schema_equal": left["arbiter_attempts"][0]["schema_sha256"] == right["arbiter_attempts"][0]["schema_sha256"],
                    "arbiter_payload_changes": changes(left["arbiter_first_payload"], right["arbiter_first_payload"])})
            comparisons.append(entry)
        case_result["same_message_comparison"] = comparisons
        result["cases"][short] = case_result
    with output.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    print(json.dumps({"report": str(output), "llm_calls_performed": 0,
        "summaries": {case: {arm: {k: v for k, v in data.items() if k != "messages"}
                               for arm, data in item["arms"].items()}
                      for case, item in result["cases"].items()}}, ensure_ascii=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=ROOT / "evaluation_runs_narrow_protocol_focus_20260915")
    parser.add_argument("--report", type=Path, default=ROOT / "reports/N123_CAUSAL_BOUNDARY.json")
    args = parser.parse_args()
    audit(args.root, args.report)
