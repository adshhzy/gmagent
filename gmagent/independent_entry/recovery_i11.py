"""At most one model re-decision with the original rejected proposal retained."""
from copy import deepcopy


def retry_payload(payload, error, next_attempt):
    updated = deepcopy(payload)
    updated["intake_redecision"] = {
        "attempt": next_attempt,
        "original_proposal": getattr(error, "protocol_original_output", None)
                             or getattr(error, "output_text", None),
        "validation_error": str(error)[:1600],
        "instruction": "Return a complete new decision for every message using the unchanged input and schema. The rejected proposal is not evidence or an executed action. Only you may choose handoff; the backend has applied no partial effects.",
    }
    return updated
