"""Stable, content-aware revisions for AgentTask planning and dispatch."""

from __future__ import annotations

import hashlib
import json
from typing import Any


# Only fields that can change the generated execution graph belong here.  In
# particular, lifecycle state and planner output must not affect this digest:
# applying a plan event would otherwise make the plan stale immediately.
_PLANNING_INPUT_FIELDS = (
    "title",
    "objective",
    "deliverable",
    "target_agent",
    "recommended_team",
    "requester",
    "deadline",
    "description",
    "scope",
    "inputs",
    "execution_steps",
    "user_execution_plan",
    "acceptance_criteria",
    "constraints",
    "dependencies",
    "risks",
    "participants",
    "evidence_message_ids",
    "evidence_context",
    "source_goal_facts",
    "source_goal_id",
    "source_track_id",
    "source_task_id",
    "planning_request_type",
    "text_instruction_contract",
)


def agent_task_revision(agent_task: dict[str, Any]) -> str:
    """Return a revision that changes whenever planner inputs change.

    Goal/track revisions alone are not sufficient: a committed Task can be
    coalesced back into the same AgentTask after a Goal revision is frozen.
    Combining the lineage revision with a canonical input digest preserves
    human-readable provenance while making dispatcher idempotency correct.
    """

    base_revision = _base_revision(agent_task)
    planning_input = {
        field: agent_task.get(field)
        for field in _PLANNING_INPUT_FIELDS
        if field in agent_task
    }
    canonical = json.dumps(
        planning_input,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]
    return f"{base_revision}-c-{digest}"


def _base_revision(agent_task: dict[str, Any]) -> str:
    for field, prefix in (
        ("source_goal_revision", "goal"),
        ("sourceGoalRevision", "goal"),
        ("source_track_revision", "track"),
        ("sourceTrackRevision", "track"),
        ("source_task_revision", "task"),
        ("sourceTaskRevision", "task"),
        ("revision", "task"),
    ):
        value = agent_task.get(field)
        if value is not None and str(value).strip():
            return f"{prefix}-{value}"
    return "task-0"
