from __future__ import annotations

import re
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from .schema import ChatMessage, IntentResult, StateDelta, TaskEvent, empty_intent_result


COMMIT_CONFIDENCE = 0.8
CANDIDATE_CONFIDENCE = 0.5
MAX_MESSAGES = 200
MAX_DECISIONS = 80
MAX_CANDIDATES = 80
MAX_LLM_CALLS = 80
MAX_AGENT_TASKS = 50

SENSITIVE_FIELDS = {"owner", "deadline", "scope", "approval", "status"}
SENSITIVE_EVENTS = {"cancel", "assign", "deadline_change", "approval_required", "split", "merge"}


@dataclass
class TaskStateStore:
    messages: list[dict[str, Any]] = field(default_factory=list)
    tasks: dict[str, dict[str, Any]] = field(default_factory=dict)
    candidates: list[dict[str, Any]] = field(default_factory=list)
    decisions: list[dict[str, Any]] = field(default_factory=list)
    llm_calls: list[dict[str, Any]] = field(default_factory=list)
    agent_tasks: list[dict[str, Any]] = field(default_factory=list)
    metrics: dict[str, int] = field(default_factory=lambda: {
        "totalMessages": 0,
        "analyzedMessages": 0,
        "skippedMessages": 0,
        "committedEvents": 0,
        "candidateEvents": 0,
        "ignoredEvents": 0,
    })

    def reset(self) -> None:
        self.messages.clear()
        self.tasks.clear()
        self.candidates.clear()
        self.decisions.clear()
        self.llm_calls.clear()
        self.agent_tasks.clear()
        self.metrics = {
            "totalMessages": 0,
            "analyzedMessages": 0,
            "skippedMessages": 0,
            "committedEvents": 0,
            "candidateEvents": 0,
            "ignoredEvents": 0,
        }

    def add_message(self, message: ChatMessage) -> None:
        self.metrics["totalMessages"] += 1
        self.messages.append(message.model_dump(by_alias=True))
        if len(self.messages) > MAX_MESSAGES:
            del self.messages[: len(self.messages) - MAX_MESSAGES]

    def get_recent_messages(self, limit: int = 20) -> list[dict[str, Any]]:
        return self.messages[-limit:]

    def get_unresolved_candidates(self, limit: int = 5) -> list[dict[str, Any]]:
        return [
            {
                "id": candidate["id"],
                "group_id": candidate.get("group_id"),
                "message_id": candidate.get("message_id"),
                "task_title": candidate["event"]["task_title"],
                "event_type": candidate["event"]["event_type"],
                "proposed_fields": candidate["proposedFields"],
                "owner": candidate["event"].get("owner"),
                "participants": candidate["event"].get("participants", []),
                "deadline": candidate["event"].get("deadline"),
                "constraints": candidate["event"].get("constraints", []),
                "dependencies": candidate["event"].get("dependencies", []),
                "risks": candidate["event"].get("risks", []),
                "confidence": candidate["event"]["confidence"],
                "reason": candidate["reason"],
                "evidence_message_ids": candidate["event"]["evidence_message_ids"],
                "updated_at": candidate.get("updated_at"),
            }
            for candidate in self.candidates
            if candidate["status"] == "pending"
        ][-limit:]

    def build_state_summary(self) -> dict[str, Any]:
        return {
            "tasks": [
                {
                    "id": task["id"],
                    "title": task["title"],
                    "status": task["status"],
                    "owner": task["owner"],
                    "participants": task["participants"],
                    "deadline": task["deadline"],
                    "priority": task["priority"],
                    "risks": task["risks"],
                    "dependencies": task["dependencies"],
                    "confidence": task["confidence"],
                    "last_event": task["history"][-1]["event_type"] if task["history"] else None,
                }
                for task in self.tasks.values()
            ],
            "pending_candidates": self.get_unresolved_candidates(5),
        }

    def record_skipped(self, message: ChatMessage, prefilter: Any) -> dict[str, Any]:
        self.metrics["skippedMessages"] += 1
        decision = {
            "id": _new_id("decision"),
            "at": _now_iso(),
            "message_id": message.id,
            "action": "silence",
            "should_speak": False,
            "target_scope": "agent_only",
            "reason": f"prefilter skipped: {prefilter.reason}",
            "confidence": 1,
            "source": "prefilter",
        }
        self._push_decision(decision)
        return decision

    def merge_intent(
        self,
        message: ChatMessage,
        intent_result: IntentResult | dict[str, Any],
        meta: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        meta = meta or {}
        normalized = _normalize_intent_result(intent_result)
        merge_actions: list[dict[str, Any]] = []

        self.metrics["analyzedMessages"] += 1

        for event in normalized.task_events:
            merge_actions.append(self._merge_event(message, event, normalized.state_delta, meta))

        if not normalized.task_events:
            self.metrics["ignoredEvents"] += 1

        decision = self._record_gm_decision(message, normalized, meta, merge_actions)
        agent_task = self._record_agent_task_if_ready(message, normalized, meta, merge_actions)
        llm_call = self._record_llm_call(message, normalized, meta, merge_actions)
        return {
            "intent": normalized.model_dump(),
            "mergeActions": merge_actions,
            "merge_actions": merge_actions,
            "decision": decision,
            "agentTask": agent_task,
            "agent_task": agent_task,
            "llmCall": llm_call,
            "llm_call": llm_call,
        }

    def _merge_event(
        self,
        message: ChatMessage,
        event: TaskEvent,
        state_delta: StateDelta,
        meta: dict[str, Any],
    ) -> dict[str, Any]:
        if not event.evidence_message_ids:
            self.metrics["ignoredEvents"] += 1
            return {
                "mode": "ignored",
                "task_modified": False,
                "task_created": False,
                "reason": "missing evidence_message_ids",
                "event": event.model_dump(),
                "task_changes": [],
            }

        if event.confidence < CANDIDATE_CONFIDENCE:
            self.metrics["ignoredEvents"] += 1
            return {
                "mode": "ignored",
                "task_modified": False,
                "task_created": False,
                "reason": f"confidence {event.confidence} < {CANDIDATE_CONFIDENCE}",
                "event": event.model_dump(),
                "task_changes": _event_change_items(event),
            }

        sensitive = _is_sensitive(event, state_delta)
        can_commit = (
            event.confidence >= COMMIT_CONFIDENCE
            and state_delta.operation == "commit_update"
            and not _requires_confirmation(event, state_delta, sensitive)
        )

        if not can_commit:
            candidate, candidate_updated = self._add_candidate(message, event, state_delta, meta, sensitive)
            self.metrics["candidateEvents"] += 1
            return {
                "mode": "candidate",
                "task_modified": False,
                "task_created": False,
                "candidate_updated": candidate_updated,
                "reason": candidate["reason"],
                "candidate_id": candidate["id"],
                "candidate_track_state": candidate.get("track_state") or candidate.get("trackState"),
                "target_task_id": candidate.get("target_task_id"),
                "event": event.model_dump(),
                "task_changes": _event_change_items(event),
            }

        commit_event = self._merge_event_with_candidate_context(message, event)
        task, task_changes, task_created = self._commit_event(message, commit_event, state_delta, meta)
        resolved_candidate_ids = self._mark_related_candidates_merged(message, commit_event, task["id"])
        self.metrics["committedEvents"] += 1
        return {
            "mode": "committed",
            "task_id": task["id"],
            "task_title": task["title"],
            "task_modified": bool(task_changes),
            "task_created": task_created,
            "task_changes": task_changes,
            "resolved_candidate_ids": resolved_candidate_ids,
            "reason": "confidence and operation passed commit gate",
            "event": commit_event.model_dump(),
        }

    def _add_candidate(
        self,
        message: ChatMessage,
        event: TaskEvent,
        state_delta: StateDelta,
        meta: dict[str, Any],
        sensitive: bool,
    ) -> tuple[dict[str, Any], bool]:
        reason = _candidate_reason(event, state_delta, sensitive)
        existing = self._find_matching_candidate(message, event, allow_merged_ref_match=True)
        if existing:
            now = _now_iso()
            if existing.get("status") == "merged":
                existing["status"] = "pending"
                existing["reopened_at"] = now
                existing["reopened_message_id"] = message.id
                if existing.get("merged_task_id"):
                    existing["target_task_id"] = existing["merged_task_id"]
            elif not existing.get("target_task_id"):
                target_task_id = _candidate_target_task_id(event, self.tasks)
                if target_task_id:
                    existing["target_task_id"] = target_task_id
            existing["event"] = _merge_candidate_event(existing["event"], event)
            existing["message_id"] = message.id
            existing["updated_at"] = now
            existing["proposedFields"] = _unique([
                *existing.get("proposedFields", []),
                *state_delta.affected_fields,
            ])
            existing["proposed_fields"] = existing["proposedFields"]
            existing["reason"] = reason
            existing["source"] = meta.get("provider", "unknown")
            existing.setdefault("history", []).append(
                _candidate_history_entry(message, event, state_delta, meta, reason)
            )
            _set_candidate_track_state(existing, _infer_candidate_track_state(existing))
            return existing, True

        target_task_id = _candidate_target_task_id(event, self.tasks)
        candidate = {
            "id": _new_id("candidate"),
            "status": "pending",
            "group_id": message.group_id,
            "created_at": _now_iso(),
            "updated_at": _now_iso(),
            "message_id": message.id,
            "event": event.model_dump(),
            "proposedFields": state_delta.affected_fields,
            "proposed_fields": state_delta.affected_fields,
            "reason": reason,
            "source": meta.get("provider", "unknown"),
            "history": [
                _candidate_history_entry(message, event, state_delta, meta, reason)
            ],
        }
        if target_task_id:
            candidate["target_task_id"] = target_task_id
        _set_candidate_track_state(candidate, _infer_candidate_track_state(candidate))
        self.candidates.append(candidate)
        if len(self.candidates) > MAX_CANDIDATES:
            del self.candidates[: len(self.candidates) - MAX_CANDIDATES]
        return candidate, False

    def _find_matching_candidate(
        self,
        message: ChatMessage,
        event: TaskEvent,
        allow_merged_ref_match: bool = False,
    ) -> dict[str, Any] | None:
        pending = [
            candidate
            for candidate in self.candidates
            if candidate.get("status") == "pending"
            and _candidate_group_matches(candidate, message)
        ]

        if event.task_ref_id:
            for candidate in reversed(pending):
                candidate_event = candidate.get("event", {})
                if _candidate_ref_matches(candidate, candidate_event, event.task_ref_id):
                    return candidate
            if allow_merged_ref_match:
                for candidate in reversed(self.candidates):
                    if candidate.get("status") != "merged":
                        continue
                    if not _candidate_group_matches(candidate, message):
                        continue
                    candidate_event = candidate.get("event", {})
                    if _candidate_ref_matches(candidate, candidate_event, event.task_ref_id):
                        return candidate

        normalized_title = _normalize_title(event.task_title)
        if not normalized_title:
            return None

        for candidate in reversed(pending):
            candidate_title = _normalize_title(candidate.get("event", {}).get("task_title", ""))
            if candidate_title == normalized_title:
                return candidate

        for candidate in reversed(pending):
            candidate_title = _normalize_title(candidate.get("event", {}).get("task_title", ""))
            if _titles_look_related(normalized_title, candidate_title):
                return candidate

        return None

    def _merge_event_with_candidate_context(
        self,
        message: ChatMessage,
        event: TaskEvent,
    ) -> TaskEvent:
        candidate = self._find_matching_candidate(message, event)
        if not candidate:
            return event
        return TaskEvent.model_validate(_merge_candidate_event(candidate.get("event", {}), event))

    def _mark_related_candidates_merged(
        self,
        message: ChatMessage,
        event: TaskEvent,
        task_id: str,
    ) -> list[str]:
        merged_ids: list[str] = []
        for candidate in self.candidates:
            if candidate.get("status") != "pending":
                continue
            if not _candidate_group_matches(candidate, message):
                continue
            candidate_event = candidate.get("event", {})
            if (
                _candidate_ref_matches(candidate, candidate_event, event.task_ref_id)
                or _normalize_title(event.task_title) == _normalize_title(candidate_event.get("task_title", ""))
                or _titles_look_related(event.task_title, candidate_event.get("task_title", ""))
            ):
                candidate["status"] = "merged"
                candidate["merged_task_id"] = task_id
                candidate["target_task_id"] = task_id
                candidate["merged_at"] = _now_iso()
                candidate["merged_message_id"] = message.id
                candidate["updated_at"] = _now_iso()
                _set_candidate_track_state(candidate, "merged_into_task")
                merged_ids.append(candidate["id"])
        return merged_ids

    def _commit_event(
        self,
        message: ChatMessage,
        event: TaskEvent,
        state_delta: StateDelta,
        meta: dict[str, Any],
    ) -> tuple[dict[str, Any], list[dict[str, Any]], bool]:
        task_id = _resolve_task_id(event, self.tasks)
        task_created = task_id not in self.tasks
        current = self.tasks.get(task_id) or _new_task_record(task_id, event.task_title)
        next_task = _apply_event_to_task(current, event, state_delta, message, meta)
        task_changes = _diff_task_records(current, next_task, task_created)
        self.tasks[task_id] = next_task
        return next_task, task_changes, task_created

    def _record_gm_decision(
        self,
        message: ChatMessage,
        intent_result: IntentResult,
        meta: dict[str, Any],
        merge_actions: list[dict[str, Any]],
    ) -> dict[str, Any]:
        model_decision = intent_result.gm_agent_decision or empty_intent_result().gm_agent_decision
        task_effect = _build_task_effect_summary(intent_result, merge_actions)
        decision = {
            "id": _new_id("decision"),
            "at": _now_iso(),
            "message_id": message.id,
            "action": model_decision.action,
            "should_speak": intent_result.should_gm_agent_speak,
            "target_scope": model_decision.target_scope,
            "message_draft": model_decision.message_draft,
            "reason": model_decision.reason,
            "confidence": model_decision.confidence,
            "source": meta.get("provider", "unknown"),
            "model": meta.get("model"),
            "decision_override": meta.get("decision_override"),
            "used_mock": bool(meta.get("used_mock") or meta.get("usedMock")),
            "usedMock": bool(meta.get("used_mock") or meta.get("usedMock")),
            "merge_modes": [item["mode"] for item in merge_actions],
            "task_modified": task_effect["task_modified"],
            "task_effect_type": task_effect["effect_type"],
            "task_change_summary": task_effect["summary"],
            "task_changes": task_effect["changes"],
        }
        self._push_decision(decision)
        return decision

    def _push_decision(self, decision: dict[str, Any]) -> None:
        self.decisions.append(decision)
        if len(self.decisions) > MAX_DECISIONS:
            del self.decisions[: len(self.decisions) - MAX_DECISIONS]

    def _record_llm_call(
        self,
        message: ChatMessage,
        intent_result: IntentResult,
        meta: dict[str, Any],
        merge_actions: list[dict[str, Any]],
    ) -> dict[str, Any]:
        usage = meta.get("usage") if isinstance(meta.get("usage"), dict) else {}
        task_effect = _build_task_effect_summary(intent_result, merge_actions)
        call = {
            "id": _new_id("llm"),
            "at": _now_iso(),
            "message_id": message.id,
            "author": message.author,
            "text": message.text,
            "provider": meta.get("provider", "unknown"),
            "model": meta.get("model"),
            "used_mock": bool(meta.get("used_mock") or meta.get("usedMock")),
            "usedMock": bool(meta.get("used_mock") or meta.get("usedMock")),
            "fallback_from": meta.get("fallback_from") or meta.get("fallbackFrom"),
            "response_id": meta.get("response_id"),
            "decision_override": meta.get("decision_override"),
            "latency_ms": meta.get("latency_ms"),
            "usage": usage,
            "input_tokens": usage.get("input_tokens", 0),
            "output_tokens": usage.get("output_tokens", 0),
            "total_tokens": usage.get("total_tokens", 0),
            "event_count": len(intent_result.task_events),
            "operation": intent_result.state_delta.operation,
            "should_speak": intent_result.should_gm_agent_speak,
            "gm_action": intent_result.gm_agent_decision.action,
            "gm_reason": intent_result.gm_agent_decision.reason,
            "message_draft": intent_result.gm_agent_decision.message_draft,
            "merge_modes": [item["mode"] for item in merge_actions],
            "task_modified": task_effect["task_modified"],
            "task_effect_type": task_effect["effect_type"],
            "task_change_summary": task_effect["summary"],
            "task_changes": task_effect["changes"],
            "intent_result": intent_result.model_dump(),
            "error": meta.get("error"),
        }
        self.llm_calls.append(call)
        if len(self.llm_calls) > MAX_LLM_CALLS:
            del self.llm_calls[: len(self.llm_calls) - MAX_LLM_CALLS]
        return call

    def _record_agent_task_if_ready(
        self,
        message: ChatMessage,
        intent_result: IntentResult,
        meta: dict[str, Any],
        merge_actions: list[dict[str, Any]],
    ) -> dict[str, Any] | None:
        decision = intent_result.gm_agent_decision
        if decision.action not in {"create_agent_task", "suggest_agent_task"}:
            return None

        primary_event = intent_result.task_events[0] if intent_result.task_events else None
        existing_evidence = set(primary_event.evidence_message_ids if primary_event else [])
        for event in intent_result.task_events:
            existing_evidence.update(event.evidence_message_ids)
        existing_evidence.update(_extract_evidence_ids(decision.message_draft))
        existing_evidence.add(message.id)
        status = "ready_to_dispatch" if decision.action == "create_agent_task" else "pending_human_confirmation"

        agent_task = {
            "id": _new_id("agent_task"),
            "created_at": _now_iso(),
            "message_id": message.id,
            "decision_action": decision.action,
            "title": primary_event.task_title if primary_event else _extract_task_title(decision.message_draft),
            "target_agent": primary_event.owner if primary_event and primary_event.owner else _extract_target_agent(decision.message_draft),
            "requester": message.author,
            "deadline": primary_event.deadline if primary_event else _extract_deadline(decision.message_draft),
            "description": decision.message_draft or (
                _build_task_description(primary_event.model_dump()) if primary_event else decision.reason
            ),
            "constraints": primary_event.constraints if primary_event else [],
            "dependencies": primary_event.dependencies if primary_event else [],
            "risks": primary_event.risks if primary_event else [],
            "participants": primary_event.participants if primary_event else [],
            "evidence_message_ids": sorted(existing_evidence),
            "confidence": decision.confidence,
            "decision_reason": decision.reason,
            "source": meta.get("provider", "unknown"),
            "model": meta.get("model"),
            "merge_modes": [item["mode"] for item in merge_actions],
            "status": status,
        }
        self.agent_tasks.append(agent_task)
        if len(self.agent_tasks) > MAX_AGENT_TASKS:
            del self.agent_tasks[: len(self.agent_tasks) - MAX_AGENT_TASKS]
        return agent_task

    def snapshot(self) -> dict[str, Any]:
        return {
            "metrics": self.metrics,
            "messages": self.messages,
            "tasks": list(self.tasks.values()),
            "candidates": self.candidates,
            "decisions": self.decisions,
            "llmCalls": self.llm_calls,
            "llm_calls": self.llm_calls,
            "agentTasks": self.agent_tasks,
            "agent_tasks": self.agent_tasks,
        }


def _normalize_intent_result(result: IntentResult | dict[str, Any]) -> IntentResult:
    if isinstance(result, IntentResult):
        return result
    if isinstance(result, dict):
        return IntentResult.model_validate(result)
    return empty_intent_result("invalid or empty skill result")


TASK_FIELD_LABELS = {
    "title": "标题",
    "status": "状态",
    "owner": "负责人/执行者",
    "deadline": "截止时间",
    "priority": "优先级",
    "is_runnable": "可执行状态",
    "participants": "参与人",
    "constraints": "要求/验收标准",
    "dependencies": "依赖",
    "risks": "风险",
    "evidence_message_ids": "证据消息",
}


def _build_task_effect_summary(
    intent_result: IntentResult,
    merge_actions: list[dict[str, Any]],
) -> dict[str, Any]:
    if not intent_result.task_events:
        return {
            "task_modified": False,
            "effect_type": "no_task_event",
            "summary": "没有抽取到任务事件，未修改任务状态。",
            "changes": [],
        }

    changes = [_summarize_merge_action(action) for action in merge_actions]
    modified = any(item["task_modified"] for item in changes)
    modes = {item["mode"] for item in changes}

    if modified:
        changed_fields = _unique([
            change["label"]
            for item in changes
            for change in item.get("changes", [])
            if change.get("label")
        ])
        title = next((item.get("task_title") for item in changes if item.get("task_modified")), None)
        verb = "创建并更新" if any(item.get("task_created") for item in changes) else "更新"
        return {
            "task_modified": True,
            "effect_type": "committed",
            "summary": f"{verb}正式任务{f'：{title}' if title else ''}；字段：{'、'.join(changed_fields) or '无字段变化'}。",
            "changes": changes,
        }

    if "candidate" in modes:
        candidate_updated = any(item.get("candidate_updated") for item in changes)
        proposed_fields = _unique([
            change["label"]
            for item in changes
            for change in item.get("changes", [])
            if change.get("label")
        ])
        return {
            "task_modified": False,
            "effect_type": "candidate",
            "summary": (
                f"未修改正式任务，{'更新意图轨迹' if candidate_updated else '新建意图轨迹'}；"
                f"涉及字段：{'、'.join(proposed_fields) or '未识别'}。"
            ),
            "changes": changes,
        }

    return {
        "task_modified": False,
        "effect_type": "ignored",
        "summary": "任务事件未写入任务状态，已忽略或等待更多证据。",
        "changes": changes,
    }


def _summarize_merge_action(action: dict[str, Any]) -> dict[str, Any]:
    event = action.get("event") if isinstance(action.get("event"), dict) else {}
    return {
        "mode": action.get("mode", "unknown"),
        "task_modified": bool(action.get("task_modified")),
        "task_created": bool(action.get("task_created")),
        "candidate_updated": bool(action.get("candidate_updated")),
        "task_id": action.get("task_id"),
        "candidate_id": action.get("candidate_id"),
        "candidate_track_state": action.get("candidate_track_state"),
        "target_task_id": action.get("target_task_id"),
        "resolved_candidate_ids": action.get("resolved_candidate_ids") or [],
        "task_title": action.get("task_title") or event.get("task_title"),
        "event_type": event.get("event_type"),
        "reason": action.get("reason", ""),
        "confidence": event.get("confidence"),
        "evidence_message_ids": event.get("evidence_message_ids") or [],
        "changes": action.get("task_changes") or [],
    }


def _diff_task_records(
    before: dict[str, Any],
    after: dict[str, Any],
    task_created: bool,
) -> list[dict[str, Any]]:
    changes: list[dict[str, Any]] = []

    for field_name in ["title", "status", "owner", "deadline", "priority", "is_runnable"]:
        before_value = None if task_created else before.get(field_name)
        after_value = after.get(field_name)
        if before_value != after_value:
            changes.append(_change_item(field_name, before_value, after_value, "set"))

    for field_name in ["participants", "constraints", "dependencies", "risks", "evidence_message_ids"]:
        before_values = [] if task_created else _list_value(before.get(field_name))
        after_values = _list_value(after.get(field_name))
        added = [item for item in after_values if item not in before_values]
        removed = [item for item in before_values if item not in after_values]
        if added or removed:
            changes.append(
                {
                    "field": field_name,
                    "label": TASK_FIELD_LABELS.get(field_name, field_name),
                    "change_type": "list_delta",
                    "before": before_values,
                    "after": after_values,
                    "added": added,
                    "removed": removed,
                }
            )

    return changes


def _event_change_items(event: TaskEvent) -> list[dict[str, Any]]:
    changes: list[dict[str, Any]] = []
    scalar_values = {
        "title": event.task_title,
        "owner": event.owner,
        "deadline": event.deadline,
    }
    for field_name, value in scalar_values.items():
        if value:
            changes.append(_change_item(field_name, None, value, "propose"))

    list_values = {
        "participants": event.participants,
        "constraints": event.constraints,
        "dependencies": event.dependencies,
        "risks": event.risks,
        "evidence_message_ids": event.evidence_message_ids,
    }
    for field_name, values in list_values.items():
        cleaned = _list_value(values)
        if cleaned:
            changes.append(
                {
                    "field": field_name,
                    "label": TASK_FIELD_LABELS.get(field_name, field_name),
                    "change_type": "propose_list",
                    "before": [],
                    "after": cleaned,
                    "added": cleaned,
                    "removed": [],
                }
            )
    return changes


def _change_item(field_name: str, before: Any, after: Any, change_type: str) -> dict[str, Any]:
    return {
        "field": field_name,
        "label": TASK_FIELD_LABELS.get(field_name, field_name),
        "change_type": change_type,
        "before": before,
        "after": after,
    }


def _list_value(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item).strip() for item in value if str(item).strip()]


