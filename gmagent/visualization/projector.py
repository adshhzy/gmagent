from __future__ import annotations

from collections import Counter, defaultdict
from datetime import UTC, datetime
from typing import Any, Iterable

from .action_plans import (
    PlanProjectionMeta,
    action_plan_id,
    effective_execution_items,
    effective_planning_items,
    goal_change_history,
    plan_time,
    plan_work_refs,
    select_action_plans,
    suppressed_items,
)
from .contracts import (
    GraphBadge,
    GraphRecordRef,
    GroupStateGraph,
    StateGraphDiagnostics,
    StateGraphNode,
)
from .identity import EdgeRegistry, graph_node_id
from .state_adapter import CanonicalGroupState, adapt_group_snapshot
from .status_registry import TERMINAL_STATUSES, canonical_status, source_status


_ACTIVE_PRIORITY = {
    "blocked": 0,
    "failed": 1,
    "running": 2,
    "awaiting_confirmation": 3,
    "awaiting_authorization": 4,
    "planning": 5,
    "ready_to_dispatch": 6,
    "queued": 7,
    "forming": 8,
    "confirmed": 9,
    "observing": 10,
    "completed": 20,
    "cancelled": 21,
    "superseded": 22,
}


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _record_id(record: dict[str, Any], *fallbacks: str) -> str:
    for key in ("id", *fallbacks):
        value = str(record.get(key) or "").strip()
        if value:
            return value
    return ""


def _clean_text(value: object, fallback: str) -> str:
    text = " ".join(str(value or "").split())
    return text or fallback


def _actor_name(value: object) -> str:
    if isinstance(value, dict):
        return _clean_text(
            value.get("displayName")
            or value.get("display_name")
            or value.get("name")
            or value.get("id"),
            "",
        )
    return _clean_text(value, "")


def _member_id_labels(group: dict[str, Any]) -> dict[str, str]:
    """Map opaque IM member ids to a concise human-facing label."""
    result: dict[str, str] = {}
    for member in group.get("members") or []:
        if not isinstance(member, dict):
            continue
        member_id = str(member.get("id") or "").strip()
        aliases = member.get("aliases") if isinstance(member.get("aliases"), list) else []
        label = next(
            (str(alias).strip() for alias in aliases if str(alias or "").strip()),
            "",
        ) or _actor_name(member)
        if member_id and label:
            result[member_id] = label
    return result


def _resolve_node_member_ids(
    node: StateGraphNode,
    member_labels: dict[str, str],
) -> None:
    for key in ("owner", "targetAgent"):
        raw = str(node.data.get(key) or "").strip()
        if raw in member_labels:
            node.data[key] = member_labels[raw]
    for badge in node.badges:
        raw = str(badge.value or "").strip()
        if badge.type == "owner" and raw in member_labels:
            badge.value = member_labels[raw]


def _source_time(record: dict[str, Any]) -> str:
    return str(
        record.get("updated_at")
        or record.get("updatedAt")
        or record.get("created_at")
        or record.get("createdAt")
        or record.get("at")
        or ""
    )


def _updated_time(record: dict[str, Any]) -> str:
    return str(
        record.get("updated_at")
        or record.get("updatedAt")
        or record.get("created_at")
        or record.get("createdAt")
        or record.get("at")
        or ""
    )


def _badges(kind: str, record: dict[str, Any]) -> list[GraphBadge]:
    result: list[GraphBadge] = []
    readiness = record.get("readiness_score")
    if readiness is not None and kind in {"intent", "task"}:
        result.append(GraphBadge(
            type="readiness",
            label="完整度",
            value=f"{int(readiness)}%",
            tone="success" if int(readiness) >= 80 else "warning",
        ))
    owner = _actor_name(record.get("target_agent") or record.get("owner"))
    if owner:
        result.append(GraphBadge(type="owner", label="负责人", value=owner))
    deadline = record.get("deadline")
    if deadline:
        result.append(GraphBadge(
            type="deadline",
            label="截止",
            value=str(deadline),
            tone="warning",
        ))
    if kind == "agent_task":
        if record.get("planning_ready"):
            result.append(GraphBadge(
                type="planning",
                label="规划",
                value="待生成",
                tone="info",
            ))
        if record.get("dispatch_ready"):
            result.append(GraphBadge(
                type="dispatch",
                label="派发",
                value="已就绪",
                tone="success",
            ))
    return result


