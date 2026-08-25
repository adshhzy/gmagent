from __future__ import annotations

"""Classify provider contract failures without retaining model prose."""

import re


def contract_error_code(normalized_error: str) -> str:
    if (
        "semantic_provider_schema_mismatch:$:additional properties are not allowed"
        in normalized_error
    ):
        return "observation_root_extra_field"
    if (
        "field_ops" in normalized_error
        and ".operation" in normalized_error
        and "is not one of" in normalized_error
    ):
        return "invalid_field_operation"
    if (
        "link_id" in normalized_error
        and (
            "is not one of" in normalized_error
            or "input should be" in normalized_error
        )
    ):
        return "invalid_work_identity"
    exact = (
        ("new_intent create requires a title field operation", "new_intent_create_missing_title"),
        ("multiple current values for scalar field", "multiple_scalar_current_values"),
        ("duplicate work identity", "duplicate_work_identity"),
        ("duplicate intent_key", "duplicate_intent_key"),
        ("new_intent cannot update existing work", "new_intent_update_without_target"),
        ("new_intent cannot claim same_work", "new_intent_same_work_conflict"),
        ("existing work reference cannot create new work", "existing_target_create_conflict"),
        ("existing work target requires one exact non-empty link_id", "existing_target_missing_link_id"),
        ("actual_reschedule requires a bounded calendar scope", "actual_reschedule_missing_scope"),
        ("references unknown dependencies", "user_plan_unknown_dependencies"),
    )
    for fragment, code in exact:
        if fragment in normalized_error:
            return code
    if (
        re.search(r"(?m)^confidence\n", normalized_error)
        and "extra inputs are not permitted" in normalized_error
    ):
        return "observation_root_extra_confidence"
    if "field required" in normalized_error:
        return "missing_required_field"
    if "literal_error" in normalized_error or "input should be" in normalized_error:
        for field in (
            "durability", "semantic_kind", "act_type", "task_kind",
            "event_type", "link_type", "work_relation", "formation_signal",
            "execution_commitment", "execution_trigger", "relation",
        ):
            if re.search(rf"(?m)^[\w.\d]*{field}\n", normalized_error):
                return f"invalid_enum_{field}"
        return "invalid_enum_value"
    return "contract_validation_error"


__all__ = ["contract_error_code"]
