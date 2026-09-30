"""Deterministic, read-only budgeting of already associated message evidence.

Selection changes what fits on the canvas, never a workstream's provenance or
business state. The caller budgets the root and visible workstreams first, then
passes only those visible workstreams and the remaining message-node budget.
"""
from __future__ import annotations

from collections import deque
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from .evidence_availability import is_readable_message

_CLOSED = {"resolved", "completed", "withdrawn", "superseded", "cancelled",
           "canceled", "rejected", "removed", "retracted", "satisfied"}
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _items(value: Any) -> list:
    return list(value) if isinstance(value, (list, tuple)) else []


def _message_ids(record: Mapping) -> set[str]:
    values = [*_items(record.get("evidenceMessageIds")),
              *_items(record.get("evidence_message_ids"))]
    values.extend(record.get(key) for key in ("sourceMessageId", "source_message_id"))
    return {identifier for value in values if (identifier := _text(value))}


def _timestamp(value: Any) -> int | None:
    """Comparable UTC microseconds; never guess the zone of a naive timestamp."""
    value = _text(value)
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            return None
        delta = parsed.astimezone(UTC) - _EPOCH
        return (delta.days * 86400 + delta.seconds) * 1_000_000 + delta.microseconds
    except (ValueError, OverflowError):
        return None


def _active_message(message: Mapping) -> bool:
    return is_readable_message(message)


def _fact_text(fact: Any) -> str:
    if isinstance(fact, str):
        return " ".join(fact.split()).casefold()
    if isinstance(fact, Mapping):
        return next((" ".join(value.split()).casefold()
                     for key in ("text", "value", "label", "title", "name", "description")
                     if (value := _text(fact.get(key)))), "")
    return ""


def _active_condition_ids(data: Mapping) -> set[str]:
    """Only an explicit active field fact can prioritize its own evidence.

    Legacy strings and unverified/closed facts remain ordinary evidence, not
    active blocker proof. Closed records suppress an exact same-text old fact;
    there is no semantic matching or borrowing the task's latest message.
    """
    result: set[str] = set()
    facts = data.get("conditionFacts")
    facts = facts if isinstance(facts, Mapping) else {}
    for field, resolved_field in (("dependencies", "resolvedDependencies"),
                                  ("risks", "resolvedRisks")):
        records = _items(facts.get(field))
        closed = {_fact_text(item) for item in _items(data.get(resolved_field))}
        closed.update(_fact_text(item) for item in records if isinstance(item, Mapping)
                      and _text(item.get("status")).lower() in _CLOSED)
        for item in records:
            if (isinstance(item, Mapping) and _text(item.get("status")).lower() == "active"
                    and (value := _fact_text(item)) and value not in closed):
                result.update(_message_ids(item))
    # A future/accepted structured blocker may supply its own provenance. A
    # bare blockingReason string or missing lifecycle does not qualify.
    blocker = data.get("blockingReason")
    if (isinstance(blocker, Mapping) and _text(blocker.get("status")).lower() == "active"
            and _fact_text(blocker)):
        result.update(_message_ids(blocker))
    return result


def _business_state_ids(data: Mapping) -> set[str]:
    """Use only accepted, available per-field observations; never raw proposals."""
    state = data.get("businessState")
    if not isinstance(state, Mapping) or state.get("status") != "accepted":
        return set()
    result: set[str] = set()
    for key in ("currentSummary", "nextStep", "progress"):
        field = state.get(key)
        if (isinstance(field, Mapping) and field.get("evidenceAvailable") is True
                and (_text(field.get("text")) or _text(field.get("value")))):
            result.update(_message_ids(field))
    for gate in _items(state.get("gates")):
        if (isinstance(gate, Mapping) and gate.get("status") == "active"
                and gate.get("scope") in {"workstream", "stage"}
                and gate.get("evidenceAvailable") is True):
            result.update(_message_ids(gate))
    return result


