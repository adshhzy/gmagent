from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .feedback_diagnostics import sanitize_feedback_reason


def _to_camel(value: str) -> str:
    head, *tail = value.split("_")
    return head + "".join(part[:1].upper() + part[1:] for part in tail)


class FormationModel(BaseModel):
    model_config = ConfigDict(
        populate_by_name=True,
        alias_generator=_to_camel,
        extra="forbid",
    )


class CapabilityRequirement(FormationModel):
    id: str = Field(min_length=1, max_length=100)
    weight: float = Field(default=1.0, ge=0, le=1)
    evidence: str | None = Field(default=None, max_length=500)


class FormationInterpretationTrace(FormationModel):
    mode: Literal[
        "deterministic",
        "structured_llm",
        "deterministic_fallback",
    ] = "deterministic"
    llm_called: bool = False
    execution_mode: Literal["deterministic", "live", "mock", "fallback"] = "deterministic"
    protocol_version: str | None = Field(default=None, max_length=30)
    first_pass_schema_valid: bool | None = None
    first_pass_syntax_valid: bool | None = None
    first_pass_core_schema_valid: bool | None = None
    first_pass_business_contract_valid: bool | None = None
    first_pass_authorization_valid: bool | None = None
    diagnostic_coverage: float | None = Field(default=None, ge=0, le=1)
    provider: str | None = Field(default=None, max_length=50)
    model: str | None = Field(default=None, max_length=150)
    confidence: float | None = Field(default=None, ge=0, le=1)
    attempt_count: int = Field(default=0, ge=0)
    retry_count: int = Field(default=0, ge=0)
    latency_ms: int | None = Field(default=None, ge=0)
    total_latency_ms: int | None = Field(default=None, ge=0)
    budget_ms: int | None = Field(default=None, ge=0)
    budget_exhausted: bool = False
    stage_latency_ms: dict[str, int] = Field(default_factory=dict)
    model_attempts: list[dict[str, Any]] = Field(default_factory=list, max_length=20)
    request_character_count: int | None = Field(default=None, ge=0)
    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    total_tokens: int | None = Field(default=None, ge=0)
    failure_category: str | None = Field(default=None, max_length=100)
    feedback_decision_reason: str | None = Field(default=None, max_length=100)
    rationale: list[str] = Field(default_factory=list, max_length=8)
    fallback_reason: str | None = Field(default=None, max_length=500)

    @field_validator("feedback_decision_reason", mode="before")
    @classmethod
    def safe_feedback_reason(cls, value: object) -> str | None:
        return sanitize_feedback_reason(value)


class SemanticAgentAssessment(FormationModel):
    agent_id: str = Field(min_length=1, max_length=100)
    relevance_score: float = Field(ge=0, le=1)
    recommended_role: str | None = Field(default=None, max_length=120)
    reason: str = Field(default="", max_length=500)


class TeamCompositionHint(FormationModel):
    agent_ids: list[str] = Field(min_length=1, max_length=8)
    rationale: str = Field(default="", max_length=500)


class GroupFormationConstraints(FormationModel):
    min_agents: int = Field(default=1, ge=1, le=8)
    max_agents: int = Field(default=3, ge=1, le=8)
    max_estimated_cost: float | None = Field(default=None, ge=0)
    currency: str = Field(default="CNY", min_length=3, max_length=8)
    language: str = Field(default="zh-CN", min_length=2, max_length=20)
    region: str | None = Field(default=None, max_length=50)
    data_classification: Literal[
        "public",
        "internal",
        "confidential",
        "restricted",
    ] = "internal"
    network_access: Literal[
        "unspecified",
        "allowed",
        "forbidden",
        "required",
    ] = "unspecified"
    max_tool_effect: Literal[
        "none",
        "read_only",
        "reversible",
        "privileged",
        "destructive",
    ] = "reversible"

    @model_validator(mode="after")
    def validate_agent_range(self) -> "GroupFormationConstraints":
        if self.min_agents > self.max_agents:
            raise ValueError("min_agents must not exceed max_agents")
        return self


