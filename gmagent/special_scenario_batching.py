"""Rule-only preflight for IM hosts that micro-batch generic intent messages."""

from __future__ import annotations

from typing import Any

from .group_formation.feedback import parse_feedback_patch
from .group_formation.intent import detect_group_formation_intent
from .group_formation.llm_interpreter import is_llm_group_formation_candidate
from .integration_schema import IMMessageEvent
from .scenarios.status_collection_trigger import (
    STATUS_SCENARIO_TYPES,
    detect_status_trigger,
)


class SpecialScenarioBatchPreflight:
    """Keep possible special scenarios out of a host's generic intent batch.

    The old mainline processes IM messages serially and does not need this
    helper itself. Hosts with a separate durable batching worker should call
    ``batch_ineligibility_reason`` before invoking their generic batch model.
    No LLM or state mutation occurs here.
    """

    def __init__(self, core: Any) -> None:
        self.core = core

    @staticmethod
    def batch_ineligibility_reason(
        events: list[IMMessageEvent],
    ) -> str | None:
        if any(
            event.sender.actor_type == "human"
            and not event.content.attachments
            and (
                detect_group_formation_intent(event.content.text).matched
                or is_llm_group_formation_candidate(event.content.text)
            )
            for event in events
        ):
            return "group_formation_requires_strict_serial"
        if any(
            event.sender.actor_type == "human"
            and not event.content.attachments
            and any(
                detect_status_trigger(event.content.text, scenario_type).matched
                for scenario_type in STATUS_SCENARIO_TYPES
            )
            for event in events
        ):
            return "special_scenario_requires_strict_serial"
        return None

    def group_formation_followup_batch_reason(
        self,
        events: list[IMMessageEvent],
        *,
        origin_group_key: str,
    ) -> str | None:
        for event in events:
            if event.sender.actor_type != "human" or event.content.attachments:
                continue
            text = event.content.text.strip()
            include_inactive = any(
                marker in text
                for marker in ("恢复", "继续推荐", "接着选", "重新开始")
            )
            session = self.core.group_formation_service.find_session_for_message(
                origin_group_key=origin_group_key,
                requester_id=event.sender.id,
                reply_to_message_id=event.content.reply_to_message_id,
                include_inactive=include_inactive,
            )
            if session is None:
                continue
            patch = parse_feedback_patch(
                text,
                current=session.current_recommendation,
                recommendation_revision=session.recommendation_revision,
            )
            if not patch.ambiguous_references or event.content.reply_to_message_id:
                return "group_formation_requires_strict_serial"
        return None


__all__ = ["SpecialScenarioBatchPreflight"]
