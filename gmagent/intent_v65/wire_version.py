from __future__ import annotations

"""Version switches for provider-only intent wire contracts.

The domain contracts remain V6.5.  These switches only control how much
redundant transport data the model must emit, so rollback never changes stored
task or action semantics.
"""

import os


def semantic_wire_version() -> str:
    # V6.11 makes the ephemeral/durable boundary structural on the provider
    # wire while projecting into the unchanged V6.5 domain contract.
    return _wire_version("GM_AGENT_SEMANTIC_WIRE_VERSION", "6.11", allow_v694=False)


def action_wire_version() -> str:
    # Compact Action keys changed participation behavior in the Full95 gate.
    # Keep the proven readable V6.9 action wire as the production default.
    return _wire_version("GM_AGENT_ACTION_WIRE_VERSION", "6.9", allow_v694=True)


def _wire_version(name: str, default: str, *, allow_v694: bool) -> str:
    raw = os.getenv(name, default).strip().lower()
    if raw in {"6.5", "v6.5", "legacy", "rich"}:
        return "6.5"
    if raw in {"6.9", "6.9.2", "v6.9", "v6.9.2", "sparse"}:
        return "6.9"
    if raw in {"6.9.3", "v6.9.3", "compact"}:
        return "6.9.3"
    if raw in {"6.11", "v6.11", "typed", "typed-boundary"}:
        return "6.11"
    if allow_v694 and raw in {"6.9.4", "v6.9.4", "audit", "audit-summary"}:
        return "6.9.4"
    return default


__all__ = ["action_wire_version", "semantic_wire_version"]