class GroupBrief(FormationModel):
    goal: str = Field(min_length=1, max_length=2000)
    deliverables: list[str] = Field(default_factory=list, max_length=12)
    required_capabilities: list[CapabilityRequirement] = Field(
        default_factory=list,
        max_length=12,
    )
    optional_capabilities: list[CapabilityRequirement] = Field(
        default_factory=list,
        max_length=12,
    )
    constraints: GroupFormationConstraints = Field(
        default_factory=GroupFormationConstraints,
    )
    constraint_sources: dict[str, str] = Field(default_factory=dict)
    preferred_roles: list[str] = Field(default_factory=list, max_length=12)
    excluded_capabilities: list[str] = Field(default_factory=list, max_length=12)
    excluded_agent_ids: list[str] = Field(default_factory=list, max_length=50)
    required_agent_ids: list[str] = Field(default_factory=list, max_length=20)
    optimization_preference: Literal[
        "balanced",
        "cost",
        "quality",
        "speed",
    ] = "balanced"
    group_name_suggestion: str = Field(default="Agent 协作群", max_length=80)
    clarification_questions: list[str] = Field(default_factory=list, max_length=5)
    extraction_mode: Literal["deterministic", "structured_llm"] = "deterministic"
    interpretation_trace: FormationInterpretationTrace = Field(
        default_factory=FormationInterpretationTrace,
    )
    semantic_agent_assessments: list[SemanticAgentAssessment] = Field(
        default_factory=list,
        max_length=50,
    )
    suggested_team_compositions: list[TeamCompositionHint] = Field(
        default_factory=list,
        max_length=8,
    )
    max_recommendations: int = Field(default=3, ge=1, le=5)
    recommendation_page: int = Field(default=0, ge=0, le=100)

    @model_validator(mode="after")
    def normalize_capabilities(self) -> "GroupBrief":
        required_ids = {item.id.casefold() for item in self.required_capabilities}
        self.optional_capabilities = [
            item
            for item in self.optional_capabilities
            if item.id.casefold() not in required_ids
        ]
        return self


class DirectoryCapability(FormationModel):
    id: str = Field(min_length=1, max_length=100)
    name: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=1000)
    tags: list[str] = Field(default_factory=list, max_length=30)
    level: float = Field(default=1.0, ge=0, le=1)


class AgentSecurityProfile(FormationModel):
    allowed_data_classifications: list[
        Literal["public", "internal", "confidential", "restricted"]
    ] = Field(default_factory=lambda: ["public", "internal"])
    regions: list[str] = Field(default_factory=lambda: ["*"])
    requires_network_access: bool = False
    tool_effects: list[
        Literal["none", "read_only", "reversible", "privileged", "destructive"]
    ] = Field(default_factory=lambda: ["read_only"])
    trust_level: float = Field(default=1.0, ge=0, le=1)


class AgentAvailability(FormationModel):
    max_concurrency: int = Field(default=1, ge=0)
    current_load: int = Field(default=0, ge=0)
    health: Literal["healthy", "degraded", "unavailable"] = "healthy"


class AgentQuality(FormationModel):
    success_rate_30d: float = Field(default=0.8, ge=0, le=1)
    reliability_score: float = Field(default=0.8, ge=0, le=1)
    p95_latency_seconds: float | None = Field(default=None, ge=0)


class AgentPricing(FormationModel):
    estimated_cost_per_run: float = Field(default=0, ge=0)
    currency: str = Field(default="CNY", min_length=3, max_length=8)


