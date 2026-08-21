from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

from .agent_registry import AgentProfile
from .task_decomposition_schema import AgentAssignment, TaskPlanDraft


CONTRACT_PATH = Path(__file__).with_name("contracts") / "maos_task_graph.schema.json"
_CONTRACT = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))
_CONTRACT_VALIDATOR = Draft202012Validator(_CONTRACT)


class MaosTaskGraphValidationError(ValueError):
    def __init__(self, issues: list[str]) -> None:
        self.issues = issues
        super().__init__("MAOS task graph validation failed: " + "; ".join(issues))


def build_maos_task_graph(
    *,
    task: dict[str, Any],
    plan: TaskPlanDraft,
    assignments: list[AgentAssignment],
    agents: list[AgentProfile],
    group_key: str,
    source_agent_task_id: str | None,
    source_task_id: str | None,
    planner_model: str | None,
    planning_strategy: str = "llm_planned",
    plan_origin: str = "system",
    user_plan_fidelity: dict[str, Any] | None = None,
    plan_version: int = 1,
) -> dict[str, Any]:
    assignment_by_node = {item.node_id: item for item in assignments}
    agent_by_id = {item.id: item for item in agents}
    graph_id = _graph_id(
        source_agent_task_id
        or source_task_id
        or str(task.get("id") or task.get("title") or "task"),
        plan_version,
    )
    node_ids = [item.id for item in plan.subtasks]
    referenced = {dep for item in plan.subtasks for dep in item.deps}
    terminal_nodes = [item.id for item in plan.subtasks if item.id not in referenced]
    start_nodes = [item.id for item in plan.subtasks if not item.deps]
    distinct_agent_ids = {item.agent_id for item in assignments}
    max_concurrent = min(
        _configured_max_concurrency(),
        max(1, len(distinct_agent_ids)),
        max(1, len(node_ids)),
    )

    graph_nodes: list[dict[str, Any]] = []
    for subtask in plan.subtasks:
        assignment = assignment_by_node[subtask.id]
        profile = agent_by_id[assignment.agent_id]
        prompt = _node_prompt(task, subtask.model_dump())
        graph_nodes.append({
            "id": subtask.id,
            "label": subtask.label,
            "type": "agent",
            "operation": "agent_task",
            "deps": list(subtask.deps),
            "join": "all",
            "max_visits": 1,
            "agent": profile.execution.to_graph_agent(prompt=prompt),
            "timeout_seconds": profile.execution.timeout_seconds,
            "metadata": {
                "gmagent_member_id": profile.id,
                "required_capabilities": list(subtask.required_capabilities),
                "optional_capabilities": list(subtask.optional_capabilities),
                "match_score": assignment.match_score,
                "assignment_reason": assignment.assignment_reason,
            },
        })

    graph = {
        "id": graph_id,
        "name": str(task.get("title") or task.get("name") or graph_id),
        "graph_type": "dag",
        "input": _graph_input(task, group_key, source_agent_task_id, source_task_id),
        "start": start_nodes[0] if len(start_nodes) == 1 else start_nodes,
        "default_join": "all",
        "max_total_visits": len(graph_nodes),
        "execution_policy": {
            "mode": "parallel" if max_concurrent > 1 else "serial",
            "max_concurrent_nodes": max_concurrent,
        },
        "metadata": {
            "producer": "gmagent.task_decomposition",
            "producer_version": "1.0",
            "task_graph_contract": _CONTRACT.get("$id"),
            "task_graph_contract_sha256": graph_contract_sha256(),
            "planning_mode": plan.mode,
            "planning_strategy": planning_strategy,
            "plan_origin": plan_origin,
            "plan_version": plan_version,
            "planner_model": planner_model,
            "planner_confidence": plan.confidence,
            "planning_rationale": list(plan.rationale),
            "source_agent_task_id": source_agent_task_id,
            "source_task_id": source_task_id,
            "group_key": group_key,
            "terminal_nodes": terminal_nodes,
            "assignments": {
                item.node_id: item.agent_id for item in assignments
            },
            "user_plan_fidelity": user_plan_fidelity,
        },
        "nodes": graph_nodes,
        "edges": [
            {
                "from": dep,
                "to": subtask.id,
                "kind": "dependency",
                "label": f"{dep} 输出进入 {subtask.id}",
            }
            for subtask in plan.subtasks
            for dep in subtask.deps
        ],
    }
    validate_maos_task_graph(graph)
    return graph


