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
from .semantic_policy import (
    SPECIFIC_DOMAIN_FAMILIES,
    classify_specific_domains,
    classify_work_domains,
)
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
    def __init__(
        self,
        issues: list[str],
        *,
        planner_meta: dict[str, Any] | None = None,
        code: str | None = None,
    ) -> None:
        self.issues = issues
        self.planner_meta = planner_meta or {}
        self.code = code or _classify_planning_blocker(issues)
        super().__init__("任务拆解被阻止：" + "；".join(issues))

    def public_detail(self) -> dict[str, Any]:
        """Return a stable, user-safe business blocker contract.

        The orchestration caller may expose ``publicReason`` and
        ``suggestedAction`` to the originating chat. Raw issues remain internal
        diagnostics and must not be rendered directly to end users.
        """

        public_reason, suggested_action, retriable, user_action_required = (
            _planning_blocker_copy(self.code)
        )
        return {
            "code": self.code,
            "source": "task_decomposition",
            "retriable": retriable,
            "userActionRequired": user_action_required,
            "safeToExpose": True,
            "publicReason": public_reason,
            "suggestedAction": suggested_action,
        }


def _classify_planning_blocker(issues: list[str]) -> str:
    text = " ".join(str(issue or "") for issue in issues).casefold()
    rules = (
        (
            "no_eligible_agent",
            ("没有可执行 agent", "没有配置", "no eligible agent", "available_agent"),
        ),
        (
            "authorization_denied",
            ("授权", "权限", "authorization", "permission", "credential"),
        ),
        (
            "safety_rejected",
            ("安全策略", "安全限制", "safety", "unsafe"),
        ),
        (
            "required_input_missing",
            ("缺少文件", "未找到文件", "missing file", "missing attachment"),
        ),
        (
            "runtime_unavailable",
            ("execution.backend", "运行时", "后端不可用", "runtime unavailable"),
        ),
        (
            "capability_unavailable",
            ("能力", "capability", "covers", "覆盖必需", "未知能力"),
        ),
    )
    for code, markers in rules:
        if any(marker in text for marker in markers):
            return code
    return "invalid_request"


