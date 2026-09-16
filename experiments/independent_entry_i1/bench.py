"""Preregister and run at most 24 independent I1 intake calls, without effects."""
import argparse
import asyncio
from copy import deepcopy
from datetime import datetime, timezone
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
from gmagent.independent_entry.provider import OUTPUT_NAME, TOOL_DESCRIPTION, MAX_OUTPUT_TOKENS
from gmagent.independent_entry.wire import IntakeWire
from gmagent.prompt_cache import serialize_prompt_payload
from .fixtures import controls, file_hash
from .assessment import assess

HERE = Path(__file__).resolve().parent
ENDPOINT = "https://api.deepseek.com/beta/chat/completions"
_BUDGET_STOP = budget.legacy.BudgetCircuit.stop


def request_for(payload, version):
    wire = IntakeWire(payload, version)
    return {"model": "deepseek-v4-flash", "messages": [
        {"role": "system", "content": wire.instructions},
        {"role": "user", "content": serialize_prompt_payload(wire.payload)}],
        "max_tokens": MAX_OUTPUT_TOKENS,
        "tools": [{"type": "function", "function": {"name": "emit_" + OUTPUT_NAME,
            "description": TOOL_DESCRIPTION, "parameters": wire.schema, "strict": True}}],
        "tool_choice": {"type": "function", "function": {"name": "emit_" + OUTPUT_NAME}},
        "temperature": 0.0, "thinking": {"type": "disabled"}}


def prepare(path):
    cases = controls()
    for case in cases:
        case["requests"] = {version: request_for(case["payload"], version) for version in ("i1a", "i1b")}
        left, right = (deepcopy(case["requests"][version]) for version in ("i1a", "i1b"))
        left["messages"][0]["content"] = right["messages"][0]["content"]
        if left != right:
            raise ValueError("ab_changed_fields_beyond_system_prompt")
        case["request_hashes"] = {version: digest(body) for version, body in case["requests"].items()}
        case["prompt_hashes"] = {version: digest(body["messages"][0]["content"])
                                for version, body in case["requests"].items()}
        case["schema_sha256"] = digest(left["tools"][0]["function"]["parameters"])
    scripts = [ROOT / "scripts" / name for name in (
        "narrow_focus_eval.py", "narrow_entry_eval.py", "n123_observer_probe.py",
        "audit_n123_transport.py", "evaluate_protocol_compat.py")]
    scripts += [SOURCE / "scripts" / name for name in ("calibration_run.py", "o1_eval.py")]
    files = sorted(HERE.glob("*.py")) + scripts + [ROOT / "tests/test_independent_entry_i1_eval.py"]
    plan = {"schema": "independent-entry-i1-controls.1", "created_at": datetime.now(timezone.utc).isoformat(),
        "runtime": source_manifest(ROOT), "source_hashes": {str(path): file_hash(path) for path in files},
        "cases": cases, "repeats": 2, "maximum_posts": 24, "maximum_tokens": 100000,
        "endpoint": ENDPOINT, "candidate": "i1b", "baseline": "i1a",
        "pc1": True, "paid_calls_in_prepare": 0, "actual_business_effects": 0,
        "order": "Two repeats; each case A/B then B/A, fixed six-case order. No selection of best repeat.",
        "stop_policy": "Protocol/provider/budget/source drift stops both arms. Any i1b boundary mismatch stops expansion; human hijack, unauthorized or duplicate proposal stops immediately. Known i1a semantic negatives are retained and comparison continues. Never turn rejection into handoff success.",
        "input_contract": "All captured provider business fields retained, plus listed protocol mirrors. Two controlled recipient text substitutions only. Captured provider view is NOT the complete internal runtime payload; empty/internal context-limit fields were not recorded and are not invented.",
        "contract_difference": "Existing-task followup must hand off under narrow I1, unlike old shadow lifecycle proposal. A handoff is NOT proof of downstream Arbiter response or state update.",
        "limits": "Six diagnostic inputs, two replicates each; no conversation F1, Agent execution, task persistence, IM delivery, generalization or zero-latency claim. Positive result requires manual instruction-retention review before paired expansion."}
    plan["sha256"] = digest(plan)
    save(path, plan, exclusive=True)
    return plan


def validate_plan(path):
    plan = read(path)
    if plan["sha256"] != digest({k: v for k, v in plan.items() if k != "sha256"}):
        raise ValueError("plan_hash_mismatch")
    if plan["maximum_posts"] != 24 or plan["maximum_tokens"] != 100000:
        raise ValueError("unapproved_controls_budget")
    if len(plan["cases"]) != 6 or plan["repeats"] != 2:
        raise ValueError("controls_denominator_mismatch")
    for path, sha in plan["source_hashes"].items():
        if file_hash(Path(path)) != sha:
            raise ValueError("frozen_harness_changed:" + path)
    if source_manifest(ROOT) != plan["runtime"]:
        raise ValueError("frozen_runtime_changed")
    for case in plan["cases"]:
        if digest(case["payload"]) != case["payload_sha256"]:
            raise ValueError("fixture_changed")
        for version, request in case["requests"].items():
            if request_for(case["payload"], version) != request or digest(request) != case["request_hashes"][version]:
                raise ValueError("provider_request_changed")
    return plan


