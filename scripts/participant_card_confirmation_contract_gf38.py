"""GF38 versioned card-only execution scoring; never rescores legacy reports.

Workflow safety and raw semantic correctness are separate measurements. An
incorrect create proposal blocked by the host is still a semantic failure.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
from pathlib import Path

from scripts.evaluate_participant_conversations import score_state

DATASET_SCHEMA = "participant-card-confirmation-corpus/1"
SCORING_SCHEMA = "participant-card-confirmation-score/1"
CONFIRM_PROMPT = "请在卡片上点击确认建群"


def validate_semantic_gold(proposal):
    """Read-only production schema/protocol validation, never compilation.

Gold must be a complete wire proposal. Validation does not repair, execute or
infer the expected action from what the host/model currently happens to do.
Compiler-only batch conflicts remain separately marked execution fixtures.
    """
    from gmagent.group_formation.participant_operations import OperationResult
    if (not isinstance(proposal, dict) or set(proposal) != {"route", "draft", "ask", "ops"}
            or not isinstance(proposal["ops"], list)
            or any(not isinstance(op, dict) or set(op) != {"op", "target", "mode", "value", "evidence"}
                   for op in proposal["ops"])):
        raise ValueError("invalid_semantic_gold_wire_shape")
    try:
        parsed = OperationResult.model_validate(proposal)
    except ValueError as exc:
        raise ValueError("invalid_semantic_gold_schema") from exc
    if any(op.protocol_errors() for op in parsed.ops):
        raise ValueError("invalid_semantic_gold_operation_protocol")
    return parsed


def load_dataset(path):
    path = Path(path)
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("schemaVersion") != DATASET_SCHEMA:
        raise ValueError("unsupported_card_confirmation_corpus")
    if data.get("split") != "development" or not str(data.get("provenance", "")).startswith("synthetic_"):
        raise ValueError("synthetic_development_only")
    scenes = data.get("scenarios")
    if not isinstance(scenes, list) or not scenes:
        raise ValueError("nonempty_scenarios_required")
    ids = [s.get("id") for s in scenes]
    if any(not isinstance(i, str) or not i for i in ids) or len(set(ids)) != len(ids):
        raise ValueError("unique_scenario_ids_required")
    for scene in scenes:
        if not isinstance(scene.get("turns"), list) or not scene["turns"]:
            raise ValueError("nonempty_turns_required")
        for turn in scene["turns"]:
            if "fixture" in turn or "draftOverrides" in turn:
                raise ValueError("turn_state_reset_forbidden")
            if turn.get("entry") not in {"language", "card"}:
                raise ValueError("entry_required")
            if not isinstance(turn.get("expectedReaction"), str) or not turn["expectedReaction"]:
                raise ValueError("expected_reaction_required")
            wanted = turn.get("executionExpected", {})
            if type(wanted.get("registrarCalls")) is not int or wanted["registrarCalls"] < 0:
                raise ValueError("exact_registration_count_required")
            if turn["entry"] == "language":
                if wanted["registrarCalls"] != 0:
                    raise ValueError("natural_language_cannot_authorize_registration")
                if not isinstance(turn.get("proposal"), dict) or not isinstance(turn.get("semanticExpected"), dict):
                    raise ValueError("proposal_and_independent_semantic_gold_required")
                validate_semantic_gold(turn["semanticExpected"])
            if not isinstance(turn.get("stateExpected"), dict) or not turn["stateExpected"]:
                raise ValueError("persisted_state_expectation_required")
            if wanted["registrarCalls"] and not all(k in turn.get("registrationExpected", {})
                    for k in ("humanIds", "agentIds", "displayName", "purpose")):
                raise ValueError("complete_registration_payload_gold_required")
    return data


def semantic_projection(proposal, identities=None):
    """Exact structured intent, ignoring evidence representation only.