def _common_data(record: dict[str, Any]) -> dict[str, Any]:
    return {
        "objective": record.get("objective") or record.get("goal"),
        "deliverable": record.get("deliverable"),
        "owner": _actor_name(record.get("owner")),
        "targetAgent": _actor_name(record.get("target_agent")),
        "deadline": record.get("deadline"),
        "readinessScore": record.get("readiness_score"),
        "missingFields": list(record.get("missing_fields") or []),
        "constraints": list(record.get("constraints") or []),
        "dependencies": list(record.get("dependencies") or []),
        "risks": list(record.get("risks") or []),
        "evidenceMessageIds": list(record.get("evidence_message_ids") or []),
        "createdAt": record.get("created_at") or record.get("createdAt"),
        "updatedAt": record.get("updated_at") or record.get("updatedAt"),
        "executionStatus": record.get("execution_status"),
        "planningReady": bool(record.get("planning_ready")),
        "dispatchReady": bool(record.get("dispatch_ready")),
        "blockingReason": record.get("blocking_reason")
        or record.get("planning_error"),
    }


def _node(
    *,
    kind: str,
    record: dict[str, Any],
    record_id: str,
    parent_id: str,
    side: str,
    fallback_label: str,
    title_fields: Iterable[str] = ("title", "task_title", "goal"),
) -> StateGraphNode:
    label_value = next(
        (record.get(key) for key in title_fields if record.get(key)),
        None,
    )
    normalized = canonical_status(kind, record)
    objective = record.get("objective") or record.get("deliverable")
    return StateGraphNode(
        id=graph_node_id(kind, record_id),
        kind=kind,  # type: ignore[arg-type]
        label=_clean_text(label_value, fallback_label),
        subtitle=_clean_text(objective, "") or None,
        parentId=parent_id,
        side=side,  # type: ignore[arg-type]
        sourceStatus=source_status(record, kind=kind),
        canonicalStatus=normalized,
        revision=int(record.get("revision") or 0),
        terminal=normalized in TERMINAL_STATUSES,
        sortKey=f"{_source_time(record)}:{kind}:{record_id}",
        recordRef=GraphRecordRef(type=kind, id=record_id),
        badges=_badges(kind, record),
        data=_common_data(record),
    )


def _lane_node(node_id: str, label: str, side: str, root_id: str) -> StateGraphNode:
    return StateGraphNode(
        id=node_id,
        kind="lane",
        label=label,
        parentId=root_id,
        side=side,  # type: ignore[arg-type]
        sourceStatus="",
        canonicalStatus="observing",
        sortKey=node_id,
    )


def _scope_allows(scope: str, node: StateGraphNode) -> bool:
    if scope == "all":
        return True
    if scope == "attention":
        return node.canonical_status in {
            "forming",
            "awaiting_confirmation",
            "awaiting_authorization",
            "planning",
            "blocked",
            "failed",
        }
    return not node.terminal


def _plan_item_summary(item: dict[str, Any]) -> str:
    payload = item.get("payload") if isinstance(item.get("payload"), dict) else {}
    executor = _actor_name(item.get("executor"))
    base = _clean_text(
        item.get("title")
        or item.get("objective")
        or item.get("goal")
        or payload.get("goal")
        or item.get("action")
        or item.get("command_type")
        or item.get("request_type"),
        "",
    )
    return f"{base} · {executor}" if base and executor else base or executor


def _action_plan_label(
    record: dict[str, Any],
    linked_agent_tasks: list[dict[str, Any]],
) -> str:
    explicit = next(
        (
            _clean_text(record.get(key), "")
            for key in ("summary", "reason", "action", "external_action")
            if record.get(key)
        ),
        "",
    )
    if explicit:
        return explicit
    linked_title = next(
        (
            _clean_text(item.get("title"), "")
            for item in linked_agent_tasks
            if item.get("title")
        ),
        "",
    )
    if linked_title:
        return linked_title
    outputs = [
        *effective_execution_items(record),
        *effective_planning_items(record),
    ]
    output_label = next(
        (_plan_item_summary(item) for item in outputs if _plan_item_summary(item)),
        "",
    )
    if output_label:
        return output_label
    mutations = [
        item
        for item in record.get("goal_mutations") or []
        if isinstance(item, dict)
    ]
    mutation_label = next(
        (
            _clean_text(item.get("changed_text"), "")
            for item in reversed(mutations)
            if item.get("changed_text")
        ),
        "",
    )
    if mutation_label:
        return mutation_label
    execution_actions = [
        item
        for item in record.get("execution_actions") or []
        if isinstance(item, dict)
    ]
    action_label = next(
        (
            _clean_text(item.get("action"), "")
            for item in execution_actions
            if item.get("action")
        ),
        "",
    )
    return action_label or "Agent 执行计划"


