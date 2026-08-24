from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .task_decomposition_schema import AgentAssignment, PlanSubtask, TaskPlanDraft


class AgentCatalogError(ValueError):
    pass


class AgentAssignmentError(ValueError):
    pass


_GENERAL_EXECUTION_CAPABILITY = "general_execution"


@dataclass(frozen=True)
class AgentCapability:
    id: str
    name: str
    description: str = ""
    tags: tuple[str, ...] = ()
    level: float = 1.0

    def matches(self, requirement: str) -> bool:
        expected = _normalize_token(requirement)
        if _normalize_token(self.id) == _GENERAL_EXECUTION_CAPABILITY:
            return bool(expected)
        values = [self.id, self.name, *self.tags]
        return expected in {_normalize_token(value) for value in values if value}


@dataclass(frozen=True)
class AgentExecutionProfile:
    backend: str
    agent_key: str | None = None
    agent_id: str | None = None
    agent_name: str | None = None
    context_policy: str = "provided_context_only"
    runtime_profile: str | None = None
    execution_mode: str | None = None
    artifact_transfer_mode: str = "inline"
    poll_seconds: float | None = None
    timeout_seconds: float = 1800
    result_text_limit: int | None = None
    max_concurrency: int = 1

    def to_graph_agent(self, *, prompt: str) -> dict[str, Any]:
        values: dict[str, Any] = {
            "backend": self.backend,
            "agent_key": self.agent_key,
            "agent_id": self.agent_id,
            "agent_name": self.agent_name,
            "context_policy": self.context_policy,
            "runtime_profile": self.runtime_profile,
            "execution_mode": self.execution_mode,
            "artifact_transfer_mode": self.artifact_transfer_mode,
            "poll_seconds": self.poll_seconds,
            "timeout_seconds": self.timeout_seconds,
            "result_text_limit": self.result_text_limit,
            "prompt": prompt,
        }
        return {key: value for key, value in values.items() if value is not None}


@dataclass(frozen=True)
class AgentProfile:
    id: str
    name: str
    roles: tuple[str, ...]
    capabilities: tuple[AgentCapability, ...]
    execution: AgentExecutionProfile
    metadata: dict[str, Any] = field(default_factory=dict, compare=False)

    def matching_capabilities(self, requirements: list[str]) -> list[AgentCapability]:
        return [
            capability
            for requirement in requirements
            for capability in self.capabilities
            if capability.matches(requirement)
        ]

    def covers(self, requirements: list[str]) -> bool:
        return all(
            any(capability.matches(requirement) for capability in self.capabilities)
            for requirement in requirements
        )

    def to_planner_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "roles": list(self.roles),
            "capabilities": [
                {
                    "id": item.id,
                    "name": item.name,
                    "description": item.description,
                    "tags": list(item.tags),
                    "level": item.level,
                }
                for item in self.capabilities
            ],
        }


def build_agent_catalog(
    group_members: list[dict[str, Any]],
) -> tuple[list[AgentProfile], list[str]]:
    agents: list[AgentProfile] = []
    issues: list[str] = []
    for member in group_members:
        if not isinstance(member, dict):
            continue
        actor_type = str(
            member.get("actor_type") or member.get("actorType") or "human"
        ).lower()
        if actor_type != "agent":
            continue
        metadata = member.get("metadata") if isinstance(member.get("metadata"), dict) else {}
        if metadata.get("enabled") is False or member.get("enabled") is False:
            continue
        agent_id = str(member.get("id") or "").strip()
        name = str(
            member.get("name")
            or member.get("displayName")
            or member.get("display_name")
            or agent_id
        ).strip()
        if not agent_id:
            issues.append("ignored Agent member without stable id")
            continue
        execution_data = (
            metadata.get("execution")
            if isinstance(metadata.get("execution"), dict)
            else {}
        )
        backend = str(
            execution_data.get("backend")
            or metadata.get("backend")
            or ""
        ).strip()
        if not backend:
            issues.append(f"Agent {agent_id} has no metadata.execution.backend")
            continue
        capabilities = _normalize_capabilities(metadata.get("capabilities"))
        roles_value = member.get("roles") if isinstance(member.get("roles"), list) else []
        if member.get("role") and member.get("role") not in roles_value:
            roles_value = [*roles_value, member.get("role")]
        execution = AgentExecutionProfile(
            backend=backend,
            agent_key=_optional_text(
                execution_data.get("agent_key", metadata.get("agent_key"))
            ),
            agent_id=_optional_text(
                execution_data.get("agent_id", metadata.get("agent_id"))
            ),
            agent_name=_optional_text(
                execution_data.get("agent_name", metadata.get("agent_name", name))
            ),
            context_policy=str(
                execution_data.get("context_policy") or "provided_context_only"
            ),
            runtime_profile=_optional_text(execution_data.get("runtime_profile")),
            execution_mode=_optional_text(execution_data.get("execution_mode")),
            artifact_transfer_mode=str(
                execution_data.get("artifact_transfer_mode") or "inline"
            ),
            poll_seconds=_optional_float(execution_data.get("poll_seconds")),
            timeout_seconds=_positive_float(
                execution_data.get("timeout_seconds"), default=1800
            ),
            result_text_limit=_optional_positive_int(
                execution_data.get("result_text_limit")
            ),
            max_concurrency=_positive_int(
                execution_data.get("max_concurrency"), default=1
            ),
        )
        agents.append(AgentProfile(
            id=agent_id,
            name=name,
            roles=tuple(str(item) for item in roles_value if str(item or "").strip()),
            capabilities=tuple(capabilities),
            execution=execution,
            metadata=dict(metadata),
        ))
    return sorted(agents, key=lambda item: item.id), issues