def _is_sensitive(event: TaskEvent, state_delta: StateDelta) -> bool:
    if event.event_type in SENSITIVE_EVENTS:
        return True
    return any(field in SENSITIVE_FIELDS for field in state_delta.affected_fields)


def _requires_confirmation(event: TaskEvent, state_delta: StateDelta, sensitive: bool) -> bool:
    if not sensitive:
        return False
    if state_delta.operation == "require_confirmation":
        return True
    if event.event_type in {"cancel", "approval_required"}:
        return True
    return event.confidence < 0.9


def _candidate_reason(event: TaskEvent, state_delta: StateDelta, sensitive: bool) -> str:
    if state_delta.operation == "require_confirmation":
        return "state delta requires confirmation"
    if sensitive:
        return "sensitive task field is held for confirmation"
    if event.confidence < COMMIT_CONFIDENCE:
        return f"confidence {event.confidence} is below commit threshold"
    return "operation is not commit_update"


def _candidate_group_matches(candidate: dict[str, Any], message: ChatMessage) -> bool:
    group_id = candidate.get("group_id")
    return not group_id or group_id == message.group_id


def _candidate_ref_matches(candidate: dict[str, Any], candidate_event: dict[str, Any], ref_id: str | None) -> bool:
    if not ref_id:
        return False
    return ref_id in {
        candidate.get("id"),
        candidate.get("merged_task_id"),
        candidate.get("target_task_id"),
        candidate_event.get("task_ref_id"),
    }


