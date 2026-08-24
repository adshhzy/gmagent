from __future__ import annotations

import asyncio
import json
import sys
import tempfile
from pathlib import Path

import pytest

from gmagent.maos_task_graph import validate_maos_task_graph
from gmagent.task_decomposer import (
    TaskDecomposer,
    TaskPlanningBlocked,
    _capability_is_grounded,
    _leaf_capability_coverage_details,
    _repair_execution_validation_dependencies,
    _split_unassignable_capability_bundles,
    _superseded_fact_plan_issues,
    _repair_superseded_facts_in_plan,
    _task_scope_coverage_details,
)
from gmagent.agent_registry import build_agent_catalog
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


def test_task_planning_blocker_exposes_stable_safe_contract() -> None:
    blocked = TaskPlanningBlocked(["当前 Agent 不覆盖必需能力 spreadsheet"])

    detail = blocked.public_detail()

    assert detail["code"] == "capability_unavailable"
    assert detail["safeToExpose"] is True
    assert "能力" in detail["publicReason"]


class SequencePlanner:
    def __init__(self, plans: list[TaskPlanDraft]) -> None:
        self.plans = list(plans)
        self.payloads: list[dict] = []

    async def plan(self, payload, **kwargs):
        self.payloads.append(payload)
        plan = self.plans[len(self.payloads) - 1]
        return plan, {
            "provider": "test",
            "model": "sequence-planner",
            "latency_ms": 10,
            "attempt_count": 1,
            "provider_call_count": 1,
            "usage": {
                "input_tokens": 100,
                "output_tokens": 20,
                "total_tokens": 120,
                "cache_read_tokens": 80,
            },
        }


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


def test_exact_source_capability_contract_cannot_be_covered_by_node_prose() -> None:
    agents, _issues = build_agent_catalog([
        agent_member("channel-agent", "ChannelAgent", "channel_performance_analysis"),
        agent_member("audience-agent", "AudienceAgent", "audience_research"),
    ])
    plan = TaskPlanDraft(
        mode="single_agent",
        rationale=["combined prose"],
        subtasks=[PlanSubtask(
            id="data_and_audience",
            label="渠道数据与客群洞察",
            objective="分析渠道表现并整理客群洞察",
            deliverable="数据与客群结论",
            acceptance_criteria=["覆盖渠道和客群"],
            required_capabilities=["audience_research"],
            optional_capabilities=[],
            deps=[],
            estimated_complexity="medium",
        )],
        uncovered_requirements=[],
        confidence=0.9,
    )

    details = _task_scope_coverage_details(
        plan,
        {
            "scope": ["渠道策略", "客群洞察"],
            "required_capabilities": [
                "channel_performance_analysis",
                "audience_research",
            ],
        },
        agents,
    )

    exact = next(
        item
        for item in details
        if item["violation_type"] == "explicit_capability_requirement_uncovered"
    )
    assert exact["missing_capabilities"] == ["channel_performance_analysis"]


def test_marketing_domain_coverage_keeps_audience_and_promotion_distinct() -> None:
    agents, _issues = build_agent_catalog([
        agent_member("channel-agent", "ChannelAgent", "channel_performance_analysis"),
        agent_member("audience-agent", "AudienceAgent", "audience_research"),
        agent_member("promotion-agent", "PromotionAgent", "promotion_design"),
        agent_member("budget-agent", "BudgetAgent", "campaign_budget_review"),
        agent_member("compliance-agent", "ComplianceAgent", "marketing_compliance"),
        agent_member("coordinator-agent", "CoordinatorAgent", "campaign_coordination"),
    ])
    plan = TaskPlanDraft(
        mode="multi_agent_dag",
        rationale=["按专业域并行后整合"],
        subtasks=[
            PlanSubtask(
                id=capability,
                label=capability,
                objective=capability,
                deliverable=f"{capability} result",
                acceptance_criteria=["完成"],
                required_capabilities=[capability],
                optional_capabilities=[],
                deps=[],
                estimated_complexity="medium",
            )
            for capability in (
                "channel_performance_analysis",
                "promotion_design",
                "campaign_budget_review",
                "marketing_compliance",
            )
        ] + [PlanSubtask(
            id="campaign_coordination",
            label="活动方案整合",
            objective="整合各专业结论",
            deliverable="完整活动方案",
            acceptance_criteria=["可直接执行"],
            required_capabilities=["campaign_coordination"],
            optional_capabilities=[],
            deps=[
                "channel_performance_analysis",
                "promotion_design",
                "campaign_budget_review",
                "marketing_compliance",
            ],
            estimated_complexity="medium",
        )],
        uncovered_requirements=[],
        confidence=0.9,
    )

    details = _task_scope_coverage_details(
        plan,
        {
            "objective": "整合数据、人群、玩法、预算、合规和上线缺口",
            "deliverable": "团队可直接执行的完整活动方案",
            "scope": ["影响证据", "营销策略", "预算与成本", "合规审查"],
            "acceptance_criteria": [
                "覆盖数据、人群、玩法、预算、合规和上线缺口全部维度",
            ],
        },
        agents,
    )

    missing = [
        item
        for item in details
        if item["violation_type"] == "task_specific_requirement_uncovered"
    ]
    assert [item["specific_domain"] for item in missing] == [
        "marketing_audience",
    ]
    assert missing[0]["capability_options"] == ["audience_research"]


def test_unknown_conceptual_capability_is_not_treated_as_catalog_contract() -> None:
    agents, _issues = build_agent_catalog([
        agent_member("research-agent", "ResearchAgent", "research"),
    ])
    plan = TaskPlanDraft(
        mode="single_agent",
        rationale=["one agent"],
        subtasks=[PlanSubtask(
            id="research",
            label="调研",
            objective="完成调研",
            deliverable="调研报告",
            acceptance_criteria=["信息可核验"],
            required_capabilities=["research"],
            optional_capabilities=[],
            deps=[],
            estimated_complexity="low",
        )],
        uncovered_requirements=[],
        confidence=0.9,
    )

    details = _task_scope_coverage_details(
        plan,
        {"scope": [], "required_capabilities": ["conceptual_unknown"]},
        agents,
    )

    assert not any(
        item["violation_type"] == "explicit_capability_requirement_uncovered"
        for item in details
    )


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