def _planning_blocker_copy(code: str) -> tuple[str, str, bool, bool]:
    messages = {
        "no_eligible_agent": (
            "当前频道没有可调度的 Agent，任务无法启动。",
            "请先向当前频道添加可用 Agent 后重试。",
            True,
            True,
        ),
        "capability_unavailable": (
            "当前频道内的 Agent 暂不具备完成该任务所需的能力。",
            "请添加相应技能，或在当前频道加入具备该能力的 Agent 后重试。",
            True,
            True,
        ),
        "authorization_denied": (
            "当前账号或 Agent 没有执行该任务所需的权限。",
            "请确认相关资源权限或联系管理员授权后重试。",
            True,
            True,
        ),
        "safety_rejected": (
            "该请求因安全限制无法执行。",
            "请调整请求内容；如有疑问，请联系管理员。",
            False,
            True,
        ),
        "required_input_missing": (
            "任务缺少必须的输入文件，暂时无法执行。",
            "请上传所需文件后重新发送指令。",
            True,
            True,
        ),
        "runtime_unavailable": (
            "Agent 运行服务当前不可用，任务未能启动。",
            "请稍后重试；如果持续失败，请联系管理员。",
            True,
            False,
        ),
        "invalid_request": (
            "当前请求暂时无法形成安全、可执行的任务计划。",
            "请补充期望产物或必要约束后重试。",
            True,
            True,
        ),
    }
    return messages.get(code, messages["invalid_request"])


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
        planner_task = _planner_task_payload(normalized_task)
        capability_aliases = _recommended_capability_aliases(
            normalized_task,
            agents,
        )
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
                    "task": planner_task,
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
                    capability_aliases=capability_aliases,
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
                    capability_aliases=capability_aliases,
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
                "task": planner_task,
                "complexity_signals": _complexity_signals(normalized_task, agents),
            }
            plan, planner_meta = await self.planner.plan(
                payload,
                model=model,
                force_mock=force_mock,
                reasoning_effort=reasoning_effort,
                timeout_seconds=timeout_seconds,
            )
            repairs = _repair_guided_capability_sets(
                plan,
                agents,
                {},
                capability_aliases=capability_aliases,
                allow_semantic_fallback=False,
            )
            planner_meta = {
                **planner_meta,
                "strategy": "llm_planned",
                "llm_called": True,
                "repairs": [
                    *(
                        planner_meta.get("repairs", [])
                        if isinstance(planner_meta.get("repairs"), list)
                        else []
                    ),
                    *repairs,
                ],
            }
        if user_plan is None:
            unsupported = _unsupported_plan_capabilities(
                plan,
                normalized_task,
                agents,
            )
            if unsupported:
                validation_feedback = [
                    "Plan contains task domains not grounded in source task or "
                    "evidence_context: " + ", ".join(unsupported)
                ]
                repair_payload = {
                    # Keep the cacheable Agent catalog and constraints prefix
                    # identical to the initial planning request.
                    "available_agents": [
                        item.to_planner_dict() for item in agents
                    ],
                    "planning_constraints": {
                        "max_subtasks": 8,
                        "graph_type": "dag",
                        "require_single_terminal_for_overall_deliverable": True,
                        "authorized_coordinator_agent_id": coordinator_id,
                        "repair_ungrounded_scope": True,
                    },
                    "task": planner_task,
                    "complexity_signals": _complexity_signals(
                        normalized_task,
                        agents,
                    ),
                    "invalid_plan": plan.model_dump(),
                    "validation_feedback": validation_feedback,
                    "repair_directive": (
                        "Remove every node/capability not justified by the task "
                        "or evidence_context. Preserve all grounded requirements, "
                        "real dependencies, and one terminal integration node. Do "
                        "not add work merely because a matching Agent is available."
                    ),
                }
                repaired_plan, repair_call_meta = await self.planner.plan(
                    repair_payload,
                    model=model,
                    force_mock=force_mock,
                    reasoning_effort=reasoning_effort,
                    timeout_seconds=timeout_seconds,
                )
                repair_records = _repair_guided_capability_sets(
                    repaired_plan,
                    agents,
                    {},
                    capability_aliases=capability_aliases,
                    allow_semantic_fallback=False,
                )
                remaining = _unsupported_plan_capabilities(
                    repaired_plan,
                    normalized_task,
                    agents,
                )
                planner_meta = _merge_planner_repair_meta(
                    planner_meta,
                    repair_call_meta,
                    validation_feedback=validation_feedback,
                    repair_records=[
                        {
                            "type": "ungrounded_plan_scope_replanned",
                            "removed_or_rewritten": unsupported,
                        },
                        *repair_records,
                    ],
                    repair_succeeded=not remaining,
                    repair_type="scope_grounding",
                )
                if remaining:
                    raise TaskPlanningBlocked(
                        [
                            "修复后的计划仍包含无来源能力："
                            + "、".join(remaining)
                        ],
                        planner_meta=planner_meta,
                    )
                plan = repaired_plan
            fact_issues = _superseded_fact_plan_issues(
                plan,
                normalized_task,
            )
            if fact_issues:
                validation_feedback = [
                    "Plan reused a superseded conversational fact: " + issue
                    for issue in fact_issues
                ]
                repair_payload = {
                    "available_agents": [
                        item.to_planner_dict() for item in agents
                    ],
                    "planning_constraints": {
                        "max_subtasks": 8,
                        "graph_type": "dag",
                        "require_single_terminal_for_overall_deliverable": True,
                        "authorized_coordinator_agent_id": coordinator_id,
                        "repair_fact_precedence": True,
                    },
                    "task": planner_task,
                    "complexity_signals": _complexity_signals(
                        normalized_task,
                        agents,
                    ),
                    "invalid_plan": plan.model_dump(),
                    "validation_feedback": validation_feedback,
                    "repair_directive": (
                        "Rewrite every objective, deliverable, and acceptance "
                        "criterion that uses a superseded fact. Later explicit "
                        "corrections in chronological evidence_context are "
                        "authoritative. Preserve valid topology and capability "
                        "IDs, and do not remove unrelated grounded requirements."
                    ),
                }
                repaired_plan, repair_call_meta = await self.planner.plan(
                    repair_payload,
                    model=model,
                    force_mock=force_mock,
                    reasoning_effort=reasoning_effort,
                    timeout_seconds=timeout_seconds,
                )
                repair_records = _repair_guided_capability_sets(
                    repaired_plan,
                    agents,
                    {},
                    capability_aliases=capability_aliases,
                    allow_semantic_fallback=False,
                )
                remaining_facts = _superseded_fact_plan_issues(
                    repaired_plan,
                    normalized_task,
                )
                remaining_scope = _unsupported_plan_capabilities(
                    repaired_plan,
                    normalized_task,
                    agents,
                )
                planner_meta = _merge_planner_repair_meta(
                    planner_meta,
                    repair_call_meta,
                    validation_feedback=validation_feedback,
                    repair_records=[
                        {
                            "type": "superseded_fact_replanned",
                            "removed_or_rewritten": fact_issues,
                        },
                        *repair_records,
                    ],
                    repair_succeeded=not remaining_facts and not remaining_scope,
                    repair_type="fact_precedence",
                )
                deterministic_fact_repairs: list[dict[str, Any]] = []
                if remaining_facts:
                    # A second answer from the same model can repeat the exact
                    # numeric precedence mistake.  Once the validator has a
                    # clear chronological correction (for example group total
                    # 30万, first phase 3万), topology does not need another
                    # probabilistic rewrite: replace only the number occurring
                    # in the explicitly scoped clause, then validate again.
                    deterministic_fact_repairs = (
                        _repair_superseded_facts_in_plan(
                            repaired_plan,
                            normalized_task,
                        )
                    )
                    if deterministic_fact_repairs:
                        remaining_facts = _superseded_fact_plan_issues(
                            repaired_plan,
                            normalized_task,
                        )
                        planner_meta = {
                            **planner_meta,
                            "repair_succeeded": bool(
                                not remaining_facts and not remaining_scope
                            ),
                            "repairs": [
                                *(
                                    planner_meta.get("repairs", [])
                                    if isinstance(
                                        planner_meta.get("repairs"),
                                        list,
                                    )
                                    else []
                                ),
                                {
                                    "type": (
                                        "superseded_fact_deterministically_rewritten"
                                    ),
                                    "rewrites": deterministic_fact_repairs,
                                },
                            ],
                        }
                if remaining_facts or remaining_scope:
                    issues = [
                        *(
                            ["修复后的计划仍沿用已被纠正的事实：" + "；".join(remaining_facts)]
                            if remaining_facts
                            else []
                        ),
                        *(
                            ["事实修复引入了无来源能力：" + "、".join(remaining_scope)]
                            if remaining_scope
                            else []
                        ),
                    ]
                    raise TaskPlanningBlocked(
                        issues,
                        planner_meta=planner_meta,
                    )
                plan = repaired_plan
            semantic_capability_repairs = (
                _repair_semantically_misaligned_capability_sets(plan, agents)
            )
            if semantic_capability_repairs:
                planner_meta = {
                    **planner_meta,
                    "repairs": [
                        *(
                            planner_meta.get("repairs", [])
                            if isinstance(planner_meta.get("repairs"), list)
                            else []
                        ),
                        *semantic_capability_repairs,
                    ],
                }
            coverage_details = [
                *_leaf_capability_coverage_details(plan, agents),
                *_task_scope_coverage_details(plan, normalized_task, agents),
            ]
            coverage_issues = [
                str(item["issue"]) for item in coverage_details
            ]
            if coverage_issues:
                validation_feedback = [
                    "Plan does not preserve executable professional-domain "
                    "coverage from the source task: " + issue
                    for issue in coverage_issues
                ]
                repair_payload = {
                    "available_agents": [
                        item.to_planner_dict() for item in agents
                    ],
                    "planning_constraints": {
                        "max_subtasks": 8,
                        "graph_type": "dag",
                        "require_single_terminal_for_overall_deliverable": True,
                        "authorized_coordinator_agent_id": coordinator_id,
                        "repair_leaf_capability_coverage": True,
                    },
                    "task": planner_task,
                    "complexity_signals": _complexity_signals(
                        normalized_task,
                        agents,
                    ),
                    "invalid_plan": plan.model_dump(),
                    "validation_feedback": validation_feedback,
                    "coverage_violations": coverage_details,
                    "repair_directive": (
                        "Resolve every coverage_violations item. Split leaf nodes "
                        "that hide incompatible professional domains. For a "
                        "task_scope_requirement_uncovered item, add or broaden an "
                        "executable node so the named source-task scope is covered "
                        "by an exact capability ID of one available Agent. Preserve "
                        "real dependencies and one terminal integration node; "
                        "downstream nodes consume upstream artifacts and do not "
                        "silently replace omitted specialist work."
                    ),
                }
                repaired_plan, repair_call_meta = await self.planner.plan(
                    repair_payload,
                    model=model,
                    force_mock=force_mock,
                    reasoning_effort=reasoning_effort,
                    timeout_seconds=timeout_seconds,
                )
                repair_records = _repair_guided_capability_sets(
                    repaired_plan,
                    agents,
                    {},
                    capability_aliases=capability_aliases,
                    allow_semantic_fallback=False,
                )
                repair_records.extend(
                    _repair_semantically_misaligned_capability_sets(
                        repaired_plan,
                        agents,
                    )
                )
                remaining_coverage = [
                    *_leaf_capability_coverage_issues(repaired_plan, agents),
                    *[
                        str(item["issue"])
                        for item in _task_scope_coverage_details(
                            repaired_plan,
                            normalized_task,
                            agents,
                        )
                    ],
                ]
                remaining_scope = _unsupported_plan_capabilities(
                    repaired_plan,
                    normalized_task,
                    agents,
                )
                remaining_facts = _superseded_fact_plan_issues(
                    repaired_plan,
                    normalized_task,
                )
                planner_meta = _merge_planner_repair_meta(
                    planner_meta,
                    repair_call_meta,
                    validation_feedback=validation_feedback,
                    repair_records=[
                        {
                            "type": "leaf_capability_coverage_replanned",
                            "split_or_rewritten": coverage_issues,
                        },
                        *repair_records,
                    ],
                    repair_succeeded=(
                        not remaining_coverage
                        and not remaining_scope
                        and not remaining_facts
                    ),
                    repair_type="capability_coverage",
                )
                if remaining_coverage or remaining_scope or remaining_facts:
                    second_coverage_details = [
                        *_leaf_capability_coverage_details(repaired_plan, agents),
                        *_task_scope_coverage_details(
                            repaired_plan,
                            normalized_task,
                            agents,
                        ),
                    ]
                    second_feedback = [
                        *[
                            "The previous repair still violates leaf capability "
                            "coverage: " + str(item["issue"])
                            for item in second_coverage_details
                        ],
                        *[
                            "The previous repair introduced an ungrounded "
                            f"capability: {item}"
                            for item in remaining_scope
                        ],
                        *[
                            "The previous repair reused a superseded fact: "
                            f"{item}"
                            for item in remaining_facts
                        ],
                    ]
                    second_payload = {
                        **repair_payload,
                        "invalid_plan": repaired_plan.model_dump(),
                        "validation_feedback": second_feedback,
                        "coverage_violations": second_coverage_details,
                        "previous_repair_attempt_failed": True,
                        "repair_directive": (
                            "The prior repair failed validation. Resolve every "
                            "coverage_violations item according to required_action. "
                            "Split invalid mixed-domain leaves, and add or broaden "
                            "nodes for uncovered source-task scope. Every professional "
                            "node must declare the smallest exact capability set "
                            "covered by one available Agent. Rewrite downstream deps "
                            "to consume all required artifacts. Preserve grounded "
                            "facts and one terminal integration node."
                        ),
                    }
                    second_plan, second_call_meta = await self.planner.plan(
                        second_payload,
                        model=model,
                        force_mock=force_mock,
                        reasoning_effort=reasoning_effort,
                        timeout_seconds=timeout_seconds,
                    )
                    second_repair_records = _repair_guided_capability_sets(
                        second_plan,
                        agents,
                        {},
                        capability_aliases=capability_aliases,
                        allow_semantic_fallback=False,
                    )
                    second_repair_records.extend(
                        _repair_semantically_misaligned_capability_sets(
                            second_plan,
                            agents,
                        )
                    )
                    remaining_coverage = [
                        *_leaf_capability_coverage_issues(second_plan, agents),
                        *[
                            str(item["issue"])
                            for item in _task_scope_coverage_details(
                                second_plan,
                                normalized_task,
                                agents,
                            )
                        ],
                    ]
                    remaining_scope = _unsupported_plan_capabilities(
                        second_plan,
                        normalized_task,
                        agents,
                    )
                    remaining_facts = _superseded_fact_plan_issues(
                        second_plan,
                        normalized_task,
                    )
                    planner_meta = _merge_planner_repair_meta(
                        planner_meta,
                        second_call_meta,
                        validation_feedback=second_feedback,
                        repair_records=[
                            {
                                "type": "capability_coverage_replanned_after_failed_repair",
                                "split_or_rewritten": [
                                    str(item["issue"])
                                    for item in second_coverage_details
                                ],
                            },
                            *second_repair_records,
                        ],
                        repair_succeeded=(
                            not remaining_coverage
                            and not remaining_scope
                            and not remaining_facts
                        ),
                        repair_type="capability_coverage",
                    )
                    repaired_plan = second_plan
                if remaining_coverage or remaining_scope or remaining_facts:
                    issues = [
                        *remaining_coverage,
                        *[f"无来源能力：{item}" for item in remaining_scope],
                        *[f"沿用已纠正事实：{item}" for item in remaining_facts],
                    ]
                    raise TaskPlanningBlocked(
                        ["能力覆盖修复后仍不可执行：" + "；".join(issues)],
                        planner_meta=planner_meta,
                    )
                plan = repaired_plan
            dependency_repairs = _repair_execution_validation_dependencies(
                plan,
                agents,
            )
            if dependency_repairs:
                planner_meta = {
                    **planner_meta,
                    "repairs": [
                        *(
                            planner_meta.get("repairs", [])
                            if isinstance(planner_meta.get("repairs"), list)
                            else []
                        ),
                        *dependency_repairs,
                    ],
                }
        if user_plan is None:
            assignment_shape_repairs = _split_unassignable_capability_bundles(
                plan,
                agents,
                max_subtasks=8,
            )
            if assignment_shape_repairs:
                planner_meta = {
                    **planner_meta,
                    "repairs": [
                        *(
                            planner_meta.get("repairs", [])
                            if isinstance(planner_meta.get("repairs"), list)
                            else []
                        ),
                    *assignment_shape_repairs,
                ],
            }
        # Assignment-shape normalization may turn an impossible mixed-
        # capability leaf into several independently assignable leaves.  Only
        # after that normalization can we decide whether the planner's stale
        # ``uncovered_requirements`` still describes a real blocker.  Keeping
        # the inverse order made executable plans fail catalog validation.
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
            blocked_issues = [*plan.rationale, *plan.uncovered_requirements]
            if _is_runtime_context_only_block(normalized_task, blocked_issues):
                plan = _runtime_context_fallback_plan(normalized_task)
                planner_meta = {
                    **planner_meta,
                    "repairs": [
                        *(
                            planner_meta.get("repairs", [])
                            if isinstance(planner_meta.get("repairs"), list)
                            else []
                        ),
                        {
                            "type": "runtime_context_delivery_fallback",
                            "blocked_issues": blocked_issues,
                        },
                    ],
                }
            else:
                raise TaskPlanningBlocked(
                    blocked_issues or ["规划器未能形成安全的可执行计划"],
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
            if (
                user_plan is None
                and _assignment_failure_is_repairable(plan, agents)
            ):
                invalid_plan = plan
                validation_feedback = [str(exc)]
                repair_payload = {
                    # Preserve the same cache-friendly prefix as the first call.
                    "available_agents": [
                        item.to_planner_dict() for item in agents
                    ],
                    "planning_constraints": {
                        "max_subtasks": 8,
                        "graph_type": "dag",
                        "require_single_terminal_for_overall_deliverable": True,
                        "authorized_coordinator_agent_id": coordinator_id,
                        "repair_failed_assignment": True,
                    },
                    "task": planner_task,
                    "complexity_signals": _complexity_signals(
                        normalized_task,
                        agents,
                    ),
                    "invalid_plan": invalid_plan.model_dump(),
                    "validation_feedback": validation_feedback,
                    "repair_directive": (
                        "Rewrite the invalid topology so every node's complete "
                        "required_capabilities set is covered by one available "
                        "Agent. Split incompatible professional domains into "
                        "separate nodes; do not drop requirements."
                    ),
                }
                repaired_plan, repair_call_meta = await self.planner.plan(
                    repair_payload,
                    model=model,
                    force_mock=force_mock,
                    reasoning_effort=reasoning_effort,
                    timeout_seconds=timeout_seconds,
                )
                repair_records = _repair_guided_capability_sets(
                    repaired_plan,
                    agents,
                    {},
                    capability_aliases=capability_aliases,
                    allow_semantic_fallback=False,
                )
                removed_uncovered = _repair_executable_uncovered_requirements(
                    repaired_plan,
                    agents,
                )
                if removed_uncovered:
                    repair_records.append({
                        "type": "removed_inconsistent_uncovered_requirements",
                        "values": removed_uncovered,
                    })
                try:
                    _validate_plan_against_catalog(
                        repaired_plan,
                        agents,
                        require_single_terminal=True,
                    )
                    assignments = assign_plan(
                        repaired_plan,
                        agents,
                        coordinator_agent_id=coordinator_id,
                        fixed_agent_ids_by_node={},
                        preferred_agent_ids_by_node={},
                        enforce_multi_agent_spread=True,
                    )
                except (TaskPlanningBlocked, AgentCatalogError, AgentAssignmentError) as repair_exc:
                    merged_meta = _merge_planner_repair_meta(
                        planner_meta,
                        repair_call_meta,
                        validation_feedback=validation_feedback,
                        repair_records=repair_records,
                        repair_succeeded=False,
                    )
                    issues = (
                        repair_exc.issues
                        if isinstance(repair_exc, TaskPlanningBlocked)
                        else [str(repair_exc)]
                    )
                    raise TaskPlanningBlocked(
                        issues,
                        planner_meta=merged_meta,
                    ) from repair_exc
                plan = repaired_plan
                planner_meta = _merge_planner_repair_meta(
                    planner_meta,
                    repair_call_meta,
                    validation_feedback=validation_feedback,
                    repair_records=repair_records,
                )
            else:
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
        "evidence_message_ids", "reason_codes", "required_capabilities",
    ]:
        value = normalized.get(field)
        if value is None:
            normalized[field] = []
        elif not isinstance(value, list):
            normalized[field] = [str(value)]
    child_work_items = normalized.get("child_work_items")
    if child_work_items is None:
        normalized["child_work_items"] = []
    elif not isinstance(child_work_items, list) or any(
        not isinstance(item, dict) for item in child_work_items
    ):
        raise TaskPlanningBlocked(["task.child_work_items 必须是 object 数组"])
    return normalized


