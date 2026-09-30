"""Export verified synthetic-chat receipt snapshots; never run agents or models.

The source is opened read-only, in one read transaction. Missing, duplicate or
non-prefix snapshots fail closed. Only a new isolated recording is written.
"""
from __future__ import annotations

import argparse
from copy import deepcopy
import hashlib
import json
import re
from pathlib import Path
import sqlite3
import sys
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from gmagent.visualization.runtime_info import _source_identity
from scripts.replay_visualization import recording_database, save_json

# Omit provider configuration and call logs, not the committed graph records.
SNAPSHOT_KEYS = (
    "schemaVersion", "groupMembers", "group_members", "messages", "tasks", "candidates", "decisions",
    "agentTasks", "agent_tasks", "goalTracks", "goal_tracks", "actionPlans", "action_plans",
    "goalAttempts", "goal_attempts", "goalDiagnoses", "goal_diagnoses", "goalInquiries", "goal_inquiries",
    "interventionObligations", "intervention_obligations", "canonicalWorkProjections", "canonical_work_projections",
    "consumedActionPlanKeys", "workStreams", "work_streams",
)
TASK_FIELDS = (
    "title", "objective", "deliverable", "status", "owner", "accountable_owner", "execution_owner",
    "participants", "deadline", "priority", "scope", "inputs", "execution_steps", "user_execution_plan",
    "acceptance_criteria", "constraints", "dependencies", "risks", "conflicts", "missing_fields",
    "is_runnable", "authorization_status", "readiness_summary", "business_state",
)


def digest(value):
    raw = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def task_index(snapshot):
    tasks = snapshot.get("tasks") or []
    if isinstance(tasks, dict):
        tasks = tasks.values()
    return {task["id"]: task for task in tasks}


def task_changes(before, after):
    old, new = task_index(before), task_index(after)
    changes = []
    for key in sorted(old.keys() | new.keys()):
        fields = [field for field in TASK_FIELDS if old.get(key, {}).get(field) != new.get(key, {}).get(field)]
        if key not in old or key not in new or fields:
            task = new.get(key, old.get(key))
            changes.append({"type": "task", "id": key, "title": task.get("title", key),
                            "operation": "created" if key not in old else "removed" if key not in new else "updated",
                            "changedFields": fields})
    return changes


def processing_provenance(analysis, current_calls, group_key, message_id, changes):
    if current_calls:
        if any(not call.get("provider") or "mock" in str(call.get("provider")).lower()
               or "mock" in str(call.get("model")).lower() for call in current_calls):
            raise ValueError("Unverifiable or mock model record")
        return {"processingKind": "ordinary_model"}
    # A narrowly verified gateway clarification is a real saved frame, but NOT
    # evidence of an ordinary intent-model call. Never fill in missing call logs.
    route = analysis.get("routing") or {}
    decision = analysis.get("decision") or {}
    scenario = analysis.get("specialScenario") or {}
    if not (analysis.get("analyzed") is True
            and route.get("route") == "special_scenario_status_collection"
            and "scenario_parameters_missing" in route.get("reasonCodes", [])
            and analysis.get("specialScenarioOutcome") == "needs_clarification"
            and decision.get("message_id") == message_id
            and decision.get("source") == "special_scenario_gateway"
            and decision.get("action") == "ask_clarification"
            and decision.get("state_effect") == "none"
            and scenario.get("originGroupKey") == group_key
            and scenario.get("scenarioType") == "report.weekly_project_status"
            and scenario.get("phase") == "trigger_clarification"
            and scenario.get("status") == "needs_input"
            and scenario.get("attributes", {}).get("missingFields") == ["project"]
            and not changes):
        raise ValueError("No verifiable non-mock model record or supported gateway clarification")
    return {"processingKind": "special_scenario_clarification",
            "processingNote": "当时转入周报收集流程，因项目参数缺失而请求补充；未改变任务记录，不计为普通意图识别成功。",
            "route": route["route"], "outcome": "needs_clarification", "missingFields": ["project"]}