def test_executed_uat_gets_dependencies_on_referenced_specialist_outputs() -> None:
    members = [
        agent_member("data-agent", "DataAgent", "customer_data_mapping"),
        agent_member("sso-agent", "SSOAgent", "enterprise_integration"),
        agent_member("kms-agent", "SecurityAgent", "enterprise_security_review"),
        agent_member("uat-agent", "UATAgent", "acceptance_validation"),
        agent_member("coord-agent", "CoordinatorAgent", "go_live_coordination"),
    ]
    agents, issues = build_agent_catalog(members)
    assert issues == []
    plan = TaskPlanDraft(
        mode="multi_agent_dag",
        rationale=["专业工作并行，完成后执行验收并整合"],
        subtasks=[
            PlanSubtask(
                id="data",
                label="数据映射",
                objective="完成数据映射和首批数据 dry-run",
                deliverable="数据映射结果",
                acceptance_criteria=["抽样数据可用"],
                required_capabilities=["customer_data_mapping"],
                optional_capabilities=[],
                deps=[],
            ),
            PlanSubtask(
                id="sso",
                label="SSO 集成",
                objective="完成正式 SSO 登录与权限同步",
                deliverable="SSO 配置结果",
                acceptance_criteria=["登录成功"],
                required_capabilities=["enterprise_integration"],
                optional_capabilities=[],
                deps=[],
            ),
            PlanSubtask(
                id="kms",
                label="KMS 与审计日志",
                objective="配置 KMS 并准备审计日志导出",
                deliverable="日志导出结果",
                acceptance_criteria=["日志可导出"],
                required_capabilities=["enterprise_security_review"],
                optional_capabilities=[],
                deps=[],
            ),
            PlanSubtask(
                id="uat",
                label="UAT 执行与验收",
                objective="执行登录、权限同步、数据抽样和日志导出测试",
                deliverable="UAT 测试结果与验收签字",
                acceptance_criteria=["失败项重跑后通过"],
                required_capabilities=["acceptance_validation"],
                optional_capabilities=[],
                deps=[],
            ),
            PlanSubtask(
                id="integrate",
                label="整合上线包",
                objective="整合全部结果",
                deliverable="上线包",
                acceptance_criteria=["产物齐全"],
                required_capabilities=["go_live_coordination"],
                optional_capabilities=[],
                deps=["uat"],
            ),
        ],
        uncovered_requirements=[],
        confidence=0.9,
    )

    repairs = _repair_execution_validation_dependencies(plan, agents)

    assert set(plan.subtasks[3].deps) == {"data", "sso", "kms"}
    assert repairs == [{
        "node_id": "uat",
        "action": "added_execution_prerequisite_dependencies",
        "added_deps": ["data", "sso", "kms"],
        "reason": "验收节点承诺执行结果，必须等待其明确引用的专业产物就绪",
    }]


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


def test_autonomous_plan_deterministically_splits_incompatible_agent_bundle() -> None:
    invalid = TaskPlanDraft(
        mode="multi_agent_dag",
        rationale=["combined too much"],
        subtasks=[
            PlanSubtask(
                id="combined-insight",
                label="整合渠道和客群洞察",
                objective="同时分析渠道和客群",
                deliverable="综合洞察输入",
                acceptance_criteria=["覆盖两个专业域"],
                required_capabilities=["channel_analysis", "audience_research"],
                optional_capabilities=[],
                deps=[],
                estimated_complexity="high",
            ),
            PlanSubtask(
                id="finalize",
                label="形成最终交付",
                objective="整理综合洞察",
                deliverable="综合洞察",
                acceptance_criteria=["可直接交付"],
                required_capabilities=[],
                optional_capabilities=[],
                deps=["combined-insight"],
                estimated_complexity="low",
            ),
        ],
        uncovered_requirements=[],
        confidence=0.8,
    )
    planner = SequencePlanner([invalid])

    result = asyncio.run(TaskDecomposer(planner=planner).decompose(
        source_task(),
        group_members=[
            agent_member("agent-channel", "ChannelAgent", "channel_analysis"),
            agent_member("agent-audience", "AudienceAgent", "audience_research"),
        ],
        group_key="grp_assignment_repair",
        model="unused",
        persist=False,
    ))

    assert len(planner.payloads) == 1
    repairs = result.planner_meta["repairs"]
    split = next(
        item
        for item in repairs
        if item.get("type") == "split_unassignable_capability_bundle"
    )
    assert split["original_required_capabilities"] == [
        "channel_analysis",
        "audience_research",
    ]
    assert len(result.graph["nodes"]) == 3
    assert {item.agent_id for item in result.assignments} == {
        "agent-channel",
        "agent-audience",
    }


def test_split_assignable_bundle_clears_stale_uncovered_requirements() -> None:
    plan = TaskPlanDraft(
        mode="multi_agent_dag",
        rationale=["two specialist domains"],
        subtasks=[
            PlanSubtask(
                id="combined",
                label="集成与安全配置",
                objective="完成集成和安全审查",
                deliverable="配置包",
                acceptance_criteria=["两个专业域均完成"],
                required_capabilities=["integration", "security_review"],
                optional_capabilities=[],
                deps=[],
                estimated_complexity="high",
            ),
            PlanSubtask(
                id="finalize",
                label="整合交付",
                objective="整合专业产物",
                deliverable="完整交付包",
                acceptance_criteria=["可直接使用"],
                required_capabilities=[],
                optional_capabilities=[],
                deps=["combined"],
                estimated_complexity="low",
            ),
        ],
        uncovered_requirements=["缺少可同时覆盖集成和安全的单一 Agent"],
        confidence=0.86,
    )

    result = asyncio.run(TaskDecomposer(
        planner=StaticPlanner(plan),
    ).decompose(
        source_task(),
        group_members=[
            agent_member("agent-integration", "IntegrationAgent", "integration"),
            agent_member("agent-security", "SecurityAgent", "security_review"),
        ],
        group_key="grp_split_then_uncovered",
        model="unused",
        persist=False,
    ))

    repair_types = [
        item.get("type") for item in result.planner_meta.get("repairs") or []
    ]
    assert repair_types == [
        "split_unassignable_capability_bundle",
        "removed_inconsistent_uncovered_requirements",
    ]
    assert len(result.graph["nodes"]) == 3


