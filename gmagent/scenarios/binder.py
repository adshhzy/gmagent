from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
import os
from typing import Any

from .contracts import (
    ParticipantExclusion,
    ScenarioParticipant,
    StartScenarioRunRequest,
)
from .errors import ScenarioAuthorizationError, ScenarioBindingError
from .registry import ScenarioDefinition


@dataclass(frozen=True)
class BoundScenario:
    participants: list[ScenarioParticipant]
    excluded_members: list[ParticipantExclusion]
    coordinator_agent_id: str
    report_deadline: datetime


def bind_daily_standup(
    request: StartScenarioRunRequest,
    definition: ScenarioDefinition,
) -> BoundScenario:
    _authorize(request, definition)
    member_ids = [member.id for member in request.group_members]
    if len(member_ids) != len(set(member_ids)):
        raise ScenarioBindingError(["groupMembers contains duplicate stable member ids"])

    participants: list[ScenarioParticipant] = []
    excluded: list[ParticipantExclusion] = []
    project_id = request.parameters.project.id
    selector = definition.participant_selector
    group_agent_ids = {
        member.id
        for member in request.group_members
        if member.actor_type == selector.actor_type
    }
    missing_selected = (
        set(request.parameters.participant_ids) - group_agent_ids
        if request.parameters.participant_scope == "selected_agents"
        else set()
    )
    if missing_selected:
        raise ScenarioBindingError([
            "selected participant is not an Agent in this group: "
            + ", ".join(sorted(missing_selected)),
        ])
    for member in request.group_members:
        if member.actor_type != selector.actor_type:
            continue
        reason = _scope_exclusion_reason(
            member.id,
            member.roles,
            member.metadata,
            scope=request.parameters.participant_scope,
            project_id=project_id,
            participant_ids=request.parameters.participant_ids,
            participant_roles=request.parameters.participant_roles,
            excluded_participant_ids=request.parameters.excluded_participant_ids,
        ) or _exclusion_reason(
            member.enabled,
            member.metadata,
            project_id=project_id,
            active_only=selector.active_only,
            execution_backend_required=selector.execution_backend_required,
            respect_project_access=selector.respect_project_access,
        )
        if reason:
            excluded.append(ParticipantExclusion(
                memberId=member.id,
                displayName=member.display_name,
                reason=reason,
            ))
            continue
        execution = dict(member.metadata.get("execution") or {})
        participants.append(ScenarioParticipant(
            memberId=member.id,
            displayName=member.display_name,
            roles=list(dict.fromkeys(member.roles)),
            execution=execution,
        ))

    if not participants:
        issues = ["no eligible executable Agent is available for the standup"]
        issues.extend(
            f"{item.member_id}: {item.reason}"
            for item in excluded
        )
        raise ScenarioBindingError(issues)

    participants.sort(key=lambda item: item.member_id)
    coordinator_id = _resolve_coordinator(
        request.parameters.coordinator_agent_id,
        participants,
    )
    deadline = request.parameters.report_deadline or (
        request.occurred_at + timedelta(seconds=request.parameters.report_timeout_seconds)
    )
    if deadline <= request.occurred_at:
        raise ScenarioBindingError(["reportDeadline must be after occurredAt"])
    return BoundScenario(
        participants=participants,
        excluded_members=excluded,
        coordinator_agent_id=coordinator_id,
        report_deadline=deadline,
    )


def _scope_exclusion_reason(
    member_id: str,
    roles: list[str],
    metadata: dict[str, Any],
    *,
    scope: str,
    project_id: str,
    participant_ids: list[str],
    participant_roles: list[str],
    excluded_participant_ids: list[str],
) -> str | None:
    if member_id in excluded_participant_ids:
        return "explicitly_excluded"
    if scope == "selected_agents" and member_id not in participant_ids:
        return "not_selected"
    if scope == "project_agents":
        project_ids = metadata.get("project_ids", metadata.get("projectIds"))
        if not isinstance(project_ids, list) or not project_ids:
            return "project_membership_not_declared"
        if project_id not in {str(item) for item in project_ids}:
            return "project_access_not_granted"
    if (
        scope == "role_filtered_agents"
        and not set(roles).intersection(participant_roles)
    ):
        return "role_not_selected"
    return None


def _authorize(
    request: StartScenarioRunRequest,
    definition: ScenarioDefinition,
) -> None:
    requester = request.requester
    if requester.actor_type != "human":
        raise ScenarioAuthorizationError("scenario runs must be explicitly started by a human")
    if os.getenv(
        "GM_SPECIAL_SCENARIO_REQUIRE_START_AUTHORITY", "false"
    ).strip().lower() not in {"1", "true", "yes", "on"}:
        return
    authorized_roles = set(definition.allowed_roles)
    if requester.decision_authority:
        return
    if authorized_roles.intersection(requester.roles):
        return
    raise ScenarioAuthorizationError(
        "requester lacks authority to start this scenario",
    )


def _exclusion_reason(
    enabled: bool,
    metadata: dict[str, Any],
    *,
    project_id: str,
    active_only: bool,
    execution_backend_required: bool,
    respect_project_access: bool,
) -> str | None:
    if active_only and (not enabled or metadata.get("enabled") is False):
        return "agent_disabled"
    reporting = metadata.get("reporting")
    if isinstance(reporting, dict) and reporting.get("enabled") is False:
        return "reporting_disabled"
    execution = metadata.get("execution")
    if not isinstance(execution, dict):
        execution = {}
    if execution_backend_required and not str(execution.get("backend") or "").strip():
        return "missing_execution_backend"
    if respect_project_access:
        project_ids = metadata.get("project_ids", metadata.get("projectIds"))
        if isinstance(project_ids, list) and project_ids:
            normalized = {str(item) for item in project_ids}
            if project_id not in normalized:
                return "project_access_not_granted"
    return None


def _resolve_coordinator(
    requested_id: str | None,
    participants: list[ScenarioParticipant],
) -> str:
    by_id = {item.member_id: item for item in participants}
    if requested_id:
        if requested_id not in by_id:
            raise ScenarioBindingError([
                f"coordinator Agent {requested_id} is not an eligible participant",
            ])
        return requested_id
    preferred_roles = {"meeting_coordinator", "delivery_coordinator", "coordinator"}
    preferred = [
        item.member_id
        for item in participants
        if preferred_roles.intersection(item.roles)
    ]
    return preferred[0] if preferred else participants[0].member_id
