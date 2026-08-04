from __future__ import annotations

import asyncio
import hashlib
import json
import os
import time
import uuid
from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from statistics import median, pstdev
from typing import Any

from .engine import GMAgentEngine
from .prompt_cache import aggregate_call_cache_usage
from .runtime_policy import ensure_mock_allowed
from .task_decomposer import TaskDecomposer, TaskPlanningBlocked
from .task_graph_evaluation import (
    SECTION_WEIGHTS,
    TASK_GRAPH_EVALUATION_SCHEMA_VERSION,
    evaluate_task_graph_case,
)
from .task_graph_golden import (
    DIFFICULTIES,
    SPLITS,
    list_task_graph_cases,
    load_task_graph_case,
    task_graph_case_expects_llm,
    task_graph_suite_hash,
)


ACTIVE_STATUSES = {"queued", "running", "cancelling"}


class TaskGraphBatchEvaluationManager:
    def __init__(
        self,
        root: Path,
        *,
        decomposer_factory: Callable[[], TaskDecomposer] = TaskDecomposer,
        case_lister: Callable[..., list[dict[str, Any]]] = list_task_graph_cases,
        case_loader: Callable[[str], dict[str, Any]] = load_task_graph_case,
        evaluator: Callable[..., dict[str, Any]] = evaluate_task_graph_case,
        concurrency: int | None = None,
    ) -> None:
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)
        self.decomposer_factory = decomposer_factory
        self.case_lister = case_lister
        self.case_loader = case_loader
        self.evaluator = evaluator
        configured = concurrency or int(
            os.getenv(
                "GM_TASK_GRAPH_BATCH_CONCURRENCY",
                os.getenv("GM_AGENT_BATCH_CONCURRENCY", "1"),
            ) or "1"
        )
        self.concurrency = max(1, min(int(configured), 8))
        self.jobs: dict[str, dict[str, Any]] = {}
        self._queue: asyncio.Queue[str] | None = None
        self._worker: asyncio.Task[None] | None = None
        self._cancel_requested: set[str] = set()
        self._load_history()

    async def start_job(
        self,
        *,
        model: str,
        difficulties: list[str] | None = None,
        dataset_splits: list[str] | None = None,
        case_ids: list[str] | None = None,
        repeats: int = 3,
        force_mock: bool = False,
    ) -> dict[str, Any]:
        ensure_mock_allowed(force_mock=force_mock)
        normalized_difficulties = _normalize_values(
            difficulties,
            DIFFICULTIES,
            "difficulty",
        )
        normalized_splits = _normalize_values(
            dataset_splits,
            SPLITS,
            "dataset_split",
        )
        repeats = max(1, min(int(repeats or 3), 5))
        available = self.case_lister()
        selected_ids = {str(item) for item in case_ids or []}
        selected = [
            case
            for case in available
            if case.get("difficulty") in normalized_difficulties
            and case.get("dataset_split") in normalized_splits
            and (not selected_ids or case.get("id") in selected_ids)
        ]
        if not selected:
            raise ValueError("no_task_graph_golden_cases_selected")
        unknown = selected_ids.difference(str(case.get("id")) for case in available)
        if unknown:
            raise ValueError("unknown_task_graph_cases:" + ",".join(sorted(unknown)))
        probe = GMAgentEngine(group_members=[])
        probe.set_model(model)
        job_id = f"tg_{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}_{uuid.uuid4().hex[:8]}"
        cases = [self.case_loader(str(item.get("id"))) for item in selected]
        job = {
            "id": job_id,
            "job_type": "task_graph_golden_evaluation",
            "status": "queued",
            "model": model,
            "evaluation_schema_version": TASK_GRAPH_EVALUATION_SCHEMA_VERSION,
            "golden_suite_hash": task_graph_suite_hash(cases),
            "case_metadata": {
                str(case.get("id")): {
                    "title": case.get("title") or case.get("id"),
                    "difficulty": case.get("difficulty"),
                    "dataset_split": case.get("dataset_split"),
                    "tags": case.get("tags") or [],
                    "planning_strategy": (case.get("expectation") or {}).get(
                        "planning_strategy"
                    ),
                }
                for case in cases
            },
            "difficulties": normalized_difficulties,
            "dataset_splits": normalized_splits,
            "case_ids": [str(case.get("id")) for case in selected],
            "repeats": repeats,
            "force_mock": bool(force_mock),
            "concurrency": self.concurrency,
            "total_cases": len(selected),
            "total_runs": len(selected) * repeats,
            "completed_runs": 0,
            "created_at": _now(),
            "started_at": None,
            "completed_at": None,
            "current": None,
            "case_results": [],
            "summary": aggregate_task_graph_results([], len(selected) * repeats),
            "error": None,
        }
        self.jobs[job_id] = job
        self._persist_job(job)
        if self._queue is None:
            self._queue = asyncio.Queue()
        await self._queue.put(job_id)
        self._ensure_worker()
        return self.get_job(job_id)

    def list_jobs(self, limit: int = 20) -> list[dict[str, Any]]:
        jobs = sorted(
            self.jobs.values(),
            key=lambda item: str(item.get("created_at") or ""),
            reverse=True,
        )
        return [_overview(item) for item in jobs[: max(1, min(int(limit), 100))]]

    def get_job(self, job_id: str) -> dict[str, Any]:
        job = self.jobs.get(job_id)
        if job is None:
            raise KeyError(job_id)
        return json.loads(json.dumps(job, ensure_ascii=False))

    def cancel_job(self, job_id: str) -> dict[str, Any]:
        job = self.jobs.get(job_id)
        if job is None:
            raise KeyError(job_id)
        if job.get("status") not in ACTIVE_STATUSES:
            return self.get_job(job_id)
        self._cancel_requested.add(job_id)
        if job.get("status") == "queued":
            job["status"] = "cancelled"
            job["completed_at"] = _now()
        else:
            job["status"] = "cancelling"
        self._persist_job(job)
        return self.get_job(job_id)

    async def wait_for_job(self, job_id: str, timeout: float = 30) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            job = self.jobs.get(job_id)
            if job is None:
                raise KeyError(job_id)
            if job.get("status") not in ACTIVE_STATUSES:
                return self.get_job(job_id)
            await asyncio.sleep(0.01)
        raise TimeoutError(job_id)

    def _ensure_worker(self) -> None:
        if self._worker is None or self._worker.done():
            self._worker = asyncio.create_task(self._worker_loop())

    async def _worker_loop(self) -> None:
        assert self._queue is not None
        while not self._queue.empty():
            job_id = await self._queue.get()
            try:
                job = self.jobs.get(job_id)
                if job and job.get("status") != "cancelled":
                    await self._run_job(job)
            finally:
                self._queue.task_done()

    async def _run_job(self, job: dict[str, Any]) -> None:
        job_id = str(job["id"])
        job["status"] = "running"
        job["started_at"] = _now()
        self._persist_job(job)
        try:
            queue: asyncio.Queue[tuple[int, int, str]] = asyncio.Queue()
            run_number = 0
            for repeat_index in range(1, int(job["repeats"]) + 1):
                for case_id in job["case_ids"]:
                    run_number += 1
                    queue.put_nowait((run_number, repeat_index, case_id))

            async def worker() -> None:
                while not queue.empty():
                    if job_id in self._cancel_requested:
                        return
                    try:
                        current_run, repeat_index, case_id = queue.get_nowait()
                    except asyncio.QueueEmpty:
                        return
                    try:
                        result = await self._run_case(
                            job,
                            self.case_loader(case_id),
                            repeat_index=repeat_index,
                            run_number=current_run,
                        )
                        job["case_results"].append(result["summary"])
                        job["completed_runs"] = len(job["case_results"])
                        job["summary"] = aggregate_task_graph_results(
                            job["case_results"],
                            int(job["total_runs"]),
                        )
                        self._persist_case(job_id, result)
                        self._persist_job(job)
                    finally:
                        queue.task_done()

            await asyncio.gather(*(
                worker()
                for _ in range(min(self.concurrency, int(job["total_runs"])))
            ))
            if job_id in self._cancel_requested:
                job["status"] = "cancelled"
            else:
                job["status"] = "completed"
                job["completed_runs"] = int(job["total_runs"])
            job["completed_at"] = _now()
            job["current"] = None
            self._persist_job(job)
            self._persist_summary(job)
        except Exception as exc:
            job["status"] = "failed"
            job["completed_at"] = _now()
            job["current"] = None
            job["error"] = _error(exc)
            self._persist_job(job)
            self._persist_summary(job)
        finally:
            self._cancel_requested.discard(job_id)

    async def _run_case(
        self,
        job: dict[str, Any],
        case: dict[str, Any],
        *,
        repeat_index: int,
        run_number: int,
    ) -> dict[str, Any]:
        started = time.perf_counter()
        case_id = str(case.get("id") or "unknown")
        job["current"] = {
            "case_id": case_id,
            "title": case.get("title") or case_id,
            "difficulty": case.get("difficulty"),
            "repeat_index": repeat_index,
            "run_number": run_number,
            "total_runs": job.get("total_runs"),
        }
        self._persist_job(job)
        result: dict[str, Any] | None = None
        blocked_issues: list[str] | None = None
        planner_meta: dict[str, Any] = {}
        runtime_error: str | None = None
        try:
            planned = await self.decomposer_factory().decompose(
                case.get("task") or {},
                group_members=case.get("group_members") or [],
                group_key=str(case.get("group_key") or case_id),
                model=str(job["model"]),
                source_agent_task_id=str(case.get("source_agent_task_id") or ""),
                source_task_id=case.get("source_task_id"),
                force_mock=bool(job.get("force_mock")),
                persist=False,
            )
            result = planned.model_dump()
            planner_meta = result.get("planner_meta") or {}
        except TaskPlanningBlocked as exc:
            blocked_issues = list(exc.issues)
            planner_meta = dict(exc.planner_meta)
        except Exception as exc:
            runtime_error = _error(exc)
            planner_meta = _exception_planner_meta(exc, str(job["model"]))
        duration_ms = int(round((time.perf_counter() - started) * 1000))
        evaluation = self.evaluator(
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
            fallback_latency_ms=duration_ms,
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
        summary = {
            "run_id": f"{case_id}__r{repeat_index}",
            "case_id": case_id,
            "title": case.get("title") or case_id,
            "difficulty": case.get("difficulty"),
            "dataset_split": case.get("dataset_split"),
            "repeat_index": repeat_index,
            "status": "failed" if runtime_error else "completed",
            "error": runtime_error,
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
            "planning_mode": result.get("planning_mode") if result else "blocked",
            "planning_strategy": result.get("planning_strategy") if result else (
                (case.get("expectation") or {}).get("planning_strategy") or "llm_planned"
            ),
            "node_count": len((result or {}).get("graph", {}).get("nodes") or []),
            "structural_signature": _structural_signature(result),
            "llm_expected": llm_expected,
            "llm_attempted": bool(reliability["llm_calls"]),
            "reliability": reliability,
            "duration_ms": duration_ms,
        }
        return {
            "summary": summary,
            "evaluation": evaluation,
            "result": result,
            "blocked_issues": blocked_issues,
            "planner_meta": planner_meta,
        }

    def _job_dir(self, job_id: str) -> Path:
        return self.root / job_id

    def _persist_job(self, job: dict[str, Any]) -> None:
        _atomic_json(self._job_dir(str(job["id"])) / "job.json", job)

    def _persist_case(self, job_id: str, result: dict[str, Any]) -> None:
        _atomic_json(
            self._job_dir(job_id) / "cases" / f"{result['summary']['run_id']}.json",
            result,
        )

    def _persist_summary(self, job: dict[str, Any]) -> None:
        _atomic_json(
            self._job_dir(str(job["id"])) / "summary.json",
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
                "summary": job.get("summary") or {},
                "case_results": job.get("case_results") or [],
            },
        )

    def _load_history(self) -> None:
        for path in self.root.glob("*/job.json"):
            try:
                job = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if job.get("status") in ACTIVE_STATUSES:
                job["status"] = "interrupted"
                job["completed_at"] = _now()
                job["current"] = None
                _atomic_json(path, job)
            if job.get("id"):
                self.jobs[str(job["id"])] = job


