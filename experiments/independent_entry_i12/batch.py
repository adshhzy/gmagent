"""Genuine micro-batch diagnostic replay; records nested calls and actual state."""
import asyncio
import os
from pathlib import Path
import sys
import time
from unittest.mock import patch

from .profile import ROOT, validate
from experiments.independent_entry_i11.budget import DiagnosticCircuit, MODEL_FAILURES
from experiments.independent_entry_i11.common import SOURCE, checked, focus, read, save, sealed, source_manifest
from experiments.independent_entry_i11.receipt import evidence_hashes, identity_for
from audit_n123_transport import rows


def inputs_for(plan, row):
    matches = [case for case in plan["diagnostic_cases"] if case["id"] == row["case_id"]]
    if len(matches) != 1:
        raise ValueError("unregistered_batch_diagnostic")
    return matches[0]


def inspect(plan, row):
    from gmagent.evaluation_identity import EvaluationIdentityMap
    directory = Path(row["output"])
    case = inputs_for(plan, row)
    if read(directory / "input.json") != case or read(directory / "paired_identity.json") != identity_for(plan, row):
        raise ValueError("batch_identity_or_input_mismatch")
    for filename in ("runtime_source_manifest.json", "runtime_source_manifest_after.json"):
        if read(directory / filename) != plan["runtime"]:
            raise ValueError("batch_runtime_provenance_mismatch")
    policy = read(directory / "preflight.json")["common_configuration"]
    for key, wanted in {"GM_AGENT_LIFECYCLE_CONTRACT_VERSION": plan["lifecycle_versions"][row["arm"]],
        "GM_AGENT_INDEPENDENT_ENTRY_VERSION": "i11", "GM_AGENT_PROTOCOL_COMPAT_ENABLED": "1", "GM_AGENT_ONESHOT_ENTRY_VERSION": "legacy"}.items():
        if policy.get(key) != wanted:
            raise ValueError("batch_configuration_mismatch:" + key)
    result = read(directory / "batch_result.json")
    identity = EvaluationIdentityMap.for_case(case["id"], case["messages"])
    expected = [identity.runtime_message(message) for message in case["messages"]]
    if result["submitted_messages"] != expected or result["entrypoint"] != "ingest_message_batch":
        raise ValueError("batch_message_identity_mismatch")
    network, raw, pending = (rows(directory / filename) for filename in (
        "network_audit.jsonl", "transport_raw_io.jsonl", "pending_request.jsonl"))
    sequences = [item["sequence"] for item in network]
    if (len(sequences) != len(set(sequences)) or sequences != [item["sequence"] for item in raw]
            or sequences != [item["sequence"] for item in pending]
            or len(sequences) != result["physical_requests"]
            or any(item.get("status") != 200 or item.get("exception_type") for item in network)):
        raise ValueError("batch_transport_incomplete_or_failed")
    projected = (result.get("batch_return") or {}).get("items") or []
    ids = [item.get("messageId") for item in projected]
    expected_ids = [message["id"] for message in expected]
    persisted = [item.get("id") for item in result["after"].get("messages", [])]
    complete = ids == expected_ids and persisted == expected_ids and len(set(ids)) == len(ids)
    if result["status"] == "failed":
        if result.get("exception_type") not in MODEL_FAILURES or result["model_run_valid"] is not False:
            raise ValueError("unclassified_batch_failure_requires_review")
    elif result["status"] != "completed" or not complete:
        raise ValueError("batch_completed_status_without_all_messages")
    return {"attempt_archived": True, "conversation_complete": complete,
        "model_run_valid": result["model_run_valid"], "expected_messages": len(expected),
        "projected_message_ids": ids, "persisted_message_ids": persisted,
        "unprocessed_messages": len(expected) - len(set(ids) & set(expected_ids)),
        "physical_requests": len(sequences), "wall_duration_ms": result["wall_duration_ms"],
        "nested_reunderstanding_messages": [item["messageId"] for item in projected
            if (item.get("analysis") or {}).get("superseded_batch_inference")],
        "diagnostic_only_no_frozen_gold_pass_claim": True}


def verify(plan, row):
    directory = Path(row["output"])
    receipt = checked(directory / "run_receipt.json")
    if (any(receipt.get(key) != value for key, value in identity_for(plan, row).items())
            or receipt.get("stop_reason") or receipt.get("exit_code") not in (0, 1)
            or receipt.get("evidence_sha256") != evidence_hashes(directory)
            or receipt.get("audit") != inspect(plan, row)):
        raise ValueError("batch_receipt_or_evidence_mismatch")
    return receipt


