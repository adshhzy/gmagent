from __future__ import annotations

import ast
from pathlib import Path

from gmagent.domain_contracts import (
    UnifiedMessageObservation,
    UnifiedMessageObservationV6,
)
from gmagent.intent_v6 import contracts as v6_contracts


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


def test_split_orchestrators_remain_bounded() -> None:
    # This is a coarse architecture guard, not a style limit.  Crossing it
    # requires an explicit responsibility review instead of silently growing
    # another all-purpose Engine or Provider adapter.
    bounded = {
        ROOT / "gmagent" / "intent_application_service.py": 350,
        ROOT / "gmagent" / "application" / "action_orchestrator.py": 260,
        ROOT / "gmagent" / "intent_v6" / "provider_transport.py": 140,
        ROOT / "gmagent" / "intent_v6" / "pipeline.py": 330,
        ROOT / "gmagent" / "intent_v6" / "contracts.py": 300,
        ROOT / "gmagent" / "intent_v6" / "action_provider_schema.py": 130,
        ROOT / "gmagent" / "intent_v6" / "action_schema_scope.py": 90,
        ROOT / "gmagent" / "intent_v6" / "provider_schema.py": 45,
        ROOT / "gmagent" / "intent_v6" / "parser.py": 240,
        ROOT / "gmagent" / "intent_v6" / "recovery.py": 235,
        ROOT / "gmagent" / "intent_v6" / "transport_recovery.py": 110,
        ROOT / "gmagent" / "intent_v6" / "retry_guidance.py": 260,
        ROOT / "gmagent" / "intent_v6" / "contract_diagnostic.py": 70,
        ROOT / "gmagent" / "intent_v6" / "action_context.py": 300,
        ROOT / "gmagent" / "intent_v6" / "action_pipeline.py": 200,
        ROOT / "gmagent" / "intent_v6" / "action_deliberation.py": 175,
        ROOT / "gmagent" / "intent_v6" / "action_decision.py": 40,
        ROOT / "gmagent" / "intent_v6" / "action_arbiter.py": 210,
        ROOT / "gmagent" / "intent_v6" / "participation_policy_prompt.py": 120,
        ROOT / "gmagent" / "intent_v6" / "action_revision.py": 230,
        ROOT / "gmagent" / "intent_v6" / "action_revision_schema_scope.py": 80,
        ROOT / "gmagent" / "intent_v6" / "action_arbiter_review.py": 120,
        ROOT / "gmagent" / "intent_v6" / "action_arbiter_review_gate.py": 55,
        ROOT / "gmagent" / "intent_v6" / "action_arbiter_review_prompt.py": 35,
        ROOT / "gmagent" / "intent_v6" / "action_arbiter_review_contract.py": 65,
        ROOT / "gmagent" / "intent_v6" / "participation_lifecycle.py": 150,
        ROOT / "gmagent" / "intent_v6" / "action_envelope.py": 130,
        ROOT / "gmagent" / "intent_v6" / "action_wire_contract.py": 110,
        ROOT / "gmagent" / "intent_v6" / "action_coherence.py": 100,
        ROOT / "gmagent" / "intent_v6" / "action_effect_coherence.py": 40,
        ROOT / "gmagent" / "intent_v6" / "action_grounding.py": 90,
        ROOT / "gmagent" / "intent_v6" / "action_request_consistency.py": 50,
        ROOT / "gmagent" / "intent_v6" / "explicit_agent_service.py": 85,
        ROOT / "gmagent" / "intent_v6" / "ambiguous_reference_contract.py": 70,
        ROOT / "gmagent" / "intent_v6" / "execution_directive_review.py": 170,
        ROOT / "gmagent" / "intent_v6" / "execution_directive_review_gate.py": 45,
        ROOT / "gmagent" / "intent_v6" / "action_evidence.py": 40,
        ROOT / "gmagent" / "intent_v6" / "answer_grounding.py": 30,
        ROOT / "gmagent" / "intent_v6" / "action_idempotency.py": 80,
        ROOT / "gmagent" / "intent_v6" / "execution_idempotency.py": 40,
        ROOT / "gmagent" / "intent_v6" / "semantic_consistency.py": 72,
        ROOT / "gmagent" / "intent_v6" / "handoff_consistency.py": 35,
        ROOT / "gmagent" / "intent_v6" / "exclusive_change_facts.py": 60,
        ROOT / "gmagent" / "intent_v6" / "execution_directive_grounding.py": 35,
        ROOT / "gmagent" / "intent_v6" / "execution_obligation.py": 90,
        ROOT / "gmagent" / "intent_v6" / "deferred_effects.py": 60,
        ROOT / "gmagent" / "runtime" / "decision_projection.py": 220,
        ROOT / "gmagent" / "runtime" / "work_ref_projection.py": 40,
        ROOT / "gmagent" / "intent_v6" / "call_meta.py": 100,
        ROOT / "gmagent" / "intent_v6" / "call_aggregation.py": 70,
        ROOT / "gmagent" / "action_protocol" / "compiler.py": 140,
        ROOT / "gmagent" / "action_protocol" / "interaction_compiler.py": 140,
        ROOT / "gmagent" / "action_protocol" / "state_compiler.py": 180,
        ROOT / "gmagent" / "action_protocol" / "execution_compiler.py": 180,
        ROOT / "gmagent" / "evaluation_evidence.py": 80,
        ROOT / "gmagent" / "domain_contracts" / "work_lineage.py": 60,
        ROOT / "gmagent" / "runtime" / "agent_task_revision.py": 85,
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


def test_retired_multi_stage_review_chain_is_not_in_v6_mainline() -> None:
    retired = (
        "intervention_critic.py",
        "intervention_critic_prompt.py",
        "intervention_review_gate.py",
        "omission_review_gate.py",
        "omission_review_prompt.py",
        "participation_review.py",
        "review_gate.py",
    )
    assert [
        name
        for name in retired
        if (ROOT / "gmagent" / "intent_v6" / name).exists()
    ] == []
