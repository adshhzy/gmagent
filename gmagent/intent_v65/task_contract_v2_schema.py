from __future__ import annotations

"""Orthogonal V6.14 task-contract ontology with grounded evidence."""

from copy import deepcopy
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .task_contract_schema import (
    ContractBoundary,
    ContractCollectionRemoval,
    ContractScalarRemoval,
    GroundedContractValue,
    task_contract_output_schema,
)


RequirementTiming = Literal["execution", "completion", "continuous"]
PrerequisiteTiming = Literal["start", "completion"]


class GroundedRequirement(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    statement: str = Field(min_length=1, max_length=720)
    applies_at: RequirementTiming
    evidence_message_ids: tuple[str, ...] = Field(min_length=1, max_length=12)


class GroundedPrerequisite(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    condition: str = Field(min_length=1, max_length=720)
    needed_before: PrerequisiteTiming
    evidence_message_ids: tuple[str, ...] = Field(min_length=1, max_length=12)


class GroundedRisk(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    scenario: str = Field(min_length=1, max_length=720)
    evidence_message_ids: tuple[str, ...] = Field(min_length=1, max_length=12)


class CanonicalTaskContractV2(BaseModel):
    """One snapshot whose collection concepts are mutually exclusive."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    title: GroundedContractValue | None
    deliverable: GroundedContractValue | None
    accountable_owner: GroundedContractValue | None
    execution_owner: GroundedContractValue | None
    deadline: GroundedContractValue | None
    participants: tuple[GroundedContractValue, ...] = Field(max_length=24)
    requirements: tuple[GroundedRequirement, ...] = Field(max_length=48)
    prerequisites: tuple[GroundedPrerequisite, ...] = Field(max_length=32)
    risks: tuple[GroundedRisk, ...] = Field(max_length=32)

    @model_validator(mode="after")
    def reject_duplicate_semantic_values(self) -> "CanonicalTaskContractV2":
        participants = [item.value.strip().casefold() for item in self.participants]
        if len(participants) != len(set(participants)):
            raise ValueError("duplicate v2 participant")
        facts = [item.statement.strip().casefold() for item in self.requirements]
        facts.extend(item.condition.strip().casefold() for item in self.prerequisites)
        facts.extend(item.scenario.strip().casefold() for item in self.risks)
        if len(facts) != len(set(facts)):
            raise ValueError("duplicate v2 contract fact")
        return self


class CompiledTaskContractV2(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    delta_index: int = Field(ge=0)
    boundary: ContractBoundary
    canonical: CanonicalTaskContractV2
    scalar_removals: tuple[ContractScalarRemoval, ...] = Field(max_length=8)
    collection_removals: tuple[ContractCollectionRemoval, ...] = Field(
        max_length=24,
    )


class TaskContractCompilationV2(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    contracts: tuple[CompiledTaskContractV2, ...] = ()


def task_contract_v2_output_schema(
    *,
    delta_indexes: list[int],
    boundaries: dict[int, str],
    evidence_ids: list[str],
    member_refs: list[str],
    execution_refs: list[str],
    fact_ids: list[str],
) -> dict[str, Any]:
    """Reuse stable boundary/removal types and replace only the ontology."""

    schema = task_contract_output_schema(
        delta_indexes=delta_indexes,
        boundaries=boundaries,
        evidence_ids=evidence_ids,
        member_refs=member_refs,
        execution_refs=execution_refs,
        fact_ids=fact_ids,
    )
    items = schema["properties"]["contracts"]["items"]
    variants = items.get("anyOf") or [items]
    for variant in variants:
        old = variant["properties"]["canonical"]
        properties = old["properties"]
        grounded = properties["title"]["anyOf"][0]
        evidence = deepcopy(
            grounded["properties"]["evidence_message_ids"],
        )
        text = {"type": "string", "minLength": 1, "maxLength": 720}

        def object_schema(values: dict[str, Any]) -> dict[str, Any]:
            return {
                "type": "object",
                "additionalProperties": False,
                "required": list(values),
                "properties": values,
            }

        requirement = object_schema({
            "statement": text,
            "applies_at": {
                "type": "string",
                "enum": ["execution", "completion", "continuous"],
            },
            "evidence_message_ids": evidence,
        })
        prerequisite = object_schema({
            "condition": text,
            "needed_before": {
                "type": "string", "enum": ["start", "completion"],
            },
            "evidence_message_ids": evidence,
        })
        risk = object_schema({
            "scenario": text,
            "evidence_message_ids": evidence,
        })
        variant["properties"]["canonical"] = object_schema({
            key: deepcopy(properties[key])
            for key in (
                "title", "deliverable", "accountable_owner",
                "execution_owner", "deadline", "participants",
            )
        } | {
            "requirements": {
                "type": "array", "maxItems": 48, "items": requirement,
            },
            "prerequisites": {
                "type": "array", "maxItems": 32, "items": prerequisite,
            },
            "risks": {"type": "array", "maxItems": 32, "items": risk},
        })
        participant_value = (
            variant["properties"]["canonical"]["properties"]
            ["participants"]["items"]["properties"]["value"]
        )
        participant_value["enum"] = execution_refs
    return schema


__all__ = [
    "CanonicalTaskContractV2", "CompiledTaskContractV2",
    "GroundedPrerequisite", "GroundedRequirement", "GroundedRisk",
    "TaskContractCompilationV2", "task_contract_v2_output_schema",
]
