from __future__ import annotations

"""V7.3 provider contract with one structural home per fact family."""

from pydantic import BaseModel, ConfigDict, Field

from .unified_facets import (
    UnifiedExecutionStepV73,
    UnifiedPersonFactV73,
    UnifiedPrerequisiteV73,
    UnifiedRequirementV73,
    UnifiedRiskV73,
    UnifiedScopeFactV73,
    UnifiedUnresolvedFactV73,
    UnifiedValueFactV73,
)


class UnifiedNativeContractBodyV73(BaseModel):
    """Sparse provider delta; field names mechanically define domain kinds."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    title: str | None = Field(default=None, min_length=1, max_length=240)
    objective: str | None = Field(default=None, min_length=1, max_length=720)
    accountable_owner: str | None = Field(
        default=None, min_length=1, max_length=160,
    )
    execution_owner: str | None = Field(
        default=None, min_length=1, max_length=160,
    )
    deadline: str | None = Field(default=None, min_length=1, max_length=240)
    priority: str | None = Field(default=None, min_length=1, max_length=80)

    deliverables: tuple[UnifiedValueFactV73, ...] = Field(
        default=(), max_length=12,
    )
    participants: tuple[UnifiedPersonFactV73, ...] = Field(
        default=(), max_length=16,
    )
    reviewers: tuple[UnifiedPersonFactV73, ...] = Field(
        default=(), max_length=12,
    )
    approvers: tuple[UnifiedPersonFactV73, ...] = Field(
        default=(), max_length=12,
    )
    delivery_recipients: tuple[UnifiedPersonFactV73, ...] = Field(
        default=(), max_length=12,
    )
    scopes: tuple[UnifiedScopeFactV73, ...] = Field(default=(), max_length=24)
    inputs: tuple[UnifiedValueFactV73, ...] = Field(default=(), max_length=24)
    execution_steps: tuple[UnifiedExecutionStepV73, ...] = Field(
        default=(), max_length=32,
    )
    requirements: tuple[UnifiedRequirementV73, ...] = Field(
        default=(), max_length=32,
        description="Normative execution, completion, or continuous rules.",
    )
    prerequisites: tuple[UnifiedPrerequisiteV73, ...] = Field(
        default=(), max_length=24,
        description="External gates required before start or completion.",
    )
    risks: tuple[UnifiedRiskV73, ...] = Field(
        default=(), max_length=24,
        description="Uncertain future failures or harmful scenarios.",
    )
    unresolved_facts: tuple[UnifiedUnresolvedFactV73, ...] = Field(
        default=(), max_length=8,
    )
    # Replace a collection fact with remove + a new value in its named
    # channel. This keeps a second polymorphic fact union out of the wire.
    remove_fact_ids: tuple[str, ...] = Field(default=(), max_length=24)

    def to_domain(
        self,
        *,
        delta_index: int,
        boundary: str,
        event_evidence_message_ids: tuple[str, ...],
    ):
        from .unified_contract_projection import project_native_contract

        return project_native_contract(
            self,
            delta_index=delta_index,
            boundary=boundary,
            event_evidence_message_ids=event_evidence_message_ids,
        )


__all__ = ["UnifiedNativeContractBodyV73"]