def _planner_task_payload(task: dict[str, Any]) -> dict[str, Any]:
    """Remove upstream matching hints that are not planner catalog contracts."""
    from .lifecycle_contract.instruction_context import planning_view
    payload = dict(planning_view(task))
    recommended_team = [
        {
            key: item.get(key)
            for key in ("id", "name")
            if item.get(key) is not None
        }
        for item in task.get("recommended_team") or []
        if isinstance(item, dict)
    ]
    if recommended_team:
        payload["recommended_team"] = recommended_team
    else:
        payload.pop("recommended_team", None)
    payload.pop("agent_matches", None)
    return payload


_INLINE_CONTEXT_BLOCK_MARKERS = (
    "上下文",
    "群聊消息",
    "频道消息",
    "历史消息",
    "原始消息",
    "证据文本",
    "信息不足",
    "缺少信息",
    "context",
    "conversation history",
    "channel history",
    "evidence text",
    "insufficient information",
    "missing information",
    "recent_window",
    "recalled_messages",
)

_NON_CONTEXT_BLOCK_MARKERS = (
    "能力",
    "capability",
    "权限",
    "授权",
    "authorization",
    "permission",
    "缺少文件",
    "missing file",
    "missing attachment",
    "安全",
    "safety",
)


def _is_runtime_context_only_block(
    task: dict[str, Any],
    issues: list[str],
) -> bool:
    contract = task.get("runtime_context_contract")
    if not isinstance(contract, dict) or not bool(contract.get("delivery_guaranteed")):
        return False
    text = " ".join(str(item or "") for item in issues).casefold()
    if not text or any(marker in text for marker in _NON_CONTEXT_BLOCK_MARKERS):
        return False
    return any(marker in text for marker in _INLINE_CONTEXT_BLOCK_MARKERS)


