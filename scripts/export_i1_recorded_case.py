"""Offline I1 evidence export after Windows long-path artifact-write failure.

Unlike the historical success-only helper, this explicitly preserves recorded
model-invalid summaries. It never changes validity, retries a model, recomputes
actions, applies gold state, or changes the failed job to completed.
"""
import argparse
from copy import deepcopy
import json
from pathlib import Path
import sys

import narrow_entry_eval as support
from export_recorded_case_artifact import sha


def export_case(source, output, bundle_path):
    source, output = source.resolve(), output.resolve()
    if output.exists():
        raise FileExistsError("fresh_export_directory_required")
    jobs = list(source.glob("*/job.json"))
    if len(jobs) != 1 or list(source.glob("*/cases/*.json")):
        raise ValueError("exactly_one_job_missing_case_artifact_required")
    job_path = jobs[0]
    files = [job_path, source / "input.json", source / "message_effects.jsonl",
        source / "runtime_source_manifest.json", source / "runtime_source_manifest_after.json",
        source / "network_audit.jsonl", source / "pending_request.jsonl", source / "transport_raw_io.jsonl"]
    hashes = {str(path): sha(path) for path in files}
    job, inputs = support.read(job_path), support.read(source / "input.json")
    bundle = support.checked_bundle(bundle_path)
    case, cid = inputs["case"], inputs["case"]["id"]
    if cid not in bundle["case_ids"] or any(inputs[key] != bundle[field][cid]
            for key, field in (("case", "cases"), ("contract", "contracts"), ("clock", "clocks"))):
        raise ValueError("frozen_bundle_mismatch")
    if job.get("status") != "failed" or not str(job.get("error", "")).startswith("FileNotFoundError:") or ".tmp" not in job["error"]:
        raise ValueError("only_recorded_case_artifact_write_failure_supported")
    if job.get("total_runs") != 1 or job.get("completed_runs") != 1 or len(job.get("case_results", [])) != 1:
        raise ValueError("exactly_one_finished_summary_required")
    summary = deepcopy(job["case_results"][0])
    messages = case["messages"]
    if (summary["case_id"] != cid or summary.get("status") != "completed"
            or summary.get("error") is not None or type(summary.get("model_run_valid")) is not bool
            or summary.get("processed_messages") != len(messages) or summary.get("total_messages") != len(messages)):
        raise ValueError("requires_complete_recorded_conversation_preserve_model_validity_separately")
    if case.get("runtime_events") or case.get("initial_runtime_state"):
        raise ValueError("unobserved_runtime_mutations_not_supported")
    effects = [json.loads(line) for line in (source / "message_effects.jsonl").read_text("utf-8").splitlines() if line]
    if len(effects) != len(messages) or any(row.get("exception_type") for row in effects):
        raise ValueError("requires_all_recorded_message_snapshots_without_ingest_exception")
    before, after = (support.read(source / name) for name in (
        "runtime_source_manifest.json", "runtime_source_manifest_after.json"))
    if before["sha256"] != after["sha256"] or before["sha256"] != support.source_manifest(support.ROOT)["sha256"]:
        raise ValueError("runtime_source_drift")
    sys.path.insert(0, str(support.ROOT))
    from gmagent.batch_evaluation import _compact_snapshot, _apply_golden_human_action
    from gmagent.evaluation_identity import EvaluationIdentityMap
    from gmagent.evaluation_runtime import evaluation_fixture_identifiers
    identity = EvaluationIdentityMap.for_case(cid, messages, opaque_ids=evaluation_fixture_identifiers(case))
    fixture_noops = []
    for index, (effect, message) in enumerate(zip(effects, messages), 1):
        expected = identity.runtime_message(message)
        if effect["input"] != expected or effect["runtime_message_id"] != expected["id"]:
            raise ValueError("recorded_order_or_identity_mismatch")
        actual_prefix = effect["snapshot_after_ingest_before_fixture_human_action"]["messages"]
        if [item["id"] for item in actual_prefix] != [identity.to_runtime[item["id"]] for item in messages[:index]]:
            raise ValueError("snapshot_prefix_mismatch")
        # The final fixture confirmation is harmless only if the recorded
        # snapshot already has that formal Task. Never apply an unobserved
        # golden mutation to make a reconstruction look complete.
        class ReadOnlySnapshot:
            def snapshot(self):
                return deepcopy(effect["snapshot_after_ingest_before_fixture_human_action"])

            def confirm_candidate(self, *args, **kwargs):
                raise ValueError("unobserved_fixture_confirmation_cannot_reconstruct")

            def reject_candidate(self, *args, **kwargs):
                raise ValueError("unobserved_fixture_rejection_cannot_reconstruct")

        action = _apply_golden_human_action(ReadOnlySnapshot(), case, message["id"])
        if action is not None:
            if action.get("applied") is not False:
                raise ValueError("fixture_not_provably_noop")
            fixture_noops.append(action)
    original = effects[-1]["snapshot_after_ingest_before_fixture_human_action"]
    snapshot = _compact_snapshot(identity.restore_snapshot(original))
    if identity.runtime_value(snapshot) != _compact_snapshot(original):
        raise ValueError("identity_restore_not_lossless")
    snapshot["evaluation_context"] = {
        "task_formation_policy": (job.get("runtime_policy") or {}).get("task_formation_policy", "assisted"),
        "message_clock": deepcopy(inputs["clock"])}
    destination = output / job["id"]
    case_path = destination / "cases" / (summary["run_id"] + ".json")
    support.save(case_path, {"summary": summary, "evaluation": None,
        "human_actions": fixture_noops, "snapshot": snapshot}, exclusive=True)
    with (destination / "job.json").open("xb") as stream:
        stream.write(job_path.read_bytes())
    if any(sha(Path(path)) != expected for path, expected in hashes.items()):
        raise RuntimeError("source_changed_during_export")
    if support.read(case_path)["summary"] != job["case_results"][0]:
        raise RuntimeError("summary_changed_during_export")
    support.save(destination / "export_provenance.json", {
        "schema": "i1-recorded-case-export.1", "source_directory": str(source),
        "source_file_sha256": hashes, "bundle_sha256": bundle["sha256"],
        "runtime_source_sha256": before["sha256"], "runtime_commit": before["head"],
        "script_sha256": sha(Path(__file__)), "identity_roundtrip_exact": True,
        "source_job_status_preserved": job["status"], "source_job_error_preserved": job["error"],
        "summary_status_preserved": summary["status"], "model_run_valid_preserved": summary["model_run_valid"],
        "summary_verbatim_sha256": support.digest(summary), "original_score_preserved": summary["total_score"],
        "source_job_sha256": sha(job_path), "exported_job_sha256": sha(destination / "job.json"),
        "artifact_sha256": sha(case_path), "messages_verified": len(effects),
        "source_artifacts_unchanged": True, "network_logs_copied": False,
        "fixture_noops_verified_from_actual_snapshot": fixture_noops,
        "fixture_noop_method": "Original helper called on immutable snapshot; any confirmation/rejection mutation raises. This is a deterministic audit, not an original captured human-actions array.",
        "actual_snapshot_only": True, "llm_calls_performed": 0, "scoring_calls_performed": 0,
        "limits": "Derived archival artifact, not an originally exported file; original model-invalid result remains invalid. Full evaluation object unavailable; existing offline scorer can recompute from observed snapshot. No deployment/execution success claim."}, exclusive=True)
    print(json.dumps({"artifact": str(case_path), "model_run_valid": summary["model_run_valid"],
        "original_score": summary["total_score"], "messages": len(effects), "llm_calls": 0}, ensure_ascii=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--bundle", type=Path, required=True)
    args = parser.parse_args()
    export_case(args.source, args.output, args.bundle)
