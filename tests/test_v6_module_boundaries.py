from __future__ import annotations

import ast
from pathlib import Path

from gmagent.domain_contracts import (
    UnifiedMessageObservation,
    UnifiedMessageObservationV6,
)
from gmagent.intent_v6 import contracts as v6_contracts
from gmagent.intent_v65 import contracts as v65_contracts


ROOT = Path(__file__).resolve().parents[1]


def test_policy_and_runtime_do_not_import_an_intent_version() -> None:
    violations: list[str] = []
    for directory in (ROOT / "gmagent" / "action_protocol", ROOT / "gmagent" / "runtime"):
        for path in directory.rglob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                module = ""
                if isinstance(node, ast.ImportFrom):
                    module = node.module or ""
                elif isinstance(node, ast.Import):
                    module = ",".join(alias.name for alias in node.names)
                if "intent_v" in module:
                    violations.append(f"{path.relative_to(ROOT)}:{node.lineno}:{module}")
    assert violations == []


def test_v6_contract_module_is_a_compatibility_export() -> None:
    assert UnifiedMessageObservationV6 is UnifiedMessageObservation
    assert v6_contracts.UnifiedMessageObservationV6 is UnifiedMessageObservation
    assert v6_contracts.V6_INTENT_OUTPUT_SCHEMA is v65_contracts.V65_INTENT_OUTPUT_SCHEMA


