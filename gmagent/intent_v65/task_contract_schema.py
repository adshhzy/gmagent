from __future__ import annotations

"""Typed incremental output for the V6.11 task-contract compiler."""

from typing import Any, Literal, get_args

from pydantic import BaseModel, ConfigDict, Field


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


class ContractScalarSet(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    field: ScalarFacet
    value: str = Field(min_length=1, max_length=720)
    evidence_message_ids: tuple[str, ...] = Field(min_length=1, max_length=12)


class ContractScalarRemoval(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    field: ScalarFacet
    target_fact_ids: tuple[str, ...] = Field(min_length=1, max_length=8)
    evidence_message_ids: tuple[str, ...] = Field(min_length=1, max_length=12)


class ContractCollectionAddition(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    field: CollectionFacet
    value: str = Field(min_length=1, max_length=720)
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
    scalar_sets: tuple[ContractScalarSet, ...] = Field(max_length=16)
    scalar_removals: tuple[ContractScalarRemoval, ...] = Field(max_length=8)
    collection_additions: tuple[ContractCollectionAddition, ...] = Field(
        max_length=48,
    )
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
    fact_ids: list[str],
) -> dict[str, Any]:
    """Build a strict patch schema; illegal operation shapes are absent."""

    def obj(properties: dict[str, Any]) -> dict[str, Any]:
        return {
            "type": "object", "additionalProperties": False,
            "required": list(properties), "properties": properties,
        }

    def array(item: dict[str, Any], maximum: int, *, minimum: int = 0) -> dict[str, Any]:
        return {
            "type": "array", "minItems": minimum,
            "maxItems": maximum, "items": item,
        }

    evidence = array(
        {"type": "string", "enum": evidence_ids}, 12, minimum=1,
    )
    evidence["uniqueItems"] = True
    target_ids = array(
        {"type": "string", "enum": fact_ids or ["__no_fact__"]},
        8, minimum=1,
    )
    target_ids["uniqueItems"] = True
    scalar_values = list(get_args(ScalarFacet))
    collection_values = list(get_args(CollectionFacet))
    human_scalars = {"accountable_owner", "execution_owner"}
    human_collections = {
        "participants", "reviewers", "approvers", "delivery_recipients",
    }
    def addition(fields: list[str], values: dict[str, Any]) -> dict[str, Any]:
        return obj({
            "field": {"type": "string", "enum": fields},
            "value": values, "evidence_message_ids": evidence,
        })

    text_value = {"type": "string", "minLength": 1, "maxLength": 720}
    member_value = {"type": "string", "enum": member_refs}
    scalar_variants = [addition(
        sorted(set(scalar_values) - human_scalars), text_value,
    )]
    collection_variants = [addition(
        sorted(set(collection_values) - human_collections), text_value,
    )]
    if member_refs:
        scalar_variants.append(addition(sorted(human_scalars), member_value))
        collection_variants.append(addition(
            sorted(human_collections), member_value,
        ))
    scalar_set = {"anyOf": scalar_variants}
    collection_addition = {"anyOf": collection_variants}
    removal = lambda fields: obj({
        "field": {"type": "string", "enum": fields},
        "target_fact_ids": target_ids,
        "evidence_message_ids": evidence,
    })
    contracts = []
    for index in delta_indexes:
        contract = obj({
            "delta_index": {"type": "integer", "const": index},
            "boundary": {"type": "string", "const": boundaries[index]},
            "scalar_sets": array(scalar_set, 16),
            "scalar_removals": array(removal(scalar_values), 8),
            "collection_additions": array(collection_addition, 48),
            "collection_removals": array(removal(collection_values), 24),
        })
        contracts.append(contract)
    contract_item = (
        contracts[0] if len(contracts) == 1 else {"anyOf": contracts}
    )
    return obj({
        "contracts": {
            "type": "array", "minItems": len(delta_indexes),
            "maxItems": len(delta_indexes), "items": contract_item,
        },
    })


__all__ = [
    "CompiledTaskContract", "ContractCollectionAddition",
    "ContractCollectionRemoval", "ContractScalarRemoval", "ContractScalarSet",
    "TaskContractCompilation", "task_contract_output_schema",
]
