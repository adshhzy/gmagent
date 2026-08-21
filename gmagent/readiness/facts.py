from __future__ import annotations

"""Project canonical task fields into boolean readiness facts."""

from typing import Any, Mapping

from ..group_member_policy import resolve_agent_reference, resolve_human_reference


def project_readiness_facts(
    task: Mapping[str, Any],
    group_members: list[dict[str, Any]] | None,
) -> dict[str, bool]:
    value = dict(task or {})
    plan = value.get("user_execution_plan")
    subtasks = [
        item for item in (plan.get("subtasks") or []) if isinstance(item, dict)
    ] if isinstance(plan, dict) else []
    members = list(group_members or [])
    owner = str(
        value.get("execution_owner")
        or value.get("accountable_owner")
        or value.get("owner")
        or ""
    ).strip()
    resolved_owner = bool(
        resolve_agent_reference(members, owner)
        or resolve_human_reference(members, owner)
        or (group_members is None and owner)
    )
    reasons = set(_strings(value.get("reason_codes")))
    reasons.update(
        reason
        for item in value.get("history") or []
        if isinstance(item, dict)
        for reason in _strings(item.get("reason_codes"))
    )
    system_planning = bool(
        "system_planning_requested" in reasons
        or (
            isinstance(plan, dict)
            and plan.get("mode") == "user_guided"
            and subtasks
        )
        or any(
            str(item.get("assignment_policy") or "auto") != "hard"
            for item in subtasks
        )
    )
    active = str(value.get("status") or "active").strip().casefold() in {
        "active", "pending",
    }
    facts = {
        key: _present(value.get(key))
        for key in (
            "objective", "deliverable", "deadline", "scope", "constraints",
            "acceptance_criteria", "evidence_message_ids", "risks",
            "dependencies", "participants",
        )
    }
    facts.update({
        "title": bool(
            str(value.get("title") or "").strip()
            and str(value.get("title") or "").strip() != "未命名任务"
        ),
        "resolved_owner": resolved_owner,
        "system_planning": system_planning,
        "active_status": active,
        "conflict_free": not bool(value.get("has_unresolved_conflicts")),
        "subtask_boundary": any(
            _present(item.get("objective")) or _present(item.get("deliverable"))
            for item in subtasks
        ),
        "subtask_acceptance": any(
            _present(item.get("acceptance_criteria")) for item in subtasks
        ),
        "subtask_dependencies": any(
            _present(item.get("deps")) for item in subtasks
        ),
    })
    # A calendar change may be extracted as one bounded ``scope`` value
    # containing old/new time, room, participants and conflict handling.  Do
    # not require the LLM to duplicate those same facts into deadline and
    # constraints merely to satisfy readiness.
    facts["calendar_parameters"] = bool(
        facts["scope"]
        or (
            (facts["deadline"] or facts["constraints"])
            and (facts["participants"] or facts["constraints"])
        )
    )
    facts["explicit_plan_core"] = bool(
        subtasks
        and (facts["objective"] or facts["title"])
        and (facts["deliverable"] or facts["scope"] or facts["subtask_boundary"])
        and (
            any(_present(item.get("assigned_agent")) for item in subtasks)
            or system_planning
        )
        and facts["evidence_message_ids"]
    )
    return facts


def _present(value: Any) -> bool:
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, tuple, set, dict)):
        return bool(value)
    return value is not None and value is not False


def _strings(value: Any) -> list[str]:
    if not isinstance(value, (list, tuple, set)):
        return []
    return [str(item).strip() for item in value if str(item).strip()]


__all__ = ["project_readiness_facts"]
