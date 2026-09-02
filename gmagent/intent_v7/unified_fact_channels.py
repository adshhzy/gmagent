from __future__ import annotations

"""Closed V7.3 wire-field to domain-kind vocabulary."""

from typing import Literal, TypeAlias


NativeContractFieldV73: TypeAlias = Literal[
    "title", "objective", "deliverables", "accountable_owner",
    "execution_owner", "deadline", "priority", "participants",
    "reviewers", "approvers", "delivery_recipients", "scopes", "inputs",
    "execution_steps", "requirements", "prerequisites", "risks",
]

FIELD_KIND_V73 = {
    "title": "title", "objective": "objective",
    "deliverables": "deliverable", "accountable_owner": "accountable_owner",
    "execution_owner": "execution_owner", "deadline": "deadline",
    "priority": "priority", "participants": "participant",
    "reviewers": "reviewer", "approvers": "approver",
    "delivery_recipients": "delivery_recipient", "scopes": "scope",
    "inputs": "input", "execution_steps": "execution_step",
    "requirements": "requirement", "prerequisites": "prerequisite",
    "risks": "risk",
}

SCALAR_FIELDS_V73 = (
    "title", "objective", "accountable_owner", "execution_owner",
    "deadline", "priority",
)
COLLECTION_FIELDS_V73 = (
    "deliverables", "participants", "reviewers", "approvers",
    "delivery_recipients", "scopes", "inputs", "execution_steps",
    "requirements", "prerequisites", "risks",
)

__all__ = [
    "COLLECTION_FIELDS_V73", "FIELD_KIND_V73", "NativeContractFieldV73",
    "SCALAR_FIELDS_V73",
]
