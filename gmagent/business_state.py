from __future__ import annotations

"""Evidence-bound business observations; never dispatch or lifecycle authority."""

from copy import deepcopy
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class EvidenceText(BaseModel):
    model_config = ConfigDict(extra="forbid")
    value: str = Field(min_length=1, max_length=1200)
    evidence_message_ids: list[str] = Field(min_length=1)

    @model_validator(mode="after")
    def nonempty(self) -> "EvidenceText":
        if not self.value.strip() or any(not item.strip() for item in self.evidence_message_ids):
            raise ValueError("business facts require nonempty text and evidence IDs")
        self.evidence_message_ids = list(dict.fromkeys(self.evidence_message_ids))
        return self


class BusinessProgress(EvidenceText):
    value: Literal["unknown", "not_started", "in_progress", "blocked", "completed", "cancelled"]


class BusinessGate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=1, max_length=120)
    status: Literal["active", "resolved"]
    scope: Literal["workstream", "stage"]
    stage: str | None = None
    reason: EvidenceText | None = None
    release_condition: EvidenceText | None = None
    waiting_for: EvidenceText | None = None
    evidence_message_ids: list[str] = Field(min_length=1)

    @model_validator(mode="after")
    def scoped(self) -> "BusinessGate":
        if not self.id.strip() or any(not item.strip() for item in self.evidence_message_ids):
            raise ValueError("business gate requires stable ID and evidence")
        if self.scope == "stage" and not str(self.stage or "").strip():
            raise ValueError("stage gate requires a named stage")
        if self.scope == "workstream" and self.stage is not None:
            raise ValueError("workstream gate cannot declare stage-only scope")
        self.evidence_message_ids = list(dict.fromkeys(self.evidence_message_ids))
        return self


class BusinessFactChange(BaseModel):
    """Explicit fact lifecycle intent, not execution or dispatch authority."""

    model_config = ConfigDict(extra="forbid")
    field: Literal["summary", "progress", "next_step", "gate"]
    target_id: str | None = Field(default=None, max_length=120)
    operation: Literal["correct", "replace", "withdraw", "complete", "cancel"]
    reason: str = Field(min_length=1, max_length=1200)
    evidence_message_ids: list[str] = Field(min_length=1)

    @model_validator(mode="after")
    def valid_target(self) -> "BusinessFactChange":
        if not self.reason.strip() or any(not item.strip() for item in self.evidence_message_ids):
            raise ValueError("business changes require a reason and evidence IDs")
        if self.field == "gate" and not str(self.target_id or "").strip():
            raise ValueError("gate changes require a stable target_id")
        if self.field != "gate" and self.target_id is not None:
            raise ValueError("scalar changes cannot have target_id")
        if self.operation == "complete" and self.field != "next_step":
            raise ValueError("complete applies only to a next_step, not execution lifecycle")
        if self.operation == "cancel" and self.field not in {"next_step", "gate"}:
            raise ValueError("cancel applies only to a next_step or gate")
        self.evidence_message_ids = list(dict.fromkeys(self.evidence_message_ids))
        return self


class BusinessStateObservation(BaseModel):
    """Null means unchanged; gate IDs are upserts, never implicit deletion."""
    model_config = ConfigDict(extra="forbid")
    summary: EvidenceText | None = None
    progress: BusinessProgress | None = None
    next_step: EvidenceText | None = None
    gates: list[BusinessGate] = Field(default_factory=list, max_length=30)
    changes: list[BusinessFactChange] = Field(default_factory=list, max_length=30)

    @model_validator(mode="after")
    def unique_gates(self) -> "BusinessStateObservation":
        if len({item.id for item in self.gates}) != len(self.gates):
            raise ValueError("business gate IDs must be unique within an observation")
        targets = [(item.field, item.target_id) for item in self.changes]
        if len(set(targets)) != len(targets):
            raise ValueError("business changes must have unique targets")
        for change in self.changes:
            payload = (next((gate for gate in self.gates if gate.id == change.target_id), None)
                       if change.field == "gate" else getattr(self, change.field))
            if change.operation in {"correct", "replace"} and payload is None:
                raise ValueError("correct/replace requires the matching new fact payload")
            if change.operation in {"withdraw", "complete", "cancel"} and payload is not None:
                raise ValueError("terminal changes must not also supply a replacement fact")
        if not (self.summary or self.progress or self.next_step or self.gates or self.changes):
            raise ValueError("empty business observation must be null")
        return self

    def evidence_ids(self) -> set[str]:
        return {evidence for fact in self.evidence_items() for evidence in fact.evidence_message_ids}

    def evidence_items(self) -> list[EvidenceText | BusinessGate | BusinessFactChange]:
        items: list[EvidenceText | BusinessGate | BusinessFactChange] = [
            item for item in (self.summary, self.progress, self.next_step) if item is not None
        ]
        for gate in self.gates:
            items.append(gate)
            items.extend(item for item in (gate.reason, gate.release_condition, gate.waiting_for) if item is not None)
        items.extend(self.changes)
        return items


