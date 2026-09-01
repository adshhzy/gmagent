from __future__ import annotations

"""Provider-facing V7 shape with structurally unique scalar fact slots."""

from typing import Annotated, Literal, TypeAlias

from pydantic import BaseModel, ConfigDict, Field

from ..domain_contracts.task_contract_v7 import (
    ApproverFact,
    DeliverableFact,
    DeliveryRecipientFact,
    ExecutionStepFact,
    InputFact,
    ParticipantFact,
    PrerequisiteFact,
    RequirementFact,
    ReviewerFact,
    RiskFact,
    ScopeFact,
    UnresolvedFact,
)
from ..domain_contracts.task_contract_v7_operations import (
    NativeTaskContractCompilation,
    NativeTaskContractDelta,
    RemoveFactOperation,
    SupersedeFactOperation,
)


CollectionTaskFact: TypeAlias = Annotated[
    DeliverableFact | ParticipantFact | ReviewerFact | ApproverFact | DeliveryRecipientFact
    | ScopeFact | InputFact | ExecutionStepFact | RequirementFact
    | PrerequisiteFact | RiskFact | UnresolvedFact,
    Field(discriminator="kind"),
]


class _ScalarValue(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    value: str = Field(min_length=1, max_length=720)
    evidence_message_ids: tuple[str, ...] = Field(min_length=1, max_length=12)


class _PriorityValue(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    value: Literal["low", "normal", "high", "urgent"]
    evidence_message_ids: tuple[str, ...] = Field(min_length=1, max_length=12)


class ProviderScalarFactsV7(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    title: _ScalarValue | None = None
    objective: _ScalarValue | None = None
    accountable_owner: _ScalarValue | None = None
    execution_owner: _ScalarValue | None = None
    deadline: _ScalarValue | None = None
    priority: _PriorityValue | None = None


class ProviderTaskContractDeltaV7(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    delta_index: int = Field(ge=0)
    scalar_facts: ProviderScalarFactsV7 = Field(
        default_factory=ProviderScalarFactsV7,
    )
    facts: tuple[CollectionTaskFact, ...] = Field(default=(), max_length=64)
    supersede_facts: tuple[SupersedeFactOperation, ...] = Field(
        default=(), max_length=24,
    )
    remove_facts: tuple[RemoveFactOperation, ...] = Field(default=(), max_length=24)

    def to_domain(self, boundary: str) -> NativeTaskContractDelta:
        scalar_payload = self.scalar_facts.model_dump(
            mode="json", exclude_none=True,
        )
        facts = [
            {"kind": kind, **value}
            for kind, value in scalar_payload.items()
        ]
        facts.extend(item.model_dump(mode="json") for item in self.facts)
        return NativeTaskContractDelta.model_validate({
            "delta_index": self.delta_index,
            "boundary": boundary,
            "facts": facts,
            "supersede_facts": [
                item.model_dump(mode="json") for item in self.supersede_facts
            ],
            "remove_facts": [
                item.model_dump(mode="json") for item in self.remove_facts
            ],
        })


class ProviderTaskContractCompilationV7(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    contracts: tuple[ProviderTaskContractDeltaV7, ...]

    def to_domain(self, boundaries: dict[int, str]) -> NativeTaskContractCompilation:
        return NativeTaskContractCompilation(contracts=tuple(
            item.to_domain(boundaries[item.delta_index]) for item in self.contracts
        ))


__all__ = ["ProviderTaskContractCompilationV7"]