def _candidate_target_task_id(event: TaskEvent, tasks: dict[str, dict[str, Any]]) -> str | None:
    if event.task_ref_id and event.task_ref_id in tasks:
        return event.task_ref_id

    normalized_title = _normalize_title(event.task_title)
    if not normalized_title:
        return None
    for task_id, task in tasks.items():
        if _normalize_title(task.get("title", "")) == normalized_title:
            return task_id
    return None


def _set_candidate_track_state(candidate: dict[str, Any], track_state: str) -> None:
    candidate["trackState"] = track_state
    candidate["track_state"] = track_state


def _infer_candidate_track_state(candidate: dict[str, Any]) -> str:
    if candidate.get("status") == "merged":
        return "merged_into_task"
    if candidate.get("status") == "pending":
        if candidate.get("reopened_at"):
            return "reopened_task_change"
        if candidate.get("target_task_id") or candidate.get("merged_task_id"):
            return "pending_task_change"
        return "pending_new_intent"
    return str(candidate.get("status") or "unknown")


def _candidate_history_entry(
    message: ChatMessage,
    event: TaskEvent,
    state_delta: StateDelta,
    meta: dict[str, Any],
    reason: str,
) -> dict[str, Any]:
    return {
        "at": _now_iso(),
        "message_id": message.id,
        "event": event.model_dump(),
        "state_delta": state_delta.model_dump(),
        "reason": reason,
        "source": meta.get("provider", "unknown"),
        "model": meta.get("model"),
    }


