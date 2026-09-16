from __future__ import annotations

"""Create execution envelopes only from accepted execution proposals."""

import copy
from typing import Any

from ..action_protocol.contracts import ActionPlan, ProposalVerdict
from ..domain_contracts import ExecutionProposal, UnifiedMessageObservation
from ..schema import ChatMessage
from .state_store import RuntimeStateStore, now_iso
from .retry_projection import project_queued_retry


def project_agent_tasks(
    store: RuntimeStateStore,
    message: ChatMessage,
    observation: UnifiedMessageObservation,
    plan: ActionPlan,
    merge_actions: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    created: list[dict[str, Any]] = []
    verdicts = {
        item.proposal_id: item
        for item in plan.verdicts
        if item.proposal_kind == "execution" and item.verdict == "ACCEPT"
    }
    for proposal in plan.execution_actions:
        verdict = verdicts[proposal.proposal_id]
        created.extend(_project_proposal(
            store,
            message,
            observation,
            plan,
            proposal,
            verdict,
            merge_actions,
        ))
    return created


def _project_proposal(
    store: RuntimeStateStore,
    message: ChatMessage,
    observation: UnifiedMessageObservation,
    plan: ActionPlan,
    proposal: ExecutionProposal,
    verdict: ProposalVerdict,
    merge_actions: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    if proposal.action in {"request_approval", "stop_execution"}:
        return []
    indexes = proposal.source_delta_indexes or (None,)
    agents = verdict.resolved_agent_refs or (None,)
    if len(indexes) == len(agents):
        pairs = list(zip(indexes, agents, strict=True))
    elif len(agents) == 1:
        pairs = [(index, agents[0]) for index in indexes]
    elif len(indexes) == 1:
        pairs = [(indexes[0], agent) for agent in agents]
    else:
        pairs = [(index, None) for index in indexes]
    result: list[dict[str, Any]] = []
    for ordinal, (delta_index, agent) in enumerate(pairs):
        task_id, candidate_id = _source_ids(
            delta_index,
            verdict,
            merge_actions,
            observation,
        )
        delta = (
            observation.task_deltas[delta_index]
            if isinstance(delta_index, int)
            and 0 <= delta_index < len(observation.task_deltas)
            else None
        )
        task = store.tasks.get(str(task_id or ""))
        source_candidate = next(
            (
                item for item in store.candidates
                if str(item.get("id") or "") == str(candidate_id or "")
            ),
            {},
        )
        source = task or source_candidate
        envelope_id = (
            f"agent_task_{plan.validation_digest[:16]}_"
            f"{proposal.proposal_id}_{ordinal}"
        )
        existing = next(
            (item for item in store.agent_tasks if item.get("id") == envelope_id),
            None,
        )
        if existing is not None:
            result.append(existing)
            continue
        invoke_agent = proposal.action == "invoke_agent"
        needs_planning = proposal.action in {
            "decompose_task", "dispatch_execution_graph",
        }
        waits_for_dependency = bool(
            proposal.action == "dispatch_agent"
            and str(source.get("status") or "").casefold() == "blocked"
            and source.get("dependencies")
        )
        now = now_iso()
        envelope = {
            "id": envelope_id,
            "schema_version": "2.0",
            "status": (
                "ready_to_plan" if needs_planning else
                "waiting_dependency" if waits_for_dependency else
                "ready_to_dispatch"
            ),
            "planning_ready": needs_planning,
            "dispatch_ready": not needs_planning and not waits_for_dependency,
            "waiting_for_dependency": waits_for_dependency,
            "planning_request_type": (
                "one_shot_agent_query"
                if invoke_agent else
                "user_execution_graph"
                if proposal.action == "dispatch_execution_graph"
                else "autonomous_decomposition"
                if needs_planning else "single_agent_execution"
            ),
            "source_action_plan_id": plan.action_plan_id,
            "source_proposal_id": proposal.proposal_id,
            "source_task_id": task_id,
            "source_track_id": candidate_id,
            "source_track_revision": (
                int(source_candidate.get("revision") or 0)
                if isinstance(source_candidate, dict) and source_candidate
                else None
            ),
            "source_task_revision": (
                int(task.get("revision") or 0) if isinstance(task, dict) else None
            ),
            "message_id": message.id,
            "group_id": message.group_id,
            "requester": message.author,
            "title": (
                str(proposal.instruction or "")[:120]
                if invoke_agent else source.get("title") or _delta_title(delta)
            ),
            "objective": (
                proposal.instruction if invoke_agent else source.get("objective")
            ),
            "deliverable": source.get("deliverable"),
            "target_agent": agent,
            "suggested_target_agent": agent,
            "recommended_team": list(verdict.resolved_agent_refs),
            "required_capabilities": list(proposal.required_capabilities),
            "deadline": source.get("deadline"),
            "scope": copy.deepcopy(source.get("scope") or []),
            "inputs": copy.deepcopy(source.get("inputs") or []),
            "execution_steps": copy.deepcopy(source.get("execution_steps") or []),
            "user_execution_plan": copy.deepcopy(
                source.get("user_execution_plan")
                or (
                    delta.user_execution_plan.model_dump()
                    if delta is not None and delta.user_execution_plan is not None
                    else None
                )
            ),
            "acceptance_criteria": copy.deepcopy(
                source.get("acceptance_criteria") or []
            ),
            "constraints": copy.deepcopy(source.get("constraints") or []),
            "dependencies": copy.deepcopy(source.get("dependencies") or []),
            "risks": copy.deepcopy(source.get("risks") or []),
            "evidence_message_ids": list(dict.fromkeys([
                message.id,
                *(delta.evidence_message_ids if delta is not None else []),
            ])),
            "reason_codes": [
                proposal.reason_code,
                "v6_validated_action_plan",
            ],
            "effect_level": proposal.effect_level,
            "execution_kind": "one_shot" if invoke_agent else "durable",
            "persistence": "ephemeral" if invoke_agent else "durable",
            "formal_task_required": not invoke_agent,
            "created_at": now,
            "updated_at": now,
            "revision": 1,
        }
        store.agent_tasks.append(envelope)
        if (
            proposal.action == "dispatch_agent"
            and isinstance(task, dict)
            and agent
        ):
            task["execution_owner"] = agent
            task["execution_owner_source_agent_task_id"] = envelope_id
            task["updated_at"] = now
            project_queued_retry(
                store, task, envelope, followup=observation.execution_followup,
                message_id=message.id, at=now,
            )
        result.append(envelope)
    return result


def _source_ids(
    delta_index: int | None,
    verdict: ProposalVerdict,
    merge_actions: list[dict[str, Any]],
    observation: UnifiedMessageObservation,
) -> tuple[str | None, str | None]:
    task_id: str | None = None
    candidate_id: str | None = None
    if isinstance(delta_index, int) and delta_index < len(merge_actions):
        action = merge_actions[delta_index]
        task_id = str(action.get("task_id") or "") or None
        candidate_id = str(action.get("candidate_id") or "") or None
    work_ref = verdict.resolved_work_ref
    if work_ref and ":" in work_ref:
        kind, ref_id = work_ref.split(":", 1)
        if kind == "task":
            task_id = ref_id
        elif kind == "candidate":
            candidate_id = ref_id
    if (
        task_id is None
        and candidate_id is None
        and isinstance(delta_index, int)
        and 0 <= delta_index < len(observation.task_deltas)
    ):
        delta = observation.task_deltas[delta_index]
        if delta.link_type == "task" and delta.link_id:
            task_id = delta.link_id
        elif delta.link_type == "candidate" and delta.link_id:
            candidate_id = delta.link_id
    return task_id, candidate_id


def _delta_title(delta: Any) -> str:
    if delta is None:
        return "未命名任务"
    return next(
        (
            str(item.value)
            for item in delta.field_ops
            if item.field == "title" and str(item.value or "").strip()
        ),
        "未命名任务",
    )


__all__ = ["project_agent_tasks"]
