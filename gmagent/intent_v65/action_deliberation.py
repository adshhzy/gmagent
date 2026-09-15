from __future__ import annotations

"""Invoke the single V6.5 Action Arbiter when semantic facts require it."""

from dataclasses import dataclass
from typing import Any

from .action_arbiter import (
    arbitrate_action,
    build_action_arbiter_payload,
)
from .action_arbitration_gate import (
    action_arbitration_reason, action_arbitration_skip_reason,
)
from .action_envelope import ActionDecisionEnvelope
from .call_meta import merge_revision_meta
from .contracts import ActionProposalSet, ParticipationAssessment, SemanticObservation


@dataclass(frozen=True)
class DeliberationResult:
    decision: ActionDecisionEnvelope
    decision_count: int = 0


async def deliberate_actions(
    *,
    message: Any,
    observation: SemanticObservation,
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
    precomputed_decision: ActionDecisionEnvelope | None = None,
) -> DeliberationResult:
    current = precomputed_decision or ActionDecisionEnvelope(
        message_id=observation.message_id,
        participation=ParticipationAssessment(),
        work_readiness=(),
        proposals=ActionProposalSet(),
    )
    decision_count = 0
    used_mock = bool(call_meta.get("used_mock") or call_meta.get("usedMock"))

    def payload_for() -> dict[str, Any]:
        return build_action_arbiter_payload(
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

    action_payload = payload_for()
    arbitration_reason = action_arbitration_reason(
        observation, open_obligations, action_payload,
    )
    call_meta["action_arbitration_reason"] = arbitration_reason
    if (
        precomputed_decision is None
        and provider_required
        and not used_mock
        and arbitration_reason is not None
    ):
        try:
            decision, meta = await arbitrate_action(
                action_payload, observation, model=model, force_mock=False,
            )
            current = decision
            decision_count = 1
            merge_revision_meta(call_meta, meta, phase="action_arbiter")
            # Compatibility field for dashboards created before V6.2.
            call_meta["action_decision_meta"] = call_meta.get(
                "action_arbiter_meta"
            )
        except Exception as exc:
            failure_meta = getattr(exc, "planner_meta", None)
            if isinstance(failure_meta, dict):
                merge_revision_meta(call_meta, failure_meta, phase="action_arbiter")
            call_meta["action_call_failure"] = {
                "phase": "action_arbiter", "type": type(exc).__name__,
                "category": getattr(exc, "category", type(exc).__name__),
                "usage_complete": bool(failure_meta.get("usage_complete",
                    failure_meta.get("usage_available", False)))
                    if isinstance(failure_meta, dict) else False,
                "diagnostics": failure_meta if isinstance(failure_meta, dict) else None,
            }
            call_meta["action_arbiter_error"] = _error(exc)
            call_meta["action_decision_error"] = _error(exc)
    elif precomputed_decision is None and provider_required and not used_mock:
        call_meta["action_arbiter_skip_reason"] = action_arbitration_skip_reason(
            observation, action_payload,
        )

    call_meta["action_arbiter_count"] = decision_count
    return DeliberationResult(
        decision=current,
        decision_count=decision_count,
    )


def _error(exc: Exception) -> str:
    return f"{type(exc).__name__}: {exc}"


__all__ = ["DeliberationResult", "deliberate_actions"]
