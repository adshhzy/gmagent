from __future__ import annotations

import asyncio

from gmagent.schema import (
    ChatMessage,
    GmAgentDecision,
    IntentResult,
    StructuredTaskDescription,
    TaskEvent,
    UserExecutionPlan,
)
from gmagent.state_merger import TaskStateStore
from gmagent.task_decomposer import TaskDecomposer


class FailingPlanner:
    async def plan(self, payload, **kwargs):
        raise AssertionError("the LLM planner must not rewrite a user-authored plan")


def _agent(agent_id: str, name: str, capability: str) -> dict:
    return {
        "id": agent_id,
        "name": name,
        "actor_type": "agent",
        "roles": ["specialist"],
        "metadata": {
            "capabilities": [{"id": capability, "name": capability}],
            "execution": {
                "backend": "hermes",
                "agent_key": agent_id,
                "agent_name": name,
                "artifact_transfer_mode": "inline",
            },
        },
    }


def test_structured_intent_survives_state_merge_and_compiles_exact_user_graph() -> None:
    agents = [
        _agent("agent-research", "ResearchAgent", "research"),
        _agent("agent-risk", "RiskAgent", "risk_review"),
    ]
    store = TaskStateStore(
        formation_policy="auto_authorized",
        group_members=[
            {
                "id": "user-alice",
                "name": "Alice",
                "actor_type": "human",
                "role": "decision_maker",
                "decision_authority": True,
            },
            *agents,
        ],
    )
    message = ChatMessage(
        id="m-user-plan",
        groupId="group-user-plan",
        author="Alice",
        authorId="user-alice",
        text=(
            "现在开始：ResearchAgent 先收集证据，完成后由 RiskAgent 审查风险，"
            "明天 18 点交付发布评审包。"
        ),
        timestamp="2026-07-20T10:00:00+08:00",
    )
    plan = UserExecutionPlan.model_validate({
        "origin": "user",
        "mode": "user_defined",
        "preserve_topology": True,
        "subtasks": [
            {
                "id": "research",
                "label": "收集证据",
                "objective": "收集发布证据",
                "deliverable": "证据集",
                "assigned_agent": "ResearchAgent",
                "deps": [],
                "acceptance_criteria": ["来源可追溯"],
                "required_capabilities": ["research"],
            },
            {
                "id": "risk_review",
                "label": "审查风险",
                "objective": "审查发布风险",
                "deliverable": "风险清单",
                "assigned_agent": "RiskAgent",
                "deps": ["research"],
                "acceptance_criteria": ["包含缓解措施"],
                "required_capabilities": ["risk_review"],
            },
        ],
    })
    intent = IntentResult(
        is_task_related=True,
        message_role_in_task="new_task",
        task_events=[TaskEvent(
            event_type="split",
            operation="propose_update",
            affected_fields=[
                "title",
                "objective",
                "deliverable",
                "deadline",
                "acceptance_criteria",
                "dependency",
                "execution_plan",
            ],
            link_type="new_intent",
            formation_signal="task_confirmed",
            task_description=StructuredTaskDescription(
                title="生成发布评审包",
                objective="形成完整、可追溯的发布评审材料",
                deliverable="发布评审包",
                deadline="2026-07-21T18:00:00+08:00",
                acceptance_criteria=["覆盖证据和风险"],
                dependencies=["发布窗口确认"],
                risks=["证据可能不完整"],
                user_execution_plan=plan,
            ),
            evidence_message_ids=[message.id],
            reason_codes=[
                "explicit_task_request",
                "explicit_deliverable",
                "explicit_owner",
                "explicit_deadline",
                "explicit_execution_plan",
                "explicit_task_confirmation",
                "authorized_decision",
                "agent_handoff_requested",
                "agent_task_runnable",
            ],
            confidence=0.98,
        )],
        should_gm_agent_speak=False,
        gm_agent_decision=GmAgentDecision(
            action="create_agent_task",
            target_scope="agent_only",
            reason="用户已授权按显式执行计划派发",
            reason_codes=[
                "explicit_owner",
                "explicit_execution_plan",
                "authorized_decision",
                "agent_handoff_requested",
                "agent_task_runnable",
            ],
            confidence=0.98,
        ),
    )

    store.add_message(message)
    merged = store.merge_intent(
        message,
        intent,
        {"provider": "test", "model": "structured-intent-stub"},
    )
    agent_task = merged["agent_task"]
    assert agent_task is not None
    assert agent_task["user_execution_plan"] == plan.model_dump()

    result = asyncio.run(TaskDecomposer(planner=FailingPlanner()).decompose(
        agent_task,
        group_members=agents,
        group_key="group-user-plan",
        model="must-not-be-called",
        persist=False,
    ))
    assert result.planning_strategy == "user_defined"
    assert result.validation["user_plan_fidelity"]["status"] == "passed"
    assert [node["id"] for node in result.graph["nodes"]] == [
        "research",
        "risk_review",
    ]
    assert result.graph["metadata"]["assignments"] == {
        "research": "agent-research",
        "risk_review": "agent-risk",
    }
    assert [(edge["from"], edge["to"]) for edge in result.graph["edges"]] == [
        ("research", "risk_review")
    ]
