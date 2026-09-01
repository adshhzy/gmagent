"""Native V7 intent contract pipeline.

This package may depend on shared domain contracts. It must never import the
V1/V2 task-contract schemas or their reconciliation/projection modules.
"""

from .reducer import NativeTaskContractState, reduce_native_contract

__all__ = ["NativeTaskContractState", "reduce_native_contract"]