def test_autonomous_plan_retries_when_leaf_hides_an_undeclared_domain() -> None:
    invalid = TaskPlanDraft(
        mode="multi_agent_dag",
        rationale=["combine SSO and security"],
        subtasks=[
            PlanSubtask(
                id="sso_security",
                label="SSO 与 KMS 安全配置",
                objective="完成 SSO metadata、客户 KMS key 和审计日志配置",
                deliverable="SSO 与安全配置包",
                acceptance_criteria=["SSO 可切换", "审计日志保留 180 天"],
                required_capabilities=["enterprise_security_review"],
                optional_capabilities=[],
                deps=[],
                estimated_complexity="high",
            ),
            PlanSubtask(
                id="go_live_package",
                label="上线包整合",
                objective="整合上游配置包",
                deliverable="完整上线包",
                acceptance_criteria=["可直接交付"],
                required_capabilities=["go_live_coordination"],
                optional_capabilities=[],
                deps=["sso_security"],
                estimated_complexity="medium",
            ),
        ],
        uncovered_requirements=[],
        confidence=0.8,
    )
    repaired = TaskPlanDraft(
        mode="multi_agent_dag",
        rationale=["split incompatible leaf domains"],
        subtasks=[
            PlanSubtask(
                id="sso_integration",
                label="SSO 集成",
                objective="完成 SSO metadata 与切换配置",
                deliverable="SSO 配置包",
                acceptance_criteria=["SSO 可切换"],
                required_capabilities=["enterprise_integration"],
                optional_capabilities=[],
                deps=[],
                estimated_complexity="medium",
            ),
            PlanSubtask(
                id="kms_security",
                label="KMS 与审计日志配置",
                objective="配置客户 KMS key 与审计日志",
                deliverable="安全配置包",
                acceptance_criteria=["审计日志保留 180 天"],
                required_capabilities=["enterprise_security_review"],
                optional_capabilities=[],
                deps=[],
                estimated_complexity="medium",
            ),
            PlanSubtask(
                id="go_live_package",
                label="上线包整合",
                objective="整合 SSO 与安全配置包",
                deliverable="完整上线包",
                acceptance_criteria=["可直接交付"],
                required_capabilities=["go_live_coordination"],
                optional_capabilities=[],
                deps=["sso_integration", "kms_security"],
                estimated_complexity="medium",
            ),
        ],
        uncovered_requirements=[],
        confidence=0.95,
    )
    planner = SequencePlanner([invalid, repaired])
    task = {
        "id": "agent_task_sso_security",
        "title": "形成企业上线包",
        "objective": "完成 SSO、客户 KMS key、审计日志和上线包整合",
        "deliverable": "完整上线包",
        "status": "ready_to_dispatch",
    }

    result = asyncio.run(TaskDecomposer(planner=planner).decompose(
        task,
        group_members=[
            agent_member("agent-integration", "IntegrationAgent", "enterprise_integration"),
            agent_member("agent-security", "SecurityAgent", "enterprise_security_review"),
            agent_member("agent-coordinator", "CoordinatorAgent", "go_live_coordination"),
        ],
        group_key="grp_hidden_domain",
        model="unused",
        persist=False,
    ))

    assert len(planner.payloads) == 2
    assert planner.payloads[1]["planning_constraints"][
        "repair_leaf_capability_coverage"
    ] is True
    assert result.planner_meta["strategy"] == (
        "llm_planned_capability_coverage_repair"
    )
    assert {
        item.node_id: item.agent_name for item in result.assignments
    } == {
        "sso_integration": "IntegrationAgent",
        "kms_security": "SecurityAgent",
        "go_live_package": "CoordinatorAgent",
    }


def test_llm_plan_repairs_explicit_task_scope_omission() -> None:
    invalid = TaskPlanDraft(
        mode="multi_agent_dag",
        rationale=["先做人群和预算，再整合"],
        subtasks=[
            PlanSubtask(
                id="audience",
                label="客群洞察",
                objective="分析目标客群",
                deliverable="客群洞察",
                required_capabilities=["audience_research"],
                deps=[],
            ),
            PlanSubtask(
                id="budget",
                label="预算审查",
                objective="核算总预算",
                deliverable="预算结论",
                required_capabilities=["campaign_budget_review"],
                deps=[],
            ),
            PlanSubtask(
                id="package",
                label="上线包整合",
                objective="整合客群和预算结论",
                deliverable="活动上线包",
                required_capabilities=["campaign_coordination"],
                deps=["audience", "budget"],
            ),
        ],
        uncovered_requirements=[],
        confidence=0.9,
    )
    repaired = invalid.model_copy(deep=True)
    repaired.subtasks.insert(0, PlanSubtask(
        id="channel_data",
        label="渠道数据分析",
        objective="分析历史渠道数据和归因表现",
        deliverable="渠道数据结论",
        required_capabilities=["channel_performance_analysis"],
        deps=[],
    ))
    repaired.subtasks[-1].deps = ["channel_data", "audience", "budget"]
    members = [
        agent_member(
            "agent-channel-data", "ChannelDataAgent",
            "channel_performance_analysis",
        ),
        agent_member(
            "agent-audience", "AudienceResearchAgent",
            "audience_research",
        ),
        agent_member(
            "agent-budget", "BudgetReviewAgent",
            "campaign_budget_review",
        ),
        agent_member(
            "agent-coordinator", "CampaignCoordinatorAgent",
            "campaign_coordination",
        ),
    ]
    planner = SequencePlanner([invalid, repaired])
    task = {
        "id": "agent_task_campaign",
        "title": "活动综合交付包",
        "objective": "整合数据、人群和预算形成活动上线包",
        "deliverable": "活动上线包",
        "scope": ["数据", "人群", "预算", "上线缺口"],
        "status": "ready_to_dispatch",
    }

    result = asyncio.run(TaskDecomposer(planner=planner).decompose(
        task,
        group_members=members,
        group_key="grp_scope_coverage",
        model="unused",
        persist=False,
    ))

    assert len(planner.payloads) == 2
    violations = planner.payloads[1]["coverage_violations"]
    assert any(
        item.get("violation_type") == "task_scope_requirement_uncovered"
        and item.get("scope_item") == "数据"
        for item in violations
    )
    assert _task_scope_coverage_details(
        repaired,
        {**task, "scope": task["scope"]},
        build_agent_catalog(members)[0],
    ) == []
    assert {
        item.node_id: item.agent_name for item in result.assignments
    }["channel_data"] == "ChannelDataAgent"


