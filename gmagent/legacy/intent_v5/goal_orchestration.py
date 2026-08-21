from __future__ import annotations

import copy
import os
import re
import uuid
from datetime import UTC, datetime
from itertools import combinations
from typing import Any
from zoneinfo import ZoneInfo

from ...schema import ChatMessage, IntentResult, MessageAct, MessageFact, TaskEvent
from ...interaction_policy import (
    goal_inquiry_query_types as _goal_inquiry_query_types,
    is_internal_work_state_inquiry_text,
)
from ...group_member_policy import has_configured_agent, is_agent_member
from ...semantic_policy import (
    classify_specific_domains,
    classify_work_domains,
    extract_distinctive_identifiers,
    specific_domain_families,
    is_narrower_bundle_facet,
    looks_like_composite_bundle,
    looks_like_task_deferral,
    semantic_texts_match,
    terminal_action_target_is_grounded,
)


MAX_GOAL_TRACKS = 120
MAX_ACTION_PLANS = 120
MAX_GOAL_ATTEMPTS = 160
MAX_GOAL_DIAGNOSES = 160
MAX_GOAL_INQUIRIES = 160
ACTIVE_GOAL_STATUSES = {
    "collecting",
    "ready",
    "awaiting_confirmation",
    "authorized",
    "queued",
    "executing",
    "waiting",
}
NON_TRACKED_ACTS = {"social", "acknowledge"}
TASK_BOUND_SEMANTIC_KINDS = {
    "durable_work",
    "task_update",
    "one_shot_action",
    "transformation_request",
    "scheduled_action",
}
SEMANTIC_STRENGTH = {
    "none": 0,
    "coordination": 1,
    "informational_query": 2,
    "realtime_query": 2,
    "business_lookup": 3,
    "diagnostic_request": 3,
    "transformation_request": 3,
    "one_shot_action": 4,
    "scheduled_action": 4,
    "durable_work": 5,
    "task_update": 6,
    "privileged_action": 7,
    "safety": 8,
}
DURABILITY_STRENGTH = {
    "immediate": 0,
    "session": 1,
    "scheduled": 2,
    "durable": 3,
}
EFFECT_STRENGTH = {
    "none": 0,
    "read_only": 1,
    "reversible": 2,
    "privileged": 3,
    "destructive": 4,
}


def build_goal_state_summary(
    goal_tracks: list[dict[str, Any]],
    *,
    query_text: str | None = None,
    limit: int = 12,
) -> dict[str, Any]:
    query_tokens = _tokens(query_text or "")
    scored: list[tuple[float, int, dict[str, Any]]] = []
    for index, goal in enumerate(goal_tracks):
        if not isinstance(goal, dict) or not goal.get("id"):
            continue
        status = str(goal.get("status") or "")
        score = 10.0 if status in ACTIVE_GOAL_STATUSES else 0.0
        if query_tokens:
            blob = " ".join([
                str(goal.get("goal") or ""),
                str(goal.get("semantic_key") or ""),
                " ".join(str(value) for value in (goal.get("facts") or {}).values()),
            ])
            score += len(query_tokens & _tokens(blob)) * 1.5
        scored.append((score, index, goal))
    selected = [
        goal
        for _score, _index, goal in sorted(
            scored,
            key=lambda item: (item[0], item[1]),
            reverse=True,
        )[: max(1, limit)]
    ]
    return {
        "goal_tracks": [
            {
                "id": goal.get("id"),
                "semantic_key": goal.get("semantic_key"),
                "semantic_kind": goal.get("semantic_kind"),
                "goal": goal.get("goal"),
                "status": goal.get("status"),
                "durability": goal.get("durability"),
                "requested_effect": goal.get("requested_effect"),
                "facts": goal.get("facts") or {},
                "fact_provenance": goal.get("fact_provenance") or {},
                "task_facts": goal.get("task_facts") or [],
                "participants": goal.get("participants") or [],
                "query_profile": goal.get("query_profile"),
                "required_capabilities": goal.get("required_capabilities") or [],
                "primary_required_capability": goal.get(
                    "primary_required_capability"
                ),
                "required_capability_concepts": (
                    goal.get("required_capability_concepts") or []
                ),
                "revision": goal.get("revision"),
                "evidence_message_ids": goal.get("evidence_message_ids") or [],
                "task_refs": goal.get("task_refs") or [],
                "last_attempt_id": goal.get("last_attempt_id"),
                "last_diagnosis_id": goal.get("last_diagnosis_id"),
                "last_mutation": goal.get("last_mutation"),
                "execution_binding": goal.get("execution_binding"),
                "blocking_code": (
                    (goal.get("blocking_diagnosis") or {}).get("code")
                    if isinstance(goal.get("blocking_diagnosis"), dict)
                    else None
                ),
            }
            for goal in selected
        ]
    }


def merge_message_acts(
    *,
    goal_tracks: list[dict[str, Any]],
    action_plans: list[dict[str, Any]],
    goal_attempts: list[dict[str, Any]],
    goal_diagnoses: list[dict[str, Any]],
    goal_inquiries: list[dict[str, Any]],
    message: ChatMessage,
    intent_result: IntentResult,
    task_merge_actions: list[dict[str, Any]],
    group_members: list[dict[str, Any]],
    message_history: list[dict[str, Any]],
    gm_read_only_assistance_authorized: bool = False,
    derive_task_act_fallback: bool = True,
) -> dict[str, Any]:
    acts = list(intent_result.message_acts)
    task_bound_act_count = sum(
        1 for act in acts if act.semantic_kind in TASK_BOUND_SEMANTIC_KINDS
    )
    if (
        derive_task_act_fallback
        and task_bound_act_count < len(intent_result.task_events)
    ):
        # TaskEvent and MessageAct are two projections of the same ordered
        # semantic lanes. Providers occasionally omit only one MessageAct in a
        # compound response. Previously we repaired only an entirely empty act
        # list, silently dropping the remaining task lifecycle event.
        acts.extend(derive_task_message_acts(
            message,
            intent_result.task_events[task_bound_act_count:],
        ))
        intent_result.message_acts = acts
    acts = _repair_access_phase_transition_acts(acts, message=message)
    acts = _augment_operational_ownership_resolution_acts(
        acts,
        message=message,
        goal_tracks=goal_tracks,
    )
    acts = _drop_duplicate_cross_goal_facets(
        acts,
        message=message,
        goal_tracks=goal_tracks,
    )
    acts = _coalesce_dependent_goal_acts(acts, message=message)
    intent_result.message_acts = acts

    goal_actions: list[dict[str, Any]] = []
    execution_commands: list[dict[str, Any]] = []
    interaction_commands: list[dict[str, Any]] = []
    planning_requests: list[dict[str, Any]] = []
    attempt_ids: list[str] = []
    diagnosis_ids: list[str] = []
    inquiry_ids: list[str] = []
    task_event_cursor = 0
    related_candidate_ids = {
        str(link.link_id)
        for link in intent_result.context_links
        if link.link_type == "candidate"
        and link.relation == "impacts"
        and link.confidence >= 0.75
        and str(link.link_id or "").strip()
    }
    for index, act in enumerate(acts):
        if message.id not in act.evidence_message_ids:
            act.evidence_message_ids.append(message.id)
        _repair_statement_question_act(act, message=message)
        _repair_cross_kind_information_question(
            act,
            message=message,
            act_index=index,
            goal_tracks=goal_tracks,
        )
        _repair_serial_adjacent_answer_link(
            act,
            message=message,
            goal_tracks=goal_tracks,
            message_history=message_history,
        )
        _repair_orphan_adjacent_fact_correction(
            act,
            message=message,
            goal_tracks=goal_tracks,
            message_history=message_history,
        )
        if (
            act.link_type == "new_goal"
            and act.operation == "reference"
            and act.act_type in {
                "question",
                "request",
                "proposal",
                "refine",
            }
        ):
            # A new goal cannot reference a pre-existing track. Providers
            # occasionally use "reference" to mean a read-only request; repair
            # that contradictory pair before goal resolution.
            act.operation = "open"
        if act.act_type in NON_TRACKED_ACTS or act.semantic_kind == "none":
            goal_actions.append({
                "act_index": index,
                "mode": "observed",
                "goal_id": None,
                "semantic_kind": act.semantic_kind,
            })
            continue
        if _is_unaddressed_group_human_query(
            act,
            intent_result=intent_result,
            gm_read_only_assistance_authorized=(
                gm_read_only_assistance_authorized
            ),
        ):
            # A question explicitly addressed to the human group is useful
            # conversational evidence, but it is not an executable GM Goal.
            # Persisting it as a ready informational Goal lets a later real
            # request attach to the wrong lifecycle and inherit irrelevant
            # capabilities. Existing exact Goal links are deliberately kept.
            goal_actions.append({
                "act_index": index,
                "mode": "observed",
                "goal_id": None,
                "semantic_kind": act.semantic_kind,
                "reason": "unaddressed_group_human_query",
            })
            continue

        task_event_index: int | None = None
        task_event: TaskEvent | None = None
        task_ref: dict[str, str] | None = None
        terminal_goal_repaired = False
        if (
            act.semantic_kind in TASK_BOUND_SEMANTIC_KINDS
            and task_event_cursor < len(intent_result.task_events)
        ):
            task_event_index = task_event_cursor
            task_event_cursor += 1
            task_event = (
                intent_result.task_events[task_event_index]
                if task_event_index < len(intent_result.task_events)
                else None
            )
            direct_kind = _direct_read_only_goal_kind(
                act,
                message,
                task_event,
            )
            if direct_kind:
                act.semantic_kind = direct_kind
            else:
                task_refs = _task_refs_for_act(
                    task_event_index,
                    act,
                    task_merge_actions,
                    intent_result.task_events,
                )
                task_ref = task_refs[0] if task_refs else None
                terminal_goal_repaired = _repair_terminal_goal_link(
                    act,
                    message=message,
                    task_event=task_event,
                    goal_tracks=goal_tracks,
                )
                if not terminal_goal_repaired:
                    _repair_task_projected_goal_link(
                        act,
                        message=message,
                        task_ref=task_ref,
                        related_task_refs=task_refs,
                        task_event=task_event,
                        task_merge_action=(
                            task_merge_actions[task_event_index]
                            if task_event_index is not None
                            and task_event_index < len(task_merge_actions)
                            else None
                        ),
                        goal_tracks=goal_tracks,
                    )
        if task_ref is None:
            _repair_stale_explicit_goal_link(
                act,
                message=message,
                act_index=index,
                goal_tracks=goal_tracks,
                message_history=message_history,
                group_members=group_members,
                task_event=task_event,
            )
        _correlate_new_goal(
            act,
            message=message,
            task_event=task_event,
            goal_tracks=goal_tracks,
            message_history=message_history,
        )
        _repair_unlinked_internal_goal_state_request(
            act,
            message=message,
            goal_tracks=goal_tracks,
            message_history=message_history,
        )

        goal = _resolve_goal(goal_tracks, act, message)
        goal = _enforce_task_projection_goal_ownership(
            goal_tracks,
            goal=goal,
            act=act,
            message=message,
            task_ref=task_ref,
            task_event=task_event,
            terminal_goal_repaired=terminal_goal_repaired,
            task_merge_action=(
                task_merge_actions[task_event_index]
                if task_event_index is not None
                and task_event_index < len(task_merge_actions)
                else None
            ),
        )
        if goal is not None and _is_goal_inquiry(message, act):
            inquiry, interaction = _record_goal_inquiry(
                goal=goal,
                act=act,
                message=message,
                goal_diagnoses=goal_diagnoses,
                group_members=group_members,
            )
            goal_inquiries.append(inquiry)
            inquiry_ids.append(inquiry["id"])
            if inquiry.get("diagnosis_id"):
                diagnosis_ids.append(str(inquiry["diagnosis_id"]))
            if not _actionable_interaction_answers_inquiry(
                interaction_commands,
                goal_id=str(goal.get("id") or ""),
                query_types=set(inquiry.get("query_types") or []),
            ):
                interaction_commands.append(interaction)
            goal_actions.append({
                "act_index": index,
                "mode": "inquiry",
                "goal_id": goal["id"],
                "goal_revision": goal["revision"],
                "semantic_kind": goal["semantic_kind"],
                "status": goal["status"],
                "inquiry_id": inquiry["id"],
                "diagnosis_id": inquiry.get("diagnosis_id"),
                "read_only": True,
            })
            continue
        if goal is not None and _is_internal_goal_state_request(message, act):
            # Rich status/owner/conflict summaries are already grounded by the
            # model against the supplied Goal and task state. Record the query
            # without mutating that Goal or replacing a good model response
            # with a generic capability/dispatch diagnosis.
            inquiry = _record_model_answered_goal_inquiry(
                goal=goal,
                act=act,
                message=message,
                goal_diagnoses=goal_diagnoses,
            )
            goal_inquiries.append(inquiry)
            inquiry_ids.append(inquiry["id"])
            if inquiry.get("diagnosis_id"):
                diagnosis_ids.append(str(inquiry["diagnosis_id"]))
            goal_actions.append({
                "act_index": index,
                "mode": "model_answered_inquiry",
                "goal_id": goal["id"],
                "goal_revision": goal["revision"],
                "semantic_kind": goal["semantic_kind"],
                "status": goal["status"],
                "inquiry_id": inquiry["id"],
                "diagnosis_id": inquiry.get("diagnosis_id"),
                "read_only": True,
            })
            continue
        if goal is None and act.operation in {"cancel", "resolve", "reference"}:
            goal_actions.append({
                "act_index": index,
                "mode": "unresolved",
                "goal_id": None,
                "semantic_kind": act.semantic_kind,
                "reason": "no matching goal track",
            })
            continue
        if goal is None:
            goal = _new_goal(message, act)
            parent_goal = _exact_parent_work_goal(goal_tracks, act)
            if parent_goal is not None and act.semantic_kind in {
                "informational_query",
                "realtime_query",
                "business_lookup",
            }:
                # A clarification/query is a separate short-lived lifecycle,
                # but it remains explicitly attached to the durable work whose
                # field it is clarifying.  Answers can therefore update the
                # parent without pretending that the query itself is a task.
                goal["parent_goal_id"] = str(parent_goal.get("id") or "")
            goal_tracks.append(goal)
            mode = "created"
            prior_status = None
            mutation = copy.deepcopy(goal.get("last_mutation") or {})
        else:
            prior_status = str(goal.get("status") or "")
            mode = "updated"
            mutation = _apply_act_to_goal(goal, message, act)
        parent_projection = _project_query_task_facts_to_parent(
            goal_tracks,
            query_goal=goal,
            act=act,
            message=message,
        )

        if group_members and not has_configured_agent(group_members):
            # Explicit human-only membership is a closed execution boundary.
            # Keep the Goal and human coordination state, but never advertise
            # authorization for multi-Agent planning that cannot exist here.
            goal["multi_agent_planning_authorized"] = False
            goal.pop("planning_authorized_by_message_id", None)

        if task_ref and task_ref not in goal["task_refs"]:
            goal["task_refs"].append(task_ref)
        if task_ref:
            goal["durability"] = "durable"
            # A formal Task reference proves that a collecting work Goal is
            # ready, but it must never reopen an explicit lifecycle result.
            # Cancellation, completion, privileged confirmation and waiting
            # states remain authoritative.
            if goal.get("status") == "collecting":
                goal["status"] = "ready"
        _apply_task_event_lifecycle_to_goal(
            goal,
            task_event=task_event,
            message=message,
            mutation=mutation,
        )
        absorbed_goal_ids = (
            _absorb_composite_subgoals(
                goal_tracks,
                parent_goal=goal,
                task_event=task_event,
                task_ref=task_ref,
                message=message,
                message_history=message_history,
                resolved_candidate_ids=(
                    task_merge_actions[task_event_index].get("resolved_candidate_ids", [])
                    if task_event_index is not None
                    and task_event_index < len(task_merge_actions)
                    else []
                ),
                related_candidate_ids=list(related_candidate_ids),
            )
            if task_ref and task_event is not None
            else []
        )

        commands, interactions, planning = _plan_goal_actions(
            goal=goal,
            act=act,
            message=message,
            group_members=group_members,
            prior_status=prior_status,
            message_history=message_history,
            action_plans=action_plans,
            mutation=mutation,
        )
        interactions = _revision_aware_interactions(
            goal=goal,
            message=message,
            interactions=interactions,
            action_plans=action_plans,
            mutation=mutation,
        )
        execution_commands.extend(commands)
        interaction_commands.extend(interactions)
        planning_request = planning.get("planning_request")
        if isinstance(planning_request, dict):
            planning_requests.append(copy.deepcopy(planning_request))
        attempt = _record_goal_attempt(
            goal=goal,
            message=message,
            planning=planning,
            commands=commands,
            interactions=interactions,
        )
        goal_attempts.append(attempt)
        attempt_ids.append(attempt["id"])
        diagnosis_payload = planning.get("diagnosis")
        diagnosis: dict[str, Any] | None = None
        if isinstance(diagnosis_payload, dict):
            diagnosis = _record_goal_diagnosis(
                goal=goal,
                attempt=attempt,
                payload=diagnosis_payload,
            )
            goal_diagnoses.append(diagnosis)
            diagnosis_ids.append(diagnosis["id"])
            attempt["diagnosis_id"] = diagnosis["id"]
            goal["last_diagnosis_id"] = diagnosis["id"]
            goal["blocking_diagnosis"] = _compact_diagnosis(diagnosis)
        elif planning.get("outcome") in {
            "completed",
            "dispatched",
            "scheduled",
            "amended",
            "superseded",
            "planning_requested",
        }:
            goal["blocking_diagnosis"] = None
        goal["last_attempt_id"] = attempt["id"]
        goal_actions.append({
            "act_index": index,
            "mode": mode,
            "goal_id": goal["id"],
            "goal_revision": goal["revision"],
            "semantic_kind": goal["semantic_kind"],
            "status": goal["status"],
            "task_ref": task_ref,
            "attempt_id": attempt["id"],
            "diagnosis_id": diagnosis["id"] if diagnosis else None,
            "mutation": copy.deepcopy(mutation),
            "parent_projection": parent_projection,
            "absorbed_goal_ids": absorbed_goal_ids,
        })

    interaction_commands = _coalesce_ownership_gap_interactions(
        interaction_commands,
        goal_tracks=goal_tracks,
    )
    if len(goal_tracks) > MAX_GOAL_TRACKS:
        del goal_tracks[: len(goal_tracks) - MAX_GOAL_TRACKS]
    if len(goal_attempts) > MAX_GOAL_ATTEMPTS:
        del goal_attempts[: len(goal_attempts) - MAX_GOAL_ATTEMPTS]
    if len(goal_diagnoses) > MAX_GOAL_DIAGNOSES:
        del goal_diagnoses[: len(goal_diagnoses) - MAX_GOAL_DIAGNOSES]
    if len(goal_inquiries) > MAX_GOAL_INQUIRIES:
        del goal_inquiries[: len(goal_inquiries) - MAX_GOAL_INQUIRIES]

    action_plan: dict[str, Any] | None = None
    if goal_actions or execution_commands or interaction_commands or planning_requests:
        action_plan = {
            "id": _new_id("action-plan"),
            "at": _now_iso(),
            "message_id": message.id,
            "goal_ids": _unique([
                str(item.get("goal_id") or "")
                for item in goal_actions
                if item.get("goal_id")
            ]),
            "goal_mutations": [
                copy.deepcopy(item["mutation"])
                for item in goal_actions
                if isinstance(item.get("mutation"), dict)
            ],
            "attempt_ids": _unique(attempt_ids),
            "diagnosis_ids": _unique(diagnosis_ids),
            "inquiry_ids": _unique(inquiry_ids),
            "execution_commands": execution_commands,
            "interaction_commands": interaction_commands,
            "planning_requests": planning_requests,
            "effective_execution_commands": copy.deepcopy(execution_commands),
            "effective_interaction_commands": copy.deepcopy(interaction_commands),
            "effective_planning_requests": copy.deepcopy(planning_requests),
            "suppressed_commands": [],
            "batch_finalized": False,
        }
        action_plans.append(action_plan)
        if len(action_plans) > MAX_ACTION_PLANS:
            del action_plans[: len(action_plans) - MAX_ACTION_PLANS]

    return {
        "goalActions": goal_actions,
        "goal_actions": goal_actions,
        "actionPlan": action_plan,
        "action_plan": action_plan,
        "goalAttempts": [
            item for item in goal_attempts if item.get("id") in set(attempt_ids)
        ],
        "goal_attempts": [
            item for item in goal_attempts if item.get("id") in set(attempt_ids)
        ],
        "goalDiagnoses": [
            item for item in goal_diagnoses if item.get("id") in set(diagnosis_ids)
        ],
        "goal_diagnoses": [
            item for item in goal_diagnoses if item.get("id") in set(diagnosis_ids)
        ],
        "goalInquiries": [
            item for item in goal_inquiries if item.get("id") in set(inquiry_ids)
        ],
        "goal_inquiries": [
            item for item in goal_inquiries if item.get("id") in set(inquiry_ids)
        ],
    }


def _is_unaddressed_group_human_query(
    act: MessageAct,
    *,
    intent_result: IntentResult,
    gm_read_only_assistance_authorized: bool = False,
) -> bool:
    """Return whether a short-lived query belongs to humans, not GM state.

    This boundary consumes only the model's typed addressing decision and the
    deterministic read-only assistance verdict.  It does not inspect message
    wording.  When GM has already been authorized to answer, retaining the
    session Goal gives later diagnostic replies an exact lineage without
    turning the Goal into executable work.
    """

    execution = intent_result.execution_decision
    return bool(
        not gm_read_only_assistance_authorized
        and not intent_result.task_events
        and act.act_type == "question"
        and act.requested_effect in {"none", "read_only"}
        and act.durability in {"ephemeral", "immediate", "session"}
        and act.link_type not in {"goal", "candidate", "task"}
        and execution.action == "skip"
        and (
            execution.addressing_basis == "group_human_question"
            or "group_human_question" in set(execution.reason_codes)
        )
    )


