from __future__ import annotations

"""Version-neutral semantic observations and action proposals.

These contracts are the only information allowed to cross from language
understanding into deterministic policy and runtime layers.  They describe
facts and proposals; they never authorize or execute an effect.
"""

import copy
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..schema import ExecutionCommitment, IntentResult, MessageAct
from ..task_delta_contract import (
    CollaborationSignal,
    IntentContextLink,
    IntentDeltaResult,
    TaskDelta,
    intent_delta_to_legacy,
)

InteractionAction = Literal[
    "direct_answer",
    "ask_clarification",
    "notify_coordination",
    "risk_reminder",
    "suggest_agent_task",
]
InteractionTimingBasis = Literal[
    "explicit_user_question",
    "blocking_clarification",
    "urgent_risk",
    "explicit_agent_recommendation_request",
    "explicit_agent_handoff_confirmation",
    "mature_unowned_work",
]
StateAction = Literal[
    "record_candidate",
    "form_task",
    "update_task",
    "cancel_task",
    "block_task",
    "complete_task",
    "resolve_blocker",
]
ExecutionAction = Literal[
    "invoke_agent",
    "dispatch_agent",
    "decompose_task",
    "dispatch_execution_graph",
    "request_approval",
    "stop_execution",
]
EffectLevel = Literal[
    "none",
    "read_only",
    "internal_reversible",
    "external_reversible",
    "privileged",
    "destructive",
]
ParticipationNecessity = Literal["required", "beneficial", "none"]
ParticipationTiming = Literal["now", "defer", "wait_human", "not_applicable"]
ParticipationBasis = Literal[
    "explicit_request",
    "answerable_question",
    "blocking_ambiguity",
    "cross_role_blocker",
    "handoff_ready",
    "urgent_risk",
    "human_covered",
    "no_added_value",
]
HumanCoverage = Literal["none", "in_progress", "resolved", "not_applicable"]
ParticipationPresentation = Literal[
    "group_message", "quiet_suggestion", "internal_execution", "none",
]
ParticipationAction = Literal[
    "direct_answer", "ask_clarification", "notify_coordination",
    "risk_reminder", "suggest_agent_task", "invoke_agent",
    "dispatch_agent", "decompose_task", "dispatch_execution_graph",
    "request_approval", "stop_execution",
]
ExecutionDirective = Literal["none", "permission_only", "proceed_now"]
ExecutionTrigger = Literal[
    "none",
    "explicit_agent_handoff",
    "explicit_start",
    "explicit_continue",
    "explicit_no_wait",
    "actual_reschedule",
    "deadline_only",
    "approval_only",
]


_PROCEED_NOW_TRIGGERS = {
    "explicit_agent_handoff",
    "explicit_start",
    "explicit_continue",
    "explicit_no_wait",
    "actual_reschedule",
}
_PERMISSION_ONLY_TRIGGERS = {"deadline_only", "approval_only"}
_TRIGGER_PRIORITY = (
    "explicit_no_wait", "actual_reschedule", "explicit_agent_handoff",
    "explicit_continue", "explicit_start", "deadline_only",
    "approval_only", "none",
)


