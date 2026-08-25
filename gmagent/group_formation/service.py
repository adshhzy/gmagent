from __future__ import annotations

import os
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from .brief import build_group_brief
from .directory import AgentDirectory, IMContextAgentDirectory, JsonAgentDirectory
from .feedback import apply_feedback_patch, parse_feedback_patch
from .intent import GroupFormationIntent, detect_group_formation_intent
from .llm_interpreter import (
    GroupFormationLLMInterpreter,
    LLMGroupFormationAnalysis,
    enrich_brief_with_llm,
    feedback_patch_from_llm,
    is_llm_group_formation_candidate,
    mark_llm_fallback,
    merge_feedback_patches,
)
from .recommender import recommend_teams
from .schema import (
    FormationFeedbackPatch,
    FormationInterpretationTrace,
    FormationRecommendationSnapshot,
    GroupBrief,
    GroupFormationFeedbackRequest,
    GroupFormationMutationRequest,
    GroupFormationSelectionRequest,
    GroupFormationSession,
    GroupFormationSessionCreateRequest,
    GroupFormationSessionEnvelope,
    GroupRecommendationRequest,
    GroupRecommendationResponse,
)
from ..integration_store import FormationRevisionConflictError
from ..storage import IntegrationStorage


ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_DIRECTORY_PATH = ROOT / "agent_directory" / "agents.json"


_STATE_ONLY_FEEDBACK_OPERATIONS = {
    "cancel_session",
    "restore_session",
    "restore_previous_recommendation",
    "select_recommendation",
}
_DETERMINISTIC_FEEDBACK_OPERATIONS = {
    "set_min_agents",
    "set_max_agents",
    "set_max_recommendations",
    "next_recommendation_page",
    "set_max_cost",
    "set_network_access",
    "set_data_classification",
    "set_optimization_preference",
    "exclude_agent",
    "require_agent",
    "add_required_capability",
    "remove_required_capability",
    "exclude_capability",
    *_STATE_ONLY_FEEDBACK_OPERATIONS,
}


