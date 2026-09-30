from __future__ import annotations

from typing import Any

from .action_plans import (
    effective_execution_items,
    effective_planning_items,
    suppressed_items,
)
from .contracts import CanonicalStatus


_STATUS_MAP: dict[str, CanonicalStatus] = {
    "observe": "observing",
    "observing": "observing",
    "pending": "forming",
    "collecting": "forming",
    "draft": "forming",
    "proposed": "awaiting_confirmation",
    "pending_human_confirmation": "awaiting_confirmation",
    "awaiting_confirmation": "awaiting_confirmation",
    "ready_for_confirmation": "awaiting_confirmation",
    "merged": "confirmed",
    "active": "confirmed",
    "confirmed": "confirmed",
    "created": "confirmed",
    "ready_to_plan": "planning",
    "planning": "planning",
    "planning_requested": "planning",
    "awaiting_dispatch_authorization": "awaiting_authorization",
    "awaiting_authorization": "awaiting_authorization",
    "ready": "ready_to_dispatch",
    "dispatch_ready": "ready_to_dispatch",
    "ready_to_dispatch": "ready_to_dispatch",
    "received": "queued",
    "plan_ready": "queued",
    "ready_to_submit": "queued",
    "dispatching": "queued",
    "dispatched": "queued",
    "queued": "queued",
    "submitted": "queued",
    "accepted": "queued",
    "in_progress": "running",
    "running": "running",
    "blocked": "blocked",
    "planning_blocked": "blocked",
    "paused": "blocked",
    "suspended": "blocked",
    "completed": "completed",
    "succeeded": "completed",
    "success": "completed",
    "failed": "failed",
    "error": "failed",
    "ignored": "cancelled",
    "rejected": "cancelled",
    "cancelled": "cancelled",
    "canceled": "cancelled",
    "withdrawn": "cancelled",
    "superseded": "superseded",
    "suppressed": "superseded",
}


def _action_plan_effect_status(
    record: dict[str, Any],
) -> CanonicalStatus | None:
    executions = effective_execution_items(record)
    planning = effective_planning_items(record)
    suppressed = suppressed_items(record)
    if suppressed and not executions and not planning:
        return "superseded"

    child_statuses = [
        str(item.get("execution_status") or item.get("status") or "").lower()
        for item in executions
    ]
    for wanted in (
        "failed",
        "blocked",
        "running",
        "in_progress",
        "queued",
        "accepted",
        "completed",
        "cancelled",
    ):
        if wanted in child_statuses:
            return _STATUS_MAP[wanted]
    if executions:
        return "ready_to_dispatch"
    if planning:
        return "planning"
    return None

TERMINAL_STATUSES: set[CanonicalStatus] = {
    "completed",
    "failed",
    "cancelled",
    "superseded",
}


def _task_progress_status(record: dict[str, Any]) -> CanonicalStatus | None:
    """Project accepted progress facts when legacy Task.status stays ``active``.

    The canonical Task reducer intentionally treats lifecycle changes more
    strictly than additive progress updates.  Visualization may still present
    an authorized, accepted latest progress fact such as “全部完成” or
    “正在制作” without mutating the domain record itself.
    """
    scope = record.get("scope") or []
    if not isinstance(scope, list) or not scope:
        return None
    latest = " ".join(str(scope[-1] or "").split()).casefold()
    if not latest:
        return None
    if "阻塞" in latest and not any(
        token in latest for token in ("阻塞解除", "已解阻", "解阻完成", "没有阻塞", "无阻塞")
    ):
        return "blocked"
    if any(token in latest for token in (
        "还是卡住",
        "仍然卡住",
        "还卡着",
        "仍卡着",
        "现在卡住",
    )):
        return "blocked"
    if any(token in latest for token in (
        "全部完成",
        "已经完成",
        "已完成",
        "做完了",
        "已收口",
        "已经收口",
        "收口完成",
        "收口了",
        "可以收尾",
        "状态改为已完成",
        "工作项已完成",
    )):
        return "completed"
    if any(token in latest for token in (
        "进行中",
        "正在",
        "当前在",
        "等待",
        "完成度",
        "作品征集阶段",
        "还在往下走",
        "还没结束",
        "还在收作品",
    )):
        return "running"
    recent = " ".join(
        " ".join(str(item or "").split()).casefold()
        for item in scope[-3:]
    )
    if any(token in recent for token in (
        "全部完成",
        "已经完成",
        "已完成",
        "做完了",
        "已收口",
        "已经收口",
        "收口完成",
        "收口了",
        "可以收尾",
        "状态改为已完成",
        "工作项已完成",
    )):
        return "completed"
    return None


def canonical_status(kind: str, record: dict[str, Any]) -> CanonicalStatus:
    execution_status = str(
        record.get("execution_status")
        or (record.get("execution") or {}).get("status")
        or ""
    ).strip().lower()
    if execution_status:
        mapped = _STATUS_MAP.get(execution_status)
        if mapped is not None:
            return mapped

    raw = str(record.get("status") or "").strip().lower()
    if kind == "task" and raw in {"", "active", "confirmed", "created"}:
        progress_status = _task_progress_status(record)
        if progress_status is not None:
            return progress_status
    # An accepted ActionPlan is a confirmed decision artifact.  It is not an
    # execution receipt; only the status of one of its commands may be queued.
    if kind == "action_plan" and raw == "accepted":
        return "confirmed"
    if kind == "action_plan":
        protocol_status = {
            "accept": "confirmed",
            "needs_approval": "awaiting_authorization",
            "needs_revision": "blocked",
            "reject": "cancelled",
            "stale": "superseded",
        }.get(raw)
        if protocol_status is not None:
            return protocol_status  # type: ignore[return-value]
        effect_status = _action_plan_effect_status(record)
        if effect_status is not None:
            return effect_status
    mapped = _STATUS_MAP.get(raw)
    if mapped is not None:
        if kind == "intent" and mapped == "forming":
            promotion = str(record.get("promotion_status") or "").lower()
            if promotion in {
                "pending_confirmation",
                "ready_for_confirmation",
                "awaiting_confirmation",
            }:
                return "awaiting_confirmation"
        return mapped

    if kind == "intent":
        return "forming"
    if kind == "agent_task" and record.get("planning_ready"):
        return "planning"
    if kind in {"task", "action_plan"}:
        return "confirmed"
    return "observing"


def source_status(record: dict[str, Any], *, kind: str = "") -> str:
    raw = str(
        record.get("execution_status")
        or (record.get("execution") or {}).get("status")
        or record.get("status")
        or ""
    )
    if raw or kind != "action_plan":
        return raw
    executions = effective_execution_items(record)
    child_statuses = [
        str(item.get("execution_status") or item.get("status") or "").strip()
        for item in executions
        if item.get("execution_status") or item.get("status")
    ]
    if child_statuses:
        return ",".join(dict.fromkeys(child_statuses))
    if suppressed_items(record):
        return "batch_superseded"
    if executions:
        return "ready_to_dispatch"
    if effective_planning_items(record):
        return "planning"
    return "state_only"


__all__ = ["TERMINAL_STATUSES", "canonical_status", "source_status"]
