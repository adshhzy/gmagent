from __future__ import annotations

"""Version switches for provider-only intent wire contracts.

The domain contracts remain V6.5.  These switches only control how much
redundant transport data the model must emit, so rollback never changes stored
task or action semantics.
"""

import os


def semantic_wire_version() -> str:
    # V6.9.3 compact aliases remain opt-in after their Full95 behavior gate
    # failed. Production stays on the proven readable sparse wire.
    return _wire_version("GM_AGENT_SEMANTIC_WIRE_VERSION", "6.9")


def action_wire_version() -> str:
    # Compact Action keys changed participation behavior in the Full95 gate.
    # Keep the proven readable V6.9 action wire as the production default.
    return _wire_version("GM_AGENT_ACTION_WIRE_VERSION", "6.9")


def _wire_version(name: str, default: str) -> str:
    raw = os.getenv(name, default).strip().lower()
    if raw in {"6.5", "v6.5", "legacy", "rich"}:
        return "6.5"
    if raw in {"6.9", "6.9.2", "v6.9", "v6.9.2", "sparse"}:
        return "6.9"
    return "6.9.3"


__all__ = ["action_wire_version", "semantic_wire_version"]
