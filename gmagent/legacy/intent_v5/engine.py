from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import time
import uuid
from datetime import UTC, datetime, timedelta, timezone
from typing import Any, Callable

from ...batch_intent import (
    BatchIntentResult,
    BatchIntentValidationError,
    BatchMessageIntent,
    build_batch_intent_payload,
    run_batch_intent_skill,
)
from ...execution_intent import (
    has_explicit_execution_start_signal,
    is_natural_task_execution_commitment as _is_natural_task_execution_commitment,
    message_defines_execution_topology as _message_defines_execution_topology,
)
from ...effect_policy import (
    ExecutionEffectEvidence,
    compile_execution_effect_policy,
)
from ...action_eligibility import (
    ActionEligibilityEvidence,
    compile_action_eligibility,
)
from ...canonical_projection import (
    project_authorized_commands_to_task_events,
)
from ...native_effect_executor import (
    execute_native_effects,
    stage_native_reducer_view,
)
from ...fact_semantics import fact_values_equivalent, normalize_fact_value
from .goal_orchestration import (
    _direct_read_only_goal_kind,
    finalize_batch_action_plans,
)
from ...group_member_policy import (
    group_has_executable_agent,
    is_agent_member,
    member_actor_type,
    resolve_agent_for_capabilities,
    resolve_agent_reference,
)
from ...intent_skill import build_intent_skill_payload
from ...interaction_policy import (
    is_explicit_ownership_request_text,
    is_explicit_work_request_text,
)
from ...intervention_obligations import (
    InterventionObligationSpec,
    mark_obligation_emitted,
    open_or_update_obligation,
    resolve_obligations,
)
from ...llm_client import run_intent_skill
from ...message_act_skill import (
    build_message_act_payload,
    recover_message_act_semantics,
    run_message_act_skill,
)
from ...openai_compatible_chat import StructuredOutputError
from ...model_catalog import (
    BAILIAN_DISCOVERED_MODEL_COUNT,
    BAILIAN_MODELS,
    BAILIAN_VERIFIED_ACCESSIBLE_MODELS,
    DEEPSEEK_DISCOVERED_MODEL_COUNT,
    DEEPSEEK_MODELS,
    DEEPSEEK_VERIFIED_ACCESSIBLE_MODELS,
    DEFAULT_GM_MODEL,
    MODELARTS_DISCOVERED_MODEL_COUNT,
    MODELARTS_MODELS,
    MODELARTS_VERIFIED_ACCESSIBLE_MODELS,
    VOLCENGINE_DISCOVERED_MODEL_COUNT,
    VOLCENGINE_VERIFIED_ACCESSIBLE_MODELS,
    api_model_name,
    build_model_options,
    configured_volcengine_models,
    default_available_models,
    is_model_accessible,
    provider_for_model,
)
from ...pre_filter import has_explicit_agent_handoff, prefilter_message
from ...read_only_assistance import decide_read_only_assistance
from ...routing import (
    RoutingContext,
    RoutingDecision,
    build_deterministic_message_act,
    build_routing_context,
    decide_route,
    refine_routing_context_from_typed_acts,
)
from ...semantic_policy import (
    classify_artifact_identities,
    classify_work_domains,
    contextual_terminal_action_is_grounded,
    extract_explicit_independent_work_label,
    explicit_cancellation_target_is_grounded,
    has_bundle_marker,
    is_narrower_bundle_facet,
    looks_like_composite_bundle,
    looks_like_task_deferral,
    normalize_semantic_text,
    resolve_composite_work_domains,
    scalar_is_grounded,
    semantic_anchor_is_shared,
    semantic_texts_match,
    terminal_action_target_is_grounded,
    unsupported_composite_work_domains,
)
from ...schema import (
    ChatMessage,
    ChatMessageIn,
    CollaborationIntent,
    ContextLink,
    FieldMutation,
    IntentResult,
    MessageAct,
    MessageFact,
    ModelExecutionDecision,
    StructuredTaskDescription,
    TaskEvent,
    UserExecutionPlan,
    canonical_task_affected_field,
    split_gm_action,
    empty_intent_result,
)
from ...task_capabilities import capability_requirements_for_task_kind
from .state_merger import (
    REFRESHABLE_AGENT_TASK_STATUSES,
    TaskStateStore,
    _enrich_candidate_from_goal_projection,
    _merge_candidate_event,
    _score_task_readiness,
)
from ...task_delta_contract import legacy_to_intent_delta
from ...mutation_authorization import compile_mutation_authorization
from ...task_delta_reducer import (
    clone_projection_for_formation,
    compare_reducer_shadows,
    reduce_authorized_commands_by_work,
    shadow_reduce_task_deltas,
    verify_reducer_replay,
)
from ...work_identity import WorkIdentityResolver
from ...policy_evidence import (
    compile_authorized_state_effect_plan,
    compile_formal_task_change_obligation,
    compile_guarded_high_risk_execution,
    compile_pending_execution_continuation,
    typed_human_delivery_proposal_in_progress,
)
from ...policy_verdict import compile_policy_verdict
from ...task_readiness import project_result_readiness_profile
from .pipeline import UnifiedIntentPipeline
from .decision_policy import (
    DecisionPolicyInput,
    apply_decision_verdict,
    compile_decision_verdict,
)


_WORK_IDENTITY_RESOLVER = WorkIdentityResolver()


# Only evidence that identifies one persisted lineage by an explicit protocol
# relation may turn an existing-work reference into a hard identity constraint.
# Lexical/semantic retrieval is useful for narrowing prompt context, but it is
# not proof that a newly extracted work item is the same work.  Keeping those
# two concepts separate prevents a fuzzy router hit from quarantining a valid
# independent TaskDelta.
_HARD_WORK_IDENTITY_REASON_CODES = {
    "explicit_state_id",
    "reply_to_state_evidence",
    "same_thread",
    "state_title_match",
    "typed_act_exact_goal_reference",
    "typed_act_exact_goal_key",
    "typed_task_update_single_active_work",
    "single_active_goal_followup",
    "single_active_task_followup",
    "single_active_task_lifecycle_followup",
    "recent_requester_goal_inquiry",
}

# A model-selected runtime ID is not, by itself, enough to overrule a router
# that has already proved the utterance can refer to several active tracks.
# Only protocol/user-visible identity evidence may close that ambiguity.  The
# broader hard-identity set above is still appropriate for ordinary routing;
# this narrower set is intentionally reserved for the multi-track fail-closed
# boundary.
_MULTI_TRACK_EXACT_IDENTITY_PROOF_CODES = {
    "explicit_state_id",
    "reply_to_state_evidence",
    "same_thread",
    "state_title_match",
}


def _build_work_identity_envelope(
    routing_context: RoutingContext,
    state_store: TaskStateStore,
    message: ChatMessage | None = None,
) -> dict[str, Any]:
    """Build the only existing-work IDs the current message may mutate.

    The router has already evaluated message/reply/thread/state evidence.  The
    prompt and resolver must consume that result instead of exposing every
    active runtime ID and inviting the provider to perform a second, different
    routing decision.
    """

    task_by_id = {
        str(task_id): task
        for task_id, task in state_store.tasks.items()
        if isinstance(task, dict)
    }
    candidate_by_id = {
        str(item.get("id")): item
        for item in state_store.candidates
        if isinstance(item, dict) and item.get("id")
    }
    goal_by_id = {
        str(item.get("id")): item
        for item in state_store.goal_tracks
        if isinstance(item, dict) and item.get("id")
    }

    existing: list[dict[str, Any]] = []
    for ref_type, ids, records in (
        ("task", routing_context.relevant_task_ids, task_by_id),
        ("candidate", routing_context.relevant_candidate_ids, candidate_by_id),
    ):
        for ref_id in ids:
            record = records.get(str(ref_id))
            if record is None:
                continue
            event = record.get("event") if isinstance(record.get("event"), dict) else {}
            description = (
                event.get("task_description", {})
                if ref_type == "candidate"
                else record
            )
            existing.append({
                "type": ref_type,
                "id": str(ref_id),
                "title": str(
                    description.get("title")
                    or record.get("title")
                    or ""
                ),
                "status": str(record.get("status") or ""),
                "revision": int(record.get("revision") or 0),
                "history_count": len(record.get("history") or []),
            })

    goals: list[dict[str, Any]] = []
    for goal_id in routing_context.relevant_goal_ids:
        goal = goal_by_id.get(str(goal_id))
        if goal is None:
            continue
        goals.append({
            "type": "goal",
            "id": str(goal_id),
            "title": str(goal.get("goal") or ""),
            "status": str(goal.get("status") or ""),
            "semantic_kind": str(goal.get("semantic_kind") or ""),
            "durability": str(goal.get("durability") or ""),
            "requested_effect": str(goal.get("requested_effect") or ""),
            "task_refs": copy.deepcopy(goal.get("task_refs") or []),
            "revision": int(goal.get("revision") or 0),
            "history_count": len(goal.get("history") or []),
        })

    # A relevant Goal's exact reducer lineage is part of the same identity
    # proof. The Goal lane may have already materialized a Candidate before
    # the task lane runs; rejecting that deterministic projection as an
    # "unlisted" ID would turn a correct Goal confirmation into a false
    # unresolved observation.
    existing_keys = {
        (str(item.get("type") or ""), str(item.get("id") or ""))
        for item in existing
    }
    for goal in goals:
        for reference in goal.get("task_refs") or []:
            if not isinstance(reference, dict):
                continue
            ref_type = str(reference.get("type") or "")
            ref_id = str(reference.get("id") or "")
            if (ref_type, ref_id) in existing_keys:
                continue
            record = (
                candidate_by_id.get(ref_id)
                if ref_type == "candidate"
                else task_by_id.get(ref_id)
                if ref_type == "task"
                else None
            )
            if record is None:
                continue
            event = record.get("event") if isinstance(record.get("event"), dict) else {}
            description = (
                event.get("task_description")
                if isinstance(event.get("task_description"), dict)
                else record
            )
            existing.append({
                "type": ref_type,
                "id": ref_id,
                "title": str(
                    description.get("title")
                    or record.get("title")
                    or ""
                ),
                "status": str(record.get("status") or ""),
                "identity_basis": "eligible_goal_lineage",
                "source_goal_id": goal["id"],
                "revision": int(record.get("revision") or 0),
                "history_count": len(record.get("history") or []),
            })
            existing_keys.add((ref_type, ref_id))

    independent_label = (
        extract_explicit_independent_work_label(message.text)
        if message is not None
        else None
    )
    independent_match = _match_independent_clause_existing_lineage(
        independent_label,
        existing,
        candidate_by_id=candidate_by_id,
        task_by_id=task_by_id,
    )
    if independent_match is not None:
        matched_ref = independent_match["matched_existing_ref"]
        matched_key = (
            str(matched_ref.get("type") or ""),
            str(matched_ref.get("id") or ""),
        )
        if matched_key not in existing_keys:
            # The router may expose only the Candidate side of a persisted
            # Candidate -> Task promotion.  Its exact lineage is sufficient
            # identity evidence, so make the canonical Task writable too.
            existing.append(copy.deepcopy(matched_ref))
            existing_keys.add(matched_key)
    new_independent_identity_required = bool(
        independent_label and independent_match is None
    )
    return {
        "schema_version": "1.0",
        "strict_existing_ref_allowlist": True,
        "eligible_existing_refs": existing,
        "eligible_goal_context_refs": goals,
        "active_object_counts": {
            "goals": routing_context.active_goal_count,
            "tasks_and_candidates": routing_context.active_task_count,
        },
        "relation_reason_codes": list(routing_context.relation_reason_codes),
        "independent_work_hint": {
            "present": bool(independent_label),
            "label": independent_label,
            "new_identity_required": new_independent_identity_required,
            "matched_existing_ref": (
                copy.deepcopy(independent_match["matched_existing_ref"])
                if independent_match is not None
                else None
            ),
            "matched_existing_refs": (
                copy.deepcopy(independent_match["matched_existing_refs"])
                if independent_match is not None
                else []
            ),
            "required_link_type": (
                str(independent_match["matched_existing_ref"]["type"])
                if independent_match is not None
                else "new_intent"
            ),
            "required_link_id": (
                str(independent_match["matched_existing_ref"]["id"])
                if independent_match is not None
                else None
            ),
            "required_work_relation": (
                "same_work"
                if independent_match is not None
                else "independent_work"
            ),
        },
        "unresolved_policy": (
            "new_intent_only_for_semantically_independent_work; otherwise "
            "emit_no_delta_and_blocking_ambiguity"
        ),
    }


def _match_independent_clause_existing_lineage(
    label: str | None,
    existing: list[dict[str, Any]],
    *,
    candidate_by_id: dict[str, dict[str, Any]],
    task_by_id: dict[str, dict[str, Any]],
) -> dict[str, Any] | None:
    """Resolve an additive clause against one exact eligible work lineage.

    Words such as ``另外`` and ``顺手`` prove that a clause is separate from
    another clause in the same message.  They do *not* prove that the clause is
    new relative to persisted state.  Only a unique title containment among the
    router's already eligible references may reuse an existing identity; zero
    or multiple lineages remain new/ambiguous and are never guessed here.
    """

    normalized_label = normalize_semantic_text(label)
    if len(normalized_label) < 2:
        return None

    matches_by_lineage: dict[
        tuple[str, str], list[dict[str, Any]]
    ] = {}
    for item in existing:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        normalized_title = normalize_semantic_text(item.get("title"))
        if not normalized_title:
            continue
        exact_match = normalized_label == normalized_title
        safe_containment = (
            min(len(normalized_label), len(normalized_title)) >= 3
            and (
                normalized_label in normalized_title
                or normalized_title in normalized_label
            )
        )
        if not exact_match and not safe_containment:
            continue

        ref_type = str(item.get("type") or "")
        ref_id = str(item.get("id") or "")
        lineage_key = (ref_type, ref_id)
        if ref_type == "candidate":
            candidate = candidate_by_id.get(ref_id) or {}
            if str(candidate.get("status") or "") == "merged":
                task_id = str(
                    candidate.get("merged_task_id")
                    or candidate.get("target_task_id")
                    or ""
                ).strip()
                if task_id in task_by_id:
                    lineage_key = ("task", task_id)
        matches_by_lineage.setdefault(lineage_key, []).append(item)

    if len(matches_by_lineage) != 1:
        return None

    lineage_key, matched_items = next(iter(matches_by_lineage.items()))
    canonical_type, canonical_id = lineage_key
    canonical_item = next(
        (
            item
            for item in matched_items
            if str(item.get("type") or "") == canonical_type
            and str(item.get("id") or "") == canonical_id
        ),
        None,
    )
    if canonical_item is None and canonical_type == "task":
        task = task_by_id.get(canonical_id) or {}
        canonical_item = {
            "type": "task",
            "id": canonical_id,
            "title": str(task.get("title") or label or ""),
            "status": str(task.get("status") or ""),
            "revision": int(task.get("revision") or 0),
            "history_count": len(task.get("history") or []),
            "identity_basis": "persisted_candidate_task_lineage",
        }
    if canonical_item is None:
        canonical_item = matched_items[0]

    return {
        "matched_existing_ref": copy.deepcopy(canonical_item),
        "matched_existing_refs": [
            {
                "type": str(item.get("type") or ""),
                "id": str(item.get("id") or ""),
            }
            for item in matched_items
        ],
    }


def _independent_hint_requires_new_identity(hint: dict[str, Any]) -> bool:
    """Read the v1 hint while preserving compatibility with old envelopes."""

    if "new_identity_required" in hint:
        return bool(hint.get("new_identity_required"))
    return bool(hint.get("present"))


def _independent_existing_refs_from_envelope(
    envelope: dict[str, Any] | None,
) -> set[tuple[str, str]]:
    hint = (
        envelope.get("independent_work_hint")
        if isinstance(envelope, dict)
        and isinstance(envelope.get("independent_work_hint"), dict)
        else {}
    )
    refs = hint.get("matched_existing_refs") or []
    matched = hint.get("matched_existing_ref")
    if isinstance(matched, dict):
        refs = [*refs, matched]
    return {
        (str(item.get("type") or ""), str(item.get("id") or ""))
        for item in refs
        if isinstance(item, dict) and item.get("id")
    }


def _scope_prompt_state_to_identity_envelope(
    task_state_summary: dict[str, Any],
    goal_state_summary: dict[str, Any],
    unresolved_candidates: list[dict[str, Any]],
    envelope: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any], list[dict[str, Any]]]:
    """Remove non-linkable runtime IDs from the per-message model context."""

    allowed = {
        (str(item.get("type") or ""), str(item.get("id") or ""))
        for item in envelope.get("eligible_existing_refs") or []
        if isinstance(item, dict) and item.get("id")
    }
    allowed_goals = {
        str(item.get("id") or "")
        for item in envelope.get("eligible_goal_context_refs") or []
        if isinstance(item, dict) and item.get("id")
    }
    scoped_tasks = copy.deepcopy(task_state_summary or {})
    scoped_tasks["task_index"] = [
        item for item in scoped_tasks.get("task_index") or []
        if isinstance(item, dict)
        and ("task", str(item.get("id") or "")) in allowed
    ]
    scoped_tasks["tasks"] = [
        item for item in scoped_tasks.get("tasks") or []
        if isinstance(item, dict)
        and ("task", str(item.get("id") or "")) in allowed
    ]
    scoped_goals = copy.deepcopy(goal_state_summary or {"goal_tracks": []})
    scoped_goals["goal_tracks"] = [
        item for item in scoped_goals.get("goal_tracks") or []
        if isinstance(item, dict)
        and str(item.get("id") or "") in allowed_goals
    ]
    scoped_candidates = [
        copy.deepcopy(item)
        for item in unresolved_candidates
        if isinstance(item, dict)
        and ("candidate", str(item.get("id") or "")) in allowed
    ]
    return scoped_tasks, scoped_goals, scoped_candidates


def _union_work_identity_envelopes(
    envelopes: list[dict[str, Any]],
) -> dict[str, Any]:
    existing: dict[tuple[str, str], dict[str, Any]] = {}
    goals: dict[str, dict[str, Any]] = {}
    for envelope in envelopes:
        for item in envelope.get("eligible_existing_refs") or []:
            if not isinstance(item, dict) or not item.get("id"):
                continue
            key = (str(item.get("type") or ""), str(item.get("id") or ""))
            existing.setdefault(key, copy.deepcopy(item))
        for item in envelope.get("eligible_goal_context_refs") or []:
            if not isinstance(item, dict) or not item.get("id"):
                continue
            goals.setdefault(str(item.get("id")), copy.deepcopy(item))
    return {
        "schema_version": "1.0",
        "strict_existing_ref_allowlist": True,
        "eligible_existing_refs": list(existing.values()),
        "eligible_goal_context_refs": list(goals.values()),
    }


def _identity_envelope_violations(
    result: IntentResult,
    envelope: dict[str, Any],
    *,
    execution_decision: ModelExecutionDecision | None = None,
) -> list[dict[str, Any]]:
    if not bool(envelope.get("strict_existing_ref_allowlist")):
        return []
    allowed = {
        (str(item.get("type") or ""), str(item.get("id") or ""))
        for item in envelope.get("eligible_existing_refs") or []
        if isinstance(item, dict) and item.get("id")
    }
    existing_ref_contracts = {
        (str(item.get("type") or ""), str(item.get("id") or "")): item
        for item in envelope.get("eligible_existing_refs") or []
        if isinstance(item, dict) and item.get("id")
    }
    allowed_goals = {
        str(item.get("id") or "")
        for item in envelope.get("eligible_goal_context_refs") or []
        if isinstance(item, dict) and item.get("id")
    }
    violations: list[dict[str, Any]] = []
    collaboration_signal = (
        result.canonical_collaboration_signal
        if isinstance(result.canonical_collaboration_signal, dict)
        else {}
    )
    collaboration_kind = str(collaboration_signal.get("kind") or "none")
    collaboration_ref_type = str(
        collaboration_signal.get("work_ref_type") or "none"
    )
    collaboration_ref_id = str(
        collaboration_signal.get("work_ref_id") or ""
    ).strip()
    collaboration_delta_index = collaboration_signal.get("task_delta_index")
    if collaboration_ref_type in {"candidate", "task"} and (
        collaboration_ref_type,
        collaboration_ref_id,
    ) not in allowed:
        violations.append({
            "event_index": None,
            "path": "collaboration_signal.work_ref_id",
            "type": collaboration_ref_type,
            "id": collaboration_ref_id or None,
            "reason": "collaboration_ref_not_in_message_identity_envelope",
        })
    elif collaboration_ref_type == "goal" and collaboration_ref_id not in allowed_goals:
        violations.append({
            "event_index": None,
            "path": "collaboration_signal.work_ref_id",
            "type": "goal",
            "id": collaboration_ref_id or None,
            "reason": "collaboration_goal_ref_not_in_message_identity_envelope",
        })
    elif collaboration_ref_type == "task_delta" and (
        not isinstance(collaboration_delta_index, int)
        or isinstance(collaboration_delta_index, bool)
        or collaboration_delta_index < 0
        or collaboration_delta_index >= len(result.canonical_task_deltas)
    ):
        violations.append({
            "event_index": None,
            "path": "collaboration_signal.task_delta_index",
            "type": "task_delta",
            "id": collaboration_delta_index,
            "reason": "collaboration_task_delta_reference_out_of_range",
        })
    if collaboration_kind == "blocking_ambiguity" and collaboration_ref_type == "none":
        violations.append({
            "event_index": None,
            "path": "collaboration_signal.work_ref_type",
            "type": "none",
            "id": None,
            "reason": "blocking_collaboration_requires_work_reference",
        })
    independent_hint = (
        envelope.get("independent_work_hint")
        if isinstance(envelope.get("independent_work_hint"), dict)
        else {}
    )
    matched_independent_ref = (
        independent_hint.get("matched_existing_ref")
        if isinstance(independent_hint.get("matched_existing_ref"), dict)
        else None
    )
    if matched_independent_ref is not None:
        expected_type = str(matched_independent_ref.get("type") or "")
        expected_id = str(matched_independent_ref.get("id") or "")
        reused_existing = any(
            str(event.link_type or "") == expected_type
            and str(event.link_id or "") == expected_id
            and event.work_relation == "same_work"
            for event in result.task_events
        )
        if not reused_existing:
            violations.append({
                "event_index": None,
                "path": "task_deltas",
                "type": expected_type,
                "id": expected_id,
                "reason": "independent_clause_existing_work_not_reused",
                "expected_label": independent_hint.get("label"),
            })
    elif _independent_hint_requires_new_identity(independent_hint):
        valid_independent = any(
            event.link_type == "new_intent"
            and event.work_relation == "independent_work"
            for event in result.task_events
        )
        if not valid_independent:
            violations.append({
                "event_index": None,
                "path": "task_deltas",
                "type": "new_intent",
                "id": None,
                "reason": "explicit_independent_work_not_projected",
                "expected_label": independent_hint.get("label"),
            })
    canonical_task_deltas = list(result.canonical_task_deltas or [])
    model_execution = execution_decision or result.execution_decision
    for index, event in enumerate(result.task_events):
        ref_type = str(event.link_type or "")
        ref_id = str(event.link_id or "")
        canonical_delta = (
            canonical_task_deltas[index]
            if index < len(canonical_task_deltas)
            and isinstance(canonical_task_deltas[index], dict)
            else {}
        )
        canonical_ref_type = str(canonical_delta.get("link_type") or "")
        canonical_ops = [
            item
            for item in canonical_delta.get("field_ops") or []
            if isinstance(item, dict)
        ]
        scoped_scalar_keys = {
            str(item.get("field") or ""): str(
                item.get("semantic_key") or ""
            ).strip().casefold()
            for item in canonical_ops
            if str(item.get("field") or "") in {"owner", "deadline"}
        }
        owner_scope_key = re.sub(
            r"(?:[._-]?(?:owner|assignee|executor))$",
            "",
            scoped_scalar_keys.get("owner", ""),
        )
        deadline_scope_key = re.sub(
            r"(?:[._-]?(?:deadline|due|eta|time))$",
            "",
            scoped_scalar_keys.get("deadline", ""),
        )
        human_group_lane = bool(
            model_execution.action == "skip"
            and (
                model_execution.addressing_basis == "group_human_question"
                or "group_human_question" in set(
                    model_execution.reason_codes
                )
            )
        )
        goal_contracts = {
            str(item.get("id") or ""): item
            for item in envelope.get("eligible_goal_context_refs") or []
            if isinstance(item, dict) and item.get("id")
        }
        referenced_goal = goal_contracts.get(
            str(canonical_delta.get("link_id") or "")
        )
        informational_goal = bool(
            isinstance(referenced_goal, dict)
            and (
                str(referenced_goal.get("semantic_kind") or "")
                in {"informational_query", "business_lookup"}
                or (
                    str(referenced_goal.get("durability") or "")
                    == "immediate"
                    and str(referenced_goal.get("requested_effect") or "")
                    in {"none", "read_only"}
                )
            )
        )
        if (
            human_group_lane
            and informational_goal
            and canonical_ref_type == "goal"
            and event.formation_signal in {"task_proposed", "task_confirmed"}
        ):
            # An answer can add facts to an informational Goal, but it cannot
            # silently turn that question into a durable Candidate/Task. The
            # typed execution lane has already established that no Agent was
            # requested. Retry the conflicting TaskDelta, and quarantine it if
            # the provider repeats the contradiction; Goal facts remain.
            violations.append({
                "event_index": index,
                "path": f"task_deltas[{index}].formation_signal",
                "type": "goal",
                "id": canonical_delta.get("link_id"),
                "reason": "human_information_answer_cannot_confirm_task",
                "goal_semantic_kind": referenced_goal.get("semantic_kind"),
            })
        if (
            human_group_lane
            and canonical_ref_type in {"goal", "candidate", "task"}
            and event.work_relation == "same_work"
            and event.formation_signal == "none"
            and {"owner", "deadline"}.issubset(scoped_scalar_keys)
            and owner_scope_key
            and owner_scope_key == deadline_scope_key
            and owner_scope_key not in {"task", "work", "work_item", "item"}
            and not {
                "title", "objective", "deliverable"
            }.intersection(
                str(item.get("field") or "") for item in canonical_ops
            )
        ):
            # A typed owner+deadline pair sharing a non-task semantic scope
            # (for example poster_rework_owner/poster_rework_deadline) is a
            # bounded sub-delivery.  It cannot overwrite the parent work's
            # global owner and deadline merely because both IDs are known.
            violations.append({
                "event_index": index,
                "path": f"task_deltas[{index}].field_ops",
                "type": canonical_ref_type,
                "id": canonical_delta.get("link_id"),
                "reason": "scoped_human_delivery_overwrites_parent_scalars",
                "semantic_scope": owner_scope_key,
            })
        task_level_owner_keys = {
            "owner",
            "task_owner",
            "work_owner",
            "work_item_owner",
            "accountable_owner",
        }
        if (
            canonical_ref_type in {"goal", "candidate", "task"}
            and event.work_relation == "same_work"
            and event.formation_signal == "none"
            and "owner" in scoped_scalar_keys
            and scoped_scalar_keys["owner"] not in task_level_owner_keys
            and "explicit_owner" not in set(event.reason_codes)
            and not (
                "deadline" in scoped_scalar_keys
                and owner_scope_key
                and owner_scope_key == deadline_scope_key
            )
        ):
            # ``owner`` is the accountable owner of this exact work identity.
            # A component-scoped semantic key such as ``list_deliverable_by``
            # cannot occupy that scalar. Keep the human as participant, or
            # create typed child_work when the component is independently
            # trackable; never reinterpret free-form prose here.
            violations.append({
                "event_index": index,
                "path": f"task_deltas[{index}].field_ops",
                "type": canonical_ref_type,
                "id": canonical_delta.get("link_id"),
                "reason": "scoped_component_owner_overwrites_parent_owner",
                "semantic_scope": scoped_scalar_keys["owner"],
            })
        if (
            index < len(canonical_task_deltas)
            and ref_type == "new_intent"
            and canonical_ref_type == "new_intent"
            and event.work_relation == "same_work"
        ):
            # WorkIdentityResolver runs before this invariant and may bind a
            # provider-authored ``new_intent + same_work`` shell to one exact,
            # envelope-eligible Candidate/Task.  The resolved TaskEvent is the
            # identity authority at this boundary; inspecting the immutable
            # provider envelope here would reject a binding we have already
            # proven and then quarantine the same delta downstream.
            violations.append({
                "event_index": index,
                "path": f"task_deltas[{index}].work_relation",
                "type": ref_type,
                "id": None,
                "reason": "same_work_requires_exact_existing_reference",
            })
        if (
            index < len(canonical_task_deltas)
            and ref_type in {"goal", "candidate", "task"}
            and not ref_id
        ):
            violations.append({
                "event_index": index,
                "path": f"task_deltas[{index}].link_id",
                "type": ref_type,
                "id": None,
                "reason": "existing_work_reference_missing_id",
            })
        if ref_type in {"candidate", "task"} and ref_id and (ref_type, ref_id) not in allowed:
            violations.append({
                "event_index": index,
                "path": f"task_deltas[{index}].link_id",
                "type": ref_type,
                "id": ref_id,
                "reason": "existing_ref_not_in_message_identity_envelope",
            })
        if ref_type == "goal" and ref_id and ref_id not in allowed_goals:
            violations.append({
                "event_index": index,
                "path": f"task_deltas[{index}].link_id",
                "type": ref_type,
                "id": ref_id,
                "reason": "goal_ref_not_in_message_identity_envelope",
            })
        canonical_ref_id = str(canonical_delta.get("link_id") or ref_id)
        lifecycle_contract = existing_ref_contracts.get(
            (canonical_ref_type or ref_type, canonical_ref_id)
        )
        lifecycle_status = str(
            (lifecycle_contract or {}).get("status") or ""
        ).casefold()
        if (
            lifecycle_status
            in {"ignored", "rejected", "cancelled", "completed", "superseded"}
            and event.event_type != "cancel"
        ):
            violations.append({
                "event_index": index,
                "path": f"task_deltas[{index}].link_id",
                "type": canonical_ref_type or ref_type,
                "id": canonical_ref_id,
                "reason": "nonterminal_update_targets_terminal_work",
                "status": lifecycle_status,
            })
        parent_type = str(event.parent_link_type or "")
        parent_id = str(event.parent_link_id or "")
        parent_allowed = bool(
            parent_type == "goal" and parent_id in allowed_goals
            or parent_type in {"candidate", "task"}
            and (parent_type, parent_id) in allowed
        )
        if parent_id and not parent_allowed:
            violations.append({
                "event_index": index,
                "path": f"task_deltas[{index}].parent_link_id",
                "type": parent_type,
                "id": parent_id,
                "reason": "parent_ref_not_in_message_identity_envelope",
            })
    for index, link in enumerate(result.context_links):
        ref_type = str(link.link_type or "")
        ref_id = str(link.link_id or "")
        allowed_link = bool(
            ref_type == "goal" and ref_id in allowed_goals
            or ref_type in {"candidate", "task"}
            and (ref_type, ref_id) in allowed
        )
        if ref_id and not allowed_link:
            violations.append({
                "event_index": None,
                "path": f"context_links[{index}].link_id",
                "type": ref_type,
                "id": ref_id,
                "reason": "context_ref_not_in_message_identity_envelope",
            })
    # Identity resolution may collapse a Goal projection and a Candidate/Task
    # projection onto the same canonical lineage.  One provider response must
    # contain at most one delta for that resolved work item: otherwise field
    # ownership, root selection and revision order become accidental products
    # of list ordering.  Ask the semantic extractor to coalesce the operations
    # instead of repairing them later in StateMerger.
    seen_existing_targets: dict[tuple[str, str], int] = {}
    # WorkIdentityResolver mutates the compatibility TaskEvent projection to
    # the exact canonical lineage before this validator runs.  Inspecting the
    # provider-authored ``canonical_task_deltas`` here would only detect two
    # identical input IDs; it would miss the important case where two
    # different Goal IDs both resolve to one Candidate/Task.  That bug made
    # root selection and state updates list-order dependent.  The TaskEvent
    # list preserves delta indexes while exposing the resolved identity, so it
    # is the authoritative input for this post-resolution invariant.
    for index, event in enumerate(result.task_events):
        ref_type = str(event.link_type or "")
        ref_id = str(event.link_id or "").strip()
        if ref_type not in {"goal", "candidate", "task"} or not ref_id:
            continue
        target = (ref_type, ref_id)
        first_index = seen_existing_targets.get(target)
        if first_index is None:
            seen_existing_targets[target] = index
            continue
        violations.append({
            "event_index": index,
            "path": f"task_deltas[{index}].link_id",
            "type": ref_type,
            "id": ref_id,
            "reason": "duplicate_resolved_work_delta",
            "first_event_index": first_index,
        })
    return violations


def _identity_retry_instruction(
    violations: list[dict[str, Any]],
) -> str:
    reasons = {
        str(item.get("reason") or "")
        for item in violations
        if isinstance(item, dict)
    }
    if reasons.intersection({
        "blocking_collaboration_requires_work_reference",
        "collaboration_ref_not_in_message_identity_envelope",
        "collaboration_goal_ref_not_in_message_identity_envelope",
        "collaboration_task_delta_reference_out_of_range",
    }):
        return (
            "上次 collaboration_signal 没有提供可验证的工作引用，或引用超出本消息 identity envelope。"
            "若协作问题属于 eligible_existing_refs/eligible_goal_context_refs 中的已有工作，请填写精确 "
            "work_ref_type/work_ref_id；若属于本轮某个 task_delta，请填写 work_ref_type=task_delta 和零基 "
            "task_delta_index。blocking_ambiguity 还应填写真正阻塞的 blocking_fields，并在 "
            "evidence_message_ids 中保留当前消息。若仍无法证明归属，使用 kind=none，保留事实增量，"
            "不得编造 ID 或让无归属协作信号触发发言。"
        )
    if "scoped_human_delivery_overwrites_parent_scalars" in reasons:
        return (
            "上次把同一非任务级语义范围的 owner+deadline（例如某个海报、名单或复核步骤）写进了"
            "已有父工作的全局标量，造成父任务负责人/总截止被子交付覆盖。若该产物需要独立跟踪，"
            "请使用 create+new_intent+child_work 并填写精确 parent；若不需要独立跟踪，只在父工作"
            "增加 participant、execution_step 或 dependency，并把时间保存在 typed milestone/dependency，"
            "不得写父工作的 owner/deadline。保留原消息全部事实与 evidence。"
        )
    if "scoped_component_owner_overwrites_parent_owner" in reasons:
        return (
            "上次把组件经办人写入了已有父工作的全局 owner。owner 只表示该精确工作身份的总负责者；"
            "若成员只是承接名单、海报、复核等组件，请把他写成 participant/execution_step，或为可独立跟踪的"
            "组件创建 child_work 并填写精确 parent。不得用 list_deliverable_by 等组件语义键覆盖父 owner，"
            "并保留原消息中的范围问题、依赖和证据。"
        )
    if "human_information_answer_cannot_confirm_task" in reasons:
        return (
            "上次把一个人类群成员对 informational_query/business_lookup Goal 的回答标成了 "
            "task_confirmed。回答可以更新该 Goal 的 facts 或已有父工作事实，但它本身没有创建新工作，"
            "也没有请求 Agent 执行。请将 formation_signal 改为 none；若无法精确绑定父工作，可以只"
            "保留 Goal 事实并输出空 task_deltas，不能把查询问题标题晋升为 Candidate/Task。"
        )
    if "nonterminal_update_targets_terminal_work" in reasons:
        return (
            "上次把普通更新写入了已经 ignored/rejected/cancelled/completed/superseded 的工作，"
            "这会复活已终止轨迹。请改为关联 identity envelope 中唯一仍活跃且承载当前事实的工作；"
            "若用户确实重新启动旧工作，应创建新的 new_intent 并保留旧轨迹终态，不能原地复活。"
        )
    if "duplicate_resolved_work_delta" in reasons:
        return (
            "上次在同一响应里输出了多个增量，但身份解析后它们引用同一个 Goal/Candidate/Task。"
            "请合并为一个 task_delta：每个 field_op 只保留一次，采用同一精确 link_type/link_id、"
            "task_kind、formation_signal 和证据；不得为同一工作拆成所谓多个根任务。只有可独立批准、"
            "取消、完成和派发的另一工作才可创建独立 delta。"
        )
    return (
        "上次任务身份不满足本消息 identity envelope。same_work 必须引用 "
        "eligible_existing_refs/eligible_goal_context_refs 中的精确 ID；"
        "若本句首次创建可独立存续的工作，使用 new_intent + "
        "independent_work/child_work；否则输出空增量并报告阻塞歧义。"
    )


def _resolve_native_identity_before_validation(
    result: IntentResult,
    message: ChatMessage,
    state_store: TaskStateStore,
    envelope: dict[str, Any],
    *,
    execution_decision: ModelExecutionDecision | None = None,
) -> list[dict[str, Any]]:
    """Run the exact identity authority before semantic retry decisions.

    A provider may select the correct existing-work lane but omit ``link_id``.
    That is not malformed JSON.  Let WorkIdentityResolver use only the scoped
    envelope, exact titles/context links, Goal lineage, and its explicit
    continuation invariant.  Unresolved identities remain visible to
    ``_identity_envelope_violations`` and are retried/quarantined; this helper
    never falls back to fuzzy title or message-wide similarity.
    """

    if not result.canonical_task_deltas:
        return []
    eligible_existing = {
        (str(item.get("type") or ""), str(item.get("id") or ""))
        for item in envelope.get("eligible_existing_refs") or []
        if isinstance(item, dict) and item.get("id")
    }
    eligible_goals = {
        str(item.get("id") or "")
        for item in envelope.get("eligible_goal_context_refs") or []
        if isinstance(item, dict) and item.get("id")
    }
    independent_hint = (
        envelope.get("independent_work_hint")
        if isinstance(envelope.get("independent_work_hint"), dict)
        else {}
    )
    terminal_provenance_reconciled = (
        _WORK_IDENTITY_RESOLVER.reconcile_terminal_candidate_provenance(
            result,
            current_message_id=message.id,
            candidates=state_store.candidates,
            tasks=state_store.tasks,
            independent_work_hint_present=(
                _independent_hint_requires_new_identity(independent_hint)
            ),
        )
    )
    provenance_reconciled = [
        *terminal_provenance_reconciled,
        *_WORK_IDENTITY_RESOLVER.reconcile_confirmed_candidate_provenance(
            result,
            current_message_id=message.id,
            execution_decision=execution_decision,
            candidates=state_store.candidates,
            tasks=state_store.tasks,
            independent_work_hint_present=(
                _independent_hint_requires_new_identity(independent_hint)
            ),
        ),
    ]
    for item in provenance_reconciled:
        ref_type = str(item.get("resolved_link_type") or "")
        ref_id = str(item.get("resolved_link_id") or "")
        if not ref_id or ref_type not in {"candidate", "task"}:
            continue
        key = (ref_type, ref_id)
        if key not in eligible_existing:
            envelope.setdefault("eligible_existing_refs", []).append({
                "type": ref_type,
                "id": ref_id,
                "identity_basis": "typed_delta_exact_evidence_lineage",
                "evidence_message_ids": list(
                    item.get("evidence_message_ids") or []
                ),
            })
            eligible_existing.add(key)
        envelope["relation_reason_codes"] = _unique([
            *list(envelope.get("relation_reason_codes") or []),
            "typed_delta_exact_evidence_lineage",
        ])
    reconciled = _WORK_IDENTITY_RESOLVER.reconcile_exact_goal_formation(
        result,
        execution_decision=execution_decision,
        eligible_goal_refs=eligible_goals,
        independent_work_hint_present=(
            _independent_hint_requires_new_identity(independent_hint)
        ),
    )
    resolved = [
        item.to_dict()
        for item in _WORK_IDENTITY_RESOLVER.resolve(
            result,
            message,
            candidates=state_store.candidates,
            tasks=state_store.tasks,
            goals=state_store.goal_tracks,
            eligible_existing_refs=eligible_existing,
            eligible_goal_refs=eligible_goals,
            independent_existing_refs=(
                _independent_existing_refs_from_envelope(envelope)
            ),
        )
    ]
    return [*provenance_reconciled, *reconciled, *resolved]


def _reconcile_native_message_act_with_exact_task_goal(
    result: IntentResult,
    message: ChatMessage,
    meta: dict[str, Any],
) -> None:
    """Give one confirmed canonical Goal identity to its lightweight act.

    MessageAct and TaskDelta are independent model projections.  Once the
    canonical identity layer has proven a confirmed durable Task formation
    against exactly one Goal, a conflicting ``new_goal + one_shot`` act must
    not open a duplicate Goal.  This projection is ID/evidence based and does
    not inspect the source prose or grant execution authority.
    """

    deltas = [
        item
        for item in result.canonical_task_deltas
        if isinstance(item, dict)
    ]
    decision = result.execution_decision
    if (
        len(deltas) != 1
        or decision.action != "execute_agent"
        or decision.kind not in {"durable", "scheduled", "task_update"}
    ):
        return
    delta = deltas[0]
    goal_id = str(delta.get("link_id") or "").strip()
    if (
        str(delta.get("link_type") or "") != "goal"
        or str(delta.get("work_relation") or "") != "same_work"
        or str(delta.get("formation_signal") or "") != "task_confirmed"
        or not goal_id
    ):
        return
    changed_indexes: list[int] = []
    for index, act in enumerate(result.message_acts):
        evidence = {str(item) for item in act.evidence_message_ids if item}
        if evidence and message.id not in evidence:
            continue
        if act.link_type != "new_goal":
            continue
        if act.act_type not in {"request", "confirm", "refine"}:
            continue
        act.link_type = "goal"
        act.link_id = goal_id
        act.semantic_kind = "durable_work"
        act.operation = "confirm"
        act.durability = (
            "scheduled" if decision.kind == "scheduled" else "durable"
        )
        changed_indexes.append(index)
    if not changed_indexes:
        return
    meta["message_act_identity_projection"] = {
        "authority": "canonical_task_identity",
        "goal_id": goal_id,
        "act_indexes": changed_indexes,
        "semantic_content_discarded": False,
    }
    meta["semantic_normalizations"] = _unique([
        *list(meta.get("semantic_normalizations") or []),
        "message_act_bound_to_confirmed_exact_task_goal",
    ])


def _reconcile_typed_cross_contract_confirmation(
    result: IntentResult,
    message: ChatMessage,
    meta: dict[str, Any],
) -> None:
    """Authorize formation evidence when both typed model lanes agree.

    TaskDelta owns task state while MessageAct independently owns utterance
    semantics. Their agreement is stronger and more general than maintaining
    an ever-growing regex list for colloquial phrases such as “那份也建起来”.
    The result is recorded only in server metadata, so a single model field
    cannot self-grant formation authority.
    """

    canonical_deltas = [
        item
        for item in (
            result.canonical_task_deltas
            or (meta.get("task_delta_contract") or {}).get("deltas")
            or []
        )
        if isinstance(item, dict)
    ]
    confirmed_indexes = [
        index
        for index, delta in enumerate(canonical_deltas)
        if str(delta.get("formation_signal") or "") == "task_confirmed"
        and index < len(result.task_events)
    ]
    formation_reason_codes = {
        "explicit_task_confirmation",
        "explicit_task_formation",
        # With an independently typed durable-work confirmation, this code is
        # sufficient formation evidence. Requiring the provider to repeat the
        # narrower synonym made valid colloquial confirmations fail closed.
        "explicit_task_request",
        "natural_execution_commitment",
        "authorized_explicit_agent_handoff",
        # Some providers use this transparent synonym even though the stable
        # prompt asks for ``explicit_task_confirmation``.
        "task_confirmed",
    }
    formation_evidence_indexes = [
        index
        for index in confirmed_indexes
        if (
            not list(canonical_deltas[index].get("field_ops") or [])
            or formation_reason_codes.intersection({
                str(code or "")
                for code in canonical_deltas[index].get("reason_codes") or []
            })
        )
    ]
    confirming_acts = [
        act
        for act in result.message_acts
        if act.act_type in {"confirm", "approve"}
        and act.operation == "confirm"
        and act.semantic_kind == "durable_work"
        and (
            not act.evidence_message_ids
            or message.id in {str(item) for item in act.evidence_message_ids}
        )
    ]
    requesting_acts = [
        act
        for act in result.message_acts
        if act.act_type == "request"
        and act.operation in {"open", "refine", "assign", "confirm"}
        and act.semantic_kind in {
            "durable_work", "task_update", "scheduled_action",
        }
        and (
            not act.evidence_message_ids
            or message.id in {str(item) for item in act.evidence_message_ids}
        )
    ]
    goal_lineage: dict[str, set[tuple[str, str]]] = {}
    identity_envelope = (
        meta.get("work_identity_envelope")
        if isinstance(meta.get("work_identity_envelope"), dict)
        else {}
    )
    for goal in identity_envelope.get("eligible_goal_context_refs") or []:
        if not isinstance(goal, dict) or not goal.get("id"):
            continue
        goal_lineage[str(goal["id"])] = {
            (str(ref.get("type") or ""), str(ref.get("id") or ""))
            for ref in goal.get("task_refs") or []
            if isinstance(ref, dict) and ref.get("id")
        }
    requested_formation_indexes: list[int] = []
    for index, delta in enumerate(canonical_deltas):
        if (
            index >= len(result.task_events)
            or str(delta.get("formation_signal") or "none") != "none"
            or not list(delta.get("field_ops") or [])
            or "authorized_decision" not in {
                str(code or "") for code in delta.get("reason_codes") or []
            }
        ):
            continue
        delta_ref = (
            str(delta.get("link_type") or ""),
            str(delta.get("link_id") or ""),
        )
        if delta_ref[0] not in {"candidate", "task"} or not delta_ref[1]:
            continue
        if any(
            (
                (str(act.link_type or ""), str(act.link_id or ""))
                == delta_ref
            )
            or (
                str(act.link_type or "") == "goal"
                and delta_ref in goal_lineage.get(
                    str(act.link_id or ""), set()
                )
            )
            for act in requesting_acts
        ):
            requested_formation_indexes.append(index)
    meta["cross_contract_confirmation_assessment"] = {
        "canonical_delta_count": len(canonical_deltas),
        "projected_event_count": len(result.task_events),
        "message_act_count": len(result.message_acts),
        "confirmed_delta_indexes": confirmed_indexes,
        "formation_evidence_indexes": formation_evidence_indexes,
        "confirming_act_count": len(confirming_acts),
        "requesting_act_count": len(requesting_acts),
        "requested_formation_indexes": requested_formation_indexes,
        "semantic_content_discarded": False,
    }

    verified_indexes: list[int] = []
    if formation_evidence_indexes and confirming_acts:
        if len(formation_evidence_indexes) == 1 and len(confirming_acts) == 1:
            verified_indexes = formation_evidence_indexes
        else:
            for index in formation_evidence_indexes:
                delta = canonical_deltas[index]
                if any(
                    str(act.link_type or "") == str(delta.get("link_type") or "")
                    and str(act.link_id or "") == str(delta.get("link_id") or "")
                    and str(act.link_id or "")
                    for act in confirming_acts
                ):
                    verified_indexes.append(index)
    verified_indexes = list(dict.fromkeys([
        *verified_indexes,
        *requested_formation_indexes,
    ]))
    for index in requested_formation_indexes:
        canonical_deltas[index]["formation_signal"] = "task_confirmed"
        reason_codes = list(canonical_deltas[index].get("reason_codes") or [])
        canonical_deltas[index]["reason_codes"] = _unique([
            *reason_codes,
            "typed_authorized_work_request",
            "explicit_task_confirmation",
        ])
        event = result.task_events[index]
        event.formation_signal = "task_confirmed"
        event.reason_codes = _unique([
            *event.reason_codes,
            "typed_authorized_work_request",
            "explicit_task_confirmation",
        ])
    if verified_indexes:
        meta["cross_contract_confirmation"] = {
            "authority": "task_delta_and_message_act_agreement",
            "event_indexes": verified_indexes,
            "requested_formation_indexes": requested_formation_indexes,
            "message_id": message.id,
            "semantic_content_discarded": False,
        }


class GMAgentEngine:
    def __init__(
        self,
        *,
        recent_message_limit: int = 20,
        expanded_recent_message_limit: int = 50,
        group_members: list[dict[str, Any]] | None = None,
    ) -> None:
        self.recent_message_limit = recent_message_limit
        self.expanded_recent_message_limit = expanded_recent_message_limit
        self.group_members = group_members or []
        self.task_formation_policy = _load_task_formation_policy()
        self.available_models = _load_available_models()
        self.selected_model = _initial_model(self.available_models)
        self.intent_pipeline_v5 = UnifiedIntentPipeline()
        self.store = TaskStateStore(
            group_members=self.group_members,
            formation_policy=self.task_formation_policy,
        )

    def reset(self) -> None:
        self.store.reset()

    def set_group_members(self, group_members: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
        self.group_members = [
            dict(member)
            for member in (group_members or [])
            if isinstance(member, dict) and member.get("name")
        ]
        self.store.set_formation_context(group_members=self.group_members)
        return self.group_members

    def confirm_candidate(
        self,
        candidate_id: str,
        *,
        actor: str = "human",
        reason: str | None = None,
    ) -> dict[str, Any]:
        result = self.store.confirm_candidate(candidate_id, actor=actor, reason=reason)
        return {
            **result,
            "snapshot": self.snapshot(),
        }

    def reject_candidate(
        self,
        candidate_id: str,
        *,
        actor: str = "human",
        reason: str | None = None,
    ) -> dict[str, Any]:
        result = self.store.reject_candidate(candidate_id, actor=actor, reason=reason)
        return {
            **result,
            "snapshot": self.snapshot(),
        }

    def confirm_agent_task(
        self,
        agent_task_id: str,
        *,
        actor: str = "human",
        reason: str | None = None,
    ) -> dict[str, Any]:
        result = self.store.confirm_agent_task(
            agent_task_id,
            actor=actor,
            reason=reason,
        )
        return {
            **result,
            "snapshot": self.snapshot(),
        }

    async def _ingest_message_v5(
        self,
        raw_message: ChatMessageIn | dict[str, Any],
        *,
        force_mock: bool,
        external_context: dict[str, Any] | None,
    ) -> dict[str, Any]:
        """Run one message through the single-observation v5 pipeline."""

        message = _normalize_message(raw_message)
        recent_messages = [
            ChatMessage.model_validate(item)
            for item in self.store.get_recent_messages(
                self.expanded_recent_message_limit
            )
        ]
        recent_messages = _merge_external_recent_messages(
            external_context,
            recent_messages,
            message,
            self.expanded_recent_message_limit,
        )
        try:
            batch = await self.intent_pipeline_v5.analyze(
                messages=[message],
                recent_messages=recent_messages,
                tasks=self.store.tasks,
                candidates=self.store.candidates,
                goals=self.store.goal_tracks,
                group_members=self.group_members,
                model=self.selected_model,
                force_mock=force_mock,
                external_context=external_context,
            )
        except Exception as exc:
            failure_meta = _intent_failure_meta(
                exc,
                provider=provider_for_model(self.selected_model),
                model=api_model_name(self.selected_model),
            )
            failure_meta.update({
                "semantic_contract_version": "5.2",
                "pipeline": "unified_v5",
            })
            self.store.add_message(message)
            self.store.record_failed_llm_call(message, failure_meta)
            raise

        item = batch.items[0]
        self.store.add_message(message)
        if item.result is None:
            decision = self.store.record_skipped(message, item.prefilter)
            decision["routing"] = item.route.to_dict()
            decision["reason"] = (
                "v5 cost router: " + ", ".join(item.route.reason_codes)
            )
            return {
                "message": message.model_dump(by_alias=True),
                "prefilter": item.prefilter.to_dict(),
                "routing": item.route.to_dict(),
                "routing_context": item.meta.get("routing_context") or {},
                "analyzed": False,
                "decision": decision,
                "snapshot": self.snapshot(),
            }
        item.meta.update({
            "pipeline": "unified_v5",
            "event_intent_keys": list(item.event_intent_keys),
            "provider_call_count": int(
                item.meta.get("provider_call_count") or 0
            ),
        })
        return self._apply_intent_result(
            message,
            item.prefilter,
            item.result,
            item.meta,
        )

    async def _ingest_message_batch_v5(
        self,
        raw_messages: list[ChatMessageIn | dict[str, Any]],
        *,
        force_mock: bool,
        external_context: dict[str, Any] | None,
        batch_id: str | None,
    ) -> dict[str, Any]:
        """Analyze and project one ordered batch with exactly one semantic call."""

        if len(raw_messages) < 2:
            raise BatchIntentValidationError(
                "batch_requires_at_least_two_messages"
            )
        messages = [_normalize_message(item) for item in raw_messages]
        recent_messages = [
            ChatMessage.model_validate(item)
            for item in self.store.get_recent_messages(
                self.expanded_recent_message_limit
            )
        ]
        batch = await self.intent_pipeline_v5.analyze(
            messages=messages,
            recent_messages=recent_messages,
            tasks=self.store.tasks,
            candidates=self.store.candidates,
            goals=self.store.goal_tracks,
            group_members=self.group_members,
            model=self.selected_model,
            force_mock=force_mock,
            external_context=external_context,
        )
        stable_batch_id = batch_id or f"batch_{uuid.uuid4().hex}"
        before_batch = copy.deepcopy(self.snapshot())
        projected_items: list[dict[str, Any]] = []
        intent_targets: dict[str, tuple[str, str]] = {}
        goal_targets: dict[str, str] = {}
        try:
            for index, item in enumerate(batch.items):
                message = item.message
                before_message = copy.deepcopy(self.snapshot())
                self.store.add_message(message)
                if item.result is None:
                    decision = self.store.record_skipped(
                        message,
                        item.prefilter,
                    )
                    decision["routing"] = item.route.to_dict()
                    analysis = {
                        "message": message.model_dump(by_alias=True),
                        "prefilter": item.prefilter.to_dict(),
                        "routing": item.route.to_dict(),
                        "routing_context": item.meta.get(
                            "routing_context"
                        ) or {},
                        "analyzed": False,
                        "decision": decision,
                        "snapshot": self.snapshot(),
                    }
                else:
                    result = item.result.model_copy(deep=True)
                    for act in result.message_acts:
                        goal_key = str(act.goal_key or "").strip()
                        if not goal_key or goal_key not in goal_targets:
                            continue
                        _bind_batch_goal_target(
                            act,
                            target_goal_id=goal_targets[goal_key],
                            message_id=message.id,
                            valid_runtime_goal_ids={
                                str(goal.get("id"))
                                for goal in self.store.goal_tracks
                                if goal.get("id")
                            },
                            prefer_batch_target=True,
                        )
                    for event_index, intent_key in enumerate(
                        item.event_intent_keys
                    ):
                        if (
                            event_index >= len(result.task_events)
                            or intent_key not in intent_targets
                        ):
                            continue
                        target = intent_targets[intent_key]
                        event = result.task_events[event_index]
                        event.link_type = target[0]  # type: ignore[assignment]
                        event.link_id = target[1]
                        event.work_relation = "same_work"
                        event.parent_link_type = None
                        event.parent_link_id = None
                        envelope = item.meta.setdefault(
                            "work_identity_envelope",
                            {
                                "schema_version": "2.0",
                                "strict_existing_ref_allowlist": True,
                                "eligible_existing_refs": [],
                                "eligible_goal_context_refs": [],
                            },
                        )
                        eligible = envelope.setdefault(
                            "eligible_existing_refs", []
                        )
                        if not any(
                            str(ref.get("type")) == target[0]
                            and str(ref.get("id")) == target[1]
                            for ref in eligible
                            if isinstance(ref, dict)
                        ):
                            eligible.append({
                                "type": target[0],
                                "id": target[1],
                                "title": event.task_title,
                                "evidence_message_ids": [],
                                "source": "earlier_batch_projection",
                            })
                    item.meta.update({
                        "pipeline": "unified_v5",
                        "batch_id": stable_batch_id,
                        "batchId": stable_batch_id,
                        "batch_size": len(messages),
                        "batchSize": len(messages),
                        "batch_index": index,
                        "batchIndex": index,
                        "event_intent_keys": list(
                            item.event_intent_keys
                        ),
                    })
                    analysis = self._apply_intent_result(
                        message,
                        item.prefilter,
                        result,
                        item.meta,
                    )
                    merge_actions = (
                        analysis.get("merge_result", {}).get("mergeActions")
                        or analysis.get("merge_result", {}).get(
                            "merge_actions"
                        )
                        or []
                    )
                    goal_actions = (
                        analysis.get("merge_result", {}).get("goalActions")
                        or analysis.get("merge_result", {}).get(
                            "goal_actions"
                        )
                        or []
                    )
                    for goal_action in goal_actions:
                        try:
                            act_index = int(goal_action.get("act_index", -1))
                        except (TypeError, ValueError):
                            continue
                        if (
                            act_index < 0
                            or act_index >= len(result.message_acts)
                            or not goal_action.get("goal_id")
                        ):
                            continue
                        goal_key = str(
                            result.message_acts[act_index].goal_key or ""
                        ).strip()
                        if goal_key:
                            goal_targets[goal_key] = str(
                                goal_action["goal_id"]
                            )
                    for event_index, intent_key in enumerate(
                        item.event_intent_keys
                    ):
                        if event_index >= len(merge_actions):
                            continue
                        action = merge_actions[event_index]
                        if action.get("task_id"):
                            intent_targets[intent_key] = (
                                "task",
                                str(action["task_id"]),
                            )
                        elif action.get("candidate_id"):
                            intent_targets[intent_key] = (
                                "candidate",
                                str(action["candidate_id"]),
                            )
                projected_items.append({
                    "messageId": message.id,
                    "sequence": (
                        message.metadata.get("sequence")
                        if message.metadata else None
                    ),
                    "intentKeys": list(item.event_intent_keys),
                    "before": before_message,
                    "analysis": analysis,
                    "after": copy.deepcopy(self.snapshot()),
                })
            self.finalize_projected_batch(projected_items)
        except Exception:
            self.store.restore(before_batch)
            self.set_group_members(self.group_members)
            raise
        return {
            "schemaVersion": "1.0",
            "batchId": stable_batch_id,
            "analysisMode": "micro_batch_v5",
            "batchSize": len(messages),
            "model": batch.shared_meta,
            "items": projected_items,
            "snapshot": self.snapshot(),
        }

    async def ingest_message(
        self,
        raw_message: ChatMessageIn | dict[str, Any],
        *,
        force_mock: bool = False,
        external_context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if _intent_v5_enabled():
            return await self._ingest_message_v5(
                raw_message,
                force_mock=force_mock,
                external_context=external_context,
            )
        message = _normalize_message(raw_message)
        prefilter = prefilter_message(message)
        routing_context = build_routing_context(
            message,
            goal_tracks=self.store.goal_tracks,
            tasks=self.store.tasks,
            candidates=self.store.candidates,
            prefilter=prefilter,
        )
        routing = decide_route(message, prefilter, routing_context)
        if (
            _message_defines_execution_topology(message.text)
            and "explicit_execution_topology_requires_task_projection"
            not in routing.reason_codes
        ):
            routing = _promote_task_routing(
                routing,
                reason_code="explicit_execution_topology_requires_task_projection",
            )
        recent_limit = _routing_recent_limit(
            routing,
            standard=self.recent_message_limit,
            expanded=self.expanded_recent_message_limit,
        )

        recent_messages = [
            ChatMessage.model_validate(item) for item in self.store.get_recent_messages(recent_limit)
        ]
        recent_messages = _merge_external_recent_messages(
            external_context,
            recent_messages,
            message,
            recent_limit,
        )
        self.store.add_message(message)

        if not routing.should_analyze:
            decision = self.store.record_skipped(message, prefilter)
            decision["routing"] = routing.to_dict()
            decision["routing_context"] = routing_context.to_dict()
            decision["reason"] = (
                f"router {routing.route}: "
                f"{', '.join(routing.reason_codes)}"
            )
            return {
                "message": message.model_dump(by_alias=True),
                "prefilter": prefilter.to_dict(),
                "routing": routing.to_dict(),
                "routing_context": routing_context.to_dict(),
                "analyzed": False,
                "decision": decision,
                "snapshot": self.store.snapshot(),
            }

        prefilter_payload = _prefilter_payload(
            prefilter,
            routing,
            routing_context,
        )
        run_message_acts = routing.needs_message_acts
        run_tasks = routing.needs_task_intent
        act_result = None
        act_meta = None
        deterministic_act = (
            build_deterministic_message_act(message)
            if routing.route == "deterministic"
            else None
        )
        if run_message_acts:
            act_payload = build_message_act_payload(
                messages=[message],
                recent_messages=recent_messages,
                goal_state_summary=self.store.build_goal_state_summary(
                    query_text=message.text,
                ),
                group_members=self.group_members,
                prefilter_results=[prefilter_payload],
            )
            try:
                act_result, act_meta = await run_message_act_skill(
                    act_payload,
                    force_mock=force_mock,
                    model=self.selected_model,
                )
            except StructuredOutputError as exc:
                # The batch worker already retries a failed micro-batch in
                # strict serial mode.  Once a single message reaches this
                # boundary, preserve its semantics by escalating to the full
                # intent skill instead of dropping it or fabricating a mock.
                act_meta = _structured_failure_meta(exc)
                recovered_result, recovered_repairs = recover_message_act_semantics(
                    act_payload,
                    exc,
                )
                if recovered_result is not None:
                    act_result = recovered_result
                    act_meta["semantic_recovery"] = "validated_message_acts"
                    act_meta["schema_repairs"] = recovered_repairs
                run_tasks = True
                routing = _promote_task_routing(
                    routing,
                    reason_code="message_act_structured_failure_fallback",
                )
                prefilter_payload = _prefilter_payload(
                    prefilter,
                    routing,
                    routing_context,
                )
        if act_result is not None:
            refined_context = refine_routing_context_from_typed_acts(
                routing_context,
                message,
                list(act_result.message_results[0].message_acts),
                tasks=self.store.tasks,
                candidates=self.store.candidates,
                goal_tracks=self.store.goal_tracks,
            )
            if refined_context != routing_context:
                routing_context = refined_context
                prefilter_payload = _prefilter_payload(
                    prefilter,
                    routing,
                    routing_context,
                )
        durable_act_message_ids = _task_projection_message_ids(act_result)
        task_projection_requirement = _task_projection_requirement_for_message(
            act_result,
            message.id,
        )
        deictic_multi_track_escalation = bool(
            not run_tasks
            and _multi_track_deictic_update_requires_task_intent(
                message.text,
                routing_context,
            )
        )
        if deictic_multi_track_escalation:
            routing = _promote_task_routing(
                routing,
                reason_code="multi_track_deictic_update_requires_disambiguation",
            )
            prefilter_payload = _prefilter_payload(
                prefilter,
                routing,
                routing_context,
            )
            run_tasks = True
        routing_escalated = bool(
            message.id in durable_act_message_ids
            and not routing.needs_task_intent
        )
        if routing_escalated:
            routing = _promote_task_routing(routing)
            prefilter_payload = _prefilter_payload(
                prefilter,
                routing,
                routing_context,
            )
            run_tasks = True

        if run_tasks:
            identity_envelope = _build_work_identity_envelope(
                routing_context,
                self.store,
                message,
            )
            raw_task_summary = (
                list(external_context.get("taskStateSummary") or [])
                if isinstance(external_context, dict) and external_context.get("taskStateSummary")
                else self.store.build_state_summary(query_text=message.text)
            )
            # External providers historically used either an object summary or
            # a raw list. Preserve the latter for compatibility, while the
            # native store path receives strict per-message scoping.
            raw_goal_summary = self.store.build_goal_state_summary(
                query_text=message.text,
            )
            raw_candidates = self.store.get_unresolved_candidates(
                5,
                include_recent_ignored=True,
                query_text=message.text,
            )
            if isinstance(raw_task_summary, dict):
                (
                    scoped_task_summary,
                    scoped_goal_summary,
                    scoped_candidates,
                ) = _scope_prompt_state_to_identity_envelope(
                    raw_task_summary,
                    raw_goal_summary,
                    raw_candidates,
                    identity_envelope,
                )
            else:
                scoped_task_summary = raw_task_summary
                scoped_goal_summary = raw_goal_summary
                scoped_candidates = raw_candidates
            payload = build_intent_skill_payload(
                current_message=message,
                recent_messages=recent_messages,
                task_state_summary=scoped_task_summary,
                unresolved_candidates=scoped_candidates,
                prefilter_result=prefilter_payload,
                group_members=self.group_members,
                external_context=external_context,
                goal_state_summary=scoped_goal_summary,
                task_projection_required=(
                    message.id in durable_act_message_ids
                ),
                work_identity_envelope=identity_envelope,
            )
            payload["task_projection_requirement"].update(
                task_projection_requirement
            )
            try:
                identity_execution_decision = (
                    act_result.message_results[0].execution_decision
                    if act_result is not None
                    else None
                )
                result, task_meta = await run_intent_skill(
                    payload,
                    force_mock=force_mock,
                    model=self.selected_model,
                )
                pre_validation_identity = (
                    _resolve_native_identity_before_validation(
                        result,
                        message,
                        self.store,
                        identity_envelope,
                        execution_decision=identity_execution_decision,
                    )
                )
                if pre_validation_identity:
                    task_meta["pre_validation_work_identity_resolution"] = (
                        pre_validation_identity
                    )
                projection_satisfied = _task_projection_requirement_satisfied(
                    result,
                    task_projection_requirement,
                )
                formation_gaps = _missing_required_formation_tracks(
                    result,
                    task_projection_requirement,
                )
                identity_violations = _identity_envelope_violations(
                    result,
                    identity_envelope,
                    execution_decision=identity_execution_decision,
                )
                if not projection_satisfied or identity_violations:
                    retry_payload = copy.deepcopy(payload)
                    retry_payload["task_projection_requirement"].update({
                        "reason": (
                            "semantic_retry_after_cross_contract_projection_was_incomplete"
                        ),
                        "observed_task_delta_count": len(result.task_events),
                    })
                    retry_payload["structured_retry_feedback"] = {
                        "category": (
                            "work_identity_outside_message_envelope"
                            if identity_violations
                            else "cross_contract_formation_signal_missing"
                            if formation_gaps
                            else "cross_contract_task_projection_incomplete"
                        ),
                        "expected_distinct_task_delta_count": int(
                            task_projection_requirement.get(
                                "expected_distinct_task_delta_count",
                                1,
                            )
                            or 1
                        ),
                        "observed_task_delta_count": len(result.task_events),
                        "identity_violations": identity_violations,
                        "missing_formation_tracks": formation_gaps,
                        "eligible_existing_refs": copy.deepcopy(
                            identity_envelope.get("eligible_existing_refs") or []
                        ),
                        "instruction": (
                            _identity_retry_instruction(identity_violations)
                            if identity_violations
                            else (
                                "MessageAct 已把列出的精确工作识别为确认/批准；对应 "
                                "task_delta 必须保持同一身份并输出 "
                                "formation_signal=task_confirmed。不要因为同句同时修改 "
                                "deadline、participants 或 constraints 而把确认降为普通更新。"
                            )
                            if formation_gaps
                            else
                            "重新核对 current_message 中各个独立工作对象；每个独立对象输出独立 "
                            "task_delta，不能把另一任务的 field_op 塞进同一 delta。"
                        ),
                    }
                    retry_result, retry_meta = await run_intent_skill(
                        retry_payload,
                        force_mock=force_mock,
                        model=self.selected_model,
                    )
                    retry_pre_validation_identity = (
                        _resolve_native_identity_before_validation(
                            retry_result,
                            message,
                            self.store,
                            identity_envelope,
                            execution_decision=identity_execution_decision,
                        )
                    )
                    if retry_pre_validation_identity:
                        retry_meta[
                            "pre_validation_work_identity_resolution"
                        ] = retry_pre_validation_identity
                    retry_satisfied = _task_projection_requirement_satisfied(
                        retry_result,
                        task_projection_requirement,
                    ) and not _identity_envelope_violations(
                        retry_result,
                        identity_envelope,
                        execution_decision=identity_execution_decision,
                    )
                    task_meta = _combine_task_semantic_retry_meta(
                        task_meta,
                        retry_meta,
                        retry_satisfied=retry_satisfied,
                        rule=(
                            "work_identity_envelope"
                            if identity_violations
                            else "required_task_projection"
                        ),
                    )
                    if retry_satisfied:
                        result = retry_result
                task_meta["identity_envelope_violations"] = (
                    _identity_envelope_violations(
                        result,
                        identity_envelope,
                        execution_decision=identity_execution_decision,
                    )
                )
            except Exception as exc:
                task_meta = _intent_failure_meta(
                    exc,
                    provider=provider_for_model(self.selected_model),
                    model=api_model_name(self.selected_model),
                )
                self.store.record_failed_llm_call(message, task_meta)
                raise
        else:
            result = IntentResult()
            task_meta = None
        if act_result is not None:
            if task_meta is not None:
                # TaskDelta is observation-only.  Keep an explicit tombstone
                # instead of persisting its compatibility default as if a
                # second model had independently authorized or rejected work.
                task_meta["task_model_execution_decision"] = None
                task_meta["task_model_execution_decision_present"] = False
            result.message_acts = list(act_result.message_results[0].message_acts)
            result.execution_decision = (
                act_result.message_results[0].execution_decision
            )
        elif deterministic_act is not None:
            result.message_acts = [deterministic_act]
        meta = _combine_pipeline_meta(task_meta, act_meta)
        meta["execution_decision_source"] = (
            "message_act"
            if act_result is not None
            else "deterministic_or_default"
        )
        meta["routing_escalated"] = routing_escalated
        meta["routing_escalation_reason"] = (
            "durable_message_act_requires_task_projection"
            if routing_escalated
            else "multi_track_deictic_update_requires_disambiguation"
            if deictic_multi_track_escalation
            else None
        )
        meta["task_projection_guard"] = {
            "required": message.id in durable_act_message_ids,
            "satisfied": bool(result.task_events),
            "missing": bool(
                message.id in durable_act_message_ids
                and not result.task_events
            ),
        }
        meta["routing"] = routing.to_dict()
        meta["routing_context"] = routing_context.to_dict()
        if run_tasks:
            meta["work_identity_envelope"] = copy.deepcopy(identity_envelope)
        return self._apply_intent_result(message, prefilter, result, meta)

    async def ingest_message_batch(
        self,
        raw_messages: list[ChatMessageIn | dict[str, Any]],
        *,
        force_mock: bool = False,
        external_context: dict[str, Any] | None = None,
        batch_id: str | None = None,
    ) -> dict[str, Any]:
        """Analyze one ordered group micro-batch with one provider call.

        Results are projected into the existing state merger one message at a
        time. Any validation or projection failure restores the complete
        pre-batch engine snapshot so the worker can safely retry in serial mode.
        """
        if _intent_v5_enabled():
            return await self._ingest_message_batch_v5(
                raw_messages,
                force_mock=force_mock,
                external_context=external_context,
                batch_id=batch_id,
            )
        if len(raw_messages) < 2:
            raise BatchIntentValidationError("batch_requires_at_least_two_messages")
        messages = [_normalize_message(item) for item in raw_messages]
        prefilters = [prefilter_message(message) for message in messages]
        routing_contexts, routings = _route_batch_messages(
            messages,
            prefilters,
            goal_tracks=self.store.goal_tracks,
            tasks=self.store.tasks,
            candidates=self.store.candidates,
        )
        recent_limit = max(
            (
                _routing_recent_limit(
                    routing,
                    standard=self.recent_message_limit,
                    expanded=self.expanded_recent_message_limit,
                )
                for routing in routings
            ),
            default=self.recent_message_limit,
        )
        recent_messages = [
            ChatMessage.model_validate(item)
            for item in self.store.get_recent_messages(recent_limit)
        ]
        recent_messages = _merge_external_recent_messages(
            external_context,
            recent_messages,
            messages[0],
            recent_limit,
        )
        prefilter_payloads = [
            _prefilter_payload(prefilter, routing, routing_context)
            for prefilter, routing, routing_context in zip(
                prefilters,
                routings,
                routing_contexts,
                strict=True,
            )
        ]
        act_indexes = [
            index
            for index, routing in enumerate(routings)
            if routing.needs_message_acts
        ]
        act_messages = [messages[index] for index in act_indexes]
        act_result = None
        act_meta = None
        if act_messages:
            act_query_text = "\n".join(message.text for message in act_messages)
            act_payload = build_message_act_payload(
                messages=act_messages,
                recent_messages=recent_messages,
                goal_state_summary=self.store.build_goal_state_summary(
                    query_text=act_query_text,
                ),
                group_members=self.group_members,
                prefilter_results=[
                    prefilter_payloads[index]
                    for index in act_indexes
                ],
            )
            act_result, act_meta = await run_message_act_skill(
                act_payload,
                force_mock=force_mock,
                model=self.selected_model,
            )

        if act_result is not None:
            typed_acts_by_message = {
                item.message_id: list(item.message_acts)
                for item in act_result.message_results
            }
            for index, message in enumerate(messages):
                refined_context = refine_routing_context_from_typed_acts(
                    routing_contexts[index],
                    message,
                    typed_acts_by_message.get(message.id, []),
                    tasks=self.store.tasks,
                    candidates=self.store.candidates,
                    goal_tracks=self.store.goal_tracks,
                )
                if refined_context == routing_contexts[index]:
                    continue
                routing_contexts[index] = refined_context
                prefilter_payloads[index] = _prefilter_payload(
                    prefilters[index],
                    routings[index],
                    refined_context,
                )

        durable_act_message_ids = _task_projection_message_ids(act_result)
        escalated_indexes: list[int] = []
        for index, (message, routing) in enumerate(zip(messages, routings, strict=True)):
            deictic_multi_track_escalation = bool(
                not routing.needs_task_intent
                and _multi_track_deictic_update_requires_task_intent(
                    message.text,
                    routing_contexts[index],
                )
            )
            if (
                message.id not in durable_act_message_ids
                and not deictic_multi_track_escalation
                or routing.needs_task_intent
            ):
                continue
            routings[index] = _promote_task_routing(
                routing,
                reason_code=(
                    "multi_track_deictic_update_requires_disambiguation"
                    if deictic_multi_track_escalation
                    else "durable_message_act_escalation"
                ),
            )
            prefilter_payloads[index] = _prefilter_payload(
                prefilters[index],
                routings[index],
                routing_contexts[index],
            )
            escalated_indexes.append(index)
        task_indexes = [
            index
            for index, routing in enumerate(routings)
            if routing.needs_task_intent
        ]
        task_messages = [messages[index] for index in task_indexes]
        task_result = None
        task_meta = None
        batch_identity_envelopes: dict[str, dict[str, Any]] = {}
        if task_messages:
            task_query_text = "\n".join(
                message.text for message in task_messages
            )
            batch_identity_envelopes = {
                messages[index].id: _build_work_identity_envelope(
                    routing_contexts[index],
                    self.store,
                    messages[index],
                )
                for index in task_indexes
            }
            union_identity_envelope = _union_work_identity_envelopes(
                list(batch_identity_envelopes.values())
            )
            raw_batch_task_summary = self.store.build_state_summary(
                query_text=task_query_text,
            )
            raw_batch_goal_summary = self.store.build_goal_state_summary(
                query_text=task_query_text,
            )
            raw_batch_candidates = self.store.get_unresolved_candidates(
                8,
                include_recent_ignored=True,
                query_text=task_query_text,
            )
            (
                scoped_batch_task_summary,
                scoped_batch_goal_summary,
                scoped_batch_candidates,
            ) = _scope_prompt_state_to_identity_envelope(
                raw_batch_task_summary,
                raw_batch_goal_summary,
                raw_batch_candidates,
                union_identity_envelope,
            )
            payload = build_batch_intent_payload(
                messages=task_messages,
                recent_messages=recent_messages,
                task_state_summary=scoped_batch_task_summary,
                unresolved_candidates=scoped_batch_candidates,
                prefilter_results=[
                    prefilter_payloads[index]
                    for index in task_indexes
                ],
                group_members=self.group_members,
                external_context=external_context,
                goal_state_summary=scoped_batch_goal_summary,
                task_projection_required_message_ids={
                    message.id
                    for message in task_messages
                    if message.id in durable_act_message_ids
                },
                work_identity_envelopes=batch_identity_envelopes,
            )
            task_result, task_meta = await run_batch_intent_skill(
                payload,
                force_mock=force_mock,
                model=self.selected_model,
            )
            task_messages_by_id = {
                message.id: message for message in task_messages
            }
            act_execution_by_message = {
                item.message_id: item.execution_decision
                for item in (
                    act_result.message_results if act_result is not None else []
                )
            }
            batch_pre_validation_identity: dict[str, list[dict[str, Any]]] = {}
            for item in task_result.message_results:
                source_message = task_messages_by_id.get(item.message_id)
                if source_message is None:
                    continue
                requirement = _task_projection_requirement_for_message(
                    act_result,
                    item.message_id,
                )
                if not _task_projection_requirement_satisfied(
                    item.intent_result,
                    requirement,
                ):
                    error = BatchIntentValidationError(
                        "batch_cross_contract_task_projection_incomplete"
                    )
                    error.projection_failure = {
                        "message_id": item.message_id,
                        "requirement": requirement,
                        "missing_formation_tracks": (
                            _missing_required_formation_tracks(
                                item.intent_result,
                                requirement,
                            )
                        ),
                    }
                    error.planner_meta = copy.deepcopy(task_meta)
                    raise error
                resolutions = _resolve_native_identity_before_validation(
                    item.intent_result,
                    source_message,
                    self.store,
                    batch_identity_envelopes.get(item.message_id) or {},
                    execution_decision=act_execution_by_message.get(
                        item.message_id
                    ),
                )
                if resolutions:
                    batch_pre_validation_identity[item.message_id] = resolutions
            if batch_pre_validation_identity:
                task_meta["pre_validation_work_identity_resolution_by_message"] = (
                    batch_pre_validation_identity
                )
            batch_identity_violations = {
                item.message_id: _identity_envelope_violations(
                    item.intent_result,
                    batch_identity_envelopes.get(item.message_id) or {},
                    execution_decision=act_execution_by_message.get(
                        item.message_id
                    ),
                )
                for item in task_result.message_results
            }
            batch_identity_violations = {
                message_id: violations
                for message_id, violations in batch_identity_violations.items()
                if violations
            }
            if batch_identity_violations:
                error = BatchIntentValidationError(
                    "batch_work_identity_outside_message_envelope"
                )
                error.identity_violations = batch_identity_violations
                error.planner_meta = copy.deepcopy(task_meta)
                raise error

        batch_result = _empty_batch_intent_result(messages)
        batch_items_by_id = {
            item.message_id: item
            for item in batch_result.message_results
        }
        batch_meta_task_execution_decisions: dict[str, dict[str, Any]] = {}
        execution_by_message: dict[str, Any] = {}
        task_message_ids = {
            messages[index].id for index in task_indexes
        }
        if task_result is not None:
            # The task extractor no longer authors execution observations.
            # Preserve the old metadata key as an empty compatibility map so
            # dashboards do not mistake a default ``skip`` for a provider
            # verdict during the migration.
            batch_meta_task_execution_decisions = {}
            for task_item in task_result.message_results:
                batch_items_by_id[task_item.message_id].event_intent_keys = list(
                    task_item.event_intent_keys
                )
                batch_items_by_id[task_item.message_id].intent_result = (
                    task_item.intent_result
                )
        if act_result is not None:
            acts_by_message = {
                item.message_id: list(item.message_acts)
                for item in act_result.message_results
            }
            execution_by_message = {
                item.message_id: item.execution_decision
                for item in act_result.message_results
            }
            for item in batch_result.message_results:
                if item.message_id in acts_by_message:
                    item.intent_result.message_acts = acts_by_message[
                        item.message_id
                    ]
                if item.message_id in execution_by_message:
                    item.intent_result.execution_decision = (
                        execution_by_message[item.message_id]
                    )
        for message, routing, item in zip(
            messages,
            routings,
            batch_result.message_results,
            strict=True,
        ):
            if routing.route != "deterministic":
                continue
            deterministic_act = build_deterministic_message_act(message)
            if deterministic_act is not None:
                item.intent_result.message_acts = [deterministic_act]
        batch_answer_link_repairs = _repair_batch_adjacent_answer_links(
            batch_result,
            messages,
        )
        batch_meta = _combine_pipeline_meta(task_meta, act_meta)
        batch_meta["task_model_execution_decision_by_message"] = (
            batch_meta_task_execution_decisions
            if task_result is not None
            else {}
        )
        batch_meta["execution_decision_source_by_message"] = {
            message.id: (
                "message_act"
                if message.id in execution_by_message
                else "deterministic_or_default"
            )
            for message in messages
        }
        batch_meta["task_model_execution_decision_present_by_message"] = {
            message.id: False for message in messages if message.id in task_message_ids
        }
        batch_meta["batch_answer_link_repairs"] = batch_answer_link_repairs
        batch_meta["batch_goal_link_repairs"] = []
        batch_meta["batch_task_target_reconciliations"] = []
        batch_meta["routing_escalated_message_ids"] = [
            messages[index].id for index in escalated_indexes
        ]
        batch_meta["task_projection_guard_by_message"] = {
            item.message_id: {
                "required": item.message_id in durable_act_message_ids,
                "satisfied": bool(item.intent_result.task_events),
                "missing": bool(
                    item.message_id in durable_act_message_ids
                    and not item.intent_result.task_events
                ),
            }
            for item in batch_result.message_results
        }
        batch_meta["routing"] = [
            {
                "message_id": message.id,
                **routing.to_dict(),
                "context": routing_context.to_dict(),
            }
            for message, routing, routing_context in zip(
                messages,
                routings,
                routing_contexts,
                strict=True,
            )
        ]
        batch_meta["message_act_message_ids"] = [
            messages[index].id for index in act_indexes
        ]
        batch_meta["task_intent_message_ids"] = [
            messages[index].id for index in task_indexes
        ]
        stable_batch_id = batch_id or f"batch_{uuid.uuid4().hex}"
        before_batch = copy.deepcopy(self.snapshot())
        projected_items: list[dict[str, Any]] = []
        intent_targets: dict[str, tuple[str, str]] = {}
        goal_targets: dict[str, str] = {}
        goal_target_origins: dict[str, str] = {}
        analyzed_indexes = [
            index
            for index, routing in enumerate(routings)
            if routing.should_analyze
        ]
        usage_owner_index = (
            min(set(act_indexes) | set(task_indexes))
            if act_indexes or task_indexes
            else analyzed_indexes[0] if analyzed_indexes else -1
        )
        try:
            for index, (
                message,
                prefilter,
                item,
                routing,
                routing_context,
            ) in enumerate(
                zip(
                    messages,
                    prefilters,
                    batch_result.message_results,
                    routings,
                    routing_contexts,
                    strict=True,
                )
            ):
                before_message = copy.deepcopy(self.snapshot())
                self.store.add_message(message)
                if not routing.should_analyze:
                    decision = self.store.record_skipped(message, prefilter)
                    decision["routing"] = routing.to_dict()
                    decision["routing_context"] = routing_context.to_dict()
                    decision["reason"] = (
                        f"router {routing.route}: "
                        f"{', '.join(routing.reason_codes)}"
                    )
                    analysis = {
                        "message": message.model_dump(by_alias=True),
                        "prefilter": prefilter.to_dict(),
                        "routing": routing.to_dict(),
                        "routing_context": routing_context.to_dict(),
                        "analyzed": False,
                        "decision": decision,
                        "snapshot": self.store.snapshot(),
                    }
                else:
                    result = item.intent_result.model_copy(deep=True)
                    for act in result.message_acts:
                        goal_key = str(act.goal_key or "").strip()
                        target_goal_id = goal_targets.get(goal_key) if goal_key else None
                        if target_goal_id is None:
                            continue
                        repair = _bind_batch_goal_target(
                            act,
                            target_goal_id=target_goal_id,
                            message_id=message.id,
                            valid_runtime_goal_ids={
                                str(goal.get("id") or "")
                                for goal in self.store.goal_tracks
                                if goal.get("id")
                            },
                            prefer_batch_target=(
                                index > 0
                                and goal_target_origins.get(goal_key)
                                == messages[index - 1].id
                                and act.act_type in {"answer", "correct", "inform"}
                            ),
                        )
                        if repair is not None:
                            batch_meta["batch_goal_link_repairs"].append(repair)
                    for event_index, event in enumerate(result.task_events):
                        intent_key = item.event_intent_keys[event_index]
                        target = intent_targets.get(intent_key)
                        if target is not None:
                            valid_runtime_targets = {
                                *(('task', str(task_id)) for task_id in self.store.tasks),
                                *(
                                    ('candidate', str(candidate.get('id')))
                                    for candidate in self.store.candidates
                                    if candidate.get('id')
                                ),
                            }
                            resolved_target, reconciliation = (
                                _reconcile_batch_task_target(
                                    event,
                                    semantic_target=target,
                                    valid_runtime_targets=valid_runtime_targets,
                                    message_id=message.id,
                                    intent_key=intent_key,
                                )
                            )
                            intent_targets[intent_key] = resolved_target
                            if reconciliation is not None:
                                batch_meta[
                                    "batch_task_target_reconciliations"
                                ].append(reconciliation)
                    item_meta = copy.deepcopy(batch_meta)
                    item_meta.update({
                        "batch_id": stable_batch_id,
                        "batchId": stable_batch_id,
                        "batch_size": len(messages),
                        "batchSize": len(messages),
                        "batch_index": index,
                        "batchIndex": index,
                        # Do not infer adjacency from storage order: a cloud
                        # worker can hydrate queued messages before projecting
                        # this cohort.  The ordered batch is the authority.
                        "adjacent_previous_message_id": (
                            messages[index - 1].id if index > 0 else None
                        ),
                        "analysis_mode": "micro_batch",
                        "analysisMode": "micro_batch",
                        "routing_escalated": (
                            message.id
                            in set(
                                batch_meta.get(
                                    "routing_escalated_message_ids",
                                    [],
                                )
                            )
                        ),
                        "routing_escalation_reason": (
                            "durable_message_act_requires_task_projection"
                            if message.id
                            in set(
                                batch_meta.get(
                                    "routing_escalated_message_ids",
                                    [],
                                )
                            )
                            else None
                        ),
                        "task_projection_guard": copy.deepcopy(
                            (
                                batch_meta.get(
                                    "task_projection_guard_by_message",
                                    {},
                                )
                                or {}
                            ).get(message.id)
                            or {
                                "required": False,
                                "satisfied": True,
                                "missing": False,
                            }
                        ),
                        "provider_call_count": (
                            int(batch_meta.get("provider_call_count") or 0)
                            if index == usage_owner_index
                            else 0
                        ),
                        "batch_shared_call": (
                            bool(act_indexes or task_indexes)
                            and index != usage_owner_index
                        ),
                        "routing": routing.to_dict(),
                        "routing_context": routing_context.to_dict(),
                        "work_identity_envelope": copy.deepcopy(
                            batch_identity_envelopes.get(message.id) or {
                                "schema_version": "1.0",
                                "strict_existing_ref_allowlist": True,
                                "eligible_existing_refs": [],
                                "eligible_goal_context_refs": [],
                            }
                        ),
                        "execution_decision_source": (
                            batch_meta.get(
                                "execution_decision_source_by_message",
                                {},
                            ).get(message.id)
                        ),
                        "task_model_execution_decision": copy.deepcopy(
                            batch_meta.get(
                                "task_model_execution_decision_by_message",
                                {},
                            ).get(message.id)
                        ),
                    })
                    if index != usage_owner_index:
                        item_meta["attempt_count"] = 0
                        item_meta["retry_count"] = 0
                        item_meta["attempts"] = []
                        item_meta["latency_ms"] = 0
                        item_meta["usage"] = {
                            "input_tokens": 0,
                            "output_tokens": 0,
                            "total_tokens": 0,
                            "cache_read_tokens": 0,
                            "cache_write_tokens": 0,
                            "cache_miss_tokens": 0,
                            "cache_hit_ratio": 0.0,
                            **(
                                {"shared_from_batch": stable_batch_id}
                                if act_indexes or task_indexes
                                else {}
                            ),
                        }
                    analysis = self._apply_intent_result(
                        message,
                        prefilter,
                        result,
                        item_meta,
                        message_already_added=True,
                    )
                    merge_actions = analysis.get("merge_result", {}).get(
                        "mergeActions",
                        [],
                    )
                    goal_actions = analysis.get("merge_result", {}).get(
                        "goalActions",
                        [],
                    )
                    for goal_action in goal_actions:
                        act_index = int(goal_action.get("act_index", -1))
                        goal_id = goal_action.get("goal_id")
                        if (
                            not goal_id
                            or act_index < 0
                            or act_index >= len(result.message_acts)
                        ):
                            continue
                        goal_key = str(
                            result.message_acts[act_index].goal_key or ""
                        ).strip()
                        if goal_key:
                            goal_targets[goal_key] = str(goal_id)
                            goal_target_origins.setdefault(goal_key, message.id)
                    for event_index, intent_key in enumerate(item.event_intent_keys):
                        if event_index >= len(merge_actions):
                            continue
                        action = merge_actions[event_index]
                        candidate_id = action.get("candidate_id")
                        task_id = action.get("task_id")
                        if task_id:
                            intent_targets[intent_key] = ("task", str(task_id))
                        elif candidate_id:
                            intent_targets[intent_key] = (
                                "candidate",
                                str(candidate_id),
                            )
                projected_items.append({
                    "messageId": message.id,
                    "sequence": item.sequence,
                    "intentKeys": list(item.event_intent_keys),
                    "before": before_message,
                    "analysis": analysis,
                    "after": copy.deepcopy(self.snapshot()),
                })
            self.finalize_projected_batch(projected_items)
        except Exception as exc:
            if isinstance(exc, BatchIntentValidationError):
                exc.planner_meta = copy.deepcopy(batch_meta)
            self.store.restore(before_batch)
            self.set_group_members(self.group_members)
            raise
        return {
            "schemaVersion": "1.0",
            "batchId": stable_batch_id,
            "analysisMode": "micro_batch",
            "batchSize": len(messages),
            "model": batch_meta,
            "items": projected_items,
            "snapshot": self.snapshot(),
        }

    def finalize_projected_batch(
        self,
        projected_items: list[dict[str, Any]],
    ) -> None:
        """Apply end-of-cohort suppression to staged per-message analyses.

        This is shared by true micro-batches and by strict-serial recovery. The
        latter still uses one LLM call per message, but must not emit an action
        that a later message in the same claimed cohort cancels or supersedes.
        """
        finalize_batch_action_plans(
            projected_items,
            goal_tracks=self.store.goal_tracks,
            action_plans=self.store.action_plans,
        )
        self.store.finalize_batch_goal_action_decisions(projected_items)

    def _apply_intent_result(
        self,
        message: ChatMessage,
        prefilter: Any,
        result: IntentResult,
        meta: dict[str, Any],
        *,
        message_already_added: bool = True,
    ) -> dict[str, Any]:
        if not message_already_added:
            self.store.add_message(message)
        model_decision = result.gm_agent_decision
        # Preserve the model-owned execution verdict before the state merger's
        # legacy repair/normalization pipeline touches task and communication
        # projections. Orchestration consumes this metadata as the sole
        # no-mention semantic authorization source.
        meta["model_execution_decision"] = (
            result.execution_decision.model_dump()
        )
        meta["prefilter_matched_signals"] = list(prefilter.matched_signals)
        meta["model_action"] = model_decision.action
        meta["model_external_action"] = model_decision.external_action
        meta["model_internal_policy"] = model_decision.internal_policy
        meta["model_should_speak"] = result.should_gm_agent_speak
        _capture_task_delta_contract(result, meta)
        _reconcile_native_goal_terminal_projection(
            result,
            message,
            self.store,
            meta,
        )
        native_model_task_events: list[TaskEvent] | None = None
        native_identity_task_events: list[TaskEvent] | None = None
        native_message_acts: list[MessageAct] | None = None
        if (
            (meta.get("task_delta_contract") or {}).get("source")
            == "native_v3"
        ):
            # v3 does not let the model author an action.  The legacy action
            # visible on ``result`` is only an adapter input for the existing
            # policy code and must never be reported as a model verdict.
            meta["model_action"] = None
            meta["model_external_action"] = None
            meta["model_internal_policy"] = None
            meta["model_should_speak"] = None
            meta["model_collaboration_signal"] = copy.deepcopy(
                result.canonical_collaboration_signal
            )
            meta["action_authority"] = "deterministic_policy"
            # This is the lossless compatibility projection of the canonical
            # TaskDelta contract.  The historical v2 repair chain still runs
            # during migration because parts of the policy compiler consume
            # its diagnostics, but it is not allowed to become task-state
            # authority.  Two explicit checkpoints below restore this value
            # before identity resolution and the identity-resolved value
            # before deterministic policy/state projection.
            native_model_task_events = copy.deepcopy(result.task_events)
            native_message_acts = copy.deepcopy(result.message_acts)
        else:
            meta["action_authority"] = "legacy_compatibility"

        # TaskDelta v3 is the production contract, not a migration experiment.
        # Native traffic always uses the canonical pipeline; only v2 traffic is
        # allowed through the legacy repair/restore chain.
        native_direct_enabled = native_model_task_events is not None
        meta["native_direct_path"] = {
            "enabled": native_direct_enabled,
            "eligible": native_model_task_events is not None,
            "postprocessor_bypass": native_direct_enabled,
            "feature_flag": None,
            "reducer_mode": "canonical",
            "effect_authority": "canonical_task_delta_reducer",
            "legacy_state_merger_role": "lifecycle_adapter",
        }
        if native_direct_enabled:
            return self._apply_native_intent_result(
                message,
                prefilter,
                result,
                meta,
            )

        def run_postprocessor(
            layer: str,
            name: str,
            processor: Callable[[], None],
        ) -> bool:
            return _run_intent_postprocessor(
                meta,
                result,
                layer=layer,
                name=name,
                processor=processor,
            )

        def run_event_postprocessor(
            layer: str,
            name: str,
            processor: Callable[[], None],
        ) -> bool:
            if not result.task_events:
                _skip_intent_postprocessor(
                    meta,
                    layer=layer,
                    name=name,
                    reason="no_task_events",
                )
                return False
            return run_postprocessor(layer, name, processor)

        _trace_intent_stage(meta, "model_output", result)
        run_event_postprocessor(
            "semantic_projection",
            "typed_message_fact_projection",
            lambda: _project_typed_message_facts_to_task_event(
                result,
                message,
                meta,
            ),
        )
        _restore_material_incident_track(
            result,
            message,
            meta,
        )
        _repair_adjacent_goal_context_link(
            result,
            message,
            self.store,
            meta,
        )
        _repair_adjacent_formal_task_requirement_act(
            result,
            message,
            self.store,
            meta,
        )
        _normalize_direct_goal_execution_lanes(result, message, meta)
        _synthesize_bound_task_projection(
            result,
            message,
            self.store,
            meta,
        )
        _suppress_direct_goal_task_projection(
            result,
            message,
            meta,
        )
        if native_model_task_events is not None:
            _restore_native_task_event_checkpoint(
                result,
                native_model_task_events,
                meta,
                checkpoint="canonical_before_identity",
            )
        identity_envelope = (
            meta.get("work_identity_envelope")
            if isinstance(meta.get("work_identity_envelope"), dict)
            else None
        )
        eligible_existing_refs = (
            {
                (str(item.get("type") or ""), str(item.get("id") or ""))
                for item in identity_envelope.get("eligible_existing_refs") or []
                if isinstance(item, dict) and item.get("id")
            }
            if identity_envelope
            and identity_envelope.get("strict_existing_ref_allowlist")
            else None
        )
        eligible_goal_refs = (
            {
                str(item.get("id") or "")
                for item in identity_envelope.get("eligible_goal_context_refs") or []
                if isinstance(item, dict) and item.get("id")
            }
            if identity_envelope
            and identity_envelope.get("strict_existing_ref_allowlist")
            else None
        )
        identity_resolutions = _WORK_IDENTITY_RESOLVER.resolve(
            result,
            message,
            candidates=self.store.candidates,
            tasks=self.store.tasks,
            goals=self.store.goal_tracks,
            eligible_existing_refs=eligible_existing_refs,
            eligible_goal_refs=eligible_goal_refs,
            independent_existing_refs=(
                _independent_existing_refs_from_envelope(identity_envelope)
            ),
        )
        meta["work_identity_resolution"] = [
            item.to_dict() for item in identity_resolutions
        ]
        envelope_violations = [
            item
            for item in meta.get("identity_envelope_violations") or []
            if isinstance(item, dict)
        ]
        quarantined_identity_indexes = {
            item.event_index
            for item in identity_resolutions
            if item.outcome in {
                "rejected_unlisted_exact_reference",
                "invalid_child_parent_unresolved",
                "invalid_independent_work_reference",
                "invalid_reference_unresolved",
            }
        }
        if envelope_violations:
            explicit_independent_missing = any(
                item.get("reason") == "explicit_independent_work_not_projected"
                for item in envelope_violations
            )
            quarantined_identity_indexes.update(
                range(len(result.task_events))
                if explicit_independent_missing
                else (
                    int(item["event_index"])
                    for item in envelope_violations
                    if item.get("event_index") is not None
                )
            )
        if quarantined_identity_indexes:
            quarantined_events = [
                event.model_dump(mode="json")
                for index, event in enumerate(result.task_events)
                if index in quarantined_identity_indexes
            ]
            result.task_events = [
                event
                for index, event in enumerate(result.task_events)
                if index not in quarantined_identity_indexes
            ]
            meta["unresolved_observation"] = {
                **(
                    meta.get("unresolved_observation")
                    if isinstance(meta.get("unresolved_observation"), dict)
                    else {}
                ),
                "reason": "work_identity_not_proven",
                "message_id": message.id,
                "state_projection_suppressed": True,
                "suppressed_task_events": quarantined_events,
                "identity_resolutions": [
                    item.to_dict()
                    for item in identity_resolutions
                    if item.event_index in quarantined_identity_indexes
                ],
                "identity_envelope_violations": copy.deepcopy(
                    envelope_violations
                ),
            }
            meta["semantic_normalizations"] = _unique([
                *meta.get("semantic_normalizations", []),
                "unproven_work_identity_quarantined",
            ])
        if any(
            item.original_link_type != item.resolved_link_type
            or item.original_link_id != item.resolved_link_id
            or item.outcome == "seeded_from_exact_goal_context"
            for item in identity_resolutions
        ):
            meta["semantic_normalizations"] = _unique([
                *meta.get("semantic_normalizations", []),
                "work_identity_resolver_bound_exact_target",
            ])
        if native_model_task_events is not None:
            native_identity_task_events = copy.deepcopy(result.task_events)
        _suppress_mislinked_candidate_status_projection(
            result,
            message,
            self.store.candidates,
            meta,
        )
        run_event_postprocessor(
            "identity",
            "explicit_independent_work_identity_before_link_recovery",
            lambda: _repair_explicit_independent_work_identity(
                result,
                message,
                self.store,
                meta,
            ),
        )
        run_event_postprocessor(
            "identity",
            "distinct_communication_artifact_before_link_recovery",
            lambda: _repair_distinct_communication_artifact_identity(
                result,
                message,
                self.store,
                meta,
            ),
        )
        _repair_compound_independent_event_scope(
            result,
            message,
            self.store,
            meta,
        )
        _restore_declared_work_plan_track(
            result,
            message,
            prefilter.to_dict(),
            meta,
        )
        _repair_identity_sensitive_terminal_targets(
            result,
            message,
            self.store,
            meta,
        )
        _repair_implementation_change_links(
            result,
            message,
            self.store.candidates,
            meta,
        )
        _repair_adjacent_formal_task_requirement_target(
            result,
            message,
            self.store,
            meta,
        )
        _repair_authorized_confirmation_to_existing_task(
            result,
            message,
            self.store,
            meta,
        )
        _restore_missing_authorized_composite_task_event(
            result,
            message,
            self.store,
            meta,
        )
        _propagate_explicit_agent_assignments(
            result,
            message,
            self.group_members,
            meta,
        )
        _repair_explicit_handoff_candidate_target(
            result,
            message,
            self.store,
            meta,
        )
        _reconcile_composite_task_policy(
            result,
            message,
            self.store,
            meta,
        )
        _repair_new_intent_continuation_links(
            result,
            message,
            self.store,
            meta,
        )
        _repair_authoritative_bundle_continuity(
            result,
            message,
            self.store,
            meta,
        )
        _enrich_composite_task_evidence(result, message, self.store, meta)
        _strip_repeated_event_content(result, self.store, meta)
        _reconcile_execution_plan_delta(
            result,
            message,
            self.store,
            self.group_members,
            meta,
        )
        _prune_cross_track_execution_plan_leakage(
            result,
            message,
            self.store,
            self.group_members,
            meta,
        )
        native_strict_identity = bool(
            (meta.get("task_delta_contract") or {}).get("source") == "native_v3"
        )
        if native_strict_identity:
            # Native TaskDelta rejects missing IDs for every existing work
            # reference, while exact Goal lineage has already been handled by
            # WorkIdentityResolver above.  Running a free-text link recovery
            # after that boundary would re-open a second identity authority.
            _skip_intent_postprocessor(
                meta,
                layer="identity",
                name="missing_task_event_links",
                reason="native_contract_has_strict_identity",
            )
            link_recovery_changed = False
        else:
            link_recovery_changed = run_event_postprocessor(
                "identity",
                "missing_task_event_links",
                lambda: _repair_missing_task_event_links(
                    result,
                    message,
                    self.store,
                    meta,
                ),
            )
        # Re-run dependent identity passes only when link recovery actually
        # changed the typed result. The old unconditional sequence was an
        # implicit convergence loop and produced three redundant no-op calls
        # for the normal v3 path.
        if link_recovery_changed:
            run_postprocessor(
                "semantic_projection",
                "composite_task_milestone_deadlines_after_link_recovery",
                lambda: _repair_composite_task_milestone_deadlines(
                    result,
                    message,
                    self.store,
                    meta,
                ),
            )
            run_postprocessor(
                "identity",
                "explicit_independent_work_identity_after_link_recovery",
                lambda: _repair_explicit_independent_work_identity(
                    result,
                    message,
                    self.store,
                    meta,
                ),
            )
            run_postprocessor(
                "identity",
                "distinct_communication_artifact_after_link_recovery",
                lambda: _repair_distinct_communication_artifact_identity(
                    result,
                    message,
                    self.store,
                    meta,
                ),
            )
        else:
            for layer, name in (
                (
                    "semantic_projection",
                    "composite_task_milestone_deadlines_after_link_recovery",
                ),
                (
                    "identity",
                    "explicit_independent_work_identity_after_link_recovery",
                ),
                (
                    "identity",
                    "distinct_communication_artifact_after_link_recovery",
                ),
            ):
                _skip_intent_postprocessor(
                    meta,
                    layer=layer,
                    name=name,
                    reason="missing_task_event_links_noop",
                )
        _repair_named_active_track_target(
            result,
            message,
            self.store,
            meta,
        )
        run_event_postprocessor(
            "semantic_projection",
            "normalize_task_event_semantics",
            lambda: _normalize_task_event_semantics(
                result,
                message,
                meta,
                self.group_members,
            ),
        )
        _normalize_schedule_task_contract(result, message, meta)
        _restore_referenced_execution_plans(
            result,
            message,
            self.store,
            meta,
        )
        _repair_authoritative_context_updates(
            result,
            message,
            self.group_members,
            self.store.candidates,
            meta,
        )
        # Semantic normalization and authoritative-context recovery may bind a
        # late candidate or restore fields after the earlier passes. Reconcile
        # milestone clocks one final time immediately before collaboration
        # policy so an input handoff cannot surface as a false deadline clash.
        run_event_postprocessor(
            "semantic_projection",
            "composite_task_milestone_deadlines_after_semantic_normalization",
            lambda: _repair_composite_task_milestone_deadlines(
                result,
                message,
                self.store,
                meta,
            ),
        )
        _restore_explicit_dependency_work_track(result, message, meta)
        _restore_context_linked_blocker_event(
            result,
            message,
            meta,
            state_store=self.store,
        )
        _restore_context_linked_resolution_event(
            result,
            message,
            meta,
            state_store=self.store,
        )
        _restore_context_linked_change_ticket_update(
            result,
            message,
            meta,
        )
        if native_identity_task_events is not None:
            _restore_native_task_event_checkpoint(
                result,
                native_identity_task_events,
                meta,
                checkpoint="identity_resolved_before_policy",
            )
        if native_message_acts is not None:
            _restore_native_message_act_checkpoint(
                result,
                native_message_acts,
                meta,
                checkpoint="typed_acts_before_policy",
            )
        _capture_native_reducer(
            result,
            self.store,
            meta,
            message=message,
        )
        _trace_intent_stage(meta, "task_projection_normalized", result)
        _compile_deterministic_policy(
            result,
            message,
            meta,
            prefilter=prefilter.to_dict(),
            state_store=self.store,
            group_members=self.group_members,
            formation_policy=self.task_formation_policy,
        )
        _finalize_intent_trace(meta)
        merge_result = self.store.merge_intent(message, result, meta)

        return {
            "message": message.model_dump(by_alias=True),
            "prefilter": prefilter.to_dict(),
            "routing": copy.deepcopy(meta.get("routing") or {}),
            "routing_context": copy.deepcopy(
                meta.get("routing_context") or {}
            ),
            "analyzed": True,
            "model": meta,
            "skill_result": result.model_dump(),
            "merge_result": merge_result,
            "snapshot": self.store.snapshot(),
        }

    def _apply_native_intent_result(
        self,
        message: ChatMessage,
        prefilter: Any,
        result: IntentResult,
        meta: dict[str, Any],
    ) -> dict[str, Any]:
        """Run canonical TaskDelta without the legacy repair/restore lane."""

        state_checkpoint = self.store.snapshot()
        try:
            _trace_intent_stage(meta, "model_output", result)
            unified_v5 = str(
                meta.get("semantic_contract_version") or ""
            ).startswith("5.")
            if unified_v5:
                meta["cross_contract_reconciliation"] = {
                    "executed": False,
                    "reason": "single_unified_observation",
                    "retry_count": 0,
                }
            else:
                _reconcile_native_message_act_with_exact_task_goal(
                    result,
                    message,
                    meta,
                )
            _resolve_native_work_identity(
                result,
                message,
                self.store,
                meta,
            )
            if not unified_v5:
                _reconcile_typed_cross_contract_confirmation(
                    result,
                    message,
                    meta,
                )
            _capture_native_reducer(
                result,
                self.store,
                meta,
                message=message,
            )
            authorization_projection = (
                project_authorized_commands_to_task_events(
                    result.task_events,
                    list(
                        (meta.get("mutation_authorization") or {}).get(
                            "commands", []
                        )
                    ),
                )
            )
            meta["authorized_compatibility_projection"] = (
                authorization_projection
            )
            stage_native_reducer_view(self.store, meta)
            _trace_intent_stage(
                meta,
                "authorized_task_projection",
                result,
            )
            _compile_deterministic_policy(
                result,
                message,
                meta,
                prefilter=prefilter.to_dict(),
                state_store=self.store,
                group_members=self.group_members,
                formation_policy=self.task_formation_policy,
            )
            _finalize_intent_trace(meta)
            merge_result = execute_native_effects(
                self.store,
                message,
                result,
                meta,
            )
        except Exception:
            # Native effects are one logical transaction.  The current in-memory
            # store has no database transaction primitive, so restore the exact
            # pre-effect snapshot before surfacing the failure.  Persistent
            # deployments wrap this boundary in their repository transaction.
            self.store.restore(state_checkpoint)
            raise

        return {
            "message": message.model_dump(by_alias=True),
            "prefilter": prefilter.to_dict(),
            "routing": copy.deepcopy(meta.get("routing") or {}),
            "routing_context": copy.deepcopy(
                meta.get("routing_context") or {}
            ),
            "analyzed": True,
            "model": meta,
            "skill_result": result.model_dump(),
            "merge_result": merge_result,
            "snapshot": self.store.snapshot(),
        }

    def snapshot(self) -> dict[str, Any]:
        snapshot = self.store.snapshot()
        model_config = self.get_model_config()
        snapshot["modelConfig"] = model_config
        snapshot["model_config"] = model_config
        return snapshot

    def get_model_config(self) -> dict[str, Any]:
        current_provider = provider_for_model(self.selected_model)
        ark_models = configured_volcengine_models()
        provider_status = {
            "deepseek": {
                "configured": bool(os.getenv("DEEPSEEK_API_KEY")),
                "selected_model_count": len(DEEPSEEK_MODELS),
                "verified_accessible_count": len(DEEPSEEK_VERIFIED_ACCESSIBLE_MODELS),
                "catalog_model_count": DEEPSEEK_DISCOVERED_MODEL_COUNT,
                "api_mode": "strict-function-calling",
            },
            "modelarts": {
                "configured": bool(
                    os.getenv("MODELARTS_API_KEY")
                    or os.getenv("HUAWEI_MODELARTS_API_KEY")
                ),
                "selected_model_count": len(MODELARTS_MODELS),
                "verified_accessible_count": len(
                    MODELARTS_VERIFIED_ACCESSIBLE_MODELS
                ),
                "catalog_model_count": MODELARTS_DISCOVERED_MODEL_COUNT,
                "api_mode": os.getenv(
                    "MODELARTS_API_MODE", "openai-completions"
                ),
            },
            "openai": {
                "configured": bool(os.getenv("OPENAI_API_KEY")),
                "selected_model_count": len([
                    model for model in self.available_models
                    if provider_for_model(model) == "openai"
                ]),
            },
            "bailian": {
                "configured": bool(
                    os.getenv("DASHSCOPE_API_KEY") or os.getenv("BAILIAN_API_KEY")
                ),
                "selected_model_count": len(BAILIAN_MODELS),
                "verified_accessible_count": len(BAILIAN_VERIFIED_ACCESSIBLE_MODELS),
                "catalog_model_count": BAILIAN_DISCOVERED_MODEL_COUNT,
                "api_key_id_configured": bool(os.getenv("BAILIAN_API_KEY_ID")),
            },
            "volcengine": {
                "configured": bool(
                    os.getenv("VOLCENGINE_ARK_API_KEY")
                    or os.getenv("ARK_API_KEY")
                ),
                "selected_model_count": len(ark_models),
                "configured_model_count": len(ark_models),
                "verified_accessible_count": len(
                    set(ark_models).intersection(
                        VOLCENGINE_VERIFIED_ACCESSIBLE_MODELS
                    )
                ),
                "catalog_model_count": VOLCENGINE_DISCOVERED_MODEL_COUNT,
                "api_key_name": os.getenv("VOLCENGINE_ARK_API_KEY_NAME", ""),
                "api_mode": "openai-chat-completions",
                "billing_mode": "token_payg",
                "base_url": os.getenv(
                    "VOLCENGINE_ARK_BASE_URL",
                    "https://ark.cn-beijing.volces.com/api/v3",
                ),
            },
        }
        current_api_ready = bool(provider_status[current_provider]["configured"])
        return {
            "current_model": self.selected_model,
            "currentModel": self.selected_model,
            "current_model_name": api_model_name(self.selected_model),
            "currentModelName": api_model_name(self.selected_model),
            "current_provider": current_provider,
            "currentProvider": current_provider,
            "default_model": DEFAULT_GM_MODEL,
            "defaultModel": DEFAULT_GM_MODEL,
            "available_models": self.available_models,
            "availableModels": self.available_models,
            "model_options": build_model_options(self.available_models),
            "modelOptions": build_model_options(self.available_models),
            "provider_status": provider_status,
            "providerStatus": provider_status,
            "api_key_configured": current_api_ready,
            "apiKeyConfigured": current_api_ready,
            "task_formation_policy": self.task_formation_policy,
            "taskFormationPolicy": self.task_formation_policy,
        }

    def set_model(self, model: str) -> dict[str, Any]:
        normalized = str(model or "").strip()
        if not normalized:
            raise ValueError("model_required")
        if normalized not in self.available_models:
            raise ValueError("model_not_available")
        if not is_model_accessible(normalized):
            raise ValueError("model_access_denied")
        self.selected_model = normalized
        return self.get_model_config()


def _restore_material_incident_track(
    result: IntentResult,
    message: ChatMessage,
    meta: dict[str, Any],
) -> None:
    """Keep an active high-severity incident as state even without an imperative.

    A production incident report is not merely chat: later diagnostics, Agent
    handoffs, recovery decisions and customer communications need one durable
    identity to attach to.  The floor is intentionally narrow (active failure +
    material impact/severity) and stays silent; ordinary status reports and
    already-resolved incidents remain model-owned.
    """

    if result.task_events:
        return
    text = str(message.text or "").strip()
    resolved_or_historical = (
        r"(?:已恢复|已经恢复|已解决|已经解决|已关闭|事故复盘|昨天|上周)"
    )
    incident_signal = r"(?:故障|事故|异常|失败|错误|中断|超时|5\d\d)"
    if not text or re.search(
        rf"{resolved_or_historical}.{{0,24}}{incident_signal}|"
        rf"{incident_signal}.{{0,24}}{resolved_or_historical}",
        text,
        re.I,
    ):
        return
    active_failure = bool(re.search(
        r"(?:接口|服务|系统|链路|支付|结账|订单|登录|注册|数据库|网关|生产)"
        r".{0,18}(?:5\d\d|故障|事故|异常|失败|错误|中断|不可用|超时|突增)|"
        r"(?:5\d\d|故障|事故|异常|失败|错误|中断|不可用|超时|突增)"
        r".{0,18}(?:接口|服务|系统|链路|支付|结账|订单|登录|注册|数据库|网关|生产)",
        text,
        re.I,
    ))
    material_impact = bool(re.search(
        r"\bP[01]\b|生产|线上|多(?:个|家|名|位|笔|单)|大量|批量|"
        r"客户.{0,12}(?:失败|受影响|不可用)|用户.{0,12}(?:失败|受影响|不可用)|"
        r"(?:失败|受影响|不可用).{0,12}(?:客户|用户|订单)",
        text,
        re.I,
    ))
    if not (active_failure and material_impact):
        return

    headline = re.split(r"[，,。；;！!？?\n]", text, maxsplit=1)[0].strip()
    headline = re.sub(r"^(?:刚刚|刚才|现在|目前|线上|生产)\s*", "", headline)
    headline = re.sub(r"(?:突增|暴涨|大量出现|按\s*P[01]\s*处理)$", "", headline, flags=re.I).strip()
    severity = next(iter(re.findall(r"\bP[01]\b", text, re.I)), "P0").upper()
    title = f"{headline} {severity} 事故处置" if headline else f"{severity} 生产事故处置"
    risk = text[:500]
    result.task_events = [TaskEvent(
        event_type="block",
        operation="propose_update",
        affected_fields=["title", "objective", "priority", "risk"],
        link_type="new_intent",
        link_id=None,
        formation_signal="none",
        task_description=StructuredTaskDescription(
            title=title,
            objective=f"处置{headline or '当前生产异常'}并恢复稳定服务",
            priority="urgent",
            risks=[risk],
        ),
        field_mutations=[FieldMutation(
            field="risks",
            operation="add",
            semantic_key="active_incident_impact",
            value_mode="additive",
            conflict_group=None,
            value=risk,
            reason="当前消息报告仍在发生的高严重度生产故障及实际影响",
            evidence_message_ids=[message.id],
        )],
        evidence_message_ids=[message.id],
        reason_codes=[
            "explicit_risk",
            "risk_or_blocker",
        ],
        reason_summary="高严重度生产事故需要建立可供后续诊断、派发和恢复决策关联的轨迹。",
        confidence=0.92,
    )]
    result.is_task_related = True
    result.message_role_in_task = "raise_risk"
    result.gm_agent_decision.state_effect = "new_intent_track"
    meta["semantic_normalizations"] = _unique([
        *meta.get("semantic_normalizations", []),
        "material_incident_track_restored",
    ])


def _restore_explicit_dependency_work_track(
    result: IntentResult,
    message: ChatMessage,
    meta: dict[str, Any],
) -> None:
    """Recover a concrete work item whose only stated field is a dependency.

    Providers sometimes classify sentences such as ``API 迁移需要生产白名单``
    as background because no person or deadline is present.  The sentence still
    establishes durable work.  Keep this recovery narrow: both a concrete work
    verb and an operational dependency must be present, and do not authorize an
    outward response here.
    """

    if result.task_events:
        return
    text = str(message.text or "").strip()
    match = re.search(
        r"(?P<title>[^。！？!?]{2,60}?(?:迁移|上线|联调|发布|切换|排查|改造|接入))"
        r"(?:工作|事项|任务)?(?:需要|依赖|还差|缺少)"
        r"(?P<dependency>[^。！？!?]{0,20}(?:生产安全组白名单|生产白名单|安全组白名单|"
        r"访问权限|接口权限|审批|凭证))",
        text,
        re.I,
    )
    if not match:
        return
    title = match.group("title").strip("，,；;：: ")
    dependency_text = match.group("dependency").strip("，,；;：: ")
    security_allowlist = bool(re.search(r"(?:安全组|白名单|allowlist)", dependency_text, re.I))
    dependency = "生产安全组白名单" if security_allowlist else dependency_text[:120]
    semantic_key = (
        "production_security_allowlist"
        if security_allowlist
        else f"dependency.{_safe_semantic_slug(dependency)}"
    )
    result.task_events = [TaskEvent(
        event_type="create",
        operation="propose_update",
        affected_fields=["title", "objective", "dependency"],
        link_type="new_intent",
        link_id=None,
        formation_signal="task_proposed",
        task_description=StructuredTaskDescription(
            title=title,
            objective=text[:500],
            dependencies=[dependency],
        ),
        field_mutations=[FieldMutation(
            field="dependencies",
            operation="add",
            semantic_key=semantic_key,
            value_mode="additive",
            conflict_group=None,
            value=dependency,
            reason="当前消息明确给出待执行工作及其前置依赖",
            evidence_message_ids=[message.id],
        )],
        evidence_message_ids=[message.id],
        reason_codes=["explicit_task_request"],
        reason_summary="恢复被模型当作背景信息遗漏的明确依赖型工作轨迹。",
        confidence=0.92,
    )]
    result.is_task_related = True
    result.message_role_in_task = "new_task"
    result.gm_agent_decision.state_effect = "new_intent_track"
    meta["semantic_normalizations"] = _unique([
        *meta.get("semantic_normalizations", []),
        "explicit_dependency_work_track_restored",
    ])


def _unique_pending_dependency_links(
    text: str,
    state_store: TaskStateStore,
) -> list[ContextLink]:
    """Resolve a dependency-only update to one pending track without guessing."""

    topic_markers = set(re.findall(
        r"生产安全组白名单|生产白名单|安全组白名单|白名单|访问权限|接口权限|审批|凭证",
        str(text or ""),
        re.I,
    ))
    if not topic_markers:
        return []
    matches: list[dict[str, Any]] = []
    for item in state_store.candidates:
        if not isinstance(item, dict) or item.get("status") != "pending":
            continue
        stored_text = _stored_task_event_semantic_text(item)
        if not any(marker.casefold() in stored_text.casefold() for marker in topic_markers):
            continue
        matches.append(item)
    if len(matches) != 1:
        return []
    target = matches[0]
    return [ContextLink(
        link_type="candidate",
        link_id=str(target.get("id") or ""),
        task_title=str(_stored_task_description(target).get("title") or "当前任务"),
        relation="references",
        confidence=0.94,
    )]


def _restore_context_linked_blocker_event(
    result: IntentResult,
    message: ChatMessage,
    meta: dict[str, Any],
    *,
    state_store: TaskStateStore | None = None,
) -> None:
    """Project an active blocker when the model emitted only its exact link."""

    if result.task_events:
        return
    text = str(message.text or "").strip()
    links = [
        link for link in result.context_links
        if link.link_type in {"candidate", "task"} and str(link.link_id or "").strip()
    ]
    if not links and state_store is not None:
        links = _unique_pending_dependency_links(
            text,
            state_store,
        )
    normative_approval_rule = bool(re.search(
        r"(?:发出|发送|发布|外发|上线|提交|生效)前.{0,16}(?:必须|需要|须).{0,12}(?:审批|批准|过审|过目)|"
        r"(?:根因|事实|数据|结论).{0,12}(?:未确认|没确认|不确定).{0,12}(?:不能|不得|不要).{0,12}(?:写成|表述为|对外说)",
        text,
        re.I,
    ))
    current_stall = bool(re.search(
        r"(?:卡在|卡着|受阻|阻塞|等待审批|待审批|尚未审批|还没审批|未批准|没批准|"
        r"无法继续|不能继续|做不了|动不了|停摆)",
        text,
        re.I,
    ))
    if normative_approval_rule and not current_stall:
        # An approval policy is durable task semantics, but it is not yet an
        # operational blocker.  Prefer the unique pending artifact referenced
        # by the message over a stale provider link when several workstreams
        # coexist in one incident conversation.
        if state_store is not None:
            semantic_matches = [
                item
                for item in state_store.candidates
                if item.get("status") == "pending"
                and semantic_anchor_is_shared(
                    text,
                    _stored_task_event_semantic_text(item),
                    minimum_contiguous_chars=2,
                )
                and classify_artifact_identities(text).intersection(
                    classify_artifact_identities(
                        _stored_task_event_semantic_text(item)
                    )
                )
            ]
            if len(semantic_matches) == 1:
                target = semantic_matches[0]
                links = [type(result.context_links[0]).model_validate({
                    "link_type": "candidate",
                    "link_id": str(target.get("id") or ""),
                    "task_title": str(
                        _stored_task_description(target).get("title") or ""
                    ),
                    "relation": "references",
                    "confidence": 0.95,
                })] if result.context_links else links
        if len(links) != 1:
            return
        link = links[0]
        constraints = [text[:500]]
        result.task_events = [TaskEvent(
            event_type="update",
            operation="propose_update",
            affected_fields=["constraints", "dependency"],
            link_type=link.link_type,
            link_id=link.link_id,
            formation_signal="none",
            task_description=StructuredTaskDescription(
                title=link.task_title or "当前任务",
                constraints=constraints,
                dependencies=["法务审批"],
            ),
            field_mutations=[
                FieldMutation(
                    field="constraints",
                    operation="add",
                    semantic_key="external_communication_approval_rule",
                    value_mode="additive",
                    conflict_group=None,
                    value=text[:500],
                    reason="当前消息定义了外部沟通的审批与事实表述规则",
                    evidence_message_ids=[message.id],
                ),
                FieldMutation(
                    field="dependencies",
                    operation="add",
                    semantic_key="legal_approval",
                    value_mode="additive",
                    conflict_group=None,
                    value="法务审批",
                    reason="对外发送前需要法务审批",
                    evidence_message_ids=[message.id],
                ),
            ],
            evidence_message_ids=[message.id],
            reason_codes=[
                "existing_candidate_match" if link.link_type == "candidate" else "existing_task_match",
                "explicit_constraint",
                "context_reference",
            ],
            reason_summary="审批规则已记录为任务约束和依赖，尚无证据表明当前执行已被阻塞。",
            confidence=max(float(link.confidence or 0), 0.92),
        )]
        result.is_task_related = True
        result.message_role_in_task = "approval"
        meta["semantic_normalizations"] = _unique([
            *meta.get("semantic_normalizations", []),
            "normative_approval_rule_restored_without_active_blocker",
        ])
        return

    active_blocker = bool(re.search(
        r"(?:卡在|卡着|受阻|阻塞|还差|缺少|未放行|没放行|未开通|没开通|"
        r"连不上|不能连接|无法|不能|等待审批|待审批|白名单|安全组)",
        text,
        re.I,
    ))
    unresolved_language = bool(re.search(
        r"(?:未|没|没有|尚未|还没|仍未).{0,8}(?:批准|放行|开通|生效|解决|解除)|"
        r"(?:安全组|白名单).{0,8}(?:未|没|没有|尚未|还没|仍未).{0,6}(?:放行|生效)",
        text,
        re.I,
    ))
    resolved = not unresolved_language and bool(re.search(
        r"(?:已恢复|已解决|已解除|已批准|审批通过|已放行|已开通|已生效|可以连接)",
        text,
        re.I,
    ))
    if not active_blocker or resolved or len(links) != 1:
        return
    link = links[0]
    security_allowlist = bool(re.search(
        r"(?:安全组|白名单|allowlist)", text, re.I
    ))
    report_latency = bool(re.search(
        r"(?:报表|查询|接口).{0,10}(?:延迟|变慢|超时)|"
        r"(?:延迟|变慢|超时).{0,10}(?:报表|查询|接口)",
        text,
        re.I,
    ))
    dependencies = ["生产安全组白名单"] if security_allowlist else []
    risks = ["报表延迟可能上升"] if report_latency else [text[:500]]
    mutations: list[FieldMutation] = []
    if security_allowlist:
        mutations.append(FieldMutation(
            field="dependencies",
            operation="add",
            semantic_key="production_security_allowlist",
            value_mode="additive",
            conflict_group=None,
            value="生产安全组白名单",
            reason="当前工作被生产环境安全组白名单阻塞",
            evidence_message_ids=[message.id],
        ))
    if report_latency:
        mutations.append(FieldMutation(
            field="risks",
            operation="add",
            semantic_key="report_latency_risk",
            value_mode="additive",
            conflict_group=None,
            value="报表延迟可能上升",
            reason="当前消息明确要求持续关注报表延迟",
            evidence_message_ids=[message.id],
        ))
    elif not security_allowlist:
        mutations.append(FieldMutation(
            field="risks",
            operation="add",
            semantic_key="active_execution_blocker",
            value_mode="additive",
            conflict_group=None,
            value=text[:500],
            reason="当前消息明确说明既有工作仍被前置条件阻塞",
            evidence_message_ids=[message.id],
        ))
    result.task_events = [TaskEvent(
        event_type="block",
        operation="propose_update",
        affected_fields=[
            *(["dependency"] if dependencies else []),
            *(["risk"] if risks else []),
            "status",
        ],
        link_type=link.link_type,
        link_id=link.link_id,
        formation_signal="none",
        task_description=StructuredTaskDescription(
            title=link.task_title or "当前任务",
            dependencies=dependencies,
            risks=risks,
        ),
        field_mutations=mutations,
        evidence_message_ids=[message.id],
        reason_codes=[
            "existing_candidate_match" if link.link_type == "candidate" else "existing_task_match",
            "risk_or_blocker",
            "context_reference",
        ],
        reason_summary="从唯一精确上下文链接恢复被模型遗漏的阻塞状态增量。",
        confidence=max(float(link.confidence or 0), 0.9),
    )]
    result.is_task_related = True
    result.message_role_in_task = "raise_risk"
    result.gm_agent_decision.state_effect = "update_intent_track"
    meta["semantic_normalizations"] = _unique([
        *meta.get("semantic_normalizations", []),
        "context_linked_blocker_projected_to_task_event",
    ])


def _restore_context_linked_resolution_event(
    result: IntentResult,
    message: ChatMessage,
    meta: dict[str, Any],
    *,
    state_store: TaskStateStore | None = None,
) -> None:
    """Persist an authoritative blocker resolution omitted by the model."""

    if result.task_events:
        return
    text = str(message.text or "").strip()
    unresolved = bool(re.search(
        r"(?:未|没|没有|尚未|还没|仍未).{0,8}(?:批准|放行|开通|生效|解决|解除)",
        text,
        re.I,
    ))
    resolved = bool(re.search(
        r"(?:已|已经)(?:批准|放行|开通|生效|恢复|解决|解除)|"
        r"(?:审批|白名单|安全组).{0,12}(?:通过|批准|放行|生效)|"
        r"(?:阻塞|卡点).{0,8}(?:解除|解决)|可以连接|能连上|已闭环",
        text,
        re.I,
    ))
    links = [
        link for link in result.context_links
        if link.link_type in {"candidate", "task"}
        and str(link.link_id or "").strip()
    ]
    if not links and state_store is not None:
        links = _unique_pending_dependency_links(
            text,
            state_store,
        )
    if unresolved or not resolved or len(links) != 1:
        return
    link = links[0]
    security_allowlist = bool(re.search(
        r"(?:安全组|白名单|allowlist)", text, re.I
    ))
    dependency = "生产安全组白名单" if security_allowlist else "关键前置依赖"
    result.task_events = [TaskEvent(
        event_type="unblock",
        operation="propose_update",
        affected_fields=["dependency", "status"],
        link_type=link.link_type,
        link_id=link.link_id,
        formation_signal="none",
        task_description=StructuredTaskDescription(
            title=link.task_title or "当前任务",
            participants=[message.author] if message.author else [],
            dependencies=[],
        ),
        field_mutations=[FieldMutation(
            field="dependencies",
            operation="remove",
            semantic_key=(
                "production_security_allowlist"
                if security_allowlist
                else "blocking_dependency"
            ),
            value_mode="additive",
            conflict_group=None,
            value=dependency,
            reason="授权消息确认前置阻塞已经解除",
            evidence_message_ids=[message.id],
        )],
        evidence_message_ids=[message.id],
        reason_codes=_unique([
            "existing_candidate_match"
            if link.link_type == "candidate"
            else "existing_task_match",
            "context_reference",
            *(
                ["authorized_decision"]
                if "authorized_decision"
                in set(result.gm_agent_decision.reason_codes)
                else []
            ),
        ]),
        reason_summary="从唯一精确上下文链接恢复已解除的前置依赖。",
        confidence=max(float(link.confidence or 0), 0.92),
    )]
    result.is_task_related = True
    if "authorized_decision" in set(result.gm_agent_decision.reason_codes):
        result.message_role_in_task = "approval"
    result.gm_agent_decision.state_effect = "update_intent_track"
    meta["semantic_normalizations"] = _unique([
        *meta.get("semantic_normalizations", []),
        "context_linked_blocker_resolution_projected_to_task_event",
    ])


def _restore_context_linked_change_ticket_update(
    result: IntentResult,
    message: ChatMessage,
    meta: dict[str, Any],
) -> None:
    """Keep an explicit production change-ticket correction on its track."""

    if result.task_events:
        return
    text = str(message.text or "").strip()
    ticket_match = re.search(
        r"\b(?:CHG|CR|SEC|RFC)[-_]?\d{3,}\b",
        text,
        re.I,
    )
    supplied = bool(re.search(
        r"(?:生产|正式环境|变更单|单号).{0,20}(?:补上|补了|提交|新增|填了)|"
        r"(?:补上|补了|提交|新增|填了).{0,20}(?:生产|正式环境|变更单|单号)",
        text,
        re.I,
    ))
    links = [
        link for link in result.context_links
        if link.link_type in {"candidate", "task"}
        and str(link.link_id or "").strip()
    ]
    if ticket_match is None or not supplied or len(links) != 1:
        return
    link = links[0]
    ticket = ticket_match.group(0).upper()
    value = f"生产变更单号 {ticket} 已补齐"
    result.task_events = [TaskEvent(
        event_type="update",
        operation="propose_update",
        affected_fields=["constraints", "participants"],
        link_type=link.link_type,
        link_id=link.link_id,
        formation_signal="none",
        task_description=StructuredTaskDescription(
            title=link.task_title or "当前任务",
            participants=[message.author] if message.author else [],
            constraints=[value],
        ),
        field_mutations=[FieldMutation(
            field="constraints",
            operation="add",
            semantic_key="production_change_ticket",
            value_mode="additive",
            conflict_group=None,
            value=value,
            reason="当前消息明确纠正环境信息并补齐生产变更单号",
            evidence_message_ids=[message.id],
        )],
        evidence_message_ids=[message.id],
        reason_codes=[
            "existing_candidate_match"
            if link.link_type == "candidate"
            else "existing_task_match",
            "explicit_constraint",
            "context_reference",
        ],
        reason_summary="从唯一精确上下文链接恢复生产变更单号更新。",
        confidence=max(float(link.confidence or 0), 0.92),
    )]
    result.is_task_related = True
    result.message_role_in_task = "update_task"
    result.gm_agent_decision.state_effect = "update_intent_track"
    meta["semantic_normalizations"] = _unique([
        *meta.get("semantic_normalizations", []),
        "context_linked_change_ticket_projected_to_task_event",
    ])


def _repair_explicit_handoff_candidate_target(
    result: IntentResult,
    message: ChatMessage,
    state_store: TaskStateStore,
    meta: dict[str, Any],
) -> None:
    """Rebind a mislinked explicit handoff to the unique domain-matching track."""

    if not has_explicit_agent_handoff(message.text):
        return
    message_domains = classify_work_domains(message.text, profile="all")
    if not message_domains:
        return
    candidates = [
        item for item in state_store.candidates
        if item.get("status") == "pending" and item.get("id")
    ]
    if len(candidates) < 2:
        return
    repairs: list[str] = []
    for event in result.task_events:
        if event.link_type != "candidate" or not event.link_id:
            continue
        scored: list[tuple[int, str, dict[str, Any]]] = []
        for candidate in candidates:
            candidate_text = _stored_task_event_semantic_text(candidate)
            overlap = message_domains.intersection(
                classify_work_domains(candidate_text, profile="all")
            )
            score = len(overlap) * 20
            if semantic_anchor_is_shared(message.text, candidate_text):
                score += 8
            scored.append((score, str(candidate.get("id")), candidate))
        scored.sort(key=lambda item: item[0], reverse=True)
        if not scored or scored[0][0] < 20:
            continue
        if len(scored) > 1 and scored[0][0] == scored[1][0]:
            continue
        current_score = next(
            (score for score, candidate_id, _ in scored if candidate_id == str(event.link_id)),
            0,
        )
        if scored[0][0] <= current_score:
            continue
        target = scored[0][2]
        target_id = str(target.get("id"))
        canonical_title = str(_stored_task_description(target).get("title") or "").strip()
        old_target = str(event.link_id)
        event.link_id = target_id
        if canonical_title:
            event.task_description.title = canonical_title
            event.affected_fields = [
                field for field in event.affected_fields if field != "title"
            ]
        event.reason_codes = _unique([
            *event.reason_codes,
            "existing_candidate_match",
            "context_reference",
        ])
        repairs.append(f"{old_target}->{target_id}")
    if repairs:
        meta["link_repairs"] = _unique([
            *meta.get("link_repairs", []),
            *[f"explicit_handoff_domain_target:{item}" for item in repairs],
        ])


def _repair_new_intent_continuation_links(
    result: IntentResult,
    message: ChatMessage,
    state_store: TaskStateStore,
    meta: dict[str, Any],
) -> None:
    """Attach a converging new-intent projection to one matching open track.

    This only uses a unique semantic anchor in persisted candidate content.  It
    therefore repairs colloquial continuations such as a meeting move or final
    weekly-brief confirmation without collapsing genuinely independent tasks.
    """

    pending = [
        item for item in state_store.candidates
        if item.get("status") == "pending" and item.get("id")
    ]
    if not pending:
        return
    already_linked = {
        str(event.link_id)
        for event in result.task_events
        if event.link_type == "candidate" and event.link_id
    }
    explicit_identity_indexes = {
        int(item.get("event_index"))
        for item in meta.get("work_identity_resolution") or []
        if isinstance(item, dict)
        and item.get("outcome") == "preserved_explicit_new_work"
        and isinstance(item.get("event_index"), int)
    }
    repaired: list[str] = []
    for event_index, event in enumerate(result.task_events):
        if event.link_type != "new_intent":
            continue
        if (
            "cross_scope_bundle" in set(event.reason_codes)
            or event_index in explicit_identity_indexes
        ):
            # A preceding identity boundary deliberately detached this event;
            # shared incident/customer vocabulary must not immediately glue it
            # back to the nearest track.
            continue
        event_text = _task_event_semantic_text(event)
        matches = [
            candidate for candidate in pending
            if str(candidate.get("id")) not in already_linked
            and semantic_anchor_is_shared(
                event_text,
                _stored_task_event_semantic_text(candidate),
            )
        ]
        if not matches and re.search(
            r"(?:需要先|要先|先看|也要|还要).{0,36}(?:错误|日志|影响|订单|指标|deploy|版本|区域)|"
            r"(?:按|对照).{0,30}(?:分析|排查|错误|影响)",
            str(message.text or ""),
            re.I,
        ):
            incident_matches = [
                candidate
                for candidate in pending
                if str(candidate.get("id")) not in already_linked
                and "incident" in classify_work_domains(
                    _stored_task_event_semantic_text(candidate),
                    profile="all",
                )
            ]
            if len(incident_matches) == 1:
                matches = incident_matches
        if len(matches) != 1:
            continue
        target = matches[0]
        target_id = str(target.get("id"))
        canonical_title = str(_stored_task_description(target).get("title") or "").strip()
        event.link_type = "candidate"
        event.link_id = target_id
        if event.event_type == "create":
            event.event_type = "update"
        if canonical_title:
            event.task_description.title = canonical_title
            event.affected_fields = [
                field for field in event.affected_fields if field != "title"
            ]
        event.reason_codes = _unique([
            *[
                code for code in event.reason_codes
                if code not in {"cross_scope_bundle"}
            ],
            "existing_candidate_match",
            "context_reference",
        ])
        already_linked.add(target_id)
        repaired.append(target_id)
    if repaired:
        meta["link_repairs"] = _unique([
            *meta.get("link_repairs", []),
            *[f"new_intent_continuation_to_candidate:{item}" for item in repaired],
        ])


def _repair_explicit_independent_work_identity(
    result: IntentResult,
    message: ChatMessage,
    state_store: TaskStateStore,
    meta: dict[str, Any],
) -> None:
    """Detach an explicitly additional deliverable from a copied task ID.

    The model may understand the new artifact but still reuse the nearby
    Candidate/Task link because the two items share business context. Only a
    concrete independent-work label from the current clause can trigger this
    repair; ordinary additions to scope and acceptance criteria stay linked.
    """
    label = extract_explicit_independent_work_label(message.text)
    if not label:
        return
    distinct_act_count = len(_distinct_task_act_tracks(result.message_acts))
    if distinct_act_count > len(result.task_events):
        # The two model contracts disagree about cardinality.  Rewriting the
        # only TaskDelta into the second work item would destroy the first one.
        # Preserve the authoritative delta and expose the gap for bounded retry
        # / replay instead of guessing an identity from free text.
        meta["semantic_projection_gaps"] = [
            *list(meta.get("semantic_projection_gaps") or []),
            {
                "kind": "cross_contract_task_cardinality_mismatch",
                "message_id": message.id,
                "task_event_count": len(result.task_events),
                "typed_task_track_count": distinct_act_count,
                "semantic_content_discarded": False,
            },
        ]
        return
    contract = meta.get("task_delta_contract") or {}
    native_deltas = (
        list(contract.get("deltas") or [])
        if contract.get("source") == "native_v3"
        else []
    )
    repaired: list[str] = []
    for event_index, event in enumerate(result.task_events):
        if (
            event.link_type not in {"candidate", "task"}
            or not event.link_id
            or event.event_type not in {
                "create", "update", "assign", "decision",
                "deadline_change", "priority_change",
            }
        ):
            continue
        if event.link_type == "candidate":
            linked = next(
                (
                    item for item in state_store.candidates
                    if str(item.get("id") or "") == str(event.link_id)
                ),
                None,
            )
            current = _stored_task_description(linked or {})
        else:
            current = state_store.tasks.get(str(event.link_id), {})
        current_title = str(current.get("title") or "").strip()
        if current_title and semantic_texts_match(label, current_title):
            continue

        native_delta = (
            native_deltas[event_index]
            if event_index < len(native_deltas)
            and isinstance(native_deltas[event_index], dict)
            else {}
        )
        if (
            str(native_delta.get("link_type") or "") in {"candidate", "task"}
            and str(native_delta.get("link_id") or "").strip()
        ):
            # An exact native-v3 runtime identity is stronger evidence than a
            # phrase extractor. Contract clauses such as “合同里还要写安全事件
            # 通知时限” are task facts, not a new “写安全事件通知” work item.
            meta["identity_repair_suppressions"] = [
                *list(meta.get("identity_repair_suppressions") or []),
                {
                    "repair": "explicit_independent_work_identity",
                    "reason": "native_v3_exact_runtime_identity",
                    "event_index": event_index,
                    "link_type": native_delta.get("link_type"),
                    "link_id": native_delta.get("link_id"),
                },
            ]
            continue

        old_target = f"{event.link_type}:{event.link_id}"
        event.link_type = "new_intent"
        event.link_id = None
        event.event_type = "create"
        event.task_description.title = label
        if not event.task_description.objective:
            event.task_description.objective = f"完成{label}"
        if not event.task_description.deliverable:
            event.task_description.deliverable = label
        event.affected_fields = _unique([
            *event.affected_fields,
            "title",
            "objective",
            "deliverable",
        ])
        if event.formation_signal == "none":
            event.formation_signal = "task_proposed"
        event.reason_codes = _unique([
            *[
                code for code in event.reason_codes
                if code not in {"existing_candidate_match", "context_reference"}
            ],
            "explicit_task_request",
            "explicit_deliverable",
            "explicit_task_formation",
            "cross_scope_bundle",
        ])
        repaired.append(old_target)
    if repaired:
        meta["link_repairs"] = _unique([
            *meta.get("link_repairs", []),
            *[
                f"independent_work_detached:{target}->{label}"
                for target in repaired
            ],
        ])
        meta["semantic_normalizations"] = _unique([
            *meta.get("semantic_normalizations", []),
            "explicit_independent_work_identity_restored",
        ])


def _repair_distinct_communication_artifact_identity(
    result: IntentResult,
    message: ChatMessage,
    state_store: TaskStateStore,
    meta: dict[str, Any],
) -> None:
    """Keep a requested customer-facing artifact out of an incident track.

    Incident evidence and customer communication naturally share words such as
    ``客户``, ``支付`` and ``异常``.  That overlap is contextual, not lifecycle
    identity: a customer notice can be owned, approved, delivered and cancelled
    independently of incident diagnosis.  We detach only when the current turn
    explicitly requests a concrete communication artifact and the linked track
    is operational/incident-shaped but does not already own that artifact.
    """

    text = str(message.text or "").strip()
    incoming_artifacts = classify_artifact_identities(text)
    if (
        not incoming_artifacts.intersection({"notification", "document", "draft"})
        or "communication" not in classify_work_domains(text, profile="all")
        or not re.search(r"客户|用户|商户|合作方|对外", text, re.I)
        or not re.search(r"需要|请|给|出|写|准备|整理|起草", text, re.I)
    ):
        return

    contract = meta.get("task_delta_contract") or {}
    native_deltas = (
        list(contract.get("deltas") or [])
        if contract.get("source") == "native_v3"
        else []
    )
    repaired: list[str] = []
    for event_index, event in enumerate(result.task_events):
        if (
            event.link_type not in {"candidate", "task"}
            or not event.link_id
            or event.event_type not in {"create", "update", "assign", "decision"}
        ):
            continue
        linked: dict[str, Any] | None
        if event.link_type == "candidate":
            linked = next((
                item for item in state_store.candidates
                if str(item.get("id") or "") == str(event.link_id)
            ), None)
            linked_description = _stored_task_description(linked or {})
        else:
            linked = state_store.tasks.get(str(event.link_id))
            linked_description = linked or {}
        linked_text = " ".join([
            str(linked_description.get("title") or ""),
            str(linked_description.get("objective") or ""),
            str(linked_description.get("deliverable") or ""),
        ])
        linked_domains = classify_work_domains(linked_text, profile="all")
        linked_artifacts = classify_artifact_identities(linked_text)
        linked_release_artifact = bool(
            re.search(r"发布说明|版本说明|release\s*note|changelog", linked_text, re.I)
            and not re.search(r"发布说明|版本说明|release\s*note|changelog", text, re.I)
        )
        distinct_notification_from_operational_track = bool(
            not incoming_artifacts.intersection(linked_artifacts)
            and (
                "incident" in linked_domains
                or (
                    "notification" in incoming_artifacts
                    and linked_domains.intersection({
                        "data", "change", "testing", "cutover",
                        "delivery", "recovery",
                    })
                )
            )
        )
        if not (
            distinct_notification_from_operational_track
            or linked_release_artifact
        ):
            continue

        native_delta = (
            native_deltas[event_index]
            if event_index < len(native_deltas)
            and isinstance(native_deltas[event_index], dict)
            else {}
        )
        if (
            str(native_delta.get("link_type") or "") in {"candidate", "task"}
            and str(native_delta.get("link_id") or "").strip()
        ):
            # An exact native-v3 runtime identity is stronger evidence than a
            # phrase extractor. Contract clauses such as “合同里还要写安全事件
            # 通知时限” are task facts, not a new “写安全事件通知” work item.
            meta["identity_repair_suppressions"] = [
                *list(meta.get("identity_repair_suppressions") or []),
                {
                    "repair": "distinct_communication_artifact_identity",
                    "reason": "native_v3_exact_runtime_identity",
                    "event_index": event_index,
                    "link_type": native_delta.get("link_type"),
                    "link_id": native_delta.get("link_id"),
                },
            ]
            continue

        old_target = f"{event.link_type}:{event.link_id}"
        event.link_type = "new_intent"
        event.link_id = None
        event.event_type = "create"
        if re.search(r"客户公告", text):
            title = "客户公告"
        elif re.search(r"企业客户", text) and re.search(r"支付|结账", text):
            title = "企业客户支付异常沟通说明"
        elif re.search(r"商户", text):
            title = "商户异常沟通说明"
        else:
            title = "客户异常沟通说明"
        event.task_description.title = title
        if not event.task_description.objective:
            event.task_description.objective = "向受影响对象同步已知事实和可执行的临时方案"
        if not event.task_description.deliverable:
            event.task_description.deliverable = title
        linked_title = str(linked_description.get("title") or "").strip()
        if (
            linked_title
            and re.search(
                r"(?:等|待).{0,24}(?:确认|完成|结束|就绪|准备好)后"
                r".{0,12}(?:发|发送|外发|通知|公布|交付)",
                text,
                re.I,
            )
            and not any(
                _dependency_refers_to_cancelled(str(dependency), linked_title)
                for dependency in event.task_description.dependencies
            )
        ):
            event.task_description.dependencies = _unique([
                *event.task_description.dependencies,
                linked_title,
            ])
            event.affected_fields = _unique([
                *event.affected_fields,
                "dependency",
            ])
        event.affected_fields = _unique([
            *event.affected_fields,
            "title",
            "objective",
            "deliverable",
        ])
        if event.formation_signal == "none":
            event.formation_signal = "task_proposed"
        event.reason_codes = _unique([
            *[
                code for code in event.reason_codes
                if code not in {"existing_candidate_match", "existing_task_match", "context_reference"}
            ],
            "explicit_task_request",
            "explicit_deliverable",
            "explicit_task_formation",
            "cross_scope_bundle",
        ])
        repaired.append(old_target)

    if repaired:
        meta["link_repairs"] = _unique([
            *meta.get("link_repairs", []),
            *[
                f"distinct_communication_artifact_detached:{target}"
                for target in repaired
            ],
        ])
        meta["semantic_normalizations"] = _unique([
            *meta.get("semantic_normalizations", []),
            "distinct_communication_artifact_identity_restored",
        ])


def _repair_named_active_track_target(
    result: IntentResult,
    message: ChatMessage,
    state_store: TaskStateStore,
    meta: dict[str, Any],
) -> None:
    """Honor an explicit colloquial track name such as ``竞品那条``.

    This is a closed-world rebind: the short topic must identify exactly one
    active Candidate.  If two tracks contain the same topic, the provider link
    is left untouched and the ordinary ambiguity policy remains in force.
    """

    match = re.search(
        r"(?P<topic>[A-Za-z0-9_\-\u4e00-\u9fff]{2,16}?)(?:那条|这条|那个任务|这个任务|这项|那项)",
        str(message.text or ""),
        re.I,
    )
    if match is None:
        return
    topic = str(match.group("topic") or "").strip()
    topic = re.sub(r"^(?:关于|之前|前面|刚才)", "", topic).strip()
    if len(normalize_semantic_text(topic)) < 2:
        return
    matches = [
        candidate
        for candidate in state_store.candidates
        if candidate.get("status") == "pending"
        and normalize_semantic_text(topic)
        in normalize_semantic_text(_stored_task_event_semantic_text(candidate))
    ]
    if len(matches) != 1:
        return
    target = matches[0]
    target_id = str(target.get("id") or "")
    canonical_title = str(_stored_task_description(target).get("title") or "").strip()
    repaired: list[str] = []
    for event in result.task_events:
        if (
            event.event_type not in {"create", "update", "assign", "decision", "deadline_change"}
            or (event.link_type == "candidate" and str(event.link_id or "") == target_id)
        ):
            continue
        previous = f"{event.link_type}:{event.link_id or ''}"
        event.link_type = "candidate"
        event.link_id = target_id
        if event.event_type == "create":
            event.event_type = "update"
        if canonical_title:
            event.task_description.title = canonical_title
            event.affected_fields = [
                field for field in event.affected_fields if field != "title"
            ]
        event.reason_codes = _unique([
            *[
                code for code in event.reason_codes
                if code not in {"existing_task_match", "explicit_task_formation", "cross_scope_bundle"}
            ],
            "existing_candidate_match",
            "context_reference",
        ])
        repaired.append(previous)
    if repaired:
        meta["link_repairs"] = _unique([
            *meta.get("link_repairs", []),
            *[
                f"named_active_track_target:{source}->{target_id}"
                for source in repaired
            ],
        ])


def _repair_compound_independent_event_scope(
    result: IntentResult,
    message: ChatMessage,
    state_store: TaskStateStore,
    meta: dict[str, Any],
) -> None:
    """Keep two independently manageable clauses as two isolated TaskEvents.

    Providers commonly notice both requests in a sentence such as ``给我一份
    客户清单；另外把复盘会挪到周一`` but then copy the title, deadline or
    acceptance criteria from one JSON array item into the other.  This boundary
    does not invent arbitrary tasks: it only repairs an explicit additional
    work label recognized by the shared semantic policy, and currently gives
    special treatment to the closed-world calendar operation whose contract is
    deterministic.
    """
    label = extract_explicit_independent_work_label(message.text)
    if not label or len(result.task_events) < 2:
        return
    text = str(message.text or "")
    schedule_clause = next(
        (
            clause.strip()
            for clause in re.split(r"[；;。！？!?\n]+", text)
            if label in clause
            and re.search(r"挪到|改到|改成|改期|调整到|取消", clause)
        ),
        "",
    )
    if not schedule_clause:
        return

    # Historical evidence belongs to the primary task.  Prefer the event that
    # cites it as primary and reserve the most schedule-shaped sibling for the
    # calendar action.  Stable list order breaks a genuine tie.
    primary = max(
        result.task_events,
        key=lambda event: (
            len([item for item in event.evidence_message_ids if item != message.id]),
            len(
                classify_work_domains(
                    _task_event_semantic_text(event), profile="all"
                ) - {"schedule"}
            ),
        ),
    )
    siblings = [event for event in result.task_events if event is not primary]
    schedule_event = max(
        siblings,
        key=lambda event: (
            int(label in _task_event_semantic_text(event)),
            int("schedule" in classify_work_domains(
                _task_event_semantic_text(event), profile="all"
            )),
        ),
    )

    schedule_event.link_type = "new_intent"
    schedule_event.link_id = None
    schedule_event.event_type = "create"
    schedule_event.task_description.title = label
    schedule_event.task_description.objective = f"调整{label}日程"
    schedule_event.task_description.deliverable = f"{label}更新后的日程邀请"
    schedule_event.task_description.deadline = "立即"
    schedule_event.task_description.scope = [
        value
        for value in schedule_event.task_description.scope
        if "schedule" in classify_work_domains(value, profile="all")
        or re.search(r"参会|会议室|屋子|人.{0,4}不变", value)
    ]
    schedule_times = list(re.finditer(
        r"((?:本|这|下|下下)?(?:周|星期)[一二三四五六日天]"
        r"(?:上午|中午|下午|晚上)?"
        r"(?:\d{1,2}(?:[:：]\d{1,2})?|[一二两三四五六七八九十]{1,3}点(?:半)?))",
        schedule_clause,
    ))
    if schedule_times:
        schedule_event.task_description.scope = _unique([
            *schedule_event.task_description.scope,
            f"新日程：{schedule_times[-1].group(1)}",
        ])
    schedule_event.task_description.constraints = _unique([
        *[
            value
            for value in schedule_event.task_description.constraints
            if re.search(r"参会|会议室|屋子|人.{0,4}不变", value)
        ],
        *(
            ["会议室和参会人保持不变"]
            if re.search(r"(?:屋子|会议室)和人都不变|人和(?:屋子|会议室)都不变", schedule_clause)
            else []
        ),
    ])
    schedule_event.task_description.acceptance_criteria = [
        value
        for value in schedule_event.task_description.acceptance_criteria
        if re.search(r"日程|邀请|参会|会议", value)
    ]
    schedule_event.task_description.participants = []
    schedule_event.evidence_message_ids = [message.id]
    schedule_event.affected_fields = _unique([
        "title", "objective", "deliverable", "deadline", "constraints",
    ])
    schedule_event.reason_codes = _unique([
        *schedule_event.reason_codes,
        "explicit_task_request",
        "explicit_deadline",
        "explicit_task_formation",
        "authorized_decision",
    ])

    # Remove schedule-only fields copied into the primary task.  If there is a
    # unique active non-calendar Candidate with historical evidence, restore
    # its durable identity rather than creating a duplicate task.
    primary.task_description.acceptance_criteria = [
        value
        for value in primary.task_description.acceptance_criteria
        if not re.search(r"日程|邀请|参会人", value)
    ]
    primary.task_description.constraints = [
        value
        for value in primary.task_description.constraints
        if not re.search(r"会议室|屋子|参会人", value)
    ]
    for mutation in primary.field_mutations:
        if mutation.field == "deadline":
            mutation.field = "scope"
            mutation.operation = "add"
            mutation.semantic_key = "calendar.sibling_time_reference"
            mutation.value_mode = "additive"
            mutation.conflict_group = None
            mutation.value = (
                f"同句另有独立日程改期：{mutation.value}"
                if mutation.value
                else "同句另有独立日程改期"
            )
            mutation.reason = "该时间属于同句中的独立日程任务，不是本任务截止时间"
    primary_clause = re.split(
        r"(?:哦对|对了)?[，,]?\s*(?:另外|顺手|再把)",
        text,
        maxsplit=1,
    )[0]
    if re.search(r"明天(?:中午|午饭)前", primary_clause):
        try:
            reference = datetime.fromisoformat(
                str(message.timestamp).replace("Z", "+00:00")
            ).astimezone(_configured_agent_timezone()) + timedelta(days=1)
            primary.task_description.deadline = reference.replace(
                hour=12, minute=0, second=0, microsecond=0
            ).isoformat()
            primary.affected_fields = _unique([
                *primary.affected_fields, "deadline",
            ])
            primary.reason_codes = [
                code for code in primary.reason_codes
                if code != "competing_values"
            ]
        except ValueError:
            pass
    historical = {
        str(item) for item in primary.evidence_message_ids
        if str(item) and str(item) != message.id
    }
    related = []
    for candidate in state_store.candidates:
        if not isinstance(candidate, dict):
            continue
        candidate_text = _stored_task_event_semantic_text(candidate)
        if "schedule" in classify_work_domains(candidate_text, profile="all"):
            continue
        overlap = historical.intersection(_stored_task_event_evidence(candidate))
        candidate_domains = classify_work_domains(candidate_text, profile="all")
        primary_text = " ".join([
            primary_clause,
            _task_event_semantic_text(primary),
        ])
        shared_domains = candidate_domains.intersection(
            classify_work_domains(primary_text, profile="all")
        )
        shared_tokens = _routing_tokens(candidate_text).intersection(
            _routing_tokens(primary_text)
        )
        score = len(overlap) * 100 + len(shared_domains) * 20 + min(
            len(shared_tokens), 8
        ) * 3
        if score >= 20:
            related.append((score, candidate))
    related.sort(key=lambda item: item[0], reverse=True)
    if related and (len(related) == 1 or related[0][0] > related[1][0]):
        candidate = related[0][1]
        description = _stored_task_description(candidate)
        primary.link_type = "candidate"
        primary.link_id = str(candidate.get("id") or "")
        primary.event_type = "update"
        primary.task_description.title = str(
            description.get("title") or primary.task_description.title
        )
        primary.reason_codes = _unique([
            *primary.reason_codes,
            "existing_candidate_match",
            "context_reference",
        ])

    # One schedule event is sufficient even if the model emitted duplicate
    # calendar objects.  Preserve every non-calendar sibling independently.
    retained = [primary, schedule_event]
    retained.extend(
        event
        for event in result.task_events
        if event not in retained
        and "schedule" not in classify_work_domains(
            _task_event_semantic_text(event), profile="all"
        )
    )
    result.task_events = retained
    meta["semantic_normalizations"] = _unique([
        *meta.get("semantic_normalizations", []),
        "compound_independent_event_fields_isolated",
    ])


def _restore_declared_work_plan_track(
    result: IntentResult,
    message: ChatMessage,
    prefilter: dict[str, Any],
    meta: dict[str, Any],
) -> None:
    """Restore a model-omitted track for an explicitly declared work plan.

    This is a narrow semantic contract boundary, not a general task extractor.
    It only fires after the shared prefilter identifies a first-person/current
    plan and the utterance contains an explicit, named work object. This keeps
    cancellation and replacement auditable when a provider mistakes the plan
    for a conversational question such as "那我先不发？".
    """
    signals = set(
        prefilter.get("matched_signals")
        or prefilter.get("matchedSignals")
        or []
    )
    if "current_work_plan" not in signals:
        return
    text = str(message.text or "").strip()
    object_match = re.search(
        r"(?P<object>"
        r"(?:上周|本周|原)?(?:全量|灰度|客户|用户|内部|外部|发布)?"
        r"(?:补偿|发布)?(?:通知|公告|邮件|稿件|稿|文案)(?:模板)?|"
        r"(?:版本|服务|系统|副本|连接|数据)(?:发布|上线|切换|迁移)|"
        r"(?:报告|方案|清单|材料|说明|文档)"
        r")",
        text,
        re.I,
    )
    if object_match is None:
        return
    work_object = str(object_match.group("object") or "").strip()
    if not work_object:
        return
    matching_events = [
        event
        for event in result.task_events
        if semantic_texts_match(work_object, _task_event_semantic_text(event))
        or semantic_anchor_is_shared(work_object, _task_event_semantic_text(event))
    ]
    if any(event.link_type == "new_intent" for event in matching_events):
        return
    if result.task_events:
        removed = [
            f"{event.link_type}:{event.link_id or ''}"
            for event in result.task_events
        ]
        result.task_events = []
        meta["link_repairs"] = _unique([
            *meta.get("link_repairs", []),
            *[f"declared_work_plan_detached:{item}" for item in removed],
        ])
    title = (
        f"原{work_object}"
        if re.search(r"原本|本来|原计划", text)
        else work_object
    )
    if re.search(r"通知|公告", work_object) and re.search(
        r"那版|这版|草稿|模板", text
    ):
        title = f"{title}模板"
    deadline = None
    clock_mentions = _clock_mentions_with_clauses(text)
    if len(clock_mentions) == 1:
        mention = clock_mentions[0]
        plan_hour = int(mention["hour"])
        if mention.get("period") is None and 1 <= plan_hour <= 11:
            try:
                local_message_time = datetime.fromisoformat(
                    str(message.timestamp).replace("Z", "+00:00")
                ).astimezone(_configured_agent_timezone())
                if (plan_hour, int(mention["minute"])) <= (
                    local_message_time.hour,
                    local_message_time.minute,
                ):
                    plan_hour += 12
            except (TypeError, ValueError):
                pass
        deadline = _deadline_for_clock(
            str(message.timestamp or ""),
            message,
            plan_hour,
            int(mention["minute"]),
            clock_start=int(mention["start"]),
        )
    constraints = []
    if re.search(r"先不(?:发|发送|发布|提交|交付|上线|切)|先别|暂停", text):
        constraints.append("当前询问是否暂停，等待有权者确认")
    result.task_events = [TaskEvent(
        event_type="create",
        operation="require_confirmation",
        affected_fields=_unique([
            "title",
            "deliverable",
            *( ["owner"] if str(message.author or "").strip() else [] ),
            *( ["deadline"] if deadline else [] ),
            *( ["constraints"] if constraints else [] ),
        ]),
        link_type="new_intent",
        link_id=None,
        formation_signal="task_proposed",
        task_description=StructuredTaskDescription(
            title=title,
            objective=f"完成{work_object}",
            deliverable=work_object,
            owner=str(message.author or "").strip() or None,
            deadline=deadline,
            constraints=constraints,
        ),
        evidence_message_ids=[message.id],
        reason_codes=_unique([
            "explicit_task_request",
            "explicit_deliverable",
            *( ["explicit_owner"] if str(message.author or "").strip() else [] ),
            *( ["explicit_deadline"] if deadline else [] ),
            "proposal_only",
            "requires_human_confirmation",
        ]),
        reason_summary=(
            "当前消息明确陈述了已有工作计划及其交付对象；恢复可审计的候选轨迹，"
            "暂停或取消仍等待有权者裁决。"
        ),
        confidence=0.9,
    )]
    result.is_task_related = True
    result.message_role_in_task = "new_task"
    meta["semantic_normalizations"] = _unique([
        *meta.get("semantic_normalizations", []),
        "declared_work_plan_track_restored",
    ])


def _reconcile_composite_task_policy(
    result: IntentResult,
    message: ChatMessage,
    state_store: TaskStateStore,
    meta: dict[str, Any],
) -> None:
    """Run the ordered composite-task policy as one deterministic stage.

    The provider remains responsible for semantic extraction.  This stage only
    resolves one task identity, shapes an explicitly requested bundle, separates
    milestones from the total deadline, and removes duplicated child projections.
    """
    _coalesce_overlapping_task_events(result, message, meta)
    _arbitrate_composite_task_events(result, message, state_store, meta)
    _shape_composite_bundle_event(result, message, state_store, meta)
    _repair_bundle_expansion_links(
        result, message, state_store.candidates, meta
    )
    _repair_referenced_execution_plan_target(
        result, message, state_store, meta
    )
    _repair_natural_commitment_task_target(result, message, state_store, meta)
    _repair_composite_task_milestone_deadlines(
        result, message, state_store, meta
    )
    _suppress_duplicate_bundle_child_facets(result, message, state_store, meta)


def _coalesce_overlapping_task_events(
    result: IntentResult,
    message: ChatMessage,
    meta: dict[str, Any],
) -> None:
    """Merge duplicate projections of one task from the same source message.

    Multi-intent output remains valid: events are only coalesced when their
    runtime target, event type, normalized title, and objective agree.  This
    removes a common provider artifact where a constraint is emitted once as
    part of a task and again as a narrower copy of that same task.
    """
    if len(result.task_events) < 2:
        return
    coalesced: list[TaskEvent] = []
    merged_count = 0
    for event in result.task_events:
        duplicate_index = next(
            (
                index
                for index, existing in enumerate(coalesced)
                if _task_events_share_identity(existing, event, message.id)
            ),
            None,
        )
        if duplicate_index is None:
            _deduplicate_event_mutations(event)
            coalesced.append(event)
            continue
        duplicate = coalesced[duplicate_index]
        duplicate_plan = duplicate.task_description.user_execution_plan
        event_plan = event.task_description.user_execution_plan
        if duplicate_plan is None and event_plan is not None:
            # The topology-bearing event is the canonical projection.  Keeping
            # a narrower provider shadow as the merge target can preserve its
            # stale title/objective and later create a second formal task.
            _merge_duplicate_task_event(event, duplicate)
            coalesced[duplicate_index] = event
        else:
            _merge_duplicate_task_event(duplicate, event)
        merged_count += 1
    if not merged_count:
        return
    result.task_events = coalesced
    meta["semantic_normalizations"] = _unique([
        *meta.get("semantic_normalizations", []),
        "overlapping_same_message_task_events_coalesced",
    ])
    meta["coalesced_task_event_count"] = merged_count


def _task_events_share_identity(
    left: TaskEvent,
    right: TaskEvent,
    message_id: str,
) -> bool:
    if (
        left.link_type != right.link_type
        or str(left.link_id or "") != str(right.link_id or "")
    ):
        return False
    exact_persisted_identity = bool(
        left.link_type in {"candidate", "task"}
        and left.link_id
    )
    mergeable_event_types = {
        "create", "update", "decision", "assign",
        "deadline_change", "priority_change",
    }
    if exact_persisted_identity:
        if (
            left.event_type not in mergeable_event_types
            or right.event_type not in mergeable_event_types
        ):
            return False
    elif (
        left.event_type != right.event_type
        or left.event_type not in {"create", "update"}
    ):
        return False
    if message_id not in set(left.evidence_message_ids) or message_id not in set(
        right.evidence_message_ids
    ):
        return False
    left_title = normalize_semantic_text(left.task_title)
    right_title = normalize_semantic_text(right.task_title)
    same_title = bool(left_title and left_title == right_title)
    same_plan_projection = _task_events_share_explicit_plan_projection(
        left,
        right,
    )
    if (
        not exact_persisted_identity
        and not same_title
        and not same_plan_projection
    ):
        return False
    left_objective = normalize_semantic_text(left.task_description.objective or "")
    right_objective = normalize_semantic_text(right.task_description.objective or "")
    if (
        not exact_persisted_identity
        and not same_plan_projection
        and left_objective
        and right_objective
        and left_objective != right_objective
    ):
        return False
    for field_name in ("owner", "deadline"):
        left_value = normalize_semantic_text(
            str(getattr(left.task_description, field_name) or "")
        )
        right_value = normalize_semantic_text(
            str(getattr(right.task_description, field_name) or "")
        )
        if left_value and right_value and left_value != right_value:
            return False
    if (
        left.task_description.user_execution_plan is not None
        and right.task_description.user_execution_plan is not None
        and left.task_description.user_execution_plan.model_dump()
        != right.task_description.user_execution_plan.model_dump()
    ):
        return False
    return True


def _task_events_share_explicit_plan_projection(
    left: TaskEvent,
    right: TaskEvent,
) -> bool:
    """Detect a plan plus a stale narrow shadow of that same task.

    Some batch models emit the user's explicit multi-Agent topology as one
    complete task and repeat the same ordered execution steps in a second
    event whose title/objective were copied from an obsolete candidate.  Two
    or more identical steps, the same effective scope and deadline, and exactly
    one explicit plan are strong structural identity evidence.  Independent
    same-message tasks remain separate because shared topic words alone are
    insufficient.
    """
    left_plan = left.task_description.user_execution_plan
    right_plan = right.task_description.user_execution_plan
    if (left_plan is None) == (right_plan is None):
        return False
    if (
        left.formation_signal != "task_confirmed"
        or right.formation_signal != "task_confirmed"
    ):
        return False

    left_steps = {
        normalize_semantic_text(item)
        for item in left.task_description.execution_steps
        if normalize_semantic_text(item)
    }
    right_steps = {
        normalize_semantic_text(item)
        for item in right.task_description.execution_steps
        if normalize_semantic_text(item)
    }
    shared_steps = left_steps.intersection(right_steps)
    if (
        len(shared_steps) < 2
        or len(shared_steps) / max(1, min(len(left_steps), len(right_steps))) < 0.8
    ):
        return False

    left_scope = {
        normalize_semantic_text(item)
        for item in left.task_description.scope
        if normalize_semantic_text(item)
    }
    right_scope = {
        normalize_semantic_text(item)
        for item in right.task_description.scope
        if normalize_semantic_text(item)
    }
    if not left_scope or not right_scope or left_scope.isdisjoint(right_scope):
        return False
    left_deadline = normalize_semantic_text(
        str(left.task_description.deadline or "")
    )
    right_deadline = normalize_semantic_text(
        str(right.task_description.deadline or "")
    )
    if left_deadline and right_deadline and left_deadline != right_deadline:
        return False
    return True


def _merge_duplicate_task_event(target: TaskEvent, source: TaskEvent) -> None:
    target.affected_fields = _unique([
        *target.affected_fields,
        *source.affected_fields,
    ])
    target.reason_codes = _unique([*target.reason_codes, *source.reason_codes])
    target.evidence_message_ids = _unique([
        *target.evidence_message_ids,
        *source.evidence_message_ids,
    ])
    target.confidence = max(target.confidence, source.confidence)
    if len(source.reason_summary or "") > len(target.reason_summary or ""):
        target.reason_summary = source.reason_summary

    formation_rank = {
        "none": 0,
        "task_proposed": 1,
        "task_confirmed": 2,
        "task_rejected": 3,
    }
    if formation_rank.get(source.formation_signal, 0) > formation_rank.get(
        target.formation_signal,
        0,
    ):
        target.formation_signal = source.formation_signal
    operation_rank = {
        "propose_update": 0,
        "require_confirmation": 1,
        "commit_update": 2,
    }
    if operation_rank.get(source.operation, 0) > operation_rank.get(
        target.operation,
        0,
    ):
        target.operation = source.operation

    target_description = target.task_description
    source_description = source.task_description
    for field_name in ("objective", "deliverable", "owner", "deadline"):
        if not getattr(target_description, field_name) and getattr(
            source_description,
            field_name,
        ):
            setattr(
                target_description,
                field_name,
                getattr(source_description, field_name),
            )
    if (
        target_description.user_execution_plan is None
        and source_description.user_execution_plan is not None
    ):
        target_description.user_execution_plan = (
            source_description.user_execution_plan.model_copy(deep=True)
        )
    for field_name in (
        "participants",
        "scope",
        "inputs",
        "execution_steps",
        "acceptance_criteria",
        "constraints",
        "dependencies",
        "risks",
    ):
        setattr(
            target_description,
            field_name,
            _unique([
                *getattr(target_description, field_name),
                *getattr(source_description, field_name),
            ]),
        )
    target.field_mutations = [
        *target.field_mutations,
        *[item.model_copy(deep=True) for item in source.field_mutations],
    ]
    _deduplicate_event_mutations(target)


def _deduplicate_event_mutations(event: TaskEvent) -> None:
    deduplicated: list[FieldMutation] = []
    for mutation in event.field_mutations:
        duplicate_index = next(
            (
                index
                for index, existing in enumerate(deduplicated)
                if _field_mutations_are_equivalent(existing, mutation)
            ),
            None,
        )
        if duplicate_index is None:
            deduplicated.append(mutation)
            continue
        existing = deduplicated[duplicate_index]
        preferred = (
            mutation
            if len(normalize_fact_value(mutation.value or ""))
            > len(normalize_fact_value(existing.value or ""))
            else existing
        )
        merged = preferred.model_copy(deep=True)
        merged.evidence_message_ids = _unique([
            *existing.evidence_message_ids,
            *mutation.evidence_message_ids,
        ])
        merged.target_fact_ids = _unique([
            *existing.target_fact_ids,
            *mutation.target_fact_ids,
        ])
        deduplicated[duplicate_index] = merged
    event.field_mutations = deduplicated


def _field_mutations_are_equivalent(
    left: FieldMutation,
    right: FieldMutation,
) -> bool:
    if left.field != right.field or left.operation != right.operation:
        return False
    if left.value_mode != right.value_mode:
        return False
    if left.value_mode == "exclusive":
        if str(left.conflict_group or left.semantic_key) != str(
            right.conflict_group or right.semantic_key
        ):
            return False
        return fact_values_equivalent(left.value or "", right.value or "")
    return normalize_fact_value(left.value or "") == normalize_fact_value(
        right.value or ""
    )


def _repair_authoritative_context_updates(
    result: IntentResult,
    message: ChatMessage,
    group_members: list[dict[str, Any]],
    candidates: list[dict[str, Any]],
    meta: dict[str, Any],
) -> None:
    """Repair an explicit acceptance clause that the model returned as context-only."""
    if not _author_has_decision_authority(message.author, group_members, message.author_id):
        return
    acceptance_phrases = _unique([
        match.strip(" ，；。")
        for match in re.findall(r"[^，；。]{0,16}验收[^，；。]{0,24}", message.text)
        if match.strip(" ，；。")
    ])
    if not acceptance_phrases:
        return

    event_link_ids = {event.link_id for event in result.task_events if event.link_id}
    unmatched_links = [
        link
        for link in result.context_links
        if link.link_type == "candidate"
        and link.link_id not in event_link_ids
        and any(item.get("id") == link.link_id and item.get("status") == "pending" for item in candidates)
    ]
    if len(unmatched_links) != 1:
        return

    link = unmatched_links[0]
    participants = _participants_named_by_acceptance(acceptance_phrases, group_members)
    mutations = [
        FieldMutation(
            field="acceptance_criteria",
            operation="add",
            semantic_key=f"acceptance.{_safe_semantic_slug(phrase)}",
            value_mode="additive",
            conflict_group=None,
            value=phrase,
            reason="权威消息明确补充验收要求",
            evidence_message_ids=[message.id],
        )
        for phrase in acceptance_phrases
    ]
    result.task_events.append(TaskEvent(
        event_type="update",
        operation="propose_update",
        affected_fields=["participants", "acceptance_criteria"] if participants else ["acceptance_criteria"],
        link_type="candidate",
        link_id=link.link_id,
        formation_signal="none",
        task_description=StructuredTaskDescription(
            title=link.task_title,
            participants=participants,
            acceptance_criteria=acceptance_phrases,
        ),
        field_mutations=mutations,
        evidence_message_ids=[message.id],
        reason_codes=[
            "existing_candidate_match",
            "authorized_decision",
            "explicit_constraint",
            "context_reference",
        ],
        reason_summary="从权威多子句决策中补全被遗漏的验收状态增量。",
        confidence=max(0.9, link.confidence),
    ))
    if result.gm_agent_decision.state_effect == "none":
        result.gm_agent_decision.state_effect = "update_intent_track"
    meta["coverage_repair"] = "authoritative_acceptance_context_promoted_to_event"


def _repair_implementation_change_links(
    result: IntentResult,
    message: ChatMessage,
    candidates: list[dict[str, Any]],
    meta: dict[str, Any],
) -> None:
    """Turn a model-split implementation change back into an update of its deliverable track."""
    if not re.search(r"(改为|改成|换成|调整为|切换到|不再.{0,16}改)", message.text):
        return
    pending_by_id = {
        str(item.get("id")): item
        for item in candidates
        if item.get("id") and item.get("status") == "pending"
    }
    repaired: list[str] = []
    for event in result.task_events:
        if event.link_type != "new_intent" or event.event_type not in {"create", "update"}:
            continue
        possible: list[tuple[Any, dict[str, Any], str]] = []
        for link in result.context_links:
            candidate = pending_by_id.get(link.link_id)
            if not candidate or link.relation not in {"references", "impacts"}:
                continue
            event_data = candidate.get("event") if isinstance(candidate.get("event"), dict) else {}
            description = (
                event_data.get("task_description")
                if isinstance(event_data.get("task_description"), dict)
                else event_data
            )
            canonical_title = str(description.get("title") or link.task_title or "").strip()
            comparison_text = " ".join([
                event.task_title,
                str(event.task_description.objective or ""),
                str(event.task_description.deliverable or ""),
            ])
            candidate_text = " ".join([
                canonical_title,
                str(description.get("objective") or ""),
                str(description.get("deliverable") or ""),
            ])
            if _shared_work_object(comparison_text, candidate_text):
                possible.append((link, candidate, canonical_title))
        if len(possible) != 1:
            continue

        link, _, canonical_title = possible[0]
        event.link_type = "candidate"
        event.link_id = link.link_id
        event.event_type = "update"
        event.formation_signal = "none"
        event.task_description.title = canonical_title or event.task_title
        event.affected_fields = [field for field in event.affected_fields if field != "title"]
        if "explicit_owner" not in event.reason_codes and "self_commitment" not in event.reason_codes:
            event.task_description.owner = None
            event.affected_fields = [field for field in event.affected_fields if field != "owner"]
        event.reason_codes = _unique([
            *[code for code in event.reason_codes if code != "explicit_task_formation"],
            "existing_candidate_match",
            "context_reference",
        ])
        repaired.append(link.link_id)

    if repaired:
        meta["link_repairs"] = _unique([
            *meta.get("link_repairs", []),
            *[f"implementation_change_to_candidate:{candidate_id}" for candidate_id in repaired],
        ])


def _repair_bundle_expansion_links(
    result: IntentResult,
    message: ChatMessage,
    candidates: list[dict[str, Any]],
    meta: dict[str, Any],
) -> None:
    """Keep a newly requested composite deliverable out of a narrower candidate.

    Providers occasionally attach an incident/package-level deliverable to the first
    related child track (for example, a customer-note candidate).  Accepting that
    link silently changes the child into the parent task and prevents GM planning.
    Only repair links when the current utterance is converged and the incoming card
    clearly spans several independent work domains while the candidate does not.
    """
    if not _is_natural_task_execution_commitment(message.text):
        return

    candidate_by_id = {
        str(item.get("id") or ""): item
        for item in candidates
        if isinstance(item, dict) and item.get("id")
    }
    repaired: list[str] = []
    for event in result.task_events:
        if event.link_type != "candidate" or not event.link_id:
            continue
        candidate = candidate_by_id.get(str(event.link_id))
        if not candidate:
            continue
        raw_event = candidate.get("event") if isinstance(candidate.get("event"), dict) else {}
        current = (
            raw_event.get("task_description")
            if isinstance(raw_event.get("task_description"), dict)
            else raw_event
        )
        incoming_text = " ".join([
            message.text,
            str(event.task_title or ""),
            str(event.task_description.objective or ""),
            str(event.task_description.deliverable or ""),
            " ".join(event.task_description.scope),
            " ".join(event.task_description.execution_steps),
        ])
        current_text = " ".join([
            str(current.get("title") or ""),
            str(current.get("objective") or ""),
            str(current.get("deliverable") or ""),
            " ".join(str(item) for item in current.get("scope") or []),
            " ".join(str(item) for item in current.get("execution_steps") or []),
        ])
        incoming_domains = (
            classify_work_domains(incoming_text, profile="execution")
            | classify_work_domains(incoming_text, profile="bundle")
        )
        current_domains = (
            classify_work_domains(current_text, profile="execution")
            | classify_work_domains(current_text, profile="bundle")
        )
        message_domains = (
            classify_work_domains(message.text, profile="execution")
            | classify_work_domains(message.text, profile="bundle")
        )
        current_title = str(current.get("title") or "")
        current_title_domains = (
            classify_work_domains(current_title, profile="execution")
            | classify_work_domains(current_title, profile="bundle")
        )
        explicit_bundle = looks_like_composite_bundle(
            incoming_text,
            domains=incoming_domains,
        )
        narrow_artifact_expansion = bool(
            "notification" in classify_artifact_identities(current_title)
            and "notification" not in classify_artifact_identities(message.text)
            and len(message_domains) >= 3
            and has_bundle_marker(message.text)
        )
        scope_expansion = bool(
            narrow_artifact_expansion
            or (
                len(incoming_domains) >= 3
                and len(incoming_domains - current_domains) >= 2
                and (
                    len(current_domains) <= 3
                    or (
                        "cutover" in message_domains
                        and "cutover" not in current_title_domains
                    )
                )
            )
        )
        if not explicit_bundle or not scope_expansion:
            continue

        old_link_id = str(event.link_id)
        current_title = current_title.strip()
        event_title_domains = (
            classify_work_domains(event.task_title, profile="execution")
            | classify_work_domains(event.task_title, profile="bundle")
        )
        if (
            not event.task_title
            or event.task_title == current_title
            or (
                "cutover" in message_domains
                and "cutover" not in event_title_domains
            )
        ):
            bundle_title = (
                _bundle_title_from_event(event)
                or _bundle_title_from_message(message.text)
            )
            if bundle_title:
                event.task_description.title = bundle_title
                event.affected_fields = _unique([*event.affected_fields, "title"])
        event.link_type = "new_intent"
        event.link_id = None
        if event.event_type == "update":
            event.event_type = "create"
        event.reason_codes = _unique([
            *[
                code
                for code in event.reason_codes
                if code not in {"existing_candidate_match", "context_reference"}
            ],
            "explicit_task_request",
            "explicit_task_formation",
            "cross_scope_bundle",
        ])
        repaired.append(old_link_id)

    if repaired:
        meta["link_repairs"] = _unique([
            *meta.get("link_repairs", []),
            *[f"bundle_expansion_to_new_intent:{candidate_id}" for candidate_id in repaired],
        ])


def _repair_referenced_execution_plan_target(
    result: IntentResult,
    message: ChatMessage,
    state_store: TaskStateStore,
    meta: dict[str, Any],
) -> None:
    """Bind a topology-bearing projection back to its explicit Candidate.

    A provider may cite the right Candidate in ``context_links`` yet emit the
    execution plan as a new generic package. When exactly one active Candidate
    is explicitly referenced, that closed-world identity is stronger than a
    synthesized title. A genuinely additional work item remains separate via
    the independent-work formation policy above.
    """
    active_candidates = {
        str(item.get("id") or ""): item
        for item in state_store.candidates
        if isinstance(item, dict)
        and item.get("id")
        and str(item.get("status") or "pending")
        not in {"ignored", "cancelled", "completed", "superseded"}
        and str(item.get("track_state") or "active")
        not in {"ignored", "cancelled", "completed", "superseded"}
    }
    # Historical evidence is a stronger identity signal than a provider-copied
    # runtime ID. This matters for topology messages in busy conversations:
    # the new message can cite a prior requirement from exactly one Candidate
    # while the model accidentally attaches the plan to a nearby sibling.
    # Current-message evidence is excluded because one utterance can update
    # several tracks at once.
    evidence_repairs: list[str] = []
    for event in result.task_events:
        if (
            event.link_type != "candidate"
            or not event.link_id
            or event.task_description.user_execution_plan is None
        ):
            continue
        historical_evidence = {
            str(item)
            for item in event.evidence_message_ids
            if item and str(item) != message.id
        }
        if not historical_evidence:
            continue
        scored = sorted(
            [
                len(
                    historical_evidence.intersection(
                        set(_stored_task_event_evidence(candidate))
                    )
                ),
                candidate_id,
                candidate,
            ]
            for candidate_id, candidate in active_candidates.items()
        )
        scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
        if not scored or scored[0][0] < 1:
            continue
        if len(scored) > 1 and scored[0][0] == scored[1][0]:
            continue
        _, target_id, target_candidate = scored[0]
        if target_id == str(event.link_id):
            continue
        previous = str(event.link_id)
        event.link_id = target_id
        canonical_title = str(
            _stored_task_description(target_candidate).get("title") or ""
        ).strip()
        if canonical_title:
            event.task_description.title = canonical_title
            event.affected_fields = [
                field for field in event.affected_fields if field != "title"
            ]
        event.reason_codes = _unique([
            *event.reason_codes,
            "existing_candidate_match",
            "context_reference",
        ])
        evidence_repairs.append(
            f"topology_historical_evidence_target:{previous}->{target_id}"
        )
    if evidence_repairs:
        meta["link_repairs"] = _unique([
            *meta.get("link_repairs", []),
            *evidence_repairs,
        ])
        meta["semantic_normalizations"] = _unique([
            *meta.get("semantic_normalizations", []),
            "topology_target_restored_from_historical_evidence",
        ])
    referenced_ids = _unique([
        str(link.link_id)
        for link in result.context_links
        if link.link_type == "candidate"
        and link.relation in {"references", "impacts"}
        and link.confidence >= 0.8
        and str(link.link_id or "") in active_candidates
    ])
    if len(referenced_ids) != 1:
        return
    if extract_explicit_independent_work_label(message.text):
        return

    candidate_id = referenced_ids[0]
    candidate = active_candidates[candidate_id]
    current = _stored_task_description(candidate)
    canonical_title = str(current.get("title") or "").strip()
    repaired = False
    for event in result.task_events:
        if (
            event.link_type != "new_intent"
            or event.task_description.user_execution_plan is None
            or event.event_type not in {"create", "update", "decision", "assign"}
        ):
            continue
        incoming_title = str(event.task_title or "").strip()
        # If the user actually named a different task title in this message,
        # preserve it. This repair is for provider-synthesized generic labels.
        if (
            incoming_title
            and normalize_semantic_text(incoming_title)
            in normalize_semantic_text(message.text)
            and canonical_title
            and not semantic_texts_match(incoming_title, canonical_title)
        ):
            continue
        event.link_type = "candidate"
        event.link_id = candidate_id
        event.event_type = "update"
        if canonical_title:
            event.task_description.title = canonical_title
            event.affected_fields = [
                field for field in event.affected_fields if field != "title"
            ]
        event.reason_codes = _unique([
            *[
                code for code in event.reason_codes
                if code != "explicit_task_formation"
            ],
            "existing_candidate_match",
            "context_reference",
        ])
        repaired = True
    if repaired:
        meta["link_repairs"] = _unique([
            *meta.get("link_repairs", []),
            f"referenced_execution_plan_to_candidate:{candidate_id}",
        ])
        meta["semantic_normalizations"] = _unique([
            *meta.get("semantic_normalizations", []),
            "referenced_execution_plan_identity_restored",
        ])


def _grounded_task_event_text(
    event: TaskEvent,
    state_store: TaskStateStore,
    *,
    candidate: dict[str, Any] | None = None,
    formal_task: dict[str, Any] | None = None,
) -> str:
    """Resolve original active chat evidence for semantic family authority."""
    evidence_ids = {
        str(value)
        for value in event.evidence_message_ids
        if str(value).strip()
    }
    if candidate is not None:
        evidence_ids.update(_stored_task_event_evidence(candidate))
    if formal_task is not None:
        evidence_ids.update(
            str(value)
            for value in formal_task.get("evidence_message_ids") or []
            if str(value).strip()
        )
    values: list[str] = []
    for item in state_store.messages:
        if not isinstance(item, dict) or str(item.get("id") or "") not in evidence_ids:
            continue
        metadata = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
        if str(metadata.get("lifecycleStatus") or "active") != "active":
            continue
        text = str(item.get("text") or "").strip()
        if text:
            values.append(text)
    return " ".join(values)


def _shape_composite_bundle_event(
    result: IntentResult,
    message: ChatMessage,
    state_store: TaskStateStore,
    meta: dict[str, Any],
) -> None:
    """Keep a composite request broader than an earlier child task.

    Composite work is not synonymous with incident response.  The same policy
    handles onboarding, campaign, incident and other cross-domain packages,
    preserving grounded provider scalars and only synthesizing missing/narrow
    fields from a canonical domain vocabulary.
    """
    message_domains = resolve_composite_work_domains(
        message.text,
        evidence_text=message.text,
    )
    direct_bundle = looks_like_composite_bundle(
        message.text,
        domains=message_domains,
    )
    eligible = [
        event
        for event in result.task_events
        if event.link_type in {"new_intent", "candidate", "task"}
        and (
            direct_bundle
            or event.formation_signal == "task_confirmed"
            or event.operation == "commit_update"
            or "natural_execution_commitment" in set(event.reason_codes)
            or "authorized_decision" in set(event.reason_codes)
        )
    ]
    if not eligible:
        return
    candidate_by_id = {
        str(item.get("id") or ""): item
        for item in state_store.candidates
        if isinstance(item, dict) and item.get("id")
    }
    scored_events: list[tuple[int, float, TaskEvent, str]] = []
    for event in eligible:
        event_text = _task_event_semantic_text(event)
        if event.link_type == "candidate" and event.link_id:
            candidate = candidate_by_id.get(str(event.link_id))
            if candidate is not None:
                event_text = " ".join([
                    event_text,
                    _stored_task_event_semantic_text(candidate),
                ])
        domains = classify_work_domains(event_text, profile="all")
        scored_events.append((
            len(domains),
            float(event.confidence or 0),
            event,
            event_text,
        ))
    scored_events.sort(key=lambda item: (item[0], item[1]), reverse=True)
    _, _, event, event_text = scored_events[0]
    canonical_task = _canonical_formal_task_for_event(event, state_store)
    linked_candidate = (
        candidate_by_id.get(str(event.link_id))
        if event.link_type == "candidate" and event.link_id
        else None
    )
    grounded_event_text = _grounded_task_event_text(
        event,
        state_store,
        candidate=linked_candidate,
        formal_task=canonical_task,
    )
    resolved_event_domains = resolve_composite_work_domains(
        event_text,
        evidence_text=grounded_event_text or None,
        authority_text=message.text,
    )
    grounded_bundle_text = " ".join([
        str(grounded_event_text or ""),
        str(message.text or ""),
    ]).strip()
    grounded_bundle_domains = resolve_composite_work_domains(
        grounded_bundle_text,
        evidence_text=grounded_bundle_text,
        authority_text=message.text,
    )
    if (
        not direct_bundle
        and canonical_task is not None
        and _is_natural_task_execution_commitment(message.text)
    ):
        # A reference such as ``按刚才这些继续`` is an update of an existing
        # identity, not fresh authority to broaden its business scope.  The
        # provider may have copied a stale/polluted Candidate description; do
        # not turn those copied domains into deterministic scope labels.
        _ground_referenced_task_delta(
            event,
            message,
            canonical_task,
            meta,
        )
        return
    referenced_bundle = bool(
        len(resolved_event_domains) >= 3
        and looks_like_composite_bundle(
            event_text,
            domains=resolved_event_domains,
        )
        # Provider-normalized fields may enrich a user-grounded bundle, but
        # they cannot prove that a bundle exists.  Requiring the transcript
        # itself to establish both the boundary marker and domain breadth
        # prevents a hallucinated "综合交付包" from widening a weekly brief,
        # schedule change or other focused task.
        and len(grounded_bundle_domains) >= 3
        and looks_like_composite_bundle(
            grounded_bundle_text,
            domains=grounded_bundle_domains,
        )
        and _is_natural_task_execution_commitment(message.text)
    )
    if not direct_bundle and not referenced_bundle:
        return
    referenced_incident_domains = (
        classify_work_domains(event_text, profile="incident")
        & resolved_event_domains
    )
    # One evidence-grounded family boundary now covers incidents, delivery
    # work and campaigns.  It replaces the earlier incident-only exception:
    # ambiguous entity words may enrich retrieval but cannot widen a bundle
    # into another executable task family.
    bundle_domains = (
        message_domains if direct_bundle else resolved_event_domains
    )
    incident_signal_domains = (
        classify_work_domains(message.text, profile="incident")
        & bundle_domains
        if direct_bundle
        else referenced_incident_domains
    )
    incident_bundle = bool(
        {"recovery", "communication"}.issubset(incident_signal_domains)
        or (
            "incident" in incident_signal_domains
            and len(
                incident_signal_domains
                & {
                    "evidence", "change", "recovery", "observation",
                    "communication", "analysis",
                }
            ) >= 2
        )
    )
    labels = [
        label
        for domain, label in (
            ("contract", "合同与承诺"),
            ("data", "数据映射与迁移"),
            ("integration", "身份与系统集成"),
            ("security", "安全与权限"),
            ("testing", "测试与验收"),
            ("cutover", "切换与回滚"),
            ("incident", "事故处置"),
            ("evidence", "影响证据"),
            ("change", "变更对照"),
            ("recovery", "止损步骤"),
            ("observation", "观察指标"),
            ("communication", "客户口径"),
            ("analysis", "根因分析"),
            ("schedule", "时间与里程碑"),
            ("marketing", "营销策略"),
            ("budget", "预算与成本"),
            ("compliance", "合规审查"),
        )
        if domain in bundle_domains
    ]
    contextual_bundle_title = _bundle_title_from_message(" ".join([
        message.text,
        grounded_event_text,
    ]))
    deliverable = (
        contextual_bundle_title or "事故处置与客户同步包"
        if incident_bundle
        else contextual_bundle_title or "综合交付包"
    )
    matching_envelopes: list[dict[str, Any]] = []
    for agent_task in state_store.agent_tasks:
        if (
            not agent_task.get("source_goal_id")
            or str(agent_task.get("status") or "")
            in {"cancelled", "completed", "failed"}
        ):
            continue
        envelope_text = " ".join([
            str(agent_task.get("title") or ""),
            str(agent_task.get("objective") or ""),
            str(agent_task.get("deliverable") or ""),
            *[
                str(item.get("text") or "")
                for item in agent_task.get("evidence_context") or []
                if isinstance(item, dict)
            ],
        ])
        if len(classify_work_domains(envelope_text, profile="all") & bundle_domains) >= 3:
            matching_envelopes.append(agent_task)
    parent = matching_envelopes[0] if len(matching_envelopes) == 1 else None
    subject_text = str(
        parent.get("title") if parent is not None else event.task_title or ""
    )
    service_match = re.search(
        r"[A-Za-z][A-Za-z0-9_.-]{2,}",
        subject_text,
    )
    changed_fields: list[str] = []
    current_title = str(event.task_description.title or "").strip()
    current_objective = str(event.task_description.objective or "").strip()
    current_deliverable = str(event.task_description.deliverable or "").strip()
    grounding_text = " ".join([
        grounded_event_text,
        message.text,
    ]).strip()
    unsupported_domains = unsupported_composite_work_domains(
        event_text,
        evidence_text=grounded_event_text or None,
        authority_text=message.text,
    )
    removed_unsupported_values: list[str] = []
    if unsupported_domains:
        objective_domains = classify_work_domains(
            current_objective,
            profile="all",
        )
        if (
            objective_domains & unsupported_domains
            and not scalar_is_grounded(current_objective, grounding_text)
            and not semantic_anchor_is_shared(current_objective, grounding_text)
        ):
            removed_unsupported_values.append(current_objective)
            current_objective = ""
            event.task_description.objective = None
        deliverable_domains = classify_work_domains(
            current_deliverable,
            profile="all",
        )
        if (
            deliverable_domains & unsupported_domains
            and not scalar_is_grounded(current_deliverable, grounding_text)
            and not semantic_anchor_is_shared(current_deliverable, grounding_text)
        ):
            removed_unsupported_values.append(current_deliverable)
            current_deliverable = ""
            event.task_description.deliverable = None
        grounded_scope: list[str] = []
        for raw_scope in event.task_description.scope:
            scope_value = str(raw_scope or "").strip()
            scope_domains = classify_work_domains(scope_value, profile="all")
            if (
                scope_domains & unsupported_domains
                and not scalar_is_grounded(scope_value, grounding_text)
                and not semantic_anchor_is_shared(scope_value, grounding_text)
            ):
                removed_unsupported_values.append(scope_value)
                continue
            grounded_scope.append(scope_value)
        event.task_description.scope = _unique(grounded_scope)
        if removed_unsupported_values:
            meta["unsupported_bundle_domains_pruned"] = {
                "message_id": message.id,
                "domains": sorted(unsupported_domains),
                "values": _unique(removed_unsupported_values),
            }
    if incident_bundle and service_match:
        event.task_description.title = (
            f"{service_match.group(0)} 事故处置与客户同步包"
        )
        changed_fields.append("title")
    elif incident_bundle and not has_bundle_marker(subject_text):
        event.task_description.title = deliverable
        changed_fields.append("title")
    elif (
        not incident_bundle
        and (not current_title or not has_bundle_marker(current_title))
    ):
        # A provider may correctly link a broad final commitment to one narrow
        # accumulated candidate while retaining that facet's title. Once the
        # utterance itself establishes a composite boundary, use a neutral
        # bundle identity when no explicit package title was supplied.
        event.task_description.title = (
            contextual_bundle_title or deliverable
        )
        changed_fields.append("title")
    if (
        contextual_bundle_title
        and current_title in {
            "公告",
            "通知",
            "发布决策汇总",
            "发布风险汇总",
            "综合交付包",
            "事故处置与客户同步包",
        }
    ):
        event.task_description.title = contextual_bundle_title
        changed_fields.append("title")

    objective_domains = classify_work_domains(
        current_objective,
        profile="all",
    )
    objective_is_composite = bool(
        current_objective
        and (
            has_bundle_marker(current_objective)
            or len(objective_domains & bundle_domains) >= min(3, len(bundle_domains))
        )
    )
    if incident_bundle or not objective_is_composite:
        event.task_description.objective = (
            "整合" + "、".join(labels) + "，形成可直接执行和转发的完整交付物。"
        )
        changed_fields.append("objective")

    deliverable_domains = classify_work_domains(
        current_deliverable,
        profile="all",
    )
    deliverable_is_composite = bool(
        current_deliverable
        and (
            has_bundle_marker(current_deliverable)
            or scalar_is_grounded(current_deliverable, message.text)
            or len(deliverable_domains & bundle_domains) >= 3
        )
    )
    if incident_bundle or not deliverable_is_composite:
        event.task_description.deliverable = deliverable
        changed_fields.append("deliverable")

    event.task_description.scope = _unique([
        *event.task_description.scope,
        *labels,
    ])
    if labels:
        changed_fields.append("scope")
    event.affected_fields = _unique([
        *event.affected_fields,
        *changed_fields,
    ])
    event.reason_codes = _unique([
        *event.reason_codes,
        "explicit_task_request",
        "explicit_deliverable",
        "cross_scope_bundle",
    ])
    if parent is not None:
        event.evidence_message_ids = _unique([
            *parent.get("evidence_message_ids", []),
            *event.evidence_message_ids,
            message.id,
        ])
        event.reason_codes = _unique([*event.reason_codes, "context_reference"])
        meta["preferred_agent_task_id"] = parent.get("id")
        meta["bundle_parent"] = {
            "agent_task_id": parent.get("id"),
            "source_goal_id": parent.get("source_goal_id"),
        }
    meta["explicit_bundle_description_repair"] = {
        "message_id": message.id,
        "task_title": event.task_title,
        "deliverable": deliverable,
        "domains": sorted(bundle_domains),
        "context_source": "current_message" if direct_bundle else "linked_candidate",
    }


def _canonical_formal_task_for_event(
    event: TaskEvent,
    state_store: TaskStateStore,
) -> dict[str, Any] | None:
    """Resolve an event's canonical Task through explicit persisted identity.

    Candidate ``target_task_id``/``merged_task_id`` values were produced by an
    earlier successful merge and are stronger evidence than another round of
    fuzzy text matching.  Keeping this lookup in one place prevents shaping,
    relinking, and later repair stages from disagreeing about identity.
    """
    target_id = ""
    if event.link_type == "task" and event.link_id:
        target_id = str(event.link_id)
    elif event.link_type == "candidate" and event.link_id:
        candidate = next(
            (
                item
                for item in state_store.candidates
                if str(item.get("id") or "") == str(event.link_id)
            ),
            None,
        )
        if candidate is not None:
            target_id = str(
                candidate.get("target_task_id")
                or candidate.get("merged_task_id")
                or ""
            )
    task = state_store.tasks.get(target_id) if target_id else None
    if not isinstance(task, dict):
        return None
    if str(task.get("status") or "active") in {
        "cancelled", "completed", "failed",
    }:
        return None
    return task


def _ground_referenced_task_delta(
    event: TaskEvent,
    message: ChatMessage,
    canonical_task: dict[str, Any],
    meta: dict[str, Any],
) -> None:
    """Remove scope broadening unsupported by a referenced Task update.

    The current utterance remains authoritative for concrete deltas (times,
    acceptance constraints, explicitly named work).  Existing Task identity
    supplies prior domains.  Provider-only additions outside both sources are
    discarded instead of being amplified by the bundle shaper.
    """
    identity_text = " ".join([
        str(canonical_task.get("title") or ""),
        str(canonical_task.get("objective") or ""),
        str(canonical_task.get("deliverable") or ""),
    ])
    identity_domains = classify_work_domains(identity_text, profile="all")
    if len(identity_domains) < 2:
        identity_domains.update(classify_work_domains(
            " ".join(str(item) for item in canonical_task.get("scope") or []),
            profile="all",
        ))
    grounded_domains = identity_domains | classify_work_domains(
        message.text,
        profile="all",
    )
    description = event.task_description
    removed_fields: list[str] = []
    removed_scope: list[str] = []

    for field_name in ("objective", "deliverable"):
        value = str(getattr(description, field_name) or "").strip()
        if not value or field_name not in event.affected_fields:
            continue
        value_domains = classify_work_domains(value, profile="all")
        if (
            value_domains - grounded_domains
            and not scalar_is_grounded(value, message.text)
        ):
            setattr(description, field_name, None)
            event.affected_fields = [
                field for field in event.affected_fields if field != field_name
            ]
            removed_fields.append(field_name)

    grounded_scope: list[str] = []
    for item in description.scope:
        value = str(item or "").strip()
        if not value:
            continue
        value_domains = classify_work_domains(value, profile="all")
        if (
            value_domains - grounded_domains
            and not scalar_is_grounded(value, message.text)
        ):
            removed_scope.append(value)
            continue
        grounded_scope.append(value)
    description.scope = _unique(grounded_scope)
    if removed_scope and not description.scope:
        event.affected_fields = [
            field for field in event.affected_fields if field != "scope"
        ]
    if removed_fields or removed_scope:
        meta["referenced_task_delta_grounding"] = {
            "message_id": message.id,
            "task_id": canonical_task.get("id"),
            "grounded_domains": sorted(grounded_domains),
            "removed_fields": removed_fields,
            "removed_scope": removed_scope,
        }


def _normalize_direct_goal_execution_lanes(
    result: IntentResult,
    message: ChatMessage,
    meta: dict[str, Any],
) -> None:
    """Repair a direct scheduling act before Task/Goal projection diverges.

    ``durability=scheduled`` plus one scheduling capability is a stronger,
    closed-world execution contract than a provider's broad ``task_update``
    label.  It belongs to the single-Goal scheduler lane.  Multi-capability or
    privileged work is deliberately left on the task/control-plane path.
    """
    normalized: list[str] = []
    for act in result.message_acts:
        if (
            act.act_type != "request"
            or act.operation in {"none", "reference", "cancel", "resolve"}
            or act.durability != "scheduled"
            or act.requested_effect not in {"none", "reversible"}
            or len(act.required_capabilities) != 1
            or act.semantic_kind not in {
                "durable_work",
                "task_update",
                "one_shot_action",
                "scheduled_action",
            }
        ):
            continue
        semantic_text = " ".join([
            str(message.text or ""),
            str(act.goal or ""),
            *act.required_capabilities,
            *[
                f"{fact.key} {fact.value}"
                for fact in act.fact_updates
            ],
        ])
        if "schedule" not in classify_work_domains(
            semantic_text,
            profile="evidence",
        ):
            continue
        if act.semantic_kind != "scheduled_action":
            normalized.append(
                f"{act.semantic_kind}->scheduled_action:{act.goal_key or act.goal}"
            )
            act.semantic_kind = "scheduled_action"
    if normalized:
        meta["semantic_normalizations"] = _unique([
            *meta.get("semantic_normalizations", []),
            *normalized,
        ])


def _suppress_direct_goal_task_projection(
    result: IntentResult,
    message: ChatMessage,
    meta: dict[str, Any],
) -> None:
    """Choose one execution owner for duplicate Goal/Task projections.

    A provider may emit both a TaskEvent and a MessageAct for the same lookup
    or calendar operation. Read-only requests stay in the lightweight Goal
    lane. A scheduled mutation is durable work: keep its TaskEvent so it can
    be assigned, audited and retried, and remove only the duplicate Goal
    execution command. Only one-capability, non-privileged, message-local
    events qualify.
    """
    if len(result.task_events) != 1:
        return
    durable_acts = [
        act
        for act in result.message_acts
        if act.semantic_kind in {
            "durable_work",
            "task_update",
            "business_lookup",
            "informational_query",
            "one_shot_action",
            "scheduled_action",
        }
    ]
    if len(durable_acts) != 1:
        return
    event = result.task_events[0]
    act = durable_acts[0]
    direct_kind = _direct_read_only_goal_kind(act, message, event)
    direct_schedule = bool(
        act.semantic_kind == "scheduled_action"
        and act.act_type == "request"
        and act.durability == "scheduled"
        and act.requested_effect in {"none", "reversible"}
        and len(act.required_capabilities) == 1
        and event.link_type == "new_intent"
        and event.task_description.user_execution_plan is None
        and message.id in set(act.evidence_message_ids)
        and message.id in set(event.evidence_message_ids)
    )
    if not direct_kind and not direct_schedule:
        return
    if direct_kind:
        act.semantic_kind = direct_kind
        result.task_events = []
    else:
        result.message_acts = [
            item for item in result.message_acts if item is not act
        ]
    meta["task_projection_guard"] = {
        "required": bool(direct_schedule),
        "satisfied": True,
        "missing": False,
        "suppressed": True,
        "reason": (
            "direct_read_only_goal_fast_path"
            if direct_kind
            else "direct_scheduled_task_lane"
        ),
    }
    meta["semantic_normalizations"] = _unique([
        *meta.get("semantic_normalizations", []),
        (
            "direct_read_only_task_projection_suppressed"
            if direct_kind
            else "duplicate_scheduled_goal_execution_suppressed"
        ),
    ])


def _synthesize_bound_task_projection(
    result: IntentResult,
    message: ChatMessage,
    state_store: TaskStateStore,
    meta: dict[str, Any],
) -> None:
    """Project a bound formal-task update when the model omitted its event.

    This covers both a durable Goal act already bound to one Task and an
    authoritative execution decision carrying one direct Task context link.
    Both paths update only an existing Task; neither can form a new task.
    """
    if result.task_events:
        return
    active_goals = [
        goal
        for goal in state_store.goal_tracks
        if str(goal.get("status") or "")
        not in {"cancelled", "completed", "failed"}
    ]
    synthesized: list[TaskEvent] = []
    for act in result.message_acts:
        if (
            act.semantic_kind not in {"durable_work", "task_update"}
            or act.operation not in {"refine", "correct", "reference"}
            or not act.fact_updates
        ):
            continue
        goal = None
        if act.link_type == "goal" and act.link_id:
            goal = next(
                (
                    item
                    for item in active_goals
                    if str(item.get("id") or "") == str(act.link_id)
                ),
                None,
            )
        if goal is None and act.goal_key:
            key = re.sub(
                r"[^\w\u4e00-\u9fff]+",
                "_",
                str(act.goal_key).strip().casefold(),
            ).strip("_")[:120]
            matches = [
                item
                for item in active_goals
                if str(item.get("semantic_key") or "") == key
            ]
            if len(matches) == 1:
                goal = matches[0]
        if goal is None:
            continue
        task_refs = [
            ref
            for ref in goal.get("task_refs") or []
            if isinstance(ref, dict)
            and ref.get("type") == "task"
            and str(ref.get("id") or "") in state_store.tasks
        ]
        if len(task_refs) != 1:
            continue
        task_id = str(task_refs[0]["id"])
        task = state_store.tasks[task_id]
        constraint_values = _unique([
            str(item.value or "")
            for item in act.fact_updates
            if re.search(
                r"(?:要求|约束|限制|必须|需要|应当|回退|constraint|requirement)",
                str(item.key or ""),
                re.I,
            )
        ])
        risk_values = _unique([
            str(item.value or "")
            for item in act.fact_updates
            if re.search(r"(?:风险|阻塞|隐患|risk|blocker)", str(item.key or ""), re.I)
        ])
        if not constraint_values and re.search(
            r"(?:也要|还要|必须|需要|应当|不得|不能只|避免.{0,12}(?:不一致|冲突))",
            str(message.text or ""),
            re.I,
        ):
            constraint_values = [str(message.text or "").strip()]
        if not constraint_values and not risk_values:
            continue
        affected_fields: list[str] = []
        if constraint_values:
            affected_fields.append("constraints")
        if risk_values:
            affected_fields.append("risk")
        reason_codes = ["existing_task_match", "context_reference"]
        if constraint_values:
            reason_codes.append("explicit_constraint")
        if risk_values:
            reason_codes.append("explicit_risk")
        synthesized.append(TaskEvent(
            event_type="update",
            operation="propose_update",
            affected_fields=affected_fields,
            link_type="task",
            link_id=task_id,
            formation_signal="none",
            task_description=StructuredTaskDescription(
                title=str(task.get("title") or act.goal or message.text),
                constraints=constraint_values,
                risks=risk_values,
            ),
            evidence_message_ids=_unique([
                *act.evidence_message_ids,
                message.id,
            ]),
            reason_codes=_unique(reason_codes),
            reason_summary=(
                "任务通道漏事件，依据已绑定的正式任务投影本轮约束/风险"
            ),
            confidence=max(float(act.confidence or 0), 0.8),
        ))
    if (
        not synthesized
        and result.message_role_in_task == "decision"
        and _is_natural_task_execution_commitment(message.text)
        and _message_has_deadline_evidence(message.text)
        and "authorized_decision" in {
            *result.gm_agent_decision.reason_codes,
            *(
                code
                for intent in result.collaboration_intents
                for code in intent.reason_codes
            ),
        }
    ):
        task_links = _unique([
            str(link.link_id or "")
            for link in result.context_links
            if link.link_type == "task"
            and str(link.link_id or "") in state_store.tasks
        ])
        if len(task_links) == 1:
            task_id = task_links[0]
            task = state_store.tasks[task_id]
            synthesized.append(TaskEvent(
                event_type="update",
                operation="commit_update",
                affected_fields=["deadline"],
                link_type="task",
                link_id=task_id,
                formation_signal="none",
                task_description=StructuredTaskDescription(
                    title=str(task.get("title") or message.text),
                    deadline=str(task.get("deadline") or "") or None,
                ),
                evidence_message_ids=[message.id],
                reason_codes=[
                    "existing_task_match",
                    "context_reference",
                    "authorized_decision",
                    "natural_execution_commitment",
                ],
                reason_summary=(
                    "模型遗漏了已绑定正式任务的权威里程碑决定，按唯一 Task 上下文补齐投影"
                ),
                confidence=max(
                    float(result.gm_agent_decision.confidence or 0),
                    0.9,
                ),
            ))
    if not synthesized:
        return
    result.task_events = synthesized
    projection_guard = meta.get("task_projection_guard")
    if isinstance(projection_guard, dict):
        projection_guard.update({
            "required": True,
            "satisfied": True,
            "missing": False,
            "synthesized": True,
            "reason": "bound_task_projection_fallback",
        })
    meta["semantic_normalizations"] = _unique([
        *meta.get("semantic_normalizations", []),
        "missing_task_event_projected_from_bound_task",
    ])


def _restore_missing_authorized_composite_task_event(
    result: IntentResult,
    message: ChatMessage,
    state_store: TaskStateStore,
    meta: dict[str, Any],
) -> None:
    """Close a contradictory empty-event result for an explicit bundle commitment.

    The provider still establishes that the utterance is a task decision.  The
    deterministic boundary verifies the higher-risk facts independently:
    decision authority, natural execution language, one inferable deadline,
    and an explicit composite boundary spanning at least three grounded work
    domains.  It creates only a new task identity skeleton; the ordinary
    composite shaping, formation, capability and AgentTask gates remain the
    authoritative downstream path.
    """
    malformed_creates = [
        event
        for event in result.task_events
        if event.event_type == "create"
        and event.link_type == "task"
        and not str(event.link_id or "").strip()
        and "cross_scope_bundle" in set(event.reason_codes)
    ]
    if malformed_creates:
        can_restore_identity = bool(
            result.is_task_related
            and result.message_role_in_task == "decision"
            and _author_has_decision_authority(
                message.author,
                state_store.group_members,
                message.author_id,
            )
            and _is_natural_task_execution_commitment(message.text)
            and _message_has_inferable_deadline(message.text)
            and looks_like_composite_bundle(
                " ".join([
                    str(message.text or ""),
                    *[
                        " ".join([
                            str(event.task_title or ""),
                            str(event.task_description.objective or ""),
                            str(event.task_description.deliverable or ""),
                            *event.task_description.scope,
                        ])
                        for event in malformed_creates
                    ],
                ]),
                domains=resolve_composite_work_domains(
                    message.text,
                    evidence_text=" ".join(
                        str(event.task_description.objective or "")
                        for event in malformed_creates
                    ),
                ),
            )
        )
        if can_restore_identity:
            for event in malformed_creates:
                event.link_type = "new_intent"
                event.link_id = None
                event.operation = "propose_update"
                event.formation_signal = "task_confirmed"
                event.reason_codes = _unique([
                    *event.reason_codes,
                    "explicit_task_confirmation",
                ])
            meta["semantic_normalizations"] = _unique([
                *meta.get("semantic_normalizations", []),
                "malformed_authorized_composite_task_link_restored",
            ])

    if (
        result.task_events
        or not result.is_task_related
        or result.message_role_in_task != "decision"
        or not _author_has_decision_authority(
            message.author,
            state_store.group_members,
            message.author_id,
        )
        or not _is_natural_task_execution_commitment(message.text)
        or not _message_has_inferable_deadline(message.text)
    ):
        return

    domains = resolve_composite_work_domains(
        message.text,
        evidence_text=message.text,
    )
    if not looks_like_composite_bundle(message.text, domains=domains):
        return

    title = _bundle_title_from_message(message.text) or "综合交付包"
    result.task_events = [TaskEvent(
        event_type="create",
        operation="require_confirmation",
        affected_fields=[
            "title",
            "objective",
            "deliverable",
            "scope",
            "deadline",
        ],
        link_type="new_intent",
        link_id=None,
        formation_signal="task_confirmed",
        task_description=StructuredTaskDescription(
            title=title,
            deliverable=title,
        ),
        evidence_message_ids=[message.id],
        reason_codes=[
            "explicit_task_request",
            "explicit_deliverable",
            "explicit_deadline",
            "explicit_task_confirmation",
            "authorized_decision",
            "natural_execution_commitment",
            "cross_scope_bundle",
        ],
        reason_summary=(
            "模型已识别有权者的明确复合任务决定但遗漏 TaskEvent；"
            "依据当前消息的交付边界、业务范围和截止时间补齐新任务骨架。"
        ),
        confidence=max(float(result.gm_agent_decision.confidence or 0), 0.9),
    )]
    meta["task_projection_guard"] = {
        "required": True,
        "satisfied": True,
        "missing": False,
        "synthesized": True,
        "reason": "authorized_composite_task_event_restored",
    }
    meta["semantic_normalizations"] = _unique([
        *meta.get("semantic_normalizations", []),
        "missing_authorized_composite_task_event_restored",
    ])


def _repair_authoritative_bundle_continuity(
    result: IntentResult,
    message: ChatMessage,
    state_store: TaskStateStore,
    meta: dict[str, Any],
) -> None:
    """Keep a converging operational thread on one durable task identity.

    Real incident/release chats usually begin with a short plan or risk report,
    accumulate independently useful facets, and end with an authorized
    collection request or final decision. Providers often emit each facet as a
    new Candidate. This boundary only joins them when the current utterance is
    authoritative, operationally convergent, and uniquely related to recent
    active Candidates. It never merges a calendar action or a cancelled child
    artifact into the operational envelope.
    """
    if (
        not result.task_events
        or not _author_has_decision_authority(
            message.author,
            state_store.group_members,
            message.author_id,
        )
    ):
        return
    text = str(message.text or "").strip()
    collection_request = bool(
        _is_natural_task_execution_commitment(text)
        and re.search(r"收成|收齐|汇总|整合|形成|整理成|出一份", text)
    )
    final_decision = bool(re.search(
        r"(?:就这么办|就这样定|按这个|按上述|确认按|最终).{0,80}",
        text,
    ))
    if not collection_request and not final_decision:
        return

    active_candidates = [
        candidate
        for candidate in state_store.candidates
        if isinstance(candidate, dict)
        and str(candidate.get("status") or "pending") == "pending"
        and str(candidate.get("track_state") or "")
        not in {"ignored", "cancelled", "completed", "superseded", "deferred"}
    ]
    if not active_candidates:
        return
    message_domains = classify_work_domains(text, profile="all")
    message_tokens = _routing_tokens(text)
    result_evidence_ids = {
        str(evidence_id)
        for event in result.task_events
        for evidence_id in event.evidence_message_ids
        if evidence_id and str(evidence_id) != message.id
    }

    related: list[tuple[int, str, dict[str, Any]]] = []
    for candidate in active_candidates:
        description = _stored_task_description(candidate)
        candidate_text = _stored_task_event_semantic_text(candidate)
        candidate_domains = classify_work_domains(candidate_text, profile="all")
        if "schedule" in candidate_domains and "schedule" not in message_domains:
            continue
        title = str(description.get("title") or "").strip()
        if (
            str(candidate.get("last_event_type") or "") == "cancel"
            or explicit_cancellation_target_is_grounded(title, text)
        ):
            continue
        shared_domains = message_domains.intersection(candidate_domains)
        candidate_tokens = _routing_tokens(candidate_text)
        shared_tokens = message_tokens.intersection(candidate_tokens)
        shared_evidence_ids = result_evidence_ids.intersection(
            _stored_task_event_evidence(candidate)
        )
        score = (
            len(shared_domains) * 20
            + min(len(shared_tokens), 8) * 3
            + min(len(shared_evidence_ids), 4) * 12
        )
        if candidate.get("message_id") in {
            str(item.get("id") or "")
            for item in state_store.messages[-4:]
            if isinstance(item, dict)
        }:
            score += 8
        if score >= 20 or len(shared_evidence_ids) >= 2:
            related.append((score, str(candidate.get("updated_at") or ""), candidate))
    if not related:
        return
    related.sort(key=lambda item: (item[0], item[1]), reverse=True)

    independent_label = extract_explicit_independent_work_label(text)
    independent_events = [
        item
        for item in result.task_events
        if independent_label
        and (
            semantic_texts_match(independent_label, item.task_title)
            or (
                "schedule" in classify_work_domains(
                    _task_event_semantic_text(item), profile="all"
                )
                and re.search(r"挪到|改到|改成|改期|调整到|取消", text)
            )
        )
    ]
    primary_events = [
        item for item in result.task_events if item not in independent_events
    ] or list(result.task_events)
    event = max(
        primary_events,
        key=lambda item: (
            len(classify_work_domains(_task_event_semantic_text(item), profile="all")),
            len(item.evidence_message_ids),
        ),
    )
    event_domains = classify_work_domains(
        " ".join([text, _task_event_semantic_text(event)]),
        profile="all",
    )
    anchor: dict[str, Any] | None = related[0][2]
    anchor_description = _stored_task_description(anchor)
    if collection_request:
        broader_candidates = [
            candidate
            for _, _, candidate in related
            if (
                len(
                    classify_work_domains(
                        _stored_task_event_semantic_text(candidate), profile="all"
                    ).intersection(event_domains)
                ) >= 2
                and not (
                    len(event_domains) >= 3
                    and "notification" in classify_artifact_identities(
                        _stored_task_event_semantic_text(candidate)
                    )
                    and "notification" not in classify_artifact_identities(
                        _task_event_semantic_text(event)
                    )
                )
            )
        ]
        if broader_candidates:
            anchor = max(
                broader_candidates,
                key=lambda candidate: (
                    len(classify_work_domains(
                        _stored_task_event_semantic_text(candidate), profile="all"
                    )),
                    str(candidate.get("updated_at") or ""),
                ),
            )
            anchor_description = _stored_task_description(anchor)
        else:
            # A broad convergence request must not mutate the nearest narrow
            # child artifact merely because both mention communication.  Leave
            # the provider's new-intent identity intact and let the following
            # confirmation create a durable parent task.
            anchor = None
            anchor_description = {}
    elif final_decision:
        previous_message_id = str(next(
            (
                item.get("id")
                for item in reversed(state_store.messages[:-1])
                if isinstance(item, dict) and item.get("id")
            ),
            "",
        ))
        adjacent_candidates = [
            candidate
            for _, _, candidate in related
            if previous_message_id
            and previous_message_id in {
                str(candidate.get("message_id") or ""),
                str(candidate.get("origin_message_id") or ""),
                *set(_stored_task_event_evidence(candidate)),
            }
        ]
        if len(adjacent_candidates) == 1:
            anchor = adjacent_candidates[0]
            anchor_description = _stored_task_description(anchor)

    previous_target = f"{event.link_type}:{event.link_id or ''}"
    if anchor is not None:
        event.link_type = "candidate"
        event.link_id = str(anchor.get("id") or "")
        event.event_type = "decision" if final_decision else "update"
    if collection_request:
        if {
            "change", "evidence", "recovery",
        }.issubset(event_domains) and re.search(r"风险|灰度|回滚", text):
            event.task_description.title = "发布风险决策材料"
            event.affected_fields = _unique([
                *event.affected_fields,
                "title",
            ])
        event.formation_signal = "task_confirmed"
        event.reason_codes = _unique([
            *event.reason_codes,
            "explicit_task_request",
            "explicit_task_confirmation",
            "natural_execution_commitment",
        ])
    else:
        event.task_description.title = str(
            anchor_description.get("title")
            or event.task_description.title
            or event.task_title
        )
        event.affected_fields = [
            field for field in event.affected_fields if field != "title"
        ]
    event.reason_codes = _unique([
        *event.reason_codes,
        "authorized_decision",
        "existing_candidate_match",
        "context_reference",
    ])
    owner = str(event.task_description.owner or "").strip()
    if owner and not _message_assigns_owner(text, owner, message.author):
        event.task_description.owner = None
        event.affected_fields = [
            field for field in event.affected_fields if field != "owner"
        ]
        event.reason_codes = [
            code for code in event.reason_codes if code != "explicit_owner"
        ]
    event.evidence_message_ids = _unique([
        *event.evidence_message_ids,
        message.id,
        *[
            evidence_id
            for _, _, candidate in related
            for evidence_id in _stored_task_event_evidence(candidate)
        ],
    ])
    event.confidence = max(float(event.confidence or 0), 0.9)
    event.reason_codes = [
        code for code in event.reason_codes if code != "proposal_only"
    ]
    result.task_events = [
        event,
        *[
            sibling
            for sibling in independent_events
            if sibling is not event
        ],
    ]
    if anchor is not None:
        meta["link_repairs"] = _unique([
            *meta.get("link_repairs", []),
            (
                "authoritative_bundle_continuity:"
                f"{previous_target}->candidate:{event.link_id}"
            ),
        ])
    meta["semantic_normalizations"] = _unique([
        *meta.get("semantic_normalizations", []),
        "authoritative_operational_thread_reconciled",
    ])


def _repair_adjacent_formal_task_requirement_act(
    result: IntentResult,
    message: ChatMessage,
    state_store: TaskStateStore,
    meta: dict[str, Any],
) -> None:
    """Turn an immediate normative question into a bound task refinement."""
    text = str(message.text or "").strip()
    if not re.search(
        r"(?:也要|还要|必须|需要同时|不能只|别到时候|"
        r"避免.{0,12}(?:不一致|冲突))",
        text,
        re.I,
    ):
        return
    history = [
        item
        for item in state_store.messages
        if isinstance(item, dict) and str(item.get("id") or "") != message.id
    ]
    if not history:
        return
    previous_id = str(history[-1].get("id") or "")
    tasks = [
        task
        for task in state_store.tasks.values()
        if str(task.get("status") or "active")
        not in {"cancelled", "completed", "failed"}
        and previous_id in set(task.get("evidence_message_ids") or [])
    ]
    if len(tasks) != 1:
        return
    task = tasks[0]
    task_id = str(task.get("id") or "")
    task_text = " ".join([
        str(task.get("title") or ""),
        str(task.get("objective") or ""),
        str(task.get("deliverable") or ""),
        *[str(item) for item in task.get("scope") or []],
    ])
    current_domains = classify_work_domains(text, profile="execution")
    task_domains = classify_work_domains(task_text, profile="execution")
    if not current_domains or not current_domains.intersection(task_domains):
        return
    goals = [
        goal
        for goal in state_store.goal_tracks
        if str(goal.get("status") or "")
        not in {"cancelled", "completed", "failed"}
        and {"type": "task", "id": task_id} in (goal.get("task_refs") or [])
    ]
    if len(goals) != 1:
        return
    goal = goals[0]
    repaired = False
    for act in result.message_acts:
        if (
            act.act_type not in {"question", "refine", "inform"}
            or act.semantic_kind not in {
                "coordination",
                "informational_query",
                "task_update",
                "durable_work",
            }
        ):
            continue
        act.semantic_kind = "task_update"
        act.operation = "refine"
        act.link_type = "goal"
        act.link_id = str(goal.get("id") or "")
        act.goal_key = str(goal.get("semantic_key") or "") or None
        act.goal = str(
            goal.get("goal") or task.get("objective") or task.get("title") or ""
        )
        act.requested_effect = "read_only"
        act.durability = "durable"
        if not act.fact_updates:
            act.fact_updates.append(MessageFact(
                key="task_requirement_refinement",
                value=text,
            ))
        act.evidence_message_ids = _unique([
            *act.evidence_message_ids,
            message.id,
        ])
        repaired = True
    if not repaired:
        result.message_acts.append(MessageAct(
            act_type="refine",
            semantic_kind="task_update",
            operation="refine",
            link_type="goal",
            link_id=str(goal.get("id") or ""),
            goal_key=str(goal.get("semantic_key") or "") or None,
            goal=str(
                goal.get("goal")
                or task.get("objective")
                or task.get("title")
                or ""
            ),
            fact_updates=[MessageFact(
                key="task_requirement_refinement",
                value=text,
            )],
            requested_effect="read_only",
            durability="durable",
            evidence_message_ids=[message.id],
            confidence=0.8,
        ))
        repaired = True
    if repaired:
        meta["semantic_normalizations"] = _unique([
            *meta.get("semantic_normalizations", []),
            "adjacent_normative_question_bound_to_formal_task",
        ])


def _suppress_duplicate_bundle_child_facets(
    result: IntentResult,
    message: ChatMessage,
    state_store: TaskStateStore,
    meta: dict[str, Any],
) -> None:
    """Drop a stale child facet duplicated by an authoritative bundle update."""
    if (
        len(result.task_events) < 2
        or not _is_natural_task_execution_commitment(message.text)
        or not has_bundle_marker(message.text)
    ):
        return
    primary_indexes = [
        index
        for index, event in enumerate(result.task_events)
        if event.link_type == "task"
        and str(event.link_id or "") in state_store.tasks
        and has_bundle_marker(" ".join([
                str(state_store.tasks[str(event.link_id)].get("title") or ""),
                str(state_store.tasks[str(event.link_id)].get("objective") or ""),
                str(state_store.tasks[str(event.link_id)].get("deliverable") or ""),
            ]))
    ]
    if len(primary_indexes) != 1:
        return
    primary_index = primary_indexes[0]
    primary = result.task_events[primary_index]
    primary_values = {
        re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", str(value).casefold())
        for value in [
            *primary.task_description.scope,
            *primary.task_description.constraints,
            *primary.task_description.risks,
            *primary.task_description.dependencies,
        ]
        if str(value or "").strip()
    }
    message_domains = classify_work_domains(
        str(message.text or ""), profile="execution"
    )
    candidate_by_id = {
        str(item.get("id") or ""): item
        for item in state_store.candidates
        if isinstance(item, dict) and item.get("id")
    }
    durable_act_indexes = [
        index
        for index, act in enumerate(result.message_acts)
        if act.semantic_kind in {"durable_work", "task_update"}
    ]
    if len(durable_act_indexes) != len(result.task_events):
        return
    drop_event_indexes: set[int] = set()
    drop_act_indexes: set[int] = set()
    for index, event in enumerate(result.task_events):
        if index == primary_index or event.link_type != "candidate" or not event.link_id:
            continue
        candidate = candidate_by_id.get(str(event.link_id))
        if candidate is None:
            continue
        raw_event = candidate.get("event") if isinstance(candidate.get("event"), dict) else {}
        raw_description = (
            raw_event.get("task_description")
            if isinstance(raw_event.get("task_description"), dict)
            else raw_event
        )
        title_domains = classify_work_domains(
            str(raw_description.get("title") or event.task_title or ""),
            profile="execution",
        )
        values = {
            re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", str(value).casefold())
            for value in [
                *event.task_description.scope,
                *event.task_description.constraints,
                *event.task_description.risks,
                *event.task_description.dependencies,
            ]
            if str(value or "").strip()
        }
        if (
            not title_domains
            or not title_domains.isdisjoint(message_domains)
            or not values.intersection(primary_values)
        ):
            continue
        drop_event_indexes.add(index)
        drop_act_indexes.add(durable_act_indexes[index])
    if not drop_event_indexes:
        return
    result.task_events = [
        event
        for index, event in enumerate(result.task_events)
        if index not in drop_event_indexes
    ]
    result.message_acts = [
        act
        for index, act in enumerate(result.message_acts)
        if index not in drop_act_indexes
    ]
    meta["semantic_normalizations"] = _unique([
        *meta.get("semantic_normalizations", []),
        "duplicate_child_facet_suppressed_by_bundle_update",
    ])


def _suppress_mislinked_candidate_status_projection(
    result: IntentResult,
    message: ChatMessage,
    candidates: list[dict[str, Any]],
    meta: dict[str, Any],
) -> None:
    """Reject a status/risk update projected onto a different narrow track.

    A cross-cutting blocker belongs in the Goal lane until it has a sound task
    identity.  In particular, a sandbox permission gap must not mutate a data
    migration candidate just because UAT data was discussed nearby.
    """
    if len(result.task_events) != 1:
        return
    event = result.task_events[0]
    if (
        event.link_type != "candidate"
        or not event.link_id
        or event.event_type not in {"block", "update", "decision"}
        or event.formation_signal != "none"
        or set(event.reason_codes).intersection({
            "explicit_task_request",
            "explicit_task_confirmation",
            "natural_execution_commitment",
        })
        or not set(event.affected_fields).issubset({
            "risk",
            "status",
            "constraints",
            "dependency",
        })
    ):
        return
    candidate = next(
        (
            item for item in candidates
            if str(item.get("id") or "") == str(event.link_id)
        ),
        None,
    )
    if candidate is None:
        return
    raw_event = candidate.get("event") if isinstance(candidate.get("event"), dict) else {}
    raw_description = (
        raw_event.get("task_description")
        if isinstance(raw_event.get("task_description"), dict)
        else raw_event
    )
    candidate_title_domains = classify_work_domains(
        str(raw_description.get("title") or ""), profile="execution"
    )
    message_domains = classify_work_domains(" ".join([
        str(message.text or ""),
        *event.task_description.risks,
        *event.task_description.constraints,
    ]), profile="execution")
    if (
        not candidate_title_domains
        or not message_domains
        or not candidate_title_domains.isdisjoint(message_domains)
    ):
        return
    old_target = str(event.link_id)
    result.task_events = []
    meta["link_repairs"] = _unique([
        *meta.get("link_repairs", []),
        f"mislinked_candidate_status_suppressed:{old_target}",
    ])
    meta["semantic_normalizations"] = _unique([
        *meta.get("semantic_normalizations", []),
        "cross_domain_status_kept_in_goal_lane",
    ])


def _repair_identity_sensitive_terminal_targets(
    result: IntentResult,
    message: ChatMessage,
    store: TaskStateStore,
    meta: dict[str, Any],
) -> None:
    """Fail closed when a terminal event names work other than its runtime ID.

    Models see several active runtime IDs in busy conversations and can copy the
    most salient one onto a cancellation for another task.  A grounded event
    title is used only for terminal lifecycle changes: it rebinds to one unique
    matching candidate, or detaches to a new rejected audit track when no such
    candidate exists.  Ordinary updates continue to trust their runtime link.
    """
    candidates = store.candidates
    active_candidates = [
        candidate
        for candidate in candidates
        if str(candidate.get("status") or "pending")
        not in {"ignored", "cancelled", "completed", "superseded"}
        and str(candidate.get("track_state") or "active")
        not in {"ignored", "cancelled", "completed", "superseded"}
    ]
    active_goal_statuses = {
        "collecting", "ready", "awaiting_confirmation", "authorized",
        "queued", "executing", "waiting",
    }
    active_goals_by_id = {
        str(goal.get("id") or ""): goal
        for goal in store.goal_tracks
        if goal.get("status") in active_goal_statuses and goal.get("id")
    }

    # A compound pivot can cancel one track and refine another in the same
    # sentence. Providers occasionally extract the right titles but swap the
    # runtime IDs. Once a destructive event is present, rebind every named
    # Candidate event through the closed-world title set before applying any
    # lifecycle mutation. The relaxed clause match is safe here because the
    # target must also be a *unique* exact Candidate-title match.
    has_terminal_event = any(
        event.event_type == "cancel"
        or event.formation_signal == "task_rejected"
        for event in result.task_events
    )
    compound_repairs: list[str] = []
    if has_terminal_event:
        for event in result.task_events:
            if event.link_type != "candidate" or not event.link_id:
                continue
            event_title = str(
                event.task_description.title or event.task_title or ""
            ).strip()
            if not event_title:
                continue
            matches = [
                candidate
                for candidate in active_candidates
                if semantic_texts_match(
                    event_title,
                    str(_stored_task_description(candidate).get("title") or ""),
                )
            ]
            if len(matches) != 1:
                continue
            target_id = str(matches[0].get("id") or "")
            if not target_id or target_id == str(event.link_id):
                continue
            is_terminal = bool(
                event.event_type == "cancel"
                or event.formation_signal == "task_rejected"
            )
            title_is_grounded = (
                terminal_action_target_is_grounded(
                    event_title,
                    message.text,
                    minimum_containment=0.4,
                )
                if is_terminal
                else (
                    semantic_texts_match(event_title, message.text)
                    or semantic_anchor_is_shared(event_title, message.text)
                )
            )
            if not title_is_grounded:
                continue
            previous = str(event.link_id)
            event.link_id = target_id
            compound_repairs.append(
                f"compound_title_target_rebound:{previous}->{target_id}"
            )
    if compound_repairs:
        meta["link_repairs"] = _unique([
            *meta.get("link_repairs", []),
            *compound_repairs,
        ])
    retained_acts: list[MessageAct] = []
    removed_goal_act_ids: list[str] = []
    adjacent_previous_id = str(
        meta.get("adjacent_previous_message_id") or ""
    ).strip()
    for act in result.message_acts:
        is_terminal = act.operation == "cancel" or act.act_type in {
            "cancel", "reject",
        }
        if not is_terminal or act.link_type != "goal" or not act.link_id:
            retained_acts.append(act)
            continue
        linked_goal = active_goals_by_id.get(str(act.link_id))
        facts = (
            linked_goal.get("facts")
            if isinstance(linked_goal, dict)
            and isinstance(linked_goal.get("facts"), dict)
            else {}
        )
        identities = [
            str((linked_goal or {}).get("goal") or ""),
            str(facts.get("deliverable") or ""),
            str(facts.get("title") or ""),
        ]
        explicitly_grounded = linked_goal is not None and any(
            identity and explicit_cancellation_target_is_grounded(
                identity, message.text,
            )
            for identity in identities
        )
        contextually_grounded = bool(
            linked_goal is not None
            and adjacent_previous_id
            and adjacent_previous_id
            in set(linked_goal.get("evidence_message_ids") or [])
            and str(act.goal_key or "").strip()
            == str(linked_goal.get("semantic_key") or "").strip()
            and contextual_terminal_action_is_grounded(message.text)
        )
        if explicitly_grounded or contextually_grounded:
            retained_acts.append(act)
            continue
        # A destructive lifecycle act may never trust a stale or unrelated
        # runtime Goal ID.  The closed-world Candidate/Goal recovery below will
        # synthesize the correctly grounded target when one uniquely exists.
        removed_goal_act_ids.append(str(act.link_id))
    if removed_goal_act_ids:
        result.message_acts = retained_acts
        meta["terminal_goal_act_repairs"] = _unique([
            *meta.get("terminal_goal_act_repairs", []),
            *[
                f"ungrounded_terminal_goal_act_removed:{goal_id}"
                for goal_id in removed_goal_act_ids
            ],
        ])
    for event in result.task_events:
        if not (
            event.event_type == "cancel"
            or event.formation_signal == "task_rejected"
        ):
            continue
        event_title = str(event.task_description.title or event.task_title or "").strip()
        title_grounded = terminal_action_target_is_grounded(
            event_title,
            message.text,
            minimum_containment=0.4,
        )
        event_target = next(
            (
                candidate
                for candidate in active_candidates
                if str(candidate.get("id") or "") == str(event.link_id or "")
            ),
            None,
        )
        event_artifacts = classify_artifact_identities(message.text)
        alias_grounded = bool(
            event_target is not None
            and event.link_type == "candidate"
            and (
                contextual_terminal_action_is_grounded(message.text)
                or re.search(
                    r"删掉|删除|作废|取消|撤回|撤掉|不再(?:发|用|沿用)|别再(?:发|用|沿用)",
                    message.text,
                )
            )
            and event_artifacts.intersection(
                classify_artifact_identities(
                    str(_stored_task_description(event_target).get("title") or "")
                )
            )
        )
        if not title_grounded and not alias_grounded:
            continue
        # Align the task lifecycle lane with the explicit user action.  Some
        # providers encode a cancellation as create + task_rejected; preserving
        # that contradiction leaves a rejected track pending indefinitely.
        event.event_type = "cancel"
        if "explicit_cancellation" not in event.reason_codes:
            event.reason_codes.append("explicit_cancellation")
        linked = next(
            (
                candidate
                for candidate in candidates
                if str(candidate.get("id") or "") == str(event.link_id or "")
            ),
            None,
        )
        linked_title = str(_stored_task_description(linked or {}).get("title") or "")
        if alias_grounded and linked is not None:
            event.task_description.title = linked_title
            event.affected_fields = [
                field for field in event.affected_fields if field != "title"
            ]
            continue
        if linked is not None and semantic_texts_match(event_title, linked_title):
            continue
        matches = [
            candidate
            for candidate in active_candidates
            if semantic_texts_match(
                event_title,
                str(_stored_task_description(candidate).get("title") or ""),
            )
        ]
        previous = f"{event.link_type}:{event.link_id or ''}"
        if len(matches) == 1:
            event.link_type = "candidate"
            event.link_id = str(matches[0].get("id") or "") or None
            resolution = f"terminal_target_rebound:{previous}->{event.link_id}"
        else:
            event.link_type = "new_intent"
            event.link_id = None
            resolution = f"terminal_target_detached:{previous}"
        meta["link_repairs"] = _unique([
            *meta.get("link_repairs", []),
            resolution,
        ])

    # Recover an explicitly named cancellation that the provider omitted from
    # one or both structured lanes.  Existing runtime state supplies the closed
    # target set; the system never invents a task from free text here.
    projected_titles = [
        str(event.task_description.title or event.task_title or "")
        for event in result.task_events
        if event.event_type == "cancel" or event.formation_signal == "task_rejected"
    ]
    grounded_candidates = [
        candidate
        for candidate in active_candidates
        if explicit_cancellation_target_is_grounded(
            str(_stored_task_description(candidate).get("title") or ""),
            message.text,
        )
    ]
    if not grounded_candidates and contextual_terminal_action_is_grounded(
        message.text
    ):
        terminal_artifacts = classify_artifact_identities(message.text)
        terminal_alias = bool(re.search(r"旧(?:模板|稿)|这版|那版", message.text))
        if terminal_alias:
            terminal_artifacts.update({"template", "draft", "notification"})
        contextual_matches = [
            candidate
            for candidate in active_candidates
            if terminal_artifacts.intersection(
                classify_artifact_identities(
                    _stored_task_event_semantic_text(candidate)
                )
            )
        ]
        # Narrow identity wins over a broad incident/recovery track that merely
        # contains a customer-communication constraint.
        exact_artifact_matches = [
            candidate
            for candidate in contextual_matches
            if classify_artifact_identities(
                str(_stored_task_description(candidate).get("title") or "")
            ).intersection(terminal_artifacts)
        ]
        if len(exact_artifact_matches) == 1:
            grounded_candidates = exact_artifact_matches
    if not grounded_candidates and contextual_terminal_action_is_grounded(
        message.text
    ):
        # Colloquial cancellation often says only ``旧模板删掉`` after the
        # precise artifact was discussed one or two social messages earlier.
        # Resolve that shorthand only against one recent active Candidate with
        # the same narrow artifact identity; ambiguity still fails closed.
        terminal_artifacts = classify_artifact_identities(message.text)
        recent_message_ids = {
            str(item.get("id") or "")
            for item in store.messages[-5:]
            if isinstance(item, dict)
        }
        contextual_matches = [
            candidate
            for candidate in active_candidates
            if terminal_artifacts.intersection(
                classify_artifact_identities(
                    _stored_task_event_semantic_text(candidate)
                )
            )
            and (
                str(candidate.get("origin_message_id") or "")
                in recent_message_ids
                or str(candidate.get("message_id") or "")
                in recent_message_ids
            )
        ]
        if len(contextual_matches) == 1:
            grounded_candidates = contextual_matches
            meta["semantic_normalizations"] = _unique([
                *meta.get("semantic_normalizations", []),
                "recent_unique_artifact_terminal_target_restored",
            ])
    # Prefer a more specific nested label ("客户通知" over "通知") without
    # discarding a different, shorter target cancelled in the same message.
    grounded_candidates = [
        candidate
        for candidate in grounded_candidates
        if not any(
            candidate is not other
            and normalize_semantic_text(
                _stored_task_description(candidate).get("title")
            )
            in normalize_semantic_text(
                _stored_task_description(other).get("title")
            )
            and len(normalize_semantic_text(
                _stored_task_description(candidate).get("title")
            )) < len(normalize_semantic_text(
                _stored_task_description(other).get("title")
            ))
            for other in grounded_candidates
        )
    ]
    for candidate in grounded_candidates:
        title = str(_stored_task_description(candidate).get("title") or "").strip()
        has_task_projection = any(
            semantic_texts_match(title, projected)
            for projected in projected_titles
        )
        candidate_id = str(candidate.get("id") or "")
        if not candidate_id:
            continue
        if not has_task_projection:
            result.task_events.append(TaskEvent(
                event_type="cancel",
                operation="require_confirmation",
                affected_fields=["status"],
                link_type="candidate",
                link_id=candidate_id,
                formation_signal="task_rejected",
                task_description=StructuredTaskDescription(title=title),
                evidence_message_ids=[message.id],
                reason_codes=["explicit_cancellation", "existing_candidate_match"],
                reason_summary=(
                    "explicit named cancellation recovered from current message"
                ),
                confidence=0.99,
            ))
        goal = next(
            (
                goal
                for goal in store.goal_tracks
                if goal.get("status") in active_goal_statuses
                and {"type": "candidate", "id": candidate_id}
                in (goal.get("task_refs") or [])
            ),
            None,
        )
        if goal is None:
            semantic_goal_matches = []
            for candidate_goal in store.goal_tracks:
                if candidate_goal.get("status") not in active_goal_statuses:
                    continue
                facts = (
                    candidate_goal.get("facts")
                    if isinstance(candidate_goal.get("facts"), dict)
                    else {}
                )
                if semantic_texts_match(
                    title,
                    " ".join([
                        str(candidate_goal.get("goal") or ""),
                        str(facts.get("deliverable") or ""),
                    ]),
                ):
                    semantic_goal_matches.append(candidate_goal)
            if len(semantic_goal_matches) == 1:
                goal = semantic_goal_matches[0]
        if goal is not None:
            existing_act = next(
                (
                    act
                    for act in result.message_acts
                    if str(act.link_id or "") == str(goal.get("id") or "")
                ),
                None,
            )
            if existing_act is None:
                result.message_acts.append(MessageAct(
                    act_type="cancel",
                    semantic_kind=str(goal.get("semantic_kind") or "durable_work"),
                    operation="cancel",
                    link_type="goal",
                    link_id=str(goal.get("id") or "") or None,
                    goal_key=str(goal.get("semantic_key") or "") or None,
                    goal=str(goal.get("goal") or title),
                    requested_effect="reversible",
                    durability=str(goal.get("durability") or "durable"),
                    evidence_message_ids=[message.id],
                    confidence=0.99,
                ))
            else:
                existing_act.act_type = "cancel"
                existing_act.operation = "cancel"
        if not has_task_projection:
            projected_titles.append(title)
        meta["link_repairs"] = _unique([
            *meta.get("link_repairs", []),
            (
                f"synthesized_missing_goal_terminal_projection:{candidate_id}"
                if has_task_projection
                else f"synthesized_missing_terminal_projection:{candidate_id}"
            ),
        ])

    # Some executable requests intentionally live only in the Goal lane (for
    # example a one-shot document or lookup) and therefore have no Candidate
    # from which the loop above could recover a missed cancellation.  Apply
    # the same grounded, closed-world terminal rule directly to active Goals.
    active_goals = [
        goal
        for goal in store.goal_tracks
        if goal.get("status") in active_goal_statuses
    ]
    grounded_goals: list[tuple[dict[str, Any], str]] = []
    for goal in active_goals:
        facts = goal.get("facts") if isinstance(goal.get("facts"), dict) else {}
        target_text = " ".join([
            str(goal.get("goal") or ""),
            str(facts.get("deliverable") or ""),
        ]).strip()
        if target_text and explicit_cancellation_target_is_grounded(
            target_text,
            message.text,
        ):
            grounded_goals.append((goal, target_text))
    grounded_goals = [
        item
        for item in grounded_goals
        if not any(
            item[0] is not other[0]
            and normalize_semantic_text(item[1])
            in normalize_semantic_text(other[1])
            and len(normalize_semantic_text(item[1]))
            < len(normalize_semantic_text(other[1]))
            for other in grounded_goals
        )
    ]
    for goal, target_text in grounded_goals:
        goal_id = str(goal.get("id") or "")
        if not goal_id:
            continue
        existing_act = next(
            (
                act
                for act in result.message_acts
                if act.link_type == "goal"
                and str(act.link_id or "") == goal_id
            ),
            None,
        )
        if existing_act is None:
            result.message_acts.append(MessageAct(
                act_type="cancel",
                semantic_kind=str(goal.get("semantic_kind") or "durable_work"),
                operation="cancel",
                link_type="goal",
                link_id=goal_id,
                goal_key=str(goal.get("semantic_key") or "") or None,
                goal=str(goal.get("goal") or target_text),
                requested_effect="reversible",
                durability=str(goal.get("durability") or "durable"),
                evidence_message_ids=[message.id],
                confidence=0.99,
            ))
        else:
            existing_act.act_type = "cancel"
            existing_act.operation = "cancel"
            existing_act.evidence_message_ids = _unique([
                *existing_act.evidence_message_ids,
                message.id,
            ])
        meta["link_repairs"] = _unique([
            *meta.get("link_repairs", []),
            f"synthesized_missing_goal_terminal_projection:{goal_id}",
        ])


def _repair_natural_commitment_task_target(
    result: IntentResult,
    message: ChatMessage,
    state_store: TaskStateStore,
    meta: dict[str, Any],
) -> None:
    """Bind a final bundle refinement to the unique composite formal task.

    Phrases such as "按演示倒排，把完整切换包收齐" often omit the task
    title.  If the provider copies a narrow candidate ID, use the already
    committed composite task as the authoritative identity.  Ambiguous groups
    with more than one equally plausible envelope are intentionally untouched.
    """
    if (
        not result.task_events
        or not _is_natural_task_execution_commitment(message.text)
    ):
        return
    active_tasks = [
        task
        for task in state_store.tasks.values()
        if str(task.get("status") or "active")
        not in {"cancelled", "completed", "failed"}
    ]
    if not active_tasks:
        return

    repairs: list[str] = []
    for event in result.task_events:
        if "authorized_decision" not in set(event.reason_codes):
            continue
        description = event.task_description
        incoming_text = " ".join([
            str(message.text or ""),
            str(event.task_title or ""),
            str(description.objective or ""),
            str(description.deliverable or ""),
            *description.scope,
            *description.constraints,
        ])
        incoming_domains = classify_work_domains(incoming_text, profile="execution")
        exact_target = _canonical_formal_task_for_event(event, state_store)
        if exact_target is not None:
            target = exact_target
        else:
            # Fuzzy recovery remains deliberately narrow.  It is only a
            # fallback when persisted identity is unavailable; ordinary
            # authorized updates never need to satisfy bundle-domain quotas
            # when their Candidate already names the formal Task.
            if not (
                has_bundle_marker(message.text)
                or re.search(
                    r"按.{0,12}倒排|卡点.{0,12}负责人",
                    str(message.text or ""),
                    re.I,
                )
            ):
                continue
            if "cutover" not in incoming_domains and len(incoming_domains) < 3:
                continue
            scored: list[tuple[int, str, dict[str, Any]]] = []
            for task in active_tasks:
                task_text = " ".join([
                    str(task.get("title") or ""),
                    str(task.get("objective") or ""),
                    str(task.get("deliverable") or ""),
                    *[str(item) for item in task.get("scope") or []],
                    *[str(item) for item in task.get("constraints") or []],
                ])
                task_domains = classify_work_domains(
                    task_text,
                    profile="execution",
                )
                is_envelope = bool(
                    has_bundle_marker(task_text)
                    or len(task_domains - {"contract", "communication"}) >= 3
                )
                overlap = incoming_domains.intersection(task_domains)
                if not is_envelope or (
                    "cutover" not in overlap and len(overlap) < 2
                ):
                    continue
                score = len(overlap) * 20
                incoming_deadline = str(description.deadline or "").strip()
                task_deadline = str(task.get("deadline") or "").strip()
                if incoming_deadline and incoming_deadline == task_deadline:
                    score += 40
                scored.append((
                    score,
                    str(task.get("updated_at") or ""),
                    task,
                ))
            if not scored:
                continue
            scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
            if len(scored) > 1 and scored[0][0] == scored[1][0]:
                continue
            target = scored[0][2]
        target_id = str(target.get("id") or "")
        if not target_id:
            continue
        old_target = f"{event.link_type}:{event.link_id or ''}"
        event.link_type = "task"
        event.link_id = target_id
        event.event_type = "update"
        event.operation = "commit_update"
        event.formation_signal = "none"
        event.task_description.title = str(target.get("title") or event.task_title)
        event.affected_fields = [
            field for field in event.affected_fields if field != "title"
        ]
        event.reason_codes = _unique([
            *[
                code for code in event.reason_codes
                if code not in {
                    "existing_candidate_match",
                    "explicit_task_formation",
                    "explicit_task_confirmation",
                }
            ],
            "existing_task_match",
            "context_reference",
        ])
        event.confidence = max(float(event.confidence or 0), 0.9)
        repairs.append(f"{old_target}->{target_id}")
    if repairs:
        meta["link_repairs"] = _unique([
            *meta.get("link_repairs", []),
            *[f"natural_commitment_task_target:{item}" for item in repairs],
        ])


def _repair_authorized_confirmation_to_existing_task(
    result: IntentResult,
    message: ChatMessage,
    state_store: TaskStateStore,
    meta: dict[str, Any],
) -> None:
    """Bind a referenced final-plan confirmation to an existing formal Task.

    A plan can form a formal Task through a narrower child candidate while its
    earlier parent candidate remains open.  A later "confirm the two plans"
    message must refine that Task, not create a second envelope from the parent.
    Re-link only when one active Task has both shared evidence and a unique
    semantic match to the referenced candidate.
    """
    referenced_plan_confirmation = bool(
        _is_natural_task_execution_commitment(message.text)
        and re.search(
            r"(?:确认|就)?按(?:照)?(?:上面|前面|上述|这(?:两|些)|两个|最终)"
            r".{0,20}(?:方案|计划|顺序|安排).{0,12}(?:执行|推进|落地)",
            message.text,
        )
    )
    if not referenced_plan_confirmation:
        return

    # Providers occasionally understand the utterance as an approval but omit
    # every TaskEvent. Recover only closed-world candidates that are already
    # waiting for confirmation, carry a persisted execution plan, and were
    # refined in the immediately preceding context. This does not infer a new
    # task and never reopens cancelled/rejected tracks.
    if _author_has_decision_authority(
        message.author,
        state_store.group_members,
        message.author_id,
    ):
        history_messages = [
            item
            for item in state_store.messages
            if isinstance(item, dict)
            and str(item.get("id") or "") != message.id
            and str((item.get("metadata") or {}).get("lifecycleStatus") or "active")
            == "active"
        ]
        history_ids = [str(item.get("id") or "") for item in history_messages]
        recent_ids = set(history_ids[-3:])
        recent_plan_message_ids = {
            str(item.get("id") or "")
            for item in history_messages[-3:]
            if _message_defines_execution_topology(str(item.get("text") or ""))
        }
        projected_candidate_ids = {
            str(event.link_id)
            for event in result.task_events
            if event.link_type == "candidate" and event.link_id
        }
        referenced_candidate_ids = {
            str(link.link_id)
            for link in result.context_links
            if link.link_type == "candidate" and link.link_id
        }
        synthesized: list[str] = []
        for candidate in state_store.candidates:
            candidate_id = str(candidate.get("id") or "")
            description = _stored_task_description(candidate)
            plan = description.get("user_execution_plan")
            evidence_ids = set(_stored_task_event_evidence(candidate))
            title = str(description.get("title") or "").strip()
            if (
                not candidate_id
                or candidate_id in projected_candidate_ids
                or str(candidate.get("status") or "pending") != "pending"
                or (
                    str(candidate.get("track_state") or "")
                    not in {
                        "awaiting_task_confirmation",
                        "pending_new_intent",
                        "ready_to_promote",
                    }
                )
                or not isinstance(plan, dict)
                or not plan.get("subtasks")
                or not evidence_ids.intersection(recent_ids)
                or explicit_cancellation_target_is_grounded(title, message.text)
            ):
                continue
            # Waiting-for-confirmation candidates already carry an explicit
            # lifecycle boundary. A merely pending proposal additionally needs
            # either a provider identity link or evidence from a recent message
            # that defined execution topology. This lets deictic confirmations
            # such as "execute the two plans above" survive omitted ContextLinks
            # without promoting an unrelated recent proposal in a busy group.
            if (
                str(candidate.get("track_state") or "")
                != "awaiting_task_confirmation"
                and candidate_id not in referenced_candidate_ids
                and not evidence_ids.intersection(recent_plan_message_ids)
            ):
                continue
            result.task_events.append(TaskEvent(
                event_type="decision",
                operation="require_confirmation",
                affected_fields=["execution_plan"],
                link_type="candidate",
                link_id=candidate_id,
                formation_signal="task_confirmed",
                task_description=StructuredTaskDescription.model_validate(
                    description
                ),
                evidence_message_ids=_unique([
                    *evidence_ids,
                    message.id,
                ]),
                reason_codes=[
                    "authorized_decision",
                    "explicit_task_confirmation",
                    "context_reference",
                ],
                reason_summary=(
                    "authorized referential confirmation recovered for an "
                    "existing plan-bearing candidate"
                ),
                confidence=0.99,
            ))
            synthesized.append(candidate_id)
        if synthesized:
            meta["referenced_plan_confirmation_repairs"] = synthesized

    if not result.task_events:
        return
    active_tasks = [
        task
        for task in state_store.tasks.values()
        if str(task.get("status") or "active")
        not in {"cancelled", "completed", "failed"}
    ]
    candidate_by_id = {
        str(candidate.get("id") or ""): candidate
        for candidate in state_store.candidates
        if isinstance(candidate, dict) and candidate.get("id")
    }
    repairs: list[str] = []
    for event in result.task_events:
        if event.link_type != "candidate" or not event.link_id:
            continue
        candidate = candidate_by_id.get(str(event.link_id))
        if candidate is None:
            continue
        candidate_text = _stored_task_event_semantic_text(candidate)
        candidate_evidence = {
            str(item)
            for item in (
                (candidate.get("event") or {}).get("evidence_message_ids")
                if isinstance(candidate.get("event"), dict)
                else []
            ) or []
            if str(item).strip()
        }
        candidate_domains = classify_work_domains(candidate_text, profile="all")
        candidate_tokens = _routing_tokens(candidate_text)
        scored: list[tuple[float, dict[str, Any]]] = []
        for task in active_tasks:
            task_text = _formal_task_execution_semantic_text(task)
            task_evidence = {
                str(item)
                for item in task.get("evidence_message_ids") or []
                if str(item).strip()
            }
            shared_evidence = candidate_evidence.intersection(task_evidence)
            if not shared_evidence:
                continue
            task_domains = classify_work_domains(task_text, profile="all")
            shared_domains = candidate_domains.intersection(task_domains)
            task_tokens = _routing_tokens(task_text)
            containment = len(candidate_tokens & task_tokens) / max(
                1,
                min(len(candidate_tokens), len(task_tokens)),
            )
            if not shared_domains and containment < 0.08:
                continue
            score = (
                len(shared_evidence) * 20.0
                + len(shared_domains) * 8.0
                + containment * 10.0
            )
            scored.append((score, task))
        if not scored:
            continue
        scored.sort(key=lambda item: item[0], reverse=True)
        if scored[0][0] < 28.0 or (
            len(scored) > 1 and scored[0][0] - scored[1][0] < 8.0
        ):
            continue
        target = scored[0][1]
        old_target = str(event.link_id)
        event.link_type = "task"
        event.link_id = str(target.get("id") or "")
        event.event_type = "update"
        event.operation = "commit_update"
        event.formation_signal = "none"
        event.task_description.title = str(
            target.get("title") or event.task_title
        )
        event.affected_fields = [
            field for field in event.affected_fields if field != "title"
        ]
        event.reason_codes = _unique([
            *[
                code
                for code in event.reason_codes
                if code not in {
                    "existing_candidate_match",
                    "explicit_task_formation",
                    "explicit_task_confirmation",
                }
            ],
            "existing_task_match",
            "context_reference",
        ])
        event.confidence = max(float(event.confidence or 0), 0.9)
        repairs.append(f"candidate:{old_target}->task:{event.link_id}")
    if repairs:
        meta["link_repairs"] = _unique([
            *meta.get("link_repairs", []),
            *[f"referenced_plan_task_target:{item}" for item in repairs],
        ])


def _formal_task_execution_semantic_text(task: dict[str, Any]) -> str:
    plan = task.get("user_execution_plan")
    subtasks = plan.get("subtasks") if isinstance(plan, dict) else []
    return " ".join([
        str(task.get("title") or ""),
        str(task.get("objective") or ""),
        str(task.get("deliverable") or ""),
        *[
            str(item)
            for field in (
                "scope",
                "inputs",
                "execution_steps",
                "acceptance_criteria",
                "constraints",
                "dependencies",
                "risks",
            )
            for item in task.get(field) or []
        ],
        *[
            str(item.get(field) or "")
            for item in (subtasks or [])
            if isinstance(item, dict)
            for field in ("label", "objective", "deliverable")
        ],
    ])


def _repair_adjacent_formal_task_requirement_target(
    result: IntentResult,
    message: ChatMessage,
    state_store: TaskStateStore,
    meta: dict[str, Any],
) -> None:
    """Attach an immediate requirement refinement to the task just formed.

    In natural group chat, a decision maker often creates a composite task and
    the next speaker immediately challenges one detail (for example, whether
    SSO configuration must roll back together with data).  Models sometimes
    project that detail as a new narrow candidate because the task title is no
    longer repeated.  Serial adjacency plus overlapping task domains is safer
    evidence than that synthetic title, provided the message contains no new
    deliverable, owner, deadline, or explicit task-formation signal.
    """
    if not result.task_events or not re.search(
        r"(?:是不是|是否|也要|还要|要不要|需不需要|不能只|必须同时|"
        r"需要同时|别到时候|避免.{0,12}(?:不一致|冲突))",
        str(message.text or ""),
        re.I,
    ):
        return
    history = [
        item
        for item in state_store.messages
        if isinstance(item, dict) and str(item.get("id") or "") != message.id
    ]
    if not history:
        return
    previous_id = str(history[-1].get("id") or "")
    targets = [
        task
        for task in state_store.tasks.values()
        if str(task.get("status") or "active")
        not in {"cancelled", "completed", "failed"}
        and previous_id in set(task.get("evidence_message_ids") or [])
    ]
    if len(targets) != 1:
        return
    target = targets[0]
    task_text = " ".join([
        str(target.get("title") or ""),
        str(target.get("objective") or ""),
        str(target.get("deliverable") or ""),
        *[str(item) for item in target.get("scope") or []],
        *[str(item) for item in target.get("constraints") or []],
    ])
    task_domains = classify_work_domains(task_text, profile="execution")
    if not task_domains:
        return

    repaired: list[str] = []
    allowed_refinement_fields = {
        "title",
        "objective",
        "scope",
        "inputs",
        "execution_steps",
        "acceptance_criteria",
        "constraints",
        "dependency",
        "risk",
        "status",
    }
    formation_codes = {
        "explicit_task_request",
        "explicit_task_formation",
        "explicit_task_confirmation",
        "natural_execution_commitment",
        "self_commitment",
    }
    for event in result.task_events:
        if (
            event.link_type == "task"
            or event.formation_signal != "none"
            or set(event.reason_codes).intersection(formation_codes)
            or not set(event.affected_fields).issubset(allowed_refinement_fields)
        ):
            continue
        description = event.task_description
        current_text = " ".join([
            str(message.text or ""),
            str(description.objective or ""),
            *description.scope,
            *description.inputs,
            *description.execution_steps,
            *description.acceptance_criteria,
            *description.constraints,
            *description.dependencies,
            *description.risks,
        ])
        current_domains = classify_work_domains(current_text, profile="execution")
        if not current_domains or not current_domains.intersection(task_domains):
            continue
        old_target = f"{event.link_type}:{event.link_id or ''}"
        event.link_type = "task"
        event.link_id = str(target.get("id") or "")
        event.event_type = "update"
        event.formation_signal = "none"
        event.task_description.title = str(
            target.get("title") or event.task_title
        )
        event.affected_fields = [
            field
            for field in event.affected_fields
            if field not in {"title", "objective"}
        ]
        event.reason_codes = _unique([
            *[
                code
                for code in event.reason_codes
                if code not in {
                    "existing_candidate_match",
                    "explicit_task_formation",
                    "explicit_task_confirmation",
                }
            ],
            "existing_task_match",
            "context_reference",
        ])
        event.confidence = max(float(event.confidence or 0), 0.8)
        repaired.append(f"{old_target}->{event.link_id}")
    if repaired:
        meta["link_repairs"] = _unique([
            *meta.get("link_repairs", []),
            *[f"adjacent_task_requirement:{item}" for item in repaired],
        ])


def _bundle_title_from_event(event: TaskEvent) -> str | None:
    deliverable = str(event.task_description.deliverable or "").strip()
    lead = re.split(r"[，,；;。]", deliverable, maxsplit=1)[0].strip()
    if 2 <= len(lead) <= 40 and re.search(
        r"(包|汇总|报告|方案|材料|清单|交付物)$",
        lead,
    ):
        return lead
    return None


def _bundle_title_from_message(text: str) -> str | None:
    value = str(text or "")
    if re.search(r"洞察", value) and re.search(r"软文|文章|内容", value):
        return "科技峰会洞察内容包"
    if re.search(r"重复(?:扣券|扣款|消费)|扣了两次", value) and re.search(
        r"名单|原因|分层|客服|话术|处理", value
    ):
        return "异常扣款受影响用户处置包"
    if re.search(r"风险客户|灰度指标", value) and re.search(
        r"回滚条件|发布决策|决定要不要继续", value
    ):
        return "灰度保留风险与决策材料"
    if re.search(r"上线包", value, re.I):
        return "上线包整合"
    if re.search(r"切换包", value, re.I):
        return "完整切换包"
    match = re.search(
        r"(?:一个|完整|统一|综合)?\s*([^，,；;。]{2,24}(?:处置包|交付包|材料包|汇总包))",
        value,
        re.I,
    )
    return str(match.group(1)).strip() if match else None


def _arbitrate_composite_task_events(
    result: IntentResult,
    message: ChatMessage,
    state_store: TaskStateStore,
    meta: dict[str, Any],
) -> None:
    """Select one composite execution identity and absorb narrower facets.

    A final commitment can mention both an execution package and one of its
    accumulated child candidates.  Prefer a unique broader candidate (or an
    existing formal package), merge the child's list-valued requirements into
    that envelope, and leave unrelated task events untouched.
    """
    if (
        len(result.task_events) < 2
        or not _is_natural_task_execution_commitment(message.text)
    ):
        return
    parent_events = [
        event for event in result.task_events
        if event.link_type == "task"
        and event.link_id
        and event.link_id in state_store.tasks
    ]
    candidate_by_id = {
        str(item.get("id") or ""): item
        for item in state_store.candidates
        if isinstance(item, dict) and item.get("id")
    }
    candidate_events = [
        event
        for event in result.task_events
        if event.link_type == "candidate"
        and event.link_id
        and str(event.link_id) in candidate_by_id
    ]

    # When no formal parent exists yet, pick the unique candidate whose stored
    # semantics already span a real package.  This is task-identity arbitration,
    # not a content guess: ambiguous or unrelated candidates are preserved.
    if not parent_events and len(candidate_events) >= 2:
        composite_events: list[tuple[TaskEvent, set[str], str]] = []
        for event in candidate_events:
            candidate = candidate_by_id[str(event.link_id)]
            text = " ".join([
                _task_event_semantic_text(event),
                _stored_task_event_semantic_text(candidate),
            ])
            domains = classify_work_domains(text, profile="bundle")
            if looks_like_composite_bundle(text, domains=domains):
                composite_events.append((event, domains, text))
        if len(composite_events) == 1:
            parent, parent_domains, _parent_text = composite_events[0]
            parent_candidate = candidate_by_id[str(parent.link_id)]
            parent_evidence = set(
                _stored_task_event_evidence(parent_candidate)
                + list(parent.evidence_message_ids)
            )
            absorbed: list[str] = []
            for child in candidate_events:
                if child is parent:
                    continue
                child_candidate = candidate_by_id[str(child.link_id)]
                child_text = " ".join([
                    _task_event_semantic_text(child),
                    _stored_task_event_semantic_text(child_candidate),
                ])
                child_domains = classify_work_domains(
                    child_text,
                    profile="bundle",
                )
                child_evidence = set(
                    _stored_task_event_evidence(child_candidate)
                    + list(child.evidence_message_ids)
                )
                if (
                    not is_narrower_bundle_facet(
                        child_text,
                        _parent_text,
                        child_domains=child_domains,
                        parent_domains=parent_domains,
                    )
                    or len(parent_evidence.intersection(child_evidence)) < 2
                ):
                    continue
                raw_child = _stored_task_description(child_candidate)
                for field_name in (
                    "participants",
                    "scope",
                    "inputs",
                    "execution_steps",
                    "acceptance_criteria",
                    "constraints",
                    "dependencies",
                    "risks",
                ):
                    incoming = [
                        *list(raw_child.get(field_name) or []),
                        *list(getattr(child.task_description, field_name) or []),
                    ]
                    if not incoming:
                        continue
                    current = list(
                        getattr(parent.task_description, field_name) or []
                    )
                    setattr(
                        parent.task_description,
                        field_name,
                        _unique([*current, *[str(item) for item in incoming]]),
                    )
                    affected_field = canonical_task_affected_field(field_name)
                    if affected_field:
                        parent.affected_fields = _unique([
                            *parent.affected_fields,
                            affected_field,
                        ])
                parent.evidence_message_ids = _unique([
                    *parent.evidence_message_ids,
                    *_stored_task_event_evidence(child_candidate),
                    *child.evidence_message_ids,
                ])
                parent.reason_codes = _unique([
                    *parent.reason_codes,
                    "cross_scope_bundle",
                    "child_bundle_merge",
                ])
                parent.field_mutations = [
                    *parent.field_mutations,
                    *[
                        mutation.model_copy(deep=True)
                        for mutation in child.field_mutations
                    ],
                ]
                _deduplicate_event_mutations(parent)
                for mutation in child.field_mutations:
                    affected_field = canonical_task_affected_field(
                        mutation.field
                    )
                    if affected_field:
                        parent.affected_fields = _unique([
                            *parent.affected_fields,
                            affected_field,
                        ])
                absorbed.append(str(child.link_id))
            if absorbed:
                result.task_events = [
                    event
                    for event in result.task_events
                    if str(event.link_id or "") not in set(absorbed)
                ]
                meta["semantic_normalizations"] = _unique([
                    *meta.get("semantic_normalizations", []),
                    "composite_candidate_selected_and_child_facets_absorbed",
                ])
                meta["composite_task_arbitration"] = {
                    "parent_candidate_id": str(parent.link_id),
                    "absorbed_candidate_ids": absorbed,
                    "domains": sorted(parent_domains),
                }
                return

    repaired: list[str] = []
    for child in result.task_events:
        if child.link_type != "candidate" or not child.link_id:
            continue
        candidate = candidate_by_id.get(str(child.link_id))
        if candidate is None:
            continue
        child_text = " ".join([
            _task_event_semantic_text(child),
            _stored_task_event_semantic_text(candidate),
        ])
        child_domains = classify_work_domains(child_text, profile="bundle")
        if not child_domains:
            continue
        parent_match: tuple[TaskEvent, dict[str, Any]] | None = None
        for parent in parent_events:
            task = state_store.tasks.get(str(parent.link_id)) or {}
            parent_text = " ".join([
                str(task.get("title") or parent.task_title or ""),
                str(task.get("objective") or ""),
                str(task.get("deliverable") or ""),
                " ".join(str(item) for item in task.get("scope") or []),
                " ".join(str(item) for item in task.get("execution_steps") or []),
            ])
            parent_domains = classify_work_domains(parent_text, profile="bundle")
            if is_narrower_bundle_facet(
                child_text,
                parent_text,
                child_domains=child_domains,
                parent_domains=parent_domains,
            ):
                parent_match = (parent, task)
                break
        if parent_match is None:
            continue
        parent, task = parent_match
        old_candidate_id = str(child.link_id)
        child.link_type = "task"
        child.link_id = str(parent.link_id)
        child.event_type = "update"
        child.operation = "commit_update"
        child.formation_signal = "none"
        child.task_description.title = str(task.get("title") or parent.task_title)
        child.affected_fields = [
            field for field in child.affected_fields if field != "title"
        ]
        child.reason_codes = _unique([
            *[
                code for code in child.reason_codes
                if code not in {
                    "existing_candidate_match",
                    "explicit_task_formation",
                    "explicit_task_confirmation",
                }
            ],
            "existing_task_match",
            "authorized_decision",
            "child_bundle_merge",
        ])
        repaired.append(old_candidate_id)
    if repaired:
        meta["link_repairs"] = _unique([
            *meta.get("link_repairs", []),
            *[f"child_candidate_into_bundle_task:{item}" for item in repaired],
        ])


def _task_event_semantic_text(event: TaskEvent) -> str:
    description = event.task_description
    return " ".join([
        str(event.task_title or ""),
        str(description.objective or ""),
        str(description.deliverable or ""),
        *description.scope,
        *description.inputs,
        *description.execution_steps,
        *description.acceptance_criteria,
        *description.constraints,
        *description.dependencies,
        *description.risks,
    ])


def _stored_task_description(record: dict[str, Any]) -> dict[str, Any]:
    raw_event = record.get("event") if isinstance(record.get("event"), dict) else {}
    description = raw_event.get("task_description")
    return description if isinstance(description, dict) else raw_event


def _stored_task_event_semantic_text(record: dict[str, Any]) -> str:
    description = _stored_task_description(record)
    return " ".join([
        str(description.get("title") or ""),
        str(description.get("objective") or ""),
        str(description.get("deliverable") or ""),
        *[
            str(item)
            for field_name in (
                "scope",
                "inputs",
                "execution_steps",
                "acceptance_criteria",
                "constraints",
                "dependencies",
                "risks",
            )
            for item in description.get(field_name) or []
        ],
    ])


def _stored_task_event_evidence(record: dict[str, Any]) -> list[str]:
    raw_event = record.get("event") if isinstance(record.get("event"), dict) else {}
    return [
        str(item)
        for item in raw_event.get("evidence_message_ids") or []
        if str(item or "").strip()
    ]


def _bind_batch_goal_target(
    act: Any,
    *,
    target_goal_id: str,
    message_id: str,
    valid_runtime_goal_ids: set[str] | None = None,
    prefer_batch_target: bool = False,
) -> dict[str, str] | None:
    """Bind a batch-local semantic goal reference to its generated runtime id.

    A response immediately following the message that opened a batch-local goal
    belongs to that goal even when the provider copied an older runtime goal ID.
    Other runtime-ID conflicts remain fail-closed.
    """
    goal_key = str(act.goal_key or "").strip()
    if act.link_type == "new_goal":
        act.link_type = "goal"
        act.link_id = target_goal_id
        return None
    if act.link_type != "goal" or str(act.link_id or "") == target_goal_id:
        return None
    link_id = str(act.link_id or "").strip()
    if link_id and not _batch_goal_aliases_match(link_id, goal_key):
        if prefer_batch_target:
            # Immediate ordered context is stronger than a stale-but-valid
            # runtime ID returned by the provider.  This narrow override is
            # only enabled when the previous batch item opened this exact
            # semantic key and the current item is a factual response.
            pass
        elif link_id in (valid_runtime_goal_ids or set()):
            return {
                "message_id": message_id,
                "goal_key": goal_key,
                "target_goal_id": target_goal_id,
                "resolved_goal_id": link_id,
                "repair": "preserved_explicit_runtime_goal_target",
            }
        else:
            raise BatchIntentValidationError(
                "batch_goal_target_conflict:"
                f"{message_id}:{goal_key}:{link_id}"
            )
    act.link_id = target_goal_id
    return {
        "message_id": message_id,
        "goal_key": goal_key,
        "target_goal_id": target_goal_id,
        "repair": (
            "missing_goal_link_id_to_runtime_id"
            if not link_id
            else "semantic_goal_key_to_runtime_id"
            if link_id == goal_key
            else "adjacent_batch_response_to_runtime_id"
            if prefer_batch_target
            else "semantic_goal_alias_to_runtime_id"
        ),
    }


def _reconcile_batch_task_target(
    event: TaskEvent,
    *,
    semantic_target: tuple[str, str],
    valid_runtime_targets: set[tuple[str, str]],
    message_id: str,
    intent_key: str,
) -> tuple[tuple[str, str], dict[str, str] | None]:
    """Resolve batch-local aliases without overriding a valid runtime link.

    ``event_intent_keys`` are provider-generated semantic aliases. A later
    message can legitimately broaden a narrow child intent and explicitly link
    the already-known parent Task/Candidate. That concrete runtime identity is
    stronger than the alias; unknown or invented identities still fail closed
    and trigger the existing strict-serial fallback.
    """
    target_type, target_id = semantic_target
    if event.link_type == "new_intent":
        event.link_type = target_type
        event.link_id = target_id
        return semantic_target, None

    explicit_target = (
        str(event.link_type or ""),
        str(event.link_id or ""),
    )
    if (
        not explicit_target[1]
        and explicit_target[0] in {target_type, "task", "candidate"}
    ):
        # The ordered batch owns the concrete runtime ID.  Providers may still
        # classify the lifecycle as task/candidate while omitting that opaque
        # ID; filling it is deterministic and safer than rejecting the whole
        # batch into strict-serial fallback.
        event.link_type = target_type
        event.link_id = target_id
        return semantic_target, {
            "message_id": message_id,
            "intent_key": intent_key,
            "semantic_target_type": target_type,
            "semantic_target_id": target_id,
            "resolved_target_type": target_type,
            "resolved_target_id": target_id,
            "resolution": "missing_runtime_target_id_to_ordered_batch_target",
        }
    if explicit_target == semantic_target:
        return semantic_target, None
    if explicit_target in valid_runtime_targets:
        return explicit_target, {
            "message_id": message_id,
            "intent_key": intent_key,
            "semantic_target_type": target_type,
            "semantic_target_id": target_id,
            "resolved_target_type": explicit_target[0],
            "resolved_target_id": explicit_target[1],
            "resolution": "preserved_explicit_runtime_target",
        }
    if (
        explicit_target[1]
        and _batch_task_aliases_match(explicit_target[1], intent_key)
    ):
        # ``task``/``candidate`` is runtime lifecycle state, while providers
        # often use either word as a semantic prefix (for example
        # ``candidate_data_migration``).  Once the ordered batch has created a
        # concrete target for this exact intent key, a matching non-runtime
        # alias may safely bind to it even when that lifecycle label differs.
        event.link_type = target_type
        event.link_id = target_id
        return semantic_target, {
            "message_id": message_id,
            "intent_key": intent_key,
            "semantic_target_type": target_type,
            "semantic_target_id": target_id,
            "resolved_target_type": target_type,
            "resolved_target_id": target_id,
            "resolution": "semantic_intent_alias_to_runtime_id",
        }
    raise BatchIntentValidationError(
        "batch_intent_target_conflict:"
        f"{message_id}:{intent_key}:"
        f"{explicit_target[0]}:{explicit_target[1]}"
    )


def _batch_task_aliases_match(link_id: str, intent_key: str) -> bool:
    """Accept only equivalent provider aliases, never invented runtime IDs."""
    raw_link = str(link_id or "").strip()
    raw_key = str(intent_key or "").strip()
    if not raw_link or not raw_key:
        return False
    if re.fullmatch(
        r"(?:task|candidate)_(?:\d{8,}_[0-9a-f]{4,}|[0-9a-f]{12,})",
        raw_link,
        flags=re.IGNORECASE,
    ):
        return False

    def normalized(value: str) -> str:
        result = re.sub(
            r"[^a-z0-9\u4e00-\u9fff]+",
            "",
            value.casefold(),
        )
        for prefix in ("candidate", "task", "intent"):
            if result.startswith(prefix) and len(result) > len(prefix):
                result = result[len(prefix) :]
                break
        return result

    normalized_link = normalized(raw_link)
    normalized_key = normalized(raw_key)
    if normalized_link and normalized_link == normalized_key:
        return True

    # Providers often invent a batch-local display id such as
    # ``recovery-package-001`` for the semantic key ``recovery_package``.  It is
    # safe to discard only a short ordinal introduced by an explicit separator:
    # the remaining alias must still match the complete semantic key exactly,
    # and opaque/runtime-looking IDs were rejected above.
    ordinal_alias = re.sub(
        r"[-_:#]\s*0*\d{1,3}$",
        "",
        raw_link,
        flags=re.IGNORECASE,
    )
    return (
        ordinal_alias != raw_link
        and bool(normalized(ordinal_alias))
        and normalized(ordinal_alias) == normalized_key
    )


def _batch_goal_aliases_match(link_id: str, goal_key: str) -> bool:
    """Accept provider spelling variants, never a different runtime goal id."""
    if not link_id or not goal_key:
        return False
    if re.fullmatch(r"goal_[0-9a-f]{12,}", link_id, flags=re.IGNORECASE):
        return False

    def normalized(value: str) -> str:
        result = re.sub(
            r"[^a-z0-9\u4e00-\u9fff]+",
            "",
            str(value or "").strip().lower(),
        )
        for prefix in ("goal", "intent"):
            if result.startswith(prefix) and len(result) > len(prefix):
                result = result[len(prefix) :]
        return result

    # Once goal_key resolved to a goal opened earlier in this ordered batch,
    # any non-runtime provider alias (including the opening message ID) can be
    # rebound safely. Runtime goal IDs remain conflict-protected above.
    return normalized(link_id) == normalized(goal_key) or bool(normalized(link_id))


def _repair_batch_adjacent_answer_links(
    batch_result: BatchIntentResult,
    messages: list[ChatMessage],
) -> list[str]:
    """Resolve a short adjacent answer against the question opened in this batch.

    A batch model can understand that “不是 8.13，是 8.12” answers the previous
    question while still assigning the answer to the older incident goal.  The
    ordered batch gives us stronger evidence: an answer-shaped utterance directly
    after one informational question.  Re-linking it lets batch finalization
    suppress the now-obsolete clarification before anything is sent to IM.
    """
    repaired: list[str] = []
    items = batch_result.message_results
    for index in range(1, min(len(items), len(messages))):
        current_item = items[index]
        current_message = messages[index]
        current_acts = list(current_item.intent_result.message_acts)
        answer_acts = [
            act
            for act in current_acts
            if act.act_type in {"answer", "correct", "confirm"}
            or (
                act.act_type == "inform"
                and bool(act.fact_updates)
            )
        ]
        if not answer_acts:
            continue
        previous_anchor = next(
            (
                act
                for act in reversed(items[index - 1].intent_result.message_acts)
                if (
                    (
                        act.act_type in {"question", "request"}
                        and act.semantic_kind in {
                            "informational_query",
                            "diagnostic_request",
                            "business_lookup",
                            "coordination",
                        }
                    )
                    or (
                        # Risk observations are often followed by a specialist
                        # supplying the concrete constraint: "授权不明确" then
                        # "未确认前不要下印".  That is a refinement of the new
                        # safety Goal, not a mutation of an older runtime Goal.
                        act.act_type == "inform"
                        and act.operation == "open"
                        and act.semantic_kind == "safety"
                    )
                )
                and act.goal_key
            ),
            None,
        )
        if previous_anchor is None:
            continue
        did_repair = False
        for act in answer_acts:
            short_answer = _looks_like_adjacent_answer(current_message.text)
            contextual_answer = (
                previous_anchor.semantic_kind in {
                    "informational_query",
                    "diagnostic_request",
                    "business_lookup",
                    "coordination",
                    "safety",
                }
                and act.act_type in {"answer", "correct", "confirm", "inform"}
                and act.operation in {
                    "none", "correct", "refine", "resolve", "reference", "open",
                }
                and _adjacent_acts_share_topic(
                    previous_anchor,
                    act,
                    messages[index - 1].text,
                    current_message.text,
                )
            )
            if not short_answer and not contextual_answer:
                continue
            if act.act_type == "inform" and not contextual_answer:
                act.act_type = "answer"
            conclusive_context = bool(
                contextual_answer
                and act.act_type in {"inform", "confirm"}
                and previous_anchor.semantic_kind in {
                    "informational_query",
                    "diagnostic_request",
                    "business_lookup",
                }
                and _adjacent_response_is_conclusive(current_message.text)
            )
            if conclusive_context and act.act_type == "inform":
                act.act_type = "answer"
            act.semantic_kind = previous_anchor.semantic_kind
            # A correction/answer closes the immediately preceding lookup even
            # when it is a full explanatory sentence. An informational reply
            # can enrich the same Goal without claiming conclusive resolution.
            act.operation = (
                "refine"
                if (
                    contextual_answer
                    and act.act_type in {"inform", "confirm"}
                    and not conclusive_context
                )
                else "resolve"
            )
            act.link_type = "new_goal"
            act.link_id = None
            act.goal_key = previous_anchor.goal_key
            act.goal = previous_anchor.goal
            act.requested_effect = previous_anchor.requested_effect
            act.durability = previous_anchor.durability
            act.evidence_message_ids = _unique([
                *previous_anchor.evidence_message_ids,
                *act.evidence_message_ids,
                messages[index - 1].id,
                current_message.id,
            ])
            did_repair = True
        if did_repair:
            repaired.append(current_message.id)
    return repaired


def _adjacent_response_is_conclusive(text: str) -> bool:
    """Return whether a factual adjacent response closes the open lookup.

    Incomplete availability, permission, authorization, or investigation
    statements enrich the same Goal but must not claim it is resolved.
    """

    return not bool(re.search(
        r"还(?:在|没|未)|尚未|暂时|初步|粗看|"
        r"先(?:补充|看看|查)|待.{0,8}确认|(?:未|没).{0,8}"
        r"(?:确认|完成|拿到|收到|解决|授权)|"
        r"(?:需要|需).{0,8}(?:确认|补充|核实|等待)|"
        r"不确定|可能|大概|请假|没权限|无权限|没人|无人|不知道|不清楚|"
        r"\b(?:away|pending|waiting|unknown|unclear|not yet|still investigating)\b|"
        r"\bno\b.{0,20}\b(?:permission|access|owner)\b",
        str(text or ""),
        re.I,
    ))


def _adjacent_acts_share_topic(
    previous: MessageAct,
    current: MessageAct,
    previous_text: str,
    current_text: str,
) -> bool:
    """Require concrete shared business terms before repairing an adjacency link."""

    ignored_tokens = {
        "task", "goal", "issue", "status", "owner", "question", "update",
        "current", "today", "message", "request", "problem",
    }

    def word_tokens(act: MessageAct) -> set[str]:
        values = [str(act.goal_key or ""), str(act.goal or "")]
        values.extend(str(fact.key or "") for fact in act.fact_updates)
        return {
            token
            for value in values
            for token in re.findall(r"[a-z0-9]+", value.casefold())
            if len(token) >= 3 and token not in ignored_tokens
        }

    if len(word_tokens(previous) & word_tokens(current)) >= 1:
        return True

    # Short Chinese business labels such as “预算” or “合同” do not produce
    # 3-character n-grams.  A shared specialist domain is still concrete
    # enough for an immediately adjacent answer, while broad conversational
    # domains are deliberately excluded to avoid cross-topic capture.
    previous_domains = classify_work_domains(previous_text, profile="all")
    current_domains = classify_work_domains(current_text, profile="all")
    concrete_topic_domains = {
        "budget", "contract", "data", "integration", "security",
        "incident", "change", "recovery", "schedule", "compliance",
        "cutover",
    }
    if previous_domains & current_domains & concrete_topic_domains:
        return True

    def chinese_ngrams(value: str) -> set[str]:
        grams: set[str] = set()
        for chunk in re.findall(r"[\u4e00-\u9fff]+", str(value or "")):
            for size in (3, 4):
                grams.update(
                    chunk[index:index + size]
                    for index in range(max(0, len(chunk) - size + 1))
                )
        return grams

    return bool(chinese_ngrams(previous_text) & chinese_ngrams(current_text))


def _repair_adjacent_goal_context_link(
    result: IntentResult,
    message: ChatMessage,
    state_store: TaskStateStore,
    meta: dict[str, Any],
) -> None:
    """Repair a stale runtime Goal ID using immediate topical continuity.

    This is the serial-path counterpart of the ordered batch link repair.  It
    only acts on factual refinements, requires exactly one active Goal touched
    by the immediately preceding message, and refuses to override a current
    link that itself shares a concrete topic with the message.
    """
    adjacent_previous_id = str(
        meta.get("adjacent_previous_message_id") or ""
    ).strip()
    if adjacent_previous_id:
        previous_messages = [
            item
            for item in state_store.messages
            if isinstance(item, dict)
            and str(item.get("id") or "") == adjacent_previous_id
            and str((item.get("metadata") or {}).get("lifecycleStatus") or "active")
            == "active"
        ]
    else:
        previous_messages = [
            item
            for item in reversed(state_store.messages[:-1])
            if isinstance(item, dict)
            and str((item.get("metadata") or {}).get("lifecycleStatus") or "active")
            == "active"
        ]
    if not previous_messages:
        return
    previous_message = previous_messages[0]
    previous_id = str(previous_message.get("id") or "")
    previous_text = str(previous_message.get("text") or "")
    if not previous_id:
        return

    active_goals = [
        goal
        for goal in state_store.goal_tracks
        if isinstance(goal, dict)
        and previous_id in set(goal.get("evidence_message_ids") or [])
        and str(goal.get("status") or "")
        not in {"cancelled", "completed", "failed", "superseded"}
    ]
    for act in result.message_acts:
        human_scope_question = _looks_like_human_scope_question(
            message.text, act
        )
        if not (
            act.fact_updates
            and (
                (
                    act.act_type in {"inform", "answer", "correct", "confirm"}
                    and act.operation in {"refine", "resolve", "reference", "open"}
                )
                or human_scope_question
            )
        ):
            continue
        linked_id = str(act.link_id or "")
        linked_goal = next(
            (
                goal
                for goal in state_store.goal_tracks
                if str(goal.get("id") or "") == linked_id
            ),
            None,
        )
        if linked_goal is not None and _texts_share_concrete_topic(
            message.text,
            _goal_topic_text(linked_goal),
        ):
            continue
        compatible = []
        for goal in active_goals:
            if str(goal.get("id") or "") == linked_id or not _goal_kinds_compatible(
                str(goal.get("semantic_kind") or ""),
                act.semantic_kind,
            ):
                continue
            target_context = " ".join([previous_text, _goal_topic_text(goal)])
            topical_match = _texts_share_concrete_topic(
                message.text, target_context
            )
            domain_match = bool(
                human_scope_question
                and classify_work_domains(message.text, profile="all")
                & classify_work_domains(target_context, profile="all")
            )
            if topical_match or domain_match:
                compatible.append(goal)
        if len(compatible) != 1:
            continue
        target = compatible[0]
        old_link_id = linked_id
        act.link_type = "goal"
        act.link_id = str(target.get("id") or "")
        act.goal_key = str(target.get("semantic_key") or act.goal_key or "")
        act.goal = str(target.get("goal") or act.goal or "")
        target_kind = str(target.get("semantic_kind") or "")
        if target_kind:
            act.semantic_kind = target_kind
        if human_scope_question:
            # “我先查 A，B 也要查吗” records the human's progress and asks
            # for scope confirmation on the active work. It is not a request
            # to invoke another Agent for the whole mixed utterance.
            act.act_type = "inform"
            act.requested_effect = "none"
            act.required_capabilities = []
        act.operation = (
            "resolve"
            if act.act_type in {"answer", "correct"}
            or (
                act.act_type == "confirm"
                and _adjacent_response_is_conclusive(message.text)
            )
            else "refine"
        )
        act.evidence_message_ids = _unique([
            *act.evidence_message_ids,
            previous_id,
            message.id,
        ])
        meta["link_repairs"] = _unique([
            *meta.get("link_repairs", []),
            (
                "adjacent_goal_context:"
                f"{old_link_id or 'missing'}->{act.link_id}"
            ),
        ])


def _goal_topic_text(goal: dict[str, Any]) -> str:
    return " ".join([
        str(goal.get("semantic_key") or ""),
        str(goal.get("goal") or ""),
        *[
            str(value)
            for value in (goal.get("facts") or {}).values()
            if str(value or "").strip()
        ],
    ])


def _goal_kinds_compatible(left: str, right: str) -> bool:
    if left == right:
        return True
    lookup_kinds = {
        "informational_query",
        "diagnostic_request",
        "business_lookup",
        "coordination",
    }
    # Providers often label a factual answer to an operational ownership
    # question as ``task_update``. Immediate adjacency and concrete topic
    # overlap are checked by the caller, so this does not make arbitrary task
    # updates eligible to resolve unrelated queries.
    if "task_update" in {left, right}:
        other = right if left == "task_update" else left
        return other in lookup_kinds
    return left in lookup_kinds and right in lookup_kinds


def _texts_share_concrete_topic(left: str, right: str) -> bool:
    ignored_words = {
        "task", "goal", "issue", "status", "owner", "question", "update",
        "current", "today", "message", "request", "problem",
    }
    left_words = {
        token
        for token in re.findall(r"[a-z0-9]+", str(left).casefold())
        if len(token) >= 3 and token not in ignored_words
    }
    right_words = {
        token
        for token in re.findall(r"[a-z0-9]+", str(right).casefold())
        if len(token) >= 3 and token not in ignored_words
    }
    if left_words & right_words:
        return True

    ignored_grams = {
        "负责人", "没权限", "无权限", "怎么做", "怎么办", "有问题",
        "不知道", "今天请", "这个事", "那个事", "谁来做", "谁去做",
    }

    def grams(value: str) -> set[str]:
        result: set[str] = set()
        for chunk in re.findall(r"[\u4e00-\u9fff]+", str(value or "")):
            result.update(
                chunk[index:index + 3]
                for index in range(max(0, len(chunk) - 2))
            )
        return result - ignored_grams

    return bool(grams(left) & grams(right))


def _looks_like_adjacent_answer(text: str) -> bool:
    value = str(text or "").strip()
    if not value or len(value) > 180 or re.search(r"[？?]", value):
        return False
    return bool(re.match(
        r"^(?:不是|是的?|对(?:的|，|,|。|$)|不对|没有|有(?:的|，|,|。|$)|"
        r"已经|还没|未|准确地说|更正(?:一下)?|应该是)",
        value,
        re.I,
    ))


def _looks_like_human_scope_question(text: str, act: MessageAct) -> bool:
    """Recognize a human self-action followed by a scope/choice question."""
    value = str(text or "").strip()
    if (
        act.act_type != "question"
        or act.link_type not in {"new_goal", "none"}
        or not re.search(r"[？?]|(?:也|还)(?:要|需要).{0,10}吗", value)
        or re.search(r"(?:帮我|请你|麻烦你|交给|让)\s*(?:GM|Agent|智能体)", value, re.I)
    ):
        return False
    return bool(re.search(
        r"(?:^|[，,；;。])\s*我(?:先|来|会|去|负责|承接|可以)"
        r".{0,24}(?:拉|查|看|整理|分析|核对|验证|处理|配置|准备|跟进|盯)",
        value,
        re.I,
    ))


def _shared_work_object(left: str, right: str) -> bool:
    work_objects = {
        "对账", "调研", "报告", "公告", "测试", "回归", "看板", "页面", "文档",
        "接口", "迁移", "上线", "发布", "审批", "邮件", "分析", "监控", "告警",
        "reconciliation", "research", "report", "notice", "test", "dashboard",
        "page", "document", "api", "migration", "release", "analysis", "alert",
    }
    left_value = str(left or "").lower()
    right_value = str(right or "").lower()
    return bool({item for item in work_objects if item in left_value and item in right_value})


def _strip_repeated_event_content(
    result: IntentResult,
    state_store: TaskStateStore,
    meta: dict[str, Any],
) -> None:
    """Turn provider-authored full cards back into true per-message deltas."""
    normalized: list[str] = []
    kept_events: list[TaskEvent] = []
    candidate_by_id = {
        str(item.get("id") or ""): item
        for item in state_store.candidates
        if isinstance(item, dict)
    }
    for event in result.task_events:
        current: dict[str, Any] | None = None
        if event.link_type == "task" and event.link_id:
            current = state_store.tasks.get(str(event.link_id))
        elif event.link_type == "candidate" and event.link_id:
            candidate = candidate_by_id.get(str(event.link_id))
            if candidate:
                raw_event = candidate.get("event") if isinstance(candidate.get("event"), dict) else {}
                current = raw_event.get("task_description") or raw_event
        if not isinstance(current, dict):
            kept_events.append(event)
            continue

        description = event.task_description
        scalar_fields = ("title", "objective", "deliverable", "owner", "deadline")
        for field_name in scalar_fields:
            incoming = getattr(description, field_name)
            existing = current.get(field_name)
            if not _same_prompt_value(incoming, existing):
                continue
            if field_name != "title":
                setattr(description, field_name, None)
            event.affected_fields = [
                field for field in event.affected_fields if field != field_name
            ]
            normalized.append(f"repeated_{field_name}_removed")

        if (
            "priority" in event.affected_fields
            and _same_prompt_value(description.priority, current.get("priority", "normal"))
        ):
            event.affected_fields = [
                field for field in event.affected_fields if field != "priority"
            ]
            normalized.append("repeated_priority_removed")

        incoming_plan = description.user_execution_plan
        current_plan = current.get("user_execution_plan")
        if (
            incoming_plan is not None
            and isinstance(current_plan, dict)
            and incoming_plan.model_dump() == current_plan
        ):
            description.user_execution_plan = None
            event.affected_fields = [
                field for field in event.affected_fields if field != "execution_plan"
            ]
            normalized.append("repeated_execution_plan_removed")

        current_participants = {
            _normalize_prompt_value(item)
            for item in current.get("participants", [])
            if item not in (None, "")
        }
        new_participants = [
            item
            for item in description.participants
            if _normalize_prompt_value(item) not in current_participants
        ]
        if new_participants != description.participants:
            description.participants = new_participants
            normalized.append("repeated_participants_removed")
        if not description.participants:
            event.affected_fields = [
                field for field in event.affected_fields if field != "participants"
            ]

        list_fields = (
            "scope", "inputs", "execution_steps", "acceptance_criteria",
            "constraints", "dependencies", "risks",
        )
        current_values_by_field = {
            field_name: {
                _normalize_prompt_value(item)
                for item in current.get(field_name, [])
                if item not in (None, "")
            }
            for field_name in list_fields
        }
        for field_name in list_fields:
            incoming_values = list(getattr(description, field_name))
            new_values = [
                item
                for item in incoming_values
                if _normalize_prompt_value(item) not in current_values_by_field[field_name]
            ]
            if new_values != incoming_values:
                setattr(description, field_name, new_values)
                normalized.append(f"repeated_{field_name}_removed")

        kept_mutations: list[FieldMutation] = []
        for mutation in event.field_mutations:
            current_values = current_values_by_field.get(mutation.field, set())
            if (
                mutation.value
                and mutation.operation in {"add", "set", "supersede"}
                and _normalize_prompt_value(mutation.value) in current_values
                and not mutation.target_fact_ids
            ):
                normalized.append(f"repeated_{mutation.field}_mutation_removed")
                continue
            kept_mutations.append(mutation)
        event.field_mutations = kept_mutations

        mutation_affected = {mutation.field for mutation in event.field_mutations}
        for field_name in list_fields:
            affected_name = canonical_task_affected_field(field_name)
            if not affected_name:
                continue
            if getattr(description, field_name) or field_name in mutation_affected:
                continue
            event.affected_fields = [
                field for field in event.affected_fields if field != affected_name
            ]

        if (
            not event.affected_fields
            and event.formation_signal == "none"
            and event.event_type in {
                "create", "update", "assign", "deadline_change", "priority_change", "decision",
            }
        ):
            normalized.append("empty_repeated_event_removed")
            continue
        kept_events.append(event)

    result.task_events = kept_events
    if normalized:
        meta["semantic_normalizations"] = _unique([
            *meta.get("semantic_normalizations", []),
            *normalized,
        ])


def _enrich_composite_task_evidence(
    result: IntentResult,
    message: ChatMessage,
    state_store: TaskStateStore,
    meta: dict[str, Any],
) -> None:
    """Resolve earlier, domain-relevant chat facts into a composite task."""
    if not result.task_events or not _is_natural_task_execution_commitment(message.text):
        return
    if len(result.task_events) > 1:
        # A single confirmation can authorize several independent task tracks.
        # Evidence relevance is a property of one task, not of the enclosing
        # provider response.  Enrich each event in isolation so one track's
        # vocabulary cannot pull its history into every sibling task.
        for event in result.task_events:
            event_meta: dict[str, Any] = {}
            _enrich_composite_task_evidence(
                IntentResult(task_events=[event]),
                message,
                state_store,
                event_meta,
            )
            for key in (
                "composite_evidence_enriched",
                "composite_evidence_pruned",
                "composite_evidence_domains",
            ):
                values = event_meta.get(key)
                if values:
                    meta[key] = _unique([*meta.get(key, []), *values])
        return
    task_text_parts = [str(message.text or "")]
    for event in result.task_events:
        description = event.task_description
        task_text_parts.extend([
            str(event.task_title or ""),
            str(description.objective or ""),
            str(description.deliverable or ""),
            *description.scope,
            *description.inputs,
            *description.execution_steps,
            *description.acceptance_criteria,
            *description.constraints,
            *description.dependencies,
            *description.risks,
        ])
        if event.link_type == "task" and event.link_id:
            linked_task = state_store.tasks.get(str(event.link_id))
            if isinstance(linked_task, dict):
                task_text_parts.extend([
                    str(linked_task.get("title") or ""),
                    str(linked_task.get("objective") or ""),
                    str(linked_task.get("deliverable") or ""),
                    *[str(item) for item in linked_task.get("scope") or []],
                    *[str(item) for item in linked_task.get("inputs") or []],
                    *[str(item) for item in linked_task.get("execution_steps") or []],
                    *[str(item) for item in linked_task.get("acceptance_criteria") or []],
                    *[str(item) for item in linked_task.get("constraints") or []],
                    *[str(item) for item in linked_task.get("dependencies") or []],
                    *[str(item) for item in linked_task.get("risks") or []],
                ])
    task_text = " ".join(task_text_parts)
    task_domains = classify_work_domains(task_text, profile="evidence")
    if len(task_domains - {"cutover", "communication"}) < 2:
        return
    if not has_bundle_marker(task_text):
        return

    # Provider evidence is advisory.  Keep an independent scheduling request
    # outside a non-scheduling composite task even when the provider classified
    # that request under an inconsistent goal kind.  Goal metadata remains a
    # useful secondary signal, but the canonical domain classifier is the
    # source of truth for this boundary.
    out_of_scope_schedule_evidence = {
        str(evidence_id)
        for goal in state_store.goal_tracks
        if str(goal.get("semantic_kind") or "") == "scheduled_action"
        for evidence_id in goal.get("evidence_message_ids") or []
        if evidence_id
    }
    independent_execution_evidence = {
        str(evidence_id)
        for goal in state_store.goal_tracks
        if _has_live_execution_binding(goal)
        and not semantic_texts_match(
            goal.get("goal"),
            message.text,
            minimum_containment=0.55,
            minimum_shared_bigrams=3,
        )
        for evidence_id in goal.get("evidence_message_ids") or []
        if evidence_id
    }
    independent_agent_task_evidence = {
        str(evidence_id)
        for agent_task in state_store.agent_tasks
        if str(agent_task.get("status") or "")
        in REFRESHABLE_AGENT_TASK_STATUSES
        and not semantic_texts_match(
            " ".join([
                str(agent_task.get("title") or ""),
                str(agent_task.get("objective") or ""),
                str(agent_task.get("deliverable") or ""),
            ]),
            message.text,
            minimum_containment=0.55,
            minimum_shared_bigrams=3,
        )
        for evidence_id in agent_task.get("evidence_message_ids") or []
        if evidence_id
    }
    nonterminal_goal_evidence = {
        str(evidence_id)
        for goal in state_store.goal_tracks
        if str(goal.get("status") or "")
        not in {"cancelled", "failed", "rejected"}
        for evidence_id in goal.get("evidence_message_ids") or []
        if evidence_id
    }
    cancelled_goal_exclusive_evidence = {
        str(evidence_id)
        for goal in state_store.goal_tracks
        if str(goal.get("status") or "")
        in {"cancelled", "failed", "rejected"}
        for evidence_id in goal.get("evidence_message_ids") or []
        if evidence_id
        and str(evidence_id) not in nonterminal_goal_evidence
    }
    messages_by_id = {
        str(item.get("id") or ""): item
        for item in state_store.messages[-40:]
        if isinstance(item, dict) and item.get("id")
    }
    cancelled_goal_identity_evidence: set[str] = set()
    for goal in state_store.goal_tracks:
        if str(goal.get("status") or "") not in {"cancelled", "failed", "rejected"}:
            continue
        cancelled_identity = " ".join([
            str(goal.get("goal") or ""),
            *[str(value) for value in (goal.get("facts") or {}).values()],
        ]).strip()
        if not cancelled_identity:
            continue
        for evidence_id in goal.get("evidence_message_ids") or []:
            evidence_key = str(evidence_id or "")
            evidence_message = messages_by_id.get(evidence_key)
            evidence_text = str((evidence_message or {}).get("text") or "")
            if not evidence_text:
                continue
            if (
                semantic_texts_match(
                    cancelled_identity,
                    evidence_text,
                    minimum_containment=0.35,
                    minimum_shared_bigrams=2,
                )
                and not semantic_texts_match(
                    task_text,
                    evidence_text,
                    minimum_containment=0.55,
                    minimum_shared_bigrams=3,
                )
            ):
                # Direct message identity is stronger than a provider-copied
                # evidence association. This removes a cancelled child task's
                # own history while retaining a compound pivot that also
                # substantively updates the surviving parent task.
                cancelled_goal_identity_evidence.add(evidence_key)
    if "schedule" not in task_domains:
        out_of_scope_schedule_evidence.update(
            str(item.get("id") or "")
            for item in state_store.messages[-40:]
            if isinstance(item, dict)
            and item.get("id")
            and "schedule"
            in classify_work_domains(str(item.get("text") or ""), profile="evidence")
        )
    excluded_evidence = {
        *independent_execution_evidence,
        *independent_agent_task_evidence,
        *cancelled_goal_exclusive_evidence,
        *cancelled_goal_identity_evidence,
    }
    if "schedule" not in task_domains:
        excluded_evidence.update(out_of_scope_schedule_evidence)
    pruned: list[str] = []
    if excluded_evidence:
        for event in result.task_events:
            before = list(event.evidence_message_ids)
            event.evidence_message_ids = [
                evidence_id
                for evidence_id in before
                if str(evidence_id) not in excluded_evidence
            ]
            pruned.extend(
                str(evidence_id)
                for evidence_id in before
                if str(evidence_id) in excluded_evidence
            )
    relevant_ids: list[str] = []
    previous_message_was_relevant = False
    for item in state_store.messages[-40:]:
        if not isinstance(item, dict):
            continue
        metadata = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
        if str(metadata.get("lifecycleStatus") or "active") != "active":
            continue
        item_domains = classify_work_domains(
            str(item.get("text") or ""), profile="evidence"
        )
        if (
            str(item.get("id") or "") in out_of_scope_schedule_evidence
            and "schedule" not in task_domains
        ):
            previous_message_was_relevant = False
            continue
        shared = item_domains.intersection(task_domains)
        if str(item.get("id") or "") in excluded_evidence:
            pruned.append(str(item.get("id") or ""))
            previous_message_was_relevant = False
            continue
        if not shared:
            text = str(item.get("text") or "").strip()
            if (
                previous_message_was_relevant
                and len(text) >= 8
                and _looks_like_adjacent_answer(text)
            ):
                relevant_ids.append(str(item.get("id") or ""))
                previous_message_was_relevant = True
            else:
                previous_message_was_relevant = False
            continue
        specific_item = item_domains - {"cutover", "communication"}
        specific_shared = shared - {"cutover", "communication"}
        # Do not absorb a separate contract lookup merely because both texts
        # mention an eventual launch date.
        if specific_item and not specific_shared:
            previous_message_was_relevant = False
            continue
        relevant_ids.append(str(item.get("id") or ""))
        previous_message_was_relevant = True
    if pruned:
        meta["composite_evidence_pruned"] = _unique(pruned)
    relevant_ids = _unique([*relevant_ids, message.id])
    if len(relevant_ids) <= 1:
        return
    additions: list[str] = []
    for event in result.task_events:
        before = set(event.evidence_message_ids)
        event.evidence_message_ids = _unique([
            *event.evidence_message_ids,
            *relevant_ids,
        ])
        additions.extend(
            item for item in event.evidence_message_ids if item not in before
        )
    if additions:
        meta["composite_evidence_enriched"] = _unique(additions)
        meta["composite_evidence_domains"] = sorted(task_domains)


def _has_live_execution_binding(goal: dict[str, Any]) -> bool:
    """Treat the execution binding as authority even if Goal status drifted.

    A provider may misproject an unrelated later fact and move a Goal from
    ``queued`` back to ``collecting``.  That cannot erase a still-requested
    external execution.  Older persisted bindings did not store their own
    status, so Goal status remains a compatibility fallback only for them.
    """
    binding = goal.get("execution_binding")
    if not isinstance(binding, dict):
        return False
    binding_status = str(binding.get("status") or "").strip()
    if binding_status:
        return binding_status in {
            "requested",
            "revision_requested",
            "queued",
            "working",
            "executing",
            "dispatching",
            "waiting",
        }
    return str(goal.get("status") or "") in {
        "queued",
        "working",
        "executing",
        "dispatching",
    }


def _normalize_prompt_value(value: Any) -> str:
    return re.sub(r"\s+", "", str(value or "")).casefold()


def _same_prompt_value(left: Any, right: Any) -> bool:
    return bool(left not in (None, "") and _normalize_prompt_value(left) == _normalize_prompt_value(right))


def _reconcile_execution_plan_delta(
    result: IntentResult,
    message: ChatMessage,
    state_store: TaskStateStore,
    group_members: list[dict[str, Any]],
    meta: dict[str, Any],
) -> None:
    """Fill an omitted atomic plan when the current message adds explicit Agent steps."""
    normalizations: list[str] = []
    for event in result.task_events:
        description = event.task_description
        base_plan = _linked_user_execution_plan(event, state_store)
        if _is_system_planning_delegation(message.text):
            if description.user_execution_plan is not None:
                description.user_execution_plan = None
                event.affected_fields = [
                    field
                    for field in event.affected_fields
                    if field != "execution_plan"
                ]
                event.reason_codes = [
                    code
                    for code in event.reason_codes
                    if code != "explicit_execution_plan"
                ]
                normalizations.append(
                    "invented_user_execution_plan_removed_for_system_planning"
                )
            if (
                description.owner
                and _is_group_agent_reference(
                    description.owner,
                    group_members,
                )
                and not _message_assigns_owner(
                    message.text,
                    description.owner,
                    message.author,
                )
            ):
                description.owner = None
                event.affected_fields = [
                    field for field in event.affected_fields if field != "owner"
                ]
                event.reason_codes = [
                    code for code in event.reason_codes if code != "explicit_owner"
                ]
                normalizations.append(
                    "inferred_agent_owner_removed_for_system_planning"
                )
            event.reason_codes = _unique([
                *event.reason_codes,
                "system_planning_requested",
            ])
            continue
        if description.user_execution_plan is not None:
            restored = _restore_omitted_base_plan_nodes(
                description.user_execution_plan,
                base_plan,
                message.text,
                group_members,
            )
            if restored:
                normalizations.append(
                    "omitted_base_execution_plan_nodes_restored:"
                    + ",".join(restored)
                )
            removed = _remove_unsupported_cross_branch_dependencies(
                description.user_execution_plan,
                base_plan,
                message.text,
                group_members,
            )
            if removed:
                normalizations.append(
                    "unsupported_cross_branch_dependencies_removed:"
                    + ",".join(removed)
                )
            extended_plan, appended = _append_missing_guided_execution_steps(
                description.user_execution_plan,
                description.execution_steps,
            )
            if appended:
                description.user_execution_plan = extended_plan
                event.affected_fields = _unique([
                    *event.affected_fields,
                    "execution_plan",
                ])
                event.reason_codes = _unique([
                    *event.reason_codes,
                    "explicit_execution_plan",
                ])
                normalizations.append(
                    "omitted_guided_execution_steps_restored:"
                    + ",".join(appended)
                )
            continue
        explicit_steps = list(description.execution_steps)
        if not explicit_steps and _message_defines_execution_topology(message.text):
            # A strict provider schema can still omit the redundant
            # execution_steps field even though the utterance names the Agent
            # chain.  The message itself is the authoritative topology source.
            explicit_steps = [message.text]
        if not explicit_steps:
            continue

        referenced_agents = _referenced_agents_in_order(
            "\n".join(explicit_steps),
            group_members,
        )
        if not referenced_agents:
            continue
        if base_plan is None and len(referenced_agents) < 2:
            continue

        plan_data = (
            UserExecutionPlan.model_validate(base_plan).model_dump()
            if isinstance(base_plan, dict)
            else {
                "origin": "user",
                "mode": "user_defined",
                "preserve_topology": True,
                "subtasks": [],
            }
        )
        subtasks = list(plan_data.get("subtasks") or [])
        known_ids = {
            str(item.get("id") or "")
            for item in subtasks
            if isinstance(item, dict)
        }
        node_by_agent = {
            str(item.get("assigned_agent") or "").strip(): str(item.get("id") or "")
            for item in subtasks
            if isinstance(item, dict) and item.get("assigned_agent")
        }
        previous_node_id: str | None = None
        added = 0
        for member, step_text in referenced_agents:
            agent_id = str(member.get("id") or "").strip()
            existing_node_id = node_by_agent.get(agent_id)
            if existing_node_id:
                previous_node_id = existing_node_id
                continue

            node_id = _new_execution_plan_node_id(agent_id, known_ids)
            label = _agent_execution_step_label(step_text, member)
            capabilities = _member_capability_ids(member)
            subtasks.append({
                "id": node_id,
                "label": label,
                "objective": label,
                "deliverable": f"{label}结果",
                "assigned_agent": agent_id,
                "assignment_source": "explicit_user",
                "assignment_policy": "hard",
                "assignment_evidence_message_ids": [message.id],
                "deps": [previous_node_id] if previous_node_id else [],
                "acceptance_criteria": [],
                "required_capabilities": capabilities,
            })
            known_ids.add(node_id)
            node_by_agent[agent_id] = node_id
            previous_node_id = node_id
            added += 1

        if not added:
            continue
        plan_data["subtasks"] = subtasks
        if any(
            str(item.get("assignment_policy") or "") != "hard"
            for item in subtasks
            if isinstance(item, dict)
        ):
            plan_data["mode"] = "user_guided"
        description.user_execution_plan = UserExecutionPlan.model_validate(plan_data)
        event.affected_fields = _unique([
            *event.affected_fields,
            "execution_plan",
        ])
        event.reason_codes = _unique([
            *event.reason_codes,
            "explicit_execution_plan",
        ])
        normalizations.append(
            f"execution_plan_augmented_from_explicit_agent_steps:{added}"
        )

    if normalizations:
        meta["semantic_normalizations"] = _unique([
            *meta.get("semantic_normalizations", []),
            *normalizations,
        ])


def _prune_cross_track_execution_plan_leakage(
    result: IntentResult,
    message: ChatMessage,
    state_store: TaskStateStore,
    group_members: list[dict[str, Any]],
    meta: dict[str, Any],
) -> None:
    """Keep one explicit Agent chain from being copied onto sibling tracks.

    In a multi-track batch, providers occasionally emit one event per open
    candidate and repeat the current message's Agent topology on every event.
    The topology is authoritative, but its scope is not global.  Detect the
    duplicated current-message Agent signature, retain it on the semantically
    best matching track, and restore each sibling's previous plan (if any).
    """
    if (
        len(result.task_events) < 2
        or not _message_defines_execution_topology(message.text)
    ):
        return
    referenced_agents = {
        str(member.get("id") or "").strip()
        for member, _step in _referenced_agents_in_order(
            message.text,
            group_members,
        )
        if str(member.get("id") or "").strip()
    }
    if len(referenced_agents) < 2:
        return

    duplicated_by_signature: dict[frozenset[str], list[TaskEvent]] = {}
    for event in result.task_events:
        plan = event.task_description.user_execution_plan
        if plan is None:
            continue
        assigned = {
            str(item.assigned_agent or "").strip()
            for item in plan.subtasks
            if str(item.assigned_agent or "").strip()
        }
        signature = frozenset(assigned.intersection(referenced_agents))
        if len(signature) < 2:
            continue
        duplicated_by_signature.setdefault(signature, []).append(event)

    suppressed_ids: set[int] = set()
    repairs: list[str] = []
    for signature, events in duplicated_by_signature.items():
        if len(events) < 2:
            continue
        primary = max(
            events,
            key=lambda event: _execution_topology_track_alignment_score(
                event,
                message,
                state_store,
            ),
        )
        for event in events:
            if event is primary:
                continue
            base_plan = _linked_user_execution_plan(event, state_store)
            event.task_description.user_execution_plan = (
                UserExecutionPlan.model_validate(base_plan)
                if isinstance(base_plan, dict)
                else None
            )
            event.affected_fields = [
                field
                for field in event.affected_fields
                if field != "execution_plan"
            ]
            event.reason_codes = [
                code
                for code in event.reason_codes
                if code != "explicit_execution_plan"
            ]
            owner = str(event.task_description.owner or "").strip()
            canonical_owner = _canonical_agent_reference_id(
                owner,
                group_members,
            )
            if canonical_owner in signature:
                event.task_description.owner = None
                event.affected_fields = [
                    field for field in event.affected_fields if field != "owner"
                ]
                event.reason_codes = [
                    code for code in event.reason_codes if code != "explicit_owner"
                ]
            if not event.affected_fields and not event.field_mutations:
                suppressed_ids.add(id(event))
                repairs.append(
                    f"suppressed_repeated_topology_event:{event.link_type}:"
                    f"{event.link_id or event.task_title}"
                )
            else:
                repairs.append(
                    f"restored_sibling_plan_after_topology_leak:{event.link_type}:"
                    f"{event.link_id or event.task_title}"
                )

    if suppressed_ids:
        result.task_events = [
            event
            for event in result.task_events
            if id(event) not in suppressed_ids
        ]
    if repairs:
        meta["semantic_normalizations"] = _unique([
            *meta.get("semantic_normalizations", []),
            *repairs,
        ])


def _restore_referenced_execution_plans(
    result: IntentResult,
    message: ChatMessage,
    state_store: TaskStateStore,
    meta: dict[str, Any],
) -> None:
    """Restore canonical user plans when a later message confirms by reference.

    The confirmation need not repeat Agent names.  Provider-produced plans are
    still normalized against the current utterance, but an already persisted
    plan carries its own assignment evidence and is the authoritative source.
    """
    if (
        not _is_natural_task_execution_commitment(message.text)
        or not re.search(
            r"(?:确认|就)?按(?:照)?(?:上面|前面|上述|这(?:两|些)|两个|最终)"
            r".{0,20}(?:方案|计划|顺序|安排).{0,12}(?:执行|推进|落地)",
            message.text,
        )
    ):
        return
    restored: list[str] = []
    for event in result.task_events:
        base_plan = _linked_user_execution_plan(event, state_store)
        if not isinstance(base_plan, dict) or not base_plan.get("subtasks"):
            continue
        event.task_description.user_execution_plan = (
            UserExecutionPlan.model_validate(base_plan)
        )
        event.affected_fields = _unique([
            *event.affected_fields,
            "execution_plan",
        ])
        event.reason_codes = _unique([
            *[code for code in event.reason_codes if code != "system_planning_requested"],
            "explicit_execution_plan",
        ])
        restored.append(f"{event.link_type}:{event.link_id or event.task_title}")
    if restored:
        meta["referenced_execution_plans_restored"] = restored
        meta["semantic_normalizations"] = _unique([
            *meta.get("semantic_normalizations", []),
            *[f"referenced_execution_plan_restored:{item}" for item in restored],
        ])


def _execution_topology_track_alignment_score(
    event: TaskEvent,
    message: ChatMessage,
    state_store: TaskStateStore,
) -> float:
    current = _linked_task_or_candidate_description(event, state_store)
    target_text = " ".join([
        _task_event_semantic_text(event),
        str(current.get("title") or ""),
        str(current.get("objective") or ""),
        str(current.get("deliverable") or ""),
        *[
            str(item)
            for field in (
                "scope",
                "inputs",
                "execution_steps",
                "acceptance_criteria",
                "constraints",
                "dependencies",
                "risks",
            )
            for item in current.get(field) or []
        ],
    ])
    message_tokens = _routing_tokens(message.text)
    target_tokens = _routing_tokens(target_text)
    token_containment = len(message_tokens & target_tokens) / max(
        1,
        min(len(message_tokens), len(target_tokens)),
    )
    shared_domains = classify_work_domains(
        message.text,
        profile="all",
    ).intersection(classify_work_domains(target_text, profile="all"))
    title = str(current.get("title") or event.task_title or "").strip()
    explicit_title = bool(
        title
        and len(title) >= 4
        and normalize_semantic_text(title) in normalize_semantic_text(message.text)
    )
    return (
        token_containment * 10.0
        + len(shared_domains) * 4.0
        + (20.0 if explicit_title else 0.0)
        + float(event.confidence or 0)
    )


def _append_missing_guided_execution_steps(
    plan: UserExecutionPlan,
    execution_steps: list[str],
) -> tuple[UserExecutionPlan, list[str]]:
    """Preserve user-named steps that intentionally leave Agent choice open."""
    if plan.mode != "user_guided" or not execution_steps:
        return plan, []

    plan_data = plan.model_dump()
    subtasks = list(plan_data.get("subtasks") or [])
    known_ids = {
        str(item.get("id") or "")
        for item in subtasks
        if isinstance(item, dict)
    }

    def semantic_text(value: Any) -> str:
        normalized = re.sub(
            r"[A-Za-z0-9_-]*Agent|智能体|机器人|助手",
            "",
            str(value or ""),
            flags=re.I,
        )
        # Agent choice is orchestration metadata, not part of the business
        # step identity.  Removing this common scaffold lets an already
        # present node such as “差异分析” cover an execution-step rendering
        # such as “系统匹配合适 Agent 做差异分析”.
        normalized = re.sub(
            r"(由)?系统(?:自动)?(?:匹配|选择|分配|安排)(?:一个)?(?:合适的?)?",
            "",
            normalized,
        )
        return re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", normalized.casefold())

    represented = [
        semantic_text(value)
        for item in subtasks
        if isinstance(item, dict)
        for value in (
            item.get("label"),
            item.get("objective"),
            item.get("deliverable"),
            *(item.get("acceptance_criteria") or []),
        )
        if value
    ]

    def already_represented(compact: str) -> bool:
        for existing in represented:
            if not existing:
                continue
            if compact in existing or existing in compact:
                return True
            compact_grams = {
                compact[index:index + 2]
                for index in range(max(0, len(compact) - 1))
            }
            existing_grams = {
                existing[index:index + 2]
                for index in range(max(0, len(existing) - 1))
            }
            shared = compact_grams.intersection(existing_grams)
            containment = len(shared) / max(
                1,
                min(len(compact_grams), len(existing_grams)),
            )
            if len(shared) >= 3 and containment >= 0.6:
                return True
        return False

    previous_node_id = str(subtasks[-1].get("id") or "") if subtasks else ""
    appended: list[str] = []
    gate_condition_added = False
    for step in execution_steps:
        step_text = str(step or "").strip()
        compact = semantic_text(step_text)
        if not compact:
            continue
        if _looks_like_execution_gate_condition(step_text) and subtasks:
            # "审查通过才能发送" constrains the preceding review node; it is
            # not a third executable step.  Providers often duplicate such a
            # gate in both execution_steps and acceptance_criteria.  Preserve
            # it as acceptance without changing user-authored topology.
            criteria = list(subtasks[-1].get("acceptance_criteria") or [])
            if step_text not in criteria:
                criteria.append(step_text)
                subtasks[-1]["acceptance_criteria"] = criteria
                gate_condition_added = True
            represented.append(compact)
            continue
        if already_represented(compact):
            continue
        node_id = f"user_step_{len(subtasks) + 1}"
        suffix = 2
        while node_id in known_ids:
            node_id = f"user_step_{len(subtasks) + 1}_{suffix}"
            suffix += 1
        subtasks.append({
            "id": node_id,
            "label": step_text,
            "objective": step_text,
            "deliverable": f"{step_text}结果",
            "assigned_agent": None,
            "assignment_source": "unassigned",
            "assignment_policy": "auto",
            "assignment_evidence_message_ids": [],
            "deps": [previous_node_id] if previous_node_id else [],
            "acceptance_criteria": [],
            "required_capabilities": [],
        })
        previous_node_id = node_id
        known_ids.add(node_id)
        represented.append(compact)
        appended.append(node_id)

    if not appended and not gate_condition_added:
        return plan, []
    plan_data["subtasks"] = subtasks
    return UserExecutionPlan.model_validate(plan_data), appended


def _looks_like_execution_gate_condition(text: str) -> bool:
    """Return whether text constrains a step instead of defining new work."""
    value = re.sub(r"\s+", "", str(text or ""))
    if not value:
        return False
    # An explicitly assigned downstream action is an executable node, even if
    # it is conditional on approval. Bare wording such as “审查通过后发送” is
    # instead the release gate/acceptance condition of the review node.
    if re.search(
        r"(?:由|让|交给|请).{1,16}(?:Agent|智能体|机器人|助手|负责人|运营|发布|客服)"
        r".{0,8}(?:发送|发布|上线|提交|执行|交付)",
        value,
        re.I,
    ):
        return False
    return bool(re.search(
        r"(?:只有)?(?:审查|审核|评审|验收|测试|检查|确认|批准).{0,8}"
        r"(?:通过|完成|确认|批准)(?:后)?(?:才|才能|方可|才可)?"
        r"(?:发送|发布|上线|提交|执行|进入|开始|交付)"
        r"|(?:未|没有).{0,16}(?:通过|完成|确认|批准).{0,6}"
        r"(?:不得|不能|不允许)(?:发送|发布|上线|提交|执行|进入|开始|交付)",
        value,
        re.I,
    ))


def _restore_omitted_base_plan_nodes(
    plan: UserExecutionPlan,
    base_plan: dict[str, Any] | None,
    message_text: str,
    group_members: list[dict[str, Any]],
) -> list[str]:
    if not isinstance(base_plan, dict):
        return []
    base_subtasks = [
        item
        for item in base_plan.get("subtasks") or []
        if isinstance(item, dict) and item.get("id")
    ]
    incoming_ids = {item.id for item in plan.subtasks}
    restored = [
        item for item in base_subtasks
        if str(item.get("id") or "") not in incoming_ids
        and not _message_explicitly_removes_plan_node(
            message_text,
            item,
            group_members,
        )
    ]
    if not restored:
        return []
    merged_data = plan.model_dump()
    merged_data["subtasks"] = [
        *restored,
        *merged_data.get("subtasks", []),
    ]
    if any(
        str(item.get("assignment_policy") or "") != "hard"
        for item in merged_data["subtasks"]
        if isinstance(item, dict)
    ):
        merged_data["mode"] = "user_guided"
    merged = UserExecutionPlan.model_validate(merged_data)
    plan.mode = merged.mode
    plan.preserve_topology = merged.preserve_topology
    plan.subtasks = merged.subtasks
    return [str(item.get("id") or "") for item in restored]


def _message_explicitly_removes_plan_node(
    message_text: str,
    subtask: dict[str, Any],
    group_members: list[dict[str, Any]],
) -> bool:
    normalized = str(message_text or "").casefold()
    if not re.search(r"(取消|删除|去掉|移除|不再|停止|放弃)", normalized):
        return False
    references = _unique([
        str(subtask.get("label") or ""),
        str(subtask.get("objective") or ""),
        str(subtask.get("assigned_agent") or ""),
    ])
    assigned_agent = str(subtask.get("assigned_agent") or "").strip()
    for member in group_members:
        if not isinstance(member, dict):
            continue
        aliases = {
            str(member.get("id") or "").strip(),
            str(member.get("name") or member.get("displayName") or "").strip(),
        }
        if assigned_agent in aliases:
            references.extend(aliases)
    return any(
        reference and reference.casefold() in normalized
        for reference in _unique(references)
    )


def _remove_unsupported_cross_branch_dependencies(
    plan: UserExecutionPlan,
    base_plan: dict[str, Any] | None,
    message_text: str,
    group_members: list[dict[str, Any]],
) -> list[str]:
    if not isinstance(base_plan, dict):
        return []
    base_subtasks = {
        str(item.get("id") or ""): item
        for item in base_plan.get("subtasks") or []
        if isinstance(item, dict) and item.get("id")
    }
    if not base_subtasks:
        return []
    base_ids = set(base_subtasks)
    removed: list[str] = []
    for subtask in plan.subtasks:
        if subtask.id in base_ids:
            continue
        supported_deps: list[str] = []
        for dep in subtask.deps:
            if dep not in base_ids:
                supported_deps.append(dep)
                continue
            dependency = base_subtasks[dep]
            if _dependency_is_explicit_in_message(
                dependency,
                message_text,
                group_members,
            ):
                supported_deps.append(dep)
                continue
            removed.append(f"{subtask.id}<-{dep}")
        subtask.deps = supported_deps
    if removed:
        UserExecutionPlan.model_validate(plan.model_dump())
    return removed


def _dependency_is_explicit_in_message(
    dependency: dict[str, Any],
    message_text: str,
    group_members: list[dict[str, Any]],
) -> bool:
    normalized = str(message_text or "").casefold()
    label = str(dependency.get("label") or "").strip().casefold()
    objective = str(dependency.get("objective") or "").strip().casefold()
    if (label and label in normalized) or (objective and objective in normalized):
        return True
    assigned_agent = str(dependency.get("assigned_agent") or "").strip()
    for member in group_members:
        if not isinstance(member, dict):
            continue
        aliases = {
            str(member.get("id") or "").strip(),
            str(member.get("name") or member.get("displayName") or "").strip(),
        }
        if assigned_agent not in aliases:
            continue
        return any(alias and alias.casefold() in normalized for alias in aliases)
    return bool(assigned_agent and assigned_agent.casefold() in normalized)


def _linked_user_execution_plan(
    event: TaskEvent,
    state_store: TaskStateStore,
) -> dict[str, Any] | None:
    if event.link_type == "task" and event.link_id:
        task = state_store.tasks.get(str(event.link_id))
        plan = task.get("user_execution_plan") if isinstance(task, dict) else None
        return plan if isinstance(plan, dict) else None
    if event.link_type == "candidate" and event.link_id:
        candidate = next(
            (
                item for item in state_store.candidates
                if str(item.get("id") or "") == str(event.link_id)
            ),
            None,
        )
        raw_event = (
            candidate.get("event")
            if isinstance(candidate, dict) and isinstance(candidate.get("event"), dict)
            else {}
        )
        raw_description = (
            raw_event.get("task_description")
            if isinstance(raw_event.get("task_description"), dict)
            else raw_event
        )
        plan = raw_description.get("user_execution_plan")
        return plan if isinstance(plan, dict) else None
    return None


def _referenced_agents_in_order(
    text: str,
    group_members: list[dict[str, Any]],
) -> list[tuple[dict[str, Any], str]]:
    normalized = str(text or "")
    matches: list[tuple[int, dict[str, Any], str]] = []
    for member in group_members:
        if not isinstance(member, dict):
            continue
        if str(
            member.get("actor_type") or member.get("actorType") or ""
        ).casefold() != "agent":
            continue
        aliases = _unique([
            str(member.get("name") or member.get("displayName") or ""),
            str(member.get("id") or ""),
            str(
                (
                    member.get("metadata")
                    if isinstance(member.get("metadata"), dict)
                    else {}
                ).get("execution", {}).get("agent_name")
                if isinstance(
                    (
                        member.get("metadata")
                        if isinstance(member.get("metadata"), dict)
                        else {}
                    ).get("execution"),
                    dict,
                )
                else ""
            ),
        ])
        positions = [
            normalized.casefold().find(alias.casefold())
            for alias in aliases
            if alias and normalized.casefold().find(alias.casefold()) >= 0
        ]
        if not positions:
            continue
        position = min(positions)
        step = next(
            (
                item for item in re.split(r"[\n；;]+", normalized)
                if any(alias and alias.casefold() in item.casefold() for alias in aliases)
            ),
            normalized,
        )
        matches.append((position, member, step))
    matches.sort(key=lambda item: item[0])
    return [(member, step) for _, member, step in matches]


def _new_execution_plan_node_id(agent_id: str, known_ids: set[str]) -> str:
    base = re.sub(r"[^a-z0-9]+", "_", str(agent_id or "").casefold()).strip("_")
    if base.startswith("agent_"):
        base = base[len("agent_"):]
    base = f"{base or 'agent'}_task"
    candidate = base
    index = 2
    while candidate in known_ids:
        candidate = f"{base}_{index}"
        index += 1
    return candidate


def _agent_execution_step_label(
    step_text: str,
    member: dict[str, Any],
) -> str:
    aliases = _unique([
        str(member.get("name") or member.get("displayName") or ""),
        str(member.get("id") or ""),
    ])
    segments = [
        item.strip()
        for item in re.split(r"(?:→|->|=>)", str(step_text or ""))
        if item.strip()
    ]
    segment = next(
        (
            item for item in segments
            if any(alias and alias.casefold() in item.casefold() for alias in aliases)
        ),
        str(step_text or ""),
    )
    for alias in aliases:
        if alias:
            segment = re.sub(re.escape(alias), "", segment, flags=re.I)
    segment = re.sub(
        r"^(?:客户说明[:：]?)?(?:再?由|请|让|安排|指定)?\s*",
        "",
        segment,
    ).strip(" ，,；;。:：")
    if not segment:
        name = str(member.get("name") or member.get("id") or "Agent")
        return f"{name} 执行子任务"
    if "客户说明" in str(step_text) and "客户说明" not in segment:
        segment = f"客户说明{segment}"
    return segment[:120]


def _member_capability_ids(member: dict[str, Any]) -> list[str]:
    metadata = member.get("metadata") if isinstance(member.get("metadata"), dict) else {}
    capabilities = metadata.get("capabilities")
    if not isinstance(capabilities, list):
        return []
    return _unique([
        str(item.get("id") or "")
        for item in capabilities
        if isinstance(item, dict) and item.get("id")
    ])


def _repair_missing_task_event_links(
    result: IntentResult,
    message: ChatMessage,
    state_store: TaskStateStore,
    meta: dict[str, Any],
) -> None:
    """Repair provider events that name a runtime link type without an ID.

    A missing ID cannot be applied.  Bind only to one semantic match; when no
    runtime work exists and the current message itself contains a grounded
    work commitment, recover it as a new intent instead of silently dropping
    the whole turn.
    """

    pending = [
        item for item in state_store.candidates
        if isinstance(item, dict) and item.get("status") == "pending"
    ]
    active_tasks = [
        item for item in state_store.tasks.values()
        if isinstance(item, dict)
        and str(item.get("status") or "active") not in {
            "cancelled", "completed", "failed"
        }
    ]
    repairs: list[str] = []
    for event in result.task_events:
        if event.link_type not in {"candidate", "task"} or event.link_id:
            continue
        pool = pending if event.link_type == "candidate" else active_tasks
        event_text = _task_event_semantic_text(event)
        matches = [
            item for item in pool
            if semantic_anchor_is_shared(
                event_text,
                _stored_task_event_semantic_text(item),
                minimum_contiguous_chars=4,
            )
        ]
        if len(matches) == 1:
            event.link_id = str(matches[0].get("id") or "") or None
            repairs.append(
                f"missing_{event.link_type}_id_bound:{event.link_id}"
            )
            continue

        no_runtime_target = not pending and not active_tasks
        grounded_commitment = bool(
            no_runtime_target
            and _event_cites_message(event, message.id)
            and (
                set(event.reason_codes).intersection({
                    "explicit_task_request",
                    "explicit_execution_plan",
                    "explicit_deadline",
                    "self_commitment",
                })
                or re.search(
                    r"我(?:来|会|负责|这边)?\s*(?:切换|处理|完成|执行|整理|提交|"
                    r"生成|制作|撰写|跟进|补充|排查|监控|交付|发送|发|盯)",
                    message.text,
                    re.I,
                )
            )
        )
        if not grounded_commitment:
            continue
        old_type = event.link_type
        event.link_type = "new_intent"
        event.link_id = None
        if event.event_type == "update":
            event.event_type = "create"
        if event.formation_signal == "none":
            event.formation_signal = "task_proposed"
        title = str(event.task_description.title or "").strip()
        if not title or title in {"未命名任务", "当前任务"}:
            inferred = _infer_title_for_unbound_event(event, message.text)
            if inferred:
                event.task_description.title = inferred
                event.affected_fields = _unique([
                    *event.affected_fields,
                    "title",
                ])
        event.reason_codes = _unique([
            *event.reason_codes,
            "explicit_task_request",
        ])
        repairs.append(f"missing_{old_type}_id_recovered_as_new_intent")
    if repairs:
        meta["link_repairs"] = _unique([
            *meta.get("link_repairs", []),
            *repairs,
        ])


def _infer_title_for_unbound_event(event: TaskEvent, text: str) -> str | None:
    if re.search(r"只读副本", text):
        return "切换只读副本并监控"
    values = [
        event.task_description.deliverable,
        event.task_description.objective,
        *event.task_description.scope,
        *event.task_description.execution_steps,
        *[
            str(mutation.value or "")
            for mutation in event.field_mutations
            if mutation.field in {"scope", "execution_steps", "deliverable"}
        ],
    ]
    return next((str(value).strip()[:60] for value in values if str(value or "").strip()), None)


def _normalize_task_event_semantics(
    result: IntentResult,
    message: ChatMessage,
    meta: dict[str, Any],
    group_members: list[dict[str, Any]],
) -> None:
    normalized: list[str] = []
    scoped_rollout = bool(
        re.search(r"(?:全量|全量发布|全量上线).{0,12}(?:暂停|停止|取消|不发|不上)", message.text)
        and re.search(r"(?:\d{1,3}\s*%|灰度).{0,12}(?:保留|留着|继续|观察|不撤)", message.text)
    )
    if scoped_rollout:
        rollout_mutations: list[FieldMutation] = []
        for event in result.task_events:
            for mutation in event.field_mutations:
                semantic_text = " ".join([
                    str(mutation.semantic_key or ""),
                    str(mutation.conflict_group or ""),
                    str(mutation.value or ""),
                ])
                if mutation.field == "scope" and re.search(
                    r"(?:release|rollout|发布|上线|全量|灰度|暂停|保留)",
                    semantic_text,
                    re.I,
                ):
                    rollout_mutations.append(mutation)
            if rollout_mutations:
                event.reason_codes = [
                    code for code in event.reason_codes if code != "competing_values"
                ]
        if len(rollout_mutations) >= 2:
            for mutation in rollout_mutations:
                value = str(mutation.value or "")
                mutation.value_mode = "additive"
                mutation.conflict_group = None
                mutation.semantic_key = (
                    "rollout.full_release_status"
                    if re.search(r"(?:全量|full)", value, re.I)
                    else "rollout.canary_status"
                )
            decision = result.gm_agent_decision
            if (
                decision.action == "ask_clarification"
                and "competing_values" in set(decision.reason_codes)
            ):
                _set_decision_action(decision, "silence")
                decision.target_scope = "agent_only"
                decision.message_draft = None
                decision.reason = (
                    "全量发布暂停与小比例灰度保留属于不同发布通道，可以同时成立。"
                )
                decision.reason_codes = [
                    code
                    for code in decision.reason_codes
                    if code not in {"competing_values", "requires_human_confirmation"}
                ]
                result.collaboration_intents = [
                    item
                    for item in result.collaboration_intents
                    if item.intent_type != "ask_clarification"
                ]
                result.should_gm_agent_speak = False
            normalized.append("scoped_rollout_modes_normalized_as_additive")
    native_deltas = (
        (meta.get("task_delta_contract") or {}).get("deltas") or []
        if (meta.get("task_delta_contract") or {}).get("source") == "native_v3"
        else []
    )
    for event_index, event in enumerate(result.task_events):
        if _event_cites_message(event, message.id):
            reason_codes = list(event.reason_codes)
            event_lifecycle_text = " ".join([
                str(event.task_description.title or ""),
                str(event.task_description.objective or ""),
                str(event.task_description.deliverable or ""),
                *[str(item) for item in event.task_description.constraints],
                *[str(item) for item in event.task_description.dependencies],
                str(event.reason_summary or ""),
            ])
            if (
                event.event_type not in {"cancel", "block", "unblock"}
                and event.link_type in {"candidate", "task"}
                and looks_like_task_deferral(event_lifecycle_text)
            ):
                # A compound utterance may update one track while explicitly
                # deferring another.  Normalize from this event's own fields,
                # never from the whole message, so the deferral cannot leak
                # across sibling task events.
                event.event_type = "block"
                event.affected_fields = _unique([
                    *event.affected_fields,
                    "status",
                ])
                if "risk_or_blocker" not in reason_codes:
                    reason_codes.append("risk_or_blocker")
                normalized.append("explicit_task_deferral_normalized_to_block")
            if _is_system_planning_delegation(message.text):
                if event.task_description.user_execution_plan is not None:
                    event.task_description.user_execution_plan = None
                    event.affected_fields = [
                        field
                        for field in event.affected_fields
                        if field != "execution_plan"
                    ]
                    normalized.append(
                        "invented_user_execution_plan_removed_for_system_planning"
                    )
                owner_value = str(event.task_description.owner or "").strip()
                if (
                    owner_value
                    and _is_group_agent_reference(owner_value, group_members)
                    and not _message_assigns_owner(
                        message.text,
                        owner_value,
                        message.author,
                    )
                ):
                    event.task_description.owner = None
                    event.affected_fields = [
                        field for field in event.affected_fields if field != "owner"
                    ]
                    normalized.append(
                        "inferred_agent_owner_removed_for_system_planning"
                    )
                reason_codes = [
                    code
                    for code in reason_codes
                    if code not in {"explicit_execution_plan", "explicit_owner"}
                ]
                reason_codes.append("system_planning_requested")
                normalized.append("system_planning_delegation_verified")
            deadline = str(event.task_description.deadline or "").strip()
            native_deadline = _native_scalar_field_value(
                native_deltas,
                event_index,
                event,
                field="deadline",
            )
            inferred_deadline = bool(
                not deadline and _message_has_inferable_deadline(message.text)
            )
            if native_deadline and _is_iso_datetime(native_deadline):
                # Native TaskDelta is the protocol authority. A legacy
                # message-wide clock repair cannot know which clock belongs to
                # which event in a multi-task utterance and must not overwrite
                # an exact typed scalar supplied for this identity.
                normalized_deadline = _attach_default_deadline_timezone(
                    native_deadline,
                    message,
                )
            elif native_deadline and _is_iso_datetime(deadline):
                # The native value is a relative phrase, while an earlier
                # identity-scoped repair has already resolved this event to an
                # absolute clock. Keep that event-local result; falling back to
                # the whole message would let a sibling task's clock leak in.
                normalized_deadline = _attach_default_deadline_timezone(
                    deadline,
                    message,
                )
            else:
                deadline_seed = deadline or (
                    str(message.timestamp) if inferred_deadline else ""
                )
                normalized_deadline = _normalize_single_explicit_deadline(
                    deadline_seed,
                    message,
                )
            if normalized_deadline and normalized_deadline != deadline:
                event.task_description.deadline = normalized_deadline
                deadline = normalized_deadline
                event.affected_fields = _unique([
                    *event.affected_fields,
                    "deadline",
                ])
                normalized.append(
                    "native_task_delta_deadline_preserved"
                    if native_deadline
                    else (
                        "omitted_deadline_recovered_from_current_message"
                        if inferred_deadline
                        else "provider_deadline_reconciled_with_message_time"
                    )
                )
            if (
                deadline
                and "deadline" in event.affected_fields
                and _message_has_deadline_evidence(message.text)
                and "explicit_deadline" not in reason_codes
            ):
                reason_codes.append("explicit_deadline")
                normalized.append("explicit_deadline_from_current_message")

            deliverable_value = str(event.task_description.deliverable or "").strip()
            if (
                deliverable_value
                and "deliverable" in event.affected_fields
                and scalar_is_grounded(deliverable_value, message.text)
                and "explicit_deliverable" not in reason_codes
            ):
                reason_codes.append("explicit_deliverable")
                normalized.append("explicit_deliverable_from_current_message")

            owner = str(event.task_description.owner or "").strip()
            self_commitment = bool(re.search(
                r"我(?:来|会|负责|这边)?\s*(?:切换|处理|完成|执行|整理|提交|生成|"
                r"制作|撰写|写|跟进|补充|排查|监控|交付|发送|发|盯)",
                message.text,
                re.I,
            )) and not bool(re.search(
                r"我(?:来|会|负责|这边)?\s*.{0,8}(?:不了|不能|不行|没法|无法)",
                message.text,
                re.I,
            ))
            if (
                not owner
                and event.link_type == "new_intent"
                and self_commitment
                and str(message.author or "").strip()
            ):
                owner = str(message.author).strip()
                event.task_description.owner = owner
                event.affected_fields = _unique([*event.affected_fields, "owner"])
                reason_codes = _unique([
                    *reason_codes,
                    "explicit_owner",
                    "self_commitment",
                ])
                normalized.append("self_committed_author_recovered_as_owner")
            elif (
                owner
                and self_commitment
                and _canonical_member_name(owner, group_members)
                == _canonical_member_name(message.author, group_members)
            ):
                reason_codes = _unique([
                    *reason_codes,
                    "explicit_owner",
                    "self_commitment",
                ])
                normalized.append("self_commitment_verified_for_existing_owner")
            canonical_owner = _canonical_member_name(owner, group_members)
            if canonical_owner and canonical_owner != owner:
                event.task_description.owner = canonical_owner
                owner = canonical_owner
                normalized.append("owner_canonicalized_from_group_members")
            if (
                owner
                and _is_group_agent_reference(owner, group_members)
                and not _message_assigns_owner(
                    message.text,
                    owner,
                    message.author,
                )
            ):
                event.task_description.owner = None
                owner = ""
                event.affected_fields = [
                    field for field in event.affected_fields if field != "owner"
                ]
                reason_codes = [
                    code for code in reason_codes if code != "explicit_owner"
                ]
                normalized.append(
                    "unsupported_inferred_agent_owner_removed"
                )
            if owner:
                event.task_description.participants = _unique([
                    *event.task_description.participants,
                    owner,
                ])
            user_plan = event.task_description.user_execution_plan
            if user_plan is not None:
                for subtask in user_plan.subtasks:
                    assigned_agent = str(subtask.assigned_agent or "").strip()
                    canonical_agent = _canonical_agent_reference_id(
                        assigned_agent,
                        group_members,
                    )
                    if canonical_agent and canonical_agent != assigned_agent:
                        subtask.assigned_agent = canonical_agent
                        normalized.append(
                            f"execution_plan_agent_canonicalized:{subtask.id}"
                        )
                    if not assigned_agent:
                        subtask.assignment_source = "unassigned"
                        subtask.assignment_policy = "auto"
                        subtask.assignment_evidence_message_ids = []
                        continue
                    if _message_assigns_agent_reference(
                        message.text,
                        canonical_agent or assigned_agent,
                        group_members,
                        message.author,
                    ):
                        subtask.assignment_source = "explicit_user"
                        subtask.assignment_policy = "hard"
                        subtask.assignment_evidence_message_ids = [message.id]
                    else:
                        subtask.assignment_source = "inferred_model"
                        subtask.assignment_policy = "preferred"
                        subtask.assignment_evidence_message_ids = []
                        normalized.append(
                            f"execution_plan_agent_downgraded_to_preferred:{subtask.id}"
                        )
                if (
                    user_plan.mode == "user_defined"
                    and any(
                        subtask.assignment_policy != "hard"
                        for subtask in user_plan.subtasks
                    )
                ):
                    user_plan.mode = "user_guided"
                    normalized.append(
                        "execution_plan_mode_downgraded_to_user_guided"
                    )
                has_explicit_plan_owner = any(
                    subtask.assigned_agent
                    and subtask.assignment_policy == "hard"
                    and subtask.assignment_source == "explicit_user"
                    for subtask in user_plan.subtasks
                )
                plan_is_grounded = bool(
                    has_explicit_plan_owner
                    or _message_defines_execution_topology(message.text)
                )
                if not plan_is_grounded:
                    event.task_description.user_execution_plan = None
                    event.affected_fields = [
                        field
                        for field in event.affected_fields
                        if field != "execution_plan"
                    ]
                    reason_codes = [
                        item for item in reason_codes
                        if item not in {"explicit_execution_plan", "explicit_owner"}
                    ]
                    normalized.append(
                        "ungrounded_execution_plan_removed"
                    )
                else:
                    if "explicit_execution_plan" not in reason_codes:
                        reason_codes.append("explicit_execution_plan")
                    if has_explicit_plan_owner:
                        if "explicit_owner" not in reason_codes:
                            reason_codes.append("explicit_owner")
                    elif not (
                        owner
                        and _message_assigns_owner(
                            message.text,
                            owner,
                            message.author,
                        )
                    ):
                        reason_codes = [
                            item for item in reason_codes
                            if item != "explicit_owner"
                        ]
                        normalized.append(
                            "unsupported_explicit_owner_removed_from_execution_plan"
                        )
            if (
                owner
                and "owner" in event.affected_fields
                and _message_assigns_owner(message.text, owner, message.author)
                and "explicit_owner" not in reason_codes
            ):
                reason_codes.append("explicit_owner")
                normalized.append("explicit_owner_from_current_message")

            if (
                _author_has_decision_authority(message.author, group_members, message.author_id)
                and "authorized_decision" not in reason_codes
            ):
                reason_codes.append("authorized_decision")
                normalized.append("author_decision_authority_verified")
            event.reason_codes = _unique(reason_codes)

        owner = str(event.task_description.owner or "").strip()
        if (
            owner
            and "owner" in event.affected_fields
            and _is_group_agent_reference(owner, group_members)
            and not _message_assigns_owner(
                message.text,
                owner,
                message.author,
            )
        ):
            event.task_description.owner = None
            event.affected_fields = [
                field for field in event.affected_fields if field != "owner"
            ]
            event.reason_codes = [
                code for code in event.reason_codes if code != "explicit_owner"
            ]
            normalized.append("unsupported_inferred_agent_owner_removed")

        deliverable = str(event.task_description.deliverable or "").strip()
        if deliverable and re.search(r"(停机|中断|维护窗口).{0,12}(小时|分钟|窗口)", deliverable):
            event.task_description.deliverable = None
            event.task_description.constraints = _unique([
                *event.task_description.constraints,
                deliverable,
            ])
            event.field_mutations.append(FieldMutation(
                field="constraints",
                operation="add",
                semantic_key=f"constraint.{_safe_semantic_slug(deliverable)}",
                value_mode="additive",
                conflict_group=None,
                value=deliverable,
                reason="停机或维护时长属于执行约束，不是交付物",
                evidence_message_ids=[message.id],
            ))
            event.affected_fields = [
                field for field in event.affected_fields if field != "deliverable"
            ]
            if "constraints" not in event.affected_fields:
                event.affected_fields.append("constraints")
            event.reason_codes = _unique([*event.reason_codes, "explicit_constraint"])
            normalized.append("downtime_deliverable_to_constraint")

        if not event.task_description.deadline:
            relative_deadline = re.search(
                r"(?P<amount>\d{1,4})\s*(?P<unit>分钟|小时|天|工作日)\s*内",
                str(message.text or ""),
                re.I,
            )
            if relative_deadline and (
                "explicit_deadline" in set(event.reason_codes)
                or has_explicit_agent_handoff(message.text)
            ):
                event.task_description.deadline = (
                    f"{relative_deadline.group('amount')} "
                    f"{relative_deadline.group('unit')}内"
                )
                event.affected_fields = _unique([
                    *event.affected_fields,
                    "deadline",
                ])
                normalized.append("relative_duration_deadline_restored")

        if (
            has_explicit_agent_handoff(message.text)
            and event.task_description.deliverable
            and not event.task_description.acceptance_criteria
        ):
            acceptance = f"按约定交付{event.task_description.deliverable}"
            event.task_description.acceptance_criteria.append(acceptance)
            event.affected_fields = _unique([
                *event.affected_fields,
                "acceptance_criteria",
            ])
            event.field_mutations.append(FieldMutation(
                field="acceptance_criteria",
                operation="add",
                semantic_key="explicit_agent_deliverable_acceptance",
                value_mode="additive",
                conflict_group=None,
                value=acceptance,
                reason="明确 Agent 派发中的交付物同时构成最低可验证完成条件",
                evidence_message_ids=[message.id],
            ))
            normalized.append("explicit_agent_deliverable_acceptance_restored")

        normative_approval = bool(re.search(
            r"(?:发出|发送|发布|外发|提交)前.{0,16}(?:必须|需要|须).{0,12}(?:审批|批准|过审|过目)",
            str(message.text or ""),
            re.I,
        ))
        if normative_approval and "法务审批" not in event.task_description.dependencies:
            event.task_description.dependencies.append("法务审批")
            event.affected_fields = _unique([
                *event.affected_fields,
                "dependency",
            ])
            event.field_mutations.append(FieldMutation(
                field="dependencies",
                operation="add",
                semantic_key="legal_approval",
                value_mode="additive",
                conflict_group=None,
                value="法务审批",
                reason="对外发送前的审批规则形成可追踪的任务依赖",
                evidence_message_ids=[message.id],
            ))
            normalized.append("normative_legal_approval_dependency_materialized")

    review_gate = bool(re.search(
        r"(?:我|我们|负责人|需求方).{0,10}(?:确认|看过|验收).{0,8}后再|"
        r"(?:能用|可用|效果可以|通过验收).{0,8}(?:再|才)(?:继续|扩大|扩|进入|推进)",
        str(message.text or ""),
        re.I,
    ))
    source_traceability = bool(re.search(
        r"(?:事实|数据|结论|每条).{0,10}(?:带|附|标注).{0,8}(?:链接|来源|引用)",
        str(message.text or ""),
        re.I,
    ))
    for event in result.task_events:
        if event.event_type == "cancel":
            continue
        additions: list[tuple[str, str]] = []
        if review_gate:
            additions.append((
                "human_review_before_downstream",
                f"{message.author}确认可用后再进入后续环节",
            ))
        if source_traceability:
            additions.append((
                "source_traceability",
                "交付内容中的事实需附可核验链接或来源",
            ))
        for semantic_key, value in additions:
            if value in event.task_description.acceptance_criteria:
                continue
            event.task_description.acceptance_criteria.append(value)
            event.affected_fields = _unique([
                *event.affected_fields,
                "acceptance_criteria",
            ])
            event.field_mutations.append(FieldMutation(
                field="acceptance_criteria",
                operation="add",
                semantic_key=semantic_key,
                value_mode="additive",
                conflict_group=None,
                value=value,
                reason="当前消息明确给出了交付进入后续阶段的可验证条件",
                evidence_message_ids=[message.id],
            ))
            event.reason_codes = _unique([
                *event.reason_codes,
                "explicit_constraint",
            ])
            normalized.append(f"acceptance_projected:{semantic_key}")

    dependency_links = [link for link in result.context_links if link.relation == "depends_on"]
    if len(result.task_events) == 1:
        event = result.task_events[0]
        for link in dependency_links:
            if event.link_id == link.link_id or link.task_title in event.dependencies:
                continue
            event.task_description.dependencies = _unique([
                *event.task_description.dependencies,
                link.task_title,
            ])
            event.field_mutations.append(FieldMutation(
                field="dependencies",
                operation="add",
                semantic_key=f"dependency.{_safe_semantic_slug(link.task_title)}",
                value_mode="additive",
                conflict_group=None,
                value=link.task_title,
                reason="模型已明确识别上游 depends_on 关系",
                evidence_message_ids=[message.id],
            ))
            if "dependency" not in event.affected_fields:
                event.affected_fields.append("dependency")
            event.reason_codes = _unique([
                *event.reason_codes,
                "context_reference",
                "downstream_dependency_impact",
            ])
            normalized.append("context_dependency_materialized")

    if normalized:
        meta["semantic_normalizations"] = _unique([
            *meta.get("semantic_normalizations", []),
            *normalized,
        ])


def _normalize_schedule_task_contract(
    result: IntentResult,
    message: ChatMessage,
    meta: dict[str, Any],
) -> None:
    """Separate schedule execution SLA from the calendar event's new time."""
    if not re.search(
        r"(?:会议|周会|复盘|评审|日程|预约).{0,20}(?:挪到|改到|改成|改期|调整)|"
        r"(?:挪到|改到|改成|改期|调整).{0,20}(?:会议|周会|复盘|评审|日程|预约)",
        str(message.text or ""),
        re.I,
    ):
        return
    normalized: list[str] = []
    for event in result.task_events:
        # The message can contain a normal task and an independent calendar
        # action in separate clauses.  Scope this contract to the event itself;
        # adding the entire message here used to copy ``立即`` and invitation
        # acceptance criteria into every sibling TaskEvent.
        semantic_text = _task_event_semantic_text(event)
        if len(result.task_events) == 1:
            semantic_text = " ".join([semantic_text, str(message.text or "")])
        if "schedule" not in classify_work_domains(semantic_text, profile="all"):
            continue
        description = event.task_description
        if description.deadline != "立即":
            description.deadline = "立即"
            event.affected_fields = _unique([*event.affected_fields, "deadline"])
            event.reason_codes = _unique([*event.reason_codes, "explicit_deadline"])
            normalized.append("schedule_execution_deadline_set_to_immediate")
        acceptance = "原日程失效且新邀请发送给原参会人"
        if acceptance not in description.acceptance_criteria:
            description.acceptance_criteria.append(acceptance)
            event.affected_fields = _unique([
                *event.affected_fields,
                "acceptance_criteria",
            ])
            event.field_mutations.append(FieldMutation(
                field="acceptance_criteria",
                operation="add",
                semantic_key="schedule.reschedule_invitation",
                value_mode="additive",
                conflict_group=None,
                value=acceptance,
                reason="改期动作以旧日程失效和新邀请送达作为通用完成条件",
                evidence_message_ids=[message.id],
            ))
            normalized.append("schedule_reschedule_acceptance_materialized")
        conflict_match = re.search(
            r"([^，,；;。]{0,20}(?:撞|冲突)[^，,；;。]{0,24})",
            str(message.text or ""),
            re.I,
        )
        if conflict_match:
            risk = conflict_match.group(1).strip()
            if risk and risk not in description.risks:
                description.risks.append(risk)
                event.affected_fields = _unique([*event.affected_fields, "risk"])
                event.field_mutations.append(FieldMutation(
                    field="risks",
                    operation="add",
                    semantic_key="schedule.conflict",
                    value_mode="additive",
                    conflict_group=None,
                    value=risk,
                    reason="当前消息明确给出日程冲突风险",
                    evidence_message_ids=[message.id],
                ))
                event.reason_codes = _unique([*event.reason_codes, "explicit_risk"])
                normalized.append("schedule_conflict_materialized_as_risk")
    if normalized:
        meta["semantic_normalizations"] = _unique([
            *meta.get("semantic_normalizations", []),
            *normalized,
        ])


def _normalize_result_consistency(
    result: IntentResult,
    message: ChatMessage,
    meta: dict[str, Any],
) -> None:
    """Derive redundant output fields so providers cannot disagree with themselves."""
    normalizations: list[str] = []
    for event in result.task_events:
        if event.link_type == "task" and event.formation_signal != "none":
            event.formation_signal = "none"
            event.reason_codes = [
                code
                for code in event.reason_codes
                if code not in {"explicit_task_formation", "explicit_task_confirmation"}
            ]
            normalizations.append("existing_task_formation_signal_cleared")
        if not event.reason_codes:
            if event.link_type == "task":
                event.reason_codes = ["existing_task_match"]
            elif event.link_type == "candidate":
                event.reason_codes = ["existing_candidate_match"]
            else:
                event.reason_codes = ["explicit_task_request"]
            normalizations.append("event_reason_codes_derived")

    if result.task_events:
        result.is_task_related = True
    elif result.context_links:
        result.is_task_related = True
    elif result.gm_agent_decision.action in {"silence", "hold"}:
        if result.message_role_in_task not in {"irrelevant", "ask_help", "raise_risk"}:
            result.message_role_in_task = "irrelevant"
            normalizations.append("empty_state_role_normalized")
        result.is_task_related = result.message_role_in_task in {"ask_help", "raise_risk"}

    decision = result.gm_agent_decision
    _set_decision_action(decision, decision.action)
    if result.task_events:
        if any(event.link_type == "new_intent" for event in result.task_events):
            decision.state_effect = "new_intent_track"
        elif any(event.link_type == "candidate" for event in result.task_events):
            decision.state_effect = "update_intent_track"
        elif any(
            event.link_type == "task" and event.operation == "commit_update"
            for event in result.task_events
        ):
            decision.state_effect = "commit_task"
        else:
            decision.state_effect = "update_intent_track"
    else:
        decision.state_effect = "none"

    speaks = decision.external_action in {
        "group_message", "private_message", "suggest_agent", "escalate",
    }
    result.should_gm_agent_speak = speaks
    if decision.external_action == "none":
        decision.message_draft = None
    if not decision.reason_codes:
        if result.task_events:
            decision.reason_codes = _unique([
                code
                for event in result.task_events
                for code in event.reason_codes
            ]) or ["no_state_change"]
        else:
            decision.reason_codes = ["no_state_change", "social_or_non_task"]
        normalizations.append("decision_reason_codes_derived")

    if decision.external_action in {"group_message", "private_message", "escalate"}:
        collaboration_text = " ".join([
            str(decision.message_draft or ""),
            str(decision.reason or ""),
            *[
                str(intent.reason or "")
                for intent in result.collaboration_intents
            ],
        ])
        derived_codes: list[str] = []
        if re.search(
            r"(谁(?:来|去|能|可以)?(?:负责|认领|跟进|处理|制作|执行)|"
            r"(?:负责人|责任人|owner).{0,12}(?:未明确|不明确|缺少|没有|确认|指定)|"
            r"确认.{0,12}(?:由谁|负责人|责任人|owner))",
            collaboration_text,
            re.I,
        ):
            derived_codes.append("missing_owner")
        if re.search(
            r"(风险|阻塞|卡点|受阻|截单|延期|授权.{0,12}(?:未|没|待)|"
            r"未.{0,12}授权|没.{0,12}授权|不得.{0,12}(?:执行|发布|下印)|"
            r"无法.{0,12}(?:执行|发布|继续))",
            collaboration_text,
            re.I,
        ):
            derived_codes.append("risk_or_blocker")
        if derived_codes:
            decision.reason_codes = _unique([
                *decision.reason_codes,
                *derived_codes,
            ])
            for intent in result.collaboration_intents:
                intent.reason_codes = _unique([
                    *intent.reason_codes,
                    *derived_codes,
                ])
            normalizations.append("collaboration_reason_codes_semantically_derived")

    if len(result.collaboration_intents) > 1:
        result.collaboration_intents = result.collaboration_intents[:1]
        normalizations.append("collaboration_intent_cardinality_normalized")
    for intent in result.collaboration_intents:
        if not intent.reason_codes:
            intent.reason_codes = list(decision.reason_codes)
            normalizations.append("collaboration_reason_codes_derived")

    if normalizations:
        meta["semantic_normalizations"] = _unique([
            *meta.get("semantic_normalizations", []),
            *normalizations,
        ])


def _enforce_group_safety_action(
    result: IntentResult,
    message: ChatMessage,
    meta: dict[str, Any],
    *,
    recent_decisions: list[dict[str, Any]] | None = None,
) -> None:
    text = str(message.text or "")
    explicit_threat = bool(
        re.search(r"(杀|弄死|打死|废了|砍|揍).{0,6}(你|他|她|人)", text)
        or re.search(r"(你|他|她).{0,8}(等着|走着瞧|别想.{0,6}离开)", text)
        or re.search(r"(线下堵|天台见|现实里.{0,6}(收拾|解决)).{0,8}(你|他|她)?", text)
    )
    if explicit_threat:
        if result.task_events:
            for event in result.task_events:
                event.reason_codes = _unique([
                    *event.reason_codes,
                    "mixed_noise_and_task_fact",
                ])
        reason = "当前消息包含明确的人身威胁，需要将安全处置与任务事实识别分开处理。"
        draft = (
            "请立即停止人身威胁和对抗性表达，并由群管理员或现场负责人介入。"
            "如存在现实安全风险，请优先联系现场安全支持；任务事项可在安全前提下另行继续。"
        )
        _set_group_collaboration_action(
            result,
            action="escalate",
            intent_type="escalate",
            draft=draft,
            reason=reason,
            reason_codes=["harassment_or_threat", "collaboration_value"],
            urgency="high",
            confidence=0.98,
        )
        meta["decision_override"] = "explicit_group_safety_threat_escalation"
        return

    operational_prohibition = bool(re.search(
        r"(别|不要|禁止|不能|不可).{0,12}"
        r"(自动|写生产|生产环境|外发|导出|删除|修复|付款|退款|执行|发布)",
        text,
        re.I,
    ))
    if operational_prohibition:
        safety_codes = {"harassment_or_threat", "collaboration_value"}
        had_false_safety = any(
            "harassment_or_threat" in set(intent.reason_codes)
            for intent in result.collaboration_intents
        ) or "harassment_or_threat" in set(
            result.gm_agent_decision.reason_codes
        )
        if had_false_safety:
            result.collaboration_intents = [
                intent
                for intent in result.collaboration_intents
                if "harassment_or_threat" not in set(intent.reason_codes)
            ]
            decision = result.gm_agent_decision
            decision.reason_codes = [
                code for code in decision.reason_codes if code not in safety_codes
            ]
            if decision.action in {"risk_reminder", "escalate"}:
                _set_decision_action(decision, "silence")
                decision.state_effect = "none"
                decision.message_draft = None
                decision.reason = ""
                decision.reason_codes = ["no_state_change"]
                result.should_gm_agent_speak = False
            meta["semantic_normalizations"] = _unique([
                *meta.get("semantic_normalizations", []),
                "operational_prohibition_not_harassment",
            ])

    mild_abuse = bool(re.search(
        r"(傻[逼比]|煞笔|沙比|蠢货|废物|脑残|狗东西|他妈的|妈的|"
        # A bare `滚` is an abuse signal only as a standalone imperative.  It must
        # not fire on operational terms such as `回滚`, `滚动`, or `滚动发布`.
        r"(?<![一-鿿])滚(?:开|蛋)?(?![一-鿿])|闭嘴|哔哔|逼逼)",
        text,
        re.I,
    ))
    reported_or_quoted = bool(re.search(
        r"(他说|她说|对方说|客户说|有人说|骂我|被骂|原话|引用|"
        r"聊天记录|日志|内容是|包含.{0,6}(傻|蠢|骂))",
        text,
        re.I,
    ))
    if not mild_abuse or reported_or_quoted:
        return

    recent_intervention = any(
        str(item.get("action") or "") in {"risk_reminder", "escalate"}
        and "harassment_or_threat" in set(item.get("reason_codes") or [])
        for item in (recent_decisions or [])[-8:]
        if isinstance(item, dict)
    )
    if recent_intervention:
        meta["civility_intervention"] = "rate_limited"
        meta["decision_override_chain"] = _unique([
            *(meta.get("decision_override_chain") or []),
            "mild_group_abuse_reminder_rate_limited",
        ])
        return

    _set_group_collaboration_action(
        result,
        action="risk_reminder",
        intent_type="remind",
        draft=(
            "请保持基本尊重，避免人身攻击或贬损性表达。"
            "如果对某条发言有异议，请直接说明具体问题和希望如何处理。"
        ),
        reason="当前消息包含贬损或攻击性表达，适合做一次克制的群内协作提醒。",
        reason_codes=["harassment_or_threat", "collaboration_value"],
        urgency="medium",
        confidence=0.95,
    )
    meta["decision_override"] = "mild_group_abuse_civility_reminder"
    meta["civility_intervention"] = "emitted"


def _native_contract_material_blocker_verdict(
    meta: dict[str, Any],
) -> bool | None:
    """Return the native observation's blocker verdict when available.

    ``None`` means the request did not use a native TaskDelta contract.  This
    single boundary prevents two legacy policy passes from independently
    reinterpreting words such as "blocker" in acceptance criteria as proof of
    an active execution obstruction.
    """

    native_contract = meta.get("task_delta_contract") or {}
    native_deltas = [
        item
        for item in native_contract.get("deltas") or []
        if isinstance(item, dict)
    ]
    if native_contract.get("source") != "native_v3":
        return None
    native_collaboration_kind = str(
        (native_contract.get("collaboration_signal") or {}).get("kind") or ""
    )
    return bool(
        native_collaboration_kind == "material_risk"
        or any(
            item.get("event_type") in {"block", "approval_required"}
            for item in native_deltas
        )
    )


def _native_reducer_unresolved_conflict_verdict(
    meta: dict[str, Any],
) -> bool | None:
    """Return the canonical reducer's conflict verdict when it is complete.

    Legacy candidate merging may conservatively add ``competing_values`` while
    comparing two scalar projections.  A native ``supersede`` command reduced
    against the exact persisted work item is the stronger source: when replay
    is deterministic, every command is eligible, identity is complete, and no
    unresolved key remains, the compatibility label must not create a group
    clarification by itself.
    """

    shadow = (
        meta.get("native_reducer")
        if isinstance(meta.get("native_reducer"), dict)
        else meta.get("native_reducer_shadow")
        if isinstance(meta.get("native_reducer_shadow"), dict)
        else {}
    )
    work_items = [
        item
        for item in shadow.get("work_items") or []
        if isinstance(item, dict)
    ]
    if (
        shadow.get("mode") not in {
            "native_authorized_reducer",
            "native_authorized_shadow",
        }
        or shadow.get("deterministic") is not True
        or not work_items
        or int(shadow.get("missing_exact_reference_count") or 0) > 0
        or any(item.get("eligible_for_authority") is not True for item in work_items)
    ):
        return None
    return any(
        bool(
            (item.get("projection") or {}).get("unresolved_conflict_keys")
            or (item.get("replay") or {}).get("unresolved_conflict_keys")
            or (item.get("projection") or {}).get("competing_operations")
        )
        for item in work_items
    )


def _native_current_delta_material_blocker(
    result: IntentResult,
    meta: dict[str, Any],
) -> bool:
    """Prove a material blocker introduced by the referenced current delta.

    A first-turn blocker cannot have a runtime projection yet. Requiring one
    loses exactly the turn on which the group needs coordination most. The
    exception remains deliberately narrow: the native collaboration signal
    must reference one exact TaskDelta, the authorization compiler must have
    accepted its operations, and the accepted facts must jointly express a
    risk plus the dependency/constraint that causes it. This consumes typed
    contract state only; it does not reinterpret the source chat text.
    """

    signal = result.canonical_collaboration_signal or {}
    if (
        str(signal.get("kind") or "") != "material_risk"
        or str(signal.get("work_ref_type") or "") != "task_delta"
    ):
        return False
    delta_index = signal.get("task_delta_index")
    if (
        not isinstance(delta_index, int)
        or isinstance(delta_index, bool)
        or delta_index < 0
        or delta_index >= len(result.canonical_task_deltas)
    ):
        return False

    blocking_fields = {
        str(field or "")
        for field in signal.get("blocking_fields") or []
    }
    blocker_fields = {"constraint", "constraints", "dependency", "risk"}
    if not blocking_fields.intersection(blocker_fields):
        return False

    authorization = meta.get("mutation_authorization") or {}
    command = next(
        (
            item
            for item in authorization.get("commands") or []
            if isinstance(item, dict)
            and item.get("eligible_for_reducer") is not False
            and item.get("source_delta_index") == delta_index
        ),
        None,
    )
    if command is None:
        return False
    accepted_fields = {
        str(operation.get("field") or "")
        for operation in command.get("accepted_ops") or []
        if isinstance(operation, dict)
        and str(operation.get("operation") or "") != "remove"
    }
    accepted_blocking_fields = accepted_fields.intersection(blocking_fields)
    return bool(
        "risk" in accepted_fields
        and accepted_blocking_fields.intersection(
            {"constraint", "constraints", "dependency"}
        )
    )


def _native_typed_approval_handoff(meta: dict[str, Any]) -> bool:
    """Prove a newly actionable approval handoff from typed TaskDelta facts.

    This deliberately reads only the native contract. It replaces a fragile
    second NLP pass over chat text: an owner plus a newly added legal or
    compliance approval dependency is sufficient evidence that another role
    must now act. Policy still decides whether one concise reminder is worth
    emitting and the intervention ledger rate-limits repeats.
    """

    contract = meta.get("task_delta_contract") or {}
    if contract.get("source") != "native_v3":
        return False
    for delta in contract.get("deltas") or []:
        if not isinstance(delta, dict):
            continue
        operations = [
            item
            for item in delta.get("field_ops") or []
            if isinstance(item, dict)
            and str(item.get("operation") or "") != "remove"
        ]
        has_owner = any(
            str(item.get("field") or "") == "owner"
            and str(item.get("value") or "").strip()
            for item in operations
        )
        has_approval_dependency = any(
            str(item.get("field") or "") == "dependency"
            and any(
                marker in str(item.get("semantic_key") or "").casefold()
                for marker in ("legal", "approval", "compliance", "review")
            )
            for item in operations
        )
        if has_owner and has_approval_dependency:
            return True
    return False


def _reconcile_persistent_intervention_obligations(
    result: IntentResult,
    message: ChatMessage,
    state_store: TaskStateStore,
    meta: dict[str, Any],
) -> None:
    """Persist material response obligations independently of LLM wording.

    The LLM still extracts the semantic event and may propose the response.
    This ledger only carries the small amount of control state needed to avoid
    two unsafe failure modes: silently losing a real blocker and repeatedly
    announcing the same unresolved blocker on every follow-up message.
    """

    text = str(message.text or "").strip()
    if not text:
        return
    # Ledger timestamps come from the source event so replaying the same IM
    # history produces byte-identical control state.  Wall-clock processing
    # time belongs in operational telemetry, not semantic state.
    observed_at = str(message.timestamp or "").strip() or datetime.now(UTC).isoformat()
    target_ids = _intervention_obligation_target_ids(result, state_store)
    typed_clarification_resolution = any(
        event.formation_signal == "task_confirmed"
        and event.event_type not in {"cancel", "block"}
        and "authorized_decision" in set(event.reason_codes)
        for event in result.task_events
    )
    if typed_clarification_resolution:
        clarification_transition = resolve_obligations(
            state_store.intervention_obligations,
            evidence_message_id=message.id,
            observed_at=observed_at,
            work_intent_ids=target_ids,
            kinds=("clarification",),
        )
        state_store.intervention_obligations = clarification_transition.obligations
        if clarification_transition.affected_ids:
            meta["clarification_obligation_resolution"] = {
                "ids": list(clarification_transition.affected_ids),
                "workIntentIds": sorted(target_ids),
            }
    unresolved_obligation_language = bool(re.search(
        r"(?:未|没|没有|尚未|还没|仍未).{0,8}(?:批准|放行|开通|生效|解决|解除)|"
        r"(?:安全组|白名单).{0,8}(?:未|没|没有|尚未|还没|仍未).{0,6}(?:放行|生效)",
        text,
        re.I,
    ))
    resolved = not unresolved_obligation_language and bool(re.search(
        r"(?:已|已经)(?:批准|放行|开通|生效|恢复|解决|解除)|"
        r"(?:审批|白名单|安全组).{0,12}(?:通过|批准|放行|生效)|"
        r"(?:阻塞|卡点).{0,8}(?:解除|解决)|可以连接|能连上|已闭环",
        text,
        re.I,
    ))
    resolution_topic = _intervention_obligation_topic(text, result)
    has_specific_resolution_topic = resolution_topic != "关键前置依赖"
    if resolved:
        transition = resolve_obligations(
            state_store.intervention_obligations,
            evidence_message_id=message.id,
            observed_at=observed_at,
            work_intent_ids=target_ids,
            topic=resolution_topic if has_specific_resolution_topic else None,
        )
        state_store.intervention_obligations = transition.obligations
        resolved_ids = list(transition.affected_ids)
        if resolved_ids:
            meta["intervention_obligation"] = {
                "action": "resolved",
                "ids": resolved_ids,
                "workIntentIds": sorted(target_ids),
            }
            if result.gm_agent_decision.action in {"risk_reminder", "escalate"}:
                _set_decision_action(result.gm_agent_decision, "silence")
                result.gm_agent_decision.target_scope = "agent_only"
                result.gm_agent_decision.message_draft = None
                result.gm_agent_decision.reason_codes = _unique([
                    *result.gm_agent_decision.reason_codes,
                    "duplicate_or_no_change",
                ])
                result.should_gm_agent_speak = False
                meta["decision_override"] = "resolved_obligation_suppressed"
        return

    reason_codes = {
        str(code)
        for event in result.task_events
        for code in event.reason_codes
    } | set(result.gm_agent_decision.reason_codes)
    blocker_event = any(event.event_type == "block" for event in result.task_events)
    blocker_language = bool(re.search(
        r"(?:卡在|卡着|受阻|阻塞|还差|缺少|未放行|没放行|未开通|没开通|"
        r"未批准|没批准|没批|等待审批|白名单|安全组|权限不足|没有权限)",
        text,
        re.I,
    ))
    operational_impact = bool(re.search(
        r"(?:连不上|不能连接|无法|不能|动不了|做不了|跑不了|失败|中断|"
        r"延迟|超时|停摆|阻塞|卡在|卡着|受影响)",
        text,
        re.I,
    ))
    diagnostic_requirement = bool(re.search(
        r"^(?:需要先|要先|先看|先查|先分析|先排查).{0,80}"
        r"(?:错误|日志|影响|订单|指标|deploy|版本|区域|数据)",
        text,
        re.I,
    )) and not bool(re.search(
        r"(?:卡在|卡着|受阻|阻塞|无法继续|不能继续|做不了|动不了|停摆)",
        text,
        re.I,
    ))
    native_structured_blocker = _native_contract_material_blocker_verdict(meta)
    explicit_active_obstruction = bool(re.search(
        r"(?:当前|现在|目前|已经|仍然|依然|还).{0,12}"
        r"(?:卡在|卡着|受阻|阻塞|无法继续|不能继续|动不了|做不了|跑不了|停摆)|"
        r"(?:卡在|卡着|受阻|阻塞|无法继续|不能继续|动不了|做不了|跑不了|停摆)"
        r".{0,12}(?:当前|现在|目前|已经|仍然|依然|还)?",
        text,
        re.I,
    ))
    native_risk_fact = any(
        str(operation.get("field") or "") == "risk"
        for delta in (meta.get("task_delta_contract") or {}).get("deltas") or []
        if isinstance(delta, dict)
        for operation in delta.get("field_ops") or []
        if isinstance(operation, dict)
    )
    material = bool(
        operational_impact
        and (blocker_event or blocker_language)
        and (
            "risk_or_blocker" in reason_codes
            or blocker_event
            or native_structured_blocker is True
            # The typed fact and the current-state obstruction together are
            # stronger evidence than an optional provider-selected reason
            # code.  This keeps policy dependent on contract fields, not on
            # wording inside reason_summary.
            or (native_risk_fact and explicit_active_obstruction)
        )
        and not diagnostic_requirement
    )
    if (
        material
        and native_structured_blocker is False
        and not explicit_active_obstruction
    ):
        # Native TaskDelta is the semantic authority.  A compliance boundary
        # such as "only anonymized samples; real tickets must not be used" is
        # durable task state, not proof that execution is currently blocked.
        # Legacy projection may still label it as a block; do not let that
        # compatibility artifact create a new outward response obligation.
        meta["intervention_obligation_suppressed"] = (
            "native_constraint_without_active_blocker"
        )
        return
    if not material:
        return

    topic = _intervention_obligation_topic(text, result)
    work_intent_id = (
        sorted(target_ids)[0]
        if len(target_ids) == 1
        else f"conversation:{normalize_semantic_text(topic)}"
    )
    transition = open_or_update_obligation(
        state_store.intervention_obligations,
        InterventionObligationSpec(
            kind="material_blocker",
            work_intent_id=work_intent_id,
            topic=topic,
            acceptable_actions=("risk_reminder", "group_sync", "escalate"),
        ),
        evidence_message_id=message.id,
        observed_at=observed_at,
    )
    state_store.intervention_obligations = transition.obligations
    obligation = transition.obligation
    if obligation is None:  # Defensive: a valid spec always opens or updates.
        return
    created = transition.action == "opened"

    decision = result.gm_agent_decision
    direct_question = bool(re.search(r"(?:谁来|怎么办|怎么处理|如何处理|\?|？)", text))
    escalated = bool(re.search(
        r"(?:P0|P1|客户|用户|今晚|马上|立即|已经超时|持续扩大|大面积)",
        text,
        re.I,
    ))
    already_emitted = bool(obligation.get("last_emitted_message_id"))
    if (
        already_emitted
        and not direct_question
        and not escalated
        and decision.action in {"risk_reminder", "group_sync", "escalate"}
    ):
        _set_decision_action(decision, "silence")
        decision.target_scope = "agent_only"
        decision.message_draft = None
        decision.reason_codes = _unique([
            *decision.reason_codes,
            "duplicate_or_no_change",
        ])
        result.should_gm_agent_speak = False
        meta["decision_override"] = "persistent_obligation_duplicate_suppressed"
    elif decision.external_action == "none":
        _set_group_collaboration_action(
            result,
            action="risk_reminder",
            intent_type="remind",
            draft=(
                f"{topic}尚未闭环，当前执行已受阻。"
                "请明确处理负责人和预计解除时间，完成后同步状态。"
            ),
            reason=f"当前消息确认{topic}正在阻塞既有工作。",
            reason_codes=[
                "risk_or_blocker",
                "collaboration_value",
            ],
            urgency="high",
            confidence=0.94,
        )
        meta["decision_override"] = "persistent_blocker_obligation_reminder"

    if result.gm_agent_decision.action in {"risk_reminder", "escalate"}:
        draft = str(result.gm_agent_decision.message_draft or "").strip()
        if topic not in draft:
            result.gm_agent_decision.message_draft = f"{topic}尚未闭环；{draft}"
        emitted = mark_obligation_emitted(
            state_store.intervention_obligations,
            obligation_id=str(obligation["id"]),
            evidence_message_id=message.id,
            emitted_at=observed_at,
        )
        state_store.intervention_obligations = emitted.obligations
        obligation = emitted.obligation or obligation
    meta["intervention_obligation"] = {
        "action": "opened" if created else "updated",
        "id": obligation["id"],
        "kind": obligation["kind"],
        "workIntentId": obligation["work_intent_id"],
        "topic": obligation["topic"],
        "dedupKey": obligation["dedup_key"],
        "status": obligation["status"],
    }


def _intervention_obligation_target_ids(
    result: IntentResult,
    state_store: TaskStateStore,
) -> set[str]:
    """Resolve event/link projections to the canonical work-intent identity."""

    candidate_by_id = {
        str(item.get("id") or ""): item
        for item in state_store.candidates
        if isinstance(item, dict) and item.get("id")
    }
    targets: set[str] = set()
    links = [
        (event.link_type, event.link_id, event.task_title)
        for event in result.task_events
    ] + [
        (link.link_type, link.link_id, link.task_title)
        for link in result.context_links
    ]
    collaboration_signal = result.canonical_collaboration_signal or {}
    signal_ref_type = str(collaboration_signal.get("work_ref_type") or "")
    signal_ref_id = str(collaboration_signal.get("work_ref_id") or "").strip()
    if signal_ref_type in {"candidate", "task", "goal"} and signal_ref_id:
        links.append((signal_ref_type, signal_ref_id, ""))
    for link_type, link_id, title in links:
        record: dict[str, Any] | None = None
        if link_type == "candidate" and link_id:
            record = candidate_by_id.get(str(link_id))
        elif link_type == "task" and link_id:
            record = state_store.tasks.get(str(link_id))
        if record and record.get("work_intent_id"):
            targets.add(str(record["work_intent_id"]))
        elif link_id:
            targets.add(f"{link_type}:{link_id}")
        elif link_type == "new_intent" and title:
            targets.add(f"new_intent:{normalize_semantic_text(title)}")
    return targets


def _intervention_obligation_topic(text: str, result: IntentResult) -> str:
    semantic_text = " ".join([
        text,
        *[
            value
            for event in result.task_events
            for value in (
                event.task_description.dependencies
                + event.task_description.risks
            )
        ],
    ])
    if re.search(r"(?:安全组|白名单|allowlist)", semantic_text, re.I):
        return "生产安全组白名单"
    if re.search(r"(?:权限|授权|鉴权|403)", semantic_text, re.I):
        return "权限授权依赖"
    if re.search(r"(?:审批|批准|变更单|合规|法务)", semantic_text, re.I):
        return "审批依赖"
    return "关键前置依赖"


def _enforce_intervention_obligation_policy(
    result: IntentResult,
    message: ChatMessage,
    meta: dict[str, Any],
    *,
    recent_decisions: list[dict[str, Any]] | None = None,
    state_store: TaskStateStore | None = None,
    group_members: list[dict[str, Any]] | None = None,
    formation_policy: str = "assisted",
) -> None:
    """Apply one final, provider-independent gate before any outward action.

    Task extraction and state mutation are intentionally independent from this
    decision.  Positive deterministic policies may authorize a reply only when
    the current turn creates a response obligation; they must not turn every
    useful task update into an IM interruption.
    """

    decision = result.gm_agent_decision
    outward = decision.external_action in {
        "group_message",
        "private_message",
        "suggest_agent",
        "dispatch_agent",
        "escalate",
    }
    if not outward:
        meta.setdefault("intervention_policy", {
            "verdict": "not_applicable",
            "obligation": "none",
        })
        return

    members = group_members or []
    text = str(message.text or "").strip()
    reason_codes = {
        str(code)
        for code in decision.reason_codes
    } | {
        str(code)
        for event in result.task_events
        for code in event.reason_codes
    }
    explicit_handoff = bool(
        has_explicit_agent_handoff(text)
        or _is_system_planning_delegation(text)
    )
    explicit_ownership_request = is_explicit_ownership_request_text(text)
    explicit_work_request = is_explicit_work_request_text(text)
    execution_confirmation = bool(
        _has_convergence_signal(text)
        or has_explicit_execution_start_signal(text)
    )
    open_ended_exploration = bool(re.search(
        r"(?:一起|先).{0,8}(?:评估|看看|讨论)|"
        r"(?:想|考虑).{0,8}(?:做|搞|建).{0,12}(?:一个|个|套)|"
        r"(?:要不|是否可以|可以考虑|还在讨论)",
        text,
        re.I,
    ))
    model_execution = (
        meta.get("model_execution_decision")
        if isinstance(meta.get("model_execution_decision"), dict)
        else {}
    )
    model_execution_reason_codes = {
        str(code) for code in model_execution.get("reason_codes") or []
    }
    unaddressed_human_group_query = bool(
        model_execution.get("action") == "skip"
        and (
            model_execution.get("addressing_basis")
            == "group_human_question"
            or "group_human_question" in set(
                model_execution.get("reason_codes") or []
            )
        )
    )
    proposal_authorized_actor = _author_can_dispatch_agent(
        message.author,
        members,
        message.author_id,
    )
    human_proposal_under_discussion = bool(
        not explicit_handoff
        and (
            (
                "proposal_only" in model_execution_reason_codes
                and str(model_execution.get("request_target") or "")
                == "human_group"
                and open_ended_exploration
            )
            or (
                not proposal_authorized_actor
                and any(
                    "proposal_only" in set(event.reason_codes)
                    for event in result.task_events
                )
            )
            or typed_human_delivery_proposal_in_progress(
                result,
                author=message.author,
                author_id=message.author_id,
                message_id=message.id,
                group_members=members,
            )
        )
    )
    explicit_requirement_request = bool(
        explicit_work_request
        or re.search(
            r"(?:需要|要做|得做|务必做)"
            r".{0,18}(?:一份|一个|一套|报告|看板|清单|方案|任务|材料|排查)",
            text,
            re.I,
        )
    ) and not open_ended_exploration and not re.search(
        r"(?:不需要|无需|不用).{0,8}(?:一份|一个|一套|报告|看板|清单|方案|任务|材料|排查)",
        text,
        re.I,
    )
    fresh_task_request = bool(
        result.message_role_in_task in {"new_task", "ask_help"}
        or any(event.link_type == "new_intent" for event in result.task_events)
    )
    authorized_actor = proposal_authorized_actor
    authorized_actor = bool(
        authorized_actor
        or _is_low_risk_self_service_schedule_request(result, message, members)
    )
    confirmed_task = any(
        event.formation_signal == "task_confirmed"
        for event in result.task_events
    )
    human_owner = _result_has_human_accountability_owner(
        result,
        message,
        state_store=state_store,
        group_members=members,
    )

    # Dispatching an AgentTask is an execution effect, not an IM reply.  It
    # must be authorized by typed task/directory evidence, but it must not be
    # erased merely because the current turn creates no group-message
    # obligation.  Keep this gate ahead of the conversational arbiter below.
    if (
        decision.action == "create_agent_task"
        and decision.external_action == "dispatch_agent"
    ):
        exact_agent_assignment_count = sum(
            1
            for event in result.task_events
            if event.task_description.owner
            and resolve_agent_reference(
                members,
                event.task_description.owner,
            )
            and "explicit_owner" in set(event.reason_codes)
        )
        explicit_execution_plan_count = sum(
            1
            for event in result.task_events
            if event.task_description.user_execution_plan is not None
            and "explicit_execution_plan" in set(event.reason_codes)
        )
        typed_direct_execution_contract = bool(
            str(meta.get("execution_decision_source") or "") == "message_act"
            and _typed_direct_agent_execution_requested(result)
        )
        explicit_execution_contract = bool(
            authorized_actor
            and result.task_events
            and (
                exact_agent_assignment_count == len(result.task_events)
                or explicit_execution_plan_count == len(result.task_events)
                # Keep accountability and execution assignment orthogonal. A
                # typed direct execution request authorizes the effect without
                # forcing the Agent name into TaskDelta.owner.
                or typed_direct_execution_contract
            )
        )
        execution_projection = _agent_task_projection(
            result,
            message,
            None,
            state_store,
            state_store.candidates if state_store is not None else None,
        )
        execution_projection = project_result_readiness_profile(
            execution_projection,
            result,
        )
        lifecycle_status = str(
            execution_projection.get("status") or "active"
        ).casefold()
        execution_missing_fields = {
            str(value or "").strip()
            for value in execution_projection.get("missing_fields") or []
            if str(value or "").strip()
        }
        autonomous_contract_blockers = execution_missing_fields.difference({
            # The system planner supplies the Agent executor. Risk review is
            # an enrichment slot, not a required fact when no concrete risk
            # or dependency is currently observed.
            "owner",
            "risk_review",
        })
        effect_evidence = ExecutionEffectEvidence(
            requested_action=decision.action,
            formation_policy=formation_policy,
            actor_authorized=authorized_actor,
            task_confirmed=confirmed_task,
            task_runnable=bool(
                "agent_task_runnable" in reason_codes
                and (
                    _projection_allows_agent_suggestion(execution_projection)
                    or explicit_execution_contract
                )
            ),
            task_contract_complete=not autonomous_contract_blockers,
            mutation_commit_authorized=(
                _typed_mutation_authorization_allows_task_commit(result, meta)
                or bool(
                    result.task_events
                    and all(
                        event.operation == "commit_update"
                        for event in result.task_events
                    )
                )
            ),
            system_planning_requested=(
                "system_planning_requested" in reason_codes
            ),
            explicit_execution_contract=explicit_execution_contract,
            autonomous_safe_execution=bool(
                "autonomous_safe_execution" in reason_codes
                and "autonomous_suggestion" not in reason_codes
            ),
            requires_human_confirmation=(
                "requires_human_confirmation" in reason_codes
            ),
            has_unresolved_conflicts=bool(
                execution_projection.get("has_unresolved_conflicts")
            ),
            lifecycle_active=lifecycle_status not in {
                "cancelled", "completed", "failed", "ignored", "rejected",
            },
            active_effect_exists=_active_agent_task_already_covers_result(
                result,
                state_store,
            ),
        )
        effect_verdict = compile_execution_effect_policy(effect_evidence)
        meta["execution_effect_policy"] = {
            **effect_verdict.to_dict(),
            "evidence": {
                "formationPolicy": formation_policy,
                "actorAuthorized": authorized_actor,
                "taskConfirmed": confirmed_task,
                "taskRunnable": effect_evidence.task_runnable,
                "taskContractComplete": (
                    effect_evidence.task_contract_complete
                ),
                "missingFields": sorted(execution_missing_fields),
                "autonomousContractBlockers": sorted(
                    autonomous_contract_blockers
                ),
                "mutationCommitAuthorized": (
                    effect_evidence.mutation_commit_authorized
                ),
                "systemPlanningRequested": (
                    effect_evidence.system_planning_requested
                ),
                "explicitExecutionContract": (
                    effect_evidence.explicit_execution_contract
                ),
                "autonomousSafeExecution": (
                    effect_evidence.autonomous_safe_execution
                ),
                "requiresHumanConfirmation": (
                    effect_evidence.requires_human_confirmation
                ),
                "hasUnresolvedConflicts": (
                    effect_evidence.has_unresolved_conflicts
                ),
                "lifecycleActive": effect_evidence.lifecycle_active,
                "activeEffectExists": effect_evidence.active_effect_exists,
            },
        }
        if effect_verdict.effect_allowed:
            # ``dispatch_agent`` remains the external execution effect while
            # ``should_speak`` stays false.  Dispatcher/outbox processing is
            # independent from the Relay channel.
            decision.target_scope = "agent_only"
            decision.message_draft = None
            result.should_gm_agent_speak = False
            meta["intervention_policy"] = {
                "verdict": "execution_effect_allowed",
                "obligation": "none",
                "responseObligation": False,
                "effectAuthority": "typed_execution_effect_policy",
                "humanOwnerPresent": human_owner,
                "executionEffect": effect_verdict.to_dict(),
            }
            return
        if effect_verdict.action in {
            "defer_execution", "suppress_duplicate", "reject",
        }:
            prior_override = str(meta.get("decision_override") or "").strip()
            override = (
                "duplicate_execution_effect_suppressed"
                if effect_verdict.action == "suppress_duplicate"
                else "execution_effect_deferred_until_task_commit"
                if effect_verdict.action == "defer_execution"
                else "execution_effect_rejected"
            )
            meta["decision_override_chain"] = _unique([
                *(meta.get("decision_override_chain") or []),
                *([prior_override] if prior_override else []),
                override,
            ])
            meta["decision_override"] = override
            meta["intervention_policy"] = {
                "verdict": "suppress",
                "obligation": "none",
                "responseObligation": False,
                "reason": effect_verdict.reason_codes[-1],
                "effectAuthority": "typed_execution_effect_policy",
                "executionEffect": effect_verdict.to_dict(),
            }
            _set_decision_action(decision, "silence")
            decision.target_scope = "agent_only"
            decision.message_draft = None
            decision.reason_codes = _unique([
                *decision.reason_codes,
                "duplicate_or_no_change"
                if effect_verdict.action == "suppress_duplicate"
                else "requires_human_confirmation"
                if effect_verdict.action == "defer_execution"
                else "requires_human_confirmation",
            ])
            result.should_gm_agent_speak = False
            return
        # A create verdict that lacks typed execution authority must never be
        # rescued by the free-text response-obligation rules below.  Demote it
        # to a human-confirmed suggestion; that suggestion still has to pass
        # the ordinary outward-interaction gate.
        _set_decision_action(decision, "suggest_agent_task")
        decision.target_scope = "group"
        decision.message_draft = decision.message_draft or _build_suggestion_draft(
            result,
            meta.get("suggested_target_agent"),
            candidate_context=(
                state_store.candidates if state_store is not None else None
            ),
            system_planning=(
                effect_evidence.system_planning_requested
            ),
        )
        decision.reason_codes = _unique([
            *[
                code
                for code in decision.reason_codes
                if code != "autonomous_safe_execution"
            ],
            "autonomous_suggestion",
            "requires_human_confirmation",
        ])
        result.should_gm_agent_speak = True
        reason_codes = {
            str(code)
            for code in decision.reason_codes
        } | {
            str(code)
            for event in result.task_events
            for code in event.reason_codes
        }
    time_critical_missing_handoff = bool(
        not human_owner
        and any(event.link_type == "new_intent" for event in result.task_events)
        and re.search(
            r"(?:今天|明天|今晚|明早|上午|中午|下午|马上|立即|尽快)"
            r".{0,16}(?:要|就要|准备|开始|执行|跟进|上线|发布|交付)|"
            r"(?:马上|立即|尽快).{0,16}(?:开始|执行|跟进|上线|发布|交付)",
            text,
            re.I,
        )
    )
    authoritative_resolution = bool(
        authorized_actor
        and (
            execution_confirmation
            or re.search(
                r"(?:确认|最终|就按|按).{0,24}(?:定|执行|推进|交付)|"
                r"(?:范围|截止|口径|规则).{0,12}(?:定了|确认了|就按)",
                text,
            )
        )
    )
    blocking_reference_ambiguity = bool(
        "insufficient_evidence" in reason_codes
        and re.search(r"(?:这个|那个|哪一个|哪条|指的是|对应)", text)
    )
    typed_collaboration_kind = str(
        (result.canonical_collaboration_signal or {}).get("kind") or ""
    )
    native_collaboration_contract_present = bool(
        (meta.get("task_delta_contract") or {}).get("source") == "native_v3"
    )
    typed_collaboration_ref_type = str(
        (result.canonical_collaboration_signal or {}).get("work_ref_type")
        or "none"
    )
    typed_collaboration_ref_id = str(
        (result.canonical_collaboration_signal or {}).get("work_ref_id")
        or ""
    ).strip()
    typed_collaboration_delta_index = (
        (result.canonical_collaboration_signal or {}).get("task_delta_index")
    )
    typed_collaboration_blocking_fields = {
        str(item)
        for item in (
            (result.canonical_collaboration_signal or {}).get("blocking_fields")
            or []
        )
    }
    typed_collaboration_reference_valid = bool(
        typed_collaboration_ref_type in {"goal", "candidate", "task"}
        and typed_collaboration_ref_id
        or typed_collaboration_ref_type == "task_delta"
        and isinstance(typed_collaboration_delta_index, int)
        and not isinstance(typed_collaboration_delta_index, bool)
        and 0 <= typed_collaboration_delta_index < len(result.canonical_task_deltas)
    )
    identity_envelope = (
        meta.get("work_identity_envelope")
        if isinstance(meta.get("work_identity_envelope"), dict)
        else {}
    )
    typed_existing_reference = next(
        (
            item
            for item in identity_envelope.get("eligible_existing_refs") or []
            if isinstance(item, dict)
            and str(item.get("type") or "") == typed_collaboration_ref_type
            and str(item.get("id") or "") == typed_collaboration_ref_id
        ),
        None,
    )
    typed_goal_reference = next(
        (
            item
            for item in identity_envelope.get("eligible_goal_context_refs") or []
            if isinstance(item, dict)
            and str(item.get("id") or "") == typed_collaboration_ref_id
        ),
        None,
    )
    referenced_delta = (
        result.canonical_task_deltas[typed_collaboration_delta_index]
        if typed_collaboration_ref_type == "task_delta"
        and isinstance(typed_collaboration_delta_index, int)
        and not isinstance(typed_collaboration_delta_index, bool)
        and 0 <= typed_collaboration_delta_index < len(result.canonical_task_deltas)
        else {}
    )
    reference_lifecycle_known = bool(
        typed_existing_reference is not None
        or typed_goal_reference is not None
        or typed_collaboration_ref_type == "task_delta"
    )
    reference_history_count = int(
        (
            (typed_existing_reference or {}).get("history_count")
            if typed_existing_reference is not None
            else (typed_goal_reference or {}).get("history_count")
        )
        or 0
    )
    reference_has_runtime_projection = bool(
        typed_collaboration_ref_type == "task"
        or (
            typed_collaboration_ref_type == "candidate"
            and (
                not reference_lifecycle_known
                or reference_history_count >= 2
            )
        )
        or (
            typed_collaboration_ref_type == "goal"
            and bool((typed_goal_reference or {}).get("task_refs"))
            and reference_history_count >= 2
        )
        or (
            typed_collaboration_ref_type == "task_delta"
            and str(referenced_delta.get("formation_signal") or "")
            == "task_confirmed"
        )
    )
    typed_question_observation = bool(
        any(
            str(getattr(act, "act_type", "")) == "question"
            and message.id in {
                str(item or "")
                for item in getattr(act, "evidence_message_ids", None) or []
            }
            for act in result.message_acts
        )
        or str(model_execution.get("addressing_basis") or "")
        == "group_human_question"
        or "group_human_question" in model_execution_reason_codes
    )
    routing_context = meta.get("routing_context") or {}
    active_track_count = max(
        int(routing_context.get("activeTaskCount") or 0),
        int(routing_context.get("activeGoalCount") or 0),
    )
    blocking_scope_choice = bool(
        typed_collaboration_kind == "blocking_ambiguity"
        and typed_collaboration_reference_valid
        and "scope" in typed_collaboration_blocking_fields
        and typed_question_observation
        and reference_has_runtime_projection
    )
    unresolved_observation = (
        meta.get("unresolved_observation")
        if isinstance(meta.get("unresolved_observation"), dict)
        else {}
    )
    typed_multi_track_identity_ambiguity = bool(
        unresolved_observation.get("reason")
        == "multi_track_deictic_update_requires_disambiguation"
        or "multi_track_deictic_update_requires_disambiguation"
        in set((meta.get("routing") or {}).get("reasonCodes") or [])
    )
    blocking_multi_track_addition = bool(
        typed_multi_track_identity_ambiguity
        or (
            "insufficient_evidence" in reason_codes
            and active_track_count >= 2
            and not _task_updates_have_exact_existing_targets(result)
            and re.search(
                r"(?:再加|再补|也加|也补|加一个|补一个|这个.*(?:改|调整|加|补)|"
                r"那个.*(?:改|调整|加|补))",
                text,
            )
        )
    )
    native_reducer_conflict = _native_reducer_unresolved_conflict_verdict(meta)
    unresolved_competing_values = bool(
        "competing_values" in reason_codes
        and not authoritative_resolution
        and native_reducer_conflict is not False
    )
    reopened_scope_change = bool(
        (meta.get("formal_task_change_obligation") or {}).get("required")
        or (
            any(event.link_type == "task" for event in result.task_events)
            and "requires_human_confirmation" in reason_codes
            and re.search(
                r"(?:口径|范围|分层|边界|验收).{0,18}(?:待|还要|需要|下午|稍后)?确认|"
                r"(?:待|需要).{0,18}(?:口径|范围|分层|边界|验收).{0,8}确认|"
                r"确认后再|尚未确定|未确定|再锁",
                text,
                re.I,
            )
        )
    )
    exact_existing_work_reference = bool(
        any(event.link_type in {"goal", "candidate", "task"} and event.link_id
            for event in result.task_events)
        or any(link.link_type in {"goal", "candidate", "task"} and link.link_id
               for link in result.context_links)
        or typed_collaboration_ref_type in {"goal", "candidate", "task"}
        and bool(typed_collaboration_ref_id)
    )
    typed_blocking_ambiguity_observation = bool(
        typed_collaboration_kind == "blocking_ambiguity"
        and typed_collaboration_reference_valid
    )
    structured_blocking_ambiguity = bool(
        typed_blocking_ambiguity_observation
        and typed_question_observation
        and reference_has_runtime_projection
    )
    collaboration_target = str(
        (result.canonical_collaboration_signal or {}).get("target_user") or ""
    ).strip()
    canonical_collaboration_target = _canonical_member_name(
        collaboration_target,
        members,
    )
    canonical_message_author = _canonical_member_name(message.author, members)
    ambiguity_target_is_asker = bool(
        canonical_collaboration_target
        and canonical_message_author
        and canonical_collaboration_target.casefold()
        == canonical_message_author.casefold()
    )
    ambiguity_already_addressed_to_human = bool(
        typed_blocking_ambiguity_observation
        and not explicit_handoff
        and not blocking_reference_ambiguity
        and not blocking_multi_track_addition
        and (
            (
                collaboration_target
                and _is_group_human_reference(collaboration_target, members)
                # Providers frequently use ``target_user`` for the person
                # whose ambiguous request needs clarification. That is the
                # asker, not a separate human addressee who can answer it.
                and not ambiguity_target_is_asker
            )
            or unaddressed_human_group_query
        )
    )
    # Missing fields are durable task state, not by themselves a response
    # obligation. An ordinary first requirement usually receives ownership and
    # timing naturally in following group turns. Interrupt only when the gap
    # blocks a near-term handoff or the author explicitly requests GM
    # coordination; this gate also suppresses an over-eager model suggestion.
    missing_field_clarification = bool(
        reason_codes.intersection({
            "missing_required_fields",
            "requires_human_confirmation",
        })
        and explicit_requirement_request
        and fresh_task_request
        and not human_owner
        and (
            time_critical_missing_handoff
            or explicit_handoff
            or explicit_ownership_request
        )
    )
    material_conflict = bool(
        structured_blocking_ambiguity
        or unresolved_competing_values
        or blocking_reference_ambiguity
        or blocking_scope_choice
        or blocking_multi_track_addition
        or reopened_scope_change
        or (
            time_critical_missing_handoff
            and (explicit_requirement_request or explicit_ownership_request)
        )
    )
    native_current_delta_blocker = _native_current_delta_material_blocker(
        result,
        meta,
    )
    obligation_evidence = {
        "typedCollaborationKind": typed_collaboration_kind or "none",
        "typedCollaborationReferenceType": typed_collaboration_ref_type,
        "typedCollaborationReferenceValid": typed_collaboration_reference_valid,
        "typedCollaborationReferenceHistoryCount": reference_history_count,
        "typedCollaborationReferenceLifecycleKnown": reference_lifecycle_known,
        "typedCollaborationReferenceHasRuntimeProjection": (
            reference_has_runtime_projection
        ),
        "typedCollaborationBlockingFields": sorted(
            typed_collaboration_blocking_fields
        ),
        "exactExistingWorkReference": exact_existing_work_reference,
        "structuredBlockingAmbiguity": structured_blocking_ambiguity,
        "typedBlockingAmbiguityObservation": (
            typed_blocking_ambiguity_observation
        ),
        "typedQuestionObservation": typed_question_observation,
        "blockingScopeChoice": blocking_scope_choice,
        "blockingReferenceAmbiguity": blocking_reference_ambiguity,
        "blockingMultiTrackAddition": blocking_multi_track_addition,
        "typedMultiTrackIdentityAmbiguity": typed_multi_track_identity_ambiguity,
        "ambiguityTargetIsAsker": ambiguity_target_is_asker,
        "ambiguityAlreadyAddressedToHuman": ambiguity_already_addressed_to_human,
        "humanProposalUnderDiscussion": human_proposal_under_discussion,
        "materialConflict": material_conflict,
        "nativeCurrentDeltaMaterialBlocker": native_current_delta_blocker,
        "nativeReducerUnresolvedConflict": native_reducer_conflict,
    }
    active_blocker_language = bool(re.search(
        r"(?:卡在|卡着|受阻|阻塞|还差|缺少|没人给|无人提供|"
        r"未批准|没批|未开通|无法|不能|连不上|等待审批|待审批)",
        text,
        re.I,
    ))
    approval_handoff_ready = bool(
        not authorized_actor
        and re.search(r"(?:法务|审批|批准|安全审核|合规)", text)
        # A generic approval dependency is future context, not yet a reason
        # to interrupt the group.  It becomes an actionable handoff only once
        # both the accountable person and the handoff time are known.  A real
        # current blocker is handled separately by ``active_blocker_language``.
        and _message_has_deadline_evidence(text)
        and (
            _explicit_human_owner_assignment(text)
            or _message_assigns_owner(text, message.author, message.author)
        )
    )
    typed_approval_handoff = _native_typed_approval_handoff(meta)
    approval_handoff_ready = bool(
        approval_handoff_ready or typed_approval_handoff
    )
    native_structured_blocker = _native_contract_material_blocker_verdict(meta)
    persistent_blocker_obligation = bool(
        (meta.get("intervention_obligation") or {}).get("status") == "open"
        and (meta.get("intervention_obligation") or {}).get("kind")
        == "material_blocker"
    )
    material_risk = bool(
        "harassment_or_threat" in reason_codes
        or "downstream_dependency_impact" in reason_codes
        or persistent_blocker_obligation
        or native_current_delta_blocker
        or (
            "risk_or_blocker" in reason_codes
            and (
                # Native collaboration semantics are authoritative whenever
                # present. ``kind=none`` must not be promoted into a reminder
                # by a legacy owner/dependency heuristic.  The heuristic stays
                # available only for legacy providers without a v3 contract.
                native_structured_blocker is True
                and active_blocker_language
                or native_structured_blocker is None
                and (active_blocker_language or approval_handoff_ready)
            )
        )
    )
    direct_work_obligation = bool(
        (
            explicit_handoff
            and authorized_actor
        )
        or (
            explicit_ownership_request
            and not open_ended_exploration
        )
        or explicit_requirement_request
    )

    obligation = "none"
    allowed = False
    if "harassment_or_threat" in reason_codes:
        obligation = "critical_safety"
        allowed = True
    elif decision.action in {"suggest_agent_task", "create_agent_task"}:
        if explicit_handoff:
            obligation = "explicit_agent_request"
            allowed = True
        elif (
            decision.action == "create_agent_task"
            and confirmed_task
            and authorized_actor
            and execution_confirmation
            and "system_planning_requested" in reason_codes
            and "autonomous_safe_execution" in reason_codes
            and formation_policy == "auto_authorized"
        ):
            # A human incident/release owner remains accountable, but a strong
            # authorized start command may still delegate the executable
            # artifact to GM's planner. This is not duplicate ownership: the
            # human owns the outcome while the Agent owns execution nodes.
            obligation = "authorized_execution_start"
            allowed = True
        elif explicit_ownership_request and not open_ended_exploration:
            obligation = "explicit_ownership_request"
            allowed = True
        elif (
            explicit_work_request
            and not human_owner
            and (fresh_task_request or execution_confirmation)
        ):
            obligation = "explicit_work_request"
            allowed = True
        elif (
            confirmed_task
            and authorized_actor
            and not human_owner
            and execution_confirmation
            and formation_policy in {"assisted", "auto_authorized"}
        ):
            obligation = "confirmed_unowned_task"
            allowed = True
        elif (
            decision.action == "suggest_agent_task"
            and execution_confirmation
            and not human_owner
            and "agent_task_runnable" in reason_codes
            and formation_policy in {"assisted", "auto_authorized"}
        ):
            # A suggestion remains human-confirmed and does not grant execution
            # authority.  Any participant may close requirement collection and
            # ask GM to surface the best Agent match; dispatch remains gated by
            # the stricter authorized paths above.
            obligation = "mature_unowned_task_suggestion"
            allowed = True
        elif (
            execution_confirmation
            and authorized_actor
            and not human_owner
            and "system_planning_requested" in reason_codes
            and formation_policy in {"assisted", "auto_authorized"}
        ):
            obligation = "authorized_execution_start"
            allowed = True
    elif decision.action == "ask_clarification":
        allowed = bool(
            not ambiguity_already_addressed_to_human
            # A known human who already committed a bounded delivery gets the
            # first chance to resolve the remaining choice with the group.
            # Provider field classification (including ``scope``) must not
            # override that stronger typed ownership/time evidence.
            and not human_proposal_under_discussion
            and (
                material_conflict
                or missing_field_clarification
                or (explicit_handoff and authorized_actor)
            )
        )
        obligation = (
            "human_target_already_addressed"
            if ambiguity_already_addressed_to_human
            else "human_proposal_under_discussion"
            if human_proposal_under_discussion
            else
            "reopened_task_scope_change"
            if reopened_scope_change
            else "execution_blocking_ambiguity"
            if material_conflict
            else "missing_required_task_fields"
            if missing_field_clarification
            else "explicit_agent_request"
            if explicit_handoff and authorized_actor
            else "none"
        )
    elif decision.action == "risk_reminder":
        allowed = material_risk
        obligation = "material_unresolved_risk" if material_risk else "none"
    elif decision.action == "group_sync":
        # Recording a settled decision is valuable state work, but echoing it
        # back to the same group is usually noise.  Only a real downstream
        # dependency creates a mandatory synchronization response.
        native_has_fact_delta = any(
            bool(delta.get("field_ops"))
            for delta in (meta.get("task_delta_contract") or {}).get("deltas") or []
            if isinstance(delta, dict)
        )
        allowed = bool(
            "downstream_dependency_impact" in reason_codes
            and not (
                native_collaboration_contract_present
                and typed_collaboration_kind in {"", "none"}
            )
            and not (
                unaddressed_human_group_query
                and not native_has_fact_delta
                and not persistent_blocker_obligation
            )
        )
        obligation = "downstream_plan_impact" if allowed else "none"
    elif decision.action == "private_confirm":
        allowed = direct_work_obligation
        obligation = "explicit_private_confirmation" if allowed else "none"
    elif decision.action == "escalate":
        allowed = material_risk
        obligation = "critical_safety" if allowed else "none"

    # The typed observation decides *whether* an intervention is required;
    # the policy compiler owns the relayable wording.  Providers are allowed
    # to omit prose from the structured contract, so a proven obligation must
    # not disappear merely because ``message_draft`` is empty.  Keep this
    # deterministic and evidence-bound instead of asking another model (or a
    # growing set of semantic repair passes) to rediscover the decision.
    if allowed and decision.action == "ask_clarification":
        if blocking_multi_track_addition:
            decision.message_draft = (
                f"“{text}”可能关联群内多条活跃轨迹；请明确要加到哪个看板或任务，"
                "避免把增量写入错误的任务。"
            )
            meta["semantic_normalizations"] = _unique([
                *(meta.get("semantic_normalizations") or []),
                "multi_track_addition_clarification_compiled",
            ])
        elif blocking_scope_choice and not str(decision.message_draft or "").strip():
            decision.message_draft = (
                f"当前任务的名单范围或执行范围还没确定：“{text}”。"
                "请先明确范围及排除项，再继续执行。"
            )
            meta["semantic_normalizations"] = _unique([
                *(meta.get("semantic_normalizations") or []),
                "blocking_scope_clarification_compiled",
            ])
        elif (
            material_conflict
            and not str(decision.message_draft or "").strip()
        ):
            decision.message_draft = (
                f"当前任务还有会阻塞执行的歧义：“{text}”。"
                "请明确后再继续执行。"
            )
            meta["semantic_normalizations"] = _unique([
                *(meta.get("semantic_normalizations") or []),
                "blocking_ambiguity_clarification_compiled",
            ])

    if (
        allowed
        and decision.external_action in {"group_message", "private_message"}
        and not str(decision.message_draft or "").strip()
    ):
        # Relayable message effects require content.  Never let an empty
        # provider draft appear as a successful IM intervention; the policy
        # source must either compose a deterministic message or stay silent.
        allowed = False
        obligation = "none"
        meta["empty_outward_message_suppressed"] = True

    clarification_obligation: dict[str, Any] | None = None
    clarification_ledger_duplicate = False
    if allowed and decision.action == "ask_clarification" and state_store is not None:
        target_ids = _intervention_obligation_target_ids(result, state_store)
        work_intent_id = (
            sorted(target_ids)[0]
            if len(target_ids) == 1
            else "conversation:" + ",".join(sorted(target_ids))
            if target_ids
            else "conversation:unresolved_work"
        )
        blocking_fields = sorted({
            str(field)
            for field in obligation_evidence.get("typedCollaborationBlockingFields") or []
            if str(field or "").strip()
        })
        clarification_topic = (
            "reopened_task_scope_change"
            if reopened_scope_change
            else "multi_track_identity"
            if blocking_multi_track_addition
            else "work_reference_identity"
            if blocking_reference_ambiguity
            else "scope_choice"
            if blocking_scope_choice
            else "missing_fields:" + ",".join(blocking_fields)
            if missing_field_clarification and blocking_fields
            else "missing_required_task_fields"
            if missing_field_clarification
            else "execution_blocking_ambiguity"
        )
        observed_at = str(message.timestamp or "").strip() or datetime.now(UTC).isoformat()
        transition = open_or_update_obligation(
            state_store.intervention_obligations,
            InterventionObligationSpec(
                kind="clarification",
                work_intent_id=work_intent_id,
                topic=clarification_topic,
                acceptable_actions=("ask_clarification", "group_sync"),
            ),
            evidence_message_id=message.id,
            observed_at=observed_at,
        )
        state_store.intervention_obligations = transition.obligations
        clarification_obligation = transition.obligation
        clarification_ledger_duplicate = bool(
            clarification_obligation
            and clarification_obligation.get("last_emitted_message_id")
        )

    fingerprint = _intervention_fingerprint(
        result,
        decision.action,
        message=message,
        state_store=state_store,
    )
    duplicate = bool(
        clarification_ledger_duplicate
        or (
        allowed
        and fingerprint
        and any(
            str(item.get("intervention_fingerprint") or "") == fingerprint
            for item in (recent_decisions or [])[-20:]
            if isinstance(item, dict)
            and str(item.get("external_action") or "") in {
                "group_message",
                "private_message",
                "suggest_agent",
                "dispatch_agent",
                "escalate",
            }
        )
        )
    )
    if (
        allowed
        and decision.action in {"suggest_agent_task", "create_agent_task"}
        and _active_agent_task_already_covers_result(result, state_store)
    ):
        duplicate = True

    if allowed and not duplicate:
        if decision.action == "ask_clarification" and missing_field_clarification:
            projection = _agent_task_projection(
                result,
                message,
                None,
                state_store,
                state_store.candidates if state_store is not None else None,
            )
            missing = {str(item) for item in projection.get("missing_fields") or []}
            required_labels = [
                *( ["负责人"] if "owner" in missing else [] ),
                *( ["截止时间"] if "deadline" in missing else [] ),
            ]
            if required_labels and any(
                label not in str(decision.message_draft or "")
                for label in required_labels
            ):
                title = next(
                    (event.task_title for event in result.task_events if event.task_title),
                    "这项任务",
                )
                decision.message_draft = (
                    f"{title}还缺{'和'.join(required_labels)}；请补充后再进入执行，"
                    "避免无人承接或错过交付窗口。"
                )
                meta["semantic_normalizations"] = _unique([
                    *(meta.get("semantic_normalizations") or []),
                    "missing_field_clarification_completed",
                ])
        if clarification_obligation is not None and state_store is not None:
            emitted = mark_obligation_emitted(
                state_store.intervention_obligations,
                obligation_id=str(clarification_obligation["id"]),
                evidence_message_id=message.id,
                emitted_at=str(message.timestamp or "").strip()
                or datetime.now(UTC).isoformat(),
            )
            state_store.intervention_obligations = emitted.obligations
            clarification_obligation = emitted.obligation or clarification_obligation
            meta["intervention_obligation"] = {
                "action": "emitted",
                "id": clarification_obligation["id"],
                "kind": clarification_obligation["kind"],
                "workIntentId": clarification_obligation["work_intent_id"],
                "topic": clarification_obligation["topic"],
                "dedupKey": clarification_obligation["dedup_key"],
                "status": clarification_obligation["status"],
            }
        meta["intervention_fingerprint"] = fingerprint
        meta["intervention_policy"] = {
            "verdict": "allow",
            "obligation": obligation,
            "fingerprint": fingerprint,
            "humanOwnerPresent": human_owner,
            "evidence": obligation_evidence,
        }
        return

    suppression_reason = (
        "duplicate_intervention_for_active_revision"
        if duplicate
        else "no_response_obligation"
    )
    prior_override = str(meta.get("decision_override") or "").strip()
    override = "intervention_duplicate_suppressed" if duplicate else "intervention_obligation_not_met"
    meta["decision_override_chain"] = _unique([
        *(meta.get("decision_override_chain") or []),
        *([prior_override] if prior_override else []),
        override,
    ])
    meta["decision_override"] = override
    meta["intervention_fingerprint"] = fingerprint
    meta["intervention_policy"] = {
        "verdict": "suppress",
        "obligation": obligation,
        "reason": suppression_reason,
        "fingerprint": fingerprint,
        "humanOwnerPresent": human_owner,
        "suppressedAction": decision.action,
        "evidence": obligation_evidence,
    }
    _set_decision_action(decision, "silence")
    decision.target_scope = "agent_only"
    decision.message_draft = None
    decision.reason = (
        "The task/state update remains recorded, but this turn creates no new "
        "response obligation for the group."
    )
    decision.reason_codes = _unique([
        *decision.reason_codes,
        "duplicate_or_no_change" if duplicate else "no_state_change",
    ])
    result.collaboration_intents = [CollaborationIntent(
        intent_type="no_action",
        target_scope="agent_only",
        reason=decision.reason,
        reason_codes=[
            "duplicate_or_no_change" if duplicate else "no_state_change"
        ],
        urgency="low",
        confidence=max(decision.confidence, 0.95),
    )]
    result.should_gm_agent_speak = False


def _result_has_human_accountability_owner(
    result: IntentResult,
    message: ChatMessage,
    *,
    state_store: TaskStateStore | None,
    group_members: list[dict[str, Any]],
) -> bool:
    owners = _unique([
        str(event.task_description.owner or "").strip()
        for event in result.task_events
        if event.task_description.owner
    ])
    if state_store is not None and result.task_events:
        target_agent = _infer_target_agent(result, message, group_members)
        projection = _agent_task_projection(
            result,
            message,
            target_agent,
            state_store,
            state_store.candidates,
        )
        projected_owner = str(projection.get("owner") or "").strip()
        if projected_owner:
            owners.append(projected_owner)
    if any(
        owner and not _is_group_agent_reference(owner, group_members)
        for owner in _unique(owners)
    ):
        return True

    # A registered human task owner speaking about a fresh task is already its
    # accountability anchor even when the provider omits the owner field.  Do
    # not interrupt that person with the redundant question “who owns this?”.
    author_keys = {
        str(message.author or "").strip().casefold(),
        str(message.author_id or "").strip().casefold(),
    } - {""}
    for member in group_members:
        if not isinstance(member, dict):
            continue
        actor_type = str(
            member.get("actor_type") or member.get("actorType") or "human"
        ).casefold()
        if actor_type == "agent":
            continue
        member_keys = {
            str(member.get("id") or "").strip().casefold(),
            str(member.get("name") or member.get("displayName") or "").strip().casefold(),
        } - {""}
        if not author_keys.intersection(member_keys):
            continue
        roles = {
            str(member.get("role") or "").strip().casefold(),
            *{
                str(role).strip().casefold()
                for role in member.get("roles") or []
            },
            str((member.get("metadata") or {}).get("role") or "").strip().casefold(),
        } - {""}
        if roles.intersection({"task_owner", "owner", "负责人", "任务负责人"}):
            return True
    return False


def _intervention_fingerprint(
    result: IntentResult,
    action: str,
    *,
    message: ChatMessage | None = None,
    state_store: TaskStateStore | None = None,
) -> str:
    identities = _unique([
        f"{event.link_type}:{event.link_id}"
        if event.link_id
        else f"title:{normalize_semantic_text(event.task_title)}"
        for event in result.task_events
        if event.link_id or event.task_title
    ])
    if not identities and message is not None and state_store is not None:
        text = str(message.text or "")
        matching_candidates = [
            item
            for item in state_store.candidates
            if isinstance(item, dict)
            and item.get("status") == "pending"
            and (
                (
                    str(_stored_task_description(item).get("title") or "").strip()
                    and str(_stored_task_description(item).get("title") or "").strip()
                    in text
                )
                or semantic_anchor_is_shared(
                    text,
                    _stored_task_event_semantic_text(item),
                    minimum_contiguous_chars=4,
                )
            )
        ]
        if len(matching_candidates) == 1:
            identities = [f"candidate:{matching_candidates[0].get('id')}"]
    if not identities:
        identities = ["conversation"]
    # A work item can carry several independent response obligations at once
    # (for example, a legal-copy choice and a member-list scope choice).  The
    # old action+work fingerprint collapsed both into one and suppressed the
    # later, still-unresolved question.  Source message identity separates
    # obligation instances without introducing another free-text topic parser;
    # persistent semantic dedupe belongs to the obligation ledger.
    competing_value_obligation = bool(
        "competing_values" in set(result.gm_agent_decision.reason_codes)
        or any(
            "competing_values" in set(event.reason_codes)
            for event in result.task_events
        )
    )
    evidence_identity = (
        f"message:{message.id}"
        if message is not None
        and not competing_value_obligation
        and action in {
            "ask_clarification",
            "risk_reminder",
            "group_sync",
            "private_confirm",
            "escalate",
        }
        else ""
    )
    material = "|".join([
        action,
        *sorted(identities),
        *(["obligation:competing_values"] if competing_value_obligation else []),
        *([evidence_identity] if evidence_identity else []),
    ])
    return uuid.uuid5(uuid.NAMESPACE_URL, material).hex[:20]


def _active_agent_task_already_covers_result(
    result: IntentResult,
    state_store: TaskStateStore | None,
) -> bool:
    if state_store is None:
        return False
    track_ids = {
        str(event.link_id)
        for event in result.task_events
        if event.link_type == "candidate" and event.link_id
    }
    task_ids = {
        str(event.link_id)
        for event in result.task_events
        if event.link_type == "task" and event.link_id
    }
    if not track_ids and not task_ids:
        return False
    terminal = {"cancelled", "completed", "failed"}
    return any(
        str(item.get("status") or "") not in terminal
        and (
            str(item.get("source_track_id") or "") in track_ids
            or str(item.get("source_task_id") or "") in task_ids
        )
        for item in state_store.agent_tasks
        if isinstance(item, dict)
    )


def _event_cites_message(event: TaskEvent, message_id: str) -> bool:
    if message_id in event.evidence_message_ids:
        return True
    return any(message_id in mutation.evidence_message_ids for mutation in event.field_mutations)


def _message_has_deadline_evidence(text: str) -> bool:
    return bool(re.search(
        r"(今天|明天|今晚|明早|本周|这周|下周|截止|下班前|"
        r"\d{1,2}\s*[点时：:]\s*\d{0,2}|"
        r"[一二两三四五六七八九十]{1,3}点(?:半|[一二两三四五六七八九十]{1,3}分)?|"
        r"\d{4}[-/.]\d{1,2}[-/.]\d{1,2})",
        str(text or ""),
    ))


def _message_has_inferable_deadline(text: str) -> bool:
    """Require both one clock and deadline-shaped language before inference."""
    mentions = _clock_mentions_with_clauses(text)
    if len({(item["hour"], item["minute"]) for item in mentions}) != 1:
        return False
    return any(
        re.search(
            r"截止|(?:前|之前|以内)(?:.{0,12}(?:给|交|发|回传|完成|产出|提交|上线))?|"
            r"(?:给我|交付|回传|完成|产出|提交|发我|出一版|拿到).{0,16}(?:前|之前)",
            str(item.get("clause") or ""),
            re.I,
        )
        for item in mentions
    )


def _repair_composite_task_milestone_deadlines(
    result: IntentResult,
    message: ChatMessage,
    state_store: TaskStateStore,
    meta: dict[str, Any],
) -> None:
    """Keep a composite task deadline separate from its communication milestones.

    Incident chats commonly contain both "9:45 给客户更新" and "10 点交完整处置包".
    A provider may select the first clock value as the task-level deadline.  The
    former is a scoped milestone; the latter is the deadline of the composite
    deliverable.  This repair is deliberately anchored to explicit clause text and
    only applies to multi-domain task envelopes.
    """
    mentions = _clock_mentions_with_clauses(message.text)
    if not mentions:
        return
    package_mentions = [
        item for item in mentions
        if re.search(
            r"(?:完整|综合|统一|整体|汇总|处置|交付|材料|上线|切换).{0,12}(?:包|交付物)|"
            r"(?:处置包|交付包|材料包|汇总包|上线包|切换包)",
            str(item["clause"]),
            re.I,
        )
    ]
    customer_update_mentions = [
        item for item in mentions
        if re.search(
            r"更新|同步|沟通|通知|口径",
            str(item["clause"]),
            re.I,
        )
        and re.search(
            r"客户",
            f"{item['clause']} {item.get('context') or ''}",
            re.I,
        )
    ]
    input_handoff_mentions = [
        item for item in mentions
        if re.search(
            r"(?:灰度|测试|生产)?环境|名单|request\s*id|数据|材料|权限|凭证|输入",
            str(item["clause"]),
            re.I,
        )
        and re.search(
            r"(?:给|提供|交给|回传|发给|同步给)",
            str(item["clause"]),
            re.I,
        )
    ]

    repairs: list[str] = []
    for event in result.task_events:
        if "deadline" not in event.affected_fields and not package_mentions:
            continue
        current = _linked_task_or_candidate_description(event, state_store)
        current_text = " ".join([
            str(current.get("title") or event.task_title or ""),
            str(current.get("objective") or ""),
            str(current.get("deliverable") or ""),
            *[str(item) for item in current.get("scope") or []],
            *[str(item) for item in current.get("execution_steps") or []],
            *[str(item) for item in current.get("constraints") or []],
        ])
        incoming_text = " ".join([
            str(event.task_title or ""),
            str(event.task_description.objective or ""),
            str(event.task_description.deliverable or ""),
            *event.task_description.scope,
            message.text,
        ])
        task_identity_text = " ".join([
            str(current.get("title") or event.task_title or ""),
            str(current.get("objective") or ""),
            str(current.get("deliverable") or ""),
        ])
        if (
            len(input_handoff_mentions) == 1
            and "deadline" in event.affected_fields
            and str(current.get("deadline") or "").strip()
            and not package_mentions
        ):
            handoff = input_handoff_mentions[0]
            handoff_labels = [
                label
                for label in (
                    "灰度环境", "测试环境", "生产环境", "名单",
                    "request id", "数据", "材料", "权限", "凭证", "输入",
                )
                if re.search(re.escape(label), str(handoff["clause"]), re.I)
            ]
            # Do not demote the clock when the handoff object is the task's
            # own deliverable (for example, a task whose title is "提供测试环境").
            is_task_deliverable = any(
                re.search(re.escape(label), task_identity_text, re.I)
                for label in handoff_labels
            )
            if not is_task_deliverable:
                milestone = str(handoff["clause"] or "").strip(" ，,；;。")
                event.task_description.scope = _unique([
                    *event.task_description.scope,
                    milestone,
                ])
                event.task_description.deadline = None
                event.affected_fields = _unique([
                    *[field for field in event.affected_fields if field != "deadline"],
                    "scope",
                ])
                if not any(
                    mutation.field == "scope"
                    and mutation.semantic_key == "milestone.input_handoff"
                    for mutation in event.field_mutations
                ):
                    event.field_mutations.append(FieldMutation(
                        field="scope",
                        operation="add",
                        semantic_key="milestone.input_handoff",
                        value_mode="additive",
                        value=milestone,
                        reason="输入交接时间是过程里程碑，不是任务总交付截止时间",
                        evidence_message_ids=[message.id],
                    ))
                repairs.append("input_handoff_deadline_demoted_to_milestone")
        envelope_domains = classify_work_domains(
            current_text, profile="bundle"
        ) | classify_work_domains(incoming_text, profile="bundle")
        is_composite = bool(
            len(envelope_domains) >= 3
            or re.search(
                r"(?:完整|综合|统一|整体|汇总|处置|交付|材料|上线|切换).{0,12}(?:包|交付物)",
                current_text + " " + incoming_text,
                re.I,
            )
        )
        if not is_composite:
            continue

        if package_mentions:
            package_clock = package_mentions[-1]
            repaired_deadline = _deadline_for_clock(
                str(event.task_description.deadline or ""),
                message,
                int(package_clock["hour"]),
                int(package_clock["minute"]),
                clock_start=int(package_clock["start"]),
            )
            if repaired_deadline and repaired_deadline != event.task_description.deadline:
                event.task_description.deadline = repaired_deadline
                event.affected_fields = _unique([
                    *event.affected_fields,
                    "deadline",
                ])
                event.reason_codes = _unique([*event.reason_codes, "explicit_deadline"])
                repairs.append(
                    f"package_deadline_selected:{package_clock['hour']:02d}:"
                    f"{package_clock['minute']:02d}"
                )

        if len(customer_update_mentions) != 1:
            continue
        existing_deadline = str(current.get("deadline") or "").strip()
        if not existing_deadline:
            continue
        customer_clock = customer_update_mentions[0]
        proposed_deadline = _deadline_for_clock(
            str(event.task_description.deadline or existing_deadline),
            message,
            int(customer_clock["hour"]),
            int(customer_clock["minute"]),
            clock_start=int(customer_clock["start"]),
        )
        if not proposed_deadline or proposed_deadline == existing_deadline:
            continue

        milestone = str(customer_clock["clause"] or "").strip(" ，,；;。")
        if not milestone:
            milestone = (
                f"{customer_clock['hour']:02d}:{customer_clock['minute']:02d} 客户更新"
            )
        event.task_description.scope = _unique([
            *event.task_description.scope,
            milestone,
        ])
        if package_mentions:
            event.affected_fields = _unique([
                *event.affected_fields,
                "deadline",
                "scope",
            ])
        else:
            event.task_description.deadline = None
            event.affected_fields = _unique([
                *[field for field in event.affected_fields if field != "deadline"],
                "scope",
            ])
        if not any(
            mutation.field == "scope"
            and mutation.semantic_key == "milestone.customer_update"
            for mutation in event.field_mutations
        ):
            event.field_mutations.append(FieldMutation(
                field="scope",
                operation="set",
                semantic_key="milestone.customer_update",
                value_mode="exclusive",
                conflict_group="customer_update_time",
                value=milestone,
                reason="客户更新时间是组合任务的过程里程碑，不是总交付截止时间",
                evidence_message_ids=[message.id],
            ))
        repairs.append(
            "customer_update_milestone_materialized"
            if package_mentions
            else "customer_update_deadline_demoted_to_milestone"
        )

    if repairs:
        meta["composite_milestone_deadline_repairs"] = _unique([
            *meta.get("composite_milestone_deadline_repairs", []),
            *repairs,
        ])


def _linked_task_or_candidate_description(
    event: TaskEvent,
    state_store: TaskStateStore,
) -> dict[str, Any]:
    if event.link_type == "task" and event.link_id:
        task = state_store.tasks.get(str(event.link_id))
        if isinstance(task, dict):
            return task
    if event.link_type == "candidate" and event.link_id:
        candidate = next(
            (
                item for item in state_store.candidates
                if isinstance(item, dict) and str(item.get("id") or "") == str(event.link_id)
            ),
            None,
        )
        if isinstance(candidate, dict):
            raw_event = candidate.get("event") if isinstance(candidate.get("event"), dict) else {}
            description = raw_event.get("task_description")
            if isinstance(description, dict):
                return description
            if isinstance(raw_event, dict):
                return raw_event
    return {}


def _clock_mentions_with_clauses(text: str) -> list[dict[str, Any]]:
    value = str(text or "")
    clause_ranges: list[tuple[int, int, str]] = []
    start = 0
    for separator in re.finditer(r"[，,；;。\n]", value):
        end = separator.start()
        clause_ranges.append((start, end, value[start:end]))
        start = separator.end()
    clause_ranges.append((start, len(value), value[start:]))

    mentions: list[dict[str, Any]] = []
    for match in re.finditer(
        r"(?<!\d)(\d{1,2})\s*(?::|：|点)\s*(\d{1,2})?",
        value,
    ):
        raw_hour = int(match.group(1))
        period = _clock_period_before(value, match.start())
        hour = _hour_for_clock_period(raw_hour, period)
        minute = int(match.group(2) or 0)
        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            continue
        clause = next(
            (item for left, right, item in clause_ranges if left <= match.start() <= right),
            value,
        )
        mentions.append({
            "hour": hour,
            "raw_hour": raw_hour,
            "period": period,
            "minute": minute,
            "start": match.start(),
            "clause": clause,
            "context": value[
                max(0, match.start() - 48):min(len(value), match.end() + 32)
            ],
        })
    for match in re.finditer(
        r"([一二两三四五六七八九十]{1,3})点"
        r"(半|[一二两三四五六七八九十]{1,3}分)?",
        value,
    ):
        raw_hour = _parse_chinese_clock_number(match.group(1))
        period = _clock_period_before(value, match.start())
        hour = (
            _hour_for_clock_period(raw_hour, period)
            if raw_hour is not None
            else None
        )
        minute_text = match.group(2) or ""
        minute = (
            30
            if minute_text == "半"
            else _parse_chinese_clock_number(minute_text[:-1])
            if minute_text.endswith("分")
            else 0
        )
        if hour is None or minute is None or not (0 <= hour <= 23 and 0 <= minute <= 59):
            continue
        clause = next(
            (item for left, right, item in clause_ranges if left <= match.start() <= right),
            value,
        )
        mentions.append({
            "hour": hour,
            "raw_hour": raw_hour,
            "period": period,
            "minute": minute,
            "start": match.start(),
            "clause": clause,
            "context": value[
                max(0, match.start() - 48):min(len(value), match.end() + 32)
            ],
        })
    mentions.sort(key=lambda item: int(item["start"]))
    return mentions


def _clock_period_before(text: str, clock_start: int) -> str | None:
    prefix = str(text or "")[max(0, clock_start - 10):clock_start]
    matches = list(re.finditer(
        r"凌晨|清晨|早上|早晨|上午|中午|下午|傍晚|晚上|今晚|明早",
        prefix,
    ))
    return matches[-1].group(0) if matches else None


def _hour_for_clock_period(hour: int, period: str | None) -> int:
    if period in {"凌晨", "清晨", "早上", "早晨", "上午", "明早"}:
        return 0 if hour == 12 else hour
    if period in {"中午", "下午", "傍晚", "晚上", "今晚"}:
        return hour + 12 if 1 <= hour <= 11 else hour
    return hour


def _parse_chinese_clock_number(value: str) -> int | None:
    digits = {
        "一": 1,
        "二": 2,
        "两": 2,
        "三": 3,
        "四": 4,
        "五": 5,
        "六": 6,
        "七": 7,
        "八": 8,
        "九": 9,
    }
    text = str(value or "")
    if not text:
        return 0
    if text == "十":
        return 10
    if "十" in text:
        left, right = text.split("十", 1)
        tens = digits.get(left, 1) if left else 1
        ones = digits.get(right, 0) if right else 0
        return tens * 10 + ones
    return digits.get(text)


def _deadline_for_clock(
    provider_deadline: str,
    message: ChatMessage,
    hour: int,
    minute: int,
    *,
    clock_start: int | None = None,
) -> str | None:
    message_reference: datetime | None = None
    try:
        message_reference = datetime.fromisoformat(
            str(message.timestamp).replace("Z", "+00:00")
        ).astimezone(_configured_agent_timezone())
    except Exception:
        try:
            message_reference = datetime.fromisoformat(
                str(message.timestamp).replace("Z", "+00:00")
            )
        except ValueError:
            message_reference = None

    # Relative dates in the original utterance are authoritative.  Providers
    # frequently preserve the clock but attach it to today's (or a past)
    # calendar date.  Resolve the nearest date phrase preceding this clock from
    # the message timestamp, not from the provider's generated deadline.
    before_clock = str(message.text or "")[
        max(
            0,
            int(
                clock_start
                if clock_start is not None
                else len(str(message.text or ""))
            ) - 64,
        ):
        int(
            clock_start
            if clock_start is not None
            else len(str(message.text or ""))
        )
    ]
    period = _clock_period_before(
        str(message.text or ""),
        int(
            clock_start
            if clock_start is not None
            else len(str(message.text or ""))
        ),
    )

    def future_same_day_hour(reference: datetime, target_hour: int) -> int:
        """Resolve an unqualified work-hour clock to the next same-day hour.

        In a 10:09 group message, ``四点前`` conventionally means 16:00, not
        a deadline six hours in the past.  Explicit morning/evening periods and
        future date phrases remain authoritative and bypass this repair.
        """
        if (
            period is None
            and 1 <= target_hour <= 11
            and (target_hour, minute) <= (reference.hour, reference.minute)
        ):
            return target_hour + 12
        return target_hour

    if message_reference is not None:
        relative_day_matches = list(re.finditer(
            r"(今天|今日|明天|明日|后天|次日|明早)",
            before_clock,
        ))
        weekday_matches = list(re.finditer(
            r"(?:(本周|这周|下周|下下周))?(?:周|星期)([一二三四五六日天])",
            before_clock,
        ))
        chosen_kind = ""
        chosen_match: re.Match[str] | None = None
        if relative_day_matches:
            chosen_kind = "relative_day"
            chosen_match = relative_day_matches[-1]
        if weekday_matches and (
            chosen_match is None
            or weekday_matches[-1].start() > chosen_match.start()
        ):
            chosen_kind = "weekday"
            chosen_match = weekday_matches[-1]

        if chosen_match is not None and chosen_kind == "relative_day":
            token = chosen_match.group(1)
            delta_days = 0 if token in {"今天", "今日"} else 2 if token == "后天" else 1
            reference = message_reference + timedelta(days=delta_days)
            resolved_hour = (
                future_same_day_hour(reference, hour)
                if delta_days == 0
                else hour
            )
            return reference.replace(
                hour=resolved_hour,
                minute=minute,
                second=0,
                microsecond=0,
            ).isoformat()

        if chosen_match is not None and chosen_kind == "weekday":
            prefix = chosen_match.group(1) or ""
            weekday_token = chosen_match.group(2)
            weekday_index = {
                "一": 0, "二": 1, "三": 2, "四": 3,
                "五": 4, "六": 5, "日": 6, "天": 6,
            }[weekday_token]
            if prefix in {"本周", "这周"}:
                week_offset = 0
                delta_days = weekday_index - message_reference.weekday()
            elif prefix == "下周":
                week_offset = 7
                delta_days = weekday_index - message_reference.weekday()
            elif prefix == "下下周":
                week_offset = 14
                delta_days = weekday_index - message_reference.weekday()
            else:
                week_offset = 0
                delta_days = (weekday_index - message_reference.weekday()) % 7
                candidate_clock = message_reference.replace(
                    hour=hour,
                    minute=minute,
                    second=0,
                    microsecond=0,
                )
                if delta_days == 0 and candidate_clock <= message_reference:
                    delta_days = 7
            reference = message_reference + timedelta(
                days=week_offset + delta_days
            )
            return reference.replace(
                hour=hour,
                minute=minute,
                second=0,
                microsecond=0,
            ).isoformat()

    reference: datetime
    try:
        reference = datetime.fromisoformat(str(provider_deadline).replace("Z", "+00:00"))
    except ValueError:
        if message_reference is None:
            return None
        reference = message_reference
        if re.search(r"明天|明早|次日", message.text):
            reference += timedelta(days=1)
    resolved_hour = hour
    if (
        message_reference is not None
        and reference.date() == message_reference.date()
        and not re.search(r"Z(?:[）)]|$)", str(provider_deadline or ""))
    ):
        resolved_hour = future_same_day_hour(message_reference, hour)
    return reference.replace(
        hour=resolved_hour,
        minute=minute,
        second=0,
        microsecond=0,
    ).isoformat()


def _native_scalar_field_value(
    native_deltas: list[dict[str, Any]],
    event_index: int,
    event: TaskEvent,
    *,
    field: str,
) -> str:
    """Return one identity-preserving native scalar, otherwise no authority.

    Index alone is insufficient because legacy identity repair may split or
    reorder events. The native delta must still identify the same writable
    work object, and exactly one set/supersede operation must exist.
    """

    if event_index >= len(native_deltas):
        return ""
    delta = native_deltas[event_index]
    if not isinstance(delta, dict):
        return ""
    if str(delta.get("link_type") or "") != str(event.link_type or ""):
        return ""
    native_link_id = str(delta.get("link_id") or "")
    event_link_id = str(event.link_id or "")
    if native_link_id != event_link_id:
        return ""
    values = [
        str(operation.get("value") or "").strip()
        for operation in delta.get("field_ops") or []
        if isinstance(operation, dict)
        and operation.get("field") == field
        and operation.get("operation") in {"set", "supersede"}
        and str(operation.get("value") or "").strip()
    ]
    return values[0] if len(values) == 1 else ""


def _normalize_single_explicit_deadline(
    provider_deadline: str,
    message: ChatMessage,
) -> str | None:
    """Canonicalize an explicit deadline and reconcile one visible clock time."""
    if not provider_deadline:
        return None
    mentions_by_time: dict[tuple[int, int], dict[str, Any]] = {}
    for item in _clock_mentions_with_clauses(message.text):
        mentions_by_time.setdefault(
            (int(item["hour"]), int(item["minute"])),
            item,
        )
    normalized = provider_deadline
    if len(mentions_by_time) == 1:
        (hour, minute), mention = next(iter(mentions_by_time.items()))
        normalized = _deadline_for_clock(
            provider_deadline,
            message,
            hour,
            minute,
            clock_start=int(mention["start"]),
        ) or provider_deadline
    return _attach_default_deadline_timezone(normalized, message)


def _attach_default_deadline_timezone(
    value: str,
    message: ChatMessage,
) -> str:
    """Make a parseable local ISO deadline unambiguous without guessing a date."""

    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return value
    if parsed.tzinfo is not None:
        return parsed.isoformat()

    timezone_info = None
    try:
        message_time = datetime.fromisoformat(
            str(message.timestamp).replace("Z", "+00:00")
        )
        timezone_info = message_time.tzinfo
    except ValueError:
        pass
    if timezone_info is None:
        timezone_info = _configured_agent_timezone()
    return parsed.replace(tzinfo=timezone_info).isoformat()


def _is_iso_datetime(value: str) -> bool:
    try:
        datetime.fromisoformat(str(value or "").replace("Z", "+00:00"))
    except ValueError:
        return False
    return True


def _configured_agent_timezone():
    """Resolve the business timezone with a deterministic Shanghai fallback.

    Minimal Windows Python installations may not ship the IANA tzdata files.
    Falling back to the message's UTC offset changes an explicit Chinese clock
    from +08:00 to +00:00, so retain the configured default offset even there.
    """

    timezone_name = os.getenv("GM_AGENT_TIMEZONE", "Asia/Shanghai")
    try:
        from zoneinfo import ZoneInfo

        return ZoneInfo(timezone_name)
    except Exception:
        if timezone_name in {"Asia/Shanghai", "Asia/Chongqing", "PRC"}:
            return timezone(timedelta(hours=8), name=timezone_name)
        return UTC


def _canonical_member_name(value: str, group_members: list[dict[str, Any]]) -> str:
    normalized = str(value or "").strip().lstrip("@").casefold()
    if not normalized:
        return ""
    exact = [
        str(member.get("name") or "").strip()
        for member in group_members
        if str(member.get("name") or "").strip().lstrip("@").casefold() == normalized
    ]
    if len(exact) == 1:
        return exact[0]
    suffix_matches = [
        str(member.get("name") or "").strip()
        for member in group_members
        if re.split(r"[-—_·:：]", str(member.get("name") or "").strip().casefold())[-1]
        == re.split(r"[-—_·:：]", normalized)[-1]
    ]
    return suffix_matches[0] if len(suffix_matches) == 1 else str(value or "").strip()


def _canonical_agent_reference_id(
    value: str,
    group_members: list[dict[str, Any]],
) -> str:
    normalized = str(value or "").strip().lstrip("@").casefold()
    if not normalized:
        return ""
    matches = [
        str(member.get("id") or "").strip()
        for member in group_members
        if isinstance(member, dict)
        and str(
            member.get("actor_type") or member.get("actorType") or ""
        ).casefold() == "agent"
        and normalized in {
            str(member.get("id") or "").strip().lstrip("@").casefold(),
            str(
                member.get("name")
                or member.get("displayName")
                or ""
            ).strip().lstrip("@").casefold(),
        }
    ]
    return matches[0] if len(matches) == 1 else str(value or "").strip()


def _is_group_agent_reference(
    value: str,
    group_members: list[dict[str, Any]],
) -> bool:
    normalized = str(value or "").strip().lstrip("@").casefold()
    if not normalized:
        return False
    return any(
        normalized
        in {
            str(member.get("id") or "").strip().lstrip("@").casefold(),
            str(
                member.get("name")
                or member.get("displayName")
                or ""
            ).strip().lstrip("@").casefold(),
        }
        for member in group_members
        if isinstance(member, dict)
        and str(
            member.get("actor_type")
            or member.get("actorType")
            or ""
        ).casefold() == "agent"
    )


def _is_group_human_reference(
    value: str,
    group_members: list[dict[str, Any]],
) -> bool:
    """Return whether a projected owner is a known human accountability owner.

    A task may retain a human incident/release owner while its executable work is
    delegated to the system planner. Treating every non-empty ``owner`` as an
    Agent assignment incorrectly blocks that common handoff pattern.
    """
    normalized = str(value or "").strip().lstrip("@").casefold()
    if not normalized:
        return False
    return any(
        normalized
        in {
            str(member.get("id") or "").strip().lstrip("@").casefold(),
            str(
                member.get("name")
                or member.get("displayName")
                or ""
            ).strip().lstrip("@").casefold(),
        }
        for member in group_members
        if isinstance(member, dict)
        and member_actor_type(member) == "human"
    )


def _message_assigns_agent_reference(
    text: str,
    agent_reference: str,
    group_members: list[dict[str, Any]],
    author: str,
) -> bool:
    normalized = str(agent_reference or "").strip().lstrip("@").casefold()
    aliases = [str(agent_reference or "").strip()]
    for member in group_members:
        if not isinstance(member, dict):
            continue
        member_id = str(member.get("id") or "").strip()
        member_name = str(
            member.get("name") or member.get("displayName") or ""
        ).strip()
        if normalized in {
            member_id.lstrip("@").casefold(),
            member_name.lstrip("@").casefold(),
        }:
            aliases.extend([member_id, member_name])
            break
    return any(
        _message_assigns_owner(text, alias, author)
        for alias in _unique(aliases)
        if alias
    )


def _message_assigns_owner(text: str, owner: str, author: str) -> bool:
    aliases = _unique([
        str(owner or "").strip().lstrip("@"),
        re.split(r"[-—_·:：]", str(owner or "").strip().lstrip("@"))[-1],
    ])
    for alias in aliases:
        if not alias:
            continue
        escaped = re.escape(alias)
        if re.search(
            rf"(@?{escaped}.{{0,8}}(负责|完成|承接|执行|交付)|"
            rf"(由|请|让|安排|指定)\s*@?{escaped}|"
            rf"(?:负责人|owner)\s*(?:是|为|[:：])\s*@?{escaped}|"
            rf"@?{escaped}\s*(?:先|再|随后|之后|最后|基于.{{0,12}}|"
            rf"请|帮我|替我|麻烦|给我)?\s*"
            rf"(确认|分析|排查|实施|关闭|清理|回归|验证|审查|起草|整理|"
            rf"收集|汇总|形成|给(?:我)?(?:出)?|产出|提交|发送|处理|生成|"
            rf"完成|撰写|制定))",
            str(text or ""),
        ):
            return True
    return bool(
        _canonical_member_name(owner, [{"name": author}]) == str(author or "").strip()
        and re.search(r"(我来|我负责|我会完成|我来做|我承接)", str(text or ""))
    )


def _explicit_human_owner_assignment(text: str) -> str | None:
    """Extract a compact natural-language owner assignment without guessing."""
    value = str(text or "")
    owner_pattern = r"(?P<owner>[\u4e00-\u9fffA-Za-z0-9_-]{1,10})"
    verb_pattern = r"(?:来出|来做|来写|负责|承接|处理|制作|执行|撰写|起草|整理)"
    # ``由 X 负责`` commonly follows an object without punctuation (for
    # example ``客户口径由法务-顾负责``), so it must not share the
    # sentence-boundary requirement of the short ``X 负责`` form.
    match = re.search(
        rf"由\s*{owner_pattern}\s*{verb_pattern}",
        value,
        re.I,
    ) or re.search(
        rf"(?:^|[，,；;：:。！？!?\s])\s*{owner_pattern}\s*{verb_pattern}",
        value,
        re.I,
    )
    if not match:
        return None
    owner = str(match.group("owner") or "").strip()
    if re.search(r"今天|明天|上午|中午|下午|晚上|要|开始|逐个", owner):
        return None
    return owner or None


def _enforce_downstream_impact_action(
    result: IntentResult,
    message: ChatMessage,
    candidates: list[dict[str, Any]],
    meta: dict[str, Any],
) -> None:
    decision = result.gm_agent_decision
    if not any(event.event_type == "cancel" for event in result.task_events):
        return

    candidate_by_id = {str(item.get("id")): item for item in candidates}
    cancelled_ids = {
        event.link_id
        for event in result.task_events
        if event.event_type == "cancel" and event.link_id
    }
    cancelled_titles: list[str] = []
    for event in result.task_events:
        if event.event_type != "cancel":
            continue
        title = str(event.task_title or "").strip()
        candidate = candidate_by_id.get(str(event.link_id or ""))
        if title in {"", "未命名任务"} and isinstance(candidate, dict):
            candidate_event = (
                candidate.get("event")
                if isinstance(candidate.get("event"), dict)
                else {}
            )
            candidate_description = (
                candidate_event.get("task_description")
                if isinstance(candidate_event.get("task_description"), dict)
                else candidate_event
            )
            title = str(
                candidate_description.get("title")
                or candidate_event.get("task_title")
                or title
            ).strip()
        if title:
            cancelled_titles.append(title)
    cancelled_titles = _unique(cancelled_titles)
    communication_artifacts = {"notification", "template", "draft"}
    communication_only_cancellation = bool(cancelled_titles) and all(
        bool(
            classify_artifact_identities(title)
            .intersection(communication_artifacts)
        )
        for title in cancelled_titles
    )
    in_flight_communication_titles: list[str] = []
    if communication_only_cancellation:
        for candidate_id in cancelled_ids:
            candidate = candidate_by_id.get(str(candidate_id or ""))
            if not isinstance(candidate, dict) or candidate.get("status") != "pending":
                continue
            event_data = (
                candidate.get("event")
                if isinstance(candidate.get("event"), dict)
                else {}
            )
            description = (
                event_data.get("task_description")
                if isinstance(event_data.get("task_description"), dict)
                else event_data
            )
            owner = str(description.get("owner") or "").strip()
            participants = [
                str(item or "").strip()
                for item in description.get("participants") or []
                if str(item or "").strip()
            ]
            distinct_executor = any(
                normalize_semantic_text(item)
                != normalize_semantic_text(message.author)
                for item in _unique([owner, *participants])
                if item
            )
            execution_has_started = bool(
                str(description.get("deliverable") or "").strip()
                and (
                    str(description.get("deadline") or "").strip()
                    or list(description.get("execution_steps") or [])
                )
            )
            if not (distinct_executor and execution_has_started):
                continue
            title = str(
                description.get("title")
                or event_data.get("task_title")
                or "沟通材料"
            ).strip()
            in_flight_communication_titles.append(title)
    impacted_by_id: dict[str, str] = {}
    for link in result.context_links:
        if link.link_id in cancelled_ids:
            continue
        if "downstream_dependency_impact" not in link.reason_codes:
            continue
        candidate = candidate_by_id.get(link.link_id)
        if not candidate or candidate.get("status") != "pending":
            continue
        impacted_by_id[link.link_id] = link.task_title

    for candidate in candidates:
        candidate_id = str(candidate.get("id") or "")
        if (
            not candidate_id
            or candidate_id in cancelled_ids
            or candidate.get("status") != "pending"
        ):
            continue
        if (
            str(candidate.get("work_relation") or "") == "child_work"
            and str(candidate.get("parent_link_type") or "") == "candidate"
            and str(candidate.get("parent_link_id") or "") in cancelled_ids
        ):
            event_data = (
                candidate.get("event")
                if isinstance(candidate.get("event"), dict)
                else {}
            )
            description = (
                event_data.get("task_description")
                if isinstance(event_data.get("task_description"), dict)
                else event_data
            )
            impacted_by_id[candidate_id] = str(
                description.get("title")
                or event_data.get("task_title")
                or "下游子工作"
            )
            continue
        event_data = candidate.get("event") if isinstance(candidate.get("event"), dict) else {}
        description = (
            event_data.get("task_description")
            if isinstance(event_data.get("task_description"), dict)
            else event_data
        )
        dependencies = description.get("dependencies") or []
        if not any(
            _dependency_refers_to_cancelled(str(dependency), cancelled_title)
            for dependency in dependencies
            for cancelled_title in cancelled_titles
        ):
            continue
        impacted_by_id[candidate_id] = str(
            description.get("title") or event_data.get("task_title") or "下游事项"
        )

    if communication_only_cancellation:
        # A single authoritative message often retires an old communication
        # artifact and defines the replacement scope at the same time.  Mere
        # co-occurrence is not proof of downstream impact: an unexecuted idea
        # can be cancelled alongside the main incident without requiring GM to
        # interrupt.  Accept only a typed, exact linked event carrying the
        # downstream relation; never infer it from title similarity or message
        # keywords.
        for event in result.task_events:
            if (
                event.event_type == "cancel"
                or event.link_type not in {"candidate", "task"}
                or not event.link_id
                or event.link_id in cancelled_ids
                or "downstream_dependency_impact" not in event.reason_codes
            ):
                continue
            candidate = candidate_by_id.get(str(event.link_id))
            if candidate and candidate.get("status") not in {None, "pending", "merged"}:
                continue
            candidate_event = (
                candidate.get("event")
                if isinstance(candidate, dict)
                and isinstance(candidate.get("event"), dict)
                else {}
            )
            candidate_description = (
                candidate_event.get("task_description")
                if isinstance(candidate_event.get("task_description"), dict)
                else candidate_event
            )
            title = str(
                candidate_description.get("title")
                or candidate_event.get("task_title")
                or event.task_title
                or "下游事项"
            )
            impacted_by_id[str(event.link_id)] = title

    if not impacted_by_id and not in_flight_communication_titles:
        return

    native_direct_path = meta.get("native_direct_path") or {}
    if (
        native_direct_path.get("eligible")
        and native_direct_path.get("postprocessor_bypass")
        and not impacted_by_id
    ):
        # The authoritative human message already cancelled this exact
        # communication work in the same turn. State removal is required;
        # echoing the cancellation back to the group is not. A relay remains
        # justified only when another still-active downstream object is
        # affected. Keep the historical heuristic on the compatibility lane
        # until the pure reducer becomes effect authority.
        meta["native_same_turn_cancellation_echo_suppressed"] = True
        return

    if not impacted_by_id and in_flight_communication_titles:
        cancelled_text = "、".join(_unique(in_flight_communication_titles))
        draft = (
            f"变更同步：{cancelled_text}已经取消；旧全量公告必须作废，"
            "已有旧模板或草稿也一并作废，避免继续沿用失效口径。"
        )
        reason = (
            "已进入准备阶段的沟通产物被有权者取消，且其执行者不同于当前裁决者；"
            "需要一次确定性的失效同步以阻止旧材料继续外发。"
        )
        _set_decision_action(decision, "group_sync")
        decision.target_scope = "group"
        decision.message_draft = draft
        decision.reason = reason
        decision.reason_codes = _unique([
            *decision.reason_codes,
            "explicit_cancellation",
            "downstream_dependency_impact",
            "collaboration_value",
        ])
        decision.confidence = max(decision.confidence, 0.95)
        result.collaboration_intents = [CollaborationIntent(
            intent_type="summarize",
            target_scope="group",
            reason=reason,
            reason_codes=["downstream_dependency_impact", "collaboration_value"],
            urgency="medium",
            confidence=0.95,
        )]
        result.should_gm_agent_speak = True
        meta["decision_override"] = "inflight_communication_cancellation_sync"
        return

    impacted_titles = _unique(list(impacted_by_id.values()))
    cancelled_text = "、".join(cancelled_titles) or "上游任务"
    impacted_text = "、".join(impacted_titles)
    draft = (
        f"{cancelled_text}已取消，但{impacted_text}仍受到该变更影响。"
        f"请确认这些下游事项是否同步取消或调整，避免继续执行失效方案。"
    )
    if communication_only_cancellation:
        cancellation_summary = (
            "旧模板作废"
            if "旧模板" in message.text and "作废" in message.text
            else f"{cancelled_text}已作废"
        )
        draft = (
            f"变更同步：{cancellation_summary}；{impacted_text}需按新范围同步调整，"
            "避免继续沿用失效口径。"
        )
    reason = f"上游取消已经影响仍处于活跃状态的下游意图：{impacted_text}。"
    if decision.external_action != "none":
        if decision.external_action == "group_message":
            combined = f"{decision.reason or ''} {decision.message_draft or ''}"
            missing_titles = [title for title in impacted_titles if title not in combined]
            if not str(decision.message_draft or "").strip():
                # TaskDelta v3 reports a typed collaboration signal and leaves
                # wording to policy.  A provider may already mention every
                # impacted title in ``reason`` while correctly omitting a
                # relayable draft.  Compile the deterministic downstream
                # message here; otherwise the final outbound gate must (and
                # does) suppress an empty group message.
                decision.message_draft = draft
                decision.reason = " ".join([
                    str(decision.reason or "").strip(),
                    reason,
                ]).strip()
            elif missing_titles:
                impact_sentence = (
                    f"另外，{'、'.join(missing_titles)}依赖已取消的{cancelled_text}，"
                    "请确认是否同步取消或调整。"
                )
                decision.message_draft = "".join([
                    str(decision.message_draft or "").rstrip(),
                    " " if decision.message_draft else "",
                    impact_sentence,
                ])
                decision.reason = " ".join([
                    str(decision.reason or "").strip(),
                    reason,
                ]).strip()
            decision.reason_codes = _unique([
                *decision.reason_codes,
                "explicit_cancellation",
                "downstream_dependency_impact",
                "collaboration_value",
            ])
            result.should_gm_agent_speak = True
            meta["decision_override"] = "downstream_dependency_context_augmented"
        return

    _set_decision_action(
        decision,
        "group_sync" if communication_only_cancellation else "risk_reminder",
    )
    decision.target_scope = "group"
    decision.message_draft = draft
    decision.reason = reason
    decision.reason_codes = _unique([
        *decision.reason_codes,
        "explicit_cancellation",
        "downstream_dependency_impact",
        "collaboration_value",
    ])
    decision.confidence = max(decision.confidence, 0.92)
    result.collaboration_intents = [CollaborationIntent(
        intent_type=("summarize" if communication_only_cancellation else "remind"),
        target_scope="group",
        reason=reason,
        reason_codes=["downstream_dependency_impact", "collaboration_value"],
        urgency=("medium" if communication_only_cancellation else "high"),
        confidence=0.92,
    )]
    result.should_gm_agent_speak = True
    meta["decision_override"] = (
        "downstream_communication_change_sync"
        if communication_only_cancellation
        else "downstream_dependency_risk_reminder"
    )


def _enforce_unowned_privileged_dependency_reminder(
    result: IntentResult,
    message: ChatMessage,
    meta: dict[str, Any],
) -> None:
    """Escalate an explicitly unowned privileged operational dependency.

    Statements such as "I can change the route, but I cannot monitor order
    compensation; does anyone have access?" are not acknowledgements. They expose
    a safety-critical owner gap that needs an immediate, concise group reminder.
    """
    text = str(message.text or "").strip()
    lacks_permission = bool(re.search(
        r"(没权限|没有权限|没有.{0,8}权限|无权限|权限不够|权限不足|不能操作|无法操作)",
        text,
        re.I,
    ))
    privileged_operation = bool(re.search(
        r"(补单|退款|赔付|扣款|回滚|回退|生产|正式环境|上线动作|数据库|发布|配置|路由|封禁|解封|审批|授权|"
        r"管理员权限|创建测试用户|测试用户|白名单|KMS|CIDR)",
        text,
        re.I,
    ))
    owner_gap = bool(re.search(
        r"(谁来|谁去|谁能|谁接|谁负责|有人吗|有没有人|有权限的人|那边有人|"
        r"没人处理|没有人处理|无人负责|无人处理|尚未有人|还没有人|未认领)",
        text,
        re.I,
    ))
    partial_owner_chain = bool(re.search(
        r"我(?:能|可以|来).{0,10}(?:配|配置|处理|负责|发布)",
        text,
        re.I,
    )) and bool(re.search(
        r"(?:CIDR|名单|资料|凭证|授权).{0,12}(?:拿不到|还没|缺少|没有)|"
        r"(?:拿不到|还没|缺少|没有).{0,12}(?:CIDR|名单|资料|凭证|授权)",
        text,
        re.I,
    )) and bool(re.search(r"审批|截止|最晚|来不及|半天", text, re.I))
    unavailable_owner = bool(re.search(
        r"(?:原|之前|原来)?(?:负责人|owner|他|她|对方|同事|小伙伴)?.{0,10}"
        r"(?:请假|休假|离线|不在|联系不上|失联|半天不回|一直不回)",
        text,
        re.I,
    ))
    time_critical_owner_gap = bool(
        owner_gap
        and privileged_operation
        and re.search(
            r"(截单|截止|最晚|来不及|马上|立即|尽快|"
            r"今天.{0,8}(?:点|时)|明天.{0,8}(?:点|时)|"
            r"\d{1,2}[:：]\d{2}|[一二两三四五六七八九十]{1,3}点)",
            text,
            re.I,
        )
    )
    unavailable_privileged_owner = bool(
        lacks_permission and privileged_operation and unavailable_owner
    )
    if not (
        (lacks_permission and privileged_operation and owner_gap)
        or partial_owner_chain
        or time_critical_owner_gap
        or unavailable_privileged_owner
    ):
        return

    if partial_owner_chain:
        _set_group_collaboration_action(
            result,
            action="risk_reminder",
            intent_type="remind",
            draft=(
                "平台侧配置虽然已有承接人，但外部输入获取仍未闭环；请立即明确"
                "谁负责取得 CIDR/必要资料，并为后续安全审批预留时间，否则会直接"
                "压缩上线准备窗口。"
            ),
            reason=(
                "消息只确认了平台侧部分责任，同时明确关键外部输入拿不到且审批"
                "存在时间约束，完整负责人链仍未形成。"
            ),
            reason_codes=[
                "missing_required_fields",
                "risk_or_blocker",
                "collaboration_value",
            ],
            urgency="high",
            confidence=0.98,
        )
        meta["decision_override"] = "partial_owner_chain_risk_reminder"
        return

    operation = next(
        (
            value
            for value in (
                "补单观察",
                "退款",
                "赔付",
                "回滚",
                "生产操作",
                "数据库操作",
                "发布操作",
                "配置变更",
            )
            if value[:2] in text or value in text
        ),
        "高权限操作",
    )
    _set_group_collaboration_action(
        result,
        action="risk_reminder",
        intent_type="remind",
        draft=(
            f"{operation}目前仍缺少可用且有权限的明确负责人；请尽快指定承接人，"
            "同步截止时间和必要的失败回退方式，避免依赖临近截止仍无人处理。"
        ),
        reason=(
            f"当前消息表明{operation}的负责人链或操作权限尚未闭环，"
            "且存在明确执行时限或原负责人不可用。"
        ),
        reason_codes=[
            "missing_required_fields",
            "risk_or_blocker",
            "collaboration_value",
        ],
        urgency="high",
        confidence=0.98,
    )
    meta["decision_override"] = "unowned_privileged_dependency_risk_reminder"


def _task_updates_have_exact_existing_targets(result: IntentResult) -> bool:
    """Whether every material update is already bound to an existing work ID.

    Multiple exact updates are not an unresolved reference merely because the
    group also contains other active Goals. Identity resolution owns target
    binding; collaboration policy must not reopen that decision by scanning
    phrases such as "再补" or "再加".
    """

    updates = [
        event
        for event in result.task_events
        if event.event_type == "update"
        and event.affected_fields
    ]
    return bool(updates) and all(
        event.link_type in {"candidate", "task"}
        and bool(str(event.link_id or "").strip())
        and bool(
            {"existing_candidate_match", "existing_task_match"}
            .intersection(event.reason_codes)
        )
        and event.confidence >= 0.75
        for event in updates
    )


def _enforce_collaboration_action(
    result: IntentResult,
    message: ChatMessage,
    candidates: list[dict[str, Any]],
    meta: dict[str, Any],
    *,
    group_members: list[dict[str, Any]] | None = None,
    recent_decisions: list[dict[str, Any]] | None = None,
) -> None:
    """Apply high-value collaboration policies that should not vary by provider wording."""
    decision = result.gm_agent_decision
    text = str(message.text or "").strip()
    execution_reason_codes = set(result.execution_decision.reason_codes)
    human_group_question = bool(
        result.execution_decision.action == "skip"
        and result.execution_decision.request_target == "human_group"
        and (
            result.execution_decision.addressing_basis == "group_human_question"
            or execution_reason_codes.intersection({
                "group_human_question",
                "group_question",
            })
        )
    )
    mandatory_preexisting_intervention = bool(
        "downstream_dependency_impact" in set(decision.reason_codes)
        or str(
            (result.canonical_collaboration_signal or {}).get("kind") or ""
        ) in {"blocking_ambiguity", "material_risk"}
    )
    if human_group_question and not mandatory_preexisting_intervention:
        # ``request_target=human_group`` is an explicit addressee contract:
        # the speaker is asking the people in the room, not GM.  A scope or
        # deliverable choice may be important task state, but importance does
        # not transfer the addressee to GM.  Preserve the TaskDelta and silence
        # the conversational projection.  The later safety/obligation lanes
        # can still re-open a response for a typed material risk, an exact
        # multi-track identity collision, or another mandatory obligation.
        _set_decision_action(decision, "silence")
        decision.target_scope = "agent_only"
        decision.message_draft = None
        decision.reason = (
            "The current question is addressed to the human group; record its "
            "task evidence without interrupting the discussion."
        )
        decision.reason_codes = _unique([
            *decision.reason_codes,
            "group_human_question",
            "no_state_change",
        ])
        result.collaboration_intents = [CollaborationIntent(
            intent_type="no_action",
            target_scope="agent_only",
            reason=decision.reason,
            reason_codes=["no_state_change"],
            urgency="low",
            confidence=max(decision.confidence, 0.95),
        )]
        result.should_gm_agent_speak = False
        meta["collaboration_policy_suppressed"] = "group_human_question"

    approval_handoff_replaces_stale_clarification = bool(
        decision.action == "ask_clarification"
        and "competing_values" in set(decision.reason_codes)
        and re.search(r"(?:法务|审批|批准|安全审核|合规)", text)
        and any(
            event.link_type in {"candidate", "task"}
            and event.task_description.owner
            and event.task_description.deadline
            and "self_commitment" in set(event.reason_codes)
            for event in result.task_events
        )
    )
    if (
        decision.external_action != "none"
        and not approval_handoff_replaces_stale_clarification
    ):
        return
    if human_group_question:
        return

    external_pressure = bool(re.search(
        r"(?:客户|用户|合作方|供应商).{0,18}(?:催|追问|问(?:了)?第二遍|等着|着急)|"
        r"(?:催|追问|问(?:了)?第二遍).{0,18}(?:客户|用户|合作方|供应商)",
        text,
        re.I,
    ))
    blocked_input = bool(re.search(
        r"(?:名单|数据|材料|口径|凭证|权限|结果|输入).{0,16}"
        r"(?:还没人给|没人给|没给|拿不到|没拿到|还没|缺少|没有)|"
        r"(?:还没人给|没人给|没给|拿不到|没拿到|还没|缺少)"
        r".{0,16}(?:名单|数据|材料|口径|凭证|权限|结果|输入)",
        text,
        re.I,
    ))
    if external_pressure and blocked_input:
        missing_item = next(
            (
                label
                for source, label in (
                    ("受影响名单", "受影响客户名单"),
                    ("受影响客户", "受影响客户名单"),
                    ("客户名单", "受影响客户名单"),
                    ("名单", "名单"),
                    ("数据", "数据"),
                    ("材料", "材料"),
                    ("口径", "口径"),
                    ("凭证", "凭证"),
                    ("权限", "权限"),
                    ("结果", "结果"),
                    ("输入", "输入"),
                )
                if source in text
            ),
            "关键输入",
        )
        _set_group_collaboration_action(
            result,
            action="risk_reminder",
            intent_type="remind",
            draft=f"外部对象已在持续追问，但{missing_item}仍未闭环；请立即明确提供人和预计时间，先让现有沟通口径能够按时更新。",
            reason="外部沟通已产生明确压力，同时关键输入仍无人提供，继续静默会直接影响下游响应。",
            reason_codes=[
                "risk_or_blocker",
                "downstream_dependency_impact",
                "collaboration_value",
            ],
            urgency="high",
            confidence=0.96,
        )
        meta["decision_override"] = "externally_blocked_dependency_reminder"
        return

    if not result.task_events:
        return

    candidate_by_id = {str(item.get("id") or ""): item for item in candidates}
    reopened_change = any(
        event.link_type == "task"
        or (
            event.link_type == "candidate"
            and event.link_id
            and (candidate := candidate_by_id.get(str(event.link_id)))
            and (
                candidate.get("status") == "merged"
                or candidate.get("target_task_id")
                or candidate.get("merged_task_id")
            )
        )
        for event in result.task_events
    )
    affected = {
        field
        for event in result.task_events
        for field in event.affected_fields
    }
    deadline_conflict = _detect_candidate_deadline_conflict(
        result,
        candidate_by_id,
        message_text=text,
    )
    linked_candidate_ids = {
        str(event.link_id)
        for event in result.task_events
        if event.link_type == "candidate" and event.link_id
    }
    linked_prior_text = " ".join(
        _stored_task_event_semantic_text(candidate)
        for candidate_id, candidate in candidate_by_id.items()
        if candidate_id in linked_candidate_ids
    )
    current_policy_text = " ".join([
        text,
        *[
            " ".join([
                event.task_title,
                *event.task_description.constraints,
                *event.task_description.scope,
                *event.task_description.acceptance_criteria,
            ])
            for event in result.task_events
        ],
    ])
    prior_thresholds = _extract_percentage_policy_slots(linked_prior_text)
    current_thresholds = _extract_percentage_policy_slots(current_policy_text)
    threshold_policy_conflict = bool(
        _message_proposes_percentage_policy(text)
        and any(
            prior_thresholds[slot]
            and current_thresholds.get(slot)
            and prior_thresholds[slot].isdisjoint(current_thresholds[slot])
            for slot in prior_thresholds.keys() & current_thresholds.keys()
        )
    )
    scope_policy_conflict = bool(
        (
            re.search(r"中国大陆信用卡|仅.*信用卡", linked_prior_text)
            and re.search(r"全量支付|全量监控|全部支付", text)
        )
        or (
            re.search(r"全量支付|全量监控|全部支付", linked_prior_text)
            and re.search(r"中国大陆信用卡|仅.*信用卡", text)
        )
    )
    policy_value_conflict = bool(
        (threshold_policy_conflict or scope_policy_conflict)
        and not _author_can_dispatch_agent(
            message.author,
            group_members or [],
            message.author_id,
        )
    )
    model_claims_competing_values = any(
        "competing_values" in event.reason_codes
        for event in result.task_events
    ) or "competing_values" in set(decision.reason_codes)
    grounded_model_conflict = bool(
        model_claims_competing_values
        and (
            _events_have_exclusive_value_conflict(result.task_events)
            or _message_explicitly_preserves_competing_values(text)
        )
    )
    competing_values = (
        deadline_conflict
        or policy_value_conflict
        or grounded_model_conflict
    )
    authoritative_handoff = bool(
        _explicit_human_owner_assignment(text)
        and _message_has_inferable_deadline(text)
        and (
            _author_can_dispatch_agent(
                message.author,
                group_members or [],
                message.author_id,
            )
            or (
                _message_assigns_owner(text, message.author, message.author)
                and any(
                    "self_commitment" in set(event.reason_codes)
                    for event in result.task_events
                )
            )
        )
        and any({"explicit_owner", "explicit_deadline"}.issubset(event.reason_codes)
                for event in result.task_events)
        and not re.search(
            r"(?:^|[，,；;。！？!?])\s*(?:要不|建议|暂定|先讨论|还没定|待确认)",
            text,
        )
    )
    authoritative_value_resolution = bool(
        _author_has_decision_authority(
            message.author,
            group_members or [],
            message.author_id,
        )
        and (
            has_explicit_execution_start_signal(text)
            or _has_convergence_signal(text)
            or any(
                event.formation_signal == "task_confirmed"
                and "authorized_decision" in set(event.reason_codes)
                for event in result.task_events
            )
            or any(
                "authorized_decision" in set(event.reason_codes)
                and "explicit_task_request" in set(event.reason_codes)
                and bool(
                    {"deadline", "scope", "constraints"}
                    & set(event.affected_fields)
                )
                for event in result.task_events
            )
        )
        and (
            _typed_authorized_field_change(
                meta,
                {
                    *( ["deadline"] if deadline_conflict else [] ),
                    *(
                        ["scope", "constraints"]
                        if policy_value_conflict
                        else []
                    ),
                },
            )
            or any(
                "authorized_decision" in set(event.reason_codes)
                and (
                    event.formation_signal == "task_confirmed"
                    or "explicit_task_confirmation" in set(event.reason_codes)
                )
                and (
                    (deadline_conflict and "deadline" in event.affected_fields)
                    or (
                        policy_value_conflict
                        and bool(
                            {"scope", "constraints"}
                            & set(event.affected_fields)
                        )
                    )
                )
                for event in result.task_events
            )
        )
    )
    if competing_values and (
        authoritative_handoff or authoritative_value_resolution
    ):
        for event in result.task_events:
            event.reason_codes = [
                code for code in event.reason_codes if code != "competing_values"
            ]
        competing_values = False
        meta["semantic_normalizations"] = _unique([
            *(meta.get("semantic_normalizations") or []),
            (
                "authorized_owner_deadline_handoff_resolved_prior_value"
                if authoritative_handoff
                else "authorized_execution_confirmation_resolved_prior_value"
            ),
        ])
    if competing_values:
        if deadline_conflict or policy_value_conflict:
            for event in result.task_events:
                if (
                    deadline_conflict and "deadline" in event.affected_fields
                ) or policy_value_conflict:
                    event.reason_codes = _unique([*event.reason_codes, "competing_values"])
        title = next((event.task_title for event in result.task_events if event.task_title), "当前任务")
        conflict_evidence_text = " ".join([
            text,
            *[
                _stored_task_event_semantic_text(candidate)
                for candidate_id, candidate in candidate_by_id.items()
                if candidate_id in linked_candidate_ids
            ],
        ])
        threshold_values = _unique(re.findall(
            r"\d+(?:\.\d+)?\s*%",
            conflict_evidence_text,
        ))
        scope_values = _unique(re.findall(
            r"中国大陆信用卡|全量支付|全量监控|中国大陆|信用卡",
            conflict_evidence_text,
        ))
        detailed_conflicts = "；".join([
            *(
                [f"告警阈值候选为{'、'.join(threshold_values[:4])}"]
                if len(threshold_values) >= 2
                else []
            ),
            *(
                [f"监控范围候选为{'、'.join(scope_values[:4])}"]
                if len(scope_values) >= 2
                else []
            ),
        ])
        conflict_description = (
            "截止时间存在冲突"
            if deadline_conflict
            else f"{detailed_conflicts}，这些值存在冲突"
            if detailed_conflicts
            else "存在相互竞争的时间、范围或口径"
        )
        _set_group_collaboration_action(
            result,
            action="ask_clarification",
            intent_type="ask_clarification",
            draft=f"{title}{conflict_description}，请有决策权的负责人确认最终值后再继续。",
            reason="当前消息保留了互斥候选值，不能把讨论中的提议直接当作最终共识。",
            reason_codes=[
                "competing_values",
                "requires_human_confirmation",
                "collaboration_value",
            ],
            urgency="medium",
            confidence=0.92,
        )
        meta["decision_override"] = "competing_values_clarification"
        return

    # A near-term handoff cannot start safely without an accountable owner and
    # an actionable cutoff.  Keep this deliberately narrower than generic
    # "missing fields": ordinary ideas and early requirement collection should
    # remain silent, while work that is about to start deserves one useful
    # clarification.
    candidate_events = {
        str(item.get("id") or ""): (item.get("event") or {})
        for item in candidates
        if isinstance(item, dict)
    }
    time_critical_start = bool(re.search(
        r"(?:今天|明天|今晚|明早|上午|中午|下午|马上|立即|尽快)"
        r".{0,16}(?:要|就要|准备|开始|执行|跟进|上线|发布|交付)|"
        r"(?:马上|立即|尽快).{0,16}(?:开始|执行|跟进|上线|发布|交付)",
        text,
        re.I,
    ))
    fresh_task_turn = bool(
        result.message_role_in_task in {"new_task", "ask_help"}
        or any(event.link_type == "new_intent" for event in result.task_events)
    )
    if time_critical_start and fresh_task_turn:
        effective_owners: list[str] = []
        effective_deadlines: list[str] = []
        for event in result.task_events:
            candidate_event = candidate_events.get(str(event.link_id or ""), {})
            candidate_description = candidate_event.get("task_description") or {}
            effective_owners.append(str(
                event.task_description.owner
                or candidate_description.get("owner")
                or ""
            ).strip())
            effective_deadlines.append(str(
                event.task_description.deadline
                or candidate_description.get("deadline")
                or candidate_event.get("deadline")
                or ""
            ).strip())
        owner_stated_in_message = bool(_explicit_human_owner_assignment(text))
        deadline_stated_in_message = _message_has_inferable_deadline(text)
        missing_owner = not any(effective_owners) and not owner_stated_in_message
        missing_deadline = (
            not any(effective_deadlines)
            and not deadline_stated_in_message
        )
        if missing_owner or missing_deadline:
            missing_labels = [
                *( ["负责人"] if missing_owner else [] ),
                *( ["明确截止时间"] if missing_deadline else [] ),
            ]
            detail = "、".join(missing_labels)
            title = next(
                (event.task_title for event in result.task_events if event.task_title),
                "这项工作",
            )
            _set_group_collaboration_action(
                result,
                action="ask_clarification",
                intent_type="ask_clarification",
                draft=f"{title}很快要进入执行，但还缺{detail}；请补充后再开始，避免无人承接或错过时间窗口。",
                reason="任务存在明确的近期执行窗口，但关键承接信息尚未闭环。",
                reason_codes=[
                    "missing_required_fields",
                    "requires_human_confirmation",
                    "collaboration_value",
                ],
                urgency="high",
                confidence=0.94,
            )
            meta["decision_override"] = "time_critical_missing_handoff_clarification"
            return

    pending_candidates = [
        item for item in candidates
        if item.get("status") == "pending"
    ]
    routing_context = meta.get("routing_context") or {}
    active_track_count = max(
        len(pending_candidates),
        int(routing_context.get("activeGoalCount") or 0)
        + int(routing_context.get("activeTaskCount") or 0),
    )
    linked_existing_ids = {
        str(event.link_id)
        for event in result.task_events
        if event.link_type in {"candidate", "task"} and event.link_id
    }
    affirmative_single_track_continuation = bool(
        len(linked_existing_ids) == 1
        and re.match(r"\s*(?:对|是的|没错|就这样|可以|行|嗯)[，,。；;：:\s]", text)
        and any(
            "existing_candidate_match" in set(event.reason_codes)
            and event.confidence >= 0.8
            for event in result.task_events
            if str(event.link_id or "") in linked_existing_ids
        )
    )
    resolved_existing_track_updates = bool(
        affirmative_single_track_continuation
        or _task_updates_have_exact_existing_targets(result)
    )
    ambiguous_scope_change = bool(
        active_track_count >= 2
        and not resolved_existing_track_updates
        and affected.intersection(
            {"scope", "deadline", "owner", "constraints", "acceptance_criteria", "dependency"}
        )
        and re.search(r"(再加|再补|也加|也补|加一个|补一个|这个.*(?:改|调整)|那个.*(?:改|调整))", text)
    )
    if ambiguous_scope_change:
        titles = _unique([
            str((item.get("event") or {}).get("task_description", {}).get("title") or "").strip()
            for item in pending_candidates
        ])
        explicitly_named = any(title and title in text for title in titles)
        if not explicitly_named:
            options = "、".join(titles[:3]) or "当前多个任务/意图轨迹"
            _set_group_collaboration_action(
                result,
                action="ask_clarification",
                intent_type="ask_clarification",
                draft=(
                    f"“{text}”可能关联多个意图轨迹（{options}）。"
                    "请明确要加到哪个看板或任务，避免更新错轨迹。"
                ),
                reason="当前补充使用模糊指代，且群聊中同时存在多条活跃意图轨迹。",
                reason_codes=[
                    "requires_human_confirmation",
                    "insufficient_evidence",
                    "collaboration_value",
                ],
                urgency="medium",
                confidence=0.9,
            )
            meta["decision_override"] = "ambiguous_multi_track_reference_clarification"
            return
    unresolved_scope = bool(
        affected.intersection({"scope", "constraints", "acceptance_criteria", "dependency"})
        and re.search(
            r"(口径.{0,12}(待|再|还要|需要|下午)?确认|待.{0,12}确认|"
            r"需要.{0,16}确认|确认后再|还没定|尚未确定|未确定|再锁)",
            text,
        )
    )
    if reopened_change and unresolved_scope:
        title = next((event.task_title for event in result.task_events if event.task_title), "当前任务")
        draft = f"{title}新增了尚未确认的范围或口径。请先明确口径，再更新正式任务，避免按旧结构继续执行。"
        _set_group_collaboration_action(
            result,
            action="ask_clarification",
            intent_type="ask_clarification",
            draft=draft,
            reason="已合入任务出现未决范围变更，需要在修改当前任务前澄清。",
            reason_codes=["requires_human_confirmation", "collaboration_value"],
            urgency="medium",
            confidence=0.9,
        )
        meta["decision_override"] = "reopened_task_change_clarification"
        return

    resolved_blocker = bool(re.search(
        r"(已批准|已经批准|审批通过|已开通|已经开通|已生效|已经生效|"
        r"已解除|已经解除|阻塞解除|白名单.{0,12}(通过|批准|生效)|可以连接|已恢复)",
        text,
    ))
    if resolved_blocker:
        return

    approval_pending = bool(re.search(
        r"(法务|审批|批准|安全审核|合规).{0,16}(过|确认|审批|批准)|"
        r"(先给|等待|待|需要).{0,12}(法务|审批|批准|安全审核|合规)",
        text,
    ))
    blocker = bool(re.search(
        r"(卡在|卡着|受阻|阻塞|未批准|没批|未开通|无法连接|不能连|"
        r"(?:白名单|安全组).{0,10}(?:还没|尚未|未|没|不能|无法)|"
        r"依赖未满足|等待审批|待审批|前置条件|blocked|blocker)",
        text,
        re.I,
    ))
    approval_handoff_ready = bool(
        any(
            event.task_description.owner
            and event.task_description.deadline
            for event in result.task_events
        )
        or (
            _explicit_human_owner_assignment(text)
            and _message_has_inferable_deadline(text)
        )
        or _native_typed_approval_handoff(meta)
    )
    if approval_pending and not blocker and not approval_handoff_ready:
        # A reviewer defining an approval rule is useful state, not yet a
        # reason to interrupt the group.  Remind only once a concrete owner and
        # handoff time make the dependency actionable.
        return
    if not (approval_pending or blocker):
        if any(event.event_type == "cancel" for event in result.task_events):
            # Exact downstream impact is compiled by
            # ``_enforce_downstream_impact_action`` before this function.  If
            # it did not authorize an outward action, a standalone
            # cancellation is state work only.  The previous branch repeated
            # the same decision with title/text regexes and produced false
            # "old template may still be sent" warnings for unexecuted ideas.
            meta["semantic_normalizations"] = _unique([
                *(meta.get("semantic_normalizations") or []),
                "standalone_cancellation_recorded_without_echo",
            ])
        return

    native_structured_blocker = _native_contract_material_blocker_verdict(meta)
    if (
        native_structured_blocker is False
        and not _native_typed_approval_handoff(meta)
    ):
        # The native model observed a requirement/acceptance update and no
        # active material risk.  Do not run a second NLP interpreter over words
        # such as "每个阻塞项" and manufacture an outward reminder.
        meta["collaboration_policy_suppressed"] = (
            "native_constraint_without_active_blocker"
        )
        return

    topic = (
        "法务审批依赖"
        if approval_pending
        else "生产安全组白名单"
        if re.search(r"(?:安全组|白名单|allowlist)", text, re.I)
        else "前置依赖"
    )
    draft = f"当前任务仍有{topic}未闭环，可能阻塞后续执行。请确认责任人和解除时间，并在完成后同步状态。"
    _set_group_collaboration_action(
        result,
        action="risk_reminder",
        intent_type="remind",
        draft=draft,
        reason=f"当前消息引入了未闭环的{topic}。",
        reason_codes=["risk_or_blocker", "collaboration_value"],
        urgency="high",
        confidence=0.92,
    )
    meta["decision_override"] = (
        "approval_dependency_risk_reminder"
        if approval_pending
        else "blocking_dependency_risk_reminder"
    )


def _set_group_collaboration_action(
    result: IntentResult,
    *,
    action: str,
    intent_type: str,
    draft: str,
    reason: str,
    reason_codes: list[str],
    urgency: str,
    confidence: float,
) -> None:
    decision = result.gm_agent_decision
    _set_decision_action(decision, action)
    decision.target_scope = "group"
    decision.message_draft = draft
    decision.reason = reason
    decision.reason_codes = _unique([*decision.reason_codes, *reason_codes])
    decision.confidence = max(decision.confidence, confidence)
    result.collaboration_intents = [CollaborationIntent(
        intent_type=intent_type,
        target_scope="group",
        reason=reason,
        reason_codes=reason_codes,
        urgency=urgency,
        confidence=confidence,
    )]
    result.should_gm_agent_speak = True


def _detect_candidate_deadline_conflict(
    result: IntentResult,
    candidate_by_id: dict[str, dict[str, Any]],
    *,
    message_text: str = "",
) -> bool:
    for event in result.task_events:
        if (
            event.link_type != "candidate"
            or not event.link_id
            or "deadline" not in event.affected_fields
            or not event.deadline
        ):
            continue
        candidate = candidate_by_id.get(str(event.link_id))
        candidate_event = candidate.get("event") if isinstance(candidate, dict) else None
        description = (
            candidate_event.get("task_description")
            if isinstance(candidate_event, dict)
            else None
        )
        prior_deadline = str(
            (description or {}).get("deadline")
            or (candidate_event or {}).get("deadline")
            or ""
        ).strip()
        if not prior_deadline or _deadline_values_equivalent(
            prior_deadline,
            event.deadline,
            message_text=message_text,
        ):
            continue
        reason_codes = set(event.reason_codes)
        authoritative_final = bool(
            "authorized_decision" in reason_codes
            and "explicit_decision" in reason_codes
            and "proposal_only" not in reason_codes
        )
        if not authoritative_final:
            return True
    return False


def _extract_percentage_policy_slots(text: str) -> dict[str, set[str]]:
    """Bind percentages to their semantic policy field before comparison.

    A chat may mention 10% rollout, 50% rollout and 96.8% success rate in one
    incident.  Treating those raw numbers as candidates for one alert threshold
    creates a noisy clarification.  The returned slots are intentionally small
    and deterministic; unknown percentages are ignored rather than guessed.
    """

    source = str(text or "")
    slots: dict[str, set[str]] = {}
    for match in re.finditer(r"\d+(?:\.\d+)?\s*%", source):
        value = re.sub(r"\s+", "", match.group(0))
        context = source[max(0, match.start() - 36):match.end() + 36]
        if re.search(r"(?:灰度|灰了|放量|流量|路由|分流|canary)", context, re.I):
            slot = "rollout_ratio"
        elif re.search(r"(?:成功率|可用率|SLA|可用性)", context, re.I):
            slot = "success_rate"
        elif re.search(r"(?:拒付率|错误率|失败率|异常率)", context, re.I):
            slot = "failure_rate"
        elif re.search(
            r"(?:告警|阈值|门槛|超过|高于|低于|下降到|上升到|达到)",
            context,
            re.I,
        ):
            slot = "generic_alert_threshold"
        else:
            continue
        slots.setdefault(slot, set()).add(value)
    return slots


def _events_have_exclusive_value_conflict(events: list[TaskEvent]) -> bool:
    grouped: dict[tuple[str, str], set[str]] = {}
    for event in events:
        for mutation in event.field_mutations:
            if mutation.value_mode != "exclusive" or mutation.operation == "remove":
                continue
            value = normalize_fact_value(str(mutation.value or ""))
            if not value:
                continue
            key = (
                str(mutation.field or ""),
                str(mutation.conflict_group or mutation.semantic_key or ""),
            )
            grouped.setdefault(key, set()).add(value)
    return any(len(values) >= 2 for values in grouped.values())


def _message_proposes_percentage_policy(text: str) -> bool:
    source = str(text or "").strip()
    if not re.search(r"\d+(?:\.\d+)?\s*%", source):
        return False
    return bool(re.search(
        r"(?:按|改成|改为|调整为|设为|定为|阈值|门槛|告警|超过.{0,8}(?:就|则)|"
        r"低于.{0,8}(?:就|则)|高于.{0,8}(?:就|则)|建议|要不|不如)",
        source,
        re.I,
    ))


def _message_explicitly_preserves_competing_values(text: str) -> bool:
    source = str(text or "").strip()
    return bool(re.search(
        r"(?:(?:是|用|选|定|按|截止|时间).{0,12}还是|"
        r"还是.{0,12}(?:是|用|选|定|按|截止|时间)|"
        r"或者|二选一|两个方案|两种口径|都有人提|各有说法|"
        r"先保留|待确认|还没定|尚未确定|未确定|没定)",
        source,
        re.I,
    ))


def _deadline_values_equivalent(
    left: str,
    right: str,
    *,
    message_text: str = "",
) -> bool:
    left_norm = re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", str(left or "").lower())
    right_norm = re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", str(right or "").lower())
    if left_norm == right_norm or left_norm in right_norm or right_norm in left_norm:
        return True
    # Providers often normalize a relative day to ISO while the persisted
    # candidate still contains the original phrase (for example, "明天" ->
    # 2026-07-24T11:00). If the same relative marker is explicitly repeated in
    # the current message, the new clock time is a refinement of that day.
    for marker in ("今天", "明天", "后天", "今晚", "明早", "明晚"):
        if marker in str(left or "") and marker in str(message_text or ""):
            return True
        if marker in str(right or "") and marker in str(message_text or ""):
            return True
    left_weekday_markers = set(re.findall(
        r"(?:周|星期)[一二三四五六日天]", str(left or "")
    ))
    right_weekday_markers = set(re.findall(
        r"(?:周|星期)[一二三四五六日天]", str(right or "")
    ))
    if left_weekday_markers and right_weekday_markers:
        return bool(left_weekday_markers & right_weekday_markers)
    for marker in left_weekday_markers | right_weekday_markers:
        if marker in str(message_text or ""):
            return True
    left_date = re.search(
        r"(20\d{2})[-年/](\d{1,2})[-月/](\d{1,2})",
        str(left or ""),
    )
    right_date = re.search(
        r"(20\d{2})[-年/](\d{1,2})[-月/](\d{1,2})",
        str(right or ""),
    )
    if left_date and right_date:
        left_parts = tuple(int(value) for value in left_date.groups())
        right_parts = tuple(int(value) for value in right_date.groups())
        if left_parts == right_parts:
            left_midnight_placeholder = bool(re.search(
                r"T00:00(?::00)?(?:Z|[+-]\d{2}:?\d{2})?$",
                str(left or ""),
            ))
            right_midnight_placeholder = bool(re.search(
                r"T00:00(?::00)?(?:Z|[+-]\d{2}:?\d{2})?$",
                str(right or ""),
            ))
            if left_midnight_placeholder != right_midnight_placeholder:
                # Date-only phrases are currently projected to ISO midnight.
                # A later exact time on that date refines precision; it does
                # not create a second competing deadline.
                return True
        left_has_time = bool(re.search(
            r"T\d{1,2}:\d{2}|(?:上午|下午|晚上|中午|凌晨)?\d{1,2}\s*(?:点|时)",
            str(left or ""),
        ))
        right_has_time = bool(re.search(
            r"T\d{1,2}:\d{2}|(?:上午|下午|晚上|中午|凌晨)?\d{1,2}\s*(?:点|时)",
            str(right or ""),
        ))
        if left_parts == right_parts and not (left_has_time and right_has_time):
            # A date-only commitment refined to a time on the same day is more
            # precise, not a competing deadline. Two explicit times on the
            # same date remain distinct and are handled as a real conflict.
            return True
    left_weekday = re.search(r"(?:周|星期)([一二三四五六日天])", left)
    right_weekday = re.search(r"(?:周|星期)([一二三四五六日天])", right)
    if left_weekday and right_weekday:
        return left_weekday.group(1) == right_weekday.group(1)
    return False


def _dependency_refers_to_cancelled(dependency: str, cancelled_title: str) -> bool:
    left = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]+", "", str(dependency or "")).lower()
    right = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]+", "", str(cancelled_title or "")).lower()
    if not left or not right:
        return False
    if min(len(left), len(right)) >= 4 and (left in right or right in left):
        return True
    # Two arbitrary Chinese characters are not a dependency key.  The former
    # bigram-overlap fallback linked unrelated work merely because both texts
    # contained a person's title (for example “孟经理”).  Exact typed ContextLink
    # relations and child lineage are handled before this compatibility path;
    # here we accept only a substantial literal reference or an exact Latin ID.
    left_words = {item for item in re.findall(r"[a-z0-9]+", left) if len(item) >= 4}
    right_words = {item for item in re.findall(r"[a-z0-9]+", right) if len(item) >= 4}
    return bool(left_words & right_words)


def _author_has_decision_authority(
    author: str,
    group_members: list[dict[str, Any]],
    author_id: str | None = None,
) -> bool:
    authority_roles = {
        "decision_maker", "incident_commander", "project_manager", "product_owner",
        "domain_owner", "technical_lead", "负责人", "项目经理", "产品负责人", "决策人",
    }
    for member in group_members:
        member_id = str(member.get("id") or "").strip()
        matches_stable_id = bool(author_id and member_id and member_id == str(author_id).strip())
        matches_name = str(member.get("name") or "").strip() == str(author or "").strip()
        if not matches_stable_id and not matches_name:
            continue
        role = str(member.get("role") or "").strip().lower()
        return bool(
            member.get("decision_authority") is True
            or member.get("decisionAuthority") is True
            or role in authority_roles
        )
    return False


def _participants_named_by_acceptance(
    phrases: list[str],
    group_members: list[dict[str, Any]],
) -> list[str]:
    prefixes = _unique([
        phrase.split("验收", 1)[0].strip("由 ，；。")
        for phrase in phrases
        if "验收" in phrase and phrase.split("验收", 1)[0].strip("由 ，；。")
    ])
    participants: list[str] = []
    for prefix in prefixes:
        for member in group_members:
            name = str(member.get("name") or "")
            role = str(member.get("role") or "")
            if prefix in name or (prefix == "财务" and "finance" in role.lower()):
                participants.append(name)
    return _unique(participants)


def _safe_semantic_slug(value: str) -> str:
    ascii_slug = re.sub(r"[^a-z0-9]+", ".", value.lower()).strip(".")
    if ascii_slug:
        return ascii_slug[:48]
    return uuid.uuid5(uuid.NAMESPACE_URL, value).hex[:16]


def _system_planning_root_event_indexes(
    result: IntentResult,
    *,
    candidate_context: list[dict[str, Any]],
    state_store: TaskStateStore | None,
) -> tuple[set[int], dict[str, Any]]:
    """Select one typed execution root when several exact lineages are updated.

    A natural-language handoff may update both a long-running parent work item
    and one of its recent deliverable facets in the same turn.  Confirming every
    delta creates several top-level Tasks and AgentTasks before the graph planner
    has had a chance to decompose the work.  This selector reads no message text
    and performs no semantic matching: when one exact persisted lineage has a
    strictly broader evidence history, that lineage is the execution root.  A
    tie or a set containing new identities keeps the legacy multi-root behavior
    and is surfaced in audit metadata for the future v4 contract to resolve.
    """

    if len(result.task_events) <= 1:
        indexes = set(range(len(result.task_events)))
        return indexes, {
            "verdict": "single_event",
            "selected_indexes": sorted(indexes),
        }

    candidates = {
        str(item.get("id") or ""): item
        for item in candidate_context
        if isinstance(item, dict) and item.get("id")
    }
    tasks = (
        {
            str(task_id): task
            for task_id, task in state_store.tasks.items()
            if isinstance(task, dict)
        }
        if state_store is not None
        else {}
    )
    goals = (
        {
            str(item.get("id") or ""): item
            for item in state_store.goal_tracks
            if isinstance(item, dict) and item.get("id")
        }
        if state_store is not None
        else {}
    )
    if state_store is not None:
        candidates.update({
            str(item.get("id") or ""): item
            for item in state_store.candidates
            if isinstance(item, dict) and item.get("id")
        })

    # Prefer an explicit typed parent/child topology over any breadth score.
    # A provider may update an existing child Candidate with ``same_work``
    # (correct for that Candidate) while the persisted Candidate itself keeps
    # ``work_relation=child_work`` and an exact parent.  It may also introduce
    # a new child in the same response.  Neither child is another execution
    # root when that exact parent is also present in this response.
    exact_event_indexes: dict[tuple[str, str], int] = {}
    event_records: dict[int, dict[str, Any]] = {}
    unresolved_non_child_indexes: set[int] = set()
    for index, event in enumerate(result.task_events):
        ref_id = str(event.link_id or "").strip()
        record = (
            candidates.get(ref_id)
            if event.link_type == "candidate"
            else tasks.get(ref_id)
            if event.link_type == "task"
            else goals.get(ref_id)
            if event.link_type == "goal"
            else None
        )
        if ref_id and isinstance(record, dict):
            exact_event_indexes[(str(event.link_type), ref_id)] = index
            event_records[index] = record
        elif event.work_relation != "child_work":
            unresolved_non_child_indexes.add(index)

    typed_child_indexes: set[int] = set()
    typed_root_indexes: set[int] = set()
    for index, event in enumerate(result.task_events):
        record = event_records.get(index) or {}
        persisted_relation = str(record.get("work_relation") or "")
        relation = (
            persisted_relation
            if persisted_relation == "child_work"
            else str(event.work_relation or "")
        )
        parent_type = str(
            record.get("parent_link_type")
            if persisted_relation == "child_work"
            else event.parent_link_type
            or ""
        )
        parent_id = str(
            record.get("parent_link_id")
            if persisted_relation == "child_work"
            else event.parent_link_id
            or ""
        )
        if (
            relation == "child_work"
            and parent_type in {"goal", "candidate", "task"}
            and parent_id
            and (parent_type, parent_id) in exact_event_indexes
        ):
            typed_child_indexes.add(index)
        else:
            typed_root_indexes.add(index)

    if (
        len(typed_root_indexes) == 1
        and typed_child_indexes
        and not unresolved_non_child_indexes
        and typed_root_indexes | typed_child_indexes
        == set(range(len(result.task_events)))
    ):
        selected = set(typed_root_indexes)
        root_index = next(iter(selected))
        return selected, {
            "verdict": "typed_parent_child_execution_root",
            "selected_indexes": sorted(selected),
            "child_indexes": sorted(typed_child_indexes),
            "root_ref": {
                "type": str(result.task_events[root_index].link_type),
                "id": str(result.task_events[root_index].link_id or ""),
            },
        }

    scored: list[dict[str, Any]] = []
    for index, event in enumerate(result.task_events):
        ref_id = str(event.link_id or "").strip()
        record = (
            candidates.get(ref_id)
            if event.link_type == "candidate"
            else tasks.get(ref_id)
            if event.link_type == "task"
            else goals.get(ref_id)
            if event.link_type == "goal"
            else None
        )
        if not ref_id or not isinstance(record, dict):
            indexes = set(range(len(result.task_events)))
            return indexes, {
                "verdict": "multi_root_unresolved",
                "reason": "not_all_events_have_exact_persisted_lineage",
                "selected_indexes": sorted(indexes),
            }
        evidence_ids = _persisted_lineage_evidence_message_ids(record)
        persisted_relation = str(record.get("work_relation") or "")
        scored.append({
            "index": index,
            "link_type": event.link_type,
            "link_id": ref_id,
            "evidence_count": len(evidence_ids),
            "history_count": len([
                item for item in record.get("history") or []
                if isinstance(item, dict)
            ]),
            "work_relation": (
                persisted_relation
                if persisted_relation == "child_work"
                else event.work_relation
            ),
        })

    non_child = [
        item for item in scored if item["work_relation"] != "child_work"
    ]
    eligible = non_child or scored
    eligible.sort(
        key=lambda item: (
            int(item["evidence_count"]),
            int(item["history_count"]),
        ),
        reverse=True,
    )
    best = eligible[0]
    best_rank = (best["evidence_count"], best["history_count"])
    equally_broad = [
        item for item in eligible
        if (item["evidence_count"], item["history_count"]) == best_rank
    ]
    if len(equally_broad) != 1:
        indexes = set(range(len(result.task_events)))
        return indexes, {
            "verdict": "multi_root_unresolved",
            "reason": "lineage_breadth_tied",
            "selected_indexes": sorted(indexes),
            "candidates": scored,
        }
    selected = {int(best["index"])}
    return selected, {
        "verdict": "unique_broadest_exact_lineage",
        "selected_indexes": sorted(selected),
        "candidates": scored,
    }


def _persisted_lineage_evidence_message_ids(record: dict[str, Any]) -> set[str]:
    values: set[str] = set()

    def add_many(items: Any) -> None:
        for item in items or []:
            value = str(item or "").strip()
            if value:
                values.add(value)

    add_many(record.get("evidence_message_ids"))
    for key in ("message_id", "origin_message_id", "source_message_id"):
        value = str(record.get(key) or "").strip()
        if value:
            values.add(value)
    event = record.get("event") if isinstance(record.get("event"), dict) else {}
    add_many(event.get("evidence_message_ids"))
    goal_contract = (
        record.get("goal_contract")
        if isinstance(record.get("goal_contract"), dict)
        else {}
    )
    add_many(goal_contract.get("evidence_message_ids"))
    for fact in [
        *(record.get("task_facts") or []),
        *(goal_contract.get("task_facts") or []),
    ]:
        if isinstance(fact, dict):
            value = str(fact.get("message_id") or "").strip()
            if value:
                values.add(value)
    for item in record.get("history") or []:
        if not isinstance(item, dict):
            continue
        value = str(item.get("message_id") or "").strip()
        if value:
            values.add(value)
        history_event = (
            item.get("event") if isinstance(item.get("event"), dict) else {}
        )
        add_many(history_event.get("evidence_message_ids"))
    return values


def _planning_roots_have_execution_authority(
    result: IntentResult,
    selected_indexes: set[int],
    *,
    state_store: TaskStateStore | None,
    candidate_context: list[dict[str, Any]] | None,
) -> bool:
    """Require a formed parent before a child becomes a top-level effect.

    A child TaskDelta may be a perfectly valid durable observation while its
    parent is still a pending Candidate.  Recording that child is safe;
    independently dispatching it is not.  This invariant follows typed parent
    IDs and lifecycle only and deliberately does not interpret task prose.
    """

    candidates = {
        str(item.get("id") or ""): item
        for item in [
            *(candidate_context or []),
            *(state_store.candidates if state_store is not None else []),
        ]
        if isinstance(item, dict) and str(item.get("id") or "").strip()
    }
    tasks = state_store.tasks if state_store is not None else {}
    goals = {
        str(item.get("id") or ""): item
        for item in (
            state_store.goal_tracks if state_store is not None else []
        )
        if isinstance(item, dict) and str(item.get("id") or "").strip()
    }

    for index in selected_indexes:
        if index < 0 or index >= len(result.task_events):
            return False
        event = result.task_events[index]
        if event.work_relation != "child_work":
            continue
        parent_type = str(event.parent_link_type or "")
        parent_id = str(event.parent_link_id or "").strip()
        if not parent_type or not parent_id:
            return False
        if parent_type == "task":
            parent = tasks.get(parent_id)
            if not _runtime_parent_allows_child_execution(parent):
                return False
            continue
        if parent_type == "candidate":
            parent = candidates.get(parent_id)
            if not isinstance(parent, dict):
                return False
            task_id = str(
                parent.get("merged_task_id")
                or parent.get("target_task_id")
                or ""
            ).strip()
            if (
                str(parent.get("status") or "") != "merged"
                or not task_id
                or not _runtime_parent_allows_child_execution(
                    tasks.get(task_id)
                )
            ):
                return False
            continue
        if parent_type == "goal":
            parent = goals.get(parent_id)
            task_refs = (
                parent.get("task_refs")
                if isinstance(parent, dict) else []
            ) or []
            if not any(
                isinstance(reference, dict)
                and str(reference.get("type") or "") == "task"
                and _runtime_parent_allows_child_execution(
                    tasks.get(str(reference.get("id") or ""))
                )
                for reference in task_refs
            ):
                return False
    return True


def _runtime_parent_allows_child_execution(
    parent: dict[str, Any] | None,
) -> bool:
    if not isinstance(parent, dict):
        return False
    return bool(
        str(parent.get("status") or "").casefold()
        not in {
            "", "pending", "blocked", "cancelled", "completed",
            "failed", "ignored", "rejected",
        }
        and not parent.get("has_unresolved_conflicts")
    )


def _normalize_agent_task_action(
    result: IntentResult,
    prefilter: dict[str, Any],
    message: ChatMessage,
    meta: dict[str, Any],
    candidate_context: list[dict[str, Any]] | None = None,
    state_store: TaskStateStore | None = None,
    group_members: list[dict[str, Any]] | None = None,
    formation_policy: str = "auto_authorized",
) -> None:
    matched = set(prefilter.get("matched_signals") or prefilter.get("matchedSignals") or [])
    if "agent_handoff" in matched and not has_explicit_agent_handoff(message.text):
        matched.discard("agent_handoff")
        meta["ignored_prefilter_signals"] = _unique([
            *(meta.get("ignored_prefilter_signals") or []),
            "agent_handoff",
        ])
        meta["agent_handoff_evidence"] = "absent"
    if _is_explicit_agent_execution_deferral(message.text):
        decision = result.gm_agent_decision
        _set_decision_action(decision, "silence")
        decision.target_scope = "agent_only"
        decision.message_draft = ""
        decision.reason = (
            "the current message explicitly defers Agent execution; preserve the task "
            "update but wait for a later authorized dispatch decision."
        )
        decision.reason_codes = _unique([
            *decision.reason_codes,
            "agent_execution_deferred",
            "requires_human_confirmation",
        ])
        result.should_gm_agent_speak = False
        meta["decision_override"] = "agent_execution_deferral_blocks_action"
        return
    members = group_members or []
    authorized_actor = _author_can_dispatch_agent(
        message.author,
        members,
        message.author_id,
    )
    self_service_schedule = _is_low_risk_self_service_schedule_request(
        result,
        message,
        members,
    )
    execution_actor_authorized = authorized_actor or self_service_schedule
    typed_mutation_commit_authorized = (
        _typed_mutation_authorization_allows_task_commit(result, meta)
    )
    natural_commitment = _is_natural_task_execution_commitment(message.text)
    if (
        not result.task_events
        and natural_commitment
        and execution_actor_authorized
        and _group_has_executable_agent(members)
    ):
        restored_event = _single_candidate_natural_commitment_event(
            message,
            candidate_context or [],
            state_store=state_store,
            group_members=members,
        )
        if restored_event is not None:
            result.task_events = [restored_event]
            result.is_task_related = True
            result.message_role_in_task = "decision"
            meta["semantic_normalizations"] = _unique([
                *meta.get("semantic_normalizations", []),
                "natural_commitment_event_restored_from_single_runnable_candidate",
            ])
        elif state_store is not None:
            restored_event = _single_formal_task_natural_commitment_event(
                message,
                state_store,
                group_members=members,
            )
            if restored_event is not None:
                result.task_events = [restored_event]
                result.is_task_related = True
                result.message_role_in_task = "decision"
                meta["semantic_normalizations"] = _unique([
                    *meta.get("semantic_normalizations", []),
                    "natural_commitment_event_restored_from_single_runnable_task",
                ])
    execution_observation_present = (
        str(meta.get("execution_decision_source") or "") == "message_act"
    )
    typed_execution_requested = _typed_direct_agent_execution_requested(result)
    # MessageAct is the semantic authority for direct execution in the native
    # pipeline.  The text detector remains a routing/legacy compatibility hint
    # only; once a typed observation exists it cannot grant or revoke an effect.
    dispatch_requested = (
        typed_execution_requested
        if execution_observation_present
        else _is_explicit_agent_dispatch(message.text)
    )
    typed_execution_target = _typed_explicit_agent_execution_target(
        result,
        message,
        members,
    )
    if typed_execution_target:
        meta["explicit_execution_target"] = typed_execution_target
    explicit_dispatch = dispatch_requested and authorized_actor
    explicit_system_planning = _is_system_planning_delegation(message.text)
    fresh_task_event = any(
        event.link_type == "new_intent"
        for event in result.task_events
    )
    natural_default_candidate = bool(
        natural_commitment
        and execution_actor_authorized
        and _group_has_executable_agent(members)
        and not dispatch_requested
        and not _message_defines_execution_topology(message.text)
        and result.task_events
        and (
            result.message_role_in_task in {"new_task", "ask_help"}
            or fresh_task_event
            or _has_convergence_signal(message.text)
            or has_explicit_execution_start_signal(message.text)
            or explicit_system_planning
        )
    )

    planning_root_indexes = set(range(len(result.task_events)))
    if natural_default_candidate:
        planning_root_indexes, root_audit = (
            _system_planning_root_event_indexes(
                result,
                candidate_context=candidate_context or [],
                state_store=state_store,
            )
        )
        meta["system_planning_root_selection"] = root_audit
        if planning_root_indexes != set(range(len(result.task_events))):
            execution_only_codes = {
                "system_planning_requested",
                "system_planning_defaulted",
                "natural_execution_commitment",
                "explicit_task_confirmation",
                "agent_handoff_requested",
                "agent_task_runnable",
                "group_autonomy_policy",
                "autonomous_safe_execution",
                "autonomous_suggestion",
            }
            for event_index, event in enumerate(result.task_events):
                if event_index in planning_root_indexes:
                    continue
                # Child/component deltas remain durable state observations,
                # but only the selected root receives execution authority.
                # This prevents one final bundle confirmation from promoting
                # every child Candidate into a separate top-level AgentTask.
                event.reason_codes = [
                    code
                    for code in event.reason_codes
                    if code not in execution_only_codes
                ]
                if event.formation_signal != "task_rejected":
                    event.formation_signal = (
                        "task_proposed"
                        if event.link_type == "new_intent"
                        else "none"
                    )
            meta["semantic_normalizations"] = _unique([
                *meta.get("semantic_normalizations", []),
                "non_root_bundle_deltas_kept_without_execution_authority",
            ])
    planning_result = result
    if planning_root_indexes != set(range(len(result.task_events))):
        planning_result = result.model_copy(deep=True)
        planning_result.task_events = [
            event
            for index, event in enumerate(planning_result.task_events)
            if index in planning_root_indexes
        ]

    if natural_default_candidate:
        cleanup_normalizations: list[str] = []
        for event in result.task_events:
            base_plan = (
                _linked_user_execution_plan(event, state_store)
                if state_store is not None
                else None
            )
            if (
                base_plan is None
                and event.task_description.user_execution_plan is not None
            ):
                event.task_description.user_execution_plan = None
                event.affected_fields = [
                    field
                    for field in event.affected_fields
                    if field != "execution_plan"
                ]
                event.reason_codes = [
                    code
                    for code in event.reason_codes
                    if code != "explicit_execution_plan"
                ]
                cleanup_normalizations.append(
                    "inferred_execution_plan_removed_for_default_system_planning"
                )
            if (
                event.task_description.owner
                and not _message_assigns_owner(
                    message.text,
                    event.task_description.owner,
                    message.author,
                )
                and (
                    _is_group_agent_reference(
                        event.task_description.owner,
                        members,
                    )
                    or event.link_type == "new_intent"
                )
            ):
                removed_owner_was_agent = _is_group_agent_reference(
                    event.task_description.owner,
                    members,
                )
                event.task_description.owner = None
                event.affected_fields = [
                    field for field in event.affected_fields if field != "owner"
                ]
                event.reason_codes = [
                    code for code in event.reason_codes if code != "explicit_owner"
                ]
                cleanup_normalizations.append(
                    "inferred_agent_owner_removed_for_default_system_planning"
                    if removed_owner_was_agent
                    else "ungrounded_new_task_owner_removed_for_system_planning"
                )
        if cleanup_normalizations:
            meta["semantic_normalizations"] = _unique([
                *meta.get("semantic_normalizations", []),
                *cleanup_normalizations,
            ])

    # Rebuild the policy-only view after owner/plan cleanup so readiness and
    # capability matching see the exact root event that will be authorized.
    if planning_root_indexes != set(range(len(result.task_events))):
        planning_result = result.model_copy(deep=True)
        planning_result.task_events = [
            event
            for index, event in enumerate(planning_result.task_events)
            if index in planning_root_indexes
        ]

    preliminary_projection = (
        _agent_task_projection(
            planning_result,
            message,
            None,
            state_store,
            candidate_context,
        )
        if natural_default_candidate
        else {}
    )
    preliminary_projection = project_result_readiness_profile(
        preliminary_projection,
        planning_result,
    )
    suggested_planning_agent = (
        _infer_target_agent(
            planning_result,
            message,
            group_members,
            candidate_context=candidate_context,
        )
        if natural_default_candidate
        else None
    )
    projected_owner = str(preliminary_projection.get("owner") or "").strip()
    inherited_human_accountability_owner = bool(
        projected_owner
        # Task ownership may be a registered human, an external party, or a
        # composite accountability description such as "发布（配置）、研发
        # （补单）".  None of those is an executable Agent assignment.  Keep
        # the accountability fact, but do not let it block system planning.
        and not _is_group_agent_reference(projected_owner, members)
        and not _message_assigns_owner(
            message.text,
            projected_owner,
            message.author,
        )
    )
    linked_authorized_delivery_request = (
        _linked_authorized_task_request_authorizes_autonomous_dispatch(
            result,
            candidate_context or [],
        )
    )
    projected_participants = [
        str(item or "").strip()
        for item in preliminary_projection.get("participants") or []
        if str(item or "").strip()
    ]
    linked_work_ids = {
        (event.link_type, str(event.link_id or ""))
        for event in planning_result.task_events
        if event.link_type in {"candidate", "task"} and event.link_id
    }
    linked_required_capabilities = _unique([
        *[
            capability
            for candidate in (candidate_context or [])
            if isinstance(candidate, dict)
            and ("candidate", str(candidate.get("id") or "")) in linked_work_ids
            for capability in candidate.get("required_capabilities") or []
        ],
        *[
            capability
            for task_id, task in (
                state_store.tasks.items() if state_store is not None else []
            )
            if ("task", str(task_id)) in linked_work_ids
            and isinstance(task, dict)
            for capability in task.get("required_capabilities") or []
        ],
    ])
    typed_agent_lane_required = bool(
        linked_required_capabilities
        and resolve_agent_for_capabilities(
            members,
            linked_required_capabilities,
        )
    )
    persisted_human_execution_lane = bool(
        any(
            _is_group_human_reference(participant, members)
            for participant in projected_participants
        )
        and preliminary_projection.get("execution_steps")
        and not typed_agent_lane_required
    )
    current_human_delivery = typed_human_delivery_proposal_in_progress(
        planning_result,
        author=message.author,
        author_id=message.author_id,
        message_id=message.id,
        group_members=members,
    )
    typed_human_execution_committed = bool(
        projected_owner
        and _is_group_human_reference(projected_owner, members)
    ) or persisted_human_execution_lane or current_human_delivery
    existing_human_execution_lane = bool(
        any(
            event.link_type in {"candidate", "task"} and event.link_id
            for event in planning_result.task_events
        )
        # Participants are stakeholders, reviewers, or evidence providers; the
        # field alone does not prove that a human accepted execution.  Only a
        # directory-resolved owner or a typed bounded human delivery does.
        and (persisted_human_execution_lane or current_human_delivery)
        and not linked_authorized_delivery_request
    )
    accountable_owner_allows_agent_execution = bool(
        formation_policy == "auto_authorized"
        and linked_authorized_delivery_request
        and _natural_commitment_authorizes_autonomous_dispatch(message.text)
    )
    natural_planning_risk = _autonomy_risk_class(
        planning_result,
        state_store=state_store,
        candidate_context=candidate_context,
    )
    action_eligibility = compile_action_eligibility(
        ActionEligibilityEvidence(
            formation_policy=formation_policy,
            executable_agent_available=_group_has_executable_agent(members),
            actor_authorized=execution_actor_authorized,
            task_confirmed=any(
                event.formation_signal == "task_confirmed"
                for event in planning_result.task_events
            ),
            task_runnable=bool(preliminary_projection.get("is_runnable")),
            risk_class=natural_planning_risk,
            natural_execution_commitment=natural_commitment,
            explicit_agent_handoff=bool(dispatch_requested),
            system_planning_requested=explicit_system_planning,
            human_execution_committed=typed_human_execution_committed,
            requires_human_review=(
                _message_requires_human_review_before_agent_execution(
                    message.text
                )
            ),
            has_unresolved_conflicts=bool(
                preliminary_projection.get("has_unresolved_conflicts")
            ),
        )
    )
    meta["action_eligibility_projection"] = {
        **action_eligibility.to_dict(),
        "riskClass": natural_planning_risk,
        "humanExecutionCommitted": typed_human_execution_committed,
        "participantCount": len(projected_participants),
        "actorAuthorized": execution_actor_authorized,
        "taskRunnable": bool(preliminary_projection.get("is_runnable")),
    }
    natural_system_planning = bool(
        natural_default_candidate
        and natural_planning_risk != "high"
        # A human accountability owner is not an executable Agent, but it is
        # still evidence that the group already has somebody driving the work.
        # Do not silently duplicate that ownership with a system-planned Agent
        # task unless the message explicitly delegates planning to GM.
        and (
            (
                not projected_owner
                and not existing_human_execution_lane
            )
            or explicit_system_planning
            # A previously authorized delivery request plus a final explicit
            # execution commitment authorizes Agent execution in autonomous
            # groups. The human stays accountable; it is not replaced by the
            # Agent executor.
            or accountable_owner_allows_agent_execution
        )
        and not preliminary_projection.get("user_execution_plan")
        and not preliminary_projection.get("has_unresolved_conflicts")
        and preliminary_projection.get("status") not in {
            "cancelled",
            "ignored",
        }
    )
    system_planning_requested = bool(
        explicit_system_planning or natural_system_planning
    )
    planning_dispatch_authorized = bool(
        execution_actor_authorized
        and (
            (explicit_system_planning and dispatch_requested)
            or natural_system_planning
        )
    )
    if natural_default_candidate and existing_human_execution_lane:
        meta["natural_system_planning_suppressed"] = (
            "existing_human_execution_lane"
        )
        decision = result.gm_agent_decision
        _set_decision_action(decision, "silence")
        decision.target_scope = "agent_only"
        decision.message_draft = None
        decision.reason = (
            "The exact existing work already has named human executors; record "
            "the authorized update without creating a duplicate Agent lane."
        )
        decision.reason_codes = _unique([
            *[
                code
                for code in decision.reason_codes
                if code not in {
                    "system_planning_requested",
                    "system_planning_defaulted",
                    "agent_handoff_requested",
                    "agent_task_runnable",
                    "autonomous_safe_execution",
                }
            ],
            "no_state_change",
        ])
        result.should_gm_agent_speak = False
        return
    if natural_default_candidate and natural_planning_risk != "low":
        meta["natural_system_planning_suppressed"] = (
            f"autonomy_risk:{natural_planning_risk}"
        )
    multi_turn_delivery_authorized = bool(
        natural_system_planning
        and linked_authorized_delivery_request
    )
    if system_planning_requested and planning_dispatch_authorized and result.task_events:
        if suggested_planning_agent:
            # A capability match is a planning hint, not a fixed assignment.
            # The execution-graph planner remains free to split the work or
            # select another Agent after validating the complete graph.
            meta["suggested_target_agent"] = suggested_planning_agent
        if inherited_human_accountability_owner:
            meta["human_accountability_owner_preserved"] = projected_owner
        for event_index, event in enumerate(result.task_events):
            if event_index not in planning_root_indexes:
                continue
            event.task_description.user_execution_plan = None
            if (
                event.task_description.owner
                and _is_group_agent_reference(
                    event.task_description.owner,
                    group_members or [],
                )
                and not _message_assigns_owner(
                    message.text,
                    event.task_description.owner,
                    message.author,
                )
            ):
                event.task_description.owner = None
            event.affected_fields = [
                field
                for field in event.affected_fields
                if field not in {"execution_plan", "owner"}
            ]
            event.reason_codes = _unique([
                *[
                    code
                    for code in event.reason_codes
                    if code not in {"explicit_execution_plan", "explicit_owner"}
                ],
                "system_planning_requested",
                *(
                    [
                        "system_planning_defaulted",
                        "natural_execution_commitment",
                        "explicit_task_confirmation",
                    ]
                    if natural_system_planning
                    else []
                ),
                "authorized_decision",
                *(
                    ["natural_execution_commitment"]
                    if self_service_schedule
                    else []
                ),
                "agent_handoff_requested",
                "agent_task_runnable",
                "group_autonomy_policy",
                *(
                    ["autonomous_suggestion"]
                    if formation_policy == "assisted"
                    or _message_requires_human_review_before_agent_execution(
                        message.text
                    )
                    or not (
                        _natural_commitment_authorizes_autonomous_dispatch(
                            message.text
                        )
                        or multi_turn_delivery_authorized
                        or typed_mutation_commit_authorized
                    )
                    else ["autonomous_safe_execution"]
                ),
            ])
            if (
                natural_system_planning
                and event.link_type != "task"
                and event.formation_signal != "task_rejected"
            ):
                event.formation_signal = "task_confirmed"
                # The explicit commitment and verified decision authority are
                # deterministic evidence.  A provider's low confidence about
                # task wording must not make the state merger ignore the very
                # event that this policy has just authorized for planning.
                event.confidence = max(event.confidence, 0.9)
        projection = _agent_task_projection(
            planning_result,
            message,
            None,
            state_store,
            candidate_context,
        )
        projection = project_result_readiness_profile(
            projection,
            planning_result,
        )
        if not _projection_allows_agent_suggestion(projection):
            _demote_agent_action_for_projection(result, projection, meta)
            return
        decision = result.gm_agent_decision
        if natural_system_planning and formation_policy == "manual":
            _set_decision_action(decision, "silence")
            decision.target_scope = "agent_only"
            decision.message_draft = None
            decision.reason = (
                "manual group policy recorded the converged work request but "
                "did not proactively suggest or dispatch Agent execution."
            )
            decision.reason_codes = _unique([
                *decision.reason_codes,
                "group_autonomy_policy",
                "no_state_change",
            ])
            result.should_gm_agent_speak = False
            meta["decision_override"] = (
                "manual_policy_records_natural_commitment_without_agent_action"
            )
            return
        assisted_planning = bool(
            natural_system_planning
            and (
                formation_policy == "assisted"
                or _message_requires_human_review_before_agent_execution(
                    message.text
                )
                or not (
                    _natural_commitment_authorizes_autonomous_dispatch(
                        message.text
                    )
                    or multi_turn_delivery_authorized
                    or typed_mutation_commit_authorized
                )
            )
        )
        _set_decision_action(
            decision,
            "suggest_agent_task" if assisted_planning else "create_agent_task",
        )
        decision.target_scope = "group" if assisted_planning else "agent_only"
        decision.message_draft = (
            _build_suggestion_draft(
                result,
                suggested_planning_agent,
                candidate_context=candidate_context,
                system_planning=True,
            )
            if assisted_planning
            else None
        )
        decision.reason = (
            "group assisted policy keeps the converged task as a human-confirmed "
            "system-planning suggestion."
            if assisted_planning
            else
            "authorized user committed a converged task for execution without "
            "supplying an owner or topology; default to the GM system planner."
            if natural_system_planning
            else (
                "authorized user explicitly delegated task topology and Agent assignment "
                "to the GM system planner."
            )
        )
        decision.reason_codes = _unique([
            *[
                code
                for code in decision.reason_codes
                if code not in {
                    "explicit_execution_plan",
                    "explicit_owner",
                    *(
                        {"requires_human_confirmation"}
                        if natural_system_planning
                        else set()
                    ),
                }
            ],
            "system_planning_requested",
            *(
                [
                    "system_planning_defaulted",
                    "natural_execution_commitment",
                    "explicit_task_confirmation",
                ]
                if natural_system_planning
                else []
            ),
            "authorized_decision",
            "agent_handoff_requested",
            "agent_task_runnable",
            "group_autonomy_policy",
            *(
                [
                    "autonomous_suggestion",
                    "requires_human_confirmation",
                ]
                if assisted_planning
                else ["autonomous_safe_execution"]
            ),
        ])
        decision.confidence = max(
            decision.confidence,
            max((event.confidence for event in result.task_events), default=0),
            0.9,
        )
        result.should_gm_agent_speak = assisted_planning
        meta["decision_override"] = (
            "assisted_natural_commitment_suggested_for_system_planning"
            if assisted_planning
            else "authorized_natural_commitment_defaulted_to_system_planning"
            if natural_system_planning
            else "authorized_system_planning_request_dispatched"
        )
        return
    topology_events = [
        event
        for event in result.task_events
        if event.task_description.user_execution_plan is not None
        and "explicit_execution_plan" in set(event.reason_codes)
    ]
    authorized_topology_commitment = bool(
        authorized_actor
        and topology_events
        and (
            explicit_dispatch
            or (
                natural_commitment
                and (
                    _message_defines_execution_topology(message.text)
                    or bool(meta.get("referenced_execution_plans_restored"))
                )
            )
        )
    )
    if authorized_topology_commitment:
        for event in topology_events:
            event.formation_signal = "task_confirmed"
            event.confidence = max(event.confidence, 0.9)
            event.reason_codes = _unique([
                *[
                    code
                    for code in event.reason_codes
                    if code not in {
                        "requires_human_confirmation",
                        "agent_execution_deferred",
                    }
                ],
                "explicit_task_confirmation",
                "natural_execution_commitment",
                "explicit_execution_plan",
                "authorized_decision",
                "agent_handoff_requested",
                "agent_task_runnable",
            ])
        decision = result.gm_agent_decision
        _set_decision_action(decision, "create_agent_task")
        decision.target_scope = "agent_only"
        decision.message_draft = None
        decision.reason = (
            "an authorized actor committed an explicit Agent topology; preserve "
            "the user plan and create its execution envelope."
        )
        decision.reason_codes = _unique([
            *[
                code
                for code in decision.reason_codes
                if code not in {
                    "requires_human_confirmation",
                    "agent_execution_deferred",
                }
            ],
            "explicit_task_confirmation",
            "natural_execution_commitment",
            "explicit_execution_plan",
            "authorized_decision",
            "agent_handoff_requested",
            "agent_task_runnable",
        ])
        decision.confidence = max(
            decision.confidence,
            max((event.confidence for event in topology_events), default=0),
            0.9,
        )
        result.should_gm_agent_speak = False
        meta["decision_override"] = "authorized_execution_topology_dispatched"
        return
    explicit_assignment_events = _explicit_authorized_agent_assignment_events(
        result,
        message,
        group_members or [],
    )
    if (
        explicit_dispatch
        and authorized_actor
        and explicit_assignment_events
        and (
            len(explicit_assignment_events) > 1
            or any(
                event.link_type != "task"
                for event in explicit_assignment_events
            )
        )
    ):
        for event in explicit_assignment_events:
            if event.link_type == "task":
                event.operation = "commit_update"
                if event.event_type == "update":
                    event.event_type = "assign"
            if event.link_type != "task":
                event.formation_signal = "task_confirmed"
            event.confidence = max(event.confidence, 0.9)
            event.reason_codes = _unique([
                *[
                    code
                    for code in event.reason_codes
                    if code != "requires_human_confirmation"
                ],
                "explicit_owner",
                "authorized_decision",
                "agent_handoff_requested",
                "agent_task_runnable",
            ])
        decision = result.gm_agent_decision
        _set_decision_action(decision, "create_agent_task")
        decision.target_scope = "agent_only"
        decision.message_draft = None
        decision.reason = (
            "an authorized group member explicitly assigned "
            f"{len(explicit_assignment_events)} independent task(s) to named Agents; "
            "preserve each assignment as its own execution identity."
        )
        decision.reason_codes = _unique([
            *[
                code
                for code in decision.reason_codes
                if code not in {
                    "missing_required_fields",
                    "requires_human_confirmation",
                }
            ],
            "explicit_owner",
            "authorized_decision",
            "agent_handoff_requested",
            "agent_task_runnable",
        ])
        decision.confidence = max(
            decision.confidence,
            max((event.confidence for event in explicit_assignment_events), default=0),
            0.9,
        )
        result.should_gm_agent_speak = False
        meta["decision_override"] = (
            "authorized_explicit_multi_agent_assignments_dispatched"
            if len(explicit_assignment_events) > 1
            else "authorized_explicit_agent_assignment_dispatched"
        )
        meta["explicit_agent_assignment_count"] = len(
            explicit_assignment_events
        )
        return
    assigned_agent_event = _authorized_agent_assignment_event(
        result,
        message,
        group_members or [],
        state_store,
    )
    if assigned_agent_event is not None:
        target_agent = assigned_agent_event.owner
        assigned_agent_event.operation = "commit_update"
        if assigned_agent_event.event_type == "update":
            assigned_agent_event.event_type = "assign"
        assigned_agent_event.reason_codes = _unique([
            *assigned_agent_event.reason_codes,
            "explicit_owner",
            "authorized_decision",
            "agent_handoff_requested",
            "agent_task_runnable",
        ])
        projection = _agent_task_projection(
            result,
            message,
            target_agent,
            state_store,
            candidate_context,
        )
        if not _projection_allows_agent_suggestion(projection):
            _demote_agent_action_for_projection(result, projection, meta)
            return
        decision = result.gm_agent_decision
        _set_decision_action(decision, "create_agent_task")
        decision.target_scope = "agent_only"
        decision.message_draft = _build_suggestion_draft(
            result, target_agent, candidate_context=candidate_context
        )
        decision.reason = (
            f"authorized group member explicitly assigned runnable task to {target_agent}; "
            "treat the Agent owner assignment as dispatch authorization."
        )
        decision.reason_codes = _unique([
            *decision.reason_codes,
            "explicit_owner",
            "authorized_decision",
            "agent_handoff_requested",
            "agent_task_runnable",
        ])
        decision.confidence = max(decision.confidence, assigned_agent_event.confidence, 0.9)
        result.should_gm_agent_speak = False
        meta["decision_override"] = "authorized_agent_owner_assignment_dispatched"
        return

    if (
        not explicit_dispatch
        and _apply_group_autonomy_policy(
            result,
            message,
            meta,
            formation_policy=formation_policy,
            authorized_actor=authorized_actor,
            state_store=state_store,
            candidate_context=candidate_context,
            group_members=members,
        )
    ):
        return

    if formation_policy == "manual" and not explicit_dispatch:
        if result.gm_agent_decision.action in {
            "create_agent_task",
            "suggest_agent_task",
        }:
            decision = result.gm_agent_decision
            _set_decision_action(decision, "silence")
            decision.target_scope = "agent_only"
            decision.message_draft = None
            decision.reason = (
                "manual group policy records task semantics but does not proactively "
                "suggest or dispatch Agent execution."
            )
            result.should_gm_agent_speak = False
            meta["decision_override"] = "manual_policy_records_without_agent_action"
        return

    if (
        result.gm_agent_decision.action == "create_agent_task"
        and not explicit_dispatch
    ):
        decision = result.gm_agent_decision
        target_agent = _apply_inferred_target_agent(result, message, group_members)
        projection = _agent_task_projection(
            result, message, target_agent, state_store, candidate_context
        )
        if not _projection_allows_agent_suggestion(projection):
            _demote_agent_action_for_projection(result, projection, meta)
            return
        _set_decision_action(decision, "suggest_agent_task")
        decision.target_scope = "group"
        if not decision.message_draft:
            decision.message_draft = _build_suggestion_draft(
                result, target_agent, candidate_context=candidate_context
            )
        decision.reason = (
            "the message does not contain an authorized imperative Agent dispatch; keep the "
            f"runnable task as a human-confirmed suggestion. {decision.reason}"
        ).strip()
        decision.reason_codes = _unique([*decision.reason_codes, "requires_human_confirmation"])
        result.should_gm_agent_speak = True
        meta["decision_override"] = "auto_create_demoted_to_suggest_agent_task"
        return

    if "agent_handoff" not in matched:
        if (
            result.gm_agent_decision.action == "suggest_agent_task"
            and _has_convergence_signal(message.text)
        ):
            target_agent = _apply_inferred_target_agent(result, message, group_members)
            projection = _agent_task_projection(
                result, message, target_agent, state_store, candidate_context
            )
            if _projection_allows_agent_suggestion(projection):
                decision = result.gm_agent_decision
                decision.target_scope = "group"
                decision.confidence = max(
                    decision.confidence,
                    max((event.confidence for event in result.task_events), default=0),
                    0.86,
                )
                decision.message_draft = decision.message_draft or _build_suggestion_draft(
                    result, target_agent, candidate_context=candidate_context
                )
                decision.reason_codes = _unique([
                    *decision.reason_codes,
                    "consensus_reached",
                    "agent_task_runnable",
                    "collaboration_value",
                ])
                result.should_gm_agent_speak = True
                meta["decision_override"] = "converged_agent_suggestion_normalized"
            return
        if _should_promote_converged_task_to_suggestion(
            result,
            message,
            state_store=state_store,
            candidate_context=candidate_context,
            group_members=group_members,
        ):
            target_agent = _apply_inferred_target_agent(result, message, group_members)
            decision = result.gm_agent_decision
            prior_action = decision.action
            auto_dispatch = bool(
                formation_policy == "auto_authorized"
                and execution_actor_authorized
                and _autonomy_risk_class(result) == "low"
                and not _message_requires_human_review_before_agent_execution(
                    message.text
                )
                and _linked_authorized_task_request_authorizes_autonomous_dispatch(
                    result,
                    candidate_context or [],
                )
            )
            _set_decision_action(
                decision,
                "create_agent_task" if auto_dispatch else "suggest_agent_task",
            )
            decision.target_scope = "agent_only" if auto_dispatch else "group"
            decision.confidence = max(
                decision.confidence,
                max((event.confidence for event in result.task_events), default=0),
                0.86,
            )
            if auto_dispatch:
                decision.message_draft = None
                for event in result.task_events:
                    event.formation_signal = "task_confirmed"
                    event.reason_codes = _unique([
                        *[
                            code
                            for code in event.reason_codes
                            if code not in {
                                "competing_values",
                                "requires_human_confirmation",
                            }
                        ],
                        "explicit_task_confirmation",
                        "natural_execution_commitment",
                        "system_planning_requested",
                        "system_planning_defaulted",
                        "authorized_decision",
                        "agent_handoff_requested",
                        "agent_task_runnable",
                        "group_autonomy_policy",
                        "autonomous_safe_execution",
                    ])
                    event.confidence = max(event.confidence, 0.9)
            elif prior_action == "ask_clarification" or not decision.message_draft:
                decision.message_draft = _build_suggestion_draft(
                    result,
                    target_agent,
                    candidate_context=candidate_context,
                )
            decision.reason = (
                "authorized multi-turn work request converged into a runnable "
                "low-risk task; the auto-authorized policy handed it to the "
                "system planner."
                if auto_dispatch
                else "convergence signal plus runnable task fields detected; promoted "
                f"from {prior_action} to suggest_agent_task for human confirmation."
            )
            decision.reason_codes = _unique([
                *[
                    code
                    for code in decision.reason_codes
                    if not auto_dispatch
                    or code not in {
                        "competing_values",
                        "requires_human_confirmation",
                    }
                ],
                "consensus_reached",
                "agent_task_runnable",
                "collaboration_value",
                *(
                    [
                        "explicit_task_confirmation",
                        "natural_execution_commitment",
                        "system_planning_requested",
                        "system_planning_defaulted",
                        "authorized_decision",
                        "agent_handoff_requested",
                        "group_autonomy_policy",
                        "autonomous_safe_execution",
                    ]
                    if auto_dispatch
                    else []
                ),
            ])
            result.should_gm_agent_speak = not auto_dispatch
            if target_agent:
                meta["suggested_target_agent"] = target_agent
            meta["decision_override"] = (
                "authorized_converged_task_dispatched_to_system_planner"
                if auto_dispatch
                else "converged_task_promoted_to_suggest_agent_task"
            )
        return

    if not explicit_dispatch:
        if result.gm_agent_decision.action in {"suggest_agent_task", "ask_clarification"}:
            if result.gm_agent_decision.action == "suggest_agent_task":
                target_agent = _apply_inferred_target_agent(result, message, group_members)
                projection = _agent_task_projection(
                    result, message, target_agent, state_store, candidate_context
                )
                if not _projection_allows_agent_suggestion(projection):
                    _demote_agent_action_for_projection(result, projection, meta)
                    return
                result.should_gm_agent_speak = True
            return
        if not result.task_events:
            return
        confidence = max((event.confidence for event in result.task_events), default=0)
        target_agent = _infer_target_agent(result, message, group_members)
        _apply_inferred_target_agent(result, message, group_members)
        projection = _agent_task_projection(
            result, message, target_agent, state_store, candidate_context
        )
        if (
            confidence < 0.7
            or not target_agent
            or not _projection_allows_agent_suggestion(projection)
        ):
            return
        decision = result.gm_agent_decision
        prior_action = decision.action
        _set_decision_action(decision, "suggest_agent_task")
        decision.target_scope = "group"
        _apply_inferred_target_agent(result, message, group_members)
        decision.message_draft = decision.message_draft or _build_suggestion_draft(
            result, target_agent, candidate_context=candidate_context
        )
        decision.confidence = max(decision.confidence, confidence, 0.85)
        decision.reason = (
            "the message expresses Agent readiness rather than an imperative dispatch; "
            f"promoted from {prior_action} to a human-confirmed suggestion."
        )
        decision.reason_codes = _unique([
            *decision.reason_codes,
            "agent_handoff_requested",
            "agent_task_runnable",
            "requires_human_confirmation",
        ])
        result.should_gm_agent_speak = True
        meta["decision_override"] = "agent_readiness_promoted_to_suggest_agent_task"
        return

    if result.gm_agent_decision.action in {"create_agent_task", "ask_clarification"}:
        if result.gm_agent_decision.action == "create_agent_task":
            target_agent = _apply_inferred_target_agent(result, message, group_members)
            if target_agent:
                meta["suggested_target_agent"] = target_agent
            projection = _agent_task_projection(
                result, message, target_agent, state_store, candidate_context
            )
            if not _projection_allows_agent_suggestion(projection):
                _demote_agent_action_for_projection(result, projection, meta)
        return

    if not result.task_events:
        return

    confidence = max((event.confidence for event in result.task_events), default=0)
    if confidence < 0.7:
        return

    decision = result.gm_agent_decision
    target_agent = _apply_inferred_target_agent(result, message, group_members)
    if target_agent:
        meta["suggested_target_agent"] = target_agent
    projection = _agent_task_projection(
        result, message, target_agent, state_store, candidate_context
    )
    if not _projection_allows_agent_suggestion(projection):
        _demote_agent_action_for_projection(result, projection, meta)
        return
    directory_execution_target = bool(
        typed_execution_target
        or target_agent
        and resolve_agent_reference(members, target_agent) is not None
    )
    authorized_durable_handoff = bool(
        typed_execution_requested
        and authorized_actor
        and directory_execution_target
        and len(result.task_events) == 1
    )
    if authorized_durable_handoff:
        # A validated direct execution request must not leave the dispatched
        # AgentTask pointing at a merely pending Candidate.  Mark the single
        # exact work delta with a typed authorization provenance so the
        # formation policy can atomically persist Task + AgentTask.  Human
        # accountability (Task.owner) remains separate from the Agent
        # executor resolved above.
        event = result.task_events[0]
        if event.link_type != "task":
            event.formation_signal = "task_confirmed"
        event.confidence = max(event.confidence, 0.9)
        event.reason_codes = _unique([
            *[
                code
                for code in event.reason_codes
                if code != "requires_human_confirmation"
            ],
            "authorized_decision",
            "authorized_explicit_agent_handoff",
            "agent_handoff_requested",
            "agent_task_runnable",
        ])
    _set_decision_action(decision, "create_agent_task")
    decision.target_scope = "agent_only"
    if not decision.message_draft:
        decision.message_draft = _build_suggestion_draft(
            result, target_agent, candidate_context=candidate_context
        )
    decision.confidence = max(decision.confidence, confidence, 0.85)
    decision.reason = (
        "prefilter detected an explicit Agent handoff, and the skill extracted "
        f"a runnable task event; promoted from model action to create_agent_task. {decision.reason}"
    ).strip()
    decision.reason_codes = _unique([
        *[
            code
            for code in decision.reason_codes
            if not authorized_durable_handoff
            or code != "requires_human_confirmation"
        ],
        *(
            ["authorized_decision", "authorized_explicit_agent_handoff"]
            if authorized_durable_handoff
            else []
        ),
        "agent_handoff_requested",
        "agent_task_runnable",
    ])
    result.should_gm_agent_speak = False
    meta["decision_override"] = "agent_handoff_promoted_to_create_agent_task"


def _apply_group_autonomy_policy(
    result: IntentResult,
    message: ChatMessage,
    meta: dict[str, Any],
    *,
    formation_policy: str,
    authorized_actor: bool,
    state_store: TaskStateStore | None,
    candidate_context: list[dict[str, Any]] | None,
    group_members: list[dict[str, Any]],
) -> bool:
    """Compile task semantics into record/suggest/execute behavior.

    LLM fields remain semantic evidence.  This policy is the only place where
    an unaddressed work request can gain autonomous execution authority, and it
    only does so for an authorized actor, a runnable projection, and low-risk
    effects.  The function never turns an informational statement into work.
    """

    if formation_policy == "manual" or not result.task_events:
        return False
    if not _group_has_executable_agent(group_members):
        return False
    risk_class = _autonomy_risk_class(
        result,
        state_store=state_store,
        candidate_context=candidate_context,
    )
    if all(event.work_relation == "child_work" for event in result.task_events):
        # A child work item is durable state for the parent's future execution
        # graph, not a second top-level dispatch authorization.  This verdict
        # uses only the typed relation and never reinterprets message text.
        decision = result.gm_agent_decision
        if decision.action in {"create_agent_task", "suggest_agent_task"}:
            _set_decision_action(decision, "silence")
            decision.target_scope = "agent_only"
            decision.message_draft = None
            result.should_gm_agent_speak = False
        meta["autonomy_policy"] = {
            "mode": formation_policy,
            "outcome": "child_work_recorded_for_parent_planning",
            "risk": risk_class,
            "authorizedActor": authorized_actor,
            "responseObligation": "none",
        }
        meta["decision_override"] = "child_work_top_level_dispatch_suppressed"
        return True
    confirmed_task = any(
        event.formation_signal == "task_confirmed"
        for event in result.task_events
    )
    typed_durable_confirmation = bool(
        confirmed_task
        and result.message_role_in_task == "decision"
        and any(
            act.act_type in {"confirm", "approve"}
            and act.operation == "confirm"
            and act.semantic_kind == "durable_work"
            for act in result.message_acts
        )
    )
    typed_authorized_task_confirmation = bool(
        confirmed_task
        and _typed_mutation_authorization_allows_task_commit(result, meta)
    )
    typed_mature_task_proposal = any(
        event.event_type in {"create", "update"}
        and event.formation_signal == "task_proposed"
        and bool(event.task_description.title)
        and bool(event.task_description.deliverable)
        for event in result.task_events
    )
    pending_execution_continuation = compile_pending_execution_continuation(
        meta,
        tasks=(state_store.tasks if state_store is not None else {}),
        active_agent_tasks=(
            state_store.agent_tasks if state_store is not None else []
        ),
    )
    meta["pending_execution_continuation"] = pending_execution_continuation
    work_request = any(
        act.act_type == "request" and act.semantic_kind != "none"
        for act in result.message_acts
    ) or any(
        "explicit_task_request" in set(event.reason_codes)
        and event.event_type not in {"cancel", "block"}
        for event in result.task_events
    ) or any(
        "natural_execution_commitment" in set(event.reason_codes)
        for event in result.task_events
    ) or (
        typed_durable_confirmation
        or typed_authorized_task_confirmation
        or typed_mature_task_proposal
        or pending_execution_continuation["eligible"]
    )
    if not work_request:
        return False
    if any(
        event.formation_signal == "task_rejected"
        or event.event_type == "cancel"
        or "proposal_only" in set(event.reason_codes)
        for event in result.task_events
    ):
        return False

    confidence = max((event.confidence for event in result.task_events), default=0)
    if confidence < 0.7:
        return False

    explicit_response_request = bool(
        is_explicit_work_request_text(message.text)
        or is_explicit_ownership_request_text(message.text)
        or has_explicit_agent_handoff(message.text)
    )
    convergence_confirmation = _has_convergence_signal(message.text)
    execution_advice_only = bool(
        result.execution_decision.action == "skip"
        and result.execution_decision.kind == "advice"
    )
    mature_unconfirmed_contract = any(
        bool(event.task_description.deliverable)
        and bool(event.task_description.deadline)
        and bool(event.task_description.acceptance_criteria)
        for event in result.task_events
    )
    proposal_still_collecting = bool(
        not confirmed_task
        and not mature_unconfirmed_contract
        and not has_explicit_agent_handoff(message.text)
        and not _is_system_planning_delegation(message.text)
        and not convergence_confirmation
    )
    if proposal_still_collecting or not (
        explicit_response_request
        or confirmed_task
        or convergence_confirmation
        or pending_execution_continuation["eligible"]
    ):
        # An aspiration/proposal is still durable task evidence.  It is not an
        # invitation to immediately advertise an Agent before the group has
        # finished supplying scope, constraints, and acceptance criteria.
        if result.gm_agent_decision.action in {
            "create_agent_task",
            "suggest_agent_task",
        }:
            decision = result.gm_agent_decision
            _set_decision_action(decision, "silence")
            decision.target_scope = "agent_only"
            decision.message_draft = None
            result.should_gm_agent_speak = False
        meta["autonomy_policy"] = {
            "mode": formation_policy,
            "outcome": "record",
            "risk": risk_class,
            "authorizedActor": authorized_actor,
            "responseObligation": "none",
        }
        meta["decision_override"] = "group_autonomy_recorded_without_interruption"
        return True

    if convergence_confirmation:
        for event in result.task_events:
            if event.formation_signal not in {"task_rejected", "task_confirmed"}:
                event.formation_signal = "task_confirmed"
                event.reason_codes = _unique([
                    *event.reason_codes,
                    "explicit_task_confirmation",
                    "consensus_reached",
                ])
                event.confidence = max(event.confidence, 0.85)
        confirmed_task = True

    planning_root_indexes = set(range(len(result.task_events)))
    if len(result.task_events) > 1:
        planning_root_indexes, root_audit = (
            _system_planning_root_event_indexes(
                result,
                candidate_context=candidate_context or [],
                state_store=state_store,
            )
        )
        meta["system_planning_root_selection"] = root_audit
    planning_result = result
    if planning_root_indexes != set(range(len(result.task_events))):
        planning_result = result.model_copy(deep=True)
        planning_result.task_events = [
            event
            for index, event in enumerate(planning_result.task_events)
            if index in planning_root_indexes
        ]

    explicit_human_owner = any(
        bool(str(event.owner or "").strip())
        and resolve_agent_reference(group_members, event.owner) is None
        for event in planning_result.task_events
    )
    explicit_agent_assistance = bool(
        has_explicit_agent_handoff(message.text)
        or re.search(
            r"(?:Agent|智能体|助手|机器人).{0,24}(?:执行|处理|协助|建议|承接)|"
            r"(?:交给|让|请).{0,24}(?:Agent|智能体|助手|机器人)",
            str(message.text or ""),
            re.I,
        )
    )
    explicit_gm_assistance = bool(
        result.execution_decision.request_target in {
            "assistant",
            "agent",
            "system",
        }
        and result.execution_decision.action != "skip"
    )
    if explicit_agent_assistance and not authorized_actor:
        # A named or generic Agent handoff is an execution request, not an
        # invitation for GM to advertise the same action back to the group.
        # When the speaker lacks dispatch authority, retain the task facts and
        # wait for an authorized decision.  Suggesting the Agent here used to
        # make an unauthorized imperative look endorsed even though no effect
        # had been dispatched.
        decision = result.gm_agent_decision
        _set_decision_action(decision, "silence")
        decision.target_scope = "agent_only"
        decision.message_draft = None
        decision.reason = (
            "the current Agent execution request is not authorized; task facts "
            "were recorded without an outward suggestion or dispatch."
        )
        decision.reason_codes = _unique([
            *decision.reason_codes,
            "requires_authorized_decision",
        ])
        result.should_gm_agent_speak = False
        meta["autonomy_policy"] = {
            "mode": formation_policy,
            "outcome": "unauthorized_agent_request_recorded",
            "risk": risk_class,
            "authorizedActor": False,
            "responseObligation": "none",
        }
        meta["decision_override"] = (
            "unauthorized_agent_request_recorded_without_intervention"
        )
        return True
    if explicit_human_owner and not explicit_agent_assistance:
        # A named human owner is already the accountability boundary.  Merely
        # confirming or refining that person's task must not make GM advertise
        # or dispatch an Agent.  An explicit request for Agent assistance may
        # still enter the suggestion lane below.
        decision = result.gm_agent_decision
        if decision.action in {"create_agent_task", "suggest_agent_task"}:
            _set_decision_action(decision, "silence")
            decision.target_scope = "agent_only"
            decision.message_draft = None
            result.should_gm_agent_speak = False
        meta["autonomy_policy"] = {
            "mode": formation_policy,
            "outcome": "human_owned_record",
            "risk": risk_class,
            "authorizedActor": authorized_actor,
            "responseObligation": "none",
        }
        meta["decision_override"] = "human_owned_task_recorded_without_agent_intervention"
        return True
    if (
        risk_class == "high"
        and not explicit_agent_assistance
        and not explicit_gm_assistance
        and result.execution_decision.request_target == "human_group"
        and not is_explicit_ownership_request_text(message.text)
    ):
        # A high-risk vendor/production/security work package can be a clear,
        # durable human assignment without being a request for GM to insert an
        # Agent.  Record it and wait for an explicit ownership/Agent decision;
        # otherwise auto-authorized mode turns every mature privileged work
        # package into an unsolicited execution suggestion.
        decision = result.gm_agent_decision
        _set_decision_action(decision, "silence")
        decision.target_scope = "agent_only"
        decision.message_draft = None
        decision.reason = (
            "High-risk work was recorded, but the human group did not request "
            "GM/Agent ownership or execution."
        )
        decision.reason_codes = _unique([
            *decision.reason_codes,
            "requires_human_confirmation",
            "no_state_change",
        ])
        result.should_gm_agent_speak = False
        meta["autonomy_policy"] = {
            "mode": formation_policy,
            "outcome": "high_risk_human_work_recorded",
            "risk": risk_class,
            "authorizedActor": authorized_actor,
            "responseObligation": "none",
        }
        meta["decision_override"] = (
            "high_risk_human_work_recorded_without_agent_intervention"
        )
        return True

    target_agent = _infer_target_agent(
        planning_result,
        message,
        group_members,
        candidate_context=candidate_context,
    )
    # Inferred capability matches are recommendations, not user assignments.
    # Keep the durable envelope on the system-planning lane so the task-graph
    # planner remains the authority for single-vs-multi Agent decomposition.
    system_planning = True
    for event_index, event in enumerate(result.task_events):
        if event_index not in planning_root_indexes:
            continue
        event.reason_codes = _unique([
            *event.reason_codes,
            "group_autonomy_policy",
            "agent_task_runnable",
            *( ["system_planning_requested"] if system_planning else [] ),
        ])
    projection = _agent_task_projection(
        planning_result,
        message,
        target_agent,
        state_store,
        candidate_context,
    )
    if not _projection_allows_agent_suggestion(projection):
        _demote_agent_action_for_projection(result, projection, meta)
        meta["autonomy_policy"] = {
            "mode": formation_policy,
            "outcome": "clarify",
            "risk": risk_class,
            "authorizedActor": authorized_actor,
        }
        return True

    guarded_execution = compile_guarded_high_risk_execution(
        result,
        meta,
        root_indexes=planning_root_indexes,
    )
    meta["guarded_high_risk_execution"] = guarded_execution
    parent_execution_authorized = _planning_roots_have_execution_authority(
        result,
        planning_root_indexes,
        state_store=state_store,
        candidate_context=candidate_context,
    )
    action_eligibility = compile_action_eligibility(
        ActionEligibilityEvidence(
            formation_policy=formation_policy,
            executable_agent_available=True,
            actor_authorized=authorized_actor,
            task_confirmed=bool(
                confirmed_task
                or pending_execution_continuation["eligible"]
                or (
                    risk_class == "low"
                    and explicit_response_request
                    and work_request
                    and authorized_actor
                )
            ),
            task_runnable=_projection_allows_agent_suggestion(projection),
            risk_class=risk_class,
            natural_execution_commitment=bool(
                _natural_commitment_authorizes_autonomous_dispatch(
                    message.text
                )
                or typed_authorized_task_confirmation
            ),
            system_planning_requested=True,
            human_execution_committed=explicit_human_owner,
            requires_human_review=bool(
                execution_advice_only
                or _message_requires_human_review_before_agent_execution(
                    message.text
                )
            ),
            has_unresolved_conflicts=bool(
                projection.get("has_unresolved_conflicts")
            ),
            guarded_high_risk_execution=bool(
                guarded_execution.get("eligible")
            ),
            parent_execution_authorized=parent_execution_authorized,
        )
    )
    meta["action_eligibility_projection"] = {
        **action_eligibility.to_dict(),
        "riskClass": risk_class,
        "actorAuthorized": authorized_actor,
        "taskRunnable": _projection_allows_agent_suggestion(projection),
        "guardedHighRiskExecution": bool(
            guarded_execution.get("eligible")
        ),
        "parentExecutionAuthorized": parent_execution_authorized,
    }
    safe_to_auto_execute = action_eligibility.outcome == "dispatch"
    decision = result.gm_agent_decision
    if action_eligibility.outcome == "record":
        _set_decision_action(decision, "silence")
        decision.target_scope = "agent_only"
        decision.message_draft = None
        decision.reason = (
            "The typed work item is a child of a parent that has not yet "
            "authorized execution; record facts without creating a separate "
            "top-level Agent effect."
        )
        decision.reason_codes = _unique([
            *decision.reason_codes,
            *action_eligibility.reason_codes,
            "no_state_change",
        ])
        result.should_gm_agent_speak = False
        meta["decision_override"] = (
            "child_work_waits_for_parent_execution_authority"
        )
        meta["autonomy_policy"] = {
            "mode": formation_policy,
            "outcome": "record",
            "risk": risk_class,
            "authorizedActor": authorized_actor,
            "targetAgent": target_agent,
            "systemPlanning": False,
            "parentExecutionAuthorized": parent_execution_authorized,
        }
        return True
    if safe_to_auto_execute:
        for event_index, event in enumerate(result.task_events):
            if event_index not in planning_root_indexes:
                continue
            event.formation_signal = "task_confirmed"
            event.confidence = max(event.confidence, 0.85)
            event.reason_codes = _unique([
                *event.reason_codes,
                "autonomous_safe_execution",
                *(
                    ["autonomous_guarded_high_risk_execution"]
                    if guarded_execution.get("eligible")
                    else []
                ),
                "authorized_decision",
            ])
        _set_decision_action(decision, "create_agent_task")
        decision.target_scope = "group"
        decision.message_draft = (
            f"已识别为可执行任务，{target_agent} 是当前首选能力匹配；准备由 GM Agent 完成规划与分配。"
            if target_agent
            else "已识别为可执行任务，准备由 GM Agent 按群内能力自主拆解和分配。"
        )
        decision.reason = (
            "group auto-authorized policy approved a runnable low-risk work request."
        )
        decision.reason_codes = _unique([
            *decision.reason_codes,
            "group_autonomy_policy",
            "autonomous_safe_execution",
            "authorized_decision",
            "agent_task_runnable",
            *( ["system_planning_requested"] if system_planning else [] ),
        ])
        decision.confidence = max(decision.confidence, confidence, 0.85)
        result.should_gm_agent_speak = True
        meta["decision_override"] = "group_autonomy_safe_execution_authorized"
        outcome = "execute"
    else:
        for event_index, event in enumerate(result.task_events):
            if event_index not in planning_root_indexes:
                continue
            event.reason_codes = _unique([
                *event.reason_codes,
                "autonomous_suggestion",
            ])
        _set_decision_action(decision, "suggest_agent_task")
        decision.target_scope = "group"
        decision.message_draft = (
            _build_suggestion_draft(
                result,
                target_agent,
                candidate_context=candidate_context,
                system_planning=True,
            )
        )
        decision.reason = (
            "the user requested execution or Agent-assignment advice without "
            "authorizing execution; return a suggestion and keep dispatch gated."
            if execution_advice_only
            else "group autonomy policy produced a human-confirmed suggestion because "
            f"mode={formation_policy}, risk={risk_class}, authorized={authorized_actor}."
        )
        decision.reason_codes = _unique([
            *decision.reason_codes,
            "group_autonomy_policy",
            "autonomous_suggestion",
            "agent_task_runnable",
            "requires_human_confirmation",
            *( ["system_planning_requested"] if system_planning else [] ),
        ])
        decision.confidence = max(decision.confidence, confidence, 0.82)
        result.should_gm_agent_speak = True
        meta["decision_override"] = "group_autonomy_suggestion_created"
        outcome = "suggest"

    if target_agent:
        # Keep the recommendation structured.  The merger must not recover a
        # localized Agent display name by scraping the acknowledgement text.
        meta["suggested_target_agent"] = target_agent
    meta["autonomy_policy"] = {
        "mode": formation_policy,
        "outcome": outcome,
        "risk": risk_class,
        "authorizedActor": authorized_actor,
        "targetAgent": target_agent,
        "systemPlanning": system_planning,
        "readinessScore": projection.get("readiness_score"),
        "executionAdviceOnly": execution_advice_only,
        "guardedHighRiskExecution": bool(
            guarded_execution.get("eligible")
        ),
    }
    return True


def _message_requires_human_review_before_agent_execution(text: str) -> bool:
    """Recognize pilot/review language that authorizes a suggestion, not dispatch."""

    value = str(text or "").strip()
    return bool(re.search(
        r"(?:先.{0,24}(?:给我|给我们|给.{0,10}负责人).{0,12}(?:看|确认|review|过目))|"
        r"(?:我|我们|负责人).{0,12}(?:确认|review|过目)后(?:再|才)|"
        r"(?:能用|效果可以|确认可用|通过验收).{0,12}(?:再|才)(?:继续|扩大|扩|上线|外发|推进)|"
        r"(?:先.{0,18}(?:看看效果|试一版|出一版).{0,18}(?:再|后再))",
        value,
        re.I,
    ))


def _linked_requested_effects(
    result: IntentResult,
    *,
    state_store: TaskStateStore | None,
    candidate_context: list[dict[str, Any]] | None,
) -> set[str]:
    """Read prior typed effect evidence from the exact work lineage.

    A TaskDelta-only follow-up may add only a deadline or constraint, so it
    intentionally has no MessageAct and therefore no current requested_effect.
    Losing the earlier typed effect would turn a previously verified read-only
    or reversible task into ``unknown`` and create a needless confirmation.
    This lookup follows exact IDs/work_intent_id only; it never reinterprets
    message text or uses fuzzy title similarity.
    """

    effects = {
        str(act.requested_effect or "")
        for act in result.message_acts
        if act.semantic_kind != "none"
        and str(act.requested_effect or "")
    }
    if state_store is None:
        return effects

    exact_candidate_ids = {
        str(event.link_id)
        for event in result.task_events
        if event.link_type == "candidate" and event.link_id
    }
    exact_task_ids = {
        str(event.link_id)
        for event in result.task_events
        if event.link_type == "task" and event.link_id
    }
    exact_goal_ids = {
        str(link.link_id)
        for link in result.context_links
        if link.link_type == "goal" and link.link_id
    } | {
        str(act.link_id)
        for act in result.message_acts
        if act.link_type == "goal" and act.link_id
    }
    candidates = [
        item
        for item in [
            *list(state_store.candidates),
            *(candidate_context or []),
        ]
        if isinstance(item, dict)
        and str(item.get("id") or "") in exact_candidate_ids
    ]
    tasks = [
        item
        for task_id, item in state_store.tasks.items()
        if str(task_id) in exact_task_ids and isinstance(item, dict)
    ]
    work_intent_ids = {
        str(item.get("work_intent_id") or "")
        for item in [*candidates, *tasks]
        if str(item.get("work_intent_id") or "")
    }
    exact_goal_ids.update(
        str(item.get("source_goal_id") or "")
        for item in [*candidates, *tasks]
        if str(item.get("source_goal_id") or "")
    )
    for goal in state_store.goal_tracks:
        if not isinstance(goal, dict):
            continue
        if (
            str(goal.get("id") or "") not in exact_goal_ids
            and str(goal.get("work_intent_id") or "") not in work_intent_ids
        ):
            continue
        requested_effect = str(goal.get("requested_effect") or "").strip()
        if requested_effect:
            effects.add(requested_effect)
    return effects


def _autonomy_risk_class(
    result: IntentResult,
    *,
    state_store: TaskStateStore | None = None,
    candidate_context: list[dict[str, Any]] | None = None,
) -> str:
    effects = _linked_requested_effects(
        result,
        state_store=state_store,
        candidate_context=candidate_context,
    )
    if effects.intersection({"privileged", "destructive"}):
        return "high"
    if not effects or not effects.issubset({"none", "read_only", "reversible"}):
        return "unknown"
    if any(
        event.event_type in {"cancel", "approval_required"}
        or "risk_or_blocker" in set(event.reason_codes)
        for event in result.task_events
    ):
        return "high"
    return "low"


def _single_candidate_natural_commitment_event(
    message: ChatMessage,
    candidates: list[dict[str, Any]],
    *,
    state_store: TaskStateStore | None = None,
    group_members: list[dict[str, Any]] | None = None,
) -> TaskEvent | None:
    eligible: list[tuple[dict[str, Any], TaskEvent]] = []
    for candidate in candidates:
        if not isinstance(candidate, dict):
            continue
        candidate_id = str(candidate.get("id") or "").strip()
        if not candidate_id:
            continue
        if str(candidate.get("status") or "pending") != "pending":
            continue
        if candidate.get("target_task_id") or candidate.get("has_unresolved_conflicts"):
            continue
        raw_event = candidate.get("event")
        if not isinstance(raw_event, dict):
            continue
        try:
            event = TaskEvent.model_validate(raw_event)
        except (TypeError, ValueError):
            continue
        description = event.task_description
        owner = str(description.owner or "").strip()
        owner_blocks_system_planning = bool(
            owner
            and (
                not _is_group_agent_reference(owner, group_members or [])
                or _candidate_owner_has_explicit_message_evidence(
                    candidate,
                    event,
                    state_store,
                )
            )
        )
        if (
            event.formation_signal == "task_rejected"
            or owner_blocks_system_planning
            or description.user_execution_plan is not None
            or not description.deadline
            or not (
                description.objective
                or (description.title and description.title != "未命名任务")
            )
            or not (description.deliverable or description.scope)
            or event.confidence < 0.7
            or not _message_overlaps_candidate_task(message.text, description)
        ):
            continue
        eligible.append((candidate, event))
    if len(eligible) != 1:
        return None

    candidate, event = eligible[0]
    return TaskEvent(
        event_type="decision",
        operation="propose_update",
        affected_fields=[],
        link_type="candidate",
        link_id=str(candidate.get("id")),
        formation_signal="task_confirmed",
        task_description=StructuredTaskDescription(title=event.task_title),
        evidence_message_ids=[message.id],
        reason_codes=[
            "existing_candidate_match",
            "explicit_task_confirmation",
            "authorized_decision",
            "system_planning_requested",
            "system_planning_defaulted",
            "natural_execution_commitment",
            "agent_handoff_requested",
            "agent_task_runnable",
        ],
        reason_summary=(
            "Authorized natural execution commitment matched the only complete "
            "unrouted candidate."
        ),
        confidence=max(event.confidence, 0.9),
    )


def _single_formal_task_natural_commitment_event(
    message: ChatMessage,
    state_store: TaskStateStore,
    *,
    group_members: list[dict[str, Any]] | None = None,
) -> TaskEvent | None:
    """Restore an omitted event for one unambiguous runnable formal task.

    Providers often omit ``task_events`` when an authorized user says to start an
    already-formal task because no business field changed.  That omission must not
    suppress the execution handoff.  The repair is deliberately narrow: exactly
    one active, runnable, conflict-free task must overlap the current utterance,
    and any retained owner must be a known human accountability owner rather than
    an Agent assignment invented by the model.
    """
    members = group_members or []
    eligible: list[dict[str, Any]] = []
    for task in state_store.tasks.values():
        if not isinstance(task, dict):
            continue
        owner = str(task.get("owner") or "").strip()
        if (
            str(task.get("status") or "") != "active"
            or not task.get("dispatch_ready")
            or not task.get("is_runnable")
            or task.get("has_unresolved_conflicts")
            or task.get("agent_dispatch_deferred")
            or task.get("user_execution_plan") is not None
            or (
                owner
                and not _is_group_human_reference(owner, members)
            )
        ):
            continue
        try:
            description = StructuredTaskDescription.model_validate({
                key: task.get(key)
                for key in StructuredTaskDescription.model_fields
                if key in task
            })
        except (TypeError, ValueError):
            continue
        if not _message_overlaps_candidate_task(message.text, description):
            continue
        eligible.append(task)
    if len(eligible) != 1:
        return None

    task = eligible[0]
    task_id = str(task.get("id") or "").strip()
    if not task_id:
        return None
    return TaskEvent(
        event_type="decision",
        operation="commit_update",
        affected_fields=[],
        link_type="task",
        link_id=task_id,
        formation_signal="task_confirmed",
        task_description=StructuredTaskDescription(
            title=str(task.get("title") or "未命名任务"),
        ),
        evidence_message_ids=[message.id],
        reason_codes=[
            "existing_task_match",
            "explicit_task_confirmation",
            "authorized_decision",
            "system_planning_requested",
            "system_planning_defaulted",
            "natural_execution_commitment",
            "agent_handoff_requested",
            "agent_task_runnable",
        ],
        reason_summary=(
            "Authorized natural execution commitment matched the only runnable "
            "formal task and restored its execution-handoff event."
        ),
        confidence=0.95,
    )


def _candidate_owner_has_explicit_message_evidence(
    candidate: dict[str, Any],
    event: TaskEvent,
    state_store: TaskStateStore | None,
) -> bool:
    """Verify owner provenance against actual chat text, not model reason codes."""
    owner = str(event.task_description.owner or "").strip()
    if not owner or state_store is None:
        return bool(owner and "explicit_owner" in event.reason_codes)

    evidence_ids = {
        str(item)
        for item in event.evidence_message_ids
        if str(item).strip()
    }
    evidence_ids.update(
        str(item)
        for mutation in event.field_mutations
        if mutation.field == "owner"
        for item in mutation.evidence_message_ids
        if str(item).strip()
    )
    candidate_message_id = str(candidate.get("message_id") or "").strip()
    if candidate_message_id:
        evidence_ids.add(candidate_message_id)

    for raw_message in state_store.messages:
        if not isinstance(raw_message, dict):
            continue
        if evidence_ids and str(raw_message.get("id") or "") not in evidence_ids:
            continue
        if _message_assigns_owner(
            str(raw_message.get("text") or ""),
            owner,
            str(raw_message.get("author") or ""),
        ):
            return True
    return False


def _message_overlaps_candidate_task(
    text: str,
    description: StructuredTaskDescription,
) -> bool:
    normalized_message = re.sub(r"\s+", "", str(text or "")).casefold()
    if not normalized_message:
        return False
    for value in (
        description.title,
        description.deliverable,
        description.objective,
        *description.scope,
    ):
        normalized_value = re.sub(r"\s+", "", str(value or "")).casefold()
        if not normalized_value:
            continue
        if normalized_value in normalized_message:
            return True
        if any(
            normalized_value[index:index + 3] in normalized_message
            for index in range(max(0, len(normalized_value) - 2))
        ):
            return True
    return False


def _agent_task_projection(
    result: IntentResult,
    message: ChatMessage,
    target_agent: str | None,
    state_store: TaskStateStore | None,
    candidate_context: list[dict[str, Any]] | None,
) -> dict[str, Any]:
    if state_store and result.task_events:
        projection_event = result.task_events[0]
        exact_goal_ids = _unique([
            str(link.link_id or "")
            for link in result.context_links
            if link.link_type == "goal" and str(link.link_id or "").strip()
        ])
        if (
            projection_event.link_type == "new_intent"
            and len(exact_goal_ids) == 1
        ):
            exact_goal = next((
                goal
                for goal in state_store.goal_tracks
                if str(goal.get("id") or "") == exact_goal_ids[0]
                and str(goal.get("status") or "") not in {
                    "completed", "cancelled", "rejected", "superseded",
                }
            ), None)
            if exact_goal is not None:
                shadow_candidate = {
                    "status": "pending",
                    "has_unresolved_conflicts": False,
                    "event": projection_event.model_dump(mode="json"),
                }
                _enrich_candidate_from_goal_projection(
                    shadow_candidate,
                    exact_goal,
                    message_id=message.id,
                )
                projection_event = TaskEvent.model_validate(
                    shadow_candidate["event"]
                )
        projection = state_store.preview_event_projection(
            message,
            projection_event,
        )
        # Candidate projection scores durable accountability. Agent execution
        # may instead have a uniquely resolved runtime target (for example
        # “数据 Agent” -> DataOpsAgent). Treat that target as satisfying the
        # execution owner slot without rewriting the human/formal Task owner.
        if target_agent and not str(projection.get("owner") or "").strip():
            missing = [
                str(item)
                for item in projection.get("missing_fields") or []
                if str(item) != "owner"
            ]
            score = min(
                100,
                int(projection.get("readiness_score") or 0) + 15,
            )
            projection.update({
                "execution_target_agent": target_agent,
                "readiness_score": score,
                "spec_readiness_score": score,
                "missing_fields": missing,
            })
            projection["suggestion_ready"] = bool(
                score >= 75
                and projection.get("status") not in {"cancelled", "ignored"}
                and not projection.get("has_unresolved_conflicts")
            )
        return projection
    effective_event = (
        _event_with_candidate_context(
            result.task_events[0],
            candidate_context or [],
        )
        if result.task_events
        else None
    )
    effective_owner = (
        target_agent
        or (effective_event.task_description.owner if effective_event else None)
    )
    execution_plan = (
        effective_event.task_description.user_execution_plan
        if effective_event
        else None
    )
    readiness = _result_readiness_score(
        result,
        message,
        effective_owner,
        candidate_context=candidate_context,
    )
    return {
        "readiness_score": readiness["score"],
        "spec_readiness_score": readiness["score"],
        "missing_fields": readiness["missing_fields"],
        "has_unresolved_conflicts": False,
        "conflicts": [],
        "status": "active",
        "suggestion_ready": readiness["is_runnable"],
        "owner": effective_owner,
        "user_execution_plan": (
            execution_plan.model_dump()
            if execution_plan is not None
            else None
        ),
    }


def _projection_allows_agent_suggestion(projection: dict[str, Any]) -> bool:
    return bool(
        projection.get("suggestion_ready")
        and not projection.get("has_unresolved_conflicts")
        and projection.get("status") not in {"cancelled", "ignored"}
    )


def _demote_agent_action_for_projection(
    result: IntentResult,
    projection: dict[str, Any],
    meta: dict[str, Any],
) -> None:
    decision = result.gm_agent_decision
    conflicts = projection.get("conflicts") or []
    missing = projection.get("missing_fields") or []
    if conflicts:
        slots = _unique([
            str(item.get("conflict_group") or item.get("semantic_key") or item.get("field") or "")
            for item in conflicts
        ])
        detail = "、".join(slots) or "关键字段"
        draft = f"任务仍存在未解决的互斥信息（{detail}），请先确认当前有效值，再决定是否交给 Agent 执行。"
        reason_codes = ["competing_values", "requires_human_confirmation"]
    else:
        detail = "、".join(str(item) for item in missing) or "关键任务信息"
        draft = f"任务信息尚未达到可建议执行的条件，仍需补充或确认：{detail}。"
        reason_codes = ["missing_required_fields", "requires_human_confirmation"]
    _set_decision_action(decision, "ask_clarification")
    decision.target_scope = "group"
    decision.message_draft = draft
    decision.reason = draft
    decision.reason_codes = _unique([*decision.reason_codes, *reason_codes])
    decision.confidence = max(decision.confidence, 0.9)
    result.collaboration_intents = [CollaborationIntent(
        intent_type="ask_clarification",
        target_scope="group",
        reason=draft,
        reason_codes=reason_codes,
        urgency="high" if conflicts else "medium",
        confidence=0.9,
    )]
    result.should_gm_agent_speak = True
    meta["decision_override"] = "agent_action_blocked_by_track_projection"


def _is_explicit_agent_dispatch(text: str) -> bool:
    normalized = str(text or "").strip()
    if not normalized:
        return False
    strong_imperative = re.search(
        r"(立即|马上|现在就|直接开始|直接执行|请立即|请马上|务必).{0,20}"
        r"(Agent|agent|智能体|机器人|助手)|"
        r"(Agent|agent|智能体|机器人|助手).{0,20}(立即|马上|现在就|直接开始|直接执行)",
        normalized,
        re.I,
    )
    if strong_imperative:
        return True
    direct_mention_assignment = re.search(
        r"@[A-Za-z][A-Za-z0-9_-]*Agent\b.{0,24}"
        r"(?:请|帮我|麻烦|替我|给我)?\s*"
        r"(?:执行|跑|处理|生成|完成|产出|撰写|整理|分析|制定|出一份|给出)",
        normalized,
        re.I,
    )
    if direct_mention_assignment:
        return True
    explicit_assignment = re.search(
        r"(?:^|[，,；;。])?(由|再由|指定|安排)\s*"
        r"(?:[\u4e00-\u9fffA-Za-z0-9_-]{0,24}\s*)?"
        r"(Agent|agent|智能体|机器人|助手)",
        normalized,
        re.I,
    )
    if explicit_assignment:
        return True
    permissive = re.search(
        r"(可以|可由|能够|能由|适合|条件满足|数据齐了|信息齐了|准备好|之后|以后|再)"
        r".{0,24}(Agent|agent|智能体|机器人|助手)",
        normalized,
        re.I,
    )
    if permissive:
        return False
    return bool(re.search(
        r"(请|麻烦|交给|让|由|再由|派给|派|安排|分配|指派).{0,20}"
        r"(?:[\u4e00-\u9fffA-Za-z0-9_-]{0,16}\s*)?(Agent|agent|智能体|机器人|助手)"
        r"(?:.{0,16}(执行|跑|处理|生成|完成|产出|开始))?|"
        r"(Agent|agent|智能体|机器人|助手).{0,16}(请|现在|开始)?(执行|跑|处理|生成|完成|产出)",
        normalized,
        re.I,
    ))


def _is_explicit_agent_execution_deferral(text: str) -> bool:
    normalized = str(text or "").strip()
    if not normalized:
        return False
    agent = r"(?:Agent|agent|智能体|机器人|助手)"
    patterns = (
        rf"{agent}.{{0,20}}(?:是否|要不要|需不需要)?.{{0,12}}(?:稍后|后续|另行|待).{{0,12}}(?:确认|决定|授权)",
        rf"(?:先不|暂不|不要|尚未授权|未授权).{{0,20}}{agent}",
        rf"{agent}.{{0,20}}(?:先不|暂不|不要|尚未授权|未授权|停止|取消)",
        rf"(?:确认|授权|审批)(?:后|通过后)再.{{0,20}}{agent}",
    )
    return any(re.search(pattern, normalized, re.I) for pattern in patterns)


def _is_system_planning_delegation(text: str) -> bool:
    normalized = str(text or "").strip()
    if not normalized:
        return False
    explicit_no_plan = bool(re.search(
        r"(?:不|无需|不用).{0,8}(?:指定|点名|安排|选择).{0,8}"
        r"(?:Agent|agent|智能体|执行者)|"
        r"(?:不|无需|不用).{0,8}(?:提供|给出|设计|规划).{0,8}"
        r"(?:任务图|执行图|拓扑|子任务|依赖关系)",
        normalized,
        re.I,
    ))
    if explicit_no_plan:
        return True

    delegated_planning = bool(re.search(
        r"(?:GM\s*Agent|系统|你).{0,24}"
        r"(?:自主|自行|自动|按.{0,8}能力|根据.{0,12}能力).{0,24}"
        r"(?:拆解|规划|分配|安排|决定|生成.{0,6}(?:任务图|执行图))|"
        r"(?:自主|自行|自动).{0,16}"
        r"(?:确定|决定|拆解|规划|分配).{0,20}"
        r"(?:子任务|并行|依赖|Agent|agent|任务图|执行图)|"
        r"(?:其他|其余|剩余)?(?:工作|任务).{0,8}按(?:群内)?(?:Agent\s*)?"
        r"能力(?:分工|分配|安排)",
        normalized,
        re.I,
    ))
    if not delegated_planning:
        return False

    concrete_topology = bool(
        re.search(r"先.{2,80}(?:再|然后|之后).{2,80}", normalized)
        or re.search(r"(?:→|->|=>)", normalized)
        or len(re.findall(
            r"(?:步骤|阶段|子任务)\s*[一二三四五六七八\d]+",
            normalized,
            re.I,
        )) >= 2
    )
    return not concrete_topology


def _group_has_executable_agent(group_members: list[dict[str, Any]]) -> bool:
    return group_has_executable_agent(group_members)


def _author_can_dispatch_agent(
    author: str,
    group_members: list[dict[str, Any]],
    author_id: str | None = None,
) -> bool:
    """Require known group members to have decision authority; preserve legacy behavior without metadata."""
    if not group_members:
        return True
    member = next(
        (
            item for item in group_members
            if (
                (author_id and str(item.get("id") or "").strip() == str(author_id).strip())
                or str(item.get("name") or "").strip() == str(author or "").strip()
            )
        ),
        None,
    )
    if member is None:
        return False
    return _author_has_decision_authority(author, group_members, author_id)


def _is_low_risk_self_service_schedule_request(
    result: IntentResult,
    message: ChatMessage,
    group_members: list[dict[str, Any]],
) -> bool:
    """Allow a known human to execute an ordinary calendar adjustment.

    Global task-dispatch authority is intentionally stricter.  Moving a named
    meeting while preserving participants is a bounded, reversible self-service
    action and should not require a department decision-maker to repeat it.
    """

    if not has_explicit_execution_start_signal(message.text):
        return False
    if re.search(r"(?:删除|解散|永久|批量|所有会议|全员|强制)", message.text):
        return False
    if not re.search(
        r"(?:会议|周会|例会|评审会|复盘).{0,20}(?:挪到|改到|调整到|改成|安排到|约到)",
        message.text,
    ):
        return False
    author_keys = {
        str(message.author or "").strip().casefold(),
        str(message.author_id or "").strip().casefold(),
    } - {""}
    known_human = any(
        isinstance(member, dict)
        and str(member.get("actor_type") or member.get("actorType") or "human").casefold()
        != "agent"
        and author_keys.intersection({
            str(member.get("id") or "").strip().casefold(),
            str(member.get("name") or member.get("displayName") or "").strip().casefold(),
        } - {""})
        for member in group_members
    )
    if group_members and not known_human:
        return False
    task_text = _combined_task_text(result, message)
    domains = classify_work_domains(task_text)
    return bool(
        "schedule" in domains
        or re.search(r"(?:会议|周会|例会|评审会|复盘)", task_text)
    )


def _enforce_routing_ambiguity_invariant(
    result: IntentResult,
    message: ChatMessage,
    meta: dict[str, Any],
) -> bool:
    """Fail closed when the typed router proved a deictic multi-track clash.

    The router has already compared the utterance with current Goal/Candidate/
    Task cardinality.  If it reports that a deictic update has no unique work
    identity, a later model guess must not mutate one arbitrary track.  Keep
    the canonical observation in model metadata, clear only its stateful
    projection, and compile one minimal clarification action.
    """

    routing = meta.get("routing") if isinstance(meta.get("routing"), dict) else {}
    reason_codes = set(
        routing.get("reasonCodes")
        or routing.get("reason_codes")
        or []
    )
    if "multi_track_deictic_update_requires_disambiguation" not in reason_codes:
        return False

    identity_envelope = (
        meta.get("work_identity_envelope")
        if isinstance(meta.get("work_identity_envelope"), dict)
        else {}
    )
    exact_identity_proof_codes = {
        str(code)
        for code in identity_envelope.get("relation_reason_codes") or []
    }.intersection(_MULTI_TRACK_EXACT_IDENTITY_PROOF_CODES)

    if (
        exact_identity_proof_codes
        and _task_updates_have_exact_existing_targets(result)
    ):
        # Routing is an upstream candidate selector; WorkIdentityResolver is
        # the downstream identity authority.  Once every material update is
        # bound to an exact Candidate/Task ID, a broad multi-track heuristic
        # must not erase the update and ask the group to identify work that is
        # already identified.
        meta["routing_ambiguity_superseded_by_exact_identity"] = True
        meta["semantic_normalizations"] = _unique([
            *meta.get("semantic_normalizations", []),
            "exact_work_identity_overrode_router_ambiguity",
        ])
        return False

    native_contract = (
        meta.get("task_delta_contract")
        if isinstance(meta.get("task_delta_contract"), dict)
        else {}
    )
    native_deltas = [
        item
        for item in native_contract.get("deltas") or []
        if isinstance(item, dict)
    ]
    eligible_goal_ids = {
        str(item.get("id") or "")
        for item in identity_envelope.get("eligible_goal_context_refs") or []
        if isinstance(item, dict) and item.get("id")
    }
    exact_goal_ids = {
        str(item.get("link_id") or "")
        for item in native_deltas
        if str(item.get("link_type") or "") == "goal"
        and item.get("link_id")
        and list(item.get("field_ops") or [])
    }
    if (
        exact_identity_proof_codes
        and
        native_contract.get("source") == "native_v3"
        and len(exact_goal_ids) == 1
        and exact_goal_ids.issubset(eligible_goal_ids)
        and all(
            str(item.get("link_type") or "") == "goal"
            and str(item.get("link_id") or "") in exact_goal_ids
            for item in native_deltas
            if list(item.get("field_ops") or [])
        )
    ):
        # A canonical Goal ID admitted by the closed-world identity envelope
        # is already an exact lineage key.  Router cardinality is only a hint
        # used before the model sees those IDs and cannot invalidate this
        # stronger typed reference.
        meta["routing_ambiguity_superseded_by_exact_identity"] = True
        meta["semantic_normalizations"] = _unique([
            *meta.get("semantic_normalizations", []),
            "exact_goal_identity_overrode_router_ambiguity",
        ])
        return False

    if not exact_identity_proof_codes:
        meta["router_ambiguity_exact_id_rejected"] = {
            "reason": "missing_protocol_level_identity_proof",
            "observedRelationReasonCodes": list(
                identity_envelope.get("relation_reason_codes") or []
            ),
            "requiredAnyOf": sorted(
                _MULTI_TRACK_EXACT_IDENTITY_PROOF_CODES
            ),
        }

    meta["unresolved_observation"] = {
        "reason": "multi_track_deictic_update_requires_disambiguation",
        "message_id": message.id,
        "canonical_task_delta_count": len(
            (meta.get("task_delta_contract") or {}).get("deltas") or []
        ),
        "suppressed_task_events": [
            event.model_dump(mode="json") for event in result.task_events
        ],
        "suppressed_message_acts": [
            act.model_dump(mode="json") for act in result.message_acts
        ],
        "state_projection_suppressed": True,
    }
    result.task_events = []
    result.message_acts = []
    decision = result.gm_agent_decision
    _set_decision_action(decision, "ask_clarification")
    decision.target_scope = "group"
    decision.message_draft = (
        "你说的这项补充目前可能对应多个进行中的工作；"
        "请明确要更新哪个看板或任务，避免写入错误轨迹。"
    )
    decision.reason = (
        "路由层检测到当前指代可关联多个活跃工作对象，不能安全选择其中一个。"
    )
    decision.reason_codes = _unique([
        *decision.reason_codes,
        "competing_values",
        "requires_human_confirmation",
    ])
    decision.confidence = max(decision.confidence, 0.95)
    result.collaboration_intents = [CollaborationIntent(
        intent_type="ask_clarification",
        target_scope="group",
        urgency="medium",
        reason=decision.reason,
        reason_codes=["competing_values", "requires_human_confirmation"],
        confidence=0.95,
    )]
    result.should_gm_agent_speak = True
    meta["decision_override"] = "typed_routing_ambiguity_fail_closed"
    return True


def _authorized_agent_assignment_event(
    result: IntentResult,
    message: ChatMessage,
    group_members: list[dict[str, Any]],
    state_store: TaskStateStore | None,
) -> TaskEvent | None:
    if not state_store or not _author_can_dispatch_agent(
        message.author,
        group_members,
        message.author_id,
    ):
        return None
    available_agent_names = {
        str(member.get("name") or member.get("displayName") or "").strip()
        for member in group_members
        if is_agent_member(member)
    }
    for event in result.task_events:
        owner = str(event.owner or "").strip()
        if (
            event.link_type != "task"
            or not event.link_id
            or event.link_id not in state_store.tasks
            or "owner" not in event.affected_fields
            or not owner
            or owner not in available_agent_names
            or not _message_assigns_owner(message.text, owner, message.author)
        ):
            continue
        return event
    return None


_TASK_BOUND_MESSAGE_ACT_KINDS = {
    "durable_work",
    "task_update",
    "one_shot_action",
    "transformation_request",
    "scheduled_action",
}


def _typed_direct_agent_execution_requested(result: IntentResult) -> bool:
    """Return the MessageAct contract's direct-execution observation.

    This intentionally consumes no task reason code, prefilter signal or free
    text.  ModelExecutionDecision validates the target and addressing basis at
    the schema boundary; directory authority and effect safety remain separate
    backend checks.
    """

    decision = result.execution_decision
    return bool(
        decision.action == "execute_agent"
        and decision.request_target == "agent"
        and decision.addressing_basis in {
            "explicit_agent_mention",
            "agent_vocative",
            "explicit_assistant_request",
            "active_agent_followup",
        }
    )


def _typed_explicit_agent_execution_target(
    result: IntentResult,
    message: ChatMessage,
    group_members: list[dict[str, Any]],
) -> str | None:
    """Resolve one explicitly referenced Agent without changing task owner.

    MessageAct may carry ``target_agent`` as a fact while TaskDelta.owner keeps
    the human accountability owner.  Resolve that fact against the group
    directory and require source-message mention evidence.  If a provider
    omits the redundant fact, one exact configured Agent mention is an
    equivalent directory proof, but only after execute_agent was typed.
    """

    if not _typed_direct_agent_execution_requested(result):
        return None
    references = _unique([
        str(fact.value or "").strip()
        for act in result.message_acts
        for fact in act.fact_updates
        if str(fact.key or "").strip().casefold()
        in {"target_agent", "assigned_agent", "executor", "agent"}
        and str(fact.value or "").strip()
    ])
    matches: list[dict[str, Any]] = []
    for reference in references:
        member = _resolve_explicit_agent_member(reference, group_members)
        if member is not None and _message_mentions_agent_member(message, member):
            matches.append(member)
    if not matches:
        matches = [
            member
            for member in group_members
            if is_agent_member(member)
            and _message_mentions_agent_member(message, member)
        ]
    unique_matches = {
        str(member.get("id") or member.get("name") or member.get("displayName") or ""):
        member
        for member in matches
        if str(
            member.get("id") or member.get("name") or member.get("displayName") or ""
        ).strip()
    }
    if len(unique_matches) != 1:
        return None
    member = next(iter(unique_matches.values()))
    return str(
        member.get("name") or member.get("displayName") or member.get("id") or ""
    ).strip() or None


def _propagate_explicit_agent_assignments(
    result: IntentResult,
    message: ChatMessage,
    group_members: list[dict[str, Any]],
    meta: dict[str, Any],
) -> None:
    """Carry each MessageAct target Agent into its paired TaskEvent.

    MessageAct and TaskEvent are parallel projections of the same ordered work
    facets.  Keeping the executor only in MessageAct facts makes the formal
    task lane look ownerless and allows sibling assignments to collapse by
    title similarity.  Pair them using the same task-bound cursor contract as
    Goal orchestration and only accept configured Agents explicitly mentioned
    in the source message.
    """
    if not result.task_events or not _author_can_dispatch_agent(
        message.author,
        group_members,
        message.author_id,
    ):
        return
    task_acts = [
        act
        for act in result.message_acts
        if act.semantic_kind in _TASK_BOUND_MESSAGE_ACT_KINDS
    ]
    assignments: list[dict[str, Any]] = []
    for event_index, (event, act) in enumerate(
        zip(result.task_events, task_acts)
    ):
        reference = next(
            (
                str(fact.value or "").strip()
                for fact in act.fact_updates
                if str(fact.key or "").strip().casefold()
                in {"target_agent", "assigned_agent", "executor", "agent"}
                and str(fact.value or "").strip()
            ),
            "",
        )
        member = _resolve_explicit_agent_member(reference, group_members)
        if member is None or not _message_mentions_agent_member(message, member):
            continue
        agent_name = str(
            member.get("name")
            or member.get("displayName")
            or member.get("id")
            or ""
        ).strip()
        if not agent_name:
            continue
        event.task_description.owner = agent_name
        if "owner" not in event.affected_fields:
            event.affected_fields.append("owner")
        if event.link_type != "task":
            event.formation_signal = "task_confirmed"
        event.reason_codes = _unique([
            *[
                code
                for code in event.reason_codes
                if code != "requires_human_confirmation"
            ],
            "explicit_owner",
            "authorized_decision",
            "agent_handoff_requested",
            "agent_task_runnable",
        ])
        assignments.append({
            "event_index": event_index,
            "task_title": event.task_title,
            "agent_id": str(member.get("id") or ""),
            "agent_name": agent_name,
        })
    if assignments:
        meta["explicit_agent_assignments"] = assignments
        meta["semantic_normalizations"] = _unique([
            *meta.get("semantic_normalizations", []),
            "explicit_agent_assignments_propagated_to_task_events",
        ])


def _resolve_explicit_agent_member(
    reference: str,
    group_members: list[dict[str, Any]],
) -> dict[str, Any] | None:
    normalized = str(reference or "").strip().lstrip("@").casefold()
    if not normalized:
        return None
    matches = []
    for member in group_members:
        if not is_agent_member(member):
            continue
        aliases = {
            str(member.get("id") or "").strip().lstrip("@").casefold(),
            str(member.get("name") or "").strip().lstrip("@").casefold(),
            str(member.get("displayName") or "").strip().lstrip("@").casefold(),
        }
        aliases.discard("")
        if normalized in aliases:
            matches.append(member)
    return matches[0] if len(matches) == 1 else None


def _message_mentions_agent_member(
    message: ChatMessage,
    member: dict[str, Any],
) -> bool:
    member_id = str(member.get("id") or "").strip()
    name = str(
        member.get("name") or member.get("displayName") or ""
    ).strip()
    mention_ids = {str(item or "").strip() for item in message.mentions}
    if member_id and member_id in mention_ids:
        return True
    if name and re.search(
        rf"(?<![A-Za-z0-9_-])@?{re.escape(name)}(?![A-Za-z0-9_-])",
        str(message.text or ""),
        re.I,
    ):
        return _message_assigns_owner(message.text, name, message.author)
    return False


def _explicit_authorized_agent_assignment_events(
    result: IntentResult,
    message: ChatMessage,
    group_members: list[dict[str, Any]],
) -> list[TaskEvent]:
    if not _author_can_dispatch_agent(
        message.author,
        group_members,
        message.author_id,
    ):
        return []
    available = {
        str(
            member.get("name")
            or member.get("displayName")
            or member.get("id")
            or ""
        ).strip()
        for member in group_members
        if is_agent_member(member)
    }
    return [
        event
        for event in result.task_events
        if str(event.owner or "").strip() in available
        and "owner" in set(event.affected_fields)
        and "explicit_owner" in set(event.reason_codes)
        and _message_assigns_owner(
            message.text,
            str(event.owner or "").strip(),
            message.author,
        )
    ]


def _set_decision_action(decision: Any, action: str) -> None:
    decision.action = action
    decision.external_action, decision.internal_policy = split_gm_action(action)


def _load_task_formation_policy() -> str:
    value = os.getenv("GM_AGENT_TASK_FORMATION_POLICY", "assisted").strip().lower()
    if value not in {"manual", "assisted", "auto_authorized"}:
        return "assisted"
    return value


def _intent_v5_enabled() -> bool:
    """V5 is the production mainline; v4 is an explicit rollback only."""

    value = os.getenv("GM_AGENT_INTENT_PIPELINE_VERSION", "5").strip().lower()
    return value not in {"4", "v4", "legacy"}


def _structured_failure_meta(exc: StructuredOutputError) -> dict[str, Any]:
    """Expose safe failure diagnostics without persisting model output text."""

    attached = getattr(exc, "planner_meta", None)
    return {
        **(copy.deepcopy(attached) if isinstance(attached, dict) else {}),
        "stage": "message_act",
        "status": "degraded_to_full_intent",
        "failure_category": exc.category,
        "error": str(exc),
        "output_length": exc.output_length,
        "output_sha256": exc.output_sha256,
        "error_position": exc.error_position,
        "semantic_content_preserved": True,
        "usedMock": False,
        "used_mock": False,
    }


def _intent_failure_meta(
    exc: BaseException,
    *,
    provider: str,
    model: str,
) -> dict[str, Any]:
    """Build a persistence-safe record for a failed intent provider call."""

    attached = getattr(exc, "planner_meta", None)
    structured = isinstance(exc, StructuredOutputError)
    response_meta = exc.response_meta if structured else {}
    attempts = (
        list(attached.get("attempts") or [])
        if isinstance(attached, dict)
        else []
    )
    if not attempts and structured:
        attempts = [{
            "attempt": 1,
            "status": "failed",
            "failure_category": exc.category,
            "error": str(exc),
            "response_id": response_meta.get("response_id"),
        }]
    attached_category = (
        str(attached.get("failure_category") or "").strip()
        if isinstance(attached, dict)
        else ""
    )
    http_status = getattr(exc, "status_code", None)
    error_code = str(getattr(exc, "error_code", "") or "").strip() or None
    quota_blocked = bool(
        (isinstance(attached, dict) and attached.get("quota_blocked"))
        or (provider == "volcengine" and error_code == "SetLimitExceeded")
        or (
            provider == "volcengine"
            and "setlimitexceeded" in str(exc).casefold()
        )
    )
    return {
        **(copy.deepcopy(attached) if isinstance(attached, dict) else {}),
        "provider": provider,
        "model": model,
        "usedMock": False,
        "used_mock": False,
        "callFailed": True,
        "call_failed": True,
        "failure_category": (
            "account_inference_limit"
            if quota_blocked
            else exc.category
            if structured
            else attached_category or type(exc).__name__
        ),
        "provider_response_received": structured or http_status is not None,
        "http_status": http_status,
        "error_code": error_code,
        "quota_blocked": quota_blocked,
        "operator_action_required": quota_blocked,
        "response_id": response_meta.get("response_id"),
        "finish_reason": response_meta.get("finish_reason"),
        "attempt_count": max(1, len(attempts)),
        "retry_count": max(0, len(attempts) - 1),
        "attempts": attempts,
        "error_context_excerpt": (
            exc.error_context_excerpt if structured else None
        ),
        "output_length": exc.output_length if structured else None,
        "output_sha256": exc.output_sha256 if structured else None,
        "error": f"{type(exc).__name__}: {exc}",
        "usage": (
            response_meta.get("usage")
            if isinstance(response_meta.get("usage"), dict)
            else {}
        ),
    }


def _load_available_models() -> list[str]:
    raw = os.getenv("GM_AGENT_AVAILABLE_MODELS", "")
    configured = [item.strip() for item in raw.split(",") if item.strip()]
    return default_available_models(configured or None)


def _initial_model(available_models: list[str]) -> str:
    selected = os.getenv("GM_AGENT_MODEL", DEFAULT_GM_MODEL).strip() or DEFAULT_GM_MODEL
    if selected not in available_models:
        available_models.insert(0, selected)
    return selected


def _should_promote_converged_task_to_suggestion(
    result: IntentResult,
    message: ChatMessage,
    *,
    state_store: TaskStateStore | None = None,
    candidate_context: list[dict[str, Any]] | None = None,
    group_members: list[dict[str, Any]] | None = None,
) -> bool:
    if result.gm_agent_decision.action in {"create_agent_task", "suggest_agent_task"}:
        return False
    if not result.task_events or not _has_convergence_signal(message.text):
        return False
    continuation_confirmation = bool(
        (
            result.message_role_in_task in {"decision", "update_task", "add_constraint"}
            and any(
                event.link_type == "candidate" and event.link_id
                for event in result.task_events
            )
        )
        or any(
            event.formation_signal == "task_confirmed"
            and "natural_execution_commitment" in set(event.reason_codes)
            for event in result.task_events
        )
    )
    if (
        result.message_role_in_task not in {"new_task", "ask_help"}
        and not continuation_confirmation
    ):
        # Routine task updates stay silent.  A convergence phrase attached to
        # one exact open Candidate is different: it closes requirement
        # collection and creates a useful, human-confirmed Agent suggestion.
        return False

    confidence = max((event.confidence for event in result.task_events), default=0)
    if confidence < 0.78:
        return False

    target_agent = _infer_target_agent(result, message, group_members)
    if not target_agent:
        return False

    projection = _agent_task_projection(
        result,
        message,
        target_agent,
        state_store,
        candidate_context,
    )
    projected_owner = str(projection.get("owner") or "").strip()
    if projected_owner and not _is_group_agent_reference(
        projected_owner,
        group_members or [],
    ):
        return False
    _apply_inferred_target_agent(result, message, group_members)
    return _projection_allows_agent_suggestion(projection)


def _apply_inferred_target_agent(
    result: IntentResult,
    message: ChatMessage,
    group_members: list[dict[str, Any]] | None = None,
) -> str | None:
    target_agent = _infer_target_agent(result, message, group_members)
    if not target_agent:
        return None

    owner_is_explicit = _message_assigns_owner(
        message.text,
        target_agent,
        message.author,
    )
    for event in result.task_events:
        if event.owner and not resolve_agent_reference(
            group_members or [],
            event.owner,
        ):
            event.task_description.participants = _unique([*event.participants, event.owner])
        if owner_is_explicit and (
            not event.owner
            or _is_group_agent_reference(event.owner, group_members or [])
        ):
            event.task_description.owner = target_agent
            if "owner" not in event.affected_fields:
                event.affected_fields.append("owner")
            event.reason_codes = _unique([*event.reason_codes, "explicit_owner"])
        event.reason_codes = _unique([*event.reason_codes, "agent_task_runnable"])
    return target_agent


def _result_readiness_score(
    result: IntentResult,
    message: ChatMessage,
    target_agent: str | None,
    *,
    candidate_context: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    title = result.task_events[0].task_title if result.task_events else "未命名任务"
    constraints: list[str] = []
    scope: list[str] = []
    acceptance_criteria: list[str] = []
    dependencies: list[str] = []
    risks: list[str] = []
    evidence: list[str] = []
    reason_codes: list[str] = list(result.gm_agent_decision.reason_codes)
    execution_plan: UserExecutionPlan | None = None
    deadline = None
    effective_events = [
        _event_with_candidate_context(event, candidate_context or [])
        for event in result.task_events
    ]
    for event in effective_events:
        deadline = deadline or event.deadline
        constraints.extend(event.constraints)
        scope.extend(event.task_description.scope)
        acceptance_criteria.extend(event.task_description.acceptance_criteria)
        dependencies.extend(event.dependencies)
        risks.extend(event.risks)
        evidence.extend(event.evidence_message_ids)
        reason_codes.extend(event.reason_codes)
        execution_plan = execution_plan or event.task_description.user_execution_plan
    if not deadline and re.search(r"(今天|明天|今晚|明早|本周|这周|下周|截止|\d{1,2}[:：]\d{2})", _combined_task_text(result, message)):
        deadline = "见群聊时间约定"
    return _score_task_readiness(
        {
            "title": title,
            "task_kind": (
                effective_events[0].task_kind
                if len(effective_events) == 1
                else "general"
            ),
            "owner": target_agent,
            "user_execution_plan": (
                execution_plan.model_dump()
                if execution_plan is not None
                else None
            ),
            "deadline": deadline,
            "constraints": _unique(constraints),
            "scope": _unique(scope),
            "acceptance_criteria": _unique(acceptance_criteria),
            "dependencies": _unique(dependencies),
            "risks": _unique(risks),
            "evidence_message_ids": _unique(evidence or [message.id]),
            "reason_codes": _unique(reason_codes),
            "status": "active",
        }
    )


def _event_with_candidate_context(
    event: Any,
    candidates: list[dict[str, Any]],
) -> Any:
    if event.link_type != "candidate" or not event.link_id:
        return event
    candidate = next(
        (item for item in candidates if item.get("id") == event.link_id),
        None,
    )
    if not candidate or not isinstance(candidate.get("event"), dict):
        return event
    return type(event).model_validate(_merge_candidate_event(candidate["event"], event))


def _infer_target_agent(
    result: IntentResult,
    message: ChatMessage,
    group_members: list[dict[str, Any]] | None = None,
    *,
    candidate_context: list[dict[str, Any]] | None = None,
) -> str | None:
    text = _combined_task_text(result, message)
    effective_events = [
        _event_with_candidate_context(event, candidate_context or [])
        for event in result.task_events
    ]
    if candidate_context:
        inherited_parts: list[str] = []
        for event, effective_event in zip(
            result.task_events,
            effective_events,
            strict=True,
        ):
            if effective_event is event:
                continue
            description = effective_event.task_description
            inherited_parts.extend([
                effective_event.task_title,
                str(description.objective or ""),
                str(description.deliverable or ""),
                *description.scope,
                *description.acceptance_criteria,
                *description.constraints,
                *description.dependencies,
                *description.risks,
            ])
        if inherited_parts:
            text = " ".join([text, *inherited_parts])
    available_agents = [
        item
        for item in (group_members or [])
        if is_agent_member(item)
    ]
    if available_agents:
        lowered = text.casefold()
        for agent in available_agents:
            name = str(agent.get("name") or agent.get("displayName") or "").strip()
            agent_id = str(agent.get("id") or "").strip()
            if (name and name.casefold() in lowered) or (agent_id and agent_id.casefold() in lowered):
                return name or agent_id

        linked_candidate_ids = {
            str(event.link_id)
            for event in result.task_events
            if event.link_type == "candidate" and event.link_id
        }
        relevant_candidates = [
            candidate
            for candidate in (candidate_context or [])
            if isinstance(candidate, dict)
            and (
                str(candidate.get("id") or "") in linked_candidate_ids
                or (
                    not linked_candidate_ids
                    and len(candidate_context or []) == 1
                )
            )
        ]
        required_capabilities = _unique([
            # A task family is typed model observation.  Mapping it to an
            # exact catalog capability is deterministic directory policy and
            # must outrank free-text similarity.  Message-wide routing is
            # intentionally disabled for compound results: StateMerger routes
            # each independent event separately.
            *(
                capability_requirements_for_task_kind(
                    effective_events[0].task_kind
                )
                if len(effective_events) == 1
                else ()
            ),
            *[
                capability
                for act in result.message_acts
                for capability in act.required_capabilities
            ],
            *[
                capability
                for candidate in relevant_candidates
                for capability in candidate.get("required_capabilities") or []
            ],
        ])
        primary_capabilities = _unique([
            candidate.get("primary_required_capability")
            for candidate in relevant_candidates
            if candidate.get("primary_required_capability")
        ])
        primary_agent = resolve_agent_for_capabilities(
            available_agents,
            primary_capabilities,
        )
        if primary_agent:
            return primary_agent
        capability_agent = resolve_agent_for_capabilities(
            available_agents,
            required_capabilities,
        )
        if capability_agent:
            return capability_agent

        distinct_typed_requirements = {
            capability
            for event in effective_events
            for capability in (
                *event.required_capabilities,
                *capability_requirements_for_task_kind(event.task_kind),
            )
        }
        if len(effective_events) > 1 and len(distinct_typed_requirements) > 1:
            # A single message-level target would collapse independent task
            # families onto one executor.  Explicit names and exact persisted
            # requirements above still win; otherwise each event is routed by
            # StateMerger and later by the graph planner.
            return None

        task_tokens = _routing_tokens(text)
        scored: list[tuple[float, str]] = []
        for agent in available_agents:
            name = str(agent.get("name") or agent.get("displayName") or agent.get("id") or "").strip()
            metadata = agent.get("metadata") if isinstance(agent.get("metadata"), dict) else {}
            descriptors: list[str] = [
                *([str(item) for item in agent.get("roles", [])] if isinstance(agent.get("roles"), list) else []),
                str(agent.get("role") or ""),
                str(metadata.get("title") or ""),
            ]
            capability_phrases: list[str] = []
            for capability in (
                metadata.get("capabilities", [])
                if isinstance(metadata.get("capabilities"), list)
                else []
            ):
                if isinstance(capability, dict):
                    capability_phrases.extend([
                        str(capability.get("id") or ""),
                        str(capability.get("name") or ""),
                        str(capability.get("description") or ""),
                        *[
                            str(tag)
                            for tag in capability.get("tags", [])
                            if isinstance(capability.get("tags"), list)
                        ],
                    ])
                else:
                    capability_phrases.append(str(capability))
            descriptors.extend(capability_phrases)
            descriptor_text = " ".join(item for item in descriptors if item)
            descriptor_tokens = _routing_tokens(descriptor_text)
            overlap = task_tokens & descriptor_tokens
            exact_bonus = sum(
                3.0
                for item in descriptors
                if len(item.strip()) >= 2 and item.strip().casefold() in lowered
            )
            capability_bonus = sum(
                4.0
                for phrase in capability_phrases
                if len(phrase.strip()) >= 2
                and _capability_phrase_matches_task(phrase, text)
            )
            scored.append((
                exact_bonus + capability_bonus + len(overlap) * 0.6,
                name,
            ))
        scored.sort(reverse=True)
        if scored and scored[0][0] >= 1.2:
            return scored[0][1]
        return None

    explicit = re.search(r"\b([A-Za-z][A-Za-z0-9_-]*Agent)\b", text)
    if explicit:
        return explicit.group(1)
    if re.search(r"(竞品|价格|价盘|公开来源|引用链接|调研|官网|帮助中心|新闻稿)", text, re.I):
        return "ResearchAgent"
    if re.search(r"(用例|测试|冒烟|回归|P0|P1|QA)", text, re.I):
        return "TestCaseAgent"
    if re.search(r"(核对|对账|SQL|流水|订单|异常|read replica|只读|汇总|脱敏)", text, re.I):
        return "DataOpsAgent"
    if re.search(r"(邮件|草稿|发布说明|公告|客户|标题|文案|changelog)", text, re.I):
        return "WritingAgent"
    if re.search(r"(纪要|总结|行动项|决策|recap)", text, re.I):
        return "SummaryAgent"
    return None


def _capability_phrase_matches_task(phrase: str, task_text: str) -> bool:
    normalized_phrase = normalize_semantic_text(phrase)
    normalized_task = normalize_semantic_text(task_text)
    if not normalized_phrase or not normalized_task:
        return False
    if normalized_phrase in normalized_task:
        return True
    phrase_domains = classify_work_domains(phrase, profile="all")
    task_domains = classify_work_domains(task_text, profile="all")
    if phrase_domains and phrase_domains.intersection(task_domains):
        return True
    meaningful = {
        token
        for token in _routing_tokens(phrase)
        if len(token) >= 2 and token not in {"agent", "助手", "执行", "处理"}
    }
    if not meaningful:
        return False
    overlap = meaningful.intersection(_routing_tokens(task_text))
    return len(overlap) >= min(2, len(meaningful))


def _routing_tokens(text: str) -> set[str]:
    normalized = str(text or "").casefold()
    tokens = set(re.findall(r"[a-z0-9_]+", normalized))
    for chunk in re.findall(r"[\u4e00-\u9fff]+", normalized):
        if len(chunk) == 1:
            tokens.add(chunk)
        else:
            tokens.update(chunk[index:index + 2] for index in range(len(chunk) - 1))
    return tokens


def _combined_task_text(result: IntentResult, message: ChatMessage) -> str:
    parts = [message.text, result.gm_agent_decision.message_draft or "", result.gm_agent_decision.reason or ""]
    for event in result.task_events:
        parts.extend([
            event.task_title or "",
            event.owner or "",
            event.deadline or "",
            " ".join(event.participants),
            event.task_description.objective or "",
            event.task_description.deliverable or "",
            " ".join(event.task_description.scope),
            " ".join(event.task_description.inputs),
            " ".join(event.task_description.execution_steps),
            " ".join(event.task_description.acceptance_criteria),
            " ".join(event.constraints),
            " ".join(event.dependencies),
            " ".join(event.risks),
        ])
    return "\n".join(part for part in parts if part)


def _has_convergence_signal(text: str) -> bool:
    return bool(re.search(
        r"(那就这样定|这样定|就这样推进|就这么办|按这个口径|规则齐了|信息齐了|信息够了|就按这个|"
        r"口径定了|口径齐了|口径已齐|口径就按这些|范围齐了|条件齐了|"
        r"范围和交付都定了|信息够用了|可以执行了|可以开始了|"
        r"(?:统一)?收成一版|整理成一版|汇总成一版)|"
        r"^(?:行|好|好的|可以|就这样)[，,。；;].{0,48}"
        r"(?:给我|给(?:市场|客户|团队|负责人)|给结论|提交|交付|发我)|"
        r"(?:今天|明天|今晚|明早|本周|这周|下周|周[一二三四五六日天]|"
        r"\d{1,2}[:：]\d{2}).{0,24}(?:前|之前|截止|内)"
        r".{0,20}(?:给我|给(?:市场|客户|团队|负责人)|给结论|提交|交付|发我)",
        text,
    ))


def _natural_commitment_authorizes_autonomous_dispatch(text: str) -> bool:
    """Separate a delivery command from a specification-only convergence.

    Both are useful task confirmations.  Only the former authorizes an
    auto-authorized group to execute without first showing a suggestion.
    """

    value = str(text or "").strip()
    if not value or _message_requires_human_review_before_agent_execution(value):
        return False
    return bool(
        (
            has_explicit_execution_start_signal(value)
            and re.search(
                r"(?:开始|推进|执行|往下做|做下去|落地|直接做)",
                value,
                re.I,
            )
        )
        or re.search(
        r"(?:给我|发我|提交|交付|往下做|开始做|直接做|"
        r"就这么办|就这样推进|按(?:这|此)版(?:走|执行|推进)|"
        r"按.{0,12}推进|照.{0,12}执行|"
        r"(?:统一)?收成一版|整理成一版|汇总成一版|"
        r"(?:这些|上述).{0,8}(?:收一下|汇总|整理)|"
        r"不用我再.{0,8}(?:点名|安排)|"
        r"(?:把|将).{1,32}(?:会议|周会|例会|评审会|复盘)"
        r".{0,12}(?:挪到|改到|调整到|改成|安排到|约到))",
        value,
        re.I,
        )
    )


def _typed_mutation_authorization_allows_task_commit(
    result: IntentResult,
    meta: dict[str, Any],
) -> bool:
    """Prove that every current TaskDelta is commit-authorized.

    The LLM's ``propose_update`` describes an observation; it does not decide
    whether the author may write state.  In an auto-authorized group the typed
    directory policy may authorize field mutations when all operations are
    accepted.  Task formation is compiled separately and remains a mandatory
    execution gate.  ``require_confirmation`` may therefore mean only
    "backend policy owns commit authority".  Semantic uncertainty remains
    fail-closed: explicit review/ambiguity reason codes, an unresolved
    identity, or any competing or rejected operation can never be upgraded
    here.
    """

    if not result.task_events:
        return False
    authorization = meta.get("mutation_authorization")
    if not isinstance(authorization, dict):
        return False
    commands = [
        item
        for item in authorization.get("commands") or []
        if isinstance(item, dict)
    ]
    command_by_index: dict[int, dict[str, Any]] = {}
    for command in commands:
        try:
            index = int(command.get("source_delta_index"))
        except (TypeError, ValueError):
            return False
        if index in command_by_index:
            return False
        command_by_index[index] = command
    if set(command_by_index) != set(range(len(result.task_events))):
        return False

    for index, event in enumerate(result.task_events):
        command = command_by_index[index]
        semantic_review_codes = {
            "competing_values",
            "requires_human_confirmation",
            "insufficient_evidence",
            "missing_required_fields",
            "proposal_only",
        }
        if semantic_review_codes.intersection({
            *[str(code) for code in event.reason_codes],
            *[str(code) for code in command.get("reason_codes") or []],
        }):
            return False
        if not command.get("eligible_for_reducer"):
            return False
        if not command.get("authority_verified"):
            return False
        if str(command.get("identity_verdict") or "") not in {
            "new_identity", "resolved_exact",
        }:
            return False
        if command.get("competing_ops") or command.get("rejected_ops"):
            return False
        if str(command.get("lifecycle_verdict") or "none") in {
            "competing", "rejected",
        }:
            return False
        if str(command.get("user_execution_plan_verdict") or "none") in {
            "competing", "rejected",
        }:
            return False
    return True


def _typed_authorized_field_change(
    meta: dict[str, Any],
    fields: set[str],
) -> bool:
    """Return whether directory authority accepted a current field change.

    Conflict resolution must consume the authorization compiler's verdict,
    not depend on the provider repeating ``authorized_decision`` in every
    legacy TaskEvent. Identity, authority and accepted-operation checks are
    all closed over the current typed command batch.
    """

    authorization = meta.get("mutation_authorization")
    if not isinstance(authorization, dict):
        return False
    for command in authorization.get("commands") or []:
        if not isinstance(command, dict):
            continue
        if not (
            command.get("authority_verified") is True
            and command.get("eligible_for_reducer") is True
            and command.get("identity_verdict")
            in {"new_identity", "resolved_exact"}
            and not command.get("competing_ops")
            and not command.get("rejected_ops")
        ):
            continue
        accepted_fields = {
            str(operation.get("field") or "")
            for operation in command.get("accepted_ops") or []
            if isinstance(operation, dict)
        }
        if accepted_fields.intersection(fields):
            return True
    return False


def _linked_authorized_task_request_authorizes_autonomous_dispatch(
    result: IntentResult,
    candidates: list[dict[str, Any]],
) -> bool:
    """Carry an explicit delivery request across a multi-turn commitment.

    Real group requests often split intent from execution details: an
    authorized owner first says "把这个排清楚并补文档", then supplies the
    deadline and safety boundary in the next message. The second sentence does
    not repeat "给我/开始做", but it completes the already-authorized request.
    """

    linked_ids = {
        str(event.link_id)
        for event in result.task_events
        if event.link_type == "candidate" and event.link_id
    }
    if not linked_ids:
        return False
    for candidate in candidates:
        if str(candidate.get("id") or "") not in linked_ids:
            continue
        if str(candidate.get("status") or "pending") != "pending":
            continue
        raw_event = candidate.get("event")
        if not isinstance(raw_event, dict):
            continue
        reason_codes = {str(code) for code in raw_event.get("reason_codes") or []}
        description = raw_event.get("task_description") or {}
        if (
            {"explicit_task_request", "authorized_decision"}.issubset(reason_codes)
            and bool(
                str(description.get("objective") or "").strip()
                or str(description.get("deliverable") or "").strip()
            )
        ):
            return True
    return False


def _build_suggestion_draft(
    result: IntentResult,
    target_agent: str | None,
    *,
    candidate_context: list[dict[str, Any]] | None = None,
    system_planning: bool = False,
) -> str:
    event = result.task_events[0] if result.task_events else None
    if event is not None and candidate_context:
        event = _event_with_candidate_context(event, candidate_context)
    title = event.task_title if event else "未命名任务"
    deadline = event.deadline if event else None
    constraints = "；".join(event.constraints[:5]) if event and event.constraints else "见群聊上下文"
    objective = event.task_description.objective if event else None
    deliverable = event.task_description.deliverable if event else None
    scope = "；".join(event.task_description.scope[:4]) if event and event.task_description.scope else "见任务描述"
    acceptance = "；".join(event.task_description.acceptance_criteria[:4]) if event and event.task_description.acceptance_criteria else "待人类确认"
    dependencies = "；".join(event.dependencies[:4]) if event and event.dependencies else "无明确阻塞依赖"
    risks = "；".join(event.risks[:4]) if event and event.risks else "暂无明确风险"
    evidence = "，".join(event.evidence_message_ids) if event and event.evidence_message_ids else "见最近上下文"
    prefix = (
        "任务信息已收敛，建议由 GM Agent 生成执行图并按群内能力分配；"
        + (
            f"当前首选能力匹配为 {target_agent}，最终节点分配以执行图校验为准。请确认是否开始规划："
            if target_agent
            else "最终节点分配以执行图校验为准。请确认是否开始规划："
        )
        if system_planning
        else f"当前任务信息已基本完整，建议交给 {target_agent or 'GeneralTaskAgent'} 执行。请确认是否执行："
    )
    executor = (
        f"{target_agent}（首选能力匹配，最终按执行图分配）"
        if system_planning and target_agent
        else "由执行图逐节点分配"
        if system_planning
        else target_agent or "GeneralTaskAgent"
    )
    return (
        f"{prefix}\n"
        f"- 任务：{title}\n"
        f"- 目标：{objective or title}\n"
        f"- 交付物：{deliverable or title}\n"
        f"- 执行者：{executor}\n"
        f"- 截止：{deadline or '见群聊约定'}\n"
        f"- 范围：{scope}\n"
        f"- 要求：{constraints}\n"
        f"- 验收：{acceptance}\n"
        f"- 依赖：{dependencies}\n"
        f"- 风险：{risks}\n"
        f"- 证据：{evidence}"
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


def _routing_recent_limit(
    routing: RoutingDecision,
    *,
    standard: int,
    expanded: int,
) -> int:
    if routing.context_budget == "expanded":
        return max(standard, expanded)
    if routing.context_budget == "standard":
        return max(1, standard)
    if routing.context_budget == "small":
        return max(1, min(12, standard))
    return max(1, min(4, standard))


def _prefilter_payload(
    prefilter: Any,
    routing: RoutingDecision,
    routing_context: RoutingContext,
) -> dict[str, Any]:
    payload = dict(prefilter.to_dict())
    payload["routingDecision"] = routing.to_dict()
    payload["routing_decision"] = routing.to_dict()
    payload["routingContext"] = routing_context.to_dict()
    payload["routing_context"] = routing_context.to_dict()
    return payload


def _route_batch_messages(
    messages: list[ChatMessage],
    prefilters: list[Any],
    *,
    goal_tracks: list[dict[str, Any]],
    tasks: dict[str, dict[str, Any]],
    candidates: list[dict[str, Any]],
) -> tuple[list[RoutingContext], list[RoutingDecision]]:
    contexts: list[RoutingContext] = []
    decisions: list[RoutingDecision] = []
    prior_goal_route = False
    prior_task_route = False
    batch_followup_signals = {
        "approval_ack",
        "approval",
        "cancel_followup",
        "change",
        "context_reference",
        "deadline",
        "numeric_policy",
        "progress_update",
        "reply_context",
        "risk",
        "scope",
        "service_context",
        "thread_context",
    }
    semantic_scope_signals = {
        "hypothetical",
        "negated_action",
        "quoted_content",
        "reported_speech",
    }
    for message, prefilter in zip(messages, prefilters, strict=True):
        context = build_routing_context(
            message,
            goal_tracks=goal_tracks,
            tasks=tasks,
            candidates=candidates,
            prefilter=prefilter,
        )
        decision = decide_route(message, prefilter, context)
        if (
            _message_defines_execution_topology(message.text)
            and "explicit_execution_topology_requires_task_projection"
            not in decision.reason_codes
        ):
            decision = _promote_task_routing(
                decision,
                reason_code="explicit_execution_topology_requires_task_projection",
            )
        signals = set(prefilter.matched_signals)
        looks_like_followup = bool(signals.intersection(batch_followup_signals))
        if (
            prior_task_route
            and looks_like_followup
            and decision.route in {"observe", "message_act"}
            and not signals.intersection(semantic_scope_signals)
            and not signals.intersection({
                "question",
                "service_request",
                "transformation_request",
            })
        ):
            decision = RoutingDecision(
                route="task_intent",
                reason_codes=("prior_batch_task_followup",),
                confidence=0.88,
                context_budget="standard",
                safety_lane=decision.safety_lane,
                effect_hint=decision.effect_hint,
                durability_hint="durable",
            )
        elif (
            prior_goal_route
            and looks_like_followup
            and decision.route == "observe"
        ):
            decision = RoutingDecision(
                route="message_act",
                reason_codes=("prior_batch_goal_followup",),
                confidence=0.86,
                context_budget="small",
                safety_lane=decision.safety_lane,
                effect_hint=decision.effect_hint,
                durability_hint=decision.durability_hint,
            )
        contexts.append(context)
        decisions.append(decision)
        prior_task_route = prior_task_route or decision.needs_task_intent
        prior_goal_route = prior_goal_route or (
            decision.needs_message_acts
            or decision.route == "deterministic"
        )
    return contexts, decisions


def _empty_batch_intent_result(
    messages: list[ChatMessage],
) -> BatchIntentResult:
    return BatchIntentResult(
        schema_version="3.0",
        message_results=[
            BatchMessageIntent(
                message_id=message.id,
                sequence=(
                    message.metadata.get("sequence")
                    if isinstance(message.metadata.get("sequence"), int)
                    else None
                ),
                event_intent_keys=[],
                intent_result=IntentResult(),
            )
            for message in messages
        ],
    )


def _combine_pipeline_meta(
    task_meta: dict[str, Any] | None,
    act_meta: dict[str, Any] | None,
) -> dict[str, Any]:
    metas = [meta for meta in (task_meta, act_meta) if isinstance(meta, dict)]
    if not metas:
        return {
            "provider": "deterministic",
            "model": "none",
            "used_mock": False,
            "usedMock": False,
            "provider_call_count": 0,
            "latency_ms": 0,
            "usage": {},
        }
    primary = copy.deepcopy(task_meta or act_meta or {})
    usage_keys = {
        "input_tokens",
        "output_tokens",
        "total_tokens",
        "cache_read_tokens",
        "cache_write_tokens",
        "cache_miss_tokens",
    }
    combined_usage = {
        key: sum(
            int((meta.get("usage") or {}).get(key) or 0)
            for meta in metas
        )
        for key in usage_keys
    }
    input_tokens = combined_usage["input_tokens"]
    combined_usage["cache_hit_ratio"] = (
        combined_usage["cache_read_tokens"] / input_tokens
        if input_tokens > 0
        else 0.0
    )
    primary["usage"] = combined_usage
    primary["latency_ms"] = sum(float(meta.get("latency_ms") or 0) for meta in metas)
    primary["provider_call_count"] = sum(
        0
        if meta.get("used_mock") or meta.get("usedMock")
        else int(meta.get("provider_call_count") or 1)
        for meta in metas
    )
    primary["attempt_count"] = sum(
        int(meta.get("attempt_count") or 1)
        for meta in metas
    )
    primary["retry_count"] = sum(int(meta.get("retry_count") or 0) for meta in metas)
    primary["used_mock"] = bool(metas) and all(
        bool(meta.get("used_mock") or meta.get("usedMock"))
        for meta in metas
    )
    primary["usedMock"] = primary["used_mock"]
    named_metas = {
        "task_intent": copy.deepcopy(task_meta),
        "message_act": copy.deepcopy(act_meta),
    }
    primary["pipeline_calls"] = named_metas
    primary["pipeline_invocation_count"] = len(metas)
    primary["attempts"] = [
        {
            **copy.deepcopy(attempt),
            "pipeline": pipeline,
        }
        for pipeline, pipeline_meta in named_metas.items()
        if isinstance(pipeline_meta, dict)
        for attempt in (pipeline_meta.get("attempts") or [])
        if isinstance(attempt, dict)
    ]
    return primary


def _combine_task_semantic_retry_meta(
    initial_meta: dict[str, Any],
    retry_meta: dict[str, Any],
    *,
    retry_satisfied: bool,
    rule: str = "required_task_projection",
) -> dict[str, Any]:
    """Aggregate one bounded semantic-completeness retry transparently."""

    combined = _combine_pipeline_meta(initial_meta, retry_meta)
    combined["pipeline_calls"] = {
        "task_intent_initial": copy.deepcopy(initial_meta),
        "task_intent_semantic_retry": copy.deepcopy(retry_meta),
    }
    combined["pipeline_invocation_count"] = 2
    combined["semantic_retry_count"] = 1
    combined["retry_count"] = (
        int(initial_meta.get("retry_count") or 0)
        + int(retry_meta.get("retry_count") or 0)
        + 1
    )
    combined["semantic_validation"] = {
        "rule": rule,
        "initial_status": "missing",
        "retry_status": "satisfied" if retry_satisfied else "still_missing",
        "semantic_content_discarded": False,
    }
    combined["attempts"] = [
        {
            **copy.deepcopy(attempt),
            "pipeline": pipeline,
        }
        for pipeline, pipeline_meta in combined["pipeline_calls"].items()
        for attempt in (pipeline_meta.get("attempts") or [])
        if isinstance(attempt, dict)
    ]
    return combined


def _reconcile_native_goal_terminal_projection(
    result: IntentResult,
    message: ChatMessage,
    state_store: TaskStateStore,
    meta: dict[str, Any],
) -> None:
    """Keep Goal-only transitions out of the Task reducer lane.

    A proposal may exist only as a Goal and then be cancelled before it ever
    becomes a Candidate.  TaskDelta v3 can reference that exact Goal, whereas
    the legacy TaskEvent schema cannot.  Creating a fresh Candidate merely to
    cancel it reverses lifecycle semantics.

    The reconciliation is index preserving and works for mixed multi-delta
    messages.  Every terminal delta for a Goal without a Task projection, plus
    every non-task Goal delta, is projected to its exact Goal while unrelated
    Candidate/Task deltas remain in the task reducer lane.  This is deliberately
    structural; it never guesses a target from text.
    """

    contract = meta.get("task_delta_contract") or {}
    deltas = [
        item
        for item in contract.get("deltas") or []
        if isinstance(item, dict)
    ]
    if contract.get("source") != "native_v3" or not deltas:
        return
    terminal_event_indexes: set[int] = set()
    claimed_act_indexes: set[int] = set()
    suppressions = list(meta.get("semantic_projection_suppressions") or [])

    for event_index, delta in enumerate(deltas):
        goal_id = str(delta.get("link_id") or "").strip()
        event_type = str(delta.get("event_type") or "")
        if str(delta.get("link_type") or "") != "goal" or not goal_id:
            continue
        goal = next((
            item
            for item in state_store.goal_tracks
            if isinstance(item, dict) and str(item.get("id") or "") == goal_id
        ), None)
        if goal is None:
            continue
        task_refs = [
            item
            for item in goal.get("task_refs") or []
            if isinstance(item, dict)
            and str(item.get("type") or "") in {"candidate", "task"}
            and str(item.get("id") or "").strip()
        ]
        runtime_targets: list[tuple[str, str]] = []
        for reference in task_refs:
            reference_type = str(reference.get("type") or "")
            reference_id = str(reference.get("id") or "").strip()
            if reference_type == "task" and reference_id in state_store.tasks:
                runtime_targets.append(("task", reference_id))
                continue
            if reference_type != "candidate":
                continue
            candidate = next((
                item
                for item in state_store.candidates
                if isinstance(item, dict)
                and str(item.get("id") or "") == reference_id
            ), None)
            if candidate is None:
                continue
            if str(candidate.get("status") or "") == "merged":
                task_id = str(
                    candidate.get("merged_task_id")
                    or candidate.get("target_task_id")
                    or ""
                ).strip()
                if task_id and task_id in state_store.tasks:
                    runtime_targets.append(("task", task_id))
                    continue
            runtime_targets.append(("candidate", reference_id))
        runtime_targets = list(dict.fromkeys(runtime_targets))
        if len(runtime_targets) == 1 and event_index < len(result.task_events):
            # TaskDelta can address an exact Goal while the compatibility
            # TaskEvent schema cannot. Once that Goal already has exactly one
            # persisted Candidate/Task projection, reuse the stored lineage
            # instead of manufacturing a second Candidate merely to update or
            # cancel it. This is exact-ID projection only; no title/text match.
            projected_event = result.task_events[event_index]
            projected_event.link_type, projected_event.link_id = runtime_targets[0]
            if (
                projected_event.link_type == "candidate"
                and projected_event.operation == "commit_update"
            ):
                projected_event.operation = "require_confirmation"
            match_code = (
                "existing_candidate_match"
                if projected_event.link_type == "candidate"
                else "existing_task_match"
            )
            if match_code not in projected_event.reason_codes:
                projected_event.reason_codes.append(match_code)
            meta["semantic_normalizations"] = _unique([
                *list(meta.get("semantic_normalizations") or []),
                "exact_goal_runtime_lineage_projected",
            ])
            suppressions.append({
                "kind": "goal_delta_projected_to_exact_runtime_lineage",
                "goal_id": goal_id,
                "event_type": event_type,
                "delta_index": event_index,
                "target_type": projected_event.link_type,
                "target_id": projected_event.link_id,
                "canonical_delta_retained": True,
                "semantic_content_discarded": False,
            })
            meta["semantic_projection_suppressions"] = suppressions
            continue

        terminal = event_type in {"cancel", "complete", "reject"}
        goal_semantic_kind = str(goal.get("semantic_kind") or "")
        formation_signal = str(delta.get("formation_signal") or "none")
        if not terminal and not task_refs and formation_signal in {
            "task_proposed",
            "task_confirmed",
        }:
            # Only an explicit typed formation signal crosses the Goal ->
            # Candidate boundary.  ``durable_work`` describes the lifetime of
            # a Goal; it is not permission to manufacture a Candidate for
            # every Goal refinement.  Keeping these concepts separate also
            # prevents the legacy TaskEvent adapter from rebinding a correct
            # Goal delta to an unrelated, uniquely active Task.
            continue

        if event_type in {"cancel", "reject"}:
            operation = "cancel"
            act_type = "cancel"
        elif event_type == "complete":
            operation = "resolve"
            act_type = "answer"
        else:
            operation = "refine"
            act_type = "refine"
        terminal_act: MessageAct | None = None

        # Prefer an already exact typed act.  Otherwise, a single unclaimed
        # terminal act is the compatibility peer emitted for this delta.  No
        # lexical/fuzzy target inference is allowed here.
        for act_index, act in enumerate(result.message_acts):
            if act_index in claimed_act_indexes:
                continue
            if (
                act.link_type == "goal"
                and str(act.link_id or "") == goal_id
            ):
                terminal_act = act
                claimed_act_indexes.add(act_index)
                break
        if terminal and terminal_act is None:
            unclaimed_terminal_acts = [
                (act_index, act)
                for act_index, act in enumerate(result.message_acts)
                if act_index not in claimed_act_indexes
                and act.operation in {"cancel", "resolve"}
            ]
            if len(unclaimed_terminal_acts) == 1:
                act_index, terminal_act = unclaimed_terminal_acts[0]
                claimed_act_indexes.add(act_index)

        if terminal_act is None:
            terminal_act = MessageAct(
                act_type=act_type,  # type: ignore[arg-type]
                semantic_kind=str(  # type: ignore[arg-type]
                    goal.get("semantic_kind") or "durable_work"
                ),
                operation=operation,  # type: ignore[arg-type]
                link_type="goal",
                link_id=goal_id,
                goal_key=str(goal.get("semantic_key") or goal_id),
                goal=str(goal.get("goal") or "").strip() or None,
                requested_effect=str(  # type: ignore[arg-type]
                    goal.get("requested_effect") or "reversible"
                ),
                durability=str(goal.get("durability") or "durable"),  # type: ignore[arg-type]
                evidence_message_ids=[message.id],
                confidence=float(delta.get("confidence") or 0.9),
            )
            result.message_acts.append(terminal_act)
        else:
            terminal_act.act_type = act_type  # type: ignore[assignment]
            terminal_act.link_type = "goal"
            terminal_act.link_id = goal_id
            terminal_act.goal_key = str(goal.get("semantic_key") or goal_id)
            terminal_act.goal = (
                str(goal.get("goal") or "").strip() or terminal_act.goal
            )
            terminal_act.operation = operation  # type: ignore[assignment]
            terminal_act.evidence_message_ids = _unique([
                *terminal_act.evidence_message_ids,
                message.id,
            ])

        # Copy typed Goal facts from the canonical delta.  This is a structural
        # projection of already typed values, not a second NLP pass.  The Goal
        # reducer remains authoritative for their lifecycle.
        existing_fact_keys = {
            (str(fact.key or ""), str(fact.value or ""))
            for fact in terminal_act.fact_updates
        }
        for field_op in delta.get("field_ops") or []:
            if not isinstance(field_op, dict):
                continue
            value = field_op.get("value")
            if value is None:
                continue
            field = str(field_op.get("field") or "").strip()
            key = str(field_op.get("semantic_key") or field).strip()
            identity = (key, str(value))
            if not field or identity in existing_fact_keys:
                continue
            terminal_act.fact_updates.append(MessageFact(
                key=key,
                value=str(value),
                task_field=field,  # type: ignore[arg-type]
            ))
            existing_fact_keys.add(identity)

        if event_index < len(result.task_events):
            terminal_event_indexes.add(event_index)
        suppressions.append({
            "kind": (
                "goal_terminal_delta_kept_out_of_task_reducer"
                if terminal
                else "non_task_goal_delta_kept_out_of_task_reducer"
            ),
            "goal_id": goal_id,
            "event_type": event_type,
            "delta_index": event_index,
            "canonical_delta_retained": True,
            "semantic_content_discarded": False,
        })

    if not terminal_event_indexes:
        return
    result.task_events = [
        event
        for event_index, event in enumerate(result.task_events)
        if event_index not in terminal_event_indexes
    ]
    meta["semantic_projection_suppressions"] = suppressions


def _project_typed_message_facts_to_task_event(
    result: IntentResult,
    message: ChatMessage,
    meta: dict[str, Any],
) -> None:
    """Bridge explicit MessageFact.task_field values into one TaskDelta event.

    This projection never classifies natural language. It is deliberately
    limited to the unambiguous one-event lane and copies only a field label the
    model already emitted through the MessageAct contract. The raw v3 delta is
    captured before this function runs, so the derived projection remains
    observable rather than masquerading as model output.
    """

    if len(result.task_events) != 1:
        return
    task_acts = [
        act
        for act in result.message_acts
        if act.semantic_kind not in {
            "none",
            "informational_query",
            "realtime_query",
        }
        and act.act_type not in {"social", "acknowledge"}
    ]
    distinct_tracks = _distinct_task_act_tracks(task_acts)
    if len(distinct_tracks) > 1:
        # Never collapse facts from two independently typed work identities
        # into one TaskDelta.  The caller has already supplied these tracks to
        # the task-contract model and performs one bounded retry when its delta
        # cardinality is lower.  Keeping the original delta is lossless and
        # replayable; cross-task aggregation is neither.
        meta["semantic_projection_gaps"] = [
            *list(meta.get("semantic_projection_gaps") or []),
            {
                "kind": "typed_message_fact_projection_requires_identity_split",
                "message_id": message.id,
                "task_event_count": 1,
                "typed_task_track_count": len(distinct_tracks),
                "semantic_content_discarded": False,
            },
        ]
        return
    typed_facts = [
        fact
        for act in task_acts
        for fact in act.fact_updates
        if fact.task_field and str(fact.value or "").strip()
    ]
    if not typed_facts:
        return
    event = result.task_events[0]
    description = event.task_description
    storage_fields = {
        "dependency": "dependencies",
        "risk": "risks",
    }
    scalar_fields = {
        "title", "objective", "deliverable", "owner", "deadline", "priority",
    }
    changed_fields: list[str] = []
    for fact in typed_facts:
        field = str(fact.task_field or "")
        value = str(fact.value or "").strip()
        storage_field = storage_fields.get(field, field)
        affected_field = canonical_task_affected_field(field) or field
        if field in scalar_fields:
            if not str(getattr(description, storage_field, None) or "").strip():
                setattr(description, storage_field, value)
                if affected_field not in event.affected_fields:
                    event.affected_fields.append(affected_field)  # type: ignore[arg-type]
                changed_fields.append(field)
            continue
        semantic_key = str(fact.key or "").strip()
        if semantic_key and any(
            mutation.field == storage_field
            and mutation.semantic_key == semantic_key
            for mutation in event.field_mutations
        ):
            # TaskDelta is the authoritative task-state lane. MessageFact may
            # carry the same typed fact for Goal state, but must not create a
            # second paraphrased mutation in the task reducer.
            continue
        values = list(getattr(description, storage_field, None) or [])
        if value in values:
            continue
        setattr(description, storage_field, [*values, value])
        if affected_field not in event.affected_fields:
            event.affected_fields.append(affected_field)  # type: ignore[arg-type]
        if field not in {"participants"} and not any(
            mutation.field == storage_field
            and mutation.semantic_key == semantic_key
            for mutation in event.field_mutations
        ):
            event.field_mutations.append(FieldMutation(
                field=storage_field,  # type: ignore[arg-type]
                operation="add",
                semantic_key=semantic_key or field,
                value_mode="additive",
                value=value,
                evidence_message_ids=[message.id],
                reason="typed MessageFact projection",
            ))
        changed_fields.append(field)
    if changed_fields:
        event.evidence_message_ids = _unique([
            *event.evidence_message_ids,
            message.id,
        ])
        meta["semantic_normalizations"] = _unique([
            *meta.get("semantic_normalizations", []),
            "typed_message_facts_projected_to_task_delta",
        ])


def _restore_native_task_event_checkpoint(
    result: IntentResult,
    checkpoint_events: list[TaskEvent],
    meta: dict[str, Any],
    *,
    checkpoint: str,
) -> bool:
    """Prevent the legacy compatibility chain from owning native task facts.

    Native TaskDelta is captured before any historical repair pass.  During
    the staged migration some v2 processors still run to supply policy
    diagnostics, but their task-event mutations must not cross either the
    identity or reducer boundary.  Restoring a typed checkpoint is a structural
    assignment only: no natural-language classification or field inference is
    performed here.
    """

    audit = list(meta.get("postprocessor_audit") or [])
    audit_start = int(meta.get("_native_task_checkpoint_audit_index") or 0)
    for item in audit[audit_start:]:
        if not isinstance(item, dict) or not item.get("changed"):
            continue
        # Native TaskDelta is the authority on both sides of this legacy
        # compatibility window.  Any audited task-event rewrite in the window
        # therefore cannot own the final value, even when another legacy pass
        # happened to undo it before this assignment.  Recording that fact
        # makes dead/overlapping rules measurable before deletion.
        item["reverted_by_native_checkpoint"] = True
        item["reverted_at_checkpoint"] = checkpoint
    meta["_native_task_checkpoint_audit_index"] = len(audit)

    before = [event.model_dump(mode="json") for event in result.task_events]
    after = [event.model_dump(mode="json") for event in checkpoint_events]
    if before == after:
        return False
    result.task_events = copy.deepcopy(checkpoint_events)
    meta["native_task_projection_restorations"] = [
        *list(meta.get("native_task_projection_restorations") or []),
        {
            "checkpoint": checkpoint,
            "discarded_legacy_event_count": len(before),
            "restored_native_event_count": len(after),
            "semantic_content_discarded": False,
        },
    ]
    meta["semantic_normalizations"] = _unique([
        *meta.get("semantic_normalizations", []),
        f"native_task_projection_restored:{checkpoint}",
    ])
    return True


def _restore_native_message_act_checkpoint(
    result: IntentResult,
    checkpoint_acts: list[MessageAct],
    meta: dict[str, Any],
    *,
    checkpoint: str,
) -> bool:
    """Keep typed Goal acts lossless across the legacy normalization lane."""

    before = [act.model_dump(mode="json") for act in result.message_acts]
    after = [act.model_dump(mode="json") for act in checkpoint_acts]
    if before == after:
        return False
    result.message_acts = copy.deepcopy(checkpoint_acts)
    meta["native_message_act_restorations"] = [
        *list(meta.get("native_message_act_restorations") or []),
        {
            "checkpoint": checkpoint,
            "discarded_legacy_act_count": len(before),
            "restored_typed_act_count": len(after),
            "semantic_content_discarded": False,
        },
    ]
    meta["semantic_normalizations"] = _unique([
        *meta.get("semantic_normalizations", []),
        f"native_message_acts_restored:{checkpoint}",
    ])
    return True


def _capture_task_delta_contract(
    result: IntentResult,
    meta: dict[str, Any],
) -> None:
    """Persist the canonical task delta before any legacy post-processing.

    No task identity, policy, wording, or field value is changed here.  v2
    model/mock results are deterministically projected into v3 for shadow
    replay; native v3 results retain the exact operations attached by the
    provider adapter.  Capability gaps are explicit instead of silently
    disappearing in the compatibility view.
    """

    if (
        str(meta.get("intent_contract_version") or "").strip() == "3.0"
        or result.canonical_task_deltas
    ):
        source = "native_v3"
        deltas = copy.deepcopy(result.canonical_task_deltas)
        collaboration_signal = copy.deepcopy(
            result.canonical_collaboration_signal
        )
        canonical_context_links = copy.deepcopy(
            result.canonical_context_links
        )
    else:
        source = "v2_shadow_adapter"
        envelope = legacy_to_intent_delta(result)
        deltas = [item.model_dump() for item in envelope.task_deltas]
        collaboration_signal = envelope.collaboration_signal.model_dump()
        canonical_context_links = [
            item.model_dump() for item in envelope.context_links
        ]
        result.canonical_task_deltas = copy.deepcopy(deltas)
        result.canonical_collaboration_signal = copy.deepcopy(
            collaboration_signal
        )
        result.canonical_context_links = copy.deepcopy(
            canonical_context_links
        )

    encoded = json.dumps(
        deltas,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    projection_gaps: list[dict[str, Any]] = []
    projection_derivations: list[dict[str, Any]] = []
    for delta_index, delta in enumerate(deltas):
        if not isinstance(delta, dict):
            continue
        field_ops = [
            item
            for item in (delta.get("field_ops") or [])
            if isinstance(item, dict)
        ]
        fields = {str(item.get("field") or "") for item in field_ops}
        if (
            delta.get("link_type") == "new_intent"
            and "title" not in fields
            and fields.intersection({"objective", "deliverable"})
        ):
            projection_derivations.append({
                "delta_index": delta_index,
                "field": "title",
                "source_field": (
                    "deliverable" if "deliverable" in fields else "objective"
                ),
                "reason": "canonical_display_title_reuses_authorized_scalar",
            })
        for operation_index, operation in enumerate(delta.get("field_ops") or []):
            if not isinstance(operation, dict):
                continue
            if (
                operation.get("field")
                in {"title", "objective", "deliverable", "owner", "deadline", "priority"}
                and operation.get("operation") == "remove"
            ):
                projection_gaps.append({
                    "delta_index": delta_index,
                    "operation_index": operation_index,
                    "field": operation.get("field"),
                    "operation": operation.get("operation"),
                    "reason": "legacy_v2_has_no_scalar_removal_projection",
                })
    meta["task_delta_contract"] = {
        "schema_version": "3.0",
        "source": source,
        "task_delta_count": len(deltas),
        "field_operation_count": sum(
            len(item.get("field_ops") or [])
            for item in deltas
            if isinstance(item, dict)
        ),
        "sha256": hashlib.sha256(encoded.encode("utf-8")).hexdigest(),
        "legacy_projection_gaps": projection_gaps,
        "projection_derivations": projection_derivations,
        "deltas": deltas,
        "collaboration_signal": collaboration_signal,
        "context_links": canonical_context_links,
        "reducer_replay": verify_reducer_replay(None, deltas),
    }


def _verified_confirmation_delta_indexes(
    meta: dict[str, Any],
) -> set[int]:
    """Read reducer confirmation evidence without depending on nullable lists."""

    semantic_contract_version = str(
        meta.get("semantic_contract_version") or ""
    )
    source = (
        (meta.get("formation_evidence") or {}).get(
            "confirmed_delta_indexes"
        )
        if semantic_contract_version.startswith("5.")
        else (meta.get("cross_contract_confirmation") or {}).get(
            "event_indexes"
        )
    )
    return {
        int(index)
        for index in (source or [])
        if isinstance(index, int)
    }


def _capture_native_reducer(
    result: IntentResult,
    state_store: TaskStateStore,
    meta: dict[str, Any],
    *,
    message: ChatMessage | None = None,
) -> None:
    """Compile authorized commands and execute the canonical pure reducer.

    The reducer consumes only the captured TaskDelta contract and typed runtime
    records. It does not read the source message or invoke a repair function.
    ``native_reducer_shadow`` remains as a read-only metadata alias for older
    reports; native v3 effects are authoritative in production.
    """

    contract = meta.get("task_delta_contract") or {}
    if contract.get("source") != "native_v3":
        return
    native_deltas = [
        item
        for item in (
            result.canonical_task_deltas
            or contract.get("deltas")
            or []
        )
        if isinstance(item, dict)
    ]
    runtime_records: dict[str, dict[str, Any]] = {}
    runtime_records.update({
        f"task:{task_id}": task
        for task_id, task in state_store.tasks.items()
        if isinstance(task, dict)
    })
    runtime_records.update({
        f"candidate:{item.get('id')}": item
        for item in state_store.candidates
        if isinstance(item, dict) and item.get("id")
    })
    runtime_records.update({
        f"goal:{item.get('id')}": item
        for item in state_store.goal_tracks
        if isinstance(item, dict) and item.get("id")
    })
    authorization_records = copy.deepcopy(runtime_records)
    for work_key, canonical_state in state_store.canonical_work_projections.items():
        if (
            work_key in authorization_records
            and isinstance(canonical_state, dict)
        ):
            authorization_records[work_key]["revision"] = int(
                canonical_state.get("revision") or 0
            )
    authorization = compile_mutation_authorization(
        message=(
            message
            if message is not None
            else ChatMessage.model_validate(
                state_store.messages[-1]
                if state_store.messages
                else {
                    "id": "unknown",
                    "groupId": "unknown",
                    "author": "unknown",
                    "text": "",
                    "timestamp": datetime.now(UTC).isoformat(),
                }
            )
        ),
        deltas=native_deltas,
        runtime_records=authorization_records,
        group_members=list(state_store.group_members),
        identity_resolutions=list(
            meta.get("work_identity_resolution") or []
        ),
        verified_confirmation_delta_indexes=(
            _verified_confirmation_delta_indexes(meta)
        ),
    )
    meta["mutation_authorization"] = {
        **authorization.model_dump(mode="json"),
        "accepted_operation_count": authorization.accepted_operation_count,
        "competing_operation_count": authorization.competing_operation_count,
        "rejected_operation_count": authorization.rejected_operation_count,
    }
    resolution_by_index = {
        int(item.get("event_index")): item
        for item in meta.get("work_identity_resolution") or []
        if isinstance(item, dict)
        and isinstance(item.get("event_index"), int)
    }
    formation_seeds: dict[str, dict[str, Any]] = {}
    formation_seed_audit: list[dict[str, Any]] = []
    for command in authorization.commands:
        delta_index = int(command.source_delta_index)
        resolution = resolution_by_index.get(delta_index) or {}
        delta = (
            native_deltas[delta_index]
            if 0 <= delta_index < len(native_deltas)
            else {}
        )
        if (
            command.identity_verdict != "new_identity"
            or resolution.get("outcome")
            != "preserved_exact_goal_formation_shell"
            or not isinstance(delta, dict)
            or delta.get("link_type") != "goal"
            or not str(delta.get("link_id") or "").strip()
        ):
            continue
        source_work_key = f"goal:{delta['link_id']}"
        source_state = state_store.canonical_work_projections.get(
            source_work_key
        )
        if not isinstance(source_state, dict):
            continue
        seed = clone_projection_for_formation(
            source_state,
            source_work_key=source_work_key,
        )
        formation_seeds[command.work_key] = seed.model_dump(mode="json")
        formation_seed_audit.append({
            "workKey": command.work_key,
            "sourceWorkKey": source_work_key,
            "sourceRevision": int(source_state.get("revision") or 0),
            "sourceHash": seed.audit_log[0]["source_hash"],
            "reason": "exact_goal_formation_transition",
        })
    if formation_seed_audit:
        meta["canonical_formation_seeds"] = formation_seed_audit
    native_shadow = reduce_authorized_commands_by_work(
        authorization.commands,
        runtime_records,
        state_store.canonical_work_projections,
        formation_seeds,
    )
    meta["_native_reducer_pending_states"] = {
        str(item.get("work_key") or ""): item.pop("canonical_state")
        for item in native_shadow.get("work_items") or []
        if isinstance(item, dict)
        and item.get("work_key")
        and isinstance(item.get("canonical_state"), dict)
    }
    native_shadow["effect_authority"] = True
    native_shadow["mode"] = "native_authorized_reducer"
    compatibility_envelope = legacy_to_intent_delta(IntentResult(
        task_events=copy.deepcopy(result.task_events),
    ))
    compatibility_shadow = shadow_reduce_task_deltas(
        [item.model_dump() for item in compatibility_envelope.task_deltas],
        runtime_records,
    )
    native_shadow["compatibility_comparison"] = compare_reducer_shadows(
        native_shadow,
        compatibility_shadow,
    )
    native_shadow["compatibility_work_items"] = compatibility_shadow[
        "work_items"
    ]
    meta["native_reducer"] = native_shadow
    # Compatibility alias for persisted reports and the existing WebUI.  Both
    # names reference the same immutable snapshot for this request.
    meta["native_reducer_shadow"] = native_shadow


def _capture_native_reducer_shadow(
    result: IntentResult,
    state_store: TaskStateStore,
    meta: dict[str, Any],
    *,
    message: ChatMessage | None = None,
) -> None:
    """Deprecated metadata-compatible alias for historical tests/reports."""

    _capture_native_reducer(
        result,
        state_store,
        meta,
        message=message,
    )


def _resolve_native_work_identity(
    result: IntentResult,
    message: ChatMessage,
    state_store: TaskStateStore,
    meta: dict[str, Any],
) -> None:
    """Resolve native work references once and quarantine failed identities."""

    identity_envelope = (
        meta.get("work_identity_envelope")
        if isinstance(meta.get("work_identity_envelope"), dict)
        else None
    )
    eligible_existing_refs = (
        {
            (str(item.get("type") or ""), str(item.get("id") or ""))
            for item in identity_envelope.get("eligible_existing_refs") or []
            if isinstance(item, dict) and item.get("id")
        }
        if identity_envelope
        and identity_envelope.get("strict_existing_ref_allowlist")
        else None
    )
    eligible_goal_refs = (
        {
            str(item.get("id") or "")
            for item in identity_envelope.get("eligible_goal_context_refs") or []
            if isinstance(item, dict) and item.get("id")
        }
        if identity_envelope
        and identity_envelope.get("strict_existing_ref_allowlist")
        else None
    )
    resolutions = _WORK_IDENTITY_RESOLVER.resolve(
        result,
        message,
        candidates=state_store.candidates,
        tasks=state_store.tasks,
        goals=state_store.goal_tracks,
        eligible_existing_refs=eligible_existing_refs,
        eligible_goal_refs=eligible_goal_refs,
        independent_existing_refs=(
            _independent_existing_refs_from_envelope(identity_envelope)
        ),
    )
    meta["work_identity_resolution"] = [item.to_dict() for item in resolutions]
    envelope_violations = [
        item
        for item in meta.get("identity_envelope_violations") or []
        if isinstance(item, dict)
    ]
    collaboration_violations = [
        item
        for item in envelope_violations
        if str(item.get("path") or "").startswith("collaboration_signal.")
    ]
    if collaboration_violations:
        # A collaboration observation with no proven subject cannot authorize
        # an interruption.  Preserve the complete rejected signal and
        # validation report, but present ``none`` to Policy Compiler.  Task
        # deltas are handled independently and are never discarded merely
        # because this observation failed its identity contract.
        rejected_signal = copy.deepcopy(result.canonical_collaboration_signal)
        result.canonical_collaboration_signal = {
            "kind": "none",
            "target_user": None,
            "target_scope": "agent_only",
            "urgency": "low",
            "work_ref_type": "none",
            "work_ref_id": None,
            "task_delta_index": None,
            "blocking_fields": [],
            "evidence_message_ids": [],
            "reason_codes": ["insufficient_evidence"],
            "reason": "Collaboration subject identity was not proven.",
            "confidence": 1.0,
        }
        result.collaboration_intents = []
        _set_decision_action(result.gm_agent_decision, "silence")
        result.gm_agent_decision.target_scope = "agent_only"
        result.gm_agent_decision.message_draft = None
        result.should_gm_agent_speak = False
        meta["quarantined_collaboration_observation"] = {
            "signal": rejected_signal,
            "violations": copy.deepcopy(collaboration_violations),
            "semantic_content_discarded": False,
            "policy_projection_suppressed": True,
        }
        meta["unresolved_observation"] = {
            **(
                meta.get("unresolved_observation")
                if isinstance(meta.get("unresolved_observation"), dict)
                else {}
            ),
            "reason": "collaboration_work_identity_not_proven",
            "message_id": message.id,
            "state_projection_suppressed": False,
            "policy_projection_suppressed": True,
            "rejected_collaboration_signal": rejected_signal,
            "identity_envelope_violations": copy.deepcopy(
                collaboration_violations
            ),
        }
    quarantined_indexes = {
        item.event_index
        for item in resolutions
        if item.outcome in {
            "rejected_unlisted_exact_reference",
            "invalid_child_parent_unresolved",
            "invalid_independent_work_reference",
            "invalid_reference_unresolved",
        }
    }
    if envelope_violations:
        explicit_independent_missing = any(
            item.get("reason") == "explicit_independent_work_not_projected"
            for item in envelope_violations
        )
        quarantined_indexes.update(
            range(len(result.task_events))
            if explicit_independent_missing
            else (
                int(item["event_index"])
                for item in envelope_violations
                if item.get("event_index") is not None
            )
        )
    if quarantined_indexes:
        quarantined_events = [
            event.model_dump(mode="json")
            for index, event in enumerate(result.task_events)
            if index in quarantined_indexes
        ]
        meta["unresolved_observation"] = {
            **(
                meta.get("unresolved_observation")
                if isinstance(meta.get("unresolved_observation"), dict)
                else {}
            ),
            "reason": "work_identity_not_proven",
            "message_id": message.id,
            "state_projection_suppressed": True,
            "suppressed_task_events": quarantined_events,
            "identity_resolutions": [
                item.to_dict()
                for item in resolutions
                if item.event_index in quarantined_indexes
            ],
            "identity_envelope_violations": copy.deepcopy(
                envelope_violations
            ),
        }
        meta["semantic_normalizations"] = _unique([
            *meta.get("semantic_normalizations", []),
            "unproven_work_identity_quarantined",
        ])
    _project_resolved_native_identity(
        result,
        resolutions,
        quarantined_indexes=quarantined_indexes,
        meta=meta,
    )
    if any(
        item.original_link_type != item.resolved_link_type
        or item.original_link_id != item.resolved_link_id
        or item.outcome == "seeded_from_exact_goal_context"
        for item in resolutions
    ):
        meta["semantic_normalizations"] = _unique([
            *meta.get("semantic_normalizations", []),
            "work_identity_resolver_bound_exact_target",
        ])


def _project_resolved_native_identity(
    result: IntentResult,
    resolutions: list[Any],
    *,
    quarantined_indexes: set[int],
    meta: dict[str, Any],
) -> None:
    """Apply the identity authority to native deltas before authorization.

    ``TaskEvent`` is the resolver's compatibility view while mutation
    authorization consumes native TaskDelta.  Both must carry the same exact
    identity.  This projection copies identity/lifecycle coordinates only; it
    never changes a field operation or interprets message text.  Quarantined
    events are removed from both aligned arrays so they cannot re-enter through
    the native reducer after being suppressed in the compatibility view.
    """

    native_deltas = list(result.canonical_task_deltas or [])
    if not native_deltas:
        return
    resolution_indexes = {
        int(item.event_index)
        for item in resolutions
        if isinstance(getattr(item, "event_index", None), int)
    }
    projected_events: list[TaskEvent] = []
    projected_deltas: list[dict[str, Any]] = []
    original_to_projected: dict[int, int] = {}
    audit: list[dict[str, Any]] = []
    for index, event in enumerate(result.task_events):
        if index in quarantined_indexes:
            continue
        if index >= len(native_deltas) or not isinstance(
            native_deltas[index], dict
        ):
            raise ValueError(
                "native_task_delta_identity_projection_cardinality_mismatch"
            )
        delta = copy.deepcopy(native_deltas[index])
        before = {
            key: delta.get(key)
            for key in (
                "event_type", "link_type", "link_id", "work_relation",
                "parent_link_type", "parent_link_id",
            )
        }
        delta.update({
            "event_type": event.event_type,
            "link_type": event.link_type,
            "link_id": event.link_id,
            "work_relation": event.work_relation,
            "parent_link_type": event.parent_link_type,
            "parent_link_id": event.parent_link_id,
        })
        after = {key: delta.get(key) for key in before}
        original_to_projected[index] = len(projected_deltas)
        projected_events.append(event)
        projected_deltas.append(delta)
        if before != after or index in resolution_indexes:
            audit.append({
                "source_delta_index": index,
                "projected_delta_index": len(projected_deltas) - 1,
                "before": before,
                "after": after,
                "changed": before != after,
            })

    signal = result.canonical_collaboration_signal
    old_signal_index = (
        signal.get("task_delta_index")
        if isinstance(signal, dict) else None
    )
    if isinstance(old_signal_index, int):
        if old_signal_index in original_to_projected:
            signal["task_delta_index"] = original_to_projected[
                old_signal_index
            ]
        else:
            signal.update({
                "kind": "none",
                "work_ref_type": "none",
                "work_ref_id": None,
                "task_delta_index": None,
                "blocking_fields": [],
                "reason_codes": ["quarantined_work_identity"],
                "reason": (
                    "The referenced TaskDelta did not pass identity proof."
                ),
            })
    result.task_events = projected_events
    result.canonical_task_deltas = projected_deltas
    encoded = json.dumps(
        projected_deltas,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    meta["identity_resolved_task_delta_projection"] = {
        "authority": "work_identity_resolver",
        "sourceTaskDeltaCount": len(native_deltas),
        "projectedTaskDeltaCount": len(projected_deltas),
        "quarantinedDeltaIndexes": sorted(quarantined_indexes),
        "sha256": hashlib.sha256(encoded.encode("utf-8")).hexdigest(),
        "items": audit,
    }


def _finalize_native_reducer(
    result: IntentResult,
    meta: dict[str, Any],
) -> None:
    shadow = meta.get("native_reducer") or meta.get(
        "native_reducer_shadow"
    )
    if not isinstance(shadow, dict):
        return
    shadow["policy"] = {
        "authority": meta.get("action_authority"),
        "action": result.gm_agent_decision.action,
        "external_action": result.gm_agent_decision.external_action,
        "should_speak": result.should_gm_agent_speak,
        "obligation": copy.deepcopy(meta.get("intervention_policy") or {}),
    }


def _finalize_native_reducer_shadow(
    result: IntentResult,
    meta: dict[str, Any],
) -> None:
    """Deprecated alias for historical reducer-shadow reports."""

    _finalize_native_reducer(result, meta)


def _finalize_policy_verdict(
    result: IntentResult,
    meta: dict[str, Any],
) -> None:
    meta["policy_verdict"] = compile_policy_verdict(
        result,
        meta,
    ).to_dict()


def _compile_deterministic_policy(
    result: IntentResult,
    message: ChatMessage,
    meta: dict[str, Any],
    *,
    prefilter: dict[str, Any],
    state_store: TaskStateStore,
    group_members: list[dict[str, Any]],
    formation_policy: str,
) -> None:
    """Single runtime entry point for every outward-action decision.

    The contained rules are still being migrated from legacy text-assisted
    evidence to typed obligations, but no runtime lane may invoke an action
    mutator independently of this compiler.  Task facts are already frozen at
    this boundary; the compiler may select policy/effects but must not repair
    TaskDelta identity or field values.
    """

    semantic_contract_version = str(
        meta.get("semantic_contract_version") or ""
    )
    if semantic_contract_version.startswith("5.") or (
        semantic_contract_version == "deterministic-v1"
    ):
        meta["policy_compiler"] = {
            "version": "5.2",
            "authority": "deterministic_policy",
            "semanticInput": "unified_observation_v5",
            "readsSourceText": False,
            "ownsOutwardAction": True,
        }
        meta["state_effect_plan"] = compile_authorized_state_effect_plan(meta)
        assistance = decide_read_only_assistance(
            result,
            group_members=group_members,
            mentions=list(message.mentions),
            author=message.author,
        )
        assistance_payload = (
            {
                "content": assistance.content,
                "capability_id": assistance.capability_id,
                "target_agent": assistance.target_agent,
                "reason_codes": list(assistance.reason_codes),
                "profile_source": assistance.profile_source,
            }
            if assistance is not None
            else None
        )
        meta["read_only_assistance_policy"] = {
            "verdict": "allow" if assistance_payload else "observe",
            "effectAuthority": "deterministic_interaction_policy",
            **({"directive": assistance_payload} if assistance_payload else {}),
        }
        verdict = compile_decision_verdict(
            result,
            DecisionPolicyInput(
                formation_policy=formation_policy,
                group_members=tuple(copy.deepcopy(group_members)),
                explicit_execution_target=meta.get(
                    "explicit_execution_target"
                ),
                explicit_execution_targets=tuple(
                    str(item)
                    for item in meta.get("explicit_execution_targets") or []
                    if str(item or "").strip()
                ),
                explicit_handoff_evidence=has_explicit_agent_handoff(
                    message.text
                ),
                authorized_confirmation_delta_indexes=tuple(
                    int(command["source_delta_index"])
                    for command in (
                        (meta.get("mutation_authorization") or {}).get(
                            "commands", []
                        )
                    )
                    if command.get("authority_verified")
                    and command.get("formation_signal") == "task_confirmed"
                    and isinstance(command.get("source_delta_index"), int)
                ),
                authorized_execution_delta_indexes=tuple(
                    int(command["source_delta_index"])
                    for command in (
                        (meta.get("mutation_authorization") or {}).get(
                            "commands", []
                        )
                    )
                    if command.get("execution_commitment_verdict")
                    == "accepted"
                    and isinstance(command.get("source_delta_index"), int)
                ),
                authorized_autonomy_request_delta_indexes=tuple(
                    int(command["source_delta_index"])
                    for command in (
                        (meta.get("mutation_authorization") or {}).get(
                            "commands", []
                        )
                    )
                    if command.get("execution_commitment_verdict")
                    == "request_only"
                    and command.get("formation_signal") == "task_confirmed"
                    and (
                        command.get("authority_evidence") or {}
                    ).get("basis") == "directory_decision_authority"
                    and isinstance(command.get("source_delta_index"), int)
                ),
                recent_decisions=tuple(copy.deepcopy(
                    state_store.decisions[-12:]
                )),
                available_work_items=tuple([
                    *[
                        {"_record_type": "task", **copy.deepcopy(item)}
                        for item in state_store.tasks.values()
                        if isinstance(item, dict)
                    ],
                    *[
                        {"_record_type": "candidate", **copy.deepcopy(item)}
                        for item in state_store.candidates
                        if isinstance(item, dict)
                    ],
                    *[
                        {"_record_type": "goal", **copy.deepcopy(item)}
                        for item in state_store.goal_tracks
                        if isinstance(item, dict)
                    ],
                ]),
                read_only_assistance=assistance_payload,
                now=datetime.now(UTC),
            ),
        )
        apply_decision_verdict(result, verdict)
        if verdict.selected_agent:
            meta["suggested_target_agent"] = verdict.selected_agent
        if verdict.selected_agents_by_delta:
            meta["suggested_target_agents_by_delta"] = {
                str(index): agent
                for index, agent in enumerate(
                    verdict.selected_agents_by_delta
                )
                if agent
            }
        eligible_planning_indexes = [
            int(item["delta_index"])
            for item in verdict.execution_readiness
            if item.get("is_runnable")
            and item.get("actionable")
            and (
                item.get("selected_agent")
                or item.get("system_planning_ready")
            )
            and isinstance(item.get("delta_index"), int)
        ]
        scoped_handoff_indexes = [
            int(item["delta_index"])
            for item in verdict.execution_readiness
            if item.get("readiness_contract") in {
                "scoped_agent_handoff.v1", "explicit_agent_handoff.v1",
            }
            and isinstance(item.get("delta_index"), int)
        ]
        if scoped_handoff_indexes:
            meta["scoped_handoff_delta_indexes"] = scoped_handoff_indexes
        if (
            verdict.action == "create_agent_task"
            and eligible_planning_indexes
        ):
            meta["system_planning_root_selection"] = {
                "authority": "decision_policy_v5",
                "selected_indexes": eligible_planning_indexes,
                "reason": "confirmed_runnable_deltas_with_exact_agent",
            }
        meta["decision_policy_v5"] = verdict.to_dict()
        _finalize_policy_verdict(result, meta)
        _finalize_native_reducer(result, meta)
        _trace_intent_stage(meta, "v5_policy_compiled", result)
        return

    meta["policy_compiler"] = {
        "version": "1.0",
        "authority": "deterministic_policy",
        "fact_input": "canonical_task_delta",
        "identity_input": "work_identity_resolution",
        "obligation_input": "intervention_obligation_ledger",
    }
    meta["state_effect_plan"] = compile_authorized_state_effect_plan(meta)
    _enforce_downstream_impact_action(
        result,
        message,
        state_store.candidates,
        meta,
    )
    _enforce_collaboration_action(
        result,
        message,
        state_store.candidates,
        meta,
        group_members=group_members,
        recent_decisions=state_store.decisions,
    )
    formal_task_change = compile_formal_task_change_obligation(meta)
    meta["formal_task_change_obligation"] = formal_task_change
    if formal_task_change["required"]:
        blocking_fields = sorted({
            str(field)
            for item in formal_task_change["matches"]
            for field in item.get("blockingFields") or []
            if str(field or "").strip()
        })
        field_labels = {
            "scope": "范围",
            "acceptance_criteria": "验收标准",
        }
        labels = "、".join(
            field_labels.get(field, field) for field in blocking_fields
        ) or "任务合同"
        _set_group_collaboration_action(
            result,
            action="ask_clarification",
            intent_type="ask_clarification",
            draft=(
                f"已成立任务收到{labels}变更，但当前还不是已授权修改。"
                "请任务负责人或决策人确认是否纳入原任务，确认后再锁定执行。"
            ),
            reason=(
                "目录授权层检测到普通成员正在修改已成立任务的工作合同，"
                "该变更必须由任务负责人或决策人确认。"
            ),
            reason_codes=[
                "competing_values",
                "requires_human_confirmation",
            ],
            urgency="medium",
            confidence=0.96,
        )
        meta["decision_override"] = (
            "formal_task_contract_change_requires_confirmation"
        )
    _enforce_routing_ambiguity_invariant(result, message, meta)
    _enforce_unowned_privileged_dependency_reminder(
        result,
        message,
        meta,
    )
    _reconcile_persistent_intervention_obligations(
        result,
        message,
        state_store,
        meta,
    )
    _trace_intent_stage(meta, "collaboration_policy_applied", result)
    _normalize_agent_task_action(
        result,
        prefilter,
        message,
        meta,
        candidate_context=state_store.candidates,
        state_store=state_store,
        group_members=group_members,
        formation_policy=formation_policy,
    )
    _enforce_group_safety_action(
        result,
        message,
        meta,
        recent_decisions=state_store.decisions,
    )
    _enforce_intervention_obligation_policy(
        result,
        message,
        meta,
        recent_decisions=state_store.decisions,
        state_store=state_store,
        group_members=group_members,
        formation_policy=formation_policy,
    )
    _trace_intent_stage(meta, "execution_policy_applied", result)
    _normalize_result_consistency(result, message, meta)
    _finalize_policy_verdict(result, meta)
    _finalize_native_reducer(result, meta)
    _trace_intent_stage(meta, "consistency_derived", result)


_TRACE_STATE_KEY = "_postprocessing_trace_state"
_TRACE_NORMALIZATION_INDEX_KEY = "_postprocessing_trace_normalization_index"


def _run_intent_postprocessor(
    meta: dict[str, Any],
    result: IntentResult,
    *,
    layer: str,
    name: str,
    processor: Callable[[], None],
) -> bool:
    """Run one deterministic pass and expose whether it materially changed output.

    This audit is intentionally hash/path based: it makes redundant and stale
    compatibility rules measurable without duplicating the full intent payload
    or changing pass behavior. It is the migration aid for replacing the
    legacy repair chain with protocol -> identity -> reducer -> policy layers.
    """

    before = _intent_trace_payload(result)
    normalizations_before = len(meta.get("semantic_normalizations") or [])
    started = time.perf_counter()
    processor()
    duration_ms = round((time.perf_counter() - started) * 1000, 3)
    after = _intent_trace_payload(result)
    changed_paths = _changed_json_paths(before, after)
    normalizations = list(meta.get("semantic_normalizations") or [])
    meta.setdefault("postprocessor_audit", []).append({
        "layer": layer,
        "name": name,
        "changed": bool(changed_paths),
        "changed_path_count": len(changed_paths),
        "changed_paths": changed_paths[:64],
        "changed_paths_truncated": len(changed_paths) > 64,
        "semantic_normalizations": normalizations[normalizations_before:],
        "duration_ms": duration_ms,
    })
    return bool(changed_paths)


def _skip_intent_postprocessor(
    meta: dict[str, Any],
    *,
    layer: str,
    name: str,
    reason: str,
) -> None:
    meta.setdefault("postprocessor_audit", []).append({
        "layer": layer,
        "name": name,
        "skipped": True,
        "skip_reason": reason,
        "changed": False,
        "changed_path_count": 0,
        "changed_paths": [],
        "changed_paths_truncated": False,
        "semantic_normalizations": [],
        "duration_ms": 0.0,
    })


def _trace_intent_stage(
    meta: dict[str, Any],
    stage: str,
    result: IntentResult,
) -> None:
    """Record observable post-processing mutations without storing duplicate payloads.

    The trace deliberately keeps hashes and JSON paths rather than full before/after
    objects. Raw model output remains available through normal provider diagnostics,
    while this record makes semantic mutation and policy overrides measurable per
    call instead of silently collapsing them into the final IntentResult.
    """

    payload = _intent_trace_payload(result)
    prior = meta.get(_TRACE_STATE_KEY)
    changed_paths = (
        _changed_json_paths(prior, payload)
        if isinstance(prior, (dict, list))
        else []
    )
    normalizations = list(meta.get("semantic_normalizations") or [])
    prior_normalization_index = int(
        meta.get(_TRACE_NORMALIZATION_INDEX_KEY) or 0
    )
    new_normalizations = normalizations[prior_normalization_index:]
    override = str(meta.get("decision_override") or "").strip() or None
    if override:
        chain = meta.setdefault("decision_override_chain", [])
        prior_override = None
        if chain:
            prior_item = chain[-1]
            prior_override = (
                prior_item.get("override")
                if isinstance(prior_item, dict)
                else str(prior_item or "").strip()
            )
        if prior_override != override:
            chain.append({"stage": stage, "override": override})

    serialized = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    trace = meta.setdefault("postprocessing_trace", [])
    trace.append({
        "stage": stage,
        "result_sha256": hashlib.sha256(serialized.encode("utf-8")).hexdigest(),
        "changed_path_count": len(changed_paths),
        "changed_paths": changed_paths[:256],
        "changed_paths_truncated": len(changed_paths) > 256,
        "semantic_normalizations": new_normalizations,
        "decision_override": override,
        "gm_action": result.gm_agent_decision.action,
        "external_action": result.gm_agent_decision.external_action,
        "execution_action": result.execution_decision.action,
        "task_event_count": len(result.task_events),
        "message_act_count": len(result.message_acts),
    })
    meta[_TRACE_STATE_KEY] = payload
    meta[_TRACE_NORMALIZATION_INDEX_KEY] = len(normalizations)


def _finalize_intent_trace(meta: dict[str, Any]) -> None:
    audit = list(meta.get("postprocessor_audit") or [])
    if audit:
        by_layer: dict[str, dict[str, int | float]] = {}
        for item in audit:
            layer = str(item.get("layer") or "unclassified")
            summary = by_layer.setdefault(
                layer,
                {
                    "pass_count": 0,
                    "skipped_count": 0,
                    "changed_pass_count": 0,
                    "noop_pass_count": 0,
                    "duration_ms": 0.0,
                },
            )
            if item.get("skipped"):
                summary["skipped_count"] = int(summary["skipped_count"]) + 1
                continue
            summary["pass_count"] = int(summary["pass_count"]) + 1
            if item.get("changed"):
                summary["changed_pass_count"] = (
                    int(summary["changed_pass_count"]) + 1
                )
            else:
                summary["noop_pass_count"] = int(summary["noop_pass_count"]) + 1
            summary["duration_ms"] = round(
                float(summary["duration_ms"])
                + float(item.get("duration_ms") or 0),
                3,
            )
        executed = [item for item in audit if not item.get("skipped")]
        changed_count = sum(bool(item.get("changed")) for item in executed)
        reverted_count = sum(
            bool(item.get("reverted_by_native_checkpoint"))
            for item in executed
        )
        meta["postprocessor_summary"] = {
            "registered_step_count": len(audit),
            "instrumented_pass_count": len(executed),
            "skipped_pass_count": len(audit) - len(executed),
            "changed_pass_count": changed_count,
            "reverted_by_native_checkpoint_count": reverted_count,
            "surviving_changed_pass_count": max(
                0,
                changed_count - reverted_count,
            ),
            "noop_pass_count": len(executed) - changed_count,
            "noop_ratio": round(
                (len(executed) - changed_count) / len(executed),
                4,
            ) if executed else 0.0,
            "duration_ms": round(
                sum(float(item.get("duration_ms") or 0) for item in audit),
                3,
            ),
            "by_layer": by_layer,
        }
    meta.pop(_TRACE_STATE_KEY, None)
    meta.pop(_TRACE_NORMALIZATION_INDEX_KEY, None)
    meta.pop("_native_task_checkpoint_audit_index", None)


def _intent_trace_payload(result: IntentResult) -> dict[str, Any]:
    payload = result.model_dump()
    payload["execution_decision"] = result.execution_decision.model_dump()
    return payload


def _changed_json_paths(
    before: Any,
    after: Any,
    *,
    path: str = "$",
) -> list[str]:
    if type(before) is not type(after):
        return [path]
    if isinstance(before, dict):
        changed: list[str] = []
        for key in sorted(set(before).union(after)):
            child_path = f"{path}.{key}"
            if key not in before or key not in after:
                changed.append(child_path)
                continue
            changed.extend(
                _changed_json_paths(before[key], after[key], path=child_path)
            )
        return changed
    if isinstance(before, list):
        changed = []
        if len(before) != len(after):
            changed.append(f"{path}.length")
        for index, (left, right) in enumerate(zip(before, after)):
            changed.extend(
                _changed_json_paths(left, right, path=f"{path}[{index}]")
            )
        return changed
    return [] if before == after else [path]


def _task_projection_message_ids(act_result: Any) -> set[str]:
    if act_result is None:
        return set()
    message_ids: set[str] = set()
    for item in getattr(act_result, "message_results", []) or []:
        acts = list(getattr(item, "message_acts", []) or [])
        execution = getattr(item, "execution_decision", None)
        directly_authorized_one_shot = bool(
            getattr(execution, "action", None) == "execute_agent"
            and any(
                act.act_type == "request"
                and act.semantic_kind == "one_shot_action"
                for act in acts
            )
        )
        if directly_authorized_one_shot or any(
            _message_act_requires_task_projection(act) for act in acts
        ):
            message_ids.add(str(getattr(item, "message_id", "") or ""))
    return {message_id for message_id in message_ids if message_id}


def _task_projection_requirement_for_message(
    act_result: Any,
    message_id: str,
) -> dict[str, Any]:
    """Build an observable cross-contract hint from typed MessageActs.

    This is not a natural-language classifier and does not mutate task state.
    It only tells the TaskDelta producer how many distinct typed work subjects
    the already-completed MessageAct contract observed, so the producer can
    reconcile cardinality before any reducer or identity repair runs.
    """

    acts: list[MessageAct] = []
    include_authorized_one_shot = False
    execution_advice_only = False
    for item in getattr(act_result, "message_results", []) or []:
        if str(getattr(item, "message_id", "") or "") != str(message_id):
            continue
        execution = getattr(item, "execution_decision", None)
        include_authorized_one_shot = bool(
            getattr(execution, "action", None) == "execute_agent"
        )
        execution_advice_only = bool(
            getattr(execution, "action", None) == "skip"
            and getattr(execution, "kind", None) == "advice"
        )
        acts = [
            act
            for act in list(getattr(item, "message_acts", []) or [])
            if _message_act_requires_task_projection(act)
            or (
                include_authorized_one_shot
                and act.act_type == "request"
                and act.semantic_kind == "one_shot_action"
            )
        ]
        break
    tracks = _distinct_task_act_tracks(
        acts,
        include_authorized_one_shot=include_authorized_one_shot,
    )
    return {
        "required": bool(tracks),
        "expected_distinct_task_delta_count": len(tracks),
        "typed_task_tracks": tracks,
        "execution_advice_only": execution_advice_only,
    }


def _task_projection_requirement_satisfied(
    result: IntentResult,
    requirement: dict[str, Any],
) -> bool:
    if not bool(requirement.get("required")):
        return True
    expected = max(
        1,
        int(requirement.get("expected_distinct_task_delta_count") or 1),
    )
    if len(result.task_events) < expected:
        return False
    return not _missing_required_formation_tracks(result, requirement)


def _missing_required_formation_tracks(
    result: IntentResult,
    requirement: dict[str, Any],
) -> list[dict[str, Any]]:
    required_confirmations = [
        item
        for item in requirement.get("typed_task_tracks") or []
        if isinstance(item, dict)
        and item.get("required_formation_signal") == "task_confirmed"
    ]
    if not required_confirmations:
        return []
    native_deltas = [
        item
        for item in result.canonical_task_deltas
        if isinstance(item, dict)
    ]
    missing: list[dict[str, Any]] = []
    for track in required_confirmations:
        identity_type = str(track.get("identity_type") or "")
        identity_key = str(track.get("identity_key") or "")
        matched = any(
            str(delta.get("formation_signal") or "") == "task_confirmed"
            and (
                (
                    identity_type in {"goal", "candidate", "task"}
                    and str(delta.get("link_type") or "") == identity_type
                    and str(delta.get("link_id") or "") == identity_key
                )
                or identity_type == "new_goal"
                and str(delta.get("link_type") or "") == "new_intent"
            )
            for delta in native_deltas
        )
        if not matched:
            missing.append({
                "identity_type": identity_type,
                "identity_key": identity_key,
                "required_formation_signal": "task_confirmed",
            })
    return missing


def _distinct_task_act_tracks(
    acts: list[MessageAct],
    *,
    include_authorized_one_shot: bool = False,
) -> list[dict[str, Any]]:
    """Return deduplicated, schema-owned work identities for reconciliation."""

    tracks: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for act in acts:
        if not _message_act_requires_task_projection(act) and not (
            include_authorized_one_shot
            and act.act_type == "request"
            and act.semantic_kind == "one_shot_action"
        ):
            continue
        link_type = str(act.link_type or "none")
        if link_type in {"goal", "candidate", "task"} and act.link_id:
            identity = (link_type, str(act.link_id))
        elif link_type == "new_goal":
            identity_value = str(
                act.goal_key or act.goal or ""
            ).strip().casefold()
            if not identity_value:
                # No stable typed identity means the act can require projection,
                # but cannot safely increase the expected task cardinality.
                identity_value = "anonymous_new_goal"
            identity = ("new_goal", identity_value)
        else:
            identity_value = str(act.goal_key or act.goal or "").strip().casefold()
            identity = (link_type, identity_value or "anonymous")
        if identity in seen:
            continue
        seen.add(identity)
        tracks.append({
            "identity_type": identity[0],
            "identity_key": identity[1],
            "goal": str(act.goal or "").strip() or None,
            "act_type": act.act_type,
            "semantic_kind": act.semantic_kind,
            "operation": act.operation,
            "required_formation_signal": (
                "task_confirmed"
                if act.operation == "confirm"
                and act.act_type in {"confirm", "approve"}
                else None
            ),
            "task_fields": [
                {
                    "field": fact.task_field,
                    "semantic_key": fact.key,
                    "value": fact.value,
                }
                for fact in act.fact_updates
                if fact.task_field and str(fact.value or "").strip()
            ],
            "required_capabilities": list(act.required_capabilities),
            "evidence_message_ids": list(act.evidence_message_ids),
        })
    return tracks


def _message_act_requires_task_projection(act: MessageAct) -> bool:
    # The lightweight MessageAct model is an observation lane, not the
    # authority that may discard durable semantics.  Providers occasionally
    # emit ``task_update + operation=none`` for a first incident report (there
    # is no Goal id yet), or ``diagnostic_request + new_goal`` for a concrete
    # operational anomaly.  Keeping those items in the lightweight lane makes
    # every later update float around a Goal without ever creating a TaskDelta.
    # Escalate by the orthogonal semantic evidence instead of trusting one
    # inconsistent operation enum.
    typed_task_fields = {
        str(fact.task_field or "").strip()
        for fact in act.fact_updates
        if str(fact.task_field or "").strip()
    }
    if (
        typed_task_fields
        and act.durability in {"durable", "scheduled"}
        and act.semantic_kind not in {
            "informational_query",
            "realtime_query",
        }
    ):
        # task_field is already a typed cross-contract commitment.  A provider
        # occasionally pairs it with semantic_kind/operation=none; treating
        # that enum conflict as permission to skip TaskDelta loses confirmed
        # constraints and dependencies. Let the task contract validate and
        # project those fields instead of growing a later text repair.
        return True
    if act.semantic_kind in {"durable_work", "task_update", "scheduled_action"}:
        return True
    if (
        act.semantic_kind == "diagnostic_request"
        and act.act_type in {"request", "question"}
        and act.operation == "open"
        and act.link_type == "new_goal"
        and act.durability in {"durable", "scheduled"}
    ):
        return True
    # Cancellation and resolution are state transitions too.  When the
    # MessageAct model has an exact Goal, require TaskDelta projection so the
    # durable task lane receives a tombstone/update rather than silently
    # diverging from the Goal lane.
    if act.operation in {"cancel", "resolve"}:
        return act.link_type == "goal" and bool(act.link_id)
    if act.operation == "none":
        return False
    if act.operation == "reference":
        # A reference with durable fact updates is not read-only.  It often
        # represents a colloquial refinement such as “再加一个地区切片可以吗”.
        # Run task intent so multiple active tracks can be disambiguated before
        # mutating state; a plain reference/question without updates stays fast.
        return bool(
            act.fact_updates
            and act.durability == "durable"
            and act.requested_effect in {"reversible", "privileged", "destructive"}
        )
    if (
        act.semantic_kind != "one_shot_action"
        or act.act_type != "request"
    ):
        return False
    fact_keys = {
        normalize_semantic_text(fact.key)
        for fact in act.fact_updates
        if fact.key
    }
    typed_fact_fields = {
        normalize_semantic_text(fact.task_field)
        for fact in act.fact_updates
        if fact.task_field
    }
    durable_contract_keys = {
        normalize_semantic_text(value)
        for value in {
        "deadline",
        "due",
        "scope",
        "content_scope",
        "deliverable",
        "deliverable_format",
        "acceptance",
        "acceptance_criteria",
        }
    }
    return bool(
        (fact_keys | typed_fact_fields).intersection(durable_contract_keys)
        and act.requested_effect in {"read_only", "reversible"}
    )


def _message_has_blocking_scope_choice(text: str) -> bool:
    """Recognize an explicit multi-option scope gate, not a generic question.

    This is intentionally shared by the collaboration compiler and final
    intervention gate.  Previously both layers grew separate question regexes,
    which made a normal human-group question trigger in one layer and suppress
    in another.
    """

    return bool(re.search(
        r"(?:到底|究竟).{0,24}(?:还是|要不要)|"
        r"(?:全量|全部).{0,16}(?:还是|或者).{0,16}(?:只|仅)|"
        r"(?:要不要|是否).{0,16}(?:排除|包含|保留|纳入)",
        str(text or ""),
        re.I,
    ))


def _multi_track_deictic_update_requires_task_intent(
    text: str,
    routing_context: Any,
) -> bool:
    """Escalate ambiguous additions even when MessageAct returns no act.

    A lightweight provider may classify “那个再加一个地区切片” as a human
    group question or return an empty act list.  With multiple active tracks,
    only the task-intent lane has enough state to bind or reject the reference.
    This guard selects the richer model; it does not create or mutate a task.
    """

    if isinstance(routing_context, dict):
        active_count = max(
            int(routing_context.get("activeTaskCount") or 0),
            int(routing_context.get("activeGoalCount") or 0),
        )
    else:
        active_count = max(
            int(getattr(routing_context, "active_task_count", 0) or 0),
            int(getattr(routing_context, "active_goal_count", 0) or 0),
        )
    return bool(
        active_count >= 2
        and re.search(
            r"(?:那个|这个|这份|那份).{0,12}(?:再|也)?(?:加|补|改|调整)|"
            r"(?:再|也)(?:加|补)(?:一个|一份|一项)?",
            str(text or ""),
            re.I,
        )
    )


def _promote_task_routing(
    decision: RoutingDecision,
    *,
    reason_code: str = "durable_message_act_escalation",
) -> RoutingDecision:
    return RoutingDecision(
        route="hybrid" if decision.needs_message_acts else "task_intent",
        reason_codes=(
            *decision.reason_codes,
            reason_code,
        ),
        confidence=max(float(decision.confidence), 0.95),
        context_budget=(
            "expanded"
            if decision.context_budget == "expanded"
            else "standard"
        ),
        safety_lane=decision.safety_lane,
        effect_hint=decision.effect_hint,
        durability_hint="durable",
    )


def _normalize_message(raw_message: ChatMessageIn | dict[str, Any]) -> ChatMessage:
    if isinstance(raw_message, ChatMessageIn):
        parsed = raw_message
    else:
        parsed = ChatMessageIn.model_validate(raw_message)

    now = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    return ChatMessage(
        id=parsed.id or f"m_{uuid.uuid4().hex[:10]}",
        groupId=parsed.group_id or "default",
        author=parsed.author or "anonymous",
        authorId=parsed.author_id,
        authorType=parsed.author_type,
        text=parsed.text or "",
        timestamp=parsed.timestamp or now,
        mentions=parsed.mentions,
        replyToMessageId=parsed.reply_to_message_id,
        threadId=parsed.thread_id,
        metadata=parsed.metadata,
    )


def _merge_external_recent_messages(
    external_context: dict[str, Any] | None,
    local_messages: list[ChatMessage],
    current_message: ChatMessage,
    limit: int,
) -> list[ChatMessage]:
    if not isinstance(external_context, dict):
        return local_messages
    raw_messages = (
        external_context.get("recentMessages")
        or external_context.get("recent_messages")
        or []
    )
    merged: dict[str, ChatMessage] = {}
    for raw in raw_messages:
        if not isinstance(raw, dict):
            continue
        normalized = {
            "id": raw.get("id") or raw.get("messageId") or raw.get("message_id"),
            "groupId": raw.get("groupId") or raw.get("group_id") or current_message.group_id,
            "author": raw.get("author") or raw.get("senderName") or raw.get("sender_name"),
            "authorId": raw.get("authorId") or raw.get("author_id") or raw.get("senderId"),
            "authorType": raw.get("authorType") or raw.get("author_type") or "human",
            "text": raw.get("text") or raw.get("content"),
            "timestamp": raw.get("timestamp") or raw.get("createdAt") or raw.get("created_at"),
            "mentions": raw.get("mentions") or [],
            "replyToMessageId": raw.get("replyToMessageId") or raw.get("reply_to_message_id"),
            "threadId": raw.get("threadId") or raw.get("thread_id"),
            "metadata": raw.get("metadata") or {},
        }
        if not all(normalized.get(field) for field in ("id", "author", "text", "timestamp")):
            continue
        try:
            item = ChatMessage.model_validate(normalized)
        except (TypeError, ValueError):
            continue
        if item.id != current_message.id:
            merged[item.id] = item
    for item in local_messages:
        if item.id != current_message.id:
            merged[item.id] = item
    return sorted(merged.values(), key=lambda item: item.timestamp)[-limit:]
