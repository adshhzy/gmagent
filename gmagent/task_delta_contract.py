from __future__ import annotations

"""Canonical, non-duplicating intent contract.

The historical v2 contract asks a model to project the same fact through
``task_description``, ``affected_fields`` and (for collections)
``field_mutations``.  TaskDelta v3 makes one field operation the sole semantic
source.  The adapters in this module are deliberately deterministic: they do
not paraphrase, infer identity, choose policy, or discard conflicting facts.
"""

from copy import deepcopy
from typing import Any, Literal, get_args

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .business_state import BusinessStateObservation, business_state_provider_schema

from .schema import (
    CollaborationIntent,
    ContextLink,
    ContextLinkRelation,
    FactValueMode,
    ExecutionCommitment,
    FieldMutation,
    FieldMutationOperation,
    GmAgentDecision,
    IntentResult,
    MessageRoleType,
    ModelExecutionDecision,
    ReasonCode,
    StructuredTaskDescription,
    TaskEvent,
    TaskEventOperation,
    TaskEventType,
    TaskFormationSignal,
    TaskKind,
    TaskLinkType,
    UserExecutionPlan,
    WorkParentLinkType,
    WorkRelation,
)


TaskDeltaField = Literal[
    "title",
    "objective",
    "deliverable",
    "owner",
    "participants",
    "deadline",
    "priority",
    "scope",
    "inputs",
    "execution_steps",
    "acceptance_criteria",
    "constraints",
    "dependency",
    "risk",
]

TaskDeltaOperation = Literal["add", "set", "supersede", "remove"]
# Provider-authored TaskDelta is observation-only. Historical adapters may
# still carry ``commit_update`` into the compatibility DTO, but the model tool
# schema never grants commit authority.
TaskDeltaModelStateOperation = Literal[
    "propose_update",
    "require_confirmation",
]
TaskDeltaInputLinkType = Literal["new_intent", "goal", "candidate", "task"]
CollaborationSignalKind = Literal[
    "none",
    "direct_answer_request",
    "blocking_ambiguity",
    "material_risk",
    "coordination_change",
    "agent_handoff",
]
CollaborationWorkRefType = Literal[
    "none",
    "goal",
    "candidate",
    "task",
    "task_delta",
]

_SCALAR_FIELDS = {
    "title", "objective", "deliverable", "owner", "deadline", "priority",
}
_COLLECTION_FIELDS = {
    "participants", "scope", "inputs", "execution_steps",
    "acceptance_criteria", "constraints", "dependency", "risk",
}
_LEGACY_COLLECTION_FIELD = {
    "scope": "scope",
    "inputs": "inputs",
    "execution_steps": "execution_steps",
    "acceptance_criteria": "acceptance_criteria",
    "constraints": "constraints",
    "dependency": "dependencies",
    "risk": "risks",
}
_LEGACY_AFFECTED_FIELD = {
    "dependency": "dependency",
    "risk": "risk",
}
_KNOWN_REASON_CODES = set(get_args(ReasonCode))
_PRIORITY_VALUES = {"low", "normal", "high", "urgent"}


class TaskFieldOperation(BaseModel):
    """One fact change, represented once."""

    model_config = ConfigDict(extra="forbid")

    field: TaskDeltaField
    operation: TaskDeltaOperation
    value: str | None = None
    semantic_key: str = ""
    conflict_key: str | None = None
    target_fact_ids: list[str] = Field(default_factory=list)
    evidence_message_ids: list[str] = Field(default_factory=list)
    reason: str = ""

    @model_validator(mode="after")
    def validate_operation(self) -> "TaskFieldOperation":
        if self.operation == "remove":
            if (
                self.value is None
                and not self.target_fact_ids
                and not str(self.semantic_key or "").strip()
            ):
                raise ValueError(
                    "remove requires semantic_key, value or target_fact_ids"
                )
        elif not str(self.value or "").strip():
            raise ValueError(f"{self.operation} requires a non-empty value")
        if (
            self.field == "priority"
            and self.operation != "remove"
            and str(self.value or "").strip() not in _PRIORITY_VALUES
        ):
            raise ValueError(
                "priority value must be low, normal, high or urgent; "
                "put prioritization criteria in constraints"
            )
        if self.field in _SCALAR_FIELDS and self.operation == "add":
            raise ValueError(f"scalar field {self.field} must use set or supersede")
        if (
            self.field == "deadline"
            and self.operation != "remove"
            and _is_non_work_item_time_key(self.semantic_key)
        ):
            raise ValueError(
                "a milestone-scoped time cannot be written to the work item's "
                "deadline; encode it as an execution step/dependency, or create "
                "a child_work item when it is independently trackable"
            )
        if self.field in _SCALAR_FIELDS:
            # Scalar uniqueness is a schema fact, not an LLM judgment.
            self.conflict_key = f"scalar:{self.field}"
        elif not str(self.conflict_key or "").strip():
            self.conflict_key = None
        self.target_fact_ids = list(dict.fromkeys(self.target_fact_ids))
        self.evidence_message_ids = list(dict.fromkeys(self.evidence_message_ids))
        return self

    @property
    def value_mode(self) -> FactValueMode:
        return "exclusive" if self.conflict_key else "additive"

    @property
    def conflict_group(self) -> str | None:
        return self.conflict_key


def _is_non_work_item_time_key(value: Any) -> bool:
    """Recognize typed keys that explicitly scope time below the work item.

    This is a contract invariant over the model-authored semantic key, not an
    attempt to reinterpret the original natural-language message.  A provider
    may call a step estimate ``failure_split_eta`` rather than using the
    documented ``milestone.*`` namespace; either spelling still cannot occupy
    the single work-item deadline slot.
    """

    key = str(value or "").strip().lower()
    if not key:
        return False
    segments = {
        item
        for item in key.replace("-", ".").replace("_", ".").split(".")
        if item
    }
    return bool(
        key.startswith(("milestone.", "step.", "checkpoint.", "phase."))
        or segments.intersection({"eta", "duration", "estimate", "milestone", "checkpoint"})
    )


