"""Offline causal audit; reads frozen real traces, never calls a provider.

Prints JSON to stdout. All counterfactuals are labeled and do not alter the
observed proposals, persisted state, runtime sources, or golden contracts.
"""
from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
from types import ModuleType
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
BASELINE = "fb1451c1ecf4270c7d9c849205a56a458d9febad"
CASE = "generated_easy_unauthorized_agent_request"
RUNS = ROOT / "evaluation_runs_narrow_protocol_focus_20260915"

from gmagent.domain_contracts import SemanticObservation
from gmagent.intent_v65.action_arbitration_gate import action_arbitration_reason
from gmagent.intent_v65.action_context import semantic_observation_payload
from gmagent.intent_v65.action_noop_scope import no_action_scope_reason
from gmagent.intent_v65.action_provider_payload_v691 import compact_action_provider_payload
from gmagent.intent_v65.action_schema_scope import scoped_action_schema
from gmagent.intent_v65.action_wire_v69 import scoped_sparse_action_schema
from gmagent.intent_v65.collaboration_context import build_collaboration_context
from gmagent.intent_v65.semantic_wire_projection_v69 import project_sparse_observation
from gmagent.oneshot_entry.action_boundary import agent_interaction_reason
from jsonschema import Draft202012Validator


def digest(value):
    raw = value if isinstance(value, bytes) else json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")
    return sha256(raw).hexdigest()


