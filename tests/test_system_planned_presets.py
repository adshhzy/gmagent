from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from gmagent.engine import (
    _is_natural_task_execution_commitment,
    _is_system_planning_delegation,
    _message_defines_execution_topology,
)
from gmagent.maos_task_graph import validate_maos_task_graph
from gmagent.pre_filter import prefilter_message
from gmagent.schema import ChatMessage
from gmagent.task_decomposer import TaskDecomposer
from gmagent.task_decomposition_schema import TaskPlanDraft


ROOT = Path(__file__).resolve().parents[1]
EXAMPLE_PATHS = sorted((ROOT / "presets").glob("system_planned_*.json"))


class StaticPlanner:
    def __init__(self, plan: TaskPlanDraft) -> None:
        self.draft = plan
        self.calls = 0

    async def plan(self, payload, **kwargs):
        self.calls += 1
        return self.draft, {
            "provider": "example-fixture",
            "model": "expected-plan",
            "llm_called": True,
            "usage": {
                "input_tokens": 0,
                "output_tokens": 0,
                "total_tokens": 0,
            },
        }


def _load_examples() -> list[dict]:
    return [
        json.loads(path.read_text(encoding="utf-8"))
        for path in EXAMPLE_PATHS
    ]


def _member_name(member: dict) -> str:
    return str(member.get("displayName") or member.get("name") or "")


def test_three_examples_use_natural_business_confirmation_for_system_planning() -> None:
    examples = _load_examples()
    assert len(examples) == 3

    for example in examples:
        assert {
            "agent-task",
            "system-planned",
            "llm-planned",
            "multi-agent",
        }.issubset(example["tags"])
        assert example["expected_agent_task"]["target_agent"] is None
        assert len(example["expected_tracks"]) == 1
        assert len(example["expected_decompositions"]) == 1

        final_task = example["expected_tracks"][0]["final_task"]
        assert "user_execution_plan" not in final_task

        messages = "\n".join(item["text"] for item in example["messages"])
        agent_members = [
            member
            for member in example["group_members"]
            if member.get("actorType") == "agent"
        ]
        assert len(agent_members) >= 5
        assert all(_member_name(member) not in messages for member in agent_members)

        last_message = example["messages"][-1]["text"]
        assert "自主拆解" not in last_message
        assert "不指定 Agent" not in last_message
        assert "不提供任务图" not in last_message
        assert "任务图" not in last_message
        assert not _is_system_planning_delegation(last_message)
        assert _is_natural_task_execution_commitment(last_message)
        assert not _message_defines_execution_topology(last_message)
        assert prefilter_message(ChatMessage(
            id=example["messages"][-1]["id"],
            groupId=example["id"],
            author=example["messages"][-1]["author"],
            text=last_message,
            timestamp="2026-07-23T10:00:00+08:00",
        )).should_analyze

        expected = example["expected_decompositions"][0]
        assert expected["planning_strategy"] == "llm_planned"
        assert len(set(expected["assignments"].values())) >= 5


@pytest.mark.parametrize("example", _load_examples(), ids=lambda item: item["id"])
def test_system_planned_baselines_compile_to_multi_agent_maos_graph(
    example: dict,
) -> None:
    expected = example["expected_decompositions"][0]
    track = example["expected_tracks"][0]
    task = {
        **track["final_task"],
        "id": f"agent_task_{example['id']}",
    }
    planner = StaticPlanner(TaskPlanDraft.model_validate(expected["plan_draft"]))

    result = asyncio.run(TaskDecomposer(planner=planner).decompose(
        task,
        group_members=example["group_members"],
        group_key=f"grp_{example['id']}",
        model="example-model",
        persist=False,
    ))

    assert planner.calls == 1
    assert result.planning_mode == "multi_agent_dag"
    assert result.planning_strategy == "llm_planned"
    assert result.plan_origin == "system"
    assert result.validation["user_plan_fidelity"] is None
    assert result.planner_meta["llm_called"] is True
    assert [node["id"] for node in result.graph["nodes"]] == expected["nodes"]
    assert [
        [edge["from"], edge["to"]]
        for edge in result.graph["edges"]
    ] == expected["edges"]
    assert {
        assignment.node_id: assignment.agent_id
        for assignment in result.assignments
    } == expected["assignments"]
    assert len({item.agent_id for item in result.assignments}) >= 5
    validate_maos_task_graph(result.graph)
