from __future__ import annotations

import hashlib
import json
from collections import OrderedDict
from threading import RLock
from typing import Any

from .contracts import GroupStateGraph
from .projector import project_group_state_graph
from .workstreams import project_workstreams

RECORDS_PROJECTION_VERSION = "records-1"
WORKSTREAM_PROJECTION_VERSION = "workstreams-1"


class GroupStateGraphService:
    """Create a stable, read-only graph projection from a committed snapshot."""

    def __init__(self, *, cache_size: int = 32) -> None:
        self._cache_size = max(0, cache_size)
        self._cache: OrderedDict[tuple, GroupStateGraph] = OrderedDict()
        self._cache_lock = RLock()

    @staticmethod
    def projection_version(representation: str = "records") -> str:
        if representation not in {"records", "workstreams"}:
            raise ValueError("Unsupported graph representation")
        return (WORKSTREAM_PROJECTION_VERSION if representation == "workstreams"
                else RECORDS_PROJECTION_VERSION)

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
        representation: str = "records",
        state_token: str | None = None,
        history_mode: str = "full",
    ) -> GroupStateGraph:
        version = self.projection_version(representation)
        if history_mode not in {"full", "deferred"}:
            raise ValueError("Unsupported history mode")
        token = state_token or self.state_token(snapshot)
        key = (token, representation, scope, include_evidence, max_nodes, version, history_mode)
        with self._cache_lock:
            cached = self._cache.get(key)
            if cached is not None:
                self._cache.move_to_end(key)
        if cached is not None:
            return cached.model_copy(deep=True)
        projector = project_workstreams if representation == "workstreams" else project_group_state_graph
        graph = projector(
            snapshot,
            state_token=token,
            scope=scope,
            include_evidence=include_evidence,
            max_nodes=max_nodes,
            **({"history_mode": history_mode} if representation == "workstreams" else {}),
        )
        if self._cache_size:
            with self._cache_lock:
                self._cache[key] = graph.model_copy(deep=True)
                while len(self._cache) > self._cache_size:
                    self._cache.popitem(last=False)
        return graph


__all__ = ["GroupStateGraphService", "RECORDS_PROJECTION_VERSION", "WORKSTREAM_PROJECTION_VERSION"]
