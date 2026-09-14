"""Evidence-based diagnostics; never rescore acceptance or claim causal certainty."""
from collections import Counter


def meaning(ops):
    return [{key: op.get(key) for key in ("op", "target", "mode", "value")} for op in ops]


def summarize_decisions(rows, scenarios):
    references = {(s["id"], index): turn.get("offlineOutput", {})
                  for s in scenarios for index, turn in enumerate(s["turns"], 1)}
    buckets, audits, violations, missing = Counter(), 0, [], []
    for row in rows:
        actual = row.get("actual") or {}
        audit = actual.get("semanticMetrics", {}).get("decisionAudit")
        identifier = {key: row.get(key) for key in ("id", "repeat")}
        if audit:
            audits += 1
            proposed = audit.get("proposedOperations", [])
            effective = audit.get("effectiveOperations", [])
            ignored = set(audit.get("noEffectOperationIndices", []))
            expected = [op for index, op in enumerate(proposed) if index not in ignored]
            accepted = audit.get("outcome") in {"validated", "no_effect"}
            if (accepted and meaning(expected) != meaning(effective)) or (not accepted and effective):
                violations.append(identifier)
        elif row.get("llmCalled"):
            missing.append(identifier)
        if row.get("passed"):
            buckets["passed"] += 1
        elif row.get("semanticError"):
            buckets["parser_or_transport_failure"] += 1
        elif row.get("upstreamContaminated"):
            buckets["upstream_affected_failure"] += 1
        elif not row.get("semanticRequested"):
            buckets["fastpath_or_execution_failure"] += 1
        elif audit and audit.get("proposedRoute") != "related":
            buckets["model_route_or_ambiguity_needs_review"] += 1
        elif row.get("rejectionCode"):
            reference = references.get((row.get("scenarioId"), row.get("turn")), {})
            equivalent = bool(audit and reference.get("ops")) and (
                meaning(audit.get("proposedOperations", [])) == meaning(reference["ops"]))
            buckets["reference_equivalent_rejection_needs_review" if equivalent
                    else "proposal_rejected_needs_review"] += 1
        else:
            buckets["accepted_proposal_or_state_mismatch_needs_review"] += 1
    return {"schemaVersion": "participant-decision-diagnostics/1", "buckets": dict(buckets),
            "auditedTurns": audits, "decisionMeaningViolations": violations,
            "llmTurnsWithoutAudit": missing,
            "limitations": ["Diagnostics do not modify pass/fail or frozen golds.",
                "Reference-equivalent rejection may be a stale gold, state conflict or false rejection; human review required.",
                "Upstream affected does not prove this turn has no independent model error.",
                "Missing audits are unmeasured, not a passed fidelity check. Evidence/no-op legitimacy needs separate tests."]}
