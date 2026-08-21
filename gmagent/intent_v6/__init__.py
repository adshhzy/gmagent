"""GM Agent V6 intent mainline.

V6 gives the model proposal authority while retaining deterministic identity,
authorization, validation and effect authority in the application layer.
"""

from .contracts import (
    ActionProposalSet,
    ExecutionProposal,
    InteractionProposal,
    ObservedTaskDelta,
    StateProposal,
    UnifiedIntentBatchV6,
    UnifiedMessageObservationV6,
)

__all__ = [
    "ActionProposalSet",
    "ExecutionProposal",
    "InteractionProposal",
    "ObservedTaskDelta",
    "StateProposal",
    "UnifiedIntentBatchV6",
    "UnifiedMessageObservationV6",
]
