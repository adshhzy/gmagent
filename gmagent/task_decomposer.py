from __future__ import annotations

import re
from typing import Any, Protocol

from pydantic import ValidationError

from .agent_registry import (
    AgentAssignmentError,
    AgentCatalogError,
    AgentProfile,
    assign_plan,
    build_agent_catalog,
    resolve_agent_reference,
)
from .maos_task_graph import build_maos_task_graph, graph_sha256
from .schema import UserExecutionPlan
from .structured_llm import run_structured_skill
from .task_decomposition_schema import (
    AgentAssignment,
    PlanSubtask,
    TaskDecompositionResult,
    TaskPlanDraft,
)
from .task_decomposition_skill import (
    TASK_DECOMPOSITION_INSTRUCTIONS,
    TASK_PLAN_OUTPUT_SCHEMA,
    mock_task_plan,
    parse_task_plan_output,
)
from .task_plan_store import TaskPlanStore


class TaskPlanningBlocked(ValueError):
    def __init__(self, issues: list[str], *, planner_meta: dict[str, Any] | None = None) -> None:
        self.issues = issues
        self.planner_meta = planner_meta or {}
        super().__init__("任务拆解被阻止：" + "；".join(issues))


class TaskPlanner(Protocol):
    async def plan(
        self,
        payload: dict[str, Any],
        *,
        model: str,
        force_mock: bool,
        reasoning_effort: str | None,
        timeout_seconds: float | None,
    ) -> tuple[TaskPlanDraft, dict[str, Any]]: ...


class LLMTaskPlanner:
    async def plan(
        self,
        payload: dict[str, Any],
        *,
        model: str,
        force_mock: bool,
        reasoning_effort: str | None,
        timeout_seconds: float | None,
    ) -> tuple[TaskPlanDraft, dict[str, Any]]:
        return await run_structured_skill(
            payload,
            instructions=TASK_DECOMPOSITION_INSTRUCTIONS,
            output_name="gmagent_task_plan_v1",
            output_schema=TASK_PLAN_OUTPUT_SCHEMA,
            parse_output=parse_task_plan_output,
            model=model,
            force_mock=force_mock,
            mock_factory=mock_task_plan,
            reasoning_effort=reasoning_effort,
            timeout_seconds=timeout_seconds,
        )


