"""Public, value-free service decisions for feedback observability.

Never put user text, catalog identifiers, model output or exception messages in
this field. The schema and service share this allowlist without importing one
another.
"""

FEEDBACK_REASON_CODES = frozenset({
    "selection_invalid_or_stale", "selection_mixed_action",
    "unbound_member_reference", "execution_deferred",
    "reported_instruction_not_authorized", "readonly_request",
    "low_confidence", "interpreter_unavailable", "interpretation_failed",
    "source_authorization_rejected", "source_evidence_missing",
    "source_numeric_target_mismatch", "source_negated_edit",
    "source_unchanged_field", "source_hypothetical_edit",
    "source_consultation_not_authorization", "source_policy_value_mismatch",
    "policy_relaxation_unproven", "unknown_agent", "agent_object_mismatch",
    "history_reference_unproven", "capability_object_mismatch",
    "unknown_capability", "deliverable_object_mismatch",
    "conflicting_business_operations", "action_not_authorized",
    "no_business_change", "relative_budget_basis_unavailable",
    "llm_decision_conflict", "missing_model_numeric_slot",
    "relative_budget_currency_mismatch", "relative_budget_out_of_range",
    "relative_budget_source_mismatch", "numeric_slot_conflict",
    "numeric_slots_completed", "feedback_applied", "explanation_requested",
    "clarification_requested",
})


def sanitize_feedback_reason(value: object) -> str | None:
    return value if isinstance(value, str) and value in FEEDBACK_REASON_CODES else None


def source_rejection_reason(value: str) -> str:
    aliases = {
        "evidence_not_in_source": "source_evidence_missing",
        "field_evidence_missing": "source_evidence_missing",
        "numeric_target_mismatch": "source_numeric_target_mismatch",
        "negated_edit": "source_negated_edit",
        "negated_value": "source_negated_edit",
        "operation_polarity_mismatch": "source_negated_edit",
        "unchanged_field": "source_unchanged_field",
        "hypothetical_edit": "source_hypothetical_edit",
        "consultation_not_authorization": "source_consultation_not_authorization",
        "policy_value_mismatch": "source_policy_value_mismatch",
    }
    return sanitize_feedback_reason(value) or aliases.get(value, "source_authorization_rejected")