def business_state_snapshot(state: dict[str, Any] | None) -> dict[str, Any] | None:
    """A bounded business-only version: never recursively copy its journal."""
    if not state:
        return None
    return {key: deepcopy(state.get(key)) for key in ("summary", "progress", "next_step", "gates", "commit")}


def merge_business_observation(
    current: dict[str, Any] | None,
    observation: BusinessStateObservation,
    commit: dict[str, Any],
) -> tuple[dict[str, Any] | None, str | None]:
    """Apply authorized, ordered evidence updates without guessing from prose."""
    result = deepcopy(current or {})
    try:
        incoming_time = datetime.fromisoformat(str(commit["observed_at"]).replace("Z", "+00:00"))
        if incoming_time.tzinfo is None:
            return current, "business_observation_timestamp_requires_timezone"
        previous = result.get("commit") or {}
        if previous.get("observed_at"):
            previous_time = datetime.fromisoformat(str(previous["observed_at"]).replace("Z", "+00:00"))
            if incoming_time < previous_time:
                return current, "stale_business_observation"
    except (ValueError, TypeError, KeyError, OverflowError):
        return current, "invalid_business_observation_timestamp"
    source_id = str(commit["source_message_id"])
    # Replaying an older accepted message must not resurrect a resolved gate,
    # even when a fresh command ID/CAS revision is generated for that message.
    seen_sources = list(result.get("observed_message_ids") or [])
    if source_id in seen_sources:
        return current, "replayed_business_observation"
    explicit = {(change.field, change.target_id): change for change in observation.changes}
    changes: list[dict[str, Any]] = []

    def journal(field: str, target_id: str | None, before: dict | None, after: dict, default_operation: str) -> None:
        change = explicit.get((field, target_id))
        changes.append({
            "field": field, "target_id": target_id,
            "operation": change.operation if change else default_operation,
            "before": deepcopy(before), "after": deepcopy(after),
            "evidence_message_ids": list(change.evidence_message_ids if change else after["evidence_message_ids"]),
            "reason": change.reason if change else None,
        })

    # Validate every explicit target before modifying any field. Unknown or
    # already-terminal targets cannot fabricate a successful completion.
    old_gates = {gate["id"]: gate for gate in result.get("gates") or []}
    for change in observation.changes:
        before = old_gates.get(change.target_id) if change.field == "gate" else result.get(change.field)
        if not before:
            return current, "business_change_target_not_found"
        if change.operation in {"withdraw", "complete", "cancel"} and before.get("status", "active") != "active":
            return current, "business_change_target_not_active"

    for key in ("summary", "progress", "next_step"):
        fact = getattr(observation, key)
        if fact is not None:
            before = result.get(key)
            if before and before.get("status", "active") != "active" and (key, None) not in explicit:
                return current, "business_terminal_fact_requires_explicit_replacement"
            result[key] = {**fact.model_dump(), "status": "active", "provenance": deepcopy(commit)}
            journal(key, None, before, result[key], "update" if before else "record")
    gates = {gate["id"]: deepcopy(gate) for gate in result.get("gates") or []}
    for gate in observation.gates:
        before = gates.get(gate.id)
        if before and before.get("status") in {"withdrawn", "cancelled"} and ("gate", gate.id) not in explicit:
            return current, "business_terminal_fact_requires_explicit_replacement"
        payload = gate.model_dump()
        payload["provenance"] = deepcopy(commit)
        for key in ("reason", "release_condition", "waiting_for"):
            if payload[key] is not None:
                payload[key]["provenance"] = deepcopy(commit)
        gates[gate.id] = payload
        journal("gate", gate.id, before, payload, "resolve" if before and gate.status == "resolved" else "update" if before else "record")
    for change in observation.changes:
        if change.operation not in {"withdraw", "complete", "cancel"}:
            continue
        before = gates[change.target_id] if change.field == "gate" else result[change.field]
        after = {
            **deepcopy(before),
            "status": {"withdraw": "withdrawn", "complete": "completed", "cancel": "cancelled"}[change.operation],
            "evidence_message_ids": list(change.evidence_message_ids),
            "value_evidence_message_ids": list(before.get("value_evidence_message_ids") or before.get("evidence_message_ids") or []),
            "provenance": deepcopy(commit),
        }
        if change.field == "gate":
            gates[change.target_id] = after
        else:
            result[change.field] = after
        journal(change.field, change.target_id, before, after, change.operation)
    result["gates"] = list(gates.values())
    workstream_blocked = any(gate["status"] == "active" and gate["scope"] == "workstream" for gate in gates.values())
    progress_fact = result.get("progress") or {}
    progress = progress_fact.get("value") if progress_fact.get("status", "active") == "active" else None
    if progress == "blocked" and not workstream_blocked:
        return current, "business_blocked_requires_active_workstream_gate"
    if workstream_blocked and progress in {"in_progress", "completed", "cancelled"}:
        return current, "business_progress_conflicts_with_active_workstream_gate"
    result["commit"] = deepcopy(commit)
    result["observed_message_ids"] = [*seen_sources, source_id]
    if current and not current.get("events") and not current.get("history_baseline") and (current.get("commit") or {}).get("command_id"):
        # A pre-upgrade accepted snapshot is a baseline, not invented past
        # events or a claim that earlier lifecycle history was recorded.
        result["history_baseline"] = {
            "kind": "legacy_accepted_snapshot", "state": business_state_snapshot(current),
            "observed_at": current["commit"].get("observed_at"),
            "revision": current["commit"].get("revision"),
        }
    event = {
        "id": f"business-event:{commit['command_id']}",
        "revision": commit["revision"], "command_id": commit["command_id"],
        "observed_at": commit["observed_at"], "source_message_id": source_id,
        "actor": deepcopy(commit.get("actor") or {"id": None, "name": None}),
        "changes": changes, "state_after": business_state_snapshot(result),
    }
    # The journal is append-only; reads/context apply budgets without deleting
    # audit history. Its snapshots exclude events/observed-message IDs.
    result["events"] = [*(result.get("events") or []), event]
    return result, None