def aggregate_task_graph_results(
    results: list[dict[str, Any]],
    total_runs: int,
) -> dict[str, Any]:
    attempted = list(results)
    successful = [item for item in attempted if item.get("status") == "completed"]
    failed = [item for item in attempted if item.get("status") == "failed"]
    scores = [float(item.get("total_score") or 0) for item in attempted]
    successful_scores = [
        float(item.get("total_score") or 0) for item in successful
    ]
    model_runs = [item for item in attempted if _is_model_planning_run(item)]
    model_successful = [
        item
        for item in model_runs
        if item.get("status") == "completed"
        and item.get("model_run_valid", True)
    ]
    deterministic_runs = [
        item for item in attempted if not _is_model_planning_run(item)
    ]
    planner_scores = [
        float(item["planner_quality_score"])
        for item in model_runs
        if item.get("planner_quality_score") is not None
    ]
    successful_planner_scores = [
        float(item["planner_quality_score"])
        for item in model_successful
        if item.get("planner_quality_score") is not None
    ]
    by_difficulty = {
        difficulty: _group_summary([
            item for item in attempted if item.get("difficulty") == difficulty
        ])
        for difficulty in DIFFICULTIES
    }
    by_strategy = {
        strategy: _group_summary([
            item for item in attempted if item.get("planning_strategy") == strategy
        ])
        for strategy in ("llm_planned", "user_guided", "user_defined")
    }
    by_mode = {
        mode: _group_summary([
            item for item in attempted if item.get("planning_mode") == mode
        ])
        for mode in ("single_agent", "multi_agent_dag", "blocked")
    }
    sections: dict[str, Any] = {}
    for key, weight in SECTION_WEIGHTS.items():
        values = [item.get("sections", {}).get(key, {}) for item in attempted]
        sections[key] = {
            "weight": weight,
            "average_ratio": _mean(
                [float(value.get("ratio") or 0) for value in values],
                digits=4,
            ),
            "average_points": _mean(
                [float(value.get("points") or 0) for value in values],
                digits=2,
            ),
        }
    reliability_values = [item.get("reliability") or {} for item in attempted]
    llm_calls = sum(int(item.get("llm_calls") or 0) for item in reliability_values)
    input_tokens = sum(int(item.get("input_tokens") or 0) for item in reliability_values)
    cache_read = sum(int(item.get("cache_read_tokens") or 0) for item in reliability_values)
    cache_observable = sum(
        int(item.get("cache_observable_input_tokens") or 0)
        for item in reliability_values
    )
    cache_observed_calls = sum(
        int(item.get("cache_metrics_observed_calls") or 0)
        for item in reliability_values
    )
    cache_hit_calls = sum(int(item.get("cache_hit_calls") or 0) for item in reliability_values)
    latencies = [
        float(value)
        for item in reliability_values
        for value in item.get("latencies_ms") or []
        if float(value) > 0
    ]
    signature_groups: dict[str, list[str]] = {}
    score_groups: dict[str, list[float]] = {}
    for item in attempted:
        signature_groups.setdefault(str(item.get("case_id")), []).append(
            str(item.get("structural_signature") or "")
        )
        score_groups.setdefault(str(item.get("case_id")), []).append(
            float(item.get("total_score") or 0)
        )
    consistency_values = [
        max(Counter(values).values()) / len(values)
        for values in signature_groups.values()
        if len(values) >= 2
    ]
    repeated_score_stddevs = [
        pstdev(values)
        for values in score_groups.values()
        if len(values) >= 2
    ]
    return {
        "total_runs": total_runs,
        "completed_runs": len(attempted),
        "attempted_runs": len(attempted),
        "terminal_runs": len(attempted),
        "successful_runs": len(successful),
        "failed_runs": len(failed),
        "scored_runs": len(attempted),
        "valid_model_runs": len(model_successful),
        "model_planning_runs": len(model_runs),
        "deterministic_runs": len(deterministic_runs),
        "remaining_runs": max(0, total_runs - len(attempted)),
        "average_score": _mean(scores),
        "system_average_score": _mean(scores),
        "published_graph_average": _mean([
            float(item.get("published_graph_score") or 0)
            for item in attempted
        ]),
        "successful_average_score": _mean(successful_scores),
        "planner_quality_average": (
            _mean(planner_scores) if planner_scores else None
        ),
        "planner_quality_success_average": (
            _mean(successful_planner_scores)
            if successful_planner_scores
            else None
        ),
        "model_run_system_average_score": (
            _mean([float(item.get("total_score") or 0) for item in model_runs])
            if model_runs
            else None
        ),
        "deterministic_system_average_score": _mean([
            float(item.get("total_score") or 0) for item in deterministic_runs
        ]),
        "min_score": round(min(scores), 1) if scores else 0,
        "max_score": round(max(scores), 1) if scores else 0,
        "score_stddev": _stddev(scores),
        "ceiling_score_runs": sum(score >= 99.95 for score in scores),
        "ceiling_score_rate": _ratio(
            sum(score >= 99.95 for score in scores),
            len(scores),
        ),
        "high_score_rate": _ratio(
            sum(score >= 90 for score in scores),
            len(scores),
        ),
        "score_bands": {
            "100": sum(score >= 99.95 for score in scores),
            "90_99_9": sum(90 <= score < 99.95 for score in scores),
            "80_89_9": sum(80 <= score < 90 for score in scores),
            "below_80": sum(score < 80 for score in scores),
        },
        "passed_runs": sum(bool(item.get("case_pass")) for item in attempted),
        "pass_rate": _ratio(
            sum(bool(item.get("case_pass")) for item in attempted),
            len(attempted),
        ),
        "successful_pass_rate": _ratio(
            sum(bool(item.get("case_pass")) for item in successful),
            len(successful),
        ),
        "planner_passed_runs": sum(
            item.get("planner_case_pass") is True for item in model_runs
        ),
        "planner_pass_rate": _ratio(
            sum(item.get("planner_case_pass") is True for item in model_runs),
            len(model_runs),
        ),
        "valid_model_average_score": (
            _mean([
                float(item.get("total_score") or 0)
                for item in model_successful
            ])
            if model_successful
            else None
        ),
        "critical_violation_runs": sum(
            any(v.get("severity") == "critical" for v in item.get("violations") or [])
            for item in attempted
        ),
        "invalid_graph_runs": sum(
            any(v.get("code") == "invalid_maos_graph" for v in item.get("violations") or [])
            for item in attempted
        ),
        "repair_reliance_rate": _ratio(
            sum(int(item.get("repair_count") or 0) > 0 for item in model_runs),
            len(model_runs),
        ),
        "structural_consistency": (
            _mean(consistency_values, digits=4)
            if consistency_values
            else None
        ),
        "structural_consistency_case_count": len(consistency_values),
        "structural_consistency_available": bool(consistency_values),
        "repeat_score_stddev": (
            _mean(repeated_score_stddevs, digits=2)
            if repeated_score_stddevs
            else None
        ),
        "average_node_count": _mean([
            float(item.get("node_count") or 0) for item in attempted
        ]),
        "by_difficulty": by_difficulty,
        "by_strategy": by_strategy,
        "by_mode": by_mode,
        "sections": sections,
        "operational": {
            "llm_calls": llm_calls,
            "input_tokens": input_tokens,
            "output_tokens": sum(int(item.get("output_tokens") or 0) for item in reliability_values),
            "total_tokens": sum(int(item.get("total_tokens") or 0) for item in reliability_values),
            "cache_read_tokens": cache_read,
            "cache_write_tokens": sum(int(item.get("cache_write_tokens") or 0) for item in reliability_values),
            "cache_miss_tokens": sum(int(item.get("cache_miss_tokens") or 0) for item in reliability_values),
            "cache_observable_input_tokens": cache_observable,
            "cache_metrics_observed_calls": cache_observed_calls,
            "cache_hit_calls": cache_hit_calls,
            "cache_hit_ratio": round(cache_read / cache_observable, 6) if cache_observable else 0,
            "cache_request_hit_rate": round(cache_hit_calls / cache_observed_calls, 6) if cache_observed_calls else 0,
            "cache_telemetry_coverage": round(cache_observed_calls / llm_calls, 6) if llm_calls else 0,
            "fallback_calls": sum(int(item.get("fallback_calls") or 0) for item in reliability_values),
            "failed_calls": sum(int(item.get("failed_calls") or 0) for item in reliability_values),
            "retry_count": sum(int(item.get("retry_count") or 0) for item in reliability_values),
            "latency_p50_ms": round(median(latencies), 1) if latencies else 0,
            "latency_p95_ms": round(_percentile(latencies, 0.95), 1) if latencies else 0,
            "duration_ms": sum(int(item.get("duration_ms") or 0) for item in attempted),
        },
    }


