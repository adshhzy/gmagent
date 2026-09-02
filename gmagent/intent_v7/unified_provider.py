from __future__ import annotations

"""Single physical V7.2 native semantic observation call."""

import json
from typing import Any

from ..domain_contracts import SemanticObservation
from ..intent_shared.semantic_contracts import UnifiedSemanticBatch
from ..schema import MessageAct
from ..structured_llm import run_structured_skill
from .unified_context import unified_provider_payload
from .unified_projection import parse_unified_native_output
from .unified_prompt import unified_native_instructions
from .unified_schema import build_unified_native_schema


async def invoke_unified_native_provider(
    payload: dict[str, Any],
    *,
    force_mock: bool,
    model: str,
    retry_limit: int,
) -> tuple[UnifiedSemanticBatch, dict[str, Any]]:
    schema = build_unified_native_schema(payload)
    provider_payload = unified_provider_payload(payload)
    max_output_tokens = _output_budget(payload)
    result, meta = await run_structured_skill(
        provider_payload,
        instructions=unified_native_instructions(payload),
        output_name="gm_agent_unified_native_observer_v72",
        output_schema=schema,
        parse_output=lambda raw: parse_unified_native_output(
            raw, payload, schema,
        ),
        model=model,
        force_mock=force_mock,
        mock_factory=_mock_result,
        tool_description=(
            "Return message/work identity and evidence-grounded native task facts."
        ),
        retry_limit=retry_limit,
        retry_structured_output=True,
        reasoning_effort="none",
        max_output_tokens=max_output_tokens,
    )
    meta.update({
        "semantic_wire_version": "7.2",
        "domain_contract_version": "7.2",
        "task_contract_ontology_version": "7",
        "task_contract_state_authority": "llm_native_v7",
        "native_semantic_observer_applied": True,
        "separate_task_contract_compiler_applied": False,
        "semantic_postprocess_mutation_count": 0,
        "native_transport_repair_count": len(result.transport_repairs),
        "native_transport_repairs": list(result.transport_repairs),
        "output_token_budget": max_output_tokens,
        "provider_payload_chars": len(json.dumps(
            provider_payload, ensure_ascii=False, separators=(",", ":"),
        )),
    })
    return result, meta


def _output_budget(payload: dict[str, Any]) -> int:
    count = max(1, len(payload.get("messages") or []))
    return min(9_600, 2_048 + 1_024 * count)


def _mock_result(payload: dict[str, Any]) -> UnifiedSemanticBatch:
    observations = []
    for item in payload.get("messages") or []:
        current = item.get("current_message") or {}
        message_id = str(current.get("id") or "")
        observations.append(SemanticObservation(
            message_id=message_id,
            message_acts=(MessageAct(
                act_type="social",
                semantic_kind="none",
                evidence_message_ids=[message_id],
                confidence=1.0,
            ),),
        ))
    return UnifiedSemanticBatch(message_results=observations)


__all__ = ["invoke_unified_native_provider"]