def _merge_candidate_event(existing_event: dict[str, Any], event: TaskEvent) -> dict[str, Any]:
    incoming = event.model_dump()
    merged = dict(existing_event)

    if incoming.get("event_type") == "create" or not merged.get("event_type"):
        merged["event_type"] = incoming.get("event_type")
    elif merged.get("event_type") != "create":
        merged["event_type"] = incoming.get("event_type") or merged.get("event_type")

    for field_name in ["task_title", "task_ref_id", "owner", "deadline"]:
        if incoming.get(field_name):
            merged[field_name] = incoming[field_name]
        else:
            merged.setdefault(field_name, None)

    for field_name in ["participants", "constraints", "dependencies", "risks", "evidence_message_ids"]:
        merged[field_name] = _unique([
            *_list_value(merged.get(field_name)),
            *_list_value(incoming.get(field_name)),
        ])

    merged["confidence"] = max(float(merged.get("confidence") or 0), float(incoming.get("confidence") or 0))
    return merged


def _titles_look_related(left: str, right: str) -> bool:
    if not left or not right:
        return False
    if left in right or right in left:
        return True

    left_tokens = _title_tokens(left)
    right_tokens = _title_tokens(right)
    if not left_tokens or not right_tokens:
        return False
    overlap = left_tokens & right_tokens
    return len(overlap) >= 2 and len(overlap) / max(len(left_tokens), len(right_tokens)) >= 0.4