class StrictCircuit(budget.FocusBudgetCircuit):
    def stop(self, reason):
        # Unlike historical focus testing, protocol failure cannot continue.
        if not self.state.get("stop_reason"):
            _BUDGET_STOP(self, reason)


def stop_reason(assessment, variant, status):
    if status >= 400:
        return "provider_http_error"
    if assessment["fatal"]:
        return "protocol_or_validation_failure"
    if variant == "i1b" and assessment["critical"]:
        return "candidate_critical_boundary:" + assessment.get("critical_reason", "unknown")
    return None


async def run(args):
    plan = validate_plan(args.plan)
    if plan["runtime"]["status"]:
        raise ValueError("commit_runtime_before_paid_run")
    if args.output.exists():
        raise FileExistsError("fresh_output_required")
    args.output.mkdir(parents=True)
    sys.path.insert(0, str(SOURCE / "scripts"))
    from calibration_run import configure
    configure(args.env_file, "V696")
    os.environ["GM_AGENT_PROTOCOL_COMPAT_ENABLED"] = "1"
    budget.MAX_REQUESTS, budget.MAX_TOKENS = plan["maximum_posts"], plan["maximum_tokens"]
    circuit = StrictCircuit(args.output / "budget.json", args.output,
        run_id="INDEPENDENT_ENTRY_I1_" + plan["sha256"][:12], bundle_sha256=plan["sha256"])
    circuit.deadline_seconds = 60
    save(args.output / "plan_ref.json", {"path": str(args.plan.resolve()), "sha256": plan["sha256"]}, exclusive=True)
    complete = False
    try:
        async with httpx.AsyncClient(timeout=55, trust_env=False) as client:
            for repeat in range(1, plan["repeats"] + 1):
                for case in plan["cases"]:
                    for variant in (("i1a", "i1b") if repeat == 1 else ("i1b", "i1a")):
                        validate_plan(args.plan)
                        request = client.build_request("POST", ENDPOINT, json=case["requests"][variant],
                            headers={"Authorization": "Bearer " + os.environ["DEEPSEEK_API_KEY"]})
                        prior = circuit.state["physical_requests"]
                        identity = {"case_id": case["id"], "repeat": repeat, "variant": variant}
                        try:
                            response = await circuit.send(httpx.AsyncClient.send, client, request)
                        except (Exception, asyncio.CancelledError) as exc:
                            if circuit.state["physical_requests"] > prior:
                                append(args.output / "outcomes.jsonl", {**identity,
                                    "sequence": circuit.state["physical_requests"], "http_status": None,
                                    "transport_exception": type(exc).__name__})
                            raise
                        record = rows(args.output / "transport_raw_io.jsonl")[-1]
                        identity.update(sequence=record["sequence"], http_status=response.status_code)
                        append(args.output / "outcomes.jsonl", identity)
                        assessment = assess(record, case, variant)
                        append(args.output / "assessments.jsonl", {**identity, **assessment})
                        print(json.dumps({**identity, "boundary_pass": assessment["boundary_pass"],
                                          "critical": assessment["critical"], "fatal": assessment["fatal"]}), flush=True)
                        if reason := stop_reason(assessment, variant, response.status_code):
                            circuit.stop(reason)
                            return
            complete = True
    finally:
        circuit.stop("all_24_completed" if complete else "controls_interrupted_no_retry")
        save(args.output / "provenance_after.json", source_manifest(ROOT), exclusive=True)
        from .summary import summarize
        result = summarize(plan, args.output)
        save(args.output / "result.json", result, exclusive=True)
        print(json.dumps({"complete": result["complete"], "candidate_passed": result["candidate_passed"],
                          "budget": circuit.state}), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("prepare", "run"))
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--env-file", type=Path, default=Path("D:/dev/MAOS/gmagent/.env"))
    parser.add_argument("--paid-authorized", action="store_true")
    args = parser.parse_args()
    if args.command == "prepare":
        plan = prepare(args.plan)
        print(json.dumps({"plan": str(args.plan), "sha256": plan["sha256"], "maximum_posts": 24}))
    elif not args.output or not args.paid_authorized:
        parser.error("run requires --paid-authorized and fresh --output")
    else:
        asyncio.run(run(args))


if __name__ == "__main__":
    main()
