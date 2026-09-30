"""Validate draft gold data before allowing it to produce quality scores."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .metrics import normalize

FIELDS = {"objective", "deliverable", "scope", "owner", "deadline", "progress", "execution",
          "blocking_reason", "execution_steps", "constraints", "acceptance_criteria",
          "current_summary", "next_step", "gate_reason", "gate_release_condition", "gate_waiting_for"}
PROGRESS = {"unknown", "not_started", "running", "blocked", "completed", "failed", "cancelled", "superseded"}
EXECUTION = PROGRESS | {"not_requested", "mixed", "planning", "awaiting_authorization", "awaiting_confirmation", "ready_to_dispatch", "queued"}
ATTENTION = {"blocker", "closed", "execution", "confirmation", "verification", "unknown", "progress", "gate"}


class DatasetError(ValueError):
    pass


def _require(condition: bool, path: str, message: str) -> None:
    if not condition:
        raise DatasetError(f"{path}: {message}")


def _string(value: Any, path: str) -> str:
    _require(isinstance(value, str) and bool(value.strip()), path, "expected nonempty string")
    return value


def _array(value: Any, path: str) -> list:
    _require(isinstance(value, list), path, "expected array")
    return value


def _object(value: Any, path: str) -> dict:
    _require(isinstance(value, dict), path, "expected object")
    return value


def _strings(value: Any, path: str, *, nonempty: bool = False) -> list[str]:
    items = _array(value, path)
    _require(not nonempty or bool(items), path, "must not be empty")
    for index, item in enumerate(items):
        _string(item, f"{path}[{index}]")
    _require(len(items) == len(set(items)), path, "duplicate values")
    return items


def validate_dataset(dataset: dict) -> dict:
    """Validate links and checkpoint prefixes, without claiming semantic review.

    A gold recordRef may be absent from the input snapshot: missing recognized
    work is a legitimate test. Gold citations may NOT be future/retracted text.
    """
    _object(dataset, "dataset")
    _require(dataset.get("schemaVersion") == "1.0", "schemaVersion", "expected 1.0")
    _string(dataset.get("datasetId"), "datasetId")
    provenance = _object(dataset.get("provenance"), "provenance")
    _string(provenance.get("kind"), "provenance.kind")
    _string(provenance.get("annotationStatus"), "provenance.annotationStatus")
    cases = _array(dataset.get("cases"), "cases")
    _require(bool(cases), "cases", "at least one case is required")
    case_ids: set[str] = set()
    for ci, case in enumerate(cases):
        cp = f"cases[{ci}]"
        _object(case, cp)
        case_id = _string(case.get("id"), f"{cp}.id")
        _require(case_id not in case_ids, cp, "duplicate case id")
        case_ids.add(case_id)
        _string(case.get("title"), f"{cp}.title")
        checkpoints = _array(case.get("checkpoints"), f"{cp}.checkpoints")
        _require(bool(checkpoints), cp, "at least one checkpoint is required")
        checkpoint_ids: set[str] = set()
        previous_ids: list[str] = []
        for pi, point in enumerate(checkpoints):
            pp = f"{cp}.checkpoints[{pi}]"
            _object(point, pp)
            point_id = _string(point.get("id"), f"{pp}.id")
            _require(point_id not in checkpoint_ids, pp, "duplicate checkpoint id")
            checkpoint_ids.add(point_id)
            snapshot = _object(point.get("snapshot"), f"{pp}.snapshot")
            _string(_object(snapshot.get("group"), f"{pp}.group").get("groupKey"), f"{pp}.groupKey")
            messages = _array(snapshot.get("messages"), f"{pp}.messages")
            ids = []
            active: set[str] = set()
            for mi, message in enumerate(messages):
                _object(message, f"{pp}.messages[{mi}]")
                mid = _string(message.get("id"), f"{pp}.messages[{mi}].id")
                _string(message.get("text"), f"{pp}.messages[{mi}].text")
                ids.append(mid)
                metadata = _object(message.get("metadata", {}), f"{pp}.messages[{mi}].metadata")
                if metadata.get("lifecycleStatus", "active") == "active":
                    active.add(mid)
            _require(bool(ids) and len(ids) == len(set(ids)), pp, "messages must have unique ids and not be empty")
            _require(ids[-1] == point.get("asOfMessageId"), pp, "asOfMessageId must be the last observed message")
            _require(ids[:len(previous_ids)] == previous_ids, pp, "checkpoints must preserve observed message prefixes")
            previous_ids = ids
            for collection in ("tasks", "candidates", "agentTasks", "goalTracks", "actionPlans"):
                records = _array(snapshot.get(collection, []), f"{pp}.{collection}")
                record_ids = [_string(_object(r, pp).get("id") or r.get("action_plan_id"), pp) for r in records]
                _require(len(record_ids) == len(set(record_ids)), pp, f"duplicate {collection} ids")
            gold = _object(point.get("gold"), f"{pp}.gold")
            _require(gold.get("claimCoverage") == "closed_world", pp, "gold.claimCoverage must explicitly be closed_world")
            workstreams = _array(gold.get("workstreams"), f"{pp}.gold.workstreams")
            seen_work: set[str] = set()
            seen_refs: set[tuple] = set()
            for wi, work in enumerate(workstreams):
                wp = f"{pp}.gold.workstreams[{wi}]"
                _object(work, wp)
                wid = _string(work.get("id"), f"{wp}.id")
                _require(wid not in seen_work, wp, "duplicate gold workstream id")
                seen_work.add(wid)
                refs = _array(work.get("recordRefs"), f"{wp}.recordRefs")
                _require(bool(refs), wp, "recordRefs required for identity alignment")
                for ref in refs:
                    _object(ref, wp)
                    _require(ref.get("type") in {"task", "intent", "goal", "agent_task"}, wp, "invalid record type")
                    key = (ref["type"], _string(ref.get("id"), wp))
                    _require(key not in seen_refs, wp, "a record must belong to exactly one gold workstream")
                    seen_refs.add(key)
                evidence = set(_strings(work.get("evidenceIds"), f"{wp}.evidenceIds"))
                _require(evidence <= active, wp, "gold evidence references absent/future/retracted messages")
                _require(work.get("progress") in PROGRESS, wp, "invalid progress")
                for field in ("owner", "deadline", "execution"):
                    value = work.get(field)
                    _require(value is None or isinstance(value, str), wp, f"invalid {field}")
                _require(work.get("execution") is None or work["execution"] in EXECUTION, wp, "invalid execution enum")
                blocker = _object(work.get("blocker"), f"{wp}.blocker")
                _require(isinstance(blocker.get("active"), bool), wp, "blocker.active must be boolean")
                reason_values = _strings(blocker.get("reasonValues", []), f"{wp}.blocker.reasonValues")
                blocker_evidence = set(_strings(blocker.get("evidenceIds", []), f"{wp}.blocker.evidenceIds"))
                _require(blocker_evidence <= evidence, wp, "blocker evidence must be included in workstream evidence")
                _require(blocker["active"] == (work["progress"] == "blocked"), wp, "blocker.active and progress disagree")
                _require(blocker["active"] or not reason_values, wp, "inactive blocker must not have current reasonValues")
                attention = _object(work.get("attention"), f"{wp}.attention")
                kinds = _strings(attention.get("allowedKinds"), f"{wp}.attention.allowedKinds", nonempty=True)
                _require(set(kinds) <= ATTENTION, wp, "invalid attention kind")
                _strings(attention.get("requiredAny", []), f"{wp}.attention.requiredAny")
                fact_ids: set[str] = set()
                for fi, fact in enumerate(_array(work.get("facts"), f"{wp}.facts")):
                    fp = f"{wp}.facts[{fi}]"
                    _object(fact, fp)
                    fid = _string(fact.get("id"), f"{fp}.id")
                    _require(fid not in fact_ids, fp, "duplicate fact id")
                    fact_ids.add(fid)
                    _require(fact.get("field") in FIELDS, fp, "invalid fact field")
                    values = _strings(fact.get("values"), f"{fp}.values", nonempty=True)
                    normalized_values = {normalize(value) for value in values}
                    if fact["field"] in {"progress", "execution"}:
                        scalar = work.get(fact["field"])
                        _require(scalar is not None and normalized_values == {normalize(scalar)}, fp,
                                 f"{fact['field']} fact must agree with the scalar gold enum")
                    if fact["field"] == "blocking_reason":
                        _require(blocker["active"], fp, "current blocking_reason fact requires an active blocker")
                        _require(normalized_values <= {normalize(value) for value in reason_values}, fp,
                                 "blocking_reason fact aliases must be present in blocker.reasonValues")
                    citations = set(_strings(fact.get("evidenceIds"), f"{fp}.evidenceIds"))
                    _require(citations <= evidence, fp, "fact evidence must be included in workstream evidence")
                    _require(isinstance(fact.get("critical"), bool), fp, "critical must be boolean")
    return dataset


def load_dataset(path: str | Path) -> dict:
    with Path(path).open(encoding="utf-8-sig") as stream:
        return validate_dataset(json.load(stream))
