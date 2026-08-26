from __future__ import annotations

"""Version switches for provider-only intent wire contracts.

The domain contracts remain V6.5.  These switches only control how much
redundant transport data the model must emit, so rollback never changes stored
task or action semantics.
"""

import os


def semantic_wire_version() -> str:
    return _wire_version("GM_AGENT_SEMANTIC_WIRE_VERSION")


def action_wire_version() -> str:
    return _wire_version("GM_AGENT_ACTION_WIRE_VERSION")


def _wire_version(name: str) -> str:
    raw = os.getenv(name, "6.9").strip().lower()
    return "6.5" if raw in {"6.5", "v6.5", "legacy", "rich"} else "6.9"


__all__ = ["action_wire_version", "semantic_wire_version"]