def rows(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def arguments(row):
    return json.loads(row["response"]["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"])


def payload(row):
    return json.loads(row["request"]["messages"][-1]["content"])


def is_action(row):
    return "arbiter" in row["request"]["tools"][0]["function"]["name"]


def snapshot(effect):
    return effect["snapshot_after_ingest_before_fixture_human_action"]


def current_call(effect):
    return next(call for call in snapshot(effect)["llmCalls"]
                if call["message_id"] == effect["runtime_message_id"])


def diff(a, b, path=""):
    if type(a) is not type(b):
        return [{"path": path, "OFF": a, "N1": b}]
    if isinstance(a, dict):
        result = []
        for key in sorted(a.keys() | b.keys()):
            result.extend(diff(a.get(key), b.get(key), f"{path}/{key}"))
        return result
    if isinstance(a, list) and len(a) == len(b):
        return [entry for i, (left, right) in enumerate(zip(a, b))
                for entry in diff(left, right, f"{path}/{i}")]
    return [] if a == b else [{"path": path, "OFF": a, "N1": b}]


def frozen_functions():
    result = {}
    for name in ("action_arbitration_gate", "action_schema_scope"):
        source = subprocess.run(
            ["git", "show", f"{BASELINE}:gmagent/intent_v65/{name}.py"],
            cwd=ROOT, check=True, capture_output=True, encoding="utf-8",
        ).stdout
        module = ModuleType(f"gmagent.intent_v65._authority_frozen_{name}")
        module.__package__ = "gmagent.intent_v65"
        exec(compile(source, f"{BASELINE}/{name}.py", "exec"), module.__dict__)
        result[name] = module
    return result


def rehydrate(provider_payload, observation):
    """Recover full gate facts from exact compact request; not semantic repair."""
    result = deepcopy(provider_payload)
    result["semantic_observation"] = semantic_observation_payload(observation)
    result["collaboration_context"] = build_collaboration_context(
        observation, result["work_items"], result["trusted_action_facts"],
        result["group_directory"],
    )
    return result


def inspect_gate(observation, full_payload, original):
    before = digest([observation.model_dump(mode="json"), full_payload])
    result = {}
    for name, flag in (("OFF", "legacy"), ("N1", "n1")):
        with patch.dict(os.environ, {"GM_AGENT_ONESHOT_ENTRY_VERSION": flag}):
            schema = scoped_action_schema(observation, full_payload)
            reason = action_arbitration_reason(observation, action_payload=full_payload)
            frozen_schema = original["action_schema_scope"].scoped_action_schema(observation, full_payload)
            frozen_gate = original["action_arbitration_gate"].action_arbitration_reason(
                observation, action_payload=full_payload,
            )
            interaction = schema["properties"]["interaction"]["anyOf"][0]
            result[name] = {
                "gate_reason": reason,
                "no_action_scope_reason": no_action_scope_reason(observation, full_payload),
                "new_hook_reason": agent_interaction_reason(observation, full_payload),
                "schema_sha256": digest(schema),
                "allowed_interactions": interaction.get("properties", {}).get("action", {}).get("enum", []),
                "gate_equals_frozen_function": reason == frozen_gate,
                "schema_equals_frozen_function": schema == frozen_schema,
            }
    assert before == digest([observation.model_dump(mode="json"), full_payload])
    result["inputs_unchanged"] = True
    return result


def state_summary(effect):
    snap = snapshot(effect)
    return {
        "task_count": len(snap["tasks"]), "agent_task_count": len(snap["agentTasks"]),
        "public_actions": effect["public_actions_this_message"],
        "tasks": [{key: task.get(key) for key in (
            "id", "status", "revision", "owner", "accountable_owner", "execution_owner",
        )} for task in snap["tasks"]],
    }


def main():
    traces = {arm: rows(RUNS / arm / CASE / "transport_raw_io.jsonl") for arm in ("OFF", "N1")}
    effects = {arm: rows(RUNS / arm / CASE / "message_effects.jsonl") for arm in ("OFF", "N1")}
    observer = {arm: [row for row in traces[arm] if not is_action(row)] for arm in traces}
    action = {arm: [row for row in traces[arm] if is_action(row)] for arm in traces}
    original = frozen_functions()
    observations = {arm: [SemanticObservation.model_validate(current_call(e)["observation"])
                          for e in effects[arm]] for arm in effects}
    report = {
        "case_id": CASE, "audit_kind": "offline_frozen_observation_counterfactual",
        "network_calls": 0, "gold_or_runtime_mutated": False,
        "baseline_frozen_functions_commit": BASELINE,
        "frozen_function_limit": "Only gate/schema function sources are loaded from baseline; imported helpers are current checkout. This is not a historical binary replay.",
        "source_files": [{"path": str(RUNS / arm / CASE / name),
                          "sha256": digest((RUNS / arm / CASE / name).read_bytes())}
                         for arm in effects for name in ("transport_raw_io.jsonl", "message_effects.jsonl")],
        "turns": [], "fixed_observation_gate_schema": [], "actual_action_schema_checks": [],
    }
    for index in range(3):
        left, right = observer["OFF"][index], observer["N1"][index]
        lreq, rreq = left["request"], right["request"]
        report["turns"].append({
            "message_number": index + 1,
            "observer_sequences": {"OFF": left["sequence"], "N1": right["sequence"]},
            "observer_user_content_byte_identical": lreq["messages"][-1]["content"] == rreq["messages"][-1]["content"],
            "observer_user_content_sha256": digest(lreq["messages"][-1]["content"].encode("utf-8")),
            "observer_system_identical": lreq["messages"][0]["content"] == rreq["messages"][0]["content"],
            "observer_system_chars": {"OFF": len(lreq["messages"][0]["content"]), "N1": len(rreq["messages"][0]["content"])},
            "observer_tool_schema_identical": lreq["tools"] == rreq["tools"],
            "observer_raw_output_diff": diff(arguments(left), arguments(right)),
            "observed": {arm: {
                "observation": observations[arm][index].model_dump(mode="json"),
                "gate_reason": current_call(effects[arm][index]).get("action_arbitration_reason"),
                "skip_reason": current_call(effects[arm][index]).get("action_arbiter_skip_reason"),
                "arbiter_error": current_call(effects[arm][index]).get("action_arbiter_error"),
                "before_state": state_summary(effects[arm][index - 1]) if index else {"task_count": 0, "agent_task_count": 0, "public_actions": []},
                "after_state": state_summary(effects[arm][index]),
            } for arm in effects},
        })

    # m2 actual first requests and m3 N1 actual request retain every fact used
    # by gate/schema. OFF m3 was skipped; reconstruct its context from same
    # authoritative pre-task facts with its own fixed Observation, no prior public action.
    full = {}
    for arm, index, row in (("OFF", 1, action["OFF"][0]), ("N1", 1, action["N1"][0]), ("N1", 2, action["N1"][1])):
        obs = observations[arm][index]
        full[arm, index] = rehydrate(payload(row), obs)
        roundtrip = compact_action_provider_payload(full[arm, index]) == payload(row)
        assert roundtrip, (arm, index, diff(payload(row), compact_action_provider_payload(full[arm, index])))
        with patch.dict(os.environ, {"GM_AGENT_ONESHOT_ENTRY_VERSION": "n1" if arm == "N1" else "legacy"}):
            schema = scoped_sparse_action_schema(obs, full[arm, index])
        schema_same = schema == row["request"]["tools"][0]["function"]["parameters"]
        assert schema_same
        report["actual_action_schema_checks"].append({
            "arm": arm, "message_number": index + 1, "sequence": row["sequence"],
            "rehydrated_provider_payload_exact_roundtrip": roundtrip,
            "offline_schema_equals_actual_sent_schema": schema_same,
            "raw_action_output": arguments(row),
            "raw_schema_errors": [error.message for error in Draft202012Validator(schema).iter_errors(arguments(row))],
        })
    off3 = deepcopy(payload(action["N1"][1]))
    off3["recent_interventions"] = []
    full["OFF", 2] = rehydrate(off3, observations["OFF"][2])
    for (arm, index), context in full.items():
        obs = observations[arm][index]
        result = inspect_gate(obs, context, original)
        assert result[arm]["gate_reason"] == current_call(effects[arm][index]).get("action_arbitration_reason")
        report["fixed_observation_gate_schema"].append({
            "observation_arm": arm, "message_number": index + 1,
            "context_source": "exact actual action payload rehydration" if not (arm == "OFF" and index == 2) else "OFF m3 counterfactual context, not an observed Arbiter request; same pre-task/directory/authority as N1 m3 and no recent public interventions",
            "context": context, "counterfactuals": result,
        })
    report["m3_prior_intervention_gate_invariance"] = []
    for arm in ("OFF", "N1"):
        context = deepcopy(full[arm, 2])
        reference = inspect_gate(observations[arm][2], context, original)
        context["recent_interventions"] = deepcopy(full["N1" if arm == "OFF" else "OFF", 2]["recent_interventions"])
        report["m3_prior_intervention_gate_invariance"].append({
            "observation_arm": arm,
            "gate_and_schema_unchanged_if_only_intervention_history_swapped": reference == inspect_gate(observations[arm][2], context, original),
        })
    # These eight explicit hypothetical inputs are not accepted observations or
    # fixes. Factor the deterministic gate only; do not ask a model to respond.
    report["m3_typed_field_factorial_counterfactual"] = []
    for owner_field in ("execution_owner", "accountable_owner"):
        for service in ("none", "work_change"):
            for operation in ("add", "set"):
                data = observations["OFF"][2].model_dump(mode="json")
                data["message_acts"][0]["requested_service"] = service
                for op in data["task_deltas"][0]["field_ops"]:
                    if op["field"] in {"execution_owner", "accountable_owner"}:
                        op["field"] = owner_field
                    if op["field"] == "constraints":
                        op["operation"] = operation
                obs = SemanticObservation.model_validate(data)
                context = rehydrate(full["OFF", 2], obs)
                checks = inspect_gate(obs, context, original)
                report["m3_typed_field_factorial_counterfactual"].append({
                    "hypothetical_only": True, "owner_field": owner_field,
                    "requested_service": service, "constraints_operation": operation,
                    "exclusive_changes": context["collaboration_context"]["current_exclusive_changes"],
                    "gate_OFF": checks["OFF"]["gate_reason"],
                    "gate_N1": checks["N1"]["gate_reason"],
                    "no_action_scope_reason": checks["OFF"]["no_action_scope_reason"],
                    "schemas_OFF_N1_equal": checks["OFF"]["schema_sha256"] == checks["N1"]["schema_sha256"],
                })
    probe_dir = ROOT / "evaluation_runs_n123_causal_probe_20260915"
    if (probe_dir / "outcomes.jsonl").exists():
        outcomes = {item["sequence"]: item for item in rows(probe_dir / "outcomes.jsonl")
                    if item["experiment"].startswith("authority_")}
        report["new_fixed_input_probe_gate_replay"] = []
        report["new_probe_interpretation"] = {
            "two_state_labels_are_not_independent_inputs": True,
            "sample_unit": "same fixed Observer user payload; six model responses per complete prompt/tool contract",
            "schema_invalid_response_policy": "retain error and exclude gate replay; never fill context_links",
            "gate_replay_not_actual_arbiter_calls": True,
            "can_attribute": "Repeated contract-level association with typed field choices and deterministic downstream gate difference",
            "cannot_isolate": "instruction wrapper vs tool name vs union schema; no evidence for resulting Arbiter action frequency",
        }
        report["new_probe_source_hashes"] = {name: digest((probe_dir / name).read_bytes())
                                             for name in ("outcomes.jsonl", "transport_raw_io.jsonl")}
        for row in rows(probe_dir / "transport_raw_io.jsonl"):
            if row["sequence"] not in outcomes:
                continue
            outcome = outcomes[row["sequence"]]
            raw = arguments(row)
            schema = row["request"]["tools"][0]["function"]["parameters"]
            errors = [error.message for error in Draft202012Validator(schema).iter_errors(raw)]
            entry = {**outcome, "schema_errors_without_repair": errors,
                     "user_payload_sha256": digest(row["request"]["messages"][-1]["content"].encode("utf-8"))}
            if errors:
                entry["replay_status"] = "not_accepted_raw_schema_invalid_no_filling_no_gate_replay"
            else:
                source = payload(row)
                projection_payload = deepcopy(source)
                for item in projection_payload["messages"]:
                    item["message_id"] = item["current_message"]["id"]
                obs = project_sparse_observation(raw["message_results"][0], projection_payload)
                context = rehydrate(full["N1", 2], obs)
                checks = inspect_gate(obs, context, original)
                entry.update({
                    "replay_status": "raw_schema_valid_lossless_domain_projection",
                    "requested_service": [act.requested_service for act in obs.message_acts],
                    "field_ops": [{"field": op.field, "operation": op.operation, "value": op.value}
                                  for delta in obs.task_deltas for op in delta.field_ops],
                    "gate_OFF": checks["OFF"]["gate_reason"],
                    "gate_N1": checks["N1"]["gate_reason"],
                    "no_action_scope_reason": checks["OFF"]["no_action_scope_reason"],
                    "schemas_OFF_N1_equal": checks["OFF"]["schema_sha256"] == checks["N1"]["schema_sha256"],
                })
            report["new_fixed_input_probe_gate_replay"].append(entry)
    report["action_prompt_identity"] = {
        "all_actual_action_system_prompts_identical": len({row["request"]["messages"][0]["content"] for arm in action for row in action[arm]}) == 1,
        "chars": len(action["N1"][0]["request"]["messages"][0]["content"]),
        "sha256": digest(action["N1"][0]["request"]["messages"][0]["content"].encode("utf-8")),
        "m3_off_action_request_exists": False,
    }
    report["conclusions"] = {
        "proved": [
            "All three Observer user payloads are byte-identical; m2 public authorization history does not enter m3 Observer input. It does enter the N1 m3 Arbiter payload.",
            "m1 raw semantic output matches. Earliest observed semantic divergence is m2 requested_service/task kind of act/delivery_coverage/context relation, with different Observer instruction wrapper and tool contract but same user payload.",
            "m2 OFF Arbiter is called three times and wants an authorization reply; all outputs use ask_clarification+request_authority, rejected by unchanged purpose constraint. OFF apparent silence is failed fallback, not model preference.",
            "m2 N1 scheduling hook bypasses semantic-human-covered gate for typed agent_handoff and exposes request_authorization. It authorizes asking for permission, not executing. Neither arm creates any AgentTask on any turn.",
            "m3 fixed OFF Observation skips with both OFF and N1; fixed N1 Observation routes formation_decision with both OFF and N1, with equal schemas. The new hook is inactive at m3.",
            "m3 OFF declares execution_owner and add constraints, whereas N1 declares accountable_owner and set constraints; the latter creates current_exclusive_changes. These preexisting gate inputs, not m3 new hook, explain deterministic routing difference.",
            "Eight typed-field counterfactuals isolate the gate: execution_owner+constraints:add skips for either none/work_change; accountable_owner or constraints:set routes formation_decision for either service. Changing requested_service between none/work_change alone does not control this m3 gate.",
            "m3 N1 Arbiter explicitly acknowledges later confirmation yet produces suggest_agent_task. This is the original LLM action, not a backend generated replacement. Exact prior authorization request was available to it.",
        ],
        "not_proved": [
            "The original paired sample cannot isolate Observer prompt wrapper vs new tool/schema vs stochastic variation. The supplementary six outputs per contract strengthen contract-level evidence but still do not isolate those bundled request changes.",
            "This offline gate/schema replay cannot predict a fresh Action Arbiter decision under swapped histories or a frozen original Observer prompt.",
            "No attribution of m3 semantic drift to preceding public history is supported, because Observer user payloads are exactly equal.",
            "Neither transport protocol repair alone nor N1 gate alone is proven to cause the m3 extra suggestion; the gate cross-over rules out the latter as the direct deterministic trigger for this fixed observation.",
        ],
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    with patch.object(socket.socket, "connect", side_effect=AssertionError("offline audit prohibits network")), patch.object(socket, "create_connection", side_effect=AssertionError("offline audit prohibits network")):
        main()