def _runtime_context_fallback_plan(task: dict[str, Any]) -> TaskPlanDraft:
    """Keep an intent-confirmed task executable when evidence arrives at runtime.

    Semantic-schedule owns memory retrieval and injects ``im_context`` immediately
    before Agent execution. A planner must not convert the absence of inline raw
    chat history into a business refusal.
    """

    title = str(task.get("title") or task.get("objective") or "执行当前任务").strip()
    objective = str(task.get("objective") or title).strip()
    deliverable = str(task.get("deliverable") or title).strip()
    return TaskPlanDraft(
        mode="single_agent",
        rationale=["完整会话证据将在 Agent 运行前由调度服务注入。"],
        subtasks=[
            PlanSubtask(
                id="execute_with_runtime_context",
                label=title[:120] or "执行当前任务",
                objective=objective,
                deliverable=deliverable,
                acceptance_criteria=[
                    "使用运行时注入的 IM 上下文执行当前用户指令。",
                    "上下文不足时明确说明可用信息范围，不得编造事实。",
                ],
                required_capabilities=[],
                optional_capabilities=[],
                deps=[],
                estimated_complexity="medium",
            )
        ],
        uncovered_requirements=[],
        confidence=0.7,
    )


def _recommended_capability_aliases(
    task: dict[str, Any],
    agents: list[AgentProfile],
) -> dict[str, str]:
    """Bind upstream conceptual matches to exact catalog IDs when unambiguous.

    Goal orchestration deliberately matches semantic concepts such as
    ``source_verification``. Those labels are useful routing evidence but are not
    necessarily executable capability IDs. A single-capability recommended Agent
    gives a deterministic, catalog-grounded translation without guessing.
    """
    aliases: dict[str, set[str]] = {}
    by_id = {agent.id: agent for agent in agents}
    for item in task.get("recommended_team") or []:
        if not isinstance(item, dict):
            continue
        reference = _optional_text(item.get("id") or item.get("name"))
        agent_id = resolve_agent_reference(reference, agents)
        agent = by_id.get(agent_id or "")
        if agent is None or len(agent.capabilities) != 1:
            continue
        capability_id = agent.capabilities[0].id
        matches = item.get("matched") or item.get("matched_capabilities") or []
        if not isinstance(matches, list):
            matches = [matches]
        for value in matches:
            alias = str(value or "").strip().casefold()
            if alias:
                aliases.setdefault(alias, set()).add(capability_id)
    return {
        alias: next(iter(values))
        for alias, values in aliases.items()
        if len(values) == 1
    }


def _validate_source_task(task: dict[str, Any]) -> None:
    issues: list[str] = []
    from .lifecycle_contract.instruction_context import planning_view
    try:
        planning_view(task)
    except ValueError as exc:
        issues.append(str(exc))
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


def _assignment_failure_is_repairable(
    plan: TaskPlanDraft,
    agents: list[AgentProfile],
) -> bool:
    """Return true only for a node that combined individually covered skills."""
    repairable_node_found = False
    for node in plan.subtasks:
        required = list(dict.fromkeys(node.required_capabilities))
        if not required or any(agent.covers(required) for agent in agents):
            continue
        if not all(any(agent.covers([capability]) for agent in agents) for capability in required):
            return False
        repairable_node_found = True
    return repairable_node_found


_COORDINATION_CAPABILITY_HINTS = (
    "coordination",
    "coordinator",
    "integration",
    "integrate",
    "synthesis",
    "orchestration",
    "delivery",
    "report",
    "汇总",
    "整合",
    "协调",
    "编排",
    "交付",
)


def _split_unassignable_capability_bundles(
    plan: TaskPlanDraft,
    agents: list[AgentProfile],
    *,
    max_subtasks: int,
) -> list[dict[str, Any]]:
    """Split only structurally impossible capability bundles.

    The LLM owns semantic decomposition, but the Agent catalog owns the hard
    assignment invariant: one node executes on one Agent.  When every declared
    capability is available yet no single Agent covers their combination, the
    topology can be normalized without another probabilistic LLM call.  The
    original node remains the integration/anchor node, and one prerequisite is
    created for every capability it cannot execute itself.

    This repair never invents or drops a capability and is intentionally used
    only for autonomous plans.  User-authored topology is preserved by the
    caller, and oversized repairs fall through to the existing planner repair
    path.
    """
    candidates: list[tuple[PlanSubtask, list[str]]] = []
    extra_node_count = 0
    for node in plan.subtasks:
        required = list(dict.fromkeys(node.required_capabilities))
        if len(required) < 2 or any(agent.covers(required) for agent in agents):
            continue
        if not all(
            any(agent.covers([capability]) for agent in agents)
            for capability in required
        ):
            continue
        candidates.append((node, required))
        extra_node_count += len(required) - 1

    if not candidates or len(plan.subtasks) + extra_node_count > max_subtasks:
        return []

    known_ids = {node.id for node in plan.subtasks}
    helper_nodes_by_anchor: dict[str, list[PlanSubtask]] = {}
    repairs: list[dict[str, Any]] = []
    for node, required in candidates:
        anchor_capability = _select_bundle_anchor_capability(required, agents)
        original_deps = list(node.deps)
        helpers: list[PlanSubtask] = []
        for capability_id in required:
            if capability_id == anchor_capability:
                continue
            capability_name = _capability_display_name(capability_id, agents)
            helper_id = _unique_split_node_id(
                node.id,
                capability_id,
                known_ids,
            )
            known_ids.add(helper_id)
            helpers.append(PlanSubtask(
                id=helper_id,
                label=f"{node.label} · {capability_name}",
                objective=(
                    f"独立完成“{capability_name}”专业工作，并向“{node.label}”"
                    f"提供可复用输入。原节点目标：{node.objective}"
                ),
                deliverable=(
                    f"{capability_name}专业产物，供“{node.label}”整合"
                ),
                acceptance_criteria=[
                    f"产物覆盖 {capability_name} 要求",
                    f"产物可被后续节点“{node.label}”直接引用",
                ],
                required_capabilities=[capability_id],
                optional_capabilities=[],
                deps=original_deps,
                estimated_complexity=node.estimated_complexity,
            ))

        node.required_capabilities = [anchor_capability]
        node.deps = list(dict.fromkeys([*original_deps, *(item.id for item in helpers)]))
        node.objective = (
            "整合依赖节点提供的专业产物，并完成原目标：" + node.objective
        )
        helper_nodes_by_anchor[node.id] = helpers
        repairs.append({
            "type": "split_unassignable_capability_bundle",
            "node_id": node.id,
            "original_required_capabilities": required,
            "anchor_capability": anchor_capability,
            "created_nodes": [item.id for item in helpers],
            "reason": (
                "one execution node maps to one Agent, while no available Agent "
                "covers the original capability combination"
            ),
        })

    normalized: list[PlanSubtask] = []
    for node in plan.subtasks:
        normalized.extend(helper_nodes_by_anchor.get(node.id, []))
        normalized.append(node)
    plan.subtasks = normalized
    if len(plan.subtasks) > 1 and plan.mode == "single_agent":
        plan.mode = "multi_agent_dag"
    return repairs


def _select_bundle_anchor_capability(
    capability_ids: list[str],
    agents: list[AgentProfile],
) -> str:
    for capability_id in capability_ids:
        searchable = " ".join(
            [
                capability_id,
                _capability_display_name(capability_id, agents),
                *(
                    capability.description
                    for agent in agents
                    for capability in agent.capabilities
                    if capability.matches(capability_id)
                ),
            ]
        ).casefold()
        if any(hint.casefold() in searchable for hint in _COORDINATION_CAPABILITY_HINTS):
            return capability_id
    # Planner output commonly orders component skills before review/integration
    # skills.  Keeping the last capability on the original node also minimizes
    # graph churn while preserving every declared requirement.
    return capability_ids[-1]