class TaskDecomposer:
    def __init__(
        self,
        *,
        planner: TaskPlanner | None = None,
        store: TaskPlanStore | None = None,
    ) -> None:
        self.planner = planner or LLMTaskPlanner()
        self.store = store or TaskPlanStore()

    async def decompose(
        self,
        task: dict[str, Any],
        *,
        group_members: list[dict[str, Any]],
        group_key: str,
        model: str,
        source_agent_task_id: str | None = None,
        source_task_id: str | None = None,
        force_mock: bool = False,
        persist: bool = True,
        reasoning_effort: str | None = None,
        timeout_seconds: float | None = None,
    ) -> TaskDecompositionResult:
        normalized_task = _normalize_task(task)
        _validate_source_task(normalized_task)
        source_agent_task_id = source_agent_task_id or _optional_text(
            normalized_task.get("id")
            if str(normalized_task.get("id") or "").startswith("agent_task")
            else normalized_task.get("source_agent_task_id")
        )
        source_task_id = source_task_id or _optional_text(
            normalized_task.get("source_task_id")
        )

        agents, catalog_issues = build_agent_catalog(group_members)
        if not agents:
            raise TaskPlanningBlocked(
                catalog_issues or ["群内没有配置 metadata.execution.backend 的可执行 Agent"]
            )
        coordinator_id = _authorized_coordinator(normalized_task, agents)
        user_plan = _user_execution_plan(normalized_task)
        fixed_assignments: dict[str, str] = {}
        preferred_assignments: dict[str, str] = {}
        if user_plan is not None:
            (
                plan,
                fixed_assignments,
                preferred_assignments,
                binding_diagnostics,
            ) = _compile_user_execution_plan(user_plan, agents)
            planning_strategy = user_plan.mode
            if (
                user_plan.mode == "user_guided"
                and _guided_plan_needs_refinement(
                    plan,
                    agents,
                    fixed_assignments,
                )
            ):
                original_plan = plan
                # Keep the reusable Agent roster at the front so multiple tasks in
                # the same group can share a provider-side prompt-cache prefix.
                payload = {
                    "available_agents": [
                        item.to_planner_dict() for item in agents
                    ],
                    "planning_constraints": {
                        "max_subtasks": 8,
                        "graph_type": "dag",
                        "preserve_guided_node_ids": True,
                        "preserve_guided_node_order": True,
                        "preserve_guided_dependencies": True,
                        "fixed_agent_ids_by_node": fixed_assignments,
                    },
                    "task": normalized_task,
                    "guided_plan": original_plan.model_dump(),
                    "complexity_signals": _complexity_signals(
                        normalized_task,
                        agents,
                    ),
                }
                proposed_plan, planner_meta = await self.planner.plan(
                    payload,
                    model=model,
                    force_mock=force_mock,
                    reasoning_effort=reasoning_effort,
                    timeout_seconds=timeout_seconds,
                )
                plan, guided_diagnostics = _merge_guided_refinement(
                    original_plan,
                    proposed_plan,
                )
                repairs = _repair_guided_capability_sets(
                    plan,
                    agents,
                    fixed_assignments,
                )
                planner_meta = {
                    **planner_meta,
                    "strategy": "user_guided_refinement",
                    "llm_called": True,
                    "binding_diagnostics": binding_diagnostics,
                    "guided_diagnostics": guided_diagnostics,
                    "repairs": repairs,
                }
            else:
                repairs = _repair_guided_capability_sets(
                    plan,
                    agents,
                    fixed_assignments,
                ) if user_plan.mode == "user_guided" else []
                planner_meta = {
                    "provider": "deterministic",
                    "model": None,
                    "strategy": planning_strategy,
                    "llm_called": False,
                    "binding_diagnostics": binding_diagnostics,
                    "repairs": repairs,
                }
        else:
            planning_strategy = "llm_planned"
            payload = {
                "available_agents": [item.to_planner_dict() for item in agents],
                "planning_constraints": {
                    "max_subtasks": 8,
                    "graph_type": "dag",
                    "require_single_terminal_for_overall_deliverable": True,
                    "authorized_coordinator_agent_id": coordinator_id,
                },
                "task": normalized_task,
                "complexity_signals": _complexity_signals(normalized_task, agents),
            }
            plan, planner_meta = await self.planner.plan(
                payload,
                model=model,
                force_mock=force_mock,
                reasoning_effort=reasoning_effort,
                timeout_seconds=timeout_seconds,
            )
            planner_meta = {
                **planner_meta,
                "strategy": "llm_planned",
                "llm_called": True,
            }
        removed_uncovered = _repair_executable_uncovered_requirements(
            plan,
            agents,
        )
        if removed_uncovered:
            planner_meta = {
                **planner_meta,
                "repairs": [
                    *(
                        planner_meta.get("repairs", [])
                        if isinstance(planner_meta.get("repairs"), list)
                        else []
                    ),
                    {
                        "type": "removed_inconsistent_uncovered_requirements",
                        "values": removed_uncovered,
                    },
                ],
            }
        try:
            _validate_plan_against_catalog(
                plan,
                agents,
                require_single_terminal=user_plan is None,
            )
        except TaskPlanningBlocked as exc:
            raise TaskPlanningBlocked(
                exc.issues,
                planner_meta=planner_meta,
            ) from exc
        if plan.mode == "blocked":
            raise TaskPlanningBlocked(
                [*plan.rationale, *plan.uncovered_requirements]
                or ["规划器未能形成安全的可执行计划"],
                planner_meta=planner_meta,
            )
        try:
            assignments = assign_plan(
                plan,
                agents,
                coordinator_agent_id=coordinator_id if user_plan is None else None,
                fixed_agent_ids_by_node=fixed_assignments,
                preferred_agent_ids_by_node=preferred_assignments,
                enforce_multi_agent_spread=user_plan is None,
            )
        except (AgentCatalogError, AgentAssignmentError) as exc:
            raise TaskPlanningBlocked([str(exc)], planner_meta=planner_meta) from exc

        fidelity = _user_plan_fidelity(
            user_plan,
            plan,
            assignments,
            fixed_assignments,
        )
        if fidelity is not None and fidelity.get("status") != "passed":
            raise TaskPlanningBlocked([
                "用户执行计划保真校验失败，系统拒绝发布被改写的执行图"
            ], planner_meta=planner_meta)
        graph = build_maos_task_graph(
            task=normalized_task,
            plan=plan,
            assignments=assignments,
            agents=agents,
            group_key=group_key,
            source_agent_task_id=source_agent_task_id,
            source_task_id=source_task_id,
            planner_model=(
                str(planner_meta.get("model") or model)
                if user_plan is None
                else None
            ),
            planning_strategy=planning_strategy,
            plan_origin="user" if user_plan is not None else "system",
            user_plan_fidelity=fidelity,
        )
        digest = graph_sha256(graph)
        graph_path: str | None = None
        if persist:
            stored_path, digest = self.store.save(
                graph,
                group_key=group_key,
                source_agent_task_id=source_agent_task_id,
                source_task_id=source_task_id,
            )
            graph_path = str(stored_path)
        return TaskDecompositionResult(
            planning_mode=plan.mode,
            planning_strategy=planning_strategy,
            plan_origin="user" if user_plan is not None else "system",
            source_agent_task_id=source_agent_task_id,
            source_task_id=source_task_id,
            graph=graph,
            graph_path=graph_path,
            graph_sha256=digest,
            assignments=assignments,
            planner_meta=planner_meta,
            validation={
                "local_contract": "passed",
                "catalog_warnings": catalog_issues,
                "remote_preview": "not_requested",
                "user_plan_fidelity": fidelity,
            },
        )

    async def decompose_dispatch_payload(
        self,
        payload: dict[str, Any],
        *,
        model: str,
        force_mock: bool = False,
        persist: bool = True,
    ) -> TaskDecompositionResult:
        agent_task = payload.get("agentTask") or payload.get("agent_task")
        group = payload.get("group")
        if not isinstance(agent_task, dict):
            raise TaskPlanningBlocked(["dispatch payload 缺少 agentTask"])
        if not isinstance(group, dict):
            raise TaskPlanningBlocked(["dispatch payload 缺少 group"])
        members = group.get("members") if isinstance(group.get("members"), list) else []
        group_key = str(group.get("groupKey") or group.get("group_key") or "").strip()
        if not group_key:
            raise TaskPlanningBlocked(["dispatch payload 缺少 groupKey"])
        return await self.decompose(
            agent_task,
            group_members=members,
            group_key=group_key,
            model=model,
            source_agent_task_id=_optional_text(agent_task.get("id")),
            source_task_id=_optional_text(agent_task.get("source_task_id")),
            force_mock=force_mock,
            persist=persist,
        )