def resolve_agent_reference(value: str | None, agents: list[AgentProfile]) -> str | None:
    normalized = _normalize_token(value)
    if not normalized:
        return None
    id_matches = [agent.id for agent in agents if normalized == _normalize_token(agent.id)]
    if len(id_matches) == 1:
        return id_matches[0]
    name_matches = [
        agent.id for agent in agents if normalized == _normalize_token(agent.name)
    ]
    return name_matches[0] if len(name_matches) == 1 else None


def assign_plan(
    plan: TaskPlanDraft,
    agents: list[AgentProfile],
    *,
    coordinator_agent_id: str | None = None,
    fixed_agent_ids_by_node: dict[str, str] | None = None,
    preferred_agent_ids_by_node: dict[str, str] | None = None,
    enforce_multi_agent_spread: bool = True,
) -> list[AgentAssignment]:
    if not agents:
        raise AgentCatalogError("群内没有配置可执行路由的 Agent")
    if plan.mode == "blocked":
        raise AgentAssignmentError("blocked plan cannot be assigned")

    by_id = {item.id: item for item in agents}
    fixed_agent_ids_by_node = dict(fixed_agent_ids_by_node or {})
    preferred_agent_ids_by_node = dict(preferred_agent_ids_by_node or {})
    unknown_nodes = sorted(set(fixed_agent_ids_by_node) - {item.id for item in plan.subtasks})
    if unknown_nodes:
        raise AgentAssignmentError(
            "固定 Agent 分配引用未知子任务：" + "、".join(unknown_nodes)
        )
    if coordinator_agent_id and coordinator_agent_id not in by_id:
        raise AgentAssignmentError(
            f"明确指定的协调 Agent {coordinator_agent_id} 不在可执行 Agent 目录中"
        )
    terminal_ids = _terminal_ids(plan.subtasks)
    eligible_by_node: dict[str, list[AgentProfile]] = {}
    for node in plan.subtasks:
        eligible = [agent for agent in agents if agent.covers(node.required_capabilities)]
        fixed_agent_id = fixed_agent_ids_by_node.get(node.id)
        if fixed_agent_id:
            fixed_agent = by_id.get(fixed_agent_id)
            if fixed_agent is None:
                raise AgentAssignmentError(
                    f"子任务 {node.id} 明确指定的 Agent {fixed_agent_id} 不在可执行目录中"
                )
            if fixed_agent not in eligible:
                required = "、".join(node.required_capabilities) or "通用执行能力"
                raise AgentAssignmentError(
                    f"子任务 {node.id} 明确指定的 Agent {fixed_agent_id} "
                    f"不覆盖必需能力：{required}"
                )
            eligible = [fixed_agent]
        if coordinator_agent_id and (
            plan.mode == "single_agent" or node.id in terminal_ids
        ):
            coordinator = by_id[coordinator_agent_id]
            eligible = [coordinator] if coordinator in eligible else []
        if not eligible:
            required = "、".join(node.required_capabilities) or "通用执行能力"
            raise AgentAssignmentError(
                f"子任务 {node.id} 没有覆盖必需能力的可执行 Agent：{required}"
            )
        eligible_by_node[node.id] = eligible

    load: dict[str, int] = {agent.id: 0 for agent in agents}
    assigned: dict[str, AgentAssignment] = {}
    ordered = sorted(
        plan.subtasks,
        key=lambda node: (
            len(eligible_by_node[node.id]),
            -len(node.required_capabilities),
            node.id,
        ),
    )
    for node in ordered:
        candidates = eligible_by_node[node.id]
        ranked = sorted(
            candidates,
            key=lambda agent: (
                0
                if preferred_agent_ids_by_node.get(node.id) == agent.id
                else 1,
                -_assignment_score(node, agent, load[agent.id]),
                load[agent.id],
                agent.id,
            ),
        )
        selected = ranked[0]
        score = _assignment_score(node, selected, load[selected.id])
        matched = [
            item.id
            for item in selected.matching_capabilities(node.required_capabilities)
        ]
        assigned[node.id] = AgentAssignment(
            node_id=node.id,
            agent_id=selected.id,
            agent_name=selected.name,
            match_score=round(score, 3),
            matched_capabilities=list(dict.fromkeys(matched)),
            assignment_reason=(
                "用户明确指定，已按硬约束保留；"
                f"覆盖必需能力 {', '.join(node.required_capabilities) or '无专门能力要求'}"
                if node.id in fixed_agent_ids_by_node
                else (
                    "模型建议的 Agent 通过能力校验，作为软偏好采用；"
                    f"覆盖必需能力 {', '.join(node.required_capabilities) or '无专门能力要求'}"
                    if preferred_agent_ids_by_node.get(node.id) == selected.id
                    else (
                        f"覆盖必需能力 {', '.join(node.required_capabilities) or '无专门能力要求'}；"
                        f"分配前负载 {load[selected.id]}"
                    )
                )
            ),
        )
        load[selected.id] += 1

    if (
        enforce_multi_agent_spread
        and plan.mode == "multi_agent_dag"
        and len({item.agent_id for item in assigned.values()}) < 2
    ):
        _spread_multi_agent_assignment(plan, eligible_by_node, assigned, load)
    if (
        enforce_multi_agent_spread
        and plan.mode == "multi_agent_dag"
        and len({item.agent_id for item in assigned.values()}) < 2
    ):
        raise AgentAssignmentError("任务需要多 Agent 协作，但当前能力与路由只能分配给一个 Agent")
    return [assigned[item.id] for item in plan.subtasks]


