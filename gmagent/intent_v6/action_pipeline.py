from __future__ import annotations

"""Application-level orchestration for V6 action decision and validation."""

from dataclasses import dataclass
from typing import Any

from ..action_protocol import ActionPlan, ValidationContext, compile_action_plan
from .action_deliberation import deliberate_actions
from .action_revision import (
    action_rejection_count,
    build_action_revision_payload,
    merge_revision_meta,
    needs_action_revision,
    revise_action_proposals,
)
from .contracts import UnifiedMessageObservationV6
from .action_context import trusted_action_facts
from .deferred_effects import deferred_effect_actions


@dataclass(frozen=True)
class ActionPhaseResult:
    observation: UnifiedMessageObservationV6
    plan: ActionPlan
    decision_count: int = 0
    participation_review_count: int = 0
    revision_count: int = 0
    revision_applied: bool = False
    revision_mode: str = "none"
    deferred_actions: tuple[str, ...] = ()


async def resolve_action_phase(
    *,
    message: Any,
    observation: UnifiedMessageObservationV6,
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
) -> ActionPhaseResult:
    runtime_facts = trusted_action_facts(context)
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
    )
    current = deliberation.observation

    plan = compile_action_plan(current, context)
    deferred_actions = deferred_effect_actions(plan, current)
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
            revision, revision_meta = await revise_action_proposals(
                build_action_revision_payload(
                    message,
                    current,
                    plan,
                    recent_messages,
                    group_members,
                    work_items,
                    formation_policy,
                    runtime_facts,
                    recent_interventions,
                ),
                current,
                model=model,
                force_mock=used_mock,
            )
            revision_count = 1
            revision_mode = "bounded_protocol_revision"
            revised = current.model_copy(update={
                "participation": revision.participation,
                "proposals": revision.proposals,
            })
            revised_plan = compile_action_plan(revised, context)
            if action_rejection_count(revised_plan) < action_rejection_count(plan):
                current = revised
                plan = revised_plan
                revision_applied = True
            merge_revision_meta(call_meta, revision_meta)
        except Exception as exc:
            call_meta["action_revision_error"] = f"{type(exc).__name__}: {exc}"

    return ActionPhaseResult(
        observation=current,
        plan=plan,
        decision_count=deliberation.decision_count,
        participation_review_count=deliberation.participation_review_count,
        revision_count=revision_count,
        revision_applied=revision_applied,
        revision_mode=revision_mode,
        deferred_actions=deferred_actions,
    )


__all__ = ["ActionPhaseResult", "resolve_action_phase"]
