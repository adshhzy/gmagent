"""Bounded two-stage shadow evaluation. No execution engine or IM integration."""
import argparse
import asyncio
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import httpx
import narrow_focus_eval as budget
from narrow_entry_eval import SOURCE, append, digest, read, save, source_manifest
from audit_n123_transport import rows
from .adapter import wire_sha256
from .fixtures import controls, holdout, file_hash, legacy_wire
from .assessment import assess

HERE = Path(__file__).resolve().parent


def prepare(path):
    stages = {"controls": controls(HERE / "controls_selection.json"), "holdout": holdout(HERE / "holdout.json")}
    for cases in stages.values():
        assert cases and len({c["id"] for c in cases}) == len(cases)
        assert all(len(c["expected"]) == len(c["payload"]["messages"]) for c in cases)
    plan = {"schema": "independent-service-shadow.1", "runtime": source_manifest(ROOT),
        "source_hashes": {str(p): file_hash(p) for p in sorted(HERE.iterdir()) if p.suffix in {".py", ".json"}},
        "test_hash": file_hash(ROOT / "tests/test_service_lane_shadow_v1.py"),
        "stages": stages, "repeats": 2, "maximum_posts": sum(len(c) * 2 for c in stages.values()),
        "maximum_tokens_per_stage": 350000,
        "contract": "Independent service LLM only. Captured legacy requests are retained and real legacy wire rebuilt before/after. No routing, task/AgentTask/outbox writes, replies, retries or production API changes.",
        "failure_policy": "Invalid proposal/ID/permission or critical wrong routing stops paid calls immediately. Any other boundary mismatch finishes controls but blocks holdout; no prompt tuning after freeze. Retention hints require manual review, not keyword scoring.",
        "holdout_provenance": "Independent synthetic author, no prompt access. Only controls may be inspected for implementation. Holdout never becomes a tuning set within this round.",
        "limits": "Frozen snapshots and within-batch proposal references only, not continuous real committed state or live IM. No claim of historical F1 recovery, zero latency or production authorization correctness."}
    plan["sha256"] = digest(plan)
    save(path, plan, exclusive=True)
    print(json.dumps({"plan": str(path), "sha256": plan["sha256"], "stages": {k: len(v) for k, v in stages.items()}, "maximum_posts": plan["maximum_posts"]}))


async def run(args):
    plan = read(args.plan)
    assert plan["sha256"] == digest({k: v for k, v in plan.items() if k != "sha256"})
    assert all(file_hash(Path(p)) == h for p, h in plan["source_hashes"].items())
    assert file_hash(ROOT / "tests/test_service_lane_shadow_v1.py") == plan["test_hash"]
    assert source_manifest(ROOT) == plan["runtime"]
    if args.stage == "holdout":
        if not args.control_result or not args.controls_reviewed:
            raise ValueError("holdout_requires_completed_controls_and_manual_review")
        result = read(args.control_result)
        expected = {(c["id"], r) for c in plan["stages"]["controls"] for r in range(1, plan["repeats"] + 1)}
        seen = [(r["case_id"], r["repeat"]) for r in result.get("details", [])]
        if (result.get("sha256") != digest({k: v for k, v in result.items() if k != "sha256"})
                or result.get("stage") != "controls" or not result.get("complete")
                or set(seen) != expected or len(seen) != len(expected)
                or result["plan_sha256"] != plan["sha256"] or not result["eligible_for_next_stage"]):
            raise ValueError("control_negative_blocks_expansion")
        assert all(file_hash(Path(p)) == h for p, h in result["evidence_hashes"].items())
    if args.output.exists():
        raise FileExistsError("fresh_stage_output_required")
    args.output.mkdir(parents=True)
    sys.path.insert(0, str(SOURCE / "scripts"))
    from calibration_run import configure
    configure(args.env_file, "V696")
    os.environ["GM_AGENT_PROTOCOL_COMPAT_ENABLED"] = "1"
    cases = plan["stages"][args.stage]
    budget.MAX_REQUESTS, budget.MAX_TOKENS = len(cases) * plan["repeats"], plan["maximum_tokens_per_stage"]
    circuit = budget.FocusBudgetCircuit(args.output / "budget.json", args.output,
        run_id="SERVICE_SHADOW_20260916_" + args.stage, bundle_sha256=plan["sha256"])
    circuit.deadline_seconds = 60
    completed = False
    try:
        async with httpx.AsyncClient(timeout=55, trust_env=False) as client:
            for repeat in range(1, plan["repeats"] + 1):
                for case in cases:
                    assert source_manifest(ROOT) == plan["runtime"], "runtime_changed"
                    if "legacy_source_request" in case:
                        assert legacy_wire(case["legacy_source_request"]) == case["legacy_builder_contract"]
                        assert wire_sha256(case["legacy_source_request"]) == case["legacy_source_wire_sha256"]
                    request = client.build_request("POST", "https://api.deepseek.com/beta/chat/completions",
                        json=case["request"], headers={"Authorization": "Bearer " + os.environ["DEEPSEEK_API_KEY"]})
                    prior_count = circuit.state["physical_requests"]
                    try:
                        response = await circuit.send(httpx.AsyncClient.send, client, request)
                    except (Exception, asyncio.CancelledError) as exc:
                        if circuit.state["physical_requests"] > prior_count:
                            identity = {"case_id": case["id"], "repeat": repeat,
                                "sequence": circuit.state["physical_requests"], "http_status": None,
                                "transport_exception": type(exc).__name__}
                            append(args.output / "outcomes.jsonl", identity)
                            append(args.output / "assessments.jsonl", {**identity, "raw_valid": False,
                                "admissible": False, "boundary_pass": False, "critical": True})
                        raise
                    record = rows(args.output / "transport_raw_io.jsonl")[-1]
                    identity = {"case_id": case["id"], "repeat": repeat, "sequence": record["sequence"], "http_status": response.status_code}
                    append(args.output / "outcomes.jsonl", identity)
                    try:
                        assessment = assess(record, case)
                    except Exception as exc:
                        append(args.output / "assessments.jsonl", {**identity, "assessment_exception": type(exc).__name__, "critical": True})
                        circuit.stop("shadow_assessment_failure_no_retry")
                        raise
                    append(args.output / "assessments.jsonl", {**identity, **assessment})
                    print(json.dumps({**identity, "boundary_pass": assessment["boundary_pass"], "critical": assessment["critical"]}), flush=True)
                    if response.status_code >= 400 or assessment["critical"]:
                        circuit.stop("service_shadow_critical_proposal_or_routing_error")
                        return
            completed = True
    finally:
        if not circuit.state["stop_reason"]:
            circuit.stop("all_planned_shadow_posts_completed" if completed else "shadow_interrupted_no_retry")
        save(args.output / "provenance_after.json", source_manifest(ROOT), exclusive=True)
        print(json.dumps(circuit.state), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("prepare", "run"))
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--stage", choices=("controls", "holdout"))
    parser.add_argument("--output", type=Path)
    parser.add_argument("--control-result", type=Path)
    parser.add_argument("--controls-reviewed", action="store_true")
    parser.add_argument("--env-file", type=Path, default=Path("D:/dev/MAOS/gmagent/.env"))
    parser.add_argument("--paid-authorized", action="store_true")
    args = parser.parse_args()
    if args.command == "prepare":
        prepare(args.plan)
    elif not args.paid_authorized or not args.stage or not args.output:
        parser.error("run requires --paid-authorized, --stage and fresh --output")
    else:
        asyncio.run(run(args))