def _spread_multi_agent_assignment(
    plan: TaskPlanDraft,
    eligible_by_node: dict[str, list[AgentProfile]],
    assigned: dict[str, AgentAssignment],
    load: dict[str, int],
) -> None:
    current_ids = {item.agent_id for item in assigned.values()}
    for node in plan.subtasks:
        alternatives = [
            agent for agent in eligible_by_node[node.id] if agent.id not in current_ids
        ]
        if not alternatives:
            continue
        selected = sorted(
            alternatives,
            key=lambda agent: (
                -_assignment_score(node, agent, load[agent.id]),
                agent.id,
            ),
        )[0]
        prior = assigned[node.id]
        load[prior.agent_id] = max(0, load[prior.agent_id] - 1)
        load[selected.id] += 1
        matched = [
            item.id for item in selected.matching_capabilities(node.required_capabilities)
        ]
        assigned[node.id] = AgentAssignment(
            node_id=node.id,
            agent_id=selected.id,
            agent_name=selected.name,
            match_score=round(_assignment_score(node, selected, load[selected.id] - 1), 3),
            matched_capabilities=list(dict.fromkeys(matched)),
            assignment_reason=(
                f"覆盖必需能力并分散多 Agent 协作负载；原分配为 {prior.agent_name}"
            ),
        )
        return


def _assignment_score(node: PlanSubtask, agent: AgentProfile, load: int) -> float:
    required_matches = agent.matching_capabilities(node.required_capabilities)
    optional_matches = agent.matching_capabilities(node.optional_capabilities)
    capability_level = sum(item.level for item in required_matches)
    return 100 + capability_level * 10 + len(optional_matches) * 5 - load * 15


def _terminal_ids(subtasks: list[PlanSubtask]) -> set[str]:
    referenced = {dep for item in subtasks for dep in item.deps}
    return {item.id for item in subtasks if item.id not in referenced}


def _normalize_capabilities(value: Any) -> list[AgentCapability]:
    values = value if isinstance(value, list) else []
    result: list[AgentCapability] = []
    seen: set[str] = set()
    for item in values:
        if isinstance(item, str):
            capability_id = item.strip()
            name = capability_id
            description = ""
            tags: list[str] = []
            level = 1.0
        elif isinstance(item, dict):
            capability_id = str(item.get("id") or item.get("name") or "").strip()
            name = str(item.get("name") or capability_id).strip()
            description = str(item.get("description") or "").strip()
            tags = [
                str(tag).strip()
                for tag in item.get("tags", [])
                if str(tag or "").strip()
            ] if isinstance(item.get("tags"), list) else []
            try:
                level = max(0.0, min(float(item.get("level", 1)), 1.0))
            except (TypeError, ValueError):
                level = 1.0
        else:
            continue
        normalized = _normalize_token(capability_id)
        if not capability_id or normalized in seen:
            continue
        seen.add(normalized)
        result.append(AgentCapability(
            id=capability_id,
            name=name,
            description=description,
            tags=tuple(tags),
            level=level,
        ))
    return result


def _normalize_token(value: Any) -> str:
    return str(value or "").strip().casefold().replace("-", "_").replace(" ", "_")


def _optional_text(value: Any) -> str | None:
    normalized = str(value or "").strip()
    return normalized or None


def _optional_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


def _positive_float(value: Any, *, default: float) -> float:
    parsed = _optional_float(value)
    return parsed if parsed is not None else default


def _positive_int(value: Any, *, default: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return parsed if parsed > 0 else default


def _optional_positive_int(value: Any) -> int | None:
    if value is None:
        return None
    parsed = _positive_int(value, default=0)
    return parsed or None
