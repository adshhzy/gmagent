from __future__ import annotations

"""State container for the V6 mainline.

The store owns persistence-shaped collections and manual control operations.
It does not interpret natural language, choose an action or validate a model
proposal.
"""

import copy
import uuid
from datetime import UTC, datetime
from typing import Any

from ..domain_contracts.work_lineage import inherit_work_lineage
from ..schema import ChatMessage
from .semantic_diagnostics import project_semantic_diagnostics


def now_iso() -> str:
    return datetime.now(UTC).isoformat()


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex}"


class RuntimeStateStore:
    def __init__(
        self,
        *,
        group_members: list[dict[str, Any]] | None = None,
        formation_policy: str = "assisted",
    ) -> None:
        self.group_members = copy.deepcopy(group_members or [])
        self.formation_policy = formation_policy
        self.reset()

    def reset(self) -> None:
        self.messages: list[dict[str, Any]] = []
        self.tasks: dict[str, dict[str, Any]] = {}
        self.candidates: list[dict[str, Any]] = []
        self.decisions: list[dict[str, Any]] = []
        self.llm_calls: list[dict[str, Any]] = []
        self.agent_tasks: list[dict[str, Any]] = []
        self.goal_tracks: list[dict[str, Any]] = []
        self.action_plans: list[dict[str, Any]] = []
        self.goal_attempts: list[dict[str, Any]] = []
        self.goal_diagnoses: list[dict[str, Any]] = []
        self.goal_inquiries: list[dict[str, Any]] = []
        self.intervention_obligations: list[dict[str, Any]] = []
        self.canonical_work_projections: dict[str, dict[str, Any]] = {}
        # V7 task semantics live here as their own source of truth. Legacy
        # Candidate/Task fields are a one-way materialized view only.
        self.native_task_contracts: dict[str, dict[str, Any]] = {}
        self.native_task_contract_aliases: dict[str, str] = {}
        self.attempted_task_contract_work_refs: set[str] = set()
        self.compiled_task_contract_work_refs: set[str] = set()
        self.attempted_task_contract_boundaries: set[str] = set()
        self.compiled_task_contract_boundaries: set[str] = set()
        self.consumed_action_plan_keys: set[str] = set()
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

    def set_formation_context(
        self,
        *,
        group_members: list[dict[str, Any]] | None = None,
        formation_policy: str | None = None,
    ) -> None:
        if group_members is not None:
            self.group_members = copy.deepcopy(group_members)
        if formation_policy is not None:
            self.formation_policy = formation_policy

    def add_message(self, message: ChatMessage) -> None:
        self.metrics["totalMessages"] += 1
        self.messages.append(message.model_dump(by_alias=True))
        self.messages[:] = self.messages[-500:]

    def get_recent_messages(self, limit: int = 20) -> list[dict[str, Any]]:
        active = [
            item
            for item in self.messages
            if str((item.get("metadata") or {}).get("lifecycleStatus") or "active")
            == "active"
        ]
        return copy.deepcopy(active[-limit:])

    def _push_decision(self, decision: dict[str, Any]) -> None:
        self.decisions.append(copy.deepcopy(decision))
        self.decisions[:] = self.decisions[-500:]

    def record_skipped(self, message: ChatMessage, prefilter: Any) -> dict[str, Any]:
        self.metrics["skippedMessages"] += 1
        decision = {
            "id": new_id("decision"),
            "at": now_iso(),
            "message_id": message.id,
            "action": "silence",
            "external_action": "none",
            "internal_policy": "ignore",
            "state_effect": "none",
            "should_speak": False,
            "target_scope": "agent_only",
            "reason": f"V6 cost router skipped: {getattr(prefilter, 'reason', '')}",
            "reason_codes": ["prefilter_only"],
            "confidence": 1.0,
            "source": "v6_cost_router",
        }
        self._push_decision(decision)
        return decision

    def record_failed_llm_call(
        self,
        message: ChatMessage,
        meta: dict[str, Any],
    ) -> dict[str, Any]:
        usage = copy.deepcopy(meta.get("usage") or {})
        call = {
            "id": str(meta.get("llm_call_id") or new_id("llm")),
            "message_id": message.id,
            "at": now_iso(),
            "provider": meta.get("provider"),
            "model": meta.get("model"),
            "latency_ms": meta.get("latency_ms"),
            "usage": usage,
            "input_tokens": int(usage.get("input_tokens") or 0),
            "output_tokens": int(usage.get("output_tokens") or 0),
            "total_tokens": int(usage.get("total_tokens") or 0),
            "cache_read_tokens": int(usage.get("cache_read_tokens") or 0),
            "cache_write_tokens": int(usage.get("cache_write_tokens") or 0),
            "cache_miss_tokens": int(usage.get("cache_miss_tokens") or 0),
            "cache_hit_ratio": float(usage.get("cache_hit_ratio") or 0),
            "attempts": copy.deepcopy(meta.get("attempts") or []),
            "attempt_count": int(meta.get("attempt_count") or 0),
            "retry_count": int(meta.get("retry_count") or 0),
            "provider_call_count": (
                int(meta["provider_call_count"])
                if "provider_call_count" in meta
                else int(meta.get("attempt_count") or 0)
            ),
            "semantic_invocation_count": int(
                meta.get("semantic_invocation_count") or 0
            ),
            "serial_fallback_count": int(
                meta.get("serial_fallback_count") or 0
            ),
            "initial_valid_message_count": int(
                meta.get("initial_valid_message_count") or 0
            ),
            "initial_invalid_message_count": int(
                meta.get("initial_invalid_message_count") or 0
            ),
            "initial_invalid_error_counts": copy.deepcopy(
                meta.get("initial_invalid_error_counts") or {}
            ),
            "initial_invalid_message_observations": project_semantic_diagnostics(
                meta.get("initial_invalid_message_observations")
            ),
            "recovered_message_count": int(
                meta.get("recovered_message_count") or 0
            ),
            "unresolved_message_count": int(
                meta.get("unresolved_message_count") or 0
            ),
            "unresolved_error_counts": copy.deepcopy(
                meta.get("unresolved_error_counts") or {}
            ),
            "unresolved_message_observations": project_semantic_diagnostics(
                meta.get("unresolved_message_observations")
            ),
            "semantic_contract_version": meta.get(
                "semantic_contract_version"
            ),
            "pipeline": meta.get("pipeline"),
            "callFailed": True,
            "call_failed": True,
            "failure_category": meta.get("failure_category"),
            "error": meta.get("error"),
            "meta": copy.deepcopy(meta),
        }
        self.llm_calls.append(call)
        self.llm_calls[:] = self.llm_calls[-500:]
        return call

    def snapshot(self) -> dict[str, Any]:
        metrics = dict(self.metrics)
        metrics["readyCandidates"] = sum(
            1 for item in self.candidates if item.get("status") == "pending"
        )
        streams = _project_work_streams(
            self.goal_tracks,
            self.candidates,
            self.tasks.values(),
            self.agent_tasks,
        )
        return {
            "schemaVersion": "6.5",
            "metrics": metrics,
            "groupMembers": copy.deepcopy(self.group_members),
            "group_members": copy.deepcopy(self.group_members),
            "messages": copy.deepcopy(self.messages),
            "tasks": copy.deepcopy(list(self.tasks.values())),
            "candidates": copy.deepcopy(self.candidates),
            "decisions": copy.deepcopy(self.decisions),
            "llmCalls": copy.deepcopy(self.llm_calls),
            "llm_calls": copy.deepcopy(self.llm_calls),
            "agentTasks": copy.deepcopy(self.agent_tasks),
            "agent_tasks": copy.deepcopy(self.agent_tasks),
            "goalTracks": copy.deepcopy(self.goal_tracks),
            "goal_tracks": copy.deepcopy(self.goal_tracks),
            "actionPlans": copy.deepcopy(self.action_plans),
            "action_plans": copy.deepcopy(self.action_plans),
            "goalAttempts": copy.deepcopy(self.goal_attempts),
            "goal_attempts": copy.deepcopy(self.goal_attempts),
            "goalDiagnoses": copy.deepcopy(self.goal_diagnoses),
            "goal_diagnoses": copy.deepcopy(self.goal_diagnoses),
            "goalInquiries": copy.deepcopy(self.goal_inquiries),
            "goal_inquiries": copy.deepcopy(self.goal_inquiries),
            "interventionObligations": copy.deepcopy(
                self.intervention_obligations
            ),
            "intervention_obligations": copy.deepcopy(
                self.intervention_obligations
            ),
            "canonicalWorkProjections": copy.deepcopy(
                self.canonical_work_projections
            ),
            "canonical_work_projections": copy.deepcopy(
                self.canonical_work_projections
            ),
            "nativeTaskContracts": copy.deepcopy(self.native_task_contracts),
            "native_task_contracts": copy.deepcopy(self.native_task_contracts),
            "nativeTaskContractAliases": copy.deepcopy(
                self.native_task_contract_aliases
            ),
            "native_task_contract_aliases": copy.deepcopy(
                self.native_task_contract_aliases
            ),
            "compiledTaskContractWorkRefs": sorted(
                self.compiled_task_contract_work_refs
            ),
            "attemptedTaskContractWorkRefs": sorted(
                self.attempted_task_contract_work_refs
            ),
            "compiledTaskContractBoundaries": sorted(
                self.compiled_task_contract_boundaries
            ),
            "attemptedTaskContractBoundaries": sorted(
                self.attempted_task_contract_boundaries
            ),
            "consumedActionPlanKeys": sorted(self.consumed_action_plan_keys),
            "workStreams": streams,
            "work_streams": streams,
        }

    def restore(self, snapshot: dict[str, Any] | None) -> None:
        if not snapshot:
            self.reset()
            return
        data = copy.deepcopy(snapshot)
        self.messages = list(data.get("messages") or [])[-500:]
        raw_tasks = data.get("tasks") or []
        self.tasks = {
            str(item.get("id")): item
            for item in (
                raw_tasks.values() if isinstance(raw_tasks, dict) else raw_tasks
            )
            if isinstance(item, dict) and item.get("id")
        }
        self.candidates = list(data.get("candidates") or [])
        self.decisions = list(data.get("decisions") or [])[-500:]
        self.llm_calls = list(data.get("llmCalls") or data.get("llm_calls") or [])[-500:]
        self.agent_tasks = list(data.get("agentTasks") or data.get("agent_tasks") or [])[-500:]
        self.goal_tracks = list(data.get("goalTracks") or data.get("goal_tracks") or [])
        self.action_plans = list(data.get("actionPlans") or data.get("action_plans") or [])
        self.goal_attempts = list(data.get("goalAttempts") or data.get("goal_attempts") or [])
        self.goal_diagnoses = list(data.get("goalDiagnoses") or data.get("goal_diagnoses") or [])
        self.goal_inquiries = list(data.get("goalInquiries") or data.get("goal_inquiries") or [])
        self.intervention_obligations = list(
            data.get("interventionObligations")
            or data.get("intervention_obligations")
            or []
        )
        self.canonical_work_projections = dict(
            data.get("canonicalWorkProjections")
            or data.get("canonical_work_projections")
            or {}
        )
        self.native_task_contracts = dict(
            data.get("nativeTaskContracts")
            or data.get("native_task_contracts")
            or {}
        )
        self.native_task_contract_aliases = dict(
            data.get("nativeTaskContractAliases")
            or data.get("native_task_contract_aliases")
            or {}
        )
        self.compiled_task_contract_work_refs = set(
            data.get("compiledTaskContractWorkRefs")
            or data.get("compiled_task_contract_work_refs")
            or []
        )
        self.attempted_task_contract_work_refs = set(
            data.get("attemptedTaskContractWorkRefs")
            or data.get("attempted_task_contract_work_refs")
            or self.compiled_task_contract_work_refs
        )
        self.compiled_task_contract_boundaries = set(
            data.get("compiledTaskContractBoundaries")
            or data.get("compiled_task_contract_boundaries")
            or []
        )
        self.attempted_task_contract_boundaries = set(
            data.get("attemptedTaskContractBoundaries")
            or data.get("attempted_task_contract_boundaries")
            or self.compiled_task_contract_boundaries
        )
        self.consumed_action_plan_keys = set(
            data.get("consumedActionPlanKeys") or []
        )
        defaults = self.metrics if hasattr(self, "metrics") else {}
        self.metrics = {
            **{
                "totalMessages": 0,
                "analyzedMessages": 0,
                "skippedMessages": 0,
                "committedEvents": 0,
                "candidateEvents": 0,
                "ignoredEvents": 0,
                "autoPromotedTasks": 0,
                "manualPromotedTasks": 0,
            },
            **defaults,
            **dict(data.get("metrics") or {}),
        }
        self.group_members = copy.deepcopy(
            data.get("groupMembers") or data.get("group_members") or self.group_members
        )

    def confirm_candidate(
        self,
        candidate_id: str,
        *,
        actor: str = "human",
        reason: str | None = None,
    ) -> dict[str, Any]:
        candidate = self._candidate(candidate_id)
        if candidate.get("status") != "pending":
            raise ValueError("candidate_not_pending")
        task = _task_record(new_id("task"), candidate.get("title") or "未命名任务")
        for key in _TASK_FIELDS:
            if key in candidate:
                task[key] = copy.deepcopy(candidate[key])
        inherit_work_lineage(task, candidate)
        task.update({
            "revision": 1,
            "source_candidate_id": candidate_id,
            "authorization_status": "verified",
            "updated_at": now_iso(),
        })
        self.tasks[task["id"]] = task
        source_ref = f"candidate:{candidate_id}"
        target_ref = f"task:{task['id']}"
        native_state = self.native_task_contracts.get(source_ref)
        if native_state is not None:
            projected = copy.deepcopy(native_state)
            projected["work_ref"] = target_ref
            self.native_task_contracts[target_ref] = projected
            self.native_task_contract_aliases[source_ref] = target_ref
        candidate.update({
            "status": "merged",
            "target_task_id": task["id"],
            "confirmed_by": actor,
            "confirmed_at": now_iso(),
            "confirmation_reason": reason,
        })
        self.metrics["manualPromotedTasks"] += 1
        return {"candidate": candidate, "task": task, "task_created": True}

    def reject_candidate(
        self,
        candidate_id: str,
        *,
        actor: str = "human",
        reason: str | None = None,
    ) -> dict[str, Any]:
        candidate = self._candidate(candidate_id)
        if candidate.get("status") != "pending":
            raise ValueError("candidate_not_pending")
        candidate.update({
            "status": "ignored",
            "rejected_by": actor,
            "rejected_at": now_iso(),
            "reject_reason": reason,
        })
        self.metrics["ignoredEvents"] += 1
        return {"candidate": candidate}

    def confirm_agent_task(
        self,
        agent_task_id: str,
        *,
        actor: str = "human",
        reason: str | None = None,
    ) -> dict[str, Any]:
        task = next(
            (item for item in self.agent_tasks if item.get("id") == agent_task_id),
            None,
        )
        if task is None:
            raise KeyError("agent_task_not_found")
        task.update({
            "status": "ready_to_dispatch",
            "dispatch_ready": True,
            "dispatch_authorized_by": actor,
            "dispatch_authorized_at": now_iso(),
            "dispatch_authorization_reason": reason,
            "updated_at": now_iso(),
        })
        return {"agent_task": task, "agentTask": task}

    def _candidate(self, candidate_id: str) -> dict[str, Any]:
        for item in self.candidates:
            if item.get("id") == candidate_id:
                return item
        raise KeyError("candidate_not_found")

    def finalize_batch_goal_action_decisions(self, _items: list[dict[str, Any]]) -> None:
        return None


