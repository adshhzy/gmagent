"""Build frozen views from recorded context, without inventing previous state."""
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
from unittest.mock import patch

from n123_observer_probe import source_request, directory
from n123_observer_causal import parser_payload, regular_schema
from audit_n123_transport import rows
from narrow_entry_eval import ROOT, read
from gmagent.intent_v65.semantic_wire_runtime import semantic_wire_runtime
from .adapter import from_captured_request, request_for, wire_sha256


def legacy_wire(source):
    """Use the real current legacy wire builder, not a copy-only equality check."""
    payload = parser_payload(source)
    # Invert only explicitly documented transport mirrors, not task semantics.
    for message in payload["messages"]:
        candidates = message.get("work_candidates", [])
        message["candidate_work_refs"] = [c["ref"] for c in candidates]
        message["matched_work_refs"] = [c["ref"] for c in candidates if c.get("matched")]
        message["candidate_work_matches"] = [{"work_ref": c["ref"], "reasons": c["match_reasons"]}
                                              for c in candidates if c.get("match_reasons")]
    with patch.dict(os.environ, {"GM_AGENT_SEMANTIC_WIRE_VERSION": "6.9", "GM_AGENT_ONESHOT_ENTRY_VERSION": "legacy"}):
        wire = semantic_wire_runtime(payload)
    return {"instructions": wire.instructions, "schema": wire.schema, "payload": wire.provider_payload,
            "output_name": wire.output_name, "max_output_tokens": wire.max_output_tokens}


def controls(selection_path):
    result = []
    for spec in read(selection_path):
        row, provenance = source_request(spec["arm"], spec["case_id"], spec["turn"])
        source = deepcopy(row["request"])
        previous = []
        if spec["turn"] > 1:
            prior = rows(directory(spec["arm"], spec["case_id"]) / "message_effects.jsonl")[spec["turn"] - 2]
            previous = prior["snapshot_after_ingest_before_fixture_human_action"].get("agentTasks", [])
        accepted = {a["source_task_id"] for a in previous if a.get("source_task_id")}
        before = legacy_wire(source)
        payload = from_captured_request(source, accepted_task_ids=accepted)
        request = request_for(payload)
        after = legacy_wire(source)
        assert before == after, "service_builder_mutates_legacy_contract"
        original_system = source["messages"][0]["content"]
        if "<regular_observation>" in original_system:
            original_system = original_system.split("<regular_observation>\n", 1)[1].split("\n</regular_observation>", 1)[0]
        checks = {"actual_builder_before_after_equal": before == after,
                  "captured_regular_prompt_equal": before["instructions"] == original_system,
                  "captured_regular_schema_equal": before["schema"] == regular_schema(source["tools"][0]["function"]["parameters"]),
                  "captured_payload_equal": before["payload"] == json.loads(source["messages"][-1]["content"]),
                  "captured_payload_bytes_equal": json.dumps(before["payload"], ensure_ascii=False, separators=(",", ":")) == source["messages"][-1]["content"]}
        checks["captured_output_budget_equal"] = before["max_output_tokens"] == source.get("max_tokens", source.get("max_completion_tokens"))
        old_source, _ = source_request("OFF", spec["case_id"], spec["turn"])
        reconstructed = deepcopy(old_source["request"])
        reconstructed["messages"][0]["content"] = before["instructions"]
        reconstructed["messages"][-1]["content"] = json.dumps(before["payload"], ensure_ascii=False, separators=(",", ":"))
        reconstructed["tools"][0]["function"]["parameters"] = before["schema"]
        checks["legacy_tool_name_equal"] = reconstructed["tools"][0]["function"]["name"] == "emit_" + before["output_name"]
        if spec["arm"] == "OFF":
            checks["reconstructed_full_http_body_matches_capture"] = wire_sha256(reconstructed) == wire_sha256(source)
        if not all(checks.values()):
            raise ValueError("legacy_reconstruction_diverged:" + spec["id"] + ":" + str(checks))
        result.append({**spec, "source": provenance, "payload": payload, "request": request,
            "legacy_source_request": source, "legacy_source_wire_sha256": wire_sha256(source),
            "reconstructed_legacy_request": reconstructed, "reconstructed_legacy_wire_sha256": wire_sha256(reconstructed),
            "legacy_builder_contract": before, "isolation_checks": checks,
            "accepted_task_refs_from_actual_prior_state": sorted(accepted),
            "fixture_permission_policy": "Exact captured formation_authority => create/mutation grant; visible accepted tasks readable. Synthetic-fixture policy only, not production ACL acceptance."})
    return result


def holdout(path):
    data = read(path)
    if isinstance(data, dict):
        data = data["cases"]
    return [{**case, "request": request_for(case["payload"])} for case in data]


def file_hash(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()
