from __future__ import annotations

"""V7 composition root built on stable identity/action services."""

from typing import Any

from ..application.action_orchestrator import ActionOrchestrator
from ..intent_application_service import GMAgentEngineV65
from .batch_schedule import schedule_native_contract_batch


class GMAgentEngineV7(GMAgentEngineV65):
    """Use native V7 task semantics without importing legacy contract code."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.action_orchestrator = ActionOrchestrator(
            store=self.store,
            snapshot=self.snapshot,
            contract_pipeline_version="7.0",
        )

    def snapshot(self) -> dict[str, Any]:
        snapshot = super().snapshot()
        snapshot["schemaVersion"] = "7.0"
        snapshot["intentPipelineVersion"] = "7.0"
        snapshot["intent_pipeline_version"] = "7.0"
        snapshot["intentPipelineRelease"] = "7.1"
        snapshot["intent_pipeline_release"] = "7.1"
        return snapshot

    def prepare_projected_batch(self, items: list[Any]) -> dict[str, Any]:
        return schedule_native_contract_batch(items)


__all__ = ["GMAgentEngineV7"]
