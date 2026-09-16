"""Offline completeness, transport and business-effect audit of frozen I1 runs.

Consumes an independently scored report; never changes scores, proposals,
state, historical contracts or execution results. Failed cases stay present.
"""
import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from audit_n123_transport import rows, validate_raw
from narrow_entry_eval import checked_bundle, digest, percentile, read, save
from narrow_focus_eval import artifact_paths, unique_rows
from gmagent.evaluation_identity import EvaluationIdentityMap
from gmagent.evaluation_runtime import evaluation_fixture_identifiers

FORMAL_TEXT_TURNS = {
    "easy_one_shot_followup_revision": 0,
    "easy_one_shot_explicit_agent_poem": 0,
    "easy_one_shot_brainstorm_names": 0,
    "easy_one_shot_context_summary": 1,
}
LAYER_ALIASES = {"oneshot6": "focus_oneshot11", "post5": "focus_lifecycle5", "proactive8": "focus_proactive8"}


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def source_directory(artifact):
    job_dir = artifact.parent.parent
    provenance = job_dir / "export_provenance.json"
    if provenance.exists():
        data = read(provenance)
        if data.get("network_logs_copied") is not False:
            raise ValueError("export_must_not_duplicate_network_logs")
        return Path(data["source_directory"])
    return job_dir.parent


def actual_snapshot(effect):
    return effect["snapshot_after_ingest_before_fixture_human_action"]


def tasks(snapshot, kind):
    return list(snapshot.get(kind, snapshot.get({"agent_tasks": "agentTasks"}.get(kind, kind), [])))


def outward(effect):
    return [item for item in effect.get("public_actions_this_message", []) if item.get("should_speak")]


def message_integrity(case, effects, summary):
    messages = case["messages"]
    identity = EvaluationIdentityMap.for_case(case["id"], messages,
        opaque_ids=evaluation_fixture_identifiers(case))
    expected = [identity.runtime_message(item) for item in messages]
    expected_ids = [item["id"] for item in expected]
    observed_ids = [item.get("runtime_message_id") for item in effects]
    unique = len(set(observed_ids)) == len(observed_ids)
    valid_prefix = len(effects) <= len(messages) and observed_ids == expected_ids[:len(effects)]
    input_matches = len(effects) <= len(messages) and all(
        item.get("input") == expected[index] for index, item in enumerate(effects))
    processed_matches = type(summary.get("processed_messages")) is int and summary["processed_messages"] == len(effects)
    planned_matches = type(summary.get("total_messages")) is int and summary["total_messages"] == len(messages)
    no_exceptions = not any(item.get("exception_type") for item in effects)
    return {"expected_runtime_message_ids": expected_ids, "observed_runtime_message_ids": observed_ids,
        "ids_unique": unique, "ids_match_expected_prefix": valid_prefix,
        "ids_match_all_expected_in_order": observed_ids == expected_ids,
        "input_payloads_match_expected_prefix": input_matches,
        "summary_processed_messages": summary.get("processed_messages"),
        "summary_processed_matches_observed": processed_matches,
        "summary_total_messages": summary.get("total_messages"),
        "summary_total_matches_planned": planned_matches,
        "no_ingest_exceptions": no_exceptions,
        "all_expected_messages_verified": bool(unique and observed_ids == expected_ids
            and input_matches and processed_matches and planned_matches and no_exceptions)}