class TaskDelta(BaseModel):
    """A task event whose affected fields are derived from its operations."""

    model_config = ConfigDict(extra="forbid")

    event_type: TaskEventType
    operation: TaskEventOperation
    # ``goal`` is a legal semantic identity reference at the model boundary.
    # It is never passed to the task reducer as a writable object: the legacy
    # adapter below projects it to an unresolved new-intent shell and exposes
    # an exact ContextLink for WorkIdentityResolver.  This keeps schema parsing
    # structural and moves referential integrity to its owning layer.
    link_type: TaskDeltaInputLinkType
    link_id: str | None
    work_relation: WorkRelation | None = None
    parent_link_type: WorkParentLinkType | None = None
    parent_link_id: str | None = None
    task_kind: TaskKind = "general"
    # Exact capability identifiers observed from the supplied group
    # directory.  This is a task requirement, not an Agent recommendation:
    # deterministic policy remains the sole assignment authority.
    required_capabilities: list[str] = Field(default_factory=list)
    formation_signal: TaskFormationSignal
    # Observation of the speaker's execution commitment, never authority.
    # Authorization is compiled later from actor, exact work identity and the
    # member directory.  The default keeps historical DTOs readable; V5.2's
    # strict provider schema requires the model to state it explicitly.
    execution_commitment: ExecutionCommitment = "none"
    field_ops: list[TaskFieldOperation] = Field(default_factory=list)
    business_state: BusinessStateObservation | None = None
    user_execution_plan: UserExecutionPlan | None = None
    evidence_message_ids: list[str] = Field(default_factory=list)
    reason_codes: list[str] = Field(default_factory=list)
    reason_summary: str = ""
    # Confidence is not execution authority, but it remains required in the
    # typed contract. Provider transport may inject an audited conservative
    # 0.75 only for an otherwise unmistakable TaskDelta; direct validation and
    # all business/identity fields remain strict.  Never default it to zero:
    # legacy formation would silently ignore the complete delta.
    confidence: float = Field(ge=0, le=1)

    @model_validator(mode="before")
    @classmethod
    def derive_terminal_formation_signal(cls, value: Any) -> Any:
        """Derive the redundant Candidate rejection signal from cancellation.

        ``event_type=cancel`` is the authoritative lifecycle instruction.  A
        Candidate cannot be cancelled without being rejected, so requiring an
        LLM to repeat that same fact in ``formation_signal`` creates a brittle
        cross-field agreement check without adding information.  Keep the
        public field during the v3 migration, but derive its only legal value
        at the contract boundary instead of rejecting an otherwise complete
        cancellation event.

        This does not infer cancellation: the explicit-cancellation evidence
        validator below still fails closed when the user did not actually
        cancel the referenced work.
        """

        if not isinstance(value, dict):
            return value
        if value.get("event_type") != "cancel" or value.get("link_type") != "candidate":
            return value
        normalized = dict(value)
        normalized["formation_signal"] = "task_rejected"
        return normalized

    @model_validator(mode="after")
    def enforce_identity_and_uniqueness(self) -> "TaskDelta":
        if self.business_state is not None and not self.business_state.evidence_ids().issubset(set(self.evidence_message_ids)):
            raise ValueError("business evidence must be included in TaskDelta evidence_message_ids")
        if self.business_state is not None and self.event_type == "block":
            if not any(gate.status == "active" and gate.scope == "workstream" for gate in self.business_state.gates):
                raise ValueError("stage-only business gate cannot emit a whole-work block event")
        self.required_capabilities = list(dict.fromkeys(
            str(item).strip()
            for item in self.required_capabilities
            if str(item or "").strip()
        ))
        if self.event_type == "cancel" or self.formation_signal == "task_rejected":
            self.execution_commitment = "cancellation"
        if self.work_relation is None:
            # Transitional structural default for historical v3 fixtures. The
            # provider schema requires an explicit value, so native traffic is
            # still observable and v4-ready.
            self.work_relation = (
                "independent_work"
                if self.link_type == "new_intent"
                else "same_work"
            )
        if self.work_relation == "child_work":
            if self.link_type != "new_intent":
                raise ValueError(
                    "child_work is declared only when creating a new work item; "
                    "updates to an existing identity use same_work"
                )
            # An absent or stale parent is a referential-integrity verdict, not
            # a transport/schema failure.  Keep the model observation intact so
            # WorkIdentityResolver can quarantine it as
            # ``invalid_child_parent_unresolved`` and persist an
            # UnresolvedObservation.  Rejecting it here made one ambiguous
            # message abort the remaining ordered group conversation after all
            # bounded retries, even though no unsafe state write was necessary.
            # The identity layer still requires an exact runtime parent before
            # this delta becomes reducer-eligible.
            if (
                self.parent_link_type
                and str(self.parent_link_id or "").strip()
                and self.parent_link_type == self.link_type
                and str(self.parent_link_id) == str(self.link_id or "")
            ):
                raise ValueError("child_work cannot be its own parent")
        else:
            self.parent_link_type = None
            self.parent_link_id = None
        if self.work_relation == "independent_work" and self.link_type != "new_intent":
            raise ValueError(
                "independent_work must use link_type new_intent; updates use same_work"
            )
        if self.link_type == "new_intent":
            self.link_id = None
        if self.link_type in {"new_intent", "candidate"} and self.operation == "commit_update":
            self.operation = "require_confirmation"
            if "requires_human_confirmation" not in self.reason_codes:
                self.reason_codes.append("requires_human_confirmation")
        if (
            self.link_type == "goal"
            and self.event_type not in {"cancel", "block", "approval_required"}
            and self.operation == "commit_update"
            and self.formation_signal != "task_confirmed"
        ):
            raise ValueError(
                "Goal commit_update is reserved for promotion and requires "
                "formation_signal task_confirmed; ordinary Goal facts use "
                "propose_update"
            )
        reason_code_set = set(self.reason_codes)
        if self.event_type == "cancel" and "explicit_cancellation" not in reason_code_set:
            raise ValueError(
                "event_type cancel requires explicit_cancellation evidence; "
                "a rejection, boundary or blocker must use update/block unless "
                "the referenced work itself is explicitly cancelled"
            )
        if (
            self.event_type == "cancel"
            and self.link_type == "new_intent"
            and len(self.evidence_message_ids) < 2
        ):
            raise ValueError(
                "cancelling unresolved new_intent requires current and prior "
                "proposal evidence so WorkIdentityResolver can bind one exact "
                "persisted lineage; cancellation cannot create fresh work"
            )
        if (
            self.link_type == "goal"
            and self.event_type not in {"cancel", "block", "approval_required"}
            and self.operation == "commit_update"
            and {
                "explicit_decision",
                "authorized_decision",
                "consensus_reached",
            }.issubset(reason_code_set)
            and self.formation_signal != "task_confirmed"
        ):
            raise ValueError(
                "an authorized decision that commits a durable Goal requires "
                "formation_signal task_confirmed"
            )
        if (
            self.link_type == "candidate"
            and self.event_type not in {"cancel", "block", "approval_required"}
            and {
                "explicit_decision",
                "authorized_decision",
                "agent_task_runnable",
            }.issubset(reason_code_set)
            and self.formation_signal != "task_confirmed"
        ):
            raise ValueError(
                "an authorized runnable Candidate decision requires "
                "formation_signal task_confirmed"
            )
        scalar_seen: set[str] = set()
        operation_ids: set[tuple[Any, ...]] = set()
        for item in self.field_ops:
            identity = (
                item.field,
                item.operation,
                item.value,
                tuple(item.target_fact_ids),
                item.semantic_key,
            )
            if identity in operation_ids:
                raise ValueError(f"duplicate field operation: {identity!r}")
            operation_ids.add(identity)
            if item.field in _SCALAR_FIELDS:
                if item.field in scalar_seen:
                    raise ValueError(
                        f"multiple current values for scalar field {item.field}"
                    )
                scalar_seen.add(item.field)
        # ``reason_codes`` are diagnostics, never a second semantic source.
        # Readiness owns missing required fields.  Rejecting an otherwise
        # useful delta because a diagnostic label mentions a deadline made a
        # redundant label more authoritative than the actual field_ops and
        # caused whole-message retries without improving safety.
        # Task-family completeness is intentionally not a transport invariant.
        # A provider may represent calendar parameters as deadline/participants
        # or as constraints; requiring one redundant spelling here used to
        # reject the entire micro-batch. task_readiness owns the typed
        # completeness verdict and can safely keep an incomplete observation
        # non-runnable without discarding it.
        if self.user_execution_plan is not None and any(
            item.field == "execution_plan" for item in self.field_ops  # type: ignore[comparison-overlap]
        ):
            raise ValueError("execution plan must be represented only once")
        self.evidence_message_ids = list(dict.fromkeys(self.evidence_message_ids))
        self.reason_codes = list(dict.fromkeys(self.reason_codes))
        return self

    @property
    def affected_fields(self) -> list[str]:
        values = [
            _LEGACY_AFFECTED_FIELD.get(item.field, item.field)
            for item in self.field_ops
        ]
        if self.user_execution_plan is not None:
            values.append("execution_plan")
        if self.event_type in {"cancel", "block", "unblock"}:
            values.append("status")
        if self.event_type == "approval_required":
            values.append("approval")
        return list(dict.fromkeys(values))


