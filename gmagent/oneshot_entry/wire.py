"""Disjoint wire extension. Regular observations are parsed by frozen V6.9 code."""
from copy import deepcopy
from dataclasses import dataclass
import json

from ..intent_v65.contracts import UnifiedIntentBatchV65
from ..intent_v65.schema_validation import validate_schema_data
from ..intent_v65.semantic_wire_runtime import semantic_wire_runtime
from ..intent_v65.semantic_wire_schema_v69 import object_schema, array_schema
from ..openai_compatible_chat import StructuredOutputError
from ..protocol_compat import normalize_protocol_output, protocol_compat_enabled
from .prompt import instructions


@dataclass
class EntryResult:
    batch: UnifiedIntentBatchV65
    requests: dict[str, dict]


class EntryWire:
    def __init__(self, payload: dict):
        ids = [v.get("message_id") for v in payload.get("messages", [])]
        if not ids or any(not isinstance(v, str) or not v for v in ids) or len(set(ids)) != len(ids):
            raise ValueError("oneshot_entry_requires_unique_message_ids")
        self.legacy = semantic_wire_runtime(payload)
        if self.legacy.version != "6.9":
            raise ValueError("oneshot_entry_requires_v69_wire")
        self.payload = payload
        self.instructions = instructions(self.legacy.instructions)
        agents = [v for v in payload.get("group_directory", []) if v.get("actor_type") == "agent"]
        self.agents = {str(v["id"]): v for v in agents if v.get("id") and v.get("capability_ids")}
        self.schema = deepcopy(self.legacy.schema)
        regular = self.schema["properties"]["message_results"]["items"]
        request = object_schema({
            "instruction": {"type": "string", "minLength": 1, "maxLength": 6000},
            "agent_ref": {"type": "string", "enum": list(self.agents)},
            "capability_ids": {**array_schema({"type": "string", "enum": sorted({
                c for a in self.agents.values() for c in a["capability_ids"]})}), "minItems": 1},
            "evidence_message_ids": {**array_schema({"type": "string"}), "minItems": 1},
        })
        native = object_schema({
            "message_index": deepcopy(regular["properties"]["message_index"]),
            "new_one_shot": request,
        })
        if self.agents:
            self.schema["properties"]["message_results"]["items"] = {"anyOf": [regular, native]}

    def parse(self, raw: str) -> EntryResult:
        try:
            data = (normalize_protocol_output(raw, kind="observation").data
                    if protocol_compat_enabled() else json.loads(raw))
            validate_schema_data(data, self.schema, error_prefix="oneshot_entry_schema")
            messages = self.payload["messages"]
            indexes = [v["message_index"] for v in data["message_results"]]
            if sorted(indexes) != list(range(len(messages))):
                raise ValueError("oneshot_entry_duplicate_or_missing_index")
            requests, regular = {}, []
            for item in data["message_results"]:
                if "new_one_shot" not in item:
                    regular.append(item)
                    continue
                index, request = item["message_index"], item["new_one_shot"]
                msg_id = messages[index]["message_id"]
                caps = set(self.agents[request["agent_ref"]]["capability_ids"])
                if not set(request["capability_ids"]).issubset(caps):
                    raise ValueError("oneshot_entry_capability_mismatch")
                visible = {v["message_id"] for v in messages[:index + 1]}
                for key in ("recent_messages", "formation_history"):
                    visible.update(v.get("id") or v.get("message_id") for v in self.payload.get(key, []))
                if not set(request["evidence_message_ids"]).issubset(visible):
                    raise ValueError("oneshot_entry_invalid_evidence")
                if msg_id not in request["evidence_message_ids"]:
                    raise ValueError("oneshot_entry_current_evidence_required")
                requests[msg_id] = deepcopy(request)
            batch = self.legacy.parse(json.dumps({"message_results": regular}, ensure_ascii=False))
            return EntryResult(batch, requests)
        except (ValueError, KeyError, TypeError) as exc:
            raise StructuredOutputError(str(exc), category="oneshot_entry_invalid", output_text=raw,
                                        response_meta={}) from exc
