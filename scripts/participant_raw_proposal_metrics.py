"""Reporting-only quality layers; never compile, repair, execute, or rescore gold.

The compact DTO and its field-combination contract can be measured objectively.
They cannot establish semantic correctness. Existing offlineOutput fixtures are
one possible proposal, not a canonical oracle for all equivalent model replies.
"""
from __future__ import annotations

from collections import Counter
import json


def _invalid_constant(value):
    raise ValueError("non_json_constant")


def diagnose_attempt(attempt, *, protocol="legacy"):
    """Inspect the recorded RAW bytes only; do not use the repaired proposal."""
    result = {
        "modelCalled": bool(attempt.get("llmCalled")),
        "responseRecorded": isinstance(attempt.get("rawOutput"), str),
        "transportError": attempt.get("semanticError") in {"timeout", "provider_error", "unexpected_mock"},
        "rawJsonValid": None, "rawDtoValid": None,
        "rawFieldCombinationsValid": None, "rawEnvelopeValid": None,
        "rawProtocolShapeValid": None, "issues": [],
        "rawSemanticCorrect": None,
        "semanticUnmeasurableReason": "no_independent_canonical_semantic_gold",
    }
    raw = attempt.get("rawOutput")
    if not isinstance(raw, str):
        result["issues"].append("raw_output_unavailable")
        return result
    if attempt.get("rawOutputTruncated"):
        result["issues"].append("raw_output_truncated")
        return result
    try:
        payload = json.loads(raw, parse_constant=_invalid_constant)
    except (TypeError, ValueError):
        result["rawJsonValid"] = False
        result["rawProtocolShapeValid"] = False
        result["issues"].append("raw_json_invalid")
        return result
    result["rawJsonValid"] = True
    if protocol != "legacy":
        result["issues"].append("raw_protocol_diagnostics_not_implemented")
        return result
    # This is DTO validation only. parse_operation_result can repair shape, and
    # compile_operations can interpret state: neither is called by diagnostics.
    from gmagent.group_formation.participant_operations import OperationResult
    try:
        proposal = OperationResult.model_validate(payload)
    except ValueError:
        result["rawDtoValid"] = False
        result["rawProtocolShapeValid"] = False
        result["issues"].append("raw_dto_invalid")
        return result
    result["rawDtoValid"] = True
    issues = [{"index": index, "fields": operation.protocol_errors()}
              for index, operation in enumerate(proposal.ops) if operation.protocol_errors()]
    result["rawFieldCombinationsValid"] = not issues
    if issues:
        result["issues"].append({"raw_operation_field_combinations": issues})
    envelope_valid = (
        bool(proposal.ops) and proposal.ask is None if proposal.route == "related"
        else not proposal.ops and proposal.ask is None if proposal.route == "unrelated"
        else not proposal.ops and proposal.ask is not None)
    result["rawEnvelopeValid"] = envelope_valid
    if not envelope_valid:
        result["issues"].append("raw_route_ops_ask_envelope")
    result["rawProtocolShapeValid"] = not issues and envelope_valid
    return result


def diagnose_turn(row, *, protocol="legacy"):
    attempts = [diagnose_attempt(attempt, protocol=protocol)
                for attempt in row.get("semanticAttemptRecords", [])]
    audit = (row.get("actual") or {}).get("semanticMetrics", {}).get("decisionAudit") or {}
    return {
        "schemaVersion": "participant-raw-proposal-diagnostics/1",
        "attempts": attempts,
        "modelCalled": bool(row.get("llmCalled")),
        "rawSemanticCorrect": None,
        "semanticUnmeasurableReason": "no_independent_canonical_semantic_gold",
        "compilerOutcome": audit.get("outcome"),
        "compilerRejectionCode": row.get("rejectionCode"),
        "compiledEditMatchesGold": row.get("operationPassed"),
        "persistedStateMatchesGold": row.get("statePassed"),
        "endToEndPassed": row.get("passed"),
        "upstreamContaminated": bool(row.get("upstreamContaminated")),
    }


def summarize_raw_proposals(rows, *, protocol="legacy", live=False):
    """Add orthogonal diagnostics, without changing any historical score."""
    turns = [diagnose_turn(row, protocol=protocol) for row in rows]
    attempts = [attempt for turn in turns for attempt in turn["attempts"]
                if attempt["modelCalled"] or not live]
    counts = {"sampleOrigin": "live_model" if live else "offline_fixture",
        "attempts": len(attempts), "modelCalledTurns": sum(turn["modelCalled"] for turn in turns),
        "responseRecordedAttempts": sum(a["responseRecorded"] for a in attempts),
        "transportErrorAttempts": sum(a["transportError"] for a in attempts)}
    for key in ("rawJsonValid", "rawDtoValid", "rawFieldCombinationsValid", "rawEnvelopeValid", "rawProtocolShapeValid"):
        measured = [attempt[key] for attempt in attempts if attempt[key] is not None]
        counts[key] = {"measured": len(measured), "passed": sum(measured),
                       "rate": sum(measured) / len(measured) if measured else None,
                       "unknown": len(attempts) - len(measured)}
    counts.update(
        rawSemanticMeasuredTurns=0, rawSemanticAccuracy=None,
        rawSemanticMetricStatus="unmeasurable_no_independent_canonical_semantic_gold",
        compilerOutcomes=dict(Counter(turn["compilerOutcome"] or "unknown" for turn in turns)),
        limitations=[
            "Raw protocol shape measures DTO, operation field combinations and route/ops/ask envelope only; not complete value/state/permission validity.",
            "No natural-language semantic correctness is inferred from compiler acceptance, rejected actions, offlineOutput equality, or end-to-end success.",
            "Missing or truncated raw output is unknown; repaired output cannot replace raw evidence.",
            "Existing operationAccuracy measures compiled edits; liveSmallParserWorkflowSuccessRate measures the complete routed workflow, including deterministic paths.",
            "These supplemental fields never alter frozen gold, row.passed, mutation scoring, or historical aggregate scores.",
        ])
    return counts
