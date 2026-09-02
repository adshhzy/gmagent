from __future__ import annotations

"""Compact provider contract for V7.2 scalar facts within one work event."""

from typing import Annotated, Literal, TypeAlias

from pydantic import BaseModel, ConfigDict, Field

from ..domain_contracts.task_contract_v7 import (
    ApproverFact,
    DeliverableFact,
    DeliveryRecipientFact,
    ExecutionStepFact,
    InputFact,
    NativeTaskFact,
    ParticipantFact,
    ReviewerFact,
    ScopeFact,
)
from .unified_facets import (
    UnifiedPrerequisiteV72,
    UnifiedRequirementV72,
    UnifiedRiskV72,
)


class UnifiedUnresolvedFactV72(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["unresolved"]
    value: str = Field(min_length=1, max_length=720)
    candidate_kinds: tuple[str, ...] = Field(min_length=2, max_length=4)
    clarifying_question: str = Field(min_length=1, max_length=360)
    evidence_message_ids: tuple[str, ...] = Field(min_length=1, max_length=12)


UnifiedCollectionTaskFact: TypeAlias = Annotated[
    DeliverableFact | ParticipantFact | ReviewerFact | ApproverFact
    | DeliveryRecipientFact | ScopeFact | InputFact | ExecutionStepFact
    | UnifiedUnresolvedFactV72,
    Field(discriminator="kind"),
]


class UnifiedSupersedeFactV72(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    target_fact_id: str = Field(min_length=1, max_length=160)
    fact: NativeTaskFact


class UnifiedRemoveFactV72(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    target_fact_id: str = Field(min_length=1, max_length=160)
    evidence_message_ids: tuple[str, ...] = Field(min_length=1, max_length=12)


class UnifiedNativeContractBodyV72(BaseModel):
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
    facts: tuple[UnifiedCollectionTaskFact, ...] = Field(default=(), max_length=64)
    risks: tuple[UnifiedRiskV72, ...] = Field(
        default=(), max_length=24,
        description=(
            "Not-yet-realized uncertain failures or harmful scenarios that "
            "the task must monitor, test, handle, retry, or mitigate."
        ),
    )
    prerequisites: tuple[UnifiedPrerequisiteV72, ...] = Field(
        default=(), max_length=24,
        description=(
            "External data, environment, access, evidence, upstream result, "
            "or approval required before start or completion."
        ),
    )
    requirements: tuple[UnifiedRequirementV72, ...] = Field(
        default=(), max_length=32,
        description=(
            "Normative execution, completion, or continuous requirements; "
            "never external gates or uncertain harmful events."
        ),
    )
    supersede_facts: tuple[UnifiedSupersedeFactV72, ...] = Field(
        default=(), max_length=24,
    )
    remove_facts: tuple[UnifiedRemoveFactV72, ...] = Field(
        default=(), max_length=24,
    )

    def to_domain(
        self,
        *,
        delta_index: int,
        boundary: str,
        scalar_evidence_message_ids: tuple[str, ...],
    ):
        from .unified_contract_projection import project_native_contract

        return project_native_contract(
            self,
            delta_index=delta_index,
            boundary=boundary,
            scalar_evidence_message_ids=scalar_evidence_message_ids,
        )


__all__ = [
    "UnifiedNativeContractBodyV72", "UnifiedUnresolvedFactV72",
]
