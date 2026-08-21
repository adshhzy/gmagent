from __future__ import annotations

import hashlib
import json
from typing import Any

from .contracts import GroupStateGraph
from .projector import project_group_state_graph


class GroupStateGraphService:
    """Create a stable, read-only graph projection from a committed snapshot."""

    @staticmethod
    def state_token(snapshot: dict[str, Any]) -> str:
        relevant = {
            "schemaVersion": snapshot.get("schemaVersion") or snapshot.get("schema_version"),
            "group": snapshot.get("group") or {},
            "candidates": snapshot.get("candidates") or [],
            "tasks": snapshot.get("tasks") or [],
            "agentTasks": snapshot.get("agentTasks") or snapshot.get("agent_tasks") or [],
            "goalTracks": snapshot.get("goalTracks") or snapshot.get("goal_tracks") or [],
            "actionPlans": snapshot.get("actionPlans") or snapshot.get("action_plans") or [],
            "messages": snapshot.get("messages") or [],
        }
        payload = json.dumps(
            relevant,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        ).encode("utf-8")
        return hashlib.sha256(payload).hexdigest()

    def project(
        self,
        snapshot: dict[str, Any],
        *,
        scope: str = "active",
        include_evidence: bool = False,
        max_nodes: int = 150,
    ) -> GroupStateGraph:
        return project_group_state_graph(
            snapshot,
            state_token=self.state_token(snapshot),
            scope=scope,
            include_evidence=include_evidence,
            max_nodes=max_nodes,
        )


__all__ = ["GroupStateGraphService"]
