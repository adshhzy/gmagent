from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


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


class GroupFormationConstraints(FormationModel):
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
    preferred_roles: list[str] = Field(default_factory=list, max_length=12)
    excluded_capabilities: list[str] = Field(default_factory=list, max_length=12)
    excluded_agent_ids: list[str] = Field(default_factory=list, max_length=50)
    group_name_suggestion: str = Field(default="Agent 协作群", max_length=80)
    clarification_questions: list[str] = Field(default_factory=list, max_length=5)
    extraction_mode: Literal["deterministic", "structured_llm"] = "deterministic"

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
    label: Literal["compact", "balanced", "enhanced", "partial"]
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


def safe_slug(value: str) -> str:
    normalized = re.sub(r"[^a-zA-Z0-9_-]+", "-", value).strip("-").lower()
    return normalized[:60] or "team"
