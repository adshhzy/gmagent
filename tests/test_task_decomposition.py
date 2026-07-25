from __future__ import annotations

import asyncio
import json
import sys
import tempfile
from pathlib import Path

import pytest

from gmagent.maos_task_graph import validate_maos_task_graph
from gmagent.task_decomposer import TaskDecomposer, TaskPlanningBlocked
from gmagent.task_decomposition_schema import PlanSubtask, TaskPlanDraft
from gmagent.task_plan_store import TaskPlanStore


class StaticPlanner:
    def __init__(self, plan: TaskPlanDraft) -> None:
        self.result = plan
        self.payloads: list[dict] = []

    async def plan(self, payload, **kwargs):
        self.payloads.append(payload)
        return self.result, {
            "provider": "test",
            "model": "static-planner",
            "usage": {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0},
        }


class FailingPlanner:
    async def plan(self, payload, **kwargs):
        raise AssertionError("user-authored plans must bypass the LLM planner")


def agent_member(
    agent_id: str,
    name: str,
    capability_id: str,
    *,
    backend: str = "hermes",
) -> dict:
    return {
        "id": agent_id,
        "name": name,
        "actor_type": "agent",
        "roles": ["specialist"],
        "metadata": {
            "capabilities": [{
                "id": capability_id,
                "name": capability_id,
                "description": f"Capability {capability_id}",
                "level": 0.9,
            }],
            "execution": {
                "backend": backend,
                "agent_key": agent_id,
                "agent_name": name,
                "context_policy": "provided_context_only",
                "artifact_transfer_mode": "inline",
                "timeout_seconds": 1200,
            },
        },
    }


def source_task() -> dict:
    return {
        "id": "agent_task_demo",
        "title": "生成发布评审包",
        "objective": "形成完整、可追溯的发布评审材料",
        "deliverable": "发布评审包",
        "acceptance_criteria": ["覆盖证据和风险", "提供最终结论"],
        "constraints": ["只使用已提供信息"],
        "dependencies": ["外部发布窗口确认"],
        "risks": ["信息不完整"],
        "status": "ready_to_dispatch",
        "source_task_id": "task_demo",
    }


def test_planner_payload_places_reusable_agent_roster_before_task() -> None:
    plan = TaskPlanDraft(
        mode="single_agent",
        rationale=["single"],
        subtasks=[PlanSubtask(
            id="execute",
            label="执行",
            objective="执行",
            deliverable="结果",
            acceptance_criteria=[],
            required_capabilities=["research"],
            optional_capabilities=[],
            deps=[],
            estimated_complexity="low",
        )],
        uncovered_requirements=[],
        confidence=1,
    )
    planner = StaticPlanner(plan)

    asyncio.run(TaskDecomposer(planner=planner).decompose(
        source_task(),
        group_members=[agent_member("agent-research", "ResearchAgent", "research")],
        group_key="grp_cache_order",
        model="unused",
        persist=False,
    ))

    keys = list(planner.payloads[0])
    assert keys.index("available_agents") < keys.index("task")
    assert keys.index("planning_constraints") < keys.index("task")


