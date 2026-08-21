from __future__ import annotations

"""Strict wire contract for the veto-only Action Arbiter review."""

import copy
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, model_validator

from .contracts import PARTICIPATION_ASSESSMENT_SCHEMA


class ActionArbiterReview(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message_id: str
    verdict: Literal["keep", "withdraw"]
    withdrawal: dict[str, Any] | None

    @model_validator(mode="after")
    def require_matching_payload(self) -> "ActionArbiterReview":
        expected_withdrawal = self.verdict == "withdraw"
        if expected_withdrawal != (self.withdrawal is not None):
            raise ValueError("withdraw verdict and withdrawal must appear together")
        return self


_withdrawal = copy.deepcopy(PARTICIPATION_ASSESSMENT_SCHEMA)
_withdrawal["properties"]["disposition"]["enum"] = [
    "defer", "wait_human", "silent",
]
ACTION_ARBITER_REVIEW_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "message_id": {"type": "string", "minLength": 1},
        "verdict": {"type": "string", "enum": ["keep", "withdraw"]},
        "withdrawal": {"anyOf": [_withdrawal, {"type": "null"}]},
    },
    "required": ["message_id", "verdict", "withdrawal"],
}


__all__ = ["ACTION_ARBITER_REVIEW_SCHEMA", "ActionArbiterReview"]