def read_archive(database: Path, group_key: str, scenario: dict, *, case_id=None, title=None):
    case_id = case_id or ("hc_historical" if scenario["id"] == "realistic_long_hc_developer_day"
                          else f"{scenario['id']}_historical")
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", case_id):
        raise ValueError("Case ID must be a safe nonempty identifier")
    if scenario.get("realism_profile", {}).get("authorship") != "synthetic_composite":
        raise ValueError("Only the explicitly synthetic scenario can be exported")
    expected = scenario["messages"]
    ids = [message["id"] for message in expected]
    if not ids or len(set(ids)) != len(ids):
        raise ValueError("Scenario message IDs must be nonempty and unique")
    frames, hashes = [], []
    with sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True) as connection:
        connection.execute("PRAGMA query_only=ON")
        connection.execute("BEGIN")
        group = connection.execute(
            "SELECT metadata_json,snapshot_json,model FROM group_state WHERE group_key=?", (group_key,)
        ).fetchone()
        if not group:
            raise ValueError("Source group not found")
        metadata = json.loads(group[0])
        if metadata.get("syntheticComposite") is not True or metadata.get("presetId") != scenario["id"]:
            raise ValueError("Source provenance does not match the synthetic scenario")
        final = json.loads(group[1])
        if [message["id"] for message in final.get("messages", [])] != ids:
            raise ValueError("Source transcript does not match the full scenario")
        rows = connection.execute("SELECT message_id,response_json FROM idempotency WHERE group_key=?", (group_key,)).fetchall()
        receipts = {}
        for mid, raw in rows:
            if mid in receipts:
                raise ValueError(f"Ambiguous duplicate receipt: {mid}")
            receipts[mid] = raw
        if set(receipts) != set(ids):
            raise ValueError("Missing or extra historical receipts; refusing to fabricate frames")
        previous = {}
        for turn, expected_message in enumerate(expected, 1):
            raw = receipts[expected_message["id"]]
            receipt = json.loads(raw)
            analysis = receipt.get("analysis") or {}
            snapshot = analysis.get("snapshot") or {}
            messages = snapshot.get("messages") or []
            if receipt.get("group", {}).get("groupKey") != group_key:
                raise ValueError(f"Receipt group mismatch at turn {turn}")
            if [item.get("id") for item in messages] != ids[:turn]:
                raise ValueError(f"Non-prefix snapshot at turn {turn}; no final-state slicing allowed")
            for saved, original in zip(messages, expected[:turn]):
                if any(saved.get(field) != original.get(field) for field in ("id", "author", "timestamp", "text")):
                    raise ValueError(f"Historical message differs from scenario at turn {turn}")
            if analysis.get("message", {}).get("id") != expected_message["id"]:
                raise ValueError(f"Analysis message mismatch at turn {turn}")
            calls = snapshot.get("llmCalls", snapshot.get("llm_calls", []))
            current_calls = [call for call in calls if call.get("message_id") == expected_message["id"]]
            if any(call.get("message_id") not in ids[:turn] for call in calls):
                raise ValueError(f"Future call record in turn {turn}")
            clean = {key: deepcopy(snapshot[key]) for key in SNAPSHOT_KEYS if key in snapshot}
            clean["group"] = {"groupKey": scenario["id"], "displayName": scenario["title"],
                              "members": deepcopy(scenario["group_members"])}
            changes = task_changes(previous, clean)
            try:
                provenance = processing_provenance(analysis, current_calls, group_key, expected_message["id"], changes)
            except ValueError as exc:
                raise ValueError(f"{exc} at turn {turn}") from exc
            frame = {"turn": turn, "message": deepcopy(messages[-1]), "checks": [],
                     "error": "historical_call_failed" if any(c.get("callFailed") or c.get("call_failed") for c in current_calls) else None,
                     # Batch model costs cannot safely be attributed per sentence.
                     "physicalCalls": None, "latencyMs": None, "snapshot": clean,
                     "archive": {**provenance, "sourceReceiptSha256": digest(raw), "sourceSnapshotSha256": digest(snapshot),
                                 "processingBatch": receipt.get("processingBatch"), "processedAt": receipt.get("processedAt"),
                                 "sourceRecordChanges": changes, "prefixVerified": True}}
            frames.append(frame)
            hashes.append({"turn": turn, **{k: frame["archive"][k] for k in ("sourceReceiptSha256", "sourceSnapshotSha256")}})
            previous = clean
        # Verify the last receipt still represents this group's persisted graph
        # records; never combine a final patched graph with older receipts.
        if any(previous.get(key) != final.get(key) for key in SNAPSHOT_KEYS):
            raise ValueError("Final receipt differs from current stored graph records")
        source_hash = digest(group[1])
    source_id = _source_identity(SimpleNamespace(path=database.resolve()))[1]
    if not any(frame["archive"]["processingKind"] == "ordinary_model" for frame in frames):
        raise ValueError("Historical model replay requires at least one verifiable model frame")
    return {"id": case_id, "title": title or f"{scenario['title']}（历史快照）", "completed": True, "frames": frames}, {
        "model": group[2], "synthetic": True, "liveModel": True, "recordingKind": "historical_receipts",
        "annotationStatus": "not_scored", "sourceGroupKey": group_key, "sourceId": source_id,
        "sourceFinalSnapshotSha256": source_hash, "newModelCalls": 0, "dispatchedTasks": 0,
        "containsBatchContext": any(frame["archive"]["processingBatch"] for frame in frames),
        "scope": "original committed snapshots, current read-only projection; not strict causal single-message evaluation",
    }, hashes


def prepare(database, group_key, scenario_path, output):
    output = output.resolve()
    if output.parent != (ROOT / "outputs/visualization_replay").resolve() or output.exists():
        raise ValueError("Output must be a NEW directory directly in outputs/visualization_replay")
    scenario_bytes = scenario_path.read_bytes()
    scenario = json.loads(scenario_bytes)
    case, meta, hashes = read_archive(database, group_key, scenario)
    # All source validation completes before creating the isolated output.
    output.mkdir(parents=True, exist_ok=False)
    recording_database(output / "recording.db", [case], run_meta=meta)
    report = verify_case(output / "recording.db", case, meta, scenario_bytes, hashes)
    save_json(output / "audit.json", report)
    return report


