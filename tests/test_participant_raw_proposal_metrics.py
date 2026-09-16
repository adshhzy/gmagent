"""Quality layers cannot turn a rejected or repaired proposal into model success."""
import asyncio
from copy import deepcopy
import json

import pytest

from scripts.participant_raw_proposal_metrics import diagnose_attempt, diagnose_turn, summarize_raw_proposals


def proposal(**updates):
    value = {"route": "related", "draft": 1, "ask": None,
             "ops": [{"op": "members", "target": "human", "mode": "remove",
                      "value": ["合成成员"], "evidence": "这句话仅作合成样本"}]}
    value.update(updates)
    return value


def attempt(payload=None, **updates):
    return {"llmCalled": True, "rawOutput": json.dumps(payload or proposal(), ensure_ascii=False),
            "rawOutputTruncated": False, **updates}


def test_raw_semantic_correctness_is_unknown_even_for_valid_accepted_proposal():
    row = {"llmCalled": True, "semanticAttemptRecords": [attempt()], "passed": True,
           "operationPassed": True, "statePassed": True,
           "actual": {"semanticMetrics": {"decisionAudit": {"outcome": "validated"}}}}
    original = deepcopy(row)
    result = diagnose_turn(row)
    assert result["attempts"][0]["rawProtocolShapeValid"] is True
    assert result["compilerOutcome"] == "validated"
    assert result["compiledEditMatchesGold"] is True
    assert result["endToEndPassed"] is True
    assert result["rawSemanticCorrect"] is None
    assert row == original


def test_rejection_cannot_hide_valid_raw_model_protocol():
    row = {"llmCalled": True, "semanticAttemptRecords": [attempt()], "passed": False,
           "operationPassed": False, "statePassed": False, "rejectionCode": "permission",
           "actual": {"semanticMetrics": {"decisionAudit": {"outcome": "rejected"}}}}
    result = diagnose_turn(row)
    assert result["attempts"][0]["rawProtocolShapeValid"] is True
    assert result["compilerOutcome"] == "rejected"
    assert result["rawSemanticCorrect"] is None
    assert result["endToEndPassed"] is False


def test_schema_shape_and_field_combination_are_separate():
    raw = proposal(ops=[{"op": "set", "target": "human", "mode": "preserve",
                         "value": ["合成成员"], "evidence": "保留合成成员"}])
    result = diagnose_attempt(attempt(raw))
    assert result["rawJsonValid"] is True
    assert result["rawDtoValid"] is True
    assert result["rawFieldCombinationsValid"] is False
    assert result["rawProtocolShapeValid"] is False


@pytest.mark.parametrize("payload", [
    proposal(ops=[], ask="query"), proposal(route="unrelated"),
    proposal(route="ambiguous", ops=[], ask=None),
])
def test_route_envelope_is_protocol_not_language_judgment(payload):
    result = diagnose_attempt(attempt(payload))
    assert result["rawDtoValid"] is True
    assert result["rawEnvelopeValid"] is False


@pytest.mark.parametrize("raw", ["{broken", '{"route":NaN}'])
def test_invalid_json_never_uses_repaired_output(raw):
    result = diagnose_attempt(attempt(rawOutput=raw, operationOutput=proposal(), schemaValid=True))
    assert result["rawJsonValid"] is False
    assert result["rawDtoValid"] is None
    assert result["rawProtocolShapeValid"] is False
    assert result["rawSemanticCorrect"] is None


def test_missing_evidence_is_raw_schema_error_even_if_runtime_repairs_output():
    payload = proposal()
    payload["ops"][0]["evidence"] = None
    result = diagnose_attempt(attempt(payload, schemaValid=True, operationOutput=proposal()))
    assert result["rawDtoValid"] is False
    assert result["rawProtocolShapeValid"] is False


@pytest.mark.parametrize("record", [attempt(rawOutput=None, semanticError="timeout"),
                                    attempt(rawOutputTruncated=True)])
def test_unavailable_raw_is_unknown_not_zero_or_invalid(record):
    result = diagnose_attempt(record)
    assert result["rawJsonValid"] is None
    assert result["rawDtoValid"] is None


def test_typed_without_independent_diagnostic_stays_unknown():
    result = diagnose_attempt(attempt(), protocol="typed")
    assert result["rawJsonValid"] is True
    assert result["rawDtoValid"] is None
    assert "raw_protocol_diagnostics_not_implemented" in result["issues"]


def test_summary_separates_attempts_workflow_and_unknown_semantics():
    rows = [
        {"llmCalled": True, "semanticAttemptRecords": [attempt(rawOutput=None, semanticError="timeout"), attempt()],
         "passed": True, "operationPassed": True, "statePassed": True},
        {"llmCalled": False, "semanticAttemptRecords": [], "passed": True},
    ]
    original = deepcopy(rows)
    summary = summarize_raw_proposals(rows, live=True)
    assert summary["attempts"] == 2 and summary["modelCalledTurns"] == 1
    assert summary["transportErrorAttempts"] == 1
    assert summary["rawDtoValid"] == {"measured": 1, "passed": 1, "rate": 1, "unknown": 1}
    assert summary["rawSemanticMeasuredTurns"] == 0
    assert summary["rawSemanticAccuracy"] is None
    assert rows == original


def test_real_replay_adds_diagnostics_without_changing_gold_score():
    from scripts.evaluate_participant_conversations import evaluate_conversations
    text = "机器人就配一对吧"
    scenario = {"id": "raw-diagnostic-only", "fixture": "human", "turns": [{
        "text": text, "expected": {"action": "edit", "fields": {"targetAgents": 2,
            "agentPolicy": "requested", "refreshAgents": True},
            "allowedMutationFields": ["recommendationMode"], "mutationAllowed": True},
        "routeExpected": "handled", "stateExpected": {"targetAgents": 2},
        "offlineOutput": proposal(ops=[{"op": "count", "target": "agent", "mode": "exact",
            "value": 2, "evidence": text}])}]}
    original = deepcopy(scenario)
    report = asyncio.run(evaluate_conversations([scenario]))
    assert report["passed"] is True
    assert report["turns"][0]["rawProposalDiagnostics"]["rawSemanticCorrect"] is None
    quality = report["summary"]["rawProposalQuality"]
    assert quality["sampleOrigin"] == "offline_fixture"
    assert quality["rawProtocolShapeValid"]["passed"] == 1
    assert quality["modelCalledTurns"] == 0
    assert report["summary"]["languageAccuracy"] is None
    assert scenario == original