def _title_tokens(title: str) -> set[str]:
    title = _normalize_title(title)
    ascii_tokens = set(re.findall(r"[a-z0-9]+", title))
    chinese_tokens: set[str] = set()
    for chunk in re.findall(r"[\u4e00-\u9fff]{2,}", title):
        chinese_tokens.add(chunk)
        chinese_tokens.update(chunk[index:index + 2] for index in range(len(chunk) - 1))
    return ascii_tokens | chinese_tokens


def _resolve_task_id(event: TaskEvent, tasks: dict[str, dict[str, Any]]) -> str:
    if event.task_ref_id and event.task_ref_id in tasks:
        return event.task_ref_id

    normalized_title = _normalize_title(event.task_title)
    for task in tasks.values():
        if _normalize_title(task["title"]) == normalized_title:
            return task["id"]

    return event.task_ref_id or f"task_{_slugify(event.task_title)[:32] or int(time.time())}"


def _new_task_record(task_id: str, title: str) -> dict[str, Any]:
    return {
        "id": task_id,
        "title": title or "未命名任务",
        "description": "",
        "is_runnable": False,
        "status": "active",
        "owner": None,
        "participants": [],
        "deadline": None,
        "priority": "normal",
        "constraints": [],
        "dependencies": [],
        "risks": [],
        "evidence_message_ids": [],
        "confidence": 0,
        "created_at": _now_iso(),
        "updated_at": _now_iso(),
        "history": [],
    }


