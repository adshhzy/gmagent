from __future__ import annotations

"""Provider-native orthogonal fact facets for V7.2."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class UnifiedRequirementV72(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    value: str = Field(min_length=1, max_length=720)
    applies_at: Literal["execution", "completion", "continuous"]
    evidence_message_ids: tuple[str, ...] = Field(min_length=1, max_length=12)


class UnifiedPrerequisiteV72(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    value: str = Field(min_length=1, max_length=720)
    needed_before: Literal["start", "completion"]
    evidence_message_ids: tuple[str, ...] = Field(min_length=1, max_length=12)


class UnifiedRiskV72(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    value: str = Field(min_length=1, max_length=720)
    evidence_message_ids: tuple[str, ...] = Field(min_length=1, max_length=12)


def facet_payload(kind: str, item: BaseModel) -> dict:
    return {"kind": kind, **item.model_dump(mode="json")}


__all__ = [
    "UnifiedPrerequisiteV72", "UnifiedRequirementV72", "UnifiedRiskV72",
    "facet_payload",
]
