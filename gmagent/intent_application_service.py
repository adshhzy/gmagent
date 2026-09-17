from __future__ import annotations

"""V6.5 production application service.

This is the sole V6 orchestrator.  It does not contain semantic repair rules:
provider observation -> invariant validation -> immutable plan -> effects.
"""

import copy
import uuid
from typing import Any

from .application import (
    ActionOrchestrator,
    merge_external_recent_messages,
    normalize_message,
)
from .application.model_config import (
    failure_meta,
    initial_model,
    load_available_models,
    load_formation_policy,
    model_config_view,
)
from .intent_v65.pipeline import (
    PipelineItemV65,
    SemanticObservationPipelineV65,
)
from .model_catalog import is_model_accessible
from .runtime.state_store import RuntimeStateStore
from .llm_http_transport import scoped_chat_connections
from .schema import ChatMessage, ChatMessageIn


class GMAgentEngineV65:
    def __init__(
        self,
        *,
        recent_message_limit: int = 20,
        expanded_recent_message_limit: int = 50,
        group_members: list[dict[str, Any]] | None = None,
    ) -> None:
        self.recent_message_limit = recent_message_limit
        self.expanded_recent_message_limit = expanded_recent_message_limit
        self.group_members = copy.deepcopy(group_members or [])
        self.task_formation_policy = load_formation_policy()
        self.available_models = load_available_models()
        self.selected_model = initial_model(self.available_models)
        self.intent_pipeline_v6 = SemanticObservationPipelineV65()
        self.store = RuntimeStateStore(
            group_members=self.group_members,
            formation_policy=self.task_formation_policy,
        )
        self.action_orchestrator = ActionOrchestrator(
            store=self.store,
            snapshot=self.snapshot,
        )

    def reset(self) -> None:
        self.store.reset()

    def set_group_members(
        self,
        group_members: list[dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        self.group_members = [
            copy.deepcopy(member)
            for member in group_members or []
            if isinstance(member, dict)
            and (
                member.get("name")
                or member.get("displayName")
                or member.get("id")
            )
        ]
        self.store.set_formation_context(group_members=self.group_members)
        return copy.deepcopy(self.group_members)

    def confirm_candidate(
        self,
        candidate_id: str,
        *,
        actor: str = "human",
        reason: str | None = None,
    ) -> dict[str, Any]:
        result = self.store.confirm_candidate(
            candidate_id,
            actor=actor,
            reason=reason,
        )
        return {**result, "snapshot": self.snapshot()}

    def reject_candidate(
        self,
        candidate_id: str,
        *,
        actor: str = "human",
        reason: str | None = None,
    ) -> dict[str, Any]:
        result = self.store.reject_candidate(
            candidate_id,
            actor=actor,
            reason=reason,
        )
        return {**result, "snapshot": self.snapshot()}

    def confirm_agent_task(
        self,
        agent_task_id: str,
        *,
        actor: str = "human",
        reason: str | None = None,
    ) -> dict[str, Any]:
        result = self.store.confirm_agent_task(
            agent_task_id,
            actor=actor,
            reason=reason,
        )
        return {**result, "snapshot": self.snapshot()}

    @scoped_chat_connections
    async def ingest_message(
        self,
        raw_message: ChatMessageIn | dict[str, Any],
        *,
        force_mock: bool = False,
        external_context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        message = normalize_message(raw_message)
        recent = merge_external_recent_messages(
            external_context,
            [
                ChatMessage.model_validate(item)
                for item in self.store.get_recent_messages(
                    self.expanded_recent_message_limit
                )
            ],
            message,
            self.expanded_recent_message_limit,
        )
        try:
            batch = await self.intent_pipeline_v6.analyze(
                messages=[message],
                recent_messages=recent,
                tasks=self.store.tasks,
                candidates=self.store.candidates,
                goals=self.store.goal_tracks,
                group_members=self.group_members,
                model=self.selected_model,
                force_mock=force_mock,
                formation_policy=self.task_formation_policy,
                agent_tasks=self.store.agent_tasks,
                external_context=external_context,
            )
        except Exception as exc:
            self.store.add_message(message)
            self.store.record_failed_llm_call(
                message,
                failure_meta(exc, self.selected_model),
            )
            raise
        self.store.add_message(message)
        return await self._apply_item(
            batch.items[0],
            batch_work_refs={},
        )

    @scoped_chat_connections
    async def ingest_message_batch(
        self,
        raw_messages: list[ChatMessageIn | dict[str, Any]],
        *,
        force_mock: bool = False,
        external_context: dict[str, Any] | None = None,
        batch_id: str | None = None,
    ) -> dict[str, Any]:
        if not raw_messages:
            raise ValueError("batch_requires_messages")
        if len(raw_messages) == 1:
            return await self.ingest_message(
                raw_messages[0],
                force_mock=force_mock,
                external_context=external_context,
            )
        messages = [normalize_message(item) for item in raw_messages]
        recent = [
            ChatMessage.model_validate(item)
            for item in self.store.get_recent_messages(
                self.expanded_recent_message_limit
            )
        ]
        before = self.store.snapshot()
        batch = await self.intent_pipeline_v6.analyze(
            messages=messages,
            recent_messages=recent,
            tasks=self.store.tasks,
            candidates=self.store.candidates,
            goals=self.store.goal_tracks,
            group_members=self.group_members,
            model=self.selected_model,
            force_mock=force_mock,
            formation_policy=self.task_formation_policy,
            agent_tasks=self.store.agent_tasks,
            external_context=external_context,
        )
        stable_batch_id = batch_id or f"batch_{uuid.uuid4().hex}"
        projected: list[dict[str, Any]] = []
        batch_work_refs: dict[str, str] = {}
        entry_changed_state = False
        try:
            for item in batch.items:
                before_message = self.snapshot()
                if entry_changed_state:
                    # The old batch inference cannot reference an ID created
                    # by a new entry. Re-understand raw input on committed
                    # state; never manufacture a reference or a followup act.
                    analysis = await self.ingest_message(
                        item.message.model_dump(by_alias=True), force_mock=force_mock,
                        external_context=external_context)
                    analysis["superseded_batch_inference"] = {
                        "reason": "new_oneshot_task_committed",
                        "observation": item.observation.model_dump(mode="json") if item.observation else None,
                        "oneshot_request": item.oneshot_request,
                    }
                    observation = None
                else:
                    self.store.add_message(item.message)
                    analysis = await self._apply_item(item, batch_work_refs=batch_work_refs)
                    observation = item.observation
                entry_changed_state = entry_changed_state or bool(analysis.get("oneshot_entry_committed"))
                merge_actions = (
                    analysis.get("merge_result", {}).get("mergeActions") or []
                )
                if observation is not None:
                    for index, delta in enumerate(observation.task_deltas):
                        if index >= len(merge_actions):
                            continue
                        action = merge_actions[index]
                        if action.get("task_id"):
                            batch_work_refs[delta.intent_key] = (
                                f"task:{action['task_id']}"
                            )
                        elif action.get("candidate_id"):
                            batch_work_refs[delta.intent_key] = (
                                f"candidate:{action['candidate_id']}"
                            )
                projected.append({
                    "messageId": item.message.id,
                    "sequence": (item.message.metadata or {}).get("sequence"),
                    "intentKeys": (
                        observation.event_intent_keys if observation else []
                    ),
                    "before": before_message,
                    "analysis": analysis,
                    "after": self.snapshot(),
                })
        except Exception:
            self.store.restore(before)
            self.set_group_members(self.group_members)
            raise
        return {
            "schemaVersion": "2.0",
            "batchId": stable_batch_id,
            "analysisMode": "micro_batch_v65",
            "batchSize": len(messages),
            "model": batch.shared_meta,
            "items": projected,
            "snapshot": self.snapshot(),
        }

    async def _apply_item(
        self,
        item: PipelineItemV65,
        *,
        batch_work_refs: dict[str, str],
    ) -> dict[str, Any]:
        return await self.action_orchestrator.apply(
            item,
            batch_work_refs=batch_work_refs,
            group_members=self.group_members,
            formation_policy=self.task_formation_policy,
            model=self.selected_model,
        )

    def snapshot(self) -> dict[str, Any]:
        snapshot = self.store.snapshot()
        config = self.get_model_config()
        snapshot["modelConfig"] = config
        snapshot["model_config"] = config
        return snapshot

    def get_model_config(self) -> dict[str, Any]:
        return model_config_view(
            selected_model=self.selected_model,
            available_models=self.available_models,
            formation_policy=self.task_formation_policy,
        )

    def set_model(self, model: str) -> dict[str, Any]:
        normalized = str(model or "").strip()
        if not normalized:
            raise ValueError("model_required")
        if normalized not in self.available_models:
            raise ValueError("model_not_available")
        if not is_model_accessible(normalized):
            raise ValueError("model_access_denied")
        self.selected_model = normalized
        return self.get_model_config()

    def finalize_projected_batch(self, _items: list[dict[str, Any]]) -> None:
        return None

# Import compatibility only; both names instantiate the V6.5 implementation.
GMAgentEngineV6 = GMAgentEngineV65

__all__ = ["GMAgentEngineV65", "GMAgentEngineV6"]