def _action_plan_subtitle(record: dict[str, Any]) -> str | None:
    execution_count = len(effective_execution_items(record))
    planning_count = len(effective_planning_items(record))
    suppressed_count = len(suppressed_items(record))
    parts: list[str] = []
    if execution_count:
        parts.append(f"{execution_count} 项有效执行")
    if planning_count:
        parts.append(f"{planning_count} 项规划请求")
    if suppressed_count:
        parts.append(f"{suppressed_count} 项已抑制")
    return " · ".join(parts) or None


def _action_plan_data(
    record: dict[str, Any],
    metadata: PlanProjectionMeta,
    linked_agent_tasks: list[dict[str, Any]],
) -> dict[str, Any]:
    executions = effective_execution_items(record)
    planning = effective_planning_items(record)
    suppressed = suppressed_items(record)
    mutations = [
        item
        for item in record.get("goal_mutations") or []
        if isinstance(item, dict)
    ]
    data = _common_data(record)
    data.update({
        "sourceMessageId": record.get("message_id"),
        "goalIds": plan_work_refs(record),
        "agentTaskIds": [
            str(item.get("id"))
            for item in linked_agent_tasks
            if item.get("id")
        ],
        "createdAt": plan_time(record),
        "updatedAt": plan_time(record),
        "commandCount": len(executions),
        "planningRequestCount": len(planning),
        "interactionCount": len(
            record.get("effective_interaction_commands") or []
        ),
        "suppressedCommandCount": len(suppressed),
        "planHistoryCount": metadata.history_count,
        "aggregatedPlanIds": list(metadata.aggregated_plan_ids),
        "effectiveOutputs": [
            summary
            for item in [*executions, *planning]
            if (summary := _plan_item_summary(item))
        ],
        "goalMutations": [
            _clean_text(
                item.get("changed_text") or item.get("change_type"),
                "目标状态变更",
            )
            for item in mutations[-8:]
        ],
        "suppressedReasons": [
            _clean_text(item.get("reason"), "命令已抑制")
            for item in suppressed
        ],
    })
    return data


def _message_text_by_id(state: CanonicalGroupState) -> dict[str, str]:
    return {
        message_id: _clean_text(
            message.get("text") or message.get("content"),
            "群聊状态发生变化",
        )
        for message in state.messages
        if (message_id := _record_id(message))
    }


def _record_change_history(
    record: dict[str, Any],
    message_texts: dict[str, str],
) -> list[dict[str, str]]:
    result: list[dict[str, str]] = []
    for item in record.get("history") or []:
        if not isinstance(item, dict):
            continue
        message_id = str(
            item.get("message_id") or item.get("messageId") or ""
        ).strip()
        event_type = str(
            item.get("event_type") or item.get("eventType") or "update"
        ).strip()
        summary = message_texts.get(message_id, "")
        if not summary:
            reasons = [
                _clean_text(reason, "")
                for reason in item.get("reason_codes") or []
                if _clean_text(reason, "")
            ]
            summary = "、".join(reasons) or "状态发生变化"
        result.append({
            "eventType": event_type,
            "messageId": message_id,
            "at": str(item.get("at") or ""),
            "summary": summary,
        })
    return result


