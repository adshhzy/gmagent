from __future__ import annotations

"""Typed output for the V6.10 task-contract compiler.

The compiler describes grounded work facts.  It has no lifecycle, interaction,
authorization or execution fields, so it cannot compete with Action Arbiter.
"""

from typing import Any, Literal, get_args

from pydantic import BaseModel, ConfigDict, Field, model_validator


PriorityValue = Literal["low", "normal", "high", "urgent"]
FactFacet = Literal[
    "title", "objective", "deliverable", "deadline",
    "scope", "inputs", "execution_steps", "acceptance_criteria",
    "constraints", "dependency", "risk",
    "participants", "reviewers", "approvers", "delivery_recipients",
]
RoleFacet = Literal[
    "participants", "reviewers", "approvers", "delivery_recipients",
]


class ContractTextFact(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    value: str = Field(min_length=1, max_length=720)
    evidence_message_ids: tuple[str, ...] = Field(min_length=1, max_length=12)


class ContractPriorityFact(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    value: PriorityValue
    evidence_message_ids: tuple[str, ...] = Field(min_length=1, max_length=12)


class ContractRequirementFact(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    value: str = Field(min_length=1, max_length=720)
    facets: tuple[FactFacet, ...] = Field(min_length=1, max_length=4)
    evidence_message_ids: tuple[str, ...] = Field(min_length=1, max_length=12)

    @model_validator(mode="after")
    def unique_facets(self) -> "ContractRequirementFact":
        if len(self.facets) != len(set(self.facets)):
            raise ValueError("contract fact facets must be unique")
        return self


class ContractRoleFact(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    member_ref: str = Field(min_length=1, max_length=160)
    roles: tuple[RoleFacet, ...] = Field(min_length=1, max_length=3)
    evidence_message_ids: tuple[str, ...] = Field(min_length=1, max_length=12)

    @model_validator(mode="after")
    def unique_roles(self) -> "ContractRoleFact":
        if len(self.roles) != len(set(self.roles)):
            raise ValueError("contract role facets must be unique")
        return self


class ContractScalarRole(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    member_ref: str = Field(min_length=1, max_length=160)
    evidence_message_ids: tuple[str, ...] = Field(min_length=1, max_length=12)


class CompiledTaskContract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    delta_index: int = Field(ge=0)
    title: ContractTextFact | None = None
    objective: ContractTextFact | None = None
    deliverable: ContractTextFact | None = None
    deadline: ContractTextFact | None = None
    priority: ContractPriorityFact | None = None
    requirement_facts: tuple[ContractRequirementFact, ...] = Field(
        max_length=40,
    )
    accountable_owner: ContractScalarRole | None = None
    execution_owner: ContractScalarRole | None = None
    role_facts: tuple[ContractRoleFact, ...] = Field(max_length=20)


class TaskContractCompilation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    contracts: tuple[CompiledTaskContract, ...] = ()


def task_contract_output_schema(
    *,
    delta_indexes: list[int],
    evidence_ids: list[str],
    member_refs: list[str],
) -> dict[str, Any]:
    """Build a provider-portable strict schema with bounded identities."""

    def obj(properties: dict[str, Any]) -> dict[str, Any]:
        return {
            "type": "object",
            "additionalProperties": False,
            "required": list(properties),
            "properties": properties,
        }

    def array(item: dict[str, Any], maximum: int) -> dict[str, Any]:
        return {"type": "array", "maxItems": maximum, "items": item}

    evidence = {
        "type": "array",
        "minItems": 1,
        "maxItems": 12,
        "uniqueItems": True,
        "items": {"type": "string", "enum": evidence_ids},
    }
    text_value = {"type": "string", "minLength": 1, "maxLength": 720}
    text_fact = obj({
        "value": text_value,
        "evidence_message_ids": evidence,
    })
    priority_fact = obj({
        "value": {"type": "string", "enum": list(get_args(PriorityValue))},
        "evidence_message_ids": evidence,
    })
    optional_text_fact = {"anyOf": [text_fact, {"type": "null"}]}
    optional_priority_fact = {"anyOf": [priority_fact, {"type": "null"}]}
    requirement = obj({
        "value": {"type": "string", "minLength": 1, "maxLength": 720},
        "facets": {
            "type": "array",
            "minItems": 1,
            "maxItems": 4,
            "uniqueItems": True,
            "items": {"type": "string", "enum": list(get_args(FactFacet))},
        },
        "evidence_message_ids": evidence,
    })
    role = obj({
        "member_ref": {
            "type": "string",
            "enum": member_refs or ["__no_group_member__"],
        },
        "roles": {
            "type": "array",
            "minItems": 1,
            "maxItems": 3,
            "uniqueItems": True,
            "items": {"type": "string", "enum": list(get_args(RoleFacet))},
        },
        "evidence_message_ids": evidence,
    })
    scalar_role = obj({
        "member_ref": {
            "type": "string",
            "enum": member_refs or ["__no_group_member__"],
        },
        "evidence_message_ids": evidence,
    })
    optional_scalar_role = (
        {"anyOf": [scalar_role, {"type": "null"}]}
        if member_refs else {"type": "null"}
    )
    contract = obj({
        "delta_index": {"type": "integer", "enum": delta_indexes},
        "title": optional_text_fact,
        "objective": optional_text_fact,
        "deliverable": optional_text_fact,
        "deadline": optional_text_fact,
        "priority": optional_priority_fact,
        "requirement_facts": array(requirement, 40),
        "accountable_owner": optional_scalar_role,
        "execution_owner": optional_scalar_role,
        "role_facts": array(role, 20) if member_refs else {
            "type": "array", "maxItems": 0, "items": role,
        },
    })
    return obj({
        "contracts": {
            "type": "array",
            "minItems": len(delta_indexes),
            "maxItems": len(delta_indexes),
            "items": contract,
        },
    })


__all__ = [
    "CompiledTaskContract", "ContractPriorityFact", "ContractRequirementFact",
    "ContractRoleFact", "ContractScalarRole", "ContractTextFact",
    "TaskContractCompilation", "task_contract_output_schema",
]
