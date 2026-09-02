from __future__ import annotations

"""V6.5 provider binding for the shared semantic pipeline shell."""

from typing import Any

from ..intent_shared.pipeline_contracts import (
    SemanticPipelineBatch,
    SemanticPipelineItem,
)
from ..intent_shared.semantic_pipeline import SemanticObservationPipeline
from .prompt import semantic_instructions
from .recovery import run_v65_intent_planner


class SemanticObservationPipelineV65(SemanticObservationPipeline):
    contract_version = "6.5"
    pipeline_name = "semantic_observation_v65"

    async def invoke_planner(
        self, payload: dict[str, Any], *, force_mock: bool, model: str,
    ) -> tuple[Any, dict[str, Any]]:
        return await run_v65_intent_planner(
            payload, force_mock=force_mock, model=model,
        )

    def provider_instructions(
        self, provider_meta: dict[str, Any], payload: dict[str, Any],
    ) -> str:
        return semantic_instructions(
            str(provider_meta.get("semantic_wire_version") or "6.5"),
            payload,
        )

    def analysis_mode(self, count: int) -> str:
        return "micro_batch_v65" if count > 1 else "single_v65"


PipelineItemV65 = SemanticPipelineItem
PipelineBatchV65 = SemanticPipelineBatch

__all__ = [
    "SemanticObservationPipelineV65", "PipelineBatchV65", "PipelineItemV65",
]
