from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from gmagent.batch_evaluation import aggregate_batch_results
from gmagent.evaluation_lifecycle import score_post_dispatch_lifecycle
from gmagent.evaluation_runtime import (
    apply_evaluation_runtime_events,
    evaluation_fixture_identifiers,
    seed_evaluation_runtime,
)
from gmagent.evaluation_identity import EvaluationIdentityMap
from gmagent.presets import list_presets, load_preset
from gmagent.runtime.state_store import RuntimeStateStore
from golden_test.validate import validate_post_dispatch_subset


ROOT = Path(__file__).resolve().parents[1]
SUITE = ROOT / "golden_test" / "post_dispatch_lifecycle"


def test_post_dispatch_subset_manifest_and_contracts_are_valid() -> None:
    paths, errors = validate_post_dispatch_subset()
    manifest = json.loads((SUITE / "manifest.json").read_text(encoding="utf-8"))

    assert errors == []
    assert len(paths) == manifest["case_count"] == 13
    assert manifest["difficulty_counts"] == {
        "easy": 3,
        "medium": 4,
        "hard": 3,
        "extreme": 3,
    }


def test_post_dispatch_cases_are_selectable_but_not_in_default_full_suite() -> None:
    catalog = list_presets("golden")
    adjunct = [
        item
        for item in catalog
        if item.get("benchmark_scope") == "post_dispatch_lifecycle"
    ]
    default_cases = [
        item for item in catalog if item.get("default_in_full_suite", True)
    ]

    assert len(adjunct) == 13
    assert len(default_cases) == 95
    assert all(item["default_in_full_suite"] is False for item in adjunct)
    loaded = load_preset("post_dispatch_running_status_query", "golden")
    assert loaded["initial_runtime_state"]["agentTasks"][0]["status"] == "running"


def test_runtime_fixture_seeds_store_and_applies_scheduled_event() -> None:
    engine = SimpleNamespace(store=RuntimeStateStore(group_members=[]))
    initial = {
        "tasks": [{"id": "task-1", "status": "active", "revision": 2}],
        "agentTasks": [{
            "id": "agent-task-1",
            "source_task_id": "task-1",
            "status": "running",
            "revision": 2,
        }],
    }
    seed_evaluation_runtime(
        engine,
        initial,
        group_members=[{"name": "项目负责人林岚"}],
    )
    applied = apply_evaluation_runtime_events(
        engine,
        [{
            "before_message_id": "message-2",
            "task_updates": [{"id": "task-1", "set": {"status": "completed"}}],
            "agent_task_updates": [{
                "id": "agent-task-1",
                "set": {"status": "completed", "execution_status": "completed"},
            }],
        }],
        before_message_id="message-2",
    )

    assert len(applied) == 1
    assert engine.store.tasks["task-1"]["status"] == "completed"
    assert engine.store.agent_tasks[0]["execution_status"] == "completed"
    assert engine.store.group_members == [{"name": "项目负责人林岚"}]


def test_runtime_fixture_identifiers_are_opaque_during_inference() -> None:
    case = load_preset("post_dispatch_running_status_query", "golden")
    identity = EvaluationIdentityMap.for_case(
        case["id"],
        case["messages"],
        opaque_ids=evaluation_fixture_identifiers(case),
    )
    runtime = identity.runtime_value(case["initial_runtime_state"])
    serialized = json.dumps(runtime, ensure_ascii=False)

    assert "tsk_pdl_running_status" not in serialized
    assert "agt_pdl_running_status" not in serialized
    assert "seed_pdl_running_status" not in serialized
    assert identity.restore_snapshot(runtime) == case["initial_runtime_state"]


def test_lifecycle_scorer_detects_duplicate_agent_task_and_revision_drift() -> None:
    case = {
        "initial_runtime_state": {
            "tasks": [{"id": "task-1", "revision": 2}],
            "agentTasks": [{
                "id": "agent-task-1",
                "source_task_id": "task-1",
                "status": "running",
                "revision": 2,
            }],
        },
        "lifecycle_expectation": {
            "task_count_delta": 0,
            "agent_task_count_delta": 0,
            "tasks": [{"id": "task-1", "revision_delta": 0}],
            "agent_tasks": [{
                "id": "agent-task-1",
                "status": "running",
                "revision_delta": 0,
            }],
            "max_active_agent_tasks_per_source": 1,
        },
    }
    good = {
        "tasks": [{"id": "task-1", "revision": 2}],
        "agent_tasks": [{
            "id": "agent-task-1",
            "source_task_id": "task-1",
            "status": "running",
            "revision": 2,
        }],
    }
    bad = {
        "tasks": [{"id": "task-1", "revision": 3}],
        "agent_tasks": [
            *good["agent_tasks"],
            {
                "id": "agent-task-2",
                "source_task_id": "task-1",
                "status": "ready_to_plan",
                "revision": 3,
            },
        ],
    }

    assert score_post_dispatch_lifecycle(case, good)["ratio"] == 1.0
    result = score_post_dispatch_lifecycle(case, bad)
    assert result["ratio"] < 1.0
    assert {
        item["name"]
        for item in result["checks"]
        if not item["passed"]
    } >= {
        "agent_task_count_delta",
        "task[1].revision_delta",
        "max_active_agent_tasks_per_source",
    }


def test_batch_summary_exposes_lifecycle_check_rate() -> None:
    summary = aggregate_batch_results(
        [{
            "status": "completed",
            "model_run_valid": True,
            "case_pass": True,
            "total_score": 90,
            "difficulty": "easy",
            "sections": {
                "final_outcome": {
                    "post_dispatch_lifecycle": {
                        "applicable": True,
                        "ratio": 0.75,
                        "passed_checks": 3,
                        "total_checks": 4,
                    },
                },
            },
            "reliability": {},
        }],
        1,
    )

    assert summary["post_dispatch_lifecycle"] == {
        "runs": 1,
        "average_ratio": 0.75,
        "perfect_runs": 0,
        "passed_checks": 3,
        "total_checks": 4,
        "check_pass_rate": 0.75,
    }