def test_optional_capability_does_not_prove_mandatory_scope_coverage() -> None:
    agents, issues = build_agent_catalog([
        agent_member(
            "agent-audience",
            "AudienceAgent",
            "audience_research",
        ),
        agent_member(
            "agent-data",
            "DataAgent",
            "data_analysis",
        ),
    ])
    assert issues == []
    plan = TaskPlanDraft(
        mode="single_agent",
        rationale=["合并分析"],
        subtasks=[PlanSubtask(
            id="audience_and_data",
            label="人群与数据分析",
            objective="分析目标人群和渠道历史数据",
            deliverable="人群与数据结论",
            required_capabilities=["audience_research"],
            optional_capabilities=["data_analysis"],
            deps=[],
        )],
        uncovered_requirements=[],
        confidence=0.9,
    )

    violations = _task_scope_coverage_details(
        plan,
        {"scope": ["数据"]},
        agents,
    )

    assert len(violations) == 1
    assert violations[0]["missing_domains"] == ["data"]
    assert violations[0]["capability_options_by_domain"]["data"] == [
        "data_analysis"
    ]


def test_security_whitelist_callback_is_not_a_second_integration_domain() -> None:
    agents, issues = build_agent_catalog([
        agent_member(
            "agent-security",
            "SecurityAgent",
            "enterprise_security_review",
        ),
        agent_member(
            "agent-coordinator",
            "CoordinatorAgent",
            "go_live_coordination",
        ),
    ])
    assert issues == []
    plan = TaskPlanDraft(
        mode="multi_agent_dag",
        rationale=["安全配置后整合"],
        subtasks=[
            PlanSubtask(
                id="security_whitelist",
                label="安全白名单",
                objective="获取客户出口 IP CIDR 并配置回调接口安全白名单",
                deliverable="白名单配置及安全审批记录",
                acceptance_criteria=["CIDR 已审核并生效"],
                required_capabilities=["enterprise_security_review"],
                optional_capabilities=[],
                deps=[],
                estimated_complexity="medium",
            ),
            PlanSubtask(
                id="final_package",
                label="上线包整合",
                objective="整合安全配置结果",
                deliverable="完整上线包",
                acceptance_criteria=["可交付"],
                required_capabilities=["go_live_coordination"],
                optional_capabilities=[],
                deps=["security_whitelist"],
                estimated_complexity="low",
            ),
        ],
        uncovered_requirements=[],
        confidence=0.9,
    )

    assert _leaf_capability_coverage_details(plan, agents) == []


def test_cross_specialist_interface_mentions_do_not_duplicate_capabilities() -> None:
    agents, issues = build_agent_catalog([
        agent_member(
            "agent-integration",
            "IntegrationAgent",
            "enterprise_integration",
        ),
        agent_member(
            "agent-security",
            "SecurityAgent",
            "enterprise_security_review",
        ),
        agent_member(
            "agent-coordinator",
            "CoordinatorAgent",
            "go_live_coordination",
        ),
    ])
    assert issues == []
    plan = TaskPlanDraft(
        mode="multi_agent_dag",
        rationale=["按专业域拆分后整合"],
        subtasks=[
            PlanSubtask(
                id="integration_config",
                label="SSO 集成配置",
                objective="完成 SSO metadata 配置，并将回调地址交给安全节点审批",
                deliverable="集成配置包及安全交接说明",
                acceptance_criteria=["SSO 配置可验证"],
                required_capabilities=["enterprise_integration"],
                optional_capabilities=[],
                deps=[],
                estimated_complexity="medium",
            ),
            PlanSubtask(
                id="security_config",
                label="KMS 与白名单配置",
                objective="完成 KMS 和白名单审批，并向集成节点回传安全参数",
                deliverable="安全配置包及集成回传参数",
                acceptance_criteria=["安全配置已生效"],
                required_capabilities=["enterprise_security_review"],
                optional_capabilities=[],
                deps=[],
                estimated_complexity="medium",
            ),
            PlanSubtask(
                id="final_package",
                label="上线包整合",
                objective="整合集成与安全配置结果",
                deliverable="完整上线包",
                acceptance_criteria=["可交付"],
                required_capabilities=["go_live_coordination"],
                optional_capabilities=[],
                deps=["integration_config", "security_config"],
                estimated_complexity="low",
            ),
        ],
        uncovered_requirements=[],
        confidence=0.95,
    )

    assert _leaf_capability_coverage_details(plan, agents) == []


