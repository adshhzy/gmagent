"""Execute the frozen PC-1 recovery-input experiment, never execute tasks."""
import argparse
import asyncio
from copy import deepcopy
import json
import os
from pathlib import Path
import sys
from time import perf_counter

import httpx

import evaluate_protocol_compat as evaluation
import narrow_focus_eval as budget
from narrow_entry_eval import ROOT, SOURCE, read, save, append, source_manifest
from audit_n123_transport import rows, validate_raw
from n123_observer_causal import parser_payload
from gmagent.intent_v65.schema_validation import validate_schema_data
from gmagent.intent_v65.semantic_wire_v69 import parse_sparse_semantic_output
from gmagent.protocol_compat import normalize_protocol_output


def assess(row):
    status, error, paths = validate_raw(row)
    result = {"raw_status": status, "raw_error": error, "error_paths": paths}
    try:
        raw, schema, tool = evaluation.envelope(row)
    except ValueError as exc:
        return {**result, "envelope_error": str(exc), "compatible_schema_valid": False,
                "domain_valid": False}
    kind = "action" if "action" in tool else "observation"
    payload = json.loads(row["request"]["messages"][-1]["content"])
    count = len((payload.get("semantic_observation") or {}).get("task_deltas") or []) if kind == "action" else None
    try:
        adapted = normalize_protocol_output(raw, kind=kind, task_delta_count=count)
        result.update(proposal=adapted.data, compatibility=adapted.as_audit())
        validate_schema_data(adapted.data, schema, error_prefix="probe_captured_schema")
        result["compatible_schema_valid"] = True
        if kind == "observation":
            batch = parse_sparse_semantic_output(adapted.json_text, parser_payload(row["request"]), schema)
            result["domain_valid"] = not batch.invalid_message_results
            result["domain_errors"] = batch.invalid_message_results
            result["observations"] = [v.model_dump(mode="json") for v in batch.message_results]
        else:
            # Do not conflate captured-wire validity with full execution admission.
            result["domain_valid"] = None
            result["execution_admission_tested"] = False
    except ValueError as exc:
        result.setdefault("compatible_schema_valid", False)
        result.update(domain_valid=False, validation_error=str(exc))
    return result


async def run(plan_path, output, env_file):
    plan = read(plan_path)
    assert plan["plan_sha256"] == evaluation.digest({k: v for k, v in plan.items() if k != "plan_sha256"})
    for path, expected in plan["source_hashes"].items():
        assert evaluation.file_hash(Path(path)) == expected
    assert evaluation.file_hash(ROOT / "gmagent/protocol_compat/recovery_context.py") == plan["recovery_helper_sha256"]
    assert evaluation.file_hash(ROOT / "gmagent/intent_v65/semantic_provider_payload_v692.py") == plan["semantic_provider_view_sha256"]
    assert evaluation.file_hash(ROOT / "scripts/evaluate_protocol_compat.py") == plan["prepare_script_sha256"]
    if output.exists():
        raise FileExistsError("fresh_run_directory_required")
    output.mkdir(parents=True)
    provenance = source_manifest(ROOT)
    save(output / "provenance_before.json", provenance, exclusive=True)
    save(output / "experiment.json", {"plan": str(plan_path), "plan_sha256": plan["plan_sha256"],
        "runner_sha256": evaluation.file_hash(Path(__file__)), "downstream_effects": False}, exclusive=True)
    sys.path.insert(0, str(SOURCE / "scripts"))
    from calibration_run import configure
    configure(env_file, "V696")
    os.environ["GM_AGENT_PROTOCOL_COMPAT_ENABLED"] = "1"
    key = os.environ["DEEPSEEK_API_KEY"]
    budget.MAX_REQUESTS, budget.MAX_TOKENS = plan["maximum_physical_posts"], plan["maximum_total_tokens"]
    circuit = budget.FocusBudgetCircuit(output / "budget.json", output,
        run_id="PC1_RECOVERY_20260915", bundle_sha256=plan["plan_sha256"])
    circuit.deadline_seconds = 60
    experiments = {v["id"]: v for v in plan["experiments"]}
    failures = 0
    async with httpx.AsyncClient(timeout=55, trust_env=False) as client:
        for item in plan["execution_order"]:
            assert source_manifest(ROOT) == provenance, "runtime_changed_during_probe"
            body = experiments[item["experiment"]][item["variant"]]
            request = client.build_request("POST", "https://api.deepseek.com/beta/chat/completions",
                json=body, headers={"Authorization": "Bearer " + key})
            started = perf_counter()
            try:
                response = await circuit.send(httpx.AsyncClient.send, client, request)
            except Exception:
                circuit.stop("transport_or_budget_failure_no_retry")
                raise
            elapsed_ms = (perf_counter() - started) * 1000
            record = rows(output / "transport_raw_io.jsonl")[-1]
            assessment = assess(record)
            append(output / "outcomes.jsonl", {**item, "sequence": record["sequence"],
                "http_elapsed_ms": elapsed_ms, **assessment})
            print(json.dumps({**item, "raw_status": assessment["raw_status"],
                "domain_valid": assessment.get("domain_valid")}), flush=True)
            failures = failures + 1 if response.status_code >= 400 else 0
            if response.status_code == 402 or failures >= 2:
                circuit.stop("provider_failed_no_retry")
                break
    assert source_manifest(ROOT) == provenance
    if not circuit.state["stop_reason"]:
        circuit.stop("planned_12_controlled_posts_completed")
    save(output / "provenance_after.json", source_manifest(ROOT), exclusive=True)
    print(json.dumps(circuit.state), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--env-file", type=Path, default=Path("D:/dev/MAOS/gmagent/.env"))
    parser.add_argument("--paid-authorized", action="store_true")
    args = parser.parse_args()
    if not args.paid_authorized:
        parser.error("explicit --paid-authorized required")
    asyncio.run(run(args.plan, args.output, args.env_file))