class DirectoryAgent(FormationModel):
    id: str = Field(pattern=r"^[a-zA-Z0-9_.:-]+$")
    version: str = Field(default="1", min_length=1, max_length=50)
    display_name: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=2000)
    roles: list[str] = Field(default_factory=list, max_length=20)
    tenant_scopes: list[str] = Field(default_factory=lambda: ["*"])
    platforms: list[str] = Field(default_factory=lambda: ["*"])
    visibility: Literal["public", "tenant", "private"] = "tenant"
    allowed_requester_ids: list[str] = Field(default_factory=list)
    required_permissions: list[str] = Field(default_factory=list)
    status: Literal["available", "disabled", "maintenance"] = "available"
    capabilities: list[DirectoryCapability] = Field(min_length=1)
    security: AgentSecurityProfile = Field(default_factory=AgentSecurityProfile)
    availability: AgentAvailability = Field(default_factory=AgentAvailability)
    quality: AgentQuality = Field(default_factory=AgentQuality)
    pricing: AgentPricing = Field(default_factory=AgentPricing)
    execution: dict[str, Any] = Field(default_factory=dict)
    metadata: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_capability_ids(self) -> "DirectoryAgent":
        identifiers = [item.id.casefold() for item in self.capabilities]
        if len(identifiers) != len(set(identifiers)):
            raise ValueError("Agent capability ids must be unique")
        return self


class AgentDirectorySnapshot(FormationModel):
    version: str = Field(min_length=1, max_length=100)
    agents: list[DirectoryAgent]

    @model_validator(mode="after")
    def validate_agent_ids(self) -> "AgentDirectorySnapshot":
        identifiers = [item.id for item in self.agents]
        if len(identifiers) != len(set(identifiers)):
            raise ValueError("Agent directory ids must be unique")
        return self


class GroupRecommendationRequest(FormationModel):
    tenant_id: str = Field(default="default", min_length=1, max_length=200)
    platform: str = Field(default="generic", min_length=1, max_length=100)
    purpose: str = Field(min_length=2, max_length=4000)
    requester_id: str = Field(default="anonymous", min_length=1, max_length=200)
    requester_permissions: list[str] = Field(default_factory=list, max_length=100)
    constraint_overrides: GroupFormationConstraints | None = None
    excluded_agent_ids: list[str] = Field(default_factory=list, max_length=50)
    required_capability_ids: list[str] = Field(default_factory=list, max_length=20)
    optional_capability_ids: list[str] = Field(default_factory=list, max_length=20)
    max_recommendations: int = Field(default=3, ge=1, le=5)
    source_message_id: str | None = Field(default=None, max_length=300)
    origin_group_key: str | None = Field(default=None, max_length=300)


class AgentMatch(FormationModel):
    agent_id: str
    display_name: str
    roles: list[str] = Field(default_factory=list)
    matched_required_capabilities: list[str] = Field(default_factory=list)
    matched_optional_capabilities: list[str] = Field(default_factory=list)
    contribution_score: float = Field(ge=0, le=100)
    estimated_cost: float = Field(ge=0)
    reason: str


class TeamRecommendation(FormationModel):
    id: str
    label: Literal["compact", "balanced", "enhanced", "alternative", "partial"]
    agents: list[AgentMatch]
    score: float = Field(ge=0, le=100)
    required_coverage: float = Field(ge=0, le=1)
    covered_required_capabilities: list[str] = Field(default_factory=list)
    missing_required_capabilities: list[str] = Field(default_factory=list)
    covered_optional_capabilities: list[str] = Field(default_factory=list)
    estimated_cost: float = Field(ge=0)
    currency: str
    explanation: str


class FilterSummary(FormationModel):
    total_agents: int = Field(ge=0)
    eligible_agents: int = Field(ge=0)
    rejected_agents: int = Field(ge=0)
    rejection_reasons: dict[str, int] = Field(default_factory=dict)


class GroupRecommendationResponse(FormationModel):
    schema_version: Literal["1.0"] = "1.0"
    intent_type: Literal["group_formation"] = "group_formation"
    mode: Literal["recommend_only"] = "recommend_only"
    status: Literal["recommended", "insufficient_coverage", "no_eligible_agents"]
    brief: GroupBrief
    directory_snapshot_version: str
    recommendations: list[TeamRecommendation]
    filter_summary: FilterSummary
    capability_gaps: list[str] = Field(default_factory=list)
    read_only: Literal[True] = True
    create_group_supported: Literal[False] = False
    generated_at: str


FormationSessionStatus = Literal[
    "awaiting_selection",
    "selected",
    "cancelled",
    "expired",
]


class GroupFormationSessionCreateRequest(GroupRecommendationRequest):
    expires_in_hours: int = Field(default=24, ge=1, le=24 * 30)


