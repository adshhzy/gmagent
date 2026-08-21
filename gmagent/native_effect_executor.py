from __future__ import annotations

"""Authoritative effect boundary for native TaskDelta traffic.

The language model produces observations.  Identity resolution and mutation
authorization produce commands.  The pure reducer produces canonical state.
This module is the only native-v3 component allowed to make that state visible
to runtime Candidate/Task DTOs and to invoke the retained lifecycle adapter.

``TaskStateStore.merge_intent`` is intentionally still used for Goal,
Candidate/Task lifecycle, AgentTask and audit compatibility.  It no longer owns
native task facts: it receives an authorization-filtered compatibility view and
the canonical projection is applied both before policy compilation and after
new runtime IDs have been allocated.
"""

import copy
from typing import Any

from .canonical_projection import project_canonical_state_to_runtime_record
from .schema import ChatMessage, IntentResult
from .state_merger import TaskStateStore


class NativeEffectInvariantError(RuntimeError):
    """Raised when a native effect would cross an unverified authority edge."""


def stage_native_reducer_view(
    state_store: TaskStateStore,
    meta: dict[str, Any],
) -> dict[str, Any]:
    """Project exact existing work before Policy Compiler reads runtime state."""

    pending = meta.get("_native_reducer_pending_states")
    if not isinstance(pending, dict):
        pending = {}
    staged: list[dict[str, Any]] = []
    for work_key, canonical_state in pending.items():
        if not isinstance(canonical_state, dict) or work_key.startswith(
            "new_intent:"
        ):
            continue
        projection = _project_one_runtime_record(
            state_store,
            work_key,
            canonical_state,
        )
        if projection is not None:
            staged.append(projection)
    report = {
        "authority": "canonical_task_delta_reducer",
        "stage": "pre_policy",
        "projectedRecords": staged,
    }
    meta["native_reducer_staging"] = report
    return report


