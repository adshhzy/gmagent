from __future__ import annotations

"""Thin V6 observation-and-proposal pipeline."""

import json
from copy import deepcopy
from dataclasses import dataclass
from typing import Any

from ..intent_shared.context import ContextBudget, build_semantic_payload
from ..intent_shared.cost_router import CostRoute, decide_cost_route
from ..intent_shared.prefilter import PrefilterResult, prefilter_message
from ..schema import ChatMessage
from .call_aggregation import combine_call_meta
from .contracts import (
    ActionProposalSet,
    InteractionProposal,
    UnifiedMessageObservationV6,
)
from .recovery import run_v6_intent_planner
from .execution_directive_review import review_execution_directive
from .prompt import V6_INTENT_INSTRUCTIONS


@dataclass(slots=True)
class PipelineItemV6:
    message: ChatMessage
    prefilter: PrefilterResult
    route: CostRoute
    observation: UnifiedMessageObservationV6 | None
    meta: dict[str, Any]


@dataclass(slots=True)
class PipelineBatchV6:
    items: list[PipelineItemV6]
    shared_meta: dict[str, Any]
    provider_called: bool


class IntentProposalPipelineV6:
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
        formation_policy: str,
        external_context: dict[str, Any] | None = None,
    ) -> PipelineBatchV6:
        prefilters = [prefilter_message(message) for message in messages]
        routes = [
            decide_cost_route(
                message,
                prefilter,
                contract_version="6.0",
            )
            for message, prefilter in zip(messages, prefilters, strict=True)
        ]
        provider_indexes = [
            index for index, route in enumerate(routes) if route.needs_provider
        ]
        observations: dict[str, UnifiedMessageObservationV6] = {}
        directive_review_metas: dict[str, dict[str, Any]] = {}
        payload: dict[str, Any] | None = None
        shared_meta: dict[str, Any] = {
            "semantic_contract_version": "6.0",
            "pipeline": "proposal_v6",
            "provider_call_count": 0,
            "legacy_postprocessors_executed": 0,
        }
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
                budget=(
                    ContextBudget()
                    if standard
                    else ContextBudget(
                        max_work_items=2,
                        max_batch_work_items=4,
                        max_recent_messages=3,
                        max_history_chars=2600,
                        max_fact_items=10,
                        max_agents=8,
                        max_formation_messages=3,
                        max_formation_chars=1600,
                    )
                ),
                skill="gm_agent_intent_action_proposal_v6",
                contract_version="6.0",
            )
            payload["policy_context"] = {
                "formation_policy": formation_policy,
            }
            extracted, provider_meta = await run_v6_intent_planner(
                payload,
                force_mock=force_mock,
                model=model,
            )
            observations = {
                item.message_id: item for item in extracted.message_results
            }
            shared_meta = {
                **provider_meta,
                "context_view": _context_diagnostics(payload),
                "prompt_budget": {
                    "static_instruction_chars": len(V6_INTENT_INSTRUCTIONS),
                    "dynamic_payload_chars": len(json.dumps(
                        payload,
                        ensure_ascii=False,
                        separators=(",", ":"),
                    )),
                    "work_item_count": len(payload.get("work_items") or []),
                    "recent_message_count": len(
                        payload.get("recent_messages") or []
                    ),
                    "formation_message_count": len(
                        payload.get("formation_history") or []
                    ),
                    "active_work_index_count": len(
                        payload.get("active_work_index") or []
                    ),
                    "group_directory_count": len(
                        payload.get("group_directory") or []
                    ),
                },
            }
            for message in provider_messages:
                observation = observations.get(message.id)
                if observation is None:
                    continue
                try:
                    reviewed, review_meta = await review_execution_directive(
                        payload, observation, model=model, force_mock=force_mock,
                    )
                    observations[message.id] = reviewed
                    if review_meta:
                        directive_review_metas[message.id] = review_meta
                except Exception as exc:
                    directive_review_metas[message.id] = {
                        "execution_directive_review_count": 1,
                        "execution_directive_review_error": (
                            f"{type(exc).__name__}: {exc}"[:500]
                        ),
                    }

        items: list[PipelineItemV6] = []
        usage_owner = provider_indexes[0] if provider_indexes else -1
        for index, (message, prefilter, route) in enumerate(
            zip(messages, prefilters, routes, strict=True)
        ):
            meta = deepcopy(shared_meta)
            meta.update({
                "routing": route.to_dict(),
                "analysis_mode": (
                    "micro_batch_v6" if len(messages) > 1 else "single_v6"
                ),
                "action_authority": "validated_action_plan",
                "proposal_authority": "llm",
                "effect_authority": "v6_effect_executor",
            })
            if index != usage_owner and provider_indexes:
                meta["usage"] = {}
                meta["usage_shared_by_batch"] = True
                meta["provider_call_count"] = 0
                meta["semantic_invocation_count"] = 0
                meta["serial_fallback_count"] = 0
                meta["initial_valid_message_count"] = 0
                meta["initial_invalid_message_count"] = 0
                meta["initial_invalid_error_counts"] = {}
                meta["recovered_message_count"] = 0
                meta["unresolved_message_count"] = 0
                meta["unresolved_error_counts"] = {}
                meta["latency_ms"] = None
                meta["attempts"] = []
                meta["attempt_count"] = 0
                meta["retry_count"] = 0
            review_meta = directive_review_metas.get(message.id) or {}
            if review_meta.get("usage"):
                provider_calls = int(meta.get("provider_call_count") or 0)
                invocations = int(meta.get("semantic_invocation_count") or 0)
                meta = combine_call_meta([meta, review_meta])
                meta["provider_call_count"] = provider_calls + 1
                meta["semantic_invocation_count"] = invocations + 1
            meta.update({
                key: deepcopy(value) for key, value in review_meta.items()
                if key.startswith("execution_directive_review")
            })
            if route.mode == "drop":
                observation = None
            elif route.mode == "deterministic":
                observation = _deterministic_observation(
                    message,
                    route.deterministic_act,
                    route.deterministic_reply,
                )
                meta["semantic_contract_version"] = "6.0-deterministic"
                meta["proposal_authority"] = "deterministic_capability"
            else:
                observation = observations.get(message.id)
                if observation is None:
                    meta["unresolved_observation"] = next(
                        (
                            deepcopy(item)
                            for item in shared_meta.get(
                                "unresolved_message_observations"
                            ) or []
                            if str(item.get("message_id") or "") == message.id
                        ),
                        {
                            "message_id": message.id,
                            "category": "missing_v6_observation",
                        },
                    )
            items.append(PipelineItemV6(
                message=message,
                prefilter=prefilter,
                route=route,
                observation=observation,
                meta=meta,
            ))
        return PipelineBatchV6(
            items=items,
            shared_meta=shared_meta,
            provider_called=bool(provider_indexes),
        )


