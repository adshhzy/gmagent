"""Read committed visualization input without restoring a mutable agent runtime."""
from __future__ import annotations

import copy
from typing import Any


def read_committed_graph_snapshot(store: Any, group_key: str) -> dict[str, Any]:
    # Both supported stores read group metadata and snapshot from the same row.
    # Runtime restoration can apply migrations/enqueue work, so a read-only map
    # must not call get_runtime() or state_consistent() to obtain its input.
    record = store.load_group(group_key)
    if record is None:
        raise KeyError(group_key)
    snapshot = copy.deepcopy(record.get("snapshot") or {})
    members = copy.deepcopy(record.get("group_members") or [])
    metadata = record.get("metadata") or {}
    snapshot["group"] = {
        "groupKey": record["group_key"],
        "tenantId": record["tenant_id"],
        "platform": record["platform"],
        "groupId": record["group_id"],
        "displayName": record.get("display_name") or record["group_id"],
        "members": members,
        "memberCount": len(members),
        "profileId": metadata.get("simulatorProfileId"),
        "profileSource": metadata.get("simulatorPresetSource"),
        "profileTitle": metadata.get("simulatorTitle"),
        "model": record.get("model"),
        "createdAt": record.get("created_at"),
        "updatedAt": record.get("updated_at"),
    }
    return snapshot
