from __future__ import annotations

"""Finite action affordance for a newly reported unresolved blocker."""

from copy import deepcopy
from typing import Any

from .action_intervention_history import already_intervened_on_current_work


def constrain_uncovered_blocker(
    schema: dict[str, Any], payload: dict[str, Any],
) -> None:
    coverage = (
        (payload.get("collaboration_context") or {}).get("coverage_facts") or {}
    )
    if not (
        coverage.get("current_message_only_reports_uncovered_block")
        and not coverage.get("current_block_has_committed_resolver")
        and not already_intervened_on_current_work(payload)
    ):
        return
    interaction = deepcopy(schema["properties"]["interaction"]["anyOf"][0])
    interaction["properties"]["action"]["enum"] = [
        "notify_coordination", "risk_reminder",
    ]
    interaction["properties"]["timing_basis"]["enum"] = ["urgent_risk"]
    interaction["properties"]["source_delta_indexes"]["minItems"] = 1
    interaction["properties"]["target_agent_refs"]["maxItems"] = 0
    interaction["properties"]["message_draft"] = {
        "type": "string", "minLength": 1,
    }
    schema["properties"]["interaction"] = {"anyOf": [interaction]}
    schema["properties"]["execution"]["maxItems"] = 0
    participation = schema["properties"]["participation"]["properties"]
    participation["disposition"]["enum"] = ["act_now"]
    participation["basis"]["enum"] = ["cross_role_blocker"]
    participation["human_coverage"]["enum"] = ["none"]

__all__ = ["constrain_uncovered_blocker"]
