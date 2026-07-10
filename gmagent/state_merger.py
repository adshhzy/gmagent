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
MATCH_SCORE_THRESHOLD = 35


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
                "track_state": candidate.get("track_state") or candidate.get("trackState"),
                "target_task_id": candidate.get("target_task_id"),
                "task_title": candidate["event"]["task_title"],
                "event_type": candidate["event"]["event_type"],
                "proposed_fields": candidate["proposedFields"],
                "owner": candidate["event"].get("owner"),
                "participants": candidate["event"].get("participants", []),
                "deadline": candidate["event"].get("deadline"),
                "constraints": candidate["event"].get("constraints", []),
                "dependencies": candidate["event"].get("dependencies", []),
                "risks": candidate["event"].get("risks", []),
                "field_mutations": candidate["event"].get("field_mutations", []),
                "confidence": candidate["event"]["confidence"],
                "reason": candidate["reason"],
                "evidence_message_ids": candidate["event"]["evidence_message_ids"],
                "last_match_score": candidate.get("last_match_score", 0),
                "last_match_reasons": candidate.get("last_match_reasons", []),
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
                    "constraints": task.get("constraints", []),
                    "field_items": task.get("field_items", [])[-20:],
                    "has_unresolved_conflicts": task.get("has_unresolved_conflicts", False),
                    "conflicts": task.get("conflicts", []),
                    "confidence": task["confidence"],
                    "readiness_score": task.get("readiness_score", 0),
                    "missing_fields": task.get("missing_fields", []),
                    "readiness_summary": task.get("readiness_summary", ""),
                    "is_runnable": task.get("is_runnable", False),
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
            "external_action": "none",
            "internal_policy": "ignore",
            "state_effect": "none",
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
        event = TaskEvent.model_validate(candidate.get("event", {}))
        state_delta = _candidate_commit_state_delta(candidate, reason)
        meta = {
            "provider": "human",
            "model": "manual-confirm",
            "actor": actor,
        }
        task, task_changes, task_created = self._commit_event(message, event, state_delta, meta)
        resolved_candidate_ids = self._mark_related_candidates_merged(message, event, task["id"])
        if candidate_id not in resolved_candidate_ids:
            candidate["status"] = "merged"
            candidate["merged_task_id"] = task["id"]
            candidate["target_task_id"] = task["id"]
            candidate["merged_at"] = _now_iso()
            candidate["merged_message_id"] = message.id
            candidate["updated_at"] = _now_iso()
            _set_candidate_track_state(candidate, "merged_into_task")
            resolved_candidate_ids.append(candidate_id)

        candidate["confirmed_by"] = actor
        candidate["confirmed_at"] = _now_iso()
        if reason:
            candidate["confirmation_reason"] = reason

        self.metrics["committedEvents"] += 1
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
            candidate, candidate_updated, candidate_changes = self._add_candidate(
                message,
                event,
                state_delta,
                meta,
                sensitive,
            )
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
                "match_score": candidate.get("last_match_score", 0),
                "match_reasons": candidate.get("last_match_reasons", []),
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

    def _add_candidate(
        self,
        message: ChatMessage,
        event: TaskEvent,
        state_delta: StateDelta,
        meta: dict[str, Any],
        sensitive: bool,
    ) -> tuple[dict[str, Any], bool, list[dict[str, Any]]]:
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
            "event": event.model_dump(),
            "proposedFields": state_delta.affected_fields,
            "proposed_fields": state_delta.affected_fields,
            "reason": reason,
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
            if candidate.get("status") == "merged" and not (
                allow_merged_ref_match and event.task_ref_id
            ):
                continue
            if candidate.get("status") not in {"pending", "merged"}:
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
            "external_action": intent_result.gm_agent_decision.external_action,
            "internal_policy": intent_result.gm_agent_decision.internal_policy,
            "state_effect": _state_effect_from_merge_actions(merge_actions, task_effect["effect_type"]),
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
        task_id = next(
            (action.get("task_id") for action in merge_actions if action.get("task_id")),
            None,
        )
        task_record = self.tasks.get(task_id) if task_id else None
        readiness = (
            {
                "score": task_record.get("readiness_score", 0),
                "missing_fields": task_record.get("missing_fields", []),
                "summary": task_record.get("readiness_summary", ""),
                "is_runnable": task_record.get("is_runnable", False),
            }
            if task_record
            else _score_task_readiness(
                {
                    "title": primary_event.task_title if primary_event else _extract_task_title(decision.message_draft),
                    "owner": primary_event.owner if primary_event else _extract_target_agent(decision.message_draft),
                    "deadline": primary_event.deadline if primary_event else _extract_deadline(decision.message_draft),
                    "constraints": primary_event.constraints if primary_event else [],
                    "dependencies": primary_event.dependencies if primary_event else [],
                    "risks": primary_event.risks if primary_event else [],
                    "evidence_message_ids": list(existing_evidence),
                    "status": "active",
                }
            )
        )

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
            "readiness_score": readiness["score"],
            "missing_fields": readiness["missing_fields"],
            "readiness_summary": readiness["summary"],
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
        "target_task_id": action.get("target_task_id"),
        "match_score": action.get("match_score", 0),
        "match_reasons": action.get("match_reasons") or [],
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

    for field_name in [
        "title",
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


def _diff_candidate_event_records(
    before_event: dict[str, Any],
    after_event: dict[str, Any],
) -> list[dict[str, Any]]:
    changes: list[dict[str, Any]] = []

    scalar_fields = {
        "task_title": "title",
        "owner": "owner",
        "deadline": "deadline",
    }
    for event_field, field_name in scalar_fields.items():
        before_value = before_event.get(event_field)
        after_value = after_event.get(event_field)
        if before_value != after_value and after_value:
            changes.append(_change_item(field_name, before_value, after_value, "propose"))

    for field_name in [
        "participants",
        "constraints",
        "dependencies",
        "risks",
        "evidence_message_ids",
    ]:
        before_values = _list_value(before_event.get(field_name))
        after_values = _list_value(after_event.get(field_name))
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


def _candidate_match_score(
    candidate: dict[str, Any],
    message: ChatMessage,
    event: TaskEvent,
) -> tuple[int, list[str]]:
    candidate_event = candidate.get("event", {})
    score = 0
    reasons: list[str] = []

    if _candidate_ref_matches(candidate, candidate_event, event.task_ref_id):
        score += 100
        reasons.append("task_ref_id")

    event_title = _normalize_title(event.task_title)
    candidate_title = _normalize_title(candidate_event.get("task_title", ""))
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
        *(_list_value(candidate_event.get("participants"))),
        *([candidate_event.get("owner")] if candidate_event.get("owner") else []),
    }
    people_overlap = {person for person in event_people & candidate_people if person}
    if people_overlap:
        score += min(12, 5 + len(people_overlap) * 3)
        reasons.append("participant_overlap")

    if event.owner and event.owner == candidate_event.get("owner"):
        score += 10
        reasons.append("same_owner")
    if event.deadline and event.deadline == candidate_event.get("deadline"):
        score += 5
        reasons.append("same_deadline")

    if candidate.get("target_task_id") and event.task_ref_id == candidate.get("target_task_id"):
        score += 35
        reasons.append("target_task_ref")
    if candidate.get("merged_task_id") and event.task_ref_id == candidate.get("merged_task_id"):
        score += 35
        reasons.append("merged_task_ref")

    if candidate.get("status") == "merged" and "task_ref_id" not in reasons:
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

    merged["field_mutations"] = _merge_field_mutation_records(
        merged.get("field_mutations"),
        incoming.get("field_mutations"),
    )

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


