from __future__ import annotations

"""Finite revision affordance for a directly requested unauthorized effect."""

from copy import deepcopy
from typing import Any


def requires_authorization_request(payload: dict[str, Any]) -> bool:
    facts = payload.get("trusted_action_facts") or {}
    semantic = payload.get("semantic_observation") or {}
    direct_handoff = any(
        delta.get("execution_commitment") == "agent_handoff"
        and "explicit_agent_handoff" in (delta.get("commitment_evidence") or [])
        for delta in semantic.get("task_deltas") or []
        if isinstance(delta, dict)
    )
    if not (
        facts.get("explicit_agent_refs")
        or facts.get("gm_explicitly_addressed")
        or direct_handoff
    ):
        return False
    return any(
        item.get("code") in {
            "AGENT_DISPATCH_REQUIRES_EXECUTION_AUTHORITY",
            "DECOMPOSITION_REQUIRES_EXECUTION_AUTHORITY",
        }
        for verdict in payload.get("rejected_verdicts") or []
        for item in verdict.get("violations") or []
        if isinstance(item, dict)
    )


def constrain_authorization_request(schema: dict[str, Any]) -> None:
    """Require an explanation, while leaving its natural language to the LLM."""

    interaction = deepcopy(schema["properties"]["interaction"]["anyOf"][0])
    interaction["properties"]["action"]["enum"] = ["request_authorization"]
    interaction["properties"]["purpose"]["enum"] = ["request_authority"]
    interaction["properties"]["source_delta_indexes"]["minItems"] = 1
    interaction["properties"]["target_agent_refs"]["maxItems"] = 0
    interaction["properties"]["message_draft"] = {
        "type": "string", "minLength": 1,
    }
    schema["properties"]["interaction"] = {"anyOf": [interaction]}
    schema["properties"]["execution"]["maxItems"] = 0
    participation = schema["properties"]["participation"]["properties"]
    participation["disposition"]["enum"] = ["act_now"]
    participation["basis"]["enum"] = ["explicit_request"]
    participation["human_coverage"]["enum"] = ["none"]


__all__ = ["constrain_authorization_request", "requires_authorization_request"]
