from __future__ import annotations

import re
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from difflib import SequenceMatcher
from typing import Any

from .schema import (
    ChatMessage,
    CollaborationIntent,
    GmAgentDecision,
    IntentResult,
    StateDelta,
    TaskEvent,
    empty_intent_result,
    split_gm_action,
)


COMMIT_CONFIDENCE = 0.8
CANDIDATE_CONFIDENCE = 0.5
MAX_MESSAGES = 200
MAX_DECISIONS = 80
MAX_CANDIDATES = 80
MAX_LLM_CALLS = 80
MAX_AGENT_TASKS = 50

SENSITIVE_FIELDS = {"owner", "deadline", "scope", "approval", "status"}
SENSITIVE_EVENTS = {"cancel", "assign", "deadline_change", "approval_required", "split", "merge"}
MATCH_SCORE_THRESHOLD = 35
FORMATION_SCORE_THRESHOLD = 75
FORMATION_CONFIDENCE_THRESHOLD = 0.7
FORMATION_POLICIES = {"manual", "assisted", "auto_authorized"}


@dataclass
class TaskStateStore:
    messages: list[dict[str, Any]] = field(default_factory=list)
    tasks: dict[str, dict[str, Any]] = field(default_factory=dict)
    candidates: list[dict[str, Any]] = field(default_factory=list)
    decisions: list[dict[str, Any]] = field(default_factory=list)
    llm_calls: list[dict[str, Any]] = field(default_factory=list)
    agent_tasks: list[dict[str, Any]] = field(default_factory=list)
    group_members: list[dict[str, Any]] = field(default_factory=list)
    formation_policy: str = "assisted"
    metrics: dict[str, int] = field(default_factory=lambda: {
        "totalMessages": 0,
        "analyzedMessages": 0,
        "skippedMessages": 0,
        "committedEvents": 0,
        "candidateEvents": 0,
        "ignoredEvents": 0,
        "autoPromotedTasks": 0,
        "manualPromotedTasks": 0,
    })

    def __post_init__(self) -> None:
        if self.formation_policy not in FORMATION_POLICIES:
            self.formation_policy = "assisted"

    def set_formation_context(
        self,
        *,
        group_members: list[dict[str, Any]] | None = None,
        formation_policy: str | None = None,
    ) -> None:
        if group_members is not None:
            self.group_members = [dict(member) for member in group_members if isinstance(member, dict)]
        if formation_policy in FORMATION_POLICIES:
            self.formation_policy = str(formation_policy)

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
            "autoPromotedTasks": 0,
            "manualPromotedTasks": 0,
        }

    def add_message(self, message: ChatMessage) -> None:
        self.metrics["totalMessages"] += 1
        self.messages.append(message.model_dump(by_alias=True))
        if len(self.messages) > MAX_MESSAGES:
            del self.messages[: len(self.messages) - MAX_MESSAGES]

    def get_recent_messages(self, limit: int = 20) -> list[dict[str, Any]]:
        return self.messages[-limit:]

    def get_unresolved_candidates(
        self,
        limit: int = 5,
        *,
        include_recent_ignored: bool = False,
    ) -> list[dict[str, Any]]:
        candidates = []
        for candidate in self.candidates:
            status = candidate.get("status")
            if status != "pending" and not (include_recent_ignored and status == "ignored"):
                continue
            description = _event_record_description(candidate["event"])
            compact_candidate = {
                "id": candidate["id"],
                "status": status,
                "group_id": candidate.get("group_id"),
                "message_id": candidate.get("message_id"),
                "track_state": candidate.get("track_state") or candidate.get("trackState"),
                "revision": candidate.get("revision", 1),
                "origin_event_type": candidate.get("origin_event_type") or candidate["event"].get("event_type"),
                "last_event_type": candidate.get("last_event_type") or candidate["event"].get("event_type"),
                "target_task_id": candidate.get("target_task_id"),
                "task_description": _compact_task_description(description),
                "event_type": candidate.get("last_event_type") or candidate["event"]["event_type"],
                "operation": candidate["event"].get("operation"),
                "link_type": candidate["event"].get("link_type"),
                "link_id": candidate["event"].get("link_id"),
                "proposed_fields": candidate["proposedFields"],
                "confidence": candidate["event"]["confidence"],
                "reason_codes": candidate.get("reason_codes", []),
                "evidence_message_ids": candidate["event"]["evidence_message_ids"],
                "formation_signal": candidate.get("formation_signal", "none"),
                "formation_score": candidate.get("formation_score", 0),
                "formation_missing_fields": candidate.get("formation_missing_fields", []),
                "formation_summary": candidate.get("formation_summary", ""),
                "promotion_status": candidate.get("promotion_status", "collecting"),
                "promotion_blockers": candidate.get("promotion_blockers", []),
                "authority_verified": candidate.get("authority_verified", False),
                "readiness_score": candidate.get("readiness_score", 0),
                "missing_fields": candidate.get("missing_fields", []),
                "readiness_summary": candidate.get("readiness_summary", ""),
                "is_runnable": candidate.get("is_runnable", False),
                "spec_readiness_score": candidate.get("spec_readiness_score", candidate.get("readiness_score", 0)),
                "suggestion_ready": candidate.get("suggestion_ready", False),
                "dispatch_ready": candidate.get("dispatch_ready", False),
                "authorization_status": candidate.get("authorization_status", "unconfirmed"),
                "has_unresolved_conflicts": candidate.get("has_unresolved_conflicts", False),
                "conflicts": candidate.get("conflicts", []),
                "last_match_score": candidate.get("last_match_score", 0),
                "last_match_reasons": candidate.get("last_match_reasons", []),
                "updated_at": candidate.get("updated_at"),
            }
            if status == "pending":
                compact_candidate["field_mutations"] = [
                    _compact_field_mutation(item)
                    for item in candidate["event"].get("field_mutations", [])[-12:]
                    if isinstance(item, dict)
                ]
            else:
                compact_candidate["field_mutations"] = []
                compact_candidate["proposed_fields"] = []
                compact_candidate["reason_codes"] = _unique([
                    code
                    for code in candidate.get("reason_codes", [])
                    if code in {"explicit_cancellation", "authorized_decision", "existing_candidate_match"}
                ])
            candidates.append(compact_candidate)
        return candidates[-limit:]

    def build_state_summary(self) -> dict[str, Any]:
        return {
            "tasks": [
                {
                    "id": task["id"],
                    "title": task["title"],
                    "objective": task.get("objective"),
                    "deliverable": task.get("deliverable"),
                    "status": task["status"],
                    "owner": task["owner"],
                    "participants": task["participants"],
                    "deadline": task["deadline"],
                    "priority": task["priority"],
                    "scope": task.get("scope", []),
                    "inputs": task.get("inputs", []),
                    "execution_steps": task.get("execution_steps", []),
                    "acceptance_criteria": task.get("acceptance_criteria", []),
                    "risks": task["risks"],
                    "dependencies": task["dependencies"],
                    "constraints": task.get("constraints", []),
                    "field_items": [
                        _compact_task_fact(item)
                        for item in task.get("field_items", [])[-12:]
                        if isinstance(item, dict)
                    ],
                    "has_unresolved_conflicts": task.get("has_unresolved_conflicts", False),
                    "conflicts": task.get("conflicts", []),
                    "confidence": task["confidence"],
                    "readiness_score": task.get("readiness_score", 0),
                    "spec_readiness_score": task.get("spec_readiness_score", task.get("readiness_score", 0)),
                    "suggestion_ready": task.get("suggestion_ready", task.get("is_runnable", False)),
                    "dispatch_ready": task.get("dispatch_ready", task.get("is_runnable", False)),
                    "authorization_status": task.get("authorization_status", "verified"),
                    "missing_fields": task.get("missing_fields", []),
                    "readiness_summary": task.get("readiness_summary", ""),
                    "is_runnable": task.get("is_runnable", False),
                    "last_event": task["history"][-1]["event_type"] if task["history"] else None,
                }
                for task in self.tasks.values()
            ],
        }

    def preview_event_projection(
        self,
        message: ChatMessage,
        event: TaskEvent,
    ) -> dict[str, Any]:
        """Project one event with the same fact and readiness rules used by merging."""
        effective_event = event
        source_track_id: str | None = None
        source_revision: int | None = None
        source_status: str | None = None
        base_task: dict[str, Any]

        if event.link_type == "candidate" and event.link_id:
            candidate = next(
                (item for item in self.candidates if item.get("id") == event.link_id),
                None,
            )
            if candidate and isinstance(candidate.get("event"), dict):
                effective_event = TaskEvent.model_validate(
                    _merge_candidate_event(candidate["event"], event)
                )
                source_track_id = str(candidate.get("id"))
                source_revision = int(candidate.get("revision") or 1)
                source_status = str(candidate.get("status") or "pending")
            base_task = _new_task_record("task_preview", effective_event.task_title)
        elif event.link_type == "task" and event.link_id and event.link_id in self.tasks:
            base_task = dict(self.tasks[event.link_id])
            source_status = str(base_task.get("status") or "active")
        else:
            base_task = _new_task_record("task_preview", effective_event.task_title)

        projection = _apply_event_to_task(
            base_task,
            effective_event,
            _event_state_delta(effective_event),
            message,
            {"provider": "projection", "model": "deterministic"},
        )
        if source_status == "ignored":
            projection["status"] = "cancelled"
            projection["is_runnable"] = False
        projection["source_track_id"] = source_track_id
        projection["source_track_revision"] = source_revision
        projection["source_status"] = source_status
        projection["spec_readiness_score"] = projection.get("readiness_score", 0)
        projection["suggestion_ready"] = bool(projection.get("is_runnable"))
        projection["dispatch_ready"] = bool(
            projection.get("is_runnable") and event.link_type == "task"
        )
        return projection

    def record_skipped(self, message: ChatMessage, prefilter: Any) -> dict[str, Any]:
        self.metrics["skippedMessages"] += 1
        decision = {
            "id": _new_id("decision"),
            "at": _now_iso(),
            "message_id": message.id,
            "action": "silence",
            "external_action": "none",
            "internal_policy": "ignore",
            "state_effect": "none",
            "should_speak": False,
            "target_scope": "agent_only",
            "reason": f"prefilter skipped: {prefilter.reason}",
            "reason_codes": ["prefilter_only"],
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
            merge_actions.append(self._merge_event(
                message,
                event,
                _event_state_delta(event),
                meta,
                normalized.gm_agent_decision,
            ))

        if not normalized.task_events:
            self.metrics["ignoredEvents"] += 1

        self._enforce_post_merge_conflict_action(normalized, merge_actions, meta)
        agent_task = self._record_agent_task_if_ready(message, normalized, meta, merge_actions)
        decision = self._record_gm_decision(message, normalized, meta, merge_actions)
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

    def _enforce_post_merge_conflict_action(
        self,
        intent_result: IntentResult,
        merge_actions: list[dict[str, Any]],
        meta: dict[str, Any],
    ) -> None:
        """Escalate conflicts discovered only after candidate/task facts are merged."""
        decision = intent_result.gm_agent_decision
        if decision.external_action != "none":
            return

        candidate_ids = {
            str(action.get("candidate_id"))
            for action in merge_actions
            if action.get("candidate_id")
        }
        task_ids = {
            str(action.get("task_id"))
            for action in merge_actions
            if action.get("task_id")
        }
        records = [
            candidate for candidate in self.candidates
            if str(candidate.get("id")) in candidate_ids
        ] + [
            task for task_id, task in self.tasks.items()
            if str(task_id) in task_ids
        ]
        conflicted = next(
            (record for record in records if record.get("has_unresolved_conflicts")),
            None,
        )
        if not conflicted:
            return

        conflict_values = _unique([
            str(value)
            for conflict in conflicted.get("conflicts") or []
            for value in conflict.get("values") or []
            if value
        ])
        title = str(
            conflicted.get("title")
            or (conflicted.get("event") or {}).get("task_description", {}).get("title")
            or "当前任务"
        )
        values_text = "、".join(conflict_values[:4])
        suffix = f"（当前候选：{values_text}）" if values_text else ""
        decision.action = "ask_clarification"
        decision.external_action, decision.internal_policy = split_gm_action(decision.action)
        decision.target_scope = "group"
        decision.message_draft = (
            f"{title}仍有互斥信息未决{suffix}。请有决策权的负责人明确最终值后再更新任务。"
        )
        decision.reason = "状态合并后检测到同一语义字段存在多个有效值，需要澄清最终共识。"
        decision.reason_codes = _unique([
            *decision.reason_codes,
            "competing_values",
            "requires_human_confirmation",
            "collaboration_value",
        ])
        decision.confidence = max(decision.confidence, 0.92)
        intent_result.collaboration_intents = [CollaborationIntent(
            intent_type="ask_clarification",
            target_scope="group",
            reason=decision.reason,
            reason_codes=[
                "competing_values",
                "requires_human_confirmation",
                "collaboration_value",
            ],
            urgency="medium",
            confidence=0.92,
        )]
        intent_result.should_gm_agent_speak = True
        meta["decision_override"] = "post_merge_conflict_clarification"

    def confirm_candidate(
        self,
        candidate_id: str,
        *,
        actor: str = "human",
        reason: str | None = None,
    ) -> dict[str, Any]:
        candidate = self._get_candidate(candidate_id)
        if candidate.get("status") != "pending":
            raise ValueError("candidate_not_pending")

        message = self._candidate_message(candidate, actor)
        meta = {
            "provider": "human",
            "model": "manual-confirm",
            "actor": actor,
            "promotion_mode": "manual",
        }
        task, task_changes, task_created = self._commit_candidate_record(
            candidate,
            message,
            meta=meta,
            reason=reason or "human confirmed intent track",
            promotion_mode="manual",
        )
        resolved_candidate_ids = [candidate_id]

        candidate["confirmed_by"] = actor
        candidate["confirmed_at"] = _now_iso()
        if reason:
            candidate["confirmation_reason"] = reason

        self.metrics["committedEvents"] += 1
        self.metrics["manualPromotedTasks"] += 1
        decision = self._record_manual_candidate_decision(
            message=message,
            actor=actor,
            action="confirm_candidate",
            reason=reason or "human confirmed intent track",
            state_effect="commit_task",
            task_id=task["id"],
            candidate_id=candidate_id,
            task_changes=task_changes,
            task_created=task_created,
            task_modified=bool(task_changes),
        )
        return {
            "candidate": candidate,
            "task": task,
            "task_changes": task_changes,
            "task_created": task_created,
            "resolved_candidate_ids": resolved_candidate_ids,
            "decision": decision,
        }

    def _commit_candidate_record(
        self,
        candidate: dict[str, Any],
        message: ChatMessage,
        *,
        meta: dict[str, Any],
        reason: str,
        promotion_mode: str,
    ) -> tuple[dict[str, Any], list[dict[str, Any]], bool]:
        event = TaskEvent.model_validate(candidate.get("event", {}))
        if candidate.get("target_task_id"):
            event.link_type = "task"
            event.link_id = candidate["target_task_id"]
        else:
            event.link_type = "new_intent"
            event.link_id = None
        event.operation = "commit_update"
        event.formation_signal = "task_confirmed"
        state_delta = _candidate_commit_state_delta(candidate, reason)
        task, task_changes, task_created = self._commit_event(message, event, state_delta, meta)

        candidate["status"] = "merged"
        candidate["merged_task_id"] = task["id"]
        candidate["target_task_id"] = task["id"]
        candidate["merged_at"] = _now_iso()
        candidate["merged_message_id"] = message.id
        candidate["updated_at"] = _now_iso()
        candidate["promotion_status"] = "promoted"
        candidate["promotion_blockers"] = []
        candidate["formation_signal"] = "task_confirmed"
        candidate.setdefault("event", {})["formation_signal"] = "task_confirmed"
        candidate["authority_verified"] = True
        candidate["suggestion_ready"] = False
        candidate["dispatch_ready"] = False
        candidate["authorization_status"] = "verified"
        candidate["is_runnable"] = False
        candidate["promotion_mode"] = promotion_mode
        candidate["promotion_reason"] = reason
        candidate["promoted_by"] = meta.get("authority_actor") or meta.get("actor") or message.author
        candidate["promoted_at"] = _now_iso()
        _set_candidate_track_state(candidate, "merged_into_task")
        return task, task_changes, task_created

    def reject_candidate(
        self,
        candidate_id: str,
        *,
        actor: str = "human",
        reason: str | None = None,
    ) -> dict[str, Any]:
        candidate = self._get_candidate(candidate_id)
        if candidate.get("status") != "pending":
            raise ValueError("candidate_not_pending")

        message = self._candidate_message(candidate, actor)
        candidate["status"] = "ignored"
        candidate["rejected_by"] = actor
        candidate["rejected_at"] = _now_iso()
        candidate["updated_at"] = _now_iso()
        candidate["reject_reason"] = reason or "human rejected intent track"
        candidate["promotion_status"] = "rejected"
        candidate["promotion_blockers"] = ["task_rejected"]
        candidate["suggestion_ready"] = False
        candidate["dispatch_ready"] = False
        candidate["authorization_status"] = "rejected"
        candidate["is_runnable"] = False
        candidate["last_event_type"] = "cancel"
        _set_candidate_track_state(candidate, "ignored")

        self.metrics["ignoredEvents"] += 1
        decision = self._record_manual_candidate_decision(
            message=message,
            actor=actor,
            action="reject_candidate",
            reason=reason or "human rejected intent track",
            state_effect="ignore",
            task_id=None,
            candidate_id=candidate_id,
            task_changes=[],
            task_created=False,
            task_modified=False,
        )
        return {
            "candidate": candidate,
            "decision": decision,
        }

    def _get_candidate(self, candidate_id: str) -> dict[str, Any]:
        for candidate in self.candidates:
            if candidate.get("id") == candidate_id:
                return candidate
        raise KeyError("candidate_not_found")

    def _candidate_message(self, candidate: dict[str, Any], actor: str) -> ChatMessage:
        message_id = candidate.get("message_id")
        for item in reversed(self.messages):
            if item.get("id") == message_id:
                return ChatMessage.model_validate(item)
        return ChatMessage(
            id=message_id or f"manual_{candidate.get('id')}",
            groupId=candidate.get("group_id") or "manual",
            author=actor or "human",
            text=f"Manual action on intent track {candidate.get('id')}",
            timestamp=_now_iso(),
        )

    def _record_manual_candidate_decision(
        self,
        *,
        message: ChatMessage,
        actor: str,
        action: str,
        reason: str,
        state_effect: str,
        task_id: str | None,
        candidate_id: str,
        task_changes: list[dict[str, Any]],
        task_created: bool,
        task_modified: bool,
    ) -> dict[str, Any]:
        decision = {
            "id": _new_id("decision"),
            "at": _now_iso(),
            "message_id": message.id,
            "action": action,
            "external_action": "none",
            "internal_policy": "commit" if state_effect == "commit_task" else "ignore",
            "state_effect": state_effect,
            "should_speak": False,
            "target_scope": "agent_only",
            "message_draft": None,
            "reason": reason,
            "reason_codes": ["authorized_decision"],
            "confidence": 1,
            "source": "human",
            "model": None,
            "actor": actor,
            "used_mock": False,
            "usedMock": False,
            "merge_modes": ["manual"],
            "task_modified": task_modified,
            "task_effect_type": "committed" if state_effect == "commit_task" else "ignored",
            "task_change_summary": (
                f"人工确认意图轨迹并写入正式任务：{task_id}。"
                if state_effect == "commit_task"
                else "人工拒绝意图轨迹，未写入正式任务。"
            ),
            "task_changes": [
                {
                    "mode": "manual",
                    "task_modified": task_modified,
                    "task_created": task_created,
                    "candidate_updated": False,
                    "task_id": task_id,
                    "candidate_id": candidate_id,
                    "task_changes": task_changes,
                    "changes": task_changes,
                    "reason": reason,
                }
            ],
        }
        self._push_decision(decision)
        return decision

    def _merge_event(
        self,
        message: ChatMessage,
        event: TaskEvent,
        state_delta: StateDelta,
        meta: dict[str, Any],
        decision: GmAgentDecision,
    ) -> dict[str, Any]:
        if event.link_type in {"candidate", "task"} and not event.link_id:
            self.metrics["ignoredEvents"] += 1
            return {
                "mode": "ignored",
                "task_modified": False,
                "task_created": False,
                "reason": f"{event.link_type} link requires link_id",
                "reason_codes": ["insufficient_evidence"],
                "event": event.model_dump(),
                "task_changes": [],
            }
        if event.link_type == "candidate" and not any(
            candidate.get("id") == event.link_id
            for candidate in self.candidates
            if candidate.get("status") in {"pending", "merged", "ignored"}
        ):
            self.metrics["ignoredEvents"] += 1
            return {
                "mode": "ignored",
                "task_modified": False,
                "task_created": False,
                "reason": "candidate link_id does not exist",
                "reason_codes": ["insufficient_evidence"],
                "event": event.model_dump(),
                "task_changes": [],
            }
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
            and event.operation == "commit_update"
            and event.link_type == "task"
            and bool(event.link_id)
            and event.link_id in self.tasks
            and not _requires_confirmation(event, state_delta, sensitive)
        )

        if not can_commit:
            candidate, candidate_updated, candidate_changes = self._add_candidate(
                message,
                event,
                state_delta,
                meta,
                sensitive,
            )
            lifecycle_transition = _apply_candidate_lifecycle(
                candidate,
                message,
                event,
                self.group_members,
            )
            promotion = self._assess_candidate_promotion(
                candidate,
                message,
                event,
                decision,
                candidate_updated=candidate_updated,
            )
            candidate.update(promotion["candidate_fields"])
            _set_candidate_track_state(candidate, _infer_candidate_track_state(candidate))

            if promotion["should_auto_promote"] and candidate.get("status") == "pending":
                promotion_reason = str(promotion["candidate_fields"].get("formation_summary") or "")
                promotion_meta = {
                    **meta,
                    "provider": "gm_policy",
                    "model": meta.get("model"),
                    "promotion_mode": "automatic",
                    "authority_actor": message.author,
                }
                task, task_changes, task_created = self._commit_candidate_record(
                    candidate,
                    message,
                    meta=promotion_meta,
                    reason=promotion_reason or "authorized task formation policy",
                    promotion_mode="automatic",
                )
                self._refresh_agent_tasks_for_candidate(candidate, message)
                self.metrics["committedEvents"] += 1
                self.metrics["autoPromotedTasks"] += 1
                return {
                    "mode": "committed",
                    "task_id": task["id"],
                    "task_title": task["title"],
                    "task_modified": bool(task_changes),
                    "task_created": task_created,
                    "task_changes": task_changes,
                    "candidate_id": candidate["id"],
                    "candidate_track_state": "merged_into_task",
                    "resolved_candidate_ids": [candidate["id"]],
                    "promotion_mode": "automatic",
                    "promotion_trigger": candidate.get("promotion_trigger"),
                    "formation_score": candidate.get("formation_score", 0),
                    "readiness_score": candidate.get("readiness_score", 0),
                    "authority_verified": candidate.get("authority_verified", False),
                    "promotion_blockers": [],
                    "reason": promotion_reason or "authorized candidate automatically promoted",
                    "event": event.model_dump(),
                }

            self._refresh_agent_tasks_for_candidate(candidate, message)
            self.metrics["candidateEvents"] += 1
            return {
                "mode": "candidate",
                "task_modified": False,
                "task_created": False,
                "candidate_updated": candidate_updated,
                "reason": candidate["reason"],
                "candidate_id": candidate["id"],
                "candidate_track_state": candidate.get("track_state") or candidate.get("trackState"),
                "candidate_lifecycle_transition": lifecycle_transition,
                "target_task_id": candidate.get("target_task_id"),
                "match_score": candidate.get("last_match_score", 0),
                "match_reasons": candidate.get("last_match_reasons", []),
                "formation_signal": candidate.get("formation_signal", "none"),
                "formation_score": candidate.get("formation_score", 0),
                "readiness_score": candidate.get("readiness_score", 0),
                "promotion_status": candidate.get("promotion_status", "collecting"),
                "promotion_blockers": candidate.get("promotion_blockers", []),
                "authority_verified": candidate.get("authority_verified", False),
                "event": event.model_dump(),
                "task_changes": candidate_changes,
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

    def _assess_candidate_promotion(
        self,
        candidate: dict[str, Any],
        message: ChatMessage,
        event: TaskEvent,
        decision: GmAgentDecision,
        *,
        candidate_updated: bool,
    ) -> dict[str, Any]:
        candidate_event = TaskEvent.model_validate(candidate.get("event", {}))
        signal = _resolve_formation_signal(event, message)
        if signal != "none":
            candidate_event.formation_signal = signal
            candidate.setdefault("event", {})["formation_signal"] = signal
        preview = _apply_event_to_task(
            _new_task_record("task_preview", candidate_event.task_title),
            candidate_event,
            _event_state_delta(candidate_event),
            message,
            {"provider": "formation-policy", "model": "deterministic"},
        )
        formation = _score_task_formation(preview, candidate_event)
        readiness = _score_task_readiness(preview)
        authority_verified = _author_can_form_task(
            message,
            candidate_event,
            event,
            self.group_members,
        )
        exact_link = (
            (not candidate_updated and event.link_type == "new_intent")
            or (event.link_type == "candidate" and event.link_id == candidate.get("id"))
        )
        blockers: list[str] = []
        if candidate.get("target_task_id"):
            blockers.append("existing_task_change")
        if signal != "task_confirmed":
            blockers.append("missing_task_confirmation")
        if event.formation_signal == "task_confirmed" and not _has_explicit_task_formation_evidence(event, message):
            blockers.append("formation_not_explicit")
        if not authority_verified:
            blockers.append("authority_not_verified")
        if not exact_link:
            blockers.append("non_exact_track_link")
        if formation["score"] < FORMATION_SCORE_THRESHOLD:
            blockers.append("formation_score_below_threshold")
        if candidate_event.confidence < FORMATION_CONFIDENCE_THRESHOLD:
            blockers.append("confidence_below_threshold")
        if preview.get("has_unresolved_conflicts"):
            blockers.append("unresolved_conflicts")
        if "proposal_only" in event.reason_codes:
            blockers.append("proposal_only")
        if signal == "task_rejected" or event.event_type == "cancel":
            blockers.append("task_rejected")

        blockers = _unique(blockers)
        policy_allows = self.formation_policy == "auto_authorized"
        suggestion_overrideable_blockers = {
            "missing_task_confirmation",
            "formation_not_explicit",
            "proposal_only",
        }
        suggestion_auto_formation = bool(
            policy_allows
            and decision.action == "suggest_agent_task"
            and decision.confidence >= FORMATION_CONFIDENCE_THRESHOLD
            and authority_verified
            and readiness["is_runnable"]
            and set(blockers).issubset(suggestion_overrideable_blockers)
            and {"consensus_reached", "agent_task_runnable"}.issubset(
                set(decision.reason_codes)
            )
            and _has_task_convergence_evidence(message)
        )
        if suggestion_auto_formation:
            blockers = []
        should_auto_promote = policy_allows and not blockers
        promotion_trigger = (
            "agent_suggestion"
            if suggestion_auto_formation
            else "explicit_task_confirmation"
            if should_auto_promote
            else None
        )
        if formation["score"] >= FORMATION_SCORE_THRESHOLD:
            promotion_status = "ready_to_promote" if not blockers else "awaiting_confirmation"
        else:
            promotion_status = "collecting"
        if should_auto_promote:
            promotion_status = "auto_promoting"

        terminal_rejected = candidate.get("status") == "ignored" or signal == "task_rejected"
        if terminal_rejected:
            should_auto_promote = False
            promotion_status = "rejected"
            blockers = _unique([*blockers, "task_rejected"])

        summary = _formation_summary(
            formation["score"],
            formation["missing_fields"],
            blockers,
            authority_verified,
            self.formation_policy,
        )
        if suggestion_auto_formation:
            summary = (
                f"任务形成度 {formation['score']}/100，可执行性 {readiness['score']}/100，"
                "权限与共识均已验证；建立正式任务，Agent 派发仍等待人类确认。"
            )
        if terminal_rejected:
            summary = "该意图轨迹已经被明确取消或拒绝，不再参与任务形成与 Agent 执行判断。"
        suggestion_ready = bool(
            readiness["is_runnable"]
            and not preview.get("has_unresolved_conflicts")
            and not terminal_rejected
        )
        return {
            "should_auto_promote": should_auto_promote,
            "candidate_fields": {
                "formation_signal": signal,
                "formation_score": formation["score"],
                "formation_missing_fields": formation["missing_fields"],
                "formation_summary": summary,
                "promotion_status": promotion_status,
                "promotion_blockers": blockers,
                "promotion_trigger": promotion_trigger,
                "authority_verified": authority_verified,
                "formation_policy": self.formation_policy,
                "readiness_score": readiness["score"],
                "spec_readiness_score": readiness["score"],
                "missing_fields": readiness["missing_fields"],
                "readiness_summary": (
                    "该轨迹已关闭，不可建议或派发执行。"
                    if terminal_rejected else readiness["summary"]
                ),
                "is_runnable": suggestion_ready,
                "suggestion_ready": suggestion_ready,
                "dispatch_ready": False,
                "authorization_status": (
                    "rejected" if terminal_rejected
                    else "verified" if authority_verified
                    else "unconfirmed"
                ),
                "has_unresolved_conflicts": preview.get("has_unresolved_conflicts", False),
                "conflicts": preview.get("conflicts", []),
            },
        }

    def _add_candidate(
        self,
        message: ChatMessage,
        event: TaskEvent,
        state_delta: StateDelta,
        meta: dict[str, Any],
        sensitive: bool,
    ) -> tuple[dict[str, Any], bool, list[dict[str, Any]]]:
        _assign_candidate_participants(event, message)
        _assign_candidate_fact_ids(event, message)
        reason = _candidate_reason(event, state_delta, sensitive)
        match = self._find_matching_candidate_match(message, event, allow_merged_ref_match=True)
        existing = match["candidate"] if match else None
        if existing:
            before_event = dict(existing.get("event", {}))
            now = _now_iso()
            if existing.get("status") == "merged":
                existing["status"] = "pending"
                existing["reopened_at"] = now
                existing["reopened_message_id"] = message.id
                if existing.get("merged_task_id"):
                    existing["target_task_id"] = existing["merged_task_id"]
            elif (
                existing.get("status") == "ignored"
                and event.event_type != "cancel"
                and "authorized_decision" in event.reason_codes
            ):
                existing["status"] = "pending"
                existing["reopened_at"] = now
                existing["reopened_message_id"] = message.id
            elif not existing.get("target_task_id"):
                target_task_id = _candidate_target_task_id(event, self.tasks)
                if target_task_id:
                    existing["target_task_id"] = target_task_id
            existing["event"] = _merge_candidate_event(existing["event"], event)
            existing["message_id"] = message.id
            existing["updated_at"] = now
            existing["revision"] = int(existing.get("revision") or 1) + 1
            existing.setdefault("origin_event_type", existing["event"].get("event_type") or "create")
            existing["last_event_type"] = event.event_type
            existing["proposedFields"] = _unique([
                *existing.get("proposedFields", []),
                *event.affected_fields,
            ])
            existing["proposed_fields"] = existing["proposedFields"]
            existing["reason"] = reason
            existing["reason_codes"] = _unique([
                *_list_value(existing.get("reason_codes")),
                *event.reason_codes,
            ])
            existing["source"] = meta.get("provider", "unknown")
            existing["last_match_score"] = match.get("score", 0)
            existing["last_match_reasons"] = match.get("reasons", [])
            existing.setdefault("history", []).append(
                _candidate_history_entry(message, event, state_delta, meta, reason)
            )
            _set_candidate_track_state(existing, _infer_candidate_track_state(existing))
            return existing, True, _diff_candidate_event_records(before_event, existing["event"])

        target_task_id = _candidate_target_task_id(event, self.tasks)
        candidate = {
            "id": _new_id("candidate"),
            "status": "pending",
            "group_id": message.group_id,
            "created_at": _now_iso(),
            "updated_at": _now_iso(),
            "message_id": message.id,
            "event": _merge_candidate_event({}, event),
            "revision": 1,
            "origin_event_type": event.event_type,
            "last_event_type": event.event_type,
            "proposedFields": event.affected_fields,
            "proposed_fields": event.affected_fields,
            "reason": reason,
            "reason_codes": event.reason_codes,
            "source": meta.get("provider", "unknown"),
            "last_match_score": 0,
            "last_match_reasons": ["new_intent_track"],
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
        return candidate, False, _event_change_items(event)

    def _find_matching_candidate(
        self,
        message: ChatMessage,
        event: TaskEvent,
        allow_merged_ref_match: bool = False,
    ) -> dict[str, Any] | None:
        match = self._find_matching_candidate_match(message, event, allow_merged_ref_match)
        return match["candidate"] if match else None

    def _find_matching_candidate_match(
        self,
        message: ChatMessage,
        event: TaskEvent,
        allow_merged_ref_match: bool = False,
    ) -> dict[str, Any] | None:
        matches: list[dict[str, Any]] = []
        for candidate in self.candidates:
            if not _candidate_group_matches(candidate, message):
                continue
            if candidate.get("status") in {"merged", "ignored"} and not (
                allow_merged_ref_match and event.link_id
            ):
                continue
            if candidate.get("status") not in {"pending", "merged", "ignored"}:
                continue
            score, reasons = _candidate_match_score(candidate, message, event)
            if score >= MATCH_SCORE_THRESHOLD:
                matches.append({"candidate": candidate, "score": score, "reasons": reasons})

        if not matches:
            return None
        return max(matches, key=lambda item: (item["score"], item["candidate"].get("updated_at") or ""))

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
            score, reasons = _candidate_match_score(candidate, message, event)
            if score >= MATCH_SCORE_THRESHOLD:
                candidate["status"] = "merged"
                candidate["merged_task_id"] = task_id
                candidate["target_task_id"] = task_id
                candidate["merged_at"] = _now_iso()
                candidate["merged_message_id"] = message.id
                candidate["updated_at"] = _now_iso()
                candidate["last_match_score"] = score
                candidate["last_match_reasons"] = reasons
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
        state_effect = _state_effect_from_merge_actions(merge_actions, task_effect["effect_type"])
        decision = {
            "id": _new_id("decision"),
            "at": _now_iso(),
            "message_id": message.id,
            "action": model_decision.action,
            "external_action": model_decision.external_action,
            "internal_policy": model_decision.internal_policy,
            "state_effect": state_effect,
            "should_speak": intent_result.should_gm_agent_speak,
            "target_scope": model_decision.target_scope,
            "message_draft": model_decision.message_draft,
            "reason": model_decision.reason,
            "reason_codes": model_decision.reason_codes,
            "confidence": model_decision.confidence,
            "source": meta.get("provider", "unknown"),
            "model": meta.get("model"),
            "decision_override": meta.get("decision_override"),
            "used_mock": bool(meta.get("used_mock") or meta.get("usedMock")),
            "usedMock": bool(meta.get("used_mock") or meta.get("usedMock")),
            "call_failed": bool(meta.get("call_failed") or meta.get("callFailed")),
            "fallback_mode": meta.get("fallback_mode") or meta.get("fallbackMode"),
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
            "call_failed": bool(meta.get("call_failed") or meta.get("callFailed")),
            "fallback_from": meta.get("fallback_from") or meta.get("fallbackFrom"),
            "fallback_mode": meta.get("fallback_mode") or meta.get("fallbackMode"),
            "schema_repairs": meta.get("schema_repairs") or [],
            "response_id": meta.get("response_id"),
            "response_ids": meta.get("response_ids") or [],
            "finish_reason": meta.get("finish_reason"),
            "failure_category": meta.get("failure_category"),
            "provider_response_received": bool(meta.get("provider_response_received")),
            "attempt_count": int(meta.get("attempt_count") or 1),
            "retry_count": int(meta.get("retry_count") or 0),
            "attempts": meta.get("attempts") or [],
            "error_context_excerpt": meta.get("error_context_excerpt"),
            "output_length": meta.get("output_length"),
            "output_sha256": meta.get("output_sha256"),
            "decision_override": meta.get("decision_override"),
            "latency_ms": meta.get("latency_ms"),
            "usage": usage,
            "input_tokens": usage.get("input_tokens", 0),
            "output_tokens": usage.get("output_tokens", 0),
            "total_tokens": usage.get("total_tokens", 0),
            "event_count": len(intent_result.task_events),
            "operation": intent_result.state_delta.operation,
            "event_operations": [event.operation for event in intent_result.task_events],
            "event_links": [
                {"link_type": event.link_type, "link_id": event.link_id}
                for event in intent_result.task_events
            ],
            "should_speak": intent_result.should_gm_agent_speak,
            "gm_action": intent_result.gm_agent_decision.action,
            "external_action": intent_result.gm_agent_decision.external_action,
            "internal_policy": intent_result.gm_agent_decision.internal_policy,
            "state_effect": _state_effect_from_merge_actions(merge_actions, task_effect["effect_type"]),
            "gm_reason": intent_result.gm_agent_decision.reason,
            "gm_reason_codes": intent_result.gm_agent_decision.reason_codes,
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
        effective_event = self._effective_agent_task_event(primary_event, merge_actions)
        existing_evidence = set(effective_event.evidence_message_ids if effective_event else [])
        for event in intent_result.task_events:
            existing_evidence.update(event.evidence_message_ids)
        existing_evidence.update(_extract_evidence_ids(decision.message_draft))
        existing_evidence.add(message.id)
        status = "ready_to_dispatch" if decision.action == "create_agent_task" else "pending_human_confirmation"
        target_agent = (
            primary_event.owner
            if primary_event and primary_event.owner and primary_event.owner.endswith("Agent")
            else effective_event.owner if effective_event and effective_event.owner and effective_event.owner.endswith("Agent")
            else _extract_target_agent(decision.message_draft)
        )
        if effective_event:
            decision.message_draft = _build_agent_task_message(
                effective_event,
                target_agent,
                decision.action,
                sorted(existing_evidence),
            )
        task_id = next(
            (action.get("task_id") for action in merge_actions if action.get("task_id")),
            None,
        )
        candidate_id = next(
            (action.get("candidate_id") for action in merge_actions if action.get("candidate_id")),
            None,
        )
        task_record = self.tasks.get(task_id) if task_id else None
        candidate_record = next(
            (item for item in self.candidates if item.get("id") == candidate_id),
            None,
        )
        readiness = (
            {
                "score": task_record.get("readiness_score", 0),
                "missing_fields": task_record.get("missing_fields", []),
                "summary": task_record.get("readiness_summary", ""),
                "is_runnable": task_record.get("is_runnable", False),
            }
            if task_record
            else {
                "score": candidate_record.get("spec_readiness_score", candidate_record.get("readiness_score", 0)),
                "missing_fields": candidate_record.get("missing_fields", []),
                "summary": candidate_record.get("readiness_summary", ""),
                "is_runnable": candidate_record.get("suggestion_ready", False),
            }
            if candidate_record
            else _score_task_readiness(
                {
                    "title": effective_event.task_title if effective_event else _extract_task_title(decision.message_draft),
                    "objective": effective_event.task_description.objective if effective_event else None,
                    "deliverable": effective_event.task_description.deliverable if effective_event else None,
                    "owner": target_agent,
                    "deadline": effective_event.deadline if effective_event else _extract_deadline(decision.message_draft),
                    "constraints": effective_event.constraints if effective_event else [],
                    "scope": effective_event.task_description.scope if effective_event else [],
                    "inputs": effective_event.task_description.inputs if effective_event else [],
                    "execution_steps": effective_event.task_description.execution_steps if effective_event else [],
                    "acceptance_criteria": effective_event.task_description.acceptance_criteria if effective_event else [],
                    "dependencies": effective_event.dependencies if effective_event else [],
                    "risks": effective_event.risks if effective_event else [],
                    "evidence_message_ids": list(existing_evidence),
                    "status": "active",
                }
            )
        )
        if candidate_record and not task_record and (
            candidate_record.get("has_unresolved_conflicts")
            or not candidate_record.get("suggestion_ready")
            or candidate_record.get("status") != "pending"
        ):
            return None

        agent_task = {
            "id": _new_id("agent_task"),
            "created_at": _now_iso(),
            "message_id": message.id,
            "decision_action": decision.action,
            "title": effective_event.task_title if effective_event else _extract_task_title(decision.message_draft),
            "objective": effective_event.task_description.objective if effective_event else None,
            "deliverable": effective_event.task_description.deliverable if effective_event else None,
            "target_agent": target_agent,
            "requester": message.author,
            "deadline": effective_event.deadline if effective_event else _extract_deadline(decision.message_draft),
            "description": decision.message_draft or (
                _build_task_description(effective_event.task_description.model_dump())
                if effective_event else decision.reason
            ),
            "scope": effective_event.task_description.scope if effective_event else [],
            "inputs": effective_event.task_description.inputs if effective_event else [],
            "execution_steps": effective_event.task_description.execution_steps if effective_event else [],
            "acceptance_criteria": effective_event.task_description.acceptance_criteria if effective_event else [],
            "constraints": effective_event.constraints if effective_event else [],
            "dependencies": effective_event.dependencies if effective_event else [],
            "risks": effective_event.risks if effective_event else [],
            "participants": effective_event.participants if effective_event else [],
            "evidence_message_ids": sorted(existing_evidence),
            "confidence": decision.confidence,
            "decision_reason": decision.reason,
            "reason_codes": decision.reason_codes,
            "readiness_score": readiness["score"],
            "spec_readiness_score": readiness["score"],
            "suggestion_ready": bool(readiness["is_runnable"]),
            "dispatch_ready": bool(
                decision.action == "create_agent_task"
                and readiness["is_runnable"]
            ),
            "missing_fields": readiness["missing_fields"],
            "readiness_summary": readiness["summary"],
            "source_track_id": candidate_record.get("id") if candidate_record else None,
            "source_track_revision": candidate_record.get("revision") if candidate_record else None,
            "source_task_id": task_record.get("id") if task_record else None,
            "source": meta.get("provider", "unknown"),
            "model": meta.get("model"),
            "merge_modes": [item["mode"] for item in merge_actions],
            "status": status,
        }
        existing_agent_task = next(
            (
                item for item in reversed(self.agent_tasks)
                if candidate_record
                and item.get("source_track_id") == candidate_record.get("id")
                and item.get("status") in {"pending_human_confirmation", "ready_to_dispatch"}
            ),
            None,
        )
        if existing_agent_task:
            preserved_id = existing_agent_task.get("id")
            preserved_created_at = existing_agent_task.get("created_at")
            existing_agent_task.update(agent_task)
            existing_agent_task["id"] = preserved_id
            existing_agent_task["created_at"] = preserved_created_at
            existing_agent_task["updated_at"] = _now_iso()
            existing_agent_task["refresh_message_id"] = message.id
            existing_agent_task["refresh_count"] = int(existing_agent_task.get("refresh_count") or 0) + 1
            return existing_agent_task
        self.agent_tasks.append(agent_task)
        if len(self.agent_tasks) > MAX_AGENT_TASKS:
            del self.agent_tasks[: len(self.agent_tasks) - MAX_AGENT_TASKS]
        return agent_task

    def _refresh_agent_tasks_for_candidate(
        self,
        candidate: dict[str, Any],
        message: ChatMessage,
    ) -> None:
        """Keep unconfirmed Agent suggestions aligned with their source track revision."""
        source_id = candidate.get("id")
        if not source_id:
            return
        related = [
            item for item in self.agent_tasks
            if item.get("source_track_id") == source_id
            and item.get("status") in {"pending_human_confirmation", "ready_to_dispatch"}
        ]
        if not related:
            return

        promoted_task_id = candidate.get("target_task_id") or candidate.get("merged_task_id")
        promoted_task = self.tasks.get(promoted_task_id) if promoted_task_id else None
        if candidate.get("status") == "merged" and promoted_task:
            if (
                promoted_task.get("has_unresolved_conflicts")
                or not promoted_task.get("is_runnable")
            ):
                for item in related:
                    item["status"] = "superseded"
                    item["suggestion_ready"] = False
                    item["dispatch_ready"] = False
                    item["updated_at"] = _now_iso()
                    item["refresh_message_id"] = message.id
                    item["superseded_reason"] = "promoted_task_no_longer_runnable"
                return
            for item in related:
                item.update({
                    "source_task_id": promoted_task_id,
                    "source_track_revision": int(candidate.get("revision") or 1),
                    "suggestion_ready": bool(promoted_task.get("is_runnable")),
                    "dispatch_ready": False,
                    "status": "pending_human_confirmation",
                    "updated_at": _now_iso(),
                    "refresh_message_id": message.id,
                    "refresh_count": int(item.get("refresh_count") or 0) + 1,
                    "rebound_after_task_formation": True,
                })
            return

        unavailable = bool(
            candidate.get("status") != "pending"
            or candidate.get("has_unresolved_conflicts")
            or not candidate.get("suggestion_ready")
        )
        if unavailable:
            for item in related:
                item["status"] = "superseded"
                item["suggestion_ready"] = False
                item["dispatch_ready"] = False
                item["updated_at"] = _now_iso()
                item["refresh_message_id"] = message.id
                item["superseded_reason"] = "source_intent_track_no_longer_suggestible"
            return

        event_data = candidate.get("event")
        if not isinstance(event_data, dict):
            return
        event = TaskEvent.model_validate(event_data)
        revision = int(candidate.get("revision") or 1)
        evidence = sorted(set(event.evidence_message_ids))
        for item in related:
            target_agent = (
                event.owner
                if event.owner and event.owner.endswith("Agent")
                else item.get("target_agent")
            )
            item.update({
                "updated_at": _now_iso(),
                "refresh_message_id": message.id,
                "refresh_count": int(item.get("refresh_count") or 0) + 1,
                "title": event.task_title,
                "objective": event.task_description.objective,
                "deliverable": event.task_description.deliverable,
                "target_agent": target_agent,
                "deadline": event.deadline,
                "description": _build_agent_task_message(
                    event,
                    target_agent,
                    "suggest_agent_task",
                    evidence,
                ),
                "scope": event.task_description.scope,
                "inputs": event.task_description.inputs,
                "execution_steps": event.task_description.execution_steps,
                "acceptance_criteria": event.task_description.acceptance_criteria,
                "constraints": event.constraints,
                "dependencies": event.dependencies,
                "risks": event.risks,
                "participants": event.participants,
                "evidence_message_ids": evidence,
                "readiness_score": candidate.get("spec_readiness_score", candidate.get("readiness_score", 0)),
                "spec_readiness_score": candidate.get("spec_readiness_score", candidate.get("readiness_score", 0)),
                "suggestion_ready": True,
                "dispatch_ready": False,
                "missing_fields": candidate.get("missing_fields", []),
                "readiness_summary": candidate.get("readiness_summary", ""),
                "source_track_revision": revision,
                "status": "pending_human_confirmation",
            })

    def _effective_agent_task_event(
        self,
        primary_event: TaskEvent | None,
        merge_actions: list[dict[str, Any]],
    ) -> TaskEvent | None:
        candidate_id = next(
            (action.get("candidate_id") for action in merge_actions if action.get("candidate_id")),
            None,
        )
        if candidate_id:
            candidate = next(
                (item for item in self.candidates if item.get("id") == candidate_id),
                None,
            )
            if candidate and isinstance(candidate.get("event"), dict):
                return TaskEvent.model_validate(candidate["event"])
        return primary_event

    def snapshot(self) -> dict[str, Any]:
        metrics = dict(self.metrics)
        metrics["readyCandidates"] = sum(
            1
            for candidate in self.candidates
            if candidate.get("status") == "pending"
            and candidate.get("promotion_status") == "ready_to_promote"
        )
        return {
            "metrics": metrics,
            "groupMembers": self.group_members,
            "group_members": self.group_members,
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


def _event_state_delta(event: TaskEvent, operation: str | None = None) -> StateDelta:
    legacy_field_map = {
        "title": "scope",
        "objective": "scope",
        "deliverable": "scope",
        "scope": "scope",
        "inputs": "constraints",
        "execution_steps": "constraints",
        "acceptance_criteria": "constraints",
    }
    allowed = {
        "owner", "deadline", "scope", "risk", "dependency", "priority",
        "status", "approval", "participants", "constraints",
    }
    affected_fields = _unique([
        legacy_field_map.get(field, field)
        for field in event.affected_fields
        if legacy_field_map.get(field, field) in allowed
    ])
    return StateDelta(
        operation=operation or event.operation,
        affected_fields=affected_fields,
        reason=event.reason_summary or ", ".join(event.reason_codes),
        confidence=event.confidence,
    )


TASK_FIELD_LABELS = {
    "title": "标题",
    "status": "状态",
    "owner": "负责人/执行者",
    "deadline": "截止时间",
    "objective": "任务目标",
    "deliverable": "交付物",
    "scope": "范围",
    "inputs": "输入",
    "execution_steps": "执行步骤",
    "acceptance_criteria": "验收标准",
    "priority": "优先级",
    "is_runnable": "可执行状态",
    "readiness_score": "可执行性评分",
    "readiness_summary": "可执行性说明",
    "missing_fields": "缺失字段",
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
        field_text = "、".join(proposed_fields)
        if not field_text:
            field_text = "无新增字段变化" if candidate_updated else "未识别"
        return {
            "task_modified": False,
            "effect_type": "candidate",
            "summary": (
                f"未修改正式任务，{'更新意图轨迹' if candidate_updated else '新建意图轨迹'}；"
                f"涉及字段：{field_text}。"
            ),
            "changes": changes,
        }

    return {
        "task_modified": False,
        "effect_type": "ignored",
        "summary": "任务事件未写入任务状态，已忽略或等待更多证据。",
        "changes": changes,
    }


def _state_effect_from_merge_actions(
    merge_actions: list[dict[str, Any]],
    effect_type: str,
) -> str:
    if effect_type == "committed":
        return "commit_task"
    if effect_type == "candidate":
        if any(action.get("candidate_updated") for action in merge_actions):
            return "update_intent_track"
        return "new_intent_track"
    if effect_type == "ignored":
        return "ignore"
    return "none"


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
        "candidate_lifecycle_transition": action.get("candidate_lifecycle_transition"),
        "target_task_id": action.get("target_task_id"),
        "promotion_mode": action.get("promotion_mode"),
        "promotion_trigger": action.get("promotion_trigger"),
        "promotion_status": action.get("promotion_status"),
        "formation_signal": action.get("formation_signal"),
        "formation_score": action.get("formation_score", 0),
        "readiness_score": action.get("readiness_score", 0),
        "promotion_blockers": action.get("promotion_blockers") or [],
        "authority_verified": bool(action.get("authority_verified")),
        "match_score": action.get("match_score", 0),
        "match_reasons": action.get("match_reasons") or [],
        "resolved_candidate_ids": action.get("resolved_candidate_ids") or [],
        "task_title": action.get("task_title") or _event_record_description(event).get("title"),
        "event_type": event.get("event_type"),
        "operation": event.get("operation"),
        "link_type": event.get("link_type"),
        "link_id": event.get("link_id"),
        "reason_codes": event.get("reason_codes") or [],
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

    for field_name in [
        "title",
        "objective",
        "deliverable",
        "status",
        "owner",
        "deadline",
        "priority",
        "is_runnable",
        "readiness_score",
        "readiness_summary",
    ]:
        before_value = None if task_created else before.get(field_name)
        after_value = after.get(field_name)
        if before_value != after_value:
            changes.append(_change_item(field_name, before_value, after_value, "set"))

    for field_name in [
        "participants",
        "scope",
        "inputs",
        "execution_steps",
        "acceptance_criteria",
        "constraints",
        "dependencies",
        "risks",
        "evidence_message_ids",
        "missing_fields",
    ]:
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

    changes.extend(_diff_fact_resolutions(before, after))
    return changes


def _diff_fact_resolutions(
    before: dict[str, Any],
    after: dict[str, Any],
) -> list[dict[str, Any]]:
    before_facts = {
        item.get("id"): item
        for item in before.get("field_items", [])
        if isinstance(item, dict) and item.get("id")
    }
    after_facts = {
        item.get("id"): item
        for item in after.get("field_items", [])
        if isinstance(item, dict) and item.get("id")
    }
    changes: list[dict[str, Any]] = []
    for fact_id, fact in after_facts.items():
        if fact.get("status") not in {"superseded", "withdrawn", "rejected"}:
            continue
        prior = before_facts.get(fact_id)
        if prior and prior.get("status") == fact.get("status"):
            continue
        replacement = after_facts.get(fact.get("resolved_by_fact_id")) or {}
        before_value = fact.get("value")
        after_value = replacement.get("value")
        field_name = str(fact.get("field") or "constraints")
        changes.append(
            {
                "field": f"{field_name}_resolution",
                "label": f"{TASK_FIELD_LABELS.get(field_name, field_name)}口径覆盖",
                "change_type": "fact_resolution",
                "before": before_value,
                "after": after_value,
                "added": [after_value] if after_value else [],
                "removed": [before_value] if before_value else [],
                "fact_id": fact_id,
                "replacement_fact_id": replacement.get("id"),
                "semantic_key": fact.get("semantic_key"),
                "resolution_reason": fact.get("resolution_reason"),
            }
        )
    return changes


def _event_change_items(event: TaskEvent) -> list[dict[str, Any]]:
    changes: list[dict[str, Any]] = []
    scalar_values = {
        "title": event.task_title,
        "objective": event.task_description.objective,
        "deliverable": event.task_description.deliverable,
        "owner": event.owner,
        "deadline": event.deadline,
    }
    for field_name, value in scalar_values.items():
        if value:
            changes.append(_change_item(field_name, None, value, "propose"))

    list_values = {
        "participants": event.participants,
        "scope": event.task_description.scope,
        "inputs": event.task_description.inputs,
        "execution_steps": event.task_description.execution_steps,
        "acceptance_criteria": event.task_description.acceptance_criteria,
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


def _diff_candidate_event_records(
    before_event: dict[str, Any],
    after_event: dict[str, Any],
) -> list[dict[str, Any]]:
    changes: list[dict[str, Any]] = []

    before_description = _event_record_description(before_event)
    after_description = _event_record_description(after_event)
    scalar_fields = {
        "title": "title",
        "objective": "objective",
        "deliverable": "deliverable",
        "owner": "owner",
        "deadline": "deadline",
    }
    for description_field, field_name in scalar_fields.items():
        before_value = before_description.get(description_field)
        after_value = after_description.get(description_field)
        if before_value != after_value and after_value:
            changes.append(_change_item(field_name, before_value, after_value, "propose"))

    for field_name in [
        "participants",
        "scope",
        "inputs",
        "execution_steps",
        "acceptance_criteria",
        "constraints",
        "dependencies",
        "risks",
        "evidence_message_ids",
    ]:
        source_before = before_event if field_name == "evidence_message_ids" else before_description
        source_after = after_event if field_name == "evidence_message_ids" else after_description
        before_values = _list_value(source_before.get(field_name))
        after_values = _list_value(source_after.get(field_name))
        added = [item for item in after_values if item not in before_values]
        removed = [item for item in before_values if item not in after_values]
        if added or removed:
            changes.append(
                {
                    "field": field_name,
                    "label": TASK_FIELD_LABELS.get(field_name, field_name),
                    "change_type": "propose_list_delta",
                    "before": before_values,
                    "after": after_values,
                    "added": added,
                    "removed": removed,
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


def _event_record_description(event: dict[str, Any]) -> dict[str, Any]:
    description = event.get("task_description")
    if isinstance(description, dict):
        return description
    return {
        "title": event.get("task_title") or event.get("title") or "未命名任务",
        "objective": event.get("objective"),
        "deliverable": event.get("deliverable"),
        "owner": event.get("owner"),
        "participants": event.get("participants") or [],
        "deadline": event.get("deadline"),
        "priority": event.get("priority") or "normal",
        "scope": event.get("scope") or [],
        "inputs": event.get("inputs") or [],
        "execution_steps": event.get("execution_steps") or [],
        "acceptance_criteria": event.get("acceptance_criteria") or [],
        "constraints": event.get("constraints") or [],
        "dependencies": event.get("dependencies") or [],
        "risks": event.get("risks") or [],
    }


def _compact_task_description(description: dict[str, Any]) -> dict[str, Any]:
    compact: dict[str, Any] = {"title": description.get("title") or "未命名任务"}
    for field_name in ["objective", "deliverable", "owner", "deadline"]:
        if description.get(field_name):
            compact[field_name] = description[field_name]
    if description.get("priority") not in {None, "", "normal"}:
        compact["priority"] = description["priority"]
    for field_name in [
        "participants", "scope", "inputs", "execution_steps", "acceptance_criteria",
        "constraints", "dependencies", "risks",
    ]:
        values = _list_value(description.get(field_name))
        if values:
            compact[field_name] = values
    return compact


def _compact_field_mutation(mutation: dict[str, Any]) -> dict[str, Any]:
    compact: dict[str, Any] = {}
    for key in [
        "fact_id", "field", "operation", "semantic_key", "value_mode",
        "conflict_group", "value", "target_fact_ids",
    ]:
        value = mutation.get(key)
        if value is not None and value != "" and value != []:
            compact[key] = value
    return compact


def _compact_task_fact(fact: dict[str, Any]) -> dict[str, Any]:
    return {
        key: fact.get(key)
        for key in [
            "id", "field", "semantic_key", "value_mode", "conflict_group",
            "value", "status", "proposed_by",
            "source_message_id", "resolved_by_fact_id",
        ]
        if fact.get(key) is not None and fact.get(key) != ""
    }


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
    if event.reason_summary:
        return event.reason_summary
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
        candidate_event.get("link_id") or candidate_event.get("task_ref_id"),
    }


def _candidate_match_score(
    candidate: dict[str, Any],
    message: ChatMessage,
    event: TaskEvent,
) -> tuple[int, list[str]]:
    candidate_event = candidate.get("event", {})
    score = 0
    reasons: list[str] = []

    if _candidate_ref_matches(candidate, candidate_event, event.link_id):
        score += 100
        reasons.append("link_id")

    event_title = _normalize_title(event.task_title)
    candidate_description = _event_record_description(candidate_event)
    candidate_title = _normalize_title(candidate_description.get("title", ""))
    if event_title and candidate_title:
        if event_title == candidate_title:
            score += 42
            reasons.append("same_title")
        elif _titles_look_related(event_title, candidate_title):
            score += 38
            reasons.append("related_title")
        else:
            overlap = _title_token_overlap(event_title, candidate_title)
            if overlap >= 0.25:
                score += int(18 * overlap)
                reasons.append("title_token_overlap")

    event_evidence = set(event.evidence_message_ids)
    candidate_evidence = set(_list_value(candidate_event.get("evidence_message_ids")))
    if event_evidence and candidate_evidence:
        shared = event_evidence & candidate_evidence
        if shared:
            score += min(24, 12 + len(shared) * 4)
            reasons.append("shared_evidence")
    if candidate.get("message_id") in event_evidence:
        score += 14
        reasons.append("references_candidate_message")

    event_people = {
        message.author,
        *(event.participants or []),
        *([event.owner] if event.owner else []),
    }
    candidate_people = {
        *(_list_value(candidate_description.get("participants"))),
        *([candidate_description.get("owner")] if candidate_description.get("owner") else []),
    }
    people_overlap = {person for person in event_people & candidate_people if person}
    if people_overlap:
        score += min(12, 5 + len(people_overlap) * 3)
        reasons.append("participant_overlap")

    if event.owner and event.owner == candidate_description.get("owner"):
        score += 10
        reasons.append("same_owner")
    if event.deadline and event.deadline == candidate_description.get("deadline"):
        score += 5
        reasons.append("same_deadline")

    if candidate.get("target_task_id") and event.link_id == candidate.get("target_task_id"):
        score += 35
        reasons.append("target_task_ref")
    if candidate.get("merged_task_id") and event.link_id == candidate.get("merged_task_id"):
        score += 35
        reasons.append("merged_task_ref")

    if candidate.get("status") == "merged" and "link_id" not in reasons:
        score -= 20
        reasons.append("merged_requires_ref")

    return score, reasons


def _title_token_overlap(left: str, right: str) -> float:
    left_tokens = _title_tokens(left)
    right_tokens = _title_tokens(right)
    if not left_tokens or not right_tokens:
        return 0
    return len(left_tokens & right_tokens) / max(len(left_tokens), len(right_tokens))


def _candidate_target_task_id(event: TaskEvent, tasks: dict[str, dict[str, Any]]) -> str | None:
    if event.link_type == "task" and event.link_id and event.link_id in tasks:
        return event.link_id
    return None


def _set_candidate_track_state(candidate: dict[str, Any], track_state: str) -> None:
    candidate["trackState"] = track_state
    candidate["track_state"] = track_state


def _apply_candidate_lifecycle(
    candidate: dict[str, Any],
    message: ChatMessage,
    event: TaskEvent,
    group_members: list[dict[str, Any]],
) -> str | None:
    authority_verified = (
        "authorized_decision" in event.reason_codes
        or _author_can_form_task(message, event, event, group_members)
    )
    if not (
        event.event_type == "cancel"
        and event.link_type == "candidate"
        and event.link_id == candidate.get("id")
        and event.confidence >= 0.9
        and "explicit_cancellation" in event.reason_codes
        and authority_verified
    ):
        return None

    candidate["status"] = "ignored"
    candidate["ignored_at"] = _now_iso()
    candidate["ignored_by"] = message.author
    candidate["ignored_message_id"] = message.id
    candidate["updated_at"] = _now_iso()
    candidate["ignore_reason"] = event.reason_summary or "authorized cancellation"
    candidate["last_event_type"] = "cancel"
    candidate["promotion_status"] = "rejected"
    candidate["promotion_blockers"] = ["task_rejected"]
    candidate["suggestion_ready"] = False
    candidate["dispatch_ready"] = False
    candidate["is_runnable"] = False
    _set_candidate_track_state(candidate, "ignored")
    return "mark_ignored"


def _infer_candidate_track_state(candidate: dict[str, Any]) -> str:
    if candidate.get("status") == "merged":
        return "merged_into_task"
    if candidate.get("status") == "pending":
        if candidate.get("reopened_at"):
            return "reopened_task_change"
        if candidate.get("target_task_id") or candidate.get("merged_task_id"):
            return "pending_task_change"
        if candidate.get("promotion_status") == "ready_to_promote":
            return "ready_to_promote"
        if candidate.get("promotion_status") == "awaiting_confirmation":
            return "awaiting_task_confirmation"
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


def _candidate_commit_state_delta(candidate: dict[str, Any], reason: str | None) -> StateDelta:
    affected_fields = [
        field
        for field in _list_value(candidate.get("proposedFields") or candidate.get("proposed_fields"))
        if field in {
            "owner",
            "deadline",
            "scope",
            "risk",
            "dependency",
            "priority",
            "status",
            "approval",
            "participants",
            "constraints",
        }
    ]
    return StateDelta(
        operation="commit_update",
        affected_fields=affected_fields,
        reason=reason or "human confirmed pending intent track",
        confidence=1,
    )


def _merge_candidate_event(existing_event: dict[str, Any], event: TaskEvent) -> dict[str, Any]:
    incoming = event.model_dump()
    merged = dict(existing_event)

    if incoming.get("event_type") == "create" or not merged.get("event_type"):
        merged["event_type"] = incoming.get("event_type")
    elif merged.get("event_type") != "create":
        merged["event_type"] = incoming.get("event_type") or merged.get("event_type")

    existing_description = _event_record_description(existing_event) if existing_event else {}
    incoming_description = _event_record_description(incoming)
    description = dict(existing_description)
    required_reason_codes = {
        "objective": {"explicit_task_request"},
        "deliverable": {"explicit_deliverable"},
        "owner": {"explicit_owner", "authorized_decision", "agent_task_runnable"},
        "deadline": {"explicit_deadline", "authorized_decision"},
    }
    description.setdefault("title", incoming_description.get("title") or "未命名任务")
    for field_name in ["objective", "deliverable", "owner", "deadline"]:
        has_explicit_reason = bool(required_reason_codes[field_name] & set(event.reason_codes))
        should_apply = not description.get(field_name) or (
            field_name in event.affected_fields and has_explicit_reason
        )
        if incoming_description.get(field_name) and should_apply:
            description[field_name] = incoming_description[field_name]
        else:
            description.setdefault(field_name, None)
    if "priority" in event.affected_fields:
        description["priority"] = incoming_description.get("priority") or description.get("priority") or "normal"
    else:
        description.setdefault("priority", "normal")
    for field_name in [
        "participants", "scope", "inputs", "execution_steps", "acceptance_criteria",
        "constraints", "dependencies", "risks",
    ]:
        description[field_name] = _unique([
            *_list_value(existing_description.get(field_name)),
            *_list_value(incoming_description.get(field_name)),
        ])
    merged["task_description"] = description

    merged["operation"] = incoming.get("operation") or merged.get("operation") or "propose_update"
    incoming_signal = incoming.get("formation_signal") or "none"
    if incoming_signal != "none" or not merged.get("formation_signal"):
        merged["formation_signal"] = incoming_signal
    else:
        merged.setdefault("formation_signal", "none")
    merged["affected_fields"] = _unique([
        *_list_value(merged.get("affected_fields")),
        *_list_value(incoming.get("affected_fields")),
    ])
    if incoming.get("link_type") != "new_intent" or not merged.get("link_type"):
        merged["link_type"] = incoming.get("link_type")
        merged["link_id"] = incoming.get("link_id")
    else:
        merged.setdefault("link_type", "new_intent")
        merged.setdefault("link_id", None)
    merged["reason_codes"] = _unique([
        *_list_value(merged.get("reason_codes")),
        *_list_value(incoming.get("reason_codes")),
    ])
    if incoming.get("reason_summary"):
        merged["reason_summary"] = incoming["reason_summary"]
    merged["evidence_message_ids"] = _unique([
        *_list_value(merged.get("evidence_message_ids")),
        *_list_value(incoming.get("evidence_message_ids")),
    ])

    merged["field_mutations"] = _merge_field_mutation_records(
        merged.get("field_mutations"),
        incoming.get("field_mutations"),
    )
    for field_name in FACT_LIST_FIELDS:
        description[field_name] = _project_candidate_list_field(
            description.get(field_name),
            merged["field_mutations"],
            field_name,
        )

    merged["confidence"] = max(float(merged.get("confidence") or 0), float(incoming.get("confidence") or 0))
    return merged


def _project_candidate_list_field(
    base_values: Any,
    mutation_records: Any,
    field_name: str,
) -> list[str]:
    records = [
        record
        for record in (mutation_records if isinstance(mutation_records, list) else [])
        if isinstance(record, dict) and record.get("field") == field_name
    ]
    if not records:
        return _unique(_list_value(base_values))

    mutation_values = {
        str(record.get("value")).strip()
        for record in records
        if record.get("value")
    }
    unmanaged_values = [
        value for value in _list_value(base_values) if value not in mutation_values
    ]
    active: list[dict[str, Any]] = []

    for index, record in enumerate(records):
        operation = str(record.get("operation") or "add")
        semantic_key = str(record.get("semantic_key") or "")
        value = str(record.get("value") or "").strip() or None
        target_ids = {str(item) for item in _list_value(record.get("target_fact_ids")) if item}

        if operation in {"set", "supersede"}:
            active = [
                item
                for item in active
                if not (
                    (target_ids and str(item.get("fact_id")) in target_ids)
                    or (semantic_key and item.get("semantic_key") == semantic_key)
                )
            ]
        elif operation == "remove":
            active = [
                item
                for item in active
                if not (
                    (target_ids and str(item.get("fact_id")) in target_ids)
                    or (not target_ids and semantic_key and item.get("semantic_key") == semantic_key)
                    or (not target_ids and value and item.get("value") == value)
                )
            ]
            continue

        if value:
            active.append({
                "fact_id": record.get("fact_id") or f"mutation_{index}",
                "semantic_key": semantic_key,
                "value": value,
            })

    return _unique([*unmanaged_values, *[str(item["value"]) for item in active]])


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
    if event.link_type == "task" and event.link_id:
        return event.link_id

    normalized_title = _normalize_title(event.task_title)
    for task in tasks.values():
        if _normalize_title(task["title"]) == normalized_title:
            return task["id"]

    return f"task_{_slugify(event.task_title)[:32] or int(time.time())}"


FACT_LIST_FIELDS = (
    "scope",
    "inputs",
    "execution_steps",
    "acceptance_criteria",
    "constraints",
    "dependencies",
    "risks",
)


def _merge_field_mutation_records(existing: Any, incoming: Any) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    seen: set[tuple[Any, ...]] = set()
    for raw in [*(existing or []), *(incoming or [])]:
        if not isinstance(raw, dict):
            continue
        record = dict(raw)
        key = (
            record.get("fact_id"),
            record.get("field"),
            record.get("operation"),
            record.get("semantic_key"),
            record.get("value_mode"),
            record.get("conflict_group"),
            record.get("value"),
            tuple(record.get("target_fact_ids") or []),
            tuple(record.get("evidence_message_ids") or []),
        )
        if key in seen:
            continue
        seen.add(key)
        records.append(record)
    return records


def _assign_candidate_fact_ids(event: TaskEvent, message: ChatMessage) -> None:
    for mutation in event.field_mutations:
        if mutation.operation != "remove" and mutation.value:
            mutation.fact_id = _new_id("fact")
        mutation.proposed_by = mutation.proposed_by or message.author
        mutation.source_message_id = mutation.source_message_id or message.id
        mutation.created_at = mutation.created_at or _now_iso()


def _assign_candidate_participants(event: TaskEvent, message: ChatMessage) -> None:
    evidence_codes = {"explicit_task_request", "explicit_owner", "self_commitment"}
    if not evidence_codes.intersection(event.reason_codes):
        return
    event.task_description.participants = _unique([
        *event.task_description.participants,
        message.author,
    ])


def _apply_task_field_mutations(
    task: dict[str, Any],
    event: TaskEvent,
    message: ChatMessage,
) -> list[dict[str, Any]]:
    facts = _task_fact_items(task)
    mutations = [mutation.model_dump() for mutation in event.field_mutations]
    mutated_fields = {
        str(item.get("field"))
        for item in mutations
        if item.get("field") in FACT_LIST_FIELDS
    }
    covered_values = {
        (str(item.get("field")), str(item.get("value") or "").strip())
        for item in mutations
        if item.get("value")
    }

    for field_name in FACT_LIST_FIELDS:
        if field_name in mutated_fields:
            continue
        for value in _list_value(getattr(event, field_name, [])):
            if (field_name, value) in covered_values:
                continue
            mutations.append(
                {
                    "field": field_name,
                    "operation": "add",
                    "semantic_key": _fallback_fact_semantic_key(field_name, value),
                    "value_mode": "additive",
                    "conflict_group": None,
                    "value": value,
                    "target_fact_ids": [],
                    "reason": "structured task description value converted to active fact",
                    "evidence_message_ids": list(event.evidence_message_ids),
                }
            )

    for mutation in mutations:
        field_name = str(mutation.get("field") or "")
        if field_name not in FACT_LIST_FIELDS:
            continue
        operation = str(mutation.get("operation") or "add")
        value = str(mutation.get("value") or "").strip() or None
        semantic_key = str(mutation.get("semantic_key") or "").strip()
        if not semantic_key:
            semantic_key = _fallback_fact_semantic_key(field_name, value or "removed")
        value_mode = str(mutation.get("value_mode") or "additive")
        if value_mode not in {"additive", "exclusive"}:
            value_mode = "additive"
        conflict_group = str(mutation.get("conflict_group") or "").strip() or None
        if value_mode == "exclusive" and not conflict_group:
            conflict_group = semantic_key
        target_ids = {str(item) for item in mutation.get("target_fact_ids") or [] if item}
        evidence_ids = _unique([
            *_list_value(mutation.get("evidence_message_ids")),
            *event.evidence_message_ids,
            message.id,
        ])
        reason = str(mutation.get("reason") or "").strip()

        if operation == "add" and value:
            duplicate = next(
                (
                    fact
                    for fact in facts
                    if fact.get("status") == "active"
                    and fact.get("field") == field_name
                    and fact.get("semantic_key") == semantic_key
                    and fact.get("value") == value
                ),
                None,
            )
            if duplicate:
                duplicate["evidence_message_ids"] = _unique([
                    *_list_value(duplicate.get("evidence_message_ids")),
                    *evidence_ids,
                ])
                continue

        provided_fact_id = str(mutation.get("fact_id") or "").strip() or None
        existing_fact_ids = {str(fact.get("id")) for fact in facts if fact.get("id")}
        if provided_fact_id in existing_fact_ids or provided_fact_id in target_ids:
            provided_fact_id = None
        new_fact_id = (
            provided_fact_id or _new_id("fact")
            if operation != "remove" and value
            else None
        )
        resolved_ids: list[str] = []
        if operation in {"set", "supersede", "remove"}:
            for fact in facts:
                if fact.get("status") != "active" or fact.get("field") != field_name:
                    continue
                matches_target = fact.get("id") in target_ids
                matches_semantic_key = fact.get("semantic_key") == semantic_key
                if operation == "supersede" and not matches_semantic_key:
                    matches_semantic_key = (
                        _semantic_key_family(str(fact.get("semantic_key") or ""))
                        == _semantic_key_family(semantic_key)
                    )
                if not matches_target and not matches_semantic_key:
                    continue
                fact["status"] = "withdrawn" if operation == "remove" else "superseded"
                fact["resolved_at"] = _now_iso()
                fact["resolved_by_message_id"] = message.id
                fact["resolved_by_fact_id"] = new_fact_id
                fact["resolution_reason"] = reason or f"{operation} by later task decision"
                resolved_ids.append(str(fact.get("id")))

        if new_fact_id and value:
            facts.append(
                {
                    "id": new_fact_id,
                    "field": field_name,
                    "semantic_key": semantic_key,
                    "value_mode": value_mode,
                    "conflict_group": conflict_group,
                    "value": value,
                    "status": "active",
                    "operation": operation,
                    "proposed_by": mutation.get("proposed_by") or message.author,
                    "created_at": mutation.get("created_at") or _now_iso(),
                    "source_message_id": mutation.get("source_message_id") or message.id,
                    "evidence_message_ids": evidence_ids,
                    "confidence": event.confidence,
                    "reason": reason,
                    "supersedes": resolved_ids,
                }
            )

    return facts


def _task_fact_items(task: dict[str, Any]) -> list[dict[str, Any]]:
    existing = task.get("field_items")
    if isinstance(existing, list) and existing:
        return [dict(item) for item in existing if isinstance(item, dict)]

    facts: list[dict[str, Any]] = []
    for field_name in FACT_LIST_FIELDS:
        for value in _list_value(task.get(field_name)):
            facts.append(
                {
                    "id": _new_id("fact"),
                    "field": field_name,
                    "semantic_key": _fallback_fact_semantic_key(field_name, value),
                    "value_mode": "additive",
                    "conflict_group": None,
                    "value": value,
                    "status": "active",
                    "operation": "add",
                    "proposed_by": None,
                    "created_at": task.get("created_at") or _now_iso(),
                    "source_message_id": None,
                    "evidence_message_ids": _list_value(task.get("evidence_message_ids")),
                    "confidence": task.get("confidence", 0),
                    "reason": "migrated legacy task value",
                    "supersedes": [],
                }
            )
    return facts


def _fallback_fact_semantic_key(field_name: str, value: str) -> str:
    slug = _slugify(value)[:64] or "item"
    return f"legacy.{field_name}.{slug}"


def _semantic_key_family(semantic_key: str) -> str:
    parts = [part for part in semantic_key.split(".") if part]
    return ".".join(parts[:2]) if len(parts) >= 2 else semantic_key


def _active_fact_values(facts: list[dict[str, Any]], field_name: str) -> list[str]:
    values = _unique([
        str(fact.get("value") or "")
        for fact in facts
        if fact.get("status") == "active" and fact.get("field") == field_name
    ])
    deduplicated: list[str] = []
    for value in values:
        equivalent_index = next(
            (
                index for index, existing in enumerate(deduplicated)
                if _exclusive_fact_values_equivalent(existing, value)
            ),
            None,
        )
        if equivalent_index is None:
            deduplicated.append(value)
        elif len(_normalize_fact_value(value)) > len(
            _normalize_fact_value(deduplicated[equivalent_index])
        ):
            deduplicated[equivalent_index] = value
    return deduplicated


def _find_active_fact_conflicts(facts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for fact in facts:
        if fact.get("status") != "active" or fact.get("value_mode") != "exclusive":
            continue
        conflict_group = str(fact.get("conflict_group") or fact.get("semantic_key") or "")
        if not conflict_group:
            continue
        key = (str(fact.get("field") or ""), conflict_group)
        groups.setdefault(key, []).append(fact)

    conflicts: list[dict[str, Any]] = []
    for (field_name, conflict_group), items in groups.items():
        values = _unique([str(item.get("value") or "") for item in items])
        distinct_values: list[str] = []
        for value in values:
            if not any(
                _exclusive_fact_values_equivalent(existing, value)
                for existing in distinct_values
            ):
                distinct_values.append(value)
        if len(distinct_values) <= 1:
            continue
        conflicts.append(
            {
                "field": field_name,
                "semantic_key": conflict_group,
                "conflict_group": conflict_group,
                "fact_ids": [str(item.get("id")) for item in items],
                "values": distinct_values,
            }
        )
    return conflicts


def _exclusive_fact_values_equivalent(left: str, right: str) -> bool:
    """Treat wording refinements as one fact while preserving material contradictions."""
    left_norm = _normalize_fact_value(left)
    right_norm = _normalize_fact_value(right)
    if not left_norm or not right_norm:
        return left_norm == right_norm
    left_anchors = _fact_value_anchors(left)
    right_anchors = _fact_value_anchors(right)
    if left_anchors and right_anchors and left_anchors != right_anchors:
        return False
    if _fact_polarity(left) != _fact_polarity(right):
        return False
    if left_norm == right_norm or left_norm in right_norm or right_norm in left_norm:
        return True
    return SequenceMatcher(None, left_norm, right_norm).ratio() >= 0.9


def _normalize_fact_value(value: str) -> str:
    return re.sub(r"[^0-9a-z\u4e00-\u9fff%]+", "", str(value or "").lower())


def _fact_value_anchors(value: str) -> set[str]:
    return set(re.findall(
        r"(?:周|星期)[一二三四五六日天]|\d+(?:\.\d+)?%|\d{1,2}[:：]\d{2}|"
        r"\d{1,2}点|P[0-3]|S[1-4]|\d+(?:\.\d+)?",
        str(value or ""),
        re.I,
    ))


def _fact_polarity(value: str) -> str:
    text = str(value or "")
    if re.search(r"(不需要|无需|不必|禁止|不得|不能|取消|排除)", text):
        return "negative"
    return "positive"


def _new_task_record(task_id: str, title: str) -> dict[str, Any]:
    return {
        "id": task_id,
        "title": title or "未命名任务",
        "description": "",
        "objective": None,
        "deliverable": None,
        "is_runnable": False,
        "status": "active",
        "owner": None,
        "participants": [],
        "deadline": None,
        "priority": "normal",
        "scope": [],
        "inputs": [],
        "execution_steps": [],
        "acceptance_criteria": [],
        "constraints": [],
        "dependencies": [],
        "risks": [],
        "field_items": [],
        "has_unresolved_conflicts": False,
        "conflicts": [],
        "evidence_message_ids": [],
        "confidence": 0,
        "readiness_score": 0,
        "spec_readiness_score": 0,
        "suggestion_ready": False,
        "dispatch_ready": False,
        "authorization_status": "unconfirmed",
        "missing_fields": ["owner", "deadline", "acceptance_criteria", "evidence"],
        "readiness_summary": "缺少负责人、截止时间、验收标准和证据消息。",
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
    field_items = _apply_task_field_mutations(task, event, message)
    next_task = {
        **task,
        "title": event.task_title or task["title"],
        "updated_at": _now_iso(),
        "confidence": max(task.get("confidence", 0), event.confidence or 0),
        "owner": event.owner or task.get("owner"),
        "participants": _unique([*task.get("participants", []), *event.participants]),
        "deadline": event.deadline or task.get("deadline"),
        "objective": event.task_description.objective or task.get("objective"),
        "deliverable": event.task_description.deliverable or task.get("deliverable"),
        "priority": (
            event.task_description.priority
            if "priority" in event.affected_fields
            else task.get("priority", "normal")
        ),
        "scope": _active_fact_values(field_items, "scope"),
        "inputs": _active_fact_values(field_items, "inputs"),
        "execution_steps": _active_fact_values(field_items, "execution_steps"),
        "acceptance_criteria": _active_fact_values(field_items, "acceptance_criteria"),
        "constraints": _active_fact_values(field_items, "constraints"),
        "dependencies": _active_fact_values(field_items, "dependencies"),
        "risks": _active_fact_values(field_items, "risks"),
        "field_items": field_items,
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
                "operation": event.operation,
                "link_type": event.link_type,
                "link_id": event.link_id,
                "reason_codes": event.reason_codes,
                "state_delta": state_delta.model_dump(),
                "confidence": event.confidence,
                "source": meta.get("provider", "unknown"),
                "model": meta.get("model"),
                "promotion_mode": meta.get("promotion_mode"),
                "authority_actor": meta.get("authority_actor") or meta.get("actor"),
            },
        ],
    }
    if event.event_type == "block":
        next_task["status"] = "blocked"
    elif event.event_type == "unblock":
        next_task["status"] = "active"
    elif event.event_type == "cancel":
        next_task["status"] = "cancelled"
    elif event.event_type == "priority_change" and "priority" not in event.affected_fields:
        next_task["priority"] = "high"

    conflicts = _find_active_fact_conflicts(field_items)
    next_task["conflicts"] = conflicts
    next_task["has_unresolved_conflicts"] = bool(conflicts)

    readiness = _score_task_readiness(next_task)
    next_task["readiness_score"] = readiness["score"]
    next_task["spec_readiness_score"] = readiness["score"]
    next_task["missing_fields"] = readiness["missing_fields"]
    next_task["readiness_summary"] = readiness["summary"]
    next_task["is_runnable"] = readiness["is_runnable"]
    next_task["suggestion_ready"] = readiness["is_runnable"]
    next_task["dispatch_ready"] = readiness["is_runnable"]
    next_task["authorization_status"] = "verified"
    next_task["description"] = _build_task_description(next_task)

    return next_task


READINESS_FIELD_LABELS = {
    "objective": "目标/标题",
    "owner": "执行者",
    "deadline": "截止时间",
    "acceptance_criteria": "验收标准/约束",
    "scope": "范围/交付物",
    "evidence": "证据消息",
    "risk_review": "风险/依赖确认",
    "active_status": "任务状态",
}

READINESS_FIELD_LABELS["unresolved_conflicts"] = "未解决冲突"


FORMATION_FIELD_LABELS = {
    "task_request": "明确任务请求",
    "objective": "目标/标题",
    "deliverable": "交付物/范围",
    "owner": "负责人",
    "deadline": "截止时间",
    "evidence": "证据消息",
    "confirmation": "任务成立确认",
    "unresolved_conflicts": "未解决冲突",
}

FORMATION_BLOCKER_LABELS = {
    "existing_task_change": "这是已有任务的待确认补丁",
    "missing_task_confirmation": "尚无明确任务成立或分配信号",
    "formation_not_explicit": "模型给出了成立信号，但当前消息没有明确立项或执行授权",
    "authority_not_verified": "当前作者的任务成立权限未验证",
    "non_exact_track_link": "当前消息未精确关联该轨迹",
    "formation_score_below_threshold": "任务形成度不足",
    "confidence_below_threshold": "事件置信度不足",
    "unresolved_conflicts": "仍有未解决冲突",
    "proposal_only": "当前内容仍是提议",
    "task_rejected": "当前消息拒绝或取消了任务",
}


def _score_task_formation(task: dict[str, Any], event: TaskEvent) -> dict[str, Any]:
    score = 0
    missing: list[str] = []
    reason_codes = set(event.reason_codes)
    if reason_codes.intersection({"explicit_task_request", "explicit_task_formation"}):
        score += 15
    else:
        missing.append("task_request")

    title = str(task.get("title") or "").strip()
    objective = str(task.get("objective") or "").strip()
    if objective or (title and title != "未命名任务"):
        score += 15
    else:
        missing.append("objective")

    if task.get("deliverable") or _list_value(task.get("scope")):
        score += 20
    else:
        missing.append("deliverable")

    if task.get("owner"):
        score += 15
    else:
        missing.append("owner")

    if task.get("deadline"):
        score += 10
    else:
        missing.append("deadline")

    if _list_value(task.get("evidence_message_ids")):
        score += 10
    else:
        missing.append("evidence")

    if (
        event.formation_signal == "task_confirmed"
        or "explicit_task_confirmation" in reason_codes
        or "self_commitment" in reason_codes
    ):
        score += 15
    else:
        missing.append("confirmation")

    if task.get("has_unresolved_conflicts"):
        score = max(0, score - 30)
        missing.append("unresolved_conflicts")

    return {"score": min(score, 100), "missing_fields": _unique(missing)}


def _resolve_formation_signal(event: TaskEvent, message: ChatMessage) -> str:
    if event.event_type == "cancel" or "explicit_cancellation" in event.reason_codes:
        return "task_rejected"

    if event.formation_signal == "task_rejected":
        return "task_rejected"
    if _has_explicit_task_formation_evidence(event, message):
        return "task_confirmed"
    if event.formation_signal == "task_confirmed":
        return "task_proposed"
    if event.formation_signal == "task_proposed":
        return "task_proposed"

    text = str(message.text or "").strip()
    proposal = re.search(r"(建议|要不|可以吗|是否可以|我觉得|先讨论|先看看)", text)
    if "explicit_task_request" in event.reason_codes or proposal:
        return "task_proposed"
    return "none"


def _has_explicit_task_formation_evidence(event: TaskEvent, message: ChatMessage) -> bool:
    """Verify task formation from current utterance instead of trusting model labels alone."""
    text = str(message.text or "").strip()
    proposal = bool(re.search(
        r"(建议|要不|可以吗|是否可以|我觉得|先讨论|先看看|可以考虑)",
        text,
    ))
    explicit_activation = bool(re.search(
        r"(建成|建立|创建|转成|转为).{0,8}(正式)?任务|"
        r"(正式)?任务.{0,8}(建起来|建一下|建立起来|立起来)|"
        r"(建起来|建一下|建为|立为).{0,8}(正式)?任务|"
        r"(确认立项|正式立项|任务成立|就这样执行|按这个执行|"
        r"按此执行|开始推进|直接推进|现在开始|立即执行)",
        text,
    ))
    historical = bool(re.search(
        r"(原计划|原本计划|原定|原先|曾计划|之前计划|此前计划|之前打算)",
        text,
    ))
    if proposal or (historical and not explicit_activation):
        return False
    if explicit_activation:
        return True

    reason_codes = set(event.reason_codes)
    self_commitment = bool(re.search(r"(我来|我负责|我会完成|我来做|我承接)", text))
    assignment_text = bool(re.search(
        r"((请|让|由|安排|指定|@).{1,24}(负责|完成|承接|执行|交付)|"
        r"[^\s，；。]{1,12}负责.{0,24}(交付|完成|报告|任务))",
        text,
    ))
    assigned_now = (
        "explicit_task_request" in reason_codes
        and "explicit_owner" in reason_codes
        and assignment_text
        and "authorized_decision" in reason_codes
    )
    committed_now = (
        self_commitment
        and (
            "explicit_task_request" in reason_codes
            or "explicit_task_formation" in reason_codes
        )
    )
    return bool(assigned_now or committed_now)


def _has_task_convergence_evidence(message: ChatMessage) -> bool:
    """Recognize authoritative semantic convergence without treating tentative proposals as confirmation."""
    text = str(message.text or "").strip()
    tentative = bool(re.search(
        r"((^|[，。；！？])\s*(我)?(建议|要不|可以考虑|先看看|先讨论|讨论下)|"
        r"差不多|基本齐|待确认|还没定|尚未确定|之后再定)",
        text,
    ))
    if tentative:
        return False
    return bool(re.search(
        r"(口径.{0,8}(就按|按这些|定了|已定|齐了)|"
        r"(范围|交付|规则|信息).{0,12}(都定了|已定|齐了|确认了)|"
        r"就按.{0,20}(执行|推进|交付|做)|不用等|可以开始|可以执行|"
        r"会议.{0,8}(直接用|使用)|直接用于.{0,8}会议)",
        text,
    ))


def _author_can_form_task(
    message: ChatMessage,
    candidate_event: TaskEvent,
    current_event: TaskEvent,
    group_members: list[dict[str, Any]],
) -> bool:
    author = str(message.author or "").strip()
    authority_roles = {
        "decision_maker", "incident_commander", "project_manager", "product_owner",
        "domain_owner", "technical_lead", "负责人", "项目经理", "产品负责人", "决策人",
    }
    for member in group_members:
        if not _same_person(author, str(member.get("name") or "")):
            continue
        role = str(member.get("role") or "").strip().lower()
        if (
            member.get("decision_authority") is True
            or member.get("decisionAuthority") is True
            or role in authority_roles
        ):
            return True

    owner = candidate_event.owner or current_event.owner
    text = str(message.text or "")
    self_commitment = bool(re.search(r"(我来|我负责|我会完成|我来做|我承接)", text))
    return bool(owner and _same_person(author, owner) and self_commitment)


def _same_person(left: str, right: str) -> bool:
    left_value = str(left or "").strip().lstrip("@").casefold()
    right_value = str(right or "").strip().lstrip("@").casefold()
    if not left_value or not right_value:
        return False
    if left_value == right_value:
        return True
    splitter = r"[-—_·:：]"
    return re.split(splitter, left_value)[-1] == re.split(splitter, right_value)[-1]


def _formation_summary(
    score: int,
    missing_fields: list[str],
    blockers: list[str],
    authority_verified: bool,
    policy: str,
) -> str:
    missing_labels = [FORMATION_FIELD_LABELS.get(item, item) for item in missing_fields]
    blocker_labels = [FORMATION_BLOCKER_LABELS.get(item, item) for item in blockers]
    if score >= FORMATION_SCORE_THRESHOLD and not blockers and policy == "auto_authorized":
        return f"任务形成度 {score}/100，权限已验证且无冲突，自动建立正式任务。"
    if score >= FORMATION_SCORE_THRESHOLD:
        suffix = "；".join(blocker_labels) or "等待确认后建立正式任务"
        return f"任务形成度 {score}/100，{'权限已验证' if authority_verified else '权限待确认'}；{suffix}。"
    return f"任务形成度 {score}/100，仍缺：{'、'.join(missing_labels) or '任务成立依据'}。"


def _score_task_readiness(task: dict[str, Any]) -> dict[str, Any]:
    missing: list[str] = []
    score = 0

    title = str(task.get("title") or "").strip()
    objective = str(task.get("objective") or "").strip()
    deliverable = str(task.get("deliverable") or "").strip()
    if objective or (title and title != "未命名任务"):
        score += 15
    else:
        missing.append("objective")

    if task.get("owner"):
        score += 15
    else:
        missing.append("owner")

    if task.get("deadline"):
        score += 15
    else:
        missing.append("deadline")

    constraints = _list_value(task.get("constraints"))
    acceptance_criteria = _list_value(task.get("acceptance_criteria"))
    if acceptance_criteria or constraints:
        score += min(20, 8 + len([*acceptance_criteria, *constraints]) * 3)
    else:
        missing.append("acceptance_criteria")

    if deliverable or _list_value(task.get("scope")) or _has_scope_signal(title, constraints):
        score += 10
    else:
        missing.append("scope")

    if _list_value(task.get("evidence_message_ids")):
        score += 10
    else:
        missing.append("evidence")

    if _list_value(task.get("risks")) or _list_value(task.get("dependencies")):
        score += 5
    else:
        missing.append("risk_review")

    if task.get("status") == "active":
        score += 10
    else:
        missing.append("active_status")

    if task.get("has_unresolved_conflicts"):
        score = max(0, score - 25)
        missing.append("unresolved_conflicts")

    score = min(score, 100)
    is_runnable = (
        score >= 75
        and task.get("status") == "active"
        and not task.get("has_unresolved_conflicts")
    )
    labels = [READINESS_FIELD_LABELS.get(item, item) for item in missing]
    if is_runnable:
        suffix = f"可补充：{'、'.join(labels)}。" if labels else "任务信息已基本完整。"
        summary = f"可执行性 {score}/100，{suffix}"
    else:
        summary = f"可执行性 {score}/100，仍缺：{'、'.join(labels) or '关键字段'}。"

    return {
        "score": score,
        "missing_fields": missing,
        "summary": summary,
        "is_runnable": is_runnable,
    }


def _has_scope_signal(title: str, constraints: list[str]) -> bool:
    text = " ".join([title, *constraints])
    return bool(
        re.search(
            r"(产出|输出|交付|清单|报告|方案|草稿|测试|用例|覆盖|范围|页面|接口|数据|口径|步骤|格式)",
            text,
            re.I,
        )
    )


def _build_task_description(task: dict[str, Any]) -> str:
    parts = [str(task.get("title") or "未命名任务")]
    if task.get("objective"):
        parts.append(f"目标：{task['objective']}")
    if task.get("deliverable"):
        parts.append(f"交付物：{task['deliverable']}")
    if task.get("owner"):
        parts.append(f"负责人：{task['owner']}")
    if task.get("deadline"):
        parts.append(f"截止时间：{task['deadline']}")
    if task.get("scope"):
        parts.append(f"范围：{'；'.join(task['scope'])}")
    if task.get("inputs"):
        parts.append(f"输入：{'；'.join(task['inputs'])}")
    if task.get("execution_steps"):
        parts.append(f"步骤：{'；'.join(task['execution_steps'])}")
    if task.get("acceptance_criteria"):
        parts.append(f"验收：{'；'.join(task['acceptance_criteria'])}")
    if task.get("constraints"):
        parts.append(f"要求：{'；'.join(task['constraints'])}")
    if task.get("dependencies"):
        parts.append(f"依赖：{'；'.join(task['dependencies'])}")
    if task.get("risks"):
        parts.append(f"风险：{'；'.join(task['risks'])}")
    return "。".join(parts)


def _build_agent_task_message(
    event: TaskEvent,
    target_agent: str | None,
    action: str,
    evidence_message_ids: list[str],
) -> str:
    description = event.task_description
    prefix = (
        f"已形成可执行任务，交给 {target_agent or 'GeneralTaskAgent'} 执行："
        if action == "create_agent_task"
        else f"当前任务信息已基本完整，建议交给 {target_agent or 'GeneralTaskAgent'} 执行。请确认是否执行："
    )

    def values(items: list[str], fallback: str = "未明确") -> str:
        return "；".join(items) if items else fallback

    requirements = _unique([*description.constraints, *description.execution_steps])
    return (
        f"{prefix}\n"
        f"- 任务：{description.title}\n"
        f"- 目标：{description.objective or description.title}\n"
        f"- 交付物：{description.deliverable or description.title}\n"
        f"- 执行者：{target_agent or 'GeneralTaskAgent'}\n"
        f"- 截止：{description.deadline or '未明确'}\n"
        f"- 范围：{values(description.scope)}\n"
        f"- 输入：{values(description.inputs)}\n"
        f"- 执行要求：{values(requirements)}\n"
        f"- 验收：{values(description.acceptance_criteria)}\n"
        f"- 依赖：{values(description.dependencies, '无明确阻塞依赖')}\n"
        f"- 风险：{values(description.risks, '暂无明确风险')}\n"
        f"- 证据：{values(evidence_message_ids, '无')}"
    )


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