def test_single_agent_task_outputs_one_node_and_idempotent_file() -> None:
    plan = TaskPlanDraft(
        mode="single_agent",
        rationale=["一个 Agent 可以连贯完成。"],
        subtasks=[PlanSubtask(
            id="research_report",
            label="形成调研报告",
            objective="整理证据并形成报告",
            deliverable="调研报告",
            acceptance_criteria=["证据可追溯"],
            required_capabilities=["research"],
            optional_capabilities=[],
            deps=[],
            estimated_complexity="low",
        )],
        uncovered_requirements=[],
        confidence=0.9,
    )
    with tempfile.TemporaryDirectory() as temp_dir:
        decomposer = TaskDecomposer(
            planner=StaticPlanner(plan),
            store=TaskPlanStore(temp_dir),
        )
        first = asyncio.run(decomposer.decompose(
            source_task(),
            group_members=[agent_member("agent-research", "ResearchAgent", "research")],
            group_key="grp_demo",
            model="unused",
            source_agent_task_id="agent_task_demo",
        ))
        second = asyncio.run(decomposer.decompose(
            source_task(),
            group_members=[agent_member("agent-research", "ResearchAgent", "research")],
            group_key="grp_demo",
            model="unused",
            source_agent_task_id="agent_task_demo",
        ))

        assert first.planning_mode == "single_agent"
        assert first.planning_strategy == "llm_planned"
        assert first.plan_origin == "system"
        assert first.planner_meta["llm_called"] is True
        assert len(first.graph["nodes"]) == 1
        assert first.graph["start"] == "research_report"
        assert first.graph["edges"] == []
        assert first.graph["input"]["dependencies"] == ["外部发布窗口确认"]
        assert first.graph_path == second.graph_path
        assert first.graph_sha256 == second.graph_sha256
        assert Path(first.graph_path).exists()
        assert json.loads(Path(first.graph_path).read_text(encoding="utf-8")) == first.graph


def test_multi_agent_plan_assigns_distinct_agents_and_builds_parallel_join() -> None:
    plan = TaskPlanDraft(
        mode="multi_agent_dag",
        rationale=["调研和风险审查可并行，之后统一整合。"],
        subtasks=[
            PlanSubtask(
                id="research",
                label="证据调研",
                objective="收集证据",
                deliverable="证据集",
                acceptance_criteria=["来源明确"],
                required_capabilities=["research"],
                optional_capabilities=[],
                deps=[],
                estimated_complexity="medium",
            ),
            PlanSubtask(
                id="risk_review",
                label="风险审查",
                objective="审查关键风险",
                deliverable="风险清单",
                acceptance_criteria=["包含缓解措施"],
                required_capabilities=["risk_review"],
                optional_capabilities=[],
                deps=[],
                estimated_complexity="medium",
            ),
            PlanSubtask(
                id="final_package",
                label="最终整合",
                objective="整合专业结论",
                deliverable="发布评审包",
                acceptance_criteria=["结论可追溯"],
                required_capabilities=["synthesis"],
                optional_capabilities=[],
                deps=["research", "risk_review"],
                estimated_complexity="medium",
            ),
        ],
        uncovered_requirements=[],
        confidence=0.92,
    )
    members = [
        agent_member("agent-research", "ResearchAgent", "research"),
        agent_member("agent-risk", "RiskAgent", "risk_review", backend="multica"),
        agent_member("agent-coordinator", "CoordinatorAgent", "synthesis"),
    ]
    task = {
        **source_task(),
        "target_agent": "CoordinatorAgent",
        "reason_codes": ["explicit_owner", "authorized_decision"],
    }
    with tempfile.TemporaryDirectory() as temp_dir:
        result = asyncio.run(TaskDecomposer(
            planner=StaticPlanner(plan),
            store=TaskPlanStore(temp_dir),
        ).decompose(
            task,
            group_members=members,
            group_key="grp_multi",
            model="unused",
            source_agent_task_id="agent_task_demo",
        ))

    assert result.planning_mode == "multi_agent_dag"
    assert result.graph["graph_type"] == "dag"
    assert result.graph["default_join"] == "all"
    assert result.graph["start"] == ["research", "risk_review"]
    assert result.graph["execution_policy"] == {
        "mode": "parallel",
        "max_concurrent_nodes": 3,
    }
    assignments = {item.node_id: item.agent_id for item in result.assignments}
    assert assignments == {
        "research": "agent-research",
        "risk_review": "agent-risk",
        "final_package": "agent-coordinator",
    }
    assert len(result.graph["edges"]) == 2
    validate_maos_task_graph(result.graph)


