from __future__ import annotations

"""Compatibility namespace for the physically isolated V5 implementation."""

import importlib
import sys

from ..legacy.intent_v5 import *  # noqa: F401,F403


_SUBMODULES = (
    "context",
    "contracts",
    "cost_router",
    "decision_policy",
    "extractor",
    "formation_policy",
    "pipeline",
    "prompt",
    "work_stream",
)
for _name in _SUBMODULES:
    _module = importlib.import_module(
        f"gmagent.legacy.intent_v5.{_name}"
    )
    sys.modules[f"{__name__}.{_name}"] = _module
    globals()[_name] = _module


del importlib, sys, _module, _name