def validate_maos_task_graph(graph: dict[str, Any]) -> None:
    issues = [
        f"{_json_path(error.absolute_path)}: {error.message}"
        for error in sorted(
            _CONTRACT_VALIDATOR.iter_errors(graph),
            key=lambda item: list(item.absolute_path),
        )
    ]
    if not isinstance(graph, dict):
        raise MaosTaskGraphValidationError(issues or ["$: graph must be an object"])
    nodes = graph.get("nodes") if isinstance(graph.get("nodes"), list) else []
    node_ids = [
        str(node.get("id"))
        for node in nodes
        if isinstance(node, dict) and node.get("id")
    ]
    known = set(node_ids)
    if len(node_ids) != len(set(node_ids)):
        issues.append("$.nodes: duplicate node id")
    dependency_pairs: set[tuple[str, str]] = set()
    for index, node in enumerate(nodes):
        if not isinstance(node, dict):
            continue
        for dep_index, dep in enumerate(node.get("deps") or []):
            if dep not in known:
                issues.append(
                    f"$.nodes[{index}].deps[{dep_index}]: unknown dependency {dep}"
                )
            dependency_pairs.add((str(dep), str(node.get("id"))))
        if node.get("operation") == "agent_task":
            agent = node.get("agent") if isinstance(node.get("agent"), dict) else {}
            if not str(agent.get("backend") or "").strip():
                issues.append(f"$.nodes[{index}].agent.backend: backend is required")
            if not str(agent.get("prompt") or "").strip():
                issues.append(f"$.nodes[{index}].agent.prompt: prompt is required")

    edge_pairs: set[tuple[str, str]] = set()
    for index, edge in enumerate(graph.get("edges") or []):
        if not isinstance(edge, dict):
            continue
        from_node = str(edge.get("from") or "")
        to_node = str(edge.get("to") or "")
        if from_node not in known:
            issues.append(f"$.edges[{index}].from: unknown node {from_node}")
        if to_node not in known:
            issues.append(f"$.edges[{index}].to: unknown node {to_node}")
        pair = (from_node, to_node)
        if pair in edge_pairs:
            issues.append(f"$.edges[{index}]: duplicate edge {from_node}->{to_node}")
        edge_pairs.add(pair)
    if dependency_pairs != edge_pairs:
        missing_edges = sorted(dependency_pairs - edge_pairs)
        extra_edges = sorted(edge_pairs - dependency_pairs)
        if missing_edges:
            issues.append(f"$.edges: missing dependency edges {missing_edges}")
        if extra_edges:
            issues.append(f"$.edges: edges without matching deps {extra_edges}")

    start = graph.get("start")
    start_nodes = [start] if isinstance(start, str) else start if isinstance(start, list) else []
    inferred_starts = [
        node_id
        for node_id in node_ids
        if not any(to_node == node_id for _, to_node in dependency_pairs)
    ]
    if set(start_nodes) != set(inferred_starts):
        issues.append(
            f"$.start: expected graph roots {sorted(inferred_starts)}, got {sorted(start_nodes)}"
        )
    if graph.get("graph_type") == "dag":
        cycle = _cycle_nodes(node_ids, dependency_pairs)
        if cycle:
            issues.append("$.edges: DAG contains a cycle involving " + ", ".join(cycle))
    if graph.get("default_join") != "all":
        issues.append("$.default_join: generated DAGs must use all")
    if issues:
        raise MaosTaskGraphValidationError(issues)


def graph_contract_sha256() -> str:
    return hashlib.sha256(CONTRACT_PATH.read_bytes()).hexdigest()


def graph_sha256(graph: dict[str, Any]) -> str:
    encoded = json.dumps(
        graph,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _graph_input(
    task: dict[str, Any],
    group_key: str,
    source_agent_task_id: str | None,
    source_task_id: str | None,
) -> dict[str, Any]:
    fields = [
        "title", "objective", "deliverable", "owner", "target_agent",
        "participants", "deadline", "priority", "scope", "inputs",
        "execution_steps", "acceptance_criteria", "constraints",
        "dependencies", "risks", "evidence_message_ids", "evidence_context",
        "source_goal_facts", "description",
    ]
    result = {
        "goal": task.get("objective") or task.get("title") or task.get("description"),
        "group_key": group_key,
        "source_agent_task_id": source_agent_task_id,
        "source_task_id": source_task_id,
    }
    for field in fields:
        if field in task and task.get(field) is not None:
            result[field] = task[field]
    return result


def _node_prompt(task: dict[str, Any], subtask: dict[str, Any]) -> str:
    criteria = subtask.get("acceptance_criteria") or task.get("acceptance_criteria") or []
    criteria_text = "\n".join(f"- {item}" for item in criteria) or "- 满足图输入中的总体验收标准"
    deps = subtask.get("deps") or []
    dependency_text = (
        f"必须读取并使用这些上游节点结果：{', '.join(deps)}。"
        if deps else "本节点没有图内上游依赖，直接基于图级 input 工作。"
    )
    return (
        "你只负责当前 MAOS 节点的业务子任务，不要创建或修改任务图，也不要转派任务。\n"
        f"节点目标：{subtask.get('objective')}\n"
        f"节点交付物：{subtask.get('deliverable')}\n"
        f"{dependency_text}\n"
        "验收标准：\n"
        f"{criteria_text}\n"
        "严格遵守图级 input 中的范围、约束、截止时间和风险要求。输出可被下游节点直接消费的完整结果。"
    )


def _graph_id(source_id: str, plan_version: int) -> str:
    normalized = re.sub(r"[^A-Za-z0-9_.-]+", "-", source_id).strip("-.") or "task"
    return f"gm-{normalized[:80]}-r{max(1, plan_version)}"


def _configured_max_concurrency() -> int:
    try:
        value = int(os.getenv("GM_TASK_GRAPH_MAX_CONCURRENCY", "4"))
    except ValueError:
        value = 4
    return max(1, min(value, 32))


def _cycle_nodes(
    node_ids: list[str],
    edges: set[tuple[str, str]],
) -> list[str]:
    remaining = {node_id: set() for node_id in node_ids}
    for from_node, to_node in edges:
        if from_node in remaining and to_node in remaining:
            remaining[to_node].add(from_node)
    completed: set[str] = set()
    while remaining:
        ready = sorted(
            node_id for node_id, deps in remaining.items() if deps.issubset(completed)
        )
        if not ready:
            return sorted(remaining)
        completed.update(ready)
        for node_id in ready:
            remaining.pop(node_id)
    return []


def _json_path(parts: Any) -> str:
    path = "$"
    for part in parts:
        path += f"[{part}]" if isinstance(part, int) else f".{part}"
    return path
