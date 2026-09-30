"""Replay-only transcript overlay; unlinked utterances are not business evidence."""
from copy import deepcopy

from .business_history import _instant
from .contracts import GraphRecordRef, StateGraphNode
from .evidence_availability import readable_message_index
from .workstreams import _evidence, graph_node_id


def project_replay_frame(graph: dict, snapshot: dict, frame: dict, *, max_nodes: int = 180) -> dict:
    if not isinstance(frame, dict) or frame.get("synthetic") is not True or frame.get("liveModel") is not True:
        raise ValueError("recorded_replay_not_found")
    mid = str((frame.get("message") or {}).get("id") or "")
    records = snapshot.get("messages") or []
    source_positions = [i for i, item in enumerate(records) if str(item.get("id") or "") == mid]
    if not mid or not source_positions:
        raise ValueError("recorded_replay_message_missing")
    if source_positions[-1] != len(records) - 1:
        raise ValueError("recorded_replay_snapshot_not_at_frame")
    boundary = _instant(records[source_positions[-1]].get("timestamp"))
    readable = readable_message_index(records)
    # Use the snapshot's source record, not a client-supplied utterance. Respect
    # the frame cutoff, transcript order, and global withdrawal veto together.
    transcript = [readable[str(item["id"])] for item in records[:source_positions[-1] + 1]
                  if str(item.get("id") or "") in readable
                  and (instant := _instant(item.get("timestamp"))) is not None
                  and boundary is not None and instant <= boundary
                  and str(item.get("text") or item.get("content") or "").strip()]
    transcript = list({str(item["id"]): item for item in transcript}.values())
    result = deepcopy(graph)
    existing = {node["recordRef"]["id"]: node for node in result["nodes"]
                if node["kind"] == "message" and node.get("recordRef")}
    business = [node for node in result["nodes"] if node["kind"] != "message"]
    budget = max(0, max_nodes - len(business))
    shown = transcript[-budget:] if budget else []
    messages = []
    for record in shown:
        item = _evidence(record)
        message_id = str(record["id"])
        node = existing.get(message_id)
        if node is None:
            node = StateGraphNode(
                id=graph_node_id("message", message_id), kind="message", label=item["text"][:80],
                canonicalStatus="observing", sortKey=f"{item['timestamp']}:{message_id}",
                recordRef=GraphRecordRef(type="message", id=message_id),
                data={**item, "workstreamIds": [], "replayUnlinked": True},
            ).model_dump(by_alias=True)
        node["data"]["replayCurrent"] = message_id == mid
        messages.append(node)
    result["nodes"] = [*business, *messages]
    visible = {node["id"] for node in result["nodes"]}
    for key in ("layoutEdges", "relationEdges"):
        result[key] = [edge for edge in result[key] if edge["source"] in visible and edge["target"] in visible]
    # Never add an evidence_for edge on the basis of temporal proximity.
    root = next(node for node in result["nodes"] if node["kind"] == "group")
    source_event_ids = set()
    for collection in ("tasks", "candidates", "goalTracks", "goal_tracks"):
        records_by_type = snapshot.get(collection) or []
        if isinstance(records_by_type, dict):
            records_by_type = records_by_type.values()
        for record in records_by_type:
            source_event_ids.update(event.get("id") for event in (record.get("business_state") or {}).get("events", [])
                                    if event.get("source_message_id") == mid)
    updated = sorted({entry["workstreamId"] for entry in root["data"].get("businessChangeIndex", [])
                      if entry["eventId"] in source_event_ids})
    current_node = next((node for node in messages if node["data"].get("replayCurrent")), None)
    result["replay"] = {"turn": frame["turn"], "caseId": frame.get("caseId"), "messageId": mid,
                        "currentMessageNodeId": current_node["id"] if current_node else None,
                        "currentMessageAvailable": current_node is not None,
                        "currentMessageLinked": bool(current_node and not current_node["data"].get("replayUnlinked")),
                        "transcriptCount": len(transcript), "visibleTranscriptCount": len(messages),
                        "omittedTranscriptCount": len(transcript) - len(messages), "updatedWorkstreamIds": updated}
    if frame.get("recordingKind") == "historical_receipts":
        changes = (frame.get("archive") or {}).get("sourceRecordChanges", [])
        changed_refs = {(change.get("type"), change.get("id")) for change in changes}
        result["replay"].update({
            "changeBasis": "saved_task_records", "historicalRecordChangeCount": len(changes),
            "historicalUpdatedWorkstreamIds": sorted(node["id"] for node in business if node["kind"] == "workstream"
                and any((ref.get("type"), ref.get("id")) in changed_refs for ref in node.get("data", {}).get("recordRefs", []))),
        })
    root["data"]["replay"] = result["replay"]
    result["summary"]["visibleTranscript"] = len(messages)
    result["summary"]["visibleEvidence"] = sum(not node["data"].get("replayUnlinked") for node in messages)
    return result
