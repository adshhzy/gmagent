from __future__ import annotations

"""Mechanical V2-to-legacy projection for existing reducers and APIs."""

from .task_contract_schema import (
    CanonicalTaskContract,
    CompiledTaskContract,
    GroundedContractValue,
    TaskContractCompilation,
)
from .task_contract_v2_schema import TaskContractCompilationV2


def project_v2_compilation(
    compilation: TaskContractCompilationV2,
) -> TaskContractCompilation:
    """Project orthogonal timing dimensions without reading natural language."""

    return TaskContractCompilation(contracts=tuple(
        CompiledTaskContract(
            delta_index=item.delta_index,
            boundary=item.boundary,
            canonical=CanonicalTaskContract(
                title=item.canonical.title,
                deliverable=item.canonical.deliverable,
                accountable_owner=item.canonical.accountable_owner,
                execution_owner=item.canonical.execution_owner,
                deadline=item.canonical.deadline,
                participants=item.canonical.participants,
                constraints=tuple(
                    _value(requirement.statement, requirement.evidence_message_ids)
                    for requirement in item.canonical.requirements
                    if requirement.applies_at in {"execution", "continuous"}
                ),
                dependencies=tuple(
                    _value(prerequisite.condition, prerequisite.evidence_message_ids)
                    for prerequisite in item.canonical.prerequisites
                ),
                risks=tuple(
                    _value(risk.scenario, risk.evidence_message_ids)
                    for risk in item.canonical.risks
                ),
                acceptance_criteria=tuple(
                    _value(requirement.statement, requirement.evidence_message_ids)
                    for requirement in item.canonical.requirements
                    if requirement.applies_at == "completion"
                ),
            ),
            scalar_removals=item.scalar_removals,
            collection_removals=item.collection_removals,
        )
        for item in compilation.contracts
    ))


def _value(
    value: str,
    evidence_message_ids: tuple[str, ...],
) -> GroundedContractValue:
    return GroundedContractValue(
        value=value,
        evidence_message_ids=evidence_message_ids,
    )


__all__ = ["project_v2_compilation"]