def verify_case(recording, case, meta, scenario_bytes, hashes):
    from gmagent.visualization.preview import ReadOnlyVisualizationStore
    from gmagent.visualization.service import GroupStateGraphService
    from gmagent.visualization.replay_graph import project_replay_frame
    from gmagent.visualization.snapshot_reader import read_committed_graph_snapshot
    store = ReadOnlyVisualizationStore(recording)
    service = GroupStateGraphService(cache_size=0)
    counts = []
    for frame in case["frames"]:
        snapshot = read_committed_graph_snapshot(store, frame["groupKey"])
        graph = service.project(snapshot, scope="all", representation="workstreams", include_evidence=True, history_mode="deferred").model_dump(by_alias=True)
        graph = project_replay_frame(graph, snapshot, {**meta, **frame})
        if graph["replay"]["visibleTranscriptCount"] != frame["turn"] or not graph["replay"]["currentMessageAvailable"]:
            raise ValueError(f"Replay projection incomplete at turn {frame['turn']}")
        counts.append({"turn": frame["turn"], "visibleMessages": graph["replay"]["visibleTranscriptCount"],
                       "workstreams": sum(n["kind"] == "workstream" for n in graph["nodes"]),
                       "changedTaskRecords": len(frame["archive"]["sourceRecordChanges"])})
    report = {**meta, "caseId": case["id"], "title": case["title"],
              "frames": len(case["frames"]), "members": len(json.loads(scenario_bytes)["group_members"]),
              "processingKinds": {kind: sum(f["archive"]["processingKind"] == kind for f in case["frames"])
                                  for kind in sorted({f["archive"]["processingKind"] for f in case["frames"]})},
              "scenarioSha256": hashlib.sha256(scenario_bytes).hexdigest(), "snapshotHashes": hashes, "frameChecks": counts,
              "limitations": ["Synthetic composite, not a real human chat.", "Historical batch context is retained; not strict causal online recognition.",
                              "Saved state is original, graph rendering uses the current projector.", "No manually adjudicated accuracy score."]}
    return report


def prepare_collection(database, manifest_path, output):
    output = output.resolve()
    if output.parent != (ROOT / "outputs/visualization_replay").resolve() or output.exists():
        raise ValueError("Output must be a NEW directory directly in outputs/visualization_replay")
    manifest_bytes = manifest_path.read_bytes()
    manifest = json.loads(manifest_bytes)
    entries = manifest.get("cases") or []
    if manifest.get("schemaVersion") != "1.0" or not entries:
        raise ValueError("Expected a versioned, nonempty historical collection")
    for field in ("id", "groupKey"):
        if len({entry[field] for entry in entries}) != len(entries):
            raise ValueError(f"Duplicate collection {field}")
    prepared = []
    for entry in entries:
        scenario_path = (ROOT / entry["scenario"]).resolve()
        if not scenario_path.is_relative_to((ROOT / "presets").resolve()):
            raise ValueError("Collection scenarios must be inside presets")
        scenario_bytes = scenario_path.read_bytes()
        case, meta, hashes = read_archive(database, entry["groupKey"], json.loads(scenario_bytes),
                                         case_id=entry["id"], title=entry["title"])
        if entry.get("expectedFinalSnapshotSha256") and entry["expectedFinalSnapshotSha256"] != meta["sourceFinalSnapshotSha256"]:
            raise ValueError(f"Source fingerprint changed for {entry['id']}")
        case["recordingMeta"] = meta
        prepared.append((case, meta, scenario_bytes, hashes))
    # Validate EVERY source before writing anything; do not silently omit a case.
    output.mkdir(parents=True, exist_ok=False)
    recording = output / "recording.db"
    recording_database(recording, [item[0] for item in prepared], run_meta={})
    reports = [verify_case(recording, *item) for item in prepared]
    report = {"collectionId": manifest["id"], "cases": reports,
              "frames": sum(case["frames"] for case in reports), "newModelCalls": 0, "dispatchedTasks": 0,
              "recordingSourceId": _source_identity(SimpleNamespace(path=recording))[1],
              "manifestSha256": hashlib.sha256(manifest_bytes).hexdigest()}
    save_json(output / "audit.json", report)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-db", type=Path, required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--group-key")
    mode.add_argument("--collection", type=Path)
    parser.add_argument("--scenario", type=Path, default=ROOT / "presets/realistic_long_hc_developer_day.json")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.collection:
        report = prepare_collection(args.source_db, args.collection, args.output)
    else:
        report = prepare(args.source_db, args.group_key, args.scenario, args.output)
    keys = ("collectionId", "recordingSourceId", "frames", "members", "sourceId", "sourceFinalSnapshotSha256", "newModelCalls", "dispatchedTasks")
    print(json.dumps({key: report[key] for key in keys if key in report}, ensure_ascii=True))


if __name__ == "__main__":
    main()
