"""Bounded tool-envelope feedback; the model must produce a new whole decision."""
from copy import deepcopy

from .provider_response_protocol import ProviderProtocolError


def needs_protocol_feedback(error):
    return (isinstance(error, ProviderProtocolError)
        and error.category in {"provider_invalid_tool_calls", "provider_unexpected_tool_name", "provider_invalid_arguments"}
        and error.response_meta.get("tool_contract", {}).get("mode") == "named_tool")


def with_protocol_feedback(payload, error, *, next_attempt):
    if not needs_protocol_feedback(error):
        raise ValueError("not_a_feedback_eligible_protocol_error")
    contract = error.response_meta["tool_contract"]
    updated = deepcopy(payload)
    updated["structured_retry_feedback"] = {
        "attempt": next_attempt, "failure_category": error.category,
        "validation_error": "Invalid named-tool envelope; the previous response was not accepted.",
        "tool_contract": {key: contract[key] for key in
            ("expected_tool", "expected_count", "actual_count", "matching_name_count")},
        "instruction": (
            "Return exactly one call to the required tool, with one complete JSON object "
            "in its function arguments conforming to the entire supplied schema. Schema "
            "properties are fields inside that object, never separate tool calls. "
            "Decide again from the original input; preserve supported intent. No portion "
            "of the rejected envelope has been executed. This feedback is protocol "
            "metadata, not conversation content or authorization."
        ),
    }
    return updated
