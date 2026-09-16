"""Offline assessment only; acceptance and gate reachability are NOT task scores."""
import argparse
from collections import Counter, defaultdict
from copy import deepcopy
import json
import os
from pathlib import Path
import statistics
from unittest.mock import patch

from narrow_entry_eval import ROOT, digest, read, save
from audit_n123_transport import rows, validate_raw
from evaluate_protocol_compat import envelope
from n123_observer_causal import parser_payload, parsed, regular_schema
from gmagent.intent_v65.semantic_wire_runtime import SemanticWireRuntime
from gmagent.intent_v65.schema_validation import validate_schema_data
from gmagent.oneshot_entry.wire import EntryWire
from gmagent.protocol_compat import normalize_protocol_output
from gmagent.domain_contracts import SemanticObservation
from gmagent.intent_v65.action_arbitration_gate import action_arbitration_reason
from gmagent.intent_v65.action_noop_scope import no_action_scope_reason
from n123_authority_causal import rehydrate


def assess(row):
    status, error, paths = validate_raw(row)
    result = {"raw_status": status, "raw_error": error, "error_paths": paths,
              "compatible_valid": False, "domain_valid": False}
    try:
        raw, schema, _ = envelope(row)
        adapted = normalize_protocol_output(raw, kind="observation")
        result.update(proposal=adapted.data, compatibility=adapted.as_audit())
        validate_schema_data(adapted.data, schema, error_prefix="captured_probe_schema")
        result["compatible_valid"] = True
        payload = parser_payload(row["request"])
        legacy = SemanticWireRuntime("6.9", regular_schema(schema), "", "captured", None, payload, payload)
        if "anyOf" in schema["properties"]["message_results"]["items"]:
            wire = EntryWire.__new__(EntryWire)
            wire.payload, wire.schema, wire.legacy = payload, schema, legacy
            wire.agents = {str(a["id"]): a for a in payload.get("group_directory", [])
                if a.get("actor_type") == "agent" and a.get("id") and a.get("capability_ids")}
            domain = parsed(lambda: wire.parse(adapted.json_text))
        else:
            domain = parsed(lambda: legacy.parse(adapted.json_text))
        result.update(domain=domain, domain_valid=domain.get("accepted", False))
    except (ValueError, KeyError, TypeError) as exc:
        result["error"] = str(exc)[:1500]
    return result


def authority_gates(assessment):
    if not assessment["domain_valid"] or not assessment["domain"].get("observations"):
        return {"status": "invalid_or_native_not_silence"}
    original = read(ROOT / "reports/N123_CAUSAL_AUTHORITY.json")
    source = next(x["context"] for x in original["fixed_observation_gate_schema"]
                  if x["observation_arm"] == "N1" and x["message_number"] == 3)
    obs = SemanticObservation.model_validate(assessment["domain"]["observations"][0])
    context = rehydrate(source, obs)
    gates = {}
    for arm, flag in (("legacy", "legacy"), ("n1", "n1")):
        with patch.dict(os.environ, {"GM_AGENT_ONESHOT_ENTRY_VERSION": flag}):
            gates[arm] = {"reason": action_arbitration_reason(obs, action_payload=context),
                "noop_reason": no_action_scope_reason(obs, context)}
    return {"status": "offline_only_not_fresh_action", **gates}


def summarize(plan_path, output, report):
    plan = read(plan_path)
    assert plan["sha256"] == digest({k: v for k, v in plan.items() if k != "sha256"})
    outcomes = rows(output / "outcomes.jsonl")
    raw = {x["sequence"]: x for x in rows(output / "transport_raw_io.jsonl")}
    network = {x["sequence"]: x for x in rows(output / "network_audit.jsonl")}
    ledger = read(output / "budget.json")
    assert len(outcomes) == len(raw) == ledger["physical_requests"]
    groups, costs, details, latencies = defaultdict(Counter), defaultdict(Counter), [], defaultdict(list)
    os.environ["GM_AGENT_PROTOCOL_COMPAT_ENABLED"] = "1"
    for identity in outcomes:
        exp = next(x for x in plan["experiments"] if x["id"] == identity["experiment"])
        row = raw[identity["sequence"]]
        assert row["request"] == exp["variants"][identity["variant"]]
        result = assess(row)
        if identity["experiment"] == "authority":
            result["gates"] = authority_gates(result)
        entry = {**identity, **result}
        details.append(entry)
        count = groups[identity["experiment"] + ":" + identity["variant"]]
        count["calls"] += 1
        count["raw_valid"] += result["raw_status"] == "valid"
        count["compatible_valid"] += result["compatible_valid"]
        count["domain_valid"] += result["domain_valid"]
        for item in result.get("proposal", {}).get("message_results", []):
            count["native"] += "new_one_shot" in item
            count["deltas"] += len(item.get("task_deltas", []))
            for service in {a.get("requested_service", "missing") for a in item.get("message_acts", [])}:
                count["service:" + service] += 1
            ops = [o for d in item.get("task_deltas", []) for o in d.get("field_ops", [])]
            for field in {o.get("field") for o in ops} & {"execution_owner", "accountable_owner"}:
                count["owner:" + field] += 1
            for op in {o.get("operation", "missing") for o in ops if o.get("field") == "constraints"}:
                count["constraints:" + op] += 1
        if "legacy" in result.get("gates", {}):
            count["legacy_gate:" + (result["gates"]["legacy"]["reason"] or "skip")] += 1
        net = network[identity["sequence"]]
        latencies[identity["variant"]].append(net["duration_ms"])
        for field in ("prompt_tokens", "completion_tokens", "total_tokens", "prompt_cache_hit_tokens"):
            costs[identity["variant"]][field] += net.get("usage", {}).get(field, 0)
    assert sum(v["total_tokens"] for v in costs.values()) == ledger["reported_total_tokens"]
    save(report, {"schema": "prompt-isolation-result.1", "plan_sha256": plan["sha256"],
        "source_output": str(output), "ledger": ledger, "groups": {k: dict(v) for k, v in groups.items()},
        "costs": dict(costs), "http_median_ms": {k: statistics.median(v) for k, v in latencies.items()},
        "details": details, "runtime_effects": 0, "not_a_golden_score": True}, exclusive=True)
    print(json.dumps({"groups": dict(groups), "costs": dict(costs)}, ensure_ascii=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    summarize(args.plan, args.output, args.report)