def test_capability_repair_gets_one_stricter_retry_before_blocking() -> None:
    mixed = PlanSubtask(
        id="sso_kms",
        label="SSO 与 KMS 配置",
        objective="完成 SSO metadata、客户 KMS key 和审计日志配置",
        deliverable="SSO 与安全配置包",
        acceptance_criteria=["SSO 可切换", "KMS 与日志策略生效"],
        required_capabilities=["enterprise_integration"],
        optional_capabilities=[],
        deps=[],
        estimated_complexity="high",
    )
    terminal = PlanSubtask(
        id="final_package",
        label="上线包整合",
        objective="整合所有配置包",
        deliverable="完整上线包",
        acceptance_criteria=["可直接交付"],
        required_capabilities=["go_live_coordination"],
        optional_capabilities=[],
        deps=["sso_kms"],
        estimated_complexity="medium",
    )
    invalid = TaskPlanDraft(
        mode="multi_agent_dag",
        rationale=["mixed"],
        subtasks=[mixed, terminal],
        uncovered_requirements=[],
        confidence=0.8,
    )
    failed_repair = invalid.model_copy(deep=True)
    repaired = TaskPlanDraft(
        mode="multi_agent_dag",
        rationale=["split"],
        subtasks=[
            PlanSubtask(
                id="sso",
                label="SSO 集成",
                objective="完成 SSO metadata 与正式证书配置",
                deliverable="SSO 配置包",
                acceptance_criteria=["SSO 可切换"],
                required_capabilities=["enterprise_integration"],
                optional_capabilities=[],
                deps=[],
                estimated_complexity="medium",
            ),
            PlanSubtask(
                id="kms",
                label="KMS 与审计日志",
                objective="完成客户 KMS key 和审计日志配置",
                deliverable="安全配置包",
                acceptance_criteria=["KMS 与日志策略生效"],
                required_capabilities=["enterprise_security_review"],
                optional_capabilities=[],
                deps=[],
                estimated_complexity="medium",
            ),
            PlanSubtask(
                id="final_package",
                label="上线包整合",
                objective="整合 SSO 与安全配置包",
                deliverable="完整上线包",
                acceptance_criteria=["可直接交付"],
                required_capabilities=["go_live_coordination"],
                optional_capabilities=[],
                deps=["sso", "kms"],
                estimated_complexity="medium",
            ),
        ],
        uncovered_requirements=[],
        confidence=0.95,
    )
    planner = SequencePlanner([invalid, failed_repair, repaired])
    task = {
        "id": "agent_task_sso_kms_retry",
        "title": "准备企业上线包",
        "objective": "完成 SSO、客户 KMS key、审计日志并整合上线包",
        "deliverable": "完整上线包",
        "status": "ready_to_dispatch",
    }

    result = asyncio.run(TaskDecomposer(planner=planner).decompose(
        task,
        group_members=[
            agent_member(
                "agent-integration",
                "IntegrationAgent",
                "enterprise_integration",
            ),
            agent_member(
                "agent-security",
                "SecurityAgent",
                "enterprise_security_review",
            ),
            agent_member(
                "agent-coordinator",
                "CoordinatorAgent",
                "go_live_coordination",
            ),
        ],
        group_key="grp_hidden_domain_second_retry",
        model="unused",
        persist=False,
    ))

    assert len(planner.payloads) == 3
    assert planner.payloads[2]["previous_repair_attempt_failed"] is True
    assert planner.payloads[2]["coverage_violations"][0]["node_id"] == (
        "sso_kms"
    )
    assert result.planner_meta["repair_succeeded"] is True
    assert {item.node_id for item in result.assignments} == {
        "sso",
        "kms",
        "final_package",
    }
def test_autonomous_plan_retries_and_removes_ungrounded_agent_domain() -> None:
    def node(node_id: str, capability: str, deps: list[str] | None = None) -> PlanSubtask:
        return PlanSubtask(
            id=node_id,
            label=node_id,
            objective=node_id,
            deliverable=f"{node_id} output",
            acceptance_criteria=["可验证"],
            required_capabilities=[capability],
            optional_capabilities=[],
            deps=deps or [],
            estimated_complexity="medium",
        )

    invalid = TaskPlanDraft(
        mode="multi_agent_dag",
        rationale=["incorrectly used every available Agent"],
        subtasks=[
            node("prepare_data", "customer_data_mapping"),
            node("review_security", "enterprise_security_review"),
            node("lookup_contract", "contract_lookup"),
            node(
                "assemble_package",
                "go_live_coordination",
                ["prepare_data", "review_security", "lookup_contract"],
            ),
        ],
        uncovered_requirements=[],
        confidence=0.8,
    )
    repaired = TaskPlanDraft(
        mode="multi_agent_dag",
        rationale=["removed ungrounded contract work"],
        subtasks=[
            node("prepare_data", "customer_data_mapping"),
            node("review_security", "enterprise_security_review"),
            node(
                "assemble_package",
                "go_live_coordination",
                ["prepare_data", "review_security"],
            ),
        ],
        uncovered_requirements=[],
        confidence=0.95,
    )
    planner = SequencePlanner([invalid, repaired])
    task = {
        "id": "agent_task_go_live",
        "title": "准备客户上线切换包",
        "objective": "汇总数据映射、安全控制和切换回滚方案",
        "deliverable": "完整上线切换包",
        "scope": ["数据映射", "KMS、日志和白名单安全审查", "切换与回滚"],
        "evidence_context": [
            {"message_id": "m1", "text": "3 万数据手机号空值用 null"},
            {"message_id": "m2", "text": "日志保留 180 天并使用客户 KMS key"},
        ],
        "status": "ready_to_dispatch",
    }

    result = asyncio.run(TaskDecomposer(planner=planner).decompose(
        task,
        group_members=[
            agent_member("agent-data", "DataAgent", "customer_data_mapping"),
            agent_member("agent-security", "SecurityAgent", "enterprise_security_review"),
            agent_member("agent-contract", "ContractAgent", "contract_lookup"),
            agent_member("agent-coordinator", "CoordinatorAgent", "go_live_coordination"),
        ],
        group_key="grp_scope_grounding",
        model="unused",
        persist=False,
    ))

    assert len(planner.payloads) == 2
    assert planner.payloads[1]["planning_constraints"]["repair_ungrounded_scope"] is True
    assert "lookup_contract:contract_lookup" in planner.payloads[1]["validation_feedback"][0]
    capabilities = {
        capability
        for node_value in result.graph["nodes"]
        for capability in node_value["metadata"].get("required_capabilities", [])
    }
    assert "contract_lookup" not in capabilities
    assert result.planner_meta["strategy"] == "llm_planned_scope_grounding_repair"
    assert result.planner_meta["repair_succeeded"] is True


