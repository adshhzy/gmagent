"""Mechanical summary of prompt-only timing probe, no LLM or semantic rewriting."""
from collections import Counter, defaultdict
import json

from narrow_entry_eval import ROOT, digest, read, save
from audit_n123_transport import rows
from run_protocol_recovery_probe import assess


def main():
    plan = read(ROOT / "reports/PROMPT_ISOLATION_TIMING_PLAN_20260915.json")
    assert plan["sha256"] == digest({k: v for k, v in plan.items() if k != "sha256"})
    output = ROOT / "evaluation_runs_prompt_isolation_timing_20260915"
    raw = {x["sequence"]: x for x in rows(output / "transport_raw_io.jsonl")}
    groups, details = defaultdict(Counter), []
    for identity in rows(output / "outcomes.jsonl"):
        record = raw[identity["sequence"]]
        exp = next(x for x in plan["experiments"] if x["id"] == identity["experiment"])
        assert record["request"] == exp["variants"][identity["variant"]]
        result = assess(record)
        details.append({**identity, **result})
        count = groups[identity["experiment"] + ":" + identity["variant"]]
        count["calls"] += 1
        count["raw_valid"] += result["raw_status"] == "valid"
        count["compatible_valid"] += result["compatible_schema_valid"]
        proposal = result.get("proposal") or {}
        count["disposition:" + (proposal.get("participation") or {}).get("disposition", "missing")] += 1
        count["interaction:" + (proposal.get("interaction") or {}).get("action", "none")] += 1
        for execution in proposal.get("execution") or []:
            count["execution:" + str(execution.get("action"))] += 1
        count["execution_count"] += len(proposal.get("execution") or [])
    ledger = read(output / "budget.json")
    assert len(details) == len(raw) == ledger["physical_requests"] == plan["maximum_posts"]
    save(ROOT / "reports/PROMPT_ISOLATION_TIMING_RESULT_20260915.json", {
        "schema": "prompt-only-timing-result.1", "plan_sha256": plan["sha256"],
        "groups": dict(groups), "details": details, "ledger": ledger,
        "limitations": "Raw action proposals and Schema validity only; no engine admission/IM execution. Candidate is not deployed. No whole-run F1 or recall denominator.",
    }, exclusive=True)
    print(json.dumps({"groups": dict(groups), "ledger": ledger}, ensure_ascii=False))


if __name__ == "__main__":
    main()
