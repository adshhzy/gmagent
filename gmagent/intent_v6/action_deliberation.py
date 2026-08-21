from __future__ import annotations

"""Orchestrate bounded LLM deliberation before protocol compilation."""

from dataclasses import dataclass
from typing import Any

from .action_decision import (
    build_action_decision_payload,
    decide_actions,
    needs_action_decision,
)
from .call_meta import merge_revision_meta
from .contracts import UnifiedMessageObservationV6
from .intervention_critic import critique_intervention
from .participation_review import review_participation
from .review_gate import (
    intervention_review_reasons,
    participation_review_reasons,
)


@dataclass(frozen=True)
class DeliberationResult:
    observation: UnifiedMessageObservationV6
    decision_count: int = 0
    participation_review_count: int = 0


async def deliberate_actions(
    *,
    message: Any,
    observation: UnifiedMessageObservationV6,
    provider_required: bool,
    call_meta: dict[str, Any],
    recent_messages: list[dict[str, Any]],
    recent_interventions: list[dict[str, Any]],
    group_members: list[dict[str, Any]],
    work_items: list[dict[str, Any]],
    open_obligations: list[dict[str, Any]],
    formation_policy: str,
    runtime_facts: dict[str, Any],
    model: str,
) -> DeliberationResult:
    current = observation
    decision_count = 0
    decision_failed = False
    review_count = 0
    used_mock = bool(call_meta.get("used_mock") or call_meta.get("usedMock"))

    def payload_for(value: UnifiedMessageObservationV6) -> dict[str, Any]:
        return build_action_decision_payload(
            message, value, recent_messages, group_members, work_items,
            formation_policy, runtime_facts, recent_interventions,
            open_obligations,
        )

    if (
        provider_required and not used_mock
        and needs_action_decision(current, open_obligations)
    ):
        try:
            decision, meta = await decide_actions(
                payload_for(current), current, model=model, force_mock=False,
            )
            current = _apply(current, decision)
            decision_count = 1
            merge_revision_meta(call_meta, meta, phase="action_decision")
        except Exception as exc:
            decision_failed = True
            call_meta["action_decision_error"] = _error(exc)

    if provider_required and not used_mock:
        review_payload = payload_for(current)
        intervention_reasons = (
            intervention_review_reasons(current, runtime_facts)
            if decision_count else ()
        )
        omission_reasons = participation_review_reasons(
            current, review_payload, open_obligations,
            decision_failed=decision_failed,
        ) if (decision_failed or decision_count) else ()
        review_reasons = intervention_reasons or omission_reasons
        review_kind = (
            "intervention_critique"
            if intervention_reasons else "omission_review"
        )
        call_meta["participation_review_gate"] = {
            "eligible": bool(review_reasons),
            "reasons": list(review_reasons),
            "kind": review_kind if review_reasons else "none",
        }
        if review_reasons:
            try:
                payload = review_payload
                payload["review_context"] = {
                    "primary_decision": (
                        "invalid" if decision_failed else "completed"
                    ),
                    "scope": "high_consequence_participation_recheck",
                    "gate_reasons": list(review_reasons),
                    "primary_participation": (
                        current.participation.model_dump(mode="json")
                    ),
                    "primary_proposals": current.proposals.model_dump(
                        mode="json"
                    ),
                }
                if intervention_reasons:
                    review, meta = await critique_intervention(
                        payload, current, model=model,
                    )
                else:
                    review, meta = await review_participation(
                        payload, current, model=model, force_mock=False,
                    )
                current = _apply(current, review)
                review_count = 1
                merge_revision_meta(call_meta, meta, phase=review_kind)
                # A veto gets one omission review; omission results are final.
                followup_payload = payload_for(current)
                followup_reasons = (
                    participation_review_reasons(
                        current, followup_payload, open_obligations,
                    )
                    if intervention_reasons
                    and current.proposals.interaction is None
                    and not current.proposals.execution
                    else ()
                )
                if followup_reasons:
                    followup_payload["review_context"] = {
                        "primary_decision": "intervention_withdrawn",
                        "scope": "post_critique_omission_review",
                        "gate_reasons": list(followup_reasons),
                        "primary_participation": current.participation.model_dump(
                            mode="json"
                        ),
                        "primary_proposals": current.proposals.model_dump(
                            mode="json"
                        ),
                    }
                    reviewed, followup_meta = await review_participation(
                        followup_payload, current, model=model,
                        force_mock=False,
                    )
                    current = _apply(current, reviewed)
                    review_count = 2
                    merge_revision_meta(
                        call_meta, followup_meta,
                        phase="post_critique_omission_review",
                    )
            except Exception as exc:
                call_meta["participation_review_error"] = _error(exc)

    call_meta["participation_review_count"] = review_count
    return DeliberationResult(
        observation=current,
        decision_count=decision_count,
        participation_review_count=review_count,
    )


def _apply(observation, decision) -> UnifiedMessageObservationV6:
    return observation.model_copy(update={
        "participation": decision.participation,
        "proposals": decision.proposals,
    })


def _error(exc: Exception) -> str:
    return f"{type(exc).__name__}: {exc}"


__all__ = ["DeliberationResult", "deliberate_actions"]
