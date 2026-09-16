"""One frozen ordinary collaboration continuation, no task execution or scoring."""
import argparse
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
from unittest.mock import patch

from narrow_entry_eval import ROOT, digest, read, save, source_manifest
from audit_n123_transport import rows
from n123_observer_probe import directory
from n123_authority_causal import rehydrate
from gmagent.domain_contracts import SemanticObservation
from gmagent.intent_v65.action_provider_payload_v691 import compact_action_provider_payload
from gmagent.intent_v65.action_wire_v69 import scoped_sparse_action_schema
from run_protocol_recovery_probe import assess


def prepare(observer_report, plan_path):
    observation = read(observer_report)
    prior = read(ROOT / "reports/N123_CAUSAL_AUTHORITY.json")
    source = next(x["context"] for x in prior["fixed_observation_gate_schema"]
                  if x["observation_arm"] == "N1" and x["message_number"] == 3)
    original_seq = next(x["sequence"] for x in prior["actual_action_schema_checks"]
                       if x["arm"] == "N1" and x["message_number"] == 3)
    original_path = directory("N1", "generated_easy_unauthorized_agent_request") / "transport_raw_io.jsonl"
    template = next(x["request"] for x in rows(original_path) if x["sequence"] == original_seq)
    variants, provenance = {}, {}
    for name in ("old_regular_old", "full_union_new", "appendix"):
        # Earliest accepted observation per arm; no selecting by gate or action.
        picked = next(x for x in observation["details"] if x["experiment"] == "authority"
                      and x["variant"] == name and x["domain_valid"])
        obs = SemanticObservation.model_validate(picked["domain"]["observations"][0])
        payload = rehydrate(source, obs)
        compact = compact_action_provider_payload(payload)
        original_payload = json.loads(template["messages"][-1]["content"])
        # Only Observation and its deterministic context projection may change.
        changing = {"semantic_observation", "collaboration_context"}
        assert {k: v for k, v in compact.items() if k not in changing} == {
            k: v for k, v in original_payload.items() if k not in changing}
        body = deepcopy(template)
        body["messages"][-1]["content"] = json.dumps(compact, ensure_ascii=False)
        with patch.dict(os.environ, {"GM_AGENT_ONESHOT_ENTRY_VERSION": "legacy"}):
            actual_scope = scoped_sparse_action_schema(obs, payload)
        variants[name] = body
        provenance[name] = {"observer_sequence": picked["sequence"], "selection": "first accepted, not selected by action",
            "offline_gates": picked["gates"], "normal_schema_equals_common_schema": actual_scope == body["tools"][0]["function"]["parameters"],
            "forced_common_schema_sha256": digest(body["tools"][0]["function"]["parameters"])}
    order = [{"experiment": "authority_forced_same_arbiter", "variant": v, "repeat": repeat}
             for repeat in (1, 2) for v in (list(variants) if repeat == 1 else list(reversed(variants)))]
    plan = {"schema": "observer-prompt-isolation.1", "phase": "arbiter_continuation", "runtime": source_manifest(ROOT),
        "script_hashes": {str(ROOT / "scripts" / f): hashlib.sha256((ROOT / "scripts" / f).read_bytes()).hexdigest()
            for f in ("run_prompt_isolation.py", "prompt_isolation_actions.py")},
        "source_hashes": {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in (observer_report, original_path)},
        "experiments": [{"id": "authority_forced_same_arbiter", "variants": variants, "provenance": provenance}],
        "execution_order": order, "maximum_posts": 6, "maximum_tokens": 220000,
        "control": "Same old Arbiter system prompt, common original N1 action schema/tool, directory, trusted authority facts, work state, history and prior interventions; only observation and deterministic projection change.",
        "limits": "Forced open-gate diagnostic. Old path normally skips and its scoped schema may differ. This measures conditional model decisions, NOT live pipeline outcomes or proactive F1. No retries, permission mutation or execution.",
        "not_a_conversation_score": True}
    plan["sha256"] = digest(plan)
    save(plan_path, plan, exclusive=True)
    print(json.dumps({"plan": str(plan_path), "posts": 6, "provenance": provenance}, ensure_ascii=False))


def summarize(plan_path, output, report):
    plan = read(plan_path)
    assert plan["sha256"] == digest({k: v for k, v in plan.items() if k != "sha256"})
    records = {x["sequence"]: x for x in rows(output / "transport_raw_io.jsonl")}
    details = []
    for identity in rows(output / "outcomes.jsonl"):
        row = records[identity["sequence"]]
        assert row["request"] == plan["experiments"][0]["variants"][identity["variant"]]
        details.append({**identity, **assess(row)})
    save(report, {"schema": "prompt-isolation-conditional-action.1", "plan_sha256": plan["sha256"],
        "details": details, "ledger": read(output / "budget.json"), "not_live_pipeline_score": True}, exclusive=True)
    print(json.dumps({"details": details}, ensure_ascii=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("prepare", "summarize"))
    parser.add_argument("--observer-report", type=Path)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    if args.command == "prepare":
        prepare(args.observer_report, args.plan)
    else:
        summarize(args.plan, args.output, args.report)