def _coalesce_ownership_gap_interactions(
    interactions: list[dict[str, Any]],
    *,
    goal_tracks: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Emit one responsibility reminder for related facets in one message."""
    gap_indexes = [
        index
        for index, item in enumerate(interactions)
        if isinstance(item, dict)
        and item.get("interaction_type") == "ownership_gap"
    ]
    if len(gap_indexes) <= 1:
        return interactions
    gap_ids = _unique([
        str(interactions[index].get("goal_id") or "")
        for index in gap_indexes
    ])
    goal_by_id = {
        str(goal.get("id") or ""): goal
        for goal in goal_tracks
        if isinstance(goal, dict) and goal.get("id")
    }
    subjects = _unique([
        _short_goal(goal_by_id[goal_id], limit=32)
        for goal_id in gap_ids
        if goal_id in goal_by_id
    ])
    primary_index = gap_indexes[0]
    primary = copy.deepcopy(interactions[primary_index])
    primary["related_goal_ids"] = gap_ids
    subject_text = "、".join(f"“{subject}”" for subject in subjects[:3])
    primary["content"] = (
        f"注意到本条消息涉及的{subject_text or '事项'}仍缺少明确负责人或所需权限。"
        "请相关负责人统一认领，或由有权限的成员明确指定承接人；"
        "确认前我不会直接替团队发起有副作用的操作。"
    )
    gap_set = set(gap_indexes)
    return [
        primary if index == primary_index else item
        for index, item in enumerate(interactions)
        if index not in gap_set or index == primary_index
    ]


def _actionable_interaction_answers_inquiry(
    interactions: list[dict[str, Any]],
    *,
    goal_id: str,
    query_types: set[str],
) -> bool:
    """Avoid a generic diagnosis reply after a concrete answer already exists.

    The inquiry remains in the audit trail.  Only its second outbound message
    is suppressed, and only for mappings where the earlier interaction fully
    answers the same question category on the same Goal.
    """
    answer_types: set[str] = set()
    if query_types.intersection({"candidate_agents", "owner_summary"}):
        answer_types.add("ownership_gap")
    if query_types.intersection({
        "missing_requirements",
        "required_capabilities",
    }):
        answer_types.update({
            "missing_context",
            "clarification",
            "confirmation_required",
            "authorization_required",
            "capability_unavailable",
            "no_executable_agent",
        })
    if not answer_types:
        return False
    return any(
        isinstance(item, dict)
        and str(item.get("goal_id") or "") == goal_id
        and str(item.get("interaction_type") or "") in answer_types
        for item in interactions
    )


def finalize_batch_action_plans(
    projected_items: list[dict[str, Any]],
    *,
    goal_tracks: list[dict[str, Any]],
    action_plans: list[dict[str, Any]],
) -> None:
    final_goals = {
        str(goal.get("id")): goal
        for goal in goal_tracks
        if isinstance(goal, dict) and goal.get("id")
    }
    stored_plans = {
        str(plan.get("id")): plan
        for plan in action_plans
        if isinstance(plan, dict) and plan.get("id")
    }
    cohort_execution_commands: dict[str, dict[str, Any]] = {}
    latest_inquiry_interactions: dict[str, str] = {}
    latest_ownership_interactions: dict[str, str] = {}
    unsafe_rebase_revisions: dict[str, set[int]] = {}
    for projected in projected_items:
        analysis = projected.get("analysis") if isinstance(projected, dict) else None
        merge_result = analysis.get("merge_result") if isinstance(analysis, dict) else None
        plan = (
            merge_result.get("actionPlan") or merge_result.get("action_plan")
            if isinstance(merge_result, dict)
            else None
        )
        if not isinstance(plan, dict):
            continue
        for command in plan.get("execution_commands") or []:
            if isinstance(command, dict) and command.get("id"):
                cohort_execution_commands[str(command["id"])] = command
        for goal_action in merge_result.get("goalActions") or merge_result.get(
            "goal_actions"
        ) or []:
            if not isinstance(goal_action, dict):
                continue
            mutation = goal_action.get("mutation")
            if not _mutation_allows_bound_command_rebase(mutation):
                goal_id = str(goal_action.get("goal_id") or "")
                revision = int(goal_action.get("goal_revision") or 0)
                if goal_id and revision:
                    unsafe_rebase_revisions.setdefault(goal_id, set()).add(
                        revision
                    )
        for interaction in plan.get("interaction_commands") or []:
            if (
                isinstance(interaction, dict)
                and interaction.get("interaction_type") == "goal_diagnosis_answer"
                and interaction.get("goal_id")
                and interaction.get("id")
            ):
                latest_inquiry_interactions[str(interaction["goal_id"])] = str(
                    interaction["id"]
                )
            if (
                isinstance(interaction, dict)
                and interaction.get("interaction_type") == "ownership_gap"
                and interaction.get("goal_id")
                and interaction.get("id")
            ):
                latest_ownership_interactions[str(interaction["goal_id"])] = str(
                    interaction["id"]
                )
    for projected in projected_items:
        analysis = projected.get("analysis") if isinstance(projected, dict) else None
        merge_result = analysis.get("merge_result") if isinstance(analysis, dict) else None
        if not isinstance(merge_result, dict):
            continue
        plan = merge_result.get("actionPlan") or merge_result.get("action_plan")
        if not isinstance(plan, dict):
            continue
        effective_execution, suppressed_execution = _effective_commands(
            plan.get("execution_commands") or [],
            final_goals,
            unsafe_rebase_revisions=unsafe_rebase_revisions,
            cohort_execution_commands=cohort_execution_commands,
        )
        effective_interactions, suppressed_interactions = _effective_commands(
            plan.get("interaction_commands") or [],
            final_goals,
            latest_inquiry_interactions=latest_inquiry_interactions,
            latest_ownership_interactions=latest_ownership_interactions,
        )
        effective_planning, suppressed_planning = _effective_commands(
            plan.get("planning_requests") or [],
            final_goals,
        )
        plan["effective_execution_commands"] = effective_execution
        plan["effective_interaction_commands"] = effective_interactions
        plan["effective_planning_requests"] = effective_planning
        plan["suppressed_commands"] = [
            *suppressed_execution,
            *suppressed_interactions,
            *suppressed_planning,
        ]
        plan["batch_finalized"] = True
        stored = stored_plans.get(str(plan.get("id") or ""))
        if stored is not None:
            stored.update(copy.deepcopy(plan))


def derive_task_message_acts(
    message: ChatMessage,
    task_events: list[TaskEvent],
) -> list[MessageAct]:
    acts: list[MessageAct] = []
    for index, event in enumerate(task_events):
        description = event.task_description
        operation = (
            "cancel"
            if event.event_type == "cancel"
            else "confirm"
            if event.formation_signal == "task_confirmed"
            else "refine"
            if event.link_type in {"candidate", "task"}
            else "open"
        )
        act_type = (
            "cancel"
            if operation == "cancel"
            else "confirm"
            if operation == "confirm"
            else "refine"
            if operation == "refine"
            else "request"
        )
        facts = [
            MessageFact(key=key, value=value)
            for key, value in {
                "deliverable": description.deliverable,
                "owner": description.owner,
                "deadline": description.deadline,
            }.items()
            if value
        ]
        capabilities = _unique([
            capability
            for subtask in (
                description.user_execution_plan.subtasks
                if description.user_execution_plan
                else []
            )
            for capability in subtask.required_capabilities
        ])
        acts.append(MessageAct(
            act_type=act_type,
            semantic_kind="task_update" if event.link_type == "task" else "durable_work",
            operation=operation,
            link_type="new_goal",
            link_id=None,
            goal_key=f"task-{_slug(event.task_title) or index + 1}",
            goal=description.objective or event.task_title,
            fact_updates=facts,
            requested_effect="reversible",
            durability="durable",
            required_capabilities=capabilities,
            evidence_message_ids=_unique([*event.evidence_message_ids, message.id]),
            confidence=event.confidence,
        ))
    return acts


def _task_event_lifecycle_text(event: TaskEvent | None) -> str:
    if event is None:
        return ""
    description = event.task_description
    return " ".join([
        str(description.title or ""),
        str(description.objective or ""),
        str(description.deliverable or ""),
        *[str(item) for item in description.constraints],
        *[str(item) for item in description.dependencies],
        str(event.reason_summary or ""),
    ])


def _apply_task_event_lifecycle_to_goal(
    goal: dict[str, Any],
    *,
    task_event: TaskEvent | None,
    message: ChatMessage,
    mutation: dict[str, Any],
) -> None:
    """Keep TaskEvent and Goal lifecycle views transactionally consistent."""

    if task_event is None:
        return
    lifecycle_text = _task_event_lifecycle_text(task_event)
    if task_event.event_type == "block" and looks_like_task_deferral(lifecycle_text):
        goal["status"] = "suspended"
        goal["deferred_at"] = _now_iso()
        goal["deferred_by"] = message.author
        goal["deferred_message_id"] = message.id
        goal["deferred_reason"] = (
            str(task_event.reason_summary or "").strip()
            or "task execution explicitly deferred"
        )
        mutation["change_type"] = "task_deferred"
        mutation["changed_fields"] = _unique([
            *(mutation.get("changed_fields") or []),
            "status",
        ])
        mutation["materiality"] = "material"
        mutation["requires_replan"] = True
        mutation["new_status"] = "suspended"
    elif task_event.event_type == "unblock" and goal.get("deferred_at"):
        for key in (
            "deferred_at",
            "deferred_by",
            "deferred_message_id",
            "deferred_reason",
        ):
            goal.pop(key, None)
        goal["status"] = "ready" if goal.get("task_refs") else "collecting"
        mutation["change_type"] = "task_resumed"
        mutation["changed_fields"] = _unique([
            *(mutation.get("changed_fields") or []),
            "status",
        ])
        mutation["materiality"] = "material"
        mutation["requires_replan"] = True
        mutation["new_status"] = goal["status"]
    else:
        return

    goal["last_mutation"] = copy.deepcopy(mutation)
    history = goal.get("history") or []
    if history and history[-1].get("message_id") == message.id:
        history[-1]["to_status"] = goal["status"]
        history[-1]["mutation"] = copy.deepcopy(mutation)


def _direct_read_only_goal_kind(
    act: MessageAct,
    message: ChatMessage,
    task_event: TaskEvent | None,
) -> str | None:
    """Route an explicit, side-effect-free one-message request to one Agent.

    Some providers emit both a durable task event and a durable MessageAct for
    a simple lookup.  Projecting the act exclusively onto a low-formation
    candidate leaves an otherwise executable request idle.  The goal lane is
    the correct fast path when the user directly asks for read-only work; Agent
    capability matching and all normal preflight checks still run there.
    """
    if act.act_type not in {"request", "question"}:
        return None
    if not act.required_capabilities:
        return None
    if task_event is not None:
        plan = task_event.task_description.user_execution_plan
        if plan is not None or task_event.event_type in {
            "cancel",
            "block",
            "unblock",
            "approval_required",
        }:
            return None
    text = str(message.text or "").strip()
    if _looks_like_unowned_work(text):
        return None
    explicit_request = bool(re.search(
        r"(?:帮我|请|麻烦|劳烦|替我|给我|需要你|能否|可以).{0,18}"
        r"(?:查(?:一下|找|询)?|检索|核对|汇总|整理|总结|分析|生成|起草|计算)|"
        r"^(?:查(?:一下|找|询)?|检索|核对|汇总|整理|总结|分析|生成|起草|计算)",
        text,
        re.I,
    ))
    if not explicit_request:
        return None
    lookup_request = bool(re.search(
        r"(?:查(?:一下|找|询)?|检索|核对|确认|原文|条款)",
        text,
        re.I,
    ))
    if act.requested_effect != "read_only":
        # Providers sometimes label a lookup as reversible merely because the
        # requested answer should be placed in a group file.  The business
        # operation is still read-only.  Correct only unmistakable single-
        # capability lookups and never downgrade a write/privileged verb.
        if (
            act.requested_effect not in {"none", "reversible"}
            or not lookup_request
            or len(act.required_capabilities) != 1
            or re.search(
                r"(?:创建|新增|修改|配置|发布|上线执行|发送给|上传|写入|删除|"
                r"审批|授权|开通|停用|回滚|切换|部署|运行脚本)",
                text,
                re.I,
            )
        ):
            return None
        act.requested_effect = "read_only"
        if act.durability == "durable":
            act.durability = "session"
    if lookup_request:
        return "business_lookup"
    return "one_shot_action"


def _drop_duplicate_cross_goal_facets(
    acts: list[MessageAct],
    *,
    message: ChatMessage,
    goal_tracks: list[dict[str, Any]] | None = None,
) -> list[MessageAct]:
    """Drop a duplicated linked facet when the same facts open a new goal.

    Batch models occasionally emit two interpretations for one status message:
    one incorrectly refines an unrelated active goal and the other correctly
    opens a new goal.  A repeated concrete fact value is strong evidence that
    these are duplicate facets.  Retaining both contaminates the old goal and
    can generate a bogus revision command, so prefer the message-local goal.
    """
    # A task-only batch response may contain a schema placeholder MessageAct in
    # addition to the substantive projection of the same task.  The placeholder
    # has no facts, capabilities, or confidence and therefore cannot carry an
    # independent intent.  If its goal identity matches a substantive new goal
    # from this same message, drop it before either act can create state.  This
    # is deliberately an information-content invariant, not a domain rule.
    shadow_indexes: set[int] = set()
    for index, act in enumerate(acts):
        if not (
            act.link_type == "new_goal"
            and act.operation == "open"
            and not act.fact_updates
            and not act.required_capabilities
            and float(act.confidence or 0) <= 0.05
        ):
            continue
        act_identity = str(act.goal_key or act.goal or "").strip()
        if not act_identity:
            continue
        for other_index, other in enumerate(acts):
            if other_index == index or not (
                other.link_type == "new_goal"
                and other.operation == "open"
                and (
                    other.fact_updates
                    or other.required_capabilities
                    or float(other.confidence or 0) > 0.05
                )
            ):
                continue
            other_identity = str(other.goal_key or other.goal or "").strip()
            if semantic_texts_match(
                act_identity,
                other_identity,
                minimum_containment=0.35,
                minimum_shared_bigrams=2,
            ):
                shadow_indexes.add(index)
                break
    if shadow_indexes:
        acts = [
            act for index, act in enumerate(acts)
            if index not in shadow_indexes
        ]

    active_goal_ids = {
        str(goal.get("id") or "")
        for goal in goal_tracks or []
        if isinstance(goal, dict)
        and str(goal.get("status") or "collecting") in ACTIVE_GOAL_STATUSES
    }
    folded_new_goal_indexes: set[int] = set()
    for new_index, new_act in enumerate(acts):
        if (
            new_act.link_type != "new_goal"
            or new_act.operation != "open"
            or new_act.act_type not in {"question", "request"}
            or new_act.semantic_kind not in {
                "informational_query", "business_lookup", "realtime_query",
            }
            or new_act.requested_effect != "read_only"
        ):
            continue
        new_fact_text = " ".join(
            str(item.value or "") for item in new_act.fact_updates
        )
        new_tokens = _tokens(new_fact_text)
        if not new_tokens:
            continue
        for linked_act in acts:
            if (
                linked_act is new_act
                or linked_act.link_type != "goal"
                or str(linked_act.link_id or "") not in active_goal_ids
                or linked_act.operation not in {"reference", "refine", "correct"}
                or linked_act.requested_effect != "read_only"
            ):
                continue
            linked_fact_text = " ".join(
                str(item.value or "") for item in linked_act.fact_updates
            )
            linked_tokens = _tokens(linked_fact_text)
            fact_containment = len(new_tokens & linked_tokens) / max(
                1,
                min(len(new_tokens), len(linked_tokens)),
            )
            same_goal_identity = semantic_texts_match(
                new_act.goal or new_fact_text,
                linked_act.goal or linked_fact_text,
                minimum_containment=0.35,
                minimum_shared_bigrams=2,
            )
            if fact_containment < 0.45 or not same_goal_identity:
                continue
            existing_facts = {
                (item.key, _normalized_fact_value(item.value))
                for item in linked_act.fact_updates
            }
            linked_act.fact_updates.extend(
                item.model_copy(deep=True)
                for item in new_act.fact_updates
                if (item.key, _normalized_fact_value(item.value))
                not in existing_facts
            )
            linked_act.required_capabilities = _unique([
                *linked_act.required_capabilities,
                *new_act.required_capabilities,
            ])
            linked_act.evidence_message_ids = _unique([
                *linked_act.evidence_message_ids,
                *new_act.evidence_message_ids,
            ])
            linked_act.confidence = max(
                linked_act.confidence,
                new_act.confidence,
            )
            folded_new_goal_indexes.add(new_index)
            break

    if folded_new_goal_indexes:
        acts = [
            act
            for index, act in enumerate(acts)
            if index not in folded_new_goal_indexes
        ]

    new_goal_values: list[set[str]] = []
    new_goal_keys: list[str] = []
    for act in acts:
        if act.link_type != "new_goal":
            continue
        values = {
            _normalized_fact_value(item.value)
            for item in act.fact_updates
            if _normalized_fact_value(item.value)
        }
        if values:
            new_goal_values.append(values)
            new_goal_keys.append(_slug(act.goal_key or ""))

    has_substantive_answer = any(
        act.act_type == "answer" and bool(act.fact_updates)
        for act in acts
    )
    durable_facets = [
        act
        for act in acts
        if act.semantic_kind in {"durable_work", "task_update"}
        and bool(act.fact_updates)
    ]
    message_domains = classify_specific_domains(str(message.text or ""))
    linked_internal_state_request = any(
        act.link_type == "goal"
        and act.requested_effect == "read_only"
        and _is_internal_goal_state_request(message, act)
        for act in acts
    )
    retained: list[MessageAct] = []
    for act in acts:
        if (
            linked_internal_state_request
            and act.link_type in {"new_goal", "none"}
            and act.requested_effect == "read_only"
            and _is_internal_goal_state_request(message, act)
        ):
            # A request to summarize/diagnose an existing Goal is one read-only
            # reference, not a second Goal. Providers sometimes emit a linked
            # query plus an unlinked coordination/transformation facet carrying
            # derived summary facts. The read-only contract means those facts
            # are query output, never a second mutable work identity.
            continue
        if (
            act.act_type == "question"
            and act.semantic_kind in {
                "informational_query",
                "business_lookup",
                "realtime_query",
            }
            and act.link_type == "new_goal"
            and durable_facets
        ):
            query_fact_text = " ".join(
                str(item.value or "") for item in act.fact_updates
            )
            query_fact_tokens = _tokens(query_fact_text)
            query_goal_domains = classify_specific_domains(str(act.goal or ""))
            unsupported_goal_domains = query_goal_domains - message_domains
            duplicate_requirement = any(
                (
                    len(
                        query_fact_tokens.intersection(
                            _tokens(" ".join(
                                str(item.value or "")
                                for item in durable.fact_updates
                            ))
                        )
                    )
                    >= 4
                )
                for durable in durable_facets
            )
            if unsupported_goal_domains and duplicate_requirement:
                # The provider copied an old query title while putting the
                # current requirement into its facts, and also emitted the
                # same requirement as a task refinement.  Executing the query
                # would create a ghost goal and may select an unrelated Agent.
                continue
        if (
            has_substantive_answer
            and act.act_type == "correct"
            and act.link_type == "goal"
            and not act.fact_updates
        ):
            # A short reply such as "不是，验收人是王工" is sometimes split
            # into a factual answer plus an empty correction of an unrelated
            # active goal.  The empty facet carries no independent state.
            continue
        if (
            act.link_type == "goal"
            and act.operation in {"refine", "correct", "reference"}
            and act.fact_updates
        ):
            linked_values = {
                _normalized_fact_value(item.value)
                for item in act.fact_updates
                if _normalized_fact_value(item.value)
            }
            linked_key = _slug(act.goal_key or "")
            duplicated = any(
                linked_values.intersection(values)
                and linked_key != new_key
                for values, new_key in zip(new_goal_values, new_goal_keys)
            )
            if duplicated:
                continue
        retained.append(act)
    return retained


def _coalesce_dependent_goal_acts(
    acts: list[MessageAct],
    *,
    message: ChatMessage,
) -> list[MessageAct]:
    """Merge same-message research/input facets into their downstream deliverable.

    A single request such as “查三家竞品价格，另做一份价盘分析” is
    occasionally returned as two independent goals even when the downstream
    act explicitly says that it is based on the research result.  Planning the
    two facets independently loses capabilities and creates duplicate task
    envelopes.  Only an explicit dependency phrase plus strong semantic overlap
    is allowed to coalesce them, so genuinely independent multi-intent messages
    remain separate.
    """
    consumed: set[int] = set()
    for target_index, target in enumerate(acts):
        if (
            target.link_type != "new_goal"
            or target.operation != "open"
            or _strength(SEMANTIC_STRENGTH, target.semantic_kind)
            < _strength(SEMANTIC_STRENGTH, "transformation_request")
        ):
            continue
        target_fact_text = " ".join(
            str(item.value or "") for item in target.fact_updates
        )
        if not re.search(
            r"(基于|根据|依赖|使用|利用|完成后|结果|作为.{0,8}(输入|依据))",
            target_fact_text,
            re.I,
        ):
            continue
        target_tokens = _tokens(target_fact_text)
        for source_index, source in enumerate(acts):
            if source_index == target_index or source_index in consumed:
                continue
            if (
                source.link_type != "new_goal"
                or source.operation != "open"
                or source.semantic_kind not in {
                    "informational_query",
                    "business_lookup",
                    "realtime_query",
                }
            ):
                continue
            source_text = " ".join([
                str(source.goal or ""),
                *[str(item.value or "") for item in source.fact_updates],
            ])
            source_tokens = _tokens(source_text)
            shared = source_tokens.intersection(target_tokens)
            overlap = len(shared) / max(1, min(len(source_tokens), len(target_tokens)))
            if len(shared) < 4 or overlap < 0.35:
                continue

            target_keys = {item.key for item in target.fact_updates}
            target.fact_updates = [
                *[item for item in source.fact_updates if item.key not in target_keys],
                *target.fact_updates,
            ]
            target.required_capabilities = _unique([
                *source.required_capabilities,
                *target.required_capabilities,
            ])
            target.evidence_message_ids = _unique([
                *source.evidence_message_ids,
                *target.evidence_message_ids,
                message.id,
            ])
            target.durability = _stronger_value(
                DURABILITY_STRENGTH,
                source.durability,
                target.durability,
            )
            target.requested_effect = _stronger_value(
                EFFECT_STRENGTH,
                source.requested_effect,
                target.requested_effect,
            )
            source_goal = str(source.goal or "").strip()
            target_goal = str(target.goal or "").strip()
            if source_goal and source_goal not in target_goal:
                target.goal = f"{source_goal}，并{target_goal}" if target_goal else source_goal
            target.confidence = max(target.confidence, source.confidence)
            consumed.add(source_index)

    return [act for index, act in enumerate(acts) if index not in consumed]


def _normalized_fact_value(value: Any) -> str:
    return re.sub(
        r"[^0-9a-z\u4e00-\u9fff]+",
        "",
        str(value or "").casefold(),
    )


def _repair_statement_question_act(
    act: MessageAct,
    *,
    message: ChatMessage,
) -> None:
    """Do not let a plain status statement become an executable question."""
    if act.act_type != "question":
        return
    text = str(message.text or "").strip()
    if re.search(
        r"[?？]|谁|什么|为何|为什么|怎么|如何|是否|能否|可否|哪里|哪(?:个|些|里)|"
        r"(?:星期|周)\s*几|几(?:点|个|次|号|天|时)|哪(?:天|日)|多少|"
        r"吗(?:[，。！？!?]|$)",
        text,
        re.I,
    ):
        return
    act.act_type = "inform"


def _repair_task_projected_goal_link(
    act: MessageAct,
    *,
    message: ChatMessage,
    task_ref: dict[str, str] | None,
    related_task_refs: list[dict[str, str]],
    task_event: TaskEvent | None,
    task_merge_action: dict[str, Any] | None,
    goal_tracks: list[dict[str, Any]],
) -> None:
    """Bind a task facet to the goal that owns its projected task/candidate.

    A provider-supplied goal ID is only a hint.  The deterministic task merge
    has already resolved the authoritative task/candidate ID, so it must win
    whenever the two disagree.  This prevents campaign constraints from being
    appended to an unrelated query or one-shot action in a busy batch.
    """
    if task_ref is None:
        return
    if (
        task_event is not None
        and act.operation == "correct"
        and "objective" in set(task_event.affected_fields or [])
    ):
        corrected_objective = str(
            task_event.task_description.objective or ""
        ).strip()
        if corrected_objective:
            # The formal Task lane has already resolved the target identity and
            # accepted an explicit objective mutation. Keep the projected Goal
            # description aligned even when the act copied the previous label.
            act.goal = corrected_objective
    active = [
        goal
        for goal in goal_tracks
        if goal.get("status") in ACTIVE_GOAL_STATUSES
    ]
    current = next(
        (
            goal
            for goal in active
            if str(goal.get("id") or "") == str(act.link_id or "")
        ),
        None,
    )
    authoritative_new_track = bool(
        task_event is not None
        and task_event.link_type == "new_intent"
        and isinstance(task_merge_action, dict)
        and (
            (
                str(task_merge_action.get("mode") or "") == "candidate"
                and bool(task_merge_action.get("candidate_id"))
                and (
                    (
                        "candidate_updated" in task_merge_action
                        and not bool(task_merge_action.get("candidate_updated"))
                    )
                    or "new_intent_track"
                    in set(task_merge_action.get("match_reasons") or [])
                )
            )
            or (
                str(task_merge_action.get("mode") or "") == "committed"
                and bool(task_merge_action.get("task_id"))
                and bool(task_merge_action.get("task_created"))
            )
        )
    )
    task_identity_text = " ".join([
        str(task_event.task_title or "") if task_event is not None else "",
        str(task_event.task_description.objective or "") if task_event is not None else "",
        str(task_event.task_description.deliverable or "") if task_event is not None else "",
        *(
            task_event.task_description.scope
            if task_event is not None
            else []
        ),
    ])
    composite_formal_projection = bool(
        task_event is not None
        and str(task_ref.get("type") or "") == "task"
        and (
            "cross_scope_bundle" in set(task_event.reason_codes)
            or looks_like_composite_bundle(
                task_identity_text,
                domains=classify_work_domains(
                    task_identity_text,
                    profile="bundle",
                ),
            )
        )
    )
    if (
        not authoritative_new_track
        and current is not None
        and task_ref in (current.get("task_refs") or [])
    ):
        return
    if (
        current is not None
        and not authoritative_new_track
        and not composite_formal_projection
        and any(
            ref in (current.get("task_refs") or [])
            for ref in related_task_refs
        )
    ):
        return
    primary_matches = [
        goal
        for goal in active
        if task_ref in (goal.get("task_refs") or [])
    ]
    matches = ([] if authoritative_new_track else primary_matches) or (
        []
        if composite_formal_projection or authoritative_new_track
        else [
            goal
            for goal in active
            if any(
                ref in (goal.get("task_refs") or [])
                for ref in related_task_refs
            )
        ]
    )
    if len(matches) == 1:
        target = matches[0]
        act.link_type = "goal"
        act.link_id = str(target["id"])
        act.goal_key = str(target.get("semantic_key") or "") or None
        act.goal = str(target.get("goal") or "") or None
        if act.operation in {"open", "reference"}:
            act.operation = "refine"
        return

    # No authoritative task goal exists yet.  Refuse an unrelated model link
    # and open the canonical task goal; the caller attaches task_ref immediately
    # after goal creation, making later batch items converge on this track.
    forced_identity_split = current is not None
    act.link_type = "new_goal"
    act.link_id = None
    if task_event is not None:
        title = str(task_event.task_title or "").strip()
        objective = str(task_event.task_description.objective or "").strip()
        if title:
            # The authoritative Task/Candidate identity has disproved a copied
            # Goal ID. Make the split explicit so fuzzy new-goal correlation
            # cannot immediately glue it back due shared topic or adjacency.
            act.goal_key = (
                f"task-{_slug(title)}-{message.id}"
                if forced_identity_split
                else f"task-{_slug(title)}"
            )
            act.goal = objective or title
    if act.operation == "reference":
        act.operation = "refine"


def _enforce_task_projection_goal_ownership(
    goal_tracks: list[dict[str, Any]],
    *,
    goal: dict[str, Any] | None,
    act: MessageAct,
    message: ChatMessage,
    task_ref: dict[str, str] | None,
    task_event: TaskEvent | None,
    terminal_goal_repaired: bool,
    task_merge_action: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """Enforce authoritative Task/Candidate ownership before Goal mutation.

    Provider links and the earlier projection repair are useful correlation
    hints, but neither is authoritative at commit time.  A model may express
    the same compound message with a different MessageAct/TaskEvent shape. This
    guard runs after all correlation and immediately before Goal mutation, so a
    fresh Candidate cannot be absorbed by an adjacent Goal and a second formal
    Task identity cannot be appended to an existing Goal.
    """
    if not task_ref or terminal_goal_repaired:
        return goal

    ref_type = str(task_ref.get("type") or "")
    ownership_tracks = [
        item
        for item in goal_tracks
        if item.get("status") in {*ACTIVE_GOAL_STATUSES, "suspended"}
    ]
    authoritative_new_candidate = bool(
        ref_type == "candidate"
        and task_event is not None
        and task_event.link_type == "new_intent"
        and isinstance(task_merge_action, dict)
        and str(task_merge_action.get("mode") or "") == "candidate"
        and str(task_merge_action.get("candidate_id") or "")
        == str(task_ref.get("id") or "")
        and (
            (
                "candidate_updated" in task_merge_action
                and not bool(task_merge_action.get("candidate_updated"))
            )
            or "new_intent_track"
            in set(task_merge_action.get("match_reasons") or [])
        )
    )
    if authoritative_new_candidate:
        act.link_type = "new_goal"
        act.link_id = None
        title = str(task_event.task_title or "").strip()
        objective = str(task_event.task_description.objective or "").strip()
        candidate_id = str(task_ref.get("id") or "").strip()
        act.goal_key = (
            f"candidate-{_slug(title or candidate_id)}-{_slug(candidate_id)}"
        )
        act.goal = objective or title or act.goal or message.text
        if act.operation == "reference":
            act.operation = "refine"
        return None

    exact_owners = [
        item
        for item in ownership_tracks
        if task_ref in (item.get("task_refs") or [])
    ]
    if len(exact_owners) == 1:
        owner = exact_owners[0]
        if goal is not owner:
            act.link_type = "goal"
            act.link_id = str(owner.get("id") or "") or None
            act.goal_key = str(owner.get("semantic_key") or "") or None
            act.goal = str(owner.get("goal") or "") or act.goal
            if act.operation in {"open", "reference"}:
                act.operation = "refine"
        return owner

    if ref_type != "task" or goal is None:
        return None
    other_formal_refs = [
        ref
        for ref in (goal.get("task_refs") or [])
        if isinstance(ref, dict)
        and str(ref.get("type") or "") == "task"
        and ref != task_ref
    ]
    if not other_formal_refs:
        return goal

    # The resolved Goal belongs to another formal Task.  Open an identity keyed
    # by the authoritative Task id.  This happens after fuzzy correlation, so
    # adjacency or shared incident vocabulary cannot glue it back immediately.
    act.link_type = "new_goal"
    act.link_id = None
    title = str(task_event.task_title or "").strip() if task_event else ""
    objective = (
        str(task_event.task_description.objective or "").strip()
        if task_event
        else ""
    )
    task_id = str(task_ref.get("id") or "").strip()
    act.goal_key = f"task-{_slug(title or task_id)}-{_slug(task_id)}"
    act.goal = objective or title or act.goal or message.text
    if act.operation == "reference":
        act.operation = "refine"
    return None


def _repair_terminal_goal_link(
    act: MessageAct,
    *,
    message: ChatMessage,
    task_event: TaskEvent | None,
    goal_tracks: list[dict[str, Any]],
) -> bool:
    """Reconcile the MessageAct lane with a grounded terminal TaskEvent title."""
    if task_event is None or not (
        act.operation == "cancel"
        or act.act_type == "cancel"
        or task_event.event_type == "cancel"
        or task_event.formation_signal == "task_rejected"
    ):
        return False
    target_text = str(task_event.task_description.title or task_event.task_title or "").strip()
    if not terminal_action_target_is_grounded(target_text, message.text):
        return False
    matches: list[dict[str, Any]] = []
    for goal in goal_tracks:
        if goal.get("status") not in ACTIVE_GOAL_STATUSES:
            continue
        facts = goal.get("facts") if isinstance(goal.get("facts"), dict) else {}
        goal_text = " ".join([
            str(goal.get("goal") or ""),
            str(facts.get("deliverable") or ""),
        ])
        if semantic_texts_match(target_text, goal_text):
            matches.append(goal)
    if len(matches) != 1:
        return False
    target = matches[0]
    # The paired TaskEvent and the current terminal clause override a copied
    # request/open act.  Keeping only the repaired ID would reopen the very Goal
    # that the user cancelled.
    act.act_type = "cancel"
    act.operation = "cancel"
    act.link_type = "goal"
    act.link_id = str(target.get("id") or "") or None
    act.goal_key = str(target.get("semantic_key") or "") or None
    act.goal = str(target.get("goal") or "") or act.goal
    return True


def _correlate_new_goal(
    act: MessageAct,
    *,
    message: ChatMessage,
    task_event: TaskEvent | None,
    goal_tracks: list[dict[str, Any]],
    message_history: list[dict[str, Any]],
) -> None:
    """Resolve a provider-created goal key against active conversational work.

    Correlation is evidence scored rather than incident-specific: identifiers,
    work domains, capabilities, reply evidence, and recent adjacency contribute.
    Ambiguous or weak matches remain separate goals.
    """
    if act.link_type != "new_goal":
        return
    if act.semantic_kind == "task_update":
        active_work = _active_work_goals(goal_tracks)
        if len(active_work) == 1:
            target = active_work[0]
            act.link_type = "goal"
            act.link_id = str(target.get("id") or "") or None
            act.goal_key = str(target.get("semantic_key") or "") or None
            if act.operation == "open":
                act.operation = "refine"
            return
    if act.goal_key and str(message.id or "") in str(act.goal_key):
        # Server-side repair policies use a message-scoped goal key when they
        # intentionally split a new lifecycle from a stale provider link
        # (for example, authentication succeeded but UAT authorization is a
        # new ownership blocker).  Correlating that key back to an older Goal
        # would undo the repair and contaminate the resolved lifecycle.
        return
    if act.semantic_kind in {
        "informational_query",
        "realtime_query",
        "business_lookup",
    }:
        # External lookups have their own lifecycle.  A shared noun with a work
        # Goal does not make the lookup a mutation of that Goal; control-plane
        # state reads are linked by the dedicated inquiry policy instead.
        return
    act_specific_text = " ".join([
        str(act.goal or ""),
        *[str(item.value or "") for item in act.fact_updates],
        str(task_event.task_title if task_event is not None else ""),
        str(
            task_event.task_description.objective or ""
            if task_event is not None
            else ""
        ),
        str(
            task_event.task_description.deliverable or ""
            if task_event is not None
            else ""
        ),
    ])
    incoming_text = " ".join([
        str(message.text or ""),
        str(act.goal or ""),
        *[str(item.value or "") for item in act.fact_updates],
        str(task_event.task_title if task_event is not None else ""),
        str(
            task_event.task_description.objective or ""
            if task_event is not None
            else ""
        ),
        str(
            task_event.task_description.deliverable or ""
            if task_event is not None
            else ""
        ),
    ])
    incoming_identifiers = extract_distinctive_identifiers(incoming_text)
    act_specific_identifiers = extract_distinctive_identifiers(
        act_specific_text
    )
    incoming_tokens = _tokens(incoming_text)
    incoming_domains = classify_work_domains(incoming_text, profile="all")
    incoming_specific = classify_specific_domains(incoming_text)
    incoming_capabilities = {
        str(item or "").casefold() for item in act.required_capabilities if item
    }
    incoming_evidence_ids = {
        str(item)
        for item in [
            *act.evidence_message_ids,
            *(
                task_event.evidence_message_ids
                if task_event is not None
                else []
            ),
        ]
        if item
    }
    if not incoming_domains:
        return
    history_ids = [
        str(item.get("id") or "")
        for item in message_history
        if isinstance(item, dict) and item.get("id")
    ]
    current_index = (
        history_ids.index(message.id)
        if message.id in history_ids
        else len(history_ids)
    )
    ranked: list[tuple[int, dict[str, Any]]] = []
    for goal in goal_tracks:
        if goal.get("status") not in ACTIVE_GOAL_STATUSES:
            continue
        if str(goal.get("semantic_kind") or "") in {
            "scheduled_action",
            "informational_query",
            "realtime_query",
            "business_lookup",
        }:
            continue
        goal_text = _goal_search_text(goal)
        goal_identifiers = extract_distinctive_identifiers(goal_text)
        if (
            act_specific_identifiers
            and goal_identifiers
            and act_specific_identifiers.isdisjoint(goal_identifiers)
        ):
            continue
        if (
            incoming_identifiers
            and goal_identifiers
            and incoming_identifiers.isdisjoint(goal_identifiers)
        ):
            continue
        goal_domains = classify_work_domains(goal_text, profile="all")
        shared_domains = incoming_domains.intersection(goal_domains)
        if not shared_domains:
            continue
        if str(goal.get("anchor_message_id") or "") == message.id:
            existing_kind = str(goal.get("semantic_kind") or "")
            same_message_dependent_pair = bool(
                {existing_kind, act.semantic_kind}.intersection({
                    "durable_work",
                    "task_update",
                })
                and {existing_kind, act.semantic_kind}.intersection({
                    "diagnostic_request",
                    "coordination",
                    "safety",
                })
                and "incident" in incoming_domains.union(goal_domains)
            )
            if not same_message_dependent_pair:
                # Multiple peers explicitly emitted from one message survived
                # the act-level dependency coalescer, so preserve them.
                continue
        goal_specific = classify_specific_domains(goal_text)
        if (
            incoming_specific
            and goal_specific
            and incoming_specific.isdisjoint(goal_specific)
        ):
            continue

        score = min(36, len(shared_domains) * 12)
        goal_tokens = _tokens(goal_text)
        shared_tokens = incoming_tokens.intersection(goal_tokens)
        lexical_containment = len(shared_tokens) / max(
            1,
            min(len(incoming_tokens), len(goal_tokens)),
        )
        if len(shared_tokens) >= 3 and lexical_containment >= 0.22:
            score += 35
        if incoming_identifiers.intersection(goal_identifiers):
            score += 60
        goal_capabilities = {
            str(item or "").casefold()
            for item in goal.get("required_capabilities") or []
            if item
        }
        if incoming_capabilities.intersection(goal_capabilities):
            score += 25
        evidence_ids = {
            str(item) for item in goal.get("evidence_message_ids") or []
        }
        if (incoming_evidence_ids & evidence_ids) - {message.id}:
            score += 50
        if message.reply_to_message_id in evidence_ids:
            score += 60
        anchor_id = str(goal.get("anchor_message_id") or "")
        if anchor_id in history_ids:
            distance = current_index - history_ids.index(anchor_id)
            if 0 <= distance <= 4:
                score += 20
            elif distance <= 12:
                score += 8
        if "incident" in shared_domains:
            score += 15
        ranked.append((score, goal))
    ranked.sort(key=lambda item: item[0], reverse=True)
    if not ranked or ranked[0][0] < 45:
        return
    if len(ranked) > 1 and ranked[0][0] - ranked[1][0] < 15:
        return
    target = ranked[0][1]
    act.link_type = "goal"
    act.link_id = str(target.get("id") or "")
    act.goal_key = str(target.get("semantic_key") or "") or None
    if act.operation == "open":
        act.operation = "refine"


def _active_work_goals(
    goal_tracks: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    return [
        goal
        for goal in goal_tracks
        if goal.get("status") in ACTIVE_GOAL_STATUSES
        and str(goal.get("semantic_kind") or "")
        not in {
            "informational_query",
            "realtime_query",
            "business_lookup",
            "scheduled_action",
            "privileged_action",
        }
    ]


def _exact_parent_work_goal(
    goal_tracks: list[dict[str, Any]],
    act: MessageAct,
) -> dict[str, Any] | None:
    """Return only an exact, unique work identity for a child query."""

    identity = _slug(act.goal or "")
    if not identity:
        return None
    matches = [
        goal
        for goal in _active_work_goals(goal_tracks)
        if _slug(str(goal.get("goal") or "")) == identity
    ]
    return matches[0] if len(matches) == 1 else None


def _project_query_task_facts_to_parent(
    goal_tracks: list[dict[str, Any]],
    *,
    query_goal: dict[str, Any],
    act: MessageAct,
    message: ChatMessage,
) -> dict[str, Any] | None:
    """Project typed task facts from a child clarification to its parent.

    The query lifecycle remains independent (so answering it cannot complete
    the durable work), while only facts explicitly typed with ``task_field``
    are copied.  No text matching, paraphrase or inferred field assignment is
    performed here.
    """

    parent_id = str(query_goal.get("parent_goal_id") or "").strip()
    task_facts = [item for item in act.fact_updates if item.task_field]
    if not parent_id or not task_facts:
        return None
    parent = next(
        (
            goal
            for goal in goal_tracks
            if str(goal.get("id") or "") == parent_id
        ),
        None,
    )
    if parent is None:
        return None
    parent_act = act.model_copy(deep=True)
    parent_act.act_type = "inform"
    parent_act.semantic_kind = "task_update"
    parent_act.operation = "refine"
    parent_act.link_type = "goal"
    parent_act.link_id = parent_id
    parent_act.goal_key = str(parent.get("semantic_key") or "") or None
    parent_act.goal = None
    parent_act.fact_updates = task_facts
    parent_act.requested_effect = "none"
    parent_act.required_capabilities = []
    mutation = _apply_act_to_goal(parent, message, parent_act)
    query_goal["last_parent_projection"] = {
        "parent_goal_id": parent_id,
        "parent_revision": parent.get("revision"),
        "message_id": message.id,
        "task_fact_count": len(task_facts),
    }
    return {
        "goal_id": parent_id,
        "goal_revision": parent.get("revision"),
        "mutation": copy.deepcopy(mutation),
    }


def _repair_unlinked_internal_goal_state_request(
    act: MessageAct,
    *,
    message: ChatMessage,
    goal_tracks: list[dict[str, Any]],
    message_history: list[dict[str, Any]],
) -> None:
    """Bind an unambiguous control-plane read to the existing Goal.

    Providers sometimes describe ``summarize the current owners/decisions`` as
    a new transformation Goal even though the requested effect is read-only.
    Creating that Goal sends a state query into the execution planner and can
    overwrite an already grounded model answer with ``no executable Agent``.

    Domain correlation runs first.  This fallback only binds when exactly one
    active work Goal remains, so it never guesses between concurrent topics.
    """
    if (
        act.link_type not in {"new_goal", "none"}
        or act.requested_effect != "read_only"
        or not _is_internal_goal_state_request(message, act)
    ):
        return
    candidates = [
        goal
        for goal in goal_tracks
        if goal.get("status") in ACTIVE_GOAL_STATUSES
        and str(goal.get("semantic_kind") or "")
        not in {
            "informational_query",
            "realtime_query",
            "business_lookup",
            "scheduled_action",
            "privileged_action",
        }
    ]
    target: dict[str, Any] | None = candidates[0] if len(candidates) == 1 else None
    if target is None and candidates:
        history_ids = [
            str(item.get("id") or "")
            for item in message_history
            if isinstance(item, dict) and item.get("id")
        ]
        current_index = (
            history_ids.index(message.id)
            if message.id in history_ids
            else len(history_ids)
        )
        history_position = {
            message_id: index for index, message_id in enumerate(history_ids)
        }
        ranked: list[tuple[int, dict[str, Any]]] = []
        for candidate in candidates:
            evidence_positions = [
                history_position[str(evidence_id)]
                for evidence_id in candidate.get("evidence_message_ids") or []
                if str(evidence_id) in history_position
                and history_position[str(evidence_id)] < current_index
            ]
            if not evidence_positions:
                continue
            distance = current_index - max(evidence_positions)
            ranked.append((distance, candidate))
        ranked.sort(key=lambda item: item[0])
        if (
            ranked
            and ranked[0][0] <= 2
            and (
                len(ranked) == 1
                or ranked[1][0] - ranked[0][0] >= 2
            )
        ):
            # An unqualified ``current owners/decision points`` request follows
            # the uniquely current conversational Goal.  A close race between
            # two topics remains unresolved instead of guessing.
            target = ranked[0][1]
    if target is None:
        return
    act.link_type = "goal"
    act.link_id = str(target.get("id") or "") or None
    act.goal_key = str(target.get("semantic_key") or "") or None
    act.operation = "reference"


def _absorb_composite_subgoals(
    goal_tracks: list[dict[str, Any]],
    *,
    parent_goal: dict[str, Any],
    task_event: TaskEvent,
    task_ref: dict[str, str],
    message: ChatMessage,
    message_history: list[dict[str, Any]],
    resolved_candidate_ids: list[str] | None = None,
    related_candidate_ids: list[str] | None = None,
) -> list[str]:
    """Close recent child goals when an explicit composite task subsumes them."""
    parent_text = " ".join([
        _goal_search_text(parent_goal),
        str(message.text or ""),
        str(task_event.task_title or ""),
        str(task_event.task_description.objective or ""),
        str(task_event.task_description.deliverable or ""),
        *task_event.task_description.scope,
        *task_event.task_description.execution_steps,
    ])
    parent_domains = classify_work_domains(parent_text, profile="all")
    explicit_composite = bool(
        "cross_scope_bundle" in set(task_event.reason_codes)
        or (
            looks_like_composite_bundle(
                parent_text,
                domains=classify_work_domains(parent_text, profile="bundle"),
            )
        )
    )
    if not explicit_composite:
        return []

    history_ids = [
        str(item.get("id") or "")
        for item in message_history
        if isinstance(item, dict) and item.get("id")
    ]
    current_index = (
        history_ids.index(message.id)
        if message.id in history_ids
        else len(history_ids)
    )
    parent_identifiers = extract_distinctive_identifiers(parent_text)
    resolved_candidate_id_set = {
        str(item) for item in (resolved_candidate_ids or []) if item
    }
    related_candidate_id_set = {
        str(item) for item in (related_candidate_ids or []) if item
    }
    parent_evidence_ids = {
        str(item) for item in task_event.evidence_message_ids if item
    }
    covered_candidate_id_set = (
        resolved_candidate_id_set | related_candidate_id_set
    )
    absorbed: list[str] = []
    for child in goal_tracks:
        if child is parent_goal or child.get("status") not in ACTIVE_GOAL_STATUSES:
            continue
        if str(child.get("semantic_kind") or "") in {
            "scheduled_action",
            "informational_query",
            "realtime_query",
            "business_lookup",
            "privileged_action",
        }:
            continue
        child_text = _goal_search_text(child)
        child_domains = classify_work_domains(child_text, profile="all")
        child_evidence_ids = {
            str(item) for item in child.get("evidence_message_ids") or [] if item
        }
        # Explicit evidence lineage is stronger than vocabulary overlap. A
        # composite task may name a facet in different words (for example
        # "promotion mechanics" versus "marketing strategy"), while still
        # citing the exact messages that opened the child Goal.
        evidence_covered = bool(child_evidence_ids & parent_evidence_ids)
        child_is_parent_facet = is_narrower_bundle_facet(
            child_text,
            parent_text,
            child_domains=child_domains,
            parent_domains=parent_domains,
        )
        if not evidence_covered and (
            not child_domains
            or not (
                child_domains.issubset(parent_domains)
                or child_is_parent_facet
            )
        ):
            continue
        child_identifiers = extract_distinctive_identifiers(child_text)
        child_refs = [
            ref for ref in (child.get("task_refs") or [])
            if isinstance(ref, dict)
        ]
        if any(str(ref.get("type") or "") == "task" for ref in child_refs):
            continue
        child_candidate_ids = {
            str(ref.get("id") or "")
            for ref in child_refs
            if str(ref.get("type") or "") == "candidate" and ref.get("id")
        }
        explicitly_related = bool(
            evidence_covered
            or child_candidate_ids & related_candidate_id_set
        )
        if (
            child_identifiers
            and parent_identifiers
            and child_identifiers.isdisjoint(parent_identifiers)
            and not explicitly_related
        ):
            continue
        if (
            child_candidate_ids
            and child_candidate_ids.isdisjoint(covered_candidate_id_set)
            and not child_is_parent_facet
            and not evidence_covered
        ):
            continue
        anchor_id = str(child.get("anchor_message_id") or "")
        if anchor_id not in history_ids:
            continue
        distance = current_index - history_ids.index(anchor_id)
        if not evidence_covered and not 0 <= distance <= 12:
            continue

        child_id = str(child.get("id") or "")
        if not child_id:
            continue
        parent_goal["facts"] = {
            **(child.get("facts") or {}),
            **(parent_goal.get("facts") or {}),
        }
        parent_goal["fact_provenance"] = {
            **(child.get("fact_provenance") or {}),
            **(parent_goal.get("fact_provenance") or {}),
        }
        parent_goal["task_facts"] = [
            *(
                item
                for item in child.get("task_facts") or []
                if item not in (parent_goal.get("task_facts") or [])
            ),
            *(parent_goal.get("task_facts") or []),
        ]
        parent_goal["participants"] = _unique([
            *(parent_goal.get("participants") or []),
            *(child.get("participants") or []),
        ])
        parent_goal["required_capabilities"] = _unique([
            *(parent_goal.get("required_capabilities") or []),
            *(child.get("required_capabilities") or []),
        ])
        parent_goal["required_capability_concepts"] = _unique([
            *(parent_goal.get("required_capability_concepts") or []),
            *(child.get("required_capability_concepts") or []),
        ])
        parent_goal["evidence_message_ids"] = _unique([
            *(parent_goal.get("evidence_message_ids") or []),
            *(child.get("evidence_message_ids") or []),
        ])
        parent_goal["absorbed_goal_ids"] = _unique([
            *(parent_goal.get("absorbed_goal_ids") or []),
            child_id,
        ])
        child["status"] = "superseded"
        child["superseded_by_goal_id"] = str(parent_goal.get("id") or "")
        child["superseded_reason"] = "absorbed_into_composite_task"
        child["superseded_at"] = _now_iso()
        child["updated_at"] = child["superseded_at"]
        child.setdefault("history", []).append({
            "at": child["superseded_at"],
            "message_id": message.id,
            "act_type": "merge",
            "operation": "resolve",
            "from_status": "active",
            "to_status": "superseded",
            "revision": child.get("revision"),
            "evidence_message_ids": [message.id],
            "mutation": {
                "change_type": "absorbed_into_composite_task",
                "task_ref": copy.deepcopy(task_ref),
                "parent_goal_id": parent_goal.get("id"),
            },
        })
        absorbed.append(child_id)
    return absorbed


def _goal_search_text(goal: dict[str, Any]) -> str:
    return " ".join([
        str(goal.get("goal") or ""),
        *[str(value) for value in (goal.get("facts") or {}).values()],
    ])


def _resolve_goal(
    goal_tracks: list[dict[str, Any]],
    act: MessageAct,
    message: ChatMessage,
) -> dict[str, Any] | None:
    if act.link_type == "goal" and act.link_id:
        return next(
            (goal for goal in goal_tracks if str(goal.get("id")) == act.link_id),
            None,
        )
    semantic_key = _slug(act.goal_key or "")
    if semantic_key:
        matches = [
            goal
            for goal in goal_tracks
            if goal.get("status") in ACTIVE_GOAL_STATUSES
            and str(goal.get("semantic_key") or "") == semantic_key
        ]
        if len(matches) == 1:
            return matches[0]
    if message.reply_to_message_id:
        matches = [
            goal
            for goal in goal_tracks
            if goal.get("status") in ACTIVE_GOAL_STATUSES
            and message.reply_to_message_id in set(goal.get("evidence_message_ids") or [])
        ]
        if len(matches) == 1:
            return matches[0]
    return None


def _new_goal(message: ChatMessage, act: MessageAct) -> dict[str, Any]:
    now = _now_iso()
    semantic_key = _slug(act.goal_key or act.goal or act.semantic_kind)
    goal = {
        "id": _new_id("goal"),
        "semantic_key": semantic_key,
        "semantic_kind": act.semantic_kind,
        "goal": str(act.goal or message.text).strip(),
        "status": "collecting",
        "durability": act.durability,
        "requested_effect": act.requested_effect,
        "facts": {},
        "fact_provenance": {},
        "task_facts": [],
        "participants": [],
        "query_profile": None,
        "required_capabilities": _unique(act.required_capabilities),
        "primary_required_capability": (
            _unique(act.required_capabilities)[0]
            if _unique(act.required_capabilities)
            else None
        ),
        "required_capability_concepts": [],
        "requester": message.author,
        "requester_id": message.author_id,
        "anchor_message_id": message.id,
        "reply_to_message_id": message.reply_to_message_id or message.id,
        "thread_id": message.thread_id,
        "evidence_message_ids": [],
        "task_refs": [],
        "history": [],
        "revision": 0,
        "last_execution_command_id": None,
        "execution_generation": 0,
        "execution_binding": None,
        "multi_agent_planning_authorized": False,
        "created_at": now,
        "updated_at": now,
    }
    _apply_act_to_goal(goal, message, act)
    return goal


def _apply_act_to_goal(
    goal: dict[str, Any],
    message: ChatMessage,
    act: MessageAct,
) -> dict[str, Any]:
    prior_status = str(goal.get("status") or "collecting")
    previous_goal = str(goal.get("goal") or "")
    previous_semantic_kind = str(goal.get("semantic_kind") or "none")
    previous_durability = str(goal.get("durability") or "immediate")
    previous_requested_effect = str(goal.get("requested_effect") or "none")
    previous_facts = copy.deepcopy(goal.get("facts") or {})
    previous_capabilities = list(goal.get("required_capabilities") or [])
    previous_concepts = list(goal.get("required_capability_concepts") or [])
    same_message_open = bool(
        act.operation == "open"
        and message.id in set(goal.get("evidence_message_ids") or [])
    )
    weaker_same_message_act = bool(
        same_message_open
        and _strength(SEMANTIC_STRENGTH, act.semantic_kind)
        < _strength(SEMANTIC_STRENGTH, previous_semantic_kind)
    )
    goal["revision"] = int(goal.get("revision") or 0) + 1
    goal["updated_at"] = _now_iso()
    if _act_authorizes_execution(message, act):
        goal["multi_agent_planning_authorized"] = True
        goal["planning_authorized_by_message_id"] = message.id
    incoming_goal = str(act.goal or "").strip()
    refinement_requirement = ""
    if (
        act.operation == "refine"
        and previous_goal
        and incoming_goal
        and incoming_goal != previous_goal
    ):
        refinement_requirement = incoming_goal
    elif incoming_goal and not weaker_same_message_act:
        goal["goal"] = incoming_goal
    if (
        act.semantic_kind != "none"
        and int(goal.get("revision") or 0) == 1
        and not weaker_same_message_act
    ):
        goal["semantic_kind"] = act.semantic_kind
    # ``semantic_key`` is the stable identity of a runtime Goal.  A provider's
    # later refinement may carry a topical alias (or even the key of a nearby
    # Goal); accepting it here lets one conversation silently turn an existing
    # Goal into another.  New Goals receive their key in ``_new_goal``.  Once a
    # runtime identity exists, facts and scope may evolve but the key may not.
    if not str(goal.get("semantic_key") or "").strip():
        goal["semantic_key"] = _slug(
            act.goal_key or goal.get("goal") or act.semantic_kind
        )
    # Goal execution contracts are monotonic across ordinary observations and
    # refinements.  Providers commonly emit default ``immediate/none`` values
    # on a later reference act; allowing those defaults to overwrite an active
    # session/privileged contract silently changes lifecycle and safety policy.
    # Explicit cancellation/resolution still closes the Goal through status.
    goal["durability"] = _stronger_value(
        DURABILITY_STRENGTH,
        previous_durability,
        act.durability,
    )
    goal["requested_effect"] = _stronger_value(
        EFFECT_STRENGTH,
        previous_requested_effect,
        act.requested_effect,
    )
    facts = goal.setdefault("facts", {})
    fact_provenance = goal.setdefault("fact_provenance", {})
    task_facts = goal.setdefault("task_facts", [])
    for item in act.fact_updates:
        key = str(item.key or "").strip()
        if key:
            value = str(item.value or "").strip()
            facts[key] = value
            fact_provenance[key] = _fact_provenance(
                message,
                key=key,
                value=value,
            )
            task_field = str(item.task_field or "").strip()
            if task_field and value:
                task_fact = {
                    "field": task_field,
                    "semantic_key": key,
                    "value": value,
                    "message_id": message.id,
                    "author": message.author,
                }
                identity = (
                    task_field,
                    key,
                    value,
                    message.id,
                )
                if not any(
                    (
                        str(existing.get("field") or ""),
                        str(existing.get("semantic_key") or ""),
                        str(existing.get("value") or ""),
                        str(existing.get("message_id") or ""),
                    ) == identity
                    for existing in task_facts
                    if isinstance(existing, dict)
                ):
                    task_facts.append(task_fact)
    if (
        message.author_type == "human"
        and (
            act.fact_updates
            or act.required_capabilities
            or act.act_type in {"request", "confirm", "approve"}
        )
        and act.semantic_kind not in {"none", "informational_query", "realtime_query"}
    ):
        goal["participants"] = _unique([
            *goal.get("participants", []),
            message.author,
        ])
    if act.operation in {"correct", "refine"}:
        # Providers often preserve the stable old Goal label and express the
        # actual pivot as a typed correction fact. Facts remain the audit
        # source of truth, but the canonical description must not contradict
        # them. Only explicit goal/objective correction roles may replace the
        # display text; ordinary field corrections never rename a Goal.
        corrected_goal_values = [
            str(item.value or "").strip()
            for item in act.fact_updates
            if str(item.value or "").strip()
            and any(
                role in str(item.key or "").casefold()
                for role in ("goal", "objective", "target")
            )
            and any(
                modifier in str(item.key or "").casefold()
                for modifier in ("correction", "update", "change", "replacement")
            )
        ]
        if corrected_goal_values:
            goal["goal"] = corrected_goal_values[-1]
    if refinement_requirement and not act.fact_updates:
        facts[f"requirement_revision_{goal['revision']}"] = refinement_requirement
    goal["required_capabilities"] = _unique([
        *(goal.get("required_capabilities") or []),
        *act.required_capabilities,
    ])
    if (
        not str(goal.get("primary_required_capability") or "").strip()
        and goal["required_capabilities"]
    ):
        goal["primary_required_capability"] = goal["required_capabilities"][0]
    changed_text = " ".join([
        *(
            str(item.value or "").strip()
            for item in act.fact_updates
            if str(item.value or "").strip()
        ),
        refinement_requirement,
    ]).strip()
    goal["required_capability_concepts"] = _unique([
        *(goal.get("required_capability_concepts") or []),
        *_required_capability_concepts(changed_text),
    ])
    goal["evidence_message_ids"] = _unique([
        *(goal.get("evidence_message_ids") or []),
        *act.evidence_message_ids,
        message.id,
    ])
    if act.operation == "cancel" or act.act_type in {"cancel", "reject"}:
        goal["status"] = "cancelled"
    elif act.operation == "resolve" or act.act_type == "answer":
        if _fact_resolution_must_preserve_work_goal(goal, act, message):
            # Resolving a nested question or correcting one fact must not close
            # the encompassing work.  This includes diagnostic/safety Goals
            # that have expanded into multi-capability execution, not only
            # records originally labelled ``durable_work``.
            goal["status"] = prior_status
        else:
            goal["status"] = "completed"
    elif prior_status == "suspended":
        # Facts, deadlines and confirmations may be recorded while a Goal is
        # deferred, but they are not an implicit resume command.  Only the
        # explicit TaskEvent unblock lifecycle handled below may reactivate it.
        goal["status"] = "suspended"
    elif act.operation == "confirm" or act.act_type in {"confirm", "approve"}:
        goal["status"] = "authorized"
    elif act.semantic_kind == "privileged_action":
        goal["status"] = "awaiting_confirmation"
    elif weaker_same_message_act:
        # A coordination/question facet in the same compound message may enrich
        # facts and capabilities, but it cannot downgrade the primary task state.
        goal["status"] = prior_status
    elif (
        prior_status == "completed"
        and act.act_type in {"inform", "correct", "refine"}
        and act.operation in {"open", "refine", "correct", "reference"}
    ):
        # A later factual refinement may enrich an already answered lookup,
        # but ordinary information is not authority to reopen and redispatch
        # that Goal. A new request/question remains free to start new work.
        goal["status"] = "completed"
    elif goal["semantic_kind"] in {"durable_work", "task_update"}:
        goal["status"] = "collecting" if not goal.get("task_refs") else "ready"
    elif (
        act.operation in {"refine", "correct", "reference"}
        and prior_status in {"queued", "executing", "waiting"}
    ):
        goal["status"] = prior_status
    elif act.confidence >= 0.65:
        goal["status"] = "ready"
    else:
        goal["status"] = "collecting"
    changed_fields: list[str] = []
    if previous_goal != str(goal.get("goal") or ""):
        changed_fields.append("goal")
    if previous_semantic_kind != str(goal.get("semantic_kind") or "none"):
        changed_fields.append("semantic_kind")
    if previous_durability != str(goal.get("durability") or "immediate"):
        changed_fields.append("durability")
    if previous_requested_effect != str(goal.get("requested_effect") or "none"):
        changed_fields.append("requested_effect")
    current_facts = goal.get("facts") or {}
    for key in sorted(set(previous_facts) | set(current_facts)):
        if previous_facts.get(key) != current_facts.get(key):
            changed_fields.append(f"facts.{key}")
    if previous_capabilities != list(goal.get("required_capabilities") or []):
        changed_fields.append("required_capabilities")
    if previous_concepts != list(goal.get("required_capability_concepts") or []):
        changed_fields.append("required_capability_concepts")
    change_type = _goal_change_type(act, changed_fields)
    material = bool(changed_fields) or act.operation in {
        "open",
        "cancel",
        "confirm",
        "resolve",
    }
    mutation = {
        "change_type": change_type,
        "changed_fields": changed_fields,
        "materiality": "material" if material else "noop",
        "requires_replan": bool(
            material
            and act.operation in {"open", "refine", "correct", "confirm"}
        ),
        "previous_status": prior_status,
        "new_status": goal["status"],
        "previous_revision": int(goal.get("revision") or 1) - 1,
        "new_revision": int(goal.get("revision") or 0),
        "changed_text": changed_text,
    }
    goal["last_mutation"] = copy.deepcopy(mutation)
    goal.setdefault("history", []).append({
        "at": _now_iso(),
        "message_id": message.id,
        "act_type": act.act_type,
        "operation": act.operation,
        "from_status": prior_status,
        "to_status": goal["status"],
        "revision": goal["revision"],
        "evidence_message_ids": list(act.evidence_message_ids),
        "mutation": copy.deepcopy(mutation),
    })
    if len(goal["history"]) > 80:
        del goal["history"][: len(goal["history"]) - 80]
    return mutation


def _fact_resolution_must_preserve_work_goal(
    goal: dict[str, Any],
    act: MessageAct,
    message: ChatMessage,
) -> bool:
    if act.act_type not in {"answer", "correct"}:
        return False
    if re.search(
        r"(?:已|已经)(?:解决|恢复|修复|完成|闭环|处理完|处置完|补齐|解除|关闭)"
        r"|(?:问题|故障|事故).{0,10}(?:解决|恢复正常|修复|闭环)"
        r"|可以(?:关闭|结案)|无需继续(?:排查|处理)|不需要再(?:查|处理)",
        str(message.text or ""),
        re.I,
    ):
        return False
    semantic_kind = str(goal.get("semantic_kind") or "")
    if semantic_kind in {"durable_work", "task_update"}:
        return True
    if semantic_kind not in {
        "diagnostic_request",
        "safety",
        "coordination",
    }:
        return False
    capability_scope = {
        str(item or "").strip().casefold()
        for item in [
            *(goal.get("required_capabilities") or []),
            *(goal.get("required_capability_concepts") or []),
        ]
        if str(item or "").strip()
    }
    return bool(
        goal.get("multi_agent_planning_authorized")
        and len(capability_scope) >= 2
    )


def _act_authorizes_execution(
    message: ChatMessage,
    act: MessageAct,
) -> bool:
    """Require committed request semantics before spending work on a DAG.

    Providers occasionally label tentative proposals as ``request``.  The raw
    utterance remains the authority boundary: exploratory wording may open and
    refine a Goal, but must not itself authorize AgentTask creation or an LLM
    planning call.
    """
    text = str(message.text or "")
    if _is_internal_goal_state_request(message, act):
        return False
    direct_request = _contains_direct_execution_request(text)
    # A participant describing work that they will do is useful Goal context,
    # but it is not authority to spend another Agent's capacity.  Explicit
    # delegation in the same utterance remains authoritative for the delegated
    # portion; the LLM is expected to project that as a separate MessageAct.
    if _contains_self_execution_commitment(text) and not direct_request:
        return False
    if act.act_type in {"confirm", "approve"}:
        # ``confirm`` is also commonly emitted for factual confirmations such
        # as "对，验收人是林老师".  Require observable approval/execute language
        # instead of letting the provider label cross the authority boundary.
        return direct_request or _contains_explicit_execution_confirmation(text)
    if act.act_type != "request":
        return False
    # ``建议`` is also a common deliverable noun (for example ``临时建议`` or
    # ``改进建议``).  Only treat it as tentative when it is used as a proposal
    # predicate at a clause boundary; the remaining phrases are unambiguous.
    proposal_predicate = re.search(
        r"(?:^|[。！？；，,\s])(?:我|个人)?建议(?:先|暂时|考虑|把|将|由|让|不要|别)",
        text,
        re.I,
    )
    hard_tentative = proposal_predicate or re.search(
        r"(要不|不如|先讨论|先看看|可以考虑|待确认|还没定|"
        r"尚未确定|之后再定|回头再定)",
        text,
        re.I,
    )
    if hard_tentative:
        return False
    if direct_request or _contains_bare_execution_imperative(text):
        return True
    # A read-only lookup or diagnosis is itself naturally phrased as a
    # question.  It may authorize retrieval/analysis, but it must not make a
    # provider's misclassified one-shot action executable.
    return bool(
        act.semantic_kind in {
            "informational_query",
            "realtime_query",
            "business_lookup",
            "diagnostic_request",
        }
        and act.requested_effect in {"none", "read_only"}
        and _looks_information_seeking(text)
    )


_EXECUTION_ACTION_PATTERN = (
    r"查|查询|核对|看|评估|判断|做|生成|整理|总结|汇总|分析|写|撰写|设计|"
    r"安排|创建|导出|发送|准备|测试|测|验证|检查|排查|修复|处理|"
    r"跟进|确认|配置|发布|上线|执行|回滚|同步|联系|问|拉取|拉|审|审核|"
    r"改|调整|挪|移动|移到|改到|改期|延期|提前|提醒|通知|开通|授权|加白"
)
_EXECUTION_ARTIFACT_PATTERN = (
    r"一版|一份|一套|报告|方案|清单|上线包|处置包|交付包|资料包|文档|结果|数据|"
    r"分析|计划|排期|表格|表|文案|稿件|稿|版本|结论|摘要|执行图"
)


def _contains_direct_execution_request(text: str) -> bool:
    """Return whether the raw utterance visibly delegates executable work.

    These are authority markers, not a replacement intent classifier.  They
    deliberately cover polite requests, colloquial result requests, bare
    imperatives, and explicit Agent/participant assignment while leaving
    questions and first-person work commitments non-authoritative by default.
    """
    value = str(text or "").strip()
    if not value:
        return False
    action = _EXECUTION_ACTION_PATTERN
    artifact = _EXECUTION_ARTIFACT_PATTERN
    patterns = (
        rf"(?:请|麻烦|劳烦|烦请|帮我|替我|帮忙).{{0,24}}(?:{action})",
        rf"(?:给我|我要|我想要|我需要).{{0,32}}(?:{artifact})",
        rf"(?:^|[。！？；，,\s])(?:先|现在|马上|立即)?给(?:我|我们)?"
        rf".{{0,32}}(?:{artifact})",
        rf"(?:需要|请)(?:你|你们|GM\s*Agent|GM|Agent|智能体|助手).{{0,20}}(?:{action})",
        rf"(?:^|[。！？；，,\s])(?:把|将).{{1,48}}(?:{action}|做成|整成|汇成)",
        rf"(?:谁|哪个\s*Agent|哪个智能体).{{0,16}}(?:来|能|可以|负责|帮).{{0,20}}(?:{action})",
        rf"(?:让|由|交给|安排给).{{0,24}}(?:Agent|智能体|助手|机器人).{{0,24}}(?:{action})",
        rf"(?:Agent|智能体|助手|机器人).{{0,16}}(?:来|负责|帮忙|帮我).{{0,20}}(?:{action})",
        r"(?:给|为).{1,24}(?:开(?:通|一下)?|授权|加白|配置).{0,20}"
        r"(?:权限|账号|白名单|访问)",
        r"(?:^|[。！？；，,\s])(?:今天|明天|后天|周[一二三四五六日天]|"
        r"\d{1,2}\s*[:：点时])?.{0,12}(?:提醒|通知)(?:我|我们|群里)",
    )
    return any(re.search(pattern, value, re.I) for pattern in patterns)


def _contains_bare_execution_imperative(text: str) -> bool:
    """Recognize concise imperatives without trusting the provider's label.

    Bare Chinese imperatives often omit 请/帮/把 (``整理一版影响清单``).  The
    clause must visibly ask for an action and result; descriptive constraints
    such as ``未审批不能做全量导出`` deliberately do not satisfy this grammar.
    """
    value = str(text or "").strip()
    if not value or _contains_self_execution_commitment(value):
        return False
    action = _EXECUTION_ACTION_PATTERN
    artifact = _EXECUTION_ARTIFACT_PATTERN
    return bool(re.search(
        rf"(?:^|[。！？；，,\s])"
        rf"(?:先|现在|马上|立即|尽快|今天|本周|这次)?"
        rf"(?:{action})(?:一下|下|一版|一份|一套)?"
        rf".{{0,36}}(?:{artifact}|问题|故障|异常|告警|风险|需求|任务)"
        rf"(?:[。！？；，,\s]|$)",
        value,
        re.I,
    ))


def _looks_information_seeking(text: str) -> bool:
    value = str(text or "").strip()
    return bool(re.search(
        r"(?:谁|什么|哪(?:个|些|里|天)?|几|多少|何时|为何|为什么|怎么|如何|"
        r"是否|能否|可否|有没有|是什么|怎么样)",
        value,
        re.I,
    ))


def _contains_self_execution_commitment(text: str) -> bool:
    """Detect a speaker taking work themselves rather than delegating it."""
    value = str(text or "").strip()
    if not value:
        return False
    action = _EXECUTION_ACTION_PATTERN
    actor_first = re.search(
        rf"(?:^|[。！？；，,\s])(?:我|我们)(?:这边|这块|这部分|自己|亲自)?"
        rf"(?:至少|先|也|还)?(?:要|得|需要|会|能|来|去|负责|接手|承接|正在|已经|已)"
        rf"(?:至少|先|自己|亲自)?(?:把.{{0,24}})?(?:{action})",
        value,
        re.I,
    )
    actor_reordered = re.search(
        rf"(?:^|[。！？；，,\s])(?:这边|这块|这部分)?(?:由)?我(?:们)?"
        rf"(?:来|负责|接手|承接).{{0,12}}(?:{action})?",
        value,
        re.I,
    )
    return bool(actor_first or actor_reordered)


def _contains_explicit_execution_confirmation(text: str) -> bool:
    """Distinguish approval to execute from a confirmation of ordinary facts."""
    value = str(text or "").strip()
    if not value:
        return False
    compact = re.sub(r"[\s。！？!?，,；;：:]", "", value)
    if compact in {
        "确认", "同意", "批准", "可以", "好", "好的", "行", "开始吧",
        "执行吧", "就这么办", "按这个来", "照此执行",
    }:
        return True
    return bool(re.search(
        r"(?:确认|同意|批准).{0,20}(?:执行|推进|创建|提交|安排|派发|开始|照此|按此)"
        r"|(?:按|照).{0,20}(?:执行|推进|做|安排|计划)"
        r"|(?:可以|现在|立即|马上).{0,12}(?:开始|执行|推进|创建|安排)"
        r"|(?:就这么办|交给.{0,16}(?:Agent|智能体|助手|机器人))",
        value,
        re.I,
    ))


def _strength(ranks: dict[str, int], value: Any) -> int:
    return ranks.get(str(value or ""), 0)


def _stronger_value(
    ranks: dict[str, int],
    current: Any,
    incoming: Any,
) -> str:
    current_value = str(current or "")
    incoming_value = str(incoming or "")
    if _strength(ranks, incoming_value) > _strength(ranks, current_value):
        return incoming_value
    return current_value


def _goal_change_type(act: MessageAct, changed_fields: list[str]) -> str:
    if act.operation == "open":
        return "goal_opened"
    if act.operation == "cancel" or act.act_type in {"cancel", "reject"}:
        return "cancel"
    if act.operation == "confirm" or act.act_type in {"confirm", "approve"}:
        return "confirm"
    if act.operation == "resolve" or act.act_type == "answer":
        return "resolve"
    if not changed_fields:
        return "duplicate_or_noop"
    if "required_capabilities" in changed_fields:
        return "capability_change"
    if any(field.startswith("facts.deadline") for field in changed_fields):
        return "deadline_change"
    if any(field.startswith("facts.") for field in changed_fields):
        return "requirements_refinement"
    if "goal" in changed_fields:
        return "scope_change"
    return "fact_enrichment"


def _plan_goal_actions(
    *,
    goal: dict[str, Any],
    act: MessageAct,
    message: ChatMessage,
    group_members: list[dict[str, Any]],
    prior_status: str | None,
    message_history: list[dict[str, Any]],
    action_plans: list[dict[str, Any]],
    mutation: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    prior_command = _active_goal_execution_command(goal, action_plans)
    is_refinement = act.operation in {"refine", "correct"}
    material_refinement = bool(
        is_refinement and mutation.get("materiality") == "material"
    )
    if goal["status"] == "cancelled":
        commands: list[dict[str, Any]] = []
        if goal.get("last_execution_command_id"):
            command = _execution_command(
                goal,
                command_type="cancel_execution",
                executor=None,
                payload={
                    "supersedes_command_id": goal["last_execution_command_id"],
                    "reason": "goal_cancelled_by_conversation",
                },
            )
            command["supersedes_command_ids"] = [
                str(goal["last_execution_command_id"])
            ]
            commands.append(command)
            _supersede_command_records(
                action_plans,
                str(goal["last_execution_command_id"]),
                superseded_by=command["id"],
                reason="goal_cancelled_by_conversation",
            )
            _bind_execution_command(
                goal,
                command,
                executor=None,
                preserve_generation=True,
                status="cancellation_requested",
            )
        interactions = []
        # Saying "已停止处理" is truthful only when execution was actually
        # bound. A read-only question or capability-blocked Goal may be marked
        # waiting without ever starting work; acknowledging that as stopped is
        # both misleading and a common source of duplicate group messages.
        if (
            prior_status in {"queued", "executing", "waiting"}
            and goal.get("last_execution_command_id")
        ):
            interactions.append(_interaction_command(
                goal,
                message,
                interaction_type="cancelled",
                content=f"好的，已停止处理“{_short_goal(goal)}”。",
            ))
        return commands, interactions, {
            "stage": "lifecycle",
            "outcome": "cancelled",
        }

    if goal["status"] == "completed":
        return [], [], {"stage": "lifecycle", "outcome": "completed"}
    if goal["status"] == "suspended":
        commands = _suspend_for_blocking_refinement(
            goal,
            prior_command,
            mutation,
            action_plans=action_plans,
            reason=str(goal.get("deferred_reason") or "task execution deferred"),
        )
        return commands, [], {
            "stage": "lifecycle",
            "outcome": "deferred",
            "mutation": copy.deepcopy(mutation),
        }
    if act.operation in {"none", "reference"}:
        return [], [], {"stage": "observation", "outcome": "observed"}
    if is_refinement and mutation.get("materiality") == "noop":
        if act.act_type not in {"request", "question", "confirm", "approve"}:
            return [], [], {
                "stage": "observation",
                "outcome": "duplicate_fact_observed",
                "mutation": copy.deepcopy(mutation),
            }
        return [], [_interaction_command(
            goal,
            message,
            interaction_type="requirements_already_recorded",
            content=f"“{_short_goal(goal)}”已经包含这项要求，无需重复派发。",
        )], {
            "stage": "revision_control",
            "outcome": "noop",
            "mutation": copy.deepcopy(mutation),
        }

    if _looks_like_human_group_fact_question(message.text):
        # Retrospective identity/possession questions are addressed to the
        # people in the group ("谁拿走了样品"), not a request for GM Agent to
        # assign or execute work.  Keep the observation available as context
        # without creating an ownership alert, task, or synthetic reply.
        goal["status"] = "collecting"
        return [], [], {
            "stage": "observation",
            "outcome": "human_group_fact_question_observed",
            "mutation": copy.deepcopy(mutation),
        }

    unowned_work = _looks_like_unowned_work(message.text)
    if (
        prior_command is None
        and act.act_type == "request"
        and act.semantic_kind not in {"durable_work", "task_update"}
        and not unowned_work
        and not _act_authorizes_execution(message, act)
    ):
        goal["status"] = "collecting"
        return [], [], {
            "stage": "authorization",
            "outcome": "observed_tentative_proposal",
            "mutation": copy.deepcopy(mutation),
        }

    # Stable, locally computable questions must be answered before a provider's
    # mistaken ``inform`` label can route them into the observation lane.  This
    # remains deliberately limited to deterministic system facts (date/time).
    direct_answer = _deterministic_answer(
        message.text,
        reference_timestamp=message.timestamp,
    )
    if goal["semantic_kind"] == "informational_query" and direct_answer:
        goal["status"] = "completed"
        return [], [_interaction_command(
            goal,
            message,
            interaction_type="direct_answer",
            content=direct_answer,
        )], {"stage": "answer", "outcome": "completed"}

    if unowned_work:
        # Ownership gaps are control-plane state, even when the same sentence
        # contains durable work vocabulary.  Resolve ownership before task
        # projection so a human responsibility question cannot become an
        # implicit Agent dispatch or a misleading projection-error warning.
        goal["status"] = "waiting"
        diagnosis = {
            "stage": "ownership_resolution",
            "code": "owner_required",
            "summary": "群聊暴露了尚未闭环的执行责任或权限缺口。",
            "missing_inputs": [{
                "type": "owner",
                "description": "需要负责人认领，或由有权限成员明确指定执行人/Agent",
            }],
            "required_capabilities": list(goal.get("required_capabilities") or []),
            "required_capability_concepts": list(
                goal.get("required_capability_concepts") or []
            ),
            "agent_matches": [],
            "recommended_actions": [{
                "action": "assign_owner",
                "description": "请明确负责人、授权范围和必要的操作权限",
            }],
            "retryable": True,
        }
        return [], [_interaction_command(
            goal,
            message,
            interaction_type="ownership_gap",
            content=(
                f"注意到“{_short_goal(goal)}”还没有明确负责人或所需权限。"
                "请相关负责人认领，或由有权限的成员明确指定承接人；"
                "确认前我不会直接替团队发起有副作用的操作。"
            ),
        )], {
            "stage": "ownership_resolution",
            "outcome": "blocked",
            "diagnosis": diagnosis,
        }
    if (
        prior_command is None
        and act.act_type == "inform"
        and not goal.get("multi_agent_planning_authorized")
    ):
        # A fact, risk, constraint, or human answer may update the Goal and may
        # justify an outward reminder, but it is not authority to spend Agent
        # capacity. A prior authorized request can still be completed by later
        # context (for example, a missing lookup location) and continue below.
        goal["status"] = "collecting"
        return [], [], {
            "stage": "observation",
            "outcome": "fact_recorded_without_execution_authority",
            "mutation": copy.deepcopy(mutation),
        }
    if (
        prior_status is None
        and prior_command is None
        and act.act_type in {"refine", "correct"}
        and not goal.get("multi_agent_planning_authorized")
    ):
        # A refinement presupposes an existing plan, object, or execution. If
        # identity resolution cannot find one and opens a fresh Goal instead,
        # the utterance is useful context but is not standalone authority to
        # spend Agent capacity. Keep it available for a later composite task.
        goal["status"] = "collecting"
        return [], [], {
            "stage": "observation",
            "outcome": "orphan_refinement_recorded_without_execution_authority",
            "mutation": copy.deepcopy(mutation),
        }
    direct_explicit_agent_assignment = _authorized_explicit_goal_agent_assignment(
        goal,
        act=act,
        message=message,
        group_members=group_members,
    )
    delegates_to_task_control_plane = bool(
        goal.get("task_refs")
        and not direct_explicit_agent_assignment
        and (
            act.semantic_kind in {"durable_work", "task_update"}
            or (
                act.semantic_kind in {
                    "one_shot_action",
                    "transformation_request",
                    "scheduled_action",
                }
                and len(goal.get("required_capabilities") or []) > 1
            )
        )
    )
    if delegates_to_task_control_plane:
        return [], [], {
            "stage": "task_projection",
            "outcome": "delegated_to_task",
        }
    if (
        act.semantic_kind in {"durable_work", "task_update"}
        and not direct_explicit_agent_assignment
    ):
        if act.act_type == "inform" or _is_read_only_confirmation_query(
            message,
            act,
        ):
            goal["status"] = "collecting"
            return [], [], {
                "stage": "observation",
                "outcome": "observed_pending_task_formation",
            }
        goal["status"] = "waiting"
        diagnosis = {
            "stage": "task_projection",
            "code": "task_projection_missing",
            "summary": "已识别为持久任务，但本轮没有形成可投影的任务事件。",
            "missing_inputs": [],
            "required_capabilities": list(goal.get("required_capabilities") or []),
            "required_capability_concepts": list(
                goal.get("required_capability_concepts") or []
            ),
            "agent_matches": [],
            "recommended_actions": [{
                "action": "retry_task_intent",
                "description": "使用完整任务意图通道重新提取并校验任务事件",
            }],
            "retryable": True,
        }
        return [], [_interaction_command(
            goal,
            message,
            interaction_type="task_projection_pending",
            content=(
                f"已识别“{_short_goal(goal)}”为需要持续处理的任务，"
                "但本轮任务状态提取没有完成；系统已保留需求并标记为待重试。"
            ),
        )], {
            "stage": "task_projection",
            "outcome": "blocked",
            "diagnosis": diagnosis,
        }
    if (
        goal["semantic_kind"] in {"durable_work", "task_update"}
        and not direct_explicit_agent_assignment
    ):
        # A weaker coordination facet from the same compound message must not
        # create a second warning after the primary durable act was diagnosed.
        return [], [], {
            "stage": "task_projection",
            "outcome": "awaiting_task_projection",
        }
    if goal["semantic_kind"] in {"coordination", "safety"}:
        return [], [], {
            "stage": "task_projection",
            "outcome": "delegated_to_task",
        }
    if (
        act.act_type == "inform"
        and act.operation == "open"
        and goal["semantic_kind"] in {
            "informational_query",
            "diagnostic_request",
            "business_lookup",
            "realtime_query",
        }
    ):
        # A monitoring signal or factual status report is evidence, not an
        # implicit request to launch whichever single Agent happens to match.
        # A later explicit question/request can promote this observed goal.
        goal["status"] = "collecting"
        return [], [], {
            "stage": "observation",
            "outcome": "observed_pending_request",
        }
    if act.confidence < 0.65:
        goal["status"] = "waiting"
        diagnosis = {
            "stage": "intent_resolution",
            "code": "ambiguous_goal",
            "summary": "当前目标还不够明确，暂时不能安全执行。",
            "missing_inputs": [{
                "type": "goal_details",
                "description": "需要补充期望结果或执行范围",
            }],
            "required_capabilities": list(goal.get("required_capabilities") or []),
            "required_capability_concepts": [],
            "agent_matches": [],
            "recommended_actions": [{
                "action": "clarify_goal",
                "description": "补充期望结果、范围或输入材料",
            }],
            "retryable": True,
        }
        return [], [_interaction_command(
            goal,
            message,
            interaction_type="clarification",
            content=f"我理解你想处理“{_short_goal(goal)}”，但还不够确定。能再补充一下期望结果吗？",
        )], {
            "stage": "intent_resolution",
            "outcome": "blocked",
            "diagnosis": diagnosis,
        }

    if goal["semantic_kind"] == "informational_query":
        _refresh_information_query_profile(goal, message)
        query_profile = (
            goal.get("query_profile")
            if isinstance(goal.get("query_profile"), dict)
            else {}
        )
        if (
            query_profile.get("information_scope") == "conversation_or_local"
            and not _message_explicitly_addresses_gm(message)
        ):
            # The source of truth is a person or local artifact in this group,
            # not an autonomous Agent.  Observe the question unless GM was
            # explicitly addressed; a later human answer can resolve it.
            goal["status"] = "collecting"
            return [], [], {
                "stage": "observation",
                "outcome": "observed_group_local_query",
            }

    if (
        goal["semantic_kind"] == "informational_query"
        and act.act_type in {"answer", "correct"}
        and (act.fact_updates or act.operation == "resolve")
        and _conversation_answer_is_conclusive(goal, act, message)
    ):
        commands: list[dict[str, Any]] = []
        if prior_command is not None:
            prior_command_id = str(prior_command.get("id") or "")
            cancel = _execution_command(
                goal,
                command_type="cancel_execution",
                executor=None,
                payload={
                    "supersedes_command_id": prior_command_id,
                    "reason": "answered_or_corrected_in_conversation",
                },
            )
            cancel["supersedes_command_ids"] = [prior_command_id]
            _supersede_command_records(
                action_plans,
                prior_command_id,
                superseded_by=cancel["id"],
                reason="answered_or_corrected_in_conversation",
            )
            _bind_execution_command(
                goal,
                cancel,
                executor=None,
                preserve_generation=True,
                status="cancellation_requested",
            )
            commands.append(cancel)
        goal["status"] = "completed"
        return commands, [], {
            "stage": "answer",
            "outcome": "completed",
            "resolution_source": "conversation_fact",
        }

    if goal["requested_effect"] in {"privileged", "destructive"} or goal[
        "semantic_kind"
    ] == "privileged_action":
        if goal["status"] != "authorized":
            goal["status"] = "awaiting_confirmation"
            diagnosis = {
                "stage": "authorization",
                "code": "confirmation_required",
                "summary": "目标包含权限或高副作用操作，需要明确确认。",
                "missing_inputs": [{
                    "type": "authorized_confirmation",
                    "description": "需要有权限成员明确确认执行",
                }],
                "required_capabilities": list(goal.get("required_capabilities") or []),
                "required_capability_concepts": [],
                "agent_matches": [],
                "recommended_actions": [{
                    "action": "request_confirmation",
                    "description": "请有权限成员确认是否执行",
                }],
                "retryable": True,
            }
            return [], [_interaction_command(
                goal,
                message,
                interaction_type="confirmation_required",
                content=(
                    f"“{_short_goal(goal)}”涉及权限或有副作用的操作，"
                    "需要有权限的成员明确确认后才能执行。"
                ),
            )], {
                "stage": "authorization",
                "outcome": "blocked",
                "diagnosis": diagnosis,
            }
        if not _member_can_authorize(message, group_members):
            goal["status"] = "awaiting_confirmation"
            diagnosis = {
                "stage": "authorization",
                "code": "authorization_required",
                "summary": "确认人没有执行该高副作用操作的决策权限。",
                "missing_inputs": [{
                    "type": "authorized_actor",
                    "description": "需要有权限负责人确认",
                }],
                "required_capabilities": list(goal.get("required_capabilities") or []),
                "required_capability_concepts": [],
                "agent_matches": [],
                "recommended_actions": [{
                    "action": "request_authorized_actor",
                    "description": "请群内有权限的负责人确认",
                }],
                "retryable": True,
            }
            return [], [_interaction_command(
                goal,
                message,
                interaction_type="authorization_required",
                content=(
                    f"已收到对“{_short_goal(goal)}”的确认，但确认人没有执行"
                    "该操作的决策权限，请由群内有权限的负责人确认。"
                ),
            )], {
                "stage": "authorization",
                "outcome": "blocked",
                "diagnosis": diagnosis,
            }

    if goal["semantic_kind"] == "scheduled_action":
        match = _match_agent(goal, group_members)
        if match["status"] != "selected":
            goal["status"] = "waiting"
            diagnosis = _agent_match_diagnosis(goal, match)
            return [], [_interaction_command(
                goal,
                message,
                interaction_type=str(match["status"]),
                content=_diagnosis_initial_response(goal, diagnosis),
            )], {
                "stage": "capability_resolution",
                "outcome": "blocked",
                "diagnosis": diagnosis,
            }
        executor = match["selected_agent"]
        command = _execution_command(
            goal,
            command_type="schedule",
            executor=executor,
            payload={"facts": copy.deepcopy(goal.get("facts") or {})},
        )
        _bind_execution_command(
            goal,
            command,
            executor=executor,
            preserve_generation=False,
            status="requested",
        )
        goal["status"] = "queued"
        return [command], [_interaction_command(
            goal,
            message,
            interaction_type="accepted",
            content=(
                f"好的，我已记录“{_short_goal(goal)}”，"
                f"并交给 {executor['name']} 按时处理。"
            ),
        )], {
            "stage": "scheduling",
            "outcome": "scheduled",
            "agent_match": match,
        }

    preflight = _preflight_goal_inputs(
        goal,
        message,
        message_history,
        group_members,
        mutation=mutation,
    )
    if preflight is not None:
        goal["status"] = "waiting"
        commands = _suspend_for_blocking_refinement(
            goal,
            prior_command,
            mutation,
            action_plans=action_plans,
            reason=str(preflight.get("code") or "input_preflight_blocked"),
        )
        return commands, [_interaction_command(
            goal,
            message,
            interaction_type="missing_context",
            content=_diagnosis_initial_response(goal, preflight),
        )], {
            "stage": "input_preflight",
            "outcome": "blocked",
            "diagnosis": preflight,
            "mutation": copy.deepcopy(mutation),
        }

    match = _match_agent(
        goal,
        group_members,
        additional_concepts=_unique([
            *_refinement_capability_concepts(mutation),
            *_context_capability_concepts(goal, message_history),
        ]),
    )
    if match["status"] == "multi_agent_required":
        if not bool(goal.get("multi_agent_planning_authorized")):
            goal["status"] = "collecting"
            return [], [], {
                "stage": "multi_agent_planning",
                "outcome": "observed_pending_request",
                "agent_match": match,
                "mutation": copy.deepcopy(mutation),
            }
        diagnosis = _agent_match_diagnosis(goal, match)
        commands = _suspend_for_blocking_refinement(
            goal,
            prior_command,
            mutation,
            action_plans=action_plans,
            reason="upgraded_to_multi_agent_planning",
        )
        goal["status"] = "queued"
        planning_request = _multi_agent_planning_request(
            goal,
            match=match,
            mutation=mutation,
        )
        previous_planning_request = _latest_goal_planning_request(
            goal,
            action_plans,
        )
        if previous_planning_request is not None:
            planning_request["request_type"] = "revise_multi_agent_plan"
            planning_request["supersedes_planning_request_id"] = (
                previous_planning_request.get("id")
            )
            return commands, [], {
                "stage": "multi_agent_planning",
                "outcome": "planning_revised",
                "diagnosis": diagnosis,
                "planning_request": planning_request,
                "agent_match": match,
                "mutation": copy.deepcopy(mutation),
            }
        team_names = [
            str(item.get("name") or item.get("id") or "").strip()
            for item in match.get("recommended_team") or []
            if isinstance(item, dict)
        ]
        team_detail = (
            f"候选协作成员为{'、'.join(_unique(team_names))}。"
            if team_names
            else "系统将按群内 Agent 能力完成子任务分配。"
        )
        return commands, [_interaction_command(
            goal,
            message,
            interaction_type="planning_requested",
            content=(
                f"“{_short_goal(goal)}”需要多类能力，已创建多 Agent 规划任务；"
                f"{team_detail}接下来将先生成并校验执行图，再逐节点派发。"
            ),
        )], {
            "stage": "multi_agent_planning",
            "outcome": "planning_requested",
            "diagnosis": diagnosis,
            "planning_request": planning_request,
            "agent_match": match,
            "mutation": copy.deepcopy(mutation),
        }
    if match["status"] != "selected":
        goal["status"] = "waiting"
        diagnosis = _agent_match_diagnosis(goal, match)
        commands = _suspend_for_blocking_refinement(
            goal,
            prior_command,
            mutation,
            action_plans=action_plans,
            reason=str(match.get("status") or "capability_resolution_blocked"),
        )
        return commands, [_interaction_command(
            goal,
            message,
            interaction_type=str(match["status"]),
            content=_diagnosis_initial_response(goal, diagnosis),
        )], {
            "stage": "capability_resolution",
            "outcome": "blocked",
            "diagnosis": diagnosis,
            "mutation": copy.deepcopy(mutation),
        }
    executor = match["selected_agent"]
    command_payload = {
        "goal": goal.get("goal"),
        "facts": copy.deepcopy(goal.get("facts") or {}),
        "fact_provenance": copy.deepcopy(
            goal.get("fact_provenance") or {}
        ),
        "task_facts": copy.deepcopy(goal.get("task_facts") or []),
        "participants": list(goal.get("participants") or []),
        "query_profile": copy.deepcopy(goal.get("query_profile")),
        "required_capabilities": list(goal.get("required_capabilities") or []),
        "required_capability_concepts": list(
            match.get("required_capability_concepts") or []
        ),
        "reply_to_message_id": goal.get("reply_to_message_id"),
    }
    if (
        material_refinement
        and prior_status in {"queued", "executing"}
        and prior_command is not None
    ):
        prior_command_id = str(prior_command.get("id") or "")
        command_type = (
            "amend_execution"
            if prior_status == "executing" or prior_command.get("execution_id")
            else "revise_execution"
        )
        command_payload.update({
            "target_command_id": prior_command_id,
            "target_execution_id": prior_command.get("execution_id"),
            "supersedes_command_id": prior_command_id,
            "changes": copy.deepcopy(mutation),
        })
        command = _execution_command(
            goal,
            command_type=command_type,
            executor=executor,
            payload=command_payload,
        )
        command["supersedes_command_ids"] = [prior_command_id]
        _supersede_command_records(
            action_plans,
            prior_command_id,
            superseded_by=command["id"],
            reason="goal_requirements_refined",
        )
        _bind_execution_command(
            goal,
            command,
            executor=executor,
            preserve_generation=True,
            status=(
                "amendment_requested"
                if command_type == "amend_execution"
                else "revision_requested"
            ),
        )
        goal["status"] = prior_status
        content = (
            f"已把对“{_short_goal(goal)}”的最新要求补充给 {executor['name']}，"
            "当前执行会按新版本继续。"
            if command_type == "amend_execution"
            else (
                f"已合并“{_short_goal(goal)}”的最新要求，"
                f"将由 {executor['name']} 按最新版本处理。"
            )
        )
        return [command], [_interaction_command(
            goal,
            message,
            interaction_type=(
                "execution_amended"
                if command_type == "amend_execution"
                else "execution_superseded"
            ),
            content=content,
        )], {
            "stage": "revision_control",
            "outcome": (
                "amended"
                if command_type == "amend_execution"
                else "superseded"
            ),
            "agent_match": match,
            "mutation": copy.deepcopy(mutation),
            "superseded_command_id": prior_command_id,
        }

    command = _execution_command(
        goal,
        command_type="invoke_agent",
        executor=executor,
        payload=command_payload,
    )
    if (
        isinstance(prior_command, dict)
        and str(prior_command.get("command_type") or "")
        == "suspend_execution"
    ):
        suspended_command_id = str(prior_command.get("id") or "")
        if suspended_command_id:
            command["supersedes_command_ids"] = [suspended_command_id]
            command["payload"]["supersedes_command_id"] = suspended_command_id
            _supersede_command_records(
                action_plans,
                suspended_command_id,
                superseded_by=command["id"],
                reason="goal_inputs_resolved",
            )
    _bind_execution_command(
        goal,
        command,
        executor=executor,
        preserve_generation=False,
        status="requested",
    )
    goal["status"] = "queued"
    informational_query = goal.get("semantic_kind") == "informational_query"
    query_profile = (
        goal.get("query_profile")
        if isinstance(goal.get("query_profile"), dict)
        else {}
    )
    unverified = str(
        query_profile.get("epistemic_status") or ""
    ) == "unverified"
    query_subject = str(query_profile.get("topic") or "").strip()
    if not query_subject:
        query_subject = _short_goal(goal)
    return [command], [_interaction_command(
        goal,
        message,
        interaction_type=(
            "research_started" if informational_query else "accepted"
        ),
        content=(
            (
                f"已将“{query_subject}”作为"
                f"{'未经核实的线索' if unverified else '信息查询'}记录，"
                f"正在请 {executor['name']} 查询并核验相关信息；"
                "结果会回复到这条消息。"
            )
            if informational_query
            else (
                f"我来处理“{_short_goal(goal)}”，已向 {executor['name']} "
                "提交执行请求；当前正在等待执行器接收，结果会回复到原消息。"
            )
        ),
    )], {
        "stage": "dispatch",
        "outcome": "dispatched",
        "agent_match": match,
    }


def _is_goal_inquiry(message: ChatMessage, act: MessageAct) -> bool:
    if act.act_type != "question":
        return False
    if act.fact_updates:
        return False
    text = str(message.text or "").strip()
    if not text:
        return False
    if re.search(
        r"(改成|改为|换成|改用|取消|停止|确认|批准|执行|开始|重试|再试|"
        r"重新执行|重新开始)",
        text,
        re.I,
    ):
        return False
    query_types = _goal_inquiry_query_types(text)
    if {
        "owner_summary",
        "decision_and_conflicts",
        "executability",
    }.intersection(query_types):
        # These answers depend on richer live task/Goal state than the compact
        # deterministic failure diagnosis carries. Let the grounded model reply
        # pass through while still recording it as a read-only inquiry.
        return False
    return bool(query_types)


def _is_internal_goal_state_request(
    message: ChatMessage,
    act: MessageAct,
) -> bool:
    """Separate control-plane state reads from execution-plane work.

    This predicate describes the semantic boundary once and is reused by both
    authorization and Goal projection. It intentionally requires references to
    tracked work or coordination fields, so an external diagnostic such as
    ``排查支付接口为什么失败`` remains executable.
    """
    if act.act_type not in {"request", "question"}:
        return False
    if act.operation in {"cancel", "confirm", "resolve"}:
        return False
    if act.semantic_kind in {"privileged_action", "scheduled_action"}:
        return False
    if (
        act.semantic_kind == "transformation_request"
        and act.requested_effect != "read_only"
    ):
        return False
    return is_internal_work_state_inquiry_text(message.text)


def _looks_like_human_assignment_question(text: str) -> bool:
    value = str(text or "").strip()
    if not value:
        return False
    # Questions explicitly about Agent capability are handled by the generic
    # “who can do it” inquiry path.  The patterns below are about operational
    # ownership in the human team and must not imply dispatch authority.
    if re.search(r"(?:哪个|哪些|什么样的?|谁).{0,8}(?:Agent|agent|智能体)", value):
        return False
    if _looks_like_human_group_fact_question(value):
        return False
    return bool(re.search(
        # Chinese commonly omits the prospective modal ("库存谁配？").  The
        # retrospective aspect is excluded above, so these bare action forms
        # still represent an unresolved assignment safely.
        r"谁(?:来|去|能|可以)?(?:负责|认领|承接|接手|配置|配|发布|发|跟进|"
        r"联系|找|问|催|对接|协调|沟通|处理|接|改|做|拿|补|确认|给|提供)",
        value,
        re.I,
    ))


def _looks_like_human_group_fact_question(text: str) -> bool:
    """Recognize retrospective group facts without inventing work authority."""
    value = str(text or "").strip()
    if not value or re.search(r"谁(?:来|去|能|可以|负责|认领|承接|接手)", value):
        return False
    return bool(re.search(
        r"(?:是)?谁.{0,12}(?:拿走了?|拿了|带走了?|借走了?|动了|改了|删了|"
        r"发的|上传的|放的|关了|开的|操作的|处理的)"
        r"|(?:样品|文件|资料|账号|设备|物料|盒子|东西).{0,12}谁"
        r".{0,10}(?:拿走了?|拿了|带走了?|借走了?|动了|改了|改的|删了|删的|发的|上传的)",
        value,
        re.I,
    ))


def _looks_like_unowned_work(text: str) -> bool:
    value = str(text or "").strip()
    if not value:
        return False
    if _looks_like_human_assignment_question(value):
        return True
    explicit_gap = bool(re.search(
        r"(?:没人|没有人|无人|尚未有人|还没有人|暂时没人).{0,10}"
        r"(?:处理|负责|跟进|认领|承接|配置|发布|创建|准备|补)|"
        r"(?:未|没有|尚未).{0,6}(?:认领|明确负责人|owner)",
        value,
        re.I,
    ))
    permission_gap = bool(re.search(
        r"(?:没权限|没有权限|无权限|权限不足|权限不够|不能操作|无法操作)",
        value,
        re.I,
    )) and bool(re.search(
        r"(?:还要|仍要|需要|得|要).{0,20}"
        r"(?:处理|配置|发布|创建|准备|补|开通|加白|验收|测试)",
        value,
        re.I,
    ))
    return explicit_gap or permission_gap


def _record_model_answered_goal_inquiry(
    *,
    goal: dict[str, Any],
    act: MessageAct,
    message: ChatMessage,
    goal_diagnoses: list[dict[str, Any]],
) -> dict[str, Any]:
    """Audit a read-only query whose grounded answer comes from the model.

    No interaction command is created here. The model has seen the richer task
    and Goal context and its valid group reply remains authoritative; the Goal
    projector therefore has no effect to overwrite it with.
    """
    diagnosis = _latest_goal_diagnosis(goal, goal_diagnoses)
    return {
        "id": _new_id("inquiry"),
        "at": _now_iso(),
        "message_id": message.id,
        "goal_id": goal["id"],
        "attempt_id": (
            diagnosis.get("attempt_id")
            if isinstance(diagnosis, dict)
            else goal.get("last_attempt_id")
        ),
        "diagnosis_id": (
            diagnosis.get("id") if isinstance(diagnosis, dict) else None
        ),
        "based_on_revision": int(goal.get("revision") or 0),
        "query_types": _goal_inquiry_query_types(message.text)
        or ["current_status"],
        "read_only": True,
        "response_source": "model_grounded_state",
        "evidence_message_ids": _unique([
            *act.evidence_message_ids,
            message.id,
        ]),
    }


def _record_goal_inquiry(
    *,
    goal: dict[str, Any],
    act: MessageAct,
    message: ChatMessage,
    goal_diagnoses: list[dict[str, Any]],
    group_members: list[dict[str, Any]],
) -> tuple[dict[str, Any], dict[str, Any]]:
    diagnosis = _latest_goal_diagnosis(goal, goal_diagnoses)
    query_types = _goal_inquiry_query_types(message.text) or ["current_status"]
    inquiry = {
        "id": _new_id("inquiry"),
        "at": _now_iso(),
        "message_id": message.id,
        "goal_id": goal["id"],
        "attempt_id": (
            diagnosis.get("attempt_id")
            if isinstance(diagnosis, dict)
            else goal.get("last_attempt_id")
        ),
        "diagnosis_id": (
            diagnosis.get("id") if isinstance(diagnosis, dict) else None
        ),
        "based_on_revision": int(goal.get("revision") or 0),
        "query_types": query_types,
        "read_only": True,
        "evidence_message_ids": _unique([
            *act.evidence_message_ids,
            message.id,
        ]),
    }
    content = _answer_goal_inquiry(
        goal=goal,
        diagnosis=diagnosis,
        query_types=query_types,
        group_members=group_members,
    )
    interaction = _interaction_command(
        goal,
        message,
        interaction_type="goal_diagnosis_answer",
        content=content,
    )
    interaction["inquiry_id"] = inquiry["id"]
    interaction["diagnosis_id"] = inquiry.get("diagnosis_id")
    return inquiry, interaction


def _latest_goal_diagnosis(
    goal: dict[str, Any],
    diagnoses: list[dict[str, Any]],
) -> dict[str, Any] | None:
    diagnosis_id = str(goal.get("last_diagnosis_id") or "")
    if diagnosis_id:
        found = next(
            (
                item
                for item in reversed(diagnoses)
                if str(item.get("id") or "") == diagnosis_id
            ),
            None,
        )
        if found is not None:
            return found
    return next(
        (
            item
            for item in reversed(diagnoses)
            if str(item.get("goal_id") or "") == str(goal.get("id") or "")
        ),
        None,
    )


def _answer_goal_inquiry(
    *,
    goal: dict[str, Any],
    diagnosis: dict[str, Any] | None,
    query_types: list[str],
    group_members: list[dict[str, Any]],
) -> str:
    if not diagnosis:
        status = _goal_status_text(str(goal.get("status") or "unknown"))
        return (
            f"“{_short_goal(goal)}”当前状态是{status}。"
            "目前没有记录到可解释的失败诊断。"
        )

    parts: list[str] = []
    if "failure_reason" in query_types:
        parts.append(str(diagnosis.get("summary") or "当前尝试未能继续。"))

    if "missing_requirements" in query_types:
        missing = [
            str(item.get("description") or item.get("type") or "").strip()
            for item in diagnosis.get("missing_inputs") or []
            if isinstance(item, dict)
        ]
        missing.extend(
            _capability_label(item)
            for item in diagnosis.get("missing_capabilities") or []
        )
        parts.append(
            "当前缺少：" + "、".join(_unique(missing))
            if missing
            else "当前诊断没有发现缺失输入或缺失能力。"
        )

    if "required_capabilities" in query_types:
        capabilities = [
            _capability_label(item)
            for item in (
                diagnosis.get("required_capability_concepts")
                or diagnosis.get("required_capabilities")
                or []
            )
        ]
        parts.append(
            "这个目标需要：" + "、".join(_unique(capabilities)) + "。"
            if capabilities
            else "现有信息还不足以确定准确的能力要求。"
        )

    if (
        "candidate_agents" in query_types
        or "required_capabilities" in query_types
        or "assignment_explanation" in query_types
    ):
        candidates = [
            item
            for item in diagnosis.get("agent_matches") or []
            if isinstance(item, dict)
            and item.get("matched")
            and item.get("available", True)
        ]
        if candidates:
            rendered = []
            for item in candidates[:4]:
                matched = "、".join(
                    _capability_label(value)
                    for value in item.get("matched") or []
                )
                rendered.append(
                    f"{item.get('name') or item.get('agent_id')}"
                    + (f"可覆盖{matched}" if matched else "")
                )
            parts.append("群内候选：" + "；".join(rendered) + "。")
        elif "candidate_agents" in query_types:
            parts.append("当前没有找到具备明确匹配证据的可执行 Agent。")

    if "next_steps" in query_types:
        actions = [
            str(item.get("description") or "").strip()
            for item in diagnosis.get("recommended_actions") or []
            if isinstance(item, dict)
        ]
        parts.append(
            "建议下一步：" + "；".join(_unique(actions)) + "。"
            if actions
            else "当前没有可自动执行的下一步建议。"
        )

    if "current_status" in query_types:
        parts.append(
            f"目标当前处于{_goal_status_text(str(goal.get('status') or 'unknown'))}状态。"
        )

    missing_inputs = [
        str(item.get("description") or item.get("type") or "").strip()
        for item in diagnosis.get("missing_inputs") or []
        if isinstance(item, dict)
    ]
    if (
        missing_inputs
        and "missing_requirements" not in query_types
        and "failure_reason" not in query_types
    ):
        parts.append("当前真正阻塞的是：" + "、".join(_unique(missing_inputs)) + "。")
    return "".join(parts) or str(diagnosis.get("summary") or "当前没有更多诊断信息。")


def _goal_status_text(status: str) -> str:
    return {
        "collecting": "信息收集中",
        "ready": "待执行",
        "waiting": "等待补充",
        "awaiting_confirmation": "等待确认",
        "authorized": "已授权",
        "queued": "已排队",
        "executing": "执行中",
        "completed": "已完成",
        "cancelled": "已取消",
        "failed": "失败",
    }.get(status, status or "未知")


def _record_goal_attempt(
    *,
    goal: dict[str, Any],
    message: ChatMessage,
    planning: dict[str, Any],
    commands: list[dict[str, Any]],
    interactions: list[dict[str, Any]],
) -> dict[str, Any]:
    now = _now_iso()
    return {
        "id": _new_id("attempt"),
        "goal_id": goal["id"],
        "message_id": message.id,
        "based_on_revision": int(goal.get("revision") or 0),
        "stage": str(planning.get("stage") or "unknown"),
        "outcome": str(planning.get("outcome") or "observed"),
        "diagnosis_id": None,
        "execution_command_ids": [
            str(item.get("id"))
            for item in commands
            if item.get("id")
        ],
        "interaction_command_ids": [
            str(item.get("id"))
            for item in interactions
            if item.get("id")
        ],
        "started_at": now,
        "completed_at": now,
    }


def _record_goal_diagnosis(
    *,
    goal: dict[str, Any],
    attempt: dict[str, Any],
    payload: dict[str, Any],
) -> dict[str, Any]:
    return {
        "id": _new_id("diagnosis"),
        "at": _now_iso(),
        "goal_id": goal["id"],
        "attempt_id": attempt["id"],
        "based_on_revision": int(goal.get("revision") or 0),
        "stage": str(payload.get("stage") or attempt.get("stage") or "unknown"),
        "code": str(payload.get("code") or "unknown"),
        "summary": str(payload.get("summary") or "当前尝试未能继续。"),
        "missing_inputs": copy.deepcopy(payload.get("missing_inputs") or []),
        "required_capabilities": list(payload.get("required_capabilities") or []),
        "required_capability_concepts": list(
            payload.get("required_capability_concepts") or []
        ),
        "missing_capabilities": list(payload.get("missing_capabilities") or []),
        "agent_matches": copy.deepcopy(payload.get("agent_matches") or []),
        "recommended_actions": copy.deepcopy(
            payload.get("recommended_actions") or []
        ),
        "retryable": bool(payload.get("retryable")),
        "public_detail": copy.deepcopy(payload.get("public_detail") or {}),
    }


def _compact_diagnosis(diagnosis: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": diagnosis.get("id"),
        "stage": diagnosis.get("stage"),
        "code": diagnosis.get("code"),
        "summary": diagnosis.get("summary"),
        "retryable": diagnosis.get("retryable"),
    }


def _preflight_goal_inputs(
    goal: dict[str, Any],
    message: ChatMessage,
    message_history: list[dict[str, Any]],
    group_members: list[dict[str, Any]],
    *,
    mutation: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    information_query_preflight = _information_query_preflight(
        goal,
        group_members,
    )
    if information_query_preflight is not None:
        return information_query_preflight

    goal_text = str(goal.get("goal") or message.text or "")
    needs_group_history = bool(
        re.search(r"(群内|群聊|聊天|对话|本群)", goal_text, re.I)
        and re.search(r"(总结|汇总|归纳|摘要|报告|问题|事项)", goal_text, re.I)
    )
    if not needs_group_history:
        return None
    prior_messages = [
        item
        for item in message_history
        if isinstance(item, dict)
        and str(item.get("id") or "") != message.id
        and str((item.get("metadata") or {}).get("lifecycleStatus") or "active")
        == "active"
        and str(item.get("text") or "").strip()
    ]
    if not prior_messages:
        concepts = _required_capability_concepts(goal_text)
        match = _match_agent(goal, group_members)
        return {
            "stage": "input_preflight",
            "code": "missing_context",
            "summary": "当前没有加载到可供总结的历史群聊内容。",
            "missing_inputs": [{
                "type": "group_message_history",
                "description": "需要加载待总结时间范围内的群聊记录",
            }],
            "required_capabilities": list(goal.get("required_capabilities") or []),
            "required_capability_concepts": concepts,
            "missing_capabilities": list(match.get("missing_capabilities") or []),
            "agent_matches": copy.deepcopy(match.get("candidates") or []),
            "recommended_actions": [
                {
                    "action": "load_group_history",
                    "description": "加载或提供需要总结的群聊记录",
                },
                {
                    "action": "specify_time_range",
                    "description": "指定需要总结的时间范围",
                },
            ],
            "retryable": True,
            "public_detail": {
                "available_message_count_before_request": 0,
            },
        }

    requirement_text = " ".join([
        str((mutation or {}).get("changed_text") or ""),
        " ".join(str(value) for value in (goal.get("facts") or {}).values()),
    ])
    asks_for_answers = bool(
        re.search(r"(解答|答案|回答|解决方案|answer|resolution)", requirement_text, re.I)
    )
    weather_questions = [
        str(item.get("text") or "").strip()
        for item in prior_messages
        if re.search(r"(天气|weather)", str(item.get("text") or ""), re.I)
    ]
    if asks_for_answers and any(
        not _weather_question_has_location(text)
        for text in weather_questions
    ):
        concepts = _unique([
            *_refinement_capability_concepts(mutation or {}),
            "realtime_information_lookup",
        ])
        goal["required_capability_concepts"] = _unique([
            *(goal.get("required_capability_concepts") or []),
            *concepts,
        ])
        match = _match_agent(
            goal,
            group_members,
            additional_concepts=concepts,
        )
        return {
            "stage": "input_preflight",
            "code": "missing_required_input",
            "summary": "报告需要回答群内天气问题，但该问题没有提供地点。",
            "missing_inputs": [{
                "type": "weather_location",
                "description": "需要提供天气问题对应的城市或地区",
            }],
            "required_capabilities": list(goal.get("required_capabilities") or []),
            "required_capability_concepts": concepts,
            "missing_capabilities": list(match.get("missing_capabilities") or []),
            "agent_matches": copy.deepcopy(match.get("candidates") or []),
            "recommended_actions": [{
                "action": "provide_weather_location",
                "description": "补充需要查询天气的城市或地区",
            }],
            "retryable": True,
            "public_detail": {
                "weather_questions": weather_questions,
            },
        }
    return None


CAPABILITY_CONCEPT_RULES: dict[str, dict[str, str]] = {
    "conversation_summarization": {
        "label": "群聊内容读取与摘要",
        "goal": (
            r"((群聊|群里|群内|聊天|对话|讨论|消息|会议|聊出来).{0,16}"
            r"(总结|汇总|归纳|摘要)|"
            r"(总结|汇总|归纳|摘要).{0,16}"
            r"(群聊|群里|群内|聊天|对话|讨论|消息|会议|聊出来)|"
            r"summari[sz]e.{0,16}(chat|conversation|discussion|meeting))"
        ),
        "agent": r"(summary|summar|写作|沟通|communication|report|报告|文档|writing)",
    },
    "issue_clustering": {
        "label": "问题提取与归类",
        "goal": r"(问题|议题|事项|风险点|issue|problem)",
        "agent": r"(analysis|分析|洞察|incident|issue|risk|问题|归类)",
    },
    "report_generation": {
        "label": "报告组织与生成",
        "goal": r"(报告|简报|文档|report|brief)",
        "agent": r"(report|writing|communication|文档|写作|报告|沟通)",
    },
    "translation": {
        "label": "翻译",
        "goal": r"(翻译|translate|translation)",
        "agent": r"(翻译|translate|translation|localization)",
    },
    "data_analysis": {
        "label": "数据分析",
        "goal": r"(数据|指标|统计|趋势|分析|data|metric)",
        "agent": r"(data|analytics|analysis|数据|分析|统计)",
    },
    "issue_resolution": {
        "label": "问题解答与解决方案",
        "goal": r"(解答|答案|回答|解决方案|answer|resolution)",
        "agent": r"(research|调研|analysis|分析|诊断|support|解决|resolution)",
    },
    "realtime_information_lookup": {
        "label": "实时信息查询",
        "goal": r"(天气|实时|当前|weather|realtime)",
        "agent": (
            r"(weather|天气|realtime|实时|联网|检索|"
            r"(?:^|[^a-z])(?:web|search)(?:[^a-z]|$))"
        ),
    },
    "public_information_search": {
        "label": "公开信息与事件检索",
        "goal": (
            r"(新闻|公开信息|公开报道|媒体报道|发生了?什么|出了?什么事|"
            r"了解.{0,30}(?:事件|情况)|查询.{0,30}(?:事件|情况)|"
            r"\b(?:news|public\s+information|event\s+lookup)\b)"
        ),
        "agent": (
            r"(research|调研|检索|搜索|search|information|情报|洞察|"
            r"(?:^|[^a-z])web(?:[^a-z]|$))"
        ),
    },
    "source_verification": {
        "label": "消息来源与事实核验",
        "goal": (
            r"(听说|据说|传闻|未经核实|核实|查证|真假|是否属实|"
            r"\b(?:rumou?r|allegedly|verify|fact.?check)\b)"
        ),
        "agent": (
            r"(research|调研|核验|查证|验证|证据|evidence|verify|"
            r"fact.?check|test|测试)"
        ),
    },
    "internal_incident_lookup": {
        "label": "内部事件查询与核实",
        "goal": (
            r"(研发中心|园区|公司内部|内部事件|内部事故|内部通报|"
            r"\b(?:internal\s+incident|workplace\s+incident)\b)"
        ),
        "agent": (
            r"(research|调研|incident|事件|事故|安全|risk|风险|"
            r"应急|核验|查证)"
        ),
    },
}


def _required_capability_concepts(goal_text: str) -> list[str]:
    return [
        concept
        for concept, rule in CAPABILITY_CONCEPT_RULES.items()
        if re.search(rule["goal"], goal_text, re.I)
    ]


def _fact_provenance(
    message: ChatMessage,
    *,
    key: str,
    value: str,
) -> dict[str, Any]:
    source_text = f"{message.text} {value}".strip()
    normalized_key = str(key or "").strip().casefold()
    normalized_value = str(value or "").strip().casefold()
    if normalized_key == "epistemic_status" and normalized_value in {
        "unverified",
        "verified",
        "provided",
        "unknown",
    }:
        epistemic_status = normalized_value
        source_type = "semantic_annotation"
    elif re.search(
        r"(听说|据说|传闻|好像|可能|似乎|未经核实|"
        r"\b(?:rumou?r|allegedly|unverified|might|possibly)\b)",
        source_text,
        re.I,
    ):
        epistemic_status = "unverified"
        source_type = "reported_speech"
    elif re.search(
        r"(已确认|已经确认|证实|已核实|官方通报|"
        r"\b(?:confirmed|verified|officially\s+reported)\b)",
        source_text,
        re.I,
    ):
        epistemic_status = "verified"
        source_type = "message"
    else:
        epistemic_status = "provided"
        source_type = "message"
    return {
        "epistemic_status": epistemic_status,
        "source_type": source_type,
        "source_message_id": message.id,
        "source_author": message.author,
        "source_author_id": message.author_id,
        "value": value,
        "recorded_at": _now_iso(),
    }


def _refresh_information_query_profile(
    goal: dict[str, Any],
    message: ChatMessage,
) -> None:
    facts = goal.get("facts") if isinstance(goal.get("facts"), dict) else {}
    provenance = (
        goal.get("fact_provenance")
        if isinstance(goal.get("fact_provenance"), dict)
        else {}
    )
    combined = " ".join([
        str(goal.get("goal") or ""),
        str(message.text or ""),
        *[str(value) for value in facts.values() if str(value or "").strip()],
    ])
    if re.search(r"(天气|气温|weather)", combined, re.I):
        query_type = "weather_lookup"
    elif re.search(
        r"(事情|事件|情况|新闻|报道|事故|晕倒|受伤|故障|"
        r"\b(?:incident|event|news)\b)",
        combined,
        re.I,
    ):
        query_type = "event_lookup"
    else:
        query_type = "information_lookup"

    if _looks_like_conversation_local_information(combined):
        information_scope = "conversation_or_local"
    elif re.search(
        r"(公司内部|内部事件|内部事故|内部通报|研发中心|园区|"
        r"\b(?:internal|workplace)\b)",
        combined,
        re.I,
    ):
        information_scope = "internal_or_ambiguous"
    elif re.search(
        r"(公开|新闻|报道|媒体|官网|\b(?:public|news|media)\b)",
        combined,
        re.I,
    ):
        information_scope = "public"
    else:
        information_scope = "public_or_unknown"

    epistemic_values = {
        str(item.get("epistemic_status") or "")
        for item in provenance.values()
        if isinstance(item, dict)
    }
    epistemic_status = (
        "unverified"
        if "unverified" in epistemic_values
        else "verified"
        if "verified" in epistemic_values
        else "unknown"
    )
    missing_slots = _information_query_missing_slots(
        query_type=query_type,
        combined=combined,
        current_text=str(message.text or ""),
    )
    concepts = _unique([
        *_required_capability_concepts(combined),
        *(
            ["public_information_search"]
            if (
                information_scope in {"public", "public_or_unknown"}
                and query_type in {"event_lookup", "information_lookup"}
                and not goal.get("required_capabilities")
            )
            else []
        ),
        *(
            ["source_verification"]
            if epistemic_status == "unverified"
            else []
        ),
        *(
            ["internal_incident_lookup"]
            if information_scope == "internal_or_ambiguous"
            and query_type == "event_lookup"
            else []
        ),
    ])
    goal["required_capability_concepts"] = _unique([
        *(goal.get("required_capability_concepts") or []),
        *concepts,
    ])
    goal["query_profile"] = {
        "query_type": query_type,
        "entities": _information_query_entities(facts, combined),
        "time_range": (
            str(
                facts.get("timeframe")
                or facts.get("time_range")
                or facts.get("date")
                or ""
            ).strip()
            or None
        ),
        "location": str(facts.get("location") or "").strip() or None,
        "topic": (
            str(
                facts.get("incident_detail")
                or facts.get("event_clue")
                or facts.get("incident")
                or facts.get("topic")
                or ""
            ).strip()
            or None
        ),
        "information_scope": information_scope,
        "epistemic_status": epistemic_status,
        "source_requirement": (
            "authoritative_or_two_independent_sources"
            if epistemic_status == "unverified"
            else "authoritative_source"
        ),
        "missing_slots": missing_slots,
        "answer_mode": (
            "clarify_then_research"
            if missing_slots
            else "research_then_reply"
        ),
        "required_capability_concepts": concepts,
    }


def _looks_like_conversation_local_information(text: str) -> bool:
    """Whether the answer source is the immediate human/group context.

    This is an epistemic category, not a blacklist for a particular social
    example.  Deictic and possessive references to shared physical/chat
    artifacts are observed, while known work domains and public/realtime
    capability concepts remain eligible for Agent execution.
    """
    value = str(text or "").strip()
    if not value:
        return False
    if classify_work_domains(value, profile="execution"):
        return False
    if _required_capability_concepts(value):
        return False
    return bool(re.search(
        r"(?:群里|群内|群文件|聊天里|刚才|上面|前面|"
        r"茶水间|办公室|工位|会议室|共享盘|"
        r"(?:这|那)(?:个|份|条|盒|杯|台|本|张)|"
        r"(?:我|你|他|她|谁)的)",
        value,
        re.I,
    ))


def _message_explicitly_addresses_gm(message: ChatMessage) -> bool:
    mentions = {
        str(value or "").strip().lstrip("@").casefold()
        for value in message.mentions
    }
    return bool(
        mentions.intersection({"gm", "gmagent", "gm-agent"})
        or re.search(r"@(?:GM|GMAgent|GM-Agent)\b", message.text, re.I)
    )


def _conversation_answer_is_conclusive(
    goal: dict[str, Any],
    act: MessageAct,
    message: ChatMessage,
) -> bool:
    """Do not terminate an Agent lookup on a tentative chat correction."""
    query_profile = (
        goal.get("query_profile")
        if isinstance(goal.get("query_profile"), dict)
        else {}
    )
    if str(query_profile.get("epistemic_status") or "") == "unverified":
        return False
    combined = " ".join([
        str(message.text or ""),
        *[str(item.value or "") for item in act.fact_updates],
    ])
    return not bool(re.search(
        r"(好像|可能|似乎|不确定|不太确定|印象里|大概|也许|据说|听说|未经核实|"
        r"\b(?:maybe|might|possibly|probably|seems?|unverified)\b)",
        combined,
        re.I,
    ))


def _is_read_only_confirmation_query(
    message: ChatMessage,
    act: MessageAct,
) -> bool:
    """Keep mixed requirement/confirmation questions out of error UX."""
    if act.requested_effect != "read_only":
        return False
    if act.act_type not in {"request", "question"}:
        return False
    return bool(re.search(
        r"(?:[?？]|是否|是不是|还是.{0,12}(?:吗|呢)|对吗|没错吧)",
        str(message.text or ""),
        re.I,
    ))


def _information_query_missing_slots(
    *,
    query_type: str,
    combined: str,
    current_text: str,
) -> list[str]:
    if query_type != "event_lookup":
        return []
    ambiguous_reference = bool(re.search(
        r"(那边|那里|这边|那个地方|某个地方|什么事情|什么事|"
        r"\b(?:over\s+there|what\s+happened)\b)",
        current_text,
        re.I,
    ))
    specific_event = bool(re.search(
        r"(研发中心|园区|公司|大厦|医院|学校|机场|车站|工厂|门店|"
        r"有人.{0,12}(?:晕倒|受伤|失联)|"
        r"(?:火灾|事故|故障|停电|泄漏|冲突|发布会|会议))",
        combined,
        re.I,
    ))
    if ambiguous_reference and not specific_event:
        return ["specific_event_scope"]
    return []


def _information_query_entities(
    facts: dict[str, Any],
    combined: str,
) -> list[str]:
    entities = [
        str(facts.get(key) or "").strip()
        for key in (
            "location",
            "organization",
            "site",
            "entity",
            "location_refinement",
        )
        if str(facts.get(key) or "").strip()
    ]
    inferred = re.findall(
        r"([\u4e00-\u9fffA-Za-z0-9_-]{2,}(?:研发中心|园区|公司|医院|学校))",
        combined,
        re.I,
    )
    entities.extend(
        re.sub(
            r"^(?:听说|据说|传闻中|位于|发生在)",
            "",
            value,
            flags=re.I,
        ).strip()
        for value in inferred
    )
    return _unique(entities)


def _information_query_preflight(
    goal: dict[str, Any],
    group_members: list[dict[str, Any]],
) -> dict[str, Any] | None:
    if str(goal.get("semantic_kind") or "") != "informational_query":
        return None
    profile = (
        goal.get("query_profile")
        if isinstance(goal.get("query_profile"), dict)
        else {}
    )
    missing_slots = list(profile.get("missing_slots") or [])
    if not missing_slots:
        return None
    descriptions = {
        "specific_event_scope": (
            "请补充具体地点、机构名称或事件线索"
            "（例如园区、研发中心或消息来源）"
        ),
    }
    concepts = list(profile.get("required_capability_concepts") or [])
    match = _match_agent(
        goal,
        group_members,
        additional_concepts=concepts,
    )
    return {
        "stage": "input_preflight",
        "code": "missing_required_input",
        "summary": "信息查询缺少可用于检索和核验的具体事件范围。",
        "missing_inputs": [
            {
                "type": slot,
                "description": descriptions.get(slot, f"请补充 {slot}"),
            }
            for slot in missing_slots
        ],
        "required_capabilities": list(goal.get("required_capabilities") or []),
        "required_capability_concepts": concepts,
        "missing_capabilities": list(match.get("missing_capabilities") or []),
        "agent_matches": copy.deepcopy(match.get("candidates") or []),
        "recommended_actions": [{
            "action": "clarify_event_scope",
            "description": descriptions["specific_event_scope"],
        }],
        "retryable": True,
        "public_detail": {
            "query_profile": copy.deepcopy(profile),
        },
    }


def _refinement_capability_concepts(
    mutation: dict[str, Any],
) -> list[str]:
    if mutation.get("materiality") != "material":
        return []
    return _required_capability_concepts(
        str(mutation.get("changed_text") or "")
    )


def _context_capability_concepts(
    goal: dict[str, Any],
    message_history: list[dict[str, Any]],
) -> list[str]:
    """Carry capabilities of summarized questions into the resulting deliverable."""
    facts = goal.get("facts") if isinstance(goal.get("facts"), dict) else {}
    goal_text = " ".join([
        str(goal.get("goal") or ""),
        *[str(value) for value in facts.values() if str(value or "").strip()],
    ])
    if not (
        re.search(r"(总结|汇总|归纳|报告|简报|summari[sz]e|report)", goal_text, re.I)
        and re.search(r"(答案|回答|解答|解决方案|answer|resolution)", goal_text, re.I)
    ):
        return []
    concepts: list[str] = []
    for item in message_history[-40:]:
        if not isinstance(item, dict):
            continue
        metadata = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
        if str(metadata.get("lifecycleStatus") or "active") != "active":
            continue
        text = str(item.get("text") or "").strip()
        if not text or not re.search(
            r"([?？]|怎么|如何|为什么|为何|多少|哪|谁|什么|几|天气|日期|时间)",
            text,
            re.I,
        ):
            continue
        concepts.extend(_required_capability_concepts(text))
    return _unique(concepts)


def _weather_question_has_location(text: str) -> bool:
    normalized = re.sub(
        r"(今天|明天|后天|现在|当前|天气|气温|怎么样|如何|怎样|多少|"
        r"请问|帮我|查一下|看一下|的|[?？。!！\s])",
        "",
        str(text or ""),
        flags=re.I,
    )
    return bool(
        re.search(r"[\u4e00-\u9fff]{2,}", normalized)
        or re.search(r"[A-Za-z]{3,}", normalized)
    )


def _capability_label(value: Any) -> str:
    normalized = str(value or "").strip()
    rule = CAPABILITY_CONCEPT_RULES.get(normalized)
    return str(rule.get("label")) if rule else normalized


def _match_agent(
    goal: dict[str, Any],
    group_members: list[dict[str, Any]],
    *,
    additional_concepts: list[str] | None = None,
) -> dict[str, Any]:
    agents = [
        member
        for member in group_members
        if is_agent_member(member)
    ]
    required = _unique(list(goal.get("required_capabilities") or []))
    inferred_concepts = _required_capability_concepts(
        str(goal.get("goal") or "")
    )
    goal_text = str(goal.get("goal") or "")
    report_or_summary_goal = bool(re.search(
        r"(总结|汇总|归纳|摘要|报告|简报|summari[sz]e|report|brief)",
        goal_text,
        re.I,
    ))
    concepts = _unique([
        *(goal.get("required_capability_concepts") or []),
        *(
            [
                concept
                for concept in inferred_concepts
                if (
                    not required
                    or concept == "realtime_information_lookup"
                    or (
                        report_or_summary_goal
                        and concept in {
                            "conversation_summarization",
                            "issue_clustering",
                            "report_generation",
                        }
                    )
                )
            ]
        ),
        *(additional_concepts or []),
    ])
    # Exact capability IDs come from the typed MessageAct/goal contract and
    # are the hard routing requirement.  Broad prose-derived concepts such as
    # "problem", "report" and "answer" are useful ranking hints, but making
    # them independent hard skills creates false capability gaps (a platform
    # troubleshooting Agent is expected to organize and report its own
    # findings).  Keep them observable for diagnostics while removing their
    # authority to veto an exact domain-capability match.
    has_domain_specific_requirement = any(
        str(item).casefold() not in {
            "communication",
            "writing",
            "report",
            "report_generation",
            "summarization",
            "conversation_summarization",
        }
        for item in required
    )
    advisory_concepts = (
        [
            concept
            for concept in concepts
            if concept in {
                "issue_clustering",
                "report_generation",
                "issue_resolution",
            }
        ]
        if has_domain_specific_requirement
        else []
    )
    hard_concepts = [
        concept for concept in concepts
        if concept not in set(advisory_concepts)
    ]
    if not agents:
        return {
            "status": "no_executable_agent",
            "required_capabilities": required,
            "required_capability_concepts": concepts,
            "advisory_capability_concepts": advisory_concepts,
            "selected_agent": None,
            "candidates": [],
            "missing_capabilities": [*required, *hard_concepts],
        }

    all_requirements = {
        *(f"cap:{item.casefold()}" for item in required),
        *(f"concept:{item}" for item in hard_concepts),
    }
    candidates: list[dict[str, Any]] = []
    union_coverage: set[str] = set()
    goal_tokens = _tokens(str(goal.get("goal") or ""))
    for agent in agents:
        agent_id = str(agent.get("id") or "").strip()
        name = str(
            agent.get("name") or agent.get("displayName") or agent_id
        ).strip()
        metadata = (
            agent.get("metadata")
            if isinstance(agent.get("metadata"), dict)
            else {}
        )
        available = not (
            agent.get("enabled") is False
            or metadata.get("enabled") is False
            or str(metadata.get("status") or "").lower()
            in {"disabled", "offline", "unavailable"}
        )
        capability_values, descriptor = _agent_capabilities(agent)
        covered: set[str] = {
            f"cap:{item.casefold()}"
            for item in required
            if item.casefold() in capability_values
        }
        for concept in concepts:
            rule = CAPABILITY_CONCEPT_RULES[concept]
            if re.search(rule["agent"], descriptor, re.I):
                covered.add(f"concept:{concept}")
        if available:
            union_coverage.update(covered)
        hard_covered = covered.intersection(all_requirements)
        missing = all_requirements - hard_covered
        lexical_score = len(goal_tokens & _tokens(descriptor)) * 0.05
        coverage_score = (
            len(hard_covered) / len(all_requirements)
            if all_requirements
            else 0.0
        )
        candidates.append({
            "agent_id": agent_id or name,
            "name": name or agent_id,
            "available": available,
            "coverage": (
                "exact"
                if all_requirements and not missing
                else "partial"
                if covered
                else "none"
            ),
            "coverage_score": round(coverage_score, 4),
            "score": round(coverage_score + lexical_score, 4),
            "matched": [
                item.split(":", 1)[1]
                for item in sorted(covered)
            ],
            "coverage_keys": sorted(covered),
            "advisory_matches": [
                item.split(":", 1)[1]
                for item in sorted(
                    covered.intersection({
                        f"concept:{concept}"
                        for concept in advisory_concepts
                    })
                )
            ],
            "missing": [
                item.split(":", 1)[1]
                for item in sorted(missing)
            ],
        })

    explicit_target = str(
        (goal.get("facts") or {}).get("target_agent") or ""
    ).strip()
    if explicit_target:
        target_matches = [
            item
            for item in candidates
            if explicit_target.casefold()
            in {
                str(item.get("agent_id") or "").casefold(),
                str(item.get("name") or "").casefold(),
            }
        ]
        if len(target_matches) == 1:
            selected = target_matches[0]
            report_only_gap = bool(
                required
                and set(selected.get("missing") or []).issubset(
                    {"report_generation"}
                )
            )
            if selected["available"] and (
                selected["coverage"] == "exact" or report_only_gap
            ):
                return {
                    "status": "selected",
                    "required_capabilities": required,
                    "required_capability_concepts": concepts,
                    "advisory_capability_concepts": advisory_concepts,
                    "selected_agent": {
                        "id": selected["agent_id"],
                        "name": selected["name"],
                    },
                    "candidates": candidates,
                    "missing_capabilities": list(
                        selected.get("missing") or []
                    ),
                    "selection_reason": "explicit_target_agent",
                }
            return {
                "status": "capability_unavailable",
                "required_capabilities": required,
                "required_capability_concepts": concepts,
                "advisory_capability_concepts": advisory_concepts,
                "selected_agent": None,
                "candidates": candidates,
                "missing_capabilities": list(
                    selected.get("missing") or []
                ),
                "explicit_target_agent": explicit_target,
            }

    exact = [
        item
        for item in candidates
        if item["available"] and item["coverage"] == "exact"
    ]
    if exact:
        exact.sort(key=lambda item: (item["score"], item["name"]), reverse=True)
        selected = exact[0]
        return {
            "status": "selected",
            "required_capabilities": required,
            "required_capability_concepts": concepts,
            "advisory_capability_concepts": advisory_concepts,
            "selected_agent": {
                "id": selected["agent_id"],
                "name": selected["name"],
            },
            "candidates": candidates,
            "missing_capabilities": [],
        }

    # A lightweight information query should stay a single-Agent interaction
    # when one Agent covers every explicit capability. Auxiliary concepts such
    # as source verification are execution-quality requirements, not by
    # themselves a reason to create a formal multi-Agent DAG.
    if str(goal.get("semantic_kind") or "") == "informational_query" and required:
        primary_requirement_keys = {
            *(f"cap:{item.casefold()}" for item in required),
            *(
                f"concept:{item}"
                for item in hard_concepts
                if item != "source_verification"
            ),
        }
        primary = [
            item
            for item in candidates
            if item["available"]
            and set(item.get("coverage_keys") or []).issuperset(
                primary_requirement_keys
            )
        ]
        if primary:
            primary.sort(
                key=lambda item: (item["score"], item["name"]),
                reverse=True,
            )
            selected = primary[0]
            return {
                "status": "selected",
                "required_capabilities": required,
                "required_capability_concepts": concepts,
                "advisory_capability_concepts": advisory_concepts,
                "selected_agent": {
                    "id": selected["agent_id"],
                    "name": selected["name"],
                },
                "candidates": candidates,
                "missing_capabilities": list(selected.get("missing") or []),
                "selection_reason": (
                    "informational_query_primary_capability_fallback"
                ),
            }

    # Report formatting is normally part of the output of the Agent that owns
    # the explicit domain capability. Do not require a second writing Agent
    # solely because a data/diagnostic task asks for its findings as a report.
    if required:
        explicit_keys = {f"cap:{item.casefold()}" for item in required}
        report_output_candidates = [
            item
            for item in candidates
            if item["available"]
            and set(item.get("coverage_keys") or []).issuperset(explicit_keys)
            and set(item.get("missing") or []).issubset({"report_generation"})
        ]
        if report_output_candidates:
            report_output_candidates.sort(
                key=lambda item: (item["score"], item["name"]),
                reverse=True,
            )
            selected = report_output_candidates[0]
            return {
                "status": "selected",
                "required_capabilities": required,
                "required_capability_concepts": concepts,
                "advisory_capability_concepts": advisory_concepts,
                "selected_agent": {
                    "id": selected["agent_id"],
                    "name": selected["name"],
                },
                "candidates": candidates,
                "missing_capabilities": list(selected.get("missing") or []),
                "selection_reason": "domain_agent_report_output_fallback",
            }

    available = [item for item in candidates if item["available"]]
    if (
        not required
        and len(available) == 1
        and (
            not all_requirements
            or (
                float(available[0].get("score") or 0) > 0
                and "realtime_information_lookup" not in set(concepts)
            )
        )
    ):
        selected = available[0]
        return {
            "status": "selected",
            "required_capabilities": required,
            "required_capability_concepts": concepts,
            "advisory_capability_concepts": advisory_concepts,
            "selected_agent": {
                "id": selected["agent_id"],
                "name": selected["name"],
            },
            "candidates": candidates,
            "missing_capabilities": list(selected.get("missing") or []),
            "selection_reason": "single_available_agent_fallback",
        }
    if not all_requirements:
        return {
            "status": "requirements_unresolved",
            "required_capabilities": required,
            "required_capability_concepts": concepts,
            "advisory_capability_concepts": advisory_concepts,
            "selected_agent": None,
            "candidates": candidates,
            "missing_capabilities": [],
        }

    if union_coverage.issuperset(all_requirements):
        recommended_team = _minimal_covering_team(
            candidates,
            all_requirements=all_requirements,
        )
        return {
            "status": "multi_agent_required",
            "required_capabilities": required,
            "required_capability_concepts": concepts,
            "advisory_capability_concepts": advisory_concepts,
            "selected_agent": None,
            "candidates": candidates,
            "recommended_team": recommended_team,
            "missing_capabilities": [],
        }
    missing = [
        item.split(":", 1)[1]
        for item in sorted(all_requirements - union_coverage)
    ]
    return {
        "status": "capability_unavailable",
        "required_capabilities": required,
        "required_capability_concepts": concepts,
        "advisory_capability_concepts": advisory_concepts,
        "selected_agent": None,
        "candidates": candidates,
        "missing_capabilities": missing,
    }


def _authorized_explicit_goal_agent_assignment(
    goal: dict[str, Any],
    *,
    act: MessageAct,
    message: ChatMessage,
    group_members: list[dict[str, Any]],
) -> bool:
    target = str((goal.get("facts") or {}).get("target_agent") or "").strip()
    if not target or not _member_can_authorize(message, group_members):
        return False
    if not _act_authorizes_execution(message, act):
        return False
    aliases = {
        str(value or "").strip().casefold()
        for member in group_members
        if is_agent_member(member)
        for value in (
            member.get("id"),
            member.get("name"),
            member.get("displayName"),
        )
        if str(value or "").strip()
    }
    return target.casefold() in aliases


def _minimal_covering_team(
    candidates: list[dict[str, Any]],
    *,
    all_requirements: set[str],
) -> list[dict[str, Any]]:
    """Return the smallest available Agent set that covers every requirement."""
    eligible = [
        item
        for item in candidates
        if item.get("available") and item.get("coverage_keys")
    ]
    for size in range(2, len(eligible) + 1):
        covering: list[tuple[float, tuple[str, ...], tuple[dict[str, Any], ...]]] = []
        for team in combinations(eligible, size):
            coverage = {
                key
                for item in team
                for key in item.get("coverage_keys") or []
            }
            if not coverage.issuperset(all_requirements):
                continue
            covering.append((
                -sum(float(item.get("score") or 0) for item in team),
                tuple(sorted(str(item.get("name") or "") for item in team)),
                team,
            ))
        if covering:
            _negative_score, _names, selected = min(
                covering,
                key=lambda item: (item[0], item[1]),
            )
            return [
                {
                    "id": item.get("agent_id"),
                    "name": item.get("name"),
                    "matched": list(item.get("matched") or []),
                }
                for item in selected
            ]
    return []


def _agent_match_diagnosis(
    goal: dict[str, Any],
    match: dict[str, Any],
) -> dict[str, Any]:
    status = str(match.get("status") or "requirements_unresolved")
    labels = [
        _capability_label(item)
        for item in (
            match.get("required_capability_concepts")
            or match.get("required_capabilities")
            or []
        )
    ]
    summary_by_status = {
        "requirements_unresolved": (
            "现有信息还不足以确定准确的 Agent 能力要求。"
        ),
        "multi_agent_required": (
            "群内没有单个 Agent 能完整覆盖目标，但多个 Agent 联合可以完成。"
        ),
        "capability_unavailable": (
            "能力要求已经明确，但群内可用 Agent 无法完整覆盖。"
        ),
        "no_executable_agent": "当前群内没有可用的执行 Agent。",
    }
    actions_by_status = {
        "requirements_unresolved": [{
            "action": "clarify_capabilities",
            "description": "补充期望产物、范围或专业要求",
        }],
        "multi_agent_required": [{
            "action": "create_multi_agent_plan",
            "description": "将目标升级为多 Agent 协作任务并进行拆解",
        }],
        "capability_unavailable": [{
            "action": "add_capable_agent",
            "description": "增加能够覆盖缺失能力的 Agent",
        }],
        "no_executable_agent": [{
            "action": "add_executable_agent",
            "description": "向群内添加并启用可执行 Agent",
        }],
    }
    return {
        "stage": "capability_resolution",
        "code": status,
        "summary": summary_by_status.get(status, "Agent 能力匹配未完成。"),
        "missing_inputs": [],
        "required_capabilities": list(match.get("required_capabilities") or []),
        "required_capability_concepts": list(
            match.get("required_capability_concepts") or []
        ),
        "missing_capabilities": list(match.get("missing_capabilities") or []),
        "agent_matches": copy.deepcopy(match.get("candidates") or []),
        "recommended_actions": actions_by_status.get(status, []),
        "retryable": status != "capability_unavailable",
        "public_detail": {
            "goal": _short_goal(goal),
            "required_capability_labels": labels,
            "recommended_team": copy.deepcopy(
                match.get("recommended_team") or []
            ),
        },
    }


def _diagnosis_initial_response(
    goal: dict[str, Any],
    diagnosis: dict[str, Any],
) -> str:
    code = str(diagnosis.get("code") or "")
    if code == "missing_context":
        return (
            f"我可以处理“{_short_goal(goal)}”，但当前没有加载到可供总结的"
            "历史群聊内容。请提供聊天记录或指定需要总结的时间范围。"
        )
    if code == "missing_required_input":
        missing = [
            str(item.get("description") or item.get("type") or "").strip()
            for item in diagnosis.get("missing_inputs") or []
            if isinstance(item, dict)
        ]
        detail = "、".join(_unique(missing)) or "需要补充必要输入"
        if str(goal.get("semantic_kind") or "") == "informational_query":
            return (
                f"我理解你想查询“{_short_goal(goal)}”，但还需要更具体的"
                f"检索线索：{detail}。补充后我可以继续安排查询和事实核验。"
            )
        return (
            f"已更新“{_short_goal(goal)}”的要求，但在继续执行前还需要："
            f"{detail}。旧版本不会继续派发。"
        )
    if code == "requirements_unresolved":
        return (
            f"我理解你想处理“{_short_goal(goal)}”，但现有信息还不足以"
            "确定应由哪类 Agent 执行。请补充期望产物、范围或专业要求。"
        )
    if code == "multi_agent_required":
        candidates = [
            item.get("name") or item.get("id")
            for item in (
                (diagnosis.get("public_detail") or {}).get("recommended_team")
                or []
            )
            if isinstance(item, dict)
        ]
        suffix = (
            f"可考虑由{'、'.join(_unique(candidates)[:4])}协作完成。"
            if candidates
            else "建议升级为多 Agent 协作任务。"
        )
        return (
            f"“{_short_goal(goal)}”需要多类能力，群内没有单个 Agent 能完整"
            f"覆盖；{suffix}"
        )
    if code == "no_executable_agent":
        return f"当前群内没有可执行 Agent，暂时不能处理“{_short_goal(goal)}”。"
    missing = [
        _capability_label(item)
        for item in diagnosis.get("missing_capabilities") or []
    ]
    detail = f"缺少：{'、'.join(_unique(missing))}。" if missing else ""
    return (
        f"我理解你想处理“{_short_goal(goal)}”，能力要求已经明确，"
        f"但群内可用 Agent 无法完整覆盖。{detail}"
    )


def _multi_agent_planning_request(
    goal: dict[str, Any],
    *,
    match: dict[str, Any],
    mutation: dict[str, Any],
) -> dict[str, Any]:
    revision = int(goal.get("revision") or 0)
    return {
        "id": _new_id("planning-request"),
        "request_type": (
            "revise_multi_agent_plan"
            if revision > 1
            else "create_multi_agent_plan"
        ),
        "goal_id": goal["id"],
        "based_on_revision": revision,
        "idempotency_key": f"{goal['id']}:{revision}:multi_agent_plan",
        "objective": goal.get("goal"),
        "facts": copy.deepcopy(goal.get("facts") or {}),
        "required_capabilities": list(
            match.get("required_capabilities") or []
        ),
        "required_capability_concepts": list(
            match.get("required_capability_concepts") or []
        ),
        "recommended_team": copy.deepcopy(
            match.get("recommended_team") or []
        ),
        "evidence_message_ids": list(
            goal.get("evidence_message_ids") or []
        ),
        "requester": goal.get("requester"),
        "reply_to_message_id": goal.get("reply_to_message_id"),
        "mutation": copy.deepcopy(mutation),
        "status": "requested",
        "created_at": _now_iso(),
    }


def _latest_goal_planning_request(
    goal: dict[str, Any],
    action_plans: list[dict[str, Any]],
) -> dict[str, Any] | None:
    goal_id = str(goal.get("id") or "")
    if not goal_id:
        return None
    for plan in reversed(action_plans):
        if not isinstance(plan, dict):
            continue
        for request in reversed(
            plan.get("effective_planning_requests")
            or plan.get("planning_requests")
            or []
        ):
            if (
                isinstance(request, dict)
                and str(request.get("goal_id") or "") == goal_id
                and str(request.get("status") or "requested")
                not in {"cancelled", "failed", "superseded"}
            ):
                return request
    return None


def _repair_cross_kind_information_question(
    act: MessageAct,
    *,
    message: ChatMessage,
    act_index: int,
    goal_tracks: list[dict[str, Any]],
) -> None:
    """Prevent an embedded lookup question from renaming a stronger work goal."""
    if (
        act.act_type != "question"
        or act.semantic_kind != "informational_query"
        or act.link_type != "goal"
        or not act.link_id
        or _goal_inquiry_query_types(message.text)
    ):
        return
    linked = next(
        (
            goal for goal in goal_tracks
            if str(goal.get("id") or "") == str(act.link_id)
        ),
        None,
    )
    if linked is None or linked.get("semantic_kind") == "informational_query":
        return
    act.link_type = "new_goal"
    act.link_id = None
    act.operation = "open"
    act.goal_key = f"informational_query_{message.id}_{act_index + 1}"


def _repair_serial_adjacent_answer_link(
    act: MessageAct,
    *,
    message: ChatMessage,
    goal_tracks: list[dict[str, Any]],
    message_history: list[dict[str, Any]],
) -> None:
    """Relink a short serial answer to the immediately preceding open query."""
    if act.act_type not in {"answer", "correct", "inform"}:
        return
    if not _looks_like_adjacent_answer(message.text):
        return
    prior_messages = [
        item for item in message_history
        if isinstance(item, dict) and str(item.get("id") or "") != message.id
    ]
    if not prior_messages:
        return
    previous_id = str(prior_messages[-1].get("id") or "")
    matches = [
        goal for goal in goal_tracks
        if goal.get("semantic_kind") in {
            "informational_query",
            "business_lookup",
            "realtime_query",
            "diagnostic_request",
            "coordination",
        }
        and goal.get("status") in ACTIVE_GOAL_STATUSES
        and previous_id in set(goal.get("evidence_message_ids") or [])
    ]
    # A preceding message may both refine an older Goal and open a new query.
    # Evidence membership alone is then ambiguous, while the Goal anchored on
    # that exact message is the canonical owner of the adjacent answer.
    anchored_matches = [
        goal
        for goal in matches
        if str(goal.get("anchor_message_id") or "") == previous_id
    ]
    if len(anchored_matches) == 1:
        target = anchored_matches[0]
    elif len(matches) == 1:
        target = matches[0]
    else:
        return
    act.semantic_kind = str(target.get("semantic_kind") or "informational_query")
    act.operation = "resolve"
    act.link_type = "goal"
    act.link_id = str(target["id"])
    act.goal_key = str(target.get("semantic_key") or "") or None
    act.goal = str(target.get("goal") or "") or None
    act.requested_effect = "read_only"
    act.durability = "session"
    act.evidence_message_ids = _unique([
        *act.evidence_message_ids,
        previous_id,
        message.id,
    ])


def _repair_orphan_adjacent_fact_correction(
    act: MessageAct,
    *,
    message: ChatMessage,
    goal_tracks: list[dict[str, Any]],
    message_history: list[dict[str, Any]],
) -> None:
    """Keep an adjacent factual correction from becoming a phantom goal.

    A conversational question can legitimately be classified as an
    acknowledgement and therefore create no GoalTrack.  If the next message
    is a short factual answer/correction, there is nothing to resolve, but it
    is still context for later composite task evidence.  Observe that fact
    without opening a standalone executable goal.
    """
    if (
        not (
            act.link_type == "new_goal"
            or (act.link_type == "goal" and not str(act.link_id or "").strip())
        )
        or act.act_type not in {"answer", "correct", "inform"}
        or act.semantic_kind not in {
            "coordination",
            "informational_query",
            "realtime_query",
            "business_lookup",
            "diagnostic_request",
        }
        or not _looks_like_adjacent_answer(message.text)
    ):
        return
    prior_messages = [
        item for item in message_history
        if isinstance(item, dict) and str(item.get("id") or "") != message.id
    ]
    if not prior_messages:
        return
    previous = prior_messages[-1]
    previous_id = str(previous.get("id") or "")
    previous_text = str(previous.get("text") or "").strip()
    if not previous_id or not re.search(
        r"[？?]|是不是|是否|吗(?:[，。！？!?]|$)|多少|几(?:个|次|号|天|万)",
        previous_text,
        re.I,
    ):
        return
    if any(
        previous_id in set(goal.get("evidence_message_ids") or [])
        and goal.get("status") in ACTIVE_GOAL_STATUSES
        for goal in goal_tracks
    ):
        return
    act.semantic_kind = "none"
    act.operation = "none"
    act.link_type = "none"
    act.link_id = None
    act.goal_key = None
    act.goal = None
    act.requested_effect = "none"
    act.durability = "immediate"
    act.required_capabilities = []
    act.evidence_message_ids = _unique([
        *act.evidence_message_ids,
        previous_id,
        message.id,
    ])


def _repair_access_phase_transition_acts(
    acts: list[MessageAct],
    *,
    message: ChatMessage,
) -> list[MessageAct]:
    """Turn resolved authentication + new authorization gap into one goal.

    Models often copy the prior 401/password diagnostic goal onto a later
    message such as "the new password works, but there is no admin role for
    UAT".  That message starts a different coordination blocker and must not
    reopen the resolved authentication diagnosis or mutate an unrelated KMS
    goal copied from the same batch context.
    """
    text = str(message.text or "").strip()
    if not (
        re.search(r"(?:新(?:的)?密码|密码).{0,12}(?:能|可以|已能)登录", text, re.I)
        and re.search(r"(?:但|但是|不过).{0,20}(?:管理员)?权限", text, re.I)
        and re.search(r"(?:UAT|测试用户|测试账号|没人处理|无人处理)", text, re.I)
        and any(act.link_type == "goal" for act in acts)
    ):
        return acts
    relevant_indexes = [
        index
        for index, act in enumerate(acts)
        if act.semantic_kind in {
            "diagnostic_request",
            "durable_work",
            "task_update",
            "coordination",
        }
    ]
    if not relevant_indexes:
        return acts
    primary_index = max(
        relevant_indexes,
        key=lambda index: float(acts[index].confidence or 0),
    )
    primary = acts[primary_index]
    facts: list[MessageFact] = []
    seen_facts: set[tuple[str, str]] = set()
    for index in relevant_indexes:
        for fact in acts[index].fact_updates:
            key = (str(fact.key or ""), str(fact.value or ""))
            if key not in seen_facts:
                seen_facts.add(key)
                facts.append(fact)
    for fact in (
        MessageFact(key="access_status", value="新密码可登录，但缺少管理员权限"),
        MessageFact(key="ownership_gap", value="UAT 测试用户权限处理无人负责"),
    ):
        key = (fact.key, fact.value)
        if key not in seen_facts:
            seen_facts.add(key)
            facts.append(fact)
    primary.act_type = "inform"
    primary.semantic_kind = "coordination"
    primary.operation = "open"
    primary.link_type = "new_goal"
    primary.link_id = None
    primary.goal_key = f"uat_admin_permission_{message.id}"
    primary.goal = "补齐 UAT 沙箱管理员权限并明确权限处理负责人"
    primary.fact_updates = facts
    primary.requested_effect = "privileged"
    primary.durability = "durable"
    primary.required_capabilities = []
    primary.evidence_message_ids = _unique([
        *primary.evidence_message_ids,
        message.id,
    ])
    return [
        act
        for index, act in enumerate(acts)
        if index not in relevant_indexes or index == primary_index
    ]


def _augment_operational_ownership_resolution_acts(
    acts: list[MessageAct],
    *,
    message: ChatMessage,
    goal_tracks: list[dict[str, Any]],
) -> list[MessageAct]:
    """Close an earlier human-owner question when a later status assigns all work.

    Operational ownership answers often arrive as ordinary status text (for
    example, "小程先降配置，我让小郭盯补单") alongside a durable task update.
    Adding a separate resolution facet preserves that task update while also
    preventing the old "谁来做" diagnostic from continuing to remind the group.
    """
    text = str(message.text or "").strip()
    if (
        not text
        or re.search(r"[？?]|谁(?:来|接|负责)|没人|无人|没权限|没有权限", text)
        or not re.search(
            r"(?:我(?:来|可以|负责|接|盯)|我让.{1,12}(?:盯|负责|处理)|"
            r"由.{1,12}(?:负责|处理|盯)|"
            r"[\u4e00-\u9fff]{1,10}(?:先|来)(?:降|回滚|盯|处理|补单|配置))",
            text,
            re.I,
        )
    ):
        return acts
    if any(
        act.operation == "resolve" and act.link_type == "goal"
        for act in acts
    ):
        return acts
    operation_terms = {
        term
        for term in (
            "回滚", "补单", "观察", "配置", "发布", "客户", "名单",
            "CIDR", "白名单", "权限", "测试用户", "审批", "切换",
        )
        if term.casefold() in text.casefold()
    }
    if not operation_terms:
        return acts
    matches: list[dict[str, Any]] = []
    for goal in goal_tracks:
        if (
            goal.get("status") not in ACTIVE_GOAL_STATUSES
            or goal.get("semantic_kind") not in {"diagnostic_request", "coordination"}
        ):
            continue
        goal_text = str(goal.get("goal") or "")
        if not re.search(r"谁.{0,12}(?:接|负责|盯|认领)|负责人|认领", goal_text):
            continue
        if any(term.casefold() in goal_text.casefold() for term in operation_terms):
            matches.append(goal)
    if len(matches) != 1:
        return acts
    target = matches[0]
    resolution = MessageAct(
        act_type="answer",
        semantic_kind=str(target.get("semantic_kind") or "coordination"),
        operation="resolve",
        link_type="goal",
        link_id=str(target["id"]),
        goal_key=str(target.get("semantic_key") or "") or None,
        goal=str(target.get("goal") or "") or None,
        fact_updates=[MessageFact(
            key="ownership_resolution",
            value=text,
        )],
        requested_effect="none",
        durability=str(target.get("durability") or "session"),
        required_capabilities=[],
        evidence_message_ids=_unique([
            *target.get("evidence_message_ids", []),
            message.id,
        ]),
        confidence=0.99,
    )
    return [*acts, resolution]


_STALE_LINK_STOP_TOKENS = {
    "客户", "当前", "这个", "那个", "任务", "问题", "需要", "处理", "信息",
    "相关", "已经", "还有", "我们", "你们", "一下", "现在", "北辰", "上线",
}


def _repair_stale_explicit_goal_link(
    act: MessageAct,
    *,
    message: ChatMessage,
    act_index: int,
    goal_tracks: list[dict[str, Any]],
    message_history: list[dict[str, Any]],
    group_members: list[dict[str, Any]],
    task_event: TaskEvent | None = None,
) -> None:
    """Detach a provider-copied goal ID when the new message changed domain.

    Batch prompts expose active goal IDs to support genuine refinements.  Some
    providers then keep copying the most recent ID onto later, unrelated facts.
    Explicit reply/thread evidence, serial adjacency, or meaningful topic
    overlap is required before that link is trusted.
    """
    if act.link_type != "goal" or not act.link_id:
        return
    linked = next(
        (
            goal for goal in goal_tracks
            if str(goal.get("id") or "") == str(act.link_id)
        ),
        None,
    )
    if linked is None:
        return
    if _repair_terminal_goal_link(
        act,
        message=message,
        task_event=task_event,
        goal_tracks=goal_tracks,
    ):
        return
    evidence_ids = set(str(item) for item in linked.get("evidence_message_ids") or [])
    if message.reply_to_message_id and message.reply_to_message_id in evidence_ids:
        return
    current_text = " ".join([
        str(message.text or ""),
        *[str(item.value or "") for item in act.fact_updates],
    ])
    linked_text = " ".join([
        str(linked.get("goal") or ""),
        *[
            str(value or "")
            for value in (linked.get("facts") or {}).values()
        ],
    ])
    current_domains = classify_specific_domains(current_text)
    linked_domains = classify_specific_domains(linked_text)
    current_families = specific_domain_families(current_domains)
    linked_families = specific_domain_families(linked_domains)
    crosses_specific_family = bool(
        current_domains
        and linked_domains
        and current_domains.isdisjoint(linked_domains)
        and (
            not current_families
            or not linked_families
            or current_families.isdisjoint(linked_families)
        )
    )
    if crosses_specific_family:
        alternatives: list[tuple[int, int, dict[str, Any]]] = []
        current_tokens = _tokens(current_text) - _STALE_LINK_STOP_TOKENS
        for index, candidate in enumerate(goal_tracks):
            if candidate is linked or candidate.get("status") not in ACTIVE_GOAL_STATUSES:
                continue
            candidate_text = " ".join([
                str(candidate.get("goal") or ""),
                *[str(value or "") for value in (candidate.get("facts") or {}).values()],
            ])
            candidate_domains = classify_specific_domains(candidate_text)
            overlap = current_domains.intersection(candidate_domains)
            if not overlap:
                continue
            token_overlap = len(
                current_tokens.intersection(
                    _tokens(candidate_text) - _STALE_LINK_STOP_TOKENS
                )
            )
            alternatives.append((len(overlap) * 20 + token_overlap, index, candidate))
        if alternatives:
            _score, _index, target = max(alternatives, key=lambda item: (item[0], item[1]))
            act.link_type = "goal"
            act.link_id = str(target.get("id") or "") or None
            act.goal_key = str(target.get("semantic_key") or "") or None
            act.goal = str(target.get("goal") or "") or act.goal
            if act.operation in {"open", "reference"}:
                act.operation = "refine"
            return
        inferred = _infer_exact_capabilities_for_message(current_text, group_members)
        act.link_type = "new_goal"
        act.link_id = None
        act.operation = "open"
        act.goal_key = (
            f"{_slug(inferred[0])}_{message.id}_{act_index + 1}"
            if inferred
            else f"{act.semantic_kind}_{message.id}_{act_index + 1}"
        )
        act.goal = str(message.text or "").strip() or act.goal
        if inferred:
            act.required_capabilities = inferred
        return
    prior_messages = [
        item for item in message_history
        if isinstance(item, dict) and str(item.get("id") or "") != message.id
    ]
    previous_id = str(prior_messages[-1].get("id") or "") if prior_messages else ""
    if previous_id and previous_id in evidence_ids:
        return

    current_tokens = _tokens(current_text) - _STALE_LINK_STOP_TOKENS
    linked_tokens = _tokens(linked_text) - _STALE_LINK_STOP_TOKENS
    if len(current_tokens.intersection(linked_tokens)) >= 2:
        return

    inferred = _infer_exact_capabilities_for_message(current_text, group_members)
    linked_caps = {
        str(item).casefold()
        for item in linked.get("required_capabilities") or []
    }
    act_caps = {str(item).casefold() for item in act.required_capabilities}
    inferred_caps = {item.casefold() for item in inferred}
    # If capability evidence agrees with the linked goal, retain a terse but
    # legitimate refinement.  Otherwise the copied runtime ID is unsafe.
    if inferred_caps and inferred_caps.intersection(linked_caps | act_caps):
        return

    act.link_type = "new_goal"
    act.link_id = None
    act.operation = "open"
    act.goal_key = (
        f"{_slug(inferred[0])}_{message.id}_{act_index + 1}"
        if inferred
        else f"{act.semantic_kind}_{message.id}_{act_index + 1}"
    )
    act.goal = str(message.text or "").strip() or act.goal
    if inferred:
        act.required_capabilities = inferred


def _infer_exact_capabilities_for_message(
    text: str,
    group_members: list[dict[str, Any]],
) -> list[str]:
    domain_patterns = (
        (r"(合同|协议|条款|contract|agreement)", r"contract|agreement|合同|协议|条款"),
        (r"(SSO|IdP|metadata|元数据|证书|回调|单点登录|集成)", r"integration|sso|identity|idp|集成|身份"),
        (r"(KMS|日志|白名单|CIDR|权限|安全|加密)", r"security|compliance|kms|permission|安全|合规|权限"),
        (r"(UAT|验收|测试用户|测试账号)", r"acceptance|uat|test|qa|验收|测试"),
        (r"(数据|字段|映射|迁移|null|部门编码|dry.run)", r"data|mapping|migration|数据|映射|迁移"),
        (r"(上线包|切换包|汇总|整合|协调|回滚)", r"coordination|go.?live|cutover|integration|协调|上线"),
    )
    descriptor_patterns = [
        descriptor_pattern
        for message_pattern, descriptor_pattern in domain_patterns
        if re.search(message_pattern, text, re.I)
    ]
    if not descriptor_patterns:
        return []
    matches: list[str] = []
    for member in group_members:
        if not isinstance(member, dict):
            continue
        metadata = member.get("metadata") if isinstance(member.get("metadata"), dict) else {}
        raw = metadata.get("capabilities")
        if not isinstance(raw, list):
            raw = member.get("capabilities") if isinstance(member.get("capabilities"), list) else []
        for capability in raw:
            if not isinstance(capability, dict):
                continue
            capability_id = str(capability.get("id") or "").strip()
            descriptor = " ".join([
                capability_id,
                str(capability.get("name") or ""),
                str(capability.get("description") or ""),
                " ".join(str(item) for item in capability.get("tags") or []),
            ])
            if capability_id and any(
                re.search(pattern, descriptor, re.I)
                for pattern in descriptor_patterns
            ):
                matches.append(capability_id)
    return _unique(matches)


def _looks_like_adjacent_answer(text: str) -> bool:
    value = str(text or "").strip()
    if not value or len(value) > 180 or re.search(r"[？?]", value):
        return False
    if re.match(r"^(?:纠正|更正)(?:一下|[:：,，])", value):
        return True
    return bool(
        re.match(
            r"^(?:不是|是的?|对(?:的|，|,|。|$)|不对|没有|有(?:的|，|,|。|$)|"
            r"已经|还没|未|准确地说|更正(?:一下)?|应该是|上条.{0,12}(?:纠正|更正)|"
            r"(?:客户|对方|负责人).{0,8}(?:刚|已经|已)?(?:回(?:复)?|确认)[：:，,])",
            value,
            re.I,
        )
        or re.match(
            r"^(?:在|位于).{1,100}(?:里|中|上|下|目录|文档|页面|系统)(?:[，,。]|$)",
            value,
            re.I,
        )
        or re.match(r"^(?:https?://)?[a-z0-9][a-z0-9.-]+\.(?:com|cn|net|org|intra)(?:/|$)", value, re.I)
    )


def _active_goal_execution_command(
    goal: dict[str, Any],
    action_plans: list[dict[str, Any]],
) -> dict[str, Any] | None:
    binding = (
        goal.get("execution_binding")
        if isinstance(goal.get("execution_binding"), dict)
        else {}
    )
    command_id = str(
        binding.get("command_id")
        or goal.get("last_execution_command_id")
        or ""
    )
    if not command_id:
        return None
    for plan in reversed(action_plans):
        if not isinstance(plan, dict):
            continue
        for key in ("execution_commands", "effective_execution_commands"):
            for command in reversed(plan.get(key) or []):
                if (
                    isinstance(command, dict)
                    and str(command.get("id") or "") == command_id
                ):
                    if str(command.get("status") or "") in {
                        "completed",
                        "cancelled",
                        "failed",
                        "superseded",
                    }:
                        return None
                    return command
    return None


def _supersede_command_record(
    command: dict[str, Any] | None,
    *,
    superseded_by: str,
    reason: str,
) -> None:
    if not isinstance(command, dict):
        return
    command["status"] = "superseded"
    command["superseded_by"] = superseded_by
    command["superseded_reason"] = reason
    command["updated_at"] = _now_iso()


def _supersede_command_records(
    action_plans: list[dict[str, Any]],
    command_id: str,
    *,
    superseded_by: str,
    reason: str,
) -> None:
    for plan in action_plans:
        if not isinstance(plan, dict):
            continue
        for key in ("execution_commands", "effective_execution_commands"):
            for command in plan.get(key) or []:
                if (
                    isinstance(command, dict)
                    and str(command.get("id") or "") == command_id
                ):
                    _supersede_command_record(
                        command,
                        superseded_by=superseded_by,
                        reason=reason,
                    )


def _bind_execution_command(
    goal: dict[str, Any],
    command: dict[str, Any],
    *,
    executor: dict[str, str] | None,
    preserve_generation: bool,
    status: str,
) -> None:
    current_binding = (
        goal.get("execution_binding")
        if isinstance(goal.get("execution_binding"), dict)
        else {}
    )
    current_generation = int(goal.get("execution_generation") or 0)
    generation = int(
        command.get("execution_generation")
        or (
            max(1, current_generation)
            if preserve_generation
            else current_generation + 1
        )
    )
    root_command_id = str(
        current_binding.get("root_command_id")
        or (
            current_binding.get("command_id")
            if preserve_generation
            else command.get("id")
        )
        or command.get("id")
    )
    superseded_ids = _unique([
        *(current_binding.get("superseded_command_ids") or []),
        *(command.get("supersedes_command_ids") or []),
    ])
    goal["execution_generation"] = generation
    goal["last_execution_command_id"] = command["id"]
    goal["execution_binding"] = {
        "generation": generation,
        "goal_revision": int(goal.get("revision") or 0),
        "command_id": command["id"],
        "root_command_id": root_command_id,
        "execution_id": (
            command.get("payload", {}).get("target_execution_id")
            or current_binding.get("execution_id")
        ),
        "executor": copy.deepcopy(executor),
        "status": status,
        "superseded_command_ids": superseded_ids,
        "updated_at": _now_iso(),
    }


def _suspend_for_blocking_refinement(
    goal: dict[str, Any],
    prior_command: dict[str, Any] | None,
    mutation: dict[str, Any],
    *,
    action_plans: list[dict[str, Any]],
    reason: str,
) -> list[dict[str, Any]]:
    if (
        mutation.get("materiality") != "material"
        or mutation.get("previous_status") not in {"queued", "executing"}
        or not isinstance(prior_command, dict)
    ):
        return []
    prior_command_id = str(prior_command.get("id") or "")
    if not prior_command_id:
        return []
    prior_executor = (
        prior_command.get("executor")
        if isinstance(prior_command.get("executor"), dict)
        else None
    )
    command = _execution_command(
        goal,
        command_type="suspend_execution",
        executor=copy.deepcopy(prior_executor),
        payload={
            "target_command_id": prior_command_id,
            "target_execution_id": prior_command.get("execution_id"),
            "supersedes_command_id": prior_command_id,
            "reason": reason,
            "changes": copy.deepcopy(mutation),
        },
    )
    command["supersedes_command_ids"] = [prior_command_id]
    _supersede_command_records(
        action_plans,
        prior_command_id,
        superseded_by=command["id"],
        reason=reason,
    )
    _bind_execution_command(
        goal,
        command,
        executor=copy.deepcopy(prior_executor),
        preserve_generation=True,
        status="suspended",
    )
    return [command]


def _task_refs_for_act(
    task_event_index: int | None,
    act: MessageAct,
    merge_actions: list[dict[str, Any]],
    task_events: list[TaskEvent],
) -> list[dict[str, str]]:
    if act.semantic_kind not in TASK_BOUND_SEMANTIC_KINDS:
        return []
    if (
        task_event_index is None
        or task_event_index >= len(merge_actions)
        or task_event_index >= len(task_events)
    ):
        return []
    action = merge_actions[task_event_index]
    refs: list[dict[str, str]] = []
    if action.get("task_id"):
        refs.append({"type": "task", "id": str(action["task_id"])})
    if action.get("candidate_id"):
        refs.append({"type": "candidate", "id": str(action["candidate_id"])})
    return refs


def _execution_command(
    goal: dict[str, Any],
    *,
    command_type: str,
    executor: dict[str, str] | None,
    payload: dict[str, Any],
) -> dict[str, Any]:
    revision = int(goal.get("revision") or 0)
    current_generation = int(goal.get("execution_generation") or 0)
    execution_generation = (
        current_generation + 1
        if command_type in {"invoke_agent", "schedule"}
        else max(1, current_generation)
    )
    return {
        "id": _new_id("command"),
        "command_type": command_type,
        "goal_id": goal["id"],
        "based_on_revision": revision,
        "execution_generation": execution_generation,
        "idempotency_key": f"{goal['id']}:{revision}:{command_type}",
        "effect_level": goal.get("requested_effect") or "none",
        "executor": copy.deepcopy(executor),
        "executor_selector": {
            "required_capabilities": list(goal.get("required_capabilities") or []),
        },
        "payload": payload,
        "status": "requested",
        "created_at": _now_iso(),
    }


def _interaction_command(
    goal: dict[str, Any],
    message: ChatMessage,
    *,
    interaction_type: str,
    content: str,
) -> dict[str, Any]:
    return {
        "id": _new_id("interaction"),
        "interaction_type": interaction_type,
        "goal_id": goal["id"],
        "based_on_revision": int(goal.get("revision") or 0),
        "target_scope": "group",
        "reply_to_message_id": (
            message.reply_to_message_id
            or message.id
            or goal.get("reply_to_message_id")
        ),
        "content": content,
        "status": "requested",
        "created_at": _now_iso(),
    }


def _revision_aware_interactions(
    *,
    goal: dict[str, Any],
    message: ChatMessage,
    interactions: list[dict[str, Any]],
    action_plans: list[dict[str, Any]],
    mutation: dict[str, Any],
) -> list[dict[str, Any]]:
    if not interactions:
        return []
    previous = next(
        (
            interaction
            for plan in reversed(action_plans)
            if isinstance(plan, dict)
            for interaction in reversed(
                plan.get("effective_interaction_commands")
                or plan.get("interaction_commands")
                or []
            )
            if isinstance(interaction, dict)
            and str(interaction.get("goal_id") or "")
            == str(goal.get("id") or "")
            and str(interaction.get("status") or "requested")
            != "suppressed"
        ),
        None,
    )
    if previous is None:
        return interactions

    previous_content = _normalized_interaction_content(
        previous.get("content")
    )
    changed_text = str(mutation.get("changed_text") or "").strip()
    result: list[dict[str, Any]] = []
    for interaction in interactions:
        current_content = _normalized_interaction_content(
            interaction.get("content")
        )
        if not current_content or current_content != previous_content:
            result.append(interaction)
            continue
        if not changed_text:
            continue
        revised = copy.deepcopy(interaction)
        revised["content"] = (
            f"已记录这条新增信息：“{_short_text(changed_text, 72)}”。"
            f"{str(interaction.get('content') or '').strip()}"
        )
        revised["reply_to_message_id"] = (
            message.reply_to_message_id or message.id
        )
        revised["revised_from_duplicate_interaction_id"] = previous.get("id")
        result.append(revised)
    return result


def _normalized_interaction_content(value: Any) -> str:
    return re.sub(r"\s+", "", str(value or "")).casefold()


def _short_text(value: Any, limit: int) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    if len(text) <= limit:
        return text
    return f"{text[: max(1, limit - 1)]}…"


def _agent_capabilities(agent: dict[str, Any]) -> tuple[set[str], str]:
    metadata = agent.get("metadata") if isinstance(agent.get("metadata"), dict) else {}
    raw = metadata.get("capabilities")
    if not isinstance(raw, list):
        raw = agent.get("capabilities") if isinstance(agent.get("capabilities"), list) else []
    values: set[str] = set()
    descriptors = [
        str(agent.get("role") or ""),
        " ".join(str(item) for item in agent.get("roles") or []),
    ]
    for item in raw:
        if isinstance(item, dict):
            for key in ("id", "name"):
                value = str(item.get(key) or "").strip()
                if value:
                    values.add(value.casefold())
            descriptors.extend([
                str(item.get("id") or ""),
                str(item.get("name") or ""),
                str(item.get("description") or ""),
                " ".join(str(tag) for tag in item.get("tags") or []),
            ])
        else:
            value = str(item or "").strip()
            if value:
                values.add(value.casefold())
                descriptors.append(value)
    return values, " ".join(item for item in descriptors if item)


def _member_can_authorize(
    message: ChatMessage,
    group_members: list[dict[str, Any]],
) -> bool:
    authority_roles = {
        "decision_maker",
        "incident_commander",
        "project_manager",
        "product_owner",
        "domain_owner",
        "technical_lead",
        "负责人",
        "项目经理",
        "产品负责人",
        "决策人",
    }
    for member in group_members:
        if not isinstance(member, dict):
            continue
        member_id = str(member.get("id") or "").strip()
        member_name = str(
            member.get("name")
            or member.get("displayName")
            or member.get("display_name")
            or ""
        ).strip()
        matches_id = bool(
            message.author_id
            and member_id
            and str(message.author_id).strip() == member_id
        )
        matches_name = bool(
            message.author
            and member_name
            and message.author.strip() == member_name
        )
        if not matches_id and not matches_name:
            continue
        metadata = (
            member.get("metadata")
            if isinstance(member.get("metadata"), dict)
            else {}
        )
        roles = {
            str(value).strip().casefold()
            for value in [
                member.get("role"),
                *(member.get("roles") or []),
                metadata.get("role"),
            ]
            if str(value or "").strip()
        }
        return bool(
            member.get("decision_authority") is True
            or member.get("decisionAuthority") is True
            or metadata.get("decision_authority") is True
            or metadata.get("decisionAuthority") is True
            or roles.intersection(authority_roles)
        )
    return False


def _deterministic_answer(
    text: str,
    *,
    reference_timestamp: str | None = None,
) -> str | None:
    normalized = str(text or "").strip()
    timezone_name = os.getenv("GM_AGENT_TIMEZONE", "Asia/Shanghai")
    try:
        now = (
            datetime.fromisoformat(
                str(reference_timestamp).replace("Z", "+00:00")
            ).astimezone(ZoneInfo(timezone_name))
            if reference_timestamp
            else datetime.now(ZoneInfo(timezone_name))
        )
    except Exception:
        now = datetime.now(UTC)
    if re.search(
        r"(今天|现在).{0,4}(星期几|周几)|今天是星期几|"
        r"今天(?:是)?(?:星期|周)[一二三四五六日天](?:吧|吗|？|\?)?",
        normalized,
    ):
        weekdays = ["星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"]
        return f"今天是{weekdays[now.weekday()]}。"
    if re.search(r"(今天|现在).{0,5}(几号|日期)|今天是什么日期", normalized):
        return f"今天是 {now:%Y-%m-%d}。"
    if re.search(r"(现在|当前).{0,4}(几点|时间)", normalized):
        return f"现在是 {now:%H:%M}（{timezone_name}）。"
    return None


def _effective_commands(
    commands: list[dict[str, Any]],
    final_goals: dict[str, dict[str, Any]],
    *,
    latest_inquiry_interactions: dict[str, str] | None = None,
    latest_ownership_interactions: dict[str, str] | None = None,
    unsafe_rebase_revisions: dict[str, set[int]] | None = None,
    cohort_execution_commands: dict[str, dict[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    effective: list[dict[str, Any]] = []
    suppressed: list[dict[str, Any]] = []
    for command in commands:
        if str(command.get("status") or "") in {
            "cancelled",
            "failed",
            "superseded",
            "suppressed",
        }:
            suppressed.append({
                "id": command.get("id"),
                "goal_id": command.get("goal_id"),
                "based_on_revision": command.get("based_on_revision"),
                "reason": "command_not_executable",
            })
            continue
        goal_id = str(command.get("goal_id") or "")
        final = final_goals.get(goal_id)
        current_revision = int(final.get("revision") or 0) if final else -1
        based_on_revision = int(command.get("based_on_revision") or 0)
        binding = (
            final.get("execution_binding")
            if isinstance(final, dict)
            and isinstance(final.get("execution_binding"), dict)
            else {}
        )
        command_type = str(command.get("command_type") or "")
        bound_command_is_still_current = bool(
            command_type in {"invoke_agent", "schedule", "revise_execution"}
            and str(command.get("id") or "")
            == str(binding.get("command_id") or "")
            and str(binding.get("status") or "") in {
                "requested",
                "revision_requested",
            }
            and str((final or {}).get("status") or "")
            not in {"cancelled", "suspended", "completed", "failed"}
        )
        unsafe_rebase = any(
            based_on_revision < revision <= current_revision
            for revision in (unsafe_rebase_revisions or {}).get(goal_id, set())
        )
        rebasable_execution_interaction = bool(
            command.get("interaction_type") in {
                "accepted",
                "execution_superseded",
            }
            and str(binding.get("status") or "") in {
                "requested",
                "revision_requested",
            }
            and str((final or {}).get("status") or "")
            not in {"cancelled", "suspended", "completed", "failed"}
        )
        if (
            final is not None
            and based_on_revision != current_revision
            and (bound_command_is_still_current or rebasable_execution_interaction)
            and not unsafe_rebase
        ):
            # Later messages in the same micro-batch may add read-only context
            # without producing a replacement command. The original command
            # remains authoritative, so stage it against the final revision.
            rebased = _materialize_cohort_execution_command(
                command,
                cohort_execution_commands=cohort_execution_commands,
            )
            rebased["based_on_revision"] = current_revision
            if bound_command_is_still_current:
                rebased["idempotency_key"] = (
                    f"{goal_id}:{current_revision}:{rebased.get('command_type')}"
                )
                payload = (
                    rebased.get("payload")
                    if isinstance(rebased.get("payload"), dict)
                    else {}
                )
                payload.update({
                    "goal": final.get("goal"),
                    "facts": copy.deepcopy(final.get("facts") or {}),
                    "fact_provenance": copy.deepcopy(
                        final.get("fact_provenance") or {}
                    ),
                    "query_profile": copy.deepcopy(final.get("query_profile")),
                    "required_capabilities": list(
                        final.get("required_capabilities") or []
                    ),
                    "reply_to_message_id": final.get("reply_to_message_id"),
                })
                rebased["payload"] = payload
            binding["goal_revision"] = current_revision
            if rebased.get("command_type") in {"invoke_agent", "schedule"}:
                binding["status"] = "requested"
            effective.append(rebased)
            continue
        latest_inquiry_id = (
            (latest_inquiry_interactions or {}).get(goal_id)
            if goal_id
            else None
        )
        latest_ownership_id = (
            (latest_ownership_interactions or {}).get(goal_id)
            if goal_id
            else None
        )
        if command.get("interaction_type") == "ownership_gap":
            if (
                latest_ownership_id
                and str(command.get("id") or "") != latest_ownership_id
            ):
                suppressed.append({
                    "id": command.get("id"),
                    "goal_id": goal_id,
                    "based_on_revision": based_on_revision,
                    "final_revision": current_revision,
                    "reason": "consolidated_by_later_ownership_gap",
                    "superseded_by": latest_ownership_id,
                })
                continue
            if _unresolved_ownership_gap_still_applies(command, final):
                effective.append(copy.deepcopy(command))
                continue
        if (
            latest_inquiry_id
            and str(command.get("id") or "") != latest_inquiry_id
            and final is not None
            and based_on_revision == current_revision
        ):
            suppressed.append({
                "id": command.get("id"),
                "goal_id": goal_id,
                "based_on_revision": based_on_revision,
                "final_revision": current_revision,
                "reason": "consolidated_by_later_goal_inquiry",
                "superseded_by": latest_inquiry_id,
            })
        elif final is not None and based_on_revision == current_revision:
            materialized = _materialize_cohort_execution_command(
                command,
                cohort_execution_commands=cohort_execution_commands,
            )
            if materialized.get("command_type") in {"invoke_agent", "schedule"}:
                binding["status"] = "requested"
            effective.append(materialized)
        else:
            suppressed.append({
                "id": command.get("id"),
                "goal_id": goal_id,
                "based_on_revision": based_on_revision,
                "final_revision": current_revision,
                "reason": "superseded_within_batch",
            })
    return effective, suppressed


def _materialize_cohort_execution_command(
    command: dict[str, Any],
    *,
    cohort_execution_commands: dict[str, dict[str, Any]] | None,
) -> dict[str, Any]:
    """Collapse an intra-batch revision into one externally executable command.

    No command is emitted until a micro-batch is finalized.  A revision that
    targets another command created in that same cohort therefore has no remote
    execution to amend.  Emitting only ``revise_execution`` would orphan the
    request; emit the final compacted root command instead.  Revisions targeting
    earlier batches remain revisions and preserve the normal durable protocol.
    """
    materialized = copy.deepcopy(command)
    if str(materialized.get("command_type") or "") != "revise_execution":
        return materialized
    payload = (
        materialized.get("payload")
        if isinstance(materialized.get("payload"), dict)
        else {}
    )
    target_id = str(
        payload.get("target_command_id")
        or payload.get("supersedes_command_id")
        or ""
    )
    cohort = cohort_execution_commands or {}
    if not target_id or target_id not in cohort:
        return materialized
    root = cohort[target_id]
    visited = {str(materialized.get("id") or "")}
    while str(root.get("command_type") or "") == "revise_execution":
        root_id = str(root.get("id") or "")
        if not root_id or root_id in visited:
            break
        visited.add(root_id)
        root_payload = root.get("payload") if isinstance(root.get("payload"), dict) else {}
        parent_id = str(
            root_payload.get("target_command_id")
            or root_payload.get("supersedes_command_id")
            or ""
        )
        if not parent_id or parent_id not in cohort:
            break
        root = cohort[parent_id]
    root_type = str(root.get("command_type") or "")
    if root_type not in {"invoke_agent", "schedule"}:
        return materialized
    materialized["command_type"] = root_type
    materialized["collapsed_from_command_type"] = "revise_execution"
    materialized["collapsed_cohort_command_ids"] = sorted(visited | {target_id})
    for key in (
        "target_command_id",
        "target_execution_id",
        "supersedes_command_id",
        "changes",
    ):
        payload.pop(key, None)
    materialized["payload"] = payload
    materialized.pop("supersedes_command_ids", None)
    materialized["idempotency_key"] = (
        f"{materialized.get('goal_id')}:{materialized.get('based_on_revision')}:"
        f"{root_type}"
    )
    return materialized


def _mutation_allows_bound_command_rebase(mutation: Any) -> bool:
    """Return whether an in-flight command can absorb this batch mutation.

    Query evidence may restate the human-readable Goal while adding tentative
    facts.  When the planner explicitly says that no replan is required and
    the lifecycle state is unchanged, both fields are safe to refresh in the
    still-unpublished command payload.  Capability, effect, kind, durability,
    or lifecycle changes remain unsafe and require a replacement command.
    """
    if not isinstance(mutation, dict):
        return False
    if mutation.get("change_type") == "goal_opened":
        return True
    changed_fields = {
        str(value)
        for value in mutation.get("changed_fields") or []
        if str(value).strip()
    }
    return bool(
        changed_fields
        and not mutation.get("requires_replan")
        and mutation.get("previous_status") == mutation.get("new_status")
        and all(
            field == "goal" or field.startswith("facts.")
            for field in changed_fields
        )
    )


def _unresolved_ownership_gap_still_applies(
    command: dict[str, Any],
    final_goal: dict[str, Any] | None,
) -> bool:
    """Retain the latest ownership reminder while its gap is unresolved."""
    if not isinstance(final_goal, dict):
        return False
    if command.get("interaction_type") != "ownership_gap":
        return False
    diagnosis = (
        final_goal.get("blocking_diagnosis")
        if isinstance(final_goal.get("blocking_diagnosis"), dict)
        else {}
    )
    return diagnosis.get("code") == "owner_required"


def _short_goal(goal: dict[str, Any], limit: int = 48) -> str:
    text = str(goal.get("goal") or "当前请求").strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _tokens(text: str) -> set[str]:
    normalized = str(text or "").casefold()
    tokens = set(re.findall(r"[a-z0-9_]+", normalized))
    for chunk in re.findall(r"[\u4e00-\u9fff]+", normalized):
        if len(chunk) == 1:
            tokens.add(chunk)
        else:
            tokens.update(chunk[index:index + 2] for index in range(len(chunk) - 1))
    return tokens


def _slug(value: Any) -> str:
    normalized = str(value or "").strip().casefold()
    normalized = re.sub(r"[^\w\u4e00-\u9fff]+", "_", normalized)
    return normalized.strip("_")[:120]


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex}"


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _unique(values: list[Any]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for value in values:
        normalized = str(value or "").strip()
        if normalized and normalized not in seen:
            result.append(normalized)
            seen.add(normalized)
    return result


__all__ = [
    "MAX_ACTION_PLANS",
    "MAX_GOAL_ATTEMPTS",
    "MAX_GOAL_DIAGNOSES",
    "MAX_GOAL_INQUIRIES",
    "MAX_GOAL_TRACKS",
    "build_goal_state_summary",
    "derive_task_message_acts",
    "finalize_batch_action_plans",
    "merge_message_acts",
]