def test_missing_execution_route_blocks_planning_before_llm() -> None:
    member = agent_member("agent-research", "ResearchAgent", "research")
    member["metadata"].pop("execution")
    with tempfile.TemporaryDirectory() as temp_dir:
        decomposer = TaskDecomposer(
            planner=StaticPlanner(TaskPlanDraft(
                mode="blocked",
                rationale=["unused"],
                subtasks=[],
                uncovered_requirements=[],
                confidence=1,
            )),
            store=TaskPlanStore(temp_dir),
        )
        with pytest.raises(TaskPlanningBlocked, match="execution.backend"):
            asyncio.run(decomposer.decompose(
                source_task(),
                group_members=[member],
                group_key="grp_demo",
                model="unused",
            ))


def test_user_defined_plan_preserves_nodes_edges_and_agent_bindings_without_llm() -> None:
    task = {
        **source_task(),
        "user_execution_plan": {
            "origin": "user",
            "mode": "user_defined",
            "preserve_topology": True,
            "subtasks": [
                {
                    "id": "research",
                    "label": "证据调研",
                    "objective": "收集证据",
                    "deliverable": "证据集",
                    "assigned_agent": "ResearchAgent",
                    "deps": [],
                    "acceptance_criteria": ["来源明确"],
                    "required_capabilities": ["research"],
                },
                {
                    "id": "risk_review",
                    "label": "风险审查",
                    "objective": "审查关键风险",
                    "deliverable": "风险清单",
                    "assigned_agent": "agent-risk",
                    "deps": ["research"],
                    "acceptance_criteria": ["包含缓解措施"],
                    "required_capabilities": ["risk_review"],
                },
            ],
        },
    }
    members = [
        agent_member("agent-research", "ResearchAgent", "research"),
        agent_member("agent-risk", "RiskAgent", "risk_review"),
    ]
    with tempfile.TemporaryDirectory() as temp_dir:
        result = asyncio.run(TaskDecomposer(
            planner=FailingPlanner(),
            store=TaskPlanStore(temp_dir),
        ).decompose(
            task,
            group_members=members,
            group_key="grp_user_plan",
            model="must-not-be-called",
            persist=False,
        ))

    assert result.planning_strategy == "user_defined"
    assert result.plan_origin == "user"
    assert [node["id"] for node in result.graph["nodes"]] == ["research", "risk_review"]
    assert result.graph["edges"] == [{
        "from": "research",
        "to": "risk_review",
        "kind": "dependency",
        "label": "research 输出进入 risk_review",
    }]
    assert {item.node_id: item.agent_id for item in result.assignments} == {
        "research": "agent-research",
        "risk_review": "agent-risk",
    }
    fidelity = result.validation["user_plan_fidelity"]
    assert fidelity["status"] == "passed"
    assert fidelity["checks"] == {
        "nodes_preserved": True,
        "edges_preserved": True,
        "specified_agents_preserved": True,
    }
    assert fidelity["auto_filled_agent_nodes"] == []
    assert result.graph["metadata"]["planning_strategy"] == "user_defined"
    assert result.graph["metadata"]["plan_origin"] == "user"
    assert result.planner_meta["llm_called"] is False


def test_user_guided_plan_only_fills_missing_agent_and_preserves_topology() -> None:
    task = {
        **source_task(),
        "user_execution_plan": {
            "origin": "user",
            "mode": "user_guided",
            "preserve_topology": True,
            "subtasks": [
                {
                    "id": "research",
                    "label": "证据调研",
                    "objective": None,
                    "deliverable": None,
                    "assigned_agent": "agent-research",
                    "assignment_source": "explicit_user",
                    "assignment_policy": "hard",
                    "assignment_evidence_message_ids": ["m1"],
                    "deps": [],
                    "acceptance_criteria": [],
                    "required_capabilities": ["research"],
                },
                {
                    "id": "risk_review",
                    "label": "风险审查",
                    "objective": None,
                    "deliverable": None,
                    "assigned_agent": None,
                    "deps": ["research"],
                    "acceptance_criteria": [],
                    "required_capabilities": ["risk_review"],
                },
            ],
        },
    }
    result = asyncio.run(TaskDecomposer(planner=FailingPlanner()).decompose(
        task,
        group_members=[
            agent_member("agent-research", "ResearchAgent", "research"),
            agent_member("agent-risk", "RiskAgent", "risk_review"),
        ],
        group_key="grp_user_guided",
        model="must-not-be-called",
        persist=False,
    ))

    assert result.planning_strategy == "user_guided"
    assert {item.node_id: item.agent_id for item in result.assignments} == {
        "research": "agent-research",
        "risk_review": "agent-risk",
    }
    assert result.validation["user_plan_fidelity"]["auto_filled_agent_nodes"] == [
        "risk_review"
    ]