def _planner_reliability(
    meta: dict[str, Any],
    runtime_error: str | None,
    *,
    llm_expected: bool,
    fallback_latency_ms: int = 0,
) -> dict[str, Any]:
    usage = meta.get("usage") if isinstance(meta.get("usage"), dict) else {}
    called = bool(
        llm_expected
        and meta.get(
            "llm_called",
            meta.get("provider") not in {None, "deterministic"}
            or bool(runtime_error),
        )
    )
    calls = [meta] if called else []
    cache = aggregate_call_cache_usage(calls)
    fallback = int(bool(meta.get("used_mock") or meta.get("usedMock")))
    failed = int(bool(runtime_error))
    latency_ms = float(meta.get("latency_ms") or 0)
    if called and latency_ms <= 0:
        latency_ms = float(fallback_latency_ms or 0)
    return {
        **cache,
        "llm_calls": int(called),
        "llm_expected": bool(llm_expected),
        "input_tokens": int(usage.get("input_tokens") or 0),
        "output_tokens": int(usage.get("output_tokens") or 0),
        "total_tokens": int(usage.get("total_tokens") or 0),
        "fallback_calls": fallback,
        "failed_calls": failed,
        "retry_count": int(meta.get("retry_count") or 0),
        "latencies_ms": [latency_ms] if called and latency_ms > 0 else [],
    }


