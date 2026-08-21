from __future__ import annotations

"""Thin application pipeline for the v5 semantic observation stage."""

import json
import re
from copy import deepcopy
from dataclasses import dataclass
from typing import Any

from ...pre_filter import PrefilterResult, prefilter_message
from ...group_member_policy import (
    is_agent_member,
    member_name,
    member_references,
    resolve_agent_reference,
)
from ...schema import ChatMessage, IntentResult, ModelExecutionDecision
from .context import ContextBudget, build_semantic_payload
from .cost_router import CostRoute, decide_cost_route
from .extractor import run_unified_intent_skill
from .prompt import UNIFIED_INTENT_INSTRUCTIONS


@dataclass(slots=True)
class PipelineItem:
    message: ChatMessage
    prefilter: PrefilterResult
    route: CostRoute
    result: IntentResult | None
    meta: dict[str, Any]
    event_intent_keys: list[str]


@dataclass(slots=True)
class PipelineBatch:
    items: list[PipelineItem]
    shared_meta: dict[str, Any]
    provider_called: bool


class UnifiedIntentPipeline:
    """One provider call followed by immutable per-message projections."""

    async def analyze(
        self,
        *,
        messages: list[ChatMessage],
        recent_messages: list[ChatMessage],
        tasks: dict[str, dict[str, Any]],
        candidates: list[dict[str, Any]],
        goals: list[dict[str, Any]],
        group_members: list[dict[str, Any]],
        model: str,
        force_mock: bool,
        external_context: dict[str, Any] | None = None,
    ) -> PipelineBatch:
        prefilters = [prefilter_message(message) for message in messages]
        routes = [
            decide_cost_route(message, prefilter)
            for message, prefilter in zip(messages, prefilters, strict=True)
        ]
        provider_indexes = [
            index for index, route in enumerate(routes) if route.needs_provider
        ]
        observations: dict[str, Any] = {}
        shared_meta: dict[str, Any] = {
            "semantic_contract_version": "5.2",
            "provider_call_count": 0,
            "cross_contract_retry_count": 0,
        }
        payload: dict[str, Any] | None = None
        if provider_indexes:
            provider_messages = [messages[index] for index in provider_indexes]
            standard = any(
                routes[index].context_budget == "standard"
                for index in provider_indexes
            )
            payload = build_semantic_payload(
                messages=provider_messages,
                recent_messages=recent_messages,
                tasks=tasks,
                candidates=candidates,
                goals=goals,
                group_members=group_members,
                external_context=external_context,
                skill="gm_agent_unified_intent_v5",
                contract_version="5.2",
                budget=(
                    ContextBudget()
                    if standard
                    else ContextBudget(
                        max_work_items=2,
                        max_recent_messages=3,
                        max_history_chars=2600,
                        max_fact_items=10,
                        max_agents=8,
                    )
                ),
            )
            extracted, provider_meta = await run_unified_intent_skill(
                payload,
                force_mock=force_mock,
                model=model,
            )
            observations = {
                item.message_id: item for item in extracted.message_results
            }
            actual_call_count = int(
                provider_meta.get("unified_provider_call_count")
                if provider_meta.get("unified_provider_call_count") is not None
                else 0 if provider_meta.get("used_mock") else 1
            )
            shared_meta = {
                **provider_meta,
                "provider_call_count": actual_call_count,
                "context_view": _context_diagnostics(payload),
                "prompt_budget": {
                    "static_instruction_chars": len(
                        UNIFIED_INTENT_INSTRUCTIONS
                    ),
                    "dynamic_payload_chars": len(json.dumps(
                        payload,
                        ensure_ascii=False,
                        separators=(",", ":"),
                    )),
                    "work_item_count": len(payload.get("work_items") or []),
                    "recent_message_count": len(
                        payload.get("recent_messages") or []
                    ),
                    "group_directory_count": len(
                        payload.get("group_directory") or []
                    ),
                },
            }

        result_items: list[PipelineItem] = []
        usage_owner = provider_indexes[0] if provider_indexes else -1
        for index, (message, prefilter, route) in enumerate(
            zip(messages, prefilters, routes, strict=True)
        ):
            item_meta = deepcopy(shared_meta)
            item_meta.update({
                "routing": route.to_dict(),
                "routing_context": _routing_context_from_payload(payload),
                "analysis_mode": (
                    "micro_batch_v5" if len(messages) > 1 else "single_v5"
                ),
                "execution_decision_source": (
                    "unified_v5" if route.needs_provider else "deterministic"
                ),
                "action_authority": "deterministic_policy",
                "intent_contract_version": "3.0",
            })
            keys: list[str] = []
            if route.mode == "drop":
                result = None
            elif route.mode == "deterministic":
                result = IntentResult(
                    message_acts=(
                        [deepcopy(route.deterministic_act)]
                        if route.deterministic_act is not None else []
                    )
                )
                item_meta["semantic_contract_version"] = "deterministic-v1"
                # Empty native deltas still use the canonical effect lane; a
                # deterministic query must not fall back into legacy semantic
                # postprocessors merely because it has no task mutation.
                item_meta["intent_contract_version"] = "3.0"
            else:
                observation = observations.get(message.id)
                if observation is None:
                    # Keep the message and the provider diagnostics, but do not
                    # invent state mutations. Valid siblings in the same batch
                    # remain independently projectable.
                    result = IntentResult()
                    item_meta["unresolved_observation"] = next(
                        (
                            dict(item)
                            for item in shared_meta.get(
                                "unresolved_message_observations"
                            ) or []
                            if str(item.get("message_id") or "") == message.id
                        ),
                        {
                            "message_id": message.id,
                            "category": "missing_observation",
                            "error": "no valid semantic observation returned",
                        },
                    )
                    item_meta["semantic_observation_resolved"] = False
                else:
                    result = observation.to_legacy_intent_result()
                    keys = list(observation.event_intent_keys)
                    item_meta["semantic_observation_resolved"] = True
                    grounded_act_targets: list[str] = []
                    for act in result.message_acts:
                        if not str(act.addressed_agent_ref or "").strip():
                            continue
                        if _trusted_explicit_execution_target(
                            message,
                            str(act.addressed_agent_ref),
                            group_members,
                        ):
                            grounded_act_targets.append(
                                str(act.addressed_agent_ref)
                            )
                        else:
                            act.addressed_agent_ref = None
                    if grounded_act_targets:
                        item_meta["explicit_execution_targets"] = (
                            grounded_act_targets
                        )
                    grounded_message_target: str | None = None
                    if observation.addressed_agent_ref and (
                        _trusted_explicit_execution_target(
                            message,
                            observation.addressed_agent_ref,
                            group_members,
                        )
                    ):
                        grounded_message_target = observation.addressed_agent_ref
                        item_meta["explicit_execution_target"] = (
                            observation.addressed_agent_ref
                        )
                    elif observation.addressed_agent_ref:
                        # Agent identity is an authorization boundary.  The
                        # model may identify semantic suitability, but a direct
                        # execution target must also be grounded in the current
                        # message's literal mention or assignment structure.
                        result.execution_decision = ModelExecutionDecision()
                        item_meta["rejected_execution_target"] = {
                            "value": observation.addressed_agent_ref,
                            "reason": "not_grounded_in_current_message",
                        }
                    # Execution is derived only after every model-proposed
                    # Agent reference has crossed the literal directory
                    # boundary.  Reusing the pre-grounding projection lets a
                    # cleared hallucinated reference retain execute_agent.
                    grounded_observation = observation.model_copy(update={
                        "message_acts": deepcopy(result.message_acts),
                        "addressed_agent_ref": grounded_message_target,
                    })
                    result.execution_decision = (
                        grounded_observation.execution_decision
                    )
                    item_meta["formation_evidence"] = {
                        "authority": "unified_semantic_observation",
                        "confirmed_delta_indexes": [
                            delta_index
                            for delta_index, delta in enumerate(
                                observation.task_deltas
                            )
                            if delta.formation_signal == "task_confirmed"
                            and delta.execution_commitment in {
                                "proposer_commitment",
                                "approver_confirmation",
                                "agent_handoff",
                            }
                        ],
                        "commitments_by_delta": {
                            str(delta_index): delta.execution_commitment
                            for delta_index, delta in enumerate(
                                observation.task_deltas
                            )
                        },
                    }
                    item_meta["work_identity_envelope"] = (
                        _identity_envelope(payload)
                    )
                item_meta["task_projection_guard"] = {
                    "required": False,
                    "satisfied": True,
                    "missing": False,
                    "authority": "single_observation_no_cross_contract_guard",
                }
            if index != usage_owner and provider_indexes:
                _clear_shared_usage(item_meta)
                item_meta["batch_shared_call"] = True
            result_items.append(PipelineItem(
                message=message,
                prefilter=prefilter,
                route=route,
                result=result,
                meta=item_meta,
                event_intent_keys=keys,
            ))
        return PipelineBatch(
            items=result_items,
            shared_meta=shared_meta,
            provider_called=bool(
                provider_indexes
                and int(shared_meta.get("provider_call_count") or 0) > 0
            ),
        )