FeedbackOperationType = Literal[
    "set_min_agents",
    "set_max_agents",
    "set_max_recommendations",
    "next_recommendation_page",
    "refresh_semantic_brief",
    "set_max_cost",
    "set_network_access",
    "set_data_classification",
    "set_optimization_preference",
    "exclude_agent",
    "require_agent",
    "add_required_capability",
    "remove_required_capability",
    "exclude_capability",
    "select_recommendation",
    "clear_selection",
    "restore_previous_recommendation",
    "cancel_session",
    "restore_session",
]


class FeedbackOperation(FormationModel):
    operation: FeedbackOperationType
    path: str | None = Field(default=None, max_length=100)
    value: Any = None
    evidence: str = Field(default="", max_length=500)


class FormationFeedbackPatch(FormationModel):
    operations: list[FeedbackOperation] = Field(min_length=1, max_length=20)
    referenced_recommendation_revision: int | None = Field(default=None, ge=1)
    ambiguous_references: list[str] = Field(default_factory=list, max_length=10)


class GroupFormationFeedbackRequest(FormationModel):
    expected_revision: int = Field(ge=1)
    text: str = Field(min_length=1, max_length=2000)
    actor_id: str = Field(min_length=1, max_length=200)
    source_message_id: str | None = Field(default=None, max_length=300)


class GroupFormationSelectionRequest(FormationModel):
    expected_revision: int = Field(ge=1)
    recommendation_id: str = Field(min_length=1, max_length=100)
    selected_agent_ids: list[str] = Field(default_factory=list, max_length=8)
    actor_id: str = Field(min_length=1, max_length=200)
    source_message_id: str | None = Field(default=None, max_length=300)


class GroupFormationMutationRequest(FormationModel):
    expected_revision: int = Field(ge=1)
    actor_id: str = Field(min_length=1, max_length=200)
    reason: str | None = Field(default=None, max_length=500)
    source_message_id: str | None = Field(default=None, max_length=300)


class FormationRecommendationSnapshot(FormationModel):
    id: str
    session_id: str
    session_revision: int = Field(ge=1)
    recommendation_revision: int = Field(ge=1)
    response: GroupRecommendationResponse
    created_at: str


class GroupFormationSession(FormationModel):
    schema_version: Literal["2.0"] = "2.0"
    id: str
    tenant_id: str
    platform: str
    origin_group_key: str | None = None
    requester_id: str
    requester_permissions: list[str] = Field(default_factory=list)
    source_message_id: str | None = None
    status: FormationSessionStatus
    revision: int = Field(ge=1)
    recommendation_revision: int = Field(ge=1)
    raw_purpose: str
    brief: GroupBrief
    current_recommendation: GroupRecommendationResponse
    selected_recommendation_id: str | None = None
    selected_agent_ids: list[str] = Field(default_factory=list, max_length=8)
    last_feedback_patch: FormationFeedbackPatch | None = None
    expires_at: str
    created_at: str
    updated_at: str
    read_only: Literal[True] = True
    create_group_supported: Literal[False] = False
    provisioning_supported: Literal[True] = True

    @property
    def is_active(self) -> bool:
        return self.status in {"awaiting_selection", "selected"}

    def is_expired_at(self, now: datetime | None = None) -> bool:
        current = now or datetime.now(UTC)
        expires = datetime.fromisoformat(self.expires_at.replace("Z", "+00:00"))
        return expires <= current


class GroupFormationSessionEnvelope(FormationModel):
    session: GroupFormationSession
    events: list[dict[str, Any]] = Field(default_factory=list)
    recommendation_history: list[FormationRecommendationSnapshot] = Field(
        default_factory=list,
    )


class GroupFormationDialogueResponse(FormationModel):
    session: GroupFormationSession
    kind: Literal["updated", "explanation", "clarification", "confirmation"]
    content: str
    changes: list[str] = Field(default_factory=list)
    interpretation_trace: FormationInterpretationTrace = Field(default_factory=FormationInterpretationTrace)


GroupProvisioningStatus = Literal[
    "pending_approval",
    "approved",
    "queued",
    "provisioning",
    "needs_reconciliation",
    "active",
    "failed",
    "cancelled",
]

