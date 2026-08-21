from __future__ import annotations

"""Data-only readiness profiles; no chat parsing or action policy."""

from .contracts import ReadinessProfile, Requirement


READINESS_PROFILE_VERSION = "2026-08-20.1"


GENERAL = ReadinessProfile(
    task_kinds=("general",),
    contract="general.v1",
    label="通用任务",
    requirements=(
        Requirement("objective", ("objective", "title"), 15, False),
        Requirement("owner", ("resolved_owner", "system_planning"), 15, False),
        Requirement("deadline", ("deadline",), 15, False),
        Requirement("scope", ("deliverable", "scope", "subtask_boundary"), 10, False),
        Requirement("evidence", ("evidence_message_ids",), 10, False),
        Requirement("active_status", ("active_status",), 10, False),
        Requirement("unresolved_conflicts", ("conflict_free",), 0, False),
        Requirement(
            "acceptance_criteria",
            ("acceptance_criteria", "constraints", "subtask_acceptance"),
            20,
            required=False,
        ),
        Requirement(
            "risk_review",
            ("risks", "dependencies", "subtask_dependencies"),
            5,
            required=False,
        ),
        Requirement("explicit_plan_core", ("explicit_plan_core",), 0, False),
    ),
    minimum_score=75,
    score_required=("active_status", "unresolved_conflicts"),
    alternative_required_sets=((
        "explicit_plan_core", "active_status", "unresolved_conflicts",
    ),),
)

RESEARCH = ReadinessProfile(
    task_kinds=("research",),
    contract="research.v1",
    label="research",
    requirements=(
        Requirement("objective", ("objective", "title"), 25),
        Requirement("deliverable", ("deliverable",), 30),
        Requirement("evidence", ("evidence_message_ids",), 15),
        Requirement("active_status", ("active_status",), 10),
        Requirement("unresolved_conflicts", ("conflict_free",), 0),
        Requirement("acceptance_criteria", ("acceptance_criteria",), 20, False),
    ),
)

DOCUMENT = ReadinessProfile(
    task_kinds=("document_generation",),
    contract="document_generation.v1",
    label="document_generation",
    requirements=(
        Requirement("objective", ("objective", "title"), 20),
        Requirement("deliverable", ("deliverable",), 25),
        Requirement("owner", ("resolved_owner", "system_planning"), 20),
        Requirement("evidence", ("evidence_message_ids",), 10),
        Requirement("active_status", ("active_status",), 10),
        Requirement("unresolved_conflicts", ("conflict_free",), 0),
        Requirement("acceptance_criteria", ("acceptance_criteria",), 15, False),
    ),
)

COORDINATION = ReadinessProfile(
    task_kinds=("coordination_project", "multi_agent_project"),
    contract="coordination_project.v1",
    label="多 Agent 统筹",
    requirements=(
        Requirement("objective", ("objective", "title"), 20),
        Requirement("deliverable", ("deliverable", "scope", "subtask_boundary"), 20),
        Requirement("deadline", ("deadline",), 15),
        Requirement("evidence", ("evidence_message_ids",), 15),
        Requirement("active_status", ("active_status",), 10),
        Requirement("unresolved_conflicts", ("conflict_free",), 0),
        Requirement("acceptance_criteria", ("acceptance_criteria",), 20, False),
    ),
)

CALENDAR = ReadinessProfile(
    task_kinds=("calendar_change",),
    contract="calendar_change.v1",
    label="calendar_change",
    requirements=(
        Requirement("objective", ("objective", "title"), 20),
        Requirement("calendar_parameters", ("calendar_parameters",), 50),
        Requirement("evidence", ("evidence_message_ids",), 15),
        Requirement("active_status", ("active_status",), 15),
        Requirement("unresolved_conflicts", ("conflict_free",), 0),
    ),
)

PROFILES = (GENERAL, RESEARCH, DOCUMENT, COORDINATION, CALENDAR)


def profile_for(task_kind: str) -> ReadinessProfile:
    normalized = str(task_kind or "general")
    return next(
        (profile for profile in PROFILES if normalized in profile.task_kinds),
        GENERAL,
    )


__all__ = ["READINESS_PROFILE_VERSION", "profile_for"]