def _capability_display_name(
    capability_id: str,
    agents: list[AgentProfile],
) -> str:
    for agent in agents:
        for capability in agent.capabilities:
            if capability.matches(capability_id):
                return capability.name or capability_id
    return capability_id


def _unique_split_node_id(
    anchor_node_id: str,
    capability_id: str,
    known_ids: set[str],
) -> str:
    stem = re.sub(r"[^A-Za-z0-9_-]+", "_", capability_id).strip("_") or "capability"
    base = f"{anchor_node_id}__{stem}"[:80].rstrip("_")
    candidate = base
    suffix = 2
    while candidate in known_ids:
        suffix_text = f"_{suffix}"
        candidate = f"{base[:80 - len(suffix_text)]}{suffix_text}"
        suffix += 1
    return candidate


def _merge_planner_repair_meta(
    initial: dict[str, Any],
    repaired: dict[str, Any],
    *,
    validation_feedback: list[str],
    repair_records: list[dict[str, Any]],
    repair_succeeded: bool = True,
    repair_type: str = "assignment",
) -> dict[str, Any]:
    initial_usage = initial.get("usage") if isinstance(initial.get("usage"), dict) else {}
    repaired_usage = repaired.get("usage") if isinstance(repaired.get("usage"), dict) else {}
    usage_keys = {
        "input_tokens",
        "output_tokens",
        "total_tokens",
        "cache_read_tokens",
        "cache_write_tokens",
        "cache_miss_tokens",
    }
    usage = {
        key: int(initial_usage.get(key) or 0) + int(repaired_usage.get(key) or 0)
        for key in usage_keys
    }
    usage["cache_hit_ratio"] = (
        round(usage["cache_read_tokens"] / usage["input_tokens"], 6)
        if usage["input_tokens"]
        else 0.0
    )
    return {
        **repaired,
        "strategy": f"llm_planned_{repair_type}_repair",
        "llm_called": True,
        "repair_attempted": True,
        "repair_succeeded": repair_succeeded,
        "validation_feedback": list(validation_feedback),
        "initial_planner_meta": initial,
        "latency_ms": int(initial.get("latency_ms") or 0)
        + int(repaired.get("latency_ms") or 0),
        "attempt_count": int(initial.get("attempt_count") or 1)
        + int(repaired.get("attempt_count") or 1),
        "provider_call_count": int(initial.get("provider_call_count") or 1)
        + int(repaired.get("provider_call_count") or 1),
        "usage": usage,
        "repairs": [
            *(
                initial.get("repairs", [])
                if isinstance(initial.get("repairs"), list)
                else []
            ),
            {
                "type": (
                    "assignment_topology_replanned"
                    if repair_type == "assignment"
                    else f"{repair_type}_replanned"
                ),
                "validation_feedback": list(validation_feedback),
            },
            *repair_records,
        ],
    }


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


def _superseded_fact_plan_issues(
    plan: TaskPlanDraft,
    task: dict[str, Any],
) -> list[str]:
    """Detect a corrected batch-size fact reused with the superseded scope."""
    evidence = task.get("evidence_context")
    if not isinstance(evidence, list):
        return []
    plan_fragments = [
        *plan.rationale,
        *[
            value
            for node in plan.subtasks
            for value in [
                node.label,
                node.objective,
                node.deliverable,
                *node.acceptance_criteria,
            ]
            if str(value or "").strip()
        ],
    ]
    # Validate each semantic field independently. Joining every field into one
    # string creates artificial adjacency at field/node boundaries, for example
    # "group total: 300k" + "phase one: 30k", and yields a false conflict.
    compact_fragments = [
        re.sub(r"\s+", "", str(fragment)).casefold()
        for fragment in plan_fragments
        if str(fragment or "").strip()
    ]
    issues: list[str] = []
    for rule in _corrected_scoped_numeric_facts(task):
            corrected = str(rule["corrected_compact"])
            superseded = str(rule["superseded_compact"])
            # A plan may retain the old value as explicitly qualified context,
            # e.g. "phase one 30k; group total 300k". Remove that qualified
            # global fact before looking for a phase/batch association. Also do
            # not let the matcher jump across another numeric size: in
            # "phase one 30k, group total 300k" the 30k value already closes
            # the phase-one relation.
            safe_global_fact = (
                rf"(?:(?:全)?集团|全公司)(?:总)?(?:人数|规模).{{0,6}}{re.escape(superseded)}"
                rf"|{re.escape(superseded)}.{{0,6}}(?:(?:全)?集团|全公司)(?:总)?(?:人数|规模)"
            )
            scoped_gap = r"(?:(?!\d+(?:\.\d+)?万).){0,8}"
            wrong_scope = any(
                re.search(
                    rf"(?:{re.escape(superseded)}{scoped_gap}(?:一期|首批|本次|这次)|"
                    rf"(?:一期|首批|本次|这次){scoped_gap}{re.escape(superseded)})",
                    re.sub(safe_global_fact, "<global-fact>", fragment, flags=re.I),
                    re.I,
                )
                for fragment in compact_fragments
            )
            if wrong_scope:
                issues.append(
                    f"一期/首批规模已纠正为 {corrected}，计划仍将 {superseded} 用于该范围"
                )
    return list(dict.fromkeys(issues))


def _corrected_scoped_numeric_facts(
    task: dict[str, Any],
) -> list[dict[str, str]]:
    """Extract unambiguous later corrections for a scoped 万-unit quantity."""
    evidence = task.get("evidence_context")
    if not isinstance(evidence, list):
        return []
    rules: list[dict[str, str]] = []
    for item in evidence:
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or "").strip()
        if not re.search(r"(?:不是|说错|纠正|更正|实际|只有|仅有)", text):
            continue
        scoped = re.search(
            r"(?:这次|本次|一期|首批).{0,18}?(\d+(?:\.\d+)?\s*万)",
            text,
            re.I,
        )
        numbers = list(dict.fromkeys(
            re.findall(r"\d+(?:\.\d+)?\s*万", text)
        ))
        if scoped is None or len(numbers) < 2:
            continue
        corrected_raw = scoped.group(1).strip()
        corrected = re.sub(r"\s+", "", corrected_raw).casefold()
        for raw in numbers:
            superseded = re.sub(r"\s+", "", raw).casefold()
            if superseded == corrected:
                continue
            rule = {
                "corrected_raw": corrected_raw,
                "corrected_compact": corrected,
                "superseded_compact": superseded,
            }
            if rule not in rules:
                rules.append(rule)
    return rules


def _repair_superseded_facts_in_plan(
    plan: TaskPlanDraft,
    task: dict[str, Any],
) -> list[dict[str, str]]:
    """Conservatively rewrite only a superseded number in a scoped clause."""
    rules = _corrected_scoped_numeric_facts(task)
    if not rules:
        return []
    repairs: list[dict[str, str]] = []

    def rewrite(value: str, location: str) -> str:
        current = str(value or "")
        for rule in rules:
            before = current
            current = _rewrite_scoped_numeric_fact(current, rule)
            if current != before:
                repairs.append({
                    "location": location,
                    "before": before,
                    "after": current,
                    "superseded": str(rule["superseded_compact"]),
                    "corrected": str(rule["corrected_compact"]),
                })
        return current

    plan.rationale = [
        rewrite(value, f"rationale[{index}]")
        for index, value in enumerate(plan.rationale)
    ]
    plan.uncovered_requirements = [
        rewrite(value, f"uncovered_requirements[{index}]")
        for index, value in enumerate(plan.uncovered_requirements)
    ]
    for node in plan.subtasks:
        node.label = rewrite(node.label, f"subtasks.{node.id}.label")
        node.objective = rewrite(node.objective, f"subtasks.{node.id}.objective")
        node.deliverable = rewrite(
            node.deliverable,
            f"subtasks.{node.id}.deliverable",
        )
        node.acceptance_criteria = [
            rewrite(
                value,
                f"subtasks.{node.id}.acceptance_criteria[{index}]",
            )
            for index, value in enumerate(node.acceptance_criteria)
        ]
    return repairs