def test_user_guided_model_assignment_conflict_is_refined_and_reassigned() -> None:
    task = {
        **source_task(),
        "user_execution_plan": {
            "origin": "user",
            "mode": "user_guided",
            "preserve_topology": True,
            "subtasks": [
                {
                    "id": "migration_dry_run",
                    "label": "迁移 Dry-Run",
                    "objective": "验证迁移方案",
                    "deliverable": "Dry-Run 结果",
                    "assigned_agent": "agent-migration",
                    "deps": [],
                    "acceptance_criteria": [],
                    "required_capabilities": ["migration"],
                },
                {
                    "id": "risk_review",
                    "label": "风险审查",
                    "objective": "审查迁移风险",
                    "deliverable": "风险结论",
                    "assigned_agent": "agent-risk",
                    "deps": [],
                    "acceptance_criteria": [],
                    "required_capabilities": ["risk_review"],
                },
                {
                    "id": "canary_validation",
                    "label": "Canary 验证",
                    "objective": "验证 5% Canary 结果",
                    "deliverable": "Canary 验证结果",
                    "assigned_agent": "agent-migration",
                    "deps": ["migration_dry_run", "risk_review"],
                    "acceptance_criteria": ["抽样一致"],
                    "required_capabilities": [
                        "migration",
                        "migration_validation",
                    ],
                },
                {
                    "id": "full_switchover",
                    "label": "全量切换",
                    "objective": "执行全量切换",
                    "deliverable": "切换包",
                    "assigned_agent": "agent-coordinator",
                    "deps": ["canary_validation"],
                    "acceptance_criteria": [],
                    "required_capabilities": ["cutover_coordination"],
                },
            ],
        },
    }
    refined = TaskPlanDraft(
        mode="multi_agent_dag",
        rationale=["将每个节点限制为单 Agent 可执行的最小能力集合。"],
        subtasks=[
            PlanSubtask(
                id="migration_dry_run",
                label="迁移 Dry-Run",
                objective="验证迁移方案",
                deliverable="Dry-Run 结果",
                acceptance_criteria=[],
                required_capabilities=["migration"],
                optional_capabilities=[],
                deps=[],
            ),
            PlanSubtask(
                id="risk_review",
                label="风险审查",
                objective="审查迁移风险",
                deliverable="风险结论",
                acceptance_criteria=[],
                required_capabilities=["risk_review"],
                optional_capabilities=[],
                deps=[],
            ),
            PlanSubtask(
                id="canary_validation",
                label="Canary 验证",
                objective="验证 5% Canary 结果",
                deliverable="Canary 验证结果",
                acceptance_criteria=["抽样一致"],
                required_capabilities=["migration_validation"],
                optional_capabilities=[],
                deps=["migration_dry_run", "risk_review"],
            ),
            PlanSubtask(
                id="full_switchover",
                label="全量切换",
                objective="执行全量切换",
                deliverable="切换包",
                acceptance_criteria=[],
                required_capabilities=["cutover_coordination"],
                optional_capabilities=[],
                deps=["canary_validation"],
            ),
        ],
        uncovered_requirements=[],
        confidence=0.95,
    )
    result = asyncio.run(TaskDecomposer(
        planner=StaticPlanner(refined),
    ).decompose(
        task,
        group_members=[
            agent_member("agent-migration", "MigrationAgent", "migration"),
            agent_member("agent-risk", "RiskAgent", "risk_review"),
            agent_member("agent-test", "TestAgent", "migration_validation"),
            agent_member(
                "agent-coordinator",
                "CoordinatorAgent",
                "cutover_coordination",
            ),
        ],
        group_key="grp_guided_repair",
        model="test-model",
        persist=False,
    ))

    assignments = {
        item.node_id: item.agent_id for item in result.assignments
    }
    assert assignments["canary_validation"] == "agent-test"
    assert assignments["migration_dry_run"] == "agent-migration"
    assert result.planner_meta["llm_called"] is True
    assert result.planner_meta["strategy"] == "user_guided_refinement"
    assert result.validation["user_plan_fidelity"]["status"] == "passed"
    assert result.validation["user_plan_fidelity"]["expected_assignments"] == {}
    assert (
        result.validation["user_plan_fidelity"]["preferred_agent_references"]
        ["canary_validation"]
        == "agent-migration"
    )


