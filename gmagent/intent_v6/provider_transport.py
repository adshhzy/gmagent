from __future__ import annotations

"""Provider transport for the V6 observation contract.

This module owns one physical structured-model invocation and mock fixtures.
It does not coordinate per-message recovery or interpret validation failures.
"""

import os
from copy import deepcopy
from typing import Any

from ..schema import MessageAct
from ..structured_llm import run_structured_skill
from .contracts import (
    ActionProposalSet,
    UnifiedIntentBatchV6,
    UnifiedMessageObservationV6,
    V6_INTENT_OUTPUT_SCHEMA,
)
from .parser import parse_partial_v6_output
from .prompt import V6_INTENT_INSTRUCTIONS


async def invoke_v6_provider(
    payload: dict[str, Any],
    *,
    force_mock: bool,
    model: str,
    retry_limit: int,
) -> tuple[UnifiedIntentBatchV6, dict[str, Any]]:
    def parse(raw: str) -> UnifiedIntentBatchV6:
        return parse_partial_v6_output(raw, payload)

    return await run_structured_skill(
        payload,
        instructions=V6_INTENT_INSTRUCTIONS,
        output_name="gm_agent_intent_action_proposal_v6",
        output_schema=V6_INTENT_OUTPUT_SCHEMA,
        parse_output=parse,
        model=model,
        force_mock=force_mock,
        mock_factory=_mock_result,
        tool_description=(
            "Return evidence-bound semantic observations for every input "
            "group message."
        ),
        retry_limit=retry_limit,
        retry_structured_output=True,
    )


def transport_retry_limit() -> int:
    raw = os.getenv("GM_AGENT_V6_TRANSPORT_RETRY_LIMIT", "2").strip()
    try:
        return max(0, min(int(raw), 2))
    except ValueError:
        return 2


def _mock_result(payload: dict[str, Any]) -> UnifiedIntentBatchV6:
    """Return a schema-valid and deliberately effect-free fixture."""

    results: list[UnifiedMessageObservationV6] = []
    for item in payload.get("messages") or []:
        current = deepcopy(item.get("current_message") or {})
        message_id = str(item.get("message_id") or current.get("id") or "")
        results.append(UnifiedMessageObservationV6(
            message_id=message_id,
            message_acts=[MessageAct(
                act_type="social",
                semantic_kind="none",
                evidence_message_ids=[message_id],
                confidence=1.0,
            )],
            task_deltas=[],
            context_links=[],
            proposals=ActionProposalSet(),
        ))
    return UnifiedIntentBatchV6(message_results=results)


__all__ = ["invoke_v6_provider", "transport_retry_limit"]
