from __future__ import annotations

"""Provider transport for the V6.5 fact-only observation contract.

This module owns one physical structured-model invocation and mock fixtures.
It does not coordinate per-message recovery or interpret validation failures.
"""

import os
from copy import deepcopy
from typing import Any

from ..schema import MessageAct
from ..structured_llm import run_structured_skill
from .contracts import (
    SemanticObservation,
    UnifiedIntentBatchV65,
)
from .parser import parse_partial_v65_output
from .prompt import V65_INTENT_INSTRUCTIONS
from .semantic_schema_scope import scoped_semantic_schema
from .schema_validation import validate_schema_data


async def invoke_v65_provider(
    payload: dict[str, Any],
    *,
    force_mock: bool,
    model: str,
    retry_limit: int,
) -> tuple[UnifiedIntentBatchV65, dict[str, Any]]:
    """Invoke the fact-only V6.5 semantic observer."""

    output_schema = scoped_semantic_schema(payload)

    def parse(raw: str) -> UnifiedIntentBatchV65:
        return parse_partial_v65_output(
            raw,
            payload,
            item_validator=lambda item: validate_schema_data(
                item,
                output_schema["properties"]["message_results"]["items"],
                error_prefix="semantic_provider_schema_mismatch",
            ),
        )

    return await run_structured_skill(
        payload,
        instructions=V65_INTENT_INSTRUCTIONS,
        output_name="gm_agent_semantic_observation_v65",
        output_schema=output_schema,
        parse_output=parse,
        model=model,
        force_mock=force_mock,
        mock_factory=_mock_v65_result,
        tool_description=(
            "Return evidence-bound semantic facts for every input group message."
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


def _mock_v65_result(payload: dict[str, Any]) -> UnifiedIntentBatchV65:
    results: list[SemanticObservation] = []
    for item in payload.get("messages") or []:
        current = deepcopy(item.get("current_message") or {})
        message_id = str(item.get("message_id") or current.get("id") or "")
        results.append(SemanticObservation(
            message_id=message_id,
            message_acts=(MessageAct(
                act_type="social",
                semantic_kind="none",
                evidence_message_ids=[message_id],
                confidence=1.0,
            ),),
        ))
    return UnifiedIntentBatchV65(message_results=results)


__all__ = [
    "invoke_v65_provider", "transport_retry_limit",
]
