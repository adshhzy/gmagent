from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from gmagent.maos_task_graph import validate_maos_task_graph
from gmagent.presets import scenario_group_member_issues
from gmagent.task_decomposer import TaskDecomposer
from gmagent.task_decomposition_schema import TaskPlanDraft


ROOT = Path(__file__).resolve().parents[1]
PRESET_PATHS = sorted((ROOT / "presets").glob("realistic_long_*.json"))


class StaticPlanner:
    def __init__(self, plan: TaskPlanDraft) -> None:
        self.draft = plan
        self.calls = 0

    async def plan(self, payload, **kwargs):
        self.calls += 1
        return self.draft, {
            "provider": "realistic-preset-fixture",
            "model": "expected-plan",
            "llm_called": True,
            "usage": {
                "input_tokens": 0,
                "output_tokens": 0,
                "total_tokens": 0,
            },
        }


def _load_presets() -> list[dict]:
    return [
        json.loads(path.read_text(encoding="utf-8"))
        for path in PRESET_PATHS
    ]


def _load_decomposition_presets() -> list[dict]:
    return [
        preset for preset in _load_presets()
        if preset.get("expected_decompositions")
    ]


def _member_name(member: dict) -> str:
    return str(member.get("displayName") or member.get("name") or "")


def test_realistic_long_presets_cover_mixed_group_chat_behaviors() -> None:
    presets = _load_decomposition_presets()
    assert len(presets) == 3

    required_tags = {
        "realistic-chat",
        "long-conversation",
        "mixed-intent",
        "single-message-task",
        "multi-agent",
        "proactive-reminder",
        "llm-planned",
    }
    forbidden_prompt_phrases = {"任务图", "自主拆解", "不指定 Agent", "不提供任务图"}

    for preset in presets:
        assert required_tags.issubset(preset["tags"])
        assert len(preset["messages"]) >= 24
        assert preset["expected_agent_task"]["target_agent"] is None
        assert scenario_group_member_issues(preset) == {
            "missing_authors": [],
            "missing_agents": [],
        }

        tracks = preset["expected_tracks"]
        assert len(tracks) >= 2
        assert sum(track["formation"] == "single_message" for track in tracks) >= 1
        assert sum(track["formation"] == "multi_message" for track in tracks) >= 1

        messages = preset["messages"]
        assert any(len(message["text"]) <= 20 for message in messages)
        assert any(
            marker in message["text"]
            for message in messages
            for marker in ("😂", "……", "顺手", "别", "谁", "不是")
        )
        assert all(
            phrase not in messages[-1]["text"]
            for phrase in forbidden_prompt_phrases
        )

        member_names = {_member_name(member) for member in preset["group_members"]}
        assert {message["author"] for message in messages}.issubset(member_names)

        assert len(preset["checkpoints"]) >= 2
        for checkpoint in preset["checkpoints"]:
            decision = checkpoint["decision"]
            assert decision["should_speak"] is True
            assert decision["action"] == "risk_reminder"
            assert decision["external_action"] == "group_message"

        expected = preset["expected_decompositions"][0]
        assert expected["planning_strategy"] == "llm_planned"
        assert expected["plan_draft"]["mode"] == "multi_agent_dag"
        assert len(expected["nodes"]) >= 5
        assert len(set(expected["assignments"].values())) >= 5


@pytest.mark.parametrize(
    "preset", _load_decomposition_presets(), ids=lambda item: item["id"],
)
def test_realistic_long_main_tasks_compile_to_multi_agent_maos_graph(
    preset: dict,
) -> None:
    expected = preset["expected_decompositions"][0]
    track = next(
        item
        for item in preset["expected_tracks"]
        if item["track_key"] == expected["track_key"]
    )
    planner = StaticPlanner(TaskPlanDraft.model_validate(expected["plan_draft"]))
    task = {
        **track["final_task"],
        "id": f"agent_task_{preset['id']}",
    }

    result = asyncio.run(TaskDecomposer(planner=planner).decompose(
        task,
        group_members=preset["group_members"],
        group_key=f"grp_{preset['id']}",
        model="realistic-preset-model",
        persist=False,
    ))

    assert planner.calls == 1
    assert result.planning_mode == "multi_agent_dag"
    assert result.planning_strategy == "llm_planned"
    assert result.plan_origin == "system"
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
    validate_maos_task_graph(result.graph)