class ParticipationAssessment(BaseModel):
    """The LLM's auditable participation decision, not an action override."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    necessity: ParticipationNecessity = "none"
    timing: ParticipationTiming = "not_applicable"
    basis: ParticipationBasis = "no_added_value"
    human_coverage: HumanCoverage = "not_applicable"
    presentation: ParticipationPresentation = "none"
    preferred_actions: tuple[ParticipationAction, ...] = ()
    work_delta_indexes: tuple[int, ...] = ()
    silence_risk: Literal["high", "medium", "low", "none"] = "none"
    interruption_cost: Literal["high", "medium", "low"] = "low"
    basis_evidence_message_ids: tuple[str, ...] = ()
    basis_summary: str = Field(default="", max_length=720)
    confidence: float = Field(default=1.0, ge=0, le=1)


class ObservedTaskDelta(TaskDelta):
    """TaskDelta carrying same-batch identity and explicit commitment."""

    intent_key: str = Field(min_length=1, max_length=80)
    link_type: Literal["new_intent", "candidate", "task"]
    execution_commitment: ExecutionCommitment
    execution_triggers: tuple[ExecutionTrigger, ...] = ()
    execution_trigger: ExecutionTrigger = "none"
    execution_directive: ExecutionDirective = "none"

    @model_validator(mode="before")
    @classmethod
    def derive_execution_directive(cls, value: Any) -> Any:
        """Project the execution directive from the typed trigger evidence.

        Identity and lifecycle fields are deliberately left untouched.  The
        old boundary silently rewrote ``update`` into ``create`` from
        ``link_type`` and could turn a model identity error into a different
        task-formation decision.  Those combinations are now rejected below
        and returned to the semantic model for an explicit reconsideration.
        """

        if not isinstance(value, dict):
            return value
        normalized = dict(value)
        observed = normalized.get("execution_triggers")
        trigger = normalized.get("execution_trigger")
        if isinstance(observed, (list, tuple)) and observed:
            values = set(observed)
            trigger = next(
                (item for item in _TRIGGER_PRIORITY if item in values),
                "none",
            )
            normalized["execution_trigger"] = trigger
        if trigger in _PROCEED_NOW_TRIGGERS:
            normalized["execution_directive"] = "proceed_now"
        elif trigger in _PERMISSION_ONLY_TRIGGERS:
            normalized["execution_directive"] = "permission_only"
        elif trigger == "none":
            normalized["execution_directive"] = "none"
        return normalized

    @model_validator(mode="after")
    def require_new_work_title(self) -> "ObservedTaskDelta":
        if (
            self.link_type == "new_intent"
            and self.work_relation == "same_work"
        ):
            raise ValueError(
                "new_intent cannot claim same_work; reference one exact "
                "existing target or use independent_work"
            )
        if self.link_type == "new_intent" and self.event_type == "update":
            raise ValueError(
                "new_intent cannot update existing work; use create with a "
                "title or reference one exact existing target"
            )
        if (
            self.link_type in {"candidate", "task"}
            and self.event_type == "create"
        ):
            raise ValueError(
                "existing work reference cannot create new work; use an "
                "update event or new_intent"
            )
        if (
            self.link_type in {"candidate", "task"}
            and not str(self.link_id or "").strip()
        ):
            raise ValueError(
                "existing work target requires one exact non-empty link_id"
            )
        if (
            self.link_type == "new_intent"
            and self.event_type == "create"
            and not any(
                item.field == "title"
                and item.operation in {"set", "supersede"}
                and str(item.value or "").strip()
                for item in self.field_ops
            )
        ):
            raise ValueError("new_intent create requires a title field operation")
        if (
            self.task_kind == "calendar_change"
            and self.execution_trigger == "actual_reschedule"
            and not any(
                item.field == "scope"
                and item.operation in {"set", "supersede", "add"}
                and str(item.value or "").strip()
                for item in self.field_ops
            )
        ):
            raise ValueError(
                "actual_reschedule requires a bounded calendar scope"
            )
        return self

    def to_task_delta(self) -> TaskDelta:
        return TaskDelta.model_validate(self.model_dump(exclude={
            "intent_key", "execution_triggers", "execution_trigger",
            "execution_directive",
        }))


class InteractionProposal(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    action: InteractionAction
    timing_basis: InteractionTimingBasis = "explicit_user_question"
    target_scope: Literal["group", "private", "agent_only"]
    source_delta_indexes: tuple[int, ...] = ()
    target_agent_refs: tuple[str, ...] = ()
    evidence_message_ids: tuple[str, ...]
    # Diagnostic prose is not semantic authority. Keep it bounded for storage,
    # but do not discard an otherwise valid action because a provider emitted
    # a descriptive code instead of the requested compact label.
    reason_code: str = Field(min_length=1, max_length=256)
    message_draft: str | None = Field(default=None, max_length=1200)
    confidence: float = Field(ge=0, le=1)


class StateProposal(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    proposal_id: str = Field(min_length=1, max_length=96)
    action: StateAction
    source_delta_indexes: tuple[int, ...] = Field(min_length=1, max_length=1)
    evidence_message_ids: tuple[str, ...]
    reason_code: str = Field(min_length=1, max_length=96)
    confidence: float = Field(ge=0, le=1)


class ExecutionProposal(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    proposal_id: str = Field(min_length=1, max_length=96)
    action: ExecutionAction
    source_delta_indexes: tuple[int, ...] = ()
    target_agent_refs: tuple[str, ...] = ()
    required_capabilities: tuple[str, ...] = ()
    effect_level: EffectLevel
    instruction: str | None = Field(default=None, max_length=1600)
    evidence_message_ids: tuple[str, ...]
    reason_code: str = Field(min_length=1, max_length=256)
    confidence: float = Field(ge=0, le=1)

    @model_validator(mode="after")
    def require_single_agent_for_single_dispatch(self) -> "ExecutionProposal":
        if self.action == "dispatch_agent" and len(self.target_agent_refs) != 1:
            raise ValueError("dispatch_agent requires exactly one target Agent")
        return self


class ActionProposalSet(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    interaction: InteractionProposal | None = None
    # State proposals are derived mechanically from formation_signal.
    state: tuple[Any, ...] = ()
    execution: tuple[ExecutionProposal, ...] = ()

    @model_validator(mode="after")
    def require_unique_ids(self) -> "ActionProposalSet":
        if self.state:
            raise ValueError("state proposals are derived and must be empty")
        ids = [item.proposal_id for item in self.execution]
        if len(ids) != len(set(ids)):
            raise ValueError("action proposal ids must be unique per message")
        return self


class UnifiedMessageObservation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message_id: str
    message_acts: list[MessageAct] = Field(default_factory=list)
    task_deltas: list[ObservedTaskDelta] = Field(default_factory=list)
    context_links: list[IntentContextLink] = Field(default_factory=list)
    participation: ParticipationAssessment = Field(
        default_factory=ParticipationAssessment
    )
    proposals: ActionProposalSet = Field(default_factory=ActionProposalSet)

    @property
    def event_intent_keys(self) -> list[str]:
        return [item.intent_key for item in self.task_deltas]

    @model_validator(mode="after")
    def validate_local_references(self) -> "UnifiedMessageObservation":
        count = len(self.task_deltas)
        identities = [
            (
                f"{delta.link_type}:{delta.link_id}"
                if delta.link_type in {"candidate", "task"} and delta.link_id
                else f"intent:{delta.intent_key}"
            )
            for delta in self.task_deltas
        ]
        if len(identities) != len(set(identities)):
            raise ValueError(
                "one message must combine duplicate work identity into one TaskDelta"
            )
        intent_keys = [delta.intent_key for delta in self.task_deltas]
        if len(intent_keys) != len(set(intent_keys)):
            raise ValueError(
                "one message must combine duplicate intent_key into one TaskDelta"
            )
        for proposal in (
            *((self.proposals.interaction,) if self.proposals.interaction else ()),
            *self.proposals.execution,
        ):
            indexes = proposal.source_delta_indexes
            if len(indexes) != len(set(indexes)):
                raise ValueError("proposal source_delta_indexes must be unique")
            if any(index < 0 or index >= count for index in indexes):
                raise ValueError("proposal references an unknown task_delta index")
        indexes = self.participation.work_delta_indexes
        if len(indexes) != len(set(indexes)):
            raise ValueError("participation work_delta_indexes must be unique")
        if any(index < 0 or index >= count for index in indexes):
            raise ValueError("participation references an unknown task_delta index")
        return self

    def to_compatibility_intent_result(self) -> IntentResult:
        delta = IntentDeltaResult(
            is_task_related=bool(self.task_deltas or self.context_links),
            message_role_in_task=_derive_message_role(self.task_deltas),
            task_deltas=[item.to_task_delta() for item in self.task_deltas],
            context_links=copy.deepcopy(self.context_links),
            collaboration_signal=CollaborationSignal(kind="none", confidence=1.0),
        )
        result = intent_delta_to_legacy(delta)
        result.message_acts = copy.deepcopy(self.message_acts)
        return result


# Compatibility name for stored snapshots and public imports.  New policy and
# runtime code imports UnifiedMessageObservation instead of a pipeline version.
UnifiedMessageObservationV6 = UnifiedMessageObservation


def _derive_message_role(deltas: list[ObservedTaskDelta]) -> str:
    if not deltas:
        return "irrelevant"
    first = deltas[0]
    if first.event_type == "cancel":
        return "cancel_task"
    if first.event_type == "assign":
        return "assign_owner"
    if first.event_type == "deadline_change":
        return "set_deadline"
    if first.event_type == "decision":
        return "decision"
    if first.link_type == "new_intent" and first.event_type == "create":
        return "new_task"
    return "update_task"


__all__ = [
    "ActionProposalSet",
    "EffectLevel",
    "ExecutionDirective",
    "ExecutionProposal",
    "InteractionProposal",
    "InteractionTimingBasis",
    "ObservedTaskDelta",
    "ParticipationAssessment",
    "StateProposal",
    "UnifiedMessageObservation",
    "UnifiedMessageObservationV6",
]
