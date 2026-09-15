"""Read-only mechanical summary of a preregistered Observer probe; no scoring."""
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path

from audit_n123_transport import rows
from narrow_entry_eval import read, save, digest


def summarize(root, plan_path, report):
    plan = read(plan_path)
    assert plan["sha256"] == digest({k: v for k, v in plan.items() if k != "sha256"})
    assert plan["experiments"][0]["variants"] == plan["experiments"][1]["variants"]
    raw = {r["sequence"]: r for r in rows(root / "transport_raw_io.jsonl")}
    net = {r["sequence"]: r for r in rows(root / "network_audit.jsonl")}
    outcomes = rows(root / "outcomes.jsonl")
    ledger = read(root / "budget.json")
    assert len(raw) == len(net) == len(outcomes) == ledger["physical_requests"] == 24
    groups, details = defaultdict(Counter), []
    costs = defaultdict(Counter)
    for outcome in outcomes:
        seq = outcome["sequence"]
        exp = next(x for x in plan["experiments"] if x["id"] == outcome["experiment"])
        assert raw[seq]["request"] == exp["variants"][outcome["variant"]]
        group = "authority" if outcome["experiment"].startswith("authority_") else outcome["experiment"]
        key = group + ":" + outcome["variant"]
        count = groups[key]
        count["requests"] += 1
        count["raw_" + outcome["validity"]] += 1
        body = raw[seq]["response"]
        message = json.loads(body["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"])["message_results"][0]
        count["new_one_shot"] += int("new_one_shot" in message)
        acts = message.get("message_acts", [])
        ops = [op for delta in message.get("task_deltas", []) for op in delta.get("field_ops", [])]
        for service in {a["requested_service"] for a in acts}:
            count["requested_service:" + service] += 1
        for field in {o["field"] for o in ops if o["field"] in ("execution_owner", "accountable_owner")}:
            count["owner_field:" + field] += 1
        for operation in {o["operation"] for o in ops if o["field"] == "constraints"}:
            count["constraints_operation:" + operation] += 1
        count["null_candidate_link"] += int(any(l.get("link_type") == "candidate" and l.get("link_id") is None
                                              for l in message.get("context_links", [])))
        for field in ("prompt_tokens", "completion_tokens", "total_tokens", "prompt_cache_hit_tokens"):
            costs[outcome["variant"]][field] += net[seq]["usage"].get(field, 0)
        details.append({**outcome, "group": group, "message_result": message})
    assert sum(c["total_tokens"] for c in costs.values()) == ledger["reported_total_tokens"]
    save(report, {"schema": "n123-observer-probe-summary.1", "plan_sha256": plan["sha256"],
        "paid_requests": len(raw), "post_budget_closed": ledger["stop_reason"], "token_cost": dict(costs),
        "group_counts": {k: dict(v) for k, v in groups.items()}, "details": details,
        "warning": "Counts include parseable but Schema-invalid proposals, labelled explicitly. No decisions applied. Authority is one unique input, six requests per contract, not two independent snapshots.",
        "original_scores_changed": False, "runtime_effects": 0, "llm_calls_performed_by_summary": 0}, exclusive=True)
    print(json.dumps({"cost": dict(costs), "groups": {k: dict(v) for k, v in groups.items()}}, ensure_ascii=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    summarize(args.root, args.plan, args.report)