def test_autonomous_plan_retries_when_it_reuses_corrected_batch_size() -> None:
    invalid = TaskPlanDraft(
        mode="single_agent",
        rationale=["prepare data"],
        subtasks=[PlanSubtask(
            id="prepare_data",
            label="准备数据",
            objective="准备一期数据 dry-run",
            deliverable="dry-run 结果",
            acceptance_criteria=["按 30 万首批规模评估运行时间"],
            required_capabilities=["customer_data_mapping"],
            optional_capabilities=[],
            deps=[],
            estimated_complexity="medium",
        )],
        uncovered_requirements=[],
        confidence=0.85,
    )
    repaired = TaskPlanDraft(
        mode="single_agent",
        rationale=["use latest correction"],
        subtasks=[PlanSubtask(
            id="prepare_data",
            label="准备数据",
            objective="准备一期 3 万员工数据 dry-run",
            deliverable="dry-run 结果",
            acceptance_criteria=["按 3 万首批规模评估运行时间"],
            required_capabilities=["customer_data_mapping"],
            optional_capabilities=[],
            deps=[],
            estimated_complexity="medium",
        )],
        uncovered_requirements=[],
        confidence=0.95,
    )
    planner = SequencePlanner([invalid, repaired])
    task = {
        "id": "agent_task_data",
        "title": "准备客户上线数据",
        "objective": "完成一期员工数据 dry-run",
        "deliverable": "数据验证结果",
        "scope": ["客户数据映射与迁移"],
        "evidence_context": [
            {"message_id": "m10", "text": "首批是不是 30 万员工？"},
            {
                "message_id": "m11",
                "text": "不是不是，30 万是集团总人数，这次一期只有 3 万。这个数字上次说错过。",
            },
        ],
        "status": "ready_to_dispatch",
    }

    result = asyncio.run(TaskDecomposer(planner=planner).decompose(
        task,
        group_members=[agent_member(
            "agent-data",
            "DataAgent",
            "customer_data_mapping",
        )],
        group_key="grp_fact_precedence",
        model="unused",
        persist=False,
    ))

    assert len(planner.payloads) == 2
    assert planner.payloads[1]["planning_constraints"][
        "repair_fact_precedence"
    ] is True
    assert "30万" in planner.payloads[1]["validation_feedback"][0].replace(" ", "")
    assert result.planner_meta["strategy"] == "llm_planned_fact_precedence_repair"
    assert result.planner_meta["repair_succeeded"] is True
    assert "3 万" in result.graph["nodes"][0]["agent"]["prompt"]
    assert "30 万首批" not in result.graph["nodes"][0]["agent"]["prompt"]


def test_autonomous_plan_deterministically_repairs_repeated_corrected_fact() -> None:
    invalid = TaskPlanDraft(
        mode="single_agent",
        rationale=["集团总人数 30 万，本次一期仍按 30 万准备"],
        subtasks=[PlanSubtask(
            id="prepare_data",
            label="一期数据准备",
            objective="准备一期 30 万员工数据 dry-run",
            deliverable="首批数据验证结果",
            acceptance_criteria=["按 30 万首批规模评估运行时间"],
            required_capabilities=["customer_data_mapping"],
            optional_capabilities=[],
            deps=[],
            estimated_complexity="medium",
        )],
        uncovered_requirements=[],
        confidence=0.85,
    )
    planner = SequencePlanner([invalid, invalid.model_copy(deep=True)])
    task = {
        "id": "agent_task_data_repeated_error",
        "title": "准备客户上线数据",
        "objective": "完成一期员工数据 dry-run",
        "deliverable": "数据验证结果",
        "scope": ["客户数据映射与迁移"],
        "evidence_context": [{
            "message_id": "m11",
            "text": "不是，30 万是集团总人数，这次一期只有 3 万，之前说错了。",
        }],
        "status": "ready_to_dispatch",
    }

    result = asyncio.run(TaskDecomposer(planner=planner).decompose(
        task,
        group_members=[agent_member(
            "agent-data",
            "DataAgent",
            "customer_data_mapping",
        )],
        group_key="grp_fact_precedence_repeated_error",
        model="unused",
        persist=False,
    ))

    assert len(planner.payloads) == 2
    assert result.planner_meta["repair_succeeded"] is True
    repair_types = {
        item.get("type")
        for item in result.planner_meta["repairs"]
        if isinstance(item, dict)
    }
    assert "superseded_fact_deterministically_rewritten" in repair_types
    prompt = result.graph["nodes"][0]["agent"]["prompt"]
    assert "一期 3 万" in prompt
    assert "30 万首批" not in prompt


def test_corrected_fact_validator_does_not_join_independent_plan_fields() -> None:
    plan = TaskPlanDraft(
        mode="single_agent",
        rationale=["集团总人数 30 万"],
        subtasks=[PlanSubtask(
            id="prepare_data",
            label="一期数据准备",
            objective="准备一期 3 万员工数据 dry-run",
            deliverable="dry-run 结果",
            acceptance_criteria=["按 3 万首批规模评估运行时间"],
            required_capabilities=["customer_data_mapping"],
            optional_capabilities=[],
            deps=[],
            estimated_complexity="medium",
        )],
        uncovered_requirements=[],
        confidence=0.95,
    )
    task = {
        "evidence_context": [{
            "message_id": "m11",
            "text": "不是，30 万是集团总人数，这次一期只有 3 万。",
        }],
    }

    assert _superseded_fact_plan_issues(plan, task) == []