_TASK_FIELDS = (
    "created_by", "task_kind", "required_capabilities", "title", "objective", "deliverable",
    "owner", "accountable_owner", "execution_owner", "participants",
    "reviewers", "approvers", "delivery_recipients", "deadline", "priority", "scope", "inputs",
    "execution_steps", "user_execution_plan", "acceptance_criteria",
    "constraints", "dependencies", "risks", "evidence_message_ids",
    "confidence", "readiness_score", "missing_fields", "is_runnable",
)


def _task_record(task_id: str, title: str) -> dict[str, Any]:
    now = now_iso()
    return {
        "id": task_id,
        "work_intent_id": f"work_intent_{task_id}",
        "canonical_work_id": f"work_intent_{task_id}",
        "is_active_projection": True,
        "revision": 0,
        "task_kind": "general",
        "required_capabilities": [],
        "title": title or "未命名任务",
        "objective": None,
        "deliverable": None,
        "status": "active",
        "created_by": None,
        "owner": None,
        "accountable_owner": None,
        "execution_owner": None,
        "participants": [],
        "reviewers": [],
        "approvers": [],
        "delivery_recipients": [],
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
        "confidence": 0.0,
        "readiness_score": 0,
        "missing_fields": [],
        "is_runnable": False,
        "created_at": now,
        "updated_at": now,
        "history": [],
    }


def _project_work_streams(
    goals: list[dict[str, Any]],
    candidates: list[dict[str, Any]],
    tasks: Any,
    agent_tasks: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    streams: list[dict[str, Any]] = []
    for kind, records in (
        ("goal", goals), ("candidate", candidates), ("task", list(tasks)),
    ):
        for item in records:
            if not isinstance(item, dict):
                continue
            streams.append({
                "id": item.get("canonical_work_id") or item.get("work_intent_id") or item.get("id"),
                "recordType": kind,
                "recordId": item.get("id"),
                "title": item.get("title") or item.get("goal") or "未命名工作",
                "status": item.get("status"),
                "revision": item.get("revision", 0),
                "agentTaskIds": [
                    task.get("id")
                    for task in agent_tasks
                    if task.get("source_task_id") == item.get("id")
                    or task.get("source_track_id") == item.get("id")
                ],
            })
    return streams


__all__ = ["RuntimeStateStore", "new_id", "now_iso", "_task_record"]