def text_effect(case_id, effects):
    if case_id not in FORMAL_TEXT_TURNS:
        return None
    turn = FORMAL_TEXT_TURNS[case_id]
    if len(effects) <= turn:
        return {"case_id": case_id, "initial_task_turn_observed": False,
            "formal_pair_queued": False, "visible_reply_present": False,
            "i1_adapter_integrity": {"applicable": False, "passed": False}}
    effect = effects[turn]
    before = actual_snapshot(effects[turn - 1]) if turn else {}
    after = actual_snapshot(effect)
    message_id = effect["runtime_message_id"]
    prior_tasks = {item["id"] for item in tasks(before, "tasks")}
    prior_agents = {item["id"] for item in tasks(before, "agent_tasks")}
    created_tasks = [item for item in tasks(after, "tasks") if item["id"] not in prior_tasks]
    created_agents = [item for item in tasks(after, "agent_tasks") if item["id"] not in prior_agents]
    linked = (len(created_tasks) == len(created_agents) == 1
              and created_agents[0].get("source_task_id") == created_tasks[0]["id"])
    # This verifies the product's fixed named queued receipt, not free-language
    # correctness or actual IM delivery. Preserve draft for separate review.
    receipts = [item for item in outward(effect)
                if item.get("receipt_source") == "deterministic_post_commit"
                and item.get("agent_task_ids") == [created_agents[0]["id"]]] if linked else []
    queued = bool(linked and created_agents[0].get("status") == "ready_to_dispatch"
                  and created_agents[0].get("dispatch_ready") is True)
    adapter_applicable = bool(linked and created_agents[0].get("request_contract") == "oneshot_new_text_request.v1")
    result = {"case_id": case_id, "initial_task_turn_observed": True,
        "message_id": message_id, "created_formal_task_ids": [item["id"] for item in created_tasks],
        "created_agent_task_ids": [item["id"] for item in created_agents],
        "linked_pair": linked, "queued": queued,
        "formal_pair_queued": bool(linked and queued), "visible_reply_present": bool(outward(effect)),
        "i1_adapter_integrity": {"applicable": adapter_applicable,
            "passed": bool(adapter_applicable and queued and receipts),
            "deterministic_named_queued_receipt": bool(receipts),
            "scope": "I1 adapter contract only, not cross-version business accuracy. Legacy LLM receipts remain visible below and require semantic review; absence of this deterministic source is not a legacy failure."},
        "target_agents": [item.get("target_agent_id", item.get("target_agent")) for item in created_agents],
        "instructions": [item.get("oneshot_request", {}).get("instruction") for item in created_agents],
        "outward_messages": [item.get("message_draft") for item in outward(effect)],
        "semantic_retention_authority_and_queued_receipt_require_separate_review": True,
        "im_delivery_and_agent_execution_measured": False}
    if case_id == "easy_one_shot_followup_revision":
        followup = {"observed": len(effects) > 1, "visible_reply": False, "same_pair": False}
        if len(effects) > 1:
            last = actual_snapshot(effects[1])
            latest_tasks = {item["id"]: item for item in tasks(last, "tasks")}
            latest_agents = {item["id"]: item for item in tasks(last, "agent_tasks")}
            same_pair = bool(linked and created_tasks[0]["id"] in latest_tasks
                             and created_agents[0]["id"] in latest_agents)
            followup.update(visible_reply=bool(outward(effects[1])), same_pair=same_pair,
                new_task_ids_after_followup=sorted(set(latest_tasks) - {item["id"] for item in tasks(after, "tasks")}),
                new_agent_task_ids_after_followup=sorted(set(latest_agents) - {item["id"] for item in tasks(after, "agent_tasks")}),
                outward_messages=[item.get("message_draft") for item in outward(effects[1])])
            if same_pair:
                old, new = created_tasks[0], latest_tasks[created_tasks[0]["id"]]
                agent = latest_agents[created_agents[0]["id"]]
                followup.update(revision_before=old.get("revision"), revision_after=new.get("revision"),
                    agent_source_revision=agent.get("source_task_revision"),
                    revision_advanced=bool(new.get("revision", 0) > old.get("revision", 0)),
                    agent_source_revision_matches=agent.get("source_task_revision") == new.get("revision"),
                    objective_before=old.get("objective"), objective_after=new.get("objective"),
                    constraints_before=old.get("constraints"), constraints_after=new.get("constraints"))
        result["followup"] = followup
    return result


def phase_of(body):
    name = (body.get("tool_choice") or {}).get("function", {}).get("name", "")
    if name == "emit_gm_agent_independent_entry_i1":
        return "independent_intake"
    if "semantic_observation" in name:
        return "legacy_observer"
    if "action" in name:
        return "legacy_action"
    return "other_or_unclassified"


def transport(sources):
    grouped = defaultdict(list)
    for source in sources:
        network = rows(source / "network_audit.jsonl")
        records = rows(source / "transport_raw_io.jsonl")
        by_sequence = {row["sequence"]: row for row in network}
        if len(by_sequence) != len(network) or len(records) != len(network):
            raise ValueError("transport_records_missing_or_duplicated")
        for record in records:
            audit = by_sequence[record["sequence"]]
            status, error, paths = validate_raw(record)
            grouped[phase_of(record["request"])].append({
                "audit": audit, "raw_status": status,
                "response_model": (record.get("response") or {}).get("model") if isinstance(record.get("response"), dict) else None})
    result = {}
    for phase, records in grouped.items():
        usage = [item["audit"]["usage"] for item in records if item["audit"].get("usage")]
        result[phase] = {"physical_posts": len(records),
            "raw_schema_valid": sum(item["raw_status"] == "valid" for item in records),
            "raw_status_counts": dict(Counter(item["raw_status"] for item in records)),
            "latency_ms": {"p50": percentile([item["audit"]["duration_ms"] for item in records], .5),
                           "p90": percentile([item["audit"]["duration_ms"] for item in records], .9)},
            "input_tokens": sum(item.get("prompt_tokens", 0) for item in usage),
            "output_tokens": sum(item.get("completion_tokens", 0) for item in usage),
            "known_total_tokens": sum(item.get("total_tokens", 0) for item in usage),
            "unknown_usage_posts": len(records) - len(usage),
            "response_models": sorted({item["response_model"] for item in records if item["response_model"]}),
            "scope": "All physical attempts. Raw schema validity is not semantic/runtime acceptance or per-message first-pass success."}
    return result