def test_user_guided_explicit_hard_assignment_conflict_still_blocks() -> None:
    task = {
        **source_task(),
        "user_execution_plan": {
            "origin": "user",
            "mode": "user_guided",
            "preserve_topology": True,
            "subtasks": [{
                "id": "canary_validation",
                "label": "Canary 验证",
                "objective": "验证迁移结果",
                "deliverable": "验证报告",
                "assigned_agent": "agent-migration",
                "assignment_source": "explicit_user",
                "assignment_policy": "hard",
                "assignment_evidence_message_ids": ["m-explicit"],
                "deps": [],
                "acceptance_criteria": [],
                "required_capabilities": ["migration_validation"],
            }],
        },
    }
    with pytest.raises(TaskPlanningBlocked, match="不覆盖必需能力"):
        asyncio.run(TaskDecomposer(planner=FailingPlanner()).decompose(
            task,
            group_members=[
                agent_member("agent-migration", "MigrationAgent", "migration"),
                agent_member("agent-test", "TestAgent", "migration_validation"),
            ],
            group_key="grp_hard_conflict",
            model="must-not-be-called",
            persist=False,
        ))


def test_user_defined_plan_rejects_unknown_agent_instead_of_reassigning() -> None:
    task = {
        **source_task(),
        "user_execution_plan": {
            "origin": "user",
            "mode": "user_defined",
            "preserve_topology": True,
            "subtasks": [{
                "id": "research",
                "label": "证据调研",
                "objective": None,
                "deliverable": None,
                "assigned_agent": "MissingAgent",
                "deps": [],
                "acceptance_criteria": [],
                "required_capabilities": ["research"],
            }],
        },
    }
    with pytest.raises(TaskPlanningBlocked, match="MissingAgent"):
        asyncio.run(TaskDecomposer(planner=FailingPlanner()).decompose(
            task,
            group_members=[
                agent_member("agent-research", "ResearchAgent", "research")
            ],
            group_key="grp_invalid_user_plan",
            model="must-not-be-called",
            persist=False,
        ))


def test_user_defined_topology_can_keep_multiple_terminals_on_one_agent() -> None:
    task = {
        **source_task(),
        "user_execution_plan": {
            "origin": "user",
            "mode": "user_defined",
            "preserve_topology": True,
            "subtasks": [
                {
                    "id": node_id,
                    "label": label,
                    "objective": label,
                    "deliverable": label,
                    "assigned_agent": "agent-research",
                    "deps": [],
                    "acceptance_criteria": [],
                    "required_capabilities": ["research"],
                }
                for node_id, label in [
                    ("market", "市场调研"),
                    ("product", "产品调研"),
                ]
            ],
        },
    }
    result = asyncio.run(TaskDecomposer(planner=FailingPlanner()).decompose(
        task,
        group_members=[
            agent_member("agent-research", "ResearchAgent", "research")
        ],
        group_key="grp_exact_topology",
        model="must-not-be-called",
        persist=False,
    ))

    assert result.graph["edges"] == []
    assert result.graph["metadata"]["terminal_nodes"] == ["market", "product"]
    assert {item.agent_id for item in result.assignments} == {"agent-research"}


