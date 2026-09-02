from __future__ import annotations

"""V7 composition root built on stable identity/action services."""

from typing import Any

from ..application.action_orchestrator import ActionOrchestrator
from ..intent_application_service import GMAgentEngineV65
from .unified_pipeline import UnifiedNativeObservationPipelineV72


class GMAgentEngineV7(GMAgentEngineV65):
    """Use native V7 task semantics without importing legacy contract code."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.intent_pipeline_v6 = UnifiedNativeObservationPipelineV72()
        self.action_orchestrator = ActionOrchestrator(
            store=self.store,
            snapshot=self.snapshot,
            contract_pipeline_version="7.2",
        )

    def snapshot(self) -> dict[str, Any]:
        snapshot = super().snapshot()
        snapshot["schemaVersion"] = "7.0"
        snapshot["intentPipelineVersion"] = "7.0"
        snapshot["intent_pipeline_version"] = "7.0"
        snapshot["intentPipelineRelease"] = "7.2"
        snapshot["intent_pipeline_release"] = "7.2"
        return snapshot

    def prepare_projected_batch(self, items: list[Any]) -> dict[str, Any]:
        return {
            "strategy": "unified_native_observer_v72",
            "provider_batch_size": len(items),
            "deferred_delta_count": 0,
            "affected_item_count": len(items),
        }


__all__ = ["GMAgentEngineV7"]