def test_corrected_fact_validator_allows_explicit_global_total_context() -> None:
    plan = TaskPlanDraft(
        mode="single_agent",
        rationale=["本次一期按 3 万人执行，30 万是集团总人数，仅作为总体背景。"],
        subtasks=[PlanSubtask(
            id="prepare_data",
            label="数据准备",
            objective="准备一期员工数据 dry-run",
            deliverable="dry-run 结果",
            acceptance_criteria=["首批规模必须是 3 万"],
            required_capabilities=["customer_data_mapping"],
            optional_capabilities=[],
            deps=[],
            estimated_complexity="medium",
        )],
        uncovered_requirements=[],
        confidence=0.95,
    )
    task = {
        "evidence_context": [{
            "message_id": "m11",
            "text": "不是，30 万是集团总人数，这次一期只有 3 万。",
        }],
    }

    assert _superseded_fact_plan_issues(plan, task) == []


def test_corrected_fact_deterministic_repair_preserves_qualified_global_total() -> None:
    plan = TaskPlanDraft(
        mode="single_agent",
        rationale=["集团总人数 30 万，本次一期按 30 万准备"],
        subtasks=[PlanSubtask(
            id="prepare_data",
            label="一期数据准备",
            objective="准备 30 万员工首批 dry-run",
            deliverable="首批 30 万数据验证结果",
            acceptance_criteria=["按 30 万一期规模评估运行时间"],
            required_capabilities=["customer_data_mapping"],
            optional_capabilities=[],
            deps=[],
            estimated_complexity="medium",
        )],
        uncovered_requirements=[],
        confidence=0.95,
    )
    task = {
        "evidence_context": [{
            "message_id": "m11",
            "text": "不是，30 万是集团总人数，这次一期只有 3 万。",
        }],
    }

    repairs = _repair_superseded_facts_in_plan(plan, task)

    assert repairs
    assert "集团总人数 30 万" in plan.rationale[0]
    assert "本次一期按 3 万准备" in plan.rationale[0]
    assert "3 万员工首批" in plan.subtasks[0].objective
    assert "首批 3 万" in plan.subtasks[0].deliverable
    assert "3 万一期" in plan.subtasks[0].acceptance_criteria[0]
    assert _superseded_fact_plan_issues(plan, task) == []


def test_autonomous_plan_realigns_exact_but_semantically_wrong_capability() -> None:
    plan = TaskPlanDraft(
        mode="single_agent",
        rationale=["prepare KMS and audit settings"],
        subtasks=[PlanSubtask(
            id="kms-log",
            label="KMS 与审计日志配置",
            objective="配置客户 KMS key，并设置审计日志保留 180 天",
            deliverable="KMS 与日志配置清单",
            acceptance_criteria=["不得使用平台默认 key"],
            required_capabilities=["enterprise_integration"],
            optional_capabilities=[],
            deps=[],
            estimated_complexity="medium",
        )],
        uncovered_requirements=[],
        confidence=0.9,
    )
    planner = StaticPlanner(plan)
    task = {
        "id": "agent_task_kms",
        "title": "落实 KMS 与审计日志配置",
        "objective": "使用客户 KMS key，审计日志保留 180 天",
        "deliverable": "安全配置清单",
        "status": "ready_to_dispatch",
    }

    result = asyncio.run(TaskDecomposer(planner=planner).decompose(
        task,
        group_members=[
            agent_member(
                "agent-integration",
                "EnterpriseIntegrationAgent",
                "enterprise_integration",
            ),
            agent_member(
                "agent-security",
                "EnterpriseSecurityAgent",
                "enterprise_security_review",
            ),
        ],
        group_key="grp_capability_alignment",
        model="unused",
        persist=False,
    ))

    assert result.assignments[0].agent_name == "EnterpriseSecurityAgent"
    assert result.graph["nodes"][0]["metadata"]["required_capabilities"] == [
        "enterprise_security_review"
    ]
    assert any(
        item.get("action") == "realigned_semantically_mismatched_capability"
        for item in result.planner_meta["repairs"]
    )


def test_autonomous_plan_preserves_grounded_risk_specialist_for_cutover_input() -> None:
    plan = TaskPlanDraft(
        mode="multi_agent_dag",
        rationale=["迁移风险审查结果进入切换包"],
        subtasks=[
            PlanSubtask(
                id="risk_review_node",
                label="迁移风险审查与回滚演练",
                objective="审查迁移风险并验证回滚演练",
                deliverable="风险审查结论，供完整切换包使用",
                acceptance_criteria=["包含风险缓解措施"],
                required_capabilities=["risk_review"],
                optional_capabilities=[],
                deps=[],
                estimated_complexity="medium",
            ),
            PlanSubtask(
                id="assemble_cutover",
                label="形成切换包",
                objective="整合迁移和风险结论",
                deliverable="完整切换包",
                acceptance_criteria=["包含风险结论"],
                required_capabilities=["cutover_coordination"],
                optional_capabilities=[],
                deps=["risk_review_node"],
                estimated_complexity="medium",
            ),
        ],
        uncovered_requirements=[],
        confidence=0.9,
    )

    result = asyncio.run(TaskDecomposer(planner=StaticPlanner(plan)).decompose(
        {
            "id": "agent_task_cutover_risk",
            "title": "迁移切换包",
            "objective": "审查迁移风险并形成切换包",
            "deliverable": "完整切换包",
            "status": "ready_to_dispatch",
            "risks": ["一次性切换风险过高"],
        },
        group_members=[
            agent_member("agent-risk", "RiskAgent", "risk_review"),
            agent_member(
                "agent-coordinator",
                "CoordinatorAgent",
                "cutover_coordination",
            ),
        ],
        group_key="grp_preserve_risk_specialist",
        model="unused",
        persist=False,
    ))

    assignments = {item.node_id: item.agent_id for item in result.assignments}
    assert assignments["risk_review_node"] == "agent-risk"
    assert assignments["assemble_cutover"] == "agent-coordinator"
    assert not any(
        item.get("node_id") == "risk_review_node"
        and item.get("action") == "realigned_semantically_mismatched_capability"
        for item in result.planner_meta.get("repairs", [])
    )


