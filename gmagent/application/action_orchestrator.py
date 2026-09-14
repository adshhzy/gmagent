from __future__ import annotations

"""Apply one typed V6 observation through policy and runtime effects."""

import copy
from collections.abc import Callable
from typing import Any

from ..action_protocol import ValidationContext
from ..action_protocol.reply_eligibility import derive_reply_eligibility_facts
from ..group_member_policy import explicitly_addressed_agents
from ..intent_v65.action_pipeline import resolve_action_phase
from ..intent_v65.capability_action import deterministic_capability_decision
from ..intent_v65.participation_lifecycle import apply_participation_lifecycle
from ..intent_v65.pipeline import PipelineItemV65
from ..runtime.effect_executor import execute_action_plan
from ..runtime.state_store import RuntimeStateStore
from ..schema import ChatMessage
from .execution_state import (
    active_execution_work_refs, refreshable_execution_work_refs,
)
from .execution_envelope import execution_envelopes


class ActionOrchestrator:
    """Bridge typed observations to immutable plans and mechanical effects."""

    def __init__(
        self,
        *,
        store: RuntimeStateStore,
        snapshot: Callable[[], dict[str, Any]],
    ) -> None:
        self.store = store
        self.snapshot = snapshot

    async def apply(
        self,
        item: PipelineItemV65,
        *,
        batch_work_refs: dict[str, str],
        group_members: list[dict[str, Any]],
        formation_policy: str,
        model: str,
    ) -> dict[str, Any]:
        if getattr(item, "oneshot_request", None) is not None:
            from ..oneshot_entry.entrypoint import apply_entry
            return apply_entry(self, item, batch_work_refs=batch_work_refs,
                               group_members=group_members, formation_policy=formation_policy)
        if item.observation is None:
            return self._apply_without_observation(item)

        observation = item.observation
        work_items = build_work_items(self.store)
        context = build_validation_context(
            store=self.store,
            message=item.message,
            batch_work_refs=batch_work_refs,
            group_members=group_members,
            formation_policy=formation_policy,
            work_items=work_items,
        )
        action_phase = await resolve_action_phase(
            message=item.message,
            observation=observation,
            context=context,
            provider_required=item.route.needs_provider,
            call_meta=item.meta,
            recent_messages=self.store.get_recent_messages(6),
            # The payload projector keeps only the last consequential actions.
            # Passing only the last eight raw decisions used to evict an early
            # dispatch after eight silent updates and allowed duplicate Agent
            # tasks for the same stable work lineage.
            recent_interventions=copy.deepcopy(self.store.decisions),
            group_members=group_members,
            work_items=work_items,
            open_obligations=copy.deepcopy(
                self.store.intervention_obligations
            ),
            formation_policy=formation_policy,
            model=model,
            precomputed_decision=(
                deterministic_capability_decision(
                    item.message,
                    str(item.meta.get("deterministic_reply") or ""),
                )
                if item.route.mode == "deterministic"
                else None
            ),
        )
        observation = action_phase.observation
        decision = action_phase.decision
        item.observation = observation
        plan = action_phase.plan
        compatibility = observation.to_compatibility_intent_result()
        item.meta.update({
            "semantic_contract_version": "6.5",
            "action_contract_version": "6.5",
            "pipeline": "semantic_observation_plus_action_decision_v65",
            "action_plan_validation": plan.model_dump(mode="json"),
            "action_decision_count": action_phase.decision_count,
            "action_arbiter_count": action_phase.decision_count,
            "action_replan_count": action_phase.revision_count,
            "action_replan_applied": action_phase.revision_applied,
            "action_replan_policy": "single_action_arbiter_v65_plus_protocol_revision",
            "action_review_mode": action_phase.revision_mode,
            "legacy_postprocessors_executed": 0,
            "state_merger_executed": False,
            "goal_action_planner_executed": False,
        })
        merge_result = execute_action_plan(
            self.store,
            item.message,
            observation,
            compatibility,
            plan,
            item.meta,
            decision=decision,
        )
        lifecycle = apply_participation_lifecycle(
            self.store,
            item.message,
            observation,
            plan,
            merge_result.get("merge_actions") or [],
            unmet_actions=action_phase.deferred_actions,
            decision=decision,
        )
        merge_result["participationLifecycle"] = lifecycle
        merge_result["participation_lifecycle"] = lifecycle
        llm_proposal = decision.proposals.model_dump(mode="json")
        validated_plan = plan.model_dump(mode="json")
        effective_outcome = merge_result.get("effective_outcome") or {}
        return {
            "message": item.message.model_dump(by_alias=True),
            "prefilter": item.prefilter.to_dict(),
            "routing": item.route.to_dict(),
            "routing_context": item.meta.get("context_view") or {},
            "analyzed": True,
            "model": item.meta,
            "skill_result": compatibility.model_dump(),
            "v6_observation": observation.model_dump(mode="json"),
            "semantic_observation": observation.model_dump(mode="json"),
            "action_decision": decision.model_dump(mode="json"),
            "llm_proposal": llm_proposal,
            "validated_plan": validated_plan,
            "effective_outcome": effective_outcome,
            "action_plan": validated_plan,
            "merge_result": merge_result,
            "snapshot": self.snapshot(),
        }

    def _apply_without_observation(self, item: PipelineItemV65) -> dict[str, Any]:
        if item.route.mode == "drop":
            decision = self.store.record_skipped(item.message, item.prefilter)
            return {
                "message": item.message.model_dump(by_alias=True),
                "prefilter": item.prefilter.to_dict(),
                "routing": item.route.to_dict(),
                "routing_context": item.meta.get("context_view") or {},
                "analyzed": False,
                "decision": decision,
                "snapshot": self.snapshot(),
            }
        failure = {
            **item.meta,
            "failure_category": "unresolved_v65_observation",
            "error": str(item.meta.get("unresolved_observation") or ""),
        }
        self.store.record_failed_llm_call(item.message, failure)
        decision = self.store.record_skipped(item.message, item.prefilter)
        decision["reason"] = "V6.5 observation unresolved; no effects applied."
        return {
            "message": item.message.model_dump(by_alias=True),
            "prefilter": item.prefilter.to_dict(),
            "routing": item.route.to_dict(),
            "routing_context": item.meta.get("context_view") or {},
            "analyzed": True,
            "decision": decision,
            "model": failure,
            "snapshot": self.snapshot(),
        }


