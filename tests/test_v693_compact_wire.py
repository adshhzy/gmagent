from __future__ import annotations

import json

from gmagent.intent_v65.action_wire_codec_v693 import (
    compact_action_schema,
    decode_compact_action_output,
)
from gmagent.intent_v65.action_wire_v69 import (
    project_sparse_action,
    scoped_sparse_action_schema,
)
from gmagent.intent_v65.schema_validation import validate_schema_data
from gmagent.intent_v65.semantic_wire_codec_v693 import (
    compact_semantic_schema,
    decode_compact_semantic_output,
    parse_compact_semantic_output,
)
from gmagent.intent_v65.semantic_wire_v69 import (
    build_sparse_semantic_schema,
    parse_sparse_semantic_output,
)
from gmagent.intent_v65.semantic_wire_runtime import semantic_wire_runtime
from gmagent.intent_v65.wire_version import (
    action_wire_version,
    semantic_wire_version,
)


def _payload() -> dict:
    return {
        "messages": [{"message_id": "m1", "current_message": {"id": "m1"}}],
        "recent_messages": [], "formation_history": [],
        "work_items": [], "active_work_index": [],
    }


def _long_semantic() -> dict:
    return {"message_results": [{
        "message_index": 0,
        "message_acts": [{
            "act_type": "request", "semantic_kind": "durable_work",
            "requested_service": "work_execution", "durability": "durable",
        }],
        "task_deltas": [{
            "event_type": "create", "link_type": "new_intent", "link_id": None,
            "parent": None, "task_kind": "general",
            "required_capabilities": ["reporting"],
            "formation_signal": "task_confirmed",
            "execution_commitment": "approver_confirmation",
            "commitment_evidence": ["explicit_start_request"],
            "delivery_coverage": "uncovered",
            "field_ops": [{
                "field": "title", "operation": "set", "value": "整理发布清单",
            }],
            "user_execution_plan": None, "prior_evidence_message_ids": [],
            "confidence": 0.95, "intent_key": "release-checklist",
        }],
        "context_links": [],
    }]}


def _compact_semantic() -> dict:
    return {"r": [{
        "i": 0,
        "a": [{"t": "request", "k": "durable_work", "s": "work_execution", "u": "durable"}],
        "d": [{
            "ev": "create", "w": "new", "p": None,
            "k": "general", "c": ["reporting"], "f": "task_confirmed",
            "x": "approver_confirmation", "q": ["explicit_start_request"],
            "h": "uncovered",
            "o": [{"f": "title", "o": "set", "v": "整理发布清单"}],
            "g": None, "r": [], "n": 0.95, "y": "release-checklist",
        }],
        "l": [],
    }]}


def test_v693_is_opt_in_and_v611_is_the_typed_default(monkeypatch) -> None:
    monkeypatch.delenv("GM_AGENT_SEMANTIC_WIRE_VERSION", raising=False)
    monkeypatch.delenv("GM_AGENT_ACTION_WIRE_VERSION", raising=False)
    assert semantic_wire_version() == "6.11"
    assert action_wire_version() == "6.9"
    monkeypatch.setenv("GM_AGENT_SEMANTIC_WIRE_VERSION", "6.9.3")
    assert semantic_wire_version() == "6.9.3"
    monkeypatch.setenv("GM_AGENT_SEMANTIC_WIRE_VERSION", "6.9.2")
    monkeypatch.setenv("GM_AGENT_ACTION_WIRE_VERSION", "sparse")
    assert semantic_wire_version() == action_wire_version() == "6.9"


def test_compact_semantic_schema_and_projection_are_lossless() -> None:
    payload = _payload()
    domain_schema = build_sparse_semantic_schema(payload)
    schema = compact_semantic_schema(domain_schema)
    assert set(schema["properties"]) == set(schema["required"]) == {"r"}
    result = schema["properties"]["r"]["items"]
    assert set(result["properties"]) == {"i", "a", "d", "l"}
    validate_schema_data(_compact_semantic(), schema, error_prefix="v693")

    long_result = parse_sparse_semantic_output(
        json.dumps(_long_semantic()), payload, domain_schema,
    )
    compact_result = parse_compact_semantic_output(
        json.dumps(_compact_semantic()), payload, domain_schema,
    )
    assert compact_result.model_dump() == long_result.model_dump()
    assert decode_compact_semantic_output(_compact_semantic()) == _long_semantic()


