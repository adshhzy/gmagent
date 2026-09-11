from __future__ import annotations

import json
import hashlib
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
        self._content_fingerprint: bytes | None = None

    def snapshot(self) -> AgentDirectorySnapshot:
        with self._lock:
            try:
                mtime_ns = self.path.stat().st_mtime_ns
                content = self.path.read_bytes()
            except FileNotFoundError as exc:
                raise RuntimeError(f"Agent directory not found: {self.path}") from exc
            fingerprint = hashlib.sha256(content).digest()
            # A deployment can replace directory contents while retaining both
            # its declared version and file timestamp. Neither is a sufficient
            # cache invalidation signal for policy or capability metadata.
            if self._snapshot is None or self._content_fingerprint != fingerprint:
                try:
                    payload = json.loads(content)
                    snapshot = AgentDirectorySnapshot.model_validate(payload)
                except (OSError, ValueError) as exc:
                    raise RuntimeError(f"Invalid Agent directory: {self.path}: {exc}") from exc
                self._snapshot = snapshot
                self._mtime_ns = mtime_ns
                self._content_fingerprint = fingerprint
            return self._snapshot.model_copy(deep=True)

    def list_agents(self) -> list[DirectoryAgent]:
        return self.snapshot().agents