def build_validation_context(
    *,
    store: RuntimeStateStore,
    message: ChatMessage,
    batch_work_refs: dict[str, str],
    group_members: list[dict[str, Any]],
    formation_policy: str,
    work_items: list[dict[str, Any]],
) -> ValidationContext:
    metadata = message.metadata or {}
    return ValidationContext(
        message_id=message.id,
        group_id=message.group_id,
        author=message.author,
        author_type=message.author_type,
        message_revision=int(
            metadata.get("messageVersion")
            or metadata.get("message_version")
            or 1
        ),
        group_sequence=(
            int(metadata["sequence"])
            if metadata.get("sequence") is not None
            else None
        ),
        message_active=str(
            metadata.get("lifecycleStatus")
            or metadata.get("lifecycle_status")
            or "active"
        ) == "active",
        formation_policy=formation_policy,
        group_members=tuple(copy.deepcopy(group_members)),
        explicit_agent_refs=explicitly_addressed_agents(
            group_members,
            message.text,
            message.mentions,
        ),
        reply_eligibility=derive_reply_eligibility_facts(
            message,
            group_members,
            store.messages,
        ),
        work_items=tuple(work_items),
        batch_work_refs=copy.deepcopy(batch_work_refs),
        active_execution_work_refs=active_execution_work_refs(store),
        refreshable_execution_work_refs=refreshable_execution_work_refs(store),
        execution_envelopes=execution_envelopes(store),
    )


def build_work_items(store: RuntimeStateStore) -> list[dict[str, Any]]:
    return [
        *[
            {"type": "task", **copy.deepcopy(item)}
            for item in store.tasks.values()
        ],
        *[
            {"type": "candidate", **copy.deepcopy(item)}
            for item in store.candidates
        ],
        *[
            {"type": "goal", **copy.deepcopy(item)}
            for item in store.goal_tracks
        ],
    ]


__all__ = ["ActionOrchestrator", "build_validation_context", "build_work_items"]