def test_split_orchestrators_remain_bounded() -> None:
    # This is a coarse architecture guard, not a style limit.  Crossing it
    # requires an explicit responsibility review instead of silently growing
    # another all-purpose Engine or Provider adapter.
    bounded = {
        ROOT / "gmagent" / "intent_application_service.py": 350,
        ROOT / "gmagent" / "application" / "action_orchestrator.py": 260,
        ROOT / "gmagent" / "application" / "execution_state.py": 60,
        ROOT / "gmagent" / "application" / "execution_envelope.py": 110,
        ROOT / "gmagent" / "application" / "task_contract_enrichment.py": 150,
        ROOT / "gmagent" / "intent_v65" / "provider_transport.py": 100,
        ROOT / "gmagent" / "intent_v65" / "semantic_wire_runtime.py": 90,
        ROOT / "gmagent" / "intent_v65" / "semantic_wire_specs.py": 110,
        ROOT / "gmagent" / "intent_v65" / "semantic_wire_v611.py": 360,
        ROOT / "gmagent" / "intent_v65" / "semantic_wire_operations_v611.py": 45,
        ROOT / "gmagent" / "intent_v65" / "semantic_wire_context_v611.py": 60,
        ROOT / "gmagent" / "intent_v65" / "compact_wire_schema.py": 80,
        ROOT / "gmagent" / "intent_v65" / "semantic_wire_codec_v693.py": 170,
        ROOT / "gmagent" / "intent_v65" / "wire_json.py": 45,
        ROOT / "gmagent" / "intent_v65" / "action_audit_wire_v694.py": 45,
        ROOT / "gmagent" / "intent_v65" / "action_lifecycle_prompt.py": 45,
        ROOT / "gmagent" / "intent_v65" / "action_lifecycle_schema.py": 35,
        ROOT / "gmagent" / "intent_v65" / "execution_envelope_scope.py": 40,
        ROOT / "gmagent" / "intent_v65" / "semantic_work_ref_v693.py": 120,
        ROOT / "gmagent" / "intent_v65" / "action_wire_codec_v693.py": 100,
        ROOT / "gmagent" / "intent_v65" / "semantic_wire_v69.py": 150,
        ROOT / "gmagent" / "intent_v65" / "semantic_wire_schema_v69.py": 175,
        ROOT / "gmagent" / "intent_v65" / "semantic_wire_projection_v69.py": 130,
        ROOT / "gmagent" / "intent_v65" / "semantic_provider_payload_v692.py": 125,
        ROOT / "gmagent" / "intent_v65" / "observation_evidence.py": 75,
        ROOT / "gmagent" / "intent_v65" / "output_budget.py": 55,
        ROOT / "gmagent" / "intent_v65" / "action_wire_v69.py": 135,
        ROOT / "gmagent" / "intent_v65" / "action_provider_payload_v691.py": 125,
        ROOT / "gmagent" / "intent_v65" / "pipeline.py": 280,
        ROOT / "gmagent" / "intent_v65" / "contracts.py": 250,
        ROOT / "gmagent" / "intent_v65" / "action_provider_schema.py": 160,
        ROOT / "gmagent" / "intent_v65" / "action_interaction_schema.py": 40,
        ROOT / "gmagent" / "intent_v65" / "action_schema_access.py": 30,
        ROOT / "gmagent" / "intent_v65" / "action_arbitration_gate.py": 100,
        ROOT / "gmagent" / "intent_v65" / "action_ambiguous_execution_scope.py": 35,
        ROOT / "gmagent" / "intent_v65" / "action_schema_scope.py": 135,
        ROOT / "gmagent" / "intent_v65" / "action_suggestion_scope.py": 70,
        ROOT / "gmagent" / "intent_v65" / "action_revision_schema.py": 140,
        ROOT / "gmagent" / "intent_v65" / "action_revision_authorization.py": 60,
        ROOT / "gmagent" / "intent_v65" / "action_revision_suggestion.py": 80,
        ROOT / "gmagent" / "intent_v65" / "schema_validation.py": 40,
        ROOT / "gmagent" / "intent_v65" / "action_active_execution_consistency.py": 50,
        ROOT / "gmagent" / "intent_v65" / "active_execution_facts.py": 80,
        ROOT / "gmagent" / "intent_v65" / "action_active_update_scope.py": 20,
        ROOT / "gmagent" / "intent_shared" / "directory_identity.py": 35,
        ROOT / "gmagent" / "intent_shared" / "semantic_pipeline.py": 290,
        ROOT / "gmagent" / "intent_shared" / "pipeline_contracts.py": 40,
        ROOT / "gmagent" / "intent_shared" / "semantic_contracts.py": 35,
        ROOT / "gmagent" / "intent_v65" / "action_schema_execution.py": 45,
        ROOT / "gmagent" / "intent_v65" / "action_retry_context.py": 110,
        ROOT / "gmagent" / "intent_v65" / "action_retry_schema.py": 80,
        ROOT / "gmagent" / "intent_v65" / "action_wire_normalizer.py": 55,
        ROOT / "gmagent" / "intent_v65" / "action_rejection_facts.py": 25,
        ROOT / "gmagent" / "intent_v65" / "action_start_consistency.py": 85,
        ROOT / "gmagent" / "intent_v65" / "action_timing_consistency.py": 140,
        ROOT / "gmagent" / "intent_v65" / "action_repeat_consistency.py": 70,
        ROOT / "gmagent" / "intent_v65" / "action_execution_coverage.py": 90,
        ROOT / "gmagent" / "intent_v65" / "action_executor_facts.py": 75,
        ROOT / "gmagent" / "intent_v65" / "action_readiness_consistency.py": 40,
        ROOT / "gmagent" / "intent_v65" / "action_decision_validation.py": 60,
        ROOT / "gmagent" / "intent_v65" / "action_timing_schema.py": 60,
        ROOT / "gmagent" / "intent_v65" / "semantic_schema_scope.py": 80,
        ROOT / "gmagent" / "intent_v65" / "semantic_identity_schema.py": 50,
            ROOT / "gmagent" / "intent_v65" / "semantic_candidate_scope.py": 45,
            ROOT / "gmagent" / "intent_v65" / "semantic_context_link_schema.py": 60,
            ROOT / "gmagent" / "intent_v65" / "semantic_scenario_scope.py": 45,
            ROOT / "gmagent" / "intent_v65" / "semantic_session_schema.py": 45,
            ROOT / "gmagent" / "intent_v65" / "semantic_session_link_schema.py": 40,
        ROOT / "gmagent" / "intent_v65" / "semantic_identity_recovery.py": 90,
        ROOT / "gmagent" / "intent_v65" / "semantic_operation_schema.py": 40,
        ROOT / "gmagent" / "intent_v65" / "provider_schema.py": 45,
        ROOT / "gmagent" / "intent_v65" / "parser.py": 240,
        ROOT / "gmagent" / "intent_v65" / "recovery.py": 240,
        ROOT / "gmagent" / "intent_v65" / "transport_recovery.py": 110,
        ROOT / "gmagent" / "intent_v65" / "task_contract_compiler.py": 125,
        ROOT / "gmagent" / "intent_v65" / "task_contract_boundary.py": 90,
        ROOT / "gmagent" / "intent_v65" / "task_contract_context.py": 190,
        ROOT / "gmagent" / "intent_v65" / "task_contract_evidence.py": 170,
        ROOT / "gmagent" / "intent_v65" / "task_contract_projection.py": 140,
        ROOT / "gmagent" / "intent_v65" / "task_contract_schema.py": 215,
        ROOT / "gmagent" / "intent_v65" / "task_contract_runtime.py": 65,
        ROOT / "gmagent" / "intent_v65" / "task_contract_v2_compiler.py": 145,
        ROOT / "gmagent" / "intent_v65" / "task_contract_v2_projection.py": 75,
        ROOT / "gmagent" / "intent_v65" / "task_contract_v2_schema.py": 190,
        ROOT / "gmagent" / "intent_v65" / "task_contract_reconciliation.py": 90,
        ROOT / "gmagent" / "intent_v65" / "task_contract_operations.py": 70,
        ROOT / "gmagent" / "application" / "task_contract_tracking.py": 50,
        ROOT / "gmagent" / "application" / "action_context_builder.py": 100,
        ROOT / "gmagent" / "application" / "native_v7_contract_stage.py": 110,
        ROOT / "gmagent" / "domain_contracts" / "task_contract_v7.py": 250,
        ROOT / "gmagent" / "domain_contracts" / "task_contract_v7_operations.py": 140,
        ROOT / "gmagent" / "intent_v7" / "compiler.py": 160,
        ROOT / "gmagent" / "intent_v7" / "provider_contract.py": 130,
        ROOT / "gmagent" / "intent_v7" / "validation.py": 90,
        ROOT / "gmagent" / "intent_v7" / "context.py": 190,
        ROOT / "gmagent" / "intent_v7" / "enrichment.py": 260,
        ROOT / "gmagent" / "intent_v7" / "evidence.py": 140,
        ROOT / "gmagent" / "intent_v7" / "legacy_view.py": 180,
        ROOT / "gmagent" / "intent_v7" / "legacy_deliverable.py": 60,
        ROOT / "gmagent" / "intent_v7" / "reducer.py": 220,
        ROOT / "gmagent" / "intent_v7" / "unified_context.py": 210,
        ROOT / "gmagent" / "intent_v7" / "unified_contract.py": 150,
        ROOT / "gmagent" / "intent_v7" / "unified_commitment.py": 75,
        ROOT / "gmagent" / "intent_v7" / "unified_contract_projection.py": 70,
        ROOT / "gmagent" / "intent_v7" / "unified_facets.py": 55,
        ROOT / "gmagent" / "intent_v7" / "unified_schema.py": 255,
        ROOT / "gmagent" / "intent_v7" / "unified_schema_scope.py": 50,
        ROOT / "gmagent" / "intent_v7" / "unified_projection.py": 215,
        ROOT / "gmagent" / "intent_v7" / "unified_transport.py": 105,
        ROOT / "gmagent" / "intent_v7" / "unified_event_projection.py": 145,
        ROOT / "gmagent" / "intent_v7" / "unified_prompt.py": 140,
        ROOT / "gmagent" / "intent_v7" / "unified_provider.py": 100,
        ROOT / "gmagent" / "intent_v7" / "unified_recovery.py": 170,
        ROOT / "gmagent" / "intent_v7" / "unified_pipeline.py": 60,
        ROOT / "gmagent" / "intent_v7" / "embedded_contract.py": 100,
        ROOT / "gmagent" / "intent_v65" / "retry_guidance.py": 260,
        ROOT / "gmagent" / "intent_v65" / "contract_diagnostic.py": 70,
        ROOT / "gmagent" / "intent_v65" / "action_context.py": 240,
        ROOT / "gmagent" / "intent_v65" / "action_pipeline.py": 160,
        ROOT / "gmagent" / "intent_v65" / "action_deliberation.py": 120,
        ROOT / "gmagent" / "intent_v65" / "action_arbiter.py": 210,
        ROOT / "gmagent" / "intent_v65" / "action_payload_builder.py": 90,
        ROOT / "gmagent" / "intent_v65" / "collaboration_context.py": 180,
        ROOT / "gmagent" / "intent_v65" / "action_revision_v65.py": 150,
        ROOT / "gmagent" / "intent_v65" / "participation_lifecycle.py": 175,
        ROOT / "gmagent" / "intent_v65" / "participation_window_schema.py": 40,
        ROOT / "gmagent" / "intent_v65" / "action_envelope.py": 130,
        ROOT / "gmagent" / "intent_v65" / "action_wire_contract.py": 110,
        ROOT / "gmagent" / "intent_v65" / "action_coherence.py": 100,
        ROOT / "gmagent" / "intent_v65" / "action_effect_coherence.py": 40,
        ROOT / "gmagent" / "intent_v65" / "action_grounding.py": 130,
        ROOT / "gmagent" / "intent_v65" / "action_request_consistency.py": 20,
        ROOT / "gmagent" / "intent_v65" / "explicit_agent_service.py": 90,
        ROOT / "gmagent" / "intent_v65" / "ambiguous_reference_contract.py": 70,
        ROOT / "gmagent" / "intent_v65" / "action_evidence.py": 40,
        ROOT / "gmagent" / "intent_v65" / "answer_grounding.py": 35,
        ROOT / "gmagent" / "intent_v65" / "exclusive_change_facts.py": 50,
        ROOT / "gmagent" / "intent_v65" / "execution_obligation.py": 90,
        ROOT / "gmagent" / "intent_v65" / "deferred_effects.py": 60,
        ROOT / "gmagent" / "runtime" / "decision_projection.py": 250,
        ROOT / "gmagent" / "runtime" / "work_ref_projection.py": 40,
        ROOT / "gmagent" / "runtime" / "semantic_diagnostics.py": 60,
        ROOT / "gmagent" / "intent_v65" / "call_meta.py": 100,
        ROOT / "gmagent" / "intent_v65" / "call_aggregation.py": 70,
        ROOT / "gmagent" / "action_protocol" / "compiler.py": 150,
        ROOT / "gmagent" / "action_protocol" / "interaction_compiler.py": 140,
        ROOT / "gmagent" / "action_protocol" / "state_compiler.py": 180,
        ROOT / "gmagent" / "action_protocol" / "execution_compiler.py": 180,
        ROOT / "gmagent" / "action_protocol" / "validators" / "duplicate_execution.py": 60,
        ROOT / "gmagent" / "evaluation_evidence.py": 80,
        ROOT / "gmagent" / "domain_contracts" / "work_lineage.py": 60,
        ROOT / "gmagent" / "runtime" / "agent_task_revision.py": 85,
        ROOT / "gmagent" / "runtime" / "agent_task_lifecycle.py": 45,
    }
    actual = {
        str(path.relative_to(ROOT)): len(path.read_text(encoding="utf-8").splitlines())
        for path in bounded
    }
    assert {
        name: lines
        for name, lines in actual.items()
        if lines > bounded[ROOT / name]
    } == {}


def test_retired_multi_stage_review_chain_is_not_in_v65_mainline() -> None:
    retired = (
        "intervention_critic.py",
        "intervention_critic_prompt.py",
        "intervention_review_gate.py",
        "omission_review_gate.py",
        "omission_review_prompt.py",
        "participation_review.py",
        "review_gate.py",
        "action_arbiter_review.py",
        "execution_directive_review.py",
        "participation_policy_prompt.py",
        "semantic_consistency.py",
        "handoff_consistency.py",
        "action_idempotency.py",
        "execution_idempotency.py",
        "action_collaboration_schema.py",
        "action_conflict_schema.py",
        "action_intervention_history.py",
        "protected_change_policy.py",
        "action_cross_field_schema.py",
    )
    assert [
        name
        for name in retired
        if (ROOT / "gmagent" / "intent_v65" / name).exists()
    ] == []
