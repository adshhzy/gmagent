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
        ROOT / "gmagent" / "intent_v65" / "provider_transport.py": 100,
        ROOT / "gmagent" / "intent_v65" / "semantic_wire_runtime.py": 90,
        ROOT / "gmagent" / "intent_v65" / "compact_wire_schema.py": 80,
        ROOT / "gmagent" / "intent_v65" / "semantic_wire_codec_v693.py": 170,
        ROOT / "gmagent" / "intent_v65" / "wire_json.py": 45,
        ROOT / "gmagent" / "intent_v65" / "action_audit_wire_v694.py": 45,
        ROOT / "gmagent" / "intent_v65" / "action_lifecycle_prompt.py": 45,
        ROOT / "gmagent" / "intent_v65" / "action_lifecycle_schema.py": 35,
        ROOT / "gmagent" / "intent_v65" / "action_lifecycle_interaction_scope.py": 25,
        ROOT / "gmagent" / "intent_v65" / "action_semantic_coverage_scope.py": 45,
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
        # N1.2: exactly three opt-in hook lines, no extra action-selection rules.
        ROOT / "gmagent" / "intent_v65" / "action_arbitration_gate.py": 103,
        ROOT / "gmagent" / "oneshot_entry" / "action_boundary.py": 40,
        ROOT / "gmagent" / "oneshot_entry" / "recovery.py": 40,
        ROOT / "gmagent" / "oneshot_entry" / "provider.py": 100,
        ROOT / "gmagent" / "intent_v65" / "action_ambiguous_execution_scope.py": 35,
        ROOT / "gmagent" / "intent_v65" / "action_noop_scope.py": 55,
        ROOT / "gmagent" / "intent_v65" / "action_human_coverage_scope.py": 50,
        ROOT / "gmagent" / "intent_v65" / "action_no_agent_scope.py": 50,
        # Shared N1.2 boundary: remove a silent-only affordance, never force speech.
        ROOT / "gmagent" / "intent_v65" / "action_schema_scope.py": 140,
        ROOT / "gmagent" / "intent_v65" / "action_revision_schema.py": 140,
        ROOT / "gmagent" / "intent_v65" / "action_revision_authorization.py": 60,
        ROOT / "gmagent" / "intent_v65" / "action_revision_suggestion.py": 80,
        ROOT / "gmagent" / "intent_v65" / "schema_validation.py": 40,
        ROOT / "gmagent" / "intent_v65" / "action_active_execution_consistency.py": 50,
        ROOT / "gmagent" / "intent_v65" / "active_execution_facts.py": 80,
        ROOT / "gmagent" / "intent_v65" / "action_active_update_scope.py": 90,
        ROOT / "gmagent" / "intent_v65" / "action_mixed_active_scope.py": 45,
        ROOT / "gmagent" / "intent_shared" / "directory_identity.py": 35,
        ROOT / "gmagent" / "intent_v65" / "action_schema_execution.py": 45,
        ROOT / "gmagent" / "intent_v65" / "action_retry_context.py": 110,
        ROOT / "gmagent" / "intent_v65" / "action_retry_schema.py": 80,
        ROOT / "gmagent" / "intent_v65" / "action_wire_normalizer.py": 55,
        ROOT / "gmagent" / "intent_v65" / "action_blocker_consistency.py": 35,
        ROOT / "gmagent" / "intent_v65" / "action_rejection_facts.py": 25,
        ROOT / "gmagent" / "intent_v65" / "action_start_consistency.py": 85,
        ROOT / "gmagent" / "intent_v65" / "action_timing_consistency.py": 140,
        ROOT / "gmagent" / "intent_v65" / "action_repeat_consistency.py": 70,
        ROOT / "gmagent" / "intent_v65" / "action_execution_coverage.py": 90,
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
    # Reviewed I1.1 bookkeeping already exceeded the old limits; I1.2 adds
    # narrow opt-in call hooks, not natural-language rules. Original limits
    # remain above for audit. See docs/I12_MODULE_BOUNDARY_REVIEW.md.
    reviewed_limits = {
        "application/execution_envelope.py": 113,
        "intent_v65/pipeline.py": 291,
        "runtime/agent_task_revision.py": 106,
        "intent_v65/action_arbitration_gate.py": 106,
        "intent_v65/action_revision_v65.py": 157,
        "intent_v65/action_schema_scope.py": 143,
        "action_protocol/compiler.py": 161,
        "lifecycle_contract/__init__.py": 20,
        "lifecycle_contract/facts.py": 95,
        "lifecycle_contract/observation.py": 60,
        "lifecycle_contract/prompt.py": 75,
        "lifecycle_contract/atomicity.py": 65,
        "dispatch_safety.py": 110,
        # I1.3: reviewed exact lifecycle identity hooks, not reply selection.
        # Original limits remain above. See docs/I13_MODULE_BOUNDARY_REVIEW.md.
        "intent_v65/answer_grounding.py": 46,
        "intent_v65/explicit_agent_service.py": 94,
        "intent_v65/action_history_retrieval.py": 40,
        "lifecycle_contract/facts_v13.py": 60,
        "lifecycle_contract/prompt_v13.py": 100,
        "lifecycle_contract/history_refs.py": 40,
        "lifecycle_contract/answer_scope.py": 60,
    }
    # I1.4: explicit responsibility review; retain old limits above for audit.
    reviewed_limits.update({
        "lifecycle_contract/prompt.py": 82,
        "lifecycle_contract/facts_v14.py": 40,
        "lifecycle_contract/prompt_v14.py": 40,
        "intent_v65/collaboration_contract_i14.py": 75,
        "intent_v65/action_start_policy.py": 50,
        "intent_v65/action_schema_scope.py": 152,
        "intent_v65/action_revision_schema.py": 160,
        "intent_v65/action_revision_affordances.py": 30,
        "intent_v65/action_approval_schema.py": 75,
        "domain_contracts/approval_interaction.py": 30,
        "llm_http_transport.py": 130,
        # I14r4: typed answer evidence, two schema hook lines; no text rules.
        "domain_contracts/answer_evidence.py": 30,
        "intent_v65/context_answer_contract.py": 85,
        "intent_v65/answer_grounding.py": 48,
        "lifecycle_contract/prompt.py": 84,
    })
    # I14r7: reviewed typed receipt permission only; no semantic classification.
    # See docs/v696-lifecycle-i14r7.md. Keep previous limits above for audit.
    reviewed_limits.update({
        "lifecycle_contract/facts.py": 99,
        "lifecycle_contract/receipt_contract.py": 55,
        "llm_http_pool.py": 135,
        "lifecycle_contract/receipt_v2.py": 45,
    })
    # I14r9: explicit small protocol hooks, not natural-language classifiers.
    # Original bounds/blobs retained; see docs/v696-lifecycle-i14r9.md.
    reviewed_limits.update({
        "action_protocol/compiler.py": 165,
        "application/execution_envelope.py": 117,
        "intent_v65/action_lifecycle_schema.py": 36,
        "intent_v65/action_schema_scope.py": 154,
        **{f"execution_control/{name}.py": limit for name, limit in {
            '__init__': 15, 'validation': 60, 'projection': 70, 'dispatcher': 60,
            'receipts': 35, 'prompt': 25}.items()},
    })
    # I16: reviewed provenance/scope hooks, not natural-language decision rules.
    # The paid campaign completed before this gate-only review was applied.
    # See docs/I16_MODULE_BOUNDARY_REVIEW.md; retain prior bounds above.
    reviewed_limits.update({
        "application/execution_envelope.py": 121,
        "lifecycle_contract/facts.py": 107,
        "lifecycle_contract/prompt.py": 85,
        # I17: versioned text-instruction wire/projection, no semantic repair.
        "lifecycle_contract/narrow.py": 65,
        "lifecycle_contract/instruction_context.py": 65,
        "lifecycle_contract/instruction_wire.py": 75,
        "intent_v65/semantic_wire_runtime.py": 95,  # I17 unsupported-wire guard only.
    })
    bounded.update({ROOT / "gmagent" / name: limit for name, limit in reviewed_limits.items()})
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