def execute_native_effects(
    state_store: TaskStateStore,
    message: ChatMessage,
    result: IntentResult,
    meta: dict[str, Any],
) -> dict[str, Any]:
    """Execute lifecycle/effect adapters and atomically commit reducer state."""

    _verify_native_effect_invariants(meta)
    pending = meta.get("_native_reducer_pending_states")
    if not isinstance(pending, dict):
        pending = {}

    lifecycle_result = _v5_lifecycle_projection(result, meta)
    merge_result = state_store.merge_intent(
        message,
        lifecycle_result,
        meta,
    )
    merge_actions = [
        item
        for item in (
            merge_result.get("merge_actions")
            or merge_result.get("mergeActions")
            or []
        )
        if isinstance(item, dict)
    ]
    policy_action = str((meta.get("policy_verdict") or {}).get("action") or "")
    if (
        policy_action == "create_agent_task"
        and result.canonical_task_deltas
        and not str(meta.get("agent_task_id") or "").strip()
    ):
        raise NativeEffectInvariantError(
            "create_agent_task verdict did not materialize an AgentTask "
            "envelope: record_action="
            f"{meta.get('agent_task_record_action')!r}, "
            f"projection={meta.get('agent_task_projection_suppressed')!r}, "
            f"merge_modes={[item.get('mode') for item in merge_actions]!r}, "
            f"branch={meta.get('agent_task_branch_trace')!r}"
        )
    commands = [
        item
        for item in (meta.get("mutation_authorization") or {}).get(
            "commands", []
        )
        if isinstance(item, dict)
    ]
    commands_by_work: dict[str, list[dict[str, Any]]] = {}
    for command in commands:
        commands_by_work.setdefault(
            str(command.get("work_key") or ""), []
        ).append(command)

    stored_keys: list[str] = []
    runtime_projections: list[dict[str, Any]] = []
    unbound_new_intents: list[str] = []
    for source_work_key, canonical_state in pending.items():
        if not isinstance(canonical_state, dict):
            continue
        target_keys = (
            [] if source_work_key.startswith("new_intent:")
            else [source_work_key]
        )
        for command in commands_by_work.get(source_work_key) or []:
            try:
                delta_index = int(command.get("source_delta_index"))
            except (TypeError, ValueError):
                continue
            if delta_index < 0 or delta_index >= len(merge_actions):
                continue
            action = merge_actions[delta_index]
            task_id = str(
                action.get("task_id")
                or action.get("target_task_id")
                or ""
            ).strip()
            candidate_id = str(action.get("candidate_id") or "").strip()
            if task_id and task_id in state_store.tasks:
                target_keys.append(f"task:{task_id}")
            if candidate_id and _candidate_exists(state_store, candidate_id):
                target_keys.append(f"candidate:{candidate_id}")
        target_keys = list(dict.fromkeys(target_keys))
        if not target_keys:
            if source_work_key.startswith("new_intent:"):
                unbound_new_intents.append(source_work_key)
            continue
        for target_key in target_keys:
            state_store.canonical_work_projections[target_key] = copy.deepcopy(
                canonical_state
            )
            stored_keys.append(target_key)
            projection = _project_one_runtime_record(
                state_store,
                target_key,
                canonical_state,
            )
            if projection is not None:
                runtime_projections.append(projection)

    revision_reconciliations = (
        _reconcile_current_agent_task_source_revisions(
            state_store,
            message_id=message.id,
        )
    )

    meta.pop("_native_reducer_pending_states", None)
    commit = {
        "mode": "canonical_fact_authority",
        "effect_authority": True,
        "executor": "native_effect_executor.v1",
        "lifecycle_adapter": "TaskStateStore",
        "stored_keys": list(dict.fromkeys(stored_keys)),
        "unbound_new_intents": unbound_new_intents,
        "runtime_projections": runtime_projections,
        "agent_task_revision_reconciliations": revision_reconciliations,
        "persisted_projection_count": len(
            state_store.canonical_work_projections
        ),
    }
    safety = state_store.enforce_execution_safety_invariants(
        reason="post_native_effect_execution"
    )
    if safety["changed_record_ids"]:
        commit["execution_safety_projection"] = safety
    meta["canonical_reducer_commit"] = commit
    meta["effect_executor"] = {
        "version": "1.0",
        "authority": "policy_verdict_and_canonical_reducer",
        "taskFactAuthority": "canonical_task_delta_reducer",
        "interactionAuthority": "policy_verdict",
        "lifecycleAdapter": "TaskStateStore",
        "status": "committed",
    }
    persisted_llm_call = (
        merge_result.get("llm_call")
        or merge_result.get("llmCall")
    )
    if isinstance(persisted_llm_call, dict):
        persisted_llm_call["canonical_reducer_commit"] = copy.deepcopy(
            commit
        )
        persisted_llm_call["effect_executor"] = copy.deepcopy(
            meta["effect_executor"]
        )
    return merge_result


def _v5_lifecycle_projection(
    result: IntentResult,
    meta: dict[str, Any],
) -> IntentResult:
    """Remove duplicate Goal ownership for TaskDelta-backed execution.

    The unified model emits MessageAct and TaskDelta together so both views are
    observable.  When a TaskDelta already owns durable execution, projecting
    its task-bearing MessageAct into Goal orchestration creates a second
    execution envelope and can suppress the canonical AgentTask.  The retained
    lifecycle adapter therefore receives a mechanical compatibility copy:
    query/social/safety acts remain, while acts backed by the same task evidence
    stay in the immutable semantic result and are not persisted as duplicate
    Goals.
    """

    if (
        not str(meta.get("semantic_contract_version") or "").startswith("5.")
        or not result.canonical_task_deltas
    ):
        return result
    task_evidence = {
        str(message_id)
        for delta in result.canonical_task_deltas
        if isinstance(delta, dict)
        for message_id in delta.get("evidence_message_ids") or []
        if str(message_id or "").strip()
    }
    retained = []
    suppressed = []
    non_task_kinds = {
        "none", "informational_query", "realtime_query", "coordination",
        "safety",
    }
    for index, act in enumerate(result.message_acts):
        overlaps_task = bool(
            task_evidence.intersection(act.evidence_message_ids)
        )
        if overlaps_task and act.semantic_kind not in non_task_kinds:
            suppressed.append({
                "act_index": index,
                "semantic_kind": act.semantic_kind,
                "reason": "task_delta_owns_durable_execution",
            })
        else:
            retained.append(act.model_copy(deep=True))
    if not suppressed:
        return result
    projected = result.model_copy(deep=True)
    projected.message_acts = retained
    meta["lifecycle_projection"] = {
        "version": "5.0",
        "semanticResultPreserved": True,
        "suppressedDuplicateGoalActs": suppressed,
        "retainedActCount": len(retained),
    }
    return projected


