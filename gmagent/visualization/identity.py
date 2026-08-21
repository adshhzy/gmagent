from __future__ import annotations

import hashlib
from dataclasses import dataclass, field

from .contracts import StateGraphEdge


@dataclass
class EdgeRegistry:
    layout: list[StateGraphEdge] = field(default_factory=list)
    relations: list[StateGraphEdge] = field(default_factory=list)
    _keys: set[tuple[str, str, str, str]] = field(default_factory=set)

    def add(
        self,
        *,
        source: str,
        target: str,
        kind: str,
        layout: bool = False,
        label: str | None = None,
        tone: str = "neutral",
    ) -> None:
        bucket = "layout" if layout else "relation"
        key = (bucket, source, target, kind)
        if not source or not target or source == target or key in self._keys:
            return
        self._keys.add(key)
        digest = hashlib.sha1("|".join(key).encode("utf-8")).hexdigest()[:16]
        edge = StateGraphEdge(
            id=f"edge:{digest}",
            source=source,
            target=target,
            kind=kind,
            label=label,
            tone=tone,
        )
        (self.layout if layout else self.relations).append(edge)


def graph_node_id(kind: str, record_id: object) -> str:
    return f"{kind}:{str(record_id or '').strip()}"


__all__ = ["EdgeRegistry", "graph_node_id"]
