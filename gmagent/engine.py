from __future__ import annotations

"""Stable engine entry point.

V7 is the production default. The former V4/V5 implementation lives under
``gmagent.legacy.intent_v5`` and is loaded only when an explicit rollback
version is selected.  This file contains no legacy decision logic.
"""

import os
import sys
import importlib
from types import ModuleType
from typing import Any

from .intent_application_service import GMAgentEngineV65
from .intent_v7.application_service import GMAgentEngineV7

GMAgentEngineV6 = GMAgentEngineV65


_legacy_module: ModuleType | None = None
_legacy_originals: dict[str, Any] = {}


def _load_legacy() -> ModuleType:
    global _legacy_module
    if _legacy_module is None:
        _legacy_module = importlib.import_module(
            "gmagent.legacy.intent_v5.engine"
        )
    return _legacy_module


def active_intent_pipeline_version() -> str:
    value = os.getenv("GM_AGENT_INTENT_PIPELINE_VERSION", "7").strip().lower()
    if value in {"4", "v4"}:
        return "4"
    if value in {"5", "v5", "legacy"}:
        return "5"
    if value in {"6", "6.5", "v6", "v6.5"}:
        return "6.5"
    return "7.0"


class GMAgentEngine:
    """Instantiate the selected engine without sharing implementation code."""

    def __new__(cls, *args: Any, **kwargs: Any) -> Any:
        version = active_intent_pipeline_version()
        implementation = (
            GMAgentEngineV7
            if version == "7.0"
            else GMAgentEngineV65
            if version == "6.5"
            else _load_legacy().GMAgentEngine
        )
        return implementation(*args, **kwargs)


def __getattr__(name: str) -> Any:
    """Read-only compatibility for old imports during the rollback window."""

    # Importlib probes module-only dunder attributes such as ``__path__``.
    # Treating that probe as a legacy symbol would eagerly load the rollback
    # implementation even on a clean V6 process.
    if name.startswith("__"):
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    if name == "LegacyGMAgentEngine":
        return _load_legacy().GMAgentEngine
    try:
        return getattr(_load_legacy(), name)
    except AttributeError as exc:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}") from exc


class _EngineFacadeModule(ModuleType):
    """Forward legacy test hooks without copying old code into this module."""

    _local_names = {
        "GMAgentEngine",
        "GMAgentEngineV6",
        "GMAgentEngineV65",
        "GMAgentEngineV7",
        "LegacyGMAgentEngine",
        "active_intent_pipeline_version",
    }

    def __setattr__(self, name: str, value: Any) -> None:
        was_local = name in self.__dict__
        super().__setattr__(name, value)
        legacy = _legacy_module
        if (
            name not in self._local_names
            and legacy is not None
            and hasattr(legacy, name)
        ):
            if not was_local and name not in _legacy_originals:
                _legacy_originals[name] = getattr(legacy, name)
            setattr(legacy, name, value)

    def __delattr__(self, name: str) -> None:
        super().__delattr__(name)
        legacy = _legacy_module
        if legacy is not None and name in _legacy_originals:
            setattr(legacy, name, _legacy_originals.pop(name))


sys.modules[__name__].__class__ = _EngineFacadeModule


__all__ = [
    "GMAgentEngine",
    "GMAgentEngineV65",
    "GMAgentEngineV7",
    "GMAgentEngineV6",
    "LegacyGMAgentEngine",
    "active_intent_pipeline_version",
]
