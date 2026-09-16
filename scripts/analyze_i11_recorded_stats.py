"""Offline I1.1 stage/first-output statistics; never rewrites decisions or scores."""
import argparse
from collections import Counter, defaultdict
from pathlib import Path
import json
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from audit_i1_completed_run import FORMAL_TEXT_TURNS, text_effect
from audit_n123_transport import rows, validate_raw
from narrow_entry_eval import digest, percentile, read, save
from narrow_focus_eval import transport_metrics
from experiments.independent_entry_i11.common import ROOT, checked, file_hash
from experiments.independent_entry_i11.plan import validate
from experiments.independent_entry_i11.receipt import verify_resume


def phase(record):
    name = record["request"]["tool_choice"]["function"]["name"]
    if "independent_entry" in name:
        return "independent_intake"
    if "semantic_observation" in name:
        return "legacy_observer"
    if "action_revision" in name:
        return "action_revision"
    if "action_arbiter" in name:
        return "action_arbiter"
    return "unknown"


def request_recovery(record):
    payload = json.loads(record["request"]["messages"][-1]["content"])
    feedback = payload.get("structured_retry_feedback") or {}
    if phase(record) == "action_revision":
        return "action_plan_revision", {"payload_keys": sorted(payload)}
    if feedback.get("category") == "message_schema_validation":
        return "observer_per_message_contract_redecision", {
            "category": feedback.get("category"), "error_code": feedback.get("error_code"),
            "validation_error": feedback.get("validation_error")}
    if feedback.get("failure_category") == "protocol_or_schema_invalid":
        return "provider_protocol_schema_repair", {
            "failure_category": feedback.get("failure_category"), "validation_error": feedback.get("validation_error")}
    if feedback:
        return "other_explicit_recovery_feedback", {"feedback_keys": sorted(feedback)}
    return None, {}


def aggregate_records(records):
    usage = [record["network"].get("usage") or {} for record in records]
    raw = Counter(record["raw_status"] for record in records)
    return {"physical_posts": len(records), "raw_schema_valid": raw["valid"], "raw_status": dict(raw),
        "input_tokens": sum(item.get("prompt_tokens", 0) for item in usage),
        "output_tokens": sum(item.get("completion_tokens", 0) for item in usage),
        "reported_total_tokens": sum(item.get("total_tokens", 0) for item in usage),
        "cache_read_tokens": sum(item.get("prompt_cache_hit_tokens", 0) for item in usage),
        "unknown_usage_posts": sum(not item for item in usage),
        "latency_ms": {"p50": percentile([item["network"]["duration_ms"] for item in records], .5),
                       "p90": percentile([item["network"]["duration_ms"] for item in records], .9)}}


def archived_plan(path):
    """Trust frozen artifact identity, not today's checkout, for offline replay."""
    plan = checked(path)
    bundle = checked(Path(plan["bundle"]))
    if bundle["sha256"] != plan["bundle_sha256"] or bundle["case_ids"] != plan["case_ids"]:
        raise ValueError("archived_bundle_identity_changed")
    runtime = plan["runtime"]
    if runtime["status"] or digest(runtime["files"]) != runtime["sha256"]:
        raise ValueError("archived_runtime_manifest_inconsistent")
    pairs = [(item["arm"], item["case_id"]) for item in plan["schedule"]]
    expected = {(arm, cid) for arm in plan["arms"] for cid in bundle["case_ids"]}
    if len(pairs) != 38 or set(pairs) != expected or len(expected) != 38:
        raise ValueError("archived_schedule_must_cover38_unique_attempts")
    # audit_arm still verifies every receipt, recorded source manifest, input,
    # ordered message identity, job/case artifact and recorded evidence hash.
    # No current HEAD or live runtime file equivalence is claimed in this mode.
    return plan


