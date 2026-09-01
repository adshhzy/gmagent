from __future__ import annotations

import asyncio

import pytest
from jsonschema import Draft202012Validator
from pydantic import ValidationError

from gmagent.intent_v65.task_contract_v2_projection import project_v2_compilation
from gmagent.intent_v65.task_contract_v2_schema import (
    CanonicalTaskContractV2,
    CompiledTaskContractV2,
    GroundedPrerequisite,
    GroundedRequirement,
    GroundedRisk,
    TaskContractCompilationV2,
    task_contract_v2_output_schema,
)


def _canonical(**changes: object) -> CanonicalTaskContractV2:
    values: dict[str, object] = {
        "title": None,
        "deliverable": None,
        "accountable_owner": None,
        "execution_owner": None,
        "deadline": None,
        "participants": (),
        "requirements": (),
        "prerequisites": (),
        "risks": (),
    }
    values.update(changes)
    return CanonicalTaskContractV2(**values)


def test_v2_schema_is_valid_and_closes_all_objects() -> None:
    schema = task_contract_v2_output_schema(
        delta_indexes=[0],
        boundaries={0: "create"},
        evidence_ids=["m1"],
        member_refs=["u1"],
        execution_refs=["a1"],
        fact_ids=["f1"],
    )

    Draft202012Validator.check_schema(schema)
    canonical = schema["properties"]["contracts"]["items"]["properties"]["canonical"]
    assert canonical["additionalProperties"] is False
    assert canonical["properties"]["requirements"]["items"]["additionalProperties"] is False
    assert canonical["properties"]["prerequisites"]["items"]["additionalProperties"] is False
    assert canonical["properties"]["risks"]["items"]["additionalProperties"] is False
    assert canonical["properties"]["participants"]["items"]["properties"][
        "value"
    ]["enum"] == ["a1"]


def test_v2_contract_rejects_exact_fact_reuse_across_concepts() -> None:
    with pytest.raises(ValidationError, match="duplicate v2 contract fact"):
        _canonical(
            requirements=(GroundedRequirement(
                statement="法务确认后才能外发",
                applies_at="completion",
                evidence_message_ids=("m1",),
            ),),
            prerequisites=(GroundedPrerequisite(
                condition="法务确认后才能外发",
                needed_before="completion",
                evidence_message_ids=("m1",),
            ),),
        )


def test_v2_projection_is_only_a_typed_timing_mapping() -> None:
    compilation = TaskContractCompilationV2(contracts=(
        CompiledTaskContractV2(
            delta_index=0,
            boundary="create",
            canonical=_canonical(
                requirements=(
                    GroundedRequirement(
                        statement="处理时不得泄露客户信息",
                        applies_at="continuous",
                        evidence_message_ids=("m1",),
                    ),
                    GroundedRequirement(
                        statement="报告必须标注数据时间",
                        applies_at="completion",
                        evidence_message_ids=("m2",),
                    ),
                ),
                prerequisites=(GroundedPrerequisite(
                    condition="取得法务确认",
                    needed_before="completion",
                    evidence_message_ids=("m3",),
                ),),
                risks=(GroundedRisk(
                    scenario="区域价格可能不同",
                    evidence_message_ids=("m4",),
                ),),
            ),
            scalar_removals=(),
            collection_removals=(),
        ),
    ))

    projected = project_v2_compilation(compilation)
    canonical = projected.contracts[0].canonical
    assert [item.value for item in canonical.constraints] == [
        "处理时不得泄露客户信息",
    ]
    assert [item.value for item in canonical.acceptance_criteria] == [
        "报告必须标注数据时间",
    ]
    assert [item.value for item in canonical.dependencies] == ["取得法务确认"]
    assert [item.value for item in canonical.risks] == ["区域价格可能不同"]


def test_runtime_defaults_to_v1_and_selects_v2_only_by_flag(monkeypatch) -> None:
    from gmagent.intent_v65 import task_contract_runtime as runtime
    from gmagent.intent_v65.task_contract_schema import TaskContractCompilation

    calls: list[str] = []

    async def fake_v1(*_args, **_kwargs):
        calls.append("v1")
        return TaskContractCompilation(), {"source": "v1"}

    async def fake_v2(*_args, **_kwargs):
        calls.append("v2")
        return TaskContractCompilationV2(), {"source": "v2"}

    monkeypatch.setattr(runtime, "compile_task_contracts", fake_v1)
    monkeypatch.setattr(runtime, "compile_task_contracts_v2", fake_v2)

    monkeypatch.delenv("GM_AGENT_TASK_CONTRACT_VERSION", raising=False)
    v1 = asyncio.run(runtime.compile_runtime_task_contract({}))
    monkeypatch.setenv("GM_AGENT_TASK_CONTRACT_VERSION", "v2")
    v2 = asyncio.run(runtime.compile_runtime_task_contract({}))

    assert calls == ["v1", "v2"]
    assert v1.ontology_version == "1"
    assert v2.ontology_version == "2"
    assert v2.observed == {"contracts": []}
