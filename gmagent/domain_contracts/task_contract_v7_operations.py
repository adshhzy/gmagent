from __future__ import annotations

"""Structurally legal operation groups for native V7 task facts."""

from typing import Annotated, Literal, TypeAlias

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .task_contract_v7 import NativeTaskFact


_SCALAR_KINDS = {
    "title", "objective", "accountable_owner",
    "execution_owner", "deadline", "priority",
}


class SetFactOperation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    operation: Literal["set"]
    fact: NativeTaskFact


class AddFactOperation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    operation: Literal["add"]
    fact: NativeTaskFact


class SupersedeFactOperation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    operation: Literal["supersede"]
    target_fact_id: str = Field(min_length=1, max_length=160)
    fact: NativeTaskFact


class RemoveFactOperation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    operation: Literal["remove"]
    target_fact_id: str = Field(min_length=1, max_length=160)
    evidence_message_ids: tuple[str, ...] = Field(min_length=1, max_length=12)


NativeFactOperation: TypeAlias = Annotated[
    SetFactOperation | AddFactOperation | SupersedeFactOperation
    | RemoveFactOperation,
    Field(discriminator="operation"),
]


class NativeTaskContractDelta(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    delta_index: int = Field(ge=0)
    boundary: Literal["create", "confirm", "final_handoff", "material_update"]
    # The fact kind itself defines scalar-vs-collection cardinality. Keeping a
    # single fact array makes illegal verb/kind combinations unrepresentable in
    # provider output while preserving direct LLM authority over semantics.
    facts: tuple[NativeTaskFact, ...] = Field(default=(), max_length=72)
    supersede_facts: tuple[SupersedeFactOperation, ...] = Field(
        default=(), max_length=24,
    )
    remove_facts: tuple[RemoveFactOperation, ...] = Field(default=(), max_length=24)

    def iter_operations(self) -> tuple[NativeFactOperation, ...]:
        return (
            *(
                SetFactOperation(operation="set", fact=fact)
                if fact.kind in _SCALAR_KINDS
                else AddFactOperation(operation="add", fact=fact)
                for fact in self.facts
            ),
            *self.supersede_facts,
            *self.remove_facts,
        )

    @model_validator(mode="after")
    def reject_duplicates(self) -> "NativeTaskContractDelta":
        encoded = [item.model_dump_json() for item in self.iter_operations()]
        if len(encoded) != len(set(encoded)):
            raise ValueError("duplicate native contract operation")
        scalar_kinds = [fact.kind for fact in self.facts if fact.kind in _SCALAR_KINDS]
        if len(scalar_kinds) != len(set(scalar_kinds)):
            raise ValueError("a delta may update each scalar fact kind only once")
        return self


class NativeTaskContractCompilation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    contracts: tuple[NativeTaskContractDelta, ...]


__all__ = [
    "NativeFactOperation", "NativeTaskContractCompilation",
    "NativeTaskContractDelta",
]
