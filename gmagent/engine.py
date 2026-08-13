from __future__ import annotations

import copy
import os
import re
import uuid
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

from .batch_intent import (
    BatchIntentResult,
    BatchIntentValidationError,
    BatchMessageIntent,
    build_batch_intent_payload,
    run_batch_intent_skill,
)
from .execution_intent import (
    is_natural_task_execution_commitment as _is_natural_task_execution_commitment,
    message_defines_execution_topology as _message_defines_execution_topology,
)
from .fact_semantics import fact_values_equivalent, normalize_fact_value
from .goal_orchestration import (
    _direct_read_only_goal_kind,
    finalize_batch_action_plans,
)
from .group_member_policy import group_has_executable_agent, is_agent_member
from .intent_skill import build_intent_skill_payload
from .llm_client import run_intent_skill
from .message_act_skill import (
    build_message_act_payload,
    recover_message_act_semantics,
    run_message_act_skill,
)
from .openai_compatible_chat import StructuredOutputError
from .model_catalog import (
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
    api_model_name,
    build_model_options,
    default_available_models,
    is_model_accessible,
    provider_for_model,
)
from .pre_filter import has_explicit_agent_handoff, prefilter_message
from .routing import (
    RoutingContext,
    RoutingDecision,
    build_deterministic_message_act,
    build_routing_context,
    decide_route,
)
from .semantic_policy import (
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
from .schema import (
    ChatMessage,
    ChatMessageIn,
    CollaborationIntent,
    FieldMutation,
    IntentResult,
    MessageAct,
    MessageFact,
    StructuredTaskDescription,
    TaskEvent,
    UserExecutionPlan,
    canonical_task_affected_field,
    split_gm_action,
)
from .state_merger import (
    REFRESHABLE_AGENT_TASK_STATUSES,
    TaskStateStore,
    _merge_candidate_event,
    _score_task_readiness,
)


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

    async def ingest_message(
        self,
        raw_message: ChatMessageIn | dict[str, Any],
        *,
        force_mock: bool = False,
        external_context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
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
            and not routing.needs_task_intent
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
        durable_act_message_ids = _task_projection_message_ids(act_result)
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
            payload = build_intent_skill_payload(
                current_message=message,
                recent_messages=recent_messages,
                task_state_summary=(
                    list(external_context.get("taskStateSummary") or [])
                    if isinstance(external_context, dict) and external_context.get("taskStateSummary")
                    else self.store.build_state_summary(query_text=message.text)
                ),
                unresolved_candidates=self.store.get_unresolved_candidates(
                    5,
                    include_recent_ignored=True,
                    query_text=message.text,
                ),
                prefilter_result=prefilter_payload,
                group_members=self.group_members,
                external_context=external_context,
            )
            result, task_meta = await run_intent_skill(
                payload,
                force_mock=force_mock,
                model=self.selected_model,
            )
        else:
            result = IntentResult()
            task_meta = None
        if act_result is not None:
            result.message_acts = list(act_result.message_results[0].message_acts)
            if not run_tasks:
                result.execution_decision = (
                    act_result.message_results[0].execution_decision
                )
        elif deterministic_act is not None:
            result.message_acts = [deterministic_act]
        meta = _combine_pipeline_meta(task_meta, act_meta)
        meta["routing_escalated"] = routing_escalated
        meta["routing_escalation_reason"] = (
            "durable_message_act_requires_task_projection"
            if routing_escalated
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

        durable_act_message_ids = _task_projection_message_ids(act_result)
        escalated_indexes: list[int] = []
        for index, (message, routing) in enumerate(zip(messages, routings, strict=True)):
            if (
                message.id not in durable_act_message_ids
                or routing.needs_task_intent
            ):
                continue
            routings[index] = _promote_task_routing(routing)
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
        if task_messages:
            task_query_text = "\n".join(
                message.text for message in task_messages
            )
            payload = build_batch_intent_payload(
                messages=task_messages,
                recent_messages=recent_messages,
                task_state_summary=self.store.build_state_summary(
                    query_text=task_query_text,
                ),
                unresolved_candidates=self.store.get_unresolved_candidates(
                    8,
                    include_recent_ignored=True,
                    query_text=task_query_text,
                ),
                prefilter_results=[
                    prefilter_payloads[index]
                    for index in task_indexes
                ],
                group_members=self.group_members,
                external_context=external_context,
            )
            task_result, task_meta = await run_batch_intent_skill(
                payload,
                force_mock=force_mock,
                model=self.selected_model,
            )

        batch_result = _empty_batch_intent_result(messages)
        batch_items_by_id = {
            item.message_id: item
            for item in batch_result.message_results
        }
        if task_result is not None:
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
            task_message_ids = {
                messages[index].id for index in task_indexes
            }
            for item in batch_result.message_results:
                if item.message_id in acts_by_message:
                    item.intent_result.message_acts = acts_by_message[
                        item.message_id
                    ]
                if (
                    item.message_id not in task_message_ids
                    and item.message_id in execution_by_message
                ):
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
        _suppress_mislinked_candidate_status_projection(
            result,
            message,
            self.store.candidates,
            meta,
        )
        _repair_explicit_independent_work_identity(
            result,
            message,
            self.store,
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
        _reconcile_composite_task_policy(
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
        _normalize_task_event_semantics(result, message, meta, self.group_members)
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
        _enforce_downstream_impact_action(
            result,
            message,
            self.store.candidates,
            meta,
        )
        _enforce_collaboration_action(
            result,
            message,
            self.store.candidates,
            meta,
        )
        _enforce_unowned_privileged_dependency_reminder(
            result,
            message,
            meta,
        )
        _normalize_agent_task_action(
            result,
            prefilter.to_dict(),
            message,
            meta,
            candidate_context=self.store.candidates,
            state_store=self.store,
            group_members=self.group_members,
            formation_policy=self.task_formation_policy,
        )
        _enforce_group_safety_action(
            result,
            message,
            meta,
            recent_decisions=self.store.decisions,
        )
        _normalize_result_consistency(result, message, meta)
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

    def snapshot(self) -> dict[str, Any]:
        snapshot = self.store.snapshot()
        model_config = self.get_model_config()
        snapshot["modelConfig"] = model_config
        snapshot["model_config"] = model_config
        return snapshot

    def get_model_config(self) -> dict[str, Any]:
        current_provider = provider_for_model(self.selected_model)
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
    repaired: list[str] = []
    for event in result.task_events:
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
            "independent_work_formation",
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
        scope_expansion = bool(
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
    deliverable = (
        "事故处置与客户同步包"
        if incident_bundle
        else _bundle_title_from_message(message.text) or "综合交付包"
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
            _bundle_title_from_message(message.text) or deliverable
        )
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
    """Keep a direct one-Agent Goal out of the TaskCandidate lane.

    A provider may emit both a TaskEvent and a MessageAct for the same lookup
    or calendar operation.  The Goal lane can execute these closed-world
    requests immediately and retain their conversational lifecycle.  Keeping
    the duplicate TaskEvent either creates a narrow Candidate or causes Goal
    execution to delegate to a control plane that has no matching runnable
    Task.  Only one-capability, non-privileged, message-local events qualify.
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
    meta["task_projection_guard"] = {
        "required": False,
        "satisfied": True,
        "missing": False,
        "suppressed": True,
        "reason": (
            "direct_read_only_goal_fast_path"
            if direct_kind
            else "direct_scheduled_goal_fast_path"
        ),
    }
    meta["semantic_normalizations"] = _unique([
        *meta.get("semantic_normalizations", []),
        (
            "direct_read_only_task_projection_suppressed"
            if direct_kind
            else "direct_scheduled_task_projection_suppressed"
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
        if not terminal_action_target_is_grounded(
            event_title,
            message.text,
            minimum_containment=0.4,
        ):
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


def _normalize_task_event_semantics(
    result: IntentResult,
    message: ChatMessage,
    meta: dict[str, Any],
    group_members: list[dict[str, Any]],
) -> None:
    normalized: list[str] = []
    for event in result.task_events:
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
            inferred_deadline = bool(
                not deadline and _message_has_inferable_deadline(message.text)
            )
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
                    "omitted_deadline_recovered_from_current_message"
                    if inferred_deadline
                    else "provider_deadline_reconciled_with_message_time"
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
            return reference.replace(
                hour=hour,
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
    return reference.replace(
        hour=hour,
        minute=minute,
        second=0,
        microsecond=0,
    ).isoformat()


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
        and str(
            member.get("actor_type")
            or member.get("actorType")
            or ""
        ).casefold() == "human"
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


def _enforce_downstream_impact_action(
    result: IntentResult,
    message: ChatMessage,
    candidates: list[dict[str, Any]],
    meta: dict[str, Any],
) -> None:
    decision = result.gm_agent_decision
    if not any(event.event_type == "cancel" for event in result.task_events):
        return

    changed_ids = {event.link_id for event in result.task_events if event.link_id}
    candidate_by_id = {str(item.get("id")): item for item in candidates}
    cancelled_titles = _unique([
        event.task_title for event in result.task_events if event.event_type == "cancel"
    ])
    impacted_by_id: dict[str, str] = {}
    for link in result.context_links:
        if link.link_id in changed_ids:
            continue
        if "downstream_dependency_impact" not in link.reason_codes:
            continue
        candidate = candidate_by_id.get(link.link_id)
        if not candidate or candidate.get("status") != "pending":
            continue
        impacted_by_id[link.link_id] = link.task_title

    for candidate in candidates:
        candidate_id = str(candidate.get("id") or "")
        if not candidate_id or candidate_id in changed_ids or candidate.get("status") != "pending":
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

    if not impacted_by_id:
        return

    impacted_titles = _unique(list(impacted_by_id.values()))
    cancelled_text = "、".join(cancelled_titles) or "上游任务"
    impacted_text = "、".join(impacted_titles)
    draft = (
        f"{cancelled_text}已取消，但{impacted_text}仍受到该变更影响。"
        f"请确认这些下游事项是否同步取消或调整，避免继续执行失效方案。"
    )
    reason = f"上游取消已经影响仍处于活跃状态的下游意图：{impacted_text}。"
    if decision.external_action != "none":
        if decision.external_action == "group_message":
            combined = f"{decision.reason or ''} {decision.message_draft or ''}"
            missing_titles = [title for title in impacted_titles if title not in combined]
            if missing_titles:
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

    _set_decision_action(decision, "risk_reminder")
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
        intent_type="remind",
        target_scope="group",
        reason=reason,
        reason_codes=["downstream_dependency_impact", "collaboration_value"],
        urgency="high",
        confidence=0.92,
    )]
    result.should_gm_agent_speak = True
    meta["decision_override"] = "downstream_dependency_risk_reminder"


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


def _enforce_collaboration_action(
    result: IntentResult,
    message: ChatMessage,
    candidates: list[dict[str, Any]],
    meta: dict[str, Any],
) -> None:
    """Apply high-value collaboration policies that should not vary by provider wording."""
    decision = result.gm_agent_decision
    if decision.external_action != "none" or not result.task_events:
        return

    text = str(message.text or "").strip()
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
    )
    competing_values = deadline_conflict or any(
        "competing_values" in event.reason_codes
        for event in result.task_events
    )
    if competing_values:
        if deadline_conflict:
            for event in result.task_events:
                if "deadline" in event.affected_fields:
                    event.reason_codes = _unique([*event.reason_codes, "competing_values"])
        title = next((event.task_title for event in result.task_events if event.task_title), "当前任务")
        _set_group_collaboration_action(
            result,
            action="ask_clarification",
            intent_type="ask_clarification",
            draft=f"{title}存在相互竞争的时间、范围或口径，请有决策权的负责人确认最终值后再继续。",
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

    pending_candidates = [
        item for item in candidates
        if item.get("status") == "pending"
    ]
    ambiguous_scope_change = bool(
        len(pending_candidates) >= 2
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
            options = "、".join(titles[:3]) or "现有意图轨迹"
            _set_group_collaboration_action(
                result,
                action="ask_clarification",
                intent_type="ask_clarification",
                draft=f"“{text}”可能关联多个意图轨迹（{options}）。请明确要补充哪一项，避免更新错任务。",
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
        r"(卡在|卡着|受阻|阻塞|白名单|未批准|没批|未开通|无法连接|不能连|"
        r"依赖未满足|等待审批|待审批|前置条件|blocked|blocker)",
        text,
        re.I,
    ))
    if not (approval_pending or blocker):
        return

    topic = "法务或审批依赖" if approval_pending else "安全组白名单或前置依赖"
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
        if not prior_deadline or _deadline_values_equivalent(prior_deadline, event.deadline):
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


def _deadline_values_equivalent(left: str, right: str) -> bool:
    left_norm = re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", str(left or "").lower())
    right_norm = re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", str(right or "").lower())
    if left_norm == right_norm or left_norm in right_norm or right_norm in left_norm:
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
    if left in right or right in left:
        return True
    stop_bigrams = {"任务", "计划", "确认", "完成", "相关", "系统", "数据"}
    left_bigrams = {left[index:index + 2] for index in range(max(0, len(left) - 1))}
    right_bigrams = {right[index:index + 2] for index in range(max(0, len(right) - 1))}
    if (left_bigrams & right_bigrams) - stop_bigrams:
        return True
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
    natural_commitment = _is_natural_task_execution_commitment(message.text)
    if (
        not result.task_events
        and natural_commitment
        and authorized_actor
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
    dispatch_requested = _is_explicit_agent_dispatch(message.text)
    explicit_dispatch = dispatch_requested and authorized_actor
    explicit_system_planning = _is_system_planning_delegation(message.text)
    natural_default_candidate = bool(
        natural_commitment
        and authorized_actor
        and _group_has_executable_agent(members)
        and not dispatch_requested
        and not _message_defines_execution_topology(message.text)
        and result.task_events
    )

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
                and _is_group_agent_reference(
                    event.task_description.owner,
                    members,
                )
                and not _message_assigns_owner(
                    message.text,
                    event.task_description.owner,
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
                cleanup_normalizations.append(
                    "inferred_agent_owner_removed_for_default_system_planning"
                )
        if cleanup_normalizations:
            meta["semantic_normalizations"] = _unique([
                *meta.get("semantic_normalizations", []),
                *cleanup_normalizations,
            ])

    preliminary_projection = (
        _agent_task_projection(
            result,
            message,
            None,
            state_store,
            candidate_context,
        )
        if natural_default_candidate
        else {}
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
    natural_system_planning = bool(
        natural_default_candidate
        and (not projected_owner or inherited_human_accountability_owner)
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
        authorized_actor
        and (
            (explicit_system_planning and dispatch_requested)
            or natural_system_planning
        )
    )
    if system_planning_requested and planning_dispatch_authorized and result.task_events:
        if inherited_human_accountability_owner:
            meta["human_accountability_owner_preserved"] = projected_owner
        for event in result.task_events:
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
                "agent_handoff_requested",
                "agent_task_runnable",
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
            result,
            message,
            None,
            state_store,
            candidate_context,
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
            natural_system_planning and formation_policy == "assisted"
        )
        _set_decision_action(
            decision,
            "suggest_agent_task" if assisted_planning else "create_agent_task",
        )
        decision.target_scope = "group" if assisted_planning else "agent_only"
        decision.message_draft = (
            "任务信息已收敛，我可以根据群内 Agent 能力自主拆解和分配；确认后开始规划。"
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
            *(
                [
                    "group_autonomy_policy",
                    "autonomous_suggestion",
                    "requires_human_confirmation",
                ]
                if assisted_planning
                else []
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
        decision.message_draft = _build_suggestion_draft(result, target_agent)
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
            decision.message_draft = _build_suggestion_draft(result, target_agent)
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
                    result, target_agent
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
            _set_decision_action(decision, "suggest_agent_task")
            decision.target_scope = "group"
            decision.confidence = max(
                decision.confidence,
                max((event.confidence for event in result.task_events), default=0),
                0.86,
            )
            if prior_action == "ask_clarification" or not decision.message_draft:
                decision.message_draft = _build_suggestion_draft(
                    result,
                    target_agent,
                )
            decision.reason = (
                "convergence signal plus runnable task fields detected; promoted "
                f"from {prior_action} to suggest_agent_task for human confirmation."
            )
            decision.reason_codes = _unique([
                *decision.reason_codes,
                "consensus_reached",
                "agent_task_runnable",
                "collaboration_value",
            ])
            result.should_gm_agent_speak = True
            meta["decision_override"] = "converged_task_promoted_to_suggest_agent_task"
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
        decision.message_draft = decision.message_draft or _build_suggestion_draft(result, target_agent)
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
    projection = _agent_task_projection(
        result, message, target_agent, state_store, candidate_context
    )
    if not _projection_allows_agent_suggestion(projection):
        _demote_agent_action_for_projection(result, projection, meta)
        return
    _set_decision_action(decision, "create_agent_task")
    decision.target_scope = "agent_only"
    if not decision.message_draft:
        decision.message_draft = _build_suggestion_draft(result, target_agent)
    decision.confidence = max(decision.confidence, confidence, 0.85)
    decision.reason = (
        "prefilter detected an explicit Agent handoff, and the skill extracted "
        f"a runnable task event; promoted from model action to create_agent_task. {decision.reason}"
    ).strip()
    decision.reason_codes = _unique([
        *decision.reason_codes,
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
    work_request = any(
        act.act_type == "request" and act.semantic_kind != "none"
        for act in result.message_acts
    ) or any(
        "explicit_task_request" in set(event.reason_codes)
        and event.event_type not in {"cancel", "block"}
        for event in result.task_events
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

    target_agent = _infer_target_agent(result, message, group_members)
    # Inferred capability matches are recommendations, not user assignments.
    # Keep the durable envelope on the system-planning lane so the task-graph
    # planner remains the authority for single-vs-multi Agent decomposition.
    system_planning = True
    for event in result.task_events:
        event.reason_codes = _unique([
            *event.reason_codes,
            "group_autonomy_policy",
            "agent_task_runnable",
            *( ["system_planning_requested"] if system_planning else [] ),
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
        meta["autonomy_policy"] = {
            "mode": formation_policy,
            "outcome": "clarify",
            "risk": _autonomy_risk_class(result),
            "authorizedActor": authorized_actor,
        }
        return True

    risk_class = _autonomy_risk_class(result)
    safe_to_auto_execute = bool(
        formation_policy == "auto_authorized"
        and authorized_actor
        and risk_class == "low"
    )
    decision = result.gm_agent_decision
    if safe_to_auto_execute:
        for event in result.task_events:
            event.formation_signal = "task_confirmed"
            event.confidence = max(event.confidence, 0.85)
            event.reason_codes = _unique([
                *event.reason_codes,
                "autonomous_safe_execution",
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
        for event in result.task_events:
            event.reason_codes = _unique([
                *event.reason_codes,
                "autonomous_suggestion",
            ])
        _set_decision_action(decision, "suggest_agent_task")
        decision.target_scope = "group"
        decision.message_draft = (
            f"{target_agent} 是当前首选能力匹配；我可以按群内能力完成规划与分配，确认后执行。"
            if target_agent
            else "这项工作适合由群内 Agent 协作完成；我可以自主拆解并分配，是否开始？"
        )
        decision.reason = (
            "group autonomy policy produced a human-confirmed suggestion because "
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

    meta["autonomy_policy"] = {
        "mode": formation_policy,
        "outcome": outcome,
        "risk": risk_class,
        "authorizedActor": authorized_actor,
        "targetAgent": target_agent,
        "systemPlanning": system_planning,
        "readinessScore": projection.get("readiness_score"),
    }
    return True


def _autonomy_risk_class(result: IntentResult) -> str:
    effects = {
        act.requested_effect
        for act in result.message_acts
        if act.semantic_kind != "none"
    }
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
        return state_store.preview_event_projection(message, result.task_events[0])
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
        r"(?:子任务|并行|依赖|Agent|agent|任务图|执行图)",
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

    confidence = max((event.confidence for event in result.task_events), default=0)
    if confidence < 0.78:
        return False

    target_agent = _infer_target_agent(result, message, group_members)
    if not target_agent:
        return False

    _apply_inferred_target_agent(result, message, group_members)
    projection = _agent_task_projection(
        result,
        message,
        target_agent,
        state_store,
        candidate_context,
    )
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
        if event.owner and not event.owner.endswith("Agent"):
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
) -> str | None:
    text = _combined_task_text(result, message)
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

        task_tokens = _routing_tokens(text)
        scored: list[tuple[float, str]] = []
        for agent in available_agents:
            name = str(agent.get("name") or agent.get("displayName") or agent.get("id") or "").strip()
            metadata = agent.get("metadata") if isinstance(agent.get("metadata"), dict) else {}
            descriptors = [
                *([str(item) for item in agent.get("roles", [])] if isinstance(agent.get("roles"), list) else []),
                str(agent.get("role") or ""),
                str(metadata.get("title") or ""),
                *(
                    [str(item) for item in metadata.get("capabilities", [])]
                    if isinstance(metadata.get("capabilities"), list)
                    else []
                ),
            ]
            descriptor_text = " ".join(item for item in descriptors if item)
            descriptor_tokens = _routing_tokens(descriptor_text)
            overlap = task_tokens & descriptor_tokens
            exact_bonus = sum(
                3.0
                for item in descriptors
                if len(item.strip()) >= 2 and item.strip().casefold() in lowered
            )
            scored.append((exact_bonus + len(overlap) * 0.6, name))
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
        r"(那就这样定|这样定|按这个口径|规则齐了|信息齐了|信息够了|就按这个|"
        r"口径定了|口径齐了|口径已齐|口径就按这些|范围齐了|条件齐了|"
        r"范围和交付都定了|信息够用了|可以执行了|可以开始了)",
        text,
    ))


def _build_suggestion_draft(result: IntentResult, target_agent: str | None) -> str:
    event = result.task_events[0] if result.task_events else None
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
    return (
        f"当前任务信息已基本完整，建议交给 {target_agent or 'GeneralTaskAgent'} 执行。请确认是否执行：\n"
        f"- 任务：{title}\n"
        f"- 目标：{objective or title}\n"
        f"- 交付物：{deliverable or title}\n"
        f"- 执行者：{target_agent or 'GeneralTaskAgent'}\n"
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
            and not decision.needs_task_intent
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
    primary["pipeline_calls"] = {
        "task_intent": copy.deepcopy(task_meta),
        "message_act": copy.deepcopy(act_meta),
    }
    return primary


def _task_projection_message_ids(act_result: Any) -> set[str]:
    if act_result is None:
        return set()
    message_ids: set[str] = set()
    for item in getattr(act_result, "message_results", []) or []:
        if any(_message_act_requires_task_projection(act) for act in (
            getattr(item, "message_acts", []) or []
        )):
            message_ids.add(str(getattr(item, "message_id", "") or ""))
    return {message_id for message_id in message_ids if message_id}


def _message_act_requires_task_projection(act: MessageAct) -> bool:
    if act.operation in {"none", "reference", "cancel", "resolve"}:
        return False
    if act.semantic_kind in {"durable_work", "task_update"}:
        return True
    if (
        act.semantic_kind != "one_shot_action"
        or act.act_type != "request"
        or act.durability != "durable"
    ):
        return False
    fact_keys = {
        normalize_semantic_text(fact.key)
        for fact in act.fact_updates
        if fact.key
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
    return bool(fact_keys.intersection(durable_contract_keys))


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
