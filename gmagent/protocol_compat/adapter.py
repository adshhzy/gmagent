"""PC-1: lossless containers and two explicitly entailed action defaults.

Missing semantic fields are not defaults. In particular links, targets, evidence,
instructions, readiness values and execution requests are never synthesized.
Branch defaults apply only to the full-name wire. Compact alias wires receive
JSON representation compatibility only, before their own lossless decoding.
"""
from copy import deepcopy
from dataclasses import dataclass
import hashlib
import json

from .json_codec import load_envelope, strict_json_loads, json_container_text


@dataclass(frozen=True)
class CompatibilityResult:
    data: object
    json_text: str
    changes: list[dict]
    original_sha256: str

    def as_audit(self):
        return {"contract": "PC-1", "original_sha256": self.original_sha256,
                "normalized_sha256": hashlib.sha256(self.json_text.encode()).hexdigest(),
                "changes": deepcopy(self.changes), "changed": bool(self.changes)}


def normalize_protocol_output(raw, *, kind, task_delta_count=None):
    if kind not in {"observation", "action"}:
        raise ValueError("unknown_protocol_kind")
    if not isinstance(raw, str):
        if not isinstance(raw, (dict, list)):
            raise ValueError("protocol_requires_json_text_or_container")
        raw = json_container_text(raw)
    changes = []
    data = load_envelope(raw, changes)
    if isinstance(data, dict):
        if kind == "observation":
            _observation(data, changes)
        else:
            _action(data, changes, task_delta_count)
    return CompatibilityResult(data, json.dumps(data, ensure_ascii=False, allow_nan=False),
        changes, hashlib.sha256(raw.encode()).hexdigest())


def _container(owner, key, expected, path, changes):
    value = owner.get(key)
    if not isinstance(value, str):
        return
    try:
        decoded = strict_json_loads(value)
    except json.JSONDecodeError:
        return  # Still invalid at schema validation; no speculative syntax repair.
    if isinstance(decoded, expected):
        owner[key] = decoded
        changes.append({"path": path, "rule": "json_encoded_container"})


def _observation(data, changes):
    _container(data, "message_results", list, "$.message_results", changes)
    results = data.get("message_results")
    if not isinstance(results, list):
        return
    for index, item in enumerate(results):
        if not isinstance(item, dict):
            continue
        for field in ("message_acts", "task_deltas", "context_links"):
            _container(item, field, list, f"$.message_results[{index}].{field}", changes)
        _container(item, "new_one_shot", dict, f"$.message_results[{index}].new_one_shot", changes)


def _action(data, changes, task_delta_count):
    for field, expected in (("participation", dict), ("interaction", (dict, list)),
                            ("execution", list), ("work_readiness", list),
                            ("p", dict), ("i", (dict, list)), ("e", list), ("w", list)):
        _container(data, field, expected, f"$.{field}", changes)
    for field in ("interaction", "i"):
        interaction = data.get(field)
        if isinstance(interaction, list) and len(interaction) == 1 and isinstance(interaction[0], dict):
            data[field] = interaction[0]
            changes.append({"path": f"$.{field}", "rule": "singleton_object_envelope"})
    # Never manufacture a canonical slot beside a compact alias. The versioned
    # decoder must preserve supplied alias values and reject alias collisions.
    if any(field in data for field in ("p", "i", "e", "w")):
        return
    participation = data.get("participation")
    quiet = isinstance(participation, dict) and participation.get("disposition") in (
        "silent", "defer", "wait_human")
    # Existing nonempty OR malformed action slots prevent defaulting. Explicit
    # contradictions must reach validation intact, not be hidden by a quiet tag.
    no_interaction = "interaction" not in data or data["interaction"] is None
    no_execution = "execution" not in data or data["execution"] == []
    if quiet and no_interaction and no_execution:
        for field, value in (("interaction", None), ("execution", [])):
            if field not in data:
                data[field] = value
                changes.append({"path": f"$.{field}", "rule": "explicit_quiet_no_action"})
    # No TaskDelta means no index exists to assess. Never erase a supplied
    # readiness assertion, even if the scoped schema disallows that assertion.
    if type(task_delta_count) is int and task_delta_count == 0 and "work_readiness" not in data:
        data["work_readiness"] = []
        changes.append({"path": "$.work_readiness", "rule": "no_delta_no_readiness_index"})
