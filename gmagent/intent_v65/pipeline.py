from __future__ import annotations

"""Thin V6.5 fact-only semantic observation pipeline."""

import json
from copy import deepcopy
from dataclasses import dataclass
from typing import Any

from ..intent_shared.context import ContextBudget, build_semantic_payload
from ..intent_shared.cost_router import CostRoute, decide_cost_route
from ..intent_shared.prefilter import PrefilterResult, prefilter_message
from ..schema import ChatMessage
from .contracts import (
    SemanticObservation,
)
from .recovery import run_v65_intent_planner
from .prompt import semantic_instructions


@dataclass(slots=True)
class PipelineItemV65:
    message: ChatMessage
    prefilter: PrefilterResult
    route: CostRoute
    observation: SemanticObservation | None
    meta: dict[str, Any]
    oneshot_request: dict[str, Any] | None = None


@dataclass(slots=True)
class PipelineBatchV65:
    items: list[PipelineItemV65]
    shared_meta: dict[str, Any]
    provider_called: bool


class SemanticObservationPipelineV65:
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
        agent_tasks: list[dict[str, Any]] | None = None,
        external_context: dict[str, Any] | None = None,
    ) -> PipelineBatchV65:
        from ..independent_entry import selected_version
        independent_version = selected_version()
        prefilters = [prefilter_message(message) for message in messages]
        routes = [
            decide_cost_route(
                message,
                prefilter,
                contract_version="6.5",
            )
            for message, prefilter in zip(messages, prefilters, strict=True)
        ]
        provider_indexes = [
            index for index, route in enumerate(routes) if route.needs_provider
        ]
        observations: dict[str, SemanticObservation] = {}
        oneshot_requests: dict[str, dict[str, Any]] = {}
        payload: dict[str, Any] | None = None
        shared_meta: dict[str, Any] = {
            "semantic_contract_version": "6.5",
            "pipeline": "semantic_observation_v65",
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
                agent_tasks=agent_tasks,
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
                skill="gm_agent_semantic_observation_v65",
                contract_version="6.5",
            )
            payload["policy_context"] = {
                "formation_policy": formation_policy,
            }
            planner = run_v65_intent_planner
            from ..oneshot_entry import enabled
            if enabled():
                from ..oneshot_entry.provider import run_entry_planner
                planner = run_entry_planner
            elif independent_version != "off":
                from ..independent_entry.planner import run_independent_planner
                planner = run_independent_planner
                if independent_version == "i11":
                    from functools import partial
                    planner = partial(run_independent_planner, group_members=group_members)
            extracted, provider_meta = await planner(
                payload,
                force_mock=force_mock,
                model=model,
            )
            if enabled() or independent_version != "off":
                oneshot_requests = provider_meta.pop("oneshot_requests", {})
            observations = {
                item.message_id: item for item in extracted.message_results
            }
            active_instructions = semantic_instructions(
                str(provider_meta.get("semantic_wire_version") or "6.5"),
                payload,
            )
            shared_meta = {
                **provider_meta,
                "context_view": _context_diagnostics(payload),
                "prompt_budget": {
                    "static_instruction_chars": provider_meta.get("entry_instruction_chars", len(active_instructions)),
                    "dynamic_payload_chars": int(
                        provider_meta.get("provider_payload_chars")
                        or len(json.dumps(
                            payload,
                            ensure_ascii=False,
                            separators=(",", ":"),
                        ))
                    ),
                    "internal_payload_chars": len(json.dumps(
                        payload, ensure_ascii=False, separators=(",", ":"),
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
                    "output_token_budget": provider_meta.get(
                        "output_token_budget"
                    ),
                    **({"independent_entry": provider_meta["independent_entry_prompt_budget"]}
                       if "independent_entry_prompt_budget" in provider_meta else {}),
                },
            }

        items: list[PipelineItemV65] = []
        usage_owner = provider_indexes[0] if provider_indexes else -1
        for index, (message, prefilter, route) in enumerate(
            zip(messages, prefilters, routes, strict=True)
        ):
            meta = deepcopy(shared_meta)
            meta.update({
                "routing": route.to_dict(),
                "analysis_mode": (
                    "micro_batch_v65" if len(messages) > 1 else "single_v65"
                ),
                "action_authority": "validated_action_plan",
                "proposal_authority": "llm",
                "effect_authority": "v65_effect_executor",
            })
            if index != usage_owner and provider_indexes:
                meta["usage"] = {}
                meta["usage_shared_by_batch"] = True
                meta["provider_call_count"] = 0
                if "independent_entry_call_count" in meta:
                    meta["independent_entry_call_count"] = 0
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
            if route.mode == "drop":
                observation = None
            elif route.mode == "deterministic":
                observation = _deterministic_observation(
                    message,
                    route.deterministic_act,
                    route.deterministic_reply,
                )
                meta["semantic_contract_version"] = "6.5-deterministic"
                meta["proposal_authority"] = "deterministic_capability"
                meta["deterministic_reply"] = route.deterministic_reply
            else:
                observation = observations.get(message.id)
                if observation is None and message.id not in oneshot_requests:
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
                            "category": "missing_v65_observation",
                        },
                    )
            items.append(PipelineItemV65(
                message=message,
                prefilter=prefilter,
                route=route,
                observation=observation,
                meta=meta,
                oneshot_request=deepcopy(oneshot_requests.get(message.id)),
            ))
        return PipelineBatchV65(
            items=items,
            shared_meta=shared_meta,
            provider_called=bool(provider_indexes),
        )


def _deterministic_observation(
    message: ChatMessage,
    deterministic_act: Any,
    deterministic_reply: str | None,
) -> SemanticObservation:
    if not deterministic_reply:
        raise ValueError("deterministic route requires a complete local reply")
    return SemanticObservation(
        message_id=message.id,
        message_acts=(deepcopy(deterministic_act),) if deterministic_act else (),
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
    "SemanticObservationPipelineV65",
    "PipelineBatchV65",
    "PipelineItemV65",
]