class CollaborationSignal(BaseModel):
    """Model-observed collaboration need, not an action authorization."""

    model_config = ConfigDict(extra="forbid")

    kind: CollaborationSignalKind
    target_user: str | None = None
    target_scope: Literal["group", "private", "agent_only"] = "agent_only"
    urgency: Literal["low", "medium", "high"] = "low"
    # Collaboration is an observation about a concrete work item, not a free
    # floating request to speak.  Existing work uses its exact runtime ID;
    # collaboration introduced by this same response may instead reference the
    # zero-based TaskDelta index.  ``none`` is explicit and remains available
    # when the model cannot prove an identity, so the semantic validator can
    # retry or quarantine without guessing from prose.
    work_ref_type: CollaborationWorkRefType = "none"
    work_ref_id: str | None = None
    task_delta_index: int | None = Field(default=None, ge=0)
    blocking_fields: list[TaskDeltaField] = Field(default_factory=list)
    evidence_message_ids: list[str] = Field(default_factory=list)
    reason_codes: list[str] = Field(default_factory=list)
    reason: str = ""
    confidence: float = Field(ge=0, le=1)

    @model_validator(mode="after")
    def enforce_work_reference_shape(self) -> "CollaborationSignal":
        if self.work_ref_type in {"goal", "candidate", "task"}:
            if not str(self.work_ref_id or "").strip():
                raise ValueError(
                    f"{self.work_ref_type} collaboration reference requires work_ref_id"
                )
            if self.task_delta_index is not None:
                raise ValueError(
                    "existing-work collaboration reference cannot use task_delta_index"
                )
        elif self.work_ref_type == "task_delta":
            if self.task_delta_index is None:
                raise ValueError(
                    "task_delta collaboration reference requires task_delta_index"
                )
            if self.work_ref_id is not None:
                raise ValueError(
                    "task_delta collaboration reference cannot use work_ref_id"
                )
        else:
            self.work_ref_id = None
            self.task_delta_index = None
        if (
            self.kind == "none"
            and self.urgency in {"medium", "high"}
            and self.blocking_fields
            and {
                "risk_or_blocker",
                "blocking_ambiguity",
                "downstream_dependency_impact",
            }.intersection(self.reason_codes)
        ):
            raise ValueError(
                "collaboration kind none contradicts medium/high urgency, "
                "blocking_fields and blocker reason_codes; emit the matching "
                "typed collaboration kind or remove the actionable evidence"
            )
        self.blocking_fields = list(dict.fromkeys(self.blocking_fields))
        self.evidence_message_ids = list(dict.fromkeys(self.evidence_message_ids))
        self.reason_codes = list(dict.fromkeys(self.reason_codes))
        return self


class IntentContextLink(BaseModel):
    """A model identity reference whose diagnostic tags remain lossless."""

    model_config = ConfigDict(extra="forbid")

    link_type: Literal["goal", "candidate", "task"]
    link_id: str | None
    task_title: str
    relation: ContextLinkRelation = "references"
    reason_codes: list[str] = Field(default_factory=list)
    confidence: float = Field(ge=0, le=1)