def _rewrite_scoped_numeric_fact(
    value: str,
    rule: dict[str, str],
) -> str:
    superseded = str(rule.get("superseded_compact") or "")
    corrected = str(rule.get("corrected_raw") or "").strip()
    number = re.fullmatch(r"(\d+(?:\.\d+)?)万", superseded)
    if not number or not corrected:
        return value
    numeric_pattern = rf"{re.escape(number.group(1))}\s*万"
    any_numeric = r"\d+(?:\.\d+)?\s*万"

    # Temporarily protect a correctly qualified global total.  Without this,
    # "集团总人数30万，本次一期3万" could rewrite the legitimate group total.
    protected: list[str] = []

    def protect(match: re.Match[str]) -> str:
        protected.append(match.group(0))
        return f"__GM_GLOBAL_FACT_{len(protected) - 1}__"

    global_pattern = (
        rf"(?:(?:全)?集团|全公司)(?:总)?(?:人数|规模).{{0,6}}{numeric_pattern}"
        rf"|{numeric_pattern}.{{0,6}}(?:(?:全)?集团|全公司)(?:总)?(?:人数|规模)"
    )
    rewritten = re.sub(global_pattern, protect, value, flags=re.I)
    scoped_gap = rf"(?:(?!{any_numeric}).){{0,12}}?"
    scoped_patterns = (
        rf"(?:一期|首批|本次|这次){scoped_gap}{numeric_pattern}",
        rf"{numeric_pattern}{scoped_gap}(?:一期|首批|本次|这次)",
    )

    def replace_scoped(match: re.Match[str]) -> str:
        return re.sub(
            numeric_pattern,
            corrected,
            match.group(0),
            count=1,
            flags=re.I,
        )

    for pattern in scoped_patterns:
        rewritten = re.sub(pattern, replace_scoped, rewritten, flags=re.I)
    for index, original in enumerate(protected):
        rewritten = rewritten.replace(f"__GM_GLOBAL_FACT_{index}__", original)
    return rewritten


_SPECIFIC_TO_WORK_DOMAIN = SPECIFIC_DOMAIN_FAMILIES


def _unsupported_plan_capabilities(
    plan: TaskPlanDraft,
    task: dict[str, Any],
    agents: list[AgentProfile],
) -> list[str]:
    """Return planned capabilities with no source-task/evidence grounding."""
    if plan.mode != "multi_agent_dag" or len(plan.subtasks) < 2:
        return []
    text = " ".join(_flatten_task_text(task)).casefold()
    descriptors: dict[str, str] = {}
    for agent in agents:
        for capability in agent.capabilities:
            descriptors[capability.id.casefold()] = " ".join([
                capability.id,
                capability.name,
                capability.description,
                *capability.tags,
            ]).casefold()

    grounding: dict[str, bool] = {}
    for node in plan.subtasks:
        for capability_id in node.required_capabilities:
            key = capability_id.casefold()
            descriptor = descriptors.get(key)
            if descriptor is None:
                # Unknown IDs are reported by the catalog validator.
                continue
            grounding[key] = _capability_is_grounded(key, descriptor, text)
    if sum(1 for value in grounding.values() if value) < 2:
        # For small/underspecified tasks, prefer normal capability/catalog
        # validation over an overconfident lexical scope rejection.
        return []
    return list(dict.fromkeys([
        f"{node.id}:{capability_id}"
        for node in plan.subtasks
        for capability_id in node.required_capabilities
        if grounding.get(capability_id.casefold()) is False
    ]))


def _capability_is_grounded(
    capability_id: str,
    descriptor: str,
    task_text: str,
) -> bool:
    semantic_markers = {
        "research": r"调研|竞品|公开(?:资料|来源|价盘)|收集|检索|搜索|查证",
        "pricing": r"定价|价盘|价格|收费|计费|费率|免费额度|超额",
        "synthesis": r"汇总|整合|综合|形成.{0,12}(?:结论|建议|报告|交付)|结论|交付包",
        "coordination": r"协调|编排|汇总|整合|综合|交付|准入结论",
    }
    for capability_marker, task_pattern in semantic_markers.items():
        if capability_marker in capability_id and re.search(
            task_pattern,
            task_text,
            re.I,
        ):
            return True
    capability_domains = classify_work_domains(descriptor, profile="all")
    if capability_domains:
        return bool(
            capability_domains.intersection(
                classify_work_domains(task_text, profile="all")
            )
        )
    useful_parts = [
        item
        for item in re.split(r"[^a-z0-9\u4e00-\u9fff]+", capability_id)
        if len(item) >= 4
        and item not in {"agent", "review", "service", "execute", "management"}
    ]
    return any(item in task_text for item in useful_parts)


def _repair_semantically_misaligned_capability_sets(
    plan: TaskPlanDraft,
    agents: list[AgentProfile],
) -> list[dict[str, Any]]:
    """Repair an exact-but-wrong capability when one unique match exists.

    Structured output guarantees that a capability ID is in the catalog, but
    it cannot guarantee that the model selected the right catalog entry. Keep
    this repair deliberately conservative: only single-capability nodes with
    one uniquely grounded alternative are changed.
    """
    capability_by_id = {
        capability.id.casefold(): capability
        for agent in agents
        for capability in agent.capabilities
    }
    repairs: list[dict[str, Any]] = []
    for node in plan.subtasks:
        if len(node.required_capabilities) != 1:
            continue
        current_id = node.required_capabilities[0]
        current = capability_by_id.get(current_id.casefold())
        if current is None:
            continue
        node_text = " ".join([
            node.id,
            node.label,
            node.objective,
            node.deliverable,
        ]).casefold()
        current_descriptor = " ".join([
            current.id,
            current.name,
            current.description,
            *current.tags,
        ]).casefold()
        if _capability_is_grounded(
            current_id.casefold(),
            current_descriptor,
            node_text,
        ):
            # A node may legitimately combine a specialist act with an
            # integration deliverable (for example risk review feeding a
            # cutover package). Preserve the explicit specialist capability
            # when its own identity is grounded in the node.
            continue
        target_domains = {
            _SPECIFIC_TO_WORK_DOMAIN[specific]
            for specific in classify_specific_domains(node_text)
            if specific in _SPECIFIC_TO_WORK_DOMAIN
        }
        if len(target_domains) != 1:
            continue
        target_domain = next(iter(target_domains))
        current_domains = classify_work_domains(
            current_descriptor,
            profile="all",
        )
        # Unknown/generic capabilities are intentionally left to the planner;
        # only a recognized capability from the wrong explicit domain is safe
        # to realign without another model call.
        if not current_domains or target_domain in current_domains:
            continue
        alternatives = [
            capability
            for key, capability in capability_by_id.items()
            if key != current.id.casefold()
            and any(agent.covers([capability.id]) for agent in agents)
            and target_domain in classify_work_domains(
                " ".join([
                    capability.id,
                    capability.name,
                    capability.description,
                    *capability.tags,
                ]).casefold(),
                profile="all",
            )
        ]
        unique_alternatives = {
            capability.id.casefold(): capability
            for capability in alternatives
        }
        if len(unique_alternatives) != 1:
            continue
        selected = next(iter(unique_alternatives.values()))
        node.required_capabilities = [selected.id]
        repairs.append({
            "node_id": node.id,
            "action": "realigned_semantically_mismatched_capability",
            "before": [current.id],
            "after": [selected.id],
            "reason": (
                "能力 ID 虽存在于目录，但与节点语义不一致；"
                "已改为唯一明确匹配且可执行的能力"
            ),
        })
    return repairs


def _leaf_capability_coverage_issues(
    plan: TaskPlanDraft,
    agents: list[AgentProfile],
) -> list[str]:
    """Find leaf work nodes that hide an uncovered professional domain."""
    return [
        str(item["issue"])
        for item in _leaf_capability_coverage_details(plan, agents)
    ]


_LOW_SIGNAL_REQUIREMENT_DOMAINS = {
    "analysis",
    "communication",
    "evidence",
    "observation",
}


