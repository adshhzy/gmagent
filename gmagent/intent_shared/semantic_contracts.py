from __future__ import annotations

"""Provider-neutral batch envelope for semantic observations."""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from ..domain_contracts import SemanticObservation


class UnifiedSemanticBatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["6.5"] = "6.5"
    message_results: list[SemanticObservation]
    invalid_message_results: list[dict[str, Any]] = Field(
        default_factory=list,
        exclude=True,
    )
    transport_repairs: list[str] = Field(default_factory=list, exclude=True)


__all__ = ["UnifiedSemanticBatch"]
