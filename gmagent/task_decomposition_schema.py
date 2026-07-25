from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator


PlanningMode = Literal["single_agent", "multi_agent_dag", "blocked"]
PlanningStrategy = Literal["llm_planned", "user_defined", "user_guided"]


class PlanSubtask(BaseModel):
    id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
    label: str
    objective: str
    deliverable: str
    acceptance_criteria: list[str] = Field(default_factory=list)
    required_capabilities: list[str] = Field(default_factory=list)
    optional_capabilities: list[str] = Field(default_factory=list)
    deps: list[str] = Field(default_factory=list)
    estimated_complexity: Literal["low", "medium", "high"] = "medium"

    model_config = {"extra": "forbid"}

    @model_validator(mode="after")
    def validate_self_dependency(self) -> "PlanSubtask":
        if self.id in self.deps:
            raise ValueError(f"subtask {self.id} cannot depend on itself")
        self.deps = list(dict.fromkeys(self.deps))
        self.required_capabilities = list(dict.fromkeys(self.required_capabilities))
        self.optional_capabilities = list(dict.fromkeys(self.optional_capabilities))
        return self


class TaskPlanDraft(BaseModel):
    schema_version: Literal["1.0"] = "1.0"
    mode: PlanningMode
    rationale: list[str] = Field(default_factory=list)
    subtasks: list[PlanSubtask] = Field(default_factory=list)
    uncovered_requirements: list[str] = Field(default_factory=list)
    confidence: float = Field(default=0, ge=0, le=1)

    model_config = {"extra": "forbid"}

    @model_validator(mode="after")
    def validate_mode_shape(self) -> "TaskPlanDraft":
        if self.mode == "single_agent" and len(self.subtasks) != 1:
            raise ValueError("single_agent plans must contain exactly one subtask")
        if self.mode == "multi_agent_dag" and len(self.subtasks) < 2:
            raise ValueError("multi_agent_dag plans must contain at least two subtasks")
        if self.mode == "blocked" and self.subtasks:
            raise ValueError("blocked plans must not contain executable subtasks")
        ids = [item.id for item in self.subtasks]
        if len(ids) != len(set(ids)):
            raise ValueError("subtask ids must be unique")
        known = set(ids)
        for item in self.subtasks:
            missing = [dep for dep in item.deps if dep not in known]
            if missing:
                raise ValueError(
                    f"subtask {item.id} references unknown dependencies: {', '.join(missing)}"
                )
        _validate_acyclic(self.subtasks)
        return self


class AgentAssignment(BaseModel):
    node_id: str
    agent_id: str
    agent_name: str
    match_score: float = Field(ge=0)
    matched_capabilities: list[str] = Field(default_factory=list)
    assignment_reason: str


class TaskDecompositionResult(BaseModel):
    status: Literal["ready"] = "ready"
    planning_mode: Literal["single_agent", "multi_agent_dag"]
    planning_strategy: PlanningStrategy = "llm_planned"
    plan_origin: Literal["system", "user"] = "system"
    source_agent_task_id: str | None = None
    source_task_id: str | None = None
    graph: dict[str, Any]
    graph_path: str | None = None
    graph_sha256: str
    assignments: list[AgentAssignment]
    planner_meta: dict[str, Any] = Field(default_factory=dict)
    validation: dict[str, Any] = Field(default_factory=dict)


def _validate_acyclic(subtasks: list[PlanSubtask]) -> None:
    remaining = {item.id: set(item.deps) for item in subtasks}
    completed: set[str] = set()
    while remaining:
        ready = sorted(
            node_id for node_id, deps in remaining.items() if deps.issubset(completed)
        )
        if not ready:
            raise ValueError(
                "task plan contains a cycle involving: " + ", ".join(sorted(remaining))
            )
        completed.update(ready)
        for node_id in ready:
            remaining.pop(node_id)


def safe_node_id(value: str, *, fallback: str = "task") -> str:
    normalized = re.sub(r"[^A-Za-z0-9_-]+", "_", str(value or "")).strip("_")
    if not normalized:
        normalized = fallback
    if not normalized[0].isalnum():
        normalized = f"n_{normalized}"
    return normalized[:80]


def _strict_object(properties: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": list(properties),
        "properties": properties,
    }


_STRING_ARRAY = {"type": "array", "items": {"type": "string"}}

PLAN_SUBTASK_OUTPUT_SCHEMA = _strict_object({
    "id": {
        "type": "string",
        "pattern": "^[A-Za-z0-9][A-Za-z0-9_-]*$",
    },
    "label": {"type": "string"},
    "objective": {"type": "string"},
    "deliverable": {"type": "string"},
    "acceptance_criteria": _STRING_ARRAY,
    "required_capabilities": _STRING_ARRAY,
    "optional_capabilities": _STRING_ARRAY,
    "deps": _STRING_ARRAY,
    "estimated_complexity": {
        "type": "string",
        "enum": ["low", "medium", "high"],
    },
})

TASK_PLAN_OUTPUT_SCHEMA = _strict_object({
    "schema_version": {"type": "string", "enum": ["1.0"]},
    "mode": {
        "type": "string",
        "enum": ["single_agent", "multi_agent_dag", "blocked"],
    },
    "rationale": _STRING_ARRAY,
    "subtasks": {"type": "array", "items": PLAN_SUBTASK_OUTPUT_SCHEMA},
    "uncovered_requirements": _STRING_ARRAY,
    "confidence": {"type": "number", "minimum": 0, "maximum": 1},
})
