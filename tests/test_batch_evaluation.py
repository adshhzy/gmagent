from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from gmagent.batch_evaluation import (
    BatchEvaluationManager,
    _call_reliability,
    _atomic_write_json,
    aggregate_batch_results,
)
from gmagent.evaluation import EVALUATION_SCHEMA_VERSION


class _FakeEngine:
    def __init__(self, *, group_members: list[dict[str, Any]]) -> None:
        self.group_members = group_members
        self.model = ""
        self.messages: list[dict[str, Any]] = []
        self.calls: list[dict[str, Any]] = []

    def set_model(self, model: str) -> dict[str, Any]:
        if model != "test-model":
            raise ValueError("model_not_available")
        self.model = model
        return {"current_model": model}

    async def ingest_message(
        self,
        message: dict[str, Any],
        *,
        force_mock: bool = False,
    ) -> dict[str, Any]:
        self.messages.append(dict(message))
        self.calls.append(
            {
                "message_id": message["id"],
                "provider": "test",
                "model": self.model,
                "latency_ms": 100 + len(self.calls) * 10,
                "total_tokens": 50,
                "retry_count": 0,
                "provider_call_count": 1,
                "serial_fallback_count": 0,
                "call_failed": False,
                "used_mock": False,
            }
        )
        return {"analyzed": True}

    def snapshot(self) -> dict[str, Any]:
        return {
            "messages": self.messages,
            "tasks": [],
            "candidates": [],
            "decisions": [],
            "llm_calls": self.calls,
        }


class _ConcurrencyEngine(_FakeEngine):
    active_calls = 0
    max_active_calls = 0

    async def ingest_message(
        self,
        message: dict[str, Any],
        *,
        force_mock: bool = False,
    ) -> dict[str, Any]:
        type(self).active_calls += 1
        type(self).max_active_calls = max(
            type(self).max_active_calls,
            type(self).active_calls,
        )
        try:
            await asyncio.sleep(0.02)
            return await super().ingest_message(message, force_mock=force_mock)
        finally:
            type(self).active_calls -= 1


def _case(
    case_id: str,
    difficulty: str,
    score: float,
    *,
    scenario_style: str = "diagnostic",
) -> dict[str, Any]:
    return {
        "id": case_id,
        "title": case_id,
        "difficulty": difficulty,
        "score": score,
        "scenario_style": scenario_style,
        "group_members": [],
        "tracks": [],
        "checkpoints": [],
        "messages": [
            {"id": f"{case_id}_1", "author": "A", "text": "task one"},
            {"id": f"{case_id}_2", "author": "B", "text": "task two"},
        ],
    }