def _decorate_record_history(
    node: StateGraphNode,
    record: dict[str, Any],
    message_texts: dict[str, str],
) -> None:
    snapshots = [
        _clean_text(item, "")
        for item in record.get("scope") or []
        if _clean_text(item, "")
    ]
    changes = _record_change_history(record, message_texts)
    if snapshots:
        node.data["progressSnapshots"] = snapshots[-8:]
        node.subtitle = snapshots[-1]
    if not changes:
        return
    node.data["changeCount"] = len(changes)
    node.data["latestChange"] = changes[-1]
    node.data["recentChanges"] = changes[-8:]
    latest_summary = str(changes[-1].get("summary") or "")
    if node.kind == "task":
        explicit_status: str | None = None
        if any(marker in latest_summary for marker in (
            "已完成",
            "已经完成",
            "全部完成",
            "做完了",
            "已收口",
            "已经收口",
            "收口完成",
            "收口了",
            "可以收尾",
        )):
            explicit_status = "completed"
        elif any(marker in latest_summary for marker in (
            "还是卡住",
            "仍然卡住",
            "还卡着",
            "仍卡着",
            "现在卡住",
        )):
            explicit_status = "blocked"
        elif any(marker in latest_summary for marker in (
            "还在进行中",
            "正在进行中",
            "仍在进行中",
            "还在往下走",
            "还没结束",
            "还在收作品",
        )):
            explicit_status = "running"
        if explicit_status is not None:
            node.canonical_status = explicit_status  # type: ignore[assignment]
            node.terminal = explicit_status in TERMINAL_STATUSES
            node.data["statusEvidence"] = {
                "source": "latest_message",
                "messageId": changes[-1].get("messageId"),
                "summary": latest_summary,
            }
    dependencies = list(node.data.get("dependencies") or [])
    dependency_resolution_markers = (
        "从未完成依赖中移除",
        "旧依赖标记为已解决",
        "没有未完成依赖",
        "现在没有阻塞",
        "当前无阻塞",
        "卡点已经解除",
        "卡点都已经解决",
        "那件事也结束",
        "影响也结束",
        "没有遗留项",
        "问题解决",
        "都解决了",
        "没别的阻塞",
        "影响也没了",
    )
    if dependencies and any(
        marker in latest_summary for marker in dependency_resolution_markers
    ):
        node.data["resolvedDependencies"] = dependencies
        node.data["dependencies"] = []
    risks = list(node.data.get("risks") or [])
    risk_resolution_markers = (
        "不再是风险",
        "风险已解决",
        "风险可以关掉",
        "风险可以关闭",
        "没有阻塞",
        "当前无阻塞",
        "卡点已经解除",
        "卡点解除",
        "卡点都已经解决",
        "没有遗留项",
        "问题解决",
        "都解决了",
        "没别的阻塞",
        "影响也没了",
        "不用再盯",
    )
    resolves_risks = (
        "不要把" in latest_summary
        and "保留为当前风险" in latest_summary
    ) or any(marker in latest_summary for marker in risk_resolution_markers)
    if risks and resolves_risks:
        node.data["resolvedRisks"] = risks
        node.data["risks"] = []
    node.badges.append(GraphBadge(
        type="history",
        label="变更",
        value=len(changes),
        tone="info",
    ))


