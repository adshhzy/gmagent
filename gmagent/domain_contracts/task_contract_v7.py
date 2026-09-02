from __future__ import annotations

"""Native V7 task-contract facts emitted directly by the language model."""

from typing import Annotated, Literal, TypeAlias

from pydantic import BaseModel, ConfigDict, Field, model_validator


ConcreteFactKind = Literal[
    "title", "objective", "deliverable", "accountable_owner",
    "execution_owner", "deadline", "priority", "participant", "reviewer",
    "approver", "delivery_recipient", "scope", "input", "execution_step",
    "requirement", "prerequisite", "risk",
]
FactKind = ConcreteFactKind | Literal["unresolved"]
RequirementTiming = Literal["execution", "completion", "continuous"]
PrerequisiteTiming = Literal["start", "completion"]
ScopeMode = Literal["include", "exclude"]
# Native facts preserve the user's priority vocabulary (for example P0 or
# "严重") instead of forcing a lossy semantic normalization into four labels.
PriorityValue = str


class _Fact(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    # Provider wire contracts keep direct evidence bounded. Persisted facts
    # may legitimately accumulate a longer immutable lineage across a long
    # conversation, so the domain contract must not reject the 13th message.
    evidence_message_ids: tuple[str, ...] = Field(min_length=1)


class TitleFact(_Fact):
    kind: Literal["title"]
    value: str = Field(min_length=1, max_length=240)


class ObjectiveFact(_Fact):
    kind: Literal["objective"]
    value: str = Field(min_length=1, max_length=720)


class DeliverableFact(_Fact):
    kind: Literal["deliverable"]
    value: str = Field(min_length=1, max_length=720)


class AccountableOwnerFact(_Fact):
    kind: Literal["accountable_owner"]
    value: str = Field(min_length=1, max_length=160)


class ExecutionOwnerFact(_Fact):
    kind: Literal["execution_owner"]
    value: str = Field(min_length=1, max_length=160)


class DeadlineFact(_Fact):
    kind: Literal["deadline"]
    value: str = Field(min_length=1, max_length=240)


class PriorityFact(_Fact):
    kind: Literal["priority"]
    value: PriorityValue = Field(min_length=1, max_length=80)


class ParticipantFact(_Fact):
    kind: Literal["participant"]
    value: str = Field(min_length=1, max_length=160)


class ReviewerFact(_Fact):
    kind: Literal["reviewer"]
    value: str = Field(min_length=1, max_length=160)


class ApproverFact(_Fact):
    kind: Literal["approver"]
    value: str = Field(min_length=1, max_length=160)


class DeliveryRecipientFact(_Fact):
    kind: Literal["delivery_recipient"]
    value: str = Field(min_length=1, max_length=160)


class ScopeFact(_Fact):
    kind: Literal["scope"]
    value: str = Field(min_length=1, max_length=720)
    mode: ScopeMode


class InputFact(_Fact):
    kind: Literal["input"]
    value: str = Field(min_length=1, max_length=720)


class ExecutionStepFact(_Fact):
    kind: Literal["execution_step"]
    value: str = Field(min_length=1, max_length=720)
    order: int | None = Field(default=None, ge=1, le=100)


class RequirementFact(_Fact):
    kind: Literal["requirement"]
    value: str = Field(min_length=1, max_length=720)
    applies_at: RequirementTiming


class PrerequisiteFact(_Fact):
    kind: Literal["prerequisite"]
    value: str = Field(min_length=1, max_length=720)
    needed_before: PrerequisiteTiming


class RiskFact(_Fact):
    kind: Literal["risk"]
    value: str = Field(min_length=1, max_length=720)


class UnresolvedFact(_Fact):
    kind: Literal["unresolved"]
    value: str = Field(min_length=1, max_length=720)
    candidate_kinds: tuple[ConcreteFactKind, ...] = Field(
        min_length=2, max_length=4,
    )
    clarification_question: str = Field(min_length=1, max_length=360)

    @model_validator(mode="after")
    def validate_candidates(self) -> "UnresolvedFact":
        values = tuple(dict.fromkeys(self.candidate_kinds))
        if len(values) < 2:
            raise ValueError("unresolved candidates must contain distinct concrete kinds")
        object.__setattr__(self, "candidate_kinds", values)
        return self


NativeTaskFact: TypeAlias = Annotated[
    TitleFact | ObjectiveFact | DeliverableFact | AccountableOwnerFact
    | ExecutionOwnerFact | DeadlineFact | PriorityFact | ParticipantFact
    | ReviewerFact | ApproverFact | DeliveryRecipientFact | ScopeFact
    | InputFact | ExecutionStepFact | RequirementFact | PrerequisiteFact
    | RiskFact | UnresolvedFact,
    Field(discriminator="kind"),
]

def fact_text(fact: NativeTaskFact) -> str:
    return str(fact.value)


def fact_evidence(fact: NativeTaskFact) -> tuple[str, ...]:
    return fact.evidence_message_ids


__all__ = [
    "ConcreteFactKind", "FactKind", "NativeTaskFact", "fact_evidence", "fact_text",
]
