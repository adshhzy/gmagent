"""Offline completeness, boundary, token and latency summary; never an IM score."""
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import statistics
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from narrow_entry_eval import read, save, digest
from audit_n123_transport import rows
from .fixtures import file_hash


def summarize(plan_path, stage, output, report):
    plan = read(plan_path)
    assert plan["sha256"] == digest({k: v for k, v in plan.items() if k != "sha256"})
    results = rows(output / "assessments.jsonl")
    raw = rows(output / "transport_raw_io.jsonl")
    records = {r["sequence"]: r for r in raw}
    network = rows(output / "network_audit.jsonl")
    outcomes = rows(output / "outcomes.jsonl")
    pending = rows(output / "pending_request.jsonl")
    ledger = read(output / "budget.json")
    sequences = set(records)
    for entries in (results, raw, network, outcomes, pending):
        assert len(entries) == len(sequences) == ledger["physical_requests"]
        assert {r["sequence"] for r in entries} == sequences
    cases = {c["id"]: c for c in plan["stages"][stage]}
    counts, groups = Counter(), defaultdict(Counter)
    for result in results:
        case = cases[result["case_id"]]
        assert records[result["sequence"]]["request"] == case["request"]
        for metric in ("raw_valid", "admissible", "boundary_pass", "critical"):
            counts[metric] += bool(result.get(metric))
            groups[result["case_id"]][metric] += bool(result.get(metric))
        groups[result["case_id"]]["calls"] += 1
        counts["calls"] += 1
        counts["current_messages"] += len(case["payload"]["messages"])
        counts["retention_hints"] += len(result.get("retention_hints", []))
    usage = Counter()
    for row in network:
        usage.update({k: row.get("usage", {}).get(k, 0) for k in ("prompt_tokens", "completion_tokens", "total_tokens", "prompt_cache_hit_tokens")})
    times = sorted(n["duration_ms"] for n in network)
    expected = len(cases) * plan["repeats"]
    pairs = [(r["case_id"], r["repeat"]) for r in results]
    assert len(pairs) == len(set(pairs))
    expected_pairs = {(c, r) for c in cases for r in range(1, plan["repeats"] + 1)}
    assert set(pairs) <= expected_pairs
    complete = set(pairs) == expected_pairs and ledger["stop_reason"] == "all_planned_shadow_posts_completed"
    summary = {"schema": "independent-service-shadow-result.1", "plan_sha256": plan["sha256"], "stage": stage,
        "complete": complete, "planned_calls": expected, "counts": counts, "groups": groups, "usage": usage,
        "latency_ms": {"p50": statistics.median(times), "p90_nearest_rank": times[max(0, (9 * len(times) + 9) // 10 - 1)]} if times else {},
        "eligible_for_next_stage": complete and counts["critical"] == 0 and counts["boundary_pass"] == expected and counts["admissible"] == expected,
        "manual_retention_review_required": counts["retention_hints"] > 0, "ledger": ledger,
        "unknown_usage_requests": sum(bool(n.get("usage_unavailable", not n.get("usage"))) for n in network),
        "evidence_hashes": {str(output / n): file_hash(output / n) for n in (
            "assessments.jsonl", "transport_raw_io.jsonl", "network_audit.jsonl", "outcomes.jsonl", "pending_request.jsonl", "budget.json")},
        "details": results, "effects_executed": 0, "limits": "Route/identity/declaration acceptance only. No persistence, replies, full-chain F1, repeated whole conversations or IM deployment."}
    assert usage["total_tokens"] == ledger["reported_total_tokens"]
    summary["sha256"] = digest(summary)
    save(report, summary, exclusive=True)
    print(json.dumps({k: v for k, v in summary.items() if k != "details"}, ensure_ascii=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--stage", choices=("controls", "holdout"), required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    summarize(args.plan, args.stage, args.output, args.report)