def _exception_planner_meta(exc: BaseException, selected_model: str) -> dict[str, Any]:
    attached = getattr(exc, "planner_meta", None)
    if isinstance(attached, dict):
        return dict(attached)
    response_meta = getattr(exc, "response_meta", None)
    meta = dict(response_meta) if isinstance(response_meta, dict) else {}
    return {
        "provider": meta.get("provider") or "unknown",
        "model": meta.get("model") or selected_model,
        "usedMock": False,
        "used_mock": False,
        "llm_called": True,
        "usage": (
            meta.get("usage")
            if isinstance(meta.get("usage"), dict)
            else {}
        ),
        **meta,
    }


def _structural_signature(result: dict[str, Any] | None) -> str:
    if not result:
        return "blocked"
    graph = result.get("graph") or {}
    assignments = (graph.get("metadata") or {}).get("assignments") or {}
    nodes = [item for item in graph.get("nodes") or [] if isinstance(item, dict)]
    node_by_id = {str(item.get("id")): item for item in nodes}
    signatures: dict[str, str] = {}
    for node_id, node in node_by_id.items():
        caps = sorted(str(item) for item in (node.get("metadata") or {}).get("required_capabilities") or [])
        signatures[node_id] = f"{'+'.join(caps)}@{assignments.get(node_id, '')}"
    payload = {
        "mode": result.get("planning_mode"),
        "nodes": sorted(signatures.values()),
        "edges": sorted(
            (signatures.get(str(edge.get("from"))), signatures.get(str(edge.get("to"))))
            for edge in graph.get("edges") or []
            if isinstance(edge, dict)
        ),
    }
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()[:16]