def _record_nodes(
    state: CanonicalGroupState,
    lanes: dict[str, str],
    *,
    action_plans: Iterable[dict[str, Any]],
    plan_metadata: dict[str, PlanProjectionMeta],
    goal_changes: dict[str, list[dict[str, Any]]],
) -> list[StateGraphNode]:
    nodes: list[StateGraphNode] = []
    message_texts = _message_text_by_id(state)
    member_labels = _member_id_labels(state.group)
    agent_tasks_by_plan: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for agent_task in state.agent_tasks:
        plan_id = str(agent_task.get("source_action_plan_id") or "").strip()
        if plan_id:
            agent_tasks_by_plan[plan_id].append(agent_task)
    for record in state.goal_tracks:
        record_id = _record_id(record)
        if record_id:
            goal_node = _node(
                kind="goal",
                record=record,
                record_id=record_id,
                parent_id=lanes["intent"],
                side="left",
                fallback_label="未命名目标",
                title_fields=("goal", "title", "objective"),
            )
            changes = goal_changes.get(record_id, [])
            if changes:
                goal_node.data["changeCount"] = len(changes)
                goal_node.data["latestChange"] = changes[-1]
                goal_node.data["recentChanges"] = changes[-8:]
                goal_node.badges.append(GraphBadge(
                    type="history",
                    label="变更",
                    value=len(changes),
                    tone="info",
                ))
            nodes.append(goal_node)
    for record in state.candidates:
        record_id = _record_id(record)
        if record_id:
            intent_node = _node(
                kind="intent",
                record=record,
                record_id=record_id,
                parent_id=lanes["intent"],
                side="left",
                fallback_label="待识别意图",
            )
            _decorate_record_history(intent_node, record, message_texts)
            nodes.append(intent_node)
    for record in state.tasks:
        record_id = _record_id(record)
        if record_id:
            task_node = _node(
                kind="task",
                record=record,
                record_id=record_id,
                parent_id=lanes["execution"],
                side="right",
                fallback_label="未命名任务",
            )
            _decorate_record_history(task_node, record, message_texts)
            nodes.append(task_node)
    for record in state.agent_tasks:
        record_id = _record_id(record)
        if not record_id:
            continue
        source_task_id = str(record.get("source_task_id") or "")
        parent_id = (
            graph_node_id("task", source_task_id)
            if source_task_id else lanes["execution"]
        )
        nodes.append(_node(
            kind="agent_task",
            record=record,
            record_id=record_id,
            parent_id=parent_id,
            side="right",
            fallback_label="Agent 任务",
        ))
    for record in action_plans:
        record_id = action_plan_id(record)
        if not record_id:
            continue
        metadata = plan_metadata.get(
            record_id,
            PlanProjectionMeta(history_count=1, aggregated_plan_ids=()),
        )
        linked_agent_tasks = agent_tasks_by_plan.get(record_id, [])
        node = _node(
            kind="action_plan",
            record=record,
            record_id=record_id,
            parent_id=lanes["execution"],
            side="right",
            fallback_label="Agent 执行计划",
            title_fields=("summary", "reason", "action", "external_action"),
        )
        node.label = _action_plan_label(record, linked_agent_tasks)
        node.subtitle = _action_plan_subtitle(record)
        node.data = _action_plan_data(record, metadata, linked_agent_tasks)
        command_count = int(node.data["commandCount"])
        planning_count = int(node.data["planningRequestCount"])
        suppressed_count = int(node.data["suppressedCommandCount"])
        if command_count:
            node.badges.append(GraphBadge(
                type="commands",
                label="执行",
                value=command_count,
                tone="info",
            ))
        if planning_count:
            node.badges.append(GraphBadge(
                type="planning",
                label="规划",
                value=planning_count,
                tone="info",
            ))
        if suppressed_count:
            node.badges.append(GraphBadge(
                type="suppressed",
                label="抑制",
                value=suppressed_count,
                tone="warning",
            ))
        if metadata.history_count > 1:
            node.badges.append(GraphBadge(
                type="history",
                label="历史",
                value=metadata.history_count,
            ))
        nodes.append(node)
    for node in nodes:
        _resolve_node_member_ids(node, member_labels)
    return nodes


def _message_nodes(
    state: CanonicalGroupState,
    evidence_ids: set[str],
    evidence_lane: str,
) -> list[StateGraphNode]:
    result: list[StateGraphNode] = []
    for message in state.messages:
        message_id = _record_id(message)
        if not message_id or message_id not in evidence_ids:
            continue
        metadata = message.get("metadata") or {}
        if str(metadata.get("lifecycleStatus") or "active") != "active":
            continue
        author = _actor_name(message.get("author") or message.get("sender"))
        text = _clean_text(message.get("text") or message.get("content"), "消息证据")
        result.append(StateGraphNode(
            id=graph_node_id("message", message_id),
            kind="message",
            label=text[:80],
            subtitle=author or None,
            parentId=evidence_lane,
            side="left",
            sourceStatus="active",
            canonicalStatus="observing",
            sortKey=f"{message.get('timestamp') or ''}:message:{message_id}",
            recordRef=GraphRecordRef(type="message", id=message_id),
            data={
                "author": author,
                "timestamp": message.get("timestamp"),
                "text": text,
            },
        ))
    return result


def _select_nodes(
    nodes: list[StateGraphNode],
    *,
    scope: str,
    max_records: int,
) -> tuple[list[StateGraphNode], int]:
    visible = [node for node in nodes if _scope_allows(scope, node)]
    visible.sort(key=lambda node: (
        _ACTIVE_PRIORITY.get(node.canonical_status, 50),
        node.sort_key,
        node.id,
    ))
    if len(visible) <= max_records:
        return visible, 0
    selected = visible[:max_records]
    selected.sort(key=lambda node: (node.sort_key, node.id))
    return selected, len(visible) - len(selected)


