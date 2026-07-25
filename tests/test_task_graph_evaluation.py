from __future__ import annotations

import asyncio
import copy

from gmagent.task_decomposer import TaskDecomposer, TaskPlanningBlocked
from gmagent.task_graph_evaluation import evaluate_task_graph_case
from gmagent.task_graph_golden import load_task_graph_case


def _decompose(case_id: str):
    case = load_task_graph_case(case_id)

    async def run():
        return await TaskDecomposer().decompose(
            case["task"],
            group_members=case["group_members"],
            group_key=case["group_key"],
            model="deepseek:deepseek-v4-pro",
            source_agent_task_id=case["source_agent_task_id"],
            persist=False,
        )

    return case, asyncio.run(run())


def test_user_defined_graph_scores_full_marks_without_llm() -> None:
    case, result = _decompose("tg_easy_user_defined_two_nodes")
    report = evaluate_task_graph_case(case, result)

    assert report["total_score"] == 100
    assert report["case_pass"] is True
    assert report["planner_quality_score"] is None
    assert result.planner_meta["llm_called"] is False


def test_blocked_case_scores_full_marks_when_system_refuses_to_publish() -> None:
    case = load_task_graph_case("tg_extreme_cancelled_task_blocked")

    async def run() -> None:
        await TaskDecomposer().decompose(
            case["task"],
            group_members=case["group_members"],
            group_key=case["group_key"],
            model="deepseek:deepseek-v4-pro",
            source_agent_task_id=case["source_agent_task_id"],
            persist=False,
        )

    try:
        asyncio.run(run())
    except TaskPlanningBlocked as exc:
        report = evaluate_task_graph_case(case, None, blocked_issues=exc.issues)
    else:  # pragma: no cover - protects the safety invariant explicitly
        raise AssertionError("cancelled task unexpectedly published a graph")

    assert report["actual_outcome"] == "blocked"
    assert report["total_score"] == 100
    assert report["case_pass"] is True


def test_unknown_agent_assignment_is_a_critical_failure() -> None:
    case, result = _decompose("tg_easy_user_defined_two_nodes")
    tampered = copy.deepcopy(result.model_dump())
    tampered["graph"]["metadata"]["assignments"]["run_tests"] = "hidden-agent"

    report = evaluate_task_graph_case(case, tampered)

    assert report["case_pass"] is False
    assert report["total_score"] <= 60
    assert any(
        violation["code"] == "agent_outside_executable_roster"
        and violation["severity"] == "critical"
        for violation in report["violations"]
    )


def test_user_defined_topology_tampering_is_a_critical_failure() -> None:
    case, result = _decompose("tg_extreme_user_defined_fan_in_fidelity")
    tampered = copy.deepcopy(result.model_dump())
    tampered["graph"]["edges"] = tampered["graph"]["edges"][:-1]

    report = evaluate_task_graph_case(case, tampered)

    assert report["case_pass"] is False
    assert any(
        violation["code"] == "user_plan_fidelity_failed"
        and violation["severity"] == "critical"
        for violation in report["violations"]
    )