def _deterministic_observation(
    message: ChatMessage,
    deterministic_act: Any,
    deterministic_reply: str | None,
) -> UnifiedMessageObservationV6:
    if not deterministic_reply:
        raise ValueError("deterministic route requires a complete local reply")
    return UnifiedMessageObservationV6(
        message_id=message.id,
        message_acts=[deepcopy(deterministic_act)] if deterministic_act else [],
        task_deltas=[],
        context_links=[],
        proposals=ActionProposalSet(
            interaction=InteractionProposal(
                action="direct_answer",
                target_scope="group",
                source_delta_indexes=(),
                evidence_message_ids=(message.id,),
                reason_code="exact_deterministic_query",
                message_draft=deterministic_reply,
                confidence=1.0,
            ),
        ),
    )


def _context_diagnostics(payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "work_refs": [
            f"{item.get('type')}:{item.get('id')}"
            for item in payload.get("work_items") or []
            if isinstance(item, dict) and item.get("id")
        ],
        "recent_message_ids": [
            str(item.get("id") or "")
            for item in payload.get("recent_messages") or []
            if isinstance(item, dict)
        ],
        "formation_message_ids": [
            str(item.get("id") or "")
            for item in payload.get("formation_history") or []
            if isinstance(item, dict)
        ],
        "group_directory_ids": [
            str(item.get("id") or "")
            for item in payload.get("group_directory") or []
            if isinstance(item, dict)
        ],
    }


__all__ = [
    "IntentProposalPipelineV6",
    "PipelineBatchV6",
    "PipelineItemV6",
]