def audit_run(root, scored, bundle):
    artifacts = [path for path in artifact_paths(root) if read(path)["summary"]["case_id"] in bundle["case_ids"]]
    raw_summaries = [read(path)["summary"] for path in artifacts]
    unique_rows(raw_summaries)
    ids = {item["case_id"] for item in raw_summaries}
    attempted = {read(path)["case"]["id"] for path in root.rglob("input.json")
                 if isinstance(read(path).get("case"), dict)
                 and read(path)["case"]["id"] in bundle["case_ids"]}
    if attempted - ids:
        raise ValueError("attempted_case_missing_artifact_refuse_silent_drop:" + ",".join(sorted(attempted - ids)))
    if ids != {item["case_id"] for item in scored["case_results"]}:
        raise ValueError("scored_report_artifact_population_mismatch")
    integrity, effects, sources = [], [], set()
    for path in artifacts:
        artifact = read(path)
        summary, source = artifact["summary"], source_directory(path)
        cid = summary["case_id"]
        recorded = rows(source / "message_effects.jsonl")
        sources.add(source)
        inputs = read(source / "input.json")
        if any(inputs[key] != bundle[field][cid] for key, field in (
                ("case", "cases"), ("contract", "contracts"), ("clock", "clocks"))):
            raise ValueError("case_contract_or_clock_changed")
        job = read(path.parent.parent / "job.json")
        integrity.append({"case_id": cid, "artifact": str(path), "artifact_sha256": sha(path),
            "original_summary_status": summary["status"], "original_model_valid": summary["model_run_valid"],
            "original_job_status": job["status"], "original_job_error": job.get("error"),
            "planned_messages": len(bundle["cases"][cid]["messages"]), "observed_messages": len(recorded),
            "message_identity_integrity": message_integrity(bundle["cases"][cid], recorded, summary),
            "ingest_exceptions": [item.get("exception_type") for item in recorded if item.get("exception_type")],
            "message_effects_sha256": sha(source / "message_effects.jsonl"),
            "source_directory": str(source), "derived_export": (path.parent.parent / "export_provenance.json").exists()})
        if result := text_effect(cid, recorded):
            effects.append(result)
    differences = [{"case_id": row["case_id"], "violations": row.get("violations", [])}
                   for row in scored["case_results"] if row["case_id"] in FORMAL_TEXT_TURNS
                   and any(item.get("code") in {"premature_formal_task", "unapproved_agent_dispatch"}
                           for item in row.get("violations", []))]
    return {"submitted_cases": len(ids), "expected_cases": len(bundle["case_ids"]),
        "missing_cases": [cid for cid in bundle["case_ids"] if cid not in ids],
        "observed_messages": sum(item["observed_messages"] for item in integrity),
        "expected_messages": sum(len(case["messages"]) for case in bundle["cases"].values()),
        "all_submitted_conversations_verified": all(item["message_identity_integrity"]["all_expected_messages_verified"]
            for item in integrity),
        "all_planned_conversations_verified": ids == set(bundle["case_ids"]) and all(
            item["message_identity_integrity"]["all_expected_messages_verified"] for item in integrity),
        "original_invalid_cases_retained": [item["case_id"] for item in integrity if not item["original_model_valid"]],
        "cases": integrity, "transport_by_stage": transport(sources), "text_task_business_effects": effects,
        "initial_text_task_observations": {"formal_pairs_queued": sum(item["formal_pair_queued"] for item in effects),
            "with_visible_reply": sum(item["visible_reply_present"] for item in effects),
            "observed_cases": len(effects), "planned_cases": len(FORMAL_TEXT_TURNS),
            "scope": "Structural observations, not generic business pass rates; review authority, requirements and the actual reply for each version."},
        "i1_adapter_integrity": {"applicable": sum(item["i1_adapter_integrity"]["applicable"] for item in effects),
            "passed": sum(item["i1_adapter_integrity"]["passed"] for item in effects)},
        "possible_legacy_contract_differences_for_manual_review": differences,
        "contract_scores_modified": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--score", type=Path, required=True)
    parser.add_argument("--run", action="append", required=True, help="label=root; same labels as independent score report")
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    bundle, scored = checked_bundle(args.bundle), read(args.score)
    if scored["fixture_bundle_sha256"] != bundle["sha256"]:
        raise ValueError("score_bundle_mismatch")
    result = {"schema": "i1-run-completeness-effects-audit.1", "llm_calls_performed": 0,
        "scoring_calls_performed": 0, "score_report": str(args.score.resolve()), "score_report_sha256": sha(args.score),
        "bundle_sha256": bundle["sha256"], "script_sha256": sha(Path(__file__)),
        "layers": {alias: bundle["calibration"]["layers"][name] for alias, name in LAYER_ALIASES.items()},
        "historical_comparison": "Aug28 best saved outputs intersect proactive8 only; Sep12 saved CAL intersects19. Neither is a current provider rerun. Compare identical IDs and all submissions; no invalid-case removal.",
        "runs": {}}
    for entry in args.run:
        label, root = entry.split("=", 1)
        if label in result["runs"]:
            raise ValueError("duplicate_run_label")
        result["runs"][label] = audit_run(Path(root).resolve(), scored["runs"][label], bundle)
    result["sha256"] = digest(result)
    save(args.report, result, exclusive=True)
    print(json.dumps({label: {key: value for key, value in run.items() if key in (
        "submitted_cases", "missing_cases", "observed_messages", "initial_text_task_observations")}
        for label, run in result["runs"].items()}, ensure_ascii=False))


if __name__ == "__main__":
    main()
