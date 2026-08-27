"""Deprecated prompt import compatibility."""

from ..intent_v65.prompt import (
    V65_INTENT_INSTRUCTIONS,
    V69_INTENT_INSTRUCTIONS,
    semantic_instructions,
)

V6_INTENT_INSTRUCTIONS = V65_INTENT_INSTRUCTIONS

__all__ = [
    "V6_INTENT_INSTRUCTIONS",
    "V65_INTENT_INSTRUCTIONS",
    "V69_INTENT_INSTRUCTIONS",
    "semantic_instructions",
]
