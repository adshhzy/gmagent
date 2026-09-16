"""Offline I12 scoring adapter; reuse frozen scoring and physical-call analysis."""
import argparse
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

from .profile import ROOT, checked, digest, read, save, sealed
from .runner import verify_row
import analyze_i11_recorded_stats as recorded

HISTORY = {
    "V696_best_20260828": Path("D:/dev/MAOS/gmagent-v63-initiation/evaluation_runs_v696_deepseek_official_full95_release/20260828T084949Z_ac5789d3"),
    "V696_CAL20260912": Path("D:/dev/MAOS/gmagent-calibration-20260912/evaluation_runs_calibration_20260912_v696_full119/20260912T055523Z_322142b4"),
    "prior_I11_SHARED_GUARDS": ROOT / "eval_i11_20260916/paired/LEGACY_I11_GUARDS",
    "prior_I11_PC1": ROOT / "eval_i11_20260916/paired/I11_PC1",
}


def archived_plan(path):
    plan = checked(path)
    if plan["suite"] not in ("main19", "heldout5"):
        raise ValueError("derived_batch_has_no_frozen_gold_use_business_audit")
    bundle = checked(Path(plan["bundle"]))
    if bundle["sha256"] != plan["bundle_sha256"] or bundle["case_ids"] != plan["case_ids"]:
        raise ValueError("archived_bundle_identity_changed")
    runtime = plan["runtime"]
    if runtime["status"] or digest(runtime["files"]) != runtime["sha256"]:
        raise ValueError("archived_runtime_manifest_inconsistent")
    actual = [(row["arm"], row["case_id"]) for row in plan["schedule"]]
    wanted = {(arm, cid) for arm in plan["arms"] for cid in plan["case_ids"]}
    if len(actual) != len(wanted) or set(actual) != wanted:
        raise ValueError("archived_schedule_not_complete_unique_population")
    for row in plan["schedule"]:
        verify_row(plan, row)  # Full evidence hashes, source manifests, input and ordered message IDs.
    return plan


def score_command(plan, report):
    command = [sys.executable, "-B", "-X", "utf8", str(ROOT / "scripts/narrow_focus_eval.py"),
        "score", "--bundle", plan["bundle"], "--reference", "I11_SHARED_GUARDS", "--report", str(report)]
    for arm in plan["arms"]:
        command.extend(["--run", f"{arm}={Path(plan['output']) / arm}"])
    for label, path in HISTORY.items():
        command.extend(["--historical", f"{label}={path}"])
    return command


def statistics(plan, scores):
    with patch.object(recorded, "verify_resume", verify_row):
        runs = {arm: recorded.audit_arm(plan, arm) for arm in plan["arms"]}
    ledger = read(plan["ledger"])
    for metric in ("physical_requests", "reported_total_tokens"):
        if sum(run["transport"][metric] for run in runs.values()) != ledger[metric]:
            raise ValueError("recorded_transport_and_ledger_disagree:" + metric)
    for arm in runs:
        measured = scores["runs"][arm]
        if measured["missing_cases"] or measured["all_submissions"]["submissions"] != len(plan["case_ids"]):
            raise ValueError("scorer_dropped_attempt_or_case")
        runs[arm]["frozen_gold_all_submissions"] = measured["all_submissions"]
        runs[arm]["frozen_gold_layers"] = measured["layers"]
    return sealed({"schema": "independent-entry-i12-recorded-statistics.1", "plan_sha256": plan["sha256"],
        "suite": plan["suite"], "analysis_mode": "archived_evidence_only_not_current_worktree_equivalence",
        "llm_calls_performed_by_analysis": 0, "ledger": ledger, "runs": runs,
        "same_case_historical_comparisons": scores["same_case_comparisons"],
        "definitions": {"gold": "All first submissions retained, including invalid/incomplete. Golden one-shot formal-task mismatches remain violations; business audit is separate.",
            "f1": "project_opportunity_harmonic_f1 combines required-window recall and observed-intervention precision; denominators and beneficial windows remain separately reported.",
            "history": "Saved outputs rescored against identical selected case contracts. Different dates/provider state, no same-time causal claim; unavailable IDs excluded only from explicitly labelled intersections.",
            "structure": "First raw schema validity per observed message/stage, not semantic correctness or authorized execution.",
            "recovery": "Observer contract redecision, provider schema repair, action revision and unknown additional calls are distinguished by recorded request evidence.",
            "latency": "Actual message ingest completion P50/P90, not UI/IM delivery or Agent completion. Shared cache and call ordering are uncontrolled.",
            "failure": "Conversation completeness verifies unique ordered expected messages and processed-message counts; failure prefixes never counted as full conversations.",
            "cash": "Actual token/cache telemetry only; no isolated provider invoice, therefore no exact per-arm RMB charge."}})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--score-report", type=Path, required=True)
    parser.add_argument("--stats-report", type=Path, required=True)
    args = parser.parse_args()
    if args.score_report.exists() or args.stats_report.exists() or args.score_report.resolve() == args.stats_report.resolve():
        raise ValueError("distinct_fresh_reports_required")
    plan = archived_plan(args.plan)
    # Scorer imports its frozen V7 dependency in a fresh process, never mixed
    # with runtime types imported by current receipt verification.
    subprocess.run(score_command(plan, args.score_report), cwd=ROOT, check=True)
    save(args.stats_report, statistics(plan, read(args.score_report)), exclusive=True)


if __name__ == "__main__":
    main()