class GroupFormationService:
    def __init__(
        self,
        directory: AgentDirectory,
        store: IntegrationStorage | None = None,
        language_interpreter: GroupFormationLLMInterpreter | None = None,
    ) -> None:
        self.directory = directory
        self.store = store
        self.language_interpreter = language_interpreter

    def bind_store(self, store: IntegrationStorage) -> None:
        if self.store is not None and self.store is not store:
            raise ValueError("Group Formation service is already bound to a store")
        self.store = store

    def detect_intent(self, text: str) -> GroupFormationIntent:
        return detect_group_formation_intent(text)

    def is_llm_candidate(self, text: str) -> bool:
        return is_llm_group_formation_candidate(text)

    def recommend(
        self,
        request: GroupRecommendationRequest | dict[str, Any],
    ) -> GroupRecommendationResponse:
        normalized = (
            request
            if isinstance(request, GroupRecommendationRequest)
            else GroupRecommendationRequest.model_validate(request)
        )
        detected = self.detect_intent(normalized.purpose)
        if detected.matched and detected.purpose != normalized.purpose:
            normalized = normalized.model_copy(update={"purpose": detected.purpose})
        brief = build_group_brief(normalized)
        return self.recommend_brief(
            brief,
            tenant_id=normalized.tenant_id,
            platform=normalized.platform,
            requester_id=normalized.requester_id,
            requester_permissions=normalized.requester_permissions,
            max_recommendations=normalized.max_recommendations,
        )

    async def recommend_async(
        self,
        request: GroupRecommendationRequest | dict[str, Any],
        *,
        force_mock: bool = False,
    ) -> GroupRecommendationResponse:
        normalized = (
            request
            if isinstance(request, GroupRecommendationRequest)
            else GroupRecommendationRequest.model_validate(request)
        )
        response, _, _ = await self._prepare_enhanced_recommendation(
            normalized,
            force_mock=force_mock,
            explicit_api_request=True,
        )
        return response

    def recommend_brief(
        self,
        brief: GroupBrief,
        *,
        tenant_id: str,
        platform: str,
        requester_id: str,
        requester_permissions: list[str],
        max_recommendations: int | None = None,
    ) -> GroupRecommendationResponse:
        recommendation_count = (
            brief.max_recommendations
            if max_recommendations is None
            else max_recommendations
        )
        if recommendation_count != brief.max_recommendations:
            brief = brief.model_copy(
                update={"max_recommendations": recommendation_count},
            )
        snapshot = self.directory.snapshot()
        result = recommend_teams(
            brief,
            snapshot,
            tenant_id=tenant_id,
            platform=platform,
            requester_id=requester_id,
            requester_permissions=requester_permissions,
            max_recommendations=recommendation_count,
            recommendation_page=brief.recommendation_page,
        )
        if not result.recommendations and result.filter_summary.eligible_agents == 0:
            status = "no_eligible_agents"
        elif (
            not result.recommendations
            or all(item.missing_required_capabilities for item in result.recommendations)
        ):
            status = "insufficient_coverage"
        else:
            status = "recommended"
        return GroupRecommendationResponse(
            status=status,
            brief=brief,
            directory_snapshot_version=snapshot.version,
            recommendations=result.recommendations,
            filter_summary=result.filter_summary,
            capability_gaps=result.capability_gaps,
            generated_at=datetime.now(UTC).isoformat(),
        )

    def create_session(
        self,
        request: GroupFormationSessionCreateRequest | dict[str, Any],
    ) -> GroupFormationSession:
        normalized = (
            request
            if isinstance(request, GroupFormationSessionCreateRequest)
            else GroupFormationSessionCreateRequest.model_validate(request)
        )
        response = self.recommend(normalized)
        return self._create_session_from_response(normalized, response)

    async def create_session_async(
        self,
        request: GroupFormationSessionCreateRequest | dict[str, Any],
        *,
        force_mock: bool = False,
        require_detected_intent: bool = False,
    ) -> GroupFormationSession | None:
        prepared = await self.prepare_session_async(
            request,
            force_mock=force_mock,
            require_detected_intent=require_detected_intent,
        )
        if prepared is None:
            return None
        normalized, response = prepared
        return self.create_prepared_session(normalized, response)

    async def prepare_session_async(
        self,
        request: GroupFormationSessionCreateRequest | dict[str, Any],
        *,
        force_mock: bool = False,
        require_detected_intent: bool = False,
    ) -> tuple[GroupFormationSessionCreateRequest, GroupRecommendationResponse] | None:
        """Perform semantic preparation without creating durable session state.

        The pre-intent special-scenario gateway uses this as its only LLM pass
        for weak candidates.  The winning module can then persist the prepared
        response without repeating the same catalog-heavy prompt.
        """
        normalized = (
            request
            if isinstance(request, GroupFormationSessionCreateRequest)
            else GroupFormationSessionCreateRequest.model_validate(request)
        )
        response, detected, analysis = await self._prepare_enhanced_recommendation(
            normalized,
            force_mock=force_mock,
            explicit_api_request=not require_detected_intent,
        )
        llm_matched = bool(
            analysis is not None
            and analysis.decision == "start_group_formation"
            and analysis.confidence >= self._llm_minimum_confidence
        )
        if require_detected_intent and not detected.matched and not llm_matched:
            return None
        return normalized, response

    def create_prepared_session(
        self,
        request: GroupFormationSessionCreateRequest,
        response: GroupRecommendationResponse,
    ) -> GroupFormationSession:
        """Persist a previously prepared recommendation exactly once."""

        return self._create_session_from_response(request, response)

    def _create_session_from_response(
        self,
        normalized: GroupFormationSessionCreateRequest,
        response: GroupRecommendationResponse,
    ) -> GroupFormationSession:
        store = self._require_store()
        now = datetime.now(UTC)
        session_id = f"gfs_{uuid.uuid4().hex}"
        session = GroupFormationSession(
            id=session_id,
            tenant_id=normalized.tenant_id,
            platform=normalized.platform,
            origin_group_key=normalized.origin_group_key,
            requester_id=normalized.requester_id,
            requester_permissions=normalized.requester_permissions,
            source_message_id=normalized.source_message_id,
            status="awaiting_selection",
            revision=1,
            recommendation_revision=1,
            raw_purpose=normalized.purpose,
            brief=response.brief,
            current_recommendation=response,
            expires_at=(now + timedelta(hours=normalized.expires_in_hours)).isoformat(),
            created_at=now.isoformat(),
            updated_at=now.isoformat(),
        )
        persisted = store.create_formation_session(
            self._session_record(session),
            self._recommendation_record(session),
            self._event_record(
                session,
                event_type="session_created",
                actor_id=normalized.requester_id,
                source_message_id=normalized.source_message_id,
                payload={"rawPurpose": normalized.purpose},
            ),
        )
        if persisted.get("requester_id") != normalized.requester_id:
            raise FormationAuthorizationError(normalized.requester_id)
        return GroupFormationSession.model_validate(persisted)

    async def _prepare_enhanced_recommendation(
        self,
        normalized: GroupRecommendationRequest,
        *,
        force_mock: bool,
        explicit_api_request: bool,
    ) -> tuple[
        GroupRecommendationResponse,
        GroupFormationIntent,
        LLMGroupFormationAnalysis | None,
    ]:
        raw_purpose = normalized.purpose
        detected = self.detect_intent(raw_purpose)
        brief_request = normalized
        if detected.matched and detected.purpose != raw_purpose:
            brief_request = normalized.model_copy(
                update={"purpose": detected.purpose},
            )
        brief = build_group_brief(brief_request)
        analysis: LLMGroupFormationAnalysis | None = None
        interpreter = self.language_interpreter
        if interpreter is not None:
            snapshot = self.directory.snapshot()
            try:
                analysis, meta = await interpreter.interpret_request(
                    text=raw_purpose,
                    baseline=brief,
                    snapshot=snapshot,
                    explicit_api_request=explicit_api_request,
                    force_mock=force_mock,
                )
                if (
                    explicit_api_request
                    or detected.matched
                    or analysis.decision == "start_group_formation"
                ):
                    brief = enrich_brief_with_llm(
                        brief,
                        analysis,
                        meta,
                        snapshot,
                    )
                    brief = self._restore_explicit_request_constraints(
                        brief,
                        normalized,
                    )
            except Exception as exc:
                brief = mark_llm_fallback(brief, exc)
        recommendation_count = (
            normalized.max_recommendations
            if "max_recommendations" in normalized.model_fields_set
            else brief.max_recommendations
        )
        response = self.recommend_brief(
            brief,
            tenant_id=normalized.tenant_id,
            platform=normalized.platform,
            requester_id=normalized.requester_id,
            requester_permissions=normalized.requester_permissions,
            max_recommendations=recommendation_count,
        )
        return response, detected, analysis

    @staticmethod
    def _restore_explicit_request_constraints(
        brief: GroupBrief,
        request: GroupRecommendationRequest,
    ) -> GroupBrief:
        overrides = request.constraint_overrides
        if overrides is None or not overrides.model_fields_set:
            return brief
        result = brief.model_copy(deep=True)
        constraints = result.constraints.model_copy(deep=True)
        for field_name in overrides.model_fields_set:
            setattr(constraints, field_name, getattr(overrides, field_name))
        if constraints.min_agents > constraints.max_agents:
            constraints.min_agents = constraints.max_agents
        result.constraints = constraints
        return result

    def get_session(
        self,
        session_id: str,
        *,
        include_history: bool = False,
    ) -> GroupFormationSession | GroupFormationSessionEnvelope:
        session = self._load_session(session_id)
        session = self._expire_if_needed(session)
        if not include_history:
            return session
        store = self._require_store()
        return GroupFormationSessionEnvelope(
            session=session,
            events=store.list_formation_events(session_id),
            recommendation_history=[
                FormationRecommendationSnapshot.model_validate(item)
                for item in store.list_formation_recommendations(session_id)
            ],
        )

    def find_session_for_message(
        self,
        *,
        origin_group_key: str,
        requester_id: str,
        reply_to_message_id: str | None = None,
        include_inactive: bool = False,
    ) -> GroupFormationSession | None:
        """Resolve an exact replied-to session or the sole active session.

        A supplied reply target is authoritative: when it does not belong to a
        formation session, the lookup must not fall back to an unrelated active
        session in the same group.
        """
        record = self._require_store().find_active_formation_session(
            origin_group_key=origin_group_key,
            requester_id=requester_id,
            reply_to_message_id=reply_to_message_id,
            include_inactive=include_inactive,
        )
        if record is None:
            return None
        return self._expire_if_needed(GroupFormationSession.model_validate(record))

    def apply_feedback(
        self,
        session_id: str,
        request: GroupFormationFeedbackRequest | dict[str, Any],
        *,
        patch_override: FormationFeedbackPatch | None = None,
        brief_override: GroupBrief | None = None,
    ) -> GroupFormationSession:
        normalized = (
            request
            if isinstance(request, GroupFormationFeedbackRequest)
            else GroupFormationFeedbackRequest.model_validate(request)
        )
        existing = self._find_event_result(
            session_id,
            normalized.source_message_id,
            actor_id=normalized.actor_id,
        )
        if existing is not None:
            return existing
        session = self._load_for_mutation(
            session_id,
            expected_revision=normalized.expected_revision,
            actor_id=normalized.actor_id,
            allow_inactive=True,
            allow_expired=True,
        )
        patch = patch_override or parse_feedback_patch(
            normalized.text,
            current=session.current_recommendation,
            recommendation_revision=session.recommendation_revision,
        )
        if patch.ambiguous_references:
            raise FormationFeedbackAmbiguousError(
                patch.ambiguous_references,
                patch,
            )
        operation_types = {item.operation for item in patch.operations}
        if "cancel_session" in operation_types:
            return self.cancel_session(
                session_id,
                GroupFormationMutationRequest(
                    expected_revision=normalized.expected_revision,
                    actor_id=normalized.actor_id,
                    reason=normalized.text,
                    source_message_id=normalized.source_message_id,
                ),
                patch=patch,
            )
        if "restore_session" in operation_types:
            return self.restore_session(
                session_id,
                GroupFormationMutationRequest(
                    expected_revision=normalized.expected_revision,
                    actor_id=normalized.actor_id,
                    reason=normalized.text,
                    source_message_id=normalized.source_message_id,
                ),
                patch=patch,
            )
        if not session.is_active or session.is_expired_at():
            session = self._expire_if_needed(session)
            raise FormationStateError(session.status, "mutate")
        select = next(
            (
                item
                for item in patch.operations
                if item.operation == "select_recommendation"
            ),
            None,
        )
        if select is not None:
            return self.select_recommendation(
                session_id,
                GroupFormationSelectionRequest(
                    expected_revision=normalized.expected_revision,
                    recommendation_id=str(select.value),
                    actor_id=normalized.actor_id,
                    source_message_id=normalized.source_message_id,
                ),
                patch=patch,
            )
        if "restore_previous_recommendation" in operation_types:
            return self._restore_previous_recommendation(
                session,
                actor_id=normalized.actor_id,
                source_message_id=normalized.source_message_id,
                patch=patch,
            )
        brief = brief_override or apply_feedback_patch(session.brief, patch)
        response = self.recommend_brief(
            brief,
            tenant_id=session.tenant_id,
            platform=session.platform,
            requester_id=session.requester_id,
            requester_permissions=session.requester_permissions,
        )
        return self._persist_recommendation_update(
            session,
            response=response,
            patch=patch,
            event_type="feedback_applied",
            actor_id=normalized.actor_id,
            source_message_id=normalized.source_message_id,
            payload={"text": normalized.text},
        )

    async def apply_feedback_async(
        self,
        session_id: str,
        request: GroupFormationFeedbackRequest | dict[str, Any],
        *,
        force_mock: bool = False,
    ) -> GroupFormationSession:
        normalized = (
            request
            if isinstance(request, GroupFormationFeedbackRequest)
            else GroupFormationFeedbackRequest.model_validate(request)
        )
        existing = self._find_event_result(
            session_id,
            normalized.source_message_id,
            actor_id=normalized.actor_id,
        )
        if existing is not None:
            return existing
        session = self._load_for_mutation(
            session_id,
            expected_revision=normalized.expected_revision,
            actor_id=normalized.actor_id,
            allow_inactive=True,
            allow_expired=True,
        )
        deterministic_patch = parse_feedback_patch(
            normalized.text,
            current=session.current_recommendation,
            recommendation_revision=session.recommendation_revision,
        )
        deterministic_operations = {
            item.operation for item in deterministic_patch.operations
        }
        if (
            not deterministic_patch.ambiguous_references
            and deterministic_operations
            and deterministic_operations <= _DETERMINISTIC_FEEDBACK_OPERATIONS
        ):
            if deterministic_operations & _STATE_ONLY_FEEDBACK_OPERATIONS:
                return self.apply_feedback(
                    session_id,
                    normalized,
                    patch_override=deterministic_patch,
                )
            brief_override = apply_feedback_patch(
                session.brief,
                deterministic_patch,
            )
            brief_override.interpretation_trace = FormationInterpretationTrace(
                mode="deterministic",
                llm_called=False,
                rationale=["deterministic_feedback_fast_path"],
            )
            return self.apply_feedback(
                session_id,
                normalized,
                patch_override=deterministic_patch,
                brief_override=brief_override,
            )
        patch = deterministic_patch
        analysis: LLMGroupFormationAnalysis | None = None
        fallback_error: BaseException | None = None
        snapshot = self.directory.snapshot()
        interpreter = self.language_interpreter
        if interpreter is not None:
            try:
                analysis, meta = await interpreter.interpret_feedback(
                    text=normalized.text,
                    current=session.current_recommendation,
                    snapshot=snapshot,
                    force_mock=force_mock,
                )
                if (
                    analysis.decision == "active_session_feedback"
                    and analysis.confidence >= self._llm_minimum_confidence
                ):
                    llm_patch = feedback_patch_from_llm(
                        analysis,
                        current=session.current_recommendation,
                        recommendation_revision=session.recommendation_revision,
                        snapshot=snapshot,
                    )
                    patch = merge_feedback_patches(
                        deterministic_patch,
                        llm_patch,
                        original_text=normalized.text,
                    )
            except Exception as exc:
                fallback_error = exc

        operation_types = {item.operation for item in patch.operations}
        state_only = bool(operation_types & _STATE_ONLY_FEEDBACK_OPERATIONS)
        brief_override: GroupBrief | None = None
        if not state_only and not patch.ambiguous_references:
            brief_override = apply_feedback_patch(session.brief, patch)
            if analysis is not None:
                brief_override = enrich_brief_with_llm(
                    brief_override,
                    analysis,
                    meta,
                    snapshot,
                )
            elif fallback_error is not None:
                brief_override = mark_llm_fallback(
                    brief_override,
                    fallback_error,
                )
        return self.apply_feedback(
            session_id,
            normalized,
            patch_override=patch,
            brief_override=brief_override,
        )

    @property
    def _llm_minimum_confidence(self) -> float:
        if self.language_interpreter is None:
            return 1
        return self.language_interpreter.minimum_confidence

    def select_recommendation(
        self,
        session_id: str,
        request: GroupFormationSelectionRequest | dict[str, Any],
        *,
        patch: FormationFeedbackPatch | None = None,
    ) -> GroupFormationSession:
        normalized = (
            request
            if isinstance(request, GroupFormationSelectionRequest)
            else GroupFormationSelectionRequest.model_validate(request)
        )
        existing = self._find_event_result(
            session_id,
            normalized.source_message_id,
            actor_id=normalized.actor_id,
        )
        if existing is not None:
            return existing
        session = self._load_for_mutation(
            session_id,
            expected_revision=normalized.expected_revision,
            actor_id=normalized.actor_id,
        )
        if session.status not in {"awaiting_selection", "selected"}:
            raise FormationStateError(session.status, "select")
        recommendation = next(
            (
                item
                for item in session.current_recommendation.recommendations
                if item.id == normalized.recommendation_id
            ),
            None,
        )
        if recommendation is None:
            raise FormationSelectionError("recommendation_not_in_current_revision")
        recommended_ids = [item.agent_id for item in recommendation.agents]
        selected_ids = normalized.selected_agent_ids or recommended_ids
        if set(selected_ids) != set(recommended_ids):
            raise FormationSelectionError("selected_agents_must_match_recommendation")
        if recommendation.missing_required_capabilities:
            raise FormationSelectionError("recommendation_has_capability_gaps")
        updated = session.model_copy(deep=True)
        updated.revision += 1
        updated.status = "selected"
        updated.selected_recommendation_id = recommendation.id
        updated.selected_agent_ids = selected_ids
        updated.last_feedback_patch = patch
        updated.updated_at = datetime.now(UTC).isoformat()
        persisted = self._require_store().update_formation_session(
            session=self._session_record(updated),
            expected_revision=normalized.expected_revision,
            event=self._event_record(
                updated,
                event_type="recommendation_selected",
                actor_id=normalized.actor_id,
                source_message_id=normalized.source_message_id,
                payload={
                    "recommendationId": recommendation.id,
                    "selectedAgentIds": selected_ids,
                },
            ),
        )
        return GroupFormationSession.model_validate(persisted)

    def cancel_session(
        self,
        session_id: str,
        request: GroupFormationMutationRequest | dict[str, Any],
        *,
        patch: FormationFeedbackPatch | None = None,
    ) -> GroupFormationSession:
        normalized = (
            request
            if isinstance(request, GroupFormationMutationRequest)
            else GroupFormationMutationRequest.model_validate(request)
        )
        existing = self._find_event_result(
            session_id,
            normalized.source_message_id,
            actor_id=normalized.actor_id,
        )
        if existing is not None:
            return existing
        session = self._load_for_mutation(
            session_id,
            expected_revision=normalized.expected_revision,
            actor_id=normalized.actor_id,
            allow_inactive=True,
        )
        if session.status not in {"awaiting_selection", "selected"}:
            raise FormationStateError(session.status, "cancel")
        updated = session.model_copy(deep=True)
        updated.revision += 1
        updated.status = "cancelled"
        updated.last_feedback_patch = patch
        updated.updated_at = datetime.now(UTC).isoformat()
        return self._write_state_mutation(
            session,
            updated,
            event_type="session_cancelled",
            actor_id=normalized.actor_id,
            source_message_id=normalized.source_message_id,
            payload={"reason": normalized.reason},
        )

    def restore_session(
        self,
        session_id: str,
        request: GroupFormationMutationRequest | dict[str, Any],
        *,
        patch: FormationFeedbackPatch | None = None,
    ) -> GroupFormationSession:
        normalized = (
            request
            if isinstance(request, GroupFormationMutationRequest)
            else GroupFormationMutationRequest.model_validate(request)
        )
        existing = self._find_event_result(
            session_id,
            normalized.source_message_id,
            actor_id=normalized.actor_id,
        )
        if existing is not None:
            return existing
        session = self._load_for_mutation(
            session_id,
            expected_revision=normalized.expected_revision,
            actor_id=normalized.actor_id,
            allow_inactive=True,
            allow_expired=True,
        )
        if (
            session.status not in {"cancelled", "expired"}
            and not session.is_expired_at()
        ):
            raise FormationStateError(session.status, "restore")
        now = datetime.now(UTC)
        updated = session.model_copy(deep=True)
        updated.revision += 1
        updated.status = "awaiting_selection"
        updated.selected_recommendation_id = None
        updated.selected_agent_ids = []
        updated.last_feedback_patch = patch
        updated.expires_at = (now + timedelta(hours=24)).isoformat()
        updated.updated_at = now.isoformat()
        return self._write_state_mutation(
            session,
            updated,
            event_type="session_restored",
            actor_id=normalized.actor_id,
            source_message_id=normalized.source_message_id,
            payload={"reason": normalized.reason},
        )

    def _restore_previous_recommendation(
        self,
        session: GroupFormationSession,
        *,
        actor_id: str,
        source_message_id: str | None,
        patch: FormationFeedbackPatch,
    ) -> GroupFormationSession:
        previous_revision = session.recommendation_revision - 1
        if previous_revision < 1:
            raise FormationStateError(session.status, "no_previous_recommendation")
        record = self._require_store().get_formation_recommendation(
            session.id,
            previous_revision,
        )
        if record is None:
            raise FormationStateError(session.status, "previous_recommendation_missing")
        prior = GroupRecommendationResponse.model_validate(record["response"])
        prior.generated_at = datetime.now(UTC).isoformat()
        return self._persist_recommendation_update(
            session,
            response=prior,
            patch=patch,
            event_type="previous_recommendation_restored",
            actor_id=actor_id,
            source_message_id=source_message_id,
            payload={"restoredFromRecommendationRevision": previous_revision},
        )

    def _persist_recommendation_update(
        self,
        session: GroupFormationSession,
        *,
        response: GroupRecommendationResponse,
        patch: FormationFeedbackPatch,
        event_type: str,
        actor_id: str,
        source_message_id: str | None,
        payload: dict[str, Any],
    ) -> GroupFormationSession:
        updated = session.model_copy(deep=True)
        updated.revision += 1
        updated.recommendation_revision += 1
        updated.status = "awaiting_selection"
        updated.brief = response.brief
        updated.current_recommendation = response
        updated.selected_recommendation_id = None
        updated.selected_agent_ids = []
        updated.last_feedback_patch = patch
        updated.updated_at = datetime.now(UTC).isoformat()
        persisted = self._require_store().update_formation_session(
            session=self._session_record(updated),
            expected_revision=session.revision,
            recommendation=self._recommendation_record(updated),
            event=self._event_record(
                updated,
                event_type=event_type,
                actor_id=actor_id,
                source_message_id=source_message_id,
                payload={**payload, "patch": patch.model_dump(by_alias=True)},
            ),
        )
        return GroupFormationSession.model_validate(persisted)

    def _write_state_mutation(
        self,
        prior: GroupFormationSession,
        updated: GroupFormationSession,
        *,
        event_type: str,
        actor_id: str,
        source_message_id: str | None,
        payload: dict[str, Any],
    ) -> GroupFormationSession:
        persisted = self._require_store().update_formation_session(
            session=self._session_record(updated),
            expected_revision=prior.revision,
            event=self._event_record(
                updated,
                event_type=event_type,
                actor_id=actor_id,
                source_message_id=source_message_id,
                payload=payload,
            ),
        )
        return GroupFormationSession.model_validate(persisted)

    def _load_for_mutation(
        self,
        session_id: str,
        *,
        expected_revision: int,
        actor_id: str,
        allow_inactive: bool = False,
        allow_expired: bool = False,
    ) -> GroupFormationSession:
        session = self._load_session(session_id)
        if actor_id != session.requester_id:
            raise FormationAuthorizationError(actor_id)
        if session.revision != expected_revision:
            raise FormationRevisionConflictError(
                session.id,
                expected_revision,
                session.revision,
            )
        if session.is_expired_at() and session.status != "expired":
            if not allow_expired:
                session = self._expire_if_needed(session)
                raise FormationStateError(session.status, "mutate")
        if not allow_inactive and not session.is_active:
            raise FormationStateError(session.status, "mutate")
        return session

    def _expire_if_needed(
        self,
        session: GroupFormationSession,
    ) -> GroupFormationSession:
        if not session.is_active or not session.is_expired_at():
            return session
        updated = session.model_copy(deep=True)
        updated.revision += 1
        updated.status = "expired"
        updated.updated_at = datetime.now(UTC).isoformat()
        try:
            return self._write_state_mutation(
                session,
                updated,
                event_type="session_expired",
                actor_id="system",
                source_message_id=None,
                payload={},
            )
        except FormationRevisionConflictError:
            return self._load_session(session.id)

    def _load_session(self, session_id: str) -> GroupFormationSession:
        record = self._require_store().load_formation_session(session_id)
        if record is None:
            raise KeyError(session_id)
        return GroupFormationSession.model_validate(record)

    def _find_event_result(
        self,
        session_id: str,
        source_message_id: str | None,
        *,
        actor_id: str,
    ) -> GroupFormationSession | None:
        if not source_message_id:
            return None
        session = self._load_session(session_id)
        if actor_id != session.requester_id:
            raise FormationAuthorizationError(actor_id)
        if self._require_store().formation_event_exists(
            session_id,
            source_message_id,
        ):
            return session
        return None

    def _require_store(self) -> IntegrationStorage:
        if self.store is None:
            raise RuntimeError("Group Formation session storage is not configured")
        return self.store

    @staticmethod
    def _session_record(session: GroupFormationSession) -> dict[str, Any]:
        return session.model_dump(
            exclude={
                "schema_version",
                "read_only",
                "create_group_supported",
            }
        )

    @staticmethod
    def _recommendation_record(
        session: GroupFormationSession,
    ) -> dict[str, Any]:
        return {
            "id": f"gfrs_{session.id}_{session.recommendation_revision}",
            "session_id": session.id,
            "session_revision": session.revision,
            "recommendation_revision": session.recommendation_revision,
            "response": session.current_recommendation.model_dump(),
            "created_at": session.updated_at,
        }

    @staticmethod
    def _event_record(
        session: GroupFormationSession,
        *,
        event_type: str,
        actor_id: str,
        source_message_id: str | None,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        return {
            "id": f"gfe_{uuid.uuid4().hex}",
            "session_id": session.id,
            "event_type": event_type,
            "actor_id": actor_id,
            "source_message_id": source_message_id,
            "session_revision": session.revision,
            "payload": payload,
            "created_at": session.updated_at,
        }

    def directory_summary(
        self,
        *,
        tenant_id: str,
        platform: str,
        requester_id: str,
        requester_permissions: list[str] | None = None,
    ) -> dict[str, Any]:
        snapshot = self.directory.snapshot()
        permissions = set(requester_permissions or [])
        visible_agents = [
            agent
            for agent in snapshot.agents
            if agent.visibility != "private"
            and ("*" in agent.tenant_scopes or tenant_id in agent.tenant_scopes)
            and ("*" in agent.platforms or platform in agent.platforms)
            and (
                not agent.allowed_requester_ids
                or requester_id in agent.allowed_requester_ids
            )
            and set(agent.required_permissions).issubset(permissions)
        ]
        return {
            "schemaVersion": "1.0",
            "version": snapshot.version,
            "agentCount": len(visible_agents),
            "agents": [
                {
                    "id": agent.id,
                    "version": agent.version,
                    "displayName": agent.display_name,
                    "description": agent.description,
                    "roles": agent.roles,
                    "status": agent.status,
                    "capabilities": [
                        capability.model_dump(by_alias=True)
                        for capability in agent.capabilities
                    ],
                    "estimatedCostPerRun": agent.pricing.estimated_cost_per_run,
                    "currency": agent.pricing.currency,
                }
                for agent in visible_agents
            ],
        }

    @staticmethod
    def render_message(response: GroupRecommendationResponse) -> str:
        if not response.recommendations:
            gaps = "、".join(response.capability_gaps) or "所需能力"
            return f"我已识别到组建 Agent 团队的需求，但当前目录中没有可用组合，能力缺口：{gaps}。"
        lines = [
            f"我理解这次协作目标是：{response.brief.goal}",
            "当前仅生成并保存组队方案，不会自动创建群或邀请成员。",
        ]
        label_names = {
            "compact": "精简",
            "balanced": "均衡",
            "enhanced": "增强",
            "alternative": "备选",
            "partial": "部分覆盖",
        }
        for index, team in enumerate(response.recommendations, start=1):
            members = "、".join(item.display_name for item in team.agents)
            gaps = (
                f"；缺口：{'、'.join(team.missing_required_capabilities)}"
                if team.missing_required_capabilities
                else ""
            )
            lines.append(
                f"{index}. {label_names[team.label]}方案：{members}。"
                f"必需能力覆盖 {team.required_coverage:.0%}，预计成本 "
                f"{team.estimated_cost:g} {team.currency}{gaps}"
            )
        return "\n".join(lines)

    @classmethod
    def render_session_message(cls, session: GroupFormationSession) -> str:
        if session.status == "selected":
            names = []
            for team in session.current_recommendation.recommendations:
                if team.id == session.selected_recommendation_id:
                    names = [item.display_name for item in team.agents]
                    break
            return (
                f"已选择方案：{'、'.join(names)}。回复“确认建群”会生成审批计划，"
                "通过安全检查后由建群适配器执行；也可以继续调整或说“取消”。"
            )
        if session.status == "cancelled":
            return "已取消这次 Agent 组队会话。回复“恢复”可以继续选择。"
        if session.status == "expired":
            return "这次 Agent 组队会话已过期。回复“恢复”可重新开启 24 小时。"
        base = cls.render_message(session.current_recommendation)
        return (
            f"{base}\n会话 {session.id} · 版本 {session.revision}。"
            "可以说“再给我更多方案”“加入更多 Agent”“换一批”、"
            "“最多两个”“不要联网”或“选第二个方案”。"
        )


class FormationFeedbackAmbiguousError(ValueError):
    def __init__(
        self,
        references: list[str],
        patch: FormationFeedbackPatch,
    ) -> None:
        super().__init__("group_formation_feedback_ambiguous")
        self.references = references
        self.patch = patch


class FormationAuthorizationError(PermissionError):
    pass


class FormationStateError(ValueError):
    def __init__(self, status: str, operation: str) -> None:
        super().__init__(f"group_formation_invalid_state:{status}:{operation}")
        self.status = status
        self.operation = operation


class FormationSelectionError(ValueError):
    pass


def create_default_group_formation_service(
    store: IntegrationStorage | None = None,
) -> GroupFormationService:
    path = Path(os.getenv("GM_AGENT_DIRECTORY_PATH", str(DEFAULT_DIRECTORY_PATH)))
    return GroupFormationService(
        IMContextAgentDirectory(JsonAgentDirectory(path)),
        store=store,
        language_interpreter=GroupFormationLLMInterpreter(),
    )
