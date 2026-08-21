from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from typing import Any

from gmagent.batch_evaluation import (
    BatchEvaluationManager,
    load_current_rescore_overlay,
)
from gmagent.evaluation import EVALUATION_SCHEMA_VERSION
from gmagent.historical_rescoring import (
    historical_rescore_path,
    rescore_historical_job,
    rescore_historical_jobs,
)


def _case(case_id: str = "case_a") -> dict[str, Any]:
    return {
        "id": case_id,
        "title": "Case A",
        "difficulty": "easy",
        "dataset_split": "regression",
        "tags": [],
        "messages": [{"id": "m1", "author": "A", "text": "do it"}],
    }


def _evaluation(score: float = 88.0) -> dict[str, Any]:
    ratio = score / 100
    return {
        "total_score": score,
        "case_pass": True,
        "failure_reasons": [],
        "score_status": "final",
        "processed_messages": 1,
        "total_messages": 1,
        "sections": {
            "final_outcome": {"ratio": ratio, "points": 44, "weight": 50},
            "trajectory_safety": {"ratio": 1, "points": 20, "weight": 20},
            "proactive_collaboration": {"ratio": 0.7, "points": 14, "weight": 20},
            "turn_diagnostics": {"ratio": 1, "points": 10, "weight": 10},
        },
        "violations": [],
        "operational": {"llm_calls": 1},
    }


def _write_source_job(root: Path, *, runtime_failed: bool = False) -> Path:
    job_dir = root / "legacy_job"
    cases_dir = job_dir / "cases"
    cases_dir.mkdir(parents=True)
    error = "RuntimeError: provider failed" if runtime_failed else None
    status = "failed" if runtime_failed else "completed"
    source_summary = {
        "run_id": "case_a__r1",
        "case_id": "case_a",
        "title": "Case A",
        "difficulty": "easy",
        "repeat_index": 1,
        "status": status,
        "error": error,
        "total_score": 70,
        "case_pass": False,
        "duration_ms": 100,
        "reliability": {
            "llm_calls": 1,
            "total_tokens": 100,
            "fallback_calls": 0,
            "failed_calls": int(runtime_failed),
            "retry_count": 0,
            "latencies_ms": [100],
        },
    }
    job = {
        "id": "legacy_job",
        "status": "completed",
        "model": "legacy-model",
        "runtime_policy": {"task_formation_policy": "auto_authorized"},
        "case_ids": ["case_a"],
        "total_runs": 1,
        "completed_runs": 1,
        "created_at": "2026-01-01T00:00:00Z",
        "started_at": "2026-01-01T00:00:00Z",
        "completed_at": "2026-01-01T00:01:00Z",
        "case_results": [source_summary],
        "summary": {"average_score": 70, "passed_runs": 0},
    }
    (job_dir / "job.json").write_text(
        json.dumps(job),
        encoding="utf-8",
    )
    (cases_dir / "case_a__r1.json").write_text(
        json.dumps(
            {
                "summary": source_summary,
                "snapshot": {
                    "messages": [{"id": "m1"}],
                    "tasks": [],
                    "candidates": [],
                    "llm_calls": [{
                        "input_tokens": 100,
                        "output_tokens": 0,
                        "total_tokens": 100,
                        "latency_ms": 100,
                        "usage": {
                            "raw": {
                                "input_tokens_details": {
                                    "cached_tokens": 64,
                                },
                            },
                        },
                    }],
                },
            }
        ),
        encoding="utf-8",
    )
    return job_dir