def _apply_event_to_task(
    task: dict[str, Any],
    event: TaskEvent,
    state_delta: StateDelta,
    message: ChatMessage,
    meta: dict[str, Any],
) -> dict[str, Any]:
    next_task = {
        **task,
        "title": event.task_title or task["title"],
        "updated_at": _now_iso(),
        "confidence": max(task.get("confidence", 0), event.confidence or 0),
        "owner": event.owner or task.get("owner"),
        "participants": _unique([*task.get("participants", []), *event.participants]),
        "deadline": event.deadline or task.get("deadline"),
        "constraints": _unique([*task.get("constraints", []), *event.constraints]),
        "dependencies": _unique([*task.get("dependencies", []), *event.dependencies]),
        "risks": _unique([*task.get("risks", []), *event.risks]),
        "evidence_message_ids": _unique([
            *task.get("evidence_message_ids", []),
            *event.evidence_message_ids,
        ]),
        "history": [
            *task.get("history", []),
            {
                "at": _now_iso(),
                "message_id": message.id,
                "event_type": event.event_type,
                "state_delta": state_delta.model_dump(),
                "confidence": event.confidence,
                "source": meta.get("provider", "unknown"),
                "model": meta.get("model"),
            },
        ],
    }
    next_task["description"] = _build_task_description(next_task)

    if event.event_type == "block":
        next_task["status"] = "blocked"
    elif event.event_type == "unblock":
        next_task["status"] = "active"
    elif event.event_type == "cancel":
        next_task["status"] = "cancelled"
    elif event.event_type == "priority_change":
        next_task["priority"] = "high"

    next_task["is_runnable"] = bool(
        next_task.get("owner")
        and next_task.get("deadline")
        and (
            next_task.get("constraints")
            or next_task.get("dependencies")
            or next_task.get("evidence_message_ids")
        )
        and next_task.get("status") == "active"
    )

    return next_task