def _relation_edges(
    state: CanonicalGroupState,
    node_ids: set[str],
    all_node_ids: set[str],
    edges: EdgeRegistry,
    diagnostics: list[dict[str, str]],
    *,
    include_evidence: bool,
) -> None:
    def add_exact(
        source: str,
        target: str,
        kind: str,
        *,
        field: str,
        tone: str = "neutral",
    ) -> None:
        if target not in all_node_ids:
            diagnostics.append({"source": source, "field": field, "target": target})
            return
        if source in node_ids and target in node_ids:
            edges.add(source=source, target=target, kind=kind, tone=tone)

    for candidate in state.candidates:
        candidate_id = _record_id(candidate)
        task_id = str(candidate.get("target_task_id") or "").strip()
        if candidate_id and task_id:
            add_exact(
                graph_node_id("intent", candidate_id),
                graph_node_id("task", task_id),
                "evolves_to",
                field="target_task_id",
                tone="success",
            )
    for task in state.tasks:
        task_id = _record_id(task)
        candidate_id = str(task.get("source_candidate_id") or "").strip()
        if task_id and candidate_id:
            add_exact(
                graph_node_id("intent", candidate_id),
                graph_node_id("task", task_id),
                "evolves_to",
                field="source_candidate_id",
                tone="success",
            )
        for dependency in task.get("dependencies") or []:
            dependency_id = (
                str(
                    dependency.get("task_id")
                    or dependency.get("taskId")
                    or dependency.get("id")
                    or ""
                ).strip()
                if isinstance(dependency, dict)
                else str(dependency or "").strip()
            )
            target = graph_node_id("task", dependency_id)
            if task_id and dependency_id and target in all_node_ids:
                add_exact(
                    graph_node_id("task", task_id),
                    target,
                    "depends_on",
                    field="dependencies",
                    tone="warning",
                )
    for action_plan in state.action_plans:
        plan_id = action_plan_id(action_plan)
        if not plan_id:
            continue
        plan_node_id = graph_node_id("action_plan", plan_id)
        if plan_node_id not in all_node_ids:
            continue
        for goal_id in action_plan.get("goal_ids") or []:
            normalized_goal_id = str(goal_id or "").strip()
            if normalized_goal_id:
                add_exact(
                    graph_node_id("goal", normalized_goal_id),
                    plan_node_id,
                    "planned_as",
                    field="goal_ids",
                    tone="info",
                )
    for agent_task in state.agent_tasks:
        agent_task_id = _record_id(agent_task)
        if not agent_task_id:
            continue
        agent_node = graph_node_id("agent_task", agent_task_id)
        source_task = str(agent_task.get("source_task_id") or "").strip()
        source_track = str(agent_task.get("source_track_id") or "").strip()
        source_plan = str(agent_task.get("source_action_plan_id") or "").strip()
        if source_task:
            add_exact(
                graph_node_id("task", source_task),
                agent_node,
                "executes_as",
                field="source_task_id",
                tone="info",
            )
        if source_track:
            add_exact(
                graph_node_id("intent", source_track),
                agent_node,
                "executes_as",
                field="source_track_id",
                tone="info",
            )
        if source_plan:
            add_exact(
                graph_node_id("action_plan", source_plan),
                agent_node,
                "proposed_by",
                field="source_action_plan_id",
            )

    canonical_groups: dict[str, list[str]] = defaultdict(list)
    for kind, records in (
        ("goal", state.goal_tracks),
        ("intent", state.candidates),
        ("task", state.tasks),
    ):
        for record in records:
            record_id = _record_id(record)
            canonical_id = str(
                record.get("canonical_work_id")
                or record.get("work_intent_id")
                or ""
            ).strip()
            if record_id and canonical_id:
                canonical_groups[canonical_id].append(graph_node_id(kind, record_id))
    for related in canonical_groups.values():
        visible = [node_id for node_id in related if node_id in node_ids]
        for source, target in zip(visible, visible[1:]):
            edges.add(source=source, target=target, kind="same_work_stream")

    if include_evidence:
        for kind, records in (
            ("goal", state.goal_tracks),
            ("intent", state.candidates),
            ("task", state.tasks),
            ("agent_task", state.agent_tasks),
        ):
            for record in records:
                target = graph_node_id(kind, _record_id(record))
                if target not in node_ids:
                    continue
                for message_id in record.get("evidence_message_ids") or []:
                    source = graph_node_id("message", message_id)
                    if source in node_ids:
                        edges.add(
                            source=source,
                            target=target,
                            kind="evidence_for",
                            tone="muted",
                        )


