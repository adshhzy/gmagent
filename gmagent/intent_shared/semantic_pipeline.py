from __future__ import annotations

"""Shared orchestration shell for versioned semantic observers.

The shell owns routing, bounded context assembly and per-message metadata. A
versioned observer owns only its provider contract, prompt and state view.
"""

import json
from copy import deepcopy
from typing import Any

from ..domain_contracts import SemanticObservation
from ..schema import ChatMessage
from .context import ContextBudget, build_semantic_payload
from .cost_router import decide_cost_route
from .pipeline_contracts import SemanticPipelineBatch, SemanticPipelineItem
from .prefilter import prefilter_message


class SemanticObservationPipeline:
    contract_version = "unspecified"
    pipeline_name = "semantic_observation"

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
        native_states: dict[str, dict[str, Any]] | None = None,
        native_aliases: dict[str, str] | None = None,
    ) -> SemanticPipelineBatch:
        prefilters = [prefilter_message(message) for message in messages]
        routes = [
            decide_cost_route(
                message, prefilter, contract_version=self.contract_version,
            )
            for message, prefilter in zip(messages, prefilters, strict=True)
        ]
        provider_indexes = [
            index for index, route in enumerate(routes) if route.needs_provider
        ]
        observations: dict[str, SemanticObservation] = {}
        shared_meta: dict[str, Any] = {
            "semantic_contract_version": self.contract_version,
            "pipeline": self.pipeline_name,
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
                skill=self.pipeline_name,
                contract_version=self.contract_version,
            )
            payload["policy_context"] = {
                "formation_policy": formation_policy,
            }
            payload = self.prepare_provider_payload(
                payload,
                native_states=native_states or {},
                native_aliases=native_aliases or {},
            )
            extracted, provider_meta = await self.invoke_planner(
                payload, force_mock=force_mock, model=model,
            )
            observations = {
                item.message_id: item for item in extracted.message_results
            }
            instructions = self.provider_instructions(provider_meta, payload)
            shared_meta = {
                **provider_meta,
                "context_view": _context_diagnostics(payload),
                "prompt_budget": {
                    "static_instruction_chars": len(instructions),
                    "dynamic_payload_chars": int(
                        provider_meta.get("provider_payload_chars")
                        or len(json.dumps(
                            payload, ensure_ascii=False, separators=(",", ":"),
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
                    "native_contract_count": len(
                        payload.get("current_native_contracts") or []
                    ),
                    "output_token_budget": provider_meta.get(
                        "output_token_budget"
                    ),
                },
            }

        items: list[SemanticPipelineItem] = []
        usage_owner = provider_indexes[0] if provider_indexes else -1
        for index, (message, prefilter, route) in enumerate(
            zip(messages, prefilters, routes, strict=True)
        ):
            meta = deepcopy(shared_meta)
            meta.update({
                "routing": route.to_dict(),
                "analysis_mode": self.analysis_mode(len(messages)),
                "action_authority": "validated_action_plan",
                "proposal_authority": "llm",
                "effect_authority": "v65_effect_executor",
            })
            if index != usage_owner and provider_indexes:
                _clear_shared_call_meta(meta)
            if route.mode == "drop":
                observation = None
            elif route.mode == "deterministic":
                observation = _deterministic_observation(
                    message, route.deterministic_act, route.deterministic_reply,
                )
                meta["semantic_contract_version"] = (
                    f"{self.contract_version}-deterministic"
                )
                meta["proposal_authority"] = "deterministic_capability"
                meta["deterministic_reply"] = route.deterministic_reply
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
                            "category": "missing_semantic_observation",
                        },
                    )
            items.append(SemanticPipelineItem(
                message=message,
                prefilter=prefilter,
                route=route,
                observation=observation,
                meta=meta,
            ))
        return SemanticPipelineBatch(
            items=items,
            shared_meta=shared_meta,
            provider_called=bool(provider_indexes),
        )

    def prepare_provider_payload(
        self,
        payload: dict[str, Any],
        *,
        native_states: dict[str, dict[str, Any]],
        native_aliases: dict[str, str],
    ) -> dict[str, Any]:
        del native_states, native_aliases
        return payload

    async def invoke_planner(
        self, payload: dict[str, Any], *, force_mock: bool, model: str,
    ) -> tuple[Any, dict[str, Any]]:
        raise NotImplementedError

    def provider_instructions(
        self, provider_meta: dict[str, Any], payload: dict[str, Any],
    ) -> str:
        raise NotImplementedError

    def analysis_mode(self, count: int) -> str:
        suffix = "batch" if count > 1 else "single"
        return f"{suffix}_{self.contract_version}"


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


def _clear_shared_call_meta(meta: dict[str, Any]) -> None:
    meta.update({
        "usage": {}, "usage_shared_by_batch": True,
        "provider_call_count": 0, "semantic_invocation_count": 0,
        "serial_fallback_count": 0, "initial_valid_message_count": 0,
        "initial_invalid_message_count": 0,
        "initial_invalid_error_counts": {}, "recovered_message_count": 0,
        "unresolved_message_count": 0, "unresolved_error_counts": {},
        "latency_ms": None, "attempts": [], "attempt_count": 0,
        "retry_count": 0,
    })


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


__all__ = ["SemanticObservationPipeline"]