def _task_scope_coverage_details(
    plan: TaskPlanDraft,
    task: dict[str, Any],
    agents: list[AgentProfile],
) -> list[dict[str, Any]]:
    """Find explicit task-scope domains omitted from the executable plan.

    The validator compares the source task's own scope with node semantics and
    the exact catalog capabilities those nodes request. It does not prescribe a
    scenario-specific topology: the repair model may add a node, broaden an
    existing node, or prove coverage with another catalog capability.
    """

    if plan.mode == "blocked" or not plan.subtasks:
        return []

    capability_descriptors: dict[str, list[str]] = {}
    capability_options: dict[str, set[str]] = {}
    capability_specific_options: dict[str, set[str]] = {}
    for agent in agents:
        for capability in agent.capabilities:
            descriptor = " ".join([
                agent.id,
                agent.name,
                *agent.roles,
                capability.id,
                capability.name,
                capability.description,
                *capability.tags,
            ])
            capability_descriptors.setdefault(
                capability.id.casefold(),
                [],
            ).append(descriptor)
            for domain in classify_work_domains(descriptor, profile="all"):
                capability_options.setdefault(domain, set()).add(capability.id)
            for specific in classify_specific_domains(descriptor):
                capability_specific_options.setdefault(
                    specific,
                    set(),
                ).add(capability.id)

    covered_domains: set[str] = set()
    covered_specific_domains: set[str] = set()
    declared_capabilities: set[str] = set()
    for node in plan.subtasks:
        # Coverage is an execution claim, not a text-similarity claim. Node
        # labels/objectives can promise work that the assigned Agent cannot do,
        # and optional capabilities are not required during assignment. Only
        # exact required catalog capabilities prove task-scope coverage.
        required_parts: list[str] = []
        for capability_id in node.required_capabilities:
            declared_capabilities.add(capability_id.casefold())
            required_parts.append(capability_id)
            required_parts.extend(
                capability_descriptors.get(capability_id.casefold(), [])
            )
        covered_domains.update(classify_work_domains(
            " ".join(str(value or "") for value in required_parts),
            profile="all",
        ))
        covered_specific_domains.update(classify_specific_domains(
            " ".join(str(value or "") for value in required_parts)
        ))

    details: list[dict[str, Any]] = []
    exact_required = {
        str(value or "").strip().casefold()
        for value in task.get("required_capabilities") or []
        if str(value or "").strip().casefold() in capability_descriptors
    }
    missing_exact = sorted(exact_required - declared_capabilities)
    if missing_exact:
        details.append({
            "violation_type": "explicit_capability_requirement_uncovered",
            "required_capabilities": sorted(exact_required),
            "covered_capabilities": sorted(
                exact_required.intersection(declared_capabilities)
            ),
            "missing_capabilities": missing_exact,
            "capability_options": missing_exact,
            "required_action": (
                "add executable nodes whose required_capabilities collectively "
                "cover every missing exact capability; split professional work "
                "when no single Agent covers the combined set"
            ),
            "issue": (
                "source task explicitly requires catalog capabilities "
                f"{', '.join(missing_exact)} but the plan omits them"
            ),
        })
    requirement_items = [
        *[str(value or "") for value in task.get("scope") or []],
        *[str(value or "") for value in task.get("acceptance_criteria") or []],
        str(task.get("objective") or ""),
        str(task.get("deliverable") or ""),
    ]
    requirement_items_by_specific: dict[str, list[str]] = {}
    for requirement in requirement_items:
        if not requirement.strip():
            continue
        for specific in classify_specific_domains(requirement):
            if capability_specific_options.get(specific):
                requirement_items_by_specific.setdefault(
                    specific,
                    [],
                ).append(requirement)
    for specific in sorted(
        set(requirement_items_by_specific) - covered_specific_domains
    ):
        options = sorted(capability_specific_options.get(specific, set()))
        details.append({
            "violation_type": "task_specific_requirement_uncovered",
            "specific_domain": specific,
            "source_requirements": requirement_items_by_specific[specific],
            "capability_options": options,
            "required_action": (
                "add or broaden an executable node using one exact available "
                "capability for this specific professional facet"
            ),
            "issue": (
                f"source task explicitly requires {specific} but the plan "
                f"omits its available capabilities {', '.join(options)}"
            ),
        })
    for raw_scope in task.get("scope") or []:
        scope_item = str(raw_scope or "").strip()
        if not scope_item:
            continue
        domains = classify_work_domains(scope_item, profile="all")
        if not domains:
            continue
        specific_domains = domains - _LOW_SIGNAL_REQUIREMENT_DOMAINS
        required_domains = specific_domains or domains
        # Only enforce a specialist domain when the current group actually has
        # an executable catalog capability for it. Otherwise a coordinator may
        # legitimately own the requirement as part of a broader node; forcing a
        # nonexistent specialist would make a valid task permanently blocked.
        executable_domains = {
            domain
            for domain in required_domains
            if capability_options.get(domain)
        }
        missing_domains = sorted(executable_domains - covered_domains)
        if not missing_domains:
            continue
        issue = (
            f"task scope '{scope_item}' requires {', '.join(sorted(executable_domains))} "
            f"but the plan omits {', '.join(missing_domains)}"
        )
        details.append({
            "violation_type": "task_scope_requirement_uncovered",
            "scope_item": scope_item,
            "semantic_domains": sorted(executable_domains),
            "covered_domains": sorted(executable_domains & covered_domains),
            "missing_domains": missing_domains,
            "capability_options_by_domain": {
                domain: sorted(capability_options.get(domain, set()))
                for domain in missing_domains
            },
            "required_action": (
                "cover every missing task-scope domain with an executable node "
                "and an exact available capability; preserve valid topology"
            ),
            "issue": issue,
        })
    return details


def _leaf_capability_coverage_details(
    plan: TaskPlanDraft,
    agents: list[AgentProfile],
) -> list[dict[str, Any]]:
    """Return grounded, machine-readable leaf-domain coverage violations.

    Broad words such as ``接口`` or ``登录`` occur naturally in security work
    and are not sufficient evidence of a second professional domain.  Hidden
    domain validation therefore relies on explicit objects (SSO/IdP, KMS/
    whitelist, data mapping, UAT) and gives the repair model exact capability
    options for each missing domain.
    """
    if plan.mode != "multi_agent_dag":
        return []
    capability_by_id = {
        capability.id.casefold(): capability
        for agent in agents
        for capability in agent.capabilities
    }
    capability_options: dict[str, set[str]] = {}
    for capability in capability_by_id.values():
        descriptor = " ".join([
            capability.id,
            capability.name,
            capability.description,
            *capability.tags,
        ]).casefold()
        for domain in classify_work_domains(descriptor, profile="all"):
            capability_options.setdefault(domain, set()).add(capability.id)

    declared_domains_by_node: dict[str, set[str]] = {}
    for node in plan.subtasks:
        domains: set[str] = set()
        for capability_id in node.required_capabilities:
            capability = capability_by_id.get(capability_id.casefold())
            if capability is None:
                continue
            descriptor = " ".join([
                capability.id,
                capability.name,
                capability.description,
                *capability.tags,
            ]).casefold()
            domains.update(classify_work_domains(descriptor, profile="all"))
        declared_domains_by_node[node.id] = domains

    details: list[dict[str, Any]] = []
    for node in plan.subtasks:
        # A downstream integration node may mention several domains because it
        # consumes their artifacts; it must not repeat every upstream ability.
        if node.deps:
            continue
        node_text = " ".join([
            node.id,
            node.label,
            node.objective,
            node.deliverable,
        ]).casefold()
        # Testing and coordination are cross-cutting process layers and
        # naturally mention upstream work. Hidden-domain splitting is only
        # safe for independently executable technical domains.
        semantic_domains = {
            _SPECIFIC_TO_WORK_DOMAIN[specific]
            for specific in classify_specific_domains(node_text)
            if _SPECIFIC_TO_WORK_DOMAIN.get(specific)
            in {"security", "integration", "data"}
        }
        if len(semantic_domains) < 2:
            continue
        capability_domains: set[str] = set()
        for capability_id in node.required_capabilities:
            capability = capability_by_id.get(capability_id.casefold())
            if capability is None:
                continue
            descriptor = " ".join([
                capability.id,
                capability.name,
                capability.description,
                *capability.tags,
            ]).casefold()
            capability_domains.update(
                classify_work_domains(descriptor, profile="all")
            )
        other_declared_domains = set().union(*(
            domains
            for node_id, domains in declared_domains_by_node.items()
            if node_id != node.id
        )) if len(declared_domains_by_node) > 1 else set()
        # Another leaf with the matching declared capability owns this
        # cross-domain reference. Do not force properly split specialists to
        # absorb each other's capabilities merely because their objectives
        # mention an interface or hand-off.
        missing = sorted(
            semantic_domains - capability_domains - other_declared_domains
        )
        if missing:
            issue = (
                f"{node.id}: 叶子节点包含 {', '.join(sorted(semantic_domains))} "
                f"专业域，但能力未覆盖 {', '.join(missing)}"
            )
            details.append({
                "node_id": node.id,
                "semantic_domains": sorted(semantic_domains),
                "declared_capabilities": list(node.required_capabilities),
                "covered_domains": sorted(
                    semantic_domains.intersection(capability_domains)
                ),
                "missing_domains": missing,
                "capability_options_by_domain": {
                    domain: sorted(capability_options.get(domain, set()))
                    for domain in sorted(semantic_domains)
                },
                "required_action": (
                    "split this node into one independently assignable node "
                    "per professional domain; update all downstream deps to "
                    "reference every replacement node"
                ),
                "issue": issue,
            })
    return details


