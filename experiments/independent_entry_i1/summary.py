"""All-submission diagnostic summary; never substitute for integration metrics."""
from pathlib import Path

from audit_n123_transport import rows
from narrow_entry_eval import digest, read, percentile
from .fixtures import file_hash


def summarize(plan, output):
    results = rows(output / "assessments.jsonl")
    outcomes = rows(output / "outcomes.jsonl")
    network = rows(output / "network_audit.jsonl")
    raw = {item["sequence"]: item for item in rows(output / "transport_raw_io.jsonl")}
    expected = {(case["id"], repeat, variant) for case in plan["cases"]
                for repeat in (1, 2) for variant in ("i1a", "i1b")}
    keys = [(item["case_id"], item["repeat"], item["variant"]) for item in outcomes]
    complete = set(keys) == expected and len(keys) == len(expected) and len(results) == 24
    arms = {}
    for variant in ("i1a", "i1b"):
        selected = [item for item in results if item["variant"] == variant]
        seqs = {item["sequence"] for item in outcomes if item["variant"] == variant}
        audits = [item for item in network if item["sequence"] in seqs]
        usages = [item["usage"] for item in audits if item.get("usage")]
        cache = [item for item in usages if "prompt_cache_hit_tokens" in item]
        observed_input = sum(item.get("prompt_tokens", 0) for item in cache)
        hits = sum(item.get("prompt_cache_hit_tokens", 0) for item in cache)
        arms[variant] = {"attempted_posts": len(audits), "assessed": len(selected),
            "boundary_passed": sum(item["boundary_pass"] for item in selected),
            "raw_structured_valid": sum(item["raw_valid"] for item in selected),
            "pc1_accepted": sum(item["admissible"] for item in selected),
            "critical_proposals": sum(item["critical"] for item in selected),
            "provider_or_protocol_errors": sum(item["fatal"] for item in selected),
            "known_input_tokens": sum(item.get("prompt_tokens", 0) for item in usages),
            "known_output_tokens": sum(item.get("completion_tokens", 0) for item in usages),
            "known_total_tokens": sum(item.get("total_tokens", 0) for item in usages),
            "usage_coverage": len(usages) / len(audits) if audits else None,
            "cache_hit_ratio_observable": hits / observed_input if observed_input else None,
            "latency_ms": {"p50": percentile([item["duration_ms"] for item in audits], .5),
                           "p90": percentile([item["duration_ms"] for item in audits], .9)},
            "response_models": sorted({(raw.get(item["sequence"], {}).get("response") or {}).get("model", "unreported")
                                      for item in audits}),
            "fingerprints": sorted({(raw.get(item["sequence"], {}).get("response") or {}).get("system_fingerprint", "unreported")
                                   for item in audits}),
        }
    evidence = [output / name for name in ("budget.json", "outcomes.jsonl", "assessments.jsonl",
                                          "transport_raw_io.jsonl", "network_audit.jsonl", "provenance_after.json")]
    result = {"schema": "independent-entry-i1-controls-result.1", "plan_sha256": plan["sha256"],
        "complete": complete, "candidate_passed": complete and arms["i1b"]["boundary_passed"] == 12,
        "eligible_for_manual_review": complete and arms["i1b"]["boundary_passed"] == 12,
        "eligible_for_paired_without_review": False, "arms": arms, "details": results,
        "budget": read(output / "budget.json"), "actual_business_effects": 0,
        "evidence_hashes": {str(path): file_hash(path) for path in evidence if path.exists()},
        "limitations": plan["limits"],
        "interpretation": "A/B both correct is not evidence that the recipient paragraph helped. A failure/B success in two repeats is a diagnostic, not generalization. Handoff accuracy is not Arbiter recall. Compare task lifecycle and proactive metrics only in subsequent paired integration."}
    result["sha256"] = digest(result)
    return result