def _identity_envelope(payload: dict[str, Any] | None) -> dict[str, Any]:
    work_items = payload.get("work_items") if isinstance(payload, dict) else []
    refs = [
        {
            "type": str(item.get("type") or ""),
            "id": str(item.get("id") or ""),
            "title": str(item.get("title") or ""),
            "evidence_message_ids": list(
                item.get("evidence_message_ids") or []
            ),
        }
        for item in work_items or []
        if isinstance(item, dict) and item.get("id")
    ]
    return {
        "schema_version": "2.0",
        "strict_existing_ref_allowlist": True,
        "eligible_existing_refs": refs,
        "eligible_goal_context_refs": [
            item for item in refs if item["type"] == "goal"
        ],
        "mode": "minimal_work_view",
    }


def _routing_context_from_payload(
    payload: dict[str, Any] | None,
) -> dict[str, Any]:
    refs = payload.get("work_items") if isinstance(payload, dict) else []
    return {
        "relevantGoalIds": [
            item["id"] for item in refs or [] if item.get("type") == "goal"
        ],
        "relevantTaskIds": [
            item["id"] for item in refs or [] if item.get("type") == "task"
        ],
        "relevantCandidateIds": [
            item["id"] for item in refs or [] if item.get("type") == "candidate"
        ],
        "relationReasonCodes": ["minimal_work_view"],
        "activeGoalCount": sum(
            1 for item in refs or [] if item.get("type") == "goal"
        ),
        "activeTaskCount": sum(
            1 for item in refs or []
            if item.get("type") in {"task", "candidate"}
        ),
    }


