from __future__ import annotations

"""Provider-neutral V7 contract call with no semantic post-repair."""

import json
from typing import Any

from ..domain_contracts.task_contract_v7_operations import (
    NativeTaskContractCompilation,
    NativeTaskContractDelta,
)
from ..openai_compatible_chat import normalize_json_output
from ..structured_llm import run_structured_skill
from .prompt import NATIVE_TASK_CONTRACT_V7_INSTRUCTIONS
from .provider_contract import ProviderTaskContractCompilationV7
from .validation import validate_native_contract_references


async def compile_native_task_contracts_v7(
    payload: dict[str, Any],
    *,
    delta_indexes: list[int],
    boundaries: dict[int, str],
    evidence_ids: list[str],
    fact_ids: list[str],
    fact_kinds: dict[str, str],
    member_refs: list[str],
    model: str,
    force_mock: bool,
) -> tuple[NativeTaskContractCompilation, dict[str, Any]]:
    schema = ProviderTaskContractCompilationV7.model_json_schema()

    def parse(raw: str) -> NativeTaskContractCompilation:
        # Transport normalization only removes code fences/tool wrappers. It
        # never adds, deletes, reclassifies or rewrites a semantic fact.
        data = json.loads(normalize_json_output(raw))
        provider_result = ProviderTaskContractCompilationV7.model_validate(data)
        indexes = [item.delta_index for item in provider_result.contracts]
        if indexes != delta_indexes:
            raise ValueError(
                f"native_v7_delta_coverage_mismatch:{indexes!r}!={delta_indexes!r}"
            )
        result = provider_result.to_domain(boundaries)
        validate_native_contract_references(
            result,
            evidence_ids=set(evidence_ids),
            fact_ids=set(fact_ids),
            fact_kinds=fact_kinds,
            member_refs=set(member_refs),
        )
        return result

    result, meta = await run_structured_skill(
        payload,
        instructions=NATIVE_TASK_CONTRACT_V7_INSTRUCTIONS,
        output_name="gm_agent_native_task_contract_v7",
        output_schema=schema,
        parse_output=parse,
        model=model,
        force_mock=force_mock,
        mock_factory=lambda _payload: NativeTaskContractCompilation(
            contracts=tuple(
                NativeTaskContractDelta(
                    delta_index=index,
                    boundary=boundaries[index],
                )
                for index in delta_indexes
            ),
        ),
        reasoning_effort="none",
        retry_limit=1,
        retry_structured_output=True,
        max_output_tokens=2600,
        tool_description=(
            "Emit evidence-grounded native V7 task fact operations."
        ),
    )
    meta.update({
        "task_contract_compiler_version": "7.0",
        "task_contract_runtime_release": "7.1",
        "task_contract_ontology_version": "7",
        "task_contract_state_authority": "llm_native_v7",
        "semantic_postprocess_mutation_count": 0,
        "task_contract_delta_count": len(delta_indexes),
        "prompt_budget": {
            "static_instruction_chars": len(
                NATIVE_TASK_CONTRACT_V7_INSTRUCTIONS
            ),
            "dynamic_payload_chars": len(json.dumps(
                payload, ensure_ascii=False, separators=(",", ":"),
            )),
            "output_token_budget": 2600,
        },
    })
    return result, meta

__all__ = ["compile_native_task_contracts_v7"]