def project_group_state_graph(
    snapshot: dict[str, Any],
    *,
    state_token: str,
    scope: str = "active",
    include_evidence: bool = False,
    max_nodes: int = 150,
) -> GroupStateGraph:
    state = adapt_group_snapshot(snapshot)
    group_key = str(state.group.get("groupKey") or state.group.get("group_key") or "")
    root_id = graph_node_id("group", group_key or "unknown")
    lanes = {
        "intent": f"lane:{group_key}:intent",
        "execution": f"lane:{group_key}:execution",
        "evidence": f"lane:{group_key}:evidence",
    }
    root = StateGraphNode(
        id=root_id,
        kind="group",
        label=_clean_text(
            state.group.get("displayName")
            or state.group.get("display_name")
            or state.group.get("groupId")
            or group_key,
            "群聊状态",
        ),
        subtitle=group_key or None,
        side="center",
        sourceStatus="active",
        canonicalStatus="observing",
        sortKey="0:root",
        data={
            "platform": state.group.get("platform"),
            "memberCount": state.group.get("memberCount"),
            "updatedAt": state.group.get("updatedAt") or state.group.get("updated_at"),
        },
    )
    lane_nodes = [
        _lane_node(lanes["intent"], "目标与意图", "left", root_id),
        _lane_node(lanes["execution"], "任务与执行", "right", root_id),
    ]
    selected_plans = select_action_plans(state.action_plans, state.agent_tasks)
    record_nodes = _record_nodes(
        state,
        lanes,
        action_plans=selected_plans.records,
        plan_metadata=selected_plans.metadata,
        goal_changes=goal_change_history(state.action_plans),
    )
    evidence_ids = {
        str(message_id)
        for record in [
            *state.goal_tracks,
            *state.candidates,
            *state.tasks,
            *state.agent_tasks,
        ]
        for message_id in record.get("evidence_message_ids") or []
        if message_id
    }
    if include_evidence and evidence_ids:
        lane_nodes.append(_lane_node(
            lanes["evidence"],
            "消息证据",
            "left",
            root_id,
        ))
        record_nodes.extend(_message_nodes(state, evidence_ids, lanes["evidence"]))

    max_records = max(1, max_nodes - 1 - len(lane_nodes))
    selected_records, truncated = _select_nodes(
        record_nodes,
        scope=scope,
        max_records=max_records,
    )
    nodes = [root, *lane_nodes, *selected_records]
    node_ids = {node.id for node in nodes}
    all_node_ids = {node.id for node in [root, *lane_nodes, *record_nodes]}

    edges = EdgeRegistry()
    for lane in lane_nodes:
        edges.add(
            source=root_id,
            target=lane.id,
            kind="contains",
            layout=True,
        )
    for node in selected_records:
        parent_id = node.parent_id or (lanes["intent"] if node.side == "left" else lanes["execution"])
        if parent_id not in node_ids:
            parent_id = lanes["intent"] if node.side == "left" else lanes["execution"]
            node.parent_id = parent_id
        edges.add(
            source=parent_id,
            target=node.id,
            kind="contains",
            layout=True,
        )

    orphan_references: list[dict[str, str]] = []
    _relation_edges(
        state,
        node_ids,
        all_node_ids,
        edges,
        orphan_references,
        include_evidence=include_evidence,
    )
    counts = Counter(node.canonical_status for node in record_nodes)
    summary = {status: counts.get(status, 0) for status in _ACTIVE_PRIORITY}
    summary.update({
        "total": len(record_nodes),
        "visible": len(selected_records),
        "intentCount": sum(node.kind == "intent" for node in record_nodes),
        "taskCount": sum(node.kind == "task" for node in record_nodes),
        "agentTaskCount": sum(node.kind == "agent_task" for node in record_nodes),
        "actionPlanCount": selected_plans.source_count,
        "renderedActionPlanCount": len(selected_plans.records),
        "collapsedActionPlanCount": selected_plans.collapsed_count,
    })
    return GroupStateGraph(
        groupKey=group_key,
        stateToken=state_token,
        generatedAt=_now_iso(),
        rootId=root_id,
        scope=scope,
        summary=summary,
        nodes=nodes,
        layoutEdges=edges.layout,
        relationEdges=edges.relations,
        diagnostics=StateGraphDiagnostics(
            orphanReferences=orphan_references,
            truncatedNodeCount=truncated,
            collapsedActionPlanCount=selected_plans.collapsed_count,
            mutationOnlyActionPlanCount=selected_plans.mutation_only_count,
            sourceSchemaVersion=state.schema_version,
        ),
    )


__all__ = ["project_group_state_graph"]
