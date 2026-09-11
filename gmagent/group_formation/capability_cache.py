"""Bounded cache of static directory projections, never authorization decisions.

Call only with the current policy-filtered candidate set. Without an explicit
tenant partition only globally public, unrestricted Agents are cacheable; all
other Agents are projected afresh. Cache hits cannot add Agents to that set.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import time
from collections import OrderedDict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from threading import RLock
from typing import Any

from .schema import DirectoryAgent


@dataclass
class _Entry:
    value: dict[str, Any]
    expires_at: float
    size_bytes: int


class CapabilitySummaryCache:
    def __init__(
        self, *, enabled: bool = True, ttl_seconds: float = 300,
        max_entries: int = 512, max_bytes: int = 1_048_576,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.enabled = enabled
        self.ttl_seconds = max(0, ttl_seconds)
        self.max_entries = max(0, max_entries)
        self.max_bytes = max(0, max_bytes)
        self._clock = clock
        self._lock = RLock()
        self._entries: OrderedDict[str, _Entry] = OrderedDict()
        self._size_bytes = 0
        self._counters = {"hits": 0, "misses": 0, "bypassed": 0, "evictions": 0}

    def summarize(
        self, agents: Iterable[DirectoryAgent], *, directory_version: str,
        tenant_id: str | None = None,
    ) -> dict[str, Any]:
        """Project precisely the supplied current eligible candidates.

        Output has no health, pricing, permissions, private execution metadata,
        user messages or model answers. Such dynamic data must come directly
        from this request's current directory after fresh access checks.
        """
        agent_summaries: list[dict[str, Any]] = []
        capabilities: dict[str, dict[str, Any]] = {}
        counts = {"hits": 0, "misses": 0, "bypassed": 0}
        for agent in agents:
            value, outcome = self._get(agent, directory_version, tenant_id)
            counts[outcome] += 1
            agent_summaries.append(value["agent"])
            for capability in value["capabilities"]:
                capabilities.setdefault(capability["id"], capability)
        return {
            "agents": agent_summaries,
            "capability_catalog": list(capabilities.values()),
            "cache_metrics": counts,
        }

    def stats(self) -> dict[str, int]:
        with self._lock:
            self._expire(self._clock())
            return {**self._counters, "entries": len(self._entries), "bytes": self._size_bytes}

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
            self._size_bytes = 0

    def _get(self, agent: DirectoryAgent, version: str, tenant_id: str | None):
        eligible = bool(tenant_id) or (
            agent.visibility == "public" and "*" in agent.tenant_scopes
            and "*" in agent.platforms
            and not agent.allowed_requester_ids and not agent.required_permissions
        )
        if not (self.enabled and self.ttl_seconds and self.max_entries and self.max_bytes and eligible):
            with self._lock:
                self._counters["bypassed"] += 1
            return _project(agent), "bypassed"
        # Hash all directory content, including access/availability changes,
        # rather than trusting a human-maintained version or Agent ID. Neither
        # the source payload nor any credential-bearing metadata is cached.
        payload = json.dumps(agent.model_dump(mode="json"), ensure_ascii=False,
                             sort_keys=True, separators=(",", ":"))
        key = hashlib.sha256(json.dumps([
            "capability-summary-v1", version, tenant_id or "global-public",
            hashlib.sha256(payload.encode("utf-8")).hexdigest(),
        ], ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()
        now = self._clock()
        with self._lock:
            self._expire(now)
            entry = self._entries.get(key)
            if entry is not None:
                self._entries.move_to_end(key)
                self._counters["hits"] += 1
                return copy.deepcopy(entry.value), "hits"
            value = _project(agent)
            size = len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
            self._counters["misses"] += 1
            if size <= self.max_bytes:
                while self._entries and (len(self._entries) >= self.max_entries
                        or self._size_bytes + size > self.max_bytes):
                    _, evicted = self._entries.popitem(last=False)
                    self._size_bytes -= evicted.size_bytes
                    self._counters["evictions"] += 1
                self._entries[key] = _Entry(copy.deepcopy(value), now + self.ttl_seconds, size)
                self._size_bytes += size
            return value, "misses"

    def _expire(self, now: float) -> None:
        expired = [key for key, value in self._entries.items() if value.expires_at <= now]
        for key in expired:
            self._size_bytes -= self._entries.pop(key).size_bytes


def _project(agent: DirectoryAgent) -> dict[str, Any]:
    return {
        "agent": {
            "id": agent.id, "display_name": agent.display_name,
            "description": agent.description, "roles": list(agent.roles),
            "capabilities": [{"id": item.id, "level": item.level} for item in agent.capabilities],
        },
        "capabilities": [{"id": item.id, "name": item.name,
            "description": item.description, "tags": list(item.tags)} for item in agent.capabilities],
    }


_shared_lock = RLock()
_shared_cache: CapabilitySummaryCache | None = None
_shared_config: tuple | None = None


def get_capability_summary_cache() -> CapabilitySummaryCache:
    """Configuration changes replace the cache; no user-scoped data is shared."""
    global _shared_cache, _shared_config
    def setting(name: str, default: int | float, convert):
        try:
            return convert(os.getenv(name, str(default)))
        except (ValueError, OverflowError):
            # An optional performance feature must not disable interpretation
            # just because its environment setting is malformed.
            return default
    config = (
        os.getenv("GM_GROUP_FORMATION_CAPABILITY_CACHE_ENABLED", "true").lower() not in {"false", "0", "no"},
        setting("GM_GROUP_FORMATION_CAPABILITY_CACHE_TTL_SECONDS", 300, float),
        setting("GM_GROUP_FORMATION_CAPABILITY_CACHE_MAX_ENTRIES", 512, int),
        setting("GM_GROUP_FORMATION_CAPABILITY_CACHE_MAX_BYTES", 1048576, int),
    )
    with _shared_lock:
        if _shared_cache is None or _shared_config != config:
            _shared_cache = CapabilitySummaryCache(enabled=config[0], ttl_seconds=config[1],
                max_entries=config[2], max_bytes=config[3])
            _shared_config = config
        return _shared_cache
