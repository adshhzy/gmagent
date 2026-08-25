from __future__ import annotations

"""Application-level orchestration for V6 action decision and validation."""

from dataclasses import dataclass
from typing import Any

from ..action_protocol import ActionPlan, ValidationContext, compile_action_plan
from .action_deliberation import deliberate_actions
from .action_revision_v65 import (
    action_rejection_count,
    build_revision_payload,
    needs_action_revision,
    revise_action_decision,
)
from .action_arbiter import build_action_arbiter_payload
from .action_envelope import ActionDecisionEnvelope
from .call_meta import merge_revision_meta
from .contracts import SemanticObservation
from .action_context import trusted_action_facts
from .deferred_effects import deferred_effect_actions


@dataclass(frozen=True)
class ActionPhaseResult:
    observation: SemanticObservation
    decision: ActionDecisionEnvelope
    plan: ActionPlan
    decision_count: int = 0
    revision_count: int = 0
    revision_applied: bool = False
    revision_mode: str = "none"
    deferred_actions: tuple[str, ...] = ()


async def resolve_action_phase(
    *,
    message: Any,
    observation: SemanticObservation,
    context: ValidationContext,
    provider_required: bool,
    call_meta: dict[str, Any],
    recent_messages: list[dict[str, Any]],
    recent_interventions: list[dict[str, Any]],
    group_members: list[dict[str, Any]],
    work_items: list[dict[str, Any]],
    open_obligations: list[dict[str, Any]],
    formation_policy: str,
    model: str,
    precomputed_decision: ActionDecisionEnvelope | None = None,
) -> ActionPhaseResult:
    runtime_facts = trusted_action_facts(context)
    # Keep the finite execution-lineage input observable.  This is trusted
    # runtime state (opaque work identifiers only), not model reasoning, and
    # makes it possible to distinguish a stale state projection from an
    # Action Arbiter decision failure without logging the full prompt.
    call_meta["active_execution_work_refs"] = list(
        runtime_facts.get("active_execution_work_refs") or []
    )
    used_mock = bool(call_meta.get("used_mock") or call_meta.get("usedMock"))
    deliberation = await deliberate_actions(
        message=message,
        observation=observation,
        provider_required=provider_required,
        call_meta=call_meta,
        recent_messages=recent_messages,
        recent_interventions=recent_interventions,
        group_members=group_members,
        work_items=work_items,
        open_obligations=open_obligations,
        formation_policy=formation_policy,
        runtime_facts=runtime_facts,
        model=model,
        precomputed_decision=precomputed_decision,
    )
    current = deliberation.decision

    plan = compile_action_plan(observation, context, decision=current)
    deferred_actions = deferred_effect_actions(plan, observation, current)
    revision_count = 0
    revision_applied = False
    revision_mode = "none"
    revision_needed = needs_action_revision(plan)
    call_meta["initial_action_rejection_count"] = action_rejection_count(plan)
    call_meta["action_revision_eligible"] = bool(
        provider_required and revision_needed
    )
    if provider_required and revision_needed:
        call_meta["initial_action_plan_validation"] = plan.model_dump(
            mode="json"
        )
        try:
            base_payload = build_action_arbiter_payload(
                message,
                observation,
                recent_messages,
                group_members,
                work_items,
                formation_policy,
                runtime_facts,
                recent_interventions,
                open_obligations,
            )
            revision, revision_meta = await revise_action_decision(
                build_revision_payload(base_payload, current, plan),
                observation,
                model=model,
                force_mock=used_mock,
            )
            revision_count = 1
            revision_mode = "bounded_protocol_revision"
            revised_plan = compile_action_plan(
                observation, context, decision=revision,
            )
            if action_rejection_count(revised_plan) < action_rejection_count(plan):
                current = revision
                plan = revised_plan
                deferred_actions = deferred_effect_actions(
                    plan, observation, current,
                )
                revision_applied = True
            merge_revision_meta(call_meta, revision_meta)
        except Exception as exc:
            call_meta["action_revision_error"] = f"{type(exc).__name__}: {exc}"

    return ActionPhaseResult(
        observation=observation,
        decision=current,
        plan=plan,
        decision_count=deliberation.decision_count,
        revision_count=revision_count,
        revision_applied=revision_applied,
        revision_mode=revision_mode,
        deferred_actions=deferred_actions,
    )


__all__ = ["ActionPhaseResult", "resolve_action_phase"]