ProvisioningStepStatus = Literal[
    "pending",
    "running",
    "succeeded",
    "failed",
    "skipped",
]


class ProvisioningStep(FormationModel):
    name: Literal[
        "create_external_group",
        "add_agents",
        "send_welcome",
        "register_runtime_group",
        "compensate_external_group",
    ]
    status: ProvisioningStepStatus = "pending"
    attempt: int = Field(default=0, ge=0)
    started_at: str | None = None
    completed_at: str | None = None
    detail: dict[str, Any] = Field(default_factory=dict)
    error: str | None = Field(default=None, max_length=1000)


class GroupProvisioningPlanCreateRequest(FormationModel):
    expected_session_revision: int = Field(ge=1)
    actor_id: str = Field(min_length=1, max_length=200)
    display_name: str | None = Field(default=None, min_length=1, max_length=80)
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=300)
    source_message_id: str | None = Field(default=None, max_length=300)


class GroupProvisioningApprovalRequest(FormationModel):
    expected_revision: int = Field(ge=1)
    actor_id: str = Field(min_length=1, max_length=200)
    actor_permissions: list[str] = Field(default_factory=list, max_length=100)
    source_message_id: str | None = Field(default=None, max_length=300)
    execute_immediately: bool = True
    execute_async: bool = False


class GroupProvisioningExecutionRequest(FormationModel):
    expected_revision: int = Field(ge=1)
    actor_id: str = Field(min_length=1, max_length=200)
    actor_permissions: list[str] = Field(default_factory=list, max_length=100)
    source_message_id: str | None = Field(default=None, max_length=300)


class GroupProvisioningMutationRequest(FormationModel):
    expected_revision: int = Field(ge=1)
    actor_id: str = Field(min_length=1, max_length=200)
    actor_permissions: list[str] = Field(default_factory=list, max_length=100)
    source_message_id: str | None = Field(default=None, max_length=300)
    reason: str | None = Field(default=None, max_length=500)


class GroupProvisioningPlan(FormationModel):
    schema_version: Literal["3.0"] = "3.0"
    id: str
    session_id: str
    tenant_id: str
    platform: str
    requester_id: str
    status: GroupProvisioningStatus
    revision: int = Field(ge=1)
    selected_recommendation_id: str
    selected_agent_ids: list[str] = Field(min_length=1, max_length=8)
    display_name: str = Field(min_length=1, max_length=80)
    idempotency_key: str = Field(min_length=1, max_length=300)
    source_message_id: str | None = None
    confirmation_required: Literal[True] = True
    approval_mode: Literal["requester", "privileged"] = "requester"
    # Compatibility field retained for existing clients. It means that an
    # external side effect requires confirmation, not that every plan needs a
    # privileged administrator approval.
    approval_required: Literal[True] = True
    high_risk: bool = False
    risk_reasons: list[str] = Field(default_factory=list, max_length=20)
    required_approval_permission: str | None = None
    approved_by: str | None = None
    approved_at: str | None = None
    adapter_name: str
    adapter_mode: Literal["mock", "external"] = "mock"
    external_group_id: str | None = None
    group_key: str | None = None
    steps: list[ProvisioningStep] = Field(default_factory=list)
    attempts: int = Field(default=0, ge=0)
    last_error: str | None = Field(default=None, max_length=2000)
    adapter_payload: dict[str, Any] = Field(default_factory=dict)
    created_at: str
    updated_at: str
    completed_at: str | None = None
    create_group_supported: Literal[True] = True

    @model_validator(mode="after")
    def derive_approval_mode(self) -> "GroupProvisioningPlan":
        self.approval_mode = "privileged" if self.high_risk else "requester"
        return self


class GroupProvisioningPlanEnvelope(FormationModel):
    plan: GroupProvisioningPlan
    events: list[dict[str, Any]] = Field(default_factory=list)


def safe_slug(value: str) -> str:
    normalized = re.sub(r"[^a-zA-Z0-9_-]+", "-", value).strip("-").lower()
    return normalized[:60] or "team"