def test_compact_semantic_wire_is_materially_smaller() -> None:
    long_size = len(json.dumps(_long_semantic(), ensure_ascii=False, separators=(",", ":")))
    compact_size = len(json.dumps(_compact_semantic(), ensure_ascii=False, separators=(",", ":")))
    assert compact_size / long_size < 0.62


def test_semantic_runtime_keeps_domain_and_provider_schemas_separate(monkeypatch) -> None:
    monkeypatch.setenv("GM_AGENT_SEMANTIC_WIRE_VERSION", "6.9.3")
    runtime = semantic_wire_runtime(_payload())
    assert runtime.version == "6.9.3"
    assert set(runtime.schema["properties"]) == {"r"}
    assert set((runtime.domain_schema or {})["properties"]) == {"message_results"}
    assert runtime.parse(json.dumps(_compact_semantic())).message_results[0].message_id == "m1"


def test_compact_work_identity_is_one_atomic_enum() -> None:
    payload = _payload()
    payload["work_items"] = [{
        "type": "candidate", "id": "candidate-1", "title": "发布检查",
    }]
    schema = compact_semantic_schema(build_sparse_semantic_schema(payload))
    observation = schema["properties"]["r"]["items"]
    delta = observation["properties"]["d"]["items"]
    assert delta["properties"]["w"]["enum"] == ["new", "candidate:candidate-1"]
    assert "lt" not in delta["properties"] and "id" not in delta["properties"]
    context = observation["properties"]["l"]["items"]
    assert context["properties"]["w"]["enum"] == ["candidate:candidate-1"]

    compact = _compact_semantic()
    compact["r"][0]["d"][0].update({
        "ev": "update", "w": "candidate:candidate-1",
    })
    expanded = decode_compact_semantic_output(compact)
    work = expanded["message_results"][0]["task_deltas"][0]
    assert (work["link_type"], work["link_id"]) == (
        "candidate", "candidate-1",
    )


def test_compact_action_schema_and_projection_are_lossless() -> None:
    payload = _payload()
    domain_semantic_schema = build_sparse_semantic_schema(payload)
    observation = parse_sparse_semantic_output(
        json.dumps(_long_semantic()), payload, domain_semantic_schema,
    ).message_results[0]
    action_context = {
        "group_directory": [{"id": "agent-1", "actor_type": "agent"}],
        "trusted_action_facts": {
            "explicit_agent_refs": ["agent-1"], "gm_explicitly_addressed": True,
        },
    }
    domain_schema = scoped_sparse_action_schema(observation, action_context)
    schema = compact_action_schema(domain_schema)
    long_action = {
        "participation": {
                "disposition": "silent", "basis": "no_added_value",
                "human_coverage": "none", "silence_risk": "none",
                "participation_window": "already_satisfied",
                "action_novelty": "duplicate",
                "interruption_cost": "low", "basis_summary": "已有明确执行者。",
        },
        "work_readiness": [{
            "source_delta_index": 0, "status": "ready",
            "collaboration_state": "executing", "gaps": [],
        }],
        "interaction": None, "execution": [],
    }
    compact_action = {
            "p": {"d": "silent", "b": "no_added_value", "h": "none", "w": "already_satisfied", "n": "duplicate", "s": "none", "c": "low", "r": "已有明确执行者。"},
        "w": [{"i": 0, "s": "ready", "c": "executing", "g": []}],
        "i": None, "e": [],
    }
    assert set(schema["properties"]) == {"p", "w", "i", "e"}
    validate_schema_data(compact_action, schema, error_prefix="v693_action")
    decoded = decode_compact_action_output(compact_action)
    assert decoded == long_action
    assert project_sparse_action(decoded, observation).model_dump() == (
        project_sparse_action(long_action, observation).model_dump()
    )