def _normalize_task(task: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(task, dict):
        raise TaskPlanningBlocked(["task 必须是 JSON object"])
    normalized = dict(task)
    description = normalized.get("task_description")
    if isinstance(description, dict):
        normalized = {**description, **{key: value for key, value in normalized.items() if key != "task_description"}}
    normalized.setdefault("title", "未命名任务")
    for field in [
        "participants", "scope", "inputs", "execution_steps",
        "acceptance_criteria", "constraints", "dependencies", "risks",
        "evidence_message_ids", "reason_codes",
    ]:
        value = normalized.get(field)
        if value is None:
            normalized[field] = []
        elif not isinstance(value, list):
            normalized[field] = [str(value)]
    return normalized


def _validate_source_task(task: dict[str, Any]) -> None:
    issues: list[str] = []
    if not str(task.get("title") or task.get("objective") or task.get("description") or "").strip():
        issues.append("任务缺少 title/objective/description")
    if task.get("has_unresolved_conflicts"):
        issues.append("任务仍有未解决事实冲突")
    status = str(task.get("status") or "active").lower()
    if status in {"cancelled", "completed", "failed"}:
        issues.append(f"任务状态 {status} 不允许生成新执行图")
    if len(task.get("execution_steps") or []) > 30:
        issues.append("任务 execution_steps 超过规划输入上限 30")
    if issues:
        raise TaskPlanningBlocked(issues)


def _authorized_coordinator(task: dict[str, Any], agents: list[AgentProfile]) -> str | None:
    reason_codes = {str(item) for item in task.get("reason_codes") or []}
    if not {"explicit_owner", "authorized_decision"}.issubset(reason_codes):
        return None
    reference = _optional_text(task.get("target_agent") or task.get("owner"))
    coordinator = resolve_agent_reference(reference, agents)
    if reference and not coordinator:
        raise TaskPlanningBlocked([f"明确指定的 Agent {reference} 没有可执行路由"])
    return coordinator


def _complexity_signals(task: dict[str, Any], agents: list[AgentProfile]) -> dict[str, Any]:
    capability_ids = {
        capability.id for agent in agents for capability in agent.capabilities
    }
    return {
        "execution_step_count": len(task.get("execution_steps") or []),
        "scope_item_count": len(task.get("scope") or []),
        "acceptance_criteria_count": len(task.get("acceptance_criteria") or []),
        "dependency_count": len(task.get("dependencies") or []),
        "risk_count": len(task.get("risks") or []),
        "available_agent_count": len(agents),
        "available_capability_count": len(capability_ids),
        "has_single_overall_deliverable": bool(task.get("deliverable")),
    }


def _validate_plan_against_catalog(
    plan: TaskPlanDraft,
    agents: list[AgentProfile],
    *,
    require_single_terminal: bool = True,
) -> None:
    issues: list[str] = []
    if len(plan.subtasks) > 8:
        issues.append("规划器生成超过 8 个子任务")
    known_capabilities = {
        capability.id.casefold(): capability.id
        for agent in agents
        for capability in agent.capabilities
    }
    for node in plan.subtasks:
        for capability in [*node.required_capabilities, *node.optional_capabilities]:
            if capability.casefold() not in known_capabilities:
                issues.append(f"子任务 {node.id} 使用了未知能力 {capability}")
    if plan.mode == "multi_agent_dag" and require_single_terminal:
        referenced = {dep for node in plan.subtasks for dep in node.deps}
        terminals = [node.id for node in plan.subtasks if node.id not in referenced]
        if len(terminals) != 1:
            issues.append(
                "多 Agent DAG 必须有且只有一个最终交付节点，当前为："
                + ", ".join(terminals)
            )
    if plan.mode != "blocked" and plan.uncovered_requirements:
        issues.append("可执行计划不能保留 uncovered_requirements")
    if issues:
        raise TaskPlanningBlocked(issues)


def _repair_executable_uncovered_requirements(
    plan: TaskPlanDraft,
    agents: list[AgentProfile],
) -> list[str]:
    if plan.mode == "blocked" or not plan.uncovered_requirements:
        return []
    every_node_is_assignable = all(
        any(agent.covers(node.required_capabilities) for agent in agents)
        for node in plan.subtasks
    )
    if not every_node_is_assignable:
        return []
    removed = list(plan.uncovered_requirements)
    plan.uncovered_requirements = []
    return removed


def _user_execution_plan(task: dict[str, Any]) -> UserExecutionPlan | None:
    value = task.get("user_execution_plan")
    if value in (None, "", {}):
        return None
    try:
        plan = UserExecutionPlan.model_validate(value)
    except ValidationError as exc:
        issues = [
            "user_execution_plan 无效："
            + ".".join(str(part) for part in error["loc"])
            + f" {error['msg']}"
            for error in exc.errors()
        ]
        raise TaskPlanningBlocked(issues) from exc
    if not plan.preserve_topology:
        raise TaskPlanningBlocked([
            "user_execution_plan.preserve_topology 必须为 true；如需重新规划请移除该字段"
        ])
    if len(plan.subtasks) > 8:
        raise TaskPlanningBlocked(["用户执行计划超过 8 个子任务上限"])
    return plan


def _compile_user_execution_plan(
    user_plan: UserExecutionPlan,
    agents: list[AgentProfile],
) -> tuple[
    TaskPlanDraft,
    dict[str, str],
    dict[str, str],
    list[dict[str, Any]],
]:
    fixed: dict[str, str] = {}
    preferred: dict[str, str] = {}
    diagnostics: list[dict[str, Any]] = []
    issues: list[str] = []
    subtasks: list[PlanSubtask] = []
    for item in user_plan.subtasks:
        if item.assigned_agent:
            resolved = resolve_agent_reference(item.assigned_agent, agents)
            if not resolved:
                if item.assignment_policy == "hard":
                    issues.append(
                        f"子任务 {item.id} 指定的 Agent {item.assigned_agent} "
                        "不存在、未启用或没有执行路由"
                    )
                else:
                    diagnostics.append({
                        "node_id": item.id,
                        "agent_reference": item.assigned_agent,
                        "action": "ignored_unknown_preference",
                    })
            elif item.assignment_policy == "hard":
                fixed[item.id] = resolved
            else:
                preferred[item.id] = resolved
                diagnostics.append({
                    "node_id": item.id,
                    "agent_reference": item.assigned_agent,
                    "resolved_agent_id": resolved,
                    "action": "kept_as_soft_preference",
                })
        elif user_plan.mode == "user_defined":
            issues.append(f"user_defined 子任务 {item.id} 缺少 assigned_agent")
        subtasks.append(PlanSubtask(
            id=item.id,
            label=item.label,
            objective=item.objective or item.label,
            deliverable=item.deliverable or item.objective or item.label,
            acceptance_criteria=list(item.acceptance_criteria),
            required_capabilities=list(item.required_capabilities),
            optional_capabilities=[],
            deps=list(item.deps),
            estimated_complexity="medium",
        ))
    if issues:
        raise TaskPlanningBlocked(issues)
    mode = "single_agent" if len(subtasks) == 1 else "multi_agent_dag"
    return TaskPlanDraft(
        mode=mode,
        rationale=[
            (
                "用户提供了完整执行图和硬绑定；系统只校验并编译。"
                if user_plan.mode == "user_defined"
                else "用户提供了执行拓扑；系统保留节点和依赖并补全可执行能力。"
            )
        ],
        subtasks=subtasks,
        uncovered_requirements=[],
        confidence=1,
    ), fixed, preferred, diagnostics


def _guided_plan_needs_refinement(
    plan: TaskPlanDraft,
    agents: list[AgentProfile],
    fixed_assignments: dict[str, str],
) -> bool:
    for node in plan.subtasks:
        if node.id in fixed_assignments:
            continue
        if not node.required_capabilities:
            return True
        if not any(
            agent.covers(node.required_capabilities)
            for agent in agents
        ):
            return True
    return False


def _merge_guided_refinement(
    original: TaskPlanDraft,
    proposed: TaskPlanDraft,
) -> tuple[TaskPlanDraft, dict[str, Any]]:
    expected_nodes = [item.id for item in original.subtasks]
    proposed_nodes = [item.id for item in proposed.subtasks]
    expected_edges = sorted(
        [dep, item.id]
        for item in original.subtasks
        for dep in item.deps
    )
    proposed_edges = sorted(
        [dep, item.id]
        for item in proposed.subtasks
        for dep in item.deps
    )
    proposed_by_id = {item.id: item for item in proposed.subtasks}
    merged_nodes: list[PlanSubtask] = []
    for original_node in original.subtasks:
        refinement = proposed_by_id.get(original_node.id)
        merged_nodes.append(PlanSubtask(
            id=original_node.id,
            label=(
                refinement.label
                if refinement and refinement.label
                else original_node.label
            ),
            objective=(
                refinement.objective
                if refinement and refinement.objective
                else original_node.objective
            ),
            deliverable=(
                refinement.deliverable
                if refinement and refinement.deliverable
                else original_node.deliverable
            ),
            acceptance_criteria=(
                refinement.acceptance_criteria
                if refinement and refinement.acceptance_criteria
                else original_node.acceptance_criteria
            ),
            required_capabilities=(
                refinement.required_capabilities
                if refinement and refinement.required_capabilities
                else original_node.required_capabilities
            ),
            optional_capabilities=(
                refinement.optional_capabilities
                if refinement
                else original_node.optional_capabilities
            ),
            deps=list(original_node.deps),
            estimated_complexity=(
                refinement.estimated_complexity
                if refinement
                else original_node.estimated_complexity
            ),
        ))
    merged = TaskPlanDraft(
        mode="single_agent" if len(merged_nodes) == 1 else "multi_agent_dag",
        rationale=[
            *original.rationale,
            *proposed.rationale,
            "系统仅采用规划器的节点内容补全，节点顺序和依赖保持不变。",
        ],
        subtasks=merged_nodes,
        uncovered_requirements=[],
        confidence=max(original.confidence, proposed.confidence),
    )
    return merged, {
        "expected_nodes": expected_nodes,
        "proposed_nodes": proposed_nodes,
        "expected_edges": expected_edges,
        "proposed_edges": proposed_edges,
        "nodes_preserved_by_compiler": True,
        "edges_preserved_by_compiler": True,
        "planner_topology_matched": (
            expected_nodes == proposed_nodes
            and expected_edges == proposed_edges
        ),
    }


def _repair_guided_capability_sets(
    plan: TaskPlanDraft,
    agents: list[AgentProfile],
    fixed_assignments: dict[str, str],
) -> list[dict[str, Any]]:
    repairs: list[dict[str, Any]] = []
    capability_by_id = {
        capability.id.casefold(): capability
        for agent in agents
        for capability in agent.capabilities
    }
    for node in plan.subtasks:
        if node.id in fixed_assignments:
            continue
        original_requirements = list(node.required_capabilities)
        known_requirements = [
            capability_by_id[value.casefold()].id
            for value in original_requirements
            if value.casefold() in capability_by_id
        ]
        feasible = bool(
            known_requirements
            and any(agent.covers(known_requirements) for agent in agents)
            and len(known_requirements) == len(original_requirements)
        )
        if feasible:
            node.required_capabilities = known_requirements
            continue
        candidate_ids = list(dict.fromkeys(
            known_requirements
            or [capability.id for capability in capability_by_id.values()]
        ))
        ranked = sorted(
            (
                (
                    _capability_relevance(node, capability_by_id[item.casefold()]),
                    len(item),
                    item,
                )
                for item in candidate_ids
                if any(agent.covers([item]) for agent in agents)
            ),
            reverse=True,
        )
        if not ranked or ranked[0][0] <= 0:
            node.required_capabilities = known_requirements or original_requirements
            continue
        selected = ranked[0][2]
        node.required_capabilities = [selected]
        repairs.append({
            "node_id": node.id,
            "action": (
                "inferred_missing_capability"
                if not original_requirements
                else "reduced_unsatisfied_capability_set"
            ),
            "before": original_requirements,
            "after": [selected],
            "reason": "选择与节点语义最匹配且可由单个 Agent 覆盖的最小能力集合",
        })
    return repairs


def _capability_relevance(node: PlanSubtask, capability: Any) -> int:
    text = " ".join([
        node.id,
        node.label,
        node.objective,
        node.deliverable,
    ]).casefold()
    compact_text = re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", text)
    score = 0
    values = [
        str(capability.id or ""),
        str(capability.name or ""),
        *[str(item) for item in capability.tags],
    ]
    for value in values:
        normalized = value.casefold()
        compact = re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", normalized)
        if compact and compact in compact_text:
            score += 8
        for token in re.findall(r"[a-z0-9]+|[\u4e00-\u9fff]{2,}", normalized):
            if token and token in text:
                score += 3
        chinese = "".join(re.findall(r"[\u4e00-\u9fff]", normalized))
        if len(chinese) >= 2:
            score += sum(
                1
                for index in range(len(chinese) - 1)
                if chinese[index:index + 2] in compact_text
            )
    return score


def _user_plan_fidelity(
    user_plan: UserExecutionPlan | None,
    plan: TaskPlanDraft,
    assignments: list[AgentAssignment],
    fixed_assignments: dict[str, str],
) -> dict[str, Any] | None:
    if user_plan is None:
        return None
    expected_nodes = [item.id for item in user_plan.subtasks]
    actual_nodes = [item.id for item in plan.subtasks]
    expected_edges = sorted(
        [dep, item.id] for item in user_plan.subtasks for dep in item.deps
    )
    actual_edges = sorted([dep, item.id] for item in plan.subtasks for dep in item.deps)
    actual_assignments = {item.node_id: item.agent_id for item in assignments}
    assignment_matches = all(
        actual_assignments.get(node_id) == agent_id
        for node_id, agent_id in fixed_assignments.items()
    )
    checks = {
        "nodes_preserved": expected_nodes == actual_nodes,
        "edges_preserved": expected_edges == actual_edges,
        "specified_agents_preserved": assignment_matches,
    }
    return {
        "status": "passed" if all(checks.values()) else "failed",
        "checks": checks,
        "expected_nodes": expected_nodes,
        "expected_edges": expected_edges,
        "specified_agent_references": {
            item.id: item.assigned_agent
            for item in user_plan.subtasks
            if item.assigned_agent and item.assignment_policy == "hard"
        },
        "preferred_agent_references": {
            item.id: item.assigned_agent
            for item in user_plan.subtasks
            if item.assigned_agent and item.assignment_policy == "preferred"
        },
        "expected_assignments": fixed_assignments,
        "actual_assignments": actual_assignments,
        "auto_filled_agent_nodes": [
            node_id for node_id in actual_nodes if node_id not in fixed_assignments
        ],
    }


def _optional_text(value: Any) -> str | None:
    normalized = str(value or "").strip()
    return normalized or None
