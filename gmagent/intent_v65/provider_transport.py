from __future__ import annotations

"""Provider transport for the V6.5 fact-only observation contract.

This module owns one physical structured-model invocation and mock fixtures.
It does not coordinate per-message recovery or interpret validation failures.
"""

import json
import os
from copy import deepcopy
from typing import Any

from ..schema import MessageAct
from ..structured_llm import run_structured_skill
from ..protocol_compat.journal import invoke_with_compatibility
from .contracts import (
    SemanticObservation,
    UnifiedIntentBatchV65,
)
from .semantic_wire_runtime import semantic_wire_runtime


async def invoke_v65_provider(
    payload: dict[str, Any],
    *,
    force_mock: bool,
    model: str,
    retry_limit: int,
) -> tuple[UnifiedIntentBatchV65, dict[str, Any]]:
    """Invoke the fact-only V6.5 semantic observer."""

    wire = semantic_wire_runtime(payload)

    result, meta = await invoke_with_compatibility(
        run_structured_skill, compat_kind="observation", payload=wire.provider_payload,
        instructions=wire.instructions,
        output_name=wire.output_name,
        output_schema=wire.schema,
        parse_output=wire.parse,
        model=model,
        force_mock=force_mock,
        mock_factory=_mock_v65_result,
        tool_description=(
            "Return evidence-bound semantic facts for every input group message."
        ),
        retry_limit=retry_limit,
        retry_structured_output=True,
        max_output_tokens=wire.max_output_tokens,
    )
    meta["semantic_wire_version"] = wire.version
    meta["domain_contract_version"] = "6.5"
    if wire.max_output_tokens is not None:
        meta["output_token_budget"] = wire.max_output_tokens
    meta["provider_payload_chars"] = len(json.dumps(
        wire.provider_payload, ensure_ascii=False, separators=(",", ":"),
    ))
    return result, meta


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