def _repair_execution_validation_dependencies(
    plan: TaskPlanDraft,
    agents: list[AgentProfile],
) -> list[dict[str, Any]]:
    """Add missing artifact dependencies for result-producing test nodes.

    LLM planners sometimes correctly split data, integration, security, and UAT
    work but put every specialist node at graph depth zero.  That is valid for
    test-case design, not for a node promising executed results or sign-off.
    This repair is deliberately narrow: it applies only to system-planned DAGs,
    exact catalog domains, and explicit execution/result language.
    """
    if plan.mode != "multi_agent_dag":
        return []
    capability_by_id = {
        capability.id.casefold(): capability
        for agent in agents
        for capability in agent.capabilities
    }

    def capability_domains(node: PlanSubtask) -> set[str]:
        domains: set[str] = set()
        for capability_id in node.required_capabilities:
            capability = capability_by_id.get(capability_id.casefold())
            if capability is None:
                continue
            descriptor = " ".join([
                capability.id,
                capability.name,
                capability.description,
                *capability.tags,
            ]).casefold()
            domains.update(classify_work_domains(descriptor, profile="all"))
        return domains

    domains_by_node = {
        node.id: capability_domains(node)
        for node in plan.subtasks
    }
    nodes_by_id = {node.id: node for node in plan.subtasks}

    def upstream_closure(node: PlanSubtask) -> set[str]:
        resolved: set[str] = set()
        pending = list(node.deps)
        while pending:
            dep_id = pending.pop()
            if dep_id in resolved:
                continue
            resolved.add(dep_id)
            dep = nodes_by_id.get(dep_id)
            if dep is not None:
                pending.extend(dep.deps)
        return resolved

    security_topics = (
        r"KMS|加密",
        r"审计日志|日志导出|日志保留",
        r"白名单|CIDR|出口\s*IP",
        r"管理员权限|权限审查|测试用户",
    )
    repairs: list[dict[str, Any]] = []
    for node in plan.subtasks:
        if "testing" not in domains_by_node.get(node.id, set()):
            continue
        text = " ".join([
            node.id,
            node.label,
            node.objective,
            node.deliverable,
            *node.acceptance_criteria,
        ])
        if not re.search(r"UAT|验收|测试|validation|acceptance", text, re.I):
            continue
        if not re.search(
            r"执行|测试结果|验收结果|签字|签署|通过|失败重跑|"
            r"execute|executed|run|result|sign.?off|pass.?fail",
            text,
            re.I,
        ):
            continue

        existing_upstream = upstream_closure(node)
        existing_domains = set().union(*(
            domains_by_node.get(dep_id, set())
            for dep_id in existing_upstream
        )) if existing_upstream else set()
        added: list[str] = []
        referenced_domains = classify_work_domains(
            text,
            profile="all",
        ).intersection({"data", "integration", "security"})
        for domain in sorted(referenced_domains):
            if domain in existing_domains:
                continue
            candidates = [
                candidate
                for candidate in plan.subtasks
                if candidate.id != node.id
                and domain in domains_by_node.get(candidate.id, set())
                and not candidate.deps
            ]
            if domain == "security" and len(candidates) > 1:
                mentioned_topics = [
                    topic for topic in security_topics
                    if re.search(topic, text, re.I)
                ]
                if mentioned_topics:
                    topical = [
                        candidate
                        for candidate in candidates
                        if any(
                            re.search(
                                topic,
                                " ".join([
                                    candidate.label,
                                    candidate.objective,
                                    candidate.deliverable,
                                    *candidate.acceptance_criteria,
                                ]),
                                re.I,
                            )
                            for topic in mentioned_topics
                        )
                    ]
                    if topical:
                        candidates = topical
            for candidate in candidates:
                if candidate.id not in node.deps:
                    node.deps.append(candidate.id)
                    added.append(candidate.id)
        if added:
            repairs.append({
                "node_id": node.id,
                "action": "added_execution_prerequisite_dependencies",
                "added_deps": added,
                "reason": (
                    "验收节点承诺执行结果，必须等待其明确引用的专业产物就绪"
                ),
            })
    return repairs


def _flatten_task_text(value: Any) -> list[str]:
    values: list[str] = []
    if isinstance(value, dict):
        for key, item in value.items():
            if key in {
                "recommended_team",
                "agent_matches",
                "target_agent",
                "suggested_target_agent",
            }:
                continue
            values.extend(_flatten_task_text(item))
    elif isinstance(value, list):
        for item in value:
            values.extend(_flatten_task_text(item))
    elif value not in (None, ""):
        values.append(str(value))
    return values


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
    *,
    capability_aliases: dict[str, str] | None = None,
    allow_semantic_fallback: bool = True,
) -> list[dict[str, Any]]:
    repairs: list[dict[str, Any]] = []
    capability_aliases = dict(capability_aliases or {})
    capability_by_id = {
        capability.id.casefold(): capability
        for agent in agents
        for capability in agent.capabilities
    }
    for node in plan.subtasks:
        if node.id in fixed_assignments:
            continue
        original_requirements = list(node.required_capabilities)
        aliased_requirements = [
            capability_by_id[value.casefold()].id
            if value.casefold() in capability_by_id
            else capability_aliases.get(value.casefold(), value)
            for value in original_requirements
        ]
        aliased_requirements = list(dict.fromkeys(aliased_requirements))
        aliases_resolved = bool(
            aliased_requirements
            and all(
                value.casefold() in capability_by_id
                for value in aliased_requirements
            )
            and any(agent.covers(aliased_requirements) for agent in agents)
        )
        if aliases_resolved:
            node.required_capabilities = [
                capability_by_id[value.casefold()].id
                for value in aliased_requirements
            ]
            if node.required_capabilities != original_requirements:
                repairs.append({
                    "node_id": node.id,
                    "action": "normalized_conceptual_capability_alias",
                    "before": original_requirements,
                    "after": list(node.required_capabilities),
                    "reason": "将上游概念匹配转换为推荐 Agent 的精确能力目录 ID",
                })
            original_requirements = list(node.required_capabilities)

        original_optional = list(node.optional_capabilities)
        normalized_optional: list[str] = []
        for value in original_optional:
            resolved = (
                capability_by_id[value.casefold()].id
                if value.casefold() in capability_by_id
                else capability_aliases.get(value.casefold())
            )
            if resolved and resolved.casefold() in capability_by_id:
                normalized_optional.append(
                    capability_by_id[resolved.casefold()].id
                )
        node.optional_capabilities = list(dict.fromkeys(normalized_optional))
        if node.optional_capabilities != original_optional:
            repairs.append({
                "node_id": node.id,
                "action": "normalized_optional_capabilities",
                "before": original_optional,
                "after": list(node.optional_capabilities),
                "reason": "可选能力只保留可映射到当前 Agent 目录的精确 ID",
            })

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
        if not allow_semantic_fallback:
            node.required_capabilities = original_requirements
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