def test_unknown_capability_from_planner_is_rejected() -> None:
    plan = TaskPlanDraft(
        mode="single_agent",
        rationale=["test"],
        subtasks=[PlanSubtask(
            id="invented",
            label="Invented",
            objective="Invented",
            deliverable="Invented",
            acceptance_criteria=[],
            required_capabilities=["not_in_roster"],
            optional_capabilities=[],
            deps=[],
            estimated_complexity="low",
        )],
        uncovered_requirements=[],
        confidence=1,
    )
    with tempfile.TemporaryDirectory() as temp_dir:
        with pytest.raises(TaskPlanningBlocked, match="未知能力"):
            asyncio.run(TaskDecomposer(
                planner=StaticPlanner(plan),
                store=TaskPlanStore(temp_dir),
            ).decompose(
                source_task(),
                group_members=[agent_member("agent-research", "ResearchAgent", "research")],
                group_key="grp_demo",
                model="unused",
            ))


def test_executable_plan_repairs_stale_uncovered_requirements_when_assignable() -> None:
    plan = TaskPlanDraft(
        mode="single_agent",
        rationale=["任务已有可执行节点。"],
        subtasks=[PlanSubtask(
            id="research",
            label="证据调研",
            objective="收集证据",
            deliverable="证据集",
            acceptance_criteria=["来源明确"],
            required_capabilities=["research"],
            optional_capabilities=[],
            deps=[],
            estimated_complexity="medium",
        )],
        uncovered_requirements=["需要补充公开资料访问能力"],
        confidence=0.86,
    )

    result = asyncio.run(TaskDecomposer(
        planner=StaticPlanner(plan),
    ).decompose(
        source_task(),
        group_members=[agent_member(
            "agent-research",
            "ResearchAgent",
            "research",
        )],
        group_key="grp_repair_uncovered",
        model="unused",
        persist=False,
    ))

    assert result.planning_strategy == "llm_planned"
    assert result.planner_meta["llm_called"] is True
    assert result.planner_meta["repairs"] == [{
        "type": "removed_inconsistent_uncovered_requirements",
        "values": ["需要补充公开资料访问能力"],
    }]


def test_generated_graph_passes_execution_core_contract_when_available() -> None:
    project_root = Path(__file__).resolve().parents[1]
    execution_core = project_root.parent / "temporal_execution_core"
    if not execution_core.exists():
        pytest.skip("temporal_execution_core sibling project is not available")

    local_schema = json.loads(
        (project_root / "gmagent" / "contracts" / "maos_task_graph.schema.json")
        .read_text(encoding="utf-8")
    )
    target_schema = json.loads(
        (execution_core / "schemas" / "task_graph.schema.json").read_text(encoding="utf-8")
    )
    assert local_schema == target_schema

    if str(execution_core) not in sys.path:
        sys.path.insert(0, str(execution_core))
    from maos_runtime.graph.schema import validate_task_graph

    plan = TaskPlanDraft(
        mode="single_agent",
        rationale=["single"],
        subtasks=[PlanSubtask(
            id="execute",
            label="执行",
            objective="执行任务",
            deliverable="结果",
            acceptance_criteria=[],
            required_capabilities=["research"],
            optional_capabilities=[],
            deps=[],
            estimated_complexity="low",
        )],
        uncovered_requirements=[],
        confidence=1,
    )
    with tempfile.TemporaryDirectory() as temp_dir:
        result = asyncio.run(TaskDecomposer(
            planner=StaticPlanner(plan),
            store=TaskPlanStore(temp_dir),
        ).decompose(
            source_task(),
            group_members=[agent_member("agent-research", "ResearchAgent", "research")],
            group_key="grp_contract",
            model="unused",
            persist=False,
        ))
    validate_task_graph(result.graph)