class IntentDeltaResult(BaseModel):
    """The v3 model response before deterministic policy/reducer processing."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["3.0"] = "3.0"
    is_task_related: bool
    message_role_in_task: MessageRoleType
    task_deltas: list[TaskDelta] = Field(default_factory=list)
    context_links: list[IntentContextLink] = Field(default_factory=list)
    collaboration_signal: CollaborationSignal
    # Deprecated compatibility field.  Task extraction is observation-only;
    # direct Agent addressing is owned by the lightweight MessageAct stage and
    # outward behavior is owned by PolicyVerdict.  The provider schema omits
    # this field, while historical fixtures may still provide it during the
    # migration window.
    execution_decision: ModelExecutionDecision = Field(
        default_factory=ModelExecutionDecision,
        exclude=True,
    )

    @model_validator(mode="before")
    @classmethod
    def discard_legacy_execution_decision(cls, value: Any) -> Any:
        if not isinstance(value, dict) or "execution_decision" not in value:
            return value
        normalized = dict(value)
        normalized.pop("execution_decision", None)
        return normalized


def intent_delta_to_legacy(value: IntentDeltaResult) -> IntentResult:
    """Project v3 into the v2 runtime without inventing semantic content."""

    events = [_delta_to_legacy_event(delta) for delta in value.task_deltas]
    collaboration_intents, decision, should_speak = _legacy_collaboration_view(
        value.collaboration_signal
    )
    context_links = [
        ContextLink(
            link_type=item.link_type,
            link_id=item.link_id,
            task_title=item.task_title,
            relation=item.relation,
            reason_codes=_legacy_reason_codes(item.reason_codes),
            confidence=item.confidence,
        )
        for item in value.context_links
        if str(item.link_id or "").strip()
    ]
    for delta in value.task_deltas:
        if delta.link_type != "goal" or not str(delta.link_id or "").strip():
            continue
        title = next(
            (
                str(item.value or "").strip()
                for item in delta.field_ops
                if item.field in {"title", "objective", "deliverable"}
                and str(item.value or "").strip()
            ),
            "",
        )
        identity = ("goal", str(delta.link_id), title)
        if any(
            (item.link_type, str(item.link_id), item.task_title) == identity
            for item in context_links
        ):
            continue
        context_links.append(ContextLink(
            link_type="goal",
            link_id=str(delta.link_id),
            task_title=title,
            relation="references",
            reason_codes=["context_reference"],
            confidence=delta.confidence,
        ))
    result = IntentResult(
        is_task_related=value.is_task_related,
        message_role_in_task=value.message_role_in_task,
        task_events=events,
        context_links=context_links,
        collaboration_intents=collaboration_intents,
        should_gm_agent_speak=should_speak,
        gm_agent_decision=decision,
        execution_decision=deepcopy(value.execution_decision),
    )
    # Retained outside normal dumps/persistence.  During migration this is the
    # authoritative shadow value used to verify that the legacy projection has
    # not changed or silently dropped model semantics.
    result.canonical_task_deltas = [item.model_dump() for item in value.task_deltas]
    result.canonical_collaboration_signal = value.collaboration_signal.model_dump()
    result.canonical_context_links = [item.model_dump() for item in value.context_links]
    return result


def legacy_to_intent_delta(value: IntentResult) -> IntentDeltaResult:
    """Create a canonical v3 shadow projection from a historical v2 result."""

    return IntentDeltaResult(
        is_task_related=value.is_task_related,
        message_role_in_task=value.message_role_in_task,
        task_deltas=[_legacy_event_to_delta(item) for item in value.task_events],
        context_links=[
            IntentContextLink(
                link_type=item.link_type,
                link_id=item.link_id,
                task_title=item.task_title,
                relation=item.relation,
                reason_codes=[str(code) for code in item.reason_codes],
                confidence=item.confidence,
            )
            for item in value.context_links
        ],
        collaboration_signal=_legacy_to_collaboration_signal(value),
        execution_decision=deepcopy(value.execution_decision),
    )


def _legacy_reason_codes(values: list[str]) -> list[ReasonCode]:
    return [
        value  # type: ignore[misc]
        for value in dict.fromkeys(values)
        if value in _KNOWN_REASON_CODES
    ]


def _legacy_collaboration_view(
    signal: CollaborationSignal,
) -> tuple[list[CollaborationIntent], GmAgentDecision, bool]:
    action_by_signal = {
        "none": "silence",
        # Direct answering belongs to the execution/goal lane.  Keeping the GM
        # collaboration lane silent prevents two replies for one user request.
        "direct_answer_request": "silence",
        "blocking_ambiguity": "ask_clarification",
        "material_risk": "risk_reminder",
        "coordination_change": "group_sync",
        # This is only a proposal.  Existing deterministic policy is the sole
        # authority that may promote it to create_agent_task.
        "agent_handoff": "suggest_agent_task",
    }
    intent_by_signal = {
        "none": "no_action",
        "direct_answer_request": "no_action",
        "blocking_ambiguity": "ask_clarification",
        "material_risk": "remind",
        "coordination_change": "group_sync",
        "agent_handoff": "assign",
    }
    action = action_by_signal[signal.kind]
    external, internal = {
        "silence": ("none", "ignore"),
        "ask_clarification": ("group_message", "clarify"),
        "risk_reminder": ("group_message", "remind"),
        "group_sync": ("group_message", "sync"),
        "suggest_agent_task": ("suggest_agent", "suggest_agent"),
    }[action]
    should_speak = external in {"group_message", "private_message", "suggest_agent", "escalate"}
    intent = CollaborationIntent(
        intent_type=intent_by_signal[signal.kind],  # type: ignore[arg-type]
        target_user=signal.target_user,
        target_scope=signal.target_scope,
        reason=signal.reason,
        reason_codes=_legacy_reason_codes(signal.reason_codes),
        urgency=signal.urgency,
        confidence=signal.confidence,
    )
    decision = GmAgentDecision(
        action=action,  # type: ignore[arg-type]
        external_action=external,  # type: ignore[arg-type]
        internal_policy=internal,  # type: ignore[arg-type]
        state_effect="none",
        target_scope=signal.target_scope,
        message_draft=None,
        reason=signal.reason,
        reason_codes=_legacy_reason_codes(signal.reason_codes),
        confidence=signal.confidence,
    )
    return [intent], decision, should_speak


def _legacy_to_collaboration_signal(value: IntentResult) -> CollaborationSignal:
    action = value.gm_agent_decision.action
    kind = {
        "ask_clarification": "blocking_ambiguity",
        "private_confirm": "blocking_ambiguity",
        "risk_reminder": "material_risk",
        "escalate": "material_risk",
        "group_sync": "coordination_change",
        "create_agent_task": "agent_handoff",
        "suggest_agent_task": "agent_handoff",
    }.get(action, "none")
    decision = value.gm_agent_decision
    return CollaborationSignal(
        kind=kind,  # type: ignore[arg-type]
        target_user=(
            value.collaboration_intents[0].target_user
            if value.collaboration_intents
            else None
        ),
        target_scope=decision.target_scope,
        urgency=(
            value.collaboration_intents[0].urgency
            if value.collaboration_intents
            else "low"
        ),
        reason_codes=decision.reason_codes,
        reason=decision.reason,
        confidence=decision.confidence,
    )


def _delta_to_legacy_event(delta: TaskDelta) -> TaskEvent:
    description = StructuredTaskDescription()
    mutations: list[FieldMutation] = []
    affected = delta.affected_fields
    for item in delta.field_ops:
        if item.field in _SCALAR_FIELDS:
            if item.operation == "remove":
                # v2 cannot encode removal of scalar projections.  The full
                # operation remains in ``canonical_task_deltas`` and the
                # shadow verifier reports the legacy capability gap.
                continue
            if item.field == "priority":
                description.priority = str(item.value)  # type: ignore[assignment]
            else:
                setattr(description, item.field, item.value)
            continue
        if item.field == "participants":
            if item.operation != "remove" and item.value:
                description.participants.append(item.value)
            continue
        legacy_field = _LEGACY_COLLECTION_FIELD[item.field]
        if item.operation != "remove" and item.value:
            getattr(description, legacy_field).append(item.value)
        mutations.append(FieldMutation(
            field=legacy_field,  # type: ignore[arg-type]
            operation=item.operation,
            semantic_key=item.semantic_key or item.field,
            value_mode=item.value_mode,
            conflict_group=item.conflict_key,
            value=item.value,
            target_fact_ids=item.target_fact_ids,
            reason=item.reason,
            evidence_message_ids=item.evidence_message_ids,
        ))
    description.user_execution_plan = deepcopy(delta.user_execution_plan)
    if description.title == "未命名任务":
        # A title is a display/index label in the legacy store. Reuse an exact
        # model-authored scalar rather than inventing wording or persisting an
        # unusable placeholder.
        description.title = (
            str(description.objective or "").strip()
            or str(description.deliverable or "").strip()
            or description.title
        )
    reducer_link_type: TaskLinkType = (
        delta.link_type
        if delta.link_type in {"candidate", "task"}
        and str(delta.link_id or "").strip()
        else "new_intent"
    )
    reducer_link_id = delta.link_id if reducer_link_type != "new_intent" else None
    event = TaskEvent(
        event_type=delta.event_type,
        operation=delta.operation,
        affected_fields=affected,  # type: ignore[arg-type]
        link_type=reducer_link_type,
        link_id=reducer_link_id,
        work_relation=delta.work_relation or "same_work",
        parent_link_type=delta.parent_link_type,
        parent_link_id=delta.parent_link_id,
        task_kind=delta.task_kind,
        required_capabilities=delta.required_capabilities,
        formation_signal=delta.formation_signal,
        execution_commitment=delta.execution_commitment,
        task_description=description,
        field_mutations=mutations,
        business_state=deepcopy(delta.business_state),
        evidence_message_ids=delta.evidence_message_ids,
        reason_codes=_legacy_reason_codes(delta.reason_codes),
        reason_summary=delta.reason_summary,
        confidence=delta.confidence,
    )
    # TaskEvent's legacy validator cannot represent scalar removal.  Preserve
    # its affected-field signal for observability; the v3 reducer will own this
    # operation before the migration flag becomes generally available.
    for field in affected:
        if field not in event.affected_fields:
            event.affected_fields.append(field)  # type: ignore[arg-type]
    return event


def _legacy_event_to_delta(event: TaskEvent) -> TaskDelta:
    operations: list[TaskFieldOperation] = []
    description = event.task_description
    scalar_values = {
        "title": description.title,
        "objective": description.objective,
        "deliverable": description.deliverable,
        "owner": description.owner,
        "deadline": description.deadline,
        "priority": description.priority,
    }
    for field, value in scalar_values.items():
        should_include = field in event.affected_fields
        if field == "title" and event.link_type == "new_intent":
            should_include = bool(value and value != "未命名任务")
        if not should_include or value in (None, ""):
            continue
        operations.append(TaskFieldOperation(
            field=field,  # type: ignore[arg-type]
            operation="set",
            value=str(value),
            semantic_key=field,
            evidence_message_ids=event.evidence_message_ids,
            reason=event.reason_summary,
        ))
    if "participants" in event.affected_fields:
        for participant in description.participants:
            operations.append(TaskFieldOperation(
                field="participants",
                operation="add",
                value=participant,
                semantic_key="participant",
                evidence_message_ids=event.evidence_message_ids,
                reason=event.reason_summary,
            ))

    mutation_keys: set[tuple[str, str | None, str, tuple[str, ...]]] = set()
    for mutation in event.field_mutations:
        canonical = {
            "dependencies": "dependency",
            "risks": "risk",
        }.get(mutation.field, mutation.field)
        key = (
            canonical,
            mutation.value,
            mutation.operation,
            tuple(mutation.target_fact_ids),
        )
        mutation_keys.add(key)
        operations.append(TaskFieldOperation(
            field=canonical,  # type: ignore[arg-type]
            operation=mutation.operation,
            value=mutation.value,
            semantic_key=mutation.semantic_key,
            conflict_key=(
                mutation.conflict_group
                if mutation.value_mode == "exclusive"
                else None
            ),
            target_fact_ids=mutation.target_fact_ids,
            evidence_message_ids=(
                mutation.evidence_message_ids or event.evidence_message_ids
            ),
            reason=mutation.reason,
        ))
    for canonical, legacy in _LEGACY_COLLECTION_FIELD.items():
        if canonical == "participants":
            continue
        for text in getattr(description, legacy):
            key = (canonical, text, "add", ())
            if key in mutation_keys:
                continue
            operations.append(TaskFieldOperation(
                field=canonical,  # type: ignore[arg-type]
                operation="add",
                value=text,
                semantic_key=canonical,
                evidence_message_ids=event.evidence_message_ids,
                reason=event.reason_summary,
            ))
    return TaskDelta(
        event_type=event.event_type,
        operation=event.operation,
        link_type=event.link_type,
        link_id=event.link_id,
        work_relation=(
            "independent_work"
            if event.link_type == "new_intent"
            and event.work_relation == "same_work"
            else event.work_relation
        ),
        parent_link_type=event.parent_link_type,
        parent_link_id=event.parent_link_id,
        task_kind=event.task_kind,
        required_capabilities=event.required_capabilities,
        formation_signal=event.formation_signal,
        execution_commitment=event.execution_commitment,
        field_ops=operations,
        business_state=deepcopy(event.business_state),
        user_execution_plan=deepcopy(description.user_execution_plan),
        evidence_message_ids=event.evidence_message_ids,
        reason_codes=event.reason_codes,
        reason_summary=event.reason_summary,
        confidence=event.confidence,
    )


def _strict_object(properties: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": list(properties),
        "properties": properties,
    }


def _enum_schema(literal: Any) -> dict[str, Any]:
    return {"type": "string", "enum": list(get_args(literal))}


def build_intent_delta_output_schema() -> dict[str, Any]:
    """Build the strict provider schema while reusing stable v2 leaf types."""

    from .schema import INTENT_OUTPUT_SCHEMA, USER_EXECUTION_PLAN_SCHEMA

    old = INTENT_OUTPUT_SCHEMA["properties"]
    field_operation = _strict_object({
        "field": _enum_schema(TaskDeltaField),
        "operation": _enum_schema(TaskDeltaOperation),
        "value": {"type": ["string", "null"]},
        "semantic_key": {"type": "string"},
        "conflict_key": {"type": ["string", "null"]},
        "target_fact_ids": {"type": "array", "items": {"type": "string"}},
        "evidence_message_ids": {"type": "array", "items": {"type": "string"}},
        "reason": {"type": "string"},
    })
    task_delta = _strict_object({
        "event_type": _enum_schema(TaskEventType),
        "operation": _enum_schema(TaskDeltaModelStateOperation),
        "link_type": _enum_schema(TaskDeltaInputLinkType),
        "link_id": {"type": ["string", "null"]},
        "work_relation": _enum_schema(WorkRelation),
        "parent_link_type": {
            "type": ["string", "null"],
            "enum": [*get_args(WorkParentLinkType), None],
        },
        "parent_link_id": {"type": ["string", "null"]},
        "task_kind": _enum_schema(TaskKind),
        "required_capabilities": {
            "type": "array",
            "uniqueItems": True,
            "items": {"type": "string", "minLength": 1},
        },
        "formation_signal": _enum_schema(TaskFormationSignal),
        "execution_commitment": _enum_schema(ExecutionCommitment),
        "field_ops": {"type": "array", "items": field_operation},
        "business_state": business_state_provider_schema(),
        "user_execution_plan": {
            "anyOf": [deepcopy(USER_EXECUTION_PLAN_SCHEMA), {"type": "null"}],
        },
        "evidence_message_ids": {"type": "array", "items": {"type": "string"}},
        "reason_codes": {"type": "array", "items": {"type": "string"}},
        "reason_summary": {"type": "string"},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
    })
    collaboration_signal = _strict_object({
        "kind": _enum_schema(CollaborationSignalKind),
        "target_user": {"type": ["string", "null"]},
        "target_scope": {"type": "string", "enum": ["group", "private", "agent_only"]},
        "urgency": {"type": "string", "enum": ["low", "medium", "high"]},
        "work_ref_type": _enum_schema(CollaborationWorkRefType),
        "work_ref_id": {"type": ["string", "null"]},
        "task_delta_index": {"type": ["integer", "null"], "minimum": 0},
        "blocking_fields": {
            "type": "array",
            "items": _enum_schema(TaskDeltaField),
        },
        "evidence_message_ids": {"type": "array", "items": {"type": "string"}},
        "reason_codes": {"type": "array", "items": {"type": "string"}},
        "reason": {"type": "string"},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
    })
    context_link = _strict_object({
        "link_type": {
            "type": "string",
            "enum": ["goal", "candidate", "task"],
        },
        "link_id": {"type": ["string", "null"]},
        "task_title": {"type": "string"},
        "relation": {
            "type": "string",
            "enum": list(get_args(ContextLinkRelation)),
        },
        "reason_codes": {"type": "array", "items": {"type": "string"}},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
    })
    schema = _strict_object({
        "schema_version": {"type": "string", "enum": ["3.0"]},
        "is_task_related": {"type": "boolean"},
        "message_role_in_task": deepcopy(old["message_role_in_task"]),
        "task_deltas": {"type": "array", "items": task_delta},
        "context_links": {"type": "array", "items": context_link},
        "collaboration_signal": collaboration_signal,
    })
    schema["$defs"] = deepcopy(INTENT_OUTPUT_SCHEMA.get("$defs") or {})
    return schema


INTENT_DELTA_OUTPUT_SCHEMA = build_intent_delta_output_schema()


def canonicalize_task_delta_transport_aliases(
    data: Any,
    canonicalizations: list[str],
) -> None:
    """Map only closed-vocabulary synonyms; never alter task facts or policy."""

    if not isinstance(data, dict):
        return
    # The provider occasionally repeats a schema field from an earlier
    # contract at the v3 envelope root.  A null execution plan carries no
    # topology and cannot affect identity, authorization, or task facts, so it
    # is safe to discard at the transport boundary.  A non-null value remains
    # a hard validation error: silently relocating real topology would be a
    # semantic repair.
    if data.get("user_execution_plan", object()) is None:
        data.pop("user_execution_plan", None)
        canonicalizations.append(
            "removed_empty_legacy_root_field:user_execution_plan"
        )

    task_deltas = data.get("task_deltas")
    if (
        isinstance(task_deltas, list)
        and len(task_deltas) == 1
        and isinstance(task_deltas[0], dict)
    ):
        delta = task_deltas[0]
        # A single TaskDelta makes misplaced envelope fields unambiguous. Move
        # them only when the root field is absent (or byte-equivalent); with
        # multiple deltas or conflicting copies validation still fails closed.
        for field_name in ("context_links", "collaboration_signal"):
            if field_name not in delta:
                continue
            nested_value = delta.get(field_name)
            if field_name not in data:
                data[field_name] = delta.pop(field_name)
                canonicalizations.append(
                    "unique_task_delta_envelope_field_projection:"
                    f"{field_name}"
                )
            elif data.get(field_name) == nested_value:
                delta.pop(field_name, None)
                canonicalizations.append(
                    "removed_duplicate_task_delta_envelope_field:"
                    f"{field_name}"
                )

    collaboration = data.get("collaboration_signal")
    if isinstance(collaboration, dict) and collaboration.get("kind") == "none":
        ref_type = str(collaboration.get("work_ref_type") or "none")
        ref_id = str(collaboration.get("work_ref_id") or "").strip()
        delta_index = collaboration.get("task_delta_index")
        malformed_reference = bool(
            (ref_type in {"goal", "candidate", "task"} and not ref_id)
            or (ref_type == "task_delta" and delta_index is None)
            or ref_type not in {
                "none", "goal", "candidate", "task", "task_delta",
            }
        )
        if malformed_reference:
            # ``kind=none`` is the authoritative observation: there is no
            # collaboration obligation. An incomplete optional reference
            # cannot add meaning, so normalize it to the schema's explicit
            # no-reference representation instead of paying for a retry.
            collaboration["work_ref_type"] = "none"
            collaboration["work_ref_id"] = None
            collaboration["task_delta_index"] = None
            canonicalizations.append(
                "normalized_none_collaboration_reference"
            )
    role = data.get("message_role_in_task")
    aliases = {
        "block": "raise_risk",
        "blocked": "raise_risk",
        "unblock": "report_progress",
        "unblocked": "report_progress",
        "progress": "report_progress",
        "clarification": "ask_help",
        "ask_clarification": "ask_help",
        "assign": "assign_owner",
        "constraint": "add_constraint",
        "risk_escalation": "raise_risk",
    }
    canonical = aliases.get(str(role or ""))
    if canonical:
        data["message_role_in_task"] = canonical
        canonicalizations.append(f"transport_role_alias:{role}->{canonical}")
    if (
        isinstance(task_deltas, list)
        and len(task_deltas) == 1
        and isinstance(task_deltas[0], dict)
    ):
        delta = task_deltas[0]
        for field_name in (
            "evidence_message_ids",
            "reason_codes",
            "reason_summary",
            "confidence",
        ):
            if field_name not in data:
                continue
            defaulted_confidence = bool(
                field_name == "confidence"
                and delta.get("confidence") == 0.75
                and any(
                    item.endswith("task_deltas[0].confidence")
                    and item.startswith("defaulted_advisory_confidence:")
                    for item in canonicalizations
                )
            )
            if field_name in delta and not defaulted_confidence:
                continue
            delta[field_name] = data.pop(field_name)
            canonicalizations.append(
                "unique_task_delta_root_field_projection:"
                f"task_deltas[0].{field_name}"
            )
    context_ids_by_type: dict[str, list[str]] = {}
    exact_context_targets: list[tuple[str, str]] = []
    for link in data.get("context_links") or []:
        if not isinstance(link, dict):
            continue
        raw_relation = str(link.get("relation") or "").strip()
        canonical_relation = {
            "update": "references",
            "updates": "references",
            "refine": "references",
            "refines": "references",
        }.get(raw_relation, raw_relation)
        if canonical_relation != raw_relation:
            link["relation"] = canonical_relation
            canonicalizations.append(
                f"context_relation_alias:{raw_relation}->{canonical_relation}"
            )
        link_type = str(link.get("link_type") or "").strip()
        link_id = str(link.get("link_id") or "").strip()
        if link_type in {"goal", "candidate", "task"} and link_id:
            exact_context_targets.append((link_type, link_id))
        if link_type in {"candidate", "task"} and link_id:
            context_ids_by_type.setdefault(link_type, []).append(link_id)
    exact_context_targets = list(dict.fromkeys(exact_context_targets))
    for delta_index, delta in enumerate(data.get("task_deltas") or []):
        if not isinstance(delta, dict):
            continue
        raw_task_kind = str(delta.get("task_kind") or "").strip()
        canonical_task_kind = {
            # Some providers copy the closest Agent capability identifier into
            # this closed field.  The mapping changes no task fact: campaign
            # coordination is the provider spelling of the generic coordination
            # readiness family.
            "campaign_coordination": "coordination_project",
        }.get(raw_task_kind, raw_task_kind)
        if canonical_task_kind != raw_task_kind:
            delta["task_kind"] = canonical_task_kind
            canonicalizations.append(
                "task_kind_alias:"
                f"task_deltas[{delta_index}]:{raw_task_kind}->{canonical_task_kind}"
            )
        raw_event_type = str(delta.get("event_type") or "").strip()
        canonical_event_type = {
            # Closed-vocabulary transport alias. A confirmation is a decision
            # event; formation_signal still decides whether it forms a Task.
            "confirm": "decision",
        }.get(raw_event_type, raw_event_type)
        if canonical_event_type != raw_event_type:
            delta["event_type"] = canonical_event_type
            canonicalizations.append(
                "event_type_alias:"
                f"task_deltas[{delta_index}]:{raw_event_type}->{canonical_event_type}"
            )
        link_type = str(delta.get("link_type") or "").strip()
        if not str(delta.get("work_relation") or "").strip():
            delta["work_relation"] = (
                "independent_work"
                if link_type == "new_intent"
                else "same_work"
            )
            canonicalizations.append(
                "structural_work_relation_default:"
                f"task_deltas[{delta_index}]:{delta['work_relation']}"
            )
        elif (
            link_type != "new_intent"
            and delta.get("work_relation") != "same_work"
        ):
            # A precise existing identity makes the delta an update of that
            # identity. ``child``/``independent`` are creation-time lineage
            # properties retained by the reducer, not update operations. This
            # is uniquely derivable from the typed link and does not inspect
            # or reinterpret natural-language task facts.
            original_relation = str(delta.get("work_relation") or "")
            delta["work_relation"] = "same_work"
            delta["parent_link_type"] = None
            delta["parent_link_id"] = None
            canonicalizations.append(
                "existing_identity_relation_normalized:"
                f"task_deltas[{delta_index}]:{original_relation}->same_work"
            )
        delta.setdefault("parent_link_type", None)
        delta.setdefault("parent_link_id", None)
        exact_context_ids = list(dict.fromkeys(
            context_ids_by_type.get(link_type) or []
        ))
        if (
            link_type in {"candidate", "task"}
            and not str(delta.get("link_id") or "").strip()
            and len(exact_context_ids) == 1
        ):
            # This does not guess identity: the same response contains one
            # exact typed ContextLink for the slot the delta left null.
            delta["link_id"] = exact_context_ids[0]
            canonicalizations.append(
                "exact_context_link_id_projection:"
                f"task_deltas[{delta_index}].link_id"
            )
        elif (
            link_type in {"goal", "candidate", "task"}
            and not str(delta.get("link_id") or "").strip()
            and not exact_context_ids
            and len(exact_context_targets) == 1
        ):
            # The delta chose an existing-object lane but omitted its ID while
            # the same structured response supplied exactly one runtime
            # identity in ContextLink. Reuse that complete typed identity,
            # including its type. This is lossless structural projection; if
            # two targets exist, ambiguity remains a retryable validation
            # error rather than a fuzzy/title-based guess.
            target_type, target_id = exact_context_targets[0]
            original_type = link_type
            delta["link_type"] = target_type
            delta["link_id"] = target_id
            link_type = target_type
            canonicalizations.append(
                "unique_exact_context_identity_projection:"
                f"task_deltas[{delta_index}]:{original_type}->{target_type}"
            )
        if (
            delta.get("link_type") in {"new_intent", "candidate"}
            and delta.get("operation") == "commit_update"
        ):
            delta["operation"] = "require_confirmation"
            canonicalizations.append(
                f"lifecycle_boundary:task_deltas[{delta_index}]:"
                "commit_update->require_confirmation"
            )
        elif (
            delta.get("link_type") == "goal"
            and delta.get("operation") == "commit_update"
            and delta.get("formation_signal") != "task_confirmed"
        ):
            # Goal commit is the one-way promotion boundary. Without the
            # matching typed formation signal the only safe interpretation is
            # a reversible Goal fact proposal, never an implicit promotion.
            delta["operation"] = "propose_update"
            canonicalizations.append(
                f"goal_lifecycle_boundary:task_deltas[{delta_index}]:"
                "commit_update->propose_update"
            )
        for operation_index, operation in enumerate(delta.get("field_ops") or []):
            if not isinstance(operation, dict):
                continue
            for empty_legacy_field in (
                "operation_note",
                "evidence_message_ids_extra",
            ):
                if empty_legacy_field not in operation:
                    continue
                legacy_value = operation.get(empty_legacy_field)
                if legacy_value not in (None, "", []):
                    continue
                operation.pop(empty_legacy_field, None)
                canonicalizations.append(
                    "removed_empty_legacy_field_op_key:"
                    f"task_deltas[{delta_index}].field_ops[{operation_index}]."
                    f"{empty_legacy_field}"
                )
            raw_field = str(operation.get("field") or "").strip()
            canonical_field = {
                "constraint": "constraints",
                "dependencies": "dependency",
                "risks": "risk",
            }.get(raw_field, raw_field)
            if canonical_field != raw_field:
                operation["field"] = canonical_field
                canonicalizations.append(
                    "collection_field_alias:"
                    f"task_deltas[{delta_index}].field_ops[{operation_index}]:"
                    f"{raw_field}->{canonical_field}"
                )
            if operation.get("field") == "priority":
                raw_priority = str(operation.get("value") or "").strip()
                canonical_priority = {
                    "P0": "urgent",
                    "p0": "urgent",
                    "P1": "high",
                    "p1": "high",
                    "P2": "normal",
                    "p2": "normal",
                    "P3": "low",
                    "p3": "low",
                }.get(raw_priority, raw_priority)
                if canonical_priority != raw_priority:
                    operation["value"] = canonical_priority
                    canonicalizations.append(
                        "priority_alias:"
                        f"task_deltas[{delta_index}].field_ops[{operation_index}]:"
                        f"{raw_priority}->{canonical_priority}"
                    )
            if (
                operation.get("field") in _SCALAR_FIELDS
                and operation.get("operation") == "add"
            ):
                operation["operation"] = "set"
                canonicalizations.append(
                    "scalar_upsert_alias:"
                    f"task_deltas[{delta_index}].field_ops[{operation_index}]:add->set"
                )
        if not list(delta.get("evidence_message_ids") or []):
            operation_evidence = list(dict.fromkeys(
                str(message_id).strip()
                for operation in delta.get("field_ops") or []
                if isinstance(operation, dict)
                for message_id in operation.get("evidence_message_ids") or []
                if str(message_id or "").strip()
            ))
            if operation_evidence:
                # Delta evidence is the lossless union of its atomic facts.
                # This rescues retry responses that preserve every FieldOp
                # citation but accidentally empty the redundant envelope list.
                delta["evidence_message_ids"] = operation_evidence
                canonicalizations.append(
                    "delta_evidence_derived_from_field_ops:"
                    f"task_deltas[{delta_index}]"
                )
        # ``deliverable`` is one scalar in the state model, while natural
        # language can name several independently useful artifacts.  Some
        # providers therefore emit one operation per artifact even though the
        # prompt asks for a composite value.  Coalescing those values is a
        # lossless protocol canonicalization: every literal value and every
        # piece of provenance is retained.  We intentionally do not do this
        # for title/owner/deadline/etc.; multiple values there are real
        # contradictions and must fail validation/retry.
        field_ops = delta.get("field_ops")
        if isinstance(field_ops, list):
            deliverable_indexes = [
                index
                for index, operation in enumerate(field_ops)
                if isinstance(operation, dict)
                and operation.get("field") == "deliverable"
                and operation.get("operation") in {"set", "supersede"}
                and str(operation.get("value") or "").strip()
            ]
            if len(deliverable_indexes) > 1:
                first_index = deliverable_indexes[0]
                first = field_ops[first_index]
                values: list[str] = []
                evidence_ids: list[str] = []
                target_ids: list[str] = []
                reasons: list[str] = []
                semantic_keys: list[str] = []
                operations: list[str] = []
                for index in deliverable_indexes:
                    item = field_ops[index]
                    value = str(item.get("value") or "").strip()
                    if value and value not in values:
                        values.append(value)
                    for evidence_id in item.get("evidence_message_ids") or []:
                        if evidence_id not in evidence_ids:
                            evidence_ids.append(evidence_id)
                    for target_id in item.get("target_fact_ids") or []:
                        if target_id not in target_ids:
                            target_ids.append(target_id)
                    reason = str(item.get("reason") or "").strip()
                    if reason and reason not in reasons:
                        reasons.append(reason)
                    semantic_key = str(item.get("semantic_key") or "").strip()
                    if semantic_key and semantic_key not in semantic_keys:
                        semantic_keys.append(semantic_key)
                    operation_name = str(item.get("operation") or "").strip()
                    if operation_name:
                        operations.append(operation_name)
                first["operation"] = (
                    "supersede" if "supersede" in operations else "set"
                )
                first["value"] = "；".join(values)
                first["semantic_key"] = (
                    semantic_keys[0] if len(semantic_keys) == 1 else "deliverable"
                )
                first["conflict_key"] = "scalar:deliverable"
                first["evidence_message_ids"] = evidence_ids
                first["target_fact_ids"] = target_ids
                first["reason"] = "；".join(reasons)
                for index in reversed(deliverable_indexes[1:]):
                    del field_ops[index]
                canonicalizations.append(
                    "composite_deliverable_coalesced:"
                    f"task_deltas[{delta_index}].field_ops[{first_index}]"
                )
__all__ = [
    "INTENT_DELTA_OUTPUT_SCHEMA",
    "CollaborationSignal",
    "CollaborationWorkRefType",
    "IntentContextLink",
    "IntentDeltaResult",
    "TaskDelta",
    "TaskDeltaField",
    "TaskDeltaModelStateOperation",
    "TaskFieldOperation",
    "canonicalize_task_delta_transport_aliases",
    "intent_delta_to_legacy",
    "legacy_to_intent_delta",
]
