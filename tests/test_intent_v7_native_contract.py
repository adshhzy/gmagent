from __future__ import annotations

import ast
import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest
from jsonschema import Draft202012Validator
from pydantic import ValidationError

from gmagent.domain_contracts.task_contract_v7_operations import (
    NativeTaskContractCompilation,
)
from gmagent.engine import active_intent_pipeline_version
from gmagent.intent_v65.semantic_wire_projection_v69 import (
    project_sparse_observation,
)
from gmagent.intent_v7.legacy_view import (
    attach_native_contract_and_legacy_view,
)
from gmagent.intent_v7.batch_schedule import schedule_native_contract_batch
from gmagent.intent_v7.enrichment import (
    enrich_native_task_contract_v7,
    persist_native_contract_effect_v7,
)
from gmagent.intent_v7.prompt import NATIVE_TASK_CONTRACT_V7_INSTRUCTIONS
from gmagent.intent_v7.provider_contract import (
    ProviderTaskContractCompilationV7,
)
from gmagent.intent_v7.reducer import (
    NativeTaskContractState,
    reduce_native_contract,
    verify_native_reducer_replay,
)
from gmagent.intent_v7.trigger import select_native_contract_updates
from gmagent.runtime.state_store import RuntimeStateStore


def _compilation(operations: list[dict], *, boundary: str = "create"):
    grouped = {
        "facts": [],
        "supersede_facts": [],
        "remove_facts": [],
    }
    for operation in operations:
        verb = operation["operation"]
        if verb in {"set", "add"}:
            grouped["facts"].append(operation["fact"])
        elif verb == "supersede":
            grouped["supersede_facts"].append(operation)
        else:
            grouped["remove_facts"].append(operation)
    return NativeTaskContractCompilation.model_validate({
        "contracts": [{
            "delta_index": 0,
            "boundary": boundary,
            **grouped,
        }],
    })


def _observation():
    return project_sparse_observation({
        "message_index": 0,
        "message_acts": [{
            "act_type": "request",
            "semantic_kind": "durable_work",
            "requested_service": "work_execution",
            "durability": "durable",
        }],
        "task_deltas": [{
            "event_type": "create",
            "link_type": "new_intent",
            "link_id": None,
            "parent": None,
            "task_kind": "document_generation",
            "required_capabilities": ["report_generation"],
            "formation_signal": "task_proposed",
            "execution_commitment": "request_only",
            "commitment_evidence": ["none"],
            "delivery_coverage": "uncovered",
            "field_ops": [
                {
                    "field": "title",
                    "operation": "set",
                    "value": "旧标题",
                    "evidence_message_ids": ["m1"],
                },
                {
                    "field": "constraints",
                    "operation": "add",
                    "value": "旧 Observer 分类不应保留",
                    "evidence_message_ids": ["m1"],
                },
            ],
            "user_execution_plan": None,
            "prior_evidence_message_ids": [],
            "confidence": 0.9,
            "intent_key": "report",
        }],
        "context_links": [],
    }, {
        "messages": [{"message_id": "m1"}],
        "work_items": [],
    })


def _existing_update_observation(
    message_id: str,
    *,
    with_fields: bool = True,
    requested_service: str = "none",
    confirmed: bool = False,
):
    base = _observation()
    delta = base.task_deltas[0]
    operations = (
        [delta.field_ops[0].model_copy(update={
            "value": f"更新-{message_id}",
            "evidence_message_ids": [message_id],
        })]
        if with_fields else []
    )
    commitment = ("explicit_start_request",) if confirmed else ("none",)
    updated_delta = delta.model_copy(update={
        "event_type": "update",
        "link_type": "candidate",
        "link_id": "c1",
        "work_relation": "same_work",
        "formation_signal": "task_confirmed" if confirmed else "task_proposed",
        "commitment_evidence": commitment,
        "field_ops": operations,
    })
    acts = tuple(
        act.model_copy(update={"requested_service": requested_service})
        for act in base.message_acts
    )
    return base.model_copy(update={
        "message_id": message_id,
        "message_acts": acts,
        "task_deltas": (updated_delta,),
    })


def test_v7_schema_is_closed_and_fact_kind_is_discriminated() -> None:
    schema = NativeTaskContractCompilation.model_json_schema()
    Draft202012Validator.check_schema(schema)
    assert schema["additionalProperties"] is False
    delta_schema = schema["$defs"]["NativeTaskContractDelta"]
    fact_union = delta_schema["properties"]["facts"]["items"]
    assert "oneOf" in fact_union
    assert fact_union["discriminator"]["propertyName"] == "kind"
    assert "add_facts" not in delta_schema["properties"]

    with pytest.raises(ValidationError):
        NativeTaskContractCompilation.model_validate({"contracts": [{
            "delta_index": 0,
            "boundary": "create",
            "facts": [{
                "kind": "requirement",
                "value": "法务批准后才能外发",
                "applies_at": "completion",
                "needed_before": "completion",
                "evidence_message_ids": ["m1"],
            }],
        }]})


