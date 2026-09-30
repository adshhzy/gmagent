from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


GraphNodeKind = Literal[
    "group",
    "lane",
    "goal",
    "intent",
    "task",
    "agent_task",
    "action_plan",
    "message",
    "workstream",
]

CanonicalStatus = Literal[
    "observing",
    "forming",
    "awaiting_confirmation",
    "confirmed",
    "not_started",
    "planning",
    "awaiting_authorization",
    "ready_to_dispatch",
    "queued",
    "running",
    "blocked",
    "completed",
    "failed",
    "cancelled",
    "superseded",
]


class GraphRecordRef(BaseModel):
    type: str
    id: str


class GraphBadge(BaseModel):
    type: str
    label: str
    value: str | int | float | bool | None = None
    tone: str = "neutral"


class StateGraphNode(BaseModel):
    id: str
    kind: GraphNodeKind
    label: str
    subtitle: str | None = None
    parent_id: str | None = Field(default=None, alias="parentId")
    side: Literal["left", "right", "center"] = "center"
    source_status: str = Field(default="", alias="sourceStatus")
    canonical_status: CanonicalStatus = Field(alias="canonicalStatus")
    revision: int = 0
    terminal: bool = False
    sort_key: str = Field(default="", alias="sortKey")
    record_ref: GraphRecordRef | None = Field(default=None, alias="recordRef")
    badges: list[GraphBadge] = Field(default_factory=list)
    data: dict[str, Any] = Field(default_factory=dict)

    model_config = {"populate_by_name": True}


class StateGraphEdge(BaseModel):
    id: str
    source: str
    target: str
    kind: str
    label: str | None = None
    directed: bool = True
    tone: str = "neutral"


class StateGraphDiagnostics(BaseModel):
    orphan_references: list[dict[str, str]] = Field(
        default_factory=list,
        alias="orphanReferences",
    )
    truncated_node_count: int = Field(default=0, alias="truncatedNodeCount")
    collapsed_action_plan_count: int = Field(
        default=0,
        alias="collapsedActionPlanCount",
    )
    mutation_only_action_plan_count: int = Field(
        default=0,
        alias="mutationOnlyActionPlanCount",
    )
    source_schema_version: str = Field(default="", alias="sourceSchemaVersion")

    model_config = {"populate_by_name": True}


class GroupStateGraph(BaseModel):
    schema_version: str = Field(default="1.3", alias="schemaVersion")
    projection_version: str = Field(default="records-1", alias="projectionVersion")
    representation: Literal["records", "workstreams"] = "records"
    group_key: str = Field(alias="groupKey")
    state_token: str = Field(alias="stateToken")
    generated_at: str = Field(alias="generatedAt")
    root_id: str = Field(alias="rootId")
    scope: str = "active"
    summary: dict[str, int] = Field(default_factory=dict)
    nodes: list[StateGraphNode] = Field(default_factory=list)
    layout_edges: list[StateGraphEdge] = Field(
        default_factory=list,
        alias="layoutEdges",
    )
    relation_edges: list[StateGraphEdge] = Field(
        default_factory=list,
        alias="relationEdges",
    )
    diagnostics: StateGraphDiagnostics = Field(
        default_factory=StateGraphDiagnostics,
    )

    model_config = {"populate_by_name": True}
