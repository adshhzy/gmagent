"""Read committed business observations without inferring from conversation prose.

The authorization/reducer owns acceptance. This adapter only binds each field to
its own still-readable evidence and exposes a small, source-qualified UI model.
Legacy task fields and GM execution records are intentionally not inputs here.
"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from .evidence_availability import is_readable_message
from .business_history import project_business_history


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _ids(values: Any) -> list[str]:
    return list(dict.fromkeys(_text(value) for value in values if _text(value))) if isinstance(values, list) else []


def _instant(value: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(_text(value).replace("Z", "+00:00"))
        # Do not assume a timezone for ambiguous historical timestamps.
        return parsed.astimezone(UTC) if parsed.tzinfo else None
    except (TypeError, ValueError, OverflowError):
        return None


def normalize_business_state(record: dict, messages: dict[str, dict], *, source_kind: str = "task", _include_history: bool = True, history_mode: str = "full") -> tuple[dict | None, list[str]]:
    raw = record.get("business_state")
    if not isinstance(raw, dict):
        return None, []
    commit = raw.get("commit")
    if not isinstance(commit, dict) or not _text(commit.get("command_id")):
        return None, ["业务现状尚无已接受的提交依据，未作为当前结论展示。"]

    messages = {mid: message for mid, message in messages.items()
                if is_readable_message(message) and _text(message.get("text") or message.get("content"))}
    warnings: list[str] = []
    all_ids: list[str] = []

    def timestamp(provenance: Any) -> str:
        provenance = provenance if isinstance(provenance, dict) else {}
        mid = _text(provenance.get("source_message_id"))
        return _text(messages.get(mid, {}).get("timestamp")) or _text(provenance.get("observed_at"))

    def field(item: Any, label: str) -> dict | None:
        if not isinstance(item, dict) or not _text(item.get("value")):
            return None
        lifecycle_status = _text(item.get("status")) or "active"
        if lifecycle_status not in {"active", "withdrawn", "completed", "cancelled"}:
            return None
        evidence_ids = _ids(item.get("evidence_message_ids"))
        value_ids = _ids(item.get("value_evidence_message_ids"))
        if lifecycle_status == "active" and not value_ids:
            value_ids = evidence_ids
        all_ids.extend([*evidence_ids, *value_ids])
        lifecycle_available = bool(evidence_ids) and all(mid in messages for mid in evidence_ids)
        available = lifecycle_available and bool(value_ids) and all(mid in messages for mid in value_ids)
        if not available:
            warnings.append(f"{label}的原话证据缺失或已撤回，暂不作为当前事实展示。")
        return {"text": item["value"].strip() if available and lifecycle_status != "withdrawn" else "",
                "status": "accepted", "lifecycleStatus": lifecycle_status,
                "evidenceMessageIds": list(dict.fromkeys([*evidence_ids, *value_ids])),
                "valueEvidenceMessageIds": value_ids, "lifecycleEvidenceMessageIds": evidence_ids,
                "lifecycleEvidenceAvailable": lifecycle_available,
                "evidenceAvailable": available, "observedAt": timestamp(item.get("provenance")),
                "source": f"{source_kind}.business_state"}

    summary = field(raw.get("summary"), "当前结论")
    next_step = field(raw.get("next_step"), "下一步")
    progress = field(raw.get("progress"), "业务进展")
    if progress:
        progress["value"] = progress.pop("text")
        if progress["value"] and progress["value"] not in {"unknown", "not_started", "in_progress", "blocked", "completed", "cancelled"}:
            warnings.append("业务进展值不在已支持的状态范围内，未改变展示状态。")
            progress = None

    gates = []
    for gate in raw.get("gates") or []:
        if not isinstance(gate, dict) or gate.get("status") not in {"active", "resolved", "withdrawn", "cancelled"} or gate.get("scope") not in {"workstream", "stage"}:
            continue
        reason = field(gate.get("reason"), "卡点原因")
        release = field(gate.get("release_condition"), "解除条件")
        waiting = field(gate.get("waiting_for"), "等待对象")
        own_ids = _ids(gate.get("evidence_message_ids"))
        evidence_ids = list(dict.fromkeys([*own_ids, *_ids(gate.get("value_evidence_message_ids"))]))
        for fact in (reason, release, waiting):
            if fact:
                evidence_ids.extend(fact["evidenceMessageIds"])
        evidence_ids = list(dict.fromkeys(evidence_ids))
        all_ids.extend(evidence_ids)
        lifecycle_available = bool(own_ids) and all(mid in messages for mid in own_ids)
        available = (lifecycle_available and all(mid in messages for mid in evidence_ids)
                     and all(fact["evidenceAvailable"] for fact in (reason, release, waiting) if fact))
        if not available:
            warnings.append("阶段条件的原话证据缺失或已撤回，需核对后再使用。")
        if gate["status"] == "withdrawn":
            for fact in (reason, release, waiting):
                if fact:
                    fact["text"] = ""
        gates.append({"id": _text(gate.get("id")), "status": gate["status"], "scope": gate["scope"],
                      "stage": _text(gate.get("stage")) if available and gate["status"] != "withdrawn" else "", "reason": reason["text"] if reason else "",
                      "releaseCondition": release["text"] if release else "", "waitingFor": waiting["text"] if waiting else "",
                      "evidenceMessageIds": evidence_ids, "evidenceAvailable": available,
                      "lifecycleEvidenceMessageIds": own_ids, "lifecycleEvidenceAvailable": lifecycle_available,
                      "observedAt": timestamp(gate.get("provenance")),
                      "facts": {"reason": reason, "releaseCondition": release, "waitingFor": waiting}})

    latest = messages.get(_text(record.get("updated_from_message_id") or record.get("updatedFromMessageId")), {})
    latest_time = _instant(latest.get("timestamp"))
    summary_time = _instant(summary.get("observedAt")) if summary and summary["lifecycleStatus"] == "active" else None
    lifecycle = {"summary": summary, "nextStep": next_step, "progress": progress}
    summary = summary if summary and summary["lifecycleStatus"] == "active" else None
    next_step = next_step if next_step and next_step["lifecycleStatus"] == "active" else None
    progress = progress if progress and progress["lifecycleStatus"] == "active" else None
    state = {"status": "accepted", "currentSummary": summary, "nextStep": next_step, "progress": progress, "factLifecycle": lifecycle,
             "gates": gates, "observedAt": timestamp(commit), "source": f"{source_kind}.business_state",
             "evidenceMessageIds": list(dict.fromkeys(all_ids)), "conflicts": [],
             "hasNewerDiscussion": bool(latest_time and summary_time and latest_time > summary_time)}
    if progress and progress["evidenceAvailable"]:
        lifecycle = _text(record.get("status")).lower()
        terminal = {"completed": "completed", "cancelled": "cancelled", "canceled": "cancelled", "withdrawn": "cancelled",
                    "failed": "failed", "superseded": "superseded"}
        if lifecycle in terminal and progress["value"] != terminal[lifecycle]:
            state["conflicts"].append({"text": "业务现状与已提交的终态记录不一致；以终态为准，请核对现状依据。",
                                       "evidenceMessageIds": progress["evidenceMessageIds"]})
    if _include_history:
        state["history"] = project_business_history(raw, messages, source_kind=source_kind, normalize=normalize_business_state, mode=history_mode)
    return state, list(dict.fromkeys(warnings))
