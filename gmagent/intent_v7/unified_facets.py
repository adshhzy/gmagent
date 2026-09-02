from __future__ import annotations

"""Flat, mutually exclusive provider fact channels for V7.3."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .unified_fact_channels import NativeContractFieldV73


class _ProviderFact(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class UnifiedValueFactV73(_ProviderFact):
    value: str = Field(min_length=1, max_length=720)

class UnifiedPersonFactV73(_ProviderFact):
    value: str = Field(min_length=1, max_length=160)

class UnifiedScopeFactV73(_ProviderFact):
    value: str = Field(min_length=1, max_length=720)
    mode: Literal["include", "exclude"]

class UnifiedExecutionStepV73(_ProviderFact):
    value: str = Field(min_length=1, max_length=720)
    order: int | None = Field(default=None, ge=1, le=100)

class UnifiedRequirementV73(_ProviderFact):
    value: str = Field(min_length=1, max_length=720)
    applies_at: Literal["execution", "completion", "continuous"]

class UnifiedPrerequisiteV73(_ProviderFact):
    value: str = Field(min_length=1, max_length=720)
    needed_before: Literal["start", "completion"]

class UnifiedRiskV73(_ProviderFact):
    value: str = Field(min_length=1, max_length=720)


class UnifiedUnresolvedFactV73(_ProviderFact):
    value: str = Field(min_length=1, max_length=720)
    candidate_fields: tuple[NativeContractFieldV73, ...] = Field(
        min_length=2, max_length=4,
    )
    clarification_question: str = Field(min_length=1, max_length=360)


__all__ = [
    "NativeContractFieldV73", "UnifiedExecutionStepV73",
    "UnifiedPersonFactV73", "UnifiedPrerequisiteV73",
    "UnifiedRequirementV73", "UnifiedRiskV73", "UnifiedScopeFactV73",
    "UnifiedUnresolvedFactV73", "UnifiedValueFactV73",
]