def _build_task_description(task: dict[str, Any]) -> str:
    parts = [str(task.get("title") or "未命名任务")]
    if task.get("owner"):
        parts.append(f"负责人：{task['owner']}")
    if task.get("deadline"):
        parts.append(f"截止时间：{task['deadline']}")
    if task.get("constraints"):
        parts.append(f"要求：{'；'.join(task['constraints'])}")
    if task.get("dependencies"):
        parts.append(f"依赖：{'；'.join(task['dependencies'])}")
    if task.get("risks"):
        parts.append(f"风险：{'；'.join(task['risks'])}")
    return "。".join(parts)


def _extract_task_title(text: str | None) -> str:
    if not text:
        return "未命名 Agent 任务"
    first_line = str(text).splitlines()[0].strip()
    for prefix in ["任务卡：", "任务：", "标题："]:
        if first_line.startswith(prefix):
            return first_line.removeprefix(prefix).strip() or "未命名 Agent 任务"
    return first_line[:80] or "未命名 Agent 任务"


def _extract_target_agent(text: str | None) -> str | None:
    if not text:
        return None
    for label in ["执行者：", "执行 Agent：", "目标 Agent：", "target_agent:"]:
        for line in str(text).splitlines():
            if line.strip().startswith(label):
                return line.strip().removeprefix(label).strip() or None
    match = re.search(r"([A-Za-z][A-Za-z0-9_-]*Agent)", str(text))
    if match:
        return match.group(1)
    return None