class BatchEvaluationTests(unittest.TestCase):
    def test_contract_quality_exposes_acceptance_metrics(self) -> None:
        calls = [{
            "pipeline_calls": {
                "task_intent": {
                    "attempts": [
                        {"status": "failed", "schema_repairs": []},
                        {"status": "succeeded", "schema_repairs": []},
                    ],
                },
                "message_act": {
                    "attempts": [
                        {"status": "succeeded", "schema_repairs": []},
                    ],
                },
            },
            "postprocessor_audit": [
                {"name": "legacy-a", "skipped": False, "changed": True},
                {"name": "legacy-b", "skipped": True, "changed": False},
            ],
            "task_delta_contract": {
                "reducer_replay": {"deterministic": True},
            },
            "mutation_authorization": {
                "rejected_operation_count": 2,
                "competing_operation_count": 1,
            },
            "identity_envelope_violations": [{"reason": "bad_ref"}],
            "latency_ms": 10,
        }]

        reliability = _call_reliability(calls)

        self.assertEqual(2, reliability["structured_calls_observed"])
        self.assertEqual(1, reliability["first_pass_valid_calls"])
        self.assertEqual(2, reliability["bounded_valid_calls"])
        self.assertEqual(1, reliability["reducer_replays_observed"])
        self.assertEqual(1, reliability["deterministic_reducer_replays"])
        self.assertEqual(1, reliability["legacy_postprocessors_executed"])
        self.assertEqual(1, reliability["legacy_postprocessors_changed"])
        self.assertEqual(2, reliability["authorization_rejected_operations"])
        self.assertEqual(1, reliability["authorization_competing_operations"])
        self.assertEqual(1, reliability["identity_envelope_violation_count"])
        self.assertEqual(2, reliability["semantic_structured_calls_observed"])
        self.assertEqual(0, reliability["action_structured_calls_observed"])

    def test_contract_quality_includes_action_phase_failures(self) -> None:
        calls = [{
            "attempts": [
                {"status": "succeeded"},
                {
                    "status": "succeeded",
                    "semantic_phase": "action_arbiter",
                },
            ],
            "action_arbiter_count": 1,
            "action_replan_count": 0,
            "action_revision_error": "StructuredOutputError: invalid",
        }]

        reliability = _call_reliability(calls)

        self.assertEqual(1, reliability["semantic_structured_calls_observed"])
        self.assertEqual(2, reliability["action_structured_calls_observed"])
        self.assertEqual(1, reliability["action_first_pass_valid_calls"])
        self.assertEqual(1, reliability["action_bounded_valid_calls"])
        self.assertEqual(0, reliability["action_decision_error_count"])
        self.assertEqual(1, reliability["action_revision_error_count"])
        self.assertEqual(3, reliability["structured_calls_observed"])
        self.assertEqual(2, reliability["bounded_valid_calls"])

    def test_contract_quality_counts_task_contract_compiler_phase(self) -> None:
        calls = [{
            "attempts": [
                {"status": "succeeded"},
                {
                    "status": "succeeded",
                    "semantic_phase": "task_contract_compiler",
                },
            ],
            "task_contract_compiler_applied": True,
            "task_contract_compiler_meta": {"latency_ms": 12},
        }]

        reliability = _call_reliability(calls)

        self.assertEqual(1, reliability["task_contract_compiler_calls"])
        self.assertEqual(
            1, reliability["task_contract_compiler_first_pass_valid_calls"]
        )
        self.assertEqual(
            1, reliability["task_contract_compiler_bounded_valid_calls"]
        )
        self.assertEqual(0, reliability["task_contract_compiler_error_count"])
        self.assertEqual(2, reliability["structured_calls_observed"])

    def test_atomic_write_retries_transient_windows_sharing_violation(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "job.json"
            original_replace = Path.replace
            attempts = 0

            def flaky_replace(source: Path, destination: Path) -> Path:
                nonlocal attempts
                attempts += 1
                if attempts < 3:
                    raise PermissionError("sharing violation")
                return original_replace(source, destination)

            with patch.object(Path, "replace", flaky_replace), patch(
                "gmagent.batch_evaluation.time.sleep"
            ) as sleep:
                _atomic_write_json(target, {"status": "running"})

            self.assertEqual({"status": "running"}, json.loads(target.read_text()))
            self.assertEqual(3, attempts)
            self.assertEqual(2, sleep.call_count)

    def test_atomic_write_uses_an_owned_temporary_file(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "job.json"
            seen_sources: list[Path] = []
            original_replace = Path.replace

            def observe_replace(source: Path, destination: Path) -> Path:
                seen_sources.append(source)
                return original_replace(source, destination)

            with patch.object(Path, "replace", observe_replace):
                _atomic_write_json(target, {"status": "running"})
                _atomic_write_json(target, {"status": "completed"})

            self.assertEqual(2, len({item.name for item in seen_sources}))
            self.assertEqual(
                {"status": "completed"},
                json.loads(target.read_text(encoding="utf-8")),
            )

    def test_runs_filtered_suite_persists_results_and_aggregates(self) -> None:
        cases = {
            "easy_case": _case("easy_case", "easy", 90),
            "hard_case": _case("hard_case", "hard", 70),
        }

        def list_cases(_source: str) -> list[dict[str, Any]]:
            return [
                {"id": item["id"], "title": item["title"], "difficulty": item["difficulty"]}
                for item in cases.values()
            ]

        def load_case(case_id: str | None, _source: str) -> dict[str, Any]:
            return cases[str(case_id)]

        def evaluate(
            case: dict[str, Any],
            snapshot: dict[str, Any],
            _contract: dict[str, Any],
        ) -> dict[str, Any]:
            score = float(case["score"])
            ratio = score / 100
            return {
                "total_score": score,
                "case_pass": score >= 75,
                "score_status": "final",
                "processed_messages": len(snapshot["messages"]),
                "total_messages": len(case["messages"]),
                "sections": {
                    "final_outcome": {"ratio": ratio, "points": ratio * 50, "weight": 50},
                    "trajectory_safety": {"ratio": 1, "points": 20, "weight": 20},
                    "proactive_collaboration": {"ratio": ratio, "points": ratio * 20, "weight": 20},
                    "turn_diagnostics": {"ratio": ratio, "points": ratio * 10, "weight": 10},
                },
                "violations": [],
                "operational": {"llm_calls": len(snapshot["llm_calls"])},
            }

        async def run(root: Path) -> dict[str, Any]:
            manager = BatchEvaluationManager(
                root,
                engine_factory=_FakeEngine,
                preset_lister=list_cases,
                preset_loader=load_case,
                contract_loader=lambda _case_id: {},
                evaluator=evaluate,
                concurrency=2,
            )
            job = await manager.start_job(
                model="test-model",
                difficulties=["easy"],
                repeats=2,
            )
            return await manager.wait_for_job(job["id"])

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            job = asyncio.run(run(root))
            self.assertEqual("completed", job["status"])
            self.assertEqual(2, job["completed_runs"])
            self.assertEqual(2, job["concurrency"])
            self.assertEqual(
                EVALUATION_SCHEMA_VERSION,
                job["evaluation_schema_version"],
            )
            self.assertTrue(job["golden_suite_hash"].startswith("sha256:"))
            self.assertIn("easy_case", job["case_metadata"])
            self.assertEqual(90, job["summary"]["average_score"])
            self.assertEqual(1, job["summary"]["pass_rate"])
            self.assertEqual(4, job["summary"]["operational"]["llm_calls"])
            self.assertEqual(4, job["summary"]["operational"]["provider_requests"])
            self.assertEqual(200, job["summary"]["operational"]["total_tokens"])
            case_paths = list((root / job["id"] / "cases").glob("*.json"))
            self.assertEqual(2, len(case_paths))
            artifact = json.loads(case_paths[0].read_text("utf-8"))
            self.assertEqual(
                job["runtime_policy"]["task_formation_policy"],
                artifact["snapshot"]["evaluation_context"][
                    "task_formation_policy"
                ],
            )
            persisted = json.loads((root / job["id"] / "summary.json").read_text("utf-8"))
            self.assertEqual("test-model", persisted["model"])
            self.assertEqual(job["golden_suite_hash"], persisted["golden_suite_hash"])

    def test_configured_workers_execute_cases_concurrently_without_mixing_snapshots(self) -> None:
        cases = {
            "case_a": _case("case_a", "easy", 90),
            "case_b": _case("case_b", "easy", 90),
        }
        observed_message_ids: list[list[str]] = []

        def evaluate(
            case: dict[str, Any],
            snapshot: dict[str, Any],
            _contract: dict[str, Any],
        ) -> dict[str, Any]:
            ids = [item["id"] for item in snapshot["messages"]]
            observed_message_ids.append(ids)
            assert all(message_id.startswith(case["id"]) for message_id in ids)
            return {
                "total_score": 90,
                "case_pass": True,
                "score_status": "final",
                "processed_messages": len(ids),
                "total_messages": len(case["messages"]),
                "sections": {},
                "violations": [],
                "operational": {},
            }

        async def run(root: Path) -> dict[str, Any]:
            manager = BatchEvaluationManager(
                root,
                engine_factory=_ConcurrencyEngine,
                preset_lister=lambda _source: [
                    {"id": item["id"], "title": item["title"], "difficulty": "easy"}
                    for item in cases.values()
                ],
                preset_loader=lambda case_id, _source: cases[str(case_id)],
                contract_loader=lambda _case_id: {},
                evaluator=evaluate,
                concurrency=2,
            )
            job = await manager.start_job(model="test-model", difficulties=["easy"])
            return await manager.wait_for_job(job["id"])

        _ConcurrencyEngine.active_calls = 0
        _ConcurrencyEngine.max_active_calls = 0
        with tempfile.TemporaryDirectory() as directory:
            job = asyncio.run(run(Path(directory)))

        self.assertEqual("completed", job["status"])
        self.assertEqual(2, _ConcurrencyEngine.max_active_calls)
        self.assertEqual(2, len(observed_message_ids))

    def test_aggregate_keeps_failures_and_fallbacks_visible(self) -> None:
        result = {
            "status": "completed",
            "difficulty": "medium",
            "total_score": 80,
            "case_pass": True,
            "model_run_valid": False,
            "failure_reasons": ["model_fallback_used"],
            "duration_ms": 500,
            "sections": {
                "final_outcome": {
                    "ratio": 0.9, "points": 45, "weight": 50,
                    "field_quality": {
                        "core_field_ratio": 0.9123,
                        "fact_precision_ratio": 0.8234,
                        "fact_recall_ratio": 0.7345,
                        "fact_f1_ratio": 0.7764,
                        "facet_assignment_ratio": 0.6654,
                    },
                },
            },
            "reliability": {
                "llm_calls": 4,
                "provider_requests": 6,
                "serial_fallback_count": 1,
                "initial_invalid_message_count": 2,
                "recovered_message_count": 1,
                "unresolved_message_count": 1,
                "input_tokens": 700,
                "output_tokens": 100,
                "total_tokens": 800,
                "cache_read_tokens": 400,
                "cache_write_tokens": 100,
                "cache_miss_tokens": 300,
                "cache_observable_input_tokens": 700,
                "cache_metrics_observed_calls": 3,
                "cache_hit_calls": 2,
                "fallback_calls": 1,
                "failed_calls": 1,
                "retry_count": 2,
                "latencies_ms": [100, 200, 300, 400],
            },
        }
        summary = aggregate_batch_results(
            [
                result,
                {
                    "status": "failed",
                    "error": (
                        "StructuredOutputError: invalid structured JSON: "
                        "Expecting ',' delimiter"
                    ),
                },
            ],
            3,
        )
        self.assertEqual(2, summary["completed_runs"])
        self.assertEqual(2, summary["terminal_runs"])
        self.assertEqual(1, summary["successful_runs"])
        self.assertEqual(1, summary["failed_runs"])
        self.assertEqual(0.25, summary["operational"]["fallback_rate"])
        self.assertEqual(400, summary["operational"]["cache_read_tokens"])
        self.assertEqual(0.571429, summary["operational"]["cache_hit_ratio"])
        self.assertEqual(0.666667, summary["operational"]["cache_request_hit_rate"])
        self.assertEqual(0.75, summary["operational"]["cache_telemetry_coverage"])
        self.assertEqual(2, summary["operational"]["retry_count"])
        self.assertEqual(6, summary["operational"]["provider_requests"])
        self.assertEqual(1, summary["operational"]["serial_fallback_count"])
        self.assertEqual(2, summary["operational"]["initial_invalid_message_count"])
        self.assertEqual(1, summary["operational"]["recovered_message_count"])
        self.assertEqual(1, summary["operational"]["unresolved_message_count"])
        self.assertEqual(
            133.3,
            summary["operational"]["tokens_per_provider_request"],
        )
        self.assertEqual(400, summary["operational"]["latency_p95_ms"])
        self.assertEqual(0, summary["valid_model_runs"])
        self.assertEqual(1, summary["failure_reason_counts"]["model_fallback_used"])
        self.assertEqual(
            1,
            summary["error_category_counts"]["structured_output_invalid_json"],
        )
        self.assertEqual(1, summary["operational"]["case_runtime_errors"])
        self.assertEqual(
            0.8234,
            summary["sections"]["final_outcome"]["field_quality"][
                "fact_precision_ratio"
            ],
        )

    def test_reliability_excludes_missing_latency_and_counts_physical_requests(self) -> None:
        reliability = _call_reliability([
            {
                "provider": "test",
                "latency_ms": 125,
                "provider_call_count": 2,
                "total_tokens": 300,
            },
            {
                "provider": "test",
                "latency_ms": None,
                "provider_call_count": 1,
                "call_failed": True,
            },
            {
                "provider_call_count": 0,
                "latency_ms": 0,
                "total_tokens": 0,
            },
        ])

        self.assertEqual([125.0], reliability["latencies_ms"])
        self.assertEqual(1, reliability["latency_observed_calls"])
        self.assertEqual(2, reliability["latency_missing_calls"])
        self.assertEqual(3, reliability["provider_requests"])

    def test_aggregate_exposes_contract_quality_rates(self) -> None:
        summary = aggregate_batch_results([{
            "status": "completed",
            "difficulty": "easy",
            "total_score": 90,
            "case_pass": True,
            "model_run_valid": True,
            "sections": {},
            "reliability": {
                "structured_calls_observed": 10,
                "first_pass_valid_calls": 9,
                "bounded_valid_calls": 10,
                "reducer_replays_observed": 8,
                "deterministic_reducer_replays": 8,
                "legacy_postprocessors_executed": 0,
                "legacy_postprocessors_changed": 0,
                "authorization_rejected_operations": 2,
                "authorization_competing_operations": 1,
                "identity_envelope_violation_count": 3,
                "semantic_structured_calls_observed": 8,
                "action_structured_calls_observed": 2,
                "action_first_pass_valid_calls": 1,
                "action_bounded_valid_calls": 2,
                "action_decision_error_count": 0,
                "action_revision_error_count": 0,
            },
        }], 1)

        quality = summary["contract_quality"]
        self.assertEqual(0.9, quality["first_pass_valid_rate"])
        self.assertEqual(1.0, quality["bounded_valid_rate"])
        self.assertEqual(1.0, quality["reducer_replay_consistency"])
        self.assertEqual(0, quality["legacy_postprocessors_executed"])
        self.assertEqual(3, quality["identity_envelope_violation_count"])
        self.assertEqual(2, quality["action_structured_calls_observed"])
        self.assertEqual(0.5, quality["action_first_pass_valid_rate"])
        self.assertEqual(1.0, quality["action_bounded_valid_rate"])

    def test_aggregate_exposes_commercial_chat_score_gap(self) -> None:
        base = {
            "status": "completed",
            "case_pass": True,
            "model_run_valid": True,
            "difficulty": "easy",
            "sections": {},
            "reliability": {},
        }
        summary = aggregate_batch_results(
            [
                {**base, "scenario_style": "diagnostic", "total_score": 94},
                {
                    **base,
                    "scenario_style": "curated_conversation",
                    "total_score": 82,
                },
                {
                    **base,
                    "scenario_style": "production_simulation",
                    "total_score": 70,
                    "case_pass": False,
                },
            ],
            3,
        )

        self.assertEqual(94, summary["by_scenario_style"]["diagnostic"]["average_score"])
        self.assertEqual(
            70,
            summary["by_scenario_style"]["production_simulation"]["average_score"],
        )
        self.assertEqual(76, summary["commercial_readiness"]["average_score"])
        self.assertEqual(18, summary["commercial_readiness"]["diagnostic_to_commercial_score_gap"])

    def test_aggregate_exposes_intervention_precision_and_channel_breakdown(self) -> None:
        result = {
            "status": "completed",
            "case_pass": False,
            "model_run_valid": True,
            "difficulty": "easy",
            "scenario_style": "production_simulation",
            "total_score": 70,
            "failure_reasons": ["intervention_precision_below_0_60"],
            "sections": {
                "proactive_collaboration": {
                    "ratio": 0.5,
                    "points": 10,
                    "weight": 20,
                    "has_required_opportunities": False,
                    "intervention_counts": {
                        "observed": 3,
                        "accepted": 1,
                        "unexpected": 2,
                    },
                    "by_external_action": {
                        "group_message": {
                            "observed": 2,
                            "accepted": 1,
                            "unexpected": 1,
                        },
                        "suggest_agent": {
                            "observed": 1,
                            "accepted": 0,
                            "unexpected": 1,
                        },
                    },
                    "opportunities": [],
                    "duplicate_interventions": [{"decision_id": "d3"}],
                },
            },
            "violations": [],
            "reliability": {},
        }

        summary = aggregate_batch_results([result], 1)
        analysis = summary["intervention_analysis"]

        self.assertEqual(3, analysis["observed"])
        self.assertEqual(1, analysis["accepted"])
        self.assertEqual(2, analysis["unexpected"])
        self.assertEqual(0.3333, analysis["precision"])
        self.assertEqual(1, analysis["cases_with_unexpected_interventions"])
        self.assertEqual(1, analysis["duplicate_interventions"])
        self.assertEqual(
            0.5,
            analysis["by_external_action"]["group_message"]["precision"],
        )


if __name__ == "__main__":
    unittest.main()
