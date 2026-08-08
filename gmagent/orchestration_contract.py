from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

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
    no_mention_scheduling_enabled: bool = Field(
        default=False,
        alias="noMentionSchedulingEnabled",
    )

    model_config = {"populate_by_name": True}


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


class ContextPolicy(BaseModel):
    """How much conversation context the execution caller should assemble."""

    mode: Literal["current_message_only", "full_context"] = "full_context"
    reason_codes: list[str] = Field(default_factory=list, alias="reasonCodes")

    model_config = {"populate_by_name": True}


class OrchestrationIntentEvaluationResponse(BaseModel):
    schema_version: str = "1.0"
    needs_agent_execution: bool = Field(alias="needsAgentExecution")
    execution_kind: ExecutionKind = Field(alias="executionKind")
    confidence: float = 0.0
    reason_codes: list[str] = Field(default_factory=list, alias="reasonCodes")
    reason: str = ""
    primary_task: dict[str, Any] | None = Field(default=None, alias="primaryTask")
    primary_task_event: dict[str, Any] | None = Field(default=None, alias="primaryTaskEvent")
    safety: dict[str, Any] | None = None
    diagnostics: dict[str, Any] = Field(default_factory=dict)
    context_policy: ContextPolicy = Field(
        default_factory=ContextPolicy,
        alias="contextPolicy",
    )

    model_config = {"populate_by_name": True}


class AgentExecutionDirective(BaseModel):
    """The complete instruction semantic-schedule needs to execute one Agent."""

    kind: ExecutionKind
    task: dict[str, Any] | None = None
    context_mode: Literal["current_message_only", "full_context"] = Field(
        alias="contextMode",
    )

    model_config = {"populate_by_name": True}


class OrchestrationIntentDecisionResponse(BaseModel):
    """Minimal v2 contract: gmagent decides; semantic-schedule only executes."""

    schema_version: Literal["2.0"] = Field(default="2.0", alias="schemaVersion")
    decision_id: str = Field(alias="decisionId")
    action: Literal["execute_agent", "skip"]
    execution: AgentExecutionDirective | None = None
    safety: dict[str, Any] | None = None

    model_config = {"populate_by_name": True}

    def model_post_init(self, __context: Any) -> None:
        if self.action == "execute_agent" and self.execution is None:
            raise ValueError("execute_agent requires execution")
        if self.action == "skip" and self.execution is not None:
            raise ValueError("skip must not include execution")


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