def _group_summary(items: list[dict[str, Any]]) -> dict[str, Any]:
    successful = [item for item in items if item.get("status") == "completed"]
    return {
        "runs": len(items),
        "successful_runs": len(successful),
        "failed_runs": len(items) - len(successful),
        "average_score": _mean([float(item.get("total_score") or 0) for item in items]),
        "successful_average_score": _mean([
            float(item.get("total_score") or 0) for item in successful
        ]),
        "passed": sum(bool(item.get("case_pass")) for item in items),
        "pass_rate": _ratio(sum(bool(item.get("case_pass")) for item in items), len(items)),
        "planner_average_score": _mean([
            float(item.get("planner_quality_score") or 0)
            for item in items
            if item.get("planner_quality_score") is not None
        ]),
    }


def _is_model_planning_run(item: dict[str, Any]) -> bool:
    if "llm_expected" in item:
        return bool(item.get("llm_expected"))
    if item.get("planning_strategy") == "user_defined":
        return False
    return bool((item.get("reliability") or {}).get("llm_calls"))


def _normalize_values(
    values: list[str] | None,
    allowed: tuple[str, ...],
    label: str,
) -> list[str]:
    requested = {str(item).strip() for item in (values or allowed)}
    unknown = requested.difference(allowed)
    if unknown:
        raise ValueError(f"invalid_{label}:" + ",".join(sorted(unknown)))
    normalized = [item for item in allowed if item in requested]
    if not normalized:
        raise ValueError(f"{label}_required")
    return normalized


