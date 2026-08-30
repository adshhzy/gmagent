from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .batch_evaluation import (
    _call_reliability,
    _golden_suite_hash,
    aggregate_batch_results,
)
from .evaluation import EVALUATION_SCHEMA_VERSION, evaluate_case
from .presets import load_evaluation_contract, load_preset
from .presets import resolve_scenario_style


CaseLoader = Callable[[str | None, str], dict[str, Any]]
ContractLoader = Callable[[str], dict[str, Any]]
Evaluator = Callable[
    [dict[str, Any], dict[str, Any], dict[str, Any]],
    dict[str, Any],
]


def rescore_historical_job(
    job_dir: Path,
    *,
    case_loader: CaseLoader = load_preset,
    contract_loader: ContractLoader = load_evaluation_contract,
    evaluator: Evaluator = evaluate_case,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Re-evaluate saved snapshots without invoking an engine or an LLM."""

    source_job_path = job_dir / "job.json"
    if not source_job_path.exists():
        raise FileNotFoundError(source_job_path)
    source_job = json.loads(source_job_path.read_text(encoding="utf-8"))
    source_job_id = str(source_job.get("id") or job_dir.name)
    target_path = historical_rescore_path(job_dir)
    if target_path.exists() and not overwrite:
        payload = json.loads(target_path.read_text(encoding="utf-8"))
        return _rescore_overview(payload, outcome="already_exists")

    case_paths = _ordered_case_paths(job_dir, source_job)
    if not case_paths:
        return {
            "source_job_id": source_job_id,
            "model": source_job.get("model"),
            "outcome": "skipped",
            "reason": "no_saved_case_snapshots",
            "source_status": source_job.get("status"),
            "source_total_runs": int(source_job.get("total_runs") or 0),
        }

    cases: dict[str, dict[str, Any]] = {}
    rescored_results: list[dict[str, Any]] = []
    skipped_runs: list[dict[str, str]] = []
    for path in case_paths:
        try:
            artifact = json.loads(path.read_text(encoding="utf-8"))
            source_summary = artifact.get("summary") or {}
            case_id = str(source_summary.get("case_id") or "")
            snapshot = artifact.get("snapshot")
            if not case_id:
                raise ValueError("case_id_missing")
            if not isinstance(snapshot, dict):
                raise ValueError("snapshot_missing")
            snapshot["evaluation_context"] = {
                "task_formation_policy": (
                    source_job.get("runtime_policy") or {}
                ).get("task_formation_policy", "assisted"),
            }
            case = cases.get(case_id)
            if case is None:
                case = case_loader(case_id, "golden")
                cases[case_id] = case
            evaluation = evaluator(
                case,
                snapshot,
                contract_loader(case_id),
            )
            rescored_results.append(
                _build_rescored_case_summary(
                    source_summary,
                    case,
                    snapshot,
                    evaluation,
                )
            )
        except (OSError, json.JSONDecodeError, KeyError, ValueError) as exc:
            skipped_runs.append(
                {
                    "file": path.name,
                    "reason": f"{type(exc).__name__}: {exc}",
                }
            )

    if not rescored_results:
        return {
            "source_job_id": source_job_id,
            "model": source_job.get("model"),
            "outcome": "skipped",
            "reason": "no_rescorable_snapshots",
            "skipped_runs": skipped_runs,
            "source_status": source_job.get("status"),
            "source_total_runs": int(source_job.get("total_runs") or 0),
        }

    selected_cases = [
        cases[case_id]
        for case_id in sorted(cases)
    ]
    case_metadata = {
        case_id: {
            "title": case.get("title") or case_id,
            "difficulty": case.get("difficulty"),
            "dataset_split": case.get("dataset_split"),
            "scenario_style": resolve_scenario_style(case),
            "realism_dimensions": case.get("realism_dimensions") or [],
            "generated": bool(case.get("generated_by")),
            "tags": case.get("tags") or [],
        }
        for case_id, case in sorted(cases.items())
    }
    source_total_runs = int(
        source_job.get("total_runs")
        or len(source_job.get("case_results") or [])
        or len(rescored_results)
    )
    generated_at = _now()
    rescored_summary = aggregate_batch_results(
        rescored_results,
        source_total_runs,
    )
    payload = {
        "schema_version": "1.0",
        "job_type": "historical_rescore",
        "job_id": source_job_id,
        "source_job_id": source_job_id,
        "model": source_job.get("model"),
        "status": source_job.get("status"),
        "evaluation_schema_version": EVALUATION_SCHEMA_VERSION,
        "golden_suite_hash": _golden_suite_hash(
            selected_cases,
            contract_loader,
        ),
        "case_metadata": case_metadata,
        "created_at": source_job.get("created_at"),
        "started_at": source_job.get("started_at"),
        "completed_at": source_job.get("completed_at"),
        "rescored_at": generated_at,
        "summary": rescored_summary,
        "case_results": rescored_results,
        "rescore_metadata": {
            "scoring_only": True,
            "llm_calls_performed": 0,
            "snapshots_reused": len(rescored_results),
            "skipped_runs": skipped_runs,
            "source_status": source_job.get("status"),
            "source_total_runs": source_total_runs,
            "source_terminal_runs": len(source_job.get("case_results") or []),
            "source_evaluation_schema_version": (
                source_job.get("evaluation_schema_version")
                or "legacy_unversioned"
            ),
            "source_golden_suite_hash": source_job.get("golden_suite_hash"),
            "comparison_scope": "saved_snapshots_rescored_with_current_gold",
            "fresh_run_equivalent": False,
        },
    }
    _atomic_write_json(target_path, payload)
    return _rescore_overview(payload, outcome="rescored")


def rescore_historical_jobs(
    evaluation_root: Path,
    *,
    job_ids: list[str] | None = None,
    overwrite: bool = False,
    case_loader: CaseLoader = load_preset,
    contract_loader: ContractLoader = load_evaluation_contract,
    evaluator: Evaluator = evaluate_case,
) -> dict[str, Any]:
    selected = set(job_ids or [])
    available = [
        path
        for path in sorted(evaluation_root.iterdir())
        if path.is_dir()
        and (path / "job.json").exists()
        and (not selected or path.name in selected)
    ]
    unknown = selected.difference(path.name for path in available)
    if unknown:
        raise KeyError(f"unknown_evaluation_jobs:{','.join(sorted(unknown))}")

    jobs = [
        rescore_historical_job(
            path,
            case_loader=case_loader,
            contract_loader=contract_loader,
            evaluator=evaluator,
            overwrite=overwrite,
        )
        for path in available
    ]
    return {
        "generated_at": _now(),
        "evaluation_schema_version": EVALUATION_SCHEMA_VERSION,
        "llm_calls_performed": 0,
        "cache_metrics_definition": {
            "cache_hit_ratio": (
                "sum(cache_read_tokens) / sum(cache_observable_input_tokens)"
            ),
            "cache_request_hit_rate": (
                "cache_hit_calls / cache_metrics_observed_calls"
            ),
            "cache_telemetry_coverage": (
                "cache_metrics_observed_calls / llm_calls"
            ),
            "missing_telemetry_policy": (
                "unobservable calls are excluded from hit ratios and retained "
                "in telemetry coverage; missing telemetry is not treated as zero hit"
            ),
        },
        "jobs_considered": len(available),
        "jobs_rescored": sum(
            item.get("outcome") in {"rescored", "already_exists"}
            for item in jobs
        ),
        "jobs_skipped": sum(item.get("outcome") == "skipped" for item in jobs),
        "saved_snapshots_rescored": sum(
            int(item.get("rescored_runs") or 0)
            for item in jobs
        ),
        "jobs": jobs,
    }


def historical_rescore_path(job_dir: Path) -> Path:
    return job_dir / "rescores" / f"{EVALUATION_SCHEMA_VERSION}.json"


def _ordered_case_paths(
    job_dir: Path,
    source_job: dict[str, Any],
) -> list[Path]:
    cases_dir = job_dir / "cases"
    available = {
        path.stem: path
        for path in cases_dir.glob("*.json")
    }
    ordered: list[Path] = []
    for summary in source_job.get("case_results") or []:
        path = available.pop(str(summary.get("run_id") or ""), None)
        if path is not None:
            ordered.append(path)
    ordered.extend(available[key] for key in sorted(available))
    return ordered


def _build_rescored_case_summary(
    source: dict[str, Any],
    case: dict[str, Any],
    snapshot: dict[str, Any],
    evaluation: dict[str, Any],
) -> dict[str, Any]:
    calls = snapshot.get("llm_calls") or snapshot.get("llmCalls") or []
    reliability = {
        **(source.get("reliability") or {}),
        **_call_reliability(calls),
    }
    model_run_valid = bool(
        source.get(
            "model_run_valid",
            not reliability.get("fallback_calls")
            and not reliability.get("failed_calls"),
        )
    )
    status = str(source.get("status") or "completed")
    error = source.get("error")
    runtime_failed = status != "completed" or bool(error)
    failure_reasons = list(evaluation.get("failure_reasons") or [])
    if runtime_failed:
        failure_reasons.append("case_runtime_error")
    if reliability.get("fallback_calls"):
        failure_reasons.append("model_fallback_used")
    if reliability.get("failed_calls"):
        failure_reasons.append("model_call_failed")
    failure_reasons = list(dict.fromkeys(failure_reasons))
    source_score = float(source.get("total_score") or 0)
    total_score = float(evaluation.get("total_score") or 0)
    quality_case_pass = bool(evaluation.get("case_pass")) and not runtime_failed
    commercial_quality_case_pass = bool(
        evaluation.get("commercial_case_pass")
    ) and not runtime_failed

    return {
        "run_id": source.get("run_id"),
        "case_id": case.get("id"),
        "title": case.get("title") or source.get("title") or case.get("id"),
        "difficulty": case.get("difficulty") or source.get("difficulty"),
        "dataset_split": case.get("dataset_split")
        or source.get("dataset_split")
        or "regression",
        "scenario_style": resolve_scenario_style(case),
        "repeat_index": source.get("repeat_index"),
        "status": "failed" if runtime_failed else "completed",
        "error": error,
        "total_score": total_score,
        "source_total_score": source_score,
        "source_case_pass": bool(source.get("case_pass")),
        "score_delta": round(total_score - source_score, 1),
        "case_pass": quality_case_pass and model_run_valid,
        "quality_case_pass": quality_case_pass,
        "strict_gold_pass": quality_case_pass and model_run_valid,
        "commercial_case_pass": (
            commercial_quality_case_pass and model_run_valid
        ),
        "commercial_quality_case_pass": commercial_quality_case_pass,
        "model_run_valid": model_run_valid,
        "failure_reasons": failure_reasons,
        "commercial_failure_reasons": list(
            evaluation.get("commercial_failure_reasons") or []
        ),
        "score_status": evaluation.get("score_status"),
        "sections": evaluation.get("sections") or {},
        "violations": evaluation.get("violations") or [],
        "operational": evaluation.get("operational") or source.get("operational") or {},
        "reliability": reliability,
        "duration_ms": int(source.get("duration_ms") or 0),
        "processed_messages": evaluation.get("processed_messages") or 0,
        "total_messages": evaluation.get("total_messages")
        or len(case.get("messages") or []),
        "rescored": True,
    }


def _rescore_overview(
    payload: dict[str, Any],
    *,
    outcome: str,
) -> dict[str, Any]:
    results = payload.get("case_results") or []
    source_scores = [
        float(item.get("source_total_score") or 0)
        for item in results
        if item.get("status") == "completed"
    ]
    current_scores = [
        float(item.get("total_score") or 0)
        for item in results
        if item.get("status") == "completed"
    ]
    source_passed = sum(
        bool(item.get("source_case_pass"))
        for item in results
        if item.get("status") == "completed"
    )
    current_passed = sum(
        bool(item.get("case_pass"))
        for item in results
        if item.get("status") == "completed"
    )
    metadata = payload.get("rescore_metadata") or {}
    operational = (payload.get("summary") or {}).get("operational") or {}
    return {
        "source_job_id": payload.get("source_job_id"),
        "model": payload.get("model"),
        "outcome": outcome,
        "source_status": payload.get("status"),
        "evaluation_schema_version": payload.get("evaluation_schema_version"),
        "golden_suite_hash": payload.get("golden_suite_hash"),
        "rescored_runs": len(results),
        "scored_runs": len(current_scores),
        "runtime_failed_runs": sum(
            item.get("status") != "completed"
            for item in results
        ),
        "old_average_score": _mean(source_scores),
        "new_average_score": _mean(current_scores),
        "average_score_delta": round(
            _mean(current_scores) - _mean(source_scores),
            2,
        ),
        "old_passed_runs": source_passed,
        "new_passed_runs": current_passed,
        "passed_runs_delta": current_passed - source_passed,
        "llm_calls_performed": int(metadata.get("llm_calls_performed") or 0),
        "cache": {
            "input_tokens": int(operational.get("input_tokens") or 0),
            "cache_read_tokens": int(operational.get("cache_read_tokens") or 0),
            "cache_write_tokens": int(operational.get("cache_write_tokens") or 0),
            "cache_miss_tokens": int(operational.get("cache_miss_tokens") or 0),
            "cache_metrics_observed_calls": int(
                operational.get("cache_metrics_observed_calls") or 0
            ),
            "cache_hit_calls": int(operational.get("cache_hit_calls") or 0),
            "cache_hit_ratio": float(operational.get("cache_hit_ratio") or 0),
            "cache_request_hit_rate": float(
                operational.get("cache_request_hit_rate") or 0
            ),
            "cache_telemetry_coverage": float(
                operational.get("cache_telemetry_coverage") or 0
            ),
        },
        "skipped_runs": metadata.get("skipped_runs") or [],
    }


def _mean(values: list[float]) -> float:
    return round(sum(values) / len(values), 2) if values else 0.0


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)


def _now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")
