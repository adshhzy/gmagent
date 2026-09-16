"""Eight isolated intake calls, keeping every output and never retrying a control."""
import argparse
import asyncio
from copy import deepcopy
import json
import os
from pathlib import Path
import sys

from .budget import DiagnosticCircuit
from .common import ROOT, SOURCE, append, file_hash, focus, read, save, sealed, source_manifest
from .control_plan import prepare, validate
from audit_n123_transport import rows, validate_raw
from evaluate_protocol_compat import envelope
from gmagent.independent_entry.wire import IntakeWire
from gmagent.protocol_compat import normalize_protocol_output
import httpx


def assess(record, case):
    status, error, paths = validate_raw(record)
    assessment = {"raw_status": status, "raw_schema_valid": status == "valid", "raw_error": error,
        "error_paths": paths, "admissible": False, "boundary_pass": False, "actual_business_effects": 0}
    try:
        raw, _, _ = envelope(record)
        compatible = normalize_protocol_output(raw, kind="observation")
        assessment.update(original_output=raw, proposal=deepcopy(compatible.data), compatibility=compatible.as_audit())
        IntakeWire(case["payload"], "i11").parse(compatible.json_text)
        proposal = compatible.data["message_results"][0]
        kind = "new_one_shot" if "new_one_shot" in proposal else "handoff"
        agent = (proposal.get("new_one_shot") or {}).get("agent_ref")
        operation = proposal.get("text_operation")
        assessment.update(admissible=True, actual_kind=kind, actual_agent_ref=agent, actual_operation=operation,
            proposal_unchanged=assessment["proposal"] == compatible.data,
            boundary_pass=(kind == case["expected_kind"] and agent == case["expected_agent_ref"]
                           and operation == case["expected_operation"]),
            retention_review_required=kind == "new_one_shot", handoff_is_downstream_success=False)
    except Exception as exc:
        assessment["validation_error"] = f"{type(exc).__name__}: {exc}"[:1800]
    return assessment


async def run(args):
    plan = validate(args.plan)
    if not args.paid_authorized:
        raise ValueError("paid_authorization_required")
    output = Path(plan["output"])
    if output.exists() and any(output.iterdir()):
        raise ValueError("fresh_controls_output_required_no_same_input_retry")
    output.mkdir(parents=True, exist_ok=True)
    sys.path.insert(0, str(SOURCE / "scripts"))
    from calibration_run import configure
    configure(args.env_file, "V696")
    os.environ["GM_AGENT_PROTOCOL_COMPAT_ENABLED"] = "1"
    focus.MAX_REQUESTS, focus.MAX_TOKENS = 8, 80000
    circuit = DiagnosticCircuit(output / "budget.json", output, run_id="I11_CONTROL_" + plan["sha256"][:12], bundle_sha256=plan["sha256"])
    circuit.deadline_seconds = 60
    save(circuit.ledger, circuit.state, exclusive=True)
    save(output / "plan_ref.json", {"path": str(args.plan.resolve()), "sha256": plan["sha256"]}, exclusive=True)
    complete = False
    try:
        async with httpx.AsyncClient(timeout=55, trust_env=False) as client:
            for repeat in (1, 2):
                cases = plan["cases"] if repeat == 1 else list(reversed(plan["cases"]))
                for case in cases:
                    validate(args.plan)
                    request = client.build_request("POST", plan["endpoint"], json=case["request"],
                        headers={"Authorization": "Bearer " + os.environ["DEEPSEEK_API_KEY"]})
                    identity = {"case_id": case["id"], "repeat": repeat, "variant": "i11"}
                    prior = circuit.state["physical_requests"]
                    try:
                        response = await circuit.send(httpx.AsyncClient.send, client, request)
                    except (Exception, asyncio.CancelledError) as exc:
                        append(output / "outcomes.jsonl", {**identity, "physical_post_attempted": circuit.state["physical_requests"] > prior,
                            "sequence": circuit.state["physical_requests"], "transport_exception": type(exc).__name__})
                        raise
                    record = rows(output / "transport_raw_io.jsonl")[-1]
                    result = {**identity, "sequence": record["sequence"], "http_status": response.status_code, **assess(record, case)}
                    append(output / "outcomes.jsonl", result)
                    print(json.dumps({**identity, "boundary_pass": result["boundary_pass"], "admissible": result["admissible"]}), flush=True)
                    if circuit.state["stop_reason"]:
                        return 20
            complete = True
            return 0
    finally:
        if not complete and not circuit.state["stop_reason"]:
            circuit.stop("controls_interrupted_no_retry")
        save(output / "runtime_after.json", source_manifest(ROOT), exclusive=True)
        details = rows(output / "outcomes.jsonl")
        result = sealed({"schema": "independent-entry-i11-controls-result.1", "plan_sha256": plan["sha256"],
            "complete": complete, "passed": sum(bool(item.get("boundary_pass")) for item in details),
            "expected_attempts": 8, "details": details, "budget": circuit.state,
            "transport": focus.transport_metrics(output),
            "evidence_sha256": {str(path): file_hash(path) for path in sorted(output.iterdir()) if path.is_file()},
            "limits": plan["interpretation"]})
        save(output / "result.json", result, exclusive=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("prepare", "run"))
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--env-file", type=Path, default=Path("D:/dev/MAOS/gmagent/.env"))
    parser.add_argument("--paid-authorized", action="store_true")
    args = parser.parse_args()
    if args.command == "prepare":
        if not args.output:
            parser.error("prepare requires --output")
        print(prepare(args.plan, args.output)["sha256"])
    else:
        raise SystemExit(asyncio.run(run(args)))


if __name__ == "__main__":
    main()
