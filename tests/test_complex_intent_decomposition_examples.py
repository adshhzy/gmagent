from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from gmagent.maos_task_graph import validate_maos_task_graph
from gmagent.task_decomposer import TaskDecomposer
from gmagent.task_decomposition_schema import TaskPlanDraft


ROOT = Path(__file__).resolve().parents[1]
EXAMPLE_PATHS = sorted(
    (ROOT / "presets").glob("complex_multi_intent_*.json")
)


class StaticPlanner:
    def __init__(self, plan: TaskPlanDraft) -> None:
        self.draft = plan

    async def plan(self, payload, **kwargs):
        return self.draft, {
            "provider": "example-fixture",
            "model": "expected-plan",
            "usage": {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0},
        }


class FailingPlanner:
    async def plan(self, payload, **kwargs):
        raise AssertionError("user-authored example plans must bypass LLM replanning")


def _load_examples() -> list[dict]:
    return [json.loads(path.read_text(encoding="utf-8")) for path in EXAMPLE_PATHS]


def test_complex_examples_cover_multi_intent_and_intent_changes() -> None:
    examples = _load_examples()
    assert len(examples) == 3
    assert sum(len(item["messages"]) for item in examples) == 31
    assert sum(len(item["expected_tracks"]) for item in examples) == 9
    assert sum(len(item["expected_decompositions"]) for item in examples) == 5

    strategies = {
        item["planning_strategy"]
        for example in examples
        for item in example["expected_decompositions"]
    }
    assert strategies == {"llm_planned", "user_defined", "user_guided"}

    for example in examples:
        message_ids = [item["id"] for item in example["messages"]]
        track_keys = [item["track_key"] for item in example["expected_tracks"]]
        assert len(message_ids) == len(set(message_ids))
        assert len(track_keys) == len(set(track_keys))
        assert len(track_keys) >= 3
        assert len(example["messages"]) >= 10
        assert set(item["message_id"] for item in example["intent_timeline"]) == set(
            message_ids
        )
        for event in example["intent_timeline"]:
            assert set(event["track_keys"]).issubset(track_keys)
        changes = [
            change
            for event in example["intent_timeline"]
            for change in event.get("changes", [])
        ]
        assert any(
            "->" in change
            or "cancel" in change
            or "merged" in change
            or "deferred" in change
            for change in changes
        )


@pytest.mark.parametrize("example", _load_examples(), ids=lambda item: item["id"])
def test_expected_complex_tasks_compile_to_expected_maos_graphs(example: dict) -> None:
    tracks = {item["track_key"]: item for item in example["expected_tracks"]}
    for index, expected in enumerate(example["expected_decompositions"]):
        task = dict(tracks[expected["track_key"]]["final_task"])
        task["id"] = f"agent_task_{example['id']}_{index}"
        plan_data = expected.get("plan_draft")
        planner = (
            StaticPlanner(TaskPlanDraft.model_validate(plan_data))
            if plan_data
            else FailingPlanner()
        )
        result = asyncio.run(TaskDecomposer(planner=planner).decompose(
            task,
            group_members=example["group_members"],
            group_key=f"grp_{example['id']}",
            model="example-model",
            persist=False,
        ))

        assert result.planning_strategy == expected["planning_strategy"]
        assert [node["id"] for node in result.graph["nodes"]] == expected["nodes"]
        assert [
            [edge["from"], edge["to"]] for edge in result.graph["edges"]
        ] == expected["edges"]
        assert {
            item.node_id: item.agent_id for item in result.assignments
        } == expected["assignments"]
        validate_maos_task_graph(result.graph)

        if expected["planning_strategy"] == "llm_planned":
            assert result.plan_origin == "system"
            assert result.validation["user_plan_fidelity"] is None
        else:
            assert result.plan_origin == "user"
            fidelity = result.validation["user_plan_fidelity"]
            assert fidelity["status"] == "passed"
            assert fidelity["auto_filled_agent_nodes"] == expected[
                "auto_filled_agent_nodes"
            ]
