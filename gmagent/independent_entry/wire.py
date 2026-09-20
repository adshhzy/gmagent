"""Closed, atomic batch protocol. Validation does not reinterpret user text."""
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime

from ..intent_v65.schema_validation import validate_schema_data
from ..intent_v65.semantic_wire_schema_v69 import object_schema
from ..openai_compatible_chat import StructuredOutputError
from ..protocol_compat import normalize_protocol_output, protocol_compat_enabled
from ..protocol_compat.json_codec import strict_json_loads
from .prompt import instructions
from .directory_availability import ambiguous_ids, attach_unavailability, INSTRUCTIONS

CONTRACT = "independent_new_text_request.i1"


@dataclass(frozen=True)
class IntakeResult:
    requests: dict[str, dict]
    handoff_ids: list[str]


class IntakeWire:
    def __init__(self, payload: dict, version: str = "i1a"):
        self.payload = deepcopy(payload)  # No omitted metadata, work refs or history.
        self.instructions = instructions(version)
        self.version = version
        self.last_raw = None
        self.last_proposal = None
        messages = self.payload.get("messages", [])
        ids = [v.get("message_id") for v in messages]
        if not ids or any(not isinstance(v, str) or not v for v in ids) or len(set(ids)) != len(ids):
            raise ValueError("independent_entry_requires_unique_message_ids")
        directory = self.payload.get("group_directory", [])
        conflicts = ambiguous_ids(directory)
        if conflicts and version != "i11":
            raise ValueError("independent_entry_ambiguous_directory_identity")
        if conflicts:
            attach_unavailability(self.payload, conflicts)
            self.instructions += '\n\n' + INSTRUCTIONS
        self.agents = {v["id"]: v for v in directory
                       if not conflicts and v.get("id") and v.get("actor_type") == "agent" and v.get("capability_ids")}
        index = {"type": "integer", "minimum": 0, "maximum": len(ids) - 1}
        handoff = object_schema({"message_index": index, "handoff": {"type": "boolean", "enum": [True]}})
        item_schema = handoff
        if self.agents:
            caps = sorted({c for agent in self.agents.values() for c in agent["capability_ids"]})
            request = object_schema({
                "instruction": {"type": "string", "minLength": 1, "maxLength": 6000},
                "agent_ref": {"type": "string", "enum": list(self.agents)},
                "capability_ids": {"type": "array", "minItems": 1, "uniqueItems": True,
                                   "items": {"type": "string", "enum": caps}},
                "evidence_message_ids": {"type": "array", "minItems": 1, "uniqueItems": True,
                                         "items": {"type": "string", "minLength": 1}},
            })
            item_schema = {"anyOf": [handoff, object_schema({"message_index": deepcopy(index),
                                                           "new_one_shot": request})]}
        self.schema = object_schema({"message_results": {
            "type": "array", "minItems": len(ids), "maxItems": len(ids), "items": item_schema,
        }})
        if version == "i11":
            from .contract_i11 import build_schema
            self.schema = build_schema(self.payload, self.schema, self.agents)

    def parse(self, raw: str) -> IntakeResult:
        self.last_raw = raw
        self.last_proposal = None
        try:
            data = (normalize_protocol_output(raw, kind="observation").data
                    if protocol_compat_enabled() else strict_json_loads(raw))
            self.last_proposal = deepcopy(data)
            validate_schema_data(data, self.schema, error_prefix="independent_entry_schema")
            messages = self.payload["messages"]
            indexes = [item["message_index"] for item in data["message_results"]]
            if any(type(v) is not int for v in indexes) or sorted(indexes) != list(range(len(messages))):
                raise ValueError("independent_entry_duplicate_or_missing_index")
            requests, handoffs = {}, []
            for item in data["message_results"]:
                index = item["message_index"]
                message_id = messages[index]["message_id"]
                if "handoff" in item:
                    handoffs.append(message_id)
                    continue
                request = item["new_one_shot"]
                if not request["instruction"].strip():
                    raise ValueError("independent_entry_empty_instruction")
                if not set(request["capability_ids"]).issubset(self.agents[request["agent_ref"]]["capability_ids"]):
                    raise ValueError("independent_entry_capability_mismatch")
                evidence = set(request["evidence_message_ids"])
                if message_id not in evidence:
                    raise ValueError("independent_entry_current_evidence_required")
                if not evidence.issubset(self._visible_ids(index)):
                    raise ValueError("independent_entry_invalid_evidence")
                requests[message_id] = deepcopy(request)
            # No partial batch result is returned if any item failed validation.
            return IntakeResult(requests, handoffs)
        except (ValueError, KeyError, TypeError) as exc:
            raise StructuredOutputError(str(exc), category="independent_entry_invalid",
                                        output_text=raw, response_meta={}) from exc

    def _visible_ids(self, index: int) -> set[str]:
        messages = self.payload["messages"]
        visible = {v["message_id"] for v in messages[:index + 1]}
        future = {v["message_id"] for v in messages[index + 1:]}
        current_time = _timestamp(messages[index].get("current_message", {}).get("timestamp"))
        for field in ("recent_messages", "formation_history"):
            for item in self.payload.get(field, []):
                identity = item.get("id") or item.get("message_id")
                prior_time = _timestamp(item.get("timestamp"))
                if identity and identity not in future and not (
                    current_time is not None and prior_time is not None and prior_time > current_time
                ):
                    visible.add(identity)
        return visible


def _timestamp(value):
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.timestamp() if parsed.tzinfo else None
    except ValueError:
        return None
