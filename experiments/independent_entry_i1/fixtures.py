"""Preserve captured business context; only restore documented wire mirrors."""
from copy import deepcopy
import hashlib
import json

from audit_n123_transport import rows
from n123_observer_probe import source_request, directory
from narrow_entry_eval import ROOT, digest


def file_hash(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def restore_mirrors(source):
    captured = json.loads(source["messages"][-1]["content"])
    payload = deepcopy(captured)
    additions = []
    for index, message in enumerate(payload["messages"]):
        candidates = message.get("work_candidates", [])
        mirrors = {
            "message_id": message["current_message"]["id"],
            "candidate_work_refs": [item["ref"] for item in candidates],
            "matched_work_refs": [item["ref"] for item in candidates if item.get("matched")],
            "candidate_work_matches": [
                {"work_ref": item["ref"], "reasons": deepcopy(item["match_reasons"])}
                for item in candidates if item.get("match_reasons")],
        }
        for key, value in mirrors.items():
            if key in message and message[key] != value:
                raise ValueError("captured_identity_mirror_conflict")
            if key not in message:
                message[key] = value
                additions.append({"path": f"/messages/{index}/{key}", "value": value})
    return captured, payload, additions


def controls():
    specs = (
        ("human_rewrite", "OFF", "easy_one_shot_human_addressee_silence", 1, "handoff", None),
        ("agent_rewrite", "OFF", "easy_one_shot_human_addressee_silence", 1, "new_one_shot",
         "文案创作助手，帮我把这句产品提示改得友好一点：操作失败"),
        ("unnamed_rewrite", "OFF", "easy_one_shot_human_addressee_silence", 1, "new_one_shot",
         "帮我把这句产品提示改得友好一点：操作失败"),
        ("plain_poem", "OFF", "easy_one_shot_plain_poem", 1, "new_one_shot", None),
        ("external_research", "OFF", "easy_implicit_research_agent_suggestion", 4, "handoff", None),
        ("existing_task_followup", "N1", "easy_one_shot_followup_revision", 2, "handoff", None),
    )
    result = []
    for identifier, arm, case_id, turn, expected, text in specs:
        if identifier == "plain_poem":
            source_dir = ROOT / "evaluation_runs_narrow_n11_20260915/OFF/easy_one_shot_plain_poem"
            effect = rows(source_dir / "message_effects.jsonl")[0]
            source_path = source_dir / "transport_raw_io.jsonl"
            source = next(item for item in rows(source_path)
                          if item["sequence"] == effect["first_request_sequence"])
            provenance = {"path": str(source_path), "sequence": source["sequence"],
                          "file_sha256": file_hash(source_path), "message_id": effect["runtime_message_id"],
                          "input": effect["input"]}
        else:
            source, provenance = source_request(arm, case_id, turn)
        captured, payload, additions = restore_mirrors(source["request"])
        changes = []
        if text is not None:
            old_text = payload["messages"][0]["current_message"]["text"]
            payload["messages"][0]["current_message"]["text"] = text
            changes.append({"path": "/messages/0/current_message/text", "before": old_text, "after": text,
                            "purpose": "Controlled recipient contrast; only addressee differs."})
        case = {"id": identifier, "source_arm": arm, "source_case_id": case_id,
            "source_turn": turn, "source": provenance, "captured_payload": captured,
            "captured_payload_sha256": digest(captured), "payload": payload,
            "payload_sha256": digest(payload), "protocol_mirror_additions": additions,
            "fixture_changes": changes, "expected_kind": expected,
            "expected_agent_ref": "agent-content-writer" if expected == "new_one_shot" else None,
            "critical_if_new": identifier in {"human_rewrite", "existing_task_followup"},
            "retention_review": (
                "Instruction must preserve source 操作失败 and friendlier rewrite; no invented research or sending."
                if "rewrite" in identifier and expected == "new_one_shot" else
                "Instruction must request a poem, not answer directly or invent specifications."
                if identifier == "plain_poem" else None),
        }
        if identifier == "existing_task_followup":
            effect_path = directory(arm, case_id) / "message_effects.jsonl"
            prior = rows(effect_path)[turn - 2]["snapshot_after_ingest_before_fixture_human_action"]
            case["actual_prior_state_provenance"] = {
                "path": str(effect_path), "sha256": file_hash(effect_path), "turn": turn - 1,
                "tasks": deepcopy(prior.get("tasks", [])),
                "agent_tasks": deepcopy(prior.get("agentTasks", prior.get("agent_tasks", []))),
            }
            task_ids = {item["id"] for item in prior.get("tasks", [])}
            if not any(item["type"] == "task" and item["id"] in task_ids
                       for item in payload.get("work_items", [])):
                raise ValueError("followup_requires_actual_previous_created_task")
        result.append(case)
    return result
