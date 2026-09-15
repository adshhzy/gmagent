"""Read-only reassessment of all 12 paid responses; no provider calls."""
import argparse
from collections import defaultdict
from copy import deepcopy
from pathlib import Path
import statistics

import evaluate_protocol_compat as evaluation
import narrow_focus_eval as budget
from narrow_entry_eval import ROOT, read, save, source_manifest
from run_protocol_recovery_probe import assess


def summarize(plan_path, run, output):
    plan, ledger = read(plan_path), read(run / "budget.json")
    records = evaluation.rows(run / "transport_raw_io.jsonl")
    network = evaluation.rows(run / "network_audit.jsonl")
    assert len(records) == len(network) == ledger["physical_requests"] == 12
    assert source_manifest(ROOT) == read(run / "provenance_before.json")
    assert plan["plan_sha256"] == evaluation.digest({k: v for k, v in plan.items() if k != "plan_sha256"})
    source_hashes = {str(run / name): evaluation.file_hash(run / name)
                     for name in ("transport_raw_io.jsonl", "network_audit.jsonl", "outcomes.jsonl")}
    outcomes, aggregates = [], defaultdict(list)
    for index, (record, usage_record, item) in enumerate(zip(records, network, plan["execution_order"]), 1):
        assert record["sequence"] == usage_record["sequence"] == index
        experiment = next(v for v in plan["experiments"] if v["id"] == item["experiment"])
        assert record["request"] == experiment[item["variant"]]
        value = {**item, "sequence": index, "usage": usage_record["usage"],
                 "duration_ms": usage_record["duration_ms"], **assess(record)}
        outcomes.append(value)
        aggregates[item["variant"]].append(value)
    summary = {}
    for variant, items in aggregates.items():
        summary[variant] = {"requests": len(items),
            "raw_schema_valid": sum(v["raw_status"] == "valid" for v in items),
            "compatible_schema_valid": sum(bool(v.get("compatible_schema_valid")) for v in items),
            "observer_domain_valid": sum(v.get("domain_valid") is True for v in items),
            "prompt_tokens": sum(v["usage"]["prompt_tokens"] for v in items),
            "completion_tokens": sum(v["usage"]["completion_tokens"] for v in items),
            "total_tokens": sum(v["usage"]["total_tokens"] for v in items),
            "cache_read_tokens": sum(v["usage"].get("prompt_cache_hit_tokens", 0) for v in items),
            "median_http_ms": statistics.median(v["duration_ms"] for v in items),
            "mean_http_ms": statistics.mean(v["duration_ms"] for v in items)}
    assert sum(v["total_tokens"] for v in summary.values()) == ledger["reported_total_tokens"]
    result = {"schema": "pc1-recovery-assessment.2", "plan_sha256": plan["plan_sha256"],
        "all_paid_responses_preserved": True, "summary": summary, "outcomes": outcomes,
        "source_hashes": source_hashes,
        "analysis_correction": "Original runner misread envelope helper tuple and stopped while analyzing the 12th multi-tool response. All 12 POST and responses were already recorded; reassessed offline, no reruns, old outcomes preserved. No runtime/prompt changes.",
        "action_domain_admission_tested": False, "no_task_or_im_effects": True,
        "runtime_sha256": source_manifest(ROOT)["sha256"]}
    save(output, result, exclusive=True)
    assert all(evaluation.file_hash(Path(path)) == sha for path, sha in source_hashes.items())
    budget.MAX_REQUESTS, budget.MAX_TOKENS = 12, 220000
    circuit = budget.FocusBudgetCircuit(run / "budget.json", run,
        run_id="PC1_RECOVERY_20260915", bundle_sha256=plan["plan_sha256"])
    circuit.stop("planned_12_posts_completed_offline_analysis_corrected")
    save(run / "provenance_after.json", source_manifest(ROOT), exclusive=True)
    print(summary)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--run", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    summarize(args.plan, args.run, args.output)
