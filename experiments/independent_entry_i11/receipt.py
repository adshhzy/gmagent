"""Verify archived attempts before resuming; a model failure is not a pass."""
from datetime import datetime, timezone
from pathlib import Path

from .budget import MODEL_FAILURES
from .common import checked, file_hash, focus, read, save, sealed
from audit_i1_completed_run import message_integrity
from audit_n123_transport import rows


def identity_for(plan, row):
    return {"paired_arm": row["arm"], "case_id": row["case_id"], "plan_sha256": plan["sha256"],
        "candidate_version": plan["arms"][row["arm"]], "inherited_runner_arm": "OFF", "n1_hooks_enabled": False}


def inspect_attempt(plan, row):
    directory = Path(row["output"])
    if read(directory / "paired_identity.json") != identity_for(plan, row):
        raise ValueError("attempt_identity_mismatch")
    bundle, cid = read(plan["bundle"]), row["case_id"]
    inputs = read(directory / "input.json")
    if inputs != {"case": bundle["cases"][cid], "contract": bundle["contracts"][cid], "clock": bundle["clocks"][cid]}:
        raise ValueError("attempt_inputs_not_frozen_case_contract_clock")
    for filename in ("runtime_source_manifest.json", "runtime_source_manifest_after.json"):
        if read(directory / filename) != plan["runtime"]:
            raise ValueError("attempt_runtime_provenance_changed")
    preflight = read(directory / "preflight.json")
    config = preflight["common_configuration"]
    if (config.get("GM_AGENT_INDEPENDENT_ENTRY_VERSION") != plan["arms"][row["arm"]]
            or config.get("GM_AGENT_PROTOCOL_COMPAT_ENABLED") != "1"
            or config.get("GM_AGENT_ONESHOT_ENTRY_VERSION") != "legacy"):
        raise ValueError("actual_attempt_configuration_mismatch")
    paths = focus.artifact_paths(directory)
    if len(paths) != 1:
        raise ValueError("one_terminal_case_artifact_required_no_silent_drop")
    artifact = read(paths[0])
    summary = artifact["summary"]
    job = read(paths[0].parent.parent / "job.json")
    if (summary["case_id"] != cid or summary.get("repeat_index") != 1
            or summary.get("status") not in {"completed", "failed"}
            or job.get("status") not in {"completed", "failed"}
            or job.get("case_results") != [summary]):
        raise ValueError("case_job_identity_or_terminal_summary_mismatch")
    effects = rows(directory / "message_effects.jsonl")
    integrity = message_integrity(bundle["cases"][cid], effects, summary)
    if not (integrity["ids_unique"] and integrity["ids_match_expected_prefix"]
            and integrity["input_payloads_match_expected_prefix"] and integrity["summary_total_matches_planned"]):
        raise ValueError("message_identity_sequence_or_payload_mismatch")
    errors = [item.get("exception_type") for item in effects if item.get("exception_type")]
    if errors:
        # The original manager terminates this fixture at its first raised error.
        if (len(errors) != 1 or errors[0] not in MODEL_FAILURES
                or effects[-1].get("exception_type") != errors[0]
                or summary.get("model_run_valid") is not False or summary["status"] != "failed"
                or summary.get("processed_messages") not in {len(effects), len(effects) - 1}):
            raise ValueError("unclassified_or_unretained_case_failure_requires_review")
    elif not integrity["all_expected_messages_verified"]:
        raise ValueError("unfinished_conversation_requires_review_no_retry")
    network, pending, raw = (rows(directory / filename) for filename in (
        "network_audit.jsonl", "pending_request.jsonl", "transport_raw_io.jsonl"))
    sequences = [item["sequence"] for item in network]
    if (len(sequences) != len(set(sequences)) or sequences != [item["sequence"] for item in pending]
            or sequences != [item["sequence"] for item in raw]
            or sum(item["physical_requests"] for item in effects) != len(network)):
        raise ValueError("transport_evidence_missing_duplicated_or_misordered")
    if any(item.get("exception_type") or item.get("status") != 200 for item in network):
        raise ValueError("transport_failure_cannot_be_resumed_as_model_failure")
    return {"artifact": str(paths[0]), "summary_status": summary["status"],
        "model_run_valid": summary["model_run_valid"], "case_pass": summary["case_pass"],
        "messages": integrity, "planned_messages": len(bundle["cases"][cid]["messages"]),
        "observed_messages": len(effects), "unprocessed_messages": len(bundle["cases"][cid]["messages"]) - len(effects),
        "ingest_exceptions": errors, "physical_posts": len(network),
        "attempt_archived": True, "conversation_complete": integrity["all_expected_messages_verified"]}


def evidence_hashes(directory):
    return {str(path.relative_to(directory)): file_hash(path) for path in sorted(directory.rglob("*"))
            if path.is_file() and path.name != "run_receipt.json"}


def finalize(plan, row, exit_code):
    if exit_code not in (0, 1):
        raise ValueError("non_model_process_failure_requires_review")
    ledger = read(plan["ledger"])
    if ledger.get("stop_reason"):
        raise ValueError("hard_circuit_open_no_success_receipt")
    audit = inspect_attempt(plan, row)
    directory = Path(row["output"])
    receipt = sealed({**identity_for(plan, row), "exit_code": exit_code,
        "finished_at": datetime.now(timezone.utc).isoformat(), "stop_reason": None,
        "audit": audit, "evidence_sha256": evidence_hashes(directory)})
    save(directory / "run_receipt.json", receipt, exclusive=True)
    return receipt


def verify_resume(plan, row):
    directory = Path(row["output"])
    path = directory / "run_receipt.json"
    if not path.exists():
        raise ValueError("incomplete_attempt_requires_review_no_automatic_retry")
    receipt = checked(path)
    if (any(receipt.get(key) != value for key, value in identity_for(plan, row).items())
            or receipt.get("exit_code") not in (0, 1) or receipt.get("stop_reason")
            or receipt.get("evidence_sha256") != evidence_hashes(directory)
            or receipt.get("audit") != inspect_attempt(plan, row)):
        raise ValueError("resume_receipt_or_evidence_mismatch")
    return receipt
