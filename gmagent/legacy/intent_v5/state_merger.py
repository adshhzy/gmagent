from __future__ import annotations

import copy
import re
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from ...execution_intent import is_natural_task_execution_commitment
from .goal_orchestration import (
    MAX_ACTION_PLANS,
    MAX_GOAL_TRACKS,
    build_goal_state_summary,
    merge_message_acts,
)
from ...group_member_policy import (
    actor_references,
    has_configured_agent,
    resolve_agent_for_capabilities,
    resolve_agent_reference,
    resolve_human_reference,
)
from ...pre_filter import has_explicit_agent_handoff
from ...interaction_policy import (
    is_explicit_ownership_request_text,
    is_goal_inquiry_text,
    is_internal_work_state_inquiry_text,
)
from ...read_only_assistance import decide_read_only_assistance
from ...policy_verdict import (
    enforce_policy_verdict,
    enforce_policy_verdict_on_records,
)
from ...semantic_policy import (
    classify_work_domains,
    has_bundle_marker,
    looks_like_composite_bundle,
    looks_like_task_deferral,
    message_expresses_plan_replacement,
    normalize_semantic_text,
    scalar_is_grounded,
    semantic_anchor_is_shared,
)
from ...task_readiness import score_task_readiness
from ...task_capabilities import (
    TASK_KIND_CAPABILITY_PROFILE_VERSION,
    capability_requirements_for_task_kind,
)
from .formation_policy import (
    FormationPolicyInput,
    compile_formation_verdict,
)
from .work_stream import project_work_streams
from ...schema import (
    ChatMessage,
    CollaborationIntent,
    GmAgentDecision,
    IntentResult,
    StateDelta,
    TaskEvent,
    canonical_task_affected_field,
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
MAX_GOAL_ATTEMPTS = 160
MAX_GOAL_DIAGNOSES = 160
MAX_GOAL_INQUIRIES = 160
MAX_INTERVENTION_OBLIGATIONS = 160

SENSITIVE_FIELDS = {"owner", "deadline", "scope", "approval", "status"}
SENSITIVE_EVENTS = {"cancel", "assign", "deadline_change", "approval_required", "split", "merge"}
MATCH_SCORE_THRESHOLD = 35
FORMATION_SCORE_THRESHOLD = 75
FORMATION_POLICIES = {"manual", "assisted", "auto_authorized"}

# Agent-task planning is revisioned.  Planning a revision must not sever the
# identity between the source track/task and its envelope: later chat evidence
# should refresh the same envelope and let the dispatcher supersede the old
# plan, instead of creating a second logical task.
REFRESHABLE_AGENT_TASK_STATUSES = {
    "pending_human_confirmation",
    "ready_to_plan",
    "planning",
    "planned",
    "planning_blocked",
    "awaiting_dispatch_authorization",
    "ready_to_dispatch",
    "dispatching",
    "dispatched",
    "running",
    "dispatch_failed",
}


@dataclass
class TaskStateStore:
    messages: list[dict[str, Any]] = field(default_factory=list)
    tasks: dict[str, dict[str, Any]] = field(default_factory=dict)
    candidates: list[dict[str, Any]] = field(default_factory=list)
    decisions: list[dict[str, Any]] = field(default_factory=list)
    llm_calls: list[dict[str, Any]] = field(default_factory=list)
    agent_tasks: list[dict[str, Any]] = field(default_factory=list)
    goal_tracks: list[dict[str, Any]] = field(default_factory=list)
    action_plans: list[dict[str, Any]] = field(default_factory=list)
    goal_attempts: list[dict[str, Any]] = field(default_factory=list)
    goal_diagnoses: list[dict[str, Any]] = field(default_factory=list)
    goal_inquiries: list[dict[str, Any]] = field(default_factory=list)
    intervention_obligations: list[dict[str, Any]] = field(default_factory=list)
    canonical_work_projections: dict[str, dict[str, Any]] = field(
        default_factory=dict
    )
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
        self.goal_tracks.clear()
        self.action_plans.clear()
        self.goal_attempts.clear()
        self.goal_diagnoses.clear()
        self.goal_inquiries.clear()
        self.intervention_obligations.clear()
        self.canonical_work_projections.clear()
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

    def restore(self, snapshot: dict[str, Any] | None) -> None:
        """Restore a persisted snapshot without replaying messages through the LLM."""
        data = snapshot if isinstance(snapshot, dict) else {}
        self.messages = copy.deepcopy(data.get("messages") or [])[-MAX_MESSAGES:]
        self.tasks = {
            str(item["id"]): copy.deepcopy(item)
            for item in (data.get("tasks") or [])
            if isinstance(item, dict) and item.get("id")
        }
        self.candidates = copy.deepcopy(data.get("candidates") or [])[-MAX_CANDIDATES:]
        self.decisions = copy.deepcopy(data.get("decisions") or [])[-MAX_DECISIONS:]
        self.llm_calls = copy.deepcopy(
            data.get("llmCalls") or data.get("llm_calls") or []
        )[-MAX_LLM_CALLS:]
        self.agent_tasks = copy.deepcopy(
            data.get("agentTasks") or data.get("agent_tasks") or []
        )[-MAX_AGENT_TASKS:]
        self.goal_tracks = copy.deepcopy(
            data.get("goalTracks") or data.get("goal_tracks") or []
        )[-MAX_GOAL_TRACKS:]
        self.action_plans = copy.deepcopy(
            data.get("actionPlans") or data.get("action_plans") or []
        )[-MAX_ACTION_PLANS:]
        self.goal_attempts = copy.deepcopy(
            data.get("goalAttempts") or data.get("goal_attempts") or []
        )[-MAX_GOAL_ATTEMPTS:]
        self.goal_diagnoses = copy.deepcopy(
            data.get("goalDiagnoses") or data.get("goal_diagnoses") or []
        )[-MAX_GOAL_DIAGNOSES:]
        self.goal_inquiries = copy.deepcopy(
            data.get("goalInquiries") or data.get("goal_inquiries") or []
        )[-MAX_GOAL_INQUIRIES:]
        self.intervention_obligations = copy.deepcopy(
            data.get("interventionObligations")
            or data.get("intervention_obligations")
            or []
        )[-MAX_INTERVENTION_OBLIGATIONS:]
        persisted_canonical = (
            data.get("canonicalWorkProjections")
            or data.get("canonical_work_projections")
            or {}
        )
        self.canonical_work_projections = (
            copy.deepcopy(persisted_canonical)
            if isinstance(persisted_canonical, dict)
            else {}
        )
        persisted_members = data.get("groupMembers") or data.get("group_members")
        if isinstance(persisted_members, list):
            self.group_members = copy.deepcopy(persisted_members)
        default_metrics = {
            "totalMessages": 0,
            "analyzedMessages": 0,
            "skippedMessages": 0,
            "committedEvents": 0,
            "candidateEvents": 0,
            "ignoredEvents": 0,
            "autoPromotedTasks": 0,
            "manualPromotedTasks": 0,
        }
        persisted_metrics = data.get("metrics") if isinstance(data.get("metrics"), dict) else {}
        self.metrics = {
            key: int(persisted_metrics.get(key, value) or 0)
            for key, value in default_metrics.items()
        }
        self._normalize_restored_guided_plans()
        # Older persisted snapshots predate the unified work-intent identity.
        # Backfill stable IDs on restore without replaying chat or guessing a
        # new Goal/Candidate binding from stale messages.
        self._reconcile_restored_work_intent_ids()
        self._reconcile_agent_task_invariants()

    def add_message(self, message: ChatMessage) -> None:
        self.metrics["totalMessages"] += 1
        self.messages.append(message.model_dump(by_alias=True))
        if len(self.messages) > MAX_MESSAGES:
            del self.messages[: len(self.messages) - MAX_MESSAGES]

    def _reconcile_restored_work_intent_ids(self) -> None:
        """Backfill identity fields while preserving ambiguous old lineage."""

        _reconcile_work_intent_projections(
            self.goal_tracks,
            self.candidates,
            self.tasks,
            message_id="__restore__",
        )
        candidate_by_id = {
            str(item.get("id") or ""): item
            for item in self.candidates
            if isinstance(item, dict) and item.get("id")
        }
        for agent_task in self.agent_tasks:
            if not isinstance(agent_task, dict):
                continue
            source_candidate = candidate_by_id.get(str(
                agent_task.get("source_candidate_id")
                or agent_task.get("candidate_id")
                or ""
            ))
            source_task = self.tasks.get(str(
                agent_task.get("source_task_id")
                or agent_task.get("task_id")
                or ""
            ))
            source_goal = next((
                goal for goal in self.goal_tracks
                if str(goal.get("id") or "") == str(
                    agent_task.get("source_goal_id") or ""
                )
            ), None)
            inherited = next((
                str(record.get("work_intent_id") or "").strip()
                for record in (source_candidate, source_task, source_goal)
                if isinstance(record, dict)
                and str(record.get("work_intent_id") or "").strip()
            ), "")
            if inherited:
                _adopt_work_intent_id(agent_task, inherited)
            else:
                agent_task.setdefault(
                    "work_intent_id",
                    f"work_intent_{agent_task.get('id')}",
                )

    def get_recent_messages(self, limit: int = 20) -> list[dict[str, Any]]:
        active = [
            item
            for item in self.messages
            if str((item.get("metadata") or {}).get("lifecycleStatus") or "active")
            == "active"
        ]
        return active[-limit:]

    def build_goal_state_summary(
        self,
        *,
        query_text: str | None = None,
        limit: int = 12,
    ) -> dict[str, Any]:
        return build_goal_state_summary(
            self.goal_tracks,
            query_text=query_text,
            limit=limit,
        )

    def get_unresolved_candidates(
        self,
        limit: int = 5,
        *,
        include_recent_ignored: bool = False,
        query_text: str | None = None,
    ) -> list[dict[str, Any]]:
        candidates: list[tuple[float, int, dict[str, Any]]] = []
        for index, candidate in enumerate(self.candidates):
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
                # A child Candidate keeps its creation lineage inside the
                # stored event (child_work + new_intent), while the Candidate
                # record owns its runtime identity.  Expose that runtime ID to
                # the model without corrupting the replayable event.
                "link_type": "candidate",
                "link_id": candidate["id"],
                "work_relation": candidate.get("work_relation", "same_work"),
                "parent_link_type": candidate.get("parent_link_type"),
                "parent_link_id": candidate.get("parent_link_id"),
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
            relevance = _prompt_context_relevance(
                query_text,
                description,
                extra_values=[
                    candidate.get("message_id"),
                    candidate.get("target_task_id"),
                ],
            )
            candidates.append((relevance, index, compact_candidate))
        if query_text:
            candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
            return [item[2] for item in candidates[:limit]]
        return [item[2] for item in candidates[-limit:]]

    def build_state_summary(
        self,
        *,
        query_text: str | None = None,
        limit: int = 4,
    ) -> dict[str, Any]:
        ranked_tasks: list[tuple[float, int, dict[str, Any]]] = []
        all_tasks = list(self.tasks.values())
        for index, task in enumerate(all_tasks):
            relevance = _prompt_context_relevance(query_text, task)
            ranked_tasks.append((relevance, index, task))
        if query_text:
            ranked_tasks.sort(key=lambda item: (item[0], item[1]), reverse=True)
            selected_tasks = [item[2] for item in ranked_tasks[:limit]]
        else:
            selected_tasks = all_tasks
        return {
            "task_index": [
                {
                    "id": task["id"],
                    "title": task.get("title") or "未命名任务",
                    "status": task.get("status") or "active",
                    "owner": task.get("owner"),
                }
                for task in all_tasks[-20:]
            ],
            "tasks": [
                {
                    "id": task["id"],
                    "title": task.get("title") or "未命名任务",
                    "objective": task.get("objective"),
                    "deliverable": task.get("deliverable"),
                    "status": task.get("status") or "active",
                    "owner": task.get("owner"),
                    "participants": task.get("participants", []),
                    "deadline": task.get("deadline"),
                    "priority": task.get("priority", "normal"),
                    "scope": task.get("scope", []),
                    "inputs": task.get("inputs", []),
                    "execution_steps": task.get("execution_steps", []),
                    "user_execution_plan": task.get("user_execution_plan"),
                    "acceptance_criteria": task.get("acceptance_criteria", []),
                    "risks": task.get("risks", []),
                    "dependencies": task.get("dependencies", []),
                    "constraints": task.get("constraints", []),
                    "field_items": [
                        _compact_task_fact(item)
                        for item in _prompt_field_items(task, compact=bool(query_text))
                        if isinstance(item, dict)
                    ],
                    "has_unresolved_conflicts": task.get("has_unresolved_conflicts", False),
                    "conflicts": task.get("conflicts", []),
                    "confidence": task.get("confidence", 0.0),
                    "readiness_score": task.get("readiness_score", 0),
                    "spec_readiness_score": task.get("spec_readiness_score", task.get("readiness_score", 0)),
                    "suggestion_ready": task.get("suggestion_ready", task.get("is_runnable", False)),
                    "dispatch_ready": task.get("dispatch_ready", task.get("is_runnable", False)),
                    "authorization_status": task.get("authorization_status", "verified"),
                    "missing_fields": task.get("missing_fields", []),
                    "readiness_summary": task.get("readiness_summary", ""),
                    "is_runnable": task.get("is_runnable", False),
                    "last_event": (
                        task.get("history", [])[-1].get("event_type")
                        if task.get("history")
                        else None
                    ),
                }
                for task in selected_tasks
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
                    _merge_candidate_event(
                        candidate["event"],
                        event,
                        message,
                        authority_verified=_author_can_form_task(
                            message,
                            event,
                            event,
                            self.group_members,
                        ),
                    )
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
        native_v5_policy_owned = bool(
            str(meta.get("semantic_contract_version") or "").startswith("5.")
            and meta.get("action_authority") == "deterministic_policy"
            and isinstance(meta.get("policy_verdict"), dict)
        )
        if native_v5_policy_owned:
            # V5 has already crossed its sole action-authority boundary.  The
            # lifecycle adapter consumes that verdict; it must not temporarily
            # rewrite it before AgentTask materialization.
            enforce_policy_verdict(normalized, meta["policy_verdict"])
        read_only_assistance = decide_read_only_assistance(
            normalized,
            group_members=self.group_members,
            mentions=list(message.mentions),
            author=message.author,
        )
        merge_actions: list[dict[str, Any]] = []
        meta.setdefault("llm_call_id", _new_id("llm"))
        meta.setdefault("agent_task_record_action", "none")

        self.metrics["analyzedMessages"] += 1

        _project_confirmed_exact_goal_facts_before_task_merge(
            normalized,
            goal_tracks=self.goal_tracks,
            message=message,
        )

        for event_index, event in enumerate(normalized.task_events):
            merge_actions.append(self._merge_event(
                message,
                event,
                _event_state_delta(event),
                meta,
                normalized.gm_agent_decision,
                event_index=event_index,
            ))

        goal_result = merge_message_acts(
            goal_tracks=self.goal_tracks,
            action_plans=self.action_plans,
            goal_attempts=self.goal_attempts,
            goal_diagnoses=self.goal_diagnoses,
            goal_inquiries=self.goal_inquiries,
            message=message,
            intent_result=normalized,
            task_merge_actions=merge_actions,
            group_members=self.group_members,
            message_history=self.messages,
            gm_read_only_assistance_authorized=(
                read_only_assistance is not None
            ),
            derive_task_act_fallback=not native_v5_policy_owned,
        )
        reconciled_work_intent_ids = _reconcile_work_intent_projections(
            self.goal_tracks,
            self.candidates,
            self.tasks,
            message_id=message.id,
        )
        if reconciled_work_intent_ids:
            meta["reconciled_work_intent_ids"] = reconciled_work_intent_ids
            for candidate in self.candidates:
                if str(candidate.get("work_intent_id") or "") in set(
                    reconciled_work_intent_ids
                ):
                    self._refresh_agent_tasks_for_candidate(candidate, message)
        reconciled_goal_ids = _reconcile_goal_candidate_lifecycle(
            self.goal_tracks,
            self.candidates,
            message_id=message.id,
        )
        if reconciled_goal_ids:
            meta["reconciled_goal_candidate_lifecycle_ids"] = (
                reconciled_goal_ids
            )
        safety_projection = self.enforce_execution_safety_invariants(
            reason="post_merge_pre_effect",
        )
        if safety_projection["changed_record_ids"]:
            meta["execution_safety_projection"] = safety_projection

        if not normalized.task_events:
            self.metrics["ignoredEvents"] += 1

        _apply_read_only_assistance_policy(
            directive=read_only_assistance,
            goal_result=goal_result,
            action_plans=self.action_plans,
            message=message,
            meta=meta,
        )
        if not native_v5_policy_owned:
            self._reconcile_post_merge_conflict_action(
                normalized, merge_actions, meta
            )
            if "model_execution_decision" in meta:
                _suppress_goal_execution_without_model_authorization(
                    normalized.execution_decision,
                    goal_result,
                    self.goal_tracks,
                    message,
                    meta,
                    group_members=self.group_members,
                )
            _suppress_goal_work_for_blocking_decision(
                normalized.gm_agent_decision,
                goal_result,
                self.goal_tracks,
                meta,
            )
            self._apply_intervention_dispatch_state(
                message,
                normalized,
                merge_actions,
                meta,
            )
        else:
            meta["legacy_action_mutators"] = {
                "executed": False,
                "reason": "v5_policy_verdict_is_immutable",
            }
        # V5 has a single durable execution path: TaskDelta -> Task ->
        # AgentTask.  The legacy Goal bridge is intentionally bypassed here;
        # allowing it to run first can consume the execution decision without
        # materialising the canonical AgentTask envelope used by Dispatcher.
        # Non-task conversational acts may still be projected to Goal state,
        # but they never own a V5 TaskDelta's initial execution.
        if native_v5_policy_owned:
            agent_task = None
            goal_owns_initial_execution = False
        else:
            agent_task = self._record_goal_agent_task_if_requested(
                message,
                normalized,
                meta,
                goal_result,
            )
            goal_owns_initial_execution = _goal_action_owns_initial_execution(
                goal_result
            )
        projected_task_ids = _unique([
            str(action.get("task_id") or action.get("target_task_id") or "")
            for action in merge_actions
            if isinstance(action, dict)
            and (action.get("task_id") or action.get("target_task_id"))
        ])
        if agent_task is None and goal_owns_initial_execution:
            _bind_direct_goal_execution_to_task(
                self.tasks,
                merge_actions,
                goal_result,
            )
        has_existing_goal_execution = bool(
            len(projected_task_ids) == 1
            and isinstance(self.tasks.get(projected_task_ids[0]), dict)
            and self._task_has_canonical_goal_execution(
                self.tasks[projected_task_ids[0]]
            )
        )
        can_project_to_agent_task = bool(
            agent_task is None
            and len(projected_task_ids) == 1
            and projected_task_ids[0] in self.tasks
            and normalized.gm_agent_decision.action
            in {"create_agent_task", "suggest_agent_task"}
            and (
                goal_owns_initial_execution
                or has_existing_goal_execution
            )
        )
        if native_v5_policy_owned:
            meta["agent_task_branch_trace"] = {
                "goal_bridge_returned": agent_task is not None,
                "goal_owns_initial_execution": goal_owns_initial_execution,
                "projected_task_ids": projected_task_ids,
                "can_project_goal_execution": can_project_to_agent_task,
                "policy_action": normalized.gm_agent_decision.action,
            }
        if can_project_to_agent_task:
            # A transient/read-only Goal can execute without materializing a
            # durable AgentTask.  Once the same observation has formed exactly
            # one formal Task, however, AgentTask is the canonical execution
            # envelope: it is what the planner, Dispatcher, task UI and replay
            # logic all consume.  Project the Goal command into that envelope
            # instead of leaving a user-facing ``create_agent_task`` verdict
            # with no persisted AgentTask behind it.
            meta["allow_goal_execution_agent_task_projection"] = True
            meta["goal_execution_target_agent"] = (
                _goal_execution_target_agent(goal_result)
            )
            agent_task = self._record_agent_task_if_ready(
                message,
                normalized,
                meta,
                merge_actions,
            )
            if agent_task is not None:
                _project_goal_execution_to_agent_task(
                    tasks=self.tasks,
                    goals=self.goal_tracks,
                    merge_actions=merge_actions,
                    goal_result=goal_result,
                    agent_task=agent_task,
                    meta=meta,
                )
        if agent_task is None and goal_owns_initial_execution:
            # No formal durable envelope was produced.  The Goal command
            # remains the sole execution authority, so do not create a
            # duplicate AgentTask for a one-shot action.
            meta["agent_task_record_action"] = (
                "suppressed_by_goal_execution"
            )
            meta["agent_task_projection_suppressed"] = {
                "reason": "goal_action_plan_has_initial_execution_command",
                "message_id": message.id,
            }
        elif agent_task is None:
            agent_decision_before_projection = copy.deepcopy(
                normalized.gm_agent_decision
            )
            planning_root_indexes = _selected_system_planning_root_indexes(
                meta,
                len(normalized.task_events),
            )
            primary_agent_event_index = _select_primary_agent_task_event_index(
                normalized.task_events,
                preferred_indexes=planning_root_indexes,
            )
            per_delta_targets = meta.get("suggested_target_agents_by_delta")
            if (
                isinstance(per_delta_targets, dict)
                and primary_agent_event_index is not None
            ):
                primary_target = str(
                    per_delta_targets.get(str(primary_agent_event_index)) or ""
                ).strip()
                if primary_target:
                    meta["suggested_target_agent"] = primary_target
            agent_task = self._record_agent_task_if_ready(
                message,
                normalized,
                meta,
                merge_actions,
            )
            if native_v5_policy_owned:
                meta["agent_task_branch_trace"].update({
                    "formal_envelope_attempted": True,
                    "formal_envelope_created": agent_task is not None,
                    "record_action": meta.get("agent_task_record_action"),
                })
            sibling_agent_tasks: list[dict[str, Any]] = []
            if (
                agent_task is not None
                and agent_decision_before_projection.action
                in {"create_agent_task", "suggest_agent_task"}
                and len(normalized.task_events) > 1
            ):
                for event_index, event in enumerate(normalized.task_events):
                    if event_index == primary_agent_event_index:
                        continue
                    if (
                        planning_root_indexes is not None
                        and event_index not in planning_root_indexes
                    ):
                        continue
                    sibling_result = normalized.model_copy(deep=True)
                    sibling_result.task_events = [event.model_copy(deep=True)]
                    sibling_result.gm_agent_decision = copy.deepcopy(
                        agent_decision_before_projection
                    )
                    sibling_meta = copy.deepcopy(meta)
                    sibling_meta.pop("system_planning_root_selection", None)
                    # The sibling result is re-indexed to delta 0, while the
                    # policy verdict and authorization ledger retain indexes
                    # from the original unified observation.
                    sibling_meta["policy_delta_index_override"] = event_index
                    for key in (
                        "agent_task_id",
                        "agent_task_record_action",
                        "agent_task_gate",
                    ):
                        sibling_meta.pop(key, None)
                    suggested_agent = _suggested_agent_for_event(
                        event,
                        self.group_members,
                    )
                    per_delta_targets = meta.get(
                        "suggested_target_agents_by_delta"
                    )
                    if isinstance(per_delta_targets, dict):
                        suggested_agent = str(
                            per_delta_targets.get(str(event_index))
                            or suggested_agent
                            or ""
                        ).strip() or None
                    if suggested_agent:
                        sibling_meta["suggested_target_agent"] = suggested_agent
                    sibling_task = self._record_agent_task_if_ready(
                        message,
                        sibling_result,
                        sibling_meta,
                        [merge_actions[event_index]],
                    )
                    if sibling_task is not None:
                        sibling_agent_tasks.append(sibling_task)
            if sibling_agent_tasks:
                meta["agent_task_ids"] = _unique([
                    str(agent_task.get("id") or ""),
                    *[str(item.get("id") or "") for item in sibling_agent_tasks],
                ])
                meta["agent_task_record_action"] = "multi_event_created"
        reconciled_agent_task_ids = self._reconcile_agent_task_invariants()
        if reconciled_agent_task_ids:
            meta["reconciled_agent_task_ids"] = reconciled_agent_task_ids
        if not native_v5_policy_owned:
            _arbitrate_goal_interactions(
                message=message,
                intent_result=normalized,
                goal_result=goal_result,
                recent_decisions=self.decisions,
                meta=meta,
            )
        policy_verdict = (
            meta.get("policy_verdict")
            if isinstance(meta.get("policy_verdict"), dict)
            and meta.get("action_authority") == "deterministic_policy"
            else None
        )
        if policy_verdict is not None:
            # Goal and legacy lifecycle adapters may propose effects, but they
            # cannot rewrite the already-compiled native outward action.
            enforce_policy_verdict(normalized, policy_verdict)
        decision = self._record_gm_decision(message, normalized, meta, merge_actions)
        llm_call = self._record_llm_call(message, normalized, meta, merge_actions)
        _project_goal_action_plan(
            decision=decision,
            llm_call=llm_call,
            goal_result=goal_result,
        )
        if policy_verdict is not None:
            enforce_policy_verdict_on_records(
                decision,
                llm_call,
                policy_verdict,
            )
        return {
            "intent": normalized.model_dump(),
            "mergeActions": merge_actions,
            "merge_actions": merge_actions,
            "decision": decision,
            "agentTask": agent_task,
            "agent_task": agent_task,
            "llmCall": llm_call,
            "llm_call": llm_call,
            **goal_result,
        }

    def enforce_execution_safety_invariants(
        self,
        *,
        reason: str = "state_reconciliation",
    ) -> dict[str, Any]:
        """Fail closed when stored work contains unresolved conflicts.

        Readiness is a derived projection. No later enrichment, Goal bridge or
        AgentTask refresh may turn a conflicted work item back into runnable
        state. The operation is semantic-free and idempotent, so it can run
        before effect creation and again after canonical reducer projection.
        """

        changed: list[str] = []
        conflicted_candidate_ids: set[str] = set()
        conflicted_task_ids: set[str] = set()
        conflicted_work_intent_ids: set[str] = set()

        for record_type, records in (
            ("candidate", self.candidates),
            ("task", list(self.tasks.values())),
        ):
            for record in records:
                if not isinstance(record, dict):
                    continue
                record_id = str(record.get("id") or "")
                if not record.get("has_unresolved_conflicts"):
                    continue
                if record_type == "candidate":
                    conflicted_candidate_ids.add(record_id)
                else:
                    conflicted_task_ids.add(record_id)
                work_intent_id = str(record.get("work_intent_id") or "")
                if work_intent_id:
                    conflicted_work_intent_ids.add(work_intent_id)
                before = (
                    bool(record.get("is_runnable")),
                    bool(record.get("suggestion_ready")),
                    bool(record.get("dispatch_ready")),
                )
                record["is_runnable"] = False
                record["suggestion_ready"] = False
                record["dispatch_ready"] = False
                record["missing_fields"] = _unique([
                    *record.get("missing_fields", []),
                    "unresolved_conflicts",
                ])
                record["readiness_summary"] = (
                    "存在未解决的互斥事实；冲突解决前不可建议、规划或派发。"
                )
                record["execution_blocker"] = "unresolved_conflicts"
                if any(before):
                    changed.append(f"{record_type}:{record_id}")

        pre_dispatch_statuses = {
            "pending_human_confirmation",
            "ready_to_plan",
            "planning",
            "planned",
            "planning_blocked",
            "awaiting_dispatch_authorization",
            "ready_to_dispatch",
            "dispatching",
        }
        for agent_task in self.agent_tasks:
            if not isinstance(agent_task, dict):
                continue
            source_conflicted = bool(
                str(agent_task.get("source_track_id") or "")
                in conflicted_candidate_ids
                or str(agent_task.get("source_candidate_id") or "")
                in conflicted_candidate_ids
                or str(agent_task.get("source_task_id") or "")
                in conflicted_task_ids
                or str(agent_task.get("work_intent_id") or "")
                in conflicted_work_intent_ids
            )
            agent_task_id = str(agent_task.get("id") or "")
            if source_conflicted:
                before = (
                    str(agent_task.get("status") or ""),
                    bool(agent_task.get("planning_ready")),
                    bool(agent_task.get("suggestion_ready")),
                    bool(agent_task.get("dispatch_ready")),
                )
                current_status = str(agent_task.get("status") or "")
                if current_status in pre_dispatch_statuses:
                    if current_status != "planning_blocked":
                        agent_task["pre_conflict_status"] = current_status
                    agent_task["status"] = "planning_blocked"
                agent_task["planning_ready"] = False
                agent_task["suggestion_ready"] = False
                agent_task["dispatch_ready"] = False
                agent_task["blocking_reason"] = "source_has_unresolved_conflicts"
                agent_task["blocked_by_conflict"] = True
                after = (
                    str(agent_task.get("status") or ""),
                    bool(agent_task.get("planning_ready")),
                    bool(agent_task.get("suggestion_ready")),
                    bool(agent_task.get("dispatch_ready")),
                )
                if before != after:
                    changed.append(f"agent_task:{agent_task_id}")
            elif agent_task.get("blocked_by_conflict"):
                prior = str(agent_task.pop("pre_conflict_status", "") or "")
                if str(agent_task.get("status") or "") == "planning_blocked":
                    agent_task["status"] = prior or "ready_to_plan"
                agent_task.pop("blocking_reason", None)
                agent_task["blocked_by_conflict"] = False
                changed.append(f"agent_task:{agent_task_id}")

        return {
            "reason": reason,
            "changed_record_ids": _unique(changed),
            "conflicted_candidate_ids": sorted(conflicted_candidate_ids),
            "conflicted_task_ids": sorted(conflicted_task_ids),
            "conflicted_work_intent_ids": sorted(conflicted_work_intent_ids),
        }

    def _record_goal_agent_task_if_requested(
        self,
        message: ChatMessage,
        intent_result: IntentResult,
        meta: dict[str, Any],
        goal_result: dict[str, Any],
    ) -> dict[str, Any] | None:
        """Bridge actionable Goal plans into the existing AgentTask/DAG pipeline."""
        lifecycle_task = self._reconcile_goal_agent_task_lifecycle(
            message,
            goal_result,
        )
        plan = goal_result.get("actionPlan") or goal_result.get("action_plan")
        if not isinstance(plan, dict):
            return lifecycle_task
        requests = [
            item
            for item in plan.get("effective_planning_requests") or []
            if isinstance(item, dict)
        ]
        if not requests:
            if lifecycle_task is not None:
                meta["agent_task_id"] = lifecycle_task.get("id")
                meta["agent_task_record_action"] = "lifecycle_updated"
            return lifecycle_task
        request = requests[-1]
        goal_id = str(request.get("goal_id") or "")
        goal = next(
            (
                item
                for item in self.goal_tracks
                if str(item.get("id") or "") == goal_id
            ),
            None,
        )
        if goal is None:
            return lifecycle_task

        now = _now_iso()
        objective = str(
            request.get("objective") or goal.get("goal") or message.text
        ).strip()
        facts = goal.get("facts") if isinstance(goal.get("facts"), dict) else {}
        deliverable = str(facts.get("deliverable") or "").strip()
        if not deliverable:
            deliverable = (
                "覆盖目标范围、逐项给出结论与依据的报告"
                if re.search(r"(报告|简报|总结|汇总)", objective, re.I)
                else "完成目标并提供可核验的结果"
            )
        evidence_ids = _unique([
            *request.get("evidence_message_ids", []),
            *goal.get("evidence_message_ids", []),
            message.id,
        ])
        recommended_team = [
            copy.deepcopy(item)
            for item in request.get("recommended_team") or []
            if isinstance(item, dict)
        ]
        team_names = _unique([
            str(item.get("name") or item.get("id") or "")
            for item in recommended_team
        ])
        constraints = _unique([
            *[
                str(value)
                for key, value in facts.items()
                if str(value or "").strip()
                and (
                    str(key).startswith("requirement")
                    or str(key) in {"format", "scope", "constraints"}
                )
            ],
            "执行图必须无环、依赖完整，且每个节点只能分配给能力匹配的可用 Agent",
        ])
        acceptance_criteria = [
            "执行图覆盖目标所需的全部能力，且不存在未分配节点",
            f"最终交付物满足：{deliverable}",
        ]
        dependencies = [
            "依赖当前群聊证据及各子任务产出的可追溯结果",
        ]
        record_for_readiness = {
            "title": objective[:80],
            "objective": objective,
            "deliverable": deliverable,
            "owner": None,
            "deadline": facts.get("deadline"),
            "scope": ["当前群聊中与该目标相关的消息、事实和问题"],
            "inputs": [f"群聊消息 {item}" for item in evidence_ids],
            "acceptance_criteria": acceptance_criteria,
            "constraints": constraints,
            "dependencies": dependencies,
            "risks": [],
            "evidence_message_ids": evidence_ids,
            "evidence_context": _evidence_context(
                self.messages,
                evidence_ids,
            ),
            "reason_codes": [
                "system_planning_requested",
            ],
            "status": "active",
            "has_unresolved_conflicts": False,
        }
        readiness = _score_task_readiness(record_for_readiness, self.group_members)
        creation_gate = {
            "allowed": True,
            "trigger_type": "goal_multi_agent_planning",
            "reason": (
                "Goal preflight passed and the group capability union covers all "
                "requirements, so the task is authorized for execution-graph planning."
            ),
        }
        provenance_entry = {
            "at": now,
            "message_id": message.id,
            "llm_call_id": meta.get("llm_call_id"),
            "model_action": meta.get(
                "model_action",
                intent_result.gm_agent_decision.action,
            ),
            "effective_action": "create_agent_task",
            "decision_override": "goal_multi_agent_planning",
            "trigger_type": "goal_multi_agent_planning",
            "record_action": "created",
            "goal_id": goal_id,
            "goal_revision": int(goal.get("revision") or 0),
            "planning_request_id": request.get("id"),
        }
        agent_task = {
            "id": _new_id("agent_task"),
            "created_at": now,
            "updated_at": now,
            "message_id": message.id,
            "created_from_message_id": message.id,
            "created_from_llm_call_id": meta.get("llm_call_id"),
            "decision_action": "create_agent_task",
            "model_action": meta.get(
                "model_action",
                intent_result.gm_agent_decision.action,
            ),
            "effective_action": "create_agent_task",
            "model_external_action": meta.get("model_external_action"),
            "effective_external_action": "dispatch_agent",
            "decision_override": "goal_multi_agent_planning",
            "decision_override_chain": _unique([
                *(meta.get("decision_override_chain") or []),
                "goal_multi_agent_planning",
            ]),
            "trigger_type": "goal_multi_agent_planning",
            "creation_gate": creation_gate,
            "provenance_history": [provenance_entry],
            "title": objective[:80] or "未命名多 Agent 任务",
            "objective": objective,
            "deliverable": deliverable,
            "target_agent": None,
            "recommended_team": recommended_team,
            "requester": goal.get("requester") or message.author,
            "deadline": facts.get("deadline"),
            "description": (
                "已创建多 Agent 规划任务，GM Agent 将根据群内能力自主拆解并"
                f"生成执行图。候选协作 Agent：{'、'.join(team_names) or '待规划器确定'}。"
            ),
            "scope": record_for_readiness["scope"],
            "inputs": record_for_readiness["inputs"],
            "execution_steps": [
                "按能力边界拆解子任务",
                "生成并校验无环依赖图",
                "逐节点匹配可用 Agent 并汇总交付物",
            ],
            "user_execution_plan": None,
            "acceptance_criteria": acceptance_criteria,
            "constraints": constraints,
            "dependencies": dependencies,
            "risks": [],
            "participants": team_names,
            "evidence_message_ids": evidence_ids,
            "evidence_context": record_for_readiness["evidence_context"],
            "confidence": max(
                float(intent_result.gm_agent_decision.confidence or 0),
                0.9,
            ),
            "decision_reason": (
                "单个 Agent 无法覆盖全部能力，但群内 Agent 能力并集可以覆盖；"
                "已进入多 Agent 执行图规划。"
            ),
            "reason_codes": [
                "system_planning_requested",
                "agent_task_runnable",
                "goal_action_plan",
            ],
            "readiness_score": readiness["score"],
            "spec_readiness_score": readiness["score"],
            "suggestion_ready": True,
            "dispatch_ready": False,
            "planning_ready": bool(readiness["is_runnable"]),
            "missing_fields": readiness["missing_fields"],
            "readiness_summary": readiness["summary"],
            "source_track_id": None,
            "source_track_revision": None,
            "source_task_id": None,
            "source_goal_id": goal_id,
            "source_goal_revision": int(goal.get("revision") or 0),
            "work_intent_id": str(goal.get("work_intent_id") or "") or None,
            "planning_request_id": request.get("id"),
            "planning_request_type": request.get("request_type"),
            "source": "goal_orchestration",
            "model": meta.get("model"),
            "merge_modes": ["goal_multi_agent_planning"],
            "status": "ready_to_plan",
        }
        existing = next(
            (
                item
                for item in reversed(self.agent_tasks)
                if str(item.get("source_goal_id") or "") == goal_id
                and str(item.get("status") or "") not in {
                    "cancelled",
                    "completed",
                    "failed",
                }
            ),
            None,
        )
        if existing is None:
            # The formal Task lane may converge one message before the Goal
            # lane emits its multi-Agent planning request.  Reuse that formal
            # execution envelope instead of creating a second logical task.
            # The identity matcher requires shared evidence plus semantic
            # overlap, so unrelated active tasks remain isolated.
            formal_existing = next(
                (
                    item
                    for item in reversed(self.agent_tasks)
                    if item.get("status") in REFRESHABLE_AGENT_TASK_STATUSES
                    and (
                        item.get("source_task_id")
                        or item.get("source_track_id")
                    )
                    and _agent_task_work_identity_matches(item, agent_task)
                ),
                None,
            )
            if formal_existing is not None:
                formal_existing["evidence_message_ids"] = _unique([
                    *formal_existing.get("evidence_message_ids", []),
                    *evidence_ids,
                ])
                formal_existing["evidence_context"] = _evidence_context(
                    self.messages,
                    formal_existing["evidence_message_ids"],
                )
                formal_existing["absorbed_source_goal_ids"] = _unique([
                    *formal_existing.get("absorbed_source_goal_ids", []),
                    goal_id,
                ])
                formal_existing["goal_planning_revisions"] = {
                    **(
                        formal_existing.get("goal_planning_revisions")
                        if isinstance(
                            formal_existing.get("goal_planning_revisions"),
                            dict,
                        )
                        else {}
                    ),
                    goal_id: int(goal.get("revision") or 0),
                }
                formal_existing["reason_codes"] = _unique([
                    *formal_existing.get("reason_codes", []),
                    "coalesced_goal_planning_into_formal_task",
                ])
                provenance_entry["record_action"] = (
                    "coalesced_goal_planning_into_formal_task"
                )
                formal_existing["provenance_history"] = [
                    *(formal_existing.get("provenance_history") or []),
                    provenance_entry,
                ][-20:]
                formal_existing["updated_at"] = now
                formal_existing["refresh_message_id"] = message.id
                formal_existing["refresh_count"] = int(
                    formal_existing.get("refresh_count") or 0
                ) + 1
                meta["agent_task_record_action"] = "coalesced"
                meta["agent_task_id"] = formal_existing["id"]
                meta["agent_task_gate"] = creation_gate
                return formal_existing
        if existing is not None:
            preserved = {
                key: existing.get(key)
                for key in (
                    "id",
                    "created_at",
                    "created_from_message_id",
                    "created_from_llm_call_id",
                    "trigger_type",
                    "creation_gate",
                )
            }
            provenance = list(existing.get("provenance_history") or [])
            provenance_entry["record_action"] = "refreshed"
            existing.update(agent_task)
            existing.update(preserved)
            existing["provenance_history"] = [
                *provenance,
                provenance_entry,
            ][-20:]
            existing["refresh_message_id"] = message.id
            existing["refresh_count"] = int(
                existing.get("refresh_count") or 0
            ) + 1
            agent_task = existing
            meta["agent_task_record_action"] = "refreshed"
        else:
            self.agent_tasks.append(agent_task)
            if len(self.agent_tasks) > MAX_AGENT_TASKS:
                del self.agent_tasks[: len(self.agent_tasks) - MAX_AGENT_TASKS]
            meta["agent_task_record_action"] = "created"
        meta["agent_task_id"] = agent_task["id"]
        meta["agent_task_gate"] = creation_gate
        return agent_task

    def _reconcile_goal_agent_task_lifecycle(
        self,
        message: ChatMessage,
        goal_result: dict[str, Any],
    ) -> dict[str, Any] | None:
        changed: dict[str, Any] | None = None
        plan = goal_result.get("actionPlan") or goal_result.get("action_plan")
        planning_goal_ids = {
            str(item.get("goal_id") or "")
            for item in (
                plan.get("effective_planning_requests") or []
                if isinstance(plan, dict)
                else []
            )
            if isinstance(item, dict)
        }
        for action in goal_result.get("goalActions") or []:
            if not isinstance(action, dict) or not action.get("goal_id"):
                continue
            goal_id = str(action["goal_id"])
            goal = next(
                (
                    item
                    for item in self.goal_tracks
                    if str(item.get("id") or "") == goal_id
                ),
                None,
            )
            status = str((goal or {}).get("status") or "")
            terminal = {
                "cancelled": "cancelled",
                "completed": "completed",
            }.get(status)
            for agent_task in self.agent_tasks:
                if (
                    str(agent_task.get("source_goal_id") or "") != goal_id
                    or str(agent_task.get("status") or "") in {
                        "cancelled",
                        "completed",
                        "failed",
                    }
                ):
                    continue
                if terminal:
                    agent_task["status"] = terminal
                    agent_task["planning_ready"] = False
                    agent_task["dispatch_ready"] = False
                    agent_task["updated_at"] = _now_iso()
                    agent_task["lifecycle_message_id"] = message.id
                    changed = agent_task
                    continue
                current_revision = int((goal or {}).get("revision") or 0)
                source_revision = int(
                    agent_task.get("source_goal_revision") or 0
                )
                if (
                    goal_id not in planning_goal_ids
                    and current_revision > source_revision
                    and agent_task.get("trigger_type")
                    == "goal_multi_agent_planning"
                    and status != "waiting"
                ):
                    facts = (
                        goal.get("facts")
                        if isinstance((goal or {}).get("facts"), dict)
                        else {}
                    )
                    evidence_ids = _unique([
                        *agent_task.get("evidence_message_ids", []),
                        *((goal or {}).get("evidence_message_ids") or []),
                        message.id,
                    ])
                    previous_planning = copy.deepcopy(
                        agent_task.get("planning")
                    )
                    if previous_planning:
                        agent_task["superseded_planning"] = previous_planning
                    agent_task.update({
                        "status": "ready_to_plan",
                        "planning_ready": True,
                        "dispatch_ready": False,
                        "source_goal_revision": current_revision,
                        "message_id": message.id,
                        "refresh_message_id": message.id,
                        "updated_at": _now_iso(),
                        "evidence_message_ids": evidence_ids,
                        "evidence_context": _evidence_context(
                            self.messages,
                            evidence_ids,
                        ),
                        "source_goal_facts": copy.deepcopy(facts),
                    })
                    if facts.get("deadline"):
                        agent_task["deadline"] = facts["deadline"]
                    if facts.get("deliverable"):
                        agent_task["deliverable"] = facts["deliverable"]
                    agent_task["refresh_count"] = int(
                        agent_task.get("refresh_count") or 0
                    ) + 1
                    agent_task.setdefault("provenance_history", []).append({
                        "at": agent_task["updated_at"],
                        "message_id": message.id,
                        "record_action": "goal_revision_refreshed",
                        "goal_id": goal_id,
                        "goal_revision": current_revision,
                    })
                    changed = agent_task
                    continue
                if (
                    status == "waiting"
                    and int(agent_task.get("source_goal_revision") or 0)
                    < int((goal or {}).get("revision") or 0)
                ):
                    diagnosis = (
                        (goal or {}).get("blocking_diagnosis")
                        if isinstance(
                            (goal or {}).get("blocking_diagnosis"),
                            dict,
                        )
                        else {}
                    )
                    prior_revision = int(
                        agent_task.get("source_goal_revision") or 0
                    )
                    agent_task["status"] = "planning_blocked"
                    agent_task["planning_ready"] = False
                    agent_task["dispatch_ready"] = False
                    agent_task["last_plannable_goal_revision"] = (
                        prior_revision or None
                    )
                    agent_task["source_goal_revision"] = int(
                        (goal or {}).get("revision") or 0
                    )
                    agent_task["planning_blocked_code"] = diagnosis.get(
                        "code"
                    )
                    agent_task["planning_blocked_diagnosis"] = copy.deepcopy(
                        diagnosis
                    )
                    agent_task["readiness_summary"] = (
                        str(diagnosis.get("summary") or "").strip()
                        or "Goal 的最新版本暂时无法生成可完整执行的任务图。"
                    )
                    agent_task["updated_at"] = _now_iso()
                    agent_task["lifecycle_message_id"] = message.id
                    changed = agent_task
        return changed

    def finalize_batch_goal_action_decisions(
        self,
        projected_items: list[dict[str, Any]],
    ) -> None:
        """Reconcile flattened decisions after batch-final command suppression."""
        for projected in projected_items:
            analysis = (
                projected.get("analysis")
                if isinstance(projected, dict)
                else None
            )
            merge_result = (
                analysis.get("merge_result")
                if isinstance(analysis, dict)
                else None
            )
            if not isinstance(merge_result, dict):
                continue
            decision = merge_result.get("decision")
            llm_call = merge_result.get("llmCall") or merge_result.get("llm_call")
            if not isinstance(decision, dict) or not isinstance(llm_call, dict):
                continue
            _project_goal_action_plan(
                decision=decision,
                llm_call=llm_call,
                goal_result=merge_result,
            )

    def _reconcile_post_merge_conflict_action(
        self,
        intent_result: IntentResult,
        merge_actions: list[dict[str, Any]],
        meta: dict[str, Any],
    ) -> None:
        """Make the outward decision follow the canonical post-merge conflict state."""
        decision = intent_result.gm_agent_decision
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
            if (
                records
                and decision.action == "ask_clarification"
                and "competing_values" in set(decision.reason_codes)
            ):
                formal_change_obligation = bool(
                    (meta.get("formal_task_change_obligation") or {}).get(
                        "required"
                    )
                    and (meta.get("intervention_policy") or {}).get(
                        "verdict"
                    ) == "allow"
                    and (meta.get("intervention_policy") or {}).get(
                        "obligation"
                    ) == "reopened_task_scope_change"
                )
                if formal_change_obligation:
                    # The reducer correctly withheld the competing scope
                    # operation. Absence from current state proves the
                    # authorization boundary worked; it does not make the
                    # social approval obligation stale.
                    meta["semantic_normalizations"] = _unique([
                        *(meta.get("semantic_normalizations") or []),
                        "formal_task_change_clarification_preserved",
                    ])
                    return
                event_reason_codes = {
                    str(code)
                    for event in intent_result.task_events
                    for code in event.reason_codes
                }
                combined_reason_codes = set(decision.reason_codes).union(event_reason_codes)
                deterministic_blocking_obligation = bool(
                    (meta.get("intervention_policy") or {}).get("verdict") == "allow"
                    and (meta.get("intervention_policy") or {}).get("obligation")
                    == "execution_blocking_ambiguity"
                )
                directory_authority_verified = any(
                    action.get("authority_verified") is True
                    for action in merge_actions
                    if isinstance(action, dict)
                )
                unresolved_non_authoritative_proposal = bool(
                    (
                        combined_reason_codes.intersection({
                        "unauthorized_sensitive_change",
                        "proposal_only",
                        "self_commitment",
                        "explicit_decision",
                        })
                        or deterministic_blocking_obligation
                    )
                    and not directory_authority_verified
                )
                if unresolved_non_authoritative_proposal:
                    # Canonical state correctly rejects an unauthorized or
                    # merely proposed replacement, but the social conflict is
                    # still unresolved.  Authority filtering and collaboration
                    # obligations are separate concerns: keep one clarification
                    # while leaving the rejected value out of durable state.
                    meta["semantic_normalizations"] = _unique([
                        *(meta.get("semantic_normalizations") or []),
                        "non_authoritative_conflict_kept_for_clarification",
                    ])
                    return
                decision.action = "silence"
                decision.external_action, decision.internal_policy = split_gm_action(
                    decision.action
                )
                decision.target_scope = "agent_only"
                decision.message_draft = None
                decision.reason = (
                    "canonical post-merge state contains no unresolved competing values; "
                    "the provider-level clarification is stale."
                )
                decision.reason_codes = [
                    code
                    for code in decision.reason_codes
                    if code not in {
                        "competing_values",
                        "requires_human_confirmation",
                        "missing_owner",
                    }
                ]
                intent_result.collaboration_intents = [
                    item
                    for item in intent_result.collaboration_intents
                    if item.intent_type != "ask_clarification"
                ]
                intent_result.should_gm_agent_speak = False
                meta["decision_override"] = (
                    "canonical_state_cleared_stale_clarification"
                )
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
        # Confirming that an intent track is a durable task is not, by itself,
        # permission to hand that task to an Agent.  Keep task formation and
        # Agent-planning authorization as separate transitions.  Explicit
        # Agent ownership, an Agent execution plan, or an explicit request for
        # system planning still authorizes the planning envelope.
        candidate_has_execution_conflict = bool(
            candidate.get("has_unresolved_conflicts")
            or candidate.get("canonical_unresolved_conflict_keys")
            or candidate.get("execution_blocker") == "unresolved_conflicts"
        )
        authorize_agent_planning = bool(
            not candidate_has_execution_conflict
            and self._task_qualifies_for_agent_envelope(task)
        )
        if authorize_agent_planning:
            self._refresh_agent_tasks_for_candidate(
                candidate,
                message,
                authorize_planning=True,
            )
        else:
            self._supersede_agent_suggestions_for_confirmed_candidate(
                candidate,
                message,
            )
        authorized_agent_task = next(
            (
                item
                for item in reversed(self.agent_tasks)
                if item.get("source_track_id") == candidate_id
                and item.get("status") == "ready_to_plan"
                and item.get("planning_authorized_by_candidate_confirmation")
            ),
            None,
        )
        if (
            authorized_agent_task is None
            and authorize_agent_planning
            and bool(task.get("is_runnable"))
        ):
            committed_event = TaskEvent.model_validate(candidate.get("event", {}))
            committed_event.link_type = "task"
            committed_event.link_id = str(task.get("id") or "")
            committed_event.event_type = "decision"
            committed_event.operation = "commit_update"
            committed_event.formation_signal = "none"
            committed_event.task_description.title = str(
                task.get("title") or committed_event.task_title
            )
            committed_event.reason_codes = _unique([
                *committed_event.reason_codes,
                "authorized_decision",
                "system_planning_requested",
                "agent_task_runnable",
            ])
            planning_result = IntentResult(
                is_task_related=True,
                message_role_in_task="decision",
                task_events=[committed_event],
                should_gm_agent_speak=False,
                gm_agent_decision=GmAgentDecision(
                    action="create_agent_task",
                    target_scope="agent_only",
                    reason="human confirmed the durable task for execution-graph planning",
                    reason_codes=[
                        "authorized_decision",
                        "system_planning_requested",
                        "agent_task_runnable",
                    ],
                    confidence=1.0,
                ),
            )
            planning_meta = {
                **meta,
                "suggested_target_agent": _suggested_agent_for_event(
                    committed_event,
                    self.group_members,
                ),
                "decision_override": "manual_candidate_confirmation_created_planning_envelope",
            }
            authorized_agent_task = self._record_agent_task_if_ready(
                message,
                planning_result,
                planning_meta,
                [{
                    "mode": "task",
                    "task_id": task.get("id"),
                    "candidate_id": candidate_id,
                }],
            )
            if authorized_agent_task is not None:
                authorized_agent_task.update({
                    "planning_authorized_by_candidate_confirmation": True,
                    "planning_authorized_by": actor,
                    "planning_authorized_at": _now_iso(),
                    "planning_trigger_type": "manual_candidate_confirmation",
                })
        self._reconcile_agent_task_invariants()
        self.enforce_execution_safety_invariants(
            reason="manual_candidate_confirmation",
        )
        committed_event = TaskEvent.model_validate(candidate.get("event", {}))
        resolved_candidate_ids = _unique([
            candidate_id,
            *self._mark_related_candidates_merged(
                message,
                committed_event,
                task["id"],
            ),
        ])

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
        authorized_agent_task = authorized_agent_task or next(
            (
                item
                for item in reversed(self.agent_tasks)
                if item.get("source_track_id") == candidate_id
                and item.get("status") == "ready_to_plan"
                and item.get("planning_authorized_by_candidate_confirmation")
            ),
            None,
        )
        if authorized_agent_task is not None:
            # Confirmation is a new execution action, not a refresh of the
            # original suggestion.  Project it onto the current message so the
            # outbox, observability UI and evaluator all see the true trigger
            # time while immutable creation provenance remains intact.
            authorized_agent_task["message_id"] = message.id
            decision["action"] = "create_agent_task"
            decision["state_effect"] = "authorize_planning"
            decision["external_action"] = "dispatch_agent"
            decision["internal_policy"] = "dispatch_agent"
            decision["target_scope"] = "agent_only"
            decision["should_speak"] = False
            decision["agent_task_id"] = authorized_agent_task.get("id")
            decision["reason_codes"] = _unique([
                *decision.get("reason_codes", []),
                "manual_candidate_confirmation",
                "system_planning_requested",
                "agent_task_runnable",
            ])
        return {
            "candidate": candidate,
            "task": task,
            "task_changes": task_changes,
            "task_created": task_created,
            "resolved_candidate_ids": resolved_candidate_ids,
            "decision": decision,
        }

    def confirm_agent_task(
        self,
        agent_task_id: str,
        *,
        actor: str = "human",
        reason: str | None = None,
    ) -> dict[str, Any]:
        agent_task = next(
            (
                item for item in self.agent_tasks
                if str(item.get("id") or "") == agent_task_id
            ),
            None,
        )
        if agent_task is None:
            raise KeyError("agent_task_not_found")
        if agent_task.get("status") == "awaiting_dispatch_authorization":
            now = _now_iso()
            agent_task.update({
                "status": "ready_to_dispatch",
                "dispatch_ready": True,
                "dispatch_authorized_by": actor,
                "dispatch_authorized_at": now,
                "dispatch_authorization_reason": (
                    reason or "human authorized execution-graph dispatch"
                ),
                "reason_codes": _unique([
                    *agent_task.get("reason_codes", []),
                    "authorized_decision",
                    "manual_dispatch_confirmation",
                ]),
                "updated_at": now,
            })
            agent_task["provenance_history"] = [
                *(agent_task.get("provenance_history") or []),
                {
                    "at": now,
                    "event_id": None,
                    "record_action": "dispatch_authorized",
                    "actor": actor,
                    "graph_sha256": agent_task.get("graph_sha256"),
                },
            ][-20:]
            decision = {
                "id": _new_id("decision"),
                "at": now,
                "message_id": agent_task.get("message_id"),
                "action": "confirm_agent_task",
                "external_action": "none",
                "internal_policy": "commit",
                "state_effect": "authorize_dispatch",
                "should_speak": False,
                "target_scope": "agent_only",
                "message_draft": None,
                "reason": agent_task["dispatch_authorization_reason"],
                "reason_codes": [
                    "authorized_decision",
                    "manual_dispatch_confirmation",
                ],
                "confidence": 1,
                "source": "human",
                "model": None,
                "actor": actor,
                "used_mock": False,
                "usedMock": False,
                "merge_modes": ["manual"],
                "task_modified": False,
                "task_effect_type": "dispatch_authorized",
                "task_change_summary": (
                    f"Human authorized execution-graph dispatch: "
                    f"{agent_task_id}."
                ),
                "task_changes": [],
                "agent_task_id": agent_task_id,
            }
            self._push_decision(decision)
            return {
                "agent_task": agent_task,
                "agentTask": agent_task,
                "decision": decision,
            }
        if (
            agent_task.get("status") == "ready_to_plan"
            and agent_task.get("planning_ready")
            and "manual_agent_task_confirmation"
            in set(agent_task.get("reason_codes") or [])
        ):
            self._clear_unsupported_agent_owner(
                agent_task,
                actor=actor,
                reason_code="manual_agent_task_confirmation",
            )
            return {
                "agent_task": agent_task,
                "agentTask": agent_task,
                "decision": None,
                "idempotent": True,
            }
        if agent_task.get("status") != "pending_human_confirmation":
            raise ValueError("agent_task_not_pending")
        if not agent_task.get("suggestion_ready"):
            raise ValueError("agent_task_not_runnable")

        reason_codes = _unique([
            *agent_task.get("reason_codes", []),
            "authorized_decision",
            "system_planning_requested",
            "manual_agent_task_confirmation",
            "agent_task_runnable",
        ])
        has_explicit_owner = {
            "explicit_owner",
            "authorized_decision",
        }.issubset(set(agent_task.get("reason_codes") or []))
        if not has_explicit_owner and agent_task.get("target_agent"):
            self._clear_unsupported_agent_owner(
                agent_task,
                actor=actor,
                reason_code="manual_agent_task_confirmation",
            )
            reason_codes = [
                code for code in reason_codes if code != "explicit_owner"
            ]

        now = _now_iso()
        agent_task.update({
            "decision_action": "create_agent_task",
            "effective_action": "create_agent_task",
            "status": "ready_to_plan",
            "planning_ready": True,
            "dispatch_ready": False,
            "reason_codes": reason_codes,
            "confirmed_by": actor,
            "confirmed_at": now,
            "confirmation_reason": reason or "human authorized execution-graph planning",
            "planning_authorized_by": actor,
            "planning_authorized_at": now,
            "planning_trigger_type": "manual_agent_task_confirmation",
            "updated_at": now,
        })
        agent_task["provenance_history"] = [
            *(agent_task.get("provenance_history") or []),
            {
                "at": now,
                "message_id": agent_task.get("message_id"),
                "llm_call_id": None,
                "model_action": None,
                "effective_action": "create_agent_task",
                "decision_override": None,
                "trigger_type": "manual_agent_task_confirmation",
                "record_action": "planning_authorized",
                "actor": actor,
            },
        ][-20:]
        decision = {
            "id": _new_id("decision"),
            "at": now,
            "message_id": agent_task.get("message_id"),
            "action": "confirm_agent_task",
            "external_action": "none",
            "internal_policy": "commit",
            "state_effect": "authorize_planning",
            "should_speak": False,
            "target_scope": "agent_only",
            "message_draft": None,
            "reason": agent_task["confirmation_reason"],
            "reason_codes": [
                "authorized_decision",
                "manual_agent_task_confirmation",
                "system_planning_requested",
            ],
            "confidence": 1,
            "source": "human",
            "model": None,
            "actor": actor,
            "used_mock": False,
            "usedMock": False,
            "merge_modes": ["manual"],
            "task_modified": False,
            "task_effect_type": "planning_authorized",
            "task_change_summary": (
                f"人工确认 Agent Task，已允许生成执行图：{agent_task_id}。"
            ),
            "task_changes": [],
            "agent_task_id": agent_task_id,
        }
        self._push_decision(decision)
        return {
            "agent_task": agent_task,
            "agentTask": agent_task,
            "decision": decision,
        }

    def _clear_unsupported_agent_owner(
        self,
        agent_task: dict[str, Any],
        *,
        actor: str,
        reason_code: str,
    ) -> None:
        suggested_agent = str(
            agent_task.get("target_agent")
            or agent_task.get("suggested_target_agent")
            or ""
        ).strip()
        if agent_task.get("target_agent"):
            agent_task["suggested_target_agent"] = suggested_agent
            agent_task["target_agent"] = None
        if suggested_agent:
            original_description = str(agent_task.get("description") or "").strip()
            if original_description and not agent_task.get("pre_confirmation_description"):
                agent_task["pre_confirmation_description"] = original_description
            agent_task["description"] = (
                "已确认由 GM Agent 自主生成执行图，并依据群内 Agent 能力完成"
                f"子任务分配；{suggested_agent} 仅为模型路由建议，不是用户指定的负责人。"
            )

        source_track_id = str(agent_task.get("source_track_id") or "").strip()
        source_candidate = next(
            (
                item for item in self.candidates
                if str(item.get("id") or "") == source_track_id
            ),
            None,
        )
        if source_candidate and isinstance(source_candidate.get("event"), dict):
            candidate_event = source_candidate["event"]
            description = candidate_event.get("task_description")
            if not isinstance(description, dict):
                description = candidate_event
            candidate_owner = str(description.get("owner") or "").strip()
            if not suggested_agent or candidate_owner == suggested_agent:
                if candidate_owner:
                    source_candidate["suggested_owner"] = candidate_owner
                description["owner"] = None
                candidate_event["affected_fields"] = [
                    field
                    for field in candidate_event.get("affected_fields", [])
                    if field != "owner"
                ]
                candidate_event["reason_codes"] = [
                    code
                    for code in candidate_event.get("reason_codes", [])
                    if code != "explicit_owner"
                ]

        source_task_id = str(agent_task.get("source_task_id") or "").strip()
        source_task = self.tasks.get(source_task_id) if source_task_id else None
        if source_task:
            task_owner = str(source_task.get("owner") or "").strip()
            if not suggested_agent or task_owner == suggested_agent:
                if task_owner:
                    source_task["suggested_owner"] = task_owner
                source_task["owner"] = None
                source_task["reason_codes"] = _unique([
                    *source_task.get("reason_codes", []),
                    "authorized_decision",
                    "system_planning_requested",
                    reason_code,
                ])
                source_task["history"] = [
                    *source_task.get("history", []),
                    {
                        "at": _now_iso(),
                        "message_id": agent_task.get("message_id"),
                        "event_type": "decision",
                        "operation": "authorize_planning",
                        "link_type": "task",
                        "link_id": source_task_id,
                        "reason_codes": [
                            "authorized_decision",
                            "system_planning_requested",
                            reason_code,
                        ],
                        "reason_summary": (
                            "Removed an unsupported model-inferred Agent owner "
                            "before execution-graph planning."
                        ),
                        "actor": actor,
                    },
                ]
                readiness = _score_task_readiness(source_task, self.group_members)
                source_task.update({
                    "readiness_score": readiness["score"],
                    "spec_readiness_score": readiness["score"],
                    "is_runnable": readiness["is_runnable"],
                    "suggestion_ready": readiness["is_runnable"],
                    "dispatch_ready": False,
                    "missing_fields": readiness["missing_fields"],
                    "readiness_summary": readiness["summary"],
                    "updated_at": _now_iso(),
                })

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

        work_intent_id = str(candidate.get("work_intent_id") or "").strip()
        if work_intent_id:
            task["work_intent_id"] = work_intent_id
            task["canonical_work_id"] = work_intent_id
        canonical_work_id = str(
            candidate.get("canonical_work_id")
            or work_intent_id
            or f"work_intent_{candidate.get('id')}"
        )
        candidate["canonical_work_id"] = canonical_work_id
        task["canonical_work_id"] = canonical_work_id
        task["source_candidate_id"] = candidate.get("id")
        task["work_record_aliases"] = _unique([
            *task.get("work_record_aliases", []),
            f"candidate:{candidate.get('id')}",
        ])

        candidate["status"] = "merged"
        candidate["merged_task_id"] = task["id"]
        candidate["target_task_id"] = task["id"]
        candidate["canonical_active_record"] = {
            "type": "task",
            "id": task["id"],
        }
        candidate["is_active_projection"] = False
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
        *,
        event_index: int = 0,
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

        if (
            event.link_type == "new_intent"
            and event.formation_signal == "none"
            and not _has_explicit_task_formation_evidence(event, message)
            and not _has_task_identity_anchor(event)
        ):
            # A risk/constraint/update without a work identity belongs in the
            # Goal fact envelope. Materializing it as a Candidate would create
            # a durable "未命名任务" that later updates accidentally inherit.
            self.metrics["ignoredEvents"] += 1
            return {
                "mode": "ignored",
                "task_modified": False,
                "task_created": False,
                "reason": "new intent delta has no task identity anchor",
                "reason_codes": ["insufficient_evidence"],
                "event": event.model_dump(),
                "task_changes": _event_change_items(event),
            }

        if (
            event.link_type == "new_intent"
            and event.formation_signal == "none"
            and not _has_explicit_task_formation_evidence(event, message)
            and not _has_substantive_task_content(event)
        ):
            # A contextual label is not a new task track. Providers sometimes
            # copy an older task title onto a factual correction and mark only
            # ``title`` as affected; retaining it creates a phantom candidate.
            self.metrics["ignoredEvents"] += 1
            return {
                "mode": "ignored",
                "task_modified": False,
                "task_created": False,
                "reason": "new intent has no grounded task content or formation signal",
                "reason_codes": ["insufficient_evidence"],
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

        state_effect = _state_effect_for_event(meta, event_index)
        state_effect_authorized = bool(
            state_effect
            and state_effect.get("effect") == "commit_update"
            and state_effect.get("workRefType") == "task"
            and str(state_effect.get("workRefId") or "").strip()
            == str(event.link_id or "").strip()
            and event.link_type == "task"
        )
        effective_event = event
        effective_state_delta = state_delta
        if state_effect_authorized:
            # Policy owns persistence effects; TaskDelta remains an immutable
            # semantic observation for audit/replay.  Use a local compatibility
            # projection instead of rewriting the provider contract.
            effective_event = event.model_copy(deep=True)
            effective_event.operation = "commit_update"
            effective_state_delta = state_delta.model_copy(deep=True)
            effective_state_delta.operation = "commit_update"

        sensitive = _is_sensitive(effective_event, effective_state_delta)
        can_commit = (
            effective_event.confidence >= COMMIT_CONFIDENCE
            and effective_event.operation == "commit_update"
            and effective_event.link_type == "task"
            and bool(effective_event.link_id)
            and effective_event.link_id in self.tasks
            and not _requires_confirmation(
                effective_event,
                effective_state_delta,
                sensitive,
            )
        )

        if not can_commit:
            mutation_command = _mutation_command_for_event(meta, event_index)
            mutation_authority_verified = (
                bool(mutation_command.get("authority_verified"))
                if mutation_command is not None
                else None
            )
            execution_commitment = str(
                (mutation_command or {}).get("execution_commitment")
                or event.execution_commitment
                or "none"
            )
            execution_authority_verified = bool(
                mutation_command is not None
                and mutation_command.get("execution_commitment_verdict")
                == "accepted"
            )
            identity_resolution = next(
                (
                    item
                    for item in meta.get("work_identity_resolution") or []
                    if isinstance(item, dict)
                    and int(item.get("event_index", -1)) == event_index
                ),
                None,
            )
            force_new_identity = bool(
                event.link_type == "new_intent"
                and isinstance(identity_resolution, dict)
                and identity_resolution.get("outcome") in {
                    "preserved_typed_new_work",
                    "preserved_explicit_new_work",
                    "preserved_typed_independent_work",
                    "preserved_typed_child_work",
                    "invalid_child_parent_unresolved",
                }
            )
            candidate, candidate_updated, candidate_changes = self._add_candidate(
                message,
                event,
                state_delta,
                meta,
                sensitive,
                force_new_identity=force_new_identity,
                authority_verified=mutation_authority_verified,
            )
            lifecycle_transition = _apply_candidate_lifecycle(
                candidate,
                message,
                event,
                self.group_members,
                authority_verified=mutation_authority_verified,
            )
            promotion = self._assess_candidate_promotion(
                candidate,
                message,
                event,
                decision,
                candidate_updated=candidate_updated,
                authority_verified=mutation_authority_verified,
                cross_contract_confirmation_verified=bool(
                    event_index
                    in _verified_formation_observation_indexes(meta)
                ),
                execution_commitment=execution_commitment,
                execution_authority_verified=execution_authority_verified,
                use_unified_formation_policy=(
                    str(meta.get("semantic_contract_version") or "").startswith("5.")
                ),
                policy_authority=str(meta.get("action_authority") or ""),
            )
            candidate.update(promotion["candidate_fields"])
            _set_candidate_track_state(candidate, _infer_candidate_track_state(candidate))

            if promotion["should_auto_promote"] and candidate.get("status") == "pending":
                promotion_reason = str(promotion["candidate_fields"].get("formation_summary") or "")
                candidate["event"] = self._merge_event_with_candidate_context(
                    message,
                    TaskEvent.model_validate(candidate.get("event", {})),
                ).model_dump()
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
                committed_event = TaskEvent.model_validate(candidate.get("event", {}))
                resolved_candidate_ids = _unique([
                    candidate["id"],
                    *self._mark_related_candidates_merged(
                        message,
                        committed_event,
                        task["id"],
                    ),
                ])
                self._refresh_agent_tasks_for_candidate(candidate, message)
                self.metrics["committedEvents"] += 1
                self.metrics["autoPromotedTasks"] += 1
                return {
                    "mode": "committed",
                    "task_id": task["id"],
                    "task_title": task.get("title") or "未命名任务",
                    "task_modified": bool(task_changes),
                    "task_created": task_created,
                    "task_changes": task_changes,
                    "candidate_id": candidate["id"],
                    "candidate_track_state": "merged_into_task",
                    "resolved_candidate_ids": resolved_candidate_ids,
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

        commit_event = self._merge_event_with_candidate_context(
            message,
            effective_event,
        )
        task, task_changes, task_created = self._commit_event(
            message,
            commit_event,
            effective_state_delta,
            meta,
        )
        resolved_candidate_ids = self._mark_related_candidates_merged(message, commit_event, task["id"])
        self.metrics["committedEvents"] += 1
        return {
            "mode": "committed",
            "task_id": task["id"],
            "task_title": task.get("title") or "未命名任务",
            "task_modified": bool(task_changes),
            "task_created": task_created,
            "task_changes": task_changes,
            "resolved_candidate_ids": resolved_candidate_ids,
            "state_effect_authority": (
                "typed_mutation_authorization"
                if state_effect_authorized
                else "model_operation"
            ),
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
        authority_verified: bool | None = None,
        cross_contract_confirmation_verified: bool = False,
        execution_commitment: str = "none",
        execution_authority_verified: bool = False,
        use_unified_formation_policy: bool = False,
        policy_authority: str = "",
    ) -> dict[str, Any]:
        """Adapt runtime DTOs to the single v5 formation-policy authority.

        ``cross_contract_confirmation_verified`` is retained as an argument
        name for API compatibility.  On v5 it means that the *single* unified
        observation emitted ``task_confirmed``; no second model contract is
        consulted.
        """

        if not use_unified_formation_policy:
            return self._assess_candidate_promotion_legacy(
                candidate,
                message,
                event,
                decision,
                candidate_updated=candidate_updated,
                authority_verified=authority_verified,
                cross_contract_confirmation_verified=(
                    cross_contract_confirmation_verified
                ),
                policy_authority=policy_authority,
            )

        candidate_event = TaskEvent.model_validate(candidate.get("event", {}))
        signal = (
            "task_confirmed"
            if cross_contract_confirmation_verified
            and event.formation_signal == "task_confirmed"
            else _resolve_formation_signal(event, message)
        )
        if signal == "none":
            # Formation is monotonic for an open candidate. A later deadline,
            # constraint, or evidence update must not erase an earlier verified
            # confirmation. Terminal events are resolved above and still win.
            signal = str(
                candidate_event.formation_signal
                or candidate.get("formation_signal")
                or "none"
            )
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
        formation = _score_task_formation(
            preview,
            candidate_event,
            self.group_members,
        )
        readiness = _score_task_readiness(preview, self.group_members)
        owner_identity = _execution_identity_status(preview, self.group_members)
        directory_authority_verified = (
            authority_verified
            if authority_verified is not None
            else _author_can_form_task(
                message,
                candidate_event,
                event,
                self.group_members,
            )
        )
        legacy_semantic_exact_link = bool(
            not cross_contract_confirmation_verified
            and
            candidate_updated
            and event.link_type == "new_intent"
            and "same_title" in set(candidate.get("last_match_reasons") or [])
            and int(candidate.get("last_match_score") or 0) >= MATCH_SCORE_THRESHOLD
            and signal == "task_confirmed"
            and _has_explicit_task_formation_evidence(event, message)
        )
        exact_link = (
            (not candidate_updated and event.link_type == "new_intent")
            or (event.link_type == "candidate" and event.link_id == candidate.get("id"))
            or legacy_semantic_exact_link
        )
        terminal_rejected = candidate.get("status") == "ignored" or signal == "task_rejected"
        verdict = compile_formation_verdict(FormationPolicyInput(
            policy=self.formation_policy,  # type: ignore[arg-type]
            formation_signal=signal,
            event_type=event.event_type,
            link_type=event.link_type,
            exact_identity=exact_link,
            candidate_is_new=not candidate_updated,
            candidate_has_target_task=bool(candidate.get("target_task_id")),
            actor_type=message.author_type,
            directory_mutation_authority=bool(directory_authority_verified),
            formation_observation_verified=cross_contract_confirmation_verified,
            reason_codes=frozenset(event.reason_codes),
            # Candidate.event is the accumulated work specification.  Using
            # only the latest delta here made a final deadline/approval look
            # non-substantive even when title, deliverable and constraints had
            # already converged over earlier turns.
            substantive_fields=frozenset(
                canonical_task_affected_field(value)
                for value in candidate_event.affected_fields
                if canonical_task_affected_field(value)
            ),
            formation_score=int(formation["score"]),
            readiness_score=int(readiness["score"]),
            readiness_contract=readiness.get("readiness_contract"),
            runnable=bool(readiness["is_runnable"]),
            unresolved_conflicts=bool(
                preview.get("has_unresolved_conflicts")
            ),
            owner_identity_unresolved=bool(
                owner_identity["has_claim"] and owner_identity["unresolved"]
            ),
            terminal=terminal_rejected,
            execution_commitment=execution_commitment,
            execution_authority_verified=execution_authority_verified,
        ))
        verdict_payload = verdict.to_dict()
        return {
            "should_auto_promote": verdict.should_auto_promote,
            "candidate_fields": {
                "formation_signal": signal,
                "formation_score": formation["score"],
                "formation_missing_fields": formation["missing_fields"],
                "formation_summary": verdict.summary,
                "promotion_status": verdict.promotion_status,
                "promotion_blockers": list(verdict.blockers),
                "promotion_trigger": verdict.promotion_trigger,
                "authority_verified": verdict.formation_authority,
                "authority_source": verdict.authority_source,
                "formation_authority": verdict.formation_authority,
                "shared_mutation_authority": verdict.shared_mutation_authority,
                "external_effect_authority": verdict.external_effect_authority,
                "execution_commitment": execution_commitment,
                "execution_authority_verified": execution_authority_verified,
                "formation_policy_verdict": verdict_payload,
                "formation_contract": (
                    readiness.get("readiness_contract") or "generic.v5"
                ),
                "formation_ready": verdict.formation_ready,
                "formation_policy": self.formation_policy,
                "readiness_score": readiness["score"],
                "spec_readiness_score": readiness["score"],
                "readiness_contract": readiness.get("readiness_contract"),
                "readiness_profile_version": readiness.get(
                    "readiness_profile_version"
                ),
                "completion_contract": readiness.get(
                    "completion_contract", []
                ),
                "completion_contract_source": readiness.get(
                    "completion_contract_source"
                ),
                "missing_fields": readiness["missing_fields"],
                "readiness_summary": (
                    "该轨迹已关闭，不可建议或派发执行。"
                    if terminal_rejected else readiness["summary"]
                ),
                "is_runnable": verdict.suggestion_ready,
                "suggestion_ready": verdict.suggestion_ready,
                "dispatch_ready": False,
                "authorization_status": (
                    "rejected" if terminal_rejected
                    else "verified" if verdict.formation_authority
                    else "unconfirmed"
                ),
                "has_unresolved_conflicts": preview.get("has_unresolved_conflicts", False),
                "conflicts": preview.get("conflicts", []),
            },
        }

    def _assess_candidate_promotion_legacy(
        self,
        candidate: dict[str, Any],
        message: ChatMessage,
        event: TaskEvent,
        decision: GmAgentDecision,
        *,
        candidate_updated: bool,
        authority_verified: bool | None = None,
        cross_contract_confirmation_verified: bool = False,
        policy_authority: str = "",
    ) -> dict[str, Any]:
        """Frozen v4 behavior used only by the explicit rollback pipeline."""

        candidate_event = TaskEvent.model_validate(candidate.get("event", {}))
        signal = (
            "task_confirmed"
            if cross_contract_confirmation_verified
            and event.formation_signal == "task_confirmed"
            else _resolve_formation_signal(event, message)
        )
        if signal == "none":
            signal = str(
                candidate_event.formation_signal
                or candidate.get("formation_signal")
                or "none"
            )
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
        formation = _score_task_formation(
            preview,
            candidate_event,
            self.group_members,
        )
        readiness = _score_task_readiness(preview, self.group_members)
        owner_identity = _execution_identity_status(
            preview,
            self.group_members,
        )
        authority_verified = bool(
            authority_verified
            or policy_authority == "deterministic_policy"
            or _author_can_form_task(
                message,
                candidate_event,
                event,
                self.group_members,
            )
        )
        semantic_exact_link = bool(
            candidate_updated
            and event.link_type == "new_intent"
            and "same_title" in set(candidate.get("last_match_reasons") or [])
            and int(candidate.get("last_match_score") or 0) >= MATCH_SCORE_THRESHOLD
            and signal == "task_confirmed"
            and _has_explicit_task_formation_evidence(event, message)
        )
        exact_link = (
            (not candidate_updated and event.link_type == "new_intent")
            or (
                event.link_type == "candidate"
                and event.link_id == candidate.get("id")
            )
            or semantic_exact_link
        )
        promotion_trigger = (
            "typed_cross_contract_confirmation"
            if cross_contract_confirmation_verified
            else _formal_task_record_trigger(
                message=message,
                event=event,
                formation_signal=signal,
                decision=decision,
                preview=preview,
                readiness=readiness,
                group_members=self.group_members,
                cross_contract_confirmation_verified=False,
            )
        )
        blockers: list[str] = []
        if signal != "task_confirmed":
            blockers.append("missing_task_confirmation")
        if event.formation_signal == "task_confirmed" and signal != "task_confirmed":
            blockers.append("formation_not_explicit")
        if signal == "task_confirmed" and promotion_trigger is None:
            blockers.append("formal_task_record_not_requested")
        if (
            signal != "task_confirmed"
            and event.formation_signal in {"task_proposed", "task_confirmed"}
            and promotion_trigger is None
        ):
            blockers.append("formal_task_record_not_requested")
        if not authority_verified:
            blockers.append("authority_not_verified")
        if not exact_link:
            blockers.append("non_exact_track_link")
        typed_readiness_satisfies_formation = bool(
            readiness.get("readiness_contract")
            and readiness.get("is_runnable")
            and event.task_kind != "general"
            and promotion_trigger is not None
        )
        if (
            formation["score"] < FORMATION_SCORE_THRESHOLD
            and not typed_readiness_satisfies_formation
        ):
            blockers.append("formation_score_below_threshold")
        if preview.get("has_unresolved_conflicts"):
            blockers.append("unresolved_conflicts")
        if owner_identity["has_claim"] and owner_identity["unresolved"]:
            blockers.append("owner_identity_unresolved")
        if "proposal_only" in event.reason_codes and promotion_trigger is None:
            blockers.append("proposal_only")
        if signal == "task_rejected" or event.event_type == "cancel":
            blockers.append("task_rejected")

        blockers = _unique(blockers)
        policy_allows = self.formation_policy == "auto_authorized"
        should_auto_promote = policy_allows and not blockers
        promotion_status = (
            "ready_to_promote"
            if formation["score"] >= FORMATION_SCORE_THRESHOLD and not blockers
            else "awaiting_confirmation"
            if formation["score"] >= FORMATION_SCORE_THRESHOLD
            else "collecting"
        )
        if should_auto_promote:
            promotion_status = "auto_promoting"

        terminal_rejected = (
            candidate.get("status") == "ignored"
            or signal == "task_rejected"
        )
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
                "authority_source": (
                    "policy_verdict"
                    if policy_authority == "deterministic_policy"
                    else "member_directory"
                    if authority_verified
                    else "unverified"
                ),
                "formation_contract": (
                    readiness.get("readiness_contract") or "generic.v4"
                ),
                "formation_policy": self.formation_policy,
                "readiness_score": readiness["score"],
                "spec_readiness_score": readiness["score"],
                "readiness_contract": readiness.get("readiness_contract"),
                "readiness_profile_version": readiness.get(
                    "readiness_profile_version"
                ),
                "completion_contract": readiness.get(
                    "completion_contract", []
                ),
                "completion_contract_source": readiness.get(
                    "completion_contract_source"
                ),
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
                "has_unresolved_conflicts": preview.get(
                    "has_unresolved_conflicts", False
                ),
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
        *,
        force_new_identity: bool = False,
        authority_verified: bool | None = None,
    ) -> tuple[dict[str, Any], bool, list[dict[str, Any]]]:
        _assign_candidate_participants(event, message)
        _assign_candidate_fact_ids(event, message)
        reason = _candidate_reason(event, state_delta, sensitive)
        match = (
            None
            if force_new_identity
            else self._find_matching_candidate_match(
                message,
                event,
                allow_merged_ref_match=True,
            )
        )
        existing = match["candidate"] if match else None
        if existing:
            before_event = dict(existing.get("event", {}))
            now = _now_iso()
            existing.setdefault(
                "origin_message_id",
                existing.get("message_id") or message.id,
            )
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
                # A terminal event dominates sibling updates from the same IM
                # message.  Otherwise "cancel old notice; use a targeted
                # explanation instead" first closes the old artifact and then
                # accidentally reopens it while merging the replacement
                # detail.  A later message may explicitly reopen work; a
                # sibling delta cannot silently undo its own cancellation.
                and str(existing.get("ignored_message_id") or "") != message.id
            ):
                existing["status"] = "pending"
                existing["reopened_at"] = now
                existing["reopened_message_id"] = message.id
            elif not existing.get("target_task_id"):
                target_task_id = _candidate_target_task_id(event, self.tasks)
                if target_task_id:
                    existing["target_task_id"] = target_task_id
            existing["event"] = _merge_candidate_event(
                existing["event"],
                event,
                message,
                authority_verified=(
                    authority_verified
                    if authority_verified is not None
                    else _author_can_form_task(
                        message,
                        event,
                        event,
                        self.group_members,
                    )
                ),
            )
            existing["work_relation"] = existing["event"].get(
                "work_relation", existing.get("work_relation", "same_work")
            )
            existing["task_kind"] = existing["event"].get(
                "task_kind", existing.get("task_kind", "general")
            )
            existing["required_capabilities"] = _unique([
                *existing.get("required_capabilities", []),
                *existing["event"].get("required_capabilities", []),
            ])
            existing["parent_link_type"] = existing["event"].get(
                "parent_link_type"
            )
            existing["parent_link_id"] = existing["event"].get("parent_link_id")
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
        candidate_id = _new_id("candidate")
        candidate = {
            "id": candidate_id,
            "work_intent_id": f"work_intent_{candidate_id}",
            "canonical_work_id": f"work_intent_{candidate_id}",
            "is_active_projection": True,
            "status": "pending",
            "group_id": message.group_id,
            "created_at": _now_iso(),
            "updated_at": _now_iso(),
            "message_id": message.id,
            "origin_message_id": message.id,
            "event": _merge_candidate_event(
                {},
                event,
                message,
                authority_verified=(
                    authority_verified
                    if authority_verified is not None
                    else _author_can_form_task(
                        message,
                        event,
                        event,
                        self.group_members,
                    )
                ),
            ),
            "work_relation": event.work_relation,
            "task_kind": event.task_kind,
            "required_capabilities": list(event.required_capabilities),
            "parent_link_type": event.parent_link_type,
            "parent_link_id": event.parent_link_id,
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
            if (
                event.link_type == "task"
                and event.link_id
                and _candidate_is_bound_to_different_task(candidate, event.link_id)
            ):
                # Message/evidence overlap is not task identity. This matters
                # especially when one chat message updates multiple tasks: a
                # pending candidate for task B must not enrich task A merely
                # because both updates share the same author and message id.
                continue
            if _new_intent_conflicts_with_candidate(candidate, message, event):
                continue
            if candidate.get("status") in {"merged", "ignored"}:
                candidate_event = (
                    candidate.get("event")
                    if isinstance(candidate.get("event"), dict)
                    else {}
                )
                if not (
                    allow_merged_ref_match
                    and _candidate_ref_matches(
                        candidate,
                        candidate_event,
                        event.link_id,
                    )
                ):
                    # A link to one terminal track is not permission to reopen
                    # every other cancelled/merged track that merely shares
                    # batch evidence or participants.
                    continue
            if candidate.get("status") not in {"pending", "merged", "ignored"}:
                continue
            score, reasons = _candidate_match_score(candidate, message, event)
            if (
                score >= MATCH_SCORE_THRESHOLD
                and _candidate_match_reasons_establish_identity(event, reasons)
            ):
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
        merged_candidate_event = (
            _merge_candidate_event(
                candidate.get("event", {}),
                event,
                message,
                authority_verified=_author_can_form_task(
                    message,
                    event,
                    event,
                    self.group_members,
                ),
            )
            if candidate
            else None
        )
        # A formal Task is the scalar source of truth.  Related pending
        # candidates still contribute their list facts and mutation history so
        # a later owner decision can supersede them audibly, but a narrower
        # candidate must never replace the Task's title/objective/deliverable,
        # owner, deadline, or priority.
        if (
            merged_candidate_event is not None
            and event.link_type == "task"
            and bool(event.link_id)
            and event.link_id in self.tasks
        ):
            merged_candidate_event = _preserve_formal_task_scalar_boundary(
                merged_candidate_event,
                event,
            )
        merged = (
            TaskEvent.model_validate(merged_candidate_event)
            if merged_candidate_event is not None
            else event.model_copy(deep=True)
        )
        absorbed = False
        for child in self.candidates:
            if (
                child.get("status") != "pending"
                or child is candidate
                or not _candidate_group_matches(child, message)
                or not _composite_bundle_absorption_reasons(child, merged)
            ):
                continue
            raw_event = child.get("event")
            if not isinstance(raw_event, dict):
                continue
            description = _event_record_description(raw_event)
            for field_name in ("participants", *FACT_LIST_FIELDS):
                incoming = [str(item) for item in description.get(field_name) or []]
                if not incoming:
                    continue
                current = list(getattr(merged.task_description, field_name) or [])
                setattr(
                    merged.task_description,
                    field_name,
                    _unique([*current, *incoming]),
                )
                affected_field = canonical_task_affected_field(field_name)
                if affected_field:
                    merged.affected_fields = _unique([
                        *merged.affected_fields,
                        affected_field,
                    ])
            merged.evidence_message_ids = _unique([
                *merged.evidence_message_ids,
                *_list_value(raw_event.get("evidence_message_ids")),
            ])
            absorbed = True
        if absorbed:
            merged.reason_codes = _unique([
                *merged.reason_codes,
                "child_bundle_merge",
            ])
        return merged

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
            if _candidate_is_bound_to_different_task(candidate, task_id):
                continue
            composite_reasons = _composite_bundle_absorption_reasons(
                candidate,
                event,
            )
            conflicts = _new_intent_conflicts_with_candidate(
                candidate,
                message,
                event,
            )
            if conflicts and not composite_reasons:
                continue
            score, reasons = _candidate_match_score(candidate, message, event)
            identity_match = _candidate_match_reasons_establish_identity(event, reasons)
            if (score >= MATCH_SCORE_THRESHOLD and identity_match) or composite_reasons:
                reasons = _unique([*reasons, *composite_reasons])
                if composite_reasons:
                    score = max(score, MATCH_SCORE_THRESHOLD)
                candidate["status"] = "merged"
                candidate["merged_task_id"] = task_id
                candidate["target_task_id"] = task_id
                candidate["merged_at"] = _now_iso()
                candidate["merged_message_id"] = message.id
                candidate["updated_at"] = _now_iso()
                candidate["last_match_score"] = score
                candidate["last_match_reasons"] = reasons
                if composite_reasons:
                    candidate["merge_reason_codes"] = _unique([
                        *candidate.get("merge_reason_codes", []),
                        *composite_reasons,
                    ])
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
        if "owner" in event.affected_fields and event.owner:
            agent_owner = resolve_agent_reference(self.group_members, event.owner)
            human_owner = resolve_human_reference(self.group_members, event.owner)
            if agent_owner:
                next_task["execution_owner"] = agent_owner
                next_task["execution_owner_source"] = "explicit_task_owner"
            elif human_owner:
                next_task["accountable_owner"] = human_owner
                next_task["accountable_owner_source"] = "explicit_task_owner"
        if (
            str(meta.get("semantic_contract_version") or "").startswith("5.")
            and not str(next_task.get("execution_owner") or "").strip()
        ):
            selected_agent = resolve_agent_reference(
                self.group_members,
                meta.get("suggested_target_agent"),
            )
            if selected_agent:
                next_task["execution_owner"] = selected_agent
                next_task["execution_owner_source"] = "decision_policy_v5"
        # ``_apply_event_to_task`` deliberately has no access to the group
        # directory. Recompute readiness here after canonical identity
        # resolution so a non-empty but unresolvable owner phrase cannot make a
        # task runnable or dispatch-ready.
        readiness = _score_task_readiness(next_task, self.group_members)
        next_task["readiness_score"] = readiness["score"]
        next_task["spec_readiness_score"] = readiness["score"]
        next_task["readiness_contract"] = readiness.get(
            "readiness_contract"
        )
        next_task["readiness_profile_version"] = readiness.get(
            "readiness_profile_version"
        )
        next_task["completion_contract"] = readiness.get(
            "completion_contract", []
        )
        next_task["completion_contract_source"] = readiness.get(
            "completion_contract_source"
        )
        next_task["missing_fields"] = readiness["missing_fields"]
        next_task["readiness_summary"] = readiness["summary"]
        next_task["is_runnable"] = readiness["is_runnable"]
        next_task["suggestion_ready"] = readiness["is_runnable"]
        next_task["dispatch_ready"] = bool(
            next_task.get("dispatch_ready")
            and readiness["is_runnable"]
        )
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
            "llm_call_id": meta.get("llm_call_id"),
            "action": model_decision.action,
            "model_action": meta.get("model_action", model_decision.action),
            "effective_action": model_decision.action,
            "external_action": model_decision.external_action,
            "model_external_action": meta.get(
                "model_external_action",
                model_decision.external_action,
            ),
            "effective_external_action": model_decision.external_action,
            "internal_policy": model_decision.internal_policy,
            "model_internal_policy": meta.get(
                "model_internal_policy",
                model_decision.internal_policy,
            ),
            "effective_internal_policy": model_decision.internal_policy,
            "state_effect": state_effect,
            "should_speak": intent_result.should_gm_agent_speak,
            "model_should_speak": meta.get(
                "model_should_speak",
                intent_result.should_gm_agent_speak,
            ),
            "target_scope": model_decision.target_scope,
            "message_draft": model_decision.message_draft,
            "reason": model_decision.reason,
            "reason_codes": model_decision.reason_codes,
            "confidence": model_decision.confidence,
            "source": meta.get("provider", "unknown"),
            "model": meta.get("model"),
            "decision_override": meta.get("decision_override"),
            "decision_override_chain": meta.get("decision_override_chain") or [],
            "intervention_fingerprint": meta.get("intervention_fingerprint"),
            "intervention_policy": copy.deepcopy(
                meta.get("intervention_policy") or {}
            ),
            "execution_effect_policy": copy.deepcopy(
                meta.get("execution_effect_policy") or {}
            ),
            "action_eligibility_projection": copy.deepcopy(
                meta.get("action_eligibility_projection") or {}
            ),
            "guarded_high_risk_execution": copy.deepcopy(
                meta.get("guarded_high_risk_execution") or {}
            ),
            "formal_task_change_obligation": copy.deepcopy(
                meta.get("formal_task_change_obligation") or {}
            ),
            "autonomy_policy": copy.deepcopy(
                meta.get("autonomy_policy") or {}
            ),
            "goal_intervention_policy": copy.deepcopy(
                meta.get("goal_intervention_policy") or {}
            ),
            "intervention_obligation": copy.deepcopy(
                meta.get("intervention_obligation") or {}
            ),
            "agent_task_id": meta.get("agent_task_id"),
            "agent_task_record_action": meta.get("agent_task_record_action", "none"),
            "agent_task_gate": meta.get("agent_task_gate"),
            "goal_execution_projection": copy.deepcopy(
                meta.get("goal_execution_projection") or {}
            ),
            "used_mock": bool(meta.get("used_mock") or meta.get("usedMock")),
            "usedMock": bool(meta.get("used_mock") or meta.get("usedMock")),
            "call_failed": bool(meta.get("call_failed") or meta.get("callFailed")),
            "fallback_mode": meta.get("fallback_mode") or meta.get("fallbackMode"),
            "merge_modes": [item["mode"] for item in merge_actions],
            "task_modified": task_effect["task_modified"],
            "task_effect_type": task_effect["effect_type"],
            "task_change_summary": task_effect["summary"],
            "task_changes": task_effect["changes"],
            "routing": copy.deepcopy(meta.get("routing") or {}),
            "routing_context": copy.deepcopy(
                meta.get("routing_context") or {}
            ),
            "unresolved_observation": copy.deepcopy(
                meta.get("unresolved_observation") or {}
            ),
            "router_ambiguity_exact_id_rejected": copy.deepcopy(
                meta.get("router_ambiguity_exact_id_rejected") or {}
            ),
            "system_planning_root_selection": copy.deepcopy(
                meta.get("system_planning_root_selection") or {}
            ),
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
            "id": meta.get("llm_call_id") or _new_id("llm"),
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
            "transport_canonicalizations": meta.get(
                "transport_canonicalizations"
            ) or [],
            "intent_contract_version": meta.get("intent_contract_version") or (
                "3.0"
                if (meta.get("task_delta_contract") or {}).get("source") == "native_v3"
                else "2.0"
            ),
            "response_id": meta.get("response_id"),
            "response_ids": meta.get("response_ids") or [],
            "finish_reason": meta.get("finish_reason"),
            "failure_category": meta.get("failure_category"),
            "provider_response_received": bool(meta.get("provider_response_received")),
            "attempt_count": int(
                meta["attempt_count"]
                if "attempt_count" in meta
                else 1
            ),
            "provider_call_count": int(
                meta["provider_call_count"]
                if "provider_call_count" in meta
                else (
                    0
                    if (
                        (meta.get("used_mock") or meta.get("usedMock"))
                        and str(meta.get("provider") or "").lower()
                        in {"", "mock", "deterministic"}
                        and not (meta.get("fallback_from") or meta.get("fallbackFrom"))
                    )
                    else 1
                )
            ),
            "pipeline_invocation_count": int(
                meta.get("pipeline_invocation_count") or 0
            ),
            "pipeline_calls": copy.deepcopy(meta.get("pipeline_calls") or {}),
            "batch_id": meta.get("batch_id") or meta.get("batchId"),
            "batch_size": meta.get("batch_size") or meta.get("batchSize"),
            "batch_index": meta.get("batch_index") or meta.get("batchIndex"),
            "analysis_mode": meta.get("analysis_mode") or meta.get("analysisMode"),
            "batch_shared_call": bool(meta.get("batch_shared_call")),
            "retry_count": int(meta.get("retry_count") or 0),
            "attempts": meta.get("attempts") or [],
            "error_context_excerpt": meta.get("error_context_excerpt"),
            "output_length": meta.get("output_length"),
            "output_sha256": meta.get("output_sha256"),
            "decision_override": meta.get("decision_override"),
            "decision_override_chain": meta.get("decision_override_chain") or [],
            "semantic_normalizations": list(
                meta.get("semantic_normalizations") or []
            ),
            "postprocessing_trace": copy.deepcopy(
                meta.get("postprocessing_trace") or []
            ),
            "postprocessor_audit": copy.deepcopy(
                meta.get("postprocessor_audit") or []
            ),
            "postprocessor_summary": copy.deepcopy(
                meta.get("postprocessor_summary") or {}
            ),
            "task_delta_contract": copy.deepcopy(
                meta.get("task_delta_contract") or {}
            ),
            "native_direct_path": copy.deepcopy(
                meta.get("native_direct_path") or {}
            ),
            "native_reducer_shadow": copy.deepcopy(
                meta.get("native_reducer_shadow") or {}
            ),
            "native_reducer": copy.deepcopy(
                meta.get("native_reducer") or {}
            ),
            "mutation_authorization": copy.deepcopy(
                meta.get("mutation_authorization") or {}
            ),
            "guarded_high_risk_execution": copy.deepcopy(
                meta.get("guarded_high_risk_execution") or {}
            ),
            "formal_task_change_obligation": copy.deepcopy(
                meta.get("formal_task_change_obligation") or {}
            ),
            "cross_contract_confirmation": copy.deepcopy(
                meta.get("cross_contract_confirmation") or {}
            ),
            "cross_contract_confirmation_assessment": copy.deepcopy(
                meta.get("cross_contract_confirmation_assessment") or {}
            ),
            "work_identity_envelope": copy.deepcopy(
                meta.get("work_identity_envelope") or {}
            ),
            "semantic_validation": copy.deepcopy(
                meta.get("semantic_validation") or {}
            ),
            "identity_envelope_violations": copy.deepcopy(
                meta.get("identity_envelope_violations") or []
            ),
            "unresolved_observation": copy.deepcopy(
                meta.get("unresolved_observation") or {}
            ),
            "router_ambiguity_exact_id_rejected": copy.deepcopy(
                meta.get("router_ambiguity_exact_id_rejected") or {}
            ),
            "work_identity_resolution": copy.deepcopy(
                meta.get("work_identity_resolution") or []
            ),
            "identity_resolved_task_delta_projection": copy.deepcopy(
                meta.get("identity_resolved_task_delta_projection") or {}
            ),
            "policy_verdict": copy.deepcopy(
                meta.get("policy_verdict") or {}
            ),
            "policy_compiler": copy.deepcopy(
                meta.get("policy_compiler") or {}
            ),
            "system_planning_root_selection": copy.deepcopy(
                meta.get("system_planning_root_selection") or {}
            ),
            "action_authority": meta.get("action_authority"),
            "execution_decision_source": meta.get(
                "execution_decision_source"
            ),
            "task_model_execution_decision": copy.deepcopy(
                meta.get("task_model_execution_decision")
            ),
            "model_execution_decision": copy.deepcopy(
                meta.get("model_execution_decision")
                or intent_result.execution_decision.model_dump()
            ),
            "effective_execution_decision": (
                intent_result.execution_decision.model_dump()
            ),
            "intervention_obligation": copy.deepcopy(
                meta.get("intervention_obligation") or {}
            ),
            "latency_ms": meta.get("latency_ms"),
            "usage": usage,
            "input_tokens": usage.get("input_tokens", 0),
            "output_tokens": usage.get("output_tokens", 0),
            "total_tokens": usage.get("total_tokens", 0),
            "cache_read_tokens": usage.get("cache_read_tokens", 0),
            "cache_write_tokens": usage.get("cache_write_tokens", 0),
            "cache_miss_tokens": usage.get("cache_miss_tokens", 0),
            "cache_hit_ratio": usage.get("cache_hit_ratio", 0),
            "prompt_cache_key": meta.get("prompt_cache_key"),
            "prompt_cache_key_sent": bool(meta.get("prompt_cache_key_sent")),
            "prompt_prefix_fingerprints": meta.get("prompt_prefix_fingerprints") or {},
            "stable_context_chars": meta.get("stable_context_chars", 0),
            "payload_chars": meta.get("payload_chars", 0),
            "event_count": len(intent_result.task_events),
            "message_act_count": len(intent_result.message_acts),
            "message_acts": [
                {
                    "act_type": act.act_type,
                    "semantic_kind": act.semantic_kind,
                    "operation": act.operation,
                    "link_type": act.link_type,
                    "link_id": act.link_id,
                    "goal_key": act.goal_key,
                    "confidence": act.confidence,
                }
                for act in intent_result.message_acts
            ],
            "operation": intent_result.state_delta.operation,
            "event_operations": [event.operation for event in intent_result.task_events],
            "event_links": [
                {"link_type": event.link_type, "link_id": event.link_id}
                for event in intent_result.task_events
            ],
            "should_speak": intent_result.should_gm_agent_speak,
            "gm_action": intent_result.gm_agent_decision.action,
            "model_action": meta.get(
                "model_action",
                intent_result.gm_agent_decision.action,
            ),
            "effective_action": intent_result.gm_agent_decision.action,
            "external_action": intent_result.gm_agent_decision.external_action,
            "model_external_action": meta.get(
                "model_external_action",
                intent_result.gm_agent_decision.external_action,
            ),
            "effective_external_action": intent_result.gm_agent_decision.external_action,
            "internal_policy": intent_result.gm_agent_decision.internal_policy,
            "model_internal_policy": meta.get(
                "model_internal_policy",
                intent_result.gm_agent_decision.internal_policy,
            ),
            "effective_internal_policy": intent_result.gm_agent_decision.internal_policy,
            "state_effect": _state_effect_from_merge_actions(merge_actions, task_effect["effect_type"]),
            "gm_reason": intent_result.gm_agent_decision.reason,
            "gm_reason_codes": intent_result.gm_agent_decision.reason_codes,
            "message_draft": intent_result.gm_agent_decision.message_draft,
            "merge_modes": [item["mode"] for item in merge_actions],
            "task_modified": task_effect["task_modified"],
            "task_effect_type": task_effect["effect_type"],
            "task_change_summary": task_effect["summary"],
            "task_changes": task_effect["changes"],
            "agent_task_id": meta.get("agent_task_id"),
            "agent_task_record_action": meta.get("agent_task_record_action", "none"),
            "agent_task_gate": meta.get("agent_task_gate"),
            "goal_execution_projection": copy.deepcopy(
                meta.get("goal_execution_projection") or {}
            ),
            "intervention_fingerprint": meta.get("intervention_fingerprint"),
            "intervention_policy": copy.deepcopy(
                meta.get("intervention_policy") or {}
            ),
            "execution_effect_policy": copy.deepcopy(
                meta.get("execution_effect_policy") or {}
            ),
            "action_eligibility_projection": copy.deepcopy(
                meta.get("action_eligibility_projection") or {}
            ),
            "autonomy_policy": copy.deepcopy(
                meta.get("autonomy_policy") or {}
            ),
            "goal_intervention_policy": copy.deepcopy(
                meta.get("goal_intervention_policy") or {}
            ),
            "prefilter_matched_signals": meta.get("prefilter_matched_signals") or [],
            "ignored_prefilter_signals": meta.get("ignored_prefilter_signals") or [],
            "routing": copy.deepcopy(meta.get("routing") or {}),
            "routing_context": copy.deepcopy(
                meta.get("routing_context") or {}
            ),
            "routing_escalated": bool(meta.get("routing_escalated")),
            "routing_escalation_reason": meta.get(
                "routing_escalation_reason"
            ),
            "task_projection_guard": copy.deepcopy(
                meta.get("task_projection_guard") or {}
            ),
            "intent_result": intent_result.model_dump(),
            "error": meta.get("error"),
        }
        self.llm_calls.append(call)
        if len(self.llm_calls) > MAX_LLM_CALLS:
            del self.llm_calls[: len(self.llm_calls) - MAX_LLM_CALLS]
        return call

    def record_failed_llm_call(
        self,
        message: ChatMessage,
        meta: dict[str, Any],
    ) -> dict[str, Any]:
        """Persist terminal provider failures even when intent merge cannot run."""

        failure_meta = {
            **meta,
            "callFailed": True,
            "call_failed": True,
            "agent_task_record_action": "none",
        }
        return self._record_llm_call(
            message,
            empty_intent_result("intent provider call failed; no state mutation applied"),
            failure_meta,
            [],
        )

    def _record_agent_task_if_ready(
        self,
        message: ChatMessage,
        intent_result: IntentResult,
        meta: dict[str, Any],
        merge_actions: list[dict[str, Any]],
    ) -> dict[str, Any] | None:
        decision = intent_result.gm_agent_decision
        invariant_reconciled = False
        primary_event_index = _select_primary_agent_task_event_index(
            intent_result.task_events,
            preferred_indexes=_selected_system_planning_root_indexes(
                meta,
                len(intent_result.task_events),
            ),
        )
        primary_event = (
            intent_result.task_events[primary_event_index]
            if primary_event_index is not None
            else None
        )
        primary_action = (
            merge_actions[primary_event_index]
            if primary_event_index is not None
            and primary_event_index < len(merge_actions)
            else None
        )
        if (
            decision.action == "create_agent_task"
            and primary_event is not None
            and isinstance(primary_action, dict)
            and primary_action.get("mode") == "ignored"
        ):
            # Never leave a dispatchable orphan envelope when its canonical
            # task projection was rejected (for example, low-confidence model
            # wording).  Goal orchestration may still expose a retry/clarify
            # action, but Dispatcher must not receive state that has no Task,
            # Candidate, or Goal identity.
            meta["agent_task_record_action"] = "blocked_by_task_projection"
            meta["agent_task_projection_suppressed"] = {
                "reason": "primary_task_event_was_ignored",
                "message_id": message.id,
            }
            decision.action = "silence"
            decision.external_action, decision.internal_policy = split_gm_action(
                decision.action
            )
            decision.target_scope = "agent_only"
            decision.message_draft = None
            return None
        exact_primary_task_target = bool(
            primary_event is not None
            and primary_event.link_type == "task"
            and str(primary_event.link_id or "").strip()
            and isinstance(primary_action, dict)
            and str(primary_action.get("target_task_id") or "").strip()
            == str(primary_event.link_id).strip()
        )
        if (
            decision.action in {"create_agent_task", "suggest_agent_task"}
            and isinstance(primary_action, dict)
            and primary_action.get("mode") == "candidate"
            and "non_exact_track_link"
            in set(primary_action.get("promotion_blockers") or [])
            and not exact_primary_task_target
        ):
            # Evidence overlap can show that two work items are related, but it
            # does not establish that they are the same task.  Never let an
            # identity-ambiguous candidate bypass formal Task formation and
            # become a dispatchable AgentTask envelope.  An event that already
            # references one exact formal Task is different: the Candidate is
            # only the legacy representation of a proposed field update, and
            # ``target_task_id`` proves that it remains on that same lineage.
            meta["agent_task_record_action"] = "blocked_by_ambiguous_track_identity"
            meta["agent_task_projection_suppressed"] = {
                "reason": "non_exact_track_link",
                "candidate_id": primary_action.get("candidate_id"),
                "message_id": message.id,
            }
            decision.action = "silence"
            decision.external_action, decision.internal_policy = split_gm_action(
                decision.action
            )
            decision.target_scope = "agent_only"
            decision.message_draft = None
            return None
        projected_task_ids = _unique([
            *[
                str(action.get("task_id") or action.get("target_task_id") or "")
                for action in merge_actions
                if isinstance(action, dict)
            ],
            *(
                [str(primary_event.link_id)]
                if primary_event is not None
                and primary_event.link_type == "task"
                and primary_event.link_id
                else []
            ),
        ])
        if len(projected_task_ids) == 1:
            projected_task = self.tasks.get(projected_task_ids[0])
            if (
                isinstance(projected_task, dict)
                and self._task_has_canonical_goal_execution(projected_task)
                and not meta.get(
                    "allow_goal_execution_agent_task_projection"
                )
            ):
                meta["agent_task_record_action"] = "suppressed_by_goal_execution"
                meta["agent_task_projection_suppressed"] = {
                    "reason": "formal_task_already_owned_by_goal_execution",
                    "task_id": projected_task_ids[0],
                    "message_id": message.id,
                }
                return None
        intervention_policy = meta.get("intervention_policy") or {}
        if (
            intervention_policy.get("verdict") == "suppress"
            and intervention_policy.get("suppressedAction")
            in {"create_agent_task", "suggest_agent_task"}
        ):
            meta["agent_task_record_action"] = "suppressed_by_intervention_policy"
            return None
        if decision.action not in {"create_agent_task", "suggest_agent_task"}:
            execution_effect_policy = (
                meta.get("execution_effect_policy")
                if isinstance(meta.get("execution_effect_policy"), dict)
                else {}
            )
            if (
                meta.get("action_authority") == "deterministic_policy"
                and execution_effect_policy
                and execution_effect_policy.get("effectAllowed") is False
            ):
                # State projection is downstream of the Policy Compiler. A
                # runnable Task cannot resurrect an execution effect that the
                # typed effect gate explicitly deferred or rejected.
                meta["agent_task_record_action"] = (
                    "suppressed_by_execution_effect_policy"
                )
                return None
            invariant_task = self._agent_task_invariant_task(
                intent_result,
                merge_actions,
                preferred_event_index=primary_event_index,
            )
            if invariant_task is None:
                return None
            invariant_owner = str(invariant_task.get("owner") or "").strip()
            known_agent_references = actor_references(
                self.group_members,
                "agent",
            )
            system_planning = bool(
                invariant_owner not in known_agent_references
                and (
                    _has_system_plannable_execution_plan(invariant_task)
                    or _has_explicit_system_planning_request(invariant_task)
                )
            )
            decision.action = "create_agent_task"
            decision.external_action, decision.internal_policy = split_gm_action(decision.action)
            should_acknowledge = bool(
                primary_event
                and (
                    primary_event.formation_signal == "task_confirmed"
                    or primary_event.operation == "commit_update"
                )
            )
            decision.target_scope = "group" if should_acknowledge else "agent_only"
            decision.message_draft = None
            decision.reason = (
                "formal task is runnable and authorized for system planning; "
                "create or refresh its execution envelope."
                if system_planning
                else (
                    "formal task is runnable and explicitly assigned to Agent "
                    f"{invariant_task.get('owner')}; create or refresh its execution envelope."
                )
            )
            decision.reason_codes = _unique([
                *decision.reason_codes,
                "system_planning_requested" if system_planning else "explicit_owner",
                "authorized_decision",
                "agent_handoff_requested",
                "agent_task_runnable",
            ])
            decision.confidence = max(decision.confidence, 0.9)
            intent_result.should_gm_agent_speak = should_acknowledge
            meta["decision_override"] = "runnable_agent_owned_task_envelope_reconciled"
            invariant_reconciled = True

        creation_gate = _agent_task_creation_gate(
            message=message,
            decision=decision,
            intent_result=intent_result,
            invariant_reconciled=invariant_reconciled,
            group_members=self.group_members,
        )
        meta["agent_task_gate"] = creation_gate
        if not creation_gate["allowed"]:
            if (
                decision.action == "suggest_agent_task"
                and meta.get("action_authority") == "deterministic_policy"
            ):
                # A suggestion is an interaction verdict, not an execution
                # effect. Lack of dispatch authority must not rewrite its
                # public reason or manufacture a pending execution envelope.
                meta["agent_task_record_action"] = "suggestion_only"
                return None
            prior_override = meta.get("decision_override")
            meta["decision_override_chain"] = _unique([
                *(meta.get("decision_override_chain") or []),
                *([str(prior_override)] if prior_override else []),
                "agent_task_creation_blocked_missing_authorization",
            ])
            meta["decision_override"] = "agent_task_creation_blocked_missing_authorization"
            meta["agent_task_record_action"] = "blocked"
            decision.action = "silence"
            decision.external_action, decision.internal_policy = split_gm_action(
                decision.action
            )
            decision.target_scope = "agent_only"
            decision.message_draft = None
            decision.reason = (
                "Agent task creation was blocked because the current evidence contains "
                "neither an explicit Agent handoff nor an authorized converged-task "
                "planning trigger."
            )
            decision.reason_codes = _unique([
                *decision.reason_codes,
                "insufficient_evidence",
            ])
            intent_result.should_gm_agent_speak = False
            return None

        effective_event = self._effective_agent_task_event(
            primary_event,
            merge_actions,
            event_index=primary_event_index,
        )
        selected_action = (
            merge_actions[primary_event_index]
            if primary_event_index is not None
            and primary_event_index < len(merge_actions)
            else {}
        )
        task_id = selected_action.get("task_id")
        if (
            not task_id
            and primary_event is not None
            and primary_event.link_type == "task"
            and str(primary_event.link_id or "").strip()
            and str(selected_action.get("target_task_id") or "").strip()
            == str(primary_event.link_id).strip()
        ):
            # A proposed update to an exact formal Task is represented by the
            # compatibility merger as a Candidate whose ``target_task_id`` is
            # that same Task.  Execution must remain anchored to the exact
            # formal identity rather than to the transient update wrapper.
            task_id = str(primary_event.link_id).strip()
        candidate_id = selected_action.get("candidate_id")
        task_record = self.tasks.get(task_id) if task_id else None
        candidate_record = next(
            (item for item in self.candidates if item.get("id") == candidate_id),
            None,
        )
        lineage_task_record = task_record
        if lineage_task_record is None and candidate_record is not None:
            linked_task_id = str(
                candidate_record.get("target_task_id")
                or candidate_record.get("merged_task_id")
                or ""
            )
            lineage_task_record = self.tasks.get(linked_task_id)
        execution_task_kind = next(
            (
                value
                for value in (
                    str(
                        getattr(effective_event, "task_kind", "general")
                        or "general"
                    ),
                    str(
                        (task_record or {}).get("task_kind")
                        or "general"
                    ),
                    str(
                        (candidate_record or {}).get("task_kind")
                        or "general"
                    ),
                    str(
                        getattr(primary_event, "task_kind", "general")
                        or "general"
                    ),
                )
                if value != "general"
            ),
            "general",
        )
        persisted_capability_target = resolve_agent_for_capabilities(
            self.group_members,
            [
                *capability_requirements_for_task_kind(execution_task_kind),
                *(
                    task_record.get("required_capabilities") or []
                    if isinstance(task_record, dict)
                    else []
                ),
                *(
                    candidate_record.get("required_capabilities") or []
                    if isinstance(candidate_record, dict)
                    else []
                ),
            ],
        )
        existing_evidence = set(effective_event.evidence_message_ids if effective_event else [])
        for event in intent_result.task_events:
            existing_evidence.update(event.evidence_message_ids)
        existing_evidence.update(_extract_evidence_ids(decision.message_draft))
        existing_evidence.add(message.id)
        event_capability_target = (
            _suggested_agent_for_event(
                effective_event,
                self.group_members,
            )
            if effective_event is not None
            else None
        )
        # A message-wide hint cannot safely choose between two independent
        # work items.  It is retained only as a single-event compatibility
        # fallback while event-local typed routing becomes the sole authority.
        message_capability_target = (
            resolve_agent_reference(
                self.group_members,
                meta.get("suggested_target_agent"),
            )
            if len(intent_result.task_events) == 1
            else None
        )
        target_agent = (
            resolve_agent_reference(
                self.group_members,
                primary_event.owner if primary_event else None,
            )
            or resolve_agent_reference(
                self.group_members,
                effective_event.owner if effective_event else None,
            )
            or resolve_agent_reference(
                self.group_members,
                meta.get("explicit_execution_target"),
            )
            or persisted_capability_target
            or event_capability_target
            or message_capability_target
            or resolve_agent_reference(
                self.group_members,
                meta.get("goal_execution_target_agent"),
            )
            or resolve_agent_reference(
                self.group_members,
                _extract_target_agent(decision.message_draft),
            )
        )
        execution_plan = (
            effective_event.task_description.user_execution_plan
            if effective_event
            else None
        )
        needs_system_planning = bool(
            "system_planning_requested" in set(decision.reason_codes)
            or (
                execution_plan
                and (
                    execution_plan.mode == "user_guided"
                    or any(
                        item.assignment_policy != "hard"
                        for item in execution_plan.subtasks
                    )
                )
            )
        )
        status = (
            "ready_to_plan"
            if decision.action == "create_agent_task" and needs_system_planning
            else "ready_to_dispatch"
            if decision.action == "create_agent_task"
            else "pending_human_confirmation"
        )
        has_complete_user_plan = bool(
            execution_plan
            and execution_plan.mode == "user_defined"
            and execution_plan.subtasks
            and all(item.assigned_agent for item in execution_plan.subtasks)
        )
        if (
            decision.action == "create_agent_task"
            and not needs_system_planning
            and not target_agent
            and not has_complete_user_plan
        ):
            meta["agent_task_record_action"] = "blocked_missing_execution_target"
            meta["decision_override"] = "direct_dispatch_blocked_missing_execution_target"
            decision.action = "ask_clarification"
            decision.external_action, decision.internal_policy = split_gm_action(
                decision.action
            )
            decision.target_scope = "group"
            decision.message_draft = (
                "任务内容已经明确，但尚未匹配到可执行的 Agent。请补充执行者，"
                "或授权 GM Agent 按群内能力生成执行图。"
            )
            decision.reason = (
                "direct dispatch requires either a resolved Agent or a complete "
                "node-level user execution plan"
            )
            decision.reason_codes = _unique([
                *decision.reason_codes,
                "missing_execution_target",
                "requires_human_confirmation",
            ])
            intent_result.should_gm_agent_speak = True
            return None
        suggested_target_agent = (
            target_agent
            if needs_system_planning
            and not (
                primary_event
                and target_agent
                and target_agent == primary_event.owner
                and "explicit_owner" in set(primary_event.reason_codes)
            )
            else None
        )
        if suggested_target_agent:
            target_agent = None
        if effective_event:
            decision.message_draft = _build_agent_task_message(
                effective_event,
                target_agent,
                decision.action,
                sorted(existing_evidence),
                suggested_target_agent=suggested_target_agent,
            )
        natural_planning_ack = bool(
            decision.action == "create_agent_task"
            and needs_system_planning
            and "natural_execution_commitment" in set(decision.reason_codes)
            and effective_event is not None
        )
        if natural_planning_ack:
            decision.target_scope = "group"
            capability_hint = (
                f"（当前首选能力匹配：{suggested_target_agent}）"
                if suggested_target_agent
                else ""
            )
            decision.message_draft = (
                f"已创建“{effective_event.task_title}”任务，将根据群内 Agent 能力"
                f"自主生成执行图并由执行图逐节点分配{capability_hint}；"
                "规划和派发结果会继续同步到群里。"
            )
            intent_result.should_gm_agent_speak = True
        resolved_execution_owner = target_agent or suggested_target_agent
        if (
            task_record
            and decision.action == "create_agent_task"
            and resolved_execution_owner
        ):
            # The task projection may intentionally omit an owner when the
            # group delegated assignment to GM Agent. Once the deterministic
            # capability resolver has selected one concrete Agent, that
            # assignment is canonical execution state rather than an LLM fact.
            task_record["execution_owner"] = resolved_execution_owner
            task_record["execution_owner_source"] = "capability_resolver"
            # Keep ``owner`` only as a legacy projection when no human
            # accountability fact exists. New consumers must use the two
            # explicit role fields and must never overwrite a named human with
            # an Agent capability assignment.
            if not str(task_record.get("owner") or "").strip():
                task_record["owner"] = resolved_execution_owner
            task_record["execution_assignment"] = {
                "owner": resolved_execution_owner,
                "source": "capability_resolver",
                "message_id": message.id,
                "status": (
                    "selected_for_planning"
                    if suggested_target_agent
                    else "selected_for_dispatch"
                ),
            }
        if task_record:
            existing_evidence.update(task_record.get("evidence_message_ids") or [])
            execution_title = str(task_record.get("title") or "")
            execution_objective = task_record.get("objective")
            execution_deliverable = task_record.get("deliverable")
            execution_deadline = task_record.get("deadline")
            execution_scope = list(task_record.get("scope") or [])
            execution_inputs = list(task_record.get("inputs") or [])
            execution_steps = list(task_record.get("execution_steps") or [])
            execution_plan = task_record.get("user_execution_plan")
            execution_acceptance = list(task_record.get("acceptance_criteria") or [])
            execution_constraints = list(task_record.get("constraints") or [])
            execution_dependencies = list(task_record.get("dependencies") or [])
            execution_risks = list(task_record.get("risks") or [])
            execution_participants = list(task_record.get("participants") or [])
            execution_description = str(task_record.get("description") or "")
        elif effective_event:
            execution_title = effective_event.task_title
            execution_objective = effective_event.task_description.objective
            execution_deliverable = effective_event.task_description.deliverable
            execution_deadline = effective_event.deadline
            execution_scope = list(effective_event.task_description.scope)
            execution_inputs = list(effective_event.task_description.inputs)
            execution_steps = list(effective_event.task_description.execution_steps)
            execution_plan = (
                effective_event.task_description.user_execution_plan.model_dump()
                if effective_event.task_description.user_execution_plan
                else None
            )
            execution_acceptance = list(effective_event.task_description.acceptance_criteria)
            execution_constraints = list(effective_event.constraints)
            execution_dependencies = list(effective_event.dependencies)
            execution_risks = list(effective_event.risks)
            execution_participants = list(effective_event.participants)
            execution_description = _build_task_description(
                effective_event.task_description.model_dump()
            )
        else:
            execution_title = _extract_task_title(decision.message_draft)
            execution_objective = None
            execution_deliverable = None
            execution_deadline = _extract_deadline(decision.message_draft)
            execution_scope = []
            execution_inputs = []
            execution_steps = []
            execution_plan = None
            execution_acceptance = []
            execution_constraints = []
            execution_dependencies = []
            execution_risks = []
            execution_participants = []
            execution_description = decision.reason
        handoff_context = _exact_agent_handoff_context_record(
            intent_result,
            tasks=self.tasks,
            candidates=self.candidates,
        )
        if handoff_context is not None:
            context_description = _work_description_view(handoff_context)
            execution_scope = _unique([
                *context_description.get("scope", []), *execution_scope,
            ])
            execution_inputs = _unique([
                *context_description.get("inputs", []), *execution_inputs,
            ])
            execution_steps = _unique([
                *context_description.get("execution_steps", []),
                *execution_steps,
            ])
            execution_acceptance = _unique([
                *context_description.get("acceptance_criteria", []),
                *execution_acceptance,
            ])
            execution_constraints = _unique([
                *context_description.get("constraints", []),
                *execution_constraints,
            ])
            execution_dependencies = _unique([
                *context_description.get("dependencies", []),
                *execution_dependencies,
            ])
            execution_risks = _unique([
                *context_description.get("risks", []), *execution_risks,
            ])
            context_event = (
                handoff_context.get("event")
                if isinstance(handoff_context.get("event"), dict)
                else {}
            )
            existing_evidence.update(
                handoff_context.get("evidence_message_ids") or []
            )
            existing_evidence.update(
                context_event.get("evidence_message_ids") or []
            )
        if natural_planning_ack and execution_title:
            decision.message_draft = (
                f"已创建“{execution_title}”任务，将根据群内 Agent 能力"
                "自主生成执行图并由执行图逐节点分配；规划和派发结果会继续同步到群里。"
            )
        execution_required_capabilities = _agent_task_required_capabilities(
            intent_result,
            effective_event=effective_event,
            task_kind=execution_task_kind,
            primary_event_index=primary_event_index,
            evidence_message_ids=existing_evidence,
            execution_plan=execution_plan,
            persisted_values=[
                *(
                    task_record.get("required_capabilities") or []
                    if isinstance(task_record, dict)
                    else []
                ),
                *(
                    candidate_record.get("required_capabilities") or []
                    if isinstance(candidate_record, dict)
                    else []
                ),
            ],
        )
        readiness = (
            _score_task_readiness(task_record, self.group_members)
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
                    "title": execution_title,
                    "task_kind": execution_task_kind,
                    "objective": execution_objective,
                    "deliverable": execution_deliverable,
                    "owner": target_agent,
                    "deadline": execution_deadline,
                    "constraints": execution_constraints,
                    "scope": execution_scope,
                    "inputs": execution_inputs,
                    "execution_steps": execution_steps,
                    "user_execution_plan": execution_plan,
                    "acceptance_criteria": execution_acceptance,
                    "dependencies": execution_dependencies,
                    "risks": execution_risks,
                    "evidence_message_ids": list(existing_evidence),
                    "status": "active",
                },
                self.group_members,
            )
        )
        policy_delta_index = meta.get("policy_delta_index_override")
        if not isinstance(policy_delta_index, int):
            policy_delta_index = primary_event_index
        policy_readiness = next((
            item
            for item in (
                (meta.get("decision_policy_v5") or {}).get(
                    "execution_readiness"
                ) or []
            )
            if item.get("delta_index") == policy_delta_index
        ), None)
        authorized_execution_indexes = {
            int(command["source_delta_index"])
            for command in (
                (meta.get("mutation_authorization") or {}).get(
                    "commands", []
                )
            )
            if command.get("execution_commitment_verdict") == "accepted"
            and isinstance(command.get("source_delta_index"), int)
        }
        policy_selected_indexes = {
            int(index)
            for index in (
                (meta.get("system_planning_root_selection") or {}).get(
                    "selected_indexes", []
                )
            )
            if isinstance(index, int)
        }
        policy_group_autonomy_ready = bool(
            policy_delta_index in policy_selected_indexes
            and "group_autonomy_policy" in set(decision.reason_codes)
        )
        policy_dispatch_ready = bool(
            decision.action == "create_agent_task"
            and isinstance(policy_readiness, dict)
            and policy_readiness.get("actionable")
            and policy_readiness.get("is_runnable")
            and (
                policy_readiness.get("selected_agent")
                or policy_readiness.get("system_planning_ready")
            )
            and (
                policy_delta_index in authorized_execution_indexes
                or policy_group_autonomy_ready
            )
        )
        if policy_dispatch_ready:
            readiness = {
                **readiness,
                **policy_readiness,
                "summary": (
                    "执行条件已由统一决策策略和类型化执行授权共同验证。"
                ),
            }
        scoped_handoff = bool(
            primary_event_index is not None
            and primary_event_index
            in set(meta.get("scoped_handoff_delta_indexes") or [])
        )
        if scoped_handoff:
            scoped_policy_readiness = next((
                item
                for item in (
                    (meta.get("decision_policy_v5") or {}).get(
                        "execution_readiness"
                    ) or []
                )
                if item.get("delta_index") == primary_event_index
                and item.get("readiness_contract")
                in {"scoped_agent_handoff.v1", "explicit_agent_handoff.v1"}
            ), None)
            if isinstance(scoped_policy_readiness, dict):
                readiness = {
                    **readiness,
                    **scoped_policy_readiness,
                    "summary": (
                        "当前 Agent 承接仅授权执行已类型化的有界工作，"
                        "不扩展为未被当前证据覆盖的任务范围。"
                    ),
                }
        if candidate_record and not task_record and not scoped_handoff and (
            candidate_record.get("has_unresolved_conflicts")
            or (
                not candidate_record.get("suggestion_ready")
                and not policy_dispatch_ready
            )
            or candidate_record.get("status") != "pending"
        ):
            meta["agent_task_record_action"] = "blocked_by_candidate_readiness"
            meta["agent_task_projection_suppressed"] = {
                "reason": "candidate_not_runnable",
                "candidate_id": candidate_record.get("id"),
                "status": candidate_record.get("status"),
                "suggestion_ready": candidate_record.get("suggestion_ready"),
                "has_unresolved_conflicts": candidate_record.get(
                    "has_unresolved_conflicts"
                ),
            }
            return None
        persisted_task_runnable = bool(
            task_record
            and task_record.get(
                "suggestion_ready", task_record.get("is_runnable")
            )
            and task_record.get("is_runnable")
        )
        if task_record and not scoped_handoff and not (
            readiness.get("is_runnable") or persisted_task_runnable
        ):
            meta["agent_task_record_action"] = "blocked_by_task_readiness"
            meta["agent_task_projection_suppressed"] = {
                "reason": "task_not_runnable",
                "task_id": task_record.get("id"),
                "suggestion_ready": bool(readiness.get("is_runnable")),
                "is_runnable": bool(readiness.get("is_runnable")),
                "has_unresolved_conflicts": task_record.get(
                    "has_unresolved_conflicts"
                ),
                "missing_fields": list(readiness.get("missing_fields") or []),
                "readiness_score": readiness.get("score"),
            }
            return None

        child_work_items = self._child_work_items_for_parent(
            candidate_record=candidate_record,
            task_record=task_record or lineage_task_record,
        )

        created_at = _now_iso()
        provenance_entry = {
            "at": created_at,
            "message_id": message.id,
            "llm_call_id": meta.get("llm_call_id"),
            "model_action": meta.get("model_action", decision.action),
            "effective_action": decision.action,
            "model_external_action": meta.get(
                "model_external_action",
                decision.external_action,
            ),
            "effective_external_action": decision.external_action,
            "decision_override": meta.get("decision_override"),
            "trigger_type": creation_gate["trigger_type"],
            "record_action": "created",
        }
        agent_task = {
            "id": _new_id("agent_task"),
            "created_at": created_at,
            "message_id": message.id,
            "created_from_message_id": message.id,
            "created_from_llm_call_id": meta.get("llm_call_id"),
            "decision_action": decision.action,
            "model_action": meta.get("model_action", decision.action),
            "effective_action": decision.action,
            "model_external_action": meta.get(
                "model_external_action",
                decision.external_action,
            ),
            "effective_external_action": decision.external_action,
            "decision_override": meta.get("decision_override"),
            "decision_override_chain": meta.get("decision_override_chain") or [],
            "trigger_type": creation_gate["trigger_type"],
            "creation_gate": creation_gate,
            "provenance_history": [provenance_entry],
            "title": execution_title,
            "task_kind": execution_task_kind,
            "task_capability_profile_version": (
                TASK_KIND_CAPABILITY_PROFILE_VERSION
                if capability_requirements_for_task_kind(execution_task_kind)
                else None
            ),
            "objective": execution_objective,
            "deliverable": execution_deliverable,
            "target_agent": target_agent,
            "suggested_target_agent": suggested_target_agent,
            "requester": message.author,
            "deadline": execution_deadline,
            "description": decision.message_draft or (
                execution_description
            ),
            "scope": execution_scope,
            "inputs": execution_inputs,
            "execution_steps": execution_steps,
            "child_work_items": child_work_items,
            "user_execution_plan": execution_plan,
            "acceptance_criteria": execution_acceptance,
            "constraints": execution_constraints,
            "dependencies": execution_dependencies,
            "risks": execution_risks,
            "participants": execution_participants,
            # This is an execution contract, not a planner hint.  Every exact
            # catalog capability grounded by the source intent must survive
            # into decomposition and be covered by at least one graph node.
            "required_capabilities": execution_required_capabilities,
            "evidence_message_ids": sorted(existing_evidence),
            "evidence_context": _evidence_context(
                self.messages,
                sorted(existing_evidence),
            ),
            "confidence": decision.confidence,
            "decision_reason": decision.reason,
            "reason_codes": decision.reason_codes,
            "readiness_score": readiness["score"],
            "spec_readiness_score": readiness["score"],
            "suggestion_ready": bool(readiness["is_runnable"]),
            "dispatch_ready": bool(
                status == "ready_to_dispatch"
                and readiness["is_runnable"]
                and (target_agent or has_complete_user_plan)
            ),
            "planning_ready": bool(
                status == "ready_to_plan"
                and readiness["is_runnable"]
            ),
            "missing_fields": readiness["missing_fields"],
            "readiness_summary": readiness["summary"],
            "readiness_contract": readiness.get("readiness_contract"),
            "readiness_profile_version": readiness.get(
                "readiness_profile_version"
            ),
            "completion_contract": readiness.get(
                "completion_contract",
                execution_acceptance,
            ),
            "completion_contract_source": readiness.get(
                "completion_contract_source"
            ),
            "source_track_id": candidate_record.get("id") if candidate_record else None,
            "source_track_revision": candidate_record.get("revision") if candidate_record else None,
            "source_task_id": (
                lineage_task_record.get("id") if lineage_task_record else None
            ),
            "source_task_revision": (
                int(lineage_task_record.get("revision") or 0)
                if lineage_task_record
                else None
            ),
            # Explicitly clear Goal lineage when a broader candidate/formal
            # Task takes ownership of an existing Goal-planned envelope.
            "source_goal_id": None,
            "source_goal_revision": None,
            "work_intent_id": (
                str(candidate_record.get("work_intent_id") or "")
                if candidate_record
                else str((lineage_task_record or {}).get("work_intent_id") or "")
            ) or None,
            "source": meta.get("provider", "unknown"),
            "model": meta.get("model"),
            "merge_modes": [item["mode"] for item in merge_actions],
            "status": status,
            "revision": 1,
        }
        existing_agent_task = next(
            (
                item for item in reversed(self.agent_tasks)
                if (
                    (
                        candidate_record
                        and item.get("source_track_id") == candidate_record.get("id")
                    )
                    or (
                        task_record
                        and item.get("source_task_id") == task_record.get("id")
                    )
                )
                and item.get("status") in REFRESHABLE_AGENT_TASK_STATUSES
            ),
            None,
        )
        coalesced_goal_task = False
        if existing_agent_task is None and task_record is not None:
            related_track_ids = {
                str(candidate.get("id") or "")
                for candidate in self.candidates
                if str(
                    candidate.get("target_task_id")
                    or candidate.get("merged_task_id")
                    or ""
                ) == str(task_record.get("id") or "")
            }
            if related_track_ids:
                existing_agent_task = next(
                    (
                        item
                        for item in reversed(self.agent_tasks)
                        if str(item.get("source_track_id") or "")
                        in related_track_ids
                        and item.get("status")
                        in REFRESHABLE_AGENT_TASK_STATUSES
                        and _agent_task_work_identity_matches(item, agent_task)
                    ),
                    None,
                )
                coalesced_goal_task = existing_agent_task is not None
        if (
            existing_agent_task is None
            and (task_record is not None or candidate_record is not None)
        ):
            preferred_agent_task_id = str(
                meta.get("preferred_agent_task_id") or ""
            ).strip()
            if preferred_agent_task_id:
                existing_agent_task = next(
                    (
                        item
                        for item in reversed(self.agent_tasks)
                        if str(item.get("id") or "")
                        == preferred_agent_task_id
                        and item.get("source_goal_id")
                        and item.get("status")
                        in REFRESHABLE_AGENT_TASK_STATUSES
                        and (
                            _agent_task_work_identity_matches(item, agent_task)
                            or _goal_envelope_semantically_matches_formal_task(
                                item,
                                agent_task,
                            )
                        )
                    ),
                    None,
                )
                coalesced_goal_task = existing_agent_task is not None
        if existing_agent_task is None and task_record is not None:
            existing_agent_task = next(
                (
                    item
                    for item in reversed(self.agent_tasks)
                    if item.get("source_goal_id")
                    and item.get("status") in REFRESHABLE_AGENT_TASK_STATUSES
                    and (
                        _agent_task_work_identity_matches(item, agent_task)
                        or _goal_envelope_semantically_matches_formal_task(
                            item,
                            agent_task,
                        )
                    )
                ),
                None,
            )
            coalesced_goal_task = existing_agent_task is not None
        if existing_agent_task:
            preserved_id = existing_agent_task.get("id")
            preserved_created_at = existing_agent_task.get("created_at")
            preserved_revision = int(existing_agent_task.get("revision") or 1)
            absorbed_source_goal_id = str(
                existing_agent_task.get("source_goal_id") or ""
            ).strip()
            preserved_creation_fields = {
                key: existing_agent_task.get(key)
                for key in (
                    "created_from_message_id",
                    "created_from_llm_call_id",
                    "model_action",
                    "model_external_action",
                    "trigger_type",
                    "creation_gate",
                )
            }
            if coalesced_goal_task:
                # The envelope keeps its stable ID, but its current semantics
                # and authorization now come from the encompassing Task.  Keep
                # the original creation lineage separately instead of letting
                # the old Goal refresh/cancel the broader task later.
                preserved_creation_fields = {
                    key: value
                    for key, value in preserved_creation_fields.items()
                    if key in {
                        "created_from_message_id",
                        "created_from_llm_call_id",
                    }
                }
            provenance_history = list(
                existing_agent_task.get("provenance_history") or []
            )
            existing_latest_position = _latest_evidence_position(
                self.messages,
                existing_agent_task.get("evidence_message_ids") or [],
            )
            incoming_latest_position = _latest_evidence_position(
                self.messages,
                agent_task.get("evidence_message_ids") or [],
            )
            if (
                existing_latest_position >= 0
                and incoming_latest_position >= 0
                and incoming_latest_position < existing_latest_position
            ):
                # Reconciliation can discover an older formal Task snapshot
                # immediately after a Candidate-backed AgentTask was refreshed
                # by a later message.  A canonical identity is not permission
                # to move execution semantics backwards in time.
                provenance_history.append({
                    **provenance_entry,
                    "record_action": "stale_snapshot_ignored",
                    "incoming_source_task_id": agent_task.get("source_task_id"),
                    "incoming_source_task_revision": agent_task.get(
                        "source_task_revision"
                    ),
                    "existing_latest_message_position": existing_latest_position,
                    "incoming_latest_message_position": incoming_latest_position,
                })
                existing_agent_task["provenance_history"] = provenance_history[-20:]
                existing_agent_task["stale_snapshot_ignored_at"] = _now_iso()
                existing_agent_task["stale_snapshot_source_task_id"] = (
                    agent_task.get("source_task_id")
                )
                meta["agent_task_id"] = preserved_id
                meta["agent_task_record_action"] = "stale_snapshot_ignored"
                return existing_agent_task
            provenance_entry["record_action"] = (
                "coalesced_committed_task"
                if coalesced_goal_task
                else "refreshed"
            )
            provenance_history.append(provenance_entry)
            if coalesced_goal_task and existing_agent_task.get("planning"):
                existing_agent_task["superseded_planning"] = copy.deepcopy(
                    existing_agent_task["planning"]
                )
            authoritative_capability_reframe = bool(
                effective_event is not None
                and "authorized_decision" in set(effective_event.reason_codes)
                and "scope" in set(effective_event.affected_fields)
            )
            if not authoritative_capability_reframe:
                agent_task["required_capabilities"] = _unique([
                    *(existing_agent_task.get("required_capabilities") or []),
                    *(agent_task.get("required_capabilities") or []),
                ])
            existing_agent_task.update(agent_task)
            if coalesced_goal_task:
                existing_agent_task.pop("planning", None)
                existing_agent_task.pop("planning_error", None)
            existing_agent_task["id"] = preserved_id
            existing_agent_task["created_at"] = preserved_created_at
            existing_agent_task["revision"] = preserved_revision + 1
            for key, value in preserved_creation_fields.items():
                existing_agent_task[key] = value
            existing_agent_task["provenance_history"] = provenance_history[-20:]
            existing_agent_task["updated_at"] = _now_iso()
            existing_agent_task["refresh_message_id"] = message.id
            existing_agent_task["refresh_count"] = int(existing_agent_task.get("refresh_count") or 0) + 1
            if coalesced_goal_task:
                existing_agent_task["identity_coalesced"] = True
                existing_agent_task["identity_coalesced_at_message_id"] = (
                    message.id
                )
                if absorbed_source_goal_id:
                    existing_agent_task["absorbed_source_goal_ids"] = _unique([
                        *existing_agent_task.get("absorbed_source_goal_ids", []),
                        absorbed_source_goal_id,
                    ])
                existing_agent_task["reason_codes"] = _unique([
                    *existing_agent_task.get("reason_codes", []),
                    "coalesced_goal_and_committed_task",
                ])
            meta["agent_task_id"] = preserved_id
            meta["agent_task_record_action"] = (
                "coalesced"
                if coalesced_goal_task
                else "refreshed"
            )
            if natural_planning_ack:
                decision.message_draft = (
                    f"已更新“{effective_event.task_title}”任务要求，执行图将按最新版本"
                    "重新规划并继续同步规划、派发结果。"
                )
                intent_result.should_gm_agent_speak = True
            return existing_agent_task
        self.agent_tasks.append(agent_task)
        if len(self.agent_tasks) > MAX_AGENT_TASKS:
            del self.agent_tasks[: len(self.agent_tasks) - MAX_AGENT_TASKS]
        meta["agent_task_id"] = agent_task["id"]
        meta["agent_task_record_action"] = "created"
        return agent_task

    def _apply_intervention_dispatch_state(
        self,
        message: ChatMessage,
        intent_result: IntentResult,
        merge_actions: list[dict[str, Any]],
        meta: dict[str, Any],
    ) -> None:
        """Keep task persistence separate from Agent dispatch authorization."""
        policy = meta.get("intervention_policy") or {}
        verdict = str(policy.get("verdict") or "")
        suppressed_action = str(policy.get("suppressedAction") or "")
        agent_action = intent_result.gm_agent_decision.action in {
            "create_agent_task",
            "suggest_agent_task",
        }
        should_defer = bool(
            verdict == "suppress"
            and suppressed_action in {"create_agent_task", "suggest_agent_task"}
        )
        should_release = bool(verdict == "allow" and agent_action)
        if not should_defer and not should_release:
            return

        task_ids = _unique([
            *[
                str(action.get("task_id") or action.get("target_task_id") or "")
                for action in merge_actions
                if isinstance(action, dict)
            ],
            *[
                str(event.link_id or "")
                for event in intent_result.task_events
                if event.link_type == "task" and event.link_id
            ],
        ])
        changed: list[str] = []
        for task_id in task_ids:
            task = self.tasks.get(task_id)
            if not isinstance(task, dict):
                continue
            if should_defer:
                task["agent_dispatch_deferred"] = True
                task["agent_dispatch_deferred_message_id"] = message.id
                task["agent_dispatch_deferred_reason"] = str(
                    policy.get("reason") or "no_response_obligation"
                )
            else:
                task["agent_dispatch_deferred"] = False
                task["agent_dispatch_deferred_message_id"] = None
                task["agent_dispatch_deferred_reason"] = None
            changed.append(task_id)
        if changed:
            meta["agent_dispatch_state"] = {
                "state": "deferred" if should_defer else "authorized",
                "task_ids": changed,
                "message_id": message.id,
            }

    def _agent_task_invariant_task(
        self,
        intent_result: IntentResult,
        merge_actions: list[dict[str, Any]],
        *,
        preferred_event_index: int | None = None,
    ) -> dict[str, Any] | None:
        decision = intent_result.gm_agent_decision
        if decision.action not in {"silence", "hold", "update_task"}:
            return None
        if "agent_execution_deferred" in decision.reason_codes:
            return None
        preferred_task_id = None
        if (
            preferred_event_index is not None
            and preferred_event_index < len(merge_actions)
        ):
            preferred_task_id = merge_actions[preferred_event_index].get("task_id")
        relevant_task_ids = _unique([
            *([str(preferred_task_id)] if preferred_task_id else []),
            *[
                str(action.get("task_id"))
                for action in reversed(merge_actions)
                if action.get("task_id")
            ],
            *[
                str(event.link_id)
                for event in reversed(intent_result.task_events)
                if event.link_type == "task" and event.link_id
            ],
        ])
        for task_id in relevant_task_ids:
            task = self.tasks.get(task_id)
            if not task or not self._task_qualifies_for_agent_envelope(task):
                continue
            # A material update of a task that already has an active envelope
            # must refresh that envelope instead of creating one for an unrelated
            # sibling event from the same message.
            existing = next((
                item
                for item in reversed(self.agent_tasks)
                if item.get("source_task_id") == task_id
                and item.get("status") in REFRESHABLE_AGENT_TASK_STATUSES
            ), None)
            if existing is not None and task_id != preferred_task_id:
                continue
            return task
        return None

    def _task_qualifies_for_agent_envelope(self, task: dict[str, Any]) -> bool:
        if str(task.get("work_relation") or "same_work") == "child_work":
            # Child work is planned through its parent's execution envelope;
            # creating a second top-level AgentTask duplicates authority and
            # loses the dependency between the two work items.
            return False
        owner = str(task.get("owner") or "").strip()
        execution_plan_agents = _execution_plan_assignees(task)
        ready_for_system_planning = (
            _has_system_plannable_execution_plan(task)
            or _has_explicit_system_planning_request(task)
        )
        if (
            not owner and not execution_plan_agents and not ready_for_system_planning
            or task.get("status") != "active"
            or not task.get("dispatch_ready")
            or task.get("has_unresolved_conflicts")
            or task.get("agent_dispatch_deferred")
        ):
            return False
        known_agents = actor_references(self.group_members, "agent")
        known_humans = actor_references(self.group_members, "human")
        # Explicit membership is a closed-world execution boundary. A formal
        # task involving only people may be tracked and coordinated, but no
        # invariant repair may manufacture an Agent execution envelope.
        if self.group_members and not has_configured_agent(self.group_members):
            return False
        all_plan_assignees = _execution_plan_all_assignees(task)
        if (
            all_plan_assignees
            and known_humans
            and set(all_plan_assignees).issubset(known_humans)
        ):
            return False
        if (
            ready_for_system_planning
            and owner
            and known_agents
            and owner not in known_agents
            and owner not in known_humans
        ):
            return False
        # A human may remain accountable for the business task while the GM
        # planner assigns executable graph nodes to Agents. Only interpret the
        # top-level owner as an Agent target when it is a known Agent, or when no
        # system-planning authorization exists.
        requested_agents = set(execution_plan_agents)
        if owner and (owner in known_agents or not ready_for_system_planning):
            requested_agents.add(owner)
        if known_agents and not requested_agents.issubset(known_agents):
            return False
        if not known_agents and any(
            not reference.endswith("Agent") for reference in requested_agents
        ):
            return False
        return any(
            "authorized_decision" in set(item.get("reason_codes") or [])
            and (
                "explicit_owner" in set(item.get("reason_codes") or [])
                or (
                    ready_for_system_planning
                    and bool({
                        "explicit_execution_plan",
                        "system_planning_requested",
                    }.intersection(item.get("reason_codes") or []))
                )
            )
            for item in task.get("history", [])
            if isinstance(item, dict)
        )

    def _child_work_items_for_parent(
        self,
        *,
        candidate_record: dict[str, Any] | None,
        task_record: dict[str, Any] | None,
    ) -> list[dict[str, Any]]:
        """Return typed child work for one parent execution envelope."""

        parent_candidate_ids = {
            str(candidate_record.get("id") or "")
            if isinstance(candidate_record, dict)
            else ""
        }
        parent_task_ids = {
            str(task_record.get("id") or "")
            if isinstance(task_record, dict)
            else ""
        }
        if task_record is not None:
            task_id = str(task_record.get("id") or "")
            parent_candidate_ids.update(
                str(candidate.get("id") or "")
                for candidate in self.candidates
                if str(
                    candidate.get("target_task_id")
                    or candidate.get("merged_task_id")
                    or ""
                ) == task_id
            )
        parent_candidate_ids.discard("")
        parent_task_ids.discard("")
        result: list[dict[str, Any]] = []
        for candidate in self.candidates:
            if str(candidate.get("work_relation") or "") != "child_work":
                continue
            if str(candidate.get("status") or "") in {
                "ignored", "cancelled", "canceled", "rejected",
            }:
                continue
            parent_type = str(candidate.get("parent_link_type") or "")
            parent_id = str(candidate.get("parent_link_id") or "")
            if not (
                parent_type == "candidate" and parent_id in parent_candidate_ids
                or parent_type == "task" and parent_id in parent_task_ids
            ):
                continue
            event = candidate.get("event")
            if not isinstance(event, dict):
                continue
            description = _event_record_description(event)
            result.append({
                "id": candidate.get("id"),
                "parent_link_type": parent_type,
                "parent_link_id": parent_id,
                "title": description.get("title"),
                "objective": description.get("objective"),
                "deliverable": description.get("deliverable"),
                "owner": description.get("owner"),
                "deadline": description.get("deadline"),
                "execution_steps": list(description.get("execution_steps") or []),
                "acceptance_criteria": list(
                    description.get("acceptance_criteria") or []
                ),
                "constraints": list(description.get("constraints") or []),
                "dependencies": list(description.get("dependencies") or []),
                "risks": list(description.get("risks") or []),
                "evidence_message_ids": list(
                    event.get("evidence_message_ids") or []
                ),
            })
        return result

    def _reconcile_agent_task_invariants(self) -> list[str]:
        """Ensure every runnable authorized Task has exactly one execution envelope."""
        created_agent_task_ids: list[str] = []
        candidate_task_ids = {
            str(candidate.get("id") or ""): str(
                candidate.get("target_task_id")
                or candidate.get("merged_task_id")
                or ""
            )
            for candidate in self.candidates
            if candidate.get("id")
        }
        now = _now_iso()
        for task in self.tasks.values():
            task_id = str(task.get("id") or "")
            if not task_id:
                continue
            related = [
                item
                for item in self.agent_tasks
                if item.get("status") in REFRESHABLE_AGENT_TASK_STATUSES
                and (
                    str(item.get("source_task_id") or "") == task_id
                    or candidate_task_ids.get(
                        str(item.get("source_track_id") or "")
                    ) == task_id
                )
            ]
            # A Candidate may be reopened to carry an authorized refinement
            # after its formal Task was created. Its execution envelope remains
            # an envelope of that Task, even when the current merge action is
            # candidate-backed. Rebind lineage independently of duplicate
            # coalescing so a single healthy envelope never keeps a null source.
            for item in related:
                if (
                    candidate_task_ids.get(
                        str(item.get("source_track_id") or "")
                    ) == task_id
                    and str(item.get("source_task_id") or "") != task_id
                ):
                    item["source_task_id"] = task_id
                    item["source_task_revision"] = int(task.get("revision") or 0)
                    item["source_goal_id"] = None
                    item["source_goal_revision"] = None
                    item["lineage_rebound_at"] = now
                    item["reason_codes"] = _unique([
                        *item.get("reason_codes", []),
                        "rebound_candidate_envelope_to_formal_task",
                    ])
            if len(related) < 2:
                continue
            canonical = min(
                related,
                key=lambda item: (
                    str(item.get("created_at") or ""),
                    str(item.get("id") or ""),
                ),
            )
            duplicates = [
                item
                for item in related
                if item is not canonical
                and _agent_task_work_identity_matches(canonical, item)
            ]
            if not duplicates:
                continue
            canonical["source_task_id"] = task_id
            canonical["identity_coalesced"] = True
            canonical["identity_coalesced_at_restore"] = now
            canonical["reason_codes"] = _unique([
                *canonical.get("reason_codes", []),
                "coalesced_restored_task_envelope",
            ])
            for duplicate in duplicates:
                duplicate.update({
                    "status": "superseded",
                    "planning_ready": False,
                    "dispatch_ready": False,
                    "suggestion_ready": False,
                    "updated_at": now,
                    "superseded_by_agent_task_id": canonical.get("id"),
                    "superseded_reason": "duplicate_restored_task_envelope",
                })
                duplicate["provenance_history"] = [
                    *(duplicate.get("provenance_history") or []),
                    {
                        "at": now,
                        "record_action": "superseded_duplicate_restore",
                        "actor": "state-reconciliation",
                        "superseded_by_agent_task_id": canonical.get("id"),
                    },
                ][-20:]
        for task in self.tasks.values():
            task_id = str(task.get("id") or "")
            latest_history = next(
                (
                    item
                    for item in reversed(task.get("history", []))
                    if isinstance(item, dict)
                ),
                {},
            )
            existing_envelope = next((
                item
                for item in reversed(self.agent_tasks)
                if str(item.get("source_task_id") or "") == task_id
                and item.get("status") in REFRESHABLE_AGENT_TASK_STATUSES
            ), None)
            if (
                not task_id
                or self._task_has_canonical_goal_execution(task)
                or not self._task_qualifies_for_agent_envelope(task)
            ):
                continue
            if existing_envelope is not None:
                latest_reason_codes = set(
                    latest_history.get("reason_codes") or []
                )
                latest_message_id = str(
                    latest_history.get("message_id") or ""
                )
                envelope_anchor_ids = {
                    str(existing_envelope.get(key) or "")
                    for key in (
                        "message_id",
                        "created_from_message_id",
                        "refresh_message_id",
                    )
                }
                if (
                    existing_envelope.get("status")
                    != "pending_human_confirmation"
                    or not _has_system_plannable_execution_plan(task)
                    or not latest_message_id
                    or latest_message_id in envelope_anchor_ids
                    or not {
                        "explicit_execution_plan",
                        "system_planning_requested",
                    }.intersection(latest_reason_codes)
                ):
                    continue
            elif self._task_is_covered_by_active_envelope(task):
                continue
            # Restored snapshots created before the readiness projection was
            # made explicit may carry the durable authorization bit
            # ``dispatch_ready`` without its derived ``is_runnable`` and
            # ``suggestion_ready`` fields.  Recompute those fields from the
            # typed task record before applying the fail-closed AgentTask gate;
            # never infer them from prose and never override a conflict block.
            readiness = _score_task_readiness(task, self.group_members)
            task["readiness_score"] = readiness["score"]
            task["spec_readiness_score"] = readiness["score"]
            task["missing_fields"] = list(readiness["missing_fields"])
            task["readiness_summary"] = readiness["summary"]
            task["is_runnable"] = bool(readiness["is_runnable"])
            task["suggestion_ready"] = bool(readiness["is_runnable"])
            task["dispatch_ready"] = bool(
                task.get("dispatch_ready")
                and readiness["is_runnable"]
                and not task.get("has_unresolved_conflicts")
            )
            message = ChatMessage(
                id=str(latest_history.get("message_id") or f"reconcile:{task_id}"),
                groupId=str(
                    (self.messages[-1].get("groupId") if self.messages else None)
                    or "restored"
                ),
                author=str(latest_history.get("authority_actor") or "GM Agent"),
                text=f"Restore executable Agent task for {task.get('title') or task_id}",
                timestamp=str(latest_history.get("at") or _now_iso()),
            )
            event = self._task_record_event(task, None)
            ready_for_system_planning = bool(
                _has_system_plannable_execution_plan(task)
                or _has_explicit_system_planning_request(task)
            )
            intent = IntentResult(
                is_task_related=True,
                message_role_in_task=(
                    "add_constraint"
                    if ready_for_system_planning
                    else "assign_owner"
                ),
                task_events=[event],
                should_gm_agent_speak=False,
                gm_agent_decision=GmAgentDecision(
                    action="create_agent_task",
                    target_scope="agent_only",
                    reason=(
                        "restored runnable task is authorized for system planning"
                        if ready_for_system_planning
                        else "restored runnable task already has an authorized Agent owner"
                    ),
                    reason_codes=[
                        (
                            "system_planning_requested"
                            if _has_explicit_system_planning_request(task)
                            else "explicit_execution_plan"
                            if ready_for_system_planning
                            else "explicit_owner"
                        ),
                        "authorized_decision",
                        "agent_handoff_requested", "agent_task_runnable",
                    ],
                    confidence=max(float(task.get("confidence") or 0), 0.9),
                ),
            )
            reconciled = self._record_agent_task_if_ready(
                message,
                intent,
                {
                    "provider": "gm_policy",
                    "model": "state-reconciliation",
                    "decision_override": "restored_agent_task_envelope_reconciled",
                },
                [{"mode": "committed", "task_id": task_id, "task_created": False}],
            )
            if reconciled is not None and reconciled.get("id"):
                created_agent_task_ids.append(str(reconciled["id"]))
        return _unique(created_agent_task_ids)

    def _task_is_covered_by_active_envelope(self, task: dict[str, Any]) -> bool:
        """Avoid a second envelope for a child deliverable inside one bundle."""
        task_creation_ids = {
            str(item.get("message_id") or "")
            for item in task.get("history") or []
            if isinstance(item, dict)
            and str(item.get("event_type") or "") == "create"
            and item.get("message_id")
        }
        if not task_creation_ids:
            return False
        child_text = " ".join([
            str(task.get("title") or ""),
            str(task.get("objective") or ""),
            str(task.get("deliverable") or ""),
            *[str(item) for item in task.get("scope") or []],
        ])
        child_domains = classify_work_domains(child_text, profile="bundle")
        if not child_domains:
            return False
        for envelope in self.agent_tasks:
            if envelope.get("status") not in REFRESHABLE_AGENT_TASK_STATUSES:
                continue
            parent_task_id = str(envelope.get("source_task_id") or "")
            parent = self.tasks.get(parent_task_id)
            if not isinstance(parent, dict) or parent is task:
                continue
            parent_creation_ids = {
                str(item.get("message_id") or "")
                for item in parent.get("history") or []
                if isinstance(item, dict)
                and str(item.get("event_type") or "") == "create"
                and item.get("message_id")
            }
            if task_creation_ids.isdisjoint(parent_creation_ids):
                continue
            parent_text = " ".join([
                str(parent.get("title") or ""),
                str(parent.get("objective") or ""),
                str(parent.get("deliverable") or ""),
                *[str(item) for item in parent.get("scope") or []],
                *[str(item) for item in parent.get("acceptance_criteria") or []],
            ])
            parent_domains = classify_work_domains(parent_text, profile="bundle")
            if (
                looks_like_composite_bundle(parent_text, domains=parent_domains)
                and child_domains.issubset(parent_domains)
            ):
                return True
        return False

    def _task_has_canonical_goal_execution(
        self,
        task: dict[str, Any],
    ) -> bool:
        inactive_execution_statuses = {
            "cancelled",
            "failed",
            "superseded",
            "suppressed",
            "not_authorized",
            "rejected",
            "projected_to_agent_task",
        }
        projection = (
            task.get("execution_projection")
            if isinstance(task.get("execution_projection"), dict)
            else {}
        )
        if projection.get("path") == "goal" and projection.get("command_id"):
            projection_status = str(
                projection.get("status")
                or projection.get("execution_status")
                or ""
            )
            if projection_status in inactive_execution_statuses:
                task.pop("execution_projection", None)
            else:
                matching_goal = next(
                    (
                        goal
                        for goal in self.goal_tracks
                        if isinstance(goal, dict)
                        and str(goal.get("id") or "")
                        == str(projection.get("goal_id") or "")
                    ),
                    None,
                )
                matching_binding = (
                    matching_goal.get("execution_binding")
                    if isinstance(matching_goal, dict)
                    and isinstance(matching_goal.get("execution_binding"), dict)
                    else {}
                )
                binding_status = str(matching_binding.get("status") or "")
                if binding_status in inactive_execution_statuses:
                    task.pop("execution_projection", None)
                else:
                    return True

        task_view = {
            **task,
            "evidence_message_ids": list(task.get("evidence_message_ids") or []),
        }
        for goal in self.goal_tracks:
            if not isinstance(goal, dict):
                continue
            binding = (
                goal.get("execution_binding")
                if isinstance(goal.get("execution_binding"), dict)
                else {}
            )
            if not binding.get("command_id"):
                continue
            if str(binding.get("status") or "") in inactive_execution_statuses:
                continue
            task_id = str(task.get("id") or "").strip()
            explicitly_linked = any(
                isinstance(ref, dict)
                and str(ref.get("type") or "") == "task"
                and str(ref.get("id") or "") == task_id
                for ref in goal.get("task_refs") or []
            )
            if not explicitly_linked:
                # Legacy snapshots may predate ``execution_projection``.  In
                # that case infer ownership only when the Goal execution and
                # formal Task were both created from the same anchor message.
                # Shared conversation evidence alone is insufficient: a broad
                # bundle naturally cites many sibling tasks and previously
                # caused an unrelated single-Agent Goal to suppress its DAG.
                goal_anchor = str(
                    goal.get("anchor_message_id")
                    or next(iter(goal.get("evidence_message_ids") or []), "")
                ).strip()
                task_creation_messages = {
                    str(item.get("message_id") or "").strip()
                    for item in task.get("history") or []
                    if isinstance(item, dict)
                    and str(item.get("event_type") or "") == "create"
                    and str(item.get("message_id") or "").strip()
                }
                if not task_creation_messages:
                    first_history = next(
                        (
                            item
                            for item in task.get("history") or []
                            if isinstance(item, dict) and item.get("message_id")
                        ),
                        None,
                    )
                    if first_history is not None:
                        task_creation_messages.add(
                            str(first_history.get("message_id") or "").strip()
                        )
                if not goal_anchor or goal_anchor not in task_creation_messages:
                    continue
            goal_view = {
                "title": goal.get("goal"),
                "objective": goal.get("goal"),
                "deliverable": "",
                "evidence_message_ids": list(
                    goal.get("evidence_message_ids") or []
                ),
            }
            if _agent_task_work_identity_matches(task_view, goal_view):
                task["execution_projection"] = {
                    "path": "goal",
                    "goal_id": goal.get("id"),
                    "command_id": binding.get("command_id"),
                    "execution_status": binding.get("status"),
                    "reconciled_at_restore": not explicitly_linked,
                    "ownership_evidence": (
                        "explicit_task_ref"
                        if explicitly_linked
                        else "shared_creation_anchor"
                    ),
                }
                return True
        return False

    def _normalize_restored_guided_plans(self) -> None:
        records = [*self.tasks.values(), *self.agent_tasks]
        for record in records:
            plan = record.get("user_execution_plan")
            if (
                not isinstance(plan, dict)
                or plan.get("mode") != "user_guided"
                or not isinstance(plan.get("subtasks"), list)
            ):
                continue
            has_hard_assignment = False
            for subtask in plan["subtasks"]:
                if not isinstance(subtask, dict):
                    continue
                assigned_agent = str(
                    subtask.get("assigned_agent") or ""
                ).strip()
                if "assignment_source" not in subtask:
                    subtask["assignment_source"] = (
                        "inferred_model" if assigned_agent else "unassigned"
                    )
                if "assignment_policy" not in subtask:
                    subtask["assignment_policy"] = (
                        "preferred" if assigned_agent else "auto"
                    )
                if "assignment_evidence_message_ids" not in subtask:
                    subtask["assignment_evidence_message_ids"] = []
                has_hard_assignment = has_hard_assignment or bool(
                    assigned_agent
                    and subtask.get("assignment_source") == "explicit_user"
                    and subtask.get("assignment_policy") == "hard"
                )

            if record in self.agent_tasks:
                status = str(record.get("status") or "")
                if status not in {
                    "pending_human_confirmation",
                    "ready_to_plan",
                    "ready_to_dispatch",
                }:
                    # Restore-time schema normalization must never resurrect a
                    # cancelled/superseded task or rewind an already planned,
                    # dispatched, or running revision.
                    continue
                authorized_for_execution = bool(
                    str(record.get("effective_action") or "")
                    == "create_agent_task"
                    or str(record.get("decision_action") or "")
                    == "create_agent_task"
                    or record.get("planning_authorized_by_candidate_confirmation")
                    or (
                        "authorized_decision"
                        in set(record.get("reason_codes") or [])
                        and "requires_human_confirmation"
                        not in set(record.get("reason_codes") or [])
                    )
                )
                if not authorized_for_execution:
                    # A guided plan may exist on an Agent suggestion, but the
                    # plan shape itself is not dispatch authorization.
                    record["planning_ready"] = False
                    record["dispatch_ready"] = False
                    continue
                record["status"] = "ready_to_plan"
                record["planning_ready"] = bool(
                    record.get("suggestion_ready")
                    or record.get("readiness_score", 0) >= 75
                )
                record["dispatch_ready"] = False
                record["decision_reason"] = (
                    "任务已获授权，等待系统按用户拓扑匹配 Agent 并生成执行图。"
                )
                description = str(record.get("description") or "")
                description = description.replace(
                    "已形成可执行任务，按用户指定的执行计划派发给各 Agent：",
                    "已形成可规划任务，将保留用户拓扑并根据群内 Agent 能力生成执行图：",
                ).replace(
                    "- 执行者：GeneralTaskAgent",
                    "- 执行者：由执行图逐节点分配",
                )
                record["description"] = description
                if not has_hard_assignment:
                    record["reason_codes"] = _unique([
                        *[
                            item
                            for item in record.get("reason_codes", [])
                            if item != "explicit_owner"
                        ],
                        "explicit_execution_plan",
                    ])
                continue

            if not has_hard_assignment:
                for history_item in record.get("history", []):
                    if not isinstance(history_item, dict):
                        continue
                    history_item["reason_codes"] = _unique([
                        *[
                            item
                            for item in history_item.get("reason_codes", [])
                            if item != "explicit_owner"
                        ],
                        "explicit_execution_plan",
                    ])

    def _refresh_agent_tasks_for_candidate(
        self,
        candidate: dict[str, Any],
        message: ChatMessage,
        *,
        authorize_planning: bool = False,
    ) -> None:
        """Keep unconfirmed Agent suggestions aligned with their source track revision."""
        source_id = candidate.get("id")
        if not source_id:
            return
        current_revision = int(candidate.get("revision") or 1)
        if candidate.get("status") == "pending":
            # An authorized execution envelope is an immutable snapshot.  If
            # its source Candidate is reopened and revised, continuing to plan
            # or dispatch that old snapshot is unsafe.  Close it and defer the
            # linked formal Task until the pending revision is confirmed; a
            # later confirmed merge will create/refresh a new envelope from
            # the current revision.  This is a lifecycle invariant, not a
            # semantic repair of model output.
            stale_authorized = [
                item for item in self.agent_tasks
                if item.get("source_track_id") == source_id
                and item.get("status") in REFRESHABLE_AGENT_TASK_STATUSES
                and str(item.get("effective_action") or "")
                == "create_agent_task"
                and item.get("status") != "pending_human_confirmation"
                and int(item.get("source_track_revision") or 0)
                != current_revision
            ]
            for item in stale_authorized:
                item.update({
                    "status": "superseded",
                    "suggestion_ready": False,
                    "planning_ready": False,
                    "dispatch_ready": False,
                    "updated_at": _now_iso(),
                    "refresh_message_id": message.id,
                    "superseded_reason": "source_track_revision_changed",
                    "superseded_source_track_revision": current_revision,
                })
                source_task_id = str(item.get("source_task_id") or "")
                task = self.tasks.get(source_task_id) if source_task_id else None
                if isinstance(task, dict):
                    task["agent_dispatch_deferred"] = True
                    task["agent_dispatch_deferred_message_id"] = message.id
                    task["agent_dispatch_deferred_reason"] = (
                        "pending_source_track_revision"
                    )
        related = [
            item for item in self.agent_tasks
            if item.get("source_track_id") == source_id
            and item.get("status") in REFRESHABLE_AGENT_TASK_STATUSES
            and (
                item.get("status") == "pending_human_confirmation"
                or str(item.get("effective_action") or "")
                != "create_agent_task"
            )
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
                reason_codes = list(item.get("reason_codes") or [])
                updated_at = _now_iso()
                has_explicit_owner = {
                    "explicit_owner",
                    "authorized_decision",
                }.issubset(set(reason_codes))
                capability_target = resolve_agent_for_capabilities(
                    self.group_members,
                    candidate.get("required_capabilities") or [],
                )
                target_agent = (
                    resolve_agent_reference(
                        self.group_members,
                        promoted_task.get("owner"),
                    )
                    if isinstance(promoted_task, dict)
                    else None
                ) or item.get("target_agent")
                item_authorize_planning = bool(
                    authorize_planning
                    or (
                        item.get("effective_action") == "create_agent_task"
                        and item.get("status") != "pending_human_confirmation"
                    )
                )
                if not has_explicit_owner:
                    suggested = (
                        capability_target
                        or item.get("suggested_target_agent")
                        or target_agent
                    )
                    if suggested:
                        item["suggested_target_agent"] = suggested
                    if item_authorize_planning:
                        target_agent = None
                    reason_codes = [
                        code for code in reason_codes if code != "explicit_owner"
                    ]
                status = (
                    "ready_to_plan"
                    if item_authorize_planning
                    else "pending_human_confirmation"
                )
                if item_authorize_planning:
                    reason_codes = _unique([
                        *reason_codes,
                        "authorized_decision",
                        "system_planning_requested",
                        "manual_candidate_confirmation",
                        "agent_task_runnable",
                    ])
                item.update({
                    "source_task_id": promoted_task_id,
                    "source_track_revision": int(candidate.get("revision") or 1),
                    "suggestion_ready": bool(promoted_task.get("is_runnable")),
                    "dispatch_ready": False,
                    "planning_ready": bool(item_authorize_planning),
                    "effective_action": (
                        "create_agent_task"
                        if item_authorize_planning
                        else item.get("effective_action")
                    ),
                    "decision_action": (
                        "create_agent_task"
                        if item_authorize_planning
                        else item.get("decision_action")
                    ),
                    "target_agent": target_agent,
                    "reason_codes": reason_codes,
                    "status": status,
                    "updated_at": updated_at,
                    "refresh_message_id": message.id,
                    "refresh_count": int(item.get("refresh_count") or 0) + 1,
                    "rebound_after_task_formation": True,
                    "planning_authorized_by_candidate_confirmation": bool(
                        item_authorize_planning
                    ),
                    "planning_authorized_by": (
                        message.author if item_authorize_planning else None
                    ),
                    "planning_authorized_at": (
                        updated_at if item_authorize_planning else None
                    ),
                    "planning_trigger_type": (
                        "manual_candidate_confirmation"
                        if item_authorize_planning
                        else None
                    ),
                })
                if item_authorize_planning:
                    item["provenance_history"] = [
                        *(item.get("provenance_history") or []),
                        {
                            "at": updated_at,
                            "message_id": message.id,
                            "llm_call_id": None,
                            "model_action": None,
                            "effective_action": "create_agent_task",
                            "decision_override": None,
                            "trigger_type": "manual_candidate_confirmation",
                            "record_action": "planning_authorized",
                            "actor": message.author,
                        },
                    ][-20:]
                if item_authorize_planning and not has_explicit_owner:
                    self._clear_unsupported_agent_owner(
                        item,
                        actor=message.author,
                        reason_code="manual_candidate_confirmation",
                    )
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
            capability_target = resolve_agent_for_capabilities(
                self.group_members,
                candidate.get("required_capabilities") or [],
            )
            target_agent = (
                capability_target
                or
                resolve_agent_reference(self.group_members, event.owner)
                or item.get("target_agent")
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
                "user_execution_plan": (
                    event.task_description.user_execution_plan.model_dump()
                    if event.task_description.user_execution_plan
                    else None
                ),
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
                "planning_ready": False,
                "missing_fields": candidate.get("missing_fields", []),
                "readiness_summary": candidate.get("readiness_summary", ""),
                "source_track_revision": revision,
                "status": "pending_human_confirmation",
            })

    def _supersede_agent_suggestions_for_confirmed_candidate(
        self,
        candidate: dict[str, Any],
        message: ChatMessage,
    ) -> None:
        """Close suggestions that were not authorized by task confirmation.

        The task remains committed and fully auditable.  Only the speculative
        Agent execution branch is closed, preventing a stale confirmation card
        or a later invariant pass from turning a human-owned task into an Agent
        task.
        """
        source_id = str(candidate.get("id") or "")
        if not source_id:
            return
        for item in self.agent_tasks:
            if (
                str(item.get("source_track_id") or "") != source_id
                or item.get("status") not in REFRESHABLE_AGENT_TASK_STATUSES
            ):
                continue
            item.update({
                "status": "superseded",
                "suggestion_ready": False,
                "planning_ready": False,
                "dispatch_ready": False,
                "updated_at": _now_iso(),
                "refresh_message_id": message.id,
                "superseded_reason": (
                    "candidate_confirmation_did_not_authorize_agent_planning"
                ),
            })

    def _effective_agent_task_event(
        self,
        primary_event: TaskEvent | None,
        merge_actions: list[dict[str, Any]],
        *,
        event_index: int | None = None,
    ) -> TaskEvent | None:
        selected_action = (
            merge_actions[event_index]
            if event_index is not None and event_index < len(merge_actions)
            else {}
        )
        task_id = selected_action.get("task_id")
        if task_id and task_id in self.tasks:
            return self._task_record_event(self.tasks[task_id], primary_event)
        candidate_id = selected_action.get("candidate_id")
        if candidate_id:
            candidate = next(
                (item for item in self.candidates if item.get("id") == candidate_id),
                None,
            )
            if candidate and isinstance(candidate.get("event"), dict):
                return TaskEvent.model_validate(candidate["event"])
        return primary_event

    @staticmethod
    def _task_record_event(
        task: dict[str, Any],
        primary_event: TaskEvent | None,
    ) -> TaskEvent:
        evidence = _unique([
            *task.get("evidence_message_ids", []),
            *(primary_event.evidence_message_ids if primary_event else []),
        ])
        return TaskEvent.model_validate({
            "event_type": primary_event.event_type if primary_event else "update",
            "operation": "commit_update",
            "affected_fields": [
                "title", "objective", "deliverable", "owner", "participants", "deadline",
                "priority", "scope", "inputs", "execution_steps", "acceptance_criteria",
                "constraints", "dependency", "risk",
            ],
            "link_type": "task",
            "link_id": task.get("id"),
            "formation_signal": "none",
            "task_description": {
                "title": task.get("title") or "未命名任务",
                "objective": task.get("objective"),
                "deliverable": task.get("deliverable"),
                "owner": task.get("owner"),
                "participants": task.get("participants", []),
                "deadline": task.get("deadline"),
                "priority": task.get("priority", "normal"),
                "scope": task.get("scope", []),
                "inputs": task.get("inputs", []),
                "execution_steps": task.get("execution_steps", []),
                "user_execution_plan": task.get("user_execution_plan"),
                "acceptance_criteria": task.get("acceptance_criteria", []),
                "constraints": task.get("constraints", []),
                "dependencies": task.get("dependencies", []),
                "risks": task.get("risks", []),
            },
            "field_mutations": [],
            "evidence_message_ids": evidence,
            "reason_codes": (
                primary_event.reason_codes
                if primary_event
                else ["existing_task_match", "explicit_owner", "authorized_decision"]
            ),
            "reason_summary": (
                primary_event.reason_summary
                if primary_event
                else "formal task projection for Agent execution"
            ),
            "confidence": max(
                float(task.get("confidence") or 0),
                primary_event.confidence if primary_event else 0,
                0.9,
            ),
        })

    def snapshot(self) -> dict[str, Any]:
        metrics = dict(self.metrics)
        metrics["readyCandidates"] = sum(
            1
            for candidate in self.candidates
            if candidate.get("status") == "pending"
            and candidate.get("promotion_status") == "ready_to_promote"
        )
        work_streams = project_work_streams(
            goals=self.goal_tracks,
            candidates=self.candidates,
            tasks=self.tasks.values(),
            agent_tasks=self.agent_tasks,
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
            "goalTracks": self.goal_tracks,
            "goal_tracks": self.goal_tracks,
            "actionPlans": self.action_plans,
            "action_plans": self.action_plans,
            "goalAttempts": self.goal_attempts,
            "goal_attempts": self.goal_attempts,
            "goalDiagnoses": self.goal_diagnoses,
            "goal_diagnoses": self.goal_diagnoses,
            "goalInquiries": self.goal_inquiries,
            "goal_inquiries": self.goal_inquiries,
            "interventionObligations": self.intervention_obligations,
            "intervention_obligations": self.intervention_obligations,
            "canonicalWorkProjections": self.canonical_work_projections,
            "canonical_work_projections": self.canonical_work_projections,
            "workStreams": work_streams,
            "work_streams": work_streams,
        }


def _select_primary_agent_task_event_index(
    events: list[TaskEvent],
    *,
    preferred_indexes: set[int] | None = None,
) -> int | None:
    """Choose the execution-envelope event from a compound model response.

    Providers often emit both a component deliverable and the encompassing task
    in one response.  The envelope must follow the most confirmed and complete
    event, not whichever event happened to be serialized first.
    """
    if not events:
        return None
    eligible_indexes = [
        index
        for index, event in enumerate(events)
        if (
            event.work_relation != "child_work"
            # The V5 Policy Compiler may explicitly select a bounded child
            # work item as an execution root after an exact Agent handoff.
            # The generic selector still excludes unselected child work.
            or (
                preferred_indexes is not None
                and index in preferred_indexes
            )
        )
        and (
            preferred_indexes is None
            or index in preferred_indexes
        )
    ]
    if not eligible_indexes:
        return None

    bundle_markers = re.compile(
        r"(包|整合|汇总|综合|全量|端到端|bundle|package|integrat|overall)",
        re.I,
    )

    def score(index: int, event: TaskEvent) -> tuple[float, int]:
        description = event.task_description
        value = float(event.confidence or 0) * 10
        if event.formation_signal == "task_confirmed":
            value += 40
        if event.operation == "commit_update":
            value += 16
        if event.link_type == "task":
            value += 10
        elif event.link_type == "new_intent":
            value += 8
        value += 5 if description.objective else 0
        value += 6 if description.deliverable else 0
        value += min(8, len(description.acceptance_criteria) * 2)
        value += min(6, len(description.scope) + len(description.execution_steps))
        value += min(4, len(description.participants))
        if bundle_markers.search(
            " ".join(filter(None, [event.task_title, description.objective, description.deliverable]))
        ):
            value += 8
        # Stable late-event tie break: providers usually describe a component
        # first and then the encompassing task in compound confirmations.
        return value, index

    return max(eligible_indexes, key=lambda index: score(index, events[index]))


def _selected_system_planning_root_indexes(
    meta: dict[str, Any],
    event_count: int,
) -> set[int] | None:
    """Read the Policy Compiler's audited execution-root selection.

    ``None`` means no restriction.  Invalid or empty metadata fails back to
    the ordinary per-event selector rather than accidentally suppressing all
    task execution.
    """

    selection = meta.get("system_planning_root_selection")
    if not isinstance(selection, dict):
        return None
    raw_indexes = selection.get("selected_indexes")
    if not isinstance(raw_indexes, list):
        return None
    indexes = {
        int(value)
        for value in raw_indexes
        if isinstance(value, int)
        and not isinstance(value, bool)
        and 0 <= value < event_count
    }
    if not indexes:
        return None
    return indexes


def _suggested_agent_for_event(
    event: TaskEvent,
    group_members: list[dict[str, Any]],
) -> str | None:
    """Resolve a per-event capability hint for compound task formation.

    The engine-level hint is message-wide and therefore cannot distinguish two
    independent TaskEvents in one utterance.  This scorer uses only the event's
    structured semantics and the closed group-member capability catalog.
    """
    typed_target = resolve_agent_for_capabilities(
        group_members,
        event.required_capabilities
        or capability_requirements_for_task_kind(event.task_kind),
    )
    if typed_target:
        return typed_target

    task_text = " ".join([
        event.task_title,
        str(event.task_description.objective or ""),
        str(event.task_description.deliverable or ""),
        *event.task_description.scope,
        *event.task_description.acceptance_criteria,
    ])
    task_normalized = normalize_semantic_text(task_text)
    task_tokens = set(re.findall(r"[a-z0-9_]+|[\u4e00-\u9fff]{2,}", task_text.lower()))
    scored: list[tuple[float, str]] = []
    for member in group_members:
        if not has_configured_agent([member]):
            continue
        name = str(
            member.get("name")
            or member.get("displayName")
            or member.get("id")
            or ""
        ).strip()
        metadata = member.get("metadata") if isinstance(member.get("metadata"), dict) else {}
        phrases: list[str] = [
            str(member.get("role") or ""),
            *[str(item) for item in member.get("roles") or []],
        ]
        for capability in metadata.get("capabilities") or []:
            if isinstance(capability, dict):
                phrases.extend([
                    str(capability.get("id") or ""),
                    str(capability.get("name") or ""),
                    str(capability.get("description") or ""),
                ])
            else:
                phrases.append(str(capability))
        descriptor = " ".join(item for item in phrases if item)
        descriptor_normalized = normalize_semantic_text(descriptor)
        descriptor_tokens = set(re.findall(
            r"[a-z0-9_]+|[\u4e00-\u9fff]{2,}", descriptor.lower()
        ))
        exact = sum(
            4.0
            for phrase in phrases
            if len(normalize_semantic_text(phrase)) >= 2
            and normalize_semantic_text(phrase) in task_normalized
        )
        containment = 0.0
        if descriptor_normalized and task_normalized:
            shared = {
                task_normalized[index:index + 2]
                for index in range(max(0, len(task_normalized) - 1))
            }.intersection({
                descriptor_normalized[index:index + 2]
                for index in range(max(0, len(descriptor_normalized) - 1))
            })
            containment = min(6.0, len(shared) * 0.75)
        scored.append((
            exact + containment + len(task_tokens & descriptor_tokens),
            name,
        ))
    scored.sort(reverse=True)
    return scored[0][1] if scored and scored[0][0] >= 1.5 else None


_EXECUTION_BLOCKING_GM_ACTIONS = {
    "hold",
    "ask_clarification",
    "private_confirm",
    "suggest_agent_task",
    "risk_reminder",
    "escalate",
}


def _apply_read_only_assistance_policy(
    *,
    directive: Any | None,
    goal_result: dict[str, Any],
    action_plans: list[dict[str, Any]],
    message: ChatMessage,
    meta: dict[str, Any],
) -> None:
    """Project a typed, catalog-backed answer into the ActionPlan.

    This is an interaction policy, not semantic repair: it consumes the
    already-validated MessageAct and never reads ``message.text``.  The emitted
    command remains subject to the common intervention arbiter and Relay path.
    """

    if directive is None:
        meta["read_only_assistance_policy"] = {
            "verdict": "observe",
            "effectAuthority": "deterministic_interaction_policy",
        }
        return

    plan = goal_result.get("actionPlan") or goal_result.get("action_plan")
    if not isinstance(plan, dict):
        plan = {
            "id": _new_id("action-plan"),
            "at": _now_iso(),
            "message_id": message.id,
            "goal_ids": [],
            "goal_mutations": [],
            "attempt_ids": [],
            "diagnosis_ids": [],
            "inquiry_ids": [],
            "execution_commands": [],
            "interaction_commands": [],
            "planning_requests": [],
            "effective_execution_commands": [],
            "effective_interaction_commands": [],
            "effective_planning_requests": [],
            "suppressed_commands": [],
            "batch_finalized": False,
        }
        action_plans.append(plan)
        if len(action_plans) > MAX_ACTION_PLANS:
            del action_plans[: len(action_plans) - MAX_ACTION_PLANS]
        goal_result["actionPlan"] = plan
        goal_result["action_plan"] = plan

    existing = [
        item
        for item in plan.get("interaction_commands") or []
        if isinstance(item, dict)
        and str(item.get("interaction_type") or "") == directive.action
    ]
    if existing:
        meta["read_only_assistance_policy"] = {
            "verdict": "already_projected",
            "effectAuthority": "deterministic_interaction_policy",
            "capabilityId": directive.capability_id,
        }
        return

    real_goal_id = next((
        str(item.get("goal_id") or "")
        for item in goal_result.get("goalActions")
        or goal_result.get("goal_actions")
        or []
        if isinstance(item, dict) and str(item.get("goal_id") or "").strip()
    ), "")
    interaction = {
        "id": _new_id("interaction"),
        "interaction_type": directive.action,
        "goal_id": real_goal_id or f"read-only:{message.group_id}:{message.id}",
        "based_on_revision": None,
        "target_scope": "group",
        "reply_to_message_id": message.reply_to_message_id or message.id,
        "content": directive.content,
        "status": "requested",
        "created_at": _now_iso(),
        "effect_authority": "deterministic_interaction_policy",
        "capability_id": directive.capability_id,
        # A read-only Goal may receive a different transient Goal ID on a
        # later message.  Dedupe follows the typed capability obligation, not
        # that storage projection or a paraphrased response string.
        "semantic_intervention_key": (
            f"read_only_capability:{directive.capability_id}"
        ),
        "target_agent": directive.target_agent,
        "reason_codes": list(directive.reason_codes),
    }
    plan.setdefault("interaction_commands", []).append(interaction)
    plan.setdefault("effective_interaction_commands", []).append(
        copy.deepcopy(interaction)
    )
    meta["read_only_assistance_policy"] = {
        "verdict": "allow",
        "effectAuthority": "deterministic_interaction_policy",
        "interactionId": interaction["id"],
        "capabilityId": directive.capability_id,
        "targetAgent": directive.target_agent,
        "profileSource": directive.profile_source,
        "reasonCodes": list(directive.reason_codes),
    }


def _suppress_goal_execution_without_model_authorization(
    execution_decision: Any,
    goal_result: dict[str, Any],
    goal_tracks: list[dict[str, Any]],
    message: ChatMessage,
    meta: dict[str, Any],
    *,
    group_members: list[dict[str, Any]] | None = None,
) -> None:
    """Enforce the model-owned direct-execution boundary on Goal commands.

    MessageAct orchestration may infer useful work and match a capable Agent,
    but capability is not authorization.  ``execution_decision=skip`` must
    therefore prevent a newly inferred ``invoke_agent``/``schedule`` command.
    Autonomous durable-task policy remains a separate Candidate/AgentTask lane.
    """

    action = str(
        getattr(execution_decision, "action", None)
        or (
            execution_decision.get("action")
            if isinstance(execution_decision, dict)
            else ""
        )
        or "skip"
    )
    observable_authority = _observable_goal_execution_authority(
        execution_decision,
        message=message,
        group_members=group_members or [],
    )
    if action == "execute_agent" and observable_authority:
        return
    if re.search(
        r"(?:确认|同意|批准).{0,12}(?:执行|开始|推进)|"
        r"(?:按此|照此|就按这个).{0,8}(?:执行|开始|推进)|"
        r"^(?:确认执行|开始执行|执行吧)$",
        str(message.text or "").strip(),
        re.I,
    ):
        # A compact confirmation is direct authority for the already-open Goal
        # lifecycle even when a provider fails to label it as active follow-up.
        return
    plan = goal_result.get("actionPlan") or goal_result.get("action_plan")
    if not isinstance(plan, dict):
        return
    commands = [
        item for item in plan.get("execution_commands") or []
        if isinstance(item, dict)
    ]
    blocked = [
        item for item in commands
        if str(item.get("command_type") or "") in {"invoke_agent", "schedule"}
        and str(item.get("status") or "requested")
        not in {"cancelled", "failed", "superseded"}
    ]
    if not blocked:
        return

    blocked_ids = {str(item.get("id") or "") for item in blocked}
    blocked_goal_ids = {
        str(item.get("goal_id") or "") for item in blocked
        if str(item.get("goal_id") or "").strip()
    }
    interactions = [
        item for item in plan.get("interaction_commands") or []
        if isinstance(item, dict)
    ]
    execution_feedback = [
        item for item in interactions
        if str(item.get("goal_id") or "") in blocked_goal_ids
        and str(item.get("interaction_type") or "")
        in {"accepted", "research_started"}
    ]
    feedback_ids = {str(item.get("id") or "") for item in execution_feedback}

    plan["execution_commands"] = [
        item for item in commands if str(item.get("id") or "") not in blocked_ids
    ]
    plan["effective_execution_commands"] = [
        item for item in plan.get("effective_execution_commands") or []
        if str(item.get("id") or "") not in blocked_ids
    ]
    remaining_interactions = [
        item for item in interactions
        if str(item.get("id") or "") not in feedback_ids
    ]
    plan["interaction_commands"] = remaining_interactions
    plan["effective_interaction_commands"] = [
        item for item in plan.get("effective_interaction_commands") or []
        if str(item.get("id") or "") not in feedback_ids
    ]
    plan["suppressed_commands"] = [
        *(plan.get("suppressed_commands") or []),
        *[
            {
                **copy.deepcopy(item),
                "status": "suppressed",
                "suppression_reason": "model_direct_execution_not_authorized",
            }
            for item in [*blocked, *execution_feedback]
        ],
    ]

    goals_by_id = {
        str(goal.get("id") or ""): goal
        for goal in goal_tracks
        if isinstance(goal, dict) and goal.get("id")
    }
    for goal_id in blocked_goal_ids:
        goal = goals_by_id.get(goal_id)
        if not isinstance(goal, dict):
            continue
        goal["status"] = "collecting"
        binding = goal.get("execution_binding")
        if isinstance(binding, dict) and str(binding.get("command_id") or "") in blocked_ids:
            binding["status"] = "not_authorized"
            binding["updated_at"] = _now_iso()
    meta["goal_execution_authorization"] = {
        "verdict": "suppressed",
        "modelExecutionAction": action,
        "observableAuthority": observable_authority,
        "commandIds": sorted(blocked_ids),
        "replacement": "observe",
    }


def _observable_goal_execution_authority(
    execution_decision: Any,
    *,
    message: ChatMessage,
    group_members: list[dict[str, Any]],
) -> bool:
    """Verify that a model's Agent-addressing label has observable support.

    Structured output constrains the vocabulary, but it cannot prove that the
    utterance actually addressed GM/Agent.  In an IM group, an unmentioned
    ``给我一份…`` is often a request to another human.  It may still be saved
    as work state, but it must not spend Agent capacity unless the message has
    an explicit Agent target or the directory grants the author dispatch
    authority.  This gate checks typed addressing and directory identity only;
    it does not rewrite task semantics.
    """

    def _value(name: str, default: str = "") -> str:
        raw = (
            execution_decision.get(name)
            if isinstance(execution_decision, dict)
            else getattr(execution_decision, name, None)
        )
        return str(raw or default).strip()

    if _value("action", "skip") != "execute_agent":
        return False
    basis = _value("addressing_basis")
    text = str(message.text or "")
    mention_keys = {
        str(value or "").strip().lstrip("@").casefold()
        for value in message.mentions
        if str(value or "").strip()
    }
    explicit_generic_agent = bool(re.search(
        r"@(?:GM|GMAgent|GM-Agent|Agent|智能体|助手|机器人)\b|"
        r"(?:GM\s*Agent|Agent|智能体|助手|机器人).{0,12}"
        r"(?:帮|来|负责|处理|执行|生成|整理|查询|分析)",
        text,
        re.I,
    ))
    explicit_directory_agent = False
    author_authority = False
    author_keys = {
        str(message.author or "").strip().casefold(),
        str(message.author_id or "").strip().casefold(),
    } - {""}
    for member in group_members:
        if not isinstance(member, dict):
            continue
        metadata = member.get("metadata") if isinstance(member.get("metadata"), dict) else {}
        member_keys = {
            str(member.get("id") or "").strip().casefold(),
            str(member.get("name") or member.get("displayName") or "").strip().casefold(),
        } - {""}
        actor_type = str(
            member.get("actor_type")
            or member.get("actorType")
            or metadata.get("actor_type")
            or "human"
        ).casefold()
        if actor_type == "agent":
            explicit_directory_agent = bool(
                explicit_directory_agent
                or mention_keys.intersection(member_keys)
                or any(
                    key and (f"@{key}" in text.casefold())
                    for key in member_keys
                )
            )
            continue
        if not author_keys.intersection(member_keys):
            continue
        roles = {
            str(value or "").strip().casefold()
            for value in [
                member.get("role"),
                *(member.get("roles") or []),
                metadata.get("role"),
            ]
            if str(value or "").strip()
        }
        author_authority = bool(
            member.get("decision_authority") is True
            or member.get("decisionAuthority") is True
            or metadata.get("decision_authority") is True
            or metadata.get("decisionAuthority") is True
            or roles.intersection({
                "decision_maker", "incident_commander", "project_manager",
                "product_owner", "domain_owner", "technical_lead",
                "负责人", "项目经理", "产品负责人", "决策人",
            })
        )

    explicit_target = bool(
        explicit_generic_agent
        or explicit_directory_agent
        or mention_keys.intersection({"gm", "gmagent", "gm-agent", "agent"})
    )
    if basis in {"explicit_agent_mention", "agent_vocative"}:
        return explicit_target
    if basis == "explicit_assistant_request":
        # With no directory metadata, preserve backwards-compatible direct
        # assistant requests.  A configured production group is fail-closed.
        return explicit_target or author_authority or not group_members
    if basis == "active_agent_followup":
        # Reply provenance is transported by the IM adapter.  A reply id alone
        # is the minimum observable support available at this layer.
        return bool(message.reply_to_message_id)
    return False


def _reconcile_goal_candidate_lifecycle(
    goal_tracks: list[dict[str, Any]],
    candidates: list[dict[str, Any]],
    *,
    message_id: str,
) -> list[str]:
    """Project terminal Candidate ownership into Goal lifecycle state.

    Task and Goal orchestration are parallel views of the same chat work. When
    a child Candidate is absorbed into a formal Task, a Goal that only points
    at that Candidate must not remain independently active. Goals already bound
    to a formal Task are the canonical parent projection and remain active.
    """
    active_statuses = {
        "collecting", "ready", "awaiting_confirmation", "authorized",
        "queued", "executing", "waiting",
    }
    candidate_by_id = {
        str(item.get("id") or ""): item
        for item in candidates
        if isinstance(item, dict) and item.get("id")
    }
    reconciled: list[str] = []
    for goal in goal_tracks:
        if str(goal.get("status") or "") not in active_statuses:
            continue
        refs = [
            ref for ref in goal.get("task_refs") or []
            if isinstance(ref, dict) and ref.get("id")
        ]
        if any(str(ref.get("type") or "") == "task" for ref in refs):
            continue
        candidate_refs = [
            ref for ref in refs
            if str(ref.get("type") or "") == "candidate"
        ]
        if not candidate_refs:
            continue
        linked_candidates = [
            candidate_by_id.get(str(ref.get("id") or ""))
            for ref in candidate_refs
        ]
        if any(candidate is None for candidate in linked_candidates):
            continue
        merged_targets = _unique([
            str(
                candidate.get("target_task_id")
                or candidate.get("merged_task_id")
                or ""
            )
            for candidate in linked_candidates
            if candidate is not None
            and (
                str(candidate.get("track_state") or "") == "merged_into_task"
                or str(candidate.get("status") or "") == "merged"
            )
            and (
                candidate.get("target_task_id")
                or candidate.get("merged_task_id")
            )
        ])
        all_merged = bool(merged_targets) and all(
            candidate is not None
            and (
                str(candidate.get("track_state") or "") == "merged_into_task"
                or str(candidate.get("status") or "") == "merged"
            )
            for candidate in linked_candidates
        )
        if not all_merged:
            continue

        previous_status = str(goal.get("status") or "")
        now = _now_iso()
        goal["status"] = "superseded"
        goal["revision"] = int(goal.get("revision") or 0) + 1
        goal["updated_at"] = now
        goal["superseded_at"] = now
        goal["superseded_reason"] = "candidate_absorbed_into_formal_task"
        goal["superseded_by_task_ids"] = merged_targets
        goal["multi_agent_planning_authorized"] = False
        for task_id in merged_targets:
            task_ref = {"type": "task", "id": task_id}
            if task_ref not in refs:
                goal.setdefault("task_refs", []).append(task_ref)
        mutation = {
            "change_type": "candidate_absorbed_into_formal_task",
            "changed_fields": ["status", "task_refs"],
            "materiality": "material",
            "requires_replan": False,
            "previous_status": previous_status,
            "new_status": "superseded",
            "previous_revision": int(goal.get("revision") or 1) - 1,
            "new_revision": int(goal.get("revision") or 1),
            "changed_text": "",
        }
        goal["last_mutation"] = mutation
        goal.setdefault("history", []).append({
            "at": now,
            "message_id": message_id,
            "act_type": "merge",
            "operation": "resolve",
            "from_status": previous_status,
            "to_status": "superseded",
            "revision": goal["revision"],
            "evidence_message_ids": [message_id],
            "mutation": copy.deepcopy(mutation),
        })
        if goal.get("id"):
            reconciled.append(str(goal["id"]))
    return reconciled


def _reconcile_work_intent_projections(
    goal_tracks: list[dict[str, Any]],
    candidates: list[dict[str, Any]],
    tasks: dict[str, dict[str, Any]],
    *,
    message_id: str,
) -> list[str]:
    """Give Goal/Candidate/Task projections one stable work identity.

    Message-act orchestration can open an executable Goal before the task lane
    has enough evidence to create a Candidate.  A later risk or constraint may
    then create a narrow Candidate and a synthetic ``candidate_*`` Goal.  This
    reducer binds that projection back to one evidence-grounded canonical Goal
    and carries the original objective/evidence forward.  It never performs a
    many-to-one fuzzy merge: only current-message Candidates with a unique
    semantic/capability match are auto-bound.
    """

    active_statuses = {
        "collecting", "ready", "awaiting_confirmation", "authorized",
        "queued", "executing", "waiting",
    }
    goal_by_id = {
        str(goal.get("id") or ""): goal
        for goal in goal_tracks
        if isinstance(goal, dict) and goal.get("id")
    }
    candidate_by_id = {
        str(candidate.get("id") or ""): candidate
        for candidate in candidates
        if isinstance(candidate, dict) and candidate.get("id")
    }

    for goal_id, goal in goal_by_id.items():
        goal.setdefault("work_intent_id", f"work_intent_{goal_id}")
        goal.setdefault("canonical_work_id", goal["work_intent_id"])
    for candidate_id, candidate in candidate_by_id.items():
        candidate.setdefault(
            "work_intent_id",
            f"work_intent_{candidate_id}",
        )
        candidate.setdefault(
            "canonical_work_id",
            candidate["work_intent_id"],
        )
    for task_id, task in tasks.items():
        if isinstance(task, dict):
            task.setdefault("work_intent_id", f"work_intent_{task_id}")
            task.setdefault("canonical_work_id", task["work_intent_id"])

    reconciled: list[str] = []
    current_candidates = [
        candidate
        for candidate in candidate_by_id.values()
        # Auto-authorized V5 may promote the Candidate before MessageAct Goal
        # projection runs.  It is still the current message's exact lifecycle
        # shell and must join the parallel Goal/Task projection atomically.
        if str(candidate.get("status") or "pending") in {"pending", "merged"}
        and (
            str(candidate.get("message_id") or "") == message_id
            or any(
                str(item.get("message_id") or "") == message_id
                for item in candidate.get("history") or []
                if isinstance(item, dict)
            )
        )
    ]

    for candidate in current_candidates:
        candidate_id = str(candidate.get("id") or "")
        candidate_text = _work_intent_candidate_text(candidate)
        candidate_title = normalize_semantic_text(
            _event_record_description(
                candidate.get("event")
                if isinstance(candidate.get("event"), dict)
                else {}
            ).get("title")
        )
        candidate_capabilities = {
            str(item).strip()
            for item in candidate.get("required_capabilities") or []
            if str(item).strip()
        }
        candidate_domains = classify_work_domains(
            candidate_text,
            profile="all",
        )
        referenced_goal_ids = {
            str(goal.get("id") or "")
            for goal in goal_tracks
            if {"type": "candidate", "id": candidate_id}
            in (goal.get("task_refs") or [])
        }
        event_record = (
            candidate.get("event")
            if isinstance(candidate.get("event"), dict)
            else {}
        )
        explicit_independent_work = (
            str(candidate.get("work_relation") or "") == "independent_work"
            or str(event_record.get("work_relation") or "")
            == "independent_work"
        )

        scored: list[tuple[int, str, dict[str, Any]]] = []
        for goal_id, goal in goal_by_id.items():
            if str(goal.get("status") or "") not in active_statuses:
                continue
            same_message_parallel_projection = bool(
                message_id != "__restore__"
                and message_id in {
                    str(item)
                    for item in goal.get("evidence_message_ids") or []
                    if str(item).strip()
                }
                and not goal.get("task_refs")
                and not str(goal.get("semantic_key") or "").startswith(
                    "candidate_"
                )
            )
            if (
                explicit_independent_work
                and goal_id not in referenced_goal_ids
                and not same_message_parallel_projection
            ):
                # Native TaskDelta has made a typed identity decision.  Do not
                # undo it with fuzzy Goal/Candidate reconciliation merely
                # because two unrelated work items share dates, participants,
                # or generic domain vocabulary.  The Goal created from this
                # exact Candidate remains eligible through its explicit ref.
                # A non-synthetic Goal opened by MessageAct from the *same*
                # evidence message is the parallel typed projection of this
                # turn, not pre-existing work. It may enter the strict scoring
                # join below; ties still fail closed and semantic thresholding
                # prevents an unrelated act from being attached.
                continue
            refs = [
                ref for ref in goal.get("task_refs") or []
                if isinstance(ref, dict) and ref.get("id")
            ]
            exact_candidate_lineage_ids = {
                candidate_id,
                str(candidate.get("target_task_id") or ""),
                str(candidate.get("merged_task_id") or ""),
            }
            if any(
                str(ref.get("type") or "") in {"candidate", "task"}
                and str(ref.get("id") or "")
                not in exact_candidate_lineage_ids
                for ref in refs
            ):
                continue
            goal_text = _work_intent_goal_text(goal)
            score = 0
            normalized_goal_text = normalize_semantic_text(goal_text)
            exact_title_containment = bool(
                len(candidate_title) >= 2
                and candidate_title in normalized_goal_text
            )
            if exact_title_containment:
                score += 35
            shared_semantic_anchor = semantic_anchor_is_shared(
                candidate_text,
                goal_text,
                minimum_contiguous_chars=4,
            )
            if shared_semantic_anchor:
                score += 60 if len(candidate_title) >= 4 else 30
            if (
                str(goal.get("semantic_kind") or "")
                not in {"durable_work", "task_update"}
                and not (exact_title_containment or shared_semantic_anchor)
            ):
                # Domain/capability/evidence overlap alone cannot turn an
                # ephemeral or privileged Goal into an unrelated durable
                # Candidate.  A one-shot Goal may still be promoted when the
                # identity itself has a concrete lexical/semantic anchor (for
                # example “生成周报” -> Candidate “周报”).
                continue
            goal_capabilities = {
                str(item).strip()
                for item in goal.get("required_capabilities") or []
                if str(item).strip()
            }
            if candidate_capabilities.intersection(goal_capabilities):
                score += 35
            goal_domains = classify_work_domains(goal_text, profile="all")
            score += min(
                20,
                10 * len(candidate_domains.intersection(goal_domains)),
            )
            shared_evidence = set(
                str(item) for item in candidate.get("event", {}).get(
                    "evidence_message_ids", []
                )
            ).intersection(
                str(item) for item in goal.get("evidence_message_ids") or []
            )
            score += min(15, 5 * len(shared_evidence))
            if goal_id in referenced_goal_ids:
                score += 20
            semantic_key = str(goal.get("semantic_key") or "")
            if semantic_key.startswith("candidate_"):
                # This Goal is a projection created from the Candidate itself;
                # it must not outrank an older, independently evidenced Goal
                # merely because it already contains the direct task ref.
                score -= 40
            scored.append((score, goal_id, goal))

        scored.sort(
            key=lambda item: (
                item[0],
                -_work_intent_goal_age_rank(item[2], goal_tracks),
            ),
            reverse=True,
        )
        grounded_non_synthetic = [
            item
            for item in scored
            if item[0] >= 60
            and not str(item[2].get("semantic_key") or "").startswith(
                "candidate_"
            )
        ]
        if grounded_non_synthetic:
            # A synthetic candidate Goal is only a projection shell.  Once an
            # independently evidenced Goal clears the same strict threshold,
            # identity belongs to that original envelope.
            scored = [
                *grounded_non_synthetic,
                *[item for item in scored if item not in grounded_non_synthetic],
            ]
        if not scored or scored[0][0] < 60:
            continue
        if len(scored) > 1 and scored[0][0] == scored[1][0]:
            # Equal candidates are safe only when the younger one is the
            # synthetic Goal produced from this Candidate.  Then the older
            # evidence envelope is the canonical identity by construction.
            top_synthetic = str(scored[0][2].get("semantic_key") or "").startswith(
                "candidate_"
            )
            second_synthetic = str(scored[1][2].get("semantic_key") or "").startswith(
                "candidate_"
            )
            if top_synthetic == second_synthetic:
                continue
        canonical_goal = scored[0][2]
        work_intent_id = str(canonical_goal.get("work_intent_id") or "")
        if not work_intent_id:
            continue
        _adopt_work_intent_id(candidate, work_intent_id)
        canonical_is_synthetic = str(
            canonical_goal.get("semantic_key") or ""
        ).startswith("candidate_")
        if not canonical_is_synthetic:
            _enrich_candidate_from_goal_projection(
                candidate,
                canonical_goal,
                message_id=message_id,
            )
        candidate_ref = {"type": "candidate", "id": candidate_id}
        if candidate_ref not in (canonical_goal.get("task_refs") or []):
            canonical_goal.setdefault("task_refs", []).append(candidate_ref)

        for goal_id in referenced_goal_ids:
            linked_goal = goal_by_id.get(goal_id)
            if linked_goal is None or linked_goal is canonical_goal:
                continue
            _adopt_work_intent_id(linked_goal, work_intent_id)
            linked_goal["canonical_goal_id"] = canonical_goal.get("id")
        target_task_id = str(
            candidate.get("target_task_id")
            or candidate.get("merged_task_id")
            or ""
        )
        if target_task_id and target_task_id in tasks:
            _adopt_work_intent_id(tasks[target_task_id], work_intent_id)
        reconciled.append(work_intent_id)

    # A Candidate can receive its canonical work_intent_id through the Goal
    # orchestration lane before it is the "current" task-delta Candidate.  In
    # that case the fuzzy/current-message loop above intentionally skips it,
    # but exact work identity is already known and must carry capability and
    # evidence state forward.  This is an exact one-to-one lineage join, not a
    # semantic similarity fallback.
    goals_by_work_intent: dict[str, list[dict[str, Any]]] = {}
    for goal in goal_by_id.values():
        work_intent_id = str(goal.get("work_intent_id") or "").strip()
        if work_intent_id:
            goals_by_work_intent.setdefault(work_intent_id, []).append(goal)
    for candidate in candidate_by_id.values():
        work_intent_id = str(candidate.get("work_intent_id") or "").strip()
        exact_goals = goals_by_work_intent.get(work_intent_id) or []
        if len(exact_goals) != 1:
            continue
        goal = exact_goals[0]
        goal_id = str(goal.get("id") or "")
        goal_revision = int(goal.get("revision") or 0)
        if (
            str(candidate.get("source_goal_id") or "") == goal_id
            and int(candidate.get("source_goal_revision") or 0) == goal_revision
        ):
            continue
        _enrich_candidate_from_goal_projection(
            candidate,
            goal,
            message_id=message_id,
        )
        reconciled.append(work_intent_id)

    return _unique(reconciled)


def _work_intent_goal_age_rank(
    goal: dict[str, Any],
    goal_tracks: list[dict[str, Any]],
) -> int:
    try:
        return goal_tracks.index(goal)
    except ValueError:
        return len(goal_tracks)


def _work_intent_goal_text(goal: dict[str, Any]) -> str:
    facts = goal.get("facts") if isinstance(goal.get("facts"), dict) else {}
    return " ".join([
        str(goal.get("goal") or ""),
        str(goal.get("semantic_key") or ""),
        *[str(value) for value in facts.values() if str(value).strip()],
    ]).strip()


def _work_intent_candidate_text(candidate: dict[str, Any]) -> str:
    event = candidate.get("event") if isinstance(candidate.get("event"), dict) else {}
    description = _event_record_description(event)
    return " ".join([
        str(description.get("title") or ""),
        str(description.get("objective") or ""),
        str(description.get("deliverable") or ""),
        *[str(item) for item in description.get("scope") or []],
        *[str(item) for item in description.get("constraints") or []],
        *[str(item) for item in description.get("risks") or []],
    ]).strip()


def _adopt_work_intent_id(record: dict[str, Any], work_intent_id: str) -> None:
    previous = str(record.get("work_intent_id") or "").strip()
    if previous and previous != work_intent_id:
        record["work_intent_aliases"] = _unique([
            *record.get("work_intent_aliases", []),
            previous,
        ])
    record["work_intent_id"] = work_intent_id
    record["canonical_work_id"] = work_intent_id


def _enrich_candidate_from_goal_projection(
    candidate: dict[str, Any],
    goal: dict[str, Any],
    *,
    message_id: str,
) -> None:
    event = candidate.get("event") if isinstance(candidate.get("event"), dict) else {}
    description = event.get("task_description")
    if not isinstance(description, dict):
        description = _event_record_description(event)
        event["task_description"] = description
    changed_fields: list[str] = []
    goal_objective = str(goal.get("goal") or "").strip()
    goal_identity_is_grounded = bool(
        goal_objective
        and not str(goal.get("semantic_key") or "").startswith("candidate_")
        and not _is_placeholder_task_text(goal_objective)
    )
    if goal_identity_is_grounded and _is_placeholder_task_text(
        description.get("objective")
    ):
        description["objective"] = goal_objective
        changed_fields.append("objective")
    title = str(description.get("title") or "").strip()
    if goal_identity_is_grounded and _is_placeholder_task_text(title):
        description["title"] = goal_objective
        title = goal_objective
        changed_fields.append("title")
    scalar_fields = {
        "title", "objective", "deliverable", "owner", "deadline", "priority",
    }
    storage_fields = {
        "dependency": "dependencies",
        "risk": "risks",
    }
    existing_semantic_ops = {
        (
            str(mutation.get("field") or "").strip(),
            str(mutation.get("semantic_key") or "").strip(),
        )
        for mutation in event.get("field_mutations") or []
        if isinstance(mutation, dict)
        and str(mutation.get("semantic_key") or "").strip()
    }
    for task_fact in goal.get("task_facts") or []:
        if not isinstance(task_fact, dict):
            continue
        field = str(task_fact.get("field") or "").strip()
        value = str(task_fact.get("value") or "").strip()
        if not field or not value:
            continue
        storage_field = storage_fields.get(field, field)
        semantic_key = str(
            task_fact.get("semantic_key") or task_fact.get("key") or ""
        ).strip()
        if semantic_key and (storage_field, semantic_key) in existing_semantic_ops:
            # The TaskDelta reducer already owns the current value for this
            # typed fact. Goal projection must not append a second paraphrase.
            continue
        if field in scalar_fields:
            if _is_placeholder_task_text(description.get(storage_field)):
                description[storage_field] = value
                changed_fields.append(field)
            continue
        values = description.get(storage_field)
        if not isinstance(values, list):
            values = []
        if value not in values:
            description[storage_field] = [*values, value]
            changed_fields.append(field)
    # Use the canonical title only as a final display fallback.  A typed Goal
    # deliverable is more specific and must be projected first; eagerly copying
    # the title here used to mask the real deliverable and lower task readiness
    # at the Goal -> Candidate promotion boundary.
    if title and not str(description.get("deliverable") or "").strip():
        description["deliverable"] = title
        changed_fields.append("deliverable")
    goal_participants = [
        str(item).strip()
        for item in goal.get("participants") or []
        if str(item).strip()
    ]
    if goal_participants:
        participants = list(description.get("participants") or [])
        merged_participants = _unique([*participants, *goal_participants])
        if merged_participants != participants:
            description["participants"] = merged_participants
            changed_fields.append("participants")
    goal_evidence = [
        str(item)
        for item in goal.get("evidence_message_ids") or []
        if str(item).strip()
    ]
    event["evidence_message_ids"] = _unique([
        *event.get("evidence_message_ids", []),
        *goal_evidence,
    ])
    event["affected_fields"] = _unique([
        *event.get("affected_fields", []),
        *changed_fields,
    ])
    event["reason_codes"] = _unique([
        *event.get("reason_codes", []),
        "context_reference",
    ])
    candidate["event"] = event
    candidate["source_goal_id"] = goal.get("id")
    candidate["source_goal_revision"] = int(goal.get("revision") or 0)
    candidate["required_capabilities"] = _unique([
        *candidate.get("required_capabilities", []),
        *goal.get("required_capabilities", []),
    ])
    if not str(candidate.get("primary_required_capability") or "").strip():
        candidate["primary_required_capability"] = (
            goal.get("primary_required_capability")
            or next(iter(goal.get("required_capabilities") or []), None)
        )
    candidate["goal_contract"] = {
        "goal_id": goal.get("id"),
        "goal_revision": int(goal.get("revision") or 0),
        "objective": goal_objective,
        "facts": copy.deepcopy(
            goal.get("facts") if isinstance(goal.get("facts"), dict) else {}
        ),
        "task_facts": copy.deepcopy(goal.get("task_facts") or []),
        "participants": goal_participants,
        "primary_required_capability": goal.get(
            "primary_required_capability"
        ),
        "evidence_message_ids": goal_evidence,
    }
    # Candidate readiness was originally computed before the Goal projection,
    # so it could still say that scope/acceptance/deliverable were missing even
    # after those typed facts had just been attached.  Re-score the projected
    # typed record; do not inspect or reinterpret the source message here.
    projected_task = {
        **copy.deepcopy(description),
        "status": "active",
        "has_unresolved_conflicts": bool(
            candidate.get("has_unresolved_conflicts")
        ),
        "evidence_message_ids": list(event.get("evidence_message_ids") or []),
        "reason_codes": list(event.get("reason_codes") or []),
    }
    readiness = _score_task_readiness(projected_task)
    terminal = str(candidate.get("status") or "") in {
        "ignored", "cancelled", "completed", "superseded",
    }
    candidate["readiness_score"] = readiness["score"]
    candidate["spec_readiness_score"] = readiness["score"]
    candidate["missing_fields"] = readiness["missing_fields"]
    candidate["readiness_summary"] = (
        "该轨迹已关闭，不可建议或派发执行。"
        if terminal else readiness["summary"]
    )
    candidate["is_runnable"] = bool(readiness["is_runnable"] and not terminal)
    candidate["suggestion_ready"] = candidate["is_runnable"]
    candidate["projection_history"] = [
        *candidate.get("projection_history", []),
        {
            "at": _now_iso(),
            "message_id": message_id,
            "projection": "goal_to_candidate",
            "goal_id": goal.get("id"),
            "work_intent_id": candidate.get("work_intent_id"),
            "changed_fields": changed_fields,
        },
    ][-20:]


def _project_confirmed_exact_goal_facts_before_task_merge(
    result: IntentResult,
    *,
    goal_tracks: list[dict[str, Any]],
    message: ChatMessage,
) -> None:
    """Materialize a confirmed Goal from its already typed facts once.

    A Goal may collect scope, constraints and acceptance criteria over several
    turns.  On the confirmation turn TaskDelta correctly contains only the new
    deadline plus an exact Goal ContextLink.  Candidate formation used to run
    before the existing post-merge Goal projection, so it scored the thin last
    delta, rejected formalization, and only then enriched the Candidate.  This
    moves the same lossless typed projection ahead of formation; no chat text
    is parsed and an ambiguous/missing Goal is left untouched.
    """

    exact_goal_ids = _unique([
        str(link.link_id or "")
        for link in result.context_links
        if link.link_type == "goal" and str(link.link_id or "").strip()
    ])
    if len(exact_goal_ids) != 1:
        return
    goal = next((
        item
        for item in goal_tracks
        if str(item.get("id") or "") == exact_goal_ids[0]
        and str(item.get("status") or "") not in {
            "completed", "cancelled", "rejected", "superseded",
        }
    ), None)
    if goal is None:
        return
    for index, event in enumerate(result.task_events):
        if (
            event.link_type != "new_intent"
            or event.formation_signal != "task_confirmed"
        ):
            continue
        shadow = {
            "status": "pending",
            "has_unresolved_conflicts": False,
            "event": event.model_dump(mode="json"),
        }
        _enrich_candidate_from_goal_projection(
            shadow,
            goal,
            message_id=message.id,
        )
        result.task_events[index] = TaskEvent.model_validate(shadow["event"])


def _is_placeholder_task_text(value: Any) -> bool:
    return str(value or "").strip() in {"", "未命名任务", "当前任务", "任务"}


def _suppress_goal_work_for_blocking_decision(
    decision: GmAgentDecision,
    goal_result: dict[str, Any],
    goal_tracks: list[dict[str, Any]],
    meta: dict[str, Any],
) -> None:
    """Make safety/ownership decisions authoritative over new executable work."""
    if decision.action not in _EXECUTION_BLOCKING_GM_ACTIONS:
        return
    plan = goal_result.get("actionPlan") or goal_result.get("action_plan")
    if not isinstance(plan, dict):
        return
    commands = [
        command
        for command in plan.get("execution_commands") or []
        if isinstance(command, dict)
    ]
    blocked = [
        command
        for command in commands
        if str(command.get("command_type") or "") in {"invoke_agent", "schedule"}
    ]
    if not blocked:
        blocked = []
    blocked_ids = {str(command.get("id") or "") for command in blocked}
    planning_requests = [
        request
        for request in plan.get("planning_requests") or []
        if isinstance(request, dict)
    ]
    blocked_planning = [
        request
        for request in planning_requests
        if str(request.get("status") or "requested")
        not in {"cancelled", "failed", "superseded"}
    ]
    if _model_owner_gap_is_resolved_by_safe_agent_match(
        decision,
        blocked,
        blocked_planning,
    ):
        meta["blocking_decision_arbitration"] = {
            "outcome": "owner_resolved_by_capability_match",
            "model_action": decision.action,
            "model_reason_codes": list(decision.reason_codes),
            "command_ids": [str(item.get("id") or "") for item in blocked],
            "executor_ids": [
                str((item.get("executor") or {}).get("id") or "")
                for item in blocked
            ],
        }
        return
    plan["execution_commands"] = [
        command
        for command in commands
        if str(command.get("id") or "") not in blocked_ids
    ]
    plan["effective_execution_commands"] = [
        command
        for command in plan.get("effective_execution_commands") or []
        if str(command.get("id") or "") not in blocked_ids
    ]
    blocked_planning_ids = {
        str(request.get("id") or "") for request in blocked_planning
    }
    plan["planning_requests"] = [
        request
        for request in planning_requests
        if str(request.get("id") or "") not in blocked_planning_ids
    ]
    plan["effective_planning_requests"] = [
        request
        for request in plan.get("effective_planning_requests") or []
        if str(request.get("id") or "") not in blocked_planning_ids
    ]
    blocked_goal_ids = {
        str(item.get("goal_id") or "")
        for item in [*blocked, *blocked_planning]
        if str(item.get("goal_id") or "").strip()
    }
    blocked_interactions = [
        interaction
        for interaction in plan.get("interaction_commands") or []
        if isinstance(interaction, dict)
        and str(interaction.get("goal_id") or "") in blocked_goal_ids
        and str(interaction.get("interaction_type") or "")
        in {"accepted", "research_started", "planning_requested"}
    ]
    blocked_interaction_ids = {
        str(interaction.get("id") or "")
        for interaction in blocked_interactions
    }
    plan["interaction_commands"] = [
        interaction
        for interaction in plan.get("interaction_commands") or []
        if str(interaction.get("id") or "") not in blocked_interaction_ids
    ]
    plan["effective_interaction_commands"] = [
        interaction
        for interaction in plan.get("effective_interaction_commands") or []
        if str(interaction.get("id") or "") not in blocked_interaction_ids
    ]
    if not blocked and not blocked_planning:
        return
    plan["suppressed_commands"] = [
        *(plan.get("suppressed_commands") or []),
        *[
            {
                **copy.deepcopy(command),
                "status": "suppressed",
                "suppression_reason": "blocking_gm_decision",
                "blocking_action": decision.action,
                "blocking_reason_codes": list(decision.reason_codes),
            }
            for command in blocked
        ],
        *[
            {
                **copy.deepcopy(request),
                "status": "suppressed",
                "suppression_reason": "blocking_gm_decision",
                "blocking_action": decision.action,
                "blocking_reason_codes": list(decision.reason_codes),
            }
            for request in blocked_planning
        ],
        *[
            {
                **copy.deepcopy(interaction),
                "status": "suppressed",
                "suppression_reason": "blocking_gm_decision",
                "blocking_action": decision.action,
                "blocking_reason_codes": list(decision.reason_codes),
            }
            for interaction in blocked_interactions
        ],
    ]
    goals_by_id = {
        str(goal.get("id") or ""): goal
        for goal in goal_tracks
        if isinstance(goal, dict) and goal.get("id")
    }
    diagnosis_code = (
        "owner_required"
        if "missing_owner" in set(decision.reason_codes)
        else "missing_required_input"
        if "missing_required_fields" in set(decision.reason_codes)
        else "execution_policy_blocked"
    )
    for work_item in [*blocked, *blocked_planning]:
        goal = goals_by_id.get(str(work_item.get("goal_id") or ""))
        if not isinstance(goal, dict):
            continue
        binding = (
            goal.get("execution_binding")
            if isinstance(goal.get("execution_binding"), dict)
            else {}
        )
        if str(binding.get("command_id") or "") == str(work_item.get("id") or ""):
            binding["status"] = "blocked_by_gm_policy"
            binding["updated_at"] = _now_iso()
        goal["status"] = "waiting"
        goal["blocking_diagnosis"] = {
            "code": diagnosis_code,
            "summary": decision.reason,
            "reason_codes": list(decision.reason_codes),
        }
    meta["goal_work_suppressed"] = {
        "command_ids": sorted(blocked_ids),
        "planning_request_ids": sorted(blocked_planning_ids),
        "blocking_action": decision.action,
        "reason_codes": list(decision.reason_codes),
    }


def _model_owner_gap_is_resolved_by_safe_agent_match(
    decision: GmAgentDecision,
    execution_commands: list[dict[str, Any]],
    planning_requests: list[dict[str, Any]],
) -> bool:
    """Let deterministic assignment resolve a model-only read-only owner gap.

    GM Agent is responsible for selecting a capable Agent. Asking the user to
    name an owner after a unique, safe executor has already been found defeats
    that contract. This exception cannot override missing inputs, risk/safety
    signals, write effects, scheduling, or multi-Agent planning.
    """
    if decision.action not in {"ask_clarification", "suggest_agent_task"}:
        return False
    reason_codes = {str(value or "") for value in decision.reason_codes}
    if "missing_owner" not in reason_codes:
        return False
    material_blockers = reason_codes - {
        "missing_owner",
        "no_state_change",
        "social_or_non_task",
    }
    if material_blockers or planning_requests or not execution_commands:
        return False
    return all(
        str(command.get("command_type") or "") == "invoke_agent"
        and str(command.get("effect_level") or "") == "read_only"
        and bool(
            isinstance(command.get("executor"), dict)
            and str((command.get("executor") or {}).get("id") or "").strip()
        )
        for command in execution_commands
    )


def _goal_action_owns_initial_execution(
    goal_result: dict[str, Any],
) -> bool:
    """Return whether Goal orchestration already owns the initial execution.

    Lifecycle commands (revision, cancellation, suspension) do not suppress a
    newly formed task in the same message.  Only commands that create a new
    execution generation are canonical substitutes for the legacy AgentTask
    projection.
    """
    plan = goal_result.get("actionPlan") or goal_result.get("action_plan")
    if not isinstance(plan, dict):
        return False
    commands = (
        plan.get("effective_execution_commands")
        if plan.get("batch_finalized")
        else plan.get("execution_commands")
    ) or []
    return any(
        isinstance(command, dict)
        and str(command.get("command_type") or "") in {"invoke_agent", "schedule"}
        and str(command.get("status") or "requested")
        not in {
            "cancelled",
            "failed",
            "superseded",
            "suppressed",
            "not_authorized",
            "rejected",
        }
        for command in commands
    )


def _goal_execution_target_agent(
    goal_result: dict[str, Any],
) -> str | None:
    """Return the unique active Goal executor for AgentTask projection."""
    plan = goal_result.get("actionPlan") or goal_result.get("action_plan")
    if not isinstance(plan, dict):
        return None
    commands = [
        command
        for command in plan.get("effective_execution_commands") or []
        if isinstance(command, dict)
        and str(command.get("command_type") or "")
        in {"invoke_agent", "schedule", "revise_execution", "amend_execution"}
        and str(command.get("status") or "requested")
        not in {
            "cancelled",
            "failed",
            "superseded",
            "suppressed",
            "not_authorized",
            "rejected",
        }
    ]
    if len(commands) != 1:
        return None
    executor = (
        commands[0].get("executor")
        if isinstance(commands[0].get("executor"), dict)
        else {}
    )
    return str(executor.get("name") or executor.get("id") or "").strip() or None


def _bind_direct_goal_execution_to_task(
    tasks: dict[str, dict[str, Any]],
    merge_actions: list[dict[str, Any]],
    goal_result: dict[str, Any],
) -> None:
    """Persist canonical execution ownership for unambiguous one-task actions."""
    plan = goal_result.get("actionPlan") or goal_result.get("action_plan")
    if not isinstance(plan, dict):
        return
    commands = [
        command
        for command in plan.get("execution_commands") or []
        if isinstance(command, dict)
        and str(command.get("command_type") or "")
        in {"invoke_agent", "schedule"}
        and str(command.get("status") or "requested")
        not in {
            "cancelled",
            "failed",
            "superseded",
            "suppressed",
            "not_authorized",
            "rejected",
        }
    ]
    task_ids = list(dict.fromkeys(
        str(action.get("task_id") or "")
        for action in merge_actions
        if isinstance(action, dict) and action.get("task_id")
    ))
    if len(commands) != 1 or len(task_ids) != 1:
        return
    task = tasks.get(task_ids[0])
    if not isinstance(task, dict):
        return
    command = commands[0]
    task["execution_projection"] = {
        "path": "goal",
        "goal_id": command.get("goal_id"),
        "command_id": command.get("id"),
        "command_type": command.get("command_type"),
        "execution_status": command.get("status") or "requested",
        "based_on_revision": command.get("based_on_revision"),
    }


def _project_goal_execution_to_agent_task(
    *,
    tasks: dict[str, dict[str, Any]],
    goals: list[dict[str, Any]],
    merge_actions: list[dict[str, Any]],
    goal_result: dict[str, Any],
    agent_task: dict[str, Any],
    meta: dict[str, Any],
) -> None:
    """Make AgentTask the sole effect authority for one formal Goal command.

    Goal orchestration may recognize and route the same durable work before
    the Task lane finishes formalization.  Retaining both the Goal command and
    the AgentTask as independently dispatchable effects causes duplicate
    execution; suppressing the AgentTask makes the recorded policy verdict
    false.  This projection keeps Goal provenance but lets only AgentTask emit
    an outbox dispatch/planning event.
    """
    plan = goal_result.get("actionPlan") or goal_result.get("action_plan")
    if not isinstance(plan, dict) or not agent_task.get("id"):
        return
    task_ids = _unique([
        str(action.get("task_id") or action.get("target_task_id") or "")
        for action in merge_actions
        if isinstance(action, dict)
        and (action.get("task_id") or action.get("target_task_id"))
    ])
    active_commands = [
        command
        for command in plan.get("effective_execution_commands") or []
        if isinstance(command, dict)
        and str(command.get("command_type") or "")
        in {"invoke_agent", "schedule", "revise_execution", "amend_execution"}
        and str(command.get("status") or "requested")
        not in {
            "cancelled",
            "failed",
            "superseded",
            "suppressed",
            "not_authorized",
            "rejected",
        }
    ]
    if len(task_ids) != 1 or len(active_commands) != 1:
        return

    task_id = task_ids[0]
    task = tasks.get(task_id)
    if not isinstance(task, dict):
        return
    command = active_commands[0]
    command_id = str(command.get("id") or "").strip()
    goal_id = str(command.get("goal_id") or "").strip()
    if not command_id:
        return

    for key in ("execution_commands", "effective_execution_commands"):
        for item in plan.get(key) or []:
            if isinstance(item, dict) and str(item.get("id") or "") == command_id:
                item["projected_agent_task_id"] = agent_task["id"]
                item["effect_authority"] = "agent_task"

    projected_interactions: list[dict[str, Any]] = []
    retained_interactions: list[dict[str, Any]] = []
    for interaction in plan.get("effective_interaction_commands") or []:
        if (
            isinstance(interaction, dict)
            and str(interaction.get("goal_id") or "") == goal_id
            and str(interaction.get("interaction_type") or "")
            in {
                "accepted",
                "research_started",
                "planning_requested",
                "execution_superseded",
                "revision_requested",
            }
        ):
            projected = copy.deepcopy(interaction)
            projected["projected_agent_task_id"] = agent_task["id"]
            projected["effect_authority"] = "agent_task"
            projected_interactions.append(projected)
        else:
            retained_interactions.append(interaction)
    plan["effective_interaction_commands"] = retained_interactions
    if projected_interactions:
        plan["projected_interaction_commands"] = [
            *(plan.get("projected_interaction_commands") or []),
            *projected_interactions,
        ]

    task["execution_projection"] = {
        "path": "agent_task",
        "agent_task_id": agent_task["id"],
        "goal_id": goal_id or None,
        "goal_command_id": command_id,
        "command_type": command.get("command_type"),
        "execution_status": agent_task.get("status"),
        "based_on_revision": command.get("based_on_revision"),
    }
    agent_task["source_goal_command_id"] = command_id
    agent_task["absorbed_source_goal_ids"] = _unique([
        *agent_task.get("absorbed_source_goal_ids", []),
        *([goal_id] if goal_id else []),
    ])
    matching_goal = next(
        (
            goal
            for goal in goals
            if isinstance(goal, dict)
            and str(goal.get("id") or "") == goal_id
        ),
        None,
    )
    if isinstance(matching_goal, dict):
        binding = (
            matching_goal.get("execution_binding")
            if isinstance(matching_goal.get("execution_binding"), dict)
            else {}
        )
        binding.update({
            "status": "projected_to_agent_task",
            "effect_authority": "agent_task",
            "agent_task_id": agent_task["id"],
        })
        matching_goal["execution_binding"] = binding
    meta["goal_execution_projection"] = {
        "outcome": "projected_to_agent_task",
        "task_id": task_id,
        "agent_task_id": agent_task["id"],
        "goal_id": goal_id or None,
        "goal_command_id": command_id,
        "effect_authority": "agent_task",
    }


_INTERNAL_CONTROL_INTERACTION_TYPES = {
    "task_projection_pending",
    "requirements_already_recorded",
}

_CONDITIONAL_CONTROL_INTERACTION_TYPES = {
    "no_executable_agent",
    "requirements_unresolved",
    "capability_unavailable",
    "missing_context",
    "clarification",
    "confirmation_required",
    "authorization_required",
}


def _arbitrate_goal_interactions(
    *,
    message: ChatMessage,
    intent_result: IntentResult,
    goal_result: dict[str, Any],
    recent_decisions: list[dict[str, Any]],
    meta: dict[str, Any],
) -> None:
    """Keep Goal control-plane diagnostics separate from outbound IM replies."""

    plan = goal_result.get("actionPlan") or goal_result.get("action_plan")
    if not isinstance(plan, dict):
        return
    interactions = [
        item
        for item in plan.get("effective_interaction_commands") or []
        if isinstance(item, dict)
    ]
    if not interactions:
        return

    text = str(message.text or "").strip()
    state_inquiry = is_internal_work_state_inquiry_text(text)
    goal_inquiry = is_goal_inquiry_text(text)
    explicit_owner = is_explicit_ownership_request_text(text)
    explicit_agent = has_explicit_agent_handoff(text)
    active_goal_instruction = any(
        act.link_type == "goal"
        and act.act_type in {
            "request",
            "refine",
            "correct",
            "cancel",
            "confirm",
            "approve",
        }
        and act.operation not in {"none", "reference"}
        for act in intent_result.message_acts
    )
    act_requests_execution = any(
        act.link_type == "goal"
        and act.operation not in {"none", "reference"}
        and (
            act.act_type in {"confirm", "approve"}
            or (
                act.act_type in {"request", "refine", "correct"}
                and act.semantic_kind != "informational_query"
            )
        )
        for act in intent_result.message_acts
    )
    # A Goal diagnostic creates an IM response obligation only when the typed
    # execution contract says that Agent execution was actually requested.
    # Merely refining an existing Goal (for example answering a scope
    # clarification) may change state, but must not resurrect a generic
    # capability question.  Ownership/state inquiries remain independently
    # answerable below.
    active_execution_instruction = bool(
        intent_result.execution_decision.action == "execute_agent"
        and act_requests_execution
    )
    accepted: list[dict[str, Any]] = []
    suppressed: list[dict[str, Any]] = []
    verdicts: list[dict[str, Any]] = []

    for interaction in interactions:
        interaction_type = str(interaction.get("interaction_type") or "")
        goal_id = str(interaction.get("goal_id") or "")
        content = str(interaction.get("content") or "").strip()
        obligation = "goal_execution_feedback"
        allowed = True
        if interaction_type in _INTERNAL_CONTROL_INTERACTION_TYPES:
            allowed = state_inquiry
            obligation = "explicit_control_plane_inquiry" if allowed else "none"
        elif interaction_type == "no_executable_agent":
            allowed = bool(
                state_inquiry
                or goal_inquiry
                or explicit_agent
                or explicit_owner
                or active_execution_instruction
            )
            obligation = "explicit_capability_or_execution_request" if allowed else "none"
        elif interaction_type == "ownership_gap":
            allowed = bool(explicit_owner or goal_inquiry)
            obligation = "explicit_ownership_request" if allowed else "none"
        elif interaction_type in {"confirmation_required", "authorization_required"}:
            # A corrective/cancellation update to an already proposed
            # privileged Goal is not a fresh request to execute that Goal.
            # Asking for authorization again on messages such as “先别全发”
            # reverses the user's safety correction and creates noisy IM
            # replies.  Authorization interactions require an execution
            # instruction (or an explicit inquiry), not merely any Goal edit.
            allowed = bool(
                state_inquiry
                or goal_inquiry
                or explicit_agent
                or active_execution_instruction
            )
            obligation = "blocking_reply_to_execution_request" if allowed else "none"
        elif interaction_type in _CONDITIONAL_CONTROL_INTERACTION_TYPES:
            allowed = bool(
                state_inquiry
                or goal_inquiry
                or explicit_agent
                or explicit_owner
                or active_execution_instruction
                # A material change to an already executable Goal may make an
                # Agent capability disappear.  That regression is actionable
                # feedback.  By contrast ``requirements_unresolved`` on a
                # normal human fact refinement is generic control-plane state
                # and remains silent unless execution was actually requested.
                or (
                    interaction_type == "capability_unavailable"
                    and active_goal_instruction
                )
            )
            obligation = "blocking_reply_to_explicit_request" if allowed else "none"
        elif interaction_type in {"direct_answer", "goal_diagnosis_answer"}:
            obligation = "explicit_answer_request"

        fingerprint = _goal_intervention_fingerprint(
            goal_id=goal_id,
            interaction_type=interaction_type,
            content=content,
            semantic_key=str(
                interaction.get("semantic_intervention_key") or ""
            ),
        )
        duplicate = bool(
            allowed
            and _recent_goal_intervention_matches(
                recent_decisions,
                goal_id=goal_id,
                interaction_type=interaction_type,
                fingerprint=fingerprint,
                content=content,
            )
        )
        # Persist the semantic key even when the command is suppressed so UI,
        # evaluator and replay diagnostics can prove which earlier effect
        # closed the obligation.
        meta.setdefault("intervention_fingerprint", fingerprint)
        if allowed and not duplicate:
            effective = copy.deepcopy(interaction)
            effective["response_obligation"] = obligation
            effective["intervention_fingerprint"] = fingerprint
            accepted.append(effective)
            verdicts.append({
                "interactionId": interaction.get("id"),
                "interactionType": interaction_type,
                "verdict": "allow",
                "obligation": obligation,
                "fingerprint": fingerprint,
            })
            continue

        reason = (
            "duplicate_intervention_for_goal"
            if duplicate
            else "internal_control_state_without_user_inquiry"
            if interaction_type in _INTERNAL_CONTROL_INTERACTION_TYPES
            else "no_response_obligation"
        )
        suppressed.append({
            "id": interaction.get("id"),
            "goal_id": goal_id,
            "based_on_revision": interaction.get("based_on_revision"),
            "reason": reason,
            "interaction_type": interaction_type,
        })
        verdicts.append({
            "interactionId": interaction.get("id"),
            "interactionType": interaction_type,
            "verdict": "suppress",
            "obligation": obligation,
            "reason": reason,
            "fingerprint": fingerprint,
        })

    plan["effective_interaction_commands"] = accepted
    plan["suppressed_commands"] = [
        *(plan.get("suppressed_commands") or []),
        *suppressed,
    ]
    meta["goal_intervention_policy"] = {
        "allowed": len(accepted),
        "suppressed": len(suppressed),
        "verdicts": verdicts,
    }
    if suppressed:
        previous_override = str(meta.get("decision_override") or "").strip()
        override = "goal_interaction_obligation_filtered"
        meta["decision_override_chain"] = _unique([
            *(meta.get("decision_override_chain") or []),
            *([previous_override] if previous_override else []),
            override,
        ])
        if not accepted:
            meta["decision_override"] = override


def _goal_intervention_fingerprint(
    *,
    goal_id: str,
    interaction_type: str,
    content: str,
    semantic_key: str = "",
) -> str:
    normalized_content = normalize_semantic_text(content)
    canonical_semantic_key = str(semantic_key or "").strip().casefold()
    material = "|".join(
        [
            "typed_obligation",
            interaction_type or "interaction",
            canonical_semantic_key,
        ]
        if canonical_semantic_key
        else [
            goal_id or "conversation",
            interaction_type or "interaction",
            normalized_content,
        ]
    )
    return uuid.uuid5(uuid.NAMESPACE_URL, material).hex[:20]


def _recent_goal_intervention_matches(
    recent_decisions: list[dict[str, Any]],
    *,
    goal_id: str,
    interaction_type: str,
    fingerprint: str,
    content: str,
) -> bool:
    normalized_content = normalize_semantic_text(content)
    repeat_sensitive_types = {
        "ownership_gap",
        "no_executable_agent",
        "task_projection_pending",
        "confirmation_required",
        "authorization_required",
    }
    for decision in recent_decisions[-20:]:
        if not isinstance(decision, dict):
            continue
        if str(decision.get("intervention_fingerprint") or "") == fingerprint:
            return True
        if interaction_type != str(decision.get("interaction_type") or ""):
            continue
        decision_goal_ids = {
            str(value)
            for value in decision.get("goal_ids") or []
            if value
        }
        if goal_id and goal_id not in decision_goal_ids:
            continue
        if interaction_type in repeat_sensitive_types:
            return True
        if normalize_semantic_text(str(decision.get("message_draft") or "")) == normalized_content:
            return True
    return False


def _project_goal_action_plan(
    *,
    decision: dict[str, Any],
    llm_call: dict[str, Any],
    goal_result: dict[str, Any],
) -> None:
    """Make the effective legacy decision reflect the authoritative ActionPlan.

    The task-intent decision remains available in ``model_*`` fields for audit.
    Existing UI and integrations historically read the flattened decision, so a
    valid Goal interaction must not continue to look like ``silence/ignore``.
    """
    plan = goal_result.get("actionPlan") or goal_result.get("action_plan")
    if not isinstance(plan, dict):
        return
    executions = [
        item
        for item in plan.get("effective_execution_commands") or []
        if isinstance(item, dict)
    ]
    interactions = [
        item
        for item in plan.get("effective_interaction_commands") or []
        if isinstance(item, dict)
    ]
    planning_requests = [
        item
        for item in plan.get("effective_planning_requests") or []
        if isinstance(item, dict)
    ]
    policy_owned_interaction = bool(
        interactions
        and not executions
        and not planning_requests
        and str(llm_call.get("action_authority") or "")
        == "deterministic_policy"
        and str(decision.get("action") or "")
        in {
            "answer",
            "direct_answer",
            "ask_clarification",
            "group_sync",
            "risk_reminder",
            "reply",
            "sync",
        }
        and str(decision.get("external_action") or "")
        in {"group_message", "private_message"}
        and bool(str(decision.get("message_draft") or "").strip())
    )
    if policy_owned_interaction:
        # Policy Compiler has already consumed the typed obligation and
        # produced the single allowed IM effect.  Goal orchestration may carry
        # a parallel diagnostic interaction, but it must not replace the
        # verified action/message or emit a second Relay item.
        projected = []
        for interaction in plan.get("effective_interaction_commands") or []:
            if not isinstance(interaction, dict):
                continue
            item = copy.deepcopy(interaction)
            item["effect_authority"] = "policy_verdict"
            item["projected_policy_action"] = decision.get("action")
            projected.append(item)
        plan["effective_interaction_commands"] = []
        if projected:
            plan["projected_interaction_commands"] = [
                *(plan.get("projected_interaction_commands") or []),
                *projected,
            ]
        summary = (
            "Goal interaction projected to the deterministic PolicyVerdict; "
            "Policy Compiler remains the sole outbound IM authority."
        )
        decision["goal_action_summary"] = summary
        decision["goal_interaction_projected_to_policy"] = True
        decision["goal_projection_applied"] = False
        llm_call.update({
            "goal_action_summary": summary,
            "goal_interaction_projected_to_policy": True,
            "goal_projection_applied": False,
            "gm_action": decision.get("action"),
            "effective_action": decision.get("effective_action")
            or decision.get("action"),
            "external_action": decision.get("external_action"),
            "effective_external_action": decision.get(
                "effective_external_action"
            ) or decision.get("external_action"),
            "should_speak": bool(decision.get("should_speak")),
            "message_draft": decision.get("message_draft"),
            "gm_reason": decision.get("reason"),
            "gm_reason_codes": list(decision.get("reason_codes") or []),
        })
        return
    if not executions and not interactions and not planning_requests:
        if decision.get("goal_projection_applied"):
            suppressed_model_interaction = bool(
                plan.get("suppressed_commands")
                and decision.get("model_action") in {
                    "ask_clarification",
                    "risk_reminder",
                    "answer",
                    "reply",
                    "sync",
                    "suggest_agent_task",
                }
            )
            decision.update({
                "action": (
                    "silence"
                    if suppressed_model_interaction
                    else decision.get("model_action") or "silence"
                ),
                "effective_action": (
                    "silence"
                    if suppressed_model_interaction
                    else decision.get("model_action") or "silence"
                ),
                "external_action": (
                    "none"
                    if suppressed_model_interaction
                    else decision.get("model_external_action") or "none"
                ),
                "effective_external_action": (
                    "none"
                    if suppressed_model_interaction
                    else decision.get("model_external_action") or "none"
                ),
                "internal_policy": (
                    "observe"
                    if suppressed_model_interaction
                    else decision.get("model_internal_policy") or "ignore"
                ),
                "effective_internal_policy": (
                    "observe"
                    if suppressed_model_interaction
                    else decision.get("model_internal_policy") or "ignore"
                ),
                "state_effect": decision.get("model_state_effect") or "none",
                "should_speak": (
                    False
                    if suppressed_model_interaction
                    else bool(decision.get("model_should_speak"))
                ),
                "target_scope": (
                    decision.get("model_target_scope") or "agent_only"
                ),
                "message_draft": (
                    None
                    if suppressed_model_interaction
                    else decision.get("model_message_draft")
                ),
                "reason": decision.get("model_reason") or "",
                "reason_codes": list(
                    decision.get("model_reason_codes") or []
                ),
                "confidence": float(
                    decision.get("model_confidence") or 0
                ),
                "decision_override": "goal_action_plan_suppressed_in_batch",
                "decision_override_chain": _unique([
                    *(decision.get("decision_override_chain") or []),
                    "goal_action_plan_suppressed_in_batch",
                ]),
                "interaction_type": None,
                "execution_command_types": [],
                "planning_request_types": [],
                "goal_effect_type": "suppressed",
                "goal_action_summary": (
                    "ActionPlan commands were superseded by a later message "
                    "in the same batch."
                ),
                "goal_projection_applied": False,
            })
            llm_call.update({
                "gm_action": decision["action"],
                "effective_action": decision["effective_action"],
                "external_action": decision["external_action"],
                "effective_external_action": decision[
                    "effective_external_action"
                ],
                "internal_policy": decision["internal_policy"],
                "effective_internal_policy": decision[
                    "effective_internal_policy"
                ],
                "should_speak": decision["should_speak"],
                "message_draft": decision["message_draft"],
                "gm_reason": decision["reason"],
                "gm_reason_codes": list(decision["reason_codes"]),
                "decision_override": decision["decision_override"],
                "decision_override_chain": list(
                    decision["decision_override_chain"]
                ),
                "interaction_type": None,
                "execution_command_types": [],
                "planning_request_types": [],
                "goal_effect_type": "suppressed",
                "goal_action_summary": decision["goal_action_summary"],
                "goal_projection_applied": False,
            })
        return

    if (
        str(decision.get("action") or "")
        in {"create_agent_task", "suggest_agent_task"}
        and str(decision.get("external_action") or "")
        in {"dispatch_agent", "suggest_agent"}
        and (executions or planning_requests)
        and llm_call.get("agent_task_id")
    ):
        # Task policy and Goal orchestration may legitimately emit concurrent
        # commands for different work identities in one IM message.  Keep the
        # formal task decision as the flattened/user-facing primary result;
        # ActionPlan still retains and dispatches every Goal command.  The old
        # last-command-wins projection hid the primary task and made the UI look
        # as if only the final schedule action had been recognized.
        command_types = [
            str(item.get("command_type") or "execute_goal")
            for item in executions
        ]
        command_ids = [
            str(item.get("id") or "")
            for item in executions
            if item.get("id")
        ]
        planning_types = [
            str(item.get("request_type") or "create_multi_agent_plan")
            for item in planning_requests
        ]
        summary = (
            "Formal task action preserved alongside Goal ActionPlan; "
            f"{len(executions)} execution command(s), "
            f"{len(interactions)} interaction command(s), "
            f"{len(planning_requests)} planning request(s)."
        )
        override = "formal_task_action_preserved_alongside_goal_plan"
        decision["decision_override_chain"] = _unique([
            *(decision.get("decision_override_chain") or []),
            override,
        ])
        decision["goal_action_summary"] = summary
        decision["goal_action_concurrent"] = True
        decision["execution_command_types"] = command_types
        decision["execution_command_ids"] = command_ids
        decision["planning_request_types"] = planning_types
        interaction_message = _aggregate_effective_goal_interactions(
            interactions
        )
        if interaction_message:
            decision["should_speak"] = True
            decision["target_scope"] = "group"
            decision["message_draft"] = interaction_message
        llm_call.update({
            "goal_action_summary": summary,
            "goal_action_concurrent": True,
            "execution_command_types": command_types,
            "execution_command_ids": command_ids,
            "planning_request_types": planning_types,
            "should_speak": bool(decision.get("should_speak")),
            "message_draft": decision.get("message_draft"),
            "decision_override_chain": list(
                decision["decision_override_chain"]
            ),
        })
        return

    command_types = [
        str(item.get("command_type") or "execute_goal")
        for item in executions
    ]
    command_ids = [
        str(item.get("id") or "")
        for item in executions
        if item.get("id")
    ]
    interaction_types = [
        str(item.get("interaction_type") or "goal_interaction")
        for item in interactions
    ]
    planning_request_types = [
        str(item.get("request_type") or "create_multi_agent_plan")
        for item in planning_requests
    ]
    effective_action = (
        command_types[-1]
        if command_types
        else "create_agent_task"
        if planning_requests
        else "risk_reminder"
        if interaction_types[-1] == "ownership_gap"
        else {
            "requirements_unresolved": "ask_clarification",
            "clarification": "ask_clarification",
            "confirmation_required": "ask_clarification",
            "authorization_required": "ask_clarification",
        }.get(interaction_types[-1], interaction_types[-1])
    )
    if planning_requests:
        external_action = "dispatch_agent"
        internal_policy = "dispatch_agent"
    elif executions:
        control_only = command_types[-1] in {
            "cancel_execution",
            "suspend_execution",
        }
        external_action = (
            "none"
            if control_only
            else "dispatch_agent"
        )
        internal_policy = (
            "observe"
            if control_only
            else "update_execution"
            if command_types[-1] in {
                "revise_execution",
                "amend_execution",
            }
            else "dispatch_agent"
        )
    else:
        external_action = "group_message"
        internal_policy = {
            "clarification": "clarify",
            "confirmation_required": "await_confirmation",
            "authorization_required": "await_confirmation",
            "ownership_gap": "remind",
            "blocked": "remind",
            "failed": "remind",
        }.get(interaction_types[-1], "sync")

    message_draft = _aggregate_effective_goal_interactions(interactions)
    pre_projection_action = str(decision.get("action") or "")
    pre_projection_message = str(decision.get("message_draft") or "").strip()
    pre_projection_reason = str(decision.get("reason") or "").strip()
    pre_projection_reason_codes = list(decision.get("reason_codes") or [])
    pre_projection_override = str(
        decision.get("decision_override") or ""
    ).strip()
    preserve_risk_message = bool(
        pre_projection_action == "risk_reminder"
        and pre_projection_message
        and not executions
    )
    decision.setdefault(
        "model_state_effect",
        decision.get("state_effect") or "none",
    )
    decision.setdefault(
        "model_target_scope",
        decision.get("target_scope") or "agent_only",
    )
    decision.setdefault("model_message_draft", decision.get("message_draft"))
    decision.setdefault("model_reason", str(decision.get("reason") or "").strip())
    decision.setdefault(
        "model_reason_codes",
        list(decision.get("reason_codes") or []),
    )
    decision.setdefault(
        "model_confidence",
        float(decision.get("confidence") or 0),
    )
    original_reason = str(decision.get("model_reason") or "").strip()
    original_reason_codes = list(decision.get("model_reason_codes") or [])
    owner_resolved_by_agent_match = bool(
        executions
        and "missing_owner" in set(original_reason_codes)
        and all(
            str(item.get("command_type") or "") == "invoke_agent"
            and str(item.get("effect_level") or "") == "read_only"
            and isinstance(item.get("executor"), dict)
            and str((item.get("executor") or {}).get("id") or "").strip()
            for item in executions
        )
    )
    override = "goal_action_plan_authoritative"
    summary = (
        f"ActionPlan selected {effective_action}; "
        f"{len(executions)} execution command(s), "
        f"{len(interactions)} interaction command(s), "
        f"{len(planning_requests)} planning request(s)."
    )
    non_effective_model_reason_codes = {
        "social_or_non_task",
        "joke_or_banter",
        "acknowledgement_only",
        "no_state_change",
    }
    if owner_resolved_by_agent_match:
        non_effective_model_reason_codes.add("missing_owner")
    reason_codes = [
        code
        for code in original_reason_codes
        if code not in non_effective_model_reason_codes
    ]
    reason_codes = _unique([
        *reason_codes,
        *(pre_projection_reason_codes if preserve_risk_message else []),
        "goal_action_plan",
        *interaction_types,
        *command_types,
        *planning_request_types,
        *(
            ["owner_resolved_by_capability_match"]
            if owner_resolved_by_agent_match
            else []
        ),
    ])
    if preserve_risk_message:
        external_action = "group_message"
        internal_policy = "remind"
        message_draft = pre_projection_message
        if interactions:
            # A deterministic safety reminder outranks a generic clarification
            # generated for the same Goal revision.  Keep one IM response and
            # make the ActionPlan itself describe the effective response, so
            # downstream relays do not resurrect the lower-priority text.
            interactions[-1]["interaction_type"] = "ownership_gap"
            interactions[-1]["content"] = pre_projection_message
            interaction_types[-1] = "ownership_gap"
        if not planning_requests:
            effective_action = "risk_reminder"

    decision.update({
        "model_reason": original_reason,
        "model_reason_codes": original_reason_codes,
        "action": effective_action,
        "effective_action": effective_action,
        "external_action": external_action,
        "effective_external_action": external_action,
        "internal_policy": internal_policy,
        "effective_internal_policy": internal_policy,
        "state_effect": "update_goal",
        "should_speak": bool(interactions) or preserve_risk_message,
        "target_scope": (
            interactions[-1].get("target_scope") or "group"
            if interactions
            else "group"
            if preserve_risk_message
            else "agent_only"
        ),
        "message_draft": message_draft,
        "reason": (
            f"{summary} Preserved concurrent risk reminder: "
            f"{pre_projection_reason}"
            if preserve_risk_message
            else summary
        ),
        "reason_codes": reason_codes,
        "confidence": max(float(decision.get("confidence") or 0), 0.99),
        "decision_override": override,
        "decision_override_chain": _unique([
            *(decision.get("decision_override_chain") or []),
            *([pre_projection_override] if pre_projection_override else []),
            override,
        ]),
        "action_plan_id": plan.get("id"),
        "goal_ids": list(plan.get("goal_ids") or []),
        "interaction_type": interaction_types[-1] if interaction_types else None,
        "execution_command_types": command_types,
        "execution_command_ids": command_ids,
        "planning_request_types": planning_request_types,
        "goal_effect_type": effective_action,
        "goal_action_summary": summary,
        "goal_projection_applied": True,
    })
    llm_call.update({
        "gm_action": effective_action,
        "effective_action": effective_action,
        "external_action": external_action,
        "effective_external_action": external_action,
        "internal_policy": internal_policy,
        "effective_internal_policy": internal_policy,
        "should_speak": bool(interactions) or preserve_risk_message,
        "message_draft": message_draft,
        "gm_reason": decision["reason"],
        "gm_reason_codes": reason_codes,
        "decision_override": override,
        "decision_override_chain": list(decision["decision_override_chain"]),
        "action_plan_id": plan.get("id"),
        "goal_ids": list(plan.get("goal_ids") or []),
        "interaction_type": interaction_types[-1] if interaction_types else None,
        "execution_command_types": command_types,
        "execution_command_ids": command_ids,
        "planning_request_types": planning_request_types,
        "goal_effect_type": effective_action,
        "goal_action_summary": summary,
        "goal_projection_applied": True,
    })


def _aggregate_effective_goal_interactions(
    interactions: list[dict[str, Any]],
) -> str | None:
    contents = _unique([
        str(item.get("content") or "").strip()
        for item in interactions
        if isinstance(item, dict) and str(item.get("content") or "").strip()
    ])
    if not contents:
        return None
    goal_ids = {
        str(item.get("goal_id") or "")
        for item in interactions
        if isinstance(item, dict) and str(item.get("goal_id") or "").strip()
    }
    if len(contents) == 1 or len(goal_ids) <= 1:
        return contents[-1]
    return (
        f"已处理本条消息中的 {len(contents)} 项事项：\n"
        + "\n".join(f"- {content}" for content in contents)
    )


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
        "execution_plan": "constraints",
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
    "execution_plan": "用户执行计划",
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
        "accountable_owner",
        "accountable_owner_source",
        "execution_owner",
        "execution_owner_source",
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

    before_plan = None if task_created else before.get("user_execution_plan")
    after_plan = after.get("user_execution_plan")
    if before_plan != after_plan:
        changes.append(
            _change_item("execution_plan", before_plan, after_plan, "set")
        )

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
    if event.task_description.user_execution_plan is not None:
        changes.append(_change_item(
            "execution_plan",
            None,
            event.task_description.user_execution_plan.model_dump(),
            "propose",
        ))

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
        "user_execution_plan": event.get("user_execution_plan"),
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
    if isinstance(description.get("user_execution_plan"), dict):
        compact["user_execution_plan"] = description["user_execution_plan"]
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


def _verified_formation_observation_indexes(meta: dict[str, Any]) -> set[int]:
    """Return the one formation-evidence source for the active contract."""

    if str(meta.get("semantic_contract_version") or "").startswith("5."):
        source = [
            item.get("source_delta_index")
            for item in (
                (meta.get("mutation_authorization") or {}).get(
                    "commands", []
                )
            )
            if isinstance(item, dict)
            and item.get("formation_signal") == "task_confirmed"
            and item.get("execution_commitment_verdict") == "accepted"
        ]
    else:
        source = (meta.get("cross_contract_confirmation") or {}).get(
            "event_indexes"
        ) or []
    return {int(value) for value in source if isinstance(value, int)}


def _mutation_command_for_event(
    meta: dict[str, Any],
    event_index: int,
) -> dict[str, Any] | None:
    """Return the native authorization verdict for one compatibility event."""

    authorization = meta.get("mutation_authorization")
    if not isinstance(authorization, dict):
        return None
    matches = [
        item
        for item in authorization.get("commands") or []
        if isinstance(item, dict)
        and item.get("source_delta_index") == event_index
    ]
    return matches[0] if len(matches) == 1 else None


def _state_effect_for_event(
    meta: dict[str, Any],
    event_index: int,
) -> dict[str, Any] | None:
    """Return one deterministic persistence effect for a TaskDelta index."""

    plan = meta.get("state_effect_plan")
    if not isinstance(plan, dict):
        return None
    matches = [
        item
        for item in plan.get("effects") or []
        if isinstance(item, dict)
        and item.get("sourceDeltaIndex") == event_index
    ]
    return matches[0] if len(matches) == 1 else None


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


def _new_intent_conflicts_with_candidate(
    candidate: dict[str, Any],
    message: ChatMessage,
    event: TaskEvent,
) -> bool:
    """Keep LLM-carried evidence from collapsing different task identities."""
    if event.link_type != "new_intent":
        return False
    raw_event = candidate.get("event") if isinstance(candidate.get("event"), dict) else {}
    description = _event_record_description(raw_event)
    candidate_origin = str(
        candidate.get("origin_message_id")
        or candidate.get("message_id")
        or ""
    ).strip()
    candidate_title = _normalize_title(description.get("title", ""))
    incoming_title = _normalize_title(event.task_title)
    if candidate_origin == message.id:
        # Exact duplicates from this message have already been handled by the
        # engine's same-message coalescer. Related sibling titles (for example
        # an incident report and a repair plan) are independent identities.
        if candidate_title and incoming_title and candidate_title != incoming_title:
            return True
        candidate_owner = str(description.get("owner") or "").strip()
        incoming_owner = str(event.owner or "").strip()
        if candidate_owner and incoming_owner and candidate_owner != incoming_owner:
            return True
    candidate_text = " ".join([
        str(description.get("title") or ""),
        str(description.get("objective") or ""),
        str(description.get("deliverable") or ""),
        *[str(item) for item in description.get("scope") or []],
    ])
    incoming_text = " ".join([
        str(message.text or ""),
        str(event.task_title or ""),
        str(event.task_description.objective or ""),
        str(event.task_description.deliverable or ""),
        *event.task_description.scope,
    ])
    candidate_domains = classify_work_domains(candidate_text, profile="all")
    message_domains = classify_work_domains(message.text, profile="all")
    incoming_domains = classify_work_domains(incoming_text, profile="all")
    if candidate_domains and message_domains and candidate_domains.isdisjoint(message_domains):
        return True
    explicit_bundle = bool(
        "cross_scope_bundle" in set(event.reason_codes)
        or looks_like_composite_bundle(
            incoming_text,
            domains=incoming_domains,
        )
    )
    candidate_is_bundle = looks_like_composite_bundle(
        candidate_text,
        domains=candidate_domains,
    )
    candidate_title_domains = classify_work_domains(
        str(description.get("title") or ""),
        profile="all",
    )
    incoming_title_domains = classify_work_domains(
        str(event.task_title or ""),
        profile="all",
    )
    if (
        explicit_bundle
        and len(incoming_domains) >= 3
        and candidate_title_domains
        and incoming_title_domains
        and (
            candidate_title_domains.isdisjoint(incoming_title_domains)
            or (
                "cutover" in incoming_title_domains
                and "cutover" not in candidate_title_domains
                and len(incoming_domains - candidate_domains) >= 2
            )
        )
    ):
        # Shared evidence is not shared identity.  A composite "上线包" can
        # legitimately cite the earlier contract lookup, but must not inherit
        # that lookup's title/deliverable merely because both mention a date.
        return True
    return bool(
        explicit_bundle
        and len(incoming_domains) >= 3
        and len(incoming_domains - candidate_domains) >= 2
        and not candidate_is_bundle
    )

def _composite_bundle_absorption_reasons(
    candidate: dict[str, Any],
    event: TaskEvent,
) -> list[str]:
    """Recognize a pending child track covered by a committed bundle task.

    Composite tasks intentionally have a different title and broader identity
    than their component candidates, so ordinary title-based matching rejects
    them. Absorption requires a substantive child, a multi-domain parent that
    covers its domain, and an explicit reference to the child's origin. Batch-
    wide evidence overlap is deliberately insufficient because every event in
    a micro-batch may cite the same context window.
    """
    raw_event = candidate.get("event")
    if (
        not isinstance(raw_event, dict)
        or not _has_substantive_task_content(raw_event)
    ):
        return []
    description = _event_record_description(raw_event)
    candidate_text = " ".join([
        str(description.get("title") or ""),
        str(description.get("objective") or ""),
        str(description.get("deliverable") or ""),
        *[str(item) for item in description.get("scope") or []],
    ])
    bundle_description = event.task_description
    bundle_text = " ".join([
        str(event.task_title or ""),
        str(bundle_description.objective or ""),
        str(bundle_description.deliverable or ""),
        *[str(item) for item in bundle_description.scope],
        *[str(item) for item in bundle_description.constraints],
        *[str(item) for item in bundle_description.acceptance_criteria],
        *[str(item) for item in bundle_description.execution_steps],
    ])
    bundle_domains = classify_work_domains(bundle_text, profile="bundle")
    candidate_domains = classify_work_domains(candidate_text, profile="bundle")
    if (
        not looks_like_composite_bundle(bundle_text, domains=bundle_domains)
        or not candidate_domains
        or not candidate_domains.intersection(bundle_domains)
        or len(candidate_domains - bundle_domains) > 1
    ):
        return []

    bundle_evidence = set(event.evidence_message_ids)
    candidate_origin = str(
        candidate.get("origin_message_id")
        or candidate.get("message_id")
        or ""
    ).strip()
    if not candidate_origin or candidate_origin not in bundle_evidence:
        return []
    return [
        "composite_bundle_absorbs_child",
        "candidate_domain_subset",
        "references_candidate_origin",
    ]


def _has_substantive_task_content(event: TaskEvent | dict[str, Any]) -> bool:
    """Whether an event contains task state beyond a contextual title label."""
    raw = event.model_dump() if isinstance(event, TaskEvent) else event
    if not isinstance(raw, dict):
        return False
    description = _event_record_description(raw)
    if any(
        description.get(field_name) not in (None, "", [], {})
        for field_name in (
            "objective",
            "deliverable",
            "owner",
            "deadline",
            "user_execution_plan",
            *FACT_LIST_FIELDS,
        )
    ):
        return True
    return any(
        isinstance(item, dict)
        and item.get("field") in FACT_LIST_FIELDS
        and item.get("value") not in (None, "")
        for item in raw.get("field_mutations") or []
    )


def _has_task_identity_anchor(event: TaskEvent | dict[str, Any]) -> bool:
    raw = event.model_dump() if isinstance(event, TaskEvent) else event
    if not isinstance(raw, dict):
        return False
    description = _event_record_description(raw)
    return any(
        not _is_placeholder_task_text(description.get(field_name))
        for field_name in ("title", "objective", "deliverable")
    )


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
    candidate_origin = (
        candidate.get("origin_message_id")
        or candidate.get("message_id")
    )
    if candidate_origin in event_evidence:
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


def _candidate_match_reasons_establish_identity(
    event: TaskEvent,
    reasons: list[str],
) -> bool:
    """Separate task identity evidence from merely related conversation evidence.

    ``new_intent`` is the provider contract for a new task identity.  It may
    reuse a pending candidate only when the task title is semantically the same
    (or an explicit reference unexpectedly accompanies the event).  Shared
    evidence, people, owner, or deadline are useful ranking signals after
    identity is established, but cannot establish identity by themselves.
    Linked candidate/task events already carry an authoritative identity.
    """
    identity_reasons = {
        "link_id",
        "target_task_ref",
        "merged_task_ref",
        "same_title",
        "related_title",
    }
    return bool(identity_reasons & set(reasons))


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


def _candidate_is_bound_to_different_task(
    candidate: dict[str, Any],
    task_id: str,
) -> bool:
    """Protect a candidate's formal-task identity across multi-task updates."""

    bound_task_id = str(
        candidate.get("merged_task_id")
        or candidate.get("target_task_id")
        or ""
    ).strip()
    return bool(bound_task_id and bound_task_id != str(task_id or "").strip())


def _set_candidate_track_state(candidate: dict[str, Any], track_state: str) -> None:
    candidate["trackState"] = track_state
    candidate["track_state"] = track_state


def _apply_candidate_lifecycle(
    candidate: dict[str, Any],
    message: ChatMessage,
    event: TaskEvent,
    group_members: list[dict[str, Any]],
    *,
    authority_verified: bool | None = None,
) -> str | None:
    resolved_formation_signal = _resolve_formation_signal(event, message)
    directory_authority_verified = (
        authority_verified
        if authority_verified is not None
        else _author_can_form_task(
            message,
            event,
            event,
            group_members,
        )
    )
    # Model confidence is advisory, and a structurally valid provider response
    # can omit it and receive the audited conservative default (0.75).  Exact-ID
    # lifecycle decisions from an authority verified by the member directory
    # must therefore not depend on that self-reported score.  The legacy lane
    # may still rely on model-declared authority, but only with an explicit
    # cancellation code and the old high-confidence threshold.
    legacy_model_authority_verified = bool(
        authority_verified is None
        and
        "authorized_decision" in event.reason_codes
        and "explicit_cancellation" in event.reason_codes
        and event.confidence >= 0.9
    )
    authority_verified = bool(
        directory_authority_verified or legacy_model_authority_verified
    )
    lifecycle_text = " ".join([
        str(event.task_description.title or ""),
        str(event.task_description.objective or ""),
        str(event.task_description.deliverable or ""),
        *[str(item) for item in event.task_description.constraints],
        str(event.reason_summary or ""),
    ])
    if (
        event.event_type == "block"
        and event.link_type == "candidate"
        and event.link_id == candidate.get("id")
        and authority_verified
        and looks_like_task_deferral(lifecycle_text)
    ):
        candidate["deferred_at"] = _now_iso()
        candidate["deferred_by"] = message.author
        candidate["deferred_message_id"] = message.id
        candidate["deferred_reason"] = (
            event.reason_summary or "task execution explicitly deferred"
        )
        candidate["updated_at"] = _now_iso()
        candidate["last_event_type"] = "block"
        candidate["suggestion_ready"] = False
        candidate["dispatch_ready"] = False
        candidate["is_runnable"] = False
        _set_candidate_track_state(candidate, "deferred")
        return "mark_deferred"
    if (
        event.event_type == "unblock"
        and event.link_type == "candidate"
        and event.link_id == candidate.get("id")
        and authority_verified
        and candidate.get("deferred_at")
    ):
        for key in (
            "deferred_at",
            "deferred_by",
            "deferred_message_id",
            "deferred_reason",
        ):
            candidate.pop(key, None)
        candidate["updated_at"] = _now_iso()
        candidate["last_event_type"] = "unblock"
        _set_candidate_track_state(candidate, "pending_new_intent")
        return "mark_resumed"
    if not (
        event.event_type == "cancel"
        and event.link_type == "candidate"
        and event.link_id == candidate.get("id")
        # ``cancel`` already carries the terminal lifecycle meaning.  Some
        # providers correctly omit the redundant formation signal; use the
        # canonical resolver instead of coupling closure to duplicate output.
        and resolved_formation_signal == "task_rejected"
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
        if candidate.get("deferred_at"):
            return "deferred"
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


def _preserve_formal_task_scalar_boundary(
    merged_event: dict[str, Any],
    incoming_event: TaskEvent,
) -> dict[str, Any]:
    """Keep candidate facts/history without importing its scalar task identity."""

    merged = copy.deepcopy(merged_event)
    description = _event_record_description(merged)
    incoming_description = incoming_event.task_description
    scalar_fields = {
        "title": "title",
        "objective": "objective",
        "deliverable": "deliverable",
        "owner": "owner",
        "deadline": "deadline",
        "priority": "priority",
    }
    for field_name, affected_field in scalar_fields.items():
        incoming_value = getattr(incoming_description, field_name)
        if field_name == "title":
            # The title is structurally required even when it is not a delta.
            description[field_name] = incoming_value
        elif affected_field in incoming_event.affected_fields:
            description[field_name] = incoming_value
        else:
            description[field_name] = "normal" if field_name == "priority" else None
    incoming_scalar_deltas = {
        affected_field
        for affected_field in scalar_fields.values()
        if affected_field in incoming_event.affected_fields
    }
    merged["affected_fields"] = _unique([
        field
        for field in _list_value(merged.get("affected_fields"))
        if field not in scalar_fields.values() or field in incoming_scalar_deltas
    ])
    merged["task_description"] = description
    return merged


def _merge_candidate_event(
    existing_event: dict[str, Any],
    event: TaskEvent,
    message: ChatMessage | None = None,
    *,
    authority_verified: bool | None = None,
) -> dict[str, Any]:
    incoming = event.model_dump()
    merged = dict(existing_event)

    if incoming.get("event_type") == "create" or not merged.get("event_type"):
        merged["event_type"] = incoming.get("event_type")
    elif merged.get("event_type") != "create":
        merged["event_type"] = incoming.get("event_type") or merged.get("event_type")

    existing_description = _event_record_description(existing_event) if existing_event else {}
    incoming_description = _event_record_description(incoming)
    description = dict(existing_description)
    incoming_plan = incoming_description.get("user_execution_plan")
    required_reason_codes = {
        "objective": {"explicit_task_request"},
        "deliverable": {"explicit_deliverable"},
        "owner": {"explicit_owner", "authorized_decision", "agent_task_runnable"},
        "deadline": {"explicit_deadline", "authorized_decision"},
    }
    description.setdefault("title", incoming_description.get("title") or "未命名任务")
    reason_codes = set(event.reason_codes)
    incoming_bundle_text = " ".join([
        str(message.text if message is not None else ""),
        str(incoming_description.get("title") or ""),
        str(incoming_description.get("objective") or ""),
        str(incoming_description.get("deliverable") or ""),
        *[str(item) for item in incoming_description.get("scope") or []],
    ])
    incoming_bundle_domains = classify_work_domains(
        incoming_bundle_text,
        profile="bundle",
    )
    # The provider only observes semantic intent.  It cannot grant authority to
    # the speaker by emitting ``authorized_decision``.  Runtime merge paths
    # pass a directory-backed verdict here.  ``None`` retains compatibility for
    # isolated legacy callers while the native path remains fail-closed.
    effective_authority_verified = bool(
        authority_verified
        if authority_verified is not None
        else "authorized_decision" in reason_codes
    )
    authoritative_scope_reframe = bool(
        effective_authority_verified
        and "scope" in event.affected_fields
        and any(
            mutation.field == "scope"
            and mutation.operation in {"set", "supersede"}
            and mutation.value_mode == "exclusive"
            for mutation in event.field_mutations
        )
    )
    authoritative_plan_replacement = bool(
        effective_authority_verified
        and "explicit_execution_plan" in reason_codes
        and "execution_plan" in event.affected_fields
        and isinstance(incoming_plan, dict)
        and bool(incoming_plan.get("subtasks"))
        and message is not None
        and message_expresses_plan_replacement(message.text)
    )
    title_is_explicit_bundle_replacement = bool(
        "title" in event.affected_fields
        and (
            {"cross_scope_bundle", "explicit_task_request"}.issubset(reason_codes)
            or looks_like_composite_bundle(
                incoming_bundle_text,
                domains=incoming_bundle_domains,
            )
        )
    )
    if (
        incoming_description.get("title")
        and title_is_explicit_bundle_replacement
    ):
        description["title"] = incoming_description["title"]

    for field_name in ["objective", "deliverable", "owner", "deadline"]:
        has_explicit_reason = bool(required_reason_codes[field_name] & set(event.reason_codes))
        if authoritative_scope_reframe and field_name in {
            "objective",
            "deliverable",
        }:
            # An authorized exclusive scope pivot defines a new objective and
            # output even when the provider omitted the redundant
            # explicit_task_request / explicit_deliverable reason code.
            has_explicit_reason = True
        message_grounded = bool(
            message is not None
            and field_name == "deliverable"
            and scalar_is_grounded(
                incoming_description.get(field_name),
                message.text,
            )
        )
        should_apply = not description.get(field_name) or (
            field_name in event.affected_fields
            and (has_explicit_reason or message_grounded)
        )
        if incoming_description.get(field_name) and should_apply:
            description[field_name] = incoming_description[field_name]
        else:
            description.setdefault(field_name, None)
    if (
        authoritative_scope_reframe
        and not incoming_description.get("owner")
        and str(description.get("owner") or "").endswith("Agent")
    ):
        # Agent suitability is not monotonic across an exclusive reframe.  A
        # WritingAgent assigned to the cancelled customer-notice phase, for
        # example, must not remain owner of an internal risk/test gate.
        description["owner"] = None
    if "priority" in event.affected_fields:
        description["priority"] = incoming_description.get("priority") or description.get("priority") or "normal"
    else:
        description.setdefault("priority", "normal")
    for field_name in [
        "participants", "scope", "inputs", "execution_steps", "acceptance_criteria",
        "constraints", "dependencies", "risks",
    ]:
        if authoritative_plan_replacement and field_name == "execution_steps":
            description[field_name] = _unique(
                _list_value(incoming_description.get(field_name))
            )
        else:
            description[field_name] = _unique([
                *_list_value(existing_description.get(field_name)),
                *_list_value(incoming_description.get(field_name)),
            ])
    authorized_system_planning = (
        "system_planning_requested" in set(event.reason_codes)
        and effective_authority_verified
    )
    if authorized_system_planning:
        # System planning delegates execution topology; it does not erase an
        # already grounded human accountability owner.  Only a model-inferred
        # Agent owner is cleared here so the planner can choose executors.
        if not description.get("owner") or str(
            description.get("owner") or ""
        ).endswith("Agent"):
            description["owner"] = None
        description["user_execution_plan"] = None
    elif incoming_plan is not None and "execution_plan" in event.affected_fields:
        description["user_execution_plan"] = incoming_plan
    else:
        description["user_execution_plan"] = existing_description.get("user_execution_plan")
    merged["task_description"] = description

    merged["operation"] = incoming.get("operation") or merged.get("operation") or "propose_update"
    incoming_task_kind = str(incoming.get("task_kind") or "general")
    if incoming_task_kind != "general" or not merged.get("task_kind"):
        merged["task_kind"] = incoming_task_kind
    else:
        merged.setdefault("task_kind", "general")
    merged["required_capabilities"] = _unique([
        *_list_value(merged.get("required_capabilities")),
        *_list_value(incoming.get("required_capabilities")),
    ])
    existing_relation = str(merged.get("work_relation") or "same_work")
    incoming_relation = str(incoming.get("work_relation") or "same_work")
    # Updates to an exact child Candidate normally use same_work. Preserve its
    # established parent lineage unless the typed contract explicitly moves it
    # to another child parent or declares a fresh independent identity.
    if existing_relation == "child_work" and incoming_relation == "same_work":
        pass
    else:
        merged["work_relation"] = incoming_relation
        merged["parent_link_type"] = incoming.get("parent_link_type")
        merged["parent_link_id"] = incoming.get("parent_link_id")
    merged.setdefault("work_relation", incoming_relation)
    if merged.get("work_relation") != "child_work":
        merged["parent_link_type"] = None
        merged["parent_link_id"] = None
    incoming_signal = incoming.get("formation_signal") or "none"
    if incoming_signal != "none" or not merged.get("formation_signal"):
        merged["formation_signal"] = incoming_signal
    else:
        merged.setdefault("formation_signal", "none")
    incoming_commitment = incoming.get("execution_commitment") or "none"
    if incoming_commitment != "none" or not merged.get(
        "execution_commitment"
    ):
        merged["execution_commitment"] = incoming_commitment
    else:
        merged.setdefault("execution_commitment", "none")
    merged["affected_fields"] = _unique([
        *_list_value(merged.get("affected_fields")),
        *_list_value(incoming.get("affected_fields")),
    ])
    established_child_lineage = bool(
        merged.get("work_relation") == "child_work"
        and merged.get("link_type") == "new_intent"
        and merged.get("parent_link_type")
        and merged.get("parent_link_id")
    )
    if established_child_lineage and incoming_relation == "same_work":
        # Updating the exact Candidate must not rewrite its replayable
        # creation event into the invalid combination
        # ``child_work + candidate``.  Candidate identity is stored by the
        # surrounding record; lineage remains a valid creation event here.
        merged["link_type"] = "new_intent"
        merged["link_id"] = None
    elif incoming.get("link_type") != "new_intent" or not merged.get("link_type"):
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

    incoming_mutations = list(incoming.get("field_mutations") or [])
    if not effective_authority_verified:
        # An exclusive replacement is an effect request, not an observation.
        # Keep an unauthorized value as a competing proposal so the conflict
        # remains visible and PolicyVerdict can ask once; never let a model-
        # declared authority label erase the current canonical value.
        for mutation in incoming_mutations:
            if not isinstance(mutation, dict):
                continue
            if (
                mutation.get("operation") in {"set", "supersede"}
                and mutation.get("value_mode") == "exclusive"
            ):
                mutation["operation"] = "add"
                mutation["target_fact_ids"] = []
                mutation["reason"] = str(
                    mutation.get("reason")
                    or "non-authoritative exclusive value retained as a proposal"
                )
    merged["field_mutations"] = _merge_field_mutation_records(
        merged.get("field_mutations"),
        incoming_mutations,
    )
    # Normalize provider-declared fact semantics at the candidate boundary so
    # the stored source of truth, prompt projection, conflict detector, and
    # eventual Task promotion all see the same representation.
    repair_composable_conflict_groups(merged["field_mutations"])
    for field_name in FACT_LIST_FIELDS:
        description[field_name] = _project_candidate_list_field(
            description.get(field_name),
            merged["field_mutations"],
            field_name,
        )
    if authoritative_plan_replacement:
        # Retain mutation history for audit, but project only the replacement
        # topology into the candidate's current executable specification.
        description["execution_steps"] = _unique(
            _list_value(incoming_description.get("execution_steps"))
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
        normalize_semantic_text(str(record.get("value")).strip())
        for record in records
        if record.get("value")
    }
    unmanaged_values = [
        value
        for value in _list_value(base_values)
        if not any(
            mutation_value
            and (
                mutation_value in normalize_semantic_text(value)
                or normalize_semantic_text(value) in mutation_value
            )
            for mutation_value in mutation_values
        )
    ]
    active: list[dict[str, Any]] = []

    for index, record in enumerate(records):
        operation = str(record.get("operation") or "add")
        semantic_key = str(record.get("semantic_key") or "")
        conflict_group = str(record.get("conflict_group") or "")
        value = str(record.get("value") or "").strip() or None
        target_ids = {str(item) for item in _list_value(record.get("target_fact_ids")) if item}

        if operation in {"set", "supersede"}:
            active = [
                item
                for item in active
                if not (
                    (target_ids and str(item.get("fact_id")) in target_ids)
                    or (
                        semantic_key
                        and _semantic_keys_same_family(
                            str(item.get("semantic_key") or ""),
                            semantic_key,
                        )
                    )
                    or (
                        conflict_group
                        and str(item.get("conflict_group") or "") == conflict_group
                    )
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
                "conflict_group": conflict_group,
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


def _prompt_context_relevance(
    query_text: str | None,
    record: dict[str, Any],
    *,
    extra_values: list[Any] | None = None,
) -> float:
    """Rank prompt context without changing the merger's authoritative match policy."""
    if not query_text:
        return 0
    title = str(record.get("title") or "")
    query_normalized = _normalize_title(query_text)
    title_normalized = _normalize_title(title)
    score = 0.0
    if title_normalized and title_normalized in query_normalized:
        score += 8.0
    score += _title_token_overlap(query_text, title) * 5.0

    searchable_values: list[Any] = [
        record.get("objective"),
        record.get("deliverable"),
        record.get("owner"),
        record.get("participants"),
        record.get("scope"),
        record.get("inputs"),
        record.get("constraints"),
        record.get("dependencies"),
        record.get("risks"),
        *(extra_values or []),
    ]
    blob_parts: list[str] = []
    for value in searchable_values:
        if isinstance(value, list):
            blob_parts.extend(str(item) for item in value)
        elif value not in (None, ""):
            blob_parts.append(str(value))
    query_tokens = _title_tokens(query_text)
    blob_tokens = _title_tokens(" ".join(blob_parts))
    if query_tokens and blob_tokens:
        score += min(4.0, len(query_tokens & blob_tokens) * 0.35)
    return score


def _prompt_field_items(task: dict[str, Any], *, compact: bool) -> list[dict[str, Any]]:
    items = [item for item in task.get("field_items", []) if isinstance(item, dict)]
    if not compact:
        return items[-12:]
    important = [
        item
        for item in items
        if item.get("status") == "active"
        and (
            item.get("value_mode") == "exclusive"
            or item.get("conflict_group")
        )
    ]
    return important[-8:]


def _resolve_task_id(event: TaskEvent, tasks: dict[str, dict[str, Any]]) -> str:
    if event.link_type == "task" and event.link_id:
        return event.link_id

    normalized_title = _normalize_title(event.task_title)
    for task in tasks.values():
        if _normalize_title(task.get("title") or "未命名任务") == normalized_title:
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
    material_fields = set(event.affected_fields) - {"status", "approval"}
    if (
        not evidence_codes.intersection(event.reason_codes)
        and not material_fields
        and not event.field_mutations
    ):
        return
    # A human who contributes a material typed task fact is a provenance
    # participant even when they did not create or own the task.  This derives
    # from the accepted event itself; it does not infer participation from
    # names mentioned in free text.
    if message.author_type != "human":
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
    repair_composable_conflict_groups(mutations)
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
        for value in _list_value(
            getattr(event.task_description, field_name, [])
        ):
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

        if (
            operation == "add"
            and value
            and value_mode == "exclusive"
            and "authorized_decision" in set(event.reason_codes)
        ):
            tentative_matches = [
                fact
                for fact in facts
                if fact.get("status") == "active"
                and fact.get("field") == field_name
                and str(fact.get("conflict_group") or "")
                == str(conflict_group or "")
                and confirmed_value_matches_tentative(
                    value,
                    str(fact.get("value") or ""),
                )
            ]
            if len(tentative_matches) == 1:
                operation = "supersede"
                mutation["operation"] = operation
                target_ids.add(str(tentative_matches[0].get("id") or ""))
                reason = (
                    reason
                    or "authorized confirmation supersedes the tentative value"
                )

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
                if operation in {"set", "supersede"} and not matches_semantic_key:
                    matches_semantic_key = _semantic_keys_same_family(
                        str(fact.get("semantic_key") or ""),
                        semantic_key,
                    )
                # ``conflict_group`` is the stable identity of an exclusive
                # decision slot. Providers may legitimately use a more
                # specific semantic_key when refining the wording of that
                # decision, so replacement cannot depend on semantic-key
                # similarity alone. Candidate projection already replaces by
                # conflict group; keep the executable preview/task projection
                # consistent with it. Broad groups containing composable facts
                # are split by repair_composable_conflict_groups above.
                matches_conflict_group = bool(
                    operation in {"set", "supersede"}
                    and conflict_group
                    and str(fact.get("conflict_group") or "")
                    == str(conflict_group)
                )
                if (
                    not matches_target
                    and not matches_semantic_key
                    and not matches_conflict_group
                ):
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


def _evidence_context(
    messages: list[dict[str, Any]],
    evidence_message_ids: list[str],
) -> list[dict[str, Any]]:
    """Resolve evidence IDs into a compact, execution-safe chat transcript."""
    wanted = {str(value) for value in evidence_message_ids if value}
    if not wanted:
        return []
    resolved: list[dict[str, Any]] = []
    for item in messages:
        if not isinstance(item, dict) or str(item.get("id") or "") not in wanted:
            continue
        metadata = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
        if str(metadata.get("lifecycleStatus") or "active") != "active":
            continue
        resolved.append({
            "message_id": str(item.get("id") or ""),
            "author": str(item.get("author") or ""),
            "author_id": item.get("authorId") or item.get("author_id"),
            "timestamp": item.get("timestamp"),
            "text": str(item.get("text") or ""),
        })
    return resolved[-40:]


def _exact_agent_handoff_context_record(
    intent_result: IntentResult,
    *,
    tasks: dict[str, dict[str, Any]],
    candidates: list[dict[str, Any]],
) -> dict[str, Any] | None:
    signal = (
        intent_result.canonical_collaboration_signal
        if isinstance(intent_result.canonical_collaboration_signal, dict)
        else {}
    )
    if str(signal.get("kind") or "") != "agent_handoff":
        return None
    ref_type = str(signal.get("work_ref_type") or "")
    ref_id = str(signal.get("work_ref_id") or "")
    if not ref_id:
        child = next((
            event for event in intent_result.task_events
            if event.work_relation == "child_work"
            and event.parent_link_type in {"task", "candidate"}
            and str(event.parent_link_id or "").strip()
        ), None)
        if child is not None:
            ref_type = str(child.parent_link_type or "")
            ref_id = str(child.parent_link_id or "")
    if not ref_id:
        return None
    if ref_type == "task":
        record = tasks.get(ref_id)
        return record if isinstance(record, dict) else None
    if ref_type == "candidate":
        return next((
            item for item in candidates
            if isinstance(item, dict) and str(item.get("id") or "") == ref_id
        ), None)
    return None


def _work_description_view(record: dict[str, Any]) -> dict[str, Any]:
    event = record.get("event") if isinstance(record.get("event"), dict) else {}
    description = (
        event.get("task_description")
        if isinstance(event.get("task_description"), dict)
        else record
    )
    return description


def _agent_task_required_capabilities(
    intent_result: IntentResult,
    *,
    effective_event: TaskEvent | None,
    task_kind: str,
    primary_event_index: int | None,
    evidence_message_ids: set[str],
    execution_plan: Any,
    persisted_values: list[Any],
) -> list[str]:
    """Carry exact intent capabilities into the executable planning contract.

    TaskDescription describes the business result, while MessageAct carries
    capability routing evidence. AgentTask is the boundary where those two
    views must reunite; otherwise a planner can cover the prose while silently
    omitting an explicitly required specialist capability.
    """

    required: list[Any] = [
        *capability_requirements_for_task_kind(task_kind),
        *persisted_values,
    ]
    event_evidence = set(effective_event.evidence_message_ids if effective_event else [])
    relevant_evidence = event_evidence or set(evidence_message_ids)
    task_bound_kinds = {
        "durable_work",
        "task_update",
        "one_shot_action",
        "transformation_request",
        "scheduled_action",
    }
    task_bound_acts = [
        act
        for act in intent_result.message_acts
        if act.semantic_kind in task_bound_kinds and act.required_capabilities
    ]
    if len(intent_result.task_events) > 1 and primary_event_index is not None:
        selected_acts = (
            [task_bound_acts[primary_event_index]]
            if primary_event_index < len(task_bound_acts)
            else []
        )
    else:
        selected_acts = [
            act
            for act in task_bound_acts
            if not act.evidence_message_ids
            or not relevant_evidence
            or bool(set(act.evidence_message_ids) & relevant_evidence)
        ]
    for act in selected_acts:
        required.extend(act.required_capabilities)

    plan_record = (
        execution_plan.model_dump()
        if hasattr(execution_plan, "model_dump")
        else execution_plan
    )
    if isinstance(plan_record, dict):
        for subtask in plan_record.get("subtasks") or []:
            if isinstance(subtask, dict):
                required.extend(subtask.get("required_capabilities") or [])
    return _unique([
        str(value).strip()
        for value in required
        if str(value or "").strip()
    ])


def _fallback_fact_semantic_key(field_name: str, value: str) -> str:
    slug = _slugify(value)[:64] or "item"
    return f"legacy.{field_name}.{slug}"


def _semantic_keys_same_family(left: str, right: str) -> bool:
    """Match one concept across provider key refinements without merging siblings."""
    left_parts = [part.casefold() for part in str(left or "").split(".") if part]
    right_parts = [part.casefold() for part in str(right or "").split(".") if part]
    if len(left_parts) >= 2 and len(right_parts) >= 2:
        if left_parts[:2] == right_parts[:2]:
            return True
    normalized_left = re.sub(r"[^a-z0-9]+", "_", str(left or "").casefold()).strip("_")
    normalized_right = re.sub(r"[^a-z0-9]+", "_", str(right or "").casefold()).strip("_")
    if not normalized_left or not normalized_right:
        return False
    if normalized_left == normalized_right:
        return True
    shorter, longer = sorted((normalized_left, normalized_right), key=len)
    return len(shorter) >= 4 and longer.startswith(f"{shorter}_")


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
                if fact_values_equivalent(existing, value)
            ),
            None,
        )
        if equivalent_index is None:
            deduplicated.append(value)
        elif len(normalize_fact_value(value)) > len(
            normalize_fact_value(deduplicated[equivalent_index])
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
        if conflict_group_is_composable(items):
            continue
        values = _unique([str(item.get("value") or "") for item in items])
        distinct_values: list[str] = []
        for value in values:
            if not any(
                fact_values_equivalent(existing, value)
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


def _new_task_record(task_id: str, title: str) -> dict[str, Any]:
    return {
        "id": task_id,
        "work_intent_id": f"work_intent_{task_id}",
        "canonical_work_id": f"work_intent_{task_id}",
        "is_active_projection": True,
        "work_relation": "same_work",
        "task_kind": "general",
        "required_capabilities": [],
        "parent_link_type": None,
        "parent_link_id": None,
        "revision": 0,
        "title": title or "未命名任务",
        "description": "",
        "objective": None,
        "deliverable": None,
        "is_runnable": False,
        "status": "active",
        "owner": None,
        "accountable_owner": None,
        "accountable_owner_source": None,
        "execution_owner": None,
        "execution_owner_source": None,
        "participants": [],
        "deadline": None,
        "priority": "normal",
        "scope": [],
        "inputs": [],
        "execution_steps": [],
        "user_execution_plan": None,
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
        "updated_from_message_id": None,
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
    next_revision = int(task.get("revision") or 0) + 1
    next_task = {
        **task,
        "revision": next_revision,
        "work_relation": (
            event.work_relation
            if event.work_relation != "same_work"
            else task.get("work_relation", "same_work")
        ),
        "task_kind": (
            event.task_kind
            if event.task_kind != "general"
            else task.get("task_kind", "general")
        ),
        "required_capabilities": _unique([
            *task.get("required_capabilities", []),
            *event.required_capabilities,
        ]),
        "parent_link_type": (
            event.parent_link_type
            if event.work_relation == "child_work"
            else task.get("parent_link_type")
        ),
        "parent_link_id": (
            event.parent_link_id
            if event.work_relation == "child_work"
            else task.get("parent_link_id")
        ),
        "title": (
            event.task_title
            if "title" in event.affected_fields and event.task_title
            else task.get("title") or "未命名任务"
        ),
        "updated_at": _now_iso(),
        "updated_from_message_id": message.id,
        "confidence": max(task.get("confidence", 0), event.confidence or 0),
        "owner": (
            event.owner
            if "owner" in event.affected_fields and event.owner
            else task.get("owner")
        ),
        "participants": (
            _unique([*task.get("participants", []), *event.participants])
            if "participants" in event.affected_fields
            else task.get("participants", [])
        ),
        "deadline": (
            event.deadline
            if "deadline" in event.affected_fields and event.deadline
            else task.get("deadline")
        ),
        "objective": (
            event.task_description.objective
            if "objective" in event.affected_fields and event.task_description.objective
            else task.get("objective")
        ),
        "deliverable": (
            event.task_description.deliverable
            if "deliverable" in event.affected_fields and event.task_description.deliverable
            else task.get("deliverable")
        ),
        "priority": (
            event.task_description.priority
            if "priority" in event.affected_fields
            else task.get("priority", "normal")
        ),
        "scope": _active_fact_values(field_items, "scope"),
        "inputs": _active_fact_values(field_items, "inputs"),
        "execution_steps": _active_fact_values(field_items, "execution_steps"),
        "user_execution_plan": (
            event.task_description.user_execution_plan.model_dump()
            if "execution_plan" in event.affected_fields
            and event.task_description.user_execution_plan is not None
            else task.get("user_execution_plan")
        ),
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
                "work_relation": event.work_relation,
                "parent_link_type": event.parent_link_type,
                "parent_link_id": event.parent_link_id,
                "reason_codes": event.reason_codes,
                "state_delta": state_delta.model_dump(),
                "confidence": event.confidence,
                "source": meta.get("provider", "unknown"),
                "model": meta.get("model"),
                "promotion_mode": meta.get("promotion_mode"),
                "authority_actor": meta.get("authority_actor") or meta.get("actor"),
                "task_revision": next_revision,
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
    "formal_task_record_not_requested": "当前消息授权执行，但没有要求建立正式持久任务",
    "authority_not_verified": "当前作者的任务成立权限未验证",
    "non_exact_track_link": "当前消息未精确关联该轨迹",
    "formation_score_below_threshold": "任务形成度不足",
    "unresolved_conflicts": "仍有未解决冲突",
    "owner_identity_unresolved": "执行者未能在当前群成员目录中唯一解析",
    "proposal_only": "当前内容仍是提议",
    "task_rejected": "当前消息拒绝或取消了任务",
}


def _execution_identity_status(
    task: dict[str, Any],
    group_members: list[dict[str, Any]] | None,
) -> dict[str, bool]:
    """Separate semantic owner claims from directory-verified identities.

    The LLM may preserve phrases such as ``运营负责人-晴姐确认范围定义``
    verbatim. That is useful evidence, but it is not an executable identity.
    When a group directory is available, only an exact, unique member match can
    satisfy the ownership part of readiness. ``None`` retains legacy scoring
    for callers that genuinely have no directory context; an explicit empty
    list is fail-closed.
    """

    owner_values = [
        task.get("owner"),
        task.get("accountable_owner"),
        task.get("execution_owner"),
    ]
    owner_values = [str(value).strip() for value in owner_values if str(value or "").strip()]
    assignees = [
        str(value).strip()
        for value in _execution_plan_assignees(task)
        if str(value or "").strip()
    ]
    has_claim = bool(owner_values or assignees)
    if group_members is None:
        return {
            "has_claim": has_claim,
            "satisfied": has_claim,
            "unresolved": False,
        }

    resolved_owner = any(
        resolve_agent_reference(group_members, value)
        or resolve_human_reference(group_members, value)
        for value in owner_values
    )
    resolved_assignees = bool(assignees) and all(
        resolve_agent_reference(group_members, value)
        for value in assignees
    )
    satisfied = bool(resolved_owner or resolved_assignees)
    return {
        "has_claim": has_claim,
        "satisfied": satisfied,
        "unresolved": bool(has_claim and not satisfied),
    }


def _score_task_formation(
    task: dict[str, Any],
    event: TaskEvent,
    group_members: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    score = 0
    missing: list[str] = []
    reason_codes = set(event.reason_codes)
    plan_subtasks = _execution_plan_subtasks(task)
    if (
        event.formation_signal == "task_confirmed"
        or reason_codes.intersection({
            "explicit_task_request",
            "explicit_task_formation",
            "explicit_task_confirmation",
            "natural_execution_commitment",
        })
    ):
        score += 15
    else:
        missing.append("task_request")

    title = str(task.get("title") or "").strip()
    objective = str(task.get("objective") or "").strip()
    if objective or (title and title != "未命名任务"):
        score += 15
    else:
        missing.append("objective")

    if (
        task.get("deliverable")
        or _list_value(task.get("scope"))
        or any(
            item.get("deliverable") or item.get("objective")
            for item in plan_subtasks
        )
    ):
        score += 20
    else:
        missing.append("deliverable")

    owner_identity = _execution_identity_status(task, group_members)
    if (
        owner_identity["satisfied"]
        or _has_system_plannable_execution_plan(task)
        or "system_planning_requested" in reason_codes
    ):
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
        r"按此执行|开始推进|直接推进|现在开始|立即执行)|"
        r"(请|让|由|交给).{0,40}(系统|Agent|智能体).{0,40}"
        r"(拆解|安排|分配|执行|处理|完成).{0,20}(任务)?",
        text,
    ))
    historical = bool(re.search(
        r"(原计划|原本计划|原定|原先|曾计划|之前计划|此前计划|之前打算)",
        text,
    ))
    active_historical_plan = bool(re.search(
        r"(?:按|照)(?:原|原本|既定|当前)计划(?:走|执行|推进|继续)",
        text,
    ))
    if proposal or (historical and not explicit_activation and not active_historical_plan):
        return False
    if explicit_activation or is_natural_task_execution_commitment(text):
        return True

    reason_codes = set(event.reason_codes)
    if {
        "authorized_decision",
        "authorized_explicit_agent_handoff",
        "agent_task_runnable",
    }.issubset(reason_codes):
        # This provenance is emitted only after MessageAct observed a direct
        # execute_agent request, the directory verified the actor and target,
        # and the execution policy accepted one exact durable work item.
        return True
    if (
        event.task_description.user_execution_plan is not None
        and {
            "authorized_decision",
            "explicit_execution_plan",
        }.issubset(reason_codes)
    ):
        return True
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


def _has_explicit_formal_task_record_request(message: ChatMessage) -> bool:
    """Whether the utterance explicitly requests a durable formal Task record.

    Generic commitments such as ``开始做`` and imperative Agent handoffs are
    deliberately excluded: they authorize execution, not persistence in the
    formal Task lifecycle.
    """

    text = str(message.text or "").strip()
    if not text:
        return False
    if re.search(
        r"(?:建议|要不|是否可以|可以考虑|先讨论|先看看).{0,20}"
        r"(?:立项|正式任务|建立任务|创建任务)",
        text,
    ):
        return False
    return bool(re.search(
        r"(?:确认|正式)立项|正式任务|任务成立|"
        r"(?:建成|建立|创建|转成|转为|立为).{0,40}(?:正式)?任务|"
        r"(?:正式)?任务.{0,8}(?:建起来|建一下|建立起来|立起来)",
        text,
    ))


def _has_independent_durable_confirmation(
    event: TaskEvent,
    message: ChatMessage,
) -> bool:
    """Verify a durable confirmation without reusing a provider label.

    This is intentionally narrower than execution intent. Initial assignments
    are executable, but only a follow-up confirmation, an immediate activation,
    or an explicit user-authored execution topology is durable-record evidence.
    """

    text = str(message.text or "").strip()
    reason_codes = set(event.reason_codes)
    if (
        event.task_description.user_execution_plan is not None
        and {
            "authorized_decision",
            "explicit_execution_plan",
        }.issubset(reason_codes)
    ):
        return True
    if re.search(
        r"(?:确认|确定).{0,20}(?:按|就).{0,24}(?:执行|推进|完成|交付)|"
        r"(?:就这样|按这个|按此).{0,8}(?:执行|推进|完成|交付)|"
        r"(?:现在|立即|马上)(?:开始)?(?:执行|推进)",
        text,
    ):
        return True
    return bool(
        event.link_type == "candidate"
        and "explicit_task_formation" in reason_codes
        and _has_task_convergence_evidence(message)
    )


def _formal_task_record_trigger(
    *,
    message: ChatMessage,
    event: TaskEvent,
    formation_signal: str,
    decision: GmAgentDecision,
    preview: dict[str, Any],
    readiness: dict[str, Any],
    group_members: list[dict[str, Any]],
    cross_contract_confirmation_verified: bool = False,
) -> str | None:
    """Return the authority source for durable Task formalization.

    A formal Task is a portfolio/state record, not a prerequisite for transient
    help. Explicit record requests always win. A genuinely authorized durable
    AgentTask dispatch is different: Task and dispatch must form atomically so
    persistence, cancellation, audit and execution cannot reference an orphan
    Candidate. Suggestions retain the narrower commercial policy below.
    """

    if _has_explicit_formal_task_record_request(message):
        return "explicit_formal_task_record_request"
    decision_reason_codes = {str(code or "") for code in decision.reason_codes}
    autonomous_confirmation = bool(
        event.formation_signal == "task_confirmed"
        and {
            "group_autonomy_policy",
            "autonomous_suggestion",
        }.issubset(decision_reason_codes)
    )
    independent_durable_confirmation = _has_independent_durable_confirmation(
        event,
        message,
    )
    if (
        decision.action != "create_agent_task"
        and formation_signal == "task_confirmed"
        # A provider's single ``task_confirmed`` label is insufficient durable
        # state authority. Require an independent typed-contract agreement, an
        # explicit follow-up confirmation, or the already-authorized autonomy
        # policy. This keeps an initial assignment such as "本周要……某人负责"
        # executable without silently turning it into a formal portfolio item.
        and (
            cross_contract_confirmation_verified
            or independent_durable_confirmation
            or autonomous_confirmation
        )
        and _has_explicit_task_formation_evidence(event, message)
        and "proposal_only" not in set(event.reason_codes)
    ):
        # Durable task formation and Agent execution are independent effects.
        # An authorized, exact, explicitly confirmed work item may become a
        # formal Task even when GM remains silent or merely suggests an Agent.
        # Authority, exact identity, readiness and conflict gates are enforced
        # by ``_assess_candidate_promotion`` after this typed trigger is found.
        return "authorized_durable_task_confirmation"
    if decision.action not in {"create_agent_task", "suggest_agent_task"}:
        return None
    reason_codes = decision_reason_codes
    deliverable = str(preview.get("deliverable") or "").strip()
    typed_runnable_contract = bool(
        str(preview.get("task_kind") or "general") != "general"
        and readiness.get("readiness_contract")
        and readiness.get("is_runnable")
    )
    if (
        decision.action == "create_agent_task"
        and {
            "authorized_decision",
            "authorized_explicit_agent_handoff",
            "agent_task_runnable",
        }.issubset(reason_codes)
        and readiness.get("is_runnable")
        and (deliverable or typed_runnable_contract)
    ):
        # A durable dispatch cannot safely reference an orphan Candidate.
        # Persist Task and AgentTask atomically while preserving any human
        # accountability owner on the Task record.
        return "authorized_durable_agent_task_dispatch"
    if decision.action == "suggest_agent_task":
        # A suggestion is reversible and has no execution side effect. Keep the
        # work in the Candidate lane until a user or an independently authorized
        # policy confirms execution; advice alone must not create portfolio state.
        return None
    if not {"agent_task_runnable", "group_autonomy_policy"}.issubset(
        reason_codes
    ):
        return None

    owner = str(preview.get("owner") or "").strip()
    if owner and resolve_agent_reference(group_members, owner) is None:
        # An existing human owner remains the accountability boundary.  Agent
        # assistance can be suggested/executed separately without duplicating
        # that work as an autonomous formal Task.
        return None

    if not deliverable and not typed_runnable_contract:
        return None
    if (
        decision.action == "create_agent_task"
        and {
            "agent_task_runnable",
            "group_autonomy_policy",
            "authorized_decision",
            "natural_execution_commitment",
        }.issubset(reason_codes)
    ):
        return "authorized_durable_agent_task_dispatch"
    work_text = " ".join([
        str(preview.get("title") or ""),
        str(preview.get("objective") or ""),
        deliverable,
        str(message.text or ""),
    ])
    if re.search(
        r"(?:故障|事故|告警处置|排查|诊断|修复|恢复|热修|止损|"
        r"403|权限|鉴权|白名单|开通|切换|回滚|发布|上线|应急|处置)",
        work_text,
        re.I,
    ):
        return None
    if decision.action == "suggest_agent_task" and not reason_codes.intersection({
        "consensus_reached",
        "group_autonomy_policy",
        "autonomous_suggestion",
    }):
        return None
    return "autonomous_durable_deliverable"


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
    return bool(
        is_natural_task_execution_commitment(text)
        or re.search(
        r"(口径.{0,8}(就按|按这些|定了|已定|齐了)|"
        r"(范围|交付|规则|信息).{0,12}(都定了|已定|齐了|确认了)|"
        r"就按.{0,20}(执行|推进|交付|做)|不用等|可以开始|可以执行|"
        r"会议.{0,8}(直接用|使用)|直接用于.{0,8}会议)",
        text,
        )
    )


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
    # Scoped control owners may veto or block a Candidate in their control
    # domain without gaining the broader right to form arbitrary tasks.  This
    # decision is intentionally based on directory roles plus typed lifecycle
    # fields/reason codes; it must not infer authority from free-form message
    # keywords.
    terminal_authority_roles = {
        "security_lead",
        "security_owner",
        "legal",
        "legal_lead",
        "privacy_officer",
        "data_protection",
        "compliance",
        "compliance_lead",
    }
    terminal_control_event = bool(
        current_event.event_type in {
            "cancel",
            "block",
            "approval_required",
        }
        or current_event.formation_signal == "task_rejected"
    )
    terminal_control_basis = bool(
        set(current_event.reason_codes).intersection({
            "authorized_decision",
            "risk_or_blocker",
            "explicit_constraint",
            "explicit_cancellation",
        })
    )
    for member in group_members:
        stable_id_match = bool(
            message.author_id
            and member.get("id")
            and str(message.author_id).strip() == str(member.get("id")).strip()
        )
        if not stable_id_match and not _same_person(author, str(member.get("name") or "")):
            continue
        role = str(member.get("role") or "").strip().lower()
        if (
            member.get("decision_authority") is True
            or member.get("decisionAuthority") is True
            or role in authority_roles
            or (
                role in terminal_authority_roles
                and terminal_control_event
                and terminal_control_basis
            )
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


def _execution_plan_subtasks(task: dict[str, Any]) -> list[dict[str, Any]]:
    plan = task.get("user_execution_plan")
    if not isinstance(plan, dict) or not isinstance(plan.get("subtasks"), list):
        return []
    return [item for item in plan["subtasks"] if isinstance(item, dict)]


def _execution_plan_assignees(task: dict[str, Any]) -> list[str]:
    plan = task.get("user_execution_plan")
    if not isinstance(plan, dict):
        return []
    legacy_user_defined = plan.get("mode") == "user_defined"
    subtasks = _execution_plan_subtasks(task)
    if not subtasks:
        return []
    assignees = [
        str(item.get("assigned_agent") or "").strip()
        for item in subtasks
        if isinstance(item, dict)
        and str(
            item.get("assignment_policy")
            or ("hard" if legacy_user_defined else "")
        ).strip() == "hard"
        and str(
            item.get("assignment_source")
            or ("explicit_user" if legacy_user_defined else "")
        ).strip() == "explicit_user"
    ]
    if len(assignees) != len(subtasks) or any(not item for item in assignees):
        return []
    return _unique(assignees)


def _execution_plan_all_assignees(task: dict[str, Any]) -> list[str]:
    """Return assignees only when every plan node has an explicit owner.

    Assignment hardness is intentionally irrelevant here: a fully human-owned
    plan is human coordination, not work for the Agent execution dispatcher.
    """
    subtasks = _execution_plan_subtasks(task)
    if not subtasks:
        return []
    assignees = [
        str(item.get("assigned_agent") or "").strip()
        for item in subtasks
        if isinstance(item, dict)
    ]
    if len(assignees) != len(subtasks) or any(not item for item in assignees):
        return []
    return _unique(assignees)


def _has_system_plannable_execution_plan(task: dict[str, Any]) -> bool:
    plan = task.get("user_execution_plan")
    return bool(
        isinstance(plan, dict)
        and plan.get("mode") == "user_guided"
        and isinstance(plan.get("subtasks"), list)
        and plan["subtasks"]
    )


def _has_explicit_system_planning_request(task: dict[str, Any]) -> bool:
    if "system_planning_requested" in set(task.get("reason_codes") or []):
        return True
    return any(
        "system_planning_requested" in set(item.get("reason_codes") or [])
        for item in task.get("history") or []
        if isinstance(item, dict)
    )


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


def _score_task_readiness(
    task: dict[str, Any],
    group_members: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    readiness = score_task_readiness(task, group_members)
    labels = [
        READINESS_FIELD_LABELS.get(item, item)
        for item in readiness.get("missing_fields") or []
    ]
    if labels:
        prefix = (
            "可补充" if readiness.get("is_runnable") else "仍缺"
        )
        readiness["summary"] = (
            f"可执行性 {readiness.get('score', 0)}/100，"
            f"{prefix}：{'、'.join(labels)}。"
        )
    return readiness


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
    plan = task.get("user_execution_plan")
    if isinstance(plan, dict) and isinstance(plan.get("subtasks"), list):
        plan_items = [
            f"{item.get('id')}:{item.get('label')}→{item.get('assigned_agent') or '待匹配'}"
            for item in plan["subtasks"]
            if isinstance(item, dict)
        ]
        if plan_items:
            parts.append(f"用户执行计划：{'；'.join(plan_items)}")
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
    *,
    suggested_target_agent: str | None = None,
) -> str:
    description = event.task_description
    has_user_plan = description.user_execution_plan is not None
    needs_system_planning = bool(
        description.user_execution_plan
        and (
            description.user_execution_plan.mode == "user_guided"
            or any(
                item.assignment_policy != "hard"
                for item in description.user_execution_plan.subtasks
            )
        )
    )
    if action == "create_agent_task":
        prefix = (
            "已形成可规划任务，将保留用户拓扑并根据群内 Agent 能力生成执行图："
            if needs_system_planning
            else "已形成可执行任务，按用户指定的执行计划派发给各 Agent："
            if has_user_plan
            else "已形成可规划任务，GM Agent 将根据群内能力自主生成执行图："
            if not target_agent
            else f"已形成可执行任务，交给 {target_agent or 'GeneralTaskAgent'} 执行："
        )
    else:
        prefix = (
            "当前用户拓扑已基本完整，请确认是否由系统匹配 Agent 并生成执行图："
            if needs_system_planning
            else "当前用户执行计划已基本完整，请确认是否按计划派发给各 Agent："
            if has_user_plan
            else "当前任务信息已基本完整，请确认是否由 GM Agent 自主生成执行图："
            if not target_agent
            else f"当前任务信息已基本完整，建议交给 {target_agent or 'GeneralTaskAgent'} 执行。请确认是否执行："
        )

    def values(items: list[str], fallback: str = "未明确") -> str:
        return "；".join(items) if items else fallback

    requirements = _unique([*description.constraints, *description.execution_steps])
    if needs_system_planning:
        executor = (
            f"{suggested_target_agent}（首选能力匹配，最终按执行图逐节点分配）"
            if suggested_target_agent
            else "由执行图逐节点分配"
        )
    elif has_user_plan:
        executor = "按用户执行计划逐节点分配"
    elif not target_agent:
        executor = "由执行图逐节点分配"
    else:
        executor = target_agent or "GeneralTaskAgent"
    return (
        f"{prefix}\n"
        f"- 任务：{description.title}\n"
        f"- 目标：{description.objective or description.title}\n"
        f"- 交付物：{description.deliverable or description.title}\n"
        f"- 执行者：{executor}\n"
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


def _agent_task_work_identity_matches(
    existing: dict[str, Any],
    candidate: dict[str, Any],
) -> bool:
    """Match a Goal-planned envelope to its later committed Task record.

    The message-act and task-event pipelines can describe the same evolving
    work with different runtime IDs.  Require both shared evidence and shared
    title semantics so sibling work in the same conversation is not collapsed.
    """
    existing_target = str(existing.get("target_agent") or "").strip()
    candidate_target = str(candidate.get("target_agent") or "").strip()
    if (
        existing_target
        and candidate_target
        and existing_target != candidate_target
    ):
        return False

    shared_evidence = {
        str(item)
        for item in existing.get("evidence_message_ids") or []
        if str(item).strip()
    } & {
        str(item)
        for item in candidate.get("evidence_message_ids") or []
        if str(item).strip()
    }
    if not shared_evidence:
        return False

    def grams(
        record: dict[str, Any],
        keys: tuple[str, ...] = ("title", "objective", "deliverable"),
    ) -> set[str]:
        text = " ".join(
            str(record.get(key) or "")
            for key in keys
        ).lower()
        compact = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", text)
        return {
            compact[index : index + 2]
            for index in range(max(0, len(compact) - 1))
        }

    existing_grams = grams(existing)
    candidate_grams = grams(candidate)
    if not existing_grams or not candidate_grams:
        return False
    shared_grams = existing_grams & candidate_grams
    containment = len(shared_grams) / max(
        1,
        min(len(existing_grams), len(candidate_grams)),
    )
    existing_title_grams = grams(existing, ("title",))
    candidate_title_grams = grams(candidate, ("title",))
    shared_title_grams = existing_title_grams & candidate_title_grams
    title_containment = len(shared_title_grams) / max(
        1,
        min(len(existing_title_grams), len(candidate_title_grams)),
    )
    return bool(
        (
            len(shared_evidence) >= 2
            and len(shared_grams) >= 2
            and containment >= 0.08
        )
        or (
            len(shared_title_grams) >= 4
            and title_containment >= 0.4
        )
    )


def _goal_envelope_semantically_matches_formal_task(
    existing: dict[str, Any],
    candidate: dict[str, Any],
) -> bool:
    """Bridge an early Goal envelope to its later formal Task without IDs.

    Message-act orchestration may create a Goal execution envelope before the
    task-event pipeline has enough evidence to form a Task.  Later refinements
    need not repeat the original anchor message, so shared evidence is not a
    reliable requirement.  Limit this fallback to Goal->Task lineage and two
    independent, domain-specific semantic facets.
    """
    has_goal_to_task_lineage = bool(
        existing.get("source_goal_id")
        and candidate.get("source_task_id")
    ) or bool(
        candidate.get("source_goal_id")
        and existing.get("source_task_id")
    )
    if not has_goal_to_task_lineage:
        return False
    existing_target = str(existing.get("target_agent") or "").strip()
    candidate_target = str(candidate.get("target_agent") or "").strip()
    if existing_target and candidate_target and existing_target != candidate_target:
        return False

    def semantic_facets(record: dict[str, Any]) -> set[str]:
        text = " ".join([
            str(record.get("title") or ""),
            str(record.get("objective") or ""),
            str(record.get("deliverable") or ""),
            *[str(item) for item in record.get("scope") or []],
            *[str(item) for item in record.get("constraints") or []],
            *[str(item) for item in record.get("execution_steps") or []],
        ])
        patterns = {
            "pricing": r"价盘|定价|收费|价格|计费|免费额度|按量",
            "ai_search": r"AI\s*搜索|智能搜索|检索",
            "customer_notice": r"客户通知|客户说明|客户口径",
            "incident": r"故障|事故|异常|失败率|成功率|恢复|止损",
            "payment": r"支付|扣款|回调|积压订单",
            "migration": r"迁移|切换|dry.?run|湖仓",
            "release": r"发布|灰度|准入|试点",
            "security": r"跨租户|权限隔离|安全|风险审查",
            "research": r"竞品|调研|公开来源|三家",
        }
        return {
            facet
            for facet, pattern in patterns.items()
            if re.search(pattern, text, re.I)
        }

    shared = semantic_facets(existing).intersection(semantic_facets(candidate))
    return len(shared) >= 2


def _slugify(value: str) -> str:
    value = str(value or "").strip().lower()
    value = re.sub(r"[^\w\u4e00-\u9fff]+", "_", value)
    return value.strip("_")


def _agent_task_creation_gate(
    *,
    message: ChatMessage,
    decision: GmAgentDecision,
    intent_result: IntentResult,
    invariant_reconciled: bool,
    group_members: list[dict[str, Any]],
) -> dict[str, Any]:
    """Require auditable evidence before an Agent execution envelope is created."""
    reason_codes = {
        *(decision.reason_codes or []),
        *[
            reason_code
            for event in intent_result.task_events
            for reason_code in (event.reason_codes or [])
        ],
    }
    # The directory is the authority source.  Model reason codes are useful
    # evidence, but omitting ``authorized_decision`` must not veto an actor
    # whose stable group identity is explicitly authorized.  Conversely, the
    # model cannot grant authority to an unknown actor on its own; the broader
    # policy/reducer gates still validate lifecycle and exact work identity.
    directory_authorized = any(
        _author_can_form_task(message, event, event, group_members)
        for event in intent_result.task_events
    )
    authorized = bool(
        directory_authorized or "authorized_decision" in reason_codes
    )
    explicit_handoff = has_explicit_agent_handoff(message.text)
    confirmed_agent_owner = any(
        event.formation_signal == "task_confirmed"
        and bool(resolve_agent_reference(group_members, event.owner))
        for event in intent_result.task_events
    )

    if invariant_reconciled:
        return {
            "allowed": True,
            "trigger_type": "formal_task_invariant",
            "reason": "A runnable formal task already has an authorized explicit Agent owner.",
        }

    if decision.action == "create_agent_task":
        if authorized and {
            "group_autonomy_policy",
            "autonomous_safe_execution",
        }.issubset(reason_codes):
            return {
                "allowed": True,
                "trigger_type": "authorized_group_autonomy",
                "reason": "Group policy authorized a runnable low-risk task for proactive execution.",
            }
        if authorized and "system_planning_requested" in reason_codes:
            return {
                "allowed": True,
                "trigger_type": "authorized_system_planning",
                "reason": "An authorized actor naturally confirmed a converged task for system planning.",
            }
        if authorized and "explicit_execution_plan" in reason_codes:
            return {
                "allowed": True,
                "trigger_type": "authorized_explicit_execution_plan",
                "reason": "An authorized actor supplied an execution topology.",
            }
        if authorized and (
            explicit_handoff or "explicit_owner" in reason_codes
        ):
            return {
                "allowed": True,
                "trigger_type": "authorized_explicit_agent_handoff",
                "reason": "An authorized actor explicitly delegated work to an Agent.",
            }
        return {
            "allowed": False,
            "trigger_type": "blocked_missing_create_authorization",
            "reason": "create_agent_task lacks authorized planning, topology, or explicit Agent handoff evidence.",
        }

    if authorized and "system_planning_requested" in reason_codes:
        return {
            "allowed": True,
            "trigger_type": "authorized_system_planning_suggestion",
            "reason": "An authorized system-planning request is awaiting human confirmation.",
        }
    if {"group_autonomy_policy", "autonomous_suggestion"}.issubset(reason_codes):
        return {
            "allowed": True,
            "trigger_type": "group_autonomy_suggestion",
            "reason": "Group policy produced a non-executing Agent suggestion for human confirmation.",
        }
    if authorized and "explicit_execution_plan" in reason_codes:
        return {
            "allowed": True,
            "trigger_type": "authorized_execution_plan_suggestion",
            "reason": "An authorized execution topology is awaiting human confirmation.",
        }
    if authorized and "explicit_owner" in reason_codes:
        return {
            "allowed": True,
            "trigger_type": "authorized_explicit_owner_suggestion",
            "reason": "An authorized explicit Agent assignment is awaiting human confirmation.",
        }
    if authorized and confirmed_agent_owner:
        return {
            "allowed": True,
            "trigger_type": "authorized_confirmed_agent_owned_task",
            "reason": "An authorized confirmed task already carries an Agent owner and awaits confirmation.",
        }
    if explicit_handoff:
        return {
            "allowed": True,
            "trigger_type": "explicit_agent_handoff_suggestion",
            "reason": "The current message explicitly proposes Agent execution and still requires confirmation.",
        }
    if "consensus_reached" in reason_codes:
        return {
            "allowed": True,
            "trigger_type": "converged_task_suggestion",
            "reason": "A converged runnable task was suggested for human confirmation.",
        }
    return {
        "allowed": False,
        "trigger_type": "blocked_missing_suggestion_evidence",
        "reason": "suggest_agent_task lacks an explicit handoff or convergence signal.",
    }


def _latest_evidence_position(
    messages: list[dict[str, Any]],
    evidence_message_ids: list[str] | tuple[str, ...] | set[str],
) -> int:
    """Return the newest persisted message position referenced by evidence."""
    positions = {
        str(item.get("id") or item.get("messageId") or ""): index
        for index, item in enumerate(messages)
        if isinstance(item, dict)
    }
    return max(
        (
            positions[str(message_id)]
            for message_id in evidence_message_ids
            if str(message_id) in positions
        ),
        default=-1,
    )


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
from ...fact_semantics import (
    confirmed_value_matches_tentative,
    conflict_group_is_composable,
    fact_values_equivalent,
    normalize_fact_value,
    repair_composable_conflict_groups,
)
