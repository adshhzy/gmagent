from __future__ import annotations

"""Read-only canonical WorkStream projection over legacy persistence DTOs."""

from copy import deepcopy
from typing import Any, Iterable


_PHASE_RANK = {
    "ephemeral": 0,
    "candidate": 1,
    "committed": 2,
    "running": 3,
    "closed": 4,
    "rejected": 4,
}


def project_work_streams(
    *,
    goals: Iterable[dict[str, Any]],
    candidates: Iterable[dict[str, Any]],
    tasks: Iterable[dict[str, Any]],
    agent_tasks: Iterable[dict[str, Any]] = (),
) -> list[dict[str, Any]]:
    """Expose one lifecycle aggregate without introducing another write store."""

    grouped: dict[str, list[tuple[str, dict[str, Any]]]] = {}
    for kind, records in (
        ("goal", goals),
        ("candidate", candidates),
        ("task", tasks),
    ):
        for record in records:
            if not isinstance(record, dict) or not record.get("id"):
                continue
            identity = str(
                record.get("canonical_work_id")
                or record.get("canonicalWorkId")
                or record.get("work_intent_id")
                or record.get("workIntentId")
                or f"{kind}:{record['id']}"
            )
            grouped.setdefault(identity, []).append((kind, record))

    envelopes = [
        item for item in agent_tasks
        if isinstance(item, dict) and item.get("id")
    ]
    streams = [
        _project_one(identity, records, envelopes)
        for identity, records in grouped.items()
    ]
    streams.sort(key=lambda item: (
        _PHASE_RANK.get(str(item.get("phase") or "ephemeral"), 0),
        str(item.get("updated_at") or ""),
        str(item.get("id") or ""),
    ), reverse=True)
    return streams


def _project_one(
    identity: str,
    records: list[tuple[str, dict[str, Any]]],
    agent_tasks: list[dict[str, Any]],
) -> dict[str, Any]:
    ranked = sorted(
        records,
        key=lambda item: (
            _PHASE_RANK[_phase(item[0], item[1])],
            int(item[1].get("revision") or 0),
        ),
        reverse=True,
    )
    primary_kind, primary = ranked[0]
    phase = _phase(primary_kind, primary)
    description = _description(primary)
    record_refs = [
        {
            "type": kind,
            "id": str(record.get("id")),
            "active": bool(
                kind != "candidate"
                or str(record.get("status") or "") != "merged"
            ),
        }
        for kind, record in records
    ]
    record_ids = {item["id"] for item in record_refs}
    related_agent_tasks = [
        deepcopy(item)
        for item in agent_tasks
        if str(item.get("work_intent_id") or "") == identity
        or str(item.get("source_track_id") or "") in record_ids
        or str(item.get("source_task_id") or "") in record_ids
        or str(item.get("source_candidate_id") or "") in record_ids
    ]
    return {
        "schema_version": "1.0",
        "id": identity,
        "phase": phase,
        "status": str(primary.get("status") or "open"),
        "revision": max(int(item.get("revision") or 0) for _, item in records),
        "title": str(
            primary.get("title")
            or description.get("title")
            or primary.get("goal")
            or ""
        ),
        "objective": str(
            primary.get("objective") or description.get("objective") or ""
        ),
        "deliverable": str(
            primary.get("deliverable") or description.get("deliverable") or ""
        ),
        "owner": primary.get("owner") or description.get("owner"),
        "record_refs": record_refs,
        "lifecycle_aliases": [
            f"{item['type']}:{item['id']}" for item in record_refs
        ],
        "active_record": {
            "type": primary_kind,
            "id": str(primary.get("id")),
        },
        "formation": {
            "signal": str(primary.get("formation_signal") or "none"),
            "status": str(primary.get("promotion_status") or ""),
            "score": int(primary.get("formation_score") or 0),
            "blockers": list(primary.get("promotion_blockers") or []),
        },
        "readiness": {
            "score": int(primary.get("readiness_score") or 0),
            "runnable": bool(primary.get("is_runnable")),
            "missing_fields": list(primary.get("missing_fields") or []),
        },
        "has_conflict": bool(primary.get("has_unresolved_conflicts")),
        "agent_task_refs": [
            {
                "id": str(item.get("id")),
                "status": str(item.get("status") or ""),
                "assigned_agent": item.get("assigned_agent"),
            }
            for item in related_agent_tasks
        ],
        "updated_at": str(
            primary.get("updated_at")
            or primary.get("last_updated_at")
            or primary.get("created_at")
            or ""
        ),
    }


def _description(record: dict[str, Any]) -> dict[str, Any]:
    event = record.get("event")
    if not isinstance(event, dict):
        return record
    value = event.get("task_description")
    return value if isinstance(value, dict) else record


def _phase(kind: str, record: dict[str, Any]) -> str:
    status = str(record.get("status") or "").lower()
    if status in {"cancelled", "canceled", "ignored", "rejected"}:
        return "rejected"
    if status in {"completed", "closed", "done"}:
        return "closed"
    if kind == "task":
        return "running" if status in {"running", "in_progress"} else "committed"
    if kind == "candidate":
        if status == "merged" and (
            record.get("merged_task_id") or record.get("target_task_id")
        ):
            return "committed"
        return "candidate"
    return "ephemeral"


__all__ = ["project_work_streams"]
