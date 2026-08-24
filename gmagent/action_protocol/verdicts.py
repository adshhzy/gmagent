from __future__ import annotations

"""Mechanical verdict construction shared by proposal compilers."""

from collections.abc import Iterable

from .contracts import (
    ProposalVerdict,
    ValidationVerdict,
    Violation,
)


def proposal_verdict(
    *,
    proposal_id: str,
    kind: str,
    action: str,
    violations: Iterable[Violation],
    resolved_agent_refs: tuple[str, ...] = (),
    resolved_work_ref: str | None = None,
) -> ProposalVerdict:
    items = tuple(unique_violations(violations))
    return ProposalVerdict(
        proposal_id=proposal_id,
        proposal_kind=kind,  # type: ignore[arg-type]
        action=action,
        verdict=violation_verdict(items),
        violations=items,
        resolved_agent_refs=resolved_agent_refs,
        resolved_work_ref=resolved_work_ref,
    )


def violation_verdict(
    violations: tuple[Violation, ...],
) -> ValidationVerdict:
    codes = {item.code for item in violations}
    if not codes:
        return "ACCEPT"
    if "SOURCE_MESSAGE_STALE" in codes:
        return "STALE"
    if any(code.startswith("FORBIDDEN_") for code in codes):
        return "REJECT"
    if all(is_approval_violation(code) for code in codes):
        return "NEEDS_APPROVAL"
    return "NEEDS_REVISION"


def plan_status(verdicts: list[ProposalVerdict]) -> ValidationVerdict:
    values = {item.verdict for item in verdicts}
    for value in ("STALE", "REJECT", "NEEDS_APPROVAL", "NEEDS_REVISION"):
        if value in values:
            return value  # type: ignore[return-value]
    return "ACCEPT"


def effective_plan_status(
    verdicts: list[ProposalVerdict],
    *,
    interaction_action: str | None = None,
    execution_actions: Iterable[str] = (),
) -> ValidationVerdict:
    """Expose a deliberate approval request as pending, not completed."""

    status = plan_status(verdicts)
    if status == "ACCEPT" and (
        interaction_action == "request_authorization"
        or "request_approval" in set(execution_actions)
    ):
        return "NEEDS_APPROVAL"
    return status


def is_approval_violation(code: str) -> bool:
    return bool(
        "REQUIRES_APPROVAL" in code
        or "REQUIRES_AUTHORITY" in code
        or ("REQUIRES" in code and "AUTHORITY" in code)
    )


def unique_violations(values: Iterable[Violation]) -> list[Violation]:
    result: list[Violation] = []
    seen: set[tuple[str, str]] = set()
    for item in values:
        key = (item.code, item.path)
        if key in seen:
            continue
        seen.add(key)
        result.append(item)
    return result


__all__ = ["effective_plan_status", "plan_status", "proposal_verdict"]
