"""Offline score/statistics and all-turn review, including rejected plans."""
import argparse
from collections import Counter
from pathlib import Path
import subprocess
from unittest.mock import patch

from .profile import ROOT, checked, read, sealed, arm_plan, ARMS, LIFECYCLE, SCHEMA, schedule
from .runner import verify_row
from experiments.independent_entry_i11.common import save, focus
from experiments.independent_entry_i12 import analysis as old
from experiments.independent_entry_i12.audit import batch_projection
from audit_n123_transport import rows


def turn_review(effect, prior):
    mid = effect["runtime_message_id"]
    snapshot = effect["snapshot_after_ingest_before_fixture_human_action"]
    plans = [p for p in snapshot.get("action_plans", []) if p.get("message_id") == mid]
    visible = [d for d in effect.get("public_actions_this_message", []) if d.get("should_speak")]
    final = plans[-1] if plans else None
    status = final.get("status") if final else "NO_ACTION_PLAN"
    return {"message_id": mid, "input": effect["input"], "plan_status": status,
        "is_explicit_accepted_silent": bool(final and status == "ACCEPT" and any(
            v.get("proposal_kind") == "interaction" and v.get("action") == "silence" and v.get("verdict") == "ACCEPT"
            for v in final.get("verdicts", []))),
        "final_plan": final, "visible_actions": visible, "prior_visible_actions": list(prior),
        "exact_draft_repeats": sum(d.get("message_draft") in {p.get("message_draft") for p in prior}
            for d in visible if d.get("message_draft")),
        "state_after": {key: snapshot.get(key, []) for key in ("tasks", "agent_tasks", "intervention_obligations")},
        "semantic_review": {"necessary_reply_fulfilled": None, "redundant_intervention": None,
            "truthful_execution_state": None, "status": "pending_human_or_code_assistant_reading_not_keyword_scored"}}


def review(plan):
    bundle = read(plan["bundle"]) if plan["suite"] != "batch2" else {}
    result = {"plan_sha256": plan["sha256"], "repeat_index": plan["repeat_index"], "runs": {},
        "definitions": {"accepted_silent": "Only final plan ACCEPT with explicit interaction/silence/ACCEPT verdict. Null interaction alone, NEEDS_REVISION and NO_ACTION_PLAN are never accepted silence or semantic success.",
            "reply_presence": "Visible decision presence is structural, not IM delivery or semantic fulfillment.",
            "repeat": "Exact text repeat is an evidence counter only; legitimate explicit questions may need the same answer. Semantic redundancy remains unscored until review."}}
    for row in plan["schedule"]:
        receipt = verify_row(plan, row)
        directory = Path(row["output"])
        if plan["suite"] == "batch2":
            item = {"receipt": receipt["audit"], "turns": batch_projection(read(directory / "batch_result.json")),
                "no_golden_accuracy": True, "review_status": "pending_semantic_review"}
        else:
            turns, prior = [], []
            for effect in rows(directory / "message_effects.jsonl"):
                entry = turn_review(effect, prior)
                turns.append(entry)
                prior.extend(entry["visible_actions"])
            spec = bundle.get("diagnostic_reviews", {}).get(row["case_id"], {})
            required = spec.get("required_visible_turns", [])
            item = {"receipt": receipt["audit"], "preregistered_review": spec, "turns": turns,
                "terminal_status_counts": dict(Counter(t["plan_status"] for t in turns)),
                "structural_required_reply_windows": {str(i): bool(i <= len(turns) and turns[i - 1]["visible_actions"]) for i in required},
                "structural_required_opportunity_windows": {"..".join(map(str, window)): any(
                    i <= len(turns) and turns[i - 1]["visible_actions"] for i in window)
                    for window in spec.get("required_visible_windows", [])},
                "semantic_required_reply_accuracy": None, "semantic_redundancy_rate": None}
        result["runs"].setdefault(row["arm"], {})[row["case_id"]] = item
    return sealed(result)


def score_command(plan, report):
    if plan["suite"] not in ("main19", "heldout5", "full119"):
        raise ValueError("diagnostics_have_no_golden_accuracy")
    history = {**old.HISTORY, "saved_I13R1": ROOT / f"eval_i13_r1_20260917/{plan['suite']}/I13R1_PC1"}
    if plan["suite"] == "full119":
        history.pop("saved_I13R1")
    with patch.object(old, "HISTORY", history):
        command = old.score_command(plan, report)
    command[command.index("--reference") + 1] = "I13R1_PC1"
    return command


def analyze(plan):
    if plan["schema"] != SCHEMA or plan["arms"] != ARMS or plan["lifecycle_versions"] != LIFECYCLE:
        raise ValueError("not_archived_i14_paired_profile")
    if plan["schedule"] != schedule(Path(plan["output"]), plan["case_ids"], plan["repeat_index"]):
        raise ValueError("archived_schedule_population_changed")
    if plan["suite"] != "batch2":
        bundle = checked(Path(plan["bundle"]))
        if bundle["sha256"] != plan["bundle_sha256"] or bundle["case_ids"] != plan["case_ids"]:
            raise ValueError("archived_bundle_changed")
    runs = {}
    for arm in plan["arms"]:
        for row in plan["schedule"]:
            if row["arm"] == arm:
                verify_row(plan, row)
        transport = focus.transport_metrics(Path(plan["output"]) / arm)
        ledger = read(Path(plan["arm_ledgers"][arm]))
        if ledger.get("stop_reason") or ledger["charged_tokens"] != ledger["reported_total_tokens"]:
            raise ValueError("incomplete_or_stopped_budget:" + arm)
        for key in ("physical_requests", "reported_total_tokens"):
            if transport[key] != ledger[key]:
                raise ValueError("transport_ledger_disagree:" + arm + key)
        if plan["suite"] != "batch2":
            with patch.object(old.recorded, "verify_resume", verify_row):
                detail = old.recorded.audit_arm(arm_plan(plan, arm), arm)
        else:
            detail = {"transport": transport, "no_per_message_latency_claim": True}
        runs[arm] = {**detail, "ledger": ledger}
    return sealed({"schema": "i14-recorded-statistics.1", "plan_sha256": plan["sha256"],
        "suite": plan["suite"], "repeat_index": plan["repeat_index"], "runs": runs,
        "history": "Use identical-case intersections. Historical best is not a same-time control.",
        "cash": "Actual provider token/cache telemetry; no isolated RMB invoice.", "llm_calls_performed": 0})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--report-prefix", type=Path, required=True)
    args = parser.parse_args()
    plan = checked(args.plan)
    targets = {key: Path(str(args.report_prefix) + f"_{key}.json") for key in ("STATS", "REVIEW")}
    if plan["suite"] in ("main19", "heldout5", "full119"):
        targets["RESULT"] = Path(str(args.report_prefix) + "_RESULT.json")
    if any(p.exists() for p in targets.values()):
        raise ValueError("fresh_report_paths_required")
    stats, inventory = analyze(plan), review(plan)
    if "RESULT" in targets:
        subprocess.run(score_command(plan, targets["RESULT"]), cwd=ROOT, check=True)
    save(targets["STATS"], stats, exclusive=True)
    save(targets["REVIEW"], inventory, exclusive=True)


if __name__ == "__main__":
    main()
