from __future__ import annotations

from gmagent.intent_v65.action_audit_wire_v694 import (
    audit_sparse_action_schema,
    materialize_action_audit,
)
from gmagent.intent_v65.action_wire_v69 import scoped_sparse_action_schema
from gmagent.intent_v65.contracts import SemanticObservation
from gmagent.intent_v65.schema_validation import validate_schema_data
from gmagent.intent_v65.wire_version import action_wire_version, semantic_wire_version


def test_v694_is_action_only_and_production_stays_v69(monkeypatch) -> None:
    monkeypatch.delenv("GM_AGENT_SEMANTIC_WIRE_VERSION", raising=False)
    monkeypatch.delenv("GM_AGENT_ACTION_WIRE_VERSION", raising=False)
    assert semantic_wire_version() == "6.11"
    assert action_wire_version() == "6.9"
    monkeypatch.setenv("GM_AGENT_SEMANTIC_WIRE_VERSION", "6.9.4")
    monkeypatch.setenv("GM_AGENT_ACTION_WIRE_VERSION", "6.9.4")
    assert semantic_wire_version() == "6.11"
    assert action_wire_version() == "6.9.4"


def test_action_audit_prose_is_deterministically_materialized() -> None:
    observation = SemanticObservation(message_id="m1")
    domain_schema = scoped_sparse_action_schema(observation, {})
    wire_schema = audit_sparse_action_schema(domain_schema)
    wire = {
        "participation": {
                "disposition": "silent", "basis": "no_added_value",
                "human_coverage": "covered_by_human", "silence_risk": "low",
                "participation_window": "already_satisfied",
                "action_novelty": "duplicate",
            "interruption_cost": "low", "basis_summary": None,
        },
        "work_readiness": [], "interaction": None, "execution": [],
    }
    validate_schema_data(wire, wire_schema, error_prefix="v694_action")
    expanded = materialize_action_audit(wire)
    validate_schema_data(expanded, domain_schema, error_prefix="v69_action")
    assert expanded["participation"]["basis_summary"] == (
        "no_added_value;covered_by_human;already_satisfied;duplicate;low;low"
    )
