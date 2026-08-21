from __future__ import annotations

"""Generic evaluator over declarative typed-field profiles."""

from copy import deepcopy
from typing import Any, Mapping

from .facts import project_readiness_facts
from .profiles import READINESS_PROFILE_VERSION, profile_for


def score_task_readiness(
    task: Mapping[str, Any],
    group_members: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    value = dict(task or {})
    profile = profile_for(str(value.get("task_kind") or "general"))
    facts = project_readiness_facts(value, group_members)
    satisfied = {
        requirement.name: any(facts.get(field, False) for field in requirement.any_of)
        for requirement in profile.requirements
    }
    required_missing = [
        requirement.name
        for requirement in profile.requirements
        if requirement.required and not satisfied[requirement.name]
    ]
    advisory = [
        requirement.name
        for requirement in profile.requirements
        if not requirement.required and not satisfied[requirement.name]
    ]
    score = min(100, sum(
        requirement.weight
        for requirement in profile.requirements
        if satisfied[requirement.name]
    ))
    score_path = bool(
        profile.minimum_score is not None
        and score >= profile.minimum_score
        and all(satisfied.get(name, False) for name in profile.score_required)
    )
    alternative_path = any(
        all(satisfied.get(name, False) for name in names)
        for names in profile.alternative_required_sets
    )
    runnable = bool(
        (not required_missing if profile.minimum_score is None else score_path)
        or alternative_path
    )
    missing = (
        [
            requirement.name
            for requirement in profile.requirements
            if not satisfied[requirement.name]
            and requirement.name != "explicit_plan_core"
        ]
        if profile.minimum_score is not None
        else required_missing
    )
    explicit_acceptance = _strings(value.get("acceptance_criteria"))
    return {
        "score": score,
        "missing_fields": missing,
        "advisory_fields": advisory,
        "is_runnable": runnable,
        "summary": (
            f"{profile.label}可执行性 {score}/100，声明字段满足执行合同。"
            if runnable
            else f"{profile.label}可执行性 {score}/100，仍缺："
            f"{'、'.join(missing) or '关键字段'}。"
        ),
        "readiness_contract": profile.contract,
        "readiness_profile_version": READINESS_PROFILE_VERSION,
        "completion_contract": explicit_acceptance,
        "completion_contract_source": (
            "explicit_task_fact" if explicit_acceptance else None
        ),
    }


def apply_task_readiness_profile(
    task: Mapping[str, Any],
    generic_readiness: Mapping[str, Any],
) -> dict[str, Any]:
    """Apply a typed profile while preserving legacy general projections."""

    if str(task.get("task_kind") or "general") == "general":
        return deepcopy(dict(generic_readiness or {}))
    return score_task_readiness(task, None)


def _strings(value: Any) -> list[str]:
    if not isinstance(value, (list, tuple, set)):
        return []
    return [str(item).strip() for item in value if str(item).strip()]


__all__ = ["apply_task_readiness_profile", "score_task_readiness"]
