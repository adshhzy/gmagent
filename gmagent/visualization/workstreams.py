"""Read-only work identity projection; deliberately no natural-language inference.

An accepted scope statement is displayed as a statement, never promoted to a
typed state transition. Only explicit identity/lifecycle links collapse records.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterator
from copy import deepcopy
from datetime import UTC, datetime
from typing import Any

from .contracts import GraphBadge, GraphRecordRef, GroupStateGraph, StateGraphDiagnostics, StateGraphNode
from .business_state_readmodel import normalize_business_state
from .evidence_selection import select_evidence_message_ids
from .evidence_availability import readable_message_index
from .identity import EdgeRegistry, graph_node_id
from .state_adapter import adapt_group_snapshot
from .reading_context import member_directory, actor_identity, dependency_links

_TERMINAL = {"completed", "failed", "cancelled", "superseded"}
_PROGRESS = {
    "not_started": "not_started",
    "in_progress": "running", "running": "running", "blocked": "blocked",
    "paused": "blocked", "suspended": "blocked", "completed": "completed",
    "succeeded": "completed", "success": "completed", "failed": "failed",
    "cancelled": "cancelled", "canceled": "cancelled", "withdrawn": "cancelled",
    "ignored": "cancelled", "rejected": "cancelled",
    "superseded": "superseded", "suppressed": "superseded",
}
_LABELS = {
    "not_started": "尚未开始",
    "unknown": "进展待明确", "running": "进行中", "blocked": "受阻",
    "completed": "已完成", "failed": "失败", "cancelled": "已取消",
    "superseded": "已替代", "confirmed": "已确认", "forming": "意图形成中",
    "awaiting_confirmation": "待确认", "observing": "观察中", "planning": "规划中",
    "awaiting_authorization": "待授权", "ready_to_dispatch": "待派发",
    "queued": "排队中", "not_requested": "未记录 GM 执行", "mixed": "多项执行状态",
}
_EXECUTION = {
    **_PROGRESS, "ready_to_plan": "planning", "planning": "planning",
    "planning_requested": "planning", "planning_blocked": "blocked",
    "awaiting_dispatch_authorization": "awaiting_authorization",
    "awaiting_authorization": "awaiting_authorization", "ready": "ready_to_dispatch",
    "pending_human_confirmation": "awaiting_confirmation",
    "awaiting_confirmation": "awaiting_confirmation",
    "ready_to_dispatch": "ready_to_dispatch", "dispatch_ready": "ready_to_dispatch",
    **{key: "queued" for key in ("queued", "received", "plan_ready", "ready_to_submit",
                                "dispatching", "dispatched", "submitted", "accepted")},
}
_RANK = {"goal": 0, "intent": 1, "task": 2, "agent_task": 3}
_CONDITION_FIELDS = {"dependency": "dependencies", "dependencies": "dependencies",
                     "risk": "risks", "risks": "risks"}
_CONDITION_STATUSES = {"active": "active", "resolved": "resolved", "withdrawn": "withdrawn",
                       "superseded": "superseded", "unverified": "unverified",
                       "completed": "completed", "cancelled": "cancelled", "canceled": "cancelled",
                       "rejected": "rejected",
                       "removed": "withdrawn", "retracted": "withdrawn", "satisfied": "resolved"}
_INACTIVE_CONDITION_STATUSES = {"resolved", "withdrawn", "superseded", "completed", "cancelled", "rejected"}
_CONDITION_TEXT_FIELDS = ("value", "text", "label", "title", "name")


def _text(value: Any) -> str:
    return " ".join(str(value or "").split())


def _actor(value: Any) -> str:
    if isinstance(value, dict):
        return _text(value.get("displayName") or value.get("display_name") or value.get("name") or value.get("id"))
    return _text(value)


def _time(record: dict) -> str:
    return _text(record.get("updated_at") or record.get("updatedAt") or record.get("created_at") or record.get("createdAt"))


def _raw(record: dict, field: str = "status") -> str:
    return _text(record.get(field)).lower()


def _status(value: str, source: str) -> dict:
    return {"value": value, "label": _LABELS.get(value, value), "source": source}


def _recognition(kind: str, record: dict) -> dict:
    raw = _raw(record)
    if raw in {"cancelled", "canceled", "withdrawn", "ignored", "rejected"}:
        return _status("cancelled", f"{kind}.status")
    if raw in {"superseded", "suppressed"}:
        return _status("superseded", f"{kind}.status")
    if kind == "task" or raw in {"active", "confirmed", "created", "merged", "completed"}:
        return _status("confirmed", f"{kind}.status")
    promotion = _raw(record, "promotion_status")
    if raw in {"proposed", "pending_human_confirmation", "awaiting_confirmation", "ready_for_confirmation"} or promotion in {"pending_confirmation", "ready_for_confirmation", "awaiting_confirmation"}:
        return _status("awaiting_confirmation", f"{kind}.status")
    return _status("forming" if kind == "intent" else "observing", f"{kind}.status")


def _progress(kind: str, record: dict) -> dict:
    # A terminal accepted lifecycle cannot be resurrected by an older progress
    # field. Otherwise structured business progress takes priority. Task.active
    # merely means a canonical task exists, not that work is currently underway.
    if kind in {"task", "goal"} and _PROGRESS.get(_raw(record)) in _TERMINAL:
        return _status(_PROGRESS[_raw(record)], f"{kind}.status")
    for key in ("progress_status", "progressStatus", "business_status", "businessStatus"):
        value = record.get(key)
        raw = _text(value.get("value") if isinstance(value, dict) else value).lower()
        if raw in _PROGRESS:
            return _status(_PROGRESS[raw], f"{kind}.{key}")
    if kind in {"task", "goal"} and _raw(record) in _PROGRESS:
        return _status(_PROGRESS[_raw(record)], f"{kind}.status")
    return _status("unknown", "unavailable")


def _execution(records: list[tuple[str, dict]]) -> dict:
    items = []
    for kind, record in records:
        if kind != "agent_task":
            continue
        execution = record.get("execution") if isinstance(record.get("execution"), dict) else {}
        raw = _raw(record, "execution_status") or _text(execution.get("status")).lower() or _raw(record)
        value = _EXECUTION.get(raw, "planning" if record.get("planning_ready") else "unknown")
        item = _status(value, "agent_task.execution_status" if record.get("execution_status") else "agent_task.status")
        if value == "unknown":
            item["label"] = "执行状态待明确"
        item.update({"id": _text(record.get("id")), "sourceStatus": raw})
        items.append(item)
    if not items:
        return _status("not_requested", "unavailable")
    values = {item["value"] for item in items}
    result = _status(next(iter(values)) if len(values) == 1 else "mixed", "agent_task")
    if result["value"] == "unknown":
        result["label"] = "执行状态待明确"
    result["items"] = items
    return result


def _discussion_changes(record: dict, kind: str, messages: dict[str, dict]) -> list[dict]:
    """Expose recorded history, not a second interpretation of the conversation.

    History order and processing timestamps are retained independently of each
    quoted message's chat timestamp. An unavailable quote must never be filled
    with a nearby message or with free text copied from the history event.
    """
    history = record.get("history")
    if not isinstance(history, list):
        return []
    changes = []
    for index, event in enumerate(history):
        if not isinstance(event, dict):
            continue
        message_id = _text(event.get("message_id") or event.get("messageId"))
        delta_key = next((key for key in ("changes", "field_ops", "field_mutations", "delta")
                          if isinstance(event.get(key), (list, dict))), None)
        changes.append({
            "messageId": message_id or None,
            "timestamp": event.get("at") or event.get("timestamp") or event.get("created_at") or event.get("createdAt"),
            "type": _text(event.get("event_type") or event.get("eventType") or event.get("type")),
            "status": event.get("status"),
            "evidence": _evidence(messages[message_id]) if message_id in messages else None,
            "source": _text(event.get("source")) or f"{kind}.history",
            "sourceRecordKind": kind,
            "sourceRecordId": _text(record.get("id")),
            "sourceIndex": index,
            "reasonCodes": deepcopy(event.get("reason_codes") or event.get("reasonCodes") or []),
            "changes": deepcopy(event[delta_key]) if delta_key else [],
            "changesSource": f"{kind}.history.{delta_key}" if delta_key else "unavailable",
        })
    return changes


def _condition_fact_items(value: Any, field: str | None = None) -> Iterator[tuple[str, dict]]:
    """Read flat facts, field buckets and fact-ID maps without interpreting text."""
    if isinstance(value, list):
        for item in value:
            yield from _condition_fact_items(item, field)
    elif isinstance(value, dict):
        if "field" in value or "fieldName" in value:
            own_field = _CONDITION_FIELDS.get(_text(value.get("field") or value.get("fieldName")).lower())
            if own_field:
                yield own_field, value
        elif field and any(key in value for key in _CONDITION_TEXT_FIELDS):
            yield field, value
        else:
            for key, item in value.items():
                bucket = _CONDITION_FIELDS.get(_text(key).lower())
                if bucket or isinstance(item, (dict, list)):
                    yield from _condition_fact_items(item, bucket or field)
    elif field and isinstance(value, str) and value.strip():
        # Some historical field buckets contain only strings, not fact records.
        yield field, {"value": value}


def _condition_fact(item: dict, source: str, *, default_status: str = "unverified") -> dict | None:
    text = next((item[key].strip() for key in _CONDITION_TEXT_FIELDS
                 if isinstance(item.get(key), str) and item[key].strip()), "")
    if not text:
        return None
    raw_status = _text(item.get("status")).lower()
    status = _CONDITION_STATUSES.get(raw_status, "unverified") if raw_status else default_status
    raw_ids = next((item[key] for key in ("evidence_message_ids", "evidenceMessageIds")
                    if isinstance(item.get(key), list)), [])
    evidence_ids = list(dict.fromkeys(mid.strip() for mid in raw_ids if isinstance(mid, str) and mid.strip()))
    source_id = next((item[key].strip() for key in ("source_message_id", "sourceMessageId", "message_id", "messageId")
                      if isinstance(item.get(key), str) and item[key].strip()), None)
    observed_at = next((item[key].strip() for key in ("observed_at", "observedAt", "created_at", "createdAt", "timestamp")
                        if isinstance(item.get(key), str) and item[key].strip()), None)
    return {"text": text, "status": status, "evidenceMessageIds": evidence_ids,
            "sourceMessageId": source_id, "observedAt": observed_at, "source": source}


def _condition_facts(record: dict, kind: str) -> dict[str, list[dict]]:
    """Expose recorded conditions, never infer a business blocker or its proof.

    Field facts retain their recorded lifecycle. Plain legacy values are only
    unverified context, even on a blocked task. Exact matching suppresses a
    duplicate legacy value when a structured (including withdrawn) fact exists;
    it does not merge semantically similar conditions or discard fact history.
    """
    result: dict[str, list[dict]] = {"dependencies": [], "risks": []}
    field_key = next((key for key in ("field_items", "fieldItems")
                      if isinstance(record.get(key), (list, dict))), None)
    if field_key:
        for field, item in _condition_fact_items(record[field_key]):
            fact = _condition_fact(item, f"{kind}.{field_key}")
            if fact is not None:
                result[field].append(fact)
    for field in result:
        recorded = {_text(item["text"]).casefold() for item in result[field] if item["status"] != "unverified"}
        resolved_alias = "resolvedDependencies" if field == "dependencies" else "resolvedRisks"
        resolved_key = next((key for key in (f"resolved_{field}", resolved_alias)
                             if isinstance(record.get(key), list)), None)
        if resolved_key:
            for item in record[resolved_key]:
                value = {"value": item} if isinstance(item, str) else item
                if not isinstance(value, dict):
                    continue
                fact = _condition_fact(value, f"{kind}.{resolved_key}", default_status="resolved")
                if fact is not None and _text(fact["text"]).casefold() not in recorded:
                    result[field].append(fact)
                    if fact["status"] != "unverified":
                        recorded.add(_text(fact["text"]).casefold())
        values = record.get(field) if isinstance(record.get(field), list) else []
        # Legacy condition objects can already carry their own lifecycle and
        # provenance. Retain explicit inactive states, even when an older plain
        # value or active field fact uses the same text. Never borrow the task's
        # latest message or time to fill missing object-level provenance.
        for item in values:
            if not isinstance(item, dict):
                continue
            fact = _condition_fact(item, f"{kind}.{field}")
            if fact is not None and (_text(fact["text"]).casefold() not in recorded
                                     or fact["status"] in _INACTIVE_CONDITION_STATUSES):
                result[field].append(fact)
        recorded.update(_text(item["text"]).casefold() for item in result[field] if item["status"] != "unverified")
        # A legacy string bucket can coexist with structured facts or explicit
        # resolved arrays. It must not revive the same recorded closed condition.
        result[field] = [item for item in result[field]
                         if item["status"] != "unverified" or _text(item["text"]).casefold() not in recorded]
        represented = {_text(item["text"]).casefold() for item in result[field]}
        for item in values:
            if not isinstance(item, str):
                continue
            fact = _condition_fact({"value": item}, f"{kind}.{field}")
            if fact is not None and _text(fact["text"]).casefold() not in represented:
                result[field].append(fact)
                represented.add(_text(fact["text"]).casefold())
    return result


def _identity_components(state: Any, diagnostics: list[dict]) -> list[list[tuple[str, dict]]]:
    records = {(kind, _text(record.get("id"))): record
               for kind, collection in (("goal", state.goal_tracks), ("intent", state.candidates),
                                        ("task", state.tasks), ("agent_task", state.agent_tasks))
               for record in collection if _text(record.get("id"))}
    # Older persisted candidates retain their recognized description inside
    # event.task_description. Adapt display fields only, never copy proposed
    # status/operation fields into the accepted record lifecycle.
    for (kind, _), record in records.items():
        if kind != "intent":
            continue
        event = record.get("event") if isinstance(record.get("event"), dict) else {}
        description = event.get("task_description") if isinstance(event.get("task_description"), dict) else {}
        for field in ("title", "objective", "deliverable", "scope", "owner", "deadline", "dependencies", "risks",
                      "constraints", "acceptance_criteria", "execution_steps"):
            if field not in record:
                value = description.get(field, event.get(field))
                if value is not None:
                    record[field] = value
        if not record.get("title") and event.get("task_title"):
            record["title"] = event["task_title"]
        if "evidence_message_ids" not in record and isinstance(event.get("evidence_message_ids"), list):
            record["evidence_message_ids"] = event["evidence_message_ids"]
    parent = {key: key for key in records}

    def find(key: tuple) -> tuple:
        while parent[key] != key:
            parent[key] = parent[parent[key]]
            key = parent[key]
        return key

    missing_targets: dict[tuple, tuple] = {}

    def union(left: tuple, right: tuple, field: str) -> None:
        if right not in records:
            diagnostics.append({"source": graph_node_id(*left), "field": field, "target": graph_node_id(*right)})
            # Multiple records naming the same unavailable source still share
            # an exact lifecycle identity. Do not emit duplicate stable IDs.
            if right in missing_targets:
                parent[find(missing_targets[right])] = find(left)
            missing_targets[right] = left
            return
        parent[find(right)] = find(left)

    canonical = {}
    for key, record in records.items():
        for field in ("canonical_work_id", "work_intent_id"):
            identifier = _text(record.get(field))
            if identifier:
                if identifier in canonical:
                    union(key, canonical[identifier], field)
                canonical[identifier] = key
        links = {"intent": (("target_task_id", "task"),),
                 "task": (("source_candidate_id", "intent"),),
                 "agent_task": (("source_task_id", "task"), ("source_track_id", "intent"))}
        for field, target_kind in links.get(key[0], ()):
            if _text(record.get(field)):
                union(key, (target_kind, _text(record[field])), field)
    components = defaultdict(list)
    for key, record in records.items():
        components[find(key)].append((key[0], record))
    return list(components.values())


def _anchor(records: list[tuple[str, dict]]) -> str:
    # A committed canonical identity remains stable even when the first
    # candidate/task record appears later. Without it, anchor at the earliest
    # source candidate so promotion or retirement does not rename the stream.
    canonical = sorted({_text(r.get("canonical_work_id") or r.get("work_intent_id"))
                        for _, r in records if r.get("canonical_work_id") or r.get("work_intent_id")})
    if canonical:
        return "canonical:" + canonical[0]
    candidates = [(_text(r.get("created_at") or r.get("createdAt")), _text(r["id"]))
                  for kind, r in records if kind == "intent"]
    if candidates:
        return "intent:" + min(candidates)[1]
    source_candidates = sorted({_text(r.get("source_candidate_id") or r.get("source_track_id"))
                                for _, r in records if r.get("source_candidate_id") or r.get("source_track_id")})
    if source_candidates:
        return "intent:" + source_candidates[0]
    source_tasks = sorted({_text(r.get("source_task_id")) for _, r in records if r.get("source_task_id")})
    if source_tasks:
        return "task:" + source_tasks[0]
    kind, record = min(records, key=lambda item: (_RANK[item[0]], _text(item[1].get("created_at")), _text(item[1]["id"])))
    return graph_node_id(kind, record["id"])


def _evidence(message: dict) -> dict:
    metadata = message.get("metadata") if isinstance(message.get("metadata"), dict) else {}
    # Do not assume an unknown author is a human or GM. Provenance is explicit.
    source = metadata.get("sourceType") or metadata.get("source_type") or message.get("source_type") or "message"
    return {"id": _text(message.get("id")), "text": _text(message.get("text") or message.get("content")),
            "author": _actor(message.get("author") or message.get("sender")),
            "timestamp": message.get("timestamp"), "source": source}


def _workstream(records: list[tuple[str, dict]], root_id: str, messages: dict, member_labels: dict, *, history_mode: str = "full", directory: dict | None = None) -> StateGraphNode:
    ordered = sorted(records, key=lambda item: (_RANK[item[0]], _time(item[1]), _text(item[1]["id"])))
    business = [item for item in ordered if item[0] != "agent_task"]
    kind, record = (business or ordered)[-1]
    node_id = "workstream:" + _anchor(ordered)
    title = _text(record.get("title") or record.get("task_title") or record.get("goal") or record.get("objective")) or "未命名工作轨迹"
    recognition = _recognition(kind, record) if business else _status("confirmed", "agent_task")
    progress = _progress(kind, record) if business else _status("unknown", "unavailable")
    execution = _execution(ordered)
    condition_facts = _condition_facts(record, kind)
    business_state, business_warnings = normalize_business_state(record, messages, source_kind=kind, history_mode=history_mode)
    progress_withdrawn = False
    if business_state and not business_state["conflicts"]:
        observed_progress = business_state.get("progress")
        if observed_progress and observed_progress["evidenceAvailable"]:
            value = observed_progress["value"]
            progress = _status(_PROGRESS.get(value, "unknown"), f"{kind}.business_state.progress")
        lifecycle = (business_state.get("factLifecycle") or {}).get("progress") or {}
        if (lifecycle.get("lifecycleStatus") == "withdrawn" and lifecycle.get("lifecycleEvidenceAvailable") is True
                and not (progress["value"] in _TERMINAL and progress["source"] == f"{kind}.status")):
            # An explicit revocation is not absence: do not revive the older
            # legacy progress field. A committed execution terminal is retained.
            progress = _status("unknown", f"{kind}.business_state.progress.withdrawn")
            progress_withdrawn = True
    canonical = progress["value"] if progress["value"] != "unknown" else recognition["value"]
    warnings = list(business_warnings)
    if business_state:
        warnings.extend(item["text"] for item in business_state["conflicts"])
    if progress["value"] == "unknown":
        warnings.append("尚无明确的结构化工作进展；最新陈述不自动改变状态。")
    if len([item for item in business if item[0] == "task"]) > 1:
        warnings.append("同一明确工作标识关联多个任务，展示最新任务状态，详情保留全部记录。")
    if progress["source"] == f"{kind}.status" and progress["value"] in _TERMINAL:
        for field in ("progress_status", "progressStatus", "business_status", "businessStatus"):
            value = record.get(field)
            raw = _text(value.get("value") if isinstance(value, dict) else value).lower()
            if raw in _PROGRESS and _PROGRESS[raw] != progress["value"]:
                warnings.append("进展字段与终态记录不一致，按已提交的终态展示，需核对源记录。")
                break
    evidence_ids = list(dict.fromkeys(_text(mid) for _, item in ordered
                         for mid in item.get("evidence_message_ids") or item.get("evidenceMessageIds") or [] if _text(mid)))
    if business_state:
        evidence_ids = list(dict.fromkeys([*evidence_ids, *business_state["evidenceMessageIds"]]))
    # A condition's own references are explicit evidence links. Never attach
    # the task's latest discussion to every dependency or risk instead.
    for facts in condition_facts.values():
        for fact in facts:
            for mid in [*fact["evidenceMessageIds"], fact["sourceMessageId"]]:
                if mid and mid not in evidence_ids:
                    evidence_ids.append(mid)
    for dependency in record.get("dependencies") or []:
        if not isinstance(dependency, dict):
            continue
        refs = dependency.get("evidence_message_ids") or dependency.get("evidenceMessageIds") or []
        refs = refs if isinstance(refs, list) else []
        for mid in [*refs, dependency.get("source_message_id") or dependency.get("sourceMessageId")]:
            if _text(mid) and _text(mid) not in evidence_ids:
                evidence_ids.append(_text(mid))
    # Accepted record history is also an explicit provenance link.
    for _, item in ordered:
        for event in item.get("history") or []:
            if isinstance(event, dict):
                mid = _text(event.get("message_id") or event.get("messageId"))
                if mid and mid not in evidence_ids:
                    evidence_ids.append(mid)
    latest_discussion_key = next((key for key in ("updated_from_message_id", "updatedFromMessageId")
                                  if _text(record.get(key))), None)
    latest_discussion_id = _text(record.get(latest_discussion_key)) if latest_discussion_key else ""
    # This is an exact accepted-record provenance link, even in older snapshots
    # that omitted the same ID from their accumulated evidence/history arrays.
    if latest_discussion_id and latest_discussion_id not in evidence_ids:
        evidence_ids.append(latest_discussion_id)
    evidence = [_evidence(messages[mid]) for mid in evidence_ids if mid in messages]
    evidence.sort(key=lambda item: (_text(item["timestamp"]), item["id"]))
    unavailable = [mid for mid in evidence_ids if mid not in messages]
    if unavailable:
        warnings.append(f"{len(unavailable)} 条引用证据不可用或已撤回。")
    if latest_discussion_id and latest_discussion_id not in messages:
        warnings.append("最近一次记录更新引用的原话不可用或已撤回，未用其他对话替代。")
    scope = record.get("scope") if isinstance(record.get("scope"), list) else []
    latest = next((_text(value) for value in reversed(scope) if isinstance(value, str) and _text(value)), "")
    owner = _actor(record.get("owner"))
    owner = member_labels.get(owner, owner)
    topic_id = _text(record.get("topic_id") or record.get("topicId")) or node_id
    topic_label = _text(record.get("topic_label") or record.get("topicLabel") or record.get("topic_title") or record.get("topicTitle")) or title
    refs = [{"type": k, "id": _text(r["id"])} for k, r in ordered]
    lifecycle = [{**ref, "status": _raw(r), "createdAt": r.get("created_at") or r.get("createdAt"),
                  "updatedAt": r.get("updated_at") or r.get("updatedAt"),
                  "progressStatus": _progress(k, r) if k != "agent_task" else _status("unknown", "unavailable")}
                 for ref, (k, r) in zip(refs, ordered)]
    blocking_reason = record.get("blocking_reason")
    if business_state and not business_state["conflicts"] and ((business_state.get("progress") or {}).get("evidenceAvailable") or progress_withdrawn):
        # A submitted business observation can supersede the legacy reason in
        # this read model, never in storage. Stage gates do not block all work.
        blocking_reason = next((gate["reason"] for gate in business_state["gates"]
                                if gate["status"] == "active" and gate["scope"] == "workstream"
                                and gate["evidenceAvailable"] and gate["reason"]), None) if progress["value"] == "blocked" else None
    return StateGraphNode(
        id=node_id, kind="workstream", label=title, subtitle=latest or _text(record.get("objective")) or None,
        parentId=root_id, side="right", sourceStatus=_raw(record), canonicalStatus=canonical,
        terminal=canonical in _TERMINAL, revision=max(int(r.get("revision") or 0) for _, r in ordered),
        sortKey=f"{min((_text(r.get('created_at') or r.get('createdAt')) for _, r in ordered if r.get('created_at') or r.get('createdAt')), default='')}:{node_id}",
        recordRef=GraphRecordRef(type=kind, id=_text(record["id"])),
        badges=[GraphBadge(type="owner", label="负责人", value=owner)] if owner else [],
        data={"topicId": topic_id, "topicLabel": topic_label, "recordRefs": refs, "lifecycle": lifecycle,
              "sourceRecordKind": kind,
              "owner": owner, "ownerIdentity": actor_identity(record.get("owner"), directory or {}),
              "participantMemberIds": sorted({identity["memberId"] for participant in record.get("participants") or []
                                               if (identity := actor_identity(participant, directory or {}))["memberId"]}),
              "discussionMemberIds": sorted({identity["memberId"] for mid in evidence_ids if mid in messages
                                              if (identity := actor_identity(messages[mid].get("author") or messages[mid].get("sender"), directory or {}))["memberId"]}),
              "objective": _text(record.get("objective") or record.get("goal")),
              "deliverable": _text(record.get("deliverable")),
              "scope": deepcopy(scope), "constraints": deepcopy(record.get("constraints") or []),
              "acceptanceCriteria": deepcopy(record.get("acceptance_criteria") or record.get("acceptanceCriteria") or []),
              "executionSteps": deepcopy(record.get("execution_steps") or record.get("executionSteps") or []),
              "latestUpdate": latest, "latestUpdateSource": ("intent_scope" if kind == "intent" else "accepted_scope") if latest else "unavailable",
              "latestDiscussion": _evidence(messages[latest_discussion_id]) if latest_discussion_id in messages else None,
              "latestDiscussionMessageId": latest_discussion_id or None,
              "latestDiscussionSource": f"{kind}.{latest_discussion_key}" if latest_discussion_key else "unavailable",
              "discussionChanges": _discussion_changes(record, kind, messages),
              "progressStatus": progress, "recognitionStatus": recognition, "executionStatus": execution,
              "businessState": business_state,
              "evidenceMessageIds": evidence_ids, "evidence": evidence,
              "dependencies": record.get("dependencies") or [], "risks": record.get("risks") or [],
              "conditionFacts": condition_facts,
              "resolvedDependencies": deepcopy(next((record[key] for key in ("resolved_dependencies", "resolvedDependencies")
                                                     if isinstance(record.get(key), list)), [])),
              "resolvedRisks": deepcopy(next((record[key] for key in ("resolved_risks", "resolvedRisks")
                                              if isinstance(record.get(key), list)), [])),
              "statusWarnings": warnings, "createdAt": record.get("created_at") or record.get("createdAt"),
              "updatedAt": record.get("updated_at") or record.get("updatedAt"),
              "deadline": record.get("deadline"), "changeCount": len(record.get("history") or []),
              "missingFields": record.get("missing_fields") or [], "blockingReason": blocking_reason},
    )


def business_change_index(workstreams: list[StateGraphNode]) -> list[dict]:
    """Scope-independent unread identity; only accepted, material observations.

    Baseline snapshots aren't new events. No message text, inferred change or
    execution event is added to this index. Historical unavailable evidence
    cannot masquerade as a currently verifiable business change.
    """
    index = []
    for node in workstreams:
        history = (node.data.get("businessState") or {}).get("history") or {}
        if "changeIndex" in history:
            index.extend({"workstreamId": node.id, **item} for item in history["changeIndex"])
            continue
        for version in history.get("versions") or []:
            if (version.get("kind") == "event" and version.get("material") is True
                    and version.get("evidenceAvailable") is True and version.get("id")):
                index.append({"workstreamId": node.id, "eventId": version["id"], "revision": version["revision"]})
    return index


def project_workstreams(snapshot: dict[str, Any], *, state_token: str, scope: str = "active",
                        include_evidence: bool = False, max_nodes: int = 150, history_mode: str = "full") -> GroupStateGraph:
    state = adapt_group_snapshot(snapshot)
    group_key = _text(state.group.get("groupKey") or state.group.get("group_key") or state.group.get("id"))
    root_id = graph_node_id("group", group_key)
    diagnostics: list[dict] = []
    messages = readable_message_index(state.messages)
    members = {_text(m.get("id")): _actor(m) for m in state.group.get("members") or [] if isinstance(m, dict)}
    directory = member_directory(state.group.get("members"))
    all_work = [_workstream(component, root_id, messages, members, history_mode=history_mode, directory=directory)
                for component in _identity_components(state, diagnostics)]
    all_work.sort(key=lambda node: (node.sort_key, node.id))
    for node in all_work:
        node.data["dependencyLinks"] = dependency_links(node, all_work, messages)

    def allowed(node: StateGraphNode) -> bool:
        if scope == "all":
            return True
        if scope == "attention":
            execution = node.data["executionStatus"]
            execution_values = {execution["value"], *(item["value"] for item in execution.get("items", []))}
            active_gates = any(gate["status"] == "active" and gate["evidenceAvailable"]
                               for gate in (node.data.get("businessState") or {}).get("gates", []))
            conflicts = bool((node.data.get("businessState") or {}).get("conflicts"))
            return conflicts or active_gates or node.canonical_status in {"forming", "awaiting_confirmation", "blocked", "failed"} or bool(execution_values & {"blocked", "failed", "awaiting_authorization", "awaiting_confirmation"})
        return not node.terminal

    matching = [node for node in all_work if allowed(node)]
    # Budget the group root and business nodes first; raw evidence can never
    # displace a workstream from the overview.
    limit = max(1, int(max_nodes))
    visible = matching[:max(0, limit - 1)]
    root = StateGraphNode(id=root_id, kind="group", label=_text(state.group.get("displayName") or state.group.get("name")) or group_key,
                          canonicalStatus="observing", data={"groupKey": group_key})
    root.data["businessChangeIndex"] = business_change_index(all_work)
    root.data["readingMembers"] = [{"id": member["id"], "label": member["label"]} for member in directory.values()]
    nodes = [root, *visible]
    edges = EdgeRegistry()
    visible_ids = {node.id for node in visible}
    for node in visible:
        edges.add(source=root_id, target=node.id, kind="contains", layout=True)
        for dependency in sorted(node.data["dependencyLinks"], key=lambda link: not link["verified"]):
            target = dependency["targetWorkstreamId"]
            if target in visible_ids and dependency["status"] not in _INACTIVE_CONDITION_STATUSES and not node.terminal:
                edges.add(source=node.id, target=target, kind="depends_on", tone="warning",
                          label="已记录依赖" if dependency["verified"] else "依赖引用 · 待核对")
    evidence_targets = defaultdict(list)
    for node in visible:
        for item in node.data["evidence"]:
            evidence_targets[item["id"]].append(node)
    evidence_order = list(evidence_targets) if include_evidence else []
    retained, selection = select_evidence_message_ids(
        [{"id": node.id, "data": node.data} for node in visible], messages,
        budget=max(0, limit - len(nodes)) if include_evidence else 0,
    )
    root.data["evidenceSelection"] = selection
    root.data["evidenceSelection"]["enabled"] = include_evidence
    for mid in retained:
        item = _evidence(messages[mid])
        owners = evidence_targets[mid]
        parent = owners[0]
        message_id = graph_node_id("message", mid)
        nodes.append(StateGraphNode(id=message_id, kind="message", label=item["text"][:80], subtitle=item["author"] or None,
                                    parentId=parent.id, side="right", canonicalStatus="observing", sortKey=f"{item['timestamp']}:{mid}",
                                    recordRef=GraphRecordRef(type="message", id=mid),
                                    data={**item, "topicId": parent.data["topicId"], "workstreamIds": [n.id for n in owners],
                                          "sharedEvidence": len(owners) > 1}))
        edges.add(source=parent.id, target=message_id, kind="contains_evidence", layout=True)
        for owner in owners:
            edges.add(source=message_id, target=owner.id, kind="evidence_for", tone="muted")
    summary = dict(Counter(node.canonical_status for node in matching))
    summary.update({"workstreams": len(matching), "visibleWorkstreams": len(visible), "totalWorkstreams": len(all_work),
                    "evidence": len(evidence_targets), "visibleEvidence": len(retained),
                    "unknownProgress": sum(n.data["progressStatus"]["value"] == "unknown" for n in matching),
                    "executing": sum(n.data["executionStatus"]["value"] == "running" or any(item["value"] == "running" for item in n.data["executionStatus"].get("items", [])) for n in matching),
                    "changes": sum(n.data["changeCount"] for n in matching)})
    summary["businessChanges"] = len(root.data["businessChangeIndex"])
    summary["workstreamsWithBusinessHistory"] = sum(bool((n.data.get("businessState") or {}).get("history", {}).get("available")) for n in all_work)
    return GroupStateGraph(schemaVersion="1.4", projectionVersion="workstreams-1", representation="workstreams",
                           groupKey=group_key, stateToken=state_token, generatedAt=datetime.now(UTC).isoformat(), rootId=root_id,
                           scope=scope, nodes=nodes, layoutEdges=edges.layout, relationEdges=edges.relations, summary=summary,
                           diagnostics=StateGraphDiagnostics(orphanReferences=diagnostics, sourceSchemaVersion=state.schema_version,
                               truncatedNodeCount=len(matching) - len(visible) + len(evidence_order) - len(retained),
                               collapsedActionPlanCount=len(state.action_plans)))
