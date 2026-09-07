from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

from .integration_schema import ActorRef, IMMessageEvent


class RoutingHints(BaseModel):
    """Deterministic routing context supplied by the orchestrator (semantic-schedule).

    These hints let the stateless evaluator align with the caller's own
    mention-route decision without re-deriving it from message text.
    """

    mention_route: Literal["single", "multi", "none"] = Field(
        default="none",
        alias="mentionRoute",
    )
    mentioned_agent_ids: list[str] = Field(default_factory=list, alias="mentionedAgentIds")
    mentioned_human_ids: list[str] = Field(default_factory=list, alias="mentionedHumanIds")
    addressing_mode: Literal["none", "agent", "human_only", "mixed"] = Field(
        default="none",
        alias="addressingMode",
    )
    group_intent_recognition_policy: Literal[0, 1] = Field(
        default=0,
        alias="groupIntentRecognitionPolicy",
    )
    direct_reply_enabled: bool = Field(default=True, alias="directReplyEnabled")
    direct_conversation: bool = Field(default=False, alias="directConversation")
    message_sequence: int | None = Field(default=None, alias="messageSequence")
    top_level: bool = Field(default=True, alias="topLevel")

    model_config = {"populate_by_name": True}

    @model_validator(mode="before")
    @classmethod
    def reject_legacy_no_mention_switch(cls, value: object) -> object:
        if isinstance(value, dict) and "noMentionSchedulingEnabled" in value:
            raise ValueError(
                "noMentionSchedulingEnabled is not supported; use "
                "groupIntentRecognitionPolicy"
            )
        return value


class OrchestrationIntentEvaluationRequest(BaseModel):
    schema_version: str = Field(default="1.0", alias="schemaVersion")
    event: IMMessageEvent
    recent_messages: list[dict[str, Any]] = Field(default_factory=list, alias="recentMessages")
    group_context: str = Field(default="", alias="groupContext")
    members: list[ActorRef] = Field(default_factory=list)
    routing_hints: RoutingHints = Field(default_factory=RoutingHints, alias="routingHints")
    task_state_summary: list[dict[str, Any]] = Field(default_factory=list, alias="taskStateSummary")
    continuation_candidate: dict[str, Any] | None = Field(default=None, alias="continuationCandidate")

    model_config = {"populate_by_name": True}


ExecutionKind = Literal["none", "query", "one_shot", "durable", "scheduled", "task_update"]


class DirectReply(BaseModel):
    """A complete answer that must be published without creating a task."""

    kind: Literal[
        "greeting", "identity", "arithmetic", "date", "weekday", "time", "general_qa"
    ]
    text: str
    decision_source: Literal["rule", "model"] = Field(default="rule", alias="decisionSource")
    answer_source: Literal["deterministic", "model"] = Field(default="deterministic", alias="answerSource")
    language: Literal["zh", "en"]
    as_of: str | None = Field(default=None, alias="asOf")

    model_config = {"populate_by_name": True}


class DeliveryPolicy(BaseModel):
    """Controls whether Schedule publishes an opening Ack before execution."""

    mode: Literal["single_final", "ack_then_final"] = "ack_then_final"
    opening_ack: bool = Field(default=True, alias="openingAck")
    progress_visible: bool = Field(default=True, alias="progressVisible")

    model_config = {"populate_by_name": True}


class ContextPolicy(BaseModel):
    """How much conversation context the execution caller should assemble."""

    mode: Literal["current_message_only", "full_context"] = "full_context"
    reason_codes: list[str] = Field(default_factory=list, alias="reasonCodes")

    model_config = {"populate_by_name": True}


class SourceChannelReference(BaseModel):
    """A user-written channel reference that still requires catalog resolution."""

    raw_text: str = Field(alias="rawText")
    extracted_text: str = Field(alias="extractedText")
    normalized_text: str = Field(alias="normalizedText")
    match_preference: Literal["exact_then_fuzzy"] = Field(
        default="exact_then_fuzzy",
        alias="matchPreference",
    )
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)

    model_config = {"populate_by_name": True}


class ContextRequirement(BaseModel):
    """Memory retrieval scope and query expansion for one Agent execution.

    This is deliberately separate from ``contextMode``: the latter decides
    whether conversation context is needed at all, while this contract tells
    the memory layer whether evidence outside the current conversation is
    required.
    """

    retrieval_scope: Literal["current_scope", "cross_channel"] = Field(
        default="current_scope",
        alias="retrievalScope",
    )
    retrieval_strategy: Literal[
        "current_only",
        "current_then_cross",
        "cross_only",
        "current_plus_cross",
    ] = Field(default="current_only", alias="retrievalStrategy")
    source_scope: Literal["auto", "channel", "direct"] = Field(
        default="auto",
        alias="sourceScope",
    )
    source_channel_names: list[str] = Field(
        default_factory=list,
        alias="sourceChannelNames",
    )
    source_channel_refs: list[SourceChannelReference] = Field(
        default_factory=list,
        alias="sourceChannelRefs",
    )
    source_channel_mode: Literal["single", "all_matches"] = Field(
        default="single",
        alias="sourceChannelMode",
    )
    content_scope: Literal[
        "any", "messages_only", "human_messages_only", "artifacts_only"
    ] = Field(
        default="any",
        alias="contentScope",
    )
    query_class: Literal[
        "current_conversation",
        "channel_content",
        "conversation_discovery",
        "global_history",
        "responsibility_overview",
        "status_overview",
        "historical_lookup",
        "artifact_lookup",
        "agent_conversation_catalog",
    ] = Field(default="current_conversation", alias="queryClass")
    query_type: Literal[
        "current_query",
        "historical_lookup",
        "deliverable_lookup",
        "personal_fact_lookup",
        "status_lookup",
        "conversation_catalog_lookup",
    ] = Field(default="current_query", alias="queryType")
    temporal_scope: Literal["unspecified", "current", "historical", "latest"] = Field(
        default="unspecified",
        alias="temporalScope",
    )
    source_hint: Literal["auto", "current", "other", "direct", "named_channel"] = Field(
        default="auto",
        alias="sourceHint",
    )
    expected_evidence: Literal[
        "any",
        "fact",
        "text",
        "text_or_artifact",
        "artifact",
        "status",
        "conversation_membership",
    ] = Field(default="any", alias="expectedEvidence")
    dimensions: list[str] = Field(default_factory=list)
    search_queries: list[str] = Field(default_factory=list, alias="searchQueries")
    unresolved_references: list[str] = Field(
        default_factory=list,
        alias="unresolvedReferences",
    )
    reason_codes: list[str] = Field(default_factory=list, alias="reasonCodes")

    model_config = {"populate_by_name": True}


