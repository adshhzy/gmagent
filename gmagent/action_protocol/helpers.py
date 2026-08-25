from __future__ import annotations

from typing import Any, Iterable

from ..group_member_policy import member_actor_type, member_name, member_references
from ..domain_contracts import ObservedTaskDelta
from ..task_delta_projection import project_task_delta


_STRONG_AUTHORITY_ROLES = {
    "owner", "admin", "manager", "decision_maker", "approver", "负责人",
    "product_owner", "project_manager",
    "管理员", "决策人", "审批人", "产品负责人", "项目经理",
}
_AUTHORITY_ROLES = _STRONG_AUTHORITY_ROLES | {"requester", "请求人"}


def actor_member(
    members: Iterable[dict[str, Any]],
    author: str,
) -> dict[str, Any] | None:
    normalized = str(author or "").strip().lstrip("@").casefold()
    matches = [
        member
        for member in members
        if normalized in {
            str(item).strip().lstrip("@").casefold()
            for item in member_references(member)
        }
    ]
    return matches[0] if len(matches) == 1 else None


def has_decision_authority(member: dict[str, Any] | None) -> bool:
    if not isinstance(member, dict):
        return False
    metadata = member.get("metadata") if isinstance(member.get("metadata"), dict) else {}
    roles = {
        str(value or "").strip().casefold()
        for value in [
            member.get("role"),
            metadata.get("role"),
            *(member.get("roles") if isinstance(member.get("roles"), list) else []),
        ]
        if str(value or "").strip()
    }
    return bool(
        member.get("decision_authority") is True
        or member.get("decisionAuthority") is True
        or metadata.get("decision_authority") is True
        or roles.intersection(_AUTHORITY_ROLES)
    )


def has_graph_execution_authority(member: dict[str, Any] | None) -> bool:
    """Require an explicit/managerial mandate for multi-Agent execution."""

    if not isinstance(member, dict):
        return False
    metadata = member.get("metadata") if isinstance(member.get("metadata"), dict) else {}
    roles = {
        str(value or "").strip().casefold()
        for value in [
            member.get("role"), metadata.get("role"),
            *(member.get("roles") if isinstance(member.get("roles"), list) else []),
        ]
        if str(value or "").strip()
    }
    return bool(
        member.get("decision_authority") is True
        or member.get("decisionAuthority") is True
        or metadata.get("decision_authority") is True
        or roles.intersection(_STRONG_AUTHORITY_ROLES)
    )


def actor_owns_work(member: dict[str, Any] | None, work: dict[str, Any] | None) -> bool:
    if not isinstance(member, dict) or not isinstance(work, dict):
        return False
    if member_actor_type(member) != "human":
        return False
    references = {
        str(item).strip().lstrip("@").casefold()
        for item in member_references(member)
    }
    owners = {
        str(work.get(key) or "").strip().lstrip("@").casefold()
        for key in (
            "accountable_owner", "owner", "execution_owner", "created_by",
        )
        if str(work.get(key) or "").strip()
    }
    return bool(owners.intersection(references))


def normalized_work_ref(value: Any) -> str | None:
    raw = str(value or "").strip()
    if not raw or ":" not in raw:
        return None
    kind, ref_id = raw.split(":", 1)
    if kind not in {"goal", "candidate", "task", "new_intent"} or not ref_id:
        return None
    return f"{kind}:{ref_id}"


def work_index(items: Iterable[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    indexed: dict[str, dict[str, Any]] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("type") or item.get("_record_type") or "")
        ref_id = str(item.get("id") or "")
        if kind in {"goal", "candidate", "task"} and ref_id:
            indexed[f"{kind}:{ref_id}"] = item
    return indexed


def task_from_delta(delta: ObservedTaskDelta) -> dict[str, Any]:
    return project_task_delta({}, delta)


def effective_task_from_delta(
    delta: ObservedTaskDelta,
    context: Any,
) -> dict[str, Any]:
    """Overlay one fragment on its trusted accumulated work projection."""

    indexed = work_index(getattr(context, "work_items", ()))
    work_ref: str | None = None
    if delta.link_type in {"candidate", "task"} and delta.link_id:
        requested = f"{delta.link_type}:{delta.link_id}"
        if requested in indexed:
            work_ref = requested
        else:
            matches = [
                ref for ref in indexed
                if ref.split(":", 1)[1] == str(delta.link_id)
            ]
            if len(matches) == 1:
                work_ref = matches[0]
    elif delta.link_type == "new_intent":
        work_ref = getattr(context, "batch_work_refs", {}).get(
            delta.intent_key
        )
    return project_task_delta(
        indexed.get(str(work_ref or ""), {}),
        delta,
    )


def resolve_delta_work_ref(
    delta: ObservedTaskDelta,
    context: Any,
    context_links: Iterable[Any] = (),
) -> str | None:
    """Resolve an exact runtime identity, tolerating only unambiguous type drift."""

    indexed = work_index(getattr(context, "work_items", ()))
    def canonical(ref: str) -> str:
        item = indexed.get(ref) or {}
        target_task_id = str(item.get("target_task_id") or "")
        promoted = f"task:{target_task_id}"
        if ref.startswith("candidate:") and target_task_id and promoted in indexed:
            return promoted
        return ref

    if delta.link_type in {"candidate", "task"} and delta.link_id:
        requested = f"{delta.link_type}:{delta.link_id}"
        if requested in indexed:
            return canonical(requested)
        matches = [
            ref for ref in indexed
            if ref.split(":", 1)[1] == str(delta.link_id)
        ]
        return canonical(matches[0]) if len(matches) == 1 else None
    if delta.link_type == "new_intent":
        batch_ref = getattr(context, "batch_work_refs", {}).get(
            delta.intent_key
        )
        if batch_ref in indexed:
            return canonical(batch_ref)
        if delta.work_relation != "same_work":
            return None
        linked: list[str] = []
        for link in context_links:
            kind = str(getattr(link, "link_type", "") or "")
            ref_id = str(getattr(link, "link_id", "") or "")
            ref = f"{kind}:{ref_id}"
            if kind in {"candidate", "task"} and ref in indexed:
                linked.append(ref)
        unique = list(dict.fromkeys(linked))
        return canonical(unique[0]) if len(unique) == 1 else None
    return None


def task_with_available_agent(
    delta: ObservedTaskDelta,
    context: Any,
) -> dict[str, Any]:
    task = effective_task_from_delta(delta, context)
    required = {
        str(item).strip().casefold()
        for item in delta.required_capabilities
        if str(item or "").strip()
    }
    for member in getattr(context, "group_members", ()):
        if member_actor_type(member) != "agent":
            continue
        metadata = (
            member.get("metadata")
            if isinstance(member.get("metadata"), dict)
            else {}
        )
        available: set[str] = set()
        for value in [
            *(member.get("capabilities") or []),
            *(metadata.get("capabilities") or []),
            *(member.get("roles") or []),
        ]:
            capability = value.get("id") if isinstance(value, dict) else value
            if str(capability or "").strip():
                available.add(str(capability).strip().casefold())
        if required and not required.issubset(available):
            continue
        task["execution_owner"] = member_name(member)
        break
    return task


def canonical_member_ref(member: dict[str, Any]) -> str:
    return member_name(member) or str(member.get("id") or "").strip()


__all__ = [
    "actor_member",
    "actor_owns_work",
    "canonical_member_ref",
    "effective_task_from_delta",
    "has_decision_authority",
    "has_graph_execution_authority",
    "normalized_work_ref",
    "resolve_delta_work_ref",
    "task_with_available_agent",
    "task_from_delta",
    "work_index",
]
