from __future__ import annotations

"""Version-isolated task-contract compiler selection and rollback seam."""

import os
from dataclasses import dataclass
from typing import Any

from .task_contract_compiler import compile_task_contracts
from .task_contract_schema import TaskContractCompilation
from .task_contract_v2_compiler import compile_task_contracts_v2
from .task_contract_v2_projection import project_v2_compilation


@dataclass(frozen=True)
class RuntimeTaskContractCompilation:
    projected: TaskContractCompilation
    observed: dict[str, Any]
    meta: dict[str, Any]
    ontology_version: str
    reconciles_legacy_contract_collections: bool


def configured_task_contract_version() -> str:
    value = os.getenv("GM_AGENT_TASK_CONTRACT_VERSION", "v1").strip().casefold()
    return value if value in {"v1", "v2"} else "v1"


async def compile_runtime_task_contract(
    payload: dict[str, Any],
    **kwargs: Any,
) -> RuntimeTaskContractCompilation:
    version = configured_task_contract_version()
    if version == "v2":
        result, meta = await compile_task_contracts_v2(payload, **kwargs)
        return RuntimeTaskContractCompilation(
            projected=project_v2_compilation(result),
            observed=result.model_dump(mode="json"),
            meta=meta,
            ontology_version="2",
            reconciles_legacy_contract_collections=True,
        )
    result, meta = await compile_task_contracts(payload, **kwargs)
    return RuntimeTaskContractCompilation(
        projected=result,
        observed=result.model_dump(mode="json"),
        meta=meta,
        ontology_version="1",
        reconciles_legacy_contract_collections=False,
    )


__all__ = [
    "RuntimeTaskContractCompilation", "compile_runtime_task_contract",
    "configured_task_contract_version",
]
