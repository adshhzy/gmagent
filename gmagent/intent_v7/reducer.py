from __future__ import annotations

"""Pure reducer for model-authored V7 contract operations."""

import hashlib
import json
from copy import deepcopy
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from ..domain_contracts.task_contract_v7 import NativeTaskFact
from ..domain_contracts.task_contract_v7_operations import NativeTaskContractDelta


class NativeContractReductionError(ValueError):
    """A typed operation cannot be applied to its exact referenced state."""


class StoredNativeFact(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    fact: NativeTaskFact
    active: bool = True
    created_revision: int = Field(ge=1)
    retired_revision: int | None = Field(default=None, ge=1)
    superseded_by: str | None = None


class NativeTaskContractState(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: str = "7.0"
    work_ref: str
    revision: int = Field(default=0, ge=0)
    facts: list[StoredNativeFact] = Field(default_factory=list)
    applied_operation_ids: list[str] = Field(default_factory=list)
    audit_log: list[dict[str, Any]] = Field(default_factory=list)

    def stable_hash(self) -> str:
        encoded = json.dumps(
            self.model_dump(mode="json"),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()

    def active_facts(self) -> list[StoredNativeFact]:
        return [item for item in self.facts if item.active]


def reduce_native_contract(
    state: NativeTaskContractState | dict[str, Any] | None,
    delta: NativeTaskContractDelta,
    *,
    work_ref: str,
) -> NativeTaskContractState:
    """Apply explicit operations without interpreting natural language."""

    current = (
        NativeTaskContractState(work_ref=work_ref)
        if state is None
        else NativeTaskContractState.model_validate(
            state.model_dump(mode="json")
            if isinstance(state, NativeTaskContractState)
            else state
        )
    ).model_copy(deep=True)
    if current.work_ref != work_ref:
        current.work_ref = work_ref

    next_revision = current.revision + 1
    changed = False
    operations = delta.iter_operations()
    for index, operation in enumerate(operations):
        operation_id = _operation_id(work_ref, delta, index)
        if operation_id in current.applied_operation_ids:
            continue
        before = _active_dump(current)
        if operation.operation == "remove":
            _retire(current, operation.target_fact_id, next_revision)
        elif operation.operation == "supersede":
            target = _retire(current, operation.target_fact_id, next_revision)
            replacement = _append_fact(
                current, operation.fact, operation_id, next_revision,
            )
            target.superseded_by = replacement.id
        elif operation.operation == "set":
            for item in current.active_facts():
                if item.fact.kind == operation.fact.kind:
                    item.active = False
                    item.retired_revision = next_revision
            _append_fact(current, operation.fact, operation_id, next_revision)
        else:
            _append_fact(current, operation.fact, operation_id, next_revision)
        current.applied_operation_ids.append(operation_id)
        after = _active_dump(current)
        current.audit_log.append({
            "operation_id": operation_id,
            "operation": operation.operation,
            "target_fact_id": getattr(operation, "target_fact_id", None),
            "before_active_fact_ids": [item["id"] for item in before],
            "after_active_fact_ids": [item["id"] for item in after],
        })
        changed = changed or before != after
    if changed:
        current.revision = next_revision
    return current


def verify_native_reducer_replay(
    state: NativeTaskContractState | dict[str, Any] | None,
    delta: NativeTaskContractDelta,
    *,
    work_ref: str,
) -> dict[str, Any]:
    first = reduce_native_contract(state, delta, work_ref=work_ref)
    second = reduce_native_contract(state, delta, work_ref=work_ref)
    return {
        "deterministic": first.stable_hash() == second.stable_hash(),
        "state_hash": first.stable_hash(),
        "revision": first.revision,
        "active_fact_count": len(first.active_facts()),
    }


def _append_fact(
    state: NativeTaskContractState,
    fact: NativeTaskFact,
    operation_id: str,
    revision: int,
) -> StoredNativeFact:
    encoded = json.dumps(
        fact.model_dump(mode="json"),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    fact_id = "v7fact_" + hashlib.sha256(
        f"{state.work_ref}:{operation_id}:{encoded}".encode("utf-8")
    ).hexdigest()[:20]
    stored = StoredNativeFact(
        id=fact_id,
        fact=fact,
        created_revision=revision,
    )
    state.facts.append(stored)
    return stored


def _retire(
    state: NativeTaskContractState,
    target_fact_id: str,
    revision: int,
) -> StoredNativeFact:
    target = next(
        (item for item in state.facts if item.id == target_fact_id and item.active),
        None,
    )
    if target is None:
        raise NativeContractReductionError(
            f"active target fact does not exist: {target_fact_id}"
        )
    target.active = False
    target.retired_revision = revision
    return target


def _operation_id(
    work_ref: str,
    delta: NativeTaskContractDelta,
    index: int,
) -> str:
    operation = delta.iter_operations()[index]
    encoded = json.dumps(
        {
            "work_ref": work_ref,
            "boundary": delta.boundary,
            "delta_index": delta.delta_index,
            "operation_index": index,
            "operation": operation.model_dump(mode="json"),
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return "v7op_" + hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:20]


def _active_dump(state: NativeTaskContractState) -> list[dict[str, Any]]:
    return [deepcopy(item.model_dump(mode="json")) for item in state.active_facts()]


__all__ = [
    "NativeContractReductionError", "NativeTaskContractState",
    "StoredNativeFact", "reduce_native_contract", "verify_native_reducer_replay",
]