def select_evidence_message_ids(
    workstreams: Sequence[Mapping[str, Any]],
    messages: Mapping[str, Mapping[str, Any]],
    *,
    budget: int,
) -> tuple[list[str], dict[str, Any]]:
    """Return selected message IDs in chronology order and coverage metadata.

    ``workstreams`` contains only visible ``{"id": ..., "data": ...}`` nodes.
    Candidates must already occur in each node's ``evidenceMessageIds`` or
    ``evidence`` collection AND in the supplied active ``messages`` map. Even a
    latest/condition reference cannot dynamically add an unrelated message.

    Priority is one latest available quote per track (shared quotes count for
    all their tracks), then active field-condition and accepted business-state
    evidence in fair rounds,
    then all remaining evidence newest first. A missing latest reference uses
    that track's most recent available quote for *selection only*. Unknown or
    naive timestamps never outrank a known timestamp and sort last in the
    final chronology. Equal timestamps use message ID as a stable tie-breaker;
    the returned order does not assert strict temporal order between ties.
    """
    limit = max(0, int(budget))
    active = {mid: message for mid, message in messages.items()
              if isinstance(mid, str) and mid and isinstance(message, Mapping)
              and _active_message(message)}
    timestamps = {mid: _timestamp(message.get("timestamp")) for mid, message in active.items()}

    def recent_key(mid: str) -> tuple:
        timestamp = timestamps[mid]
        return (timestamp is None, -timestamp if timestamp is not None else 0, mid)

    def chronology_key(mid: str) -> tuple:
        timestamp = timestamps[mid]
        return (timestamp is None, timestamp if timestamp is not None else 0, mid)

    plans = []
    eligible: set[str] = set()
    unavailable: set[str] = set()
    for node in workstreams:
        data = node.get("data")
        data = data if isinstance(data, Mapping) else {}
        associated = {_text(mid) for mid in _items(data.get("evidenceMessageIds")) if _text(mid)}
        associated.update(_text(item.get("id")) for item in _items(data.get("evidence"))
                          if isinstance(item, Mapping) and _text(item.get("id")))
        candidates = associated & active.keys()
        unavailable.update(associated - active.keys())
        eligible.update(candidates)
        latest = _text(data.get("latestDiscussionMessageId"))
        if latest not in candidates:
            latest = min(candidates, key=recent_key) if candidates else ""
        conditions = _active_condition_ids(data) & candidates
        business_state = _business_state_ids(data) & candidates
        plans.append({"candidates": candidates, "latest": latest,
                      "conditions": conditions, "business_state": business_state})

    selected: set[str] = set()
    for plan in plans:
        if len(selected) >= limit:
            break
        if plan["latest"]:
            selected.add(plan["latest"])

    # A large number of facts on the first track must not consume the budget
    # before another visible track receives its active condition evidence.
    queues = [deque(sorted(plan["conditions"] | plan["business_state"], key=recent_key))
              for plan in plans]
    while len(selected) < limit:
        added = False
        for queue in queues:
            while queue and queue[0] in selected:
                queue.popleft()
            if queue and len(selected) < limit:
                selected.add(queue.popleft())
                added = True
        if not added:
            break
    for mid in sorted(eligible - selected, key=recent_key):
        if len(selected) >= limit:
            break
        selected.add(mid)

    latest_ids = {plan["latest"] for plan in plans if plan["latest"]}
    condition_ids = set().union(*(plan["conditions"] for plan in plans))
    business_state_ids = set().union(*(plan["business_state"] for plan in plans))
    metadata = {
        "strategy": "current_per_track_then_recent",
        "budget": limit,
        "eligibleCount": len(eligible),
        "selectedCount": len(selected),
        "omittedCount": len(eligible - selected),
        "unavailableCount": len(unavailable),
        "workstreamCount": len(plans),
        "workstreamsWithEvidence": sum(bool(plan["candidates"]) for plan in plans),
        "coveredWorkstreamCount": sum(bool(plan["candidates"] & selected) for plan in plans),
        "latestEvidenceCount": len(latest_ids),
        "selectedLatestEvidenceCount": len(latest_ids & selected),
        "activeConditionEvidenceCount": len(condition_ids),
        "selectedActiveConditionEvidenceCount": len(condition_ids & selected),
        "businessStateEvidenceCount": len(business_state_ids),
        "selectedBusinessStateEvidenceCount": len(business_state_ids & selected),
        "unknownTimestampCount": sum(timestamps[mid] is None for mid in selected),
    }
    return sorted(selected, key=chronology_key), metadata
