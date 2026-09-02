from __future__ import annotations

"""Version-neutral application DTOs for semantic observation pipelines."""

from dataclasses import dataclass
from typing import Any

from ..domain_contracts import SemanticObservation
from ..schema import ChatMessage
from .cost_router import CostRoute
from .prefilter import PrefilterResult


@dataclass(slots=True)
class SemanticPipelineItem:
    message: ChatMessage
    prefilter: PrefilterResult
    route: CostRoute
    observation: SemanticObservation | None
    meta: dict[str, Any]


@dataclass(slots=True)
class SemanticPipelineBatch:
    items: list[SemanticPipelineItem]
    shared_meta: dict[str, Any]
    provider_called: bool


__all__ = ["SemanticPipelineBatch", "SemanticPipelineItem"]
