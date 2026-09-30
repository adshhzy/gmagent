"""Shared read-only history endpoint; cursors never cross committed snapshots."""
from __future__ import annotations

import base64
import json
from fastapi import HTTPException

from .business_history import project_business_history
from .business_state_readmodel import normalize_business_state
from .evidence_availability import readable_message_index
from .snapshot_reader import read_committed_graph_snapshot
from .state_adapter import adapt_group_snapshot
from .workstreams import _anchor, _identity_components, _RANK, _text, _time


def history_page(store, service, runtime, group_key, workstream_id, *, expected_source_id,
                 expected_state_token, cursor=None, limit=20):
    if expected_source_id != runtime["sourceId"]:
        raise HTTPException(409, "visualization_source_changed")
    try:
        snapshot = read_committed_graph_snapshot(store, group_key)
    except KeyError:
        raise HTTPException(404, "group_not_found") from None
    token = service.state_token(snapshot)
    if token != expected_state_token:
        raise HTTPException(409, "visualization_state_changed")
    binding = [runtime["sourceId"], group_key, workstream_id, token]
    before = None
    if cursor:
        try:
            if len(cursor) > 4096:
                raise ValueError()
            data = json.loads(base64.urlsafe_b64decode(cursor.encode()))
            before = data["before"]
            if data["binding"] != binding or type(before) is not int or before < 0:
                raise ValueError()
        except (ValueError, TypeError, KeyError, UnicodeError):
            raise HTTPException(400, "invalid_history_cursor") from None
    state = adapt_group_snapshot(snapshot)
    for component in _identity_components(state, []):
        ordered = sorted(component, key=lambda item: (_RANK[item[0]], _time(item[1]), _text(item[1]["id"])))
        if "workstream:" + _anchor(ordered) != workstream_id:
            continue
        business = [item for item in ordered if item[0] != "agent_task"]
        kind, record = (business or ordered)[-1]
        raw = record.get("business_state") or {}
        result = project_business_history(raw, readable_message_index(state.messages), source_kind=kind,
                                          normalize=normalize_business_state, before_revision=before,
                                          limit=max(1, min(50, limit)))
        next_before = result.pop("nextBeforeRevision")
        result.pop("changeIndex")  # The graph already owns the compact all-track index.
        next_cursor = base64.urlsafe_b64encode(json.dumps({"binding": binding, "before": next_before}).encode()).decode() if next_before is not None else None
        return {**result, "nextCursor": next_cursor, "stateToken": token, "sourceId": runtime["sourceId"], "workstreamId": workstream_id}
    raise HTTPException(404, "workstream_not_found")