def test_provider_shape_injects_boundary_and_has_unique_scalar_slots() -> None:
    provider = ProviderTaskContractCompilationV7.model_validate({
        "contracts": [{
            "delta_index": 0,
            "scalar_facts": {
                "title": {"value": "发布检查", "evidence_message_ids": ["m1"]},
                "deadline": {"value": "周五", "evidence_message_ids": ["m1"]},
            },
            "facts": [{
                "kind": "risk", "value": "供应商可能延期",
                "evidence_message_ids": ["m1"],
            }],
            "supersede_facts": [],
            "remove_facts": [],
        }],
    })
    domain = provider.to_domain({0: "create"})
    assert domain.contracts[0].boundary == "create"
    assert [fact.kind for fact in domain.contracts[0].facts] == [
        "title", "deadline", "risk",
    ]
    schema = ProviderTaskContractCompilationV7.model_json_schema()
    delta = schema["$defs"]["ProviderTaskContractDeltaV7"]
    assert "boundary" not in delta["properties"]
    scalar = schema["$defs"]["ProviderScalarFactsV7"]
    assert "deliverable" not in scalar["properties"]


def test_multiple_native_deliverables_project_to_one_legacy_value() -> None:
    observation = _observation()
    compilation = _compilation([
        {"operation": "set", "fact": {
            "kind": "title", "value": "交付包",
            "evidence_message_ids": ["m1"],
        }},
        {"operation": "add", "fact": {
            "kind": "deliverable", "value": "Word 报告",
            "evidence_message_ids": ["m1"],
        }},
        {"operation": "add", "fact": {
            "kind": "deliverable", "value": "Excel 清单",
            "evidence_message_ids": ["m1"],
        }},
    ])
    state = reduce_native_contract(
        None, compilation.contracts[0], work_ref="intent:package",
    )
    enriched = attach_native_contract_and_legacy_view(
        observation, contracts=list(compilation.contracts),
        before_states={0: None}, after_states={0: state},
    )
    deliverables = [
        op.value for op in enriched.task_deltas[0].field_ops
        if op.field == "deliverable"
    ]
    assert deliverables == ["Word 报告；Excel 清单"]


def test_v7_reducer_applies_llm_reclassification_without_legacy_merge() -> None:
    initial = _compilation([
        {
            "operation": "set",
            "fact": {
                "kind": "title", "value": "发布方案",
                "evidence_message_ids": ["m1"],
            },
        },
        {
            "operation": "add",
            "fact": {
                "kind": "requirement",
                "value": "法务批准后才能外发",
                "applies_at": "completion",
                "evidence_message_ids": ["m1"],
            },
        },
    ]).contracts[0]
    state = reduce_native_contract(None, initial, work_ref="task:t1")
    old = next(item for item in state.active_facts() if item.fact.kind == "requirement")
    revision = _compilation([{
        "operation": "supersede",
        "target_fact_id": old.id,
        "fact": {
            "kind": "prerequisite",
            "value": "取得法务批准",
            "needed_before": "completion",
            "evidence_message_ids": ["m2"],
        },
    }], boundary="material_update").contracts[0]
    updated = reduce_native_contract(state, revision, work_ref="task:t1")

    assert [item.fact.kind for item in updated.active_facts()] == [
        "title", "prerequisite",
    ]
    assert old.id not in {item.id for item in updated.active_facts()}
    assert verify_native_reducer_replay(
        state, revision, work_ref="task:t1",
    )["deterministic"] is True


def test_legacy_view_is_one_way_and_replaces_observer_fact_ops() -> None:
    observation = _observation()
    compilation = _compilation([
        {
            "operation": "set",
            "fact": {
                "kind": "title", "value": "发布报告",
                "evidence_message_ids": ["m1"],
            },
        },
        {
            "operation": "add",
            "fact": {
                "kind": "prerequisite",
                "value": "取得法务批准",
                "needed_before": "completion",
                "evidence_message_ids": ["m1"],
            },
        },
    ])
    state = reduce_native_contract(
        None, compilation.contracts[0], work_ref="intent:report",
    )
    enriched = attach_native_contract_and_legacy_view(
        observation,
        contracts=list(compilation.contracts),
        before_states={0: None},
        after_states={0: state},
    )

    operations = enriched.task_deltas[0].field_ops
    assert [(item.field, item.value) for item in operations] == [
        ("title", "发布报告"),
        ("dependency", "取得法务批准"),
    ]
    assert "旧 Observer 分类不应保留" not in {
        str(item.value) for item in operations
    }
    assert enriched.native_task_contracts == compilation.contracts
    assert [item.fact.kind for item in state.active_facts()] == [
        "title", "prerequisite",
    ]


