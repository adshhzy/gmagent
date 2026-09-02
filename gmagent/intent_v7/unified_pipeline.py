from __future__ import annotations

"""V7.3 binding: one native semantic call before action arbitration."""

from typing import Any

from ..intent_shared.semantic_pipeline import SemanticObservationPipeline
from .unified_context import attach_native_contract_state
from .unified_prompt import unified_native_instructions
from .unified_recovery import run_unified_native_observer


class UnifiedNativeObservationPipelineV73(SemanticObservationPipeline):
    contract_version = "7.3"
    pipeline_name = "unified_native_observer_v73"

    def prepare_provider_payload(
        self,
        payload: dict[str, Any],
        *,
        native_states: dict[str, dict[str, Any]],
        native_aliases: dict[str, str],
    ) -> dict[str, Any]:
        return attach_native_contract_state(
            payload,
            native_states=native_states,
            native_aliases=native_aliases,
        )

    async def invoke_planner(
        self, payload: dict[str, Any], *, force_mock: bool, model: str,
    ) -> tuple[Any, dict[str, Any]]:
        return await run_unified_native_observer(
            payload, force_mock=force_mock, model=model,
        )

    def provider_instructions(
        self, provider_meta: dict[str, Any], payload: dict[str, Any],
    ) -> str:
        del provider_meta
        return unified_native_instructions(payload)

    def analysis_mode(self, count: int) -> str:
        return "micro_batch_v73" if count > 1 else "single_v73"


__all__ = ["UnifiedNativeObservationPipelineV73"]