def audit_arm(plan, arm):
    groups, stages, recoveries = defaultdict(list), defaultdict(list), []
    primary_text, completion = [], []
    all_sequences = []
    for row in plan["schedule"]:
        if row["arm"] != arm:
            continue
        receipt = verify_resume(plan, row)
        directory = Path(row["output"])
        effects = rows(directory / "message_effects.jsonl")
        network = {record["sequence"]: record for record in rows(directory / "network_audit.jsonl")}
        records = {record["sequence"]: record for record in rows(directory / "transport_raw_io.jsonl")}
        all_sequences.extend(records)
        completion.append({"case_id": row["case_id"], **receipt["audit"]})
        for effect in effects:
            per_stage = defaultdict(list)
            for sequence in range(effect["first_request_sequence"], effect["last_request_sequence"] + 1):
                record = records[sequence]
                stage = phase(record)
                raw_status, error, paths = validate_raw(record)
                item = {"sequence": sequence, "case_id": row["case_id"], "message_id": effect["runtime_message_id"],
                    "network": network[sequence], "raw_status": raw_status}
                kind, evidence = request_recovery(record)
                if not kind and per_stage[stage]:
                    kind = "additional_same_stage_unknown_reason"
                if kind:
                    recoveries.append({"kind": kind, "stage": stage, "evidence": evidence, **item})
                stages[stage].append(item)
                per_stage[stage].append(item)
            for stage, values in per_stage.items():
                groups[stage].append(values)
        cid = row["case_id"]
        if cid in FORMAL_TEXT_TURNS:
            turn = FORMAL_TEXT_TURNS[cid]
            observed = len(effects) > turn
            business = text_effect(cid, effects)
            item = {"case_id": cid, "turn_index": turn, "observed": observed, "business_effect": business}
            if observed:
                effect = effects[turn]
                selected = [records[seq] for seq in range(effect["first_request_sequence"], effect["last_request_sequence"] + 1)]
                intake = [network[record["sequence"]]["duration_ms"] for record in selected if phase(record) == "independent_intake"]
                visible = bool(business["visible_reply_present"])
                item.update(message_processing_ms=effect["wall_duration_ms"], intake_post_ms=intake,
                    visible_at_ingest_completion_ms=effect["wall_duration_ms"] if visible else None,
                    first_visible_reply_timestamp_not_directly_instrumented=True,
                    actual_im_delivery_and_agent_execution_measured=False)
            primary_text.append(item)
    if len(all_sequences) != len(set(all_sequences)):
        raise ValueError("duplicate_physical_sequence")
    summary = {}
    for stage, batches in groups.items():
        first_valid = sum(values[0]["raw_status"] == "valid" for values in batches)
        summary[stage] = {**aggregate_records(stages[stage]), "observed_message_stage_groups": len(batches),
            "first_raw_schema_valid_groups": first_valid, "first_raw_schema_valid_ratio": first_valid / len(batches),
            "additional_posts_beyond_first_per_message_stage": sum(len(values) - 1 for values in batches)}
    by_kind = {kind: aggregate_records([item for item in recoveries if item["kind"] == kind])
               for kind in sorted({item["kind"] for item in recoveries})}
    completed = sum(item["conversation_complete"] for item in completion)
    first_values = [item["visible_at_ingest_completion_ms"] for item in primary_text
                    if item.get("visible_at_ingest_completion_ms") is not None]
    return {"cases": len(completion), "fully_processed_conversations": completed,
        "conversation_complete_ratio": completed / len(completion),
        "observed_messages": sum(item["observed_messages"] for item in completion),
        "unprocessed_messages": sum(item["unprocessed_messages"] for item in completion),
        "case_completion": completion, "transport": transport_metrics(Path(plan["output"]) / arm),
        "stages": summary, "classified_recovery_costs": by_kind,
        "recovery_details": [{key: value for key, value in item.items() if key != "network"} for item in recoveries],
        "four_initial_text_task_turns": primary_text,
        "observed_first_reply_completion_ms": {"count": len(first_values),
            "p50": percentile(first_values, .5), "p90": percentile(first_values, .9)},
        "cash_cost": {"measured": False, "reason": "No isolated provider invoice; exact RMB cost per arm is unavailable. Reported token/cache counts are actual telemetry, not a price estimate."}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--archived-only", action="store_true",
        help="Verify archived plan/bundle/receipts/artifacts, without requiring today's runtime HEAD.")
    args = parser.parse_args()
    plan = archived_plan(args.plan) if args.archived_only else validate(args.plan)
    runs = {arm: audit_arm(plan, arm) for arm in plan["arms"]}
    ledger = read(plan["ledger"])
    measured_posts = sum(run["transport"]["physical_requests"] for run in runs.values())
    measured_tokens = sum(run["transport"]["reported_total_tokens"] for run in runs.values())
    if measured_posts != ledger["physical_requests"] or measured_tokens != ledger["reported_total_tokens"]:
        raise ValueError("ledger_and_recorded_telemetry_disagree")
    old_path = ROOT / "reports/INDEPENDENT_ENTRY_I1_COMPLETION19_RESULT_20260916.json"
    old = read(old_path)
    if old["fixture_bundle_sha256"] != plan["bundle_sha256"]:
        raise ValueError("prior_I1_report_has_different_frozen_contracts")
    result = {"schema": "independent-entry-i11-recorded-stats.1", "plan_sha256": plan["sha256"],
        "analysis_mode": "archived_evidence_only" if args.archived_only else "live_frozen_runtime_and_archived_evidence",
        "analysis_script_sha256": file_hash(Path(__file__)),
        "llm_calls_performed_by_analysis": 0, "ledger": ledger, "runs": runs,
        "previous_I1_saved_results": {"source_report": str(old_path), "source_sha256": file_hash(old_path),
            "comparison_role": "historical_saved_outputs_not_current_provider_rerun; prior legacy lacks I11 guards",
            "scorer_version": old["evaluation_schema_version"], "contracts_version": old["evaluation_contracts_version"],
            "runs": {label: {"all_submissions": old["runs"][label]["all_submissions"],
                "layers": {key: old["runs"][label]["layers"][key] for key in ("focus_oneshot11", "focus_lifecycle5", "focus_proactive8")},
                "transport": old["runs"][label]["transport"]} for label in ("LEGACY_PC1", "I1B_PC1")}},
        "definitions": {"first_structure": "First actual raw tool output per observed message/stage satisfies the exact submitted JSON schema. Not semantic correctness, authority approval, runtime acceptance or stage recovery success.",
            "recovery": "Classified by actual request evidence, not total calls minus messages. Observer message_schema_validation redo, provider protocol/schema repair and separate action revision remain distinct; unknown extra calls stay unknown.",
            "initial_latency": "Ingest completion duration when a visible message exists; an upper bound on in-process reply availability, NOT UI/IM latency or a directly instrumented first-reply timestamp.",
            "completeness": "All 38 attempts must have verified receipts. A classified failure prefix is recorded as incomplete, never counted as a fully processed conversation."}}
    result["sha256"] = digest(result)
    save(args.report, result, exclusive=True)
    print(json.dumps({arm: {"cases": run["cases"], "fully_processed_conversations": run["fully_processed_conversations"],
        "stages": run["stages"], "classified_recovery_costs": run["classified_recovery_costs"]} for arm, run in runs.items()}, ensure_ascii=False))


if __name__ == "__main__":
    main()
