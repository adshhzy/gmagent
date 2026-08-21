"""GM Agent intent understanding v5.

The package deliberately separates one provider-owned semantic observation
from deterministic identity, authorization, state and effect decisions.  The
legacy public API remains available through :class:`gmagent.engine.GMAgentEngine`,
but production intent calls enter through this package.
"""

from .contracts import (
    UnifiedIntentBatch,
    UnifiedMessageObservation,
)
from .pipeline import UnifiedIntentPipeline

__all__ = [
    "UnifiedIntentBatch",
    "UnifiedIntentPipeline",
    "UnifiedMessageObservation",
]
