from __future__ import annotations

from datetime import datetime
from typing import Any


def with_formation_timings(receipt: dict[str, Any]) -> dict[str, Any]:
    """Derive server timings without equating an outbox commit with IM delivery."""
    result = receipt.get("result") or {}
    if result.get("scenarioType") != "collaboration.group_formation":
        return receipt
    attempts = int(receipt.get("attempts") or 0)
    timings = {
        "queueMs": _elapsed(receipt.get("acceptedAt"), receipt.get("startedAt"))
        if attempts == 1 else None,
        "latestAttemptMs": _elapsed(receipt.get("startedAt"), receipt.get("completedAt")),
        "serverTotalMs": _elapsed(receipt.get("acceptedAt"), receipt.get("completedAt")),
        "processingAttempts": attempts,
        "cardDeliveryMs": None,
    }
    analysis = result.get("analysis") or {}
    dialogue = analysis.get("groupFormationDialogue") or {}
    brief = (analysis.get("groupFormation") or {}).get("brief") or {}
    trace = dialogue.get("interpretationTrace") or brief.get("interpretationTrace") or {}
    if trace:
        timings["interpretation"] = trace
    return {**receipt, "formationTimings": timings}


def with_formation_outbox_timings(item: dict[str, Any]) -> dict[str, Any]:
    """An adapter ACK is observable; a client rendering the card is not."""
    payload = item.get("payload") or {}
    if not isinstance(payload, dict):
        return item
    scenario = payload.get("specialScenario") or {}
    if not isinstance(scenario, dict):
        scenario = {}
    if not (
        payload.get("groupFormationSession")
        or payload.get("groupProvisioningPlan")
        or scenario.get("scenarioType") == "collaboration.group_formation"
    ):
        return item
    return {
        **item,
        "formationTimings": {
            "outboxDeliveryMs": _elapsed(item.get("createdAt"), item.get("deliveredAt"))
            if item.get("status") == "delivered" else None,
            "cardDeliveryMs": None,
        },
    }


def _elapsed(start: Any, end: Any) -> int | None:
    if not start or not end:
        return None
    try:
        delta = datetime.fromisoformat(str(end).replace("Z", "+00:00")) - datetime.fromisoformat(
            str(start).replace("Z", "+00:00")
        )
    except (TypeError, ValueError):
        return None
    return max(0, round(delta.total_seconds() * 1000))
