from __future__ import annotations

"""Closed-world reference checks; never interprets or rewrites fact text."""

from ..domain_contracts.task_contract_v7_operations import (
    NativeTaskContractCompilation,
)


_DIRECTORY_KINDS = {
    "accountable_owner", "execution_owner", "participant", "reviewer",
    "approver", "delivery_recipient",
}
_SCALAR_KINDS = {
    "title", "objective", "accountable_owner",
    "execution_owner", "deadline", "priority",
}


def validate_native_contract_references(
    result: NativeTaskContractCompilation,
    *,
    evidence_ids: set[str],
    fact_ids: set[str],
    fact_kinds: dict[str, str],
    member_refs: set[str],
) -> None:
    for contract in result.contracts:
        direct_scalars = {
            fact.kind for fact in contract.facts if fact.kind in _SCALAR_KINDS
        }
        targeted: set[str] = set()
        for operation in contract.iter_operations():
            target = getattr(operation, "target_fact_id", None)
            if target and target not in fact_ids:
                raise ValueError(f"native_v7_unknown_target_fact:{target}")
            if target and target in targeted:
                raise ValueError(f"native_v7_target_used_twice:{target}")
            if target:
                targeted.add(target)
            target_kind = fact_kinds.get(target or "")
            if target_kind in _SCALAR_KINDS and operation.operation == "supersede":
                raise ValueError(
                    f"native_v7_scalar_must_use_scalar_facts:{target_kind}"
                )
            if target_kind in direct_scalars:
                raise ValueError(f"native_v7_duplicate_scalar_update:{target_kind}")
            fact = getattr(operation, "fact", None)
            cited = set(
                fact.evidence_message_ids
                if fact is not None else operation.evidence_message_ids
            )
            unknown = cited - evidence_ids
            if unknown:
                raise ValueError(
                    "native_v7_unknown_evidence:" + ",".join(sorted(unknown))
                )
            if (
                fact is not None
                and fact.kind in _DIRECTORY_KINDS
                and str(fact.value) not in member_refs
            ):
                raise ValueError(
                    f"native_v7_unknown_directory_ref:{fact.kind}:{fact.value}"
                )


__all__ = ["validate_native_contract_references"]
