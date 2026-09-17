from __future__ import annotations

"""Immutable inputs and outputs for deterministic proposal validation."""

from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from ..domain_contracts import (
    ExecutionProposal,
    InteractionProposal,
    StateProposal,
)
from ..domain_contracts.intent_actions import EvidencedInteractionProposal

ValidationVerdict = Literal[
    "ACCEPT", "REJECT", "NEEDS_REVISION", "NEEDS_APPROVAL", "STALE",
]


class ReplyEligibilityFacts(BaseModel):
    """Closed-world addressee facts extracted from immutable IM metadata."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    explicit_human_refs: tuple[str, ...] = ()
    gm_explicitly_addressed: bool = False
    reply_target_author: str | None = None
    reply_target_author_type: str | None = None


class Violation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    code: str
    path: str
    message: str
    details: dict[str, Any] = Field(default_factory=dict)


class ProposalVerdict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    proposal_id: str
    proposal_kind: Literal["interaction", "state", "execution"]
    action: str
    verdict: ValidationVerdict
    violations: tuple[Violation, ...] = ()
    resolved_agent_refs: tuple[str, ...] = ()
    resolved_work_ref: str | None = None


class ValidationContext(BaseModel):
    """Trusted runtime facts.  It deliberately contains no raw message text."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    message_id: str
    group_id: str
    author: str
    author_type: Literal["human", "agent", "system"] = "human"
    message_revision: int = Field(default=1, ge=1)
    group_sequence: int | None = None
    message_active: bool = True
    formation_policy: Literal["manual", "assisted", "auto_authorized"] = (
        "assisted"
    )
    group_members: tuple[dict[str, Any], ...] = ()
    # Exact, directory-resolved Agent mentions extracted from the immutable IM
    # message. Unlike model-produced addressed_agent_ref, this can participate
    # in dispatch authorization.
    explicit_agent_refs: tuple[str, ...] = ()
    reply_eligibility: ReplyEligibilityFacts = ReplyEligibilityFacts()
    work_items: tuple[dict[str, Any], ...] = ()
    batch_work_refs: dict[str, str] = Field(default_factory=dict)
    # Exact durable work identities with an unfinished Agent envelope.  This
    # is runtime state, not a semantic guess, and is used only to reject a
    # second dispatch for the same lineage.
    active_execution_work_refs: tuple[str, ...] = ()
    # Pending envelopes whose immutable execution snapshot can still be
    # mechanically refreshed before the dispatcher claims them.
    refreshable_execution_work_refs: tuple[str, ...] = ()
    # Compact authoritative AgentTask state for lifecycle questions and
    # follow-up mutations.  It contains no raw user message text.
    execution_envelopes: tuple[dict[str, Any], ...] = ()


class ActionPlan(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal["1.0"] = "1.0"
    action_plan_id: str
    message_id: str
    group_id: str
    source_message_revision: int
    expected_group_sequence: int | None
    policy_version: str
    status: ValidationVerdict
    interaction: EvidencedInteractionProposal | InteractionProposal | None = None
    state_actions: tuple[StateProposal, ...] = ()
    execution_actions: tuple[ExecutionProposal, ...] = ()
    verdicts: tuple[ProposalVerdict, ...]
    idempotency_key: str
    validation_digest: str
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class ActionOutcome(BaseModel):
    """Applied result of one immutable plan; never an alternative decision."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal["1.0"] = "1.0"
    action_plan_id: str
    plan_status: ValidationVerdict
    compatibility_action: str | None = None
    visible_interaction: dict[str, Any] | None = None
    participation: dict[str, Any] = Field(default_factory=dict)
    state_effects: tuple[dict[str, Any], ...] = ()
    execution_effects: tuple[dict[str, Any], ...] = ()


__all__ = [
    "ActionPlan",
    "ActionOutcome",
    "ProposalVerdict",
    "ReplyEligibilityFacts",
    "ValidationContext",
    "ValidationVerdict",
    "Violation",
]