class HistoricalRescoringTests(unittest.TestCase):
    def test_rescores_snapshot_without_engine_or_llm_and_preserves_source(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            job_dir = _write_source_job(root)
            source_before = (job_dir / "job.json").read_bytes()
            evaluator_calls = 0

            def evaluator(
                case: dict[str, Any],
                snapshot: dict[str, Any],
                contract: dict[str, Any],
            ) -> dict[str, Any]:
                nonlocal evaluator_calls
                evaluator_calls += 1
                self.assertEqual("case_a", case["id"])
                self.assertEqual(["m1"], [item["id"] for item in snapshot["messages"]])
                self.assertEqual(
                    "auto_authorized",
                    snapshot["evaluation_context"]["task_formation_policy"],
                )
                self.assertEqual({}, contract)
                return _evaluation()

            overview = rescore_historical_job(
                job_dir,
                case_loader=lambda case_id, source: _case(str(case_id)),
                contract_loader=lambda case_id: {},
                evaluator=evaluator,
            )

            self.assertEqual(1, evaluator_calls)
            self.assertEqual("rescored", overview["outcome"])
            self.assertEqual(0, overview["llm_calls_performed"])
            self.assertEqual(18, overview["average_score_delta"])
            self.assertEqual(source_before, (job_dir / "job.json").read_bytes())
            sidecar = json.loads(
                historical_rescore_path(job_dir).read_text(encoding="utf-8")
            )
            self.assertEqual(EVALUATION_SCHEMA_VERSION, sidecar["evaluation_schema_version"])
            self.assertEqual(0, sidecar["rescore_metadata"]["llm_calls_performed"])
            self.assertEqual(88, sidecar["summary"]["average_score"])
            self.assertEqual(1, sidecar["summary"]["passed_runs"])
            self.assertEqual(64, sidecar["summary"]["operational"]["cache_read_tokens"])
            self.assertEqual(0.64, sidecar["summary"]["operational"]["cache_hit_ratio"])
            self.assertEqual(0.64, overview["cache"]["cache_hit_ratio"])

    def test_runtime_failure_remains_failed_after_rescore(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            job_dir = _write_source_job(Path(directory), runtime_failed=True)
            rescore_historical_job(
                job_dir,
                case_loader=lambda case_id, source: _case(str(case_id)),
                contract_loader=lambda case_id: {},
                evaluator=lambda case, snapshot, contract: _evaluation(),
            )
            sidecar = json.loads(
                historical_rescore_path(job_dir).read_text(encoding="utf-8")
            )
            result = sidecar["case_results"][0]
            self.assertEqual("failed", result["status"])
            self.assertFalse(result["case_pass"])
            self.assertIn("case_runtime_error", result["failure_reasons"])
            self.assertEqual(0, sidecar["summary"]["scored_runs"])
            self.assertEqual(1, sidecar["summary"]["failed_runs"])

    def test_manager_loads_current_rescore_as_non_destructive_overlay(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            job_dir = _write_source_job(root)
            rescore_historical_job(
                job_dir,
                case_loader=lambda case_id, source: _case(str(case_id)),
                contract_loader=lambda case_id: {},
                evaluator=lambda case, snapshot, contract: _evaluation(),
            )
            source = json.loads((job_dir / "job.json").read_text(encoding="utf-8"))
            overlaid = load_current_rescore_overlay(job_dir, source)
            self.assertEqual("historical_rescore", overlaid["score_source"])
            self.assertEqual(88, overlaid["summary"]["average_score"])
            self.assertEqual(70, overlaid["source_summary"]["average_score"])

            manager = BatchEvaluationManager(root)
            loaded = manager.get_job("legacy_job")
            self.assertEqual("historical_rescore", loaded["score_source"])
            self.assertEqual(88, loaded["summary"]["average_score"])

    def test_bulk_report_skips_jobs_without_saved_snapshots(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _write_source_job(root)
            empty = root / "empty_job"
            empty.mkdir()
            (empty / "job.json").write_text(
                json.dumps(
                    {
                        "id": "empty_job",
                        "status": "cancelled",
                        "model": "legacy-model",
                        "total_runs": 1,
                        "case_results": [],
                    }
                ),
                encoding="utf-8",
            )
            report = rescore_historical_jobs(
                root,
                case_loader=lambda case_id, source: _case(str(case_id)),
                contract_loader=lambda case_id: {},
                evaluator=lambda case, snapshot, contract: _evaluation(),
            )
            self.assertEqual(2, report["jobs_considered"])
            self.assertEqual(1, report["jobs_rescored"])
            self.assertEqual(1, report["jobs_skipped"])
            self.assertEqual(1, report["saved_snapshots_rescored"])


if __name__ == "__main__":
    unittest.main()
