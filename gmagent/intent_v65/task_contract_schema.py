from __future__ import annotations

"""Typed canonical output for the V6.12 task-contract compiler."""

from typing import Any, Literal, get_args

from pydantic import BaseModel, ConfigDict, Field, model_validator


ScalarFacet = Literal[
    "title", "objective", "deliverable", "accountable_owner",
    "execution_owner", "deadline", "priority",
]
CollectionFacet = Literal[
    "scope", "inputs", "execution_steps", "acceptance_criteria",
    "constraints", "dependency", "risk", "participants", "reviewers",
    "approvers", "delivery_recipients",
]
ContractBoundary = Literal[
    "create", "confirm", "material_update", "cancel", "reopen",
    "final_handoff",
]


class GroundedContractValue(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    value: str = Field(min_length=1, max_length=720)
    evidence_message_ids: tuple[str, ...] = Field(min_length=1, max_length=12)


class CanonicalTaskContract(BaseModel):
    """Complete high-value contract; absence is explicitly null or empty."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    title: GroundedContractValue | None
    deliverable: GroundedContractValue | None
    accountable_owner: GroundedContractValue | None
    execution_owner: GroundedContractValue | None
    deadline: GroundedContractValue | None
    participants: tuple[GroundedContractValue, ...] = Field(max_length=24)
    constraints: tuple[GroundedContractValue, ...] = Field(max_length=32)
    dependencies: tuple[GroundedContractValue, ...] = Field(max_length=32)
    risks: tuple[GroundedContractValue, ...] = Field(max_length=32)
    acceptance_criteria: tuple[GroundedContractValue, ...] = Field(max_length=32)

    @model_validator(mode="after")
    def reject_duplicate_collection_values(self) -> "CanonicalTaskContract":
        for field in (
            "participants", "constraints", "dependencies", "risks",
            "acceptance_criteria",
        ):
            values = [item.value for item in getattr(self, field)]
            if len(values) != len(set(values)):
                raise ValueError(f"duplicate canonical value:{field}")
        return self


class ContractScalarRemoval(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    field: ScalarFacet
    target_fact_ids: tuple[str, ...] = Field(min_length=1, max_length=8)
    evidence_message_ids: tuple[str, ...] = Field(min_length=1, max_length=12)


class ContractCollectionRemoval(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    field: CollectionFacet
    target_fact_ids: tuple[str, ...] = Field(min_length=1, max_length=8)
    evidence_message_ids: tuple[str, ...] = Field(min_length=1, max_length=12)


class CompiledTaskContract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    delta_index: int = Field(ge=0)
    boundary: ContractBoundary
    canonical: CanonicalTaskContract
    scalar_removals: tuple[ContractScalarRemoval, ...] = Field(max_length=8)
    collection_removals: tuple[ContractCollectionRemoval, ...] = Field(
        max_length=24,
    )


class TaskContractCompilation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    contracts: tuple[CompiledTaskContract, ...] = ()


def task_contract_output_schema(
    *,
    delta_indexes: list[int],
    boundaries: dict[int, str],
    evidence_ids: list[str],
    member_refs: list[str],
    execution_refs: list[str] | None = None,
    fact_ids: list[str],
) -> dict[str, Any]:
    """Build a strict canonical schema; claimed values always carry evidence."""

    def obj(properties: dict[str, Any]) -> dict[str, Any]:
        return {
            "type": "object", "additionalProperties": False,
            "required": list(properties), "properties": properties,
        }

    def array(item: dict[str, Any], maximum: int, minimum: int = 0) -> dict[str, Any]:
        return {
            "type": "array", "minItems": minimum,
            "maxItems": maximum, "items": item,
        }

    evidence = array({"type": "string", "enum": evidence_ids}, 12, 1)
    evidence["uniqueItems"] = True
    text = {"type": "string", "minLength": 1, "maxLength": 720}

    def grounded(value: dict[str, Any]) -> dict[str, Any]:
        return obj({"value": value, "evidence_message_ids": evidence})

    def optional(value: dict[str, Any]) -> dict[str, Any]:
        return {"anyOf": [grounded(value), {"type": "null"}]}

    human = {"type": "string", "enum": member_refs}
    executor = {"type": "string", "enum": execution_refs or member_refs}
    canonical = obj({
        "title": optional(text),
        "deliverable": optional(text),
        "accountable_owner": optional(human) if member_refs else {"type": "null"},
        "execution_owner": optional(executor) if executor["enum"] else {"type": "null"},
        "deadline": optional(text),
        "participants": array(grounded(human), 24) if member_refs else array(text, 0),
        "constraints": array(grounded(text), 32),
        "dependencies": array(grounded(text), 32),
        "risks": array(grounded(text), 32),
        "acceptance_criteria": array(grounded(text), 32),
    })
    target_ids = array(
        {"type": "string", "enum": fact_ids or ["__no_fact__"]}, 8, 1,
    )
    target_ids["uniqueItems"] = True

    def removal(fields: list[str]) -> dict[str, Any]:
        return obj({
            "field": {"type": "string", "enum": fields},
            "target_fact_ids": target_ids,
            "evidence_message_ids": evidence,
        })

    contracts = [obj({
        "delta_index": {"type": "integer", "const": index},
        "boundary": {"type": "string", "const": boundaries[index]},
        "canonical": canonical,
        "scalar_removals": array(removal(list(get_args(ScalarFacet))), 8),
        "collection_removals": array(
            removal(list(get_args(CollectionFacet))), 24,
        ),
    }) for index in delta_indexes]
    contract_item = contracts[0] if len(contracts) == 1 else {"anyOf": contracts}
    return obj({
        "contracts": {
            "type": "array", "minItems": len(delta_indexes),
            "maxItems": len(delta_indexes), "items": contract_item,
        },
    })


__all__ = [
    "CanonicalTaskContract", "CompiledTaskContract",
    "ContractCollectionRemoval", "ContractScalarRemoval",
    "GroundedContractValue", "TaskContractCompilation",
    "task_contract_output_schema",
]
