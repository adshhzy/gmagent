from __future__ import annotations

import json
from pathlib import Path
from threading import RLock
from typing import Protocol

from .schema import AgentDirectorySnapshot, DirectoryAgent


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
