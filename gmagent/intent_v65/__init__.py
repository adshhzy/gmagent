"""GM Agent V6.5 intent mainline.

The semantic observer emits immutable facts. A separate Action Arbiter is the
sole semantic authority for state, interaction and execution proposals; the
action protocol validates only finite system invariants.
"""

from ..domain_contracts import ActionDecision
from .contracts import SemanticObservation, UnifiedIntentBatchV65

__all__ = ["ActionDecision", "SemanticObservation", "UnifiedIntentBatchV65"]