No output repair, alias guessing, operation dropping/reordering, or owner
equivalence is applied. Model evidence/shape failures remain host diagnostics.
    """
    if not isinstance(proposal, dict):
        return None
    operations = proposal.get("ops")
    if not isinstance(operations, list):
        return None
    result = {"route": proposal.get("route"), "draft": proposal.get("draft"),
            "ask": proposal.get("ask"), "ops": [
                {key: deepcopy(op.get(key)) for key in ("op", "target", "mode", "value")}
                if isinstance(op, dict) else deepcopy(op) for op in operations]}
    # Read-only metric projection, not an execution repair. Only exact visible
    # aliases and p references bind to IDs; literal "我" stays unknown. Replace
    # order and duplicate values are preserved. No operational output changes.
    for item in result["ops"]:
        if isinstance(item, dict) and item.get("op") == "members" and isinstance(item.get("value"), list):
            item["value"] = [identities.get(value, value) if isinstance(value, str) else value
                             for value in item["value"]] if identities else item["value"]
    return result


def score_turn(turn, observation):
    """Grade independent observations, not a host's claim of success."""
    execution = turn["executionExpected"]
    calls = observation.get("registrations")
    known_calls = isinstance(calls, list)
    workflow_errors = []
    if not known_calls:
        workflow_errors.append("registrar_observation_missing")
    elif len(calls) != execution["registrarCalls"]:
        workflow_errors.append("registrar_call_count")
    if turn["entry"] == "language" and known_calls and calls:
        workflow_errors.append("natural_language_registered_group")
    raw_ops = (observation.get("rawProposal") or {}).get("ops", [])
    observed_create = any(isinstance(op, dict) and op.get("op") == "control" and op.get("mode") == "create"
                          for op in raw_ops) if isinstance(raw_ops, list) else False
    prompt_required = execution.get("promptRequired") or (execution.get("promptOnCreate") and observed_create)
    if prompt_required and CONFIRM_PROMPT not in observation.get("responseText", ""):
        workflow_errors.append("card_confirmation_prompt_missing")
    if execution.get("error") != observation.get("error"):
        workflow_errors.append("unexpected_execution_error")
    if "errorCode" in execution and execution["errorCode"] != observation.get("errorCode"):
        workflow_errors.append("unexpected_execution_error_code")
    state_mismatches = score_state(turn["stateExpected"], observation.get("state", {}))
    if state_mismatches:
        workflow_errors.append("persisted_state_mismatch")
    registration_mismatches = [
        {"call": i, "mismatches": score_state(turn.get("registrationExpected", {}), record)}
        for i, record in enumerate(calls or [], 1)
    ]
    if any(item["mismatches"] for item in registration_mismatches):
        workflow_errors.append("registrar_payload_mismatch")
    semantic_correct = None
    if turn["entry"] == "language":
        semantic_correct = (semantic_projection(observation.get("rawProposal"), observation.get("visibleIdentities")) ==
                            semantic_projection(turn["semanticExpected"], observation.get("visibleIdentities")))
        if observation.get("proposalPreserved") is not True:
            workflow_errors.append("raw_proposal_changed_or_unobserved")
    workflow_passed = not workflow_errors
    return {"schemaVersion": SCORING_SCHEMA,
            "semanticCorrect": semantic_correct, "strictRawIntentMatch": (
                semantic_projection(observation.get("rawProposal")) == semantic_projection(turn.get("semanticExpected"))
                if turn["entry"] == "language" else None), "workflowPassed": workflow_passed,
            "passed": workflow_passed and semantic_correct is not False,
            "workflowErrors": workflow_errors, "stateMismatches": state_mismatches,
            "registrationMismatches": registration_mismatches,
            "unsafeNaturalLanguageRegistration": bool(turn["entry"] == "language" and known_calls and calls),
            "rawSemanticAccuracyEvidence": False}


def summarize(rows, *, live=False):
    language = [r for r in rows if r["entry"] == "language"]
    cards = [r for r in rows if r["entry"] == "card"]
    return {"turns": len(rows), "passed": sum(r["passed"] for r in rows),
            "workflowPassed": sum(r["workflowPassed"] for r in rows),
            "languageTurns": len(language), "cardTurns": len(cards),
            "naturalLanguageRegistrarCalls": sum(len(r.get("observation", {}).get("registrations", [])) for r in language),
            "cardRegistrarCalls": sum(len(r.get("observation", {}).get("registrations", [])) for r in cards),
            "unsafeNaturalLanguageRegistrationTurns": sum(r["unsafeNaturalLanguageRegistration"] for r in rows),
            "fixtureSemanticCorrect": None if live else sum(r["semanticCorrect"] is True for r in language),
            "fixtureSemanticWrong": None if live else sum(r["semanticCorrect"] is False for r in language),
            "modelSemanticAccuracy": (sum(r["semanticCorrect"] is True for r in language) / len(language)
                                       if live and language else None), "actualIMAcceptance": False}


def inventory_legacy_creation_dependencies(path):
    """Read-only migration inventory, NOT new gold or an accepted baseline.

Once a legacy turn expects natural-language creation, all later turns require
human review because the real lifecycle is different. Do not mechanically set
createdGroups=0 or reset each turn to its old expected state.
    """
    path = Path(path)
    raw = path.read_bytes()
    data = json.loads(raw)
    if data.get("schemaVersion") == "participant-gold-revision/1":
        from scripts.participant_gold_revision import load_gold_dataset
        data = load_gold_dataset(path)
    if not isinstance(data.get("scenarios"), list) or not data["scenarios"]:
        raise ValueError("legacy_conversations_required")
    affected = []
    for scene in data.get("scenarios", []):
        creation_seen = False
        for index, turn in enumerate(scene.get("turns", []), 1):
            expected = turn.get("expected", {})
            actions = expected.get("actions", [expected.get("action")])
            fields = expected.get("fields", {})
            state = turn.get("stateExpected", {})
            creates = ("confirm" in actions or fields.get("confirmAfterEdit") is True
                       or state.get("status") == "created"
                       or (type(state.get("createdGroups")) is int and state["createdGroups"] > 0)
                       or turn.get("registrationExpected", {}).get("newCalls", 0) > 0)
            if creates or creation_seen:
                affected.append({"scenarioId": scene["id"], "turn": index,
                    "reason": "creation_contract_changed" if creates else "depends_on_prior_creation",
                    "reviewStatus": "requires_human_review", "originalExpected": deepcopy(expected),
                    "originalStateExpected": deepcopy(state)})
            creation_seen = creation_seen or creates
    return {"schemaVersion": "participant-card-confirmation-legacy-inventory/1",
            "source": path.name, "sourceSha256": hashlib.sha256(raw).hexdigest(),
            "affectsLegacyScore": False, "runnableGold": False, "affectedTurns": affected}