def test_runtime_store_round_trips_native_state_and_aliases() -> None:
    store = RuntimeStateStore()
    store.native_task_contracts["candidate:c1"] = NativeTaskContractState(
        work_ref="candidate:c1"
    ).model_dump(mode="json")
    store.native_task_contract_aliases["intent:x"] = "candidate:c1"
    restored = RuntimeStateStore()
    restored.restore(store.snapshot())
    assert restored.native_task_contracts == store.native_task_contracts
    assert restored.native_task_contract_aliases == store.native_task_contract_aliases


def test_v71_trigger_skips_control_only_update_when_native_state_exists() -> None:
    observation = _existing_update_observation(
        "m-confirm", with_fields=False, confirmed=True,
    )
    state = NativeTaskContractState(work_ref="candidate:c1")
    selection = select_native_contract_updates(
        observation,
        message_id="m-confirm",
        attempted_boundaries=set(),
        native_states={"candidate:c1": state.model_dump(mode="json")},
        native_aliases={},
    )
    assert selection.compile_indexes == ()
    assert selection.control_only_indexes == (0,)


def test_v71_trigger_bootstraps_migrated_work_at_action_boundary() -> None:
    observation = _existing_update_observation(
        "m-confirm", with_fields=False, confirmed=True,
    )
    selection = select_native_contract_updates(
        observation,
        message_id="m-confirm",
        attempted_boundaries=set(),
        native_states={},
        native_aliases={},
    )
    assert selection.compile_indexes == (0,)
    assert selection.control_only_indexes == ()


def test_v71_batch_schedule_coalesces_only_safe_same_work_updates() -> None:
    def item(message_id: str, service: str = "work_change") -> SimpleNamespace:
        return SimpleNamespace(
            observation=_existing_update_observation(
                message_id, requested_service=service,
            ),
            route=SimpleNamespace(needs_provider=True),
            meta={},
        )

    first, second, last = item("m1"), item("m2"), item("m3")
    schedule = schedule_native_contract_batch([first, second, last])
    assert schedule == {
        "strategy": "typed_same_work_tail_coalescing_v7.1",
        "deferred_delta_count": 2,
        "affected_item_count": 2,
    }
    assert first.meta["native_contract_deferred_delta_indexes"] == [0]
    assert second.meta["native_contract_deferred_delta_indexes"] == [0]
    assert "native_contract_deferred_delta_indexes" not in last.meta

    question, tail = item("q1", "information"), item("q2")
    schedule = schedule_native_contract_batch([question, tail])
    assert schedule["deferred_delta_count"] == 0
    assert "native_contract_deferred_delta_indexes" not in question.meta

    def repeated_create(
        service: str,
        *,
        confirmed: bool = False,
    ) -> SimpleNamespace:
        observation = _observation()
        acts = tuple(
            act.model_copy(update={"requested_service": service})
            for act in observation.message_acts
        )
        delta = observation.task_deltas[0].model_copy(update={
            "formation_signal": (
                "task_confirmed" if confirmed else "task_proposed"
            ),
            "commitment_evidence": (
                ("explicit_start_request",) if confirmed else ("none",)
            ),
        })
        return SimpleNamespace(
            observation=observation.model_copy(update={
                "message_acts": acts, "task_deltas": (delta,),
            }),
            route=SimpleNamespace(needs_provider=True),
            meta={},
        )

    first = repeated_create("work_execution")
    middle = repeated_create("work_change")
    final = repeated_create("work_execution", confirmed=True)
    schedule = schedule_native_contract_batch([first, middle, final])
    assert schedule["deferred_delta_count"] == 1
    assert middle.meta["native_contract_deferred_delta_indexes"] == [0]
    assert "native_contract_deferred_delta_indexes" not in first.meta


