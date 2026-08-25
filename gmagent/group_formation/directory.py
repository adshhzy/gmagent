from __future__ import annotations

import json
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from pathlib import Path
from threading import RLock
from typing import Protocol

from .schema import (
    AgentDirectorySnapshot,
    DirectoryAgent,
)


class AgentDirectory(Protocol):
    def snapshot(self) -> AgentDirectorySnapshot: ...


class JsonAgentDirectory:
    """Versioned, reloadable Agent directory for phase-one deployments."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._lock = RLock()
        self._snapshot: AgentDirectorySnapshot | None = None
        self._mtime_ns: int | None = None

    def snapshot(self) -> AgentDirectorySnapshot:
        with self._lock:
            try:
                mtime_ns = self.path.stat().st_mtime_ns
            except FileNotFoundError as exc:
                raise RuntimeError(f"Agent directory not found: {self.path}") from exc
            if self._snapshot is None or self._mtime_ns != mtime_ns:
                try:
                    payload = json.loads(self.path.read_text(encoding="utf-8"))
                    snapshot = AgentDirectorySnapshot.model_validate(payload)
                except (OSError, ValueError) as exc:
                    raise RuntimeError(f"Invalid Agent directory: {self.path}: {exc}") from exc
                self._snapshot = snapshot
                self._mtime_ns = mtime_ns
            return self._snapshot.model_copy(deep=True)

    def list_agents(self) -> list[DirectoryAgent]:
        return self.snapshot().agents


class IMContextAgentDirectory:
    """Use the real IM roster for one recommendation, retain it for provisioning.

    The static JSON catalog remains the fallback for administrative APIs.  IM
    requests are scoped with a ContextVar, so concurrent channels never see
    each other's candidate agents.
    """

    def __init__(self, fallback: AgentDirectory) -> None:
        self.fallback = fallback
        self._active: ContextVar[AgentDirectorySnapshot | None] = ContextVar(
            "gm_group_formation_im_directory", default=None
        )
        self._known: dict[str, DirectoryAgent] = {}
        self._lock = RLock()

    def snapshot(self) -> AgentDirectorySnapshot:
        active = self._active.get()
        if active is not None:
            return active.model_copy(deep=True)
        base = self.fallback.snapshot()
        with self._lock:
            merged = {item.id: item for item in base.agents}
            merged.update(self._known)
        return AgentDirectorySnapshot(
            version=f"{base.version}+im",
            agents=list(merged.values()),
        )

    @contextmanager
    def use_members(self, members: tuple[dict, ...]):
        agents = [_directory_agent_from_member(item) for item in members]
        agents = [item for item in agents if item is not None]
        if not agents:
            yield
            return
        snapshot = AgentDirectorySnapshot(
            version="im-" + datetime.now(UTC).strftime("%Y%m%d%H%M%S%f"),
            agents=agents,
        )
        with self._lock:
            self._known.update({item.id: item for item in agents})
        token = self._active.set(snapshot)
        try:
            yield
        finally:
            self._active.reset(token)


def _directory_agent_from_member(member: dict) -> DirectoryAgent | None:
    actor_type = str(member.get("actorType") or member.get("actor_type") or "")
    metadata = member.get("metadata") if isinstance(member.get("metadata"), dict) else {}
    enabled = member.get("enabled", metadata.get("enabled", True))
    if actor_type != "agent" or enabled is False:
        return None
    agent_id = str(member.get("id") or "").strip()
    display_name = str(
        member.get("displayName") or member.get("display_name") or agent_id
    ).strip()
    if not agent_id or not display_name:
        return None
    execution = metadata.get("execution") if isinstance(metadata.get("execution"), dict) else {}
    execution = dict(execution)
    execution.setdefault("agent_key", agent_id)
    execution.setdefault("backend", "im")
    capabilities = metadata.get("capabilities")
    if not isinstance(capabilities, list) or not capabilities:
        capabilities = [{
            "id": "general_execution",
            "name": "通用协作",
            "description": "当前 IM 频道中可调用的 Agent",
            "tags": list(member.get("roles") or []),
            "level": 1.0,
        }]
    return DirectoryAgent.model_validate({
        "id": agent_id,
        "displayName": display_name,
        "description": str(metadata.get("description") or display_name),
        "roles": list(member.get("roles") or []),
        "tenantScopes": ["*"],
        "platforms": ["*"],
        "status": "available",
        "capabilities": capabilities,
        "execution": execution,
        "metadata": {**metadata, "botUserId": agent_id},
    })
