"""Compatibility facade for the split V6 extraction pipeline.

New code should import transport, parser, or recovery directly according to
the responsibility it needs. Existing callers keep a stable public surface.
"""

from .parser import parse_v6_output, validate_v6_result
from .recovery import run_v6_intent_planner

__all__ = [
    "parse_v6_output",
    "run_v6_intent_planner",
    "validate_v6_result",
]