def test_v71_deferred_delta_cannot_leak_observer_facts() -> None:
    meta: dict = {}
    observation = _existing_update_observation("m1")
    state = NativeTaskContractState(work_ref="candidate:c1")
    result = asyncio.run(enrich_native_task_contract_v7(
        message=SimpleNamespace(id="m1", author="张三", text="补充一个要求"),
        observation=observation,
        meta=meta,
        needs_provider=True,
        recent_messages=[{
            "id": "m1", "author": "张三", "text": "补充一个要求",
        }],
        work_items=[],
        group_members=[],
        attempted_boundaries=set(),
        native_states={"candidate:c1": state.model_dump(mode="json")},
        native_aliases={},
        model="unused",
        deferred_delta_indexes={0},
    ))
    delta = result.observation.task_deltas[0]
    assert delta.field_ops == []
    assert delta.task_fact_authority == "native_v7"
    assert meta["task_contract_compiler_skip_reason"] == (
        "coalesced_into_later_batch_update"
    )


def test_v7_enrichment_persists_only_native_llm_output(monkeypatch) -> None:
    compilation = _compilation([
        {
            "operation": "set",
            "fact": {
                "kind": "title", "value": "V7 报告",
                "evidence_message_ids": ["m1"],
            },
        },
        {
            "operation": "add",
            "fact": {
                "kind": "risk",
                "value": "上游接口可能延期",
                "evidence_message_ids": ["m1"],
            },
        },
    ])

    async def fake_compile(*_args, **_kwargs):
        return compilation, {
            "provider": "fake",
            "model": "fake-v7",
            "latency_ms": 3,
            "attempt_count": 1,
            "attempts": [{"attempt": 1, "status": "succeeded"}],
            "usage": {},
        }

    monkeypatch.setattr(
        "gmagent.intent_v7.enrichment.compile_native_task_contracts_v7",
        fake_compile,
    )
    observation = _observation()
    meta: dict = {}
    result = asyncio.run(enrich_native_task_contract_v7(
        message=SimpleNamespace(id="m1", author="张三", text="请做一份报告"),
        observation=observation,
        meta=meta,
        needs_provider=True,
        recent_messages=[{
            "id": "m1", "author": "张三", "text": "请做一份报告",
        }],
        work_items=[],
        group_members=[],
        attempted_boundaries=set(),
        native_states={},
        native_aliases={},
        model="fake-v7",
    ))
    assert result.observation.task_deltas[0].task_fact_authority == "native_v7"
    assert {(item.field, item.value) for item in result.observation.task_deltas[0].field_ops} == {
        ("title", "V7 报告"), ("risk", "上游接口可能延期"),
    }
    assert meta["semantic_postprocess_mutation_count"] == 0
    assert meta["task_contract_state_authority"] == "llm_native_v7"

    store = RuntimeStateStore()
    commit = persist_native_contract_effect_v7(
        store,
        result,
        [{"candidate_id": "c1", "event_index": 0}],
    )
    state = NativeTaskContractState.model_validate(
        store.native_task_contracts["candidate:c1"]
    )
    assert [item.fact.kind for item in state.active_facts()] == ["title", "risk"]
    assert commit["semantic_postprocess_mutation_count"] == 0


def test_v7_compiler_failure_never_falls_back_to_observer_fields(monkeypatch) -> None:
    async def fail(*_args, **_kwargs):
        raise ValueError("provider output invalid")

    monkeypatch.setattr(
        "gmagent.intent_v7.enrichment.compile_native_task_contracts_v7", fail,
    )
    meta: dict = {}
    result = asyncio.run(enrich_native_task_contract_v7(
        message=SimpleNamespace(id="m1", author="张三", text="请做报告"),
        observation=_observation(),
        meta=meta,
        needs_provider=True,
        recent_messages=[{"id": "m1", "author": "张三", "text": "请做报告"}],
        work_items=[],
        group_members=[],
        attempted_boundaries=set(),
        native_states={},
        native_aliases={},
        model="fake-v7",
    ))
    assert result.observation.task_deltas[0].field_ops == []
    assert result.observation.task_deltas[0].task_fact_authority == "native_v7"
    assert meta["legacy_contract_fallback_used"] is False


def test_v7_is_default_and_physically_does_not_import_old_intent_versions(
    monkeypatch,
) -> None:
    monkeypatch.delenv("GM_AGENT_INTENT_PIPELINE_VERSION", raising=False)
    assert active_intent_pipeline_version() == "7.0"
    root = Path(__file__).resolve().parents[1] / "gmagent" / "intent_v7"
    violations: list[str] = []
    for path in root.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                module = node.module or ""
                if "intent_v65" in module or module.startswith("gmagent.legacy"):
                    violations.append(f"{path.name}:{node.lineno}:{module}")
    assert violations == []
    assert "current_contracts.values" not in NATIVE_TASK_CONTRACT_V7_INSTRUCTIONS
    assert "保持原 value" not in NATIVE_TASK_CONTRACT_V7_INSTRUCTIONS
