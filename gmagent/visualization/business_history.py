"""Source-bounded, read-only projection of recorded business-state versions."""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Callable
from .evidence_availability import is_readable_message


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _ids(value: Any) -> list[str]:
    return list(dict.fromkeys(_text(item) for item in value if _text(item))) if isinstance(value, list) else []


def _instant(value: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(_text(value).replace("Z", "+00:00"))
        return parsed.astimezone(UTC) if parsed.tzinfo else None
    except (TypeError, ValueError, OverflowError):
        return None


def _stamp(commit: dict, messages: dict[str, dict]) -> str:
    return (_text(messages.get(_text(commit.get("source_message_id")), {}).get("timestamp"))
            or _text(commit.get("observed_at")))


def _accepted(state: Any) -> bool:
    return (isinstance(state, dict) and isinstance(state.get("commit"), dict)
            and bool(_text(state["commit"].get("command_id"))))


def _references(value: Any) -> set[str]:
    """Collect only explicit provenance references, never infer from prose."""
    result: set[str] = set()
    if isinstance(value, dict):
        result.update(_ids(value.get("evidence_message_ids")))
        result.update(_ids(value.get("value_evidence_message_ids")))
        if _text(value.get("source_message_id")):
            result.add(_text(value["source_message_id"]))
        for item in value.values():
            if isinstance(item, (dict, list)):
                result.update(_references(item))
    elif isinstance(value, list):
        for item in value:
            result.update(_references(item))
    return result


def _at_version(messages: dict[str, dict], commit: dict, *, references=None, index=None) -> dict[str, dict]:
    boundary = _instant(_stamp(commit, messages))
    if boundary is None:
        return {}
    positions, instants = index or (
        {mid: index for index, mid in enumerate(messages)},
        {mid: _instant(message.get("timestamp")) for mid, message in messages.items()},
    )
    source_position = positions.get(_text(commit.get("source_message_id")))
    selected = {}
    for mid in (references if references is not None else messages):
        if mid not in messages:
            continue
        message = messages[mid]
        instant = instants[mid]
        if instant is None or instant > boundary:
            continue
        # Transcript order disambiguates simultaneous messages when available.
        # If the source itself is unavailable, its former position cannot be
        # reconstructed from the filtered transcript. Same-time messages may
        # have come afterwards, so only strictly earlier evidence is safe.
        if instant == boundary and (source_position is None or positions[mid] > source_position):
            continue
        selected[mid] = message
    return selected


def _semantic(item: Any, field: str) -> Any:
    if not isinstance(item, dict):
        return None
    if field != "gate":
        return (_text(item.get("value")), _text(item.get("status")) or "active")
    return tuple(item.get(key) for key in ("id", "status", "scope", "stage")) + tuple(
        _text((item.get(key) or {}).get("value")) if isinstance(item.get(key), dict) else ""
        for key in ("reason", "release_condition", "waiting_for"))


def _author(value: Any) -> str:
    if isinstance(value, dict):
        return _text(value.get("displayName") or value.get("name") or value.get("id"))
    return _text(value)


def project_business_history(raw: dict, messages: dict[str, dict], *, source_kind: str, normalize: Callable,
                             mode: str = "full", before_revision: int | None = None, limit: int | None = None) -> dict:
    if mode not in {"full", "deferred"}:
        raise ValueError("Unsupported history mode")
    messages = {mid: message for mid, message in messages.items()
                if is_readable_message(message) and _text(message.get("text") or message.get("content"))}
    raw = raw if _accepted(raw) else {}
    versions = []
    change_index = []
    candidates = []
    baseline = raw.get("history_baseline")
    if isinstance(baseline, dict) and _accepted(baseline.get("state")):
        candidates.append(("legacy_baseline", baseline))
    candidates.extend(("event", event) for event in raw.get("events") or [] if isinstance(event, dict))
    previous_revision = -1
    seen_ids: set[str] = set()
    valid = []
    for kind, event in candidates:
        snapshot = event.get("state") if kind == "legacy_baseline" else event.get("state_after")
        if not _accepted(snapshot):
            continue
        commit = snapshot["commit"]
        revision = event.get("revision")
        current_revision = raw.get("commit", {}).get("revision")
        if (not isinstance(revision, int) or isinstance(revision, bool) or revision <= previous_revision
                or (isinstance(current_revision, int) and revision > current_revision)
                or commit.get("revision") != revision):
            continue
        if kind == "event" and (not _text(event.get("id")) or not _text(event.get("command_id"))
                or event.get("command_id") != commit.get("command_id")
                or event.get("source_message_id") != commit.get("source_message_id")
                or event.get("status", "accepted") != "accepted"):
            continue
        version_id = _text(event.get("id")) if kind == "event" else f"baseline:{commit['command_id']}:{revision}"
        if version_id in seen_ids:
            continue
        seen_ids.add(version_id)
        previous_revision = revision
        valid.append((kind, event, snapshot, commit, revision, version_id))
    selected = [item for item in valid if before_revision is None or item[4] < before_revision]
    page = selected[-limit:] if limit is not None else selected
    selected_ids = {item[5] for item in page}
    index = ({mid: pos for pos, mid in enumerate(messages)},
             {mid: _instant(message.get("timestamp")) for mid, message in messages.items()})
    for kind, event, snapshot, commit, revision, version_id in valid:
        # Index all accepted events, but materialize states only for this page.
        materialize = mode == "full" and version_id in selected_ids
        refs = _references([snapshot, event.get("changes") or []]) if materialize else _references(event.get("changes") or [])
        refs.add(_text(commit.get("source_message_id")))
        historical_messages = _at_version(messages, commit, references=refs, index=index)
        state = None
        if materialize:
            state, _ = normalize({"business_state": snapshot}, historical_messages, source_kind=source_kind, _include_history=False)
        source_id = _text(commit.get("source_message_id"))
        event_available = source_id in historical_messages
        changes = []
        change_ids = []
        material = False
        for change in (event.get("changes") or []) if kind == "event" else []:
            if not isinstance(change, dict) or change.get("field") not in {"summary", "next_step", "progress", "gate"}:
                continue
            if change.get("operation") not in {"record", "update", "resolve", "correct", "replace", "withdraw", "complete", "cancel"}:
                continue
            field = change["field"]
            ids = _ids(change.get("evidence_message_ids"))
            available = event_available and source_id in ids and all(mid in historical_messages for mid in ids)
            change_material = _semantic(change.get("before"), field) != _semantic(change.get("after"), field)
            material = material or (available and change_material)
            if not materialize:
                continue
            values = {}
            for side in ("before", "after"):
                item = change.get(side)
                if not isinstance(item, dict):
                    values[side] = None
                    continue
                tiny = {"commit": commit, "gates": [item]} if field == "gate" else {"commit": commit, field: item}
                normalized, _ = normalize({"business_state": tiny}, historical_messages, source_kind=source_kind, _include_history=False)
                values[side] = ((normalized["gates"][0] if normalized["gates"] else None) if field == "gate"
                                else normalized["factLifecycle"].get({"next_step": "nextStep"}.get(field, field)))
            change_ids.extend(ids)
            for item in values.values():
                if item:
                    change_ids.extend(item["evidenceMessageIds"])
            changes.append({"field": field, "targetId": _text(change.get("target_id")) or None,
                            "operation": change["operation"], "reason": _text(change.get("reason")) if available else "",
                            **values, "evidenceMessageIds": ids, "evidenceAvailable": available,
                            "material": available and change_material})
        if kind == "event" and material and event_available:
            change_index.append({"eventId": version_id, "revision": revision})
        if not materialize:
            continue
        evidence_ids = list(dict.fromkeys([*state["evidenceMessageIds"], *change_ids, source_id] if source_id else [*state["evidenceMessageIds"], *change_ids]))
        evidence = [{"id": mid, "text": _text(historical_messages[mid].get("text") or historical_messages[mid].get("content")),
                     "author": _author(historical_messages[mid].get("author") or historical_messages[mid].get("sender")),
                     "timestamp": _text(historical_messages[mid].get("timestamp"))}
                    for mid in evidence_ids if mid in historical_messages]
        evidence.sort(key=lambda item: (_instant(item["timestamp"]) or datetime.max.replace(tzinfo=UTC), item["id"]))
        actor = event.get("actor") or commit.get("actor")
        actor = actor if isinstance(actor, dict) else {}
        versions.append({"id": version_id, "kind": kind, "revision": revision, "observedAt": _stamp(commit, historical_messages),
                         "material": material, "evidenceAvailable": event_available,
                         "actor": {"id": _text(actor.get("id")), "name": _text(actor.get("name"))} if event_available else {"id": "", "name": ""},
                         "evidenceMessageIds": evidence_ids, "changes": changes, "state": state, "evidence": evidence})
    return {"available": bool(valid), "coverageStart": _stamp(valid[0][3], messages) if valid else "",
            "coverageKind": ("legacy_accepted_snapshot" if valid and valid[0][0] == "legacy_baseline"
                             else "accepted_events" if valid else "unavailable"), "versions": versions,
            **({"totalVersions": len(valid), "deferred": mode == "deferred", "changeIndex": change_index,
                "nextBeforeRevision": page[0][4] if page and len(selected) > len(page) else None}
               if mode == "deferred" or limit is not None else {})}
