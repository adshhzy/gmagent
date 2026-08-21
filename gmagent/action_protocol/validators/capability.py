from __future__ import annotations

from typing import Any

from ...group_member_policy import member_name, resolve_agent_reference
from ...domain_contracts import ExecutionProposal
from ..contracts import ValidationContext, Violation


def validate_capabilities(
    proposal: ExecutionProposal,
    context: ValidationContext,
) -> tuple[Violation, ...]:
    required = {
        str(item).strip().casefold()
        for item in proposal.required_capabilities
        if str(item or "").strip()
    }
    if not required:
        return ()
    selected = {
        resolve_agent_reference(context.group_members, item)
        for item in proposal.target_agent_refs
    }
    selected.discard(None)
    members = [
        member
        for member in context.group_members
        if not selected or member_name(member) in selected
    ]
    available: set[str] = set()
    for member in members:
        metadata = member.get("metadata") if isinstance(member.get("metadata"), dict) else {}
        values: list[Any] = [
            *(member.get("capabilities") or []),
            *(metadata.get("capabilities") or []),
            *(member.get("roles") or []),
        ]
        for value in values:
            capability = value.get("id") if isinstance(value, dict) else value
            if str(capability or "").strip():
                available.add(str(capability).strip().casefold())
    missing = sorted(required.difference(available))
    if not missing:
        return ()
    return (Violation(
        code="REQUIRED_CAPABILITY_NOT_AVAILABLE",
        path="required_capabilities",
        message="当前目标 Agent 或群内 Agent 组合无法覆盖声明的必要能力。",
        details={"missing": missing},
    ),)


__all__ = ["validate_capabilities"]
