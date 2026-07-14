from __future__ import annotations

import asyncio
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
from .evaluation import evaluate_case, resolve_pending_candidate_for_track
from .presets import list_presets, load_evaluation_contract, load_preset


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
        normalized_difficulties = _normalize_difficulties(difficulties)
        repeats = max(1, min(int(repeats or 1), 5))
        available = self.preset_lister("golden")
        selected_ids = set(case_ids or [])
        selected = [
            item
            for item in available
            if item.get("difficulty") in normalized_difficulties
            and (not selected_ids or item.get("id") in selected_ids)
        ]
        if not selected:
            raise ValueError("no_golden_cases_selected")
        unknown_ids = selected_ids.difference(str(item.get("id")) for item in available)
        if unknown_ids:
            raise ValueError(f"unknown_golden_cases:{','.join(sorted(unknown_ids))}")

        # Validate provider/model availability before a potentially long job is queued.
        probe = self.engine_factory(group_members=[])
        probe.set_model(model)

        job_id = f"{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}_{uuid.uuid4().hex[:8]}"
        now = _now()
        job = {
            "id": job_id,
            "status": "queued",
            "model": model,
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
            "repeat_index": repeat_index,
            "run_number": run_number,
            "message_index": 0,
            "total_messages": len(messages),
        }
        job["current"] = progress
        self._persist_job(job)

        engine = self.engine_factory(group_members=case.get("group_members") or [])
        engine.set_model(str(job["model"]))
        human_actions: list[dict[str, Any]] = []
        case_error: str | None = None
        try:
            for message_index, message in enumerate(messages, start=1):
                if str(job["id"]) in self._cancel_requested:
                    raise _BatchCancelled
                await engine.ingest_message(
                    {
                        **message,
                        "groupId": case_id,
                    },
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

        snapshot = _compact_snapshot(engine.snapshot())
        evaluation = self.evaluator(
            case,
            snapshot,
            self.contract_loader(case_id),
        )
        duration_ms = int(round((time.perf_counter() - started) * 1000))
        calls = snapshot.get("llm_calls") or snapshot.get("llmCalls") or []
        reliability = _call_reliability(calls)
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
            "repeat_index": repeat_index,
            "status": "failed" if case_error else "completed",
            "error": case_error,
            "total_score": float(evaluation.get("total_score") or 0),
            "case_pass": bool(evaluation.get("case_pass")) and not case_error and model_run_valid,
            "quality_case_pass": bool(evaluation.get("case_pass")) and not case_error,
            "model_run_valid": model_run_valid,
            "failure_reasons": failure_reasons,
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
                "status": job["status"],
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

    reliability_items = [item.get("reliability") or {} for item in results]
    llm_calls = sum(int(item.get("llm_calls") or 0) for item in reliability_items)
    total_tokens = sum(int(item.get("total_tokens") or 0) for item in reliability_items)
    fallback_calls = sum(int(item.get("fallback_calls") or 0) for item in reliability_items)
    failed_calls = sum(int(item.get("failed_calls") or 0) for item in reliability_items)
    retries = sum(int(item.get("retry_count") or 0) for item in reliability_items)
    latencies = [
        float(latency)
        for item in reliability_items
        for latency in item.get("latencies_ms") or []
    ]
    failure_reason_counts: dict[str, int] = {}
    for item in results:
        for reason in item.get("failure_reasons") or []:
            failure_reason_counts[str(reason)] = failure_reason_counts.get(str(reason), 0) + 1

    return {
        "total_runs": total_runs,
        "completed_runs": len(results),
        "scored_runs": len(scored),
        "valid_model_runs": len(valid_model_runs),
        "failed_runs": failed_runs,
        "remaining_runs": max(0, total_runs - len(results)),
        "average_score": _mean(scores),
        "valid_model_average_score": _mean([
            float(item.get("total_score") or 0) for item in valid_model_runs
        ]),
        "min_score": round(min(scores), 1) if scores else 0,
        "max_score": round(max(scores), 1) if scores else 0,
        "passed_runs": passed,
        "pass_rate": _ratio(passed, len(scored)),
        "valid_model_pass_rate": _ratio(
            sum(bool(item.get("case_pass")) for item in valid_model_runs),
            len(valid_model_runs),
        ),
        "failure_reason_counts": failure_reason_counts,
        "by_difficulty": by_difficulty,
        "sections": sections,
        "operational": {
            "llm_calls": llm_calls,
            "total_tokens": total_tokens,
            "tokens_per_call": round(total_tokens / llm_calls, 1) if llm_calls else 0,
            "fallback_calls": fallback_calls,
            "fallback_rate": _ratio(fallback_calls, llm_calls),
            "failed_calls": failed_calls,
            "failed_call_rate": _ratio(failed_calls, llm_calls),
            "retry_count": retries,
            "latency_p50_ms": round(median(latencies), 1) if latencies else 0,
            "latency_p95_ms": round(_percentile(latencies, 0.95), 1) if latencies else 0,
            "duration_ms": sum(int(item.get("duration_ms") or 0) for item in results),
        },
    }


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
    candidate_id, match_score = resolve_pending_candidate_for_track(track, engine.snapshot())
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
    latencies = [float(item.get("latency_ms") or 0) for item in calls]
    fallback_calls = sum(
        bool(item.get("used_mock") or item.get("usedMock") or item.get("fallback_from"))
        for item in calls
    )
    failed_calls = sum(bool(item.get("call_failed") or item.get("callFailed")) for item in calls)
    return {
        "llm_calls": len(calls),
        "total_tokens": sum(int(item.get("total_tokens") or 0) for item in calls),
        "fallback_calls": fallback_calls,
        "failed_calls": failed_calls,
        "model_run_valid": fallback_calls == 0 and failed_calls == 0,
        "retry_count": sum(int(item.get("retry_count") or item.get("retryCount") or 0) for item in calls),
        "latencies_ms": latencies,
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


def _job_overview(job: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": job.get("id"),
        "status": job.get("status"),
        "model": job.get("model"),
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
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    temporary.replace(path)


def _now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _error_message(exc: BaseException) -> str:
    detail = str(exc).strip()
    return f"{type(exc).__name__}: {detail}" if detail else type(exc).__name__


def _mean(values: list[float]) -> float:
    return round(sum(values) / len(values), 1) if values else 0


def _ratio(numerator: int, denominator: int) -> float:
    return round(numerator / denominator, 4) if denominator else 0


def _percentile(values: list[float], ratio: float) -> float:
    if not values:
        return 0
    ordered = sorted(values)
    index = max(0, math.ceil(len(ordered) * ratio) - 1)
    return ordered[index]