FACT_LIST_FIELDS = ("constraints", "dependencies", "risks")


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
                    "value": value,
                    "target_fact_ids": [],
                    "reason": "legacy list value converted to active fact",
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
    return _unique([
        str(fact.get("value") or "")
        for fact in facts
        if fact.get("status") == "active" and fact.get("field") == field_name
    ])


def _find_active_fact_conflicts(facts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for fact in facts:
        if fact.get("status") != "active":
            continue
        key = (str(fact.get("field") or ""), str(fact.get("semantic_key") or ""))
        groups.setdefault(key, []).append(fact)

    conflicts: list[dict[str, Any]] = []
    for (field_name, semantic_key), items in groups.items():
        values = _unique([str(item.get("value") or "") for item in items])
        if len(values) <= 1:
            continue
        conflicts.append(
            {
                "field": field_name,
                "semantic_key": semantic_key,
                "fact_ids": [str(item.get("id")) for item in items],
                "values": values,
            }
        )
    return conflicts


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
        "field_items": [],
        "has_unresolved_conflicts": False,
        "conflicts": [],
        "evidence_message_ids": [],
        "confidence": 0,
        "readiness_score": 0,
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
                "state_delta": state_delta.model_dump(),
                "confidence": event.confidence,
                "source": meta.get("provider", "unknown"),
                "model": meta.get("model"),
            },
        ],
    }
    if event.event_type == "block":
        next_task["status"] = "blocked"
    elif event.event_type == "unblock":
        next_task["status"] = "active"
    elif event.event_type == "cancel":
        next_task["status"] = "cancelled"
    elif event.event_type == "priority_change":
        next_task["priority"] = "high"

    conflicts = _find_active_fact_conflicts(field_items)
    next_task["conflicts"] = conflicts
    next_task["has_unresolved_conflicts"] = bool(conflicts)

    readiness = _score_task_readiness(next_task)
    next_task["readiness_score"] = readiness["score"]
    next_task["missing_fields"] = readiness["missing_fields"]
    next_task["readiness_summary"] = readiness["summary"]
    next_task["is_runnable"] = readiness["is_runnable"]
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


def _score_task_readiness(task: dict[str, Any]) -> dict[str, Any]:
    missing: list[str] = []
    score = 0

    title = str(task.get("title") or "").strip()
    if title and title != "未命名任务":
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
    if constraints:
        score += min(20, 8 + len(constraints) * 3)
    else:
        missing.append("acceptance_criteria")

    if _has_scope_signal(title, constraints):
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
