"""Stable public preparation failures; never a substitute recommendation."""
from __future__ import annotations


class FormationPreparationError(ValueError):
    def __init__(self, reason_code: str, *, retryable: bool = False):
        super().__init__(reason_code)
        self.reason_code = reason_code
        self.retryable = retryable

    def public_detail(self):
        return {"code": "formation_preparation_failed", "reason": self.reason_code,
                "retryable": self.retryable, "stateChanged": False}


def preparation_failure(error):
    from ..openai_compatible_chat import OpenAICompatibleAPIError
    if isinstance(error, FormationPreparationError):
        return error
    if isinstance(error, TimeoutError):
        return FormationPreparationError("semantic_timeout", retryable=True)
    if isinstance(error, OpenAICompatibleAPIError):
        status = getattr(error, "status_code", None)
        return FormationPreparationError("semantic_provider_error",
            retryable=status == 429 or (isinstance(status, int) and status >= 500))
    known = {"unknown_model_reference", "llm_initial_decision_not_start",
             "llm_constraint_conflicts_with_explicit_source", "llm_lower_bound_not_authorized",
             "llm_quantity_conflict", "protocol_unknown_business_id"}
    return FormationPreparationError(str(error) if str(error) in known else "invalid_model_proposal")
