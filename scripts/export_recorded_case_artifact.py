"""Offline recovery of a case artifact after a Windows long-path write failure.

Only exports a fully observed, successful case from recorded message snapshots.
The failed job and original summary remain unchanged; no inference or rescoring.
"""
from __future__ import annotations

import argparse
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sys

import narrow_entry_eval as support


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def has_human_action(value):
    if isinstance(value, dict):
        return any((key == "human_action" and isinstance(item, dict))
                   or has_human_action(item) for key, item in value.items())
    return isinstance(value, list) and any(has_human_action(item) for item in value)


def export_case(source, output, bundle_path):
    source, output = source.resolve(), output.resolve()
    if output.exists():
        raise FileExistsError("fresh_export_directory_required")
    jobs = list(source.glob("*/job.json"))
    if len(jobs) != 1 or list(source.glob("*/cases/*.json")):
        raise ValueError("need_one_failed_job_and_no_existing_case_artifact")
    job_path = jobs[0]
    files = [job_path, source / "input.json", source / "message_effects.jsonl",
             source / "runtime_source_manifest.json", source / "runtime_source_manifest_after.json",
             source / "network_audit.jsonl", source / "pending_request.jsonl",
             source / "transport_raw_io.jsonl"]
    hashes = {str(path): sha(path) for path in files}
    job, inputs = support.read(job_path), support.read(source / "input.json")
    bundle = support.checked_bundle(bundle_path)
    case, cid = inputs["case"], inputs["case"]["id"]
    if cid not in bundle["case_ids"] or any(inputs[key] != bundle[field][cid]
            for key, field in (("case", "cases"), ("contract", "contracts"), ("clock", "clocks"))):
        raise ValueError("input_bundle_mismatch")
    if job.get("status") != "failed" or not str(job.get("error", "")).startswith("FileNotFoundError:") or ".tmp" not in job["error"]:
        raise ValueError("not_the_expected_artifact_write_failure")
    if job.get("total_runs") != 1 or job.get("completed_runs") != 1 or len(job.get("case_results", [])) != 1:
        raise ValueError("exactly_one_finished_case_summary_required")
    summary = deepcopy(job["case_results"][0])
    messages = case["messages"]
    if (summary["case_id"] != cid or summary.get("status") != "completed"
            or summary.get("error") is not None or summary.get("model_run_valid") is not True
            or summary.get("processed_messages") != len(messages)
            or summary.get("total_messages") != len(messages)):
        raise ValueError("cannot_export_incomplete_or_failed_model_case_as_complete")
    if has_human_action(case) or case.get("runtime_events") or case.get("initial_runtime_state"):
        raise ValueError("unobserved_fixture_mutations_not_supported")
    rows = [json.loads(line) for line in (source / "message_effects.jsonl").read_text("utf-8").splitlines() if line]
    if len(rows) != len(messages) or any(row.get("exception_type") for row in rows):
        raise ValueError("every_message_must_have_a_complete_nonexception_snapshot")
    saved_sources = support.read(source / "runtime_source_manifest.json")
    after_sources = support.read(source / "runtime_source_manifest_after.json")
    current_sources = support.source_manifest(support.ROOT)
    if saved_sources["sha256"] != after_sources["sha256"] or saved_sources["sha256"] != current_sources["sha256"]:
        raise ValueError("runtime_source_drift")
    sys.path.insert(0, str(support.ROOT))
    from gmagent.batch_evaluation import _compact_snapshot
    from gmagent.evaluation_identity import EvaluationIdentityMap
    from gmagent.evaluation_runtime import evaluation_fixture_identifiers
    identity = EvaluationIdentityMap.for_case(cid, messages, opaque_ids=evaluation_fixture_identifiers(case))
    for index, (row, message) in enumerate(zip(rows, messages), start=1):
        expected = identity.runtime_message(message)
        if row["input"] != expected or row["runtime_message_id"] != expected["id"]:
            raise ValueError("recorded_message_order_or_identity_mismatch")
        snapshot_messages = row["snapshot_after_ingest_before_fixture_human_action"]["messages"]
        if [item["id"] for item in snapshot_messages] != [identity.to_runtime[item["id"]] for item in messages[:index]]:
            raise ValueError("actual_snapshot_message_prefix_mismatch")
    original = rows[-1]["snapshot_after_ingest_before_fixture_human_action"]
    snapshot = _compact_snapshot(identity.restore_snapshot(original))
    if identity.runtime_value(snapshot) != _compact_snapshot(original):
        raise ValueError("identity_restore_not_lossless")
    snapshot["evaluation_context"] = {
        "task_formation_policy": (job.get("runtime_policy") or {}).get("task_formation_policy", "assisted"),
        "message_clock": deepcopy(inputs["clock"]),
    }
    actual = {item["id"]: item for key in ("tasks", "candidates", "goal_tracks")
              for item in snapshot.get(key, [])}
    for match in summary.get("sections", {}).get("final_outcome", {}).get("matches", []):
        if match["actual_id"] not in actual:
            raise ValueError("summary_matched_id_missing_from_actual_snapshot")
    tasks = {item["id"]: item for item in snapshot.get("tasks", [])}
    for task in snapshot.get("agent_tasks", []):
        if task.get("source_task_id") not in tasks:
            raise ValueError("agent_task_source_missing")
    artifact = {"summary": summary, "evaluation": None, "human_actions": [], "snapshot": snapshot}
    destination = output / job["id"]
    case_path = destination / "cases" / (summary["run_id"] + ".json")
    case_path.parent.mkdir(parents=True)
    support.save(case_path, artifact, exclusive=True)
    with (destination / "job.json").open("xb") as stream:
        stream.write(job_path.read_bytes())
    if any(sha(Path(path)) != digest for path, digest in hashes.items()):
        raise RuntimeError("source_evidence_changed_during_export")
    support.save(destination / "export_provenance.json", {
        "schema": "recorded-case-offline-export.1", "source_directory": str(source),
        "source_file_sha256": hashes, "fixture_bundle_sha256": bundle["sha256"],
        "runtime_source_sha256": saved_sources["sha256"], "runtime_commit": saved_sources["head"],
        "messages_verified": len(rows), "all_message_exceptions_absent": True,
        "no_fixture_human_actions_or_runtime_events_or_initial_seed": True,
        "identity_roundtrip_exact": True, "summary_sha256": support.digest(summary),
        "exported_snapshot_sha256": support.digest(snapshot), "artifact_sha256": sha(case_path),
        "source_job_sha256": sha(job_path), "exported_job_sha256": sha(destination / "job.json"),
        "original_job_status_preserved": "failed", "summary_status_preserved": summary["status"],
        "original_summary_score_preserved": summary["total_score"],
        "full_evaluation_object": "unavailable_from_job; not reconstructed or rescored",
        "transformation": "Original manager identity.restore_snapshot + _compact_snapshot; original policy and frozen clock context attached",
        "source_artifacts_unchanged": True, "network_logs_copied": False,
        "llm_calls_performed": 0, "scoring_calls_performed": 0,
    }, exclusive=True)
    print(json.dumps({"exported_case": str(case_path), "messages": len(rows),
        "source_job_status": job["status"], "case_model_valid": summary["model_run_valid"],
        "preserved_score": summary["total_score"], "llm_calls_performed": 0}, ensure_ascii=False))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--bundle", type=Path, required=True)
    args = parser.parse_args()
    export_case(args.source, args.output, args.bundle)


if __name__ == "__main__":
    main()