def _overview(job: dict[str, Any]) -> dict[str, Any]:
    return {
        key: job.get(key)
        for key in (
            "id", "job_type", "status", "model", "evaluation_schema_version",
            "golden_suite_hash", "difficulties", "dataset_splits", "repeats",
            "concurrency", "total_runs", "completed_runs", "created_at",
            "started_at", "completed_at", "current", "summary", "error",
        )
    }


def _atomic_json(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def _now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _error(exc: BaseException) -> str:
    detail = str(exc).strip()
    return f"{type(exc).__name__}: {detail}" if detail else type(exc).__name__


def _mean(values: list[float], *, digits: int = 1) -> float:
    return round(sum(values) / len(values), digits) if values else 0


def _stddev(values: list[float]) -> float:
    return round(pstdev(values), 2) if len(values) >= 2 else 0


def _ratio(numerator: int, denominator: int) -> float:
    return round(numerator / denominator, 4) if denominator else 0


def _percentile(values: list[float], ratio: float) -> float:
    ordered = sorted(values)
    if not ordered:
        return 0
    index = max(0, min(len(ordered) - 1, int((len(ordered) - 1) * ratio + 0.9999)))
    return ordered[index]


__all__ = ["TaskGraphBatchEvaluationManager", "aggregate_task_graph_results"]