def business_state_provider_schema() -> dict[str, Any]:
    """Strict nullable provider shape without provider-authored provenance."""
    def obj(properties: dict[str, Any]) -> dict[str, Any]:
        return {"type": "object", "additionalProperties": False, "properties": properties, "required": list(properties)}

    def nullable(value: dict[str, Any]) -> dict[str, Any]:
        return {"anyOf": [value, {"type": "null"}]}

    ids = {"type": "array", "minItems": 1, "items": {"type": "string", "minLength": 1}}
    fact = obj({"value": {"type": "string", "minLength": 1, "maxLength": 1200}, "evidence_message_ids": ids})
    progress = deepcopy(fact)
    progress["properties"]["value"] = {"type": "string", "enum": ["unknown", "not_started", "in_progress", "blocked", "completed", "cancelled"]}
    gate = obj({
        "id": {"type": "string", "minLength": 1, "maxLength": 120},
        "status": {"type": "string", "enum": ["active", "resolved"]},
        "scope": {"type": "string", "enum": ["workstream", "stage"]},
        "stage": {"type": ["string", "null"]},
        "reason": nullable(deepcopy(fact)),
        "release_condition": nullable(deepcopy(fact)),
        "waiting_for": nullable(deepcopy(fact)),
        "evidence_message_ids": deepcopy(ids),
    })
    change = obj({
        "field": {"type": "string", "enum": ["summary", "progress", "next_step", "gate"]},
        "target_id": {"type": ["string", "null"], "maxLength": 120},
        "operation": {"type": "string", "enum": ["correct", "replace", "withdraw", "complete", "cancel"]},
        "reason": {"type": "string", "minLength": 1, "maxLength": 1200},
        "evidence_message_ids": deepcopy(ids),
    })
    return nullable(obj({"summary": nullable(fact), "progress": nullable(progress), "next_step": nullable(deepcopy(fact)), "gates": {"type": "array", "maxItems": 30, "items": gate}, "changes": {"type": "array", "maxItems": 30, "items": change}}))
