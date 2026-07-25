from __future__ import annotations

import copy
import json
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .task_graph_batch_evaluation import (
    _atomic_json,
    _planner_reliability,
    aggregate_task_graph_results,
)
from .task_graph_evaluation import (
    TASK_GRAPH_EVALUATION_SCHEMA_VERSION,
    evaluate_task_graph_case,
)
from .task_graph_golden import (
    load_task_graph_case,
    task_graph_case_expects_llm,
    task_graph_suite_hash,
)


def rescore_task_graph_history(
    root: Path,
    *,
    dry_run: bool = False,
) -> dict[str, Any]:
    rescored_at = _now()
    stamp = rescored_at.replace("-", "").replace(":", "").replace(".", "")
    jobs: list[dict[str, Any]] = []
    for job_path in sorted(root.glob("*/job.json")):
        try:
            job = json.loads(job_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if job.get("job_type") != "task_graph_golden_evaluation":
            continue
        report = _rescore_job(
            job_path.parent,
            job,
            rescored_at=rescored_at,
            backup_stamp=stamp,
            dry_run=dry_run,
        )
        jobs.append(report)
    return {
        "evaluation_schema_version": TASK_GRAPH_EVALUATION_SCHEMA_VERSION,
        "rescored_at": rescored_at,
        "dry_run": dry_run,
        "job_count": len(jobs),
        "jobs": jobs,
    }


def _rescore_job(
    job_dir: Path,
    job: dict[str, Any],
    *,
    rescored_at: str,
    backup_stamp: str,
    dry_run: bool,
) -> dict[str, Any]:
    original_version = str(job.get("evaluation_schema_version") or "unknown")
    original_hash = str(job.get("golden_suite_hash") or "")
    original_summary = copy.deepcopy(job.get("summary") or {})
    case_results: list[dict[str, Any]] = []
    details_to_write: list[tuple[Path, dict[str, Any]]] = []
    selected_cases: dict[str, dict[str, Any]] = {}

    for old_summary in job.get("case_results") or []:
        case_id = str(old_summary.get("case_id") or "")
        if not case_id:
            continue
        case = load_task_graph_case(case_id)
        selected_cases[case_id] = case
        detail_path = job_dir / "cases" / f"{old_summary.get('run_id')}.json"
        detail = json.loads(detail_path.read_text(encoding="utf-8"))
        runtime_error = detail.get("summary", {}).get("error") or old_summary.get("error")
        result = detail.get("result")
        blocked_issues = detail.get("blocked_issues")
        planner_meta = (
            detail.get("planner_meta")
            if isinstance(detail.get("planner_meta"), dict)
            else {}
        )
        evaluation = evaluate_task_graph_case(
            case,
            result,
            blocked_issues=blocked_issues,
            runtime_error=runtime_error,
        )
        llm_expected = task_graph_case_expects_llm(case)
        reliability = _planner_reliability(
            planner_meta,
            runtime_error,
            llm_expected=llm_expected,
            fallback_latency_ms=int(old_summary.get("duration_ms") or 0),
        )
        reliability = _merge_preserved_reliability(
            reliability,
            old_summary.get("reliability") or {},
        )
        if not llm_expected:
            evaluation["planner_quality_score"] = None
            evaluation["planner_case_pass"] = None
        model_run_valid = not reliability["fallback_calls"] and not reliability["failed_calls"]
        failure_reasons = list(evaluation.get("failure_reasons") or [])
        if reliability["fallback_calls"]:
            failure_reasons.append("model_fallback_used")
        if reliability["failed_calls"]:
            failure_reasons.append("model_call_failed")
        new_summary = {
            **old_summary,
            "total_score": evaluation.get("total_score", 0),
            "published_graph_score": evaluation.get("published_graph_score", 0),
            "planner_quality_score": evaluation.get("planner_quality_score"),
            "planner_case_pass": evaluation.get("planner_case_pass"),
            "case_pass": bool(evaluation.get("case_pass")) and model_run_valid,
            "quality_case_pass": bool(evaluation.get("case_pass")),
            "model_run_valid": model_run_valid,
            "failure_reasons": list(dict.fromkeys(failure_reasons)),
            "sections": evaluation.get("sections") or {},
            "violations": evaluation.get("violations") or [],
            "repair_count": evaluation.get("repair_count", 0),
            "actual_outcome": evaluation.get("actual_outcome"),
            "llm_expected": llm_expected,
            "llm_attempted": bool(reliability["llm_calls"]),
            "reliability": reliability,
        }
        case_results.append(new_summary)
        detail["summary"] = new_summary
        detail["evaluation"] = evaluation
        detail["rescore_meta"] = {
            "rescored_at": rescored_at,
            "no_model_rerun": True,
            "source_evaluation_schema_version": original_version,
            "evaluation_schema_version": TASK_GRAPH_EVALUATION_SCHEMA_VERSION,
        }
        details_to_write.append((detail_path, detail))

    new_summary = aggregate_task_graph_results(
        case_results,
        int(job.get("total_runs") or len(case_results)),
    )
    ordered_cases = [
        selected_cases[case_id]
        for case_id in job.get("case_ids") or selected_cases
        if case_id in selected_cases
    ]
    new_hash = task_graph_suite_hash(ordered_cases)
    report = {
        "job_id": job.get("id"),
        "model": job.get("model"),
        "source_evaluation_schema_version": original_version,
        "evaluation_schema_version": TASK_GRAPH_EVALUATION_SCHEMA_VERSION,
        "source_average_score": original_summary.get("average_score"),
        "average_score": new_summary.get("average_score"),
        "planner_quality_average": new_summary.get("planner_quality_average"),
        "source_pass_rate": original_summary.get("pass_rate"),
        "pass_rate": new_summary.get("pass_rate"),
        "failed_runs": new_summary.get("failed_runs"),
    }
    if dry_run:
        return report

    backup_dir = job_dir / "rescore_history" / backup_stamp
    backup_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(job_dir / "job.json", backup_dir / "job.json")
    summary_path = job_dir / "summary.json"
    if summary_path.exists():
        shutil.copy2(summary_path, backup_dir / "summary.json")
    backup_cases = backup_dir / "cases"
    backup_cases.mkdir(parents=True, exist_ok=True)
    for detail_path, _detail in details_to_write:
        shutil.copy2(detail_path, backup_cases / detail_path.name)

    job["source_evaluation_schema_version"] = (
        job.get("source_evaluation_schema_version") or original_version
    )
    job["source_golden_suite_hash"] = (
        job.get("source_golden_suite_hash") or original_hash
    )
    job["evaluation_schema_version"] = TASK_GRAPH_EVALUATION_SCHEMA_VERSION
    job["golden_suite_hash"] = new_hash
    job["case_results"] = case_results
    job["summary"] = new_summary
    job["rescore_meta"] = {
        "rescored_at": rescored_at,
        "no_model_rerun": True,
        "source_evaluation_schema_version": original_version,
        "evaluation_schema_version": TASK_GRAPH_EVALUATION_SCHEMA_VERSION,
        "changes": [
            "failed_runs_in_primary_denominator",
            "failed_run_score_zero",
            "separate_planner_and_published_graph_scores",
            "continuous_topology_components",
            "ratio_precision_four_decimals",
            "single_repeat_consistency_unavailable",
            "failed_call_telemetry_reconstruction",
        ],
    }
    for detail_path, detail in details_to_write:
        _atomic_json(detail_path, detail)
    _atomic_json(job_dir / "job.json", job)
    _atomic_json(
        summary_path,
        {
            "job_id": job["id"],
            "job_type": job["job_type"],
            "model": job["model"],
            "status": job["status"],
            "evaluation_schema_version": job["evaluation_schema_version"],
            "golden_suite_hash": job["golden_suite_hash"],
            "created_at": job["created_at"],
            "started_at": job.get("started_at"),
            "completed_at": job.get("completed_at"),
            "rescore_meta": job["rescore_meta"],
            "summary": new_summary,
            "case_results": case_results,
        },
    )
    return report


def _merge_preserved_reliability(
    reconstructed: dict[str, Any],
    previous: dict[str, Any],
) -> dict[str, Any]:
    merged = dict(reconstructed)
    for key in (
        "input_tokens",
        "output_tokens",
        "total_tokens",
        "cache_read_tokens",
        "cache_write_tokens",
        "cache_miss_tokens",
        "cache_observable_input_tokens",
        "cache_metrics_observed_calls",
        "cache_hit_calls",
        "cache_hit_ratio",
        "cache_request_hit_rate",
        "cache_telemetry_coverage",
        "retry_count",
    ):
        if not merged.get(key) and previous.get(key):
            merged[key] = previous[key]
    if not merged.get("latencies_ms") and previous.get("latencies_ms"):
        merged["latencies_ms"] = previous["latencies_ms"]
    return merged


def _now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


__all__ = ["rescore_task_graph_history"]