def test_planner_and_graph_receive_resolved_evidence_context() -> None:
    plan = TaskPlanDraft(
        mode="single_agent",
        rationale=["single"],
        subtasks=[PlanSubtask(
            id="assess",
            label="评估影响",
            objective="评估支付影响",
            deliverable="影响结论",
            acceptance_criteria=["结论引用群聊证据"],
            required_capabilities=["research"],
            optional_capabilities=[],
            deps=[],
            estimated_complexity="medium",
        )],
        uncovered_requirements=[],
        confidence=1,
    )
    planner = StaticPlanner(plan)
    task = {
        **source_task(),
        "evidence_message_ids": ["m-impact"],
        "evidence_context": [{
            "message_id": "m-impact",
            "author": "数据-木子",
            "timestamp": "2026-07-31T09:18:15+08:00",
            "text": "09:01 开始，失败订单 386 笔，华东二区占 61%。",
        }],
    }

    result = asyncio.run(TaskDecomposer(planner=planner).decompose(
        task,
        group_members=[agent_member("agent-research", "ResearchAgent", "research")],
        group_key="grp_evidence",
        model="unused",
        persist=False,
    ))

    assert planner.payloads[0]["task"]["evidence_context"] == task["evidence_context"]
    assert result.graph["input"]["evidence_context"] == task["evidence_context"]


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


def test_runtime_context_delivery_prevents_inline_history_only_block() -> None:
    task = {
        **source_task(),
        "runtime_context_contract": {
            "delivery_owner": "semantic-schedule",
            "delivery_phase": "before_agent_execution",
            "delivery_guaranteed": True,
            "available_at_runtime": ["recent_window", "recalled_messages"],
            "missing_context_policy": "execute_with_available_context",
        },
    }
    planner = StaticPlanner(TaskPlanDraft(
        mode="blocked",
        rationale=["规划请求没有提供群聊历史消息上下文"],
        subtasks=[],
        uncovered_requirements=[],
        confidence=0.8,
    ))
    with tempfile.TemporaryDirectory() as temp_dir:
        result = asyncio.run(TaskDecomposer(
            planner=planner,
            store=TaskPlanStore(temp_dir),
        ).decompose(
            task,
            group_members=[agent_member("agent-general", "GeneralAgent", "general")],
            group_key="grp-runtime-context",
            model="unused",
        ))

    assert result.planning_mode == "single_agent"
    assert result.graph["nodes"][0]["id"] == "execute_with_runtime_context"
    assert any(
        repair.get("type") == "runtime_context_delivery_fallback"
        for repair in result.planner_meta["repairs"]
    )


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


def test_conceptual_recommended_team_capability_is_normalized_to_catalog_id() -> None:
    plan = TaskPlanDraft(
        mode="single_agent",
        rationale=["verify source"],
        subtasks=[PlanSubtask(
            id="verify_licensing",
            label="核实授权来源",
            objective="核实图片授权来源和历史使用证据",
            deliverable="授权来源核实报告",
            acceptance_criteria=["证据可追溯"],
            required_capabilities=["source_verification"],
            optional_capabilities=["invented_optional"],
            deps=[],
            estimated_complexity="medium",
        )],
        uncovered_requirements=[],
        confidence=0.9,
    )
    planner = StaticPlanner(plan)
    task = {
        **source_task(),
        "recommended_team": [{
            "id": "agent-research",
            "name": "AudienceResearchAgent",
            "matched": ["source_verification"],
        }],
    }

    result = asyncio.run(TaskDecomposer(planner=planner).decompose(
        task,
        group_members=[agent_member(
            "agent-research",
            "AudienceResearchAgent",
            "audience_research",
        )],
        group_key="grp_capability_alias",
        model="unused",
        persist=False,
    ))

    assert result.assignments[0].agent_id == "agent-research"
    assert result.graph["nodes"][0]["metadata"]["required_capabilities"] == [
        "audience_research"
    ]
    assert result.graph["nodes"][0]["metadata"]["optional_capabilities"] == []
    assert planner.payloads[0]["task"]["recommended_team"] == [{
        "id": "agent-research",
        "name": "AudienceResearchAgent",
    }]
    assert {item["action"] for item in result.planner_meta["repairs"]} == {
        "normalized_conceptual_capability_alias",
        "normalized_optional_capabilities",
    }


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


@pytest.mark.parametrize(
    ("capability_id", "descriptor", "task_text"),
    [
        ("research", "公开资料检索与竞品调研", "收集三家竞品 AI 搜索收费方式和公开来源"),
        ("pricing_analysis", "价格分析与归一化", "对免费额度、按量价格和超额计费做价盘分析"),
        ("synthesis", "综合结论与建议", "基于对比结果形成两条定价建议"),
    ],
)
def test_generic_planning_capability_is_grounded_by_chinese_task_semantics(
    capability_id: str,
    descriptor: str,
    task_text: str,
) -> None:
    assert _capability_is_grounded(capability_id, descriptor, task_text) is True

def test_general_execution_capability_covers_runtime_task_requirements() -> None:
    agents, issues = build_agent_catalog([
        {
            "id": "agent-runtime",
            "displayName": "Runtime Agent",
            "actorType": "agent",
            "metadata": {
                "capabilities": [{
                    "id": "general_execution",
                    "name": "General Agent task execution",
                }],
                "execution": {"backend": "multica_job"},
            },
        }
    ])

    assert issues == []
    assert agents[0].covers(["spreadsheet_generation", "file_delivery"])
