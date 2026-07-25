from __future__ import annotations

import asyncio
import json
from pathlib import Path

from fastapi.testclient import TestClient

import server
from gmagent.task_graph_batch_evaluation import (
    SECTION_WEIGHTS,
    TaskGraphBatchEvaluationManager,
    aggregate_task_graph_results,
)
from gmagent.task_graph_historical_rescoring import rescore_task_graph_history
from gmagent.task_graph_golden import load_task_graph_case


def test_task_graph_batch_runs_and_persists_deterministic_case(tmp_path: Path) -> None:
    case = load_task_graph_case("tg_easy_user_defined_two_nodes")
    manager = TaskGraphBatchEvaluationManager(
        tmp_path,
        case_lister=lambda: [case],
        case_loader=lambda _case_id: load_task_graph_case(case["id"]),
        concurrency=2,
    )

    async def run():
        started = await manager.start_job(
            model="deepseek:deepseek-v4-pro",
            difficulties=["easy"],
            dataset_splits=["regression"],
            case_ids=[case["id"]],
            repeats=2,
        )
        return await manager.wait_for_job(started["id"])

    job = asyncio.run(run())

    assert job["status"] == "completed"
    assert job["completed_runs"] == 2
    assert job["summary"]["average_score"] == 100
    assert job["summary"]["pass_rate"] == 1
    assert job["summary"]["planner_quality_average"] is None
    assert job["summary"]["structural_consistency"] == 1
    assert job["summary"]["structural_consistency_available"] is True
    assert job["summary"]["operational"]["llm_calls"] == 0
    assert job["summary"]["by_strategy"]["user_defined"]["runs"] == 2
    assert len(list((tmp_path / job["id"] / "cases").glob("*.json"))) == 2
    persisted = json.loads(
        (tmp_path / job["id"] / "summary.json").read_text(encoding="utf-8")
    )
    assert persisted["golden_suite_hash"].startswith("sha256:")

    report = rescore_task_graph_history(tmp_path)
    assert report["job_count"] == 1
    rescored = json.loads(
        (tmp_path / job["id"] / "job.json").read_text(encoding="utf-8")
    )
    assert rescored["rescore_meta"]["no_model_rerun"] is True
    assert list((tmp_path / job["id"] / "rescore_history").glob("*/job.json"))


def test_failed_runs_remain_in_primary_score_and_pass_denominator() -> None:
    def result(
        *,
        status: str,
        score: float,
        passed: bool,
        signature: str,
    ) -> dict:
        return {
            "case_id": "same_case",
            "difficulty": "hard",
            "planning_strategy": "llm_planned",
            "planning_mode": "multi_agent_dag",
            "status": status,
            "total_score": score,
            "published_graph_score": score,
            "planner_quality_score": score,
            "planner_case_pass": passed,
            "case_pass": passed,
            "model_run_valid": status == "completed",
            "llm_expected": True,
            "structural_signature": signature,
            "sections": {
                key: {
                    "ratio": score / 100,
                    "points": score / 100 * weight,
                }
                for key, weight in SECTION_WEIGHTS.items()
            },
            "violations": [],
            "reliability": {
                "llm_calls": 1,
                "failed_calls": int(status == "failed"),
            },
        }

    summary = aggregate_task_graph_results(
        [
            result(status="completed", score=100, passed=True, signature="a"),
            result(status="failed", score=0, passed=False, signature="b"),
        ],
        2,
    )

    assert summary["average_score"] == 50
    assert summary["successful_average_score"] == 100
    assert summary["pass_rate"] == 0.5
    assert summary["successful_pass_rate"] == 1
    assert summary["failed_runs"] == 1
    assert summary["planner_quality_average"] == 50
    assert summary["structural_consistency"] == 0.5
    assert summary["repeat_score_stddev"] == 50


def test_single_repeat_does_not_claim_structural_consistency() -> None:
    summary = aggregate_task_graph_results(
        [{
            "case_id": "one",
            "difficulty": "easy",
            "planning_strategy": "llm_planned",
            "planning_mode": "single_agent",
            "status": "completed",
            "total_score": 100,
            "published_graph_score": 100,
            "planner_quality_score": 100,
            "planner_case_pass": True,
            "case_pass": True,
            "model_run_valid": True,
            "llm_expected": True,
            "structural_signature": "only",
            "sections": {
                key: {"ratio": 1, "points": weight}
                for key, weight in SECTION_WEIGHTS.items()
            },
            "violations": [],
            "reliability": {"llm_calls": 1, "failed_calls": 0},
        }],
        1,
    )

    assert summary["structural_consistency"] is None
    assert summary["structural_consistency_available"] is False
    assert summary["repeat_score_stddev"] is None


def test_task_graph_suite_api_exposes_validated_case_catalog() -> None:
    with TestClient(server.app) as client:
        response = client.get("/api/evaluation/task-graph/suite")

    assert response.status_code == 200
    payload = response.json()
    assert payload["case_count"] == 40
    assert payload["difficulty_counts"]["extreme"] == 10
    assert payload["split_counts"]["held_out"] == 8
    assert len(payload["cases"]) == 40
    assert all(case["agent_count"] > 0 for case in payload["cases"])


def test_task_graph_batch_api_rejects_unknown_case_id() -> None:
    with TestClient(server.app) as client:
        response = client.post(
            "/api/evaluation/task-graph/batch",
            json={
                "model": "deepseek:deepseek-v4-pro",
                "difficulties": ["easy"],
                "datasetSplits": ["regression"],
                "caseIds": ["not-a-real-task-graph-case"],
                "repeats": 1,
            },
        )

    assert response.status_code == 400
    assert "no_task_graph_golden_cases_selected" in response.json()["detail"]