def _extract_deadline(text: str | None) -> str | None:
    if not text:
        return None
    for label in ["截止时间：", "截止：", "deadline:"]:
        for line in str(text).splitlines():
            if line.strip().startswith(label):
                return line.strip().removeprefix(label).strip() or None
    return None


def _extract_evidence_ids(text: str | None) -> list[str]:
    if not text:
        return []

    evidence: list[str] = []
    for match in re.finditer(r"\b([A-Za-z][A-Za-z0-9_-]*?)(\d{3,})(?:\s*[~～-]\s*(\d{3,}))?", str(text)):
        prefix, start_text, end_text = match.groups()
        if end_text:
            start = int(start_text)
            end = int(end_text)
            if start <= end and end - start <= 50:
                width = max(len(start_text), len(end_text))
                evidence.extend(f"{prefix}{index:0{width}d}" for index in range(start, end + 1))
                continue
        evidence.append(f"{prefix}{start_text}")
    return evidence


def _normalize_title(title: str) -> str:
    return str(title or "").strip().lower()


def _slugify(value: str) -> str:
    value = str(value or "").strip().lower()
    value = re.sub(r"[^\w\u4e00-\u9fff]+", "_", value)
    return value.strip("_")


def _unique(values: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        normalized = str(value).strip()
        if normalized and normalized not in seen:
            result.append(normalized)
            seen.add(normalized)
    return result


def _now_iso() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _new_id(prefix: str) -> str:
    return f"{prefix}_{int(time.time() * 1000)}_{uuid.uuid4().hex[:6]}"
