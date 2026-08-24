from __future__ import annotations

"""Lossless diagnostics for one bounded Action Arbiter retry."""

from typing import Any


def build_action_recovery_context(plan: Any) -> dict[str, Any]:
    rejected: list[dict[str, Any]] = []
    for verdict in plan.verdicts:
        if (
            verdict.proposal_kind not in {"interaction", "execution"}
            or verdict.verdict == "ACCEPT"
        ):
            continue
        rejected.append({
            "proposal_id": verdict.proposal_id,
            "proposal_kind": verdict.proposal_kind,
            "rejected_action": verdict.action,
            "verdict": verdict.verdict,
            "violations": [
                item.model_dump(mode="json") for item in verdict.violations
            ],
        })
    return {
        "rejected_proposals": rejected,
        "instruction": (
            "Reconsider the complete decision from immutable facts. The "
            "protocol reports constraints; it does not prescribe semantics."
        ),
    }


__all__ = ["build_action_recovery_context"]