async def run_case(args, plan, row):
    if not args.paid_authorized and not args.dry_run:
        raise ValueError("paid_authorization_required")
    validate(args.plan)
    case = inputs_for(plan, row)
    if args.dry_run:
        print({"suite": "batch2", "case_id": case["id"], "messages": len(case["messages"]), "llm_calls": 0})
        return 0
    output, ledger = Path(row["output"]), Path(plan["ledger"])
    if output.exists() and any(output.iterdir()):
        raise ValueError("fresh_batch_output_required_no_rerun")
    output.mkdir(parents=True, exist_ok=True)
    lock = ledger.with_suffix(".worker.lock")
    descriptor = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    try:
        os.write(descriptor, str(os.getpid()).encode())
        sys.path.insert(0, str(SOURCE / "scripts"))
        from calibration_run import configure
        policy = configure(args.env_file, "V696")  # I12 profile_scope records both actual flags.
        os.environ["NO_PROXY"] = "api.deepseek.com"
        from gmagent.engine import GMAgentEngine, active_intent_pipeline_version
        from gmagent.evaluation_identity import EvaluationIdentityMap
        from gmagent.intent_v65.wire_version import semantic_wire_version, action_wire_version
        if (active_intent_pipeline_version(), semantic_wire_version(), action_wire_version()) != ("6.5", "6.9", "6.9"):
            raise ValueError("batch_runtime_wire_mismatch")
        import httpx
        focus.MAX_REQUESTS, focus.MAX_TOKENS = plan["maximum_posts"], plan["maximum_tokens"]
        circuit = DiagnosticCircuit(ledger, output, run_id="I12_BATCH_" + plan["sha256"][:12], bundle_sha256=plan["sha256"])
        if circuit.state.get("stop_reason"):
            raise ValueError("existing_hard_stop_no_reset")
        save(ledger, circuit.state)
        save(output / "input.json", case, exclusive=True)
        save(output / "paired_identity.json", identity_for(plan, row), exclusive=True)
        save(output / "runtime_source_manifest.json", source_manifest(ROOT), exclusive=True)
        save(output / "preflight.json", {"common_configuration": policy,
            "diagnostic": "Real engine batch with synthetic data; no golden reset, external Agent/IM or execution worker."}, exclusive=True)
        engine = GMAgentEngine(group_members=case["group_members"])
        engine.set_model("deepseek:deepseek-v4-flash")
        identity = EvaluationIdentityMap.for_case(case["id"], case["messages"])
        messages = [identity.runtime_message(message) for message in case["messages"]]
        before, original = engine.snapshot(), httpx.AsyncClient.send
        prior_count = circuit.state["physical_requests"]

        async def guarded(client, request, **kwargs):
            return await circuit.send(original, client, request, **kwargs)

        started, returned, error = time.perf_counter(), None, None
        try:
            with patch.object(httpx.AsyncClient, "send", guarded):
                returned = await engine.ingest_message_batch(messages, force_mock=False, batch_id=case["id"])
        except (Exception, asyncio.CancelledError) as exc:
            error = type(exc).__name__
            circuit.stop("ingest_exception_" + error)
        after = engine.snapshot()
        failed_calls = [call for call in after.get("llm_calls", []) if call.get("call_failed") or call.get("callFailed")]
        result = {"entrypoint": "ingest_message_batch", "submitted_messages": messages,
            "status": "failed" if error else "completed", "exception_type": error,
            "model_run_valid": not error and not failed_calls, "batch_return": returned,
            "before": before, "after": after, "physical_requests": circuit.state["physical_requests"] - prior_count,
            "wall_duration_ms": round((time.perf_counter() - started) * 1000, 3),
            "no_per_message_latency_claim": True, "external_execution_or_im_measured": False}
        save(output / "batch_result.json", result, exclusive=True)
        save(output / "runtime_source_manifest_after.json", source_manifest(ROOT), exclusive=True)
        validate(args.plan)
        if circuit.state["stop_reason"]:
            return 20
        audit = inspect(plan, row)
        code = 1 if error else 0
        save(output / "run_receipt.json", sealed({**identity_for(plan, row), "exit_code": code, "stop_reason": None,
            "audit": audit, "evidence_sha256": evidence_hashes(output)}), exclusive=True)
        print({"arm": row["arm"], "case_id": case["id"], **audit}, flush=True)
        return code
    finally:
        os.close(descriptor)
        lock.unlink()
