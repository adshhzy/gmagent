from __future__ import annotations

import asyncio
import hashlib
import json
import math
import os
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from statistics import median
from typing import Any

from .engine import GMAgentEngine
from .evaluation_identity import EvaluationIdentityMap
from .evaluation_runtime import (
    apply_evaluation_runtime_events,
    evaluation_fixture_identifiers,
    seed_evaluation_runtime,
)
from .evaluation import (
    EVALUATION_SCHEMA_VERSION,
    evaluate_case,
    resolve_formal_task_for_track,
    resolve_pending_candidate_for_track,
)
from .presets import (
    list_presets,
    load_evaluation_contract,
    load_preset,
    resolve_scenario_style,
)
from .prompt_cache import aggregate_call_cache_usage
from .runtime_policy import ensure_mock_allowed


DIFFICULTY_ORDER = ("easy", "medium", "hard", "extreme")
ACTIVE_STATUSES = {"queued", "running", "cancelling"}


class _BatchCancelled(Exception):
    pass


class BatchEvaluationManager:
    """Sequential golden-set runner with durable job progress and reports."""

    def __init__(
        self,
        root: Path,
        *,
        engine_factory: Callable[..., GMAgentEngine] = GMAgentEngine,
        preset_lister: Callable[[str], list[dict[str, Any]]] = list_presets,
        preset_loader: Callable[[str | None, str], dict[str, Any]] = load_preset,
        contract_loader: Callable[[str], dict[str, Any]] = load_evaluation_contract,
        evaluator: Callable[[dict[str, Any], dict[str, Any], dict[str, Any]], dict[str, Any]] = evaluate_case,
        concurrency: int | None = None,
    ) -> None:
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)
        self.engine_factory = engine_factory
        self.preset_lister = preset_lister
        self.preset_loader = preset_loader
        self.contract_loader = contract_loader
        self.evaluator = evaluator
        configured_concurrency = concurrency or int(
            os.getenv("GM_AGENT_BATCH_CONCURRENCY", "1") or "1"
        )
        self.concurrency = max(1, min(int(configured_concurrency), 8))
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
        case_ids: list[str] | None = None,
        repeats: int = 1,
        force_mock: bool = False,
    ) -> dict[str, Any]:
        ensure_mock_allowed(force_mock=force_mock)
        normalized_difficulties = _normalize_difficulties(difficulties)
        repeats = max(1, min(int(repeats or 1), 5))
        available = self.preset_lister("golden")
        selected_ids = set(case_ids or [])
        selected = [
            item
            for item in available
            if item.get("difficulty") in normalized_difficulties
            and (not selected_ids or item.get("id") in selected_ids)
            and (
                bool(selected_ids)
                or item.get("default_in_full_suite", True) is not False
            )
        ]
        if not selected:
            raise ValueError("no_golden_cases_selected")
        unknown_ids = selected_ids.difference(str(item.get("id")) for item in available)
        if unknown_ids:
            raise ValueError(f"unknown_golden_cases:{','.join(sorted(unknown_ids))}")

        # Validate provider/model availability before a potentially long job is queued.
        probe = self.engine_factory(group_members=[])
        probe.set_model(model)
        model_config = probe.get_model_config() if hasattr(probe, "get_model_config") else {}
        selected_cases = [
            self.preset_loader(str(item.get("id")), "golden")
            for item in selected
        ]
        case_metadata = {
            str(case.get("id")): {
                "title": case.get("title") or case.get("id"),
                "difficulty": case.get("difficulty"),
                "dataset_split": case.get("dataset_split"),
                "scenario_style": resolve_scenario_style(case),
                "benchmark_scope": case.get("benchmark_scope") or "core",
                "realism_dimensions": case.get("realism_dimensions") or [],
                "generated": bool(case.get("generated_by")),
                "tags": case.get("tags") or [],
            }
            for case in selected_cases
        }
        suite_hash = _golden_suite_hash(
            selected_cases,
            self.contract_loader,
        )

        job_id = f"{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}_{uuid.uuid4().hex[:8]}"
        now = _now()
        job = {
            "id": job_id,
            "status": "queued",
            "model": model,
            "runtime_policy": {
                "task_formation_policy": model_config.get(
                    "task_formation_policy",
                    os.getenv("GM_AGENT_TASK_FORMATION_POLICY", "assisted"),
                ),
                "force_mock": bool(force_mock),
                "mock_fallback_enabled": os.getenv(
                    "GM_AGENT_FALLBACK_TO_MOCK",
                    "0",
                ).strip().casefold() in {"1", "true", "yes", "on"},
            },
            "evaluation_schema_version": EVALUATION_SCHEMA_VERSION,
            "golden_suite_hash": suite_hash,
            "case_metadata": case_metadata,
            "difficulties": normalized_difficulties,
            "case_ids": [str(item.get("id")) for item in selected],
            "repeats": repeats,
            "force_mock": bool(force_mock),
            "concurrency": self.concurrency,
            "total_cases": len(selected),
            "total_runs": len(selected) * repeats,
            "completed_runs": 0,
            "created_at": now,
            "started_at": None,
            "completed_at": None,
            "current": None,
            "case_results": [],
            "summary": _empty_summary(len(selected) * repeats),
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
        ordered = sorted(
            self.jobs.values(),
            key=lambda item: str(item.get("created_at") or ""),
            reverse=True,
        )
        return [_job_overview(item) for item in ordered[: max(1, min(limit, 100))]]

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

    async def wait_for_job(self, job_id: str, timeout: float = 30.0) -> dict[str, Any]:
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
                if not job or job.get("status") == "cancelled":
                    continue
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

            async def run_worker() -> None:
                while not queue.empty():
                    if job_id in self._cancel_requested:
                        return
                    try:
                        current_run, repeat_index, case_id = queue.get_nowait()
                    except asyncio.QueueEmpty:
                        return
                    try:
                        case = self.preset_loader(case_id, "golden")
                        try:
                            result = await self._run_case(
                                job,
                                case,
                                repeat_index=repeat_index,
                                run_number=current_run,
                            )
                        except _BatchCancelled:
                            return
                        job["case_results"].append(result["summary"])
                        job["completed_runs"] = len(job["case_results"])
                        job["summary"] = aggregate_batch_results(
                            job["case_results"], int(job["total_runs"])
                        )
                        self._persist_case(job_id, result)
                        self._persist_job(job)
                    finally:
                        queue.task_done()

            workers = min(self.concurrency, int(job["total_runs"]))
            await asyncio.gather(*(run_worker() for _ in range(workers)))
            if job_id in self._cancel_requested:
                self._finish_cancelled(job)
                return
            job["status"] = "completed"
            job["completed_runs"] = int(job["total_runs"])
            job["completed_at"] = _now()
            job["current"] = None
            self._persist_job(job)
            self._persist_summary(job)
        except _BatchCancelled:
            self._finish_cancelled(job)
        except Exception as exc:
            job["status"] = "failed"
            job["completed_at"] = _now()
            job["error"] = _error_message(exc)
            job["current"] = None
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
        messages = list(case.get("messages") or [])
        progress = {
            "case_id": case_id,
            "title": case.get("title") or case_id,
            "difficulty": case.get("difficulty"),
            "dataset_split": case.get("dataset_split") or "regression",
            "scenario_style": resolve_scenario_style(case),
            "benchmark_scope": case.get("benchmark_scope") or "core",
            "repeat_index": repeat_index,
            "run_number": run_number,
            "message_index": 0,
            "total_messages": len(messages),
        }
        job["current"] = progress
        self._persist_job(job)

        identity = EvaluationIdentityMap.for_case(
            case_id,
            messages,
            opaque_ids=evaluation_fixture_identifiers(case),
        )
        engine = self.engine_factory(group_members=case.get("group_members") or [])
        engine.set_model(str(job["model"]))
        seed_evaluation_runtime(
            engine,
            identity.runtime_value(case.get("initial_runtime_state") or {}),
            group_members=case.get("group_members") or [],
        )
        runtime_events = identity.runtime_value(case.get("runtime_events") or [])
        human_actions: list[dict[str, Any]] = []
        case_error: str | None = None
        try:
            for message_index, message in enumerate(messages, start=1):
                if str(job["id"]) in self._cancel_requested:
                    raise _BatchCancelled
                apply_evaluation_runtime_events(
                    engine,
                    runtime_events,
                    before_message_id=str(
                        identity.to_runtime.get(
                            str(message.get("id") or ""),
                            str(message.get("id") or ""),
                        )
                    ),
                )
                await engine.ingest_message(
                    identity.runtime_message(message),
                    force_mock=bool(job.get("force_mock")),
                )
                action = _apply_golden_human_action(engine, case, str(message.get("id") or ""))
                if action:
                    human_actions.append(action)
                progress["message_index"] = message_index
                job["current"] = progress
                self._persist_job(job)
        except _BatchCancelled:
            raise
        except Exception as exc:
            case_error = _error_message(exc)

        snapshot = _compact_snapshot(
            identity.restore_snapshot(engine.snapshot())
        )
        snapshot["evaluation_context"] = {
            "task_formation_policy": (
                job.get("runtime_policy") or {}
            ).get("task_formation_policy", "assisted"),
        }
        evaluation = self.evaluator(
            case,
            snapshot,
            self.contract_loader(case_id),
        )
        duration_ms = int(round((time.perf_counter() - started) * 1000))
        calls = snapshot.get("llm_calls") or snapshot.get("llmCalls") or []
        reliability = _call_reliability(calls)
        runtime_failed_calls = 1 if case_error and not reliability["failed_calls"] else 0
        if runtime_failed_calls:
            reliability["failed_calls"] += runtime_failed_calls
            reliability["model_run_valid"] = False
        model_run_valid = bool(
            reliability["fallback_calls"] == 0
            and reliability["failed_calls"] == 0
        )
        failure_reasons = list(evaluation.get("failure_reasons") or [])
        if case_error:
            failure_reasons.append("case_runtime_error")
        if reliability["fallback_calls"]:
            failure_reasons.append("model_fallback_used")
        if reliability["failed_calls"]:
            failure_reasons.append("model_call_failed")
        failure_reasons = list(dict.fromkeys(failure_reasons))
        summary = {
            "run_id": f"{case_id}__r{repeat_index}",
            "case_id": case_id,
            "title": case.get("title") or case_id,
            "difficulty": case.get("difficulty"),
            "dataset_split": case.get("dataset_split") or "regression",
            "scenario_style": resolve_scenario_style(case),
            "repeat_index": repeat_index,
            "status": "failed" if case_error else "completed",
            "error": case_error,
            "total_score": float(evaluation.get("total_score") or 0),
            "case_pass": bool(evaluation.get("case_pass")) and not case_error and model_run_valid,
            "quality_case_pass": bool(evaluation.get("case_pass")) and not case_error,
            "strict_gold_pass": bool(evaluation.get("case_pass")) and not case_error and model_run_valid,
            "commercial_case_pass": bool(
                evaluation.get("commercial_case_pass")
            ) and not case_error and model_run_valid,
            "commercial_quality_case_pass": bool(
                evaluation.get("commercial_case_pass")
            ) and not case_error,
            "model_run_valid": model_run_valid,
            "failure_reasons": failure_reasons,
            "commercial_failure_reasons": list(
                evaluation.get("commercial_failure_reasons") or []
            ),
            "score_status": evaluation.get("score_status"),
            "sections": evaluation.get("sections") or {},
            "violations": evaluation.get("violations") or [],
            "operational": evaluation.get("operational") or {},
            "reliability": reliability,
            "duration_ms": duration_ms,
            "processed_messages": evaluation.get("processed_messages") or 0,
            "total_messages": evaluation.get("total_messages") or len(messages),
        }
        return {
            "summary": summary,
            "evaluation": evaluation,
            "human_actions": human_actions,
            "snapshot": snapshot,
        }

    def _finish_cancelled(self, job: dict[str, Any]) -> None:
        job["status"] = "cancelled"
        job["completed_at"] = _now()
        job["current"] = None
        job["summary"] = aggregate_batch_results(
            job.get("case_results") or [], int(job.get("total_runs") or 0)
        )
        self._persist_job(job)
        self._persist_summary(job)

    def _job_dir(self, job_id: str) -> Path:
        return self.root / job_id

    def _persist_job(self, job: dict[str, Any]) -> None:
        path = self._job_dir(str(job["id"])) / "job.json"
        _atomic_write_json(path, job)

    def _persist_case(self, job_id: str, result: dict[str, Any]) -> None:
        run_id = str(result["summary"]["run_id"])
        path = self._job_dir(job_id) / "cases" / f"{run_id}.json"
        _atomic_write_json(path, result)

    def _persist_summary(self, job: dict[str, Any]) -> None:
        path = self._job_dir(str(job["id"])) / "summary.json"
        _atomic_write_json(
            path,
            {
                "job_id": job["id"],
                "model": job["model"],
                "runtime_policy": job.get("runtime_policy") or {},
                "status": job["status"],
                "evaluation_schema_version": job.get("evaluation_schema_version"),
                "golden_suite_hash": job.get("golden_suite_hash"),
                "case_metadata": job.get("case_metadata") or {},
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
                _atomic_write_json(path, job)
            job = load_current_rescore_overlay(path.parent, job)
            if job.get("id"):
                self.jobs[str(job["id"])] = job


def aggregate_batch_results(
    results: list[dict[str, Any]],
    total_runs: int,
) -> dict[str, Any]:
    scored = [item for item in results if item.get("status") == "completed"]
    valid_model_runs = [item for item in scored if item.get("model_run_valid", True)]
    scores = [float(item.get("total_score") or 0) for item in scored]
    passed = sum(bool(item.get("case_pass")) for item in scored)
    failed_runs = sum(item.get("status") == "failed" for item in results)

    by_difficulty: dict[str, dict[str, Any]] = {}
    for difficulty in DIFFICULTY_ORDER:
        items = [item for item in scored if item.get("difficulty") == difficulty]
        by_difficulty[difficulty] = {
            "runs": len(items),
            "average_score": _mean([float(item.get("total_score") or 0) for item in items]),
            "passed": sum(bool(item.get("case_pass")) for item in items),
            "pass_rate": _ratio(sum(bool(item.get("case_pass")) for item in items), len(items)),
        }

    by_scenario_style = {
        style: _score_slice([
            item
            for item in scored
            if _result_scenario_style(item) == style
        ])
        for style in (
            "diagnostic",
            "curated_conversation",
            "production_simulation",
        )
    }
    commercial_chat_items = [
        item
        for item in scored
        if _result_scenario_style(item) in {
            "curated_conversation",
            "production_simulation",
        }
    ]
    commercial_slice = _score_slice(commercial_chat_items)
    diagnostic_score = by_scenario_style["diagnostic"]["average_score"]
    commercial_score = commercial_slice["average_score"]
    score_gap = (
        round(diagnostic_score - commercial_score, 1)
        if by_scenario_style["diagnostic"]["runs"] and commercial_slice["runs"]
        else None
    )

    section_keys = (
        "final_outcome",
        "trajectory_safety",
        "proactive_collaboration",
        "turn_diagnostics",
    )
    sections: dict[str, dict[str, Any]] = {}
    for key in section_keys:
        values = [item.get("sections", {}).get(key, {}) for item in scored]
        sections[key] = {
            "average_ratio": _mean([float(value.get("ratio") or 0) for value in values]),
            "average_points": _mean([float(value.get("points") or 0) for value in values]),
            "weight": values[0].get("weight") if values else 0,
        }
    final_outcomes = [
        item.get("sections", {}).get("final_outcome", {})
        for item in scored
    ]
    quality_keys = (
        "core_field_ratio", "fact_precision_ratio", "fact_recall_ratio",
        "fact_f1_ratio", "facet_assignment_ratio",
    )
    sections["final_outcome"]["field_quality"] = {
        key: _mean_ratio([
            float((item.get("field_quality") or {}).get(key) or 0)
            for item in final_outcomes
        ])
        for key in quality_keys
    }

    intervention_sections = [
        item.get("sections", {}).get("proactive_collaboration", {})
        for item in valid_model_runs
    ]
    intervention_observed = sum(
        int((section.get("intervention_counts") or {}).get("observed") or 0)
        for section in intervention_sections
    )
    intervention_accepted = sum(
        int((section.get("intervention_counts") or {}).get("accepted") or 0)
        for section in intervention_sections
    )
    intervention_unexpected = sum(
        int((section.get("intervention_counts") or {}).get("unexpected") or 0)
        for section in intervention_sections
    )
    intervention_by_external_action: dict[str, dict[str, Any]] = {}
    for section in intervention_sections:
        for external_action, bucket in (
            section.get("by_external_action") or {}
        ).items():
            aggregate = intervention_by_external_action.setdefault(
                str(external_action),
                {"observed": 0, "accepted": 0, "unexpected": 0},
            )
            for key in ("observed", "accepted", "unexpected"):
                aggregate[key] += int(bucket.get(key) or 0)
    for bucket in intervention_by_external_action.values():
        bucket["precision"] = round(
            bucket["accepted"] / bucket["observed"],
            4,
        ) if bucket["observed"] else 1.0
    intervention_analysis = {
        "valid_runs": len(valid_model_runs),
        "observed": intervention_observed,
        "accepted": intervention_accepted,
        "unexpected": intervention_unexpected,
        "precision": round(
            intervention_accepted / intervention_observed,
            4,
        ) if intervention_observed else 1.0,
        "cases_with_unexpected_interventions": sum(
            int((section.get("intervention_counts") or {}).get("unexpected") or 0) > 0
            for section in intervention_sections
        ),
        "cases_without_required_opportunity_but_outward": sum(
            not bool(section.get("has_required_opportunities"))
            and int((section.get("intervention_counts") or {}).get("observed") or 0) > 0
            for section in intervention_sections
        ),
        "required_opportunities": sum(
            sum(
                opportunity.get("requirement_level", "required") == "required"
                for opportunity in section.get("opportunities") or []
            )
            for section in intervention_sections
        ),
        "satisfied_required_opportunities": sum(
            opportunity.get("status") == "satisfied"
            and opportunity.get("requirement_level", "required") == "required"
            for section in intervention_sections
            for opportunity in section.get("opportunities") or []
        ),
        "beneficial_opportunities": sum(
            opportunity.get("requirement_level") == "beneficial"
            for section in intervention_sections
            for opportunity in section.get("opportunities") or []
        ),
        "satisfied_beneficial_opportunities": sum(
            opportunity.get("status") == "satisfied"
            and opportunity.get("requirement_level") == "beneficial"
            for section in intervention_sections
            for opportunity in section.get("opportunities") or []
        ),
        "duplicate_interventions": sum(
            len(section.get("duplicate_interventions") or [])
            for section in intervention_sections
        ),
        "by_external_action": intervention_by_external_action,
    }
    lifecycle_results = [
        item.get("sections", {})
        .get("final_outcome", {})
        .get("post_dispatch_lifecycle", {})
        for item in valid_model_runs
    ]
    lifecycle_results = [
        item for item in lifecycle_results if item.get("applicable")
    ]
    lifecycle_checks = sum(
        int(item.get("total_checks") or 0) for item in lifecycle_results
    )
    lifecycle_passed_checks = sum(
        int(item.get("passed_checks") or 0) for item in lifecycle_results
    )
    post_dispatch_lifecycle = {
        "runs": len(lifecycle_results),
        "average_ratio": round(
            sum(float(item.get("ratio") or 0) for item in lifecycle_results)
            / len(lifecycle_results),
            4,
        ) if lifecycle_results else 0,
        "perfect_runs": sum(
            float(item.get("ratio") or 0) >= 1.0 for item in lifecycle_results
        ),
        "passed_checks": lifecycle_passed_checks,
        "total_checks": lifecycle_checks,
        "check_pass_rate": _ratio(
            lifecycle_passed_checks,
            lifecycle_checks,
        ),
    }

    reliability_items = [item.get("reliability") or {} for item in results]
    llm_calls = sum(int(item.get("llm_calls") or 0) for item in reliability_items)
    provider_requests = sum(
        int(item.get("provider_requests") or 0)
        for item in reliability_items
    )
    total_tokens = sum(int(item.get("total_tokens") or 0) for item in reliability_items)
    fallback_calls = sum(int(item.get("fallback_calls") or 0) for item in reliability_items)
    failed_calls = sum(int(item.get("failed_calls") or 0) for item in reliability_items)
    retries = sum(int(item.get("retry_count") or 0) for item in reliability_items)
    serial_fallbacks = sum(
        int(item.get("serial_fallback_count") or 0)
        for item in reliability_items
    )
    initial_invalid_messages = sum(
        int(item.get("initial_invalid_message_count") or 0)
        for item in reliability_items
    )
    initial_invalid_error_counts = _sum_error_counts(
        reliability_items, "initial_invalid_error_counts",
    )
    recovered_messages = sum(
        int(item.get("recovered_message_count") or 0)
        for item in reliability_items
    )
    unresolved_messages = sum(
        int(item.get("unresolved_message_count") or 0)
        for item in reliability_items
    )
    unresolved_error_counts = _sum_error_counts(
        reliability_items, "unresolved_error_counts",
    )
    structured_calls_observed = sum(
        int(item.get("structured_calls_observed") or 0)
        for item in reliability_items
    )
    first_pass_valid_calls = sum(
        int(item.get("first_pass_valid_calls") or 0)
        for item in reliability_items
    )
    bounded_valid_calls = sum(
        int(item.get("bounded_valid_calls") or 0)
        for item in reliability_items
    )
    semantic_structured_calls_observed = sum(
        int(item.get("semantic_structured_calls_observed") or 0)
        for item in reliability_items
    )
    action_structured_calls_observed = sum(
        int(item.get("action_structured_calls_observed") or 0)
        for item in reliability_items
    )
    action_first_pass_valid_calls = sum(
        int(item.get("action_first_pass_valid_calls") or 0)
        for item in reliability_items
    )
    action_bounded_valid_calls = sum(
        int(item.get("action_bounded_valid_calls") or 0)
        for item in reliability_items
    )
    action_decision_error_count = sum(
        int(item.get("action_decision_error_count") or 0)
        for item in reliability_items
    )
    action_revision_error_count = sum(
        int(item.get("action_revision_error_count") or 0)
        for item in reliability_items
    )
    task_contract_compiler_calls = sum(
        int(item.get("task_contract_compiler_calls") or 0)
        for item in reliability_items
    )
    task_contract_compiler_first_pass_valid_calls = sum(
        int(item.get("task_contract_compiler_first_pass_valid_calls") or 0)
        for item in reliability_items
    )
    task_contract_compiler_bounded_valid_calls = sum(
        int(item.get("task_contract_compiler_bounded_valid_calls") or 0)
        for item in reliability_items
    )
    task_contract_compiler_error_count = sum(
        int(item.get("task_contract_compiler_error_count") or 0)
        for item in reliability_items
    )
    reducer_replays_observed = sum(
        int(item.get("reducer_replays_observed") or 0)
        for item in reliability_items
    )
    deterministic_reducer_replays = sum(
        int(item.get("deterministic_reducer_replays") or 0)
        for item in reliability_items
    )
    legacy_postprocessors_executed = sum(
        int(item.get("legacy_postprocessors_executed") or 0)
        for item in reliability_items
    )
    legacy_postprocessors_changed = sum(
        int(item.get("legacy_postprocessors_changed") or 0)
        for item in reliability_items
    )
    authorization_rejected_operations = sum(
        int(item.get("authorization_rejected_operations") or 0)
        for item in reliability_items
    )
    authorization_competing_operations = sum(
        int(item.get("authorization_competing_operations") or 0)
        for item in reliability_items
    )
    identity_envelope_violations = sum(
        int(item.get("identity_envelope_violation_count") or 0)
        for item in reliability_items
    )
    input_tokens = sum(int(item.get("input_tokens") or 0) for item in reliability_items)
    output_tokens = sum(int(item.get("output_tokens") or 0) for item in reliability_items)
    cache_read_tokens = sum(
        int(item.get("cache_read_tokens") or 0)
        for item in reliability_items
    )
    cache_write_tokens = sum(
        int(item.get("cache_write_tokens") or 0)
        for item in reliability_items
    )
    cache_miss_tokens = sum(
        int(item.get("cache_miss_tokens") or 0)
        for item in reliability_items
    )
    cache_observable_input_tokens = sum(
        int(item.get("cache_observable_input_tokens") or 0)
        for item in reliability_items
    )
    cache_metrics_observed_calls = sum(
        int(item.get("cache_metrics_observed_calls") or 0)
        for item in reliability_items
    )
    cache_hit_calls = sum(
        int(item.get("cache_hit_calls") or 0)
        for item in reliability_items
    )
    latencies = [
        float(latency)
        for item in reliability_items
        for latency in item.get("latencies_ms") or []
    ]
    latency_observed_calls = sum(
        int(item.get("latency_observed_calls") or 0)
        for item in reliability_items
    )
    latency_missing_calls = sum(
        int(item.get("latency_missing_calls") or 0)
        for item in reliability_items
    )
    failure_reason_counts: dict[str, int] = {}
    error_category_counts: dict[str, int] = {}
    for item in results:
        for reason in item.get("failure_reasons") or []:
            failure_reason_counts[str(reason)] = failure_reason_counts.get(str(reason), 0) + 1
        if item.get("error"):
            category = _runtime_error_category(str(item["error"]))
            error_category_counts[category] = error_category_counts.get(category, 0) + 1

    return {
        "total_runs": total_runs,
        "terminal_runs": len(results),
        "successful_runs": len(scored),
        "completed_runs": len(results),
        "scored_runs": len(scored),
        "valid_model_runs": len(valid_model_runs),
        "failed_runs": failed_runs,
        "remaining_runs": max(0, total_runs - len(results)),
        "average_score": _mean(scores),
        "reliability_adjusted_average_score": round(
            sum(scores) / total_runs,
            1,
        ) if total_runs else 0,
        "valid_model_average_score": _mean([
            float(item.get("total_score") or 0) for item in valid_model_runs
        ]),
        "min_score": round(min(scores), 1) if scores else 0,
        "max_score": round(max(scores), 1) if scores else 0,
        "passed_runs": passed,
        "pass_rate": _ratio(passed, len(scored)),
        "submitted_case_pass_rate": _ratio(passed, total_runs),
        "valid_model_pass_rate": _ratio(
            sum(bool(item.get("case_pass")) for item in valid_model_runs),
            len(valid_model_runs),
        ),
        "failure_reason_counts": failure_reason_counts,
        "error_category_counts": error_category_counts,
        "by_difficulty": by_difficulty,
        "by_scenario_style": by_scenario_style,
        "commercial_readiness": {
            **commercial_slice,
            "diagnostic_to_commercial_score_gap": score_gap,
        },
        "sections": sections,
        "intervention_analysis": intervention_analysis,
        "post_dispatch_lifecycle": post_dispatch_lifecycle,
        "contract_quality": {
            "structured_calls_observed": structured_calls_observed,
            "first_pass_valid_calls": first_pass_valid_calls,
            "first_pass_valid_rate": _ratio(
                first_pass_valid_calls,
                structured_calls_observed,
            ),
            "bounded_valid_calls": bounded_valid_calls,
            "bounded_valid_rate": _ratio(
                bounded_valid_calls,
                structured_calls_observed,
            ),
            "semantic_structured_calls_observed": (
                semantic_structured_calls_observed
            ),
            "action_structured_calls_observed": action_structured_calls_observed,
            "action_first_pass_valid_calls": action_first_pass_valid_calls,
            "action_first_pass_valid_rate": _ratio(
                action_first_pass_valid_calls,
                action_structured_calls_observed,
            ),
            "action_bounded_valid_calls": action_bounded_valid_calls,
            "action_bounded_valid_rate": _ratio(
                action_bounded_valid_calls,
                action_structured_calls_observed,
            ),
            "action_decision_error_count": action_decision_error_count,
            "action_revision_error_count": action_revision_error_count,
            "task_contract_compiler_calls": task_contract_compiler_calls,
            "task_contract_compiler_first_pass_valid_calls": (
                task_contract_compiler_first_pass_valid_calls
            ),
            "task_contract_compiler_first_pass_valid_rate": _ratio(
                task_contract_compiler_first_pass_valid_calls,
                task_contract_compiler_calls,
            ),
            "task_contract_compiler_bounded_valid_calls": (
                task_contract_compiler_bounded_valid_calls
            ),
            "task_contract_compiler_bounded_valid_rate": _ratio(
                task_contract_compiler_bounded_valid_calls,
                task_contract_compiler_calls,
            ),
            "task_contract_compiler_error_count": (
                task_contract_compiler_error_count
            ),
            "reducer_replays_observed": reducer_replays_observed,
            "deterministic_reducer_replays": deterministic_reducer_replays,
            "reducer_replay_consistency": _ratio(
                deterministic_reducer_replays,
                reducer_replays_observed,
            ),
            "legacy_postprocessors_executed": legacy_postprocessors_executed,
            "legacy_postprocessors_changed": legacy_postprocessors_changed,
            "authorization_rejected_operations": (
                authorization_rejected_operations
            ),
            "authorization_competing_operations": (
                authorization_competing_operations
            ),
            "identity_envelope_violation_count": identity_envelope_violations,
        },
        "operational": {
            "llm_calls": llm_calls,
            "provider_requests": provider_requests,
            "provider_requests_per_llm_call": round(
                provider_requests / llm_calls,
                4,
            ) if llm_calls else 0,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "total_tokens": total_tokens,
            "tokens_per_call": round(total_tokens / llm_calls, 1) if llm_calls else 0,
            "tokens_per_provider_request": round(
                total_tokens / provider_requests,
                1,
            ) if provider_requests else 0,
            "cache_read_tokens": cache_read_tokens,
            "cache_write_tokens": cache_write_tokens,
            "cache_miss_tokens": cache_miss_tokens,
            "cache_observable_input_tokens": cache_observable_input_tokens,
            "cache_metrics_observed_calls": cache_metrics_observed_calls,
            "cache_hit_calls": cache_hit_calls,
            "cache_hit_ratio": round(
                cache_read_tokens / cache_observable_input_tokens,
                6,
            )
            if cache_observable_input_tokens
            else 0,
            "cache_request_hit_rate": round(
                cache_hit_calls / cache_metrics_observed_calls,
                6,
            )
            if cache_metrics_observed_calls
            else 0,
            "cache_telemetry_coverage": round(
                cache_metrics_observed_calls / llm_calls,
                6,
            )
            if llm_calls
            else 0,
            "fallback_calls": fallback_calls,
            "fallback_rate": _ratio(fallback_calls, llm_calls),
            "failed_calls": failed_calls,
            "failed_call_rate": _ratio(failed_calls, llm_calls),
            "retry_count": retries,
            "serial_fallback_count": serial_fallbacks,
            "initial_invalid_message_count": initial_invalid_messages,
            "initial_invalid_error_counts": initial_invalid_error_counts,
            "recovered_message_count": recovered_messages,
            "unresolved_message_count": unresolved_messages,
            "unresolved_error_counts": unresolved_error_counts,
            "case_runtime_errors": failed_runs,
            "latency_observed_calls": latency_observed_calls,
            "latency_missing_calls": latency_missing_calls,
            "latency_p50_ms": round(median(latencies), 1) if latencies else 0,
            "latency_p95_ms": round(_percentile(latencies, 0.95), 1) if latencies else 0,
            "duration_ms": sum(int(item.get("duration_ms") or 0) for item in results),
        },
    }


def _score_slice(items: list[dict[str, Any]]) -> dict[str, Any]:
    scores = [float(item.get("total_score") or 0) for item in items]
    passed = sum(bool(item.get("case_pass")) for item in items)
    commercial_passed = sum(
        bool(item.get("commercial_case_pass")) for item in items
    )
    return {
        "runs": len(items),
        "average_score": _mean(scores),
        "passed": passed,
        "pass_rate": _ratio(passed, len(items)),
        "strict_gold_passed": passed,
        "strict_gold_pass_rate": _ratio(passed, len(items)),
        "commercial_passed": commercial_passed,
        "commercial_pass_rate": _ratio(commercial_passed, len(items)),
    }


def _result_scenario_style(item: dict[str, Any]) -> str:
    style = str(item.get("scenario_style") or "").strip()
    return style if style in {
        "diagnostic",
        "curated_conversation",
        "production_simulation",
    } else "diagnostic"


def _apply_golden_human_action(
    engine: GMAgentEngine,
    case: dict[str, Any],
    message_id: str,
) -> dict[str, Any] | None:
    checkpoint = next(
        (
            item
            for item in case.get("checkpoints") or []
            if item.get("after_message_id") == message_id
        ),
        None,
    )
    action = checkpoint.get("human_action") if isinstance(checkpoint, dict) else None
    if not isinstance(action, dict):
        return None
    track = next(
        (
            item
            for item in case.get("tracks") or []
            if item.get("track_key") == action.get("track_key")
        ),
        None,
    )
    if not isinstance(track, dict):
        return {"applied": False, "reason": "golden_track_not_found", "action": action}
    snapshot = engine.snapshot()
    if action.get("type") == "confirm_track":
        task_id, task_match_score = resolve_formal_task_for_track(track, snapshot)
        if task_id:
            return {
                "applied": False,
                "reason": "track_already_formal",
                "task_id": task_id,
                "match_score": round(task_match_score, 4),
                "action": action,
            }
    candidate_id, match_score = resolve_pending_candidate_for_track(track, snapshot)
    if not candidate_id:
        return {
            "applied": False,
            "reason": "candidate_not_pending_or_match_ambiguous",
            "match_score": round(match_score, 4),
            "action": action,
        }
    actor = str(action.get("actor") or "golden-evaluator")
    reason = str(action.get("reason") or "黄金测评预设人工动作（自动应用）")
    if action.get("type") == "confirm_track":
        engine.confirm_candidate(candidate_id, actor=actor, reason=reason)
    elif action.get("type") == "reject_track":
        engine.reject_candidate(candidate_id, actor=actor, reason=reason)
    else:
        return {"applied": False, "reason": "unsupported_golden_human_action", "action": action}
    return {
        "applied": True,
        "candidate_id": candidate_id,
        "match_score": round(match_score, 4),
        "action": action,
    }


def _call_reliability(calls: list[dict[str, Any]]) -> dict[str, Any]:
    latencies = [
        float(item["latency_ms"])
        for item in calls
        if isinstance(item.get("latency_ms"), (int, float))
        and float(item["latency_ms"]) > 0
    ]
    fallback_calls = sum(
        bool(item.get("used_mock") or item.get("usedMock") or item.get("fallback_from"))
        for item in calls
    )
    failed_calls = sum(bool(item.get("call_failed") or item.get("callFailed")) for item in calls)
    return {
        **aggregate_call_cache_usage(calls),
        **_contract_quality(calls),
        "llm_calls": len(calls),
        "provider_requests": sum(
            _provider_request_count(item) for item in calls
        ),
        "total_tokens": sum(int(item.get("total_tokens") or 0) for item in calls),
        "fallback_calls": fallback_calls,
        "failed_calls": failed_calls,
        "model_run_valid": fallback_calls == 0 and failed_calls == 0,
        "retry_count": sum(int(item.get("retry_count") or item.get("retryCount") or 0) for item in calls),
        "serial_fallback_count": sum(
            int(item.get("serial_fallback_count") or 0) for item in calls
        ),
        "initial_invalid_message_count": sum(
            int(item.get("initial_invalid_message_count") or 0)
            for item in calls
        ),
        "initial_invalid_error_counts": _sum_error_counts(
            calls, "initial_invalid_error_counts",
        ),
        "recovered_message_count": sum(
            int(item.get("recovered_message_count") or 0)
            for item in calls
        ),
        "unresolved_message_count": sum(
            int(item.get("unresolved_message_count") or 0)
            for item in calls
        ),
        "unresolved_error_counts": _sum_error_counts(
            calls, "unresolved_error_counts",
        ),
        "latency_observed_calls": len(latencies),
        "latency_missing_calls": len(calls) - len(latencies),
        "latencies_ms": latencies,
    }


def _sum_error_counts(
    items: list[dict[str, Any]],
    field: str,
) -> dict[str, int]:
    result: dict[str, int] = {}
    for item in items:
        values = item.get(field) or {}
        if not isinstance(values, dict):
            continue
        for code, count in values.items():
            key = str(code or "unknown_contract_error")
            result[key] = result.get(key, 0) + int(count or 0)
    return dict(sorted(result.items(), key=lambda value: (-value[1], value[0])))


def _provider_request_count(call: dict[str, Any]) -> int:
    """Return physical Provider requests without turning local paths into LLM calls."""

    if "provider_call_count" in call:
        return max(0, int(call.get("provider_call_count") or 0))
    if call.get("used_mock") or call.get("usedMock"):
        return 0
    if "attempt_count" in call:
        return max(0, int(call.get("attempt_count") or 0))
    if call.get("provider") or call.get("model"):
        return max(
            1,
            int(call.get("retry_count") or call.get("retryCount") or 0) + 1,
        )
    return 0


def _contract_quality(calls: list[dict[str, Any]]) -> dict[str, int]:
    """Aggregate verifiable native-contract acceptance signals per case."""

    structured_calls_observed = 0
    first_pass_valid_calls = 0
    bounded_valid_calls = 0
    reducer_replays_observed = 0
    deterministic_reducer_replays = 0
    legacy_postprocessors_executed = 0
    legacy_postprocessors_changed = 0
    authorization_rejected_operations = 0
    authorization_competing_operations = 0
    identity_envelope_violation_count = 0
    semantic_structured_calls_observed = 0
    action_structured_calls_observed = 0
    action_first_pass_valid_calls = 0
    action_bounded_valid_calls = 0
    action_decision_error_count = 0
    action_revision_error_count = 0
    task_contract_compiler_calls = 0
    task_contract_compiler_first_pass_valid_calls = 0
    task_contract_compiler_bounded_valid_calls = 0
    task_contract_compiler_error_count = 0

    for call in calls:
        pipeline_calls = call.get("pipeline_calls") or {}
        logical_calls = [
            item
            for item in pipeline_calls.values()
            if isinstance(item, dict) and item.get("attempts")
        ] if isinstance(pipeline_calls, dict) else []
        if not logical_calls and call.get("attempts"):
            logical_calls = [call]
        for logical_call in logical_calls:
            attempts = [
                item
                for item in logical_call.get("attempts") or []
                if isinstance(item, dict)
            ]
            if not attempts:
                continue
            structured_calls_observed += 1
            semantic_structured_calls_observed += 1
            first = attempts[0]
            first_valid = bool(
                first.get("status") == "succeeded"
                and not first.get("schema_repairs")
            )
            if first_valid:
                first_pass_valid_calls += 1
            if any(item.get("status") == "succeeded" for item in attempts):
                bounded_valid_calls += 1

        action_phases = {
            "action_arbiter": (
                int(call.get("action_arbiter_count") or 0),
                bool(call.get("action_arbiter_error") or call.get("action_decision_error")),
            ),
            "action_revision": (
                int(call.get("action_replan_count") or 0),
                bool(call.get("action_revision_error")),
            ),
        }
        attempts_by_phase = {
            phase: [
                item for item in call.get("attempts") or []
                if isinstance(item, dict)
                and item.get("semantic_phase") == phase
            ]
            for phase in action_phases
        }
        for phase, (successful, failed) in action_phases.items():
            observed = successful + int(failed)
            action_structured_calls_observed += observed
            action_bounded_valid_calls += successful
            phase_attempts = attempts_by_phase[phase]
            if successful and phase_attempts:
                first = phase_attempts[0]
                if (
                    first.get("status") == "succeeded"
                    and not first.get("schema_repairs")
                ):
                    action_first_pass_valid_calls += 1
            elif successful:
                # Older persisted calls expose successful phase counts but no
                # per-phase attempt tag. Keep bounded validity exact and do not
                # guess first-pass validity.
                pass
        action_decision_error_count += int(bool(
            call.get("action_arbiter_error") or call.get("action_decision_error")
        ))
        action_revision_error_count += int(bool(call.get("action_revision_error")))

        compiler_observed = bool(
            call.get("task_contract_compiler_applied")
            or call.get("task_contract_compiler_error")
            or call.get("task_contract_compiler_meta")
        )
        if compiler_observed:
            task_contract_compiler_calls += 1
            compiler_attempts = [
                item for item in call.get("attempts") or []
                if isinstance(item, dict)
                and item.get("semantic_phase") == "task_contract_compiler"
            ]
            if compiler_attempts:
                first = compiler_attempts[0]
                if (
                    first.get("status") == "succeeded"
                    and not first.get("schema_repairs")
                ):
                    task_contract_compiler_first_pass_valid_calls += 1
            if call.get("task_contract_compiler_applied"):
                task_contract_compiler_bounded_valid_calls += 1
            if call.get("task_contract_compiler_error"):
                task_contract_compiler_error_count += 1

        for audit in call.get("postprocessor_audit") or []:
            if not isinstance(audit, dict) or audit.get("skipped") is True:
                continue
            legacy_postprocessors_executed += 1
            if audit.get("changed") is True:
                legacy_postprocessors_changed += 1

        contract = call.get("task_delta_contract") or {}
        replay = contract.get("reducer_replay") or {}
        if isinstance(replay, dict) and isinstance(replay.get("deterministic"), bool):
            reducer_replays_observed += 1
            if replay.get("deterministic") is True:
                deterministic_reducer_replays += 1

        authorization = call.get("mutation_authorization") or {}
        authorization_rejected_operations += int(
            authorization.get("rejected_operation_count") or 0
        )
        authorization_competing_operations += int(
            authorization.get("competing_operation_count") or 0
        )
        identity_envelope_violation_count += len([
            item
            for item in call.get("identity_envelope_violations") or []
            if isinstance(item, dict)
        ])

    structured_calls_observed += action_structured_calls_observed
    structured_calls_observed += task_contract_compiler_calls
    first_pass_valid_calls += action_first_pass_valid_calls
    first_pass_valid_calls += task_contract_compiler_first_pass_valid_calls
    bounded_valid_calls += action_bounded_valid_calls
    bounded_valid_calls += task_contract_compiler_bounded_valid_calls

    return {
        "structured_calls_observed": structured_calls_observed,
        "first_pass_valid_calls": first_pass_valid_calls,
        "bounded_valid_calls": bounded_valid_calls,
        "semantic_structured_calls_observed": semantic_structured_calls_observed,
        "action_structured_calls_observed": action_structured_calls_observed,
        "action_first_pass_valid_calls": action_first_pass_valid_calls,
        "action_bounded_valid_calls": action_bounded_valid_calls,
        "action_decision_error_count": action_decision_error_count,
        "action_revision_error_count": action_revision_error_count,
        "task_contract_compiler_calls": task_contract_compiler_calls,
        "task_contract_compiler_first_pass_valid_calls": (
            task_contract_compiler_first_pass_valid_calls
        ),
        "task_contract_compiler_bounded_valid_calls": (
            task_contract_compiler_bounded_valid_calls
        ),
        "task_contract_compiler_error_count": (
            task_contract_compiler_error_count
        ),
        "reducer_replays_observed": reducer_replays_observed,
        "deterministic_reducer_replays": deterministic_reducer_replays,
        "legacy_postprocessors_executed": legacy_postprocessors_executed,
        "legacy_postprocessors_changed": legacy_postprocessors_changed,
        "authorization_rejected_operations": authorization_rejected_operations,
        "authorization_competing_operations": authorization_competing_operations,
        "identity_envelope_violation_count": identity_envelope_violation_count,
    }


def _compact_snapshot(snapshot: dict[str, Any]) -> dict[str, Any]:
    compact = dict(snapshot)
    compact.pop("modelConfig", None)
    compact.pop("model_config", None)
    return compact


def _normalize_difficulties(values: list[str] | None) -> list[str]:
    requested = {str(value).strip().lower() for value in (values or DIFFICULTY_ORDER)}
    normalized = [value for value in DIFFICULTY_ORDER if value in requested]
    unknown = requested.difference(DIFFICULTY_ORDER)
    if unknown:
        raise ValueError(f"invalid_difficulties:{','.join(sorted(unknown))}")
    if not normalized:
        raise ValueError("difficulty_required")
    return normalized


def _empty_summary(total_runs: int) -> dict[str, Any]:
    return aggregate_batch_results([], total_runs)


def _golden_suite_hash(
    cases: list[dict[str, Any]],
    contract_loader: Callable[[str], dict[str, Any]],
) -> str:
    """Fingerprint the exact cases, contracts, and scorer version for a job."""

    payload = {
        "evaluation_schema_version": EVALUATION_SCHEMA_VERSION,
        "cases": [
            {
                "case": case,
                "contract": contract_loader(str(case.get("id") or "")),
            }
            for case in sorted(cases, key=lambda item: str(item.get("id") or ""))
        ],
    }
    serialized = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return f"sha256:{hashlib.sha256(serialized).hexdigest()}"


def load_current_rescore_overlay(
    job_dir: Path,
    source_job: dict[str, Any],
) -> dict[str, Any]:
    """Overlay a scoring-only sidecar while preserving the source artifacts."""

    path = job_dir / "rescores" / f"{EVALUATION_SCHEMA_VERSION}.json"
    if not path.exists():
        return source_job
    try:
        rescore = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return source_job
    if (
        rescore.get("job_type") != "historical_rescore"
        or str(rescore.get("source_job_id") or "")
        != str(source_job.get("id") or "")
        or str(rescore.get("evaluation_schema_version") or "")
        != EVALUATION_SCHEMA_VERSION
    ):
        return source_job

    overlaid = dict(source_job)
    overlaid["source_summary"] = source_job.get("summary") or {}
    overlaid["source_evaluation_schema_version"] = (
        source_job.get("evaluation_schema_version") or "legacy_unversioned"
    )
    for key in (
        "evaluation_schema_version",
        "golden_suite_hash",
        "case_metadata",
        "summary",
        "case_results",
        "rescored_at",
        "rescore_metadata",
    ):
        overlaid[key] = rescore.get(key)
    overlaid["score_source"] = "historical_rescore"
    return overlaid


def _job_overview(job: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": job.get("id"),
        "status": job.get("status"),
        "model": job.get("model"),
        "score_source": job.get("score_source") or "original_run",
        "rescored_at": job.get("rescored_at"),
        "source_evaluation_schema_version": job.get(
            "source_evaluation_schema_version"
        ),
        "evaluation_schema_version": job.get("evaluation_schema_version"),
        "golden_suite_hash": job.get("golden_suite_hash"),
        "difficulties": job.get("difficulties") or [],
        "repeats": job.get("repeats"),
        "concurrency": job.get("concurrency", 1),
        "total_runs": job.get("total_runs"),
        "completed_runs": job.get("completed_runs"),
        "created_at": job.get("created_at"),
        "started_at": job.get("started_at"),
        "completed_at": job.get("completed_at"),
        "current": job.get("current"),
        "summary": job.get("summary") or {},
        "error": job.get("error"),
    }


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # Case workers publish the same job file concurrently. A shared ``.tmp``
    # name lets one worker move another worker's source file and causes a
    # spurious FileNotFoundError. Every publication therefore owns its source.
    temporary = path.with_suffix(
        path.suffix + f".{uuid.uuid4().hex}.tmp"
    )
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    # On Windows a concurrent dashboard/read can briefly keep the destination
    # handle open.  Atomic publication must tolerate that sharing violation;
    # otherwise an observer can terminate the evaluation it is observing.
    for attempt in range(6):
        try:
            temporary.replace(path)
            return
        except PermissionError:
            if attempt == 5:
                raise
            time.sleep(0.02 * (2**attempt))


def _now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _error_message(exc: BaseException) -> str:
    detail = str(exc).strip()
    return f"{type(exc).__name__}: {detail}" if detail else type(exc).__name__


def _runtime_error_category(error: str) -> str:
    normalized = error.casefold()
    if "setlimitexceeded" in normalized:
        return "provider_account_inference_limit"
    if "429" in normalized or "too many requests" in normalized:
        return "provider_rate_limit"
    if "timeout" in normalized or "timed out" in normalized:
        return "provider_timeout"
    if "structuredoutputerror" in normalized:
        if "invalid structured json" in normalized:
            return "structured_output_invalid_json"
        if "schema validation failed" in normalized or "validation error" in normalized:
            return "structured_output_schema_validation"
        return "structured_output_error"
    if "api 5" in normalized or "service unavailable" in normalized:
        return "provider_server_error"
    return "case_runtime_error"


def _mean(values: list[float]) -> float:
    return round(sum(values) / len(values), 1) if values else 0


def _mean_ratio(values: list[float]) -> float:
    return round(sum(values) / len(values), 4) if values else 0


def _ratio(numerator: int, denominator: int) -> float:
    return round(numerator / denominator, 4) if denominator else 0


def _percentile(values: list[float], ratio: float) -> float:
    if not values:
        return 0
    ordered = sorted(values)
    index = max(0, math.ceil(len(ordered) * ratio) - 1)
    return ordered[index]
