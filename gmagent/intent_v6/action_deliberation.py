from __future__ import annotations

"""Orchestrate one Action Arbiter call plus a rare veto-only review."""

from dataclasses import dataclass
from typing import Any

from .action_arbiter import (
    arbitrate_action,
    build_action_arbiter_payload,
    needs_action_arbitration,
)
from .action_arbiter_review import review_uncertain_action
from .action_arbiter_review_gate import action_arbiter_review_reasons
from .call_meta import merge_revision_meta
from .contracts import UnifiedMessageObservationV6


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
    review_count = 0
    used_mock = bool(call_meta.get("used_mock") or call_meta.get("usedMock"))

    def payload_for(value: UnifiedMessageObservationV6) -> dict[str, Any]:
        return build_action_arbiter_payload(
            message,
            value,
            recent_messages,
            group_members,
            work_items,
            formation_policy,
            runtime_facts,
            recent_interventions,
            open_obligations,
        )

    if (
        provider_required
        and not used_mock
        and needs_action_arbitration(current, open_obligations)
    ):
        try:
            decision, meta = await arbitrate_action(
                payload_for(current), current, model=model, force_mock=False,
            )
            current = _apply(current, decision)
            decision_count = 1
            merge_revision_meta(call_meta, meta, phase="action_arbiter")
            # Compatibility field for dashboards created before V6.2.
            call_meta["action_decision_meta"] = call_meta.get(
                "action_arbiter_meta"
            )
        except Exception as exc:
            call_meta["action_arbiter_error"] = _error(exc)
            call_meta["action_decision_error"] = _error(exc)

    review_reasons = (
        action_arbiter_review_reasons(current)
        if decision_count and provider_required and not used_mock
        else ()
    )
    call_meta["action_arbiter_review_gate"] = {
        "eligible": bool(review_reasons),
        "reasons": list(review_reasons),
    }
    # Compatibility field; there is no omission review in V6.2.
    call_meta["participation_review_gate"] = {
        "eligible": bool(review_reasons),
        "reasons": list(review_reasons),
        "kind": "action_arbiter_veto" if review_reasons else "none",
    }
    if review_reasons:
        try:
            payload = payload_for(current)
            payload["review_context"] = {
                "scope": "uncertain_consequential_action_veto",
                "gate_reasons": list(review_reasons),
                "arbiter_participation": current.participation.model_dump(
                    mode="json"
                ),
                "arbiter_proposals": current.proposals.model_dump(mode="json"),
            }
            reviewed, meta = await review_uncertain_action(
                payload, current, model=model,
            )
            current = _apply(current, reviewed)
            review_count = 1
            merge_revision_meta(call_meta, meta, phase="action_arbiter_review")
        except Exception as exc:
            call_meta["action_arbiter_review_error"] = _error(exc)

    call_meta["action_arbiter_count"] = decision_count
    call_meta["action_arbiter_review_count"] = review_count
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