class AgentExecutionDirective(BaseModel):
    """The complete instruction semantic-schedule needs to execute one Agent."""

    kind: ExecutionKind
    task: dict[str, Any] | None = None
    context_mode: Literal["current_message_only", "full_context"] = Field(
        alias="contextMode",
    )
    context_requirement: ContextRequirement = Field(
        default_factory=ContextRequirement,
        alias="contextRequirement",
    )
    target_agent_ids: list[str] = Field(
        default_factory=list,
        alias="targetAgentIds",
    )
    routing_source: Literal[
        "none",
        "explicit_agent_mention",
        "named_agent",
        "continuation_lease",
    ] = Field(default="none", alias="routingSource")
    resolved_agent_alias: str = Field(default="", alias="resolvedAgentAlias")

    model_config = {"populate_by_name": True}


class IntentPolicyDecision(BaseModel):
    """Independent state, communication, and execution decisions.

    Only ``execution_action`` authorizes task creation. State events and GM
    speech are evidence, never alternate execution authorities.
    """

    state_action: Literal["none", "record", "propose", "commit"] = Field(
        alias="stateAction",
    )
    communication_action: Literal["silence", "reply", "clarify", "warn"] = Field(
        alias="communicationAction",
    )
    execution_action: Literal["skip", "execute", "reject"] = Field(
        alias="executionAction",
    )
    reason_codes: list[str] = Field(default_factory=list, alias="reasonCodes")
    confidence: float = 0.0

    model_config = {"populate_by_name": True}


class OrchestrationIntentDecisionResponse(BaseModel):
    """Minimal v2 contract: gmagent decides; semantic-schedule only executes."""

    schema_version: Literal["2.1"] = Field(default="2.1", alias="schemaVersion")
    decision_id: str = Field(alias="decisionId")
    action: Literal["direct_reply", "execute_agent", "skip"]
    execution: AgentExecutionDirective | None = None
    direct_reply: DirectReply | None = Field(default=None, alias="directReply")
    delivery_policy: DeliveryPolicy = Field(default_factory=DeliveryPolicy, alias="deliveryPolicy")
    reply_owner_agent_id: str | None = Field(default=None, alias="replyOwnerAgentId")
    safety: dict[str, Any] | None = None
    policy: IntentPolicyDecision

    model_config = {"populate_by_name": True}

    def model_post_init(self, __context: Any) -> None:
        if self.action == "execute_agent" and self.execution is None:
            raise ValueError("execute_agent requires execution")
        if self.action == "skip" and self.execution is not None:
            raise ValueError("skip must not include execution")
        if self.action == "direct_reply":
            if self.execution is not None:
                raise ValueError("direct_reply must not include execution")
            if self.direct_reply is None:
                raise ValueError("direct_reply requires directReply")
            if not (self.reply_owner_agent_id or "").strip():
                raise ValueError("direct_reply requires replyOwnerAgentId")
            if self.delivery_policy.mode != "single_final":
                raise ValueError("direct_reply requires single_final deliveryPolicy")
        elif self.direct_reply is not None:
            raise ValueError("directReply is only valid for direct_reply")


class OrchestrationTaskDecompositionRequest(BaseModel):
    schema_version: str = Field(default="1.0", alias="schemaVersion")
    task: dict[str, Any]
    members: list[ActorRef] = Field(default_factory=list)
    context: dict[str, Any] = Field(default_factory=dict)
    model: str | None = None
    reasoning_effort: str | None = Field(default=None, alias="reasoningEffort")
    timeout_seconds: float | None = Field(default=None, alias="timeoutSeconds")

    model_config = {"populate_by_name": True}


class OrchestrationTaskDecompositionResponse(BaseModel):
    schema_version: str = "1.0"
    planning_mode: str = Field(alias="planningMode")
    planning_strategy: str = Field(alias="planningStrategy")
    graph: dict[str, Any]
    graph_sha256: str | None = Field(default=None, alias="graphSha256")
    assignments: list[dict[str, Any]] = Field(default_factory=list)
    validation: dict[str, Any] = Field(default_factory=dict)

    model_config = {"populate_by_name": True}