def _verify_native_effect_invariants(meta: dict[str, Any]) -> None:
    contract = meta.get("task_delta_contract") or {}
    if contract.get("source") != "native_v3":
        raise NativeEffectInvariantError(
            "native effect executor requires a native_v3 contract"
        )
    verdict = meta.get("policy_verdict") or {}
    if verdict.get("authority") != "deterministic_policy":
        raise NativeEffectInvariantError(
            "native effects require an immutable deterministic PolicyVerdict"
        )
    reducer = meta.get("native_reducer") or meta.get(
        "native_reducer_shadow"
    ) or {}
    if reducer and reducer.get("deterministic") is not True:
        raise NativeEffectInvariantError(
            "native reducer replay must be deterministic before effects"
        )


def _project_one_runtime_record(
    state_store: TaskStateStore,
    work_key: str,
    canonical_state: dict[str, Any],
) -> dict[str, Any] | None:
    record_type, separator, record_id = str(work_key).partition(":")
    if not separator or record_type not in {"candidate", "task"}:
        return None
    record = (
        state_store.tasks.get(record_id)
        if record_type == "task"
        else next((
            item
            for item in state_store.candidates
            if str(item.get("id") or "") == record_id
        ), None)
    )
    if not isinstance(record, dict):
        return None
    state_store.canonical_work_projections[work_key] = copy.deepcopy(
        canonical_state
    )
    record["canonical_projection_key"] = work_key
    record["canonical_projection_revision"] = int(
        canonical_state.get("revision") or 0
    )
    return project_canonical_state_to_runtime_record(
        record,
        canonical_state,
        record_type=record_type,
    )


def _candidate_exists(state_store: TaskStateStore, candidate_id: str) -> bool:
    return any(
        str(item.get("id") or "") == candidate_id
        for item in state_store.candidates
        if isinstance(item, dict)
    )


def _reconcile_current_agent_task_source_revisions(
    state_store: TaskStateStore,
    *,
    message_id: str,
) -> list[dict[str, Any]]:
    """Bind current-message AgentTasks to the committed source revision.

    The retained lifecycle adapter can create/refresh an AgentTask before the
    canonical reducer projection replaces its source Candidate revision.  The
    AgentTask is part of that same atomic effect, so its optimistic-lock
    revision must be rebound to the final source revision.  Older AgentTasks
    are intentionally untouched: a genuinely stale task must remain visible
    to the normal safety-invariant pass.
    """

    candidates = {
        str(item.get("id") or ""): item
        for item in state_store.candidates
        if isinstance(item, dict) and str(item.get("id") or "").strip()
    }
    reconciliations: list[dict[str, Any]] = []
    for agent_task in state_store.agent_tasks:
        if not isinstance(agent_task, dict):
            continue
        if message_id not in {
            str(agent_task.get("created_from_message_id") or ""),
            str(agent_task.get("refresh_message_id") or ""),
        }:
            continue
        source_id = str(agent_task.get("source_track_id") or "").strip()
        source = candidates.get(source_id)
        if source is None:
            continue
        committed_revision = int(source.get("revision") or 0)
        prior_revision = int(agent_task.get("source_track_revision") or 0)
        if committed_revision == prior_revision:
            continue
        agent_task["source_track_revision"] = committed_revision
        reconciliations.append({
            "agent_task_id": str(agent_task.get("id") or ""),
            "source_track_id": source_id,
            "prior_revision": prior_revision,
            "committed_revision": committed_revision,
            "reason": "same_effect_canonical_projection",
        })
    return reconciliations


__all__ = [
    "NativeEffectInvariantError",
    "execute_native_effects",
    "stage_native_reducer_view",
]