def _context_diagnostics(payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "version": "minimal-work-view-v1",
        "work_item_ids": [
            f"{item.get('type')}:{item.get('id')}"
            for item in payload.get("work_items") or []
        ],
        "recent_message_ids": [
            str(item.get("id") or "")
            for item in payload.get("recent_messages") or []
        ],
        "full_runtime_state_included": False,
        "agent_capabilities_included": True,
        "agent_capability_shape": "exact_ids_only",
        "audit_history_included": False,
        "prefilter_payload_included": False,
    }


def _clear_shared_usage(meta: dict[str, Any]) -> None:
    meta["provider_call_count"] = 0
    meta["attempt_count"] = 0
    meta["retry_count"] = 0
    meta["attempts"] = []
    meta["latency_ms"] = 0
    meta["usage"] = {
        "input_tokens": 0,
        "output_tokens": 0,
        "total_tokens": 0,
        "cache_read_tokens": 0,
        "cache_write_tokens": 0,
        "cache_miss_tokens": 0,
        "cache_hit_ratio": 0.0,
        "shared_from_batch": True,
    }


def _trusted_explicit_execution_target(
    message: ChatMessage,
    reference: str,
    group_members: list[dict[str, Any]],
) -> bool:
    resolved = resolve_agent_reference(group_members, reference)
    if not resolved:
        return False
    for mention in message.mentions:
        if resolve_agent_reference(group_members, mention) == resolved:
            return True
    aliases = {
        value.strip().lstrip("@").casefold()
        for member in group_members
        if is_agent_member(member) and member_name(member) == resolved
        for value in member_references(member)
        if str(value or "").strip()
    }
    text = str(message.text or "")
    folded = text.casefold()
    if any(f"@{alias}" in folded for alias in aliases):
        return True
    for alias in sorted(aliases, key=len, reverse=True):
        if not alias or alias not in folded:
            continue
        pattern = re.compile(
            rf"(?:请|让|派|交给|由|找)\s*.{{0,10}}{re.escape(alias)}",
            re.I,
        )
        if pattern.search(text):
            return True
    # Natural group requests often address GM and name a directory-backed
    # Agent by role ("派数据 Agent") rather than repeating its full display
    # name.  This is still explicit assignment syntax, unlike merely discussing
    # that Agent's output or capability.
    return bool(re.search(
        r"(?:请|让|派|交给|由|找)\s*.{0,10}(?:agent|助手|智能体)",
        text,
        re.I,
    ))


__all__ = [
    "PipelineBatch",
    "PipelineItem",
    "UnifiedIntentPipeline",
]
