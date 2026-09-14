from __future__ import annotations

import os
import re
import time
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Any

from .brief import build_group_brief
from .directory import AgentDirectory, JsonAgentDirectory
from .feedback import (apply_feedback_patch, feedback_has_complete_rule_coverage,
                       parse_feedback_patch, selection_reference_issue, capability_reference_ids,
                       explicit_member_count_operations, explicit_recommendation_count_operations)
from .feedback_diagnostics import sanitize_feedback_reason, source_rejection_reason
from .intent import GroupFormationIntent, detect_group_formation_intent
from .preparation_errors import preparation_failure
from ..openai_compatible_chat import OpenAICompatibleAPIError
from .llm_interpreter import (
    GroupFormationLLMInterpreter,
    LLMGroupFormationAnalysis,
    adapt_protocol_analysis,
    enrich_brief_with_llm,
    feedback_patch_from_llm,
    is_llm_group_formation_candidate,
    mark_llm_fallback,
    merge_feedback_patches,
)
from .recommender import agent_hard_filter_reason, recommend_teams
from .protocol import (ScalarChange, ListChange, RelativeCostChange, RelativeCostOffsetChange,
                       FeedbackAnalysisV2, change_matches_full_source,
                       change_source_clauses, non_authorizing_change_text, source_clauses,
                       message_authorization_block_reason, validate_cross_field_changes,
                       evaluate_change_authorization, relative_source_currency, relative_source_window)
from .schema import (
    AgentDirectorySnapshot,
    FeedbackOperation,
    FormationFeedbackPatch,
    FormationInterpretationTrace,
    FormationRecommendationSnapshot,
    GroupBrief,
    GroupFormationFeedbackRequest,
    GroupFormationDialogueResponse,
    GroupFormationConstraints,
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
        self._record_initial_constraint_sources(brief, normalized)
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
        preserve_alternatives: bool = False,
    ) -> GroupRecommendationResponse:
        started = time.monotonic()
        brief = brief.model_copy(deep=True)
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
            preserve_alternatives=preserve_alternatives,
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
        brief.interpretation_trace.stage_latency_ms["recommendation"] = int((time.monotonic() - started) * 1000)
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
        started = time.monotonic()
        raw_purpose = normalized.purpose
        detected = self.detect_intent(raw_purpose)
        brief_request = normalized
        if detected.matched and detected.purpose != raw_purpose:
            brief_request = normalized.model_copy(
                update={"purpose": detected.purpose},
            )
        brief = build_group_brief(brief_request)
        self._record_initial_constraint_sources(brief, normalized)
        preparation_ms = int((time.monotonic() - started) * 1000)
        analysis: LLMGroupFormationAnalysis | None = None
        interpreter = self.language_interpreter
        if interpreter is not None and getattr(interpreter, "enabled", True):
            snapshot = self._llm_safe_snapshot(
                self.directory.snapshot(),
                brief=brief,
                tenant_id=normalized.tenant_id,
                platform=normalized.platform,
                requester_id=normalized.requester_id,
                requester_permissions=normalized.requester_permissions,
            )
            try:
                analysis, meta = await interpreter.interpret_request(
                    text=raw_purpose,
                    baseline=brief,
                    snapshot=snapshot,
                    explicit_api_request=explicit_api_request,
                    force_mock=force_mock,
                )
                if analysis.decision != "start_group_formation":
                    raise ValueError("llm_initial_decision_not_start")
                if (
                    explicit_api_request
                    or detected.matched
                    or analysis.decision == "start_group_formation"
                ):
                    explicit_constraints = brief.constraints.model_dump(by_alias=True)
                    explicit_paths = set(brief.constraint_sources)
                    brief = enrich_brief_with_llm(
                        brief,
                        analysis,
                        meta,
                        snapshot,
                    )
                    constraint_values = brief.constraints.model_dump(by_alias=True)
                    for key, value in explicit_constraints.items():
                        if f"constraints.{key}" in explicit_paths:
                            if constraint_values[key] != value:
                                raise ValueError("llm_constraint_conflicts_with_explicit_source")
                    # "At most N" is not "exactly N". A model may propose a
                    # larger minimum to describe its team, but that is not a
                    # user constraint. Verify the lower bound independently.
                    def source_authorizes_bound(field: str, value: int) -> bool:
                        return any(change_matches_full_source(ScalarChange(
                            kind="scalar", field=field, op="set", value=value, evidence=clause,
                        ), raw_purpose) for clause in source_clauses(raw_purpose))
                    upper_bound_declared = ("constraints.maxAgents" in explicit_paths or
                        source_authorizes_bound("constraints.maxAgents", constraint_values["maxAgents"]))
                    if (upper_bound_declared and "constraints.minAgents" not in explicit_paths
                            and constraint_values["minAgents"] != explicit_constraints["minAgents"]
                            and not source_authorizes_bound("constraints.minAgents", constraint_values["minAgents"])):
                        raise ValueError("llm_lower_bound_not_authorized")
                    if constraint_values["minAgents"] > constraint_values["maxAgents"]:
                        raise ValueError("llm_quantity_conflict")
                    brief.constraints = GroupFormationConstraints.model_validate(constraint_values)
                    brief = self._restore_explicit_request_constraints(
                        brief,
                        normalized,
                    )
            except (ValueError, TimeoutError, OpenAICompatibleAPIError) as error:
                # Public clients can distinguish retryable unavailability from
                # invalid proposals without receiving provider/user secrets.
                # No rule-based recommendation substitutes for the proposal.
                raise preparation_failure(error) from error
        recommendation_count = (
            normalized.max_recommendations
            if "max_recommendations" in normalized.model_fields_set
            else brief.max_recommendations
        )
        recommendation_started = time.monotonic()
        response = self.recommend_brief(
            brief,
            tenant_id=normalized.tenant_id,
            platform=normalized.platform,
            requester_id=normalized.requester_id,
            requester_permissions=normalized.requester_permissions,
            max_recommendations=recommendation_count,
        )
        trace = response.brief.interpretation_trace
        trace.total_latency_ms = int((time.monotonic() - started) * 1000)
        trace.stage_latency_ms.update({
            "brief_preparation": preparation_ms,
            "recommendation": int((time.monotonic() - recommendation_started) * 1000),
        })
        return response, detected, analysis

    @staticmethod
    def _record_initial_constraint_sources(brief: GroupBrief, request: GroupRecommendationRequest) -> None:
        defaults = GroupFormationConstraints().model_dump(by_alias=True)
        for key, value in brief.constraints.model_dump(by_alias=True).items():
            if value != defaults[key]:
                brief.constraint_sources[f"constraints.{key}"] = request.purpose[:200]
        if request.constraint_overrides:
            for key in request.constraint_overrides.model_dump(by_alias=True, exclude_unset=True):
                brief.constraint_sources[f"constraints.{key}"] = "explicit_api_override"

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
            raise ValueError("explicit_constraint_conflict")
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
        _preserve_llm_decision: bool = False,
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
        patch = patch_override or self._contextual_feedback_patch(session, normalized.text)
        if self._feedback_reference_issue(session, normalized.text, patch):
            raise FormationFeedbackAmbiguousError([normalized.text], patch, reason_code="selection_invalid_or_stale")
        if self._unbound_member_reference(normalized.text):
            raise FormationFeedbackAmbiguousError([normalized.text], patch, reason_code="unbound_member_reference")
        extracted_counts = [*explicit_member_count_operations(normalized.text),
                            *explicit_recommendation_count_operations(normalized.text)]
        if extracted_counts:
            verified = {(item.path, item.value) for item in self._verified_explicit_count_operations(normalized.text)}
            extracted_paths = {item.path for item in extracted_counts}
            if any(item.path in extracted_paths and (item.path, item.value) not in verified for item in patch.operations):
                raise FormationFeedbackAmbiguousError([normalized.text], patch, reason_code="source_authorization_rejected")
        if self._execution_deferred(normalized.text) or non_authorizing_change_text(normalized.text):
            raise FormationFeedbackAmbiguousError([normalized.text], patch)
        if any(non_authorizing_change_text(clause)
               for item in patch.operations for clause in source_clauses(normalized.text)
               if item.evidence and item.evidence in clause):
            raise FormationFeedbackAmbiguousError([normalized.text], patch)
        if patch.ambiguous_references:
            raise FormationFeedbackAmbiguousError(
                patch.ambiguous_references,
                patch,
            )
        # An explicit lower bound is independent, but an older request to grow
        # the team (or to show an exact-size team) is a replaceable preference.
        # A new upper bound must not become impossible just because that older
        # preference was represented internally as minAgents.
        limits = {"set_min_agents": session.brief.constraints.min_agents,
                  "set_max_agents": session.brief.constraints.max_agents}
        for operation in patch.operations:
            if operation.operation in limits:
                limits[operation.operation] = operation.value
        released_size_preference = False
        restored_minimum_source = "default_after_size_preference_replaced"
        if limits["set_min_agents"] > limits["set_max_agents"]:
            if not _preserve_llm_decision and self._upper_bound_supersedes_size_preference(session, patch, normalized.text):
                limits["set_min_agents"], restored_minimum_source = self._minimum_before_size_preference(session)
                released_size_preference = True
            else:
                raise FormationFeedbackAmbiguousError(
                    [normalized.text], patch, reason_code="conflicting_business_operations",
                )
        if limits["set_min_agents"] > limits["set_max_agents"]:
            raise FormationFeedbackAmbiguousError(
                [normalized.text], patch, reason_code="conflicting_business_operations",
            )
        operation_types = {item.operation for item in patch.operations}
        if (_preserve_llm_decision and operation_types & _STATE_ONLY_FEEDBACK_OPERATIONS
                and len(patch.operations) != 1):
            raise FormationFeedbackAmbiguousError([normalized.text], patch, reason_code="conflicting_business_operations")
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
        if released_size_preference:
            brief = brief.model_copy(deep=True)
            brief.constraints.min_agents = limits["set_min_agents"]
            brief.constraints.max_agents = limits["set_max_agents"]
            brief.constraint_sources["constraints.minAgents"] = restored_minimum_source
            brief.interpretation_trace.rationale = [*brief.interpretation_trace.rationale,
                                                   "new_upper_bound_replaces_size_preference"]
        if (self._has_business_change(session.brief, brief)
                and brief.clarification_questions == session.brief.clarification_questions):
            # Old model suggestions describe an earlier recommendation revision.
            # Keep newly supplied questions, but do not carry stale ones through
            # a successful explicit edit (e.g. a question about the old headcount).
            brief = brief.model_copy(update={"clarification_questions": []})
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
            payload={"text": normalized.text, **({"memberBoundReconciliation": {
                "reason": "new_upper_bound_replaces_size_preference",
                "previousMinimum": session.brief.constraints.min_agents,
                "effectiveMinimum": brief.constraints.min_agents,
                "previousSource": session.brief.constraint_sources.get("constraints.minAgents"),
            }} if released_size_preference else {})},
        )

    @staticmethod
    def _upper_bound_supersedes_size_preference(
        session: GroupFormationSession, patch: FormationFeedbackPatch, text: str,
    ) -> bool:
        """Release only an older size preference, never a separate hard floor.

        This is domain reconciliation after authorization, not permission for
        a model to invent a second edit. Same-turn opposing bounds still fail.
        Existing sessions work using their persisted source evidence.
        """
        if any(item.operation == "set_min_agents" for item in patch.operations):
            return False
        upper = [item for item in patch.operations if item.operation == "set_max_agents"]
        if not upper or len({item.value for item in upper}) != 1:
            return False
        literal_authority = all(change_matches_full_source(ScalarChange(kind="scalar", field="constraints.maxAgents",
                op="set", value=item.value, evidence=item.evidence), text) for item in upper)
        # The existing active-session shorthand "最多两个" deliberately has
        # no Agent noun. It already authorizes maxAgents in the contextual
        # parser; use that same bounded contract, not a looser LLM inference.
        shorthand = re.fullmatch(r"(?:最多|至多|不超过)\s*[一二两三四五六七八\d]+\s*个[。！!]?", text.strip())
        contextual = parse_feedback_patch(text, current=session.current_recommendation,
                                          recommendation_revision=session.recommendation_revision)
        shorthand_authority = bool(shorthand and not contextual.ambiguous_references
            and all(item.operation == "set_max_agents" and item.value == upper[0].value
                    for item in contextual.operations))
        if not literal_authority and not shorthand_authority:
            return False
        # An explicit request to retain the lower bound wins over reconciliation.
        if re.search(r"(?:下限|最少人数|最低人数).{0,12}(?:不变|保留|别改|不改|不动|不要动|别动|维持|照旧|原样)|"
                     r"(?:保留|别改|不改|不动|不要动|别动|维持|保持).{0,8}(?:下限|最少人数|最低人数)", text):
            return False
        source = session.brief.constraint_sources.get("constraints.minAgents", "")
        if source == "explicit_api_override" or re.search(r"下限|至少|最少|不少于|不低于|以上|起步", source):
            return False
        if not source or source in {"default_after_size_preference_replaced",
                                    "structured LLM feedback interpretation", "structured LLM interpretation"}:
            return True  # Legacy inferred/default minimum, not a user floor.
        previous = parse_feedback_patch(source, current=session.current_recommendation,
                                        recommendation_revision=session.recommendation_revision)
        if previous.ambiguous_references:
            return False
        kinds = {item.operation for item in previous.operations}
        if {"set_min_agents", "set_max_agents"} <= kinds:
            bounds = [item.value for item in previous.operations
                      if item.operation in {"set_min_agents", "set_max_agents"}]
            return bool(bounds) and set(bounds) == {session.brief.constraints.min_agents}
        return "set_min_agents" in kinds and bool(re.search(
            r"更多|多一点|大一点|更大|丰富|(?:再|还)(?:加|加入|增加|安排)|扩充|扩展", source, re.I))

    def _minimum_before_size_preference(self, session: GroupFormationSession) -> tuple[int, str]:
        """Recover an independent floor hidden by subsequent growth requests.

        An explicit exact-size request replaces both earlier bounds; relative
        growth does not erase an independent floor. Only committed snapshots
        provide this provenance. A missing/truncated chain fails conservatively.
        """
        default = (GroupFormationConstraints().min_agents, "default_after_size_preference_replaced")
        snapshots = sorted(self._require_store().list_formation_recommendations(session.id, limit=100),
                           key=lambda item: item["recommendation_revision"], reverse=True)
        expected = session.recommendation_revision
        for record in snapshots:
            if record["recommendation_revision"] != expected:
                break
            prior = GroupRecommendationResponse.model_validate(record["response"])
            source = prior.brief.constraint_sources.get("constraints.minAgents", "")
            if source == "explicit_api_override" or re.search(r"下限|至少|最少|不少于|不低于|以上|起步", source):
                return prior.brief.constraints.min_agents, source
            if source == "default_after_size_preference_replaced":
                return default
            previous = parse_feedback_patch(source, current=prior, recommendation_revision=expected)
            bound_ops = [item for item in previous.operations
                         if item.operation in {"set_min_agents", "set_max_agents"}]
            if (not previous.ambiguous_references
                    and {item.operation for item in bound_ops} == {"set_min_agents", "set_max_agents"}
                    and {item.value for item in bound_ops} == {prior.brief.constraints.min_agents}):
                return default
            if expected == 1:
                return default
            expected -= 1
        return session.brief.constraints.min_agents, session.brief.constraint_sources.get("constraints.minAgents", "")

    async def apply_feedback_async(
        self,
        session_id: str,
        request: GroupFormationFeedbackRequest | dict[str, Any],
        *,
        force_mock: bool = False,
        _analysis_result: tuple[LLMGroupFormationAnalysis, dict[str, Any]] | None = None,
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
        deterministic_patch = self._contextual_feedback_patch(session, normalized.text)
        if self._feedback_reference_issue(session, normalized.text, deterministic_patch):
            raise FormationFeedbackAmbiguousError([normalized.text], deterministic_patch, reason_code="selection_invalid_or_stale")
        if self._unbound_member_reference(normalized.text):
            raise FormationFeedbackAmbiguousError([normalized.text], deterministic_patch, reason_code="unbound_member_reference")
        if self._execution_deferred(normalized.text) or non_authorizing_change_text(normalized.text):
            raise FormationFeedbackAmbiguousError([normalized.text], deterministic_patch)
        deterministic_operations = {
            item.operation for item in deterministic_patch.operations
        }
        complete_coverage = self._feedback_has_complete_coverage(session, normalized.text)
        if not complete_coverage:
            trusted_operations = []
            for clause in re.split(r"[，,。；;！？!?]|但是|并且|而且|同时|另外|以及|但", normalized.text):
                if clause.strip() and self._feedback_has_complete_coverage(session, clause):
                    trusted_operations.extend(self._contextual_feedback_patch(session, clause).operations)
            deterministic_patch = FormationFeedbackPatch(
                operations=trusted_operations or [FeedbackOperation(operation="clear_selection", evidence="unrecognized feedback")],
                referenced_recommendation_revision=session.recommendation_revision,
                ambiguous_references=[] if trusted_operations else [normalized.text],
            )
        numeric_operations = self._verified_explicit_count_operations(normalized.text)
        if numeric_operations:
            deterministic_patch = deterministic_patch.model_copy(update={
                "operations": [*[item for item in deterministic_patch.operations if item.operation != "clear_selection"], *numeric_operations],
                "ambiguous_references": [],
            })
        if (
            not deterministic_patch.ambiguous_references
            and _analysis_result is None
            and deterministic_operations
            and deterministic_operations <= _DETERMINISTIC_FEEDBACK_OPERATIONS
            and complete_coverage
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
        snapshot = self._llm_safe_snapshot(
            self.directory.snapshot(),
            brief=self._feedback_catalog_brief(session.brief),
            tenant_id=session.tenant_id,
            platform=session.platform,
            requester_id=session.requester_id,
            requester_permissions=session.requester_permissions,
        )
        interpreter = self.language_interpreter
        if interpreter is not None or _analysis_result is not None:
            try:
                analysis, meta = _analysis_result or await interpreter.interpret_feedback(
                    text=normalized.text, current=session.current_recommendation,
                    snapshot=snapshot, force_mock=force_mock,
                    dialogue_context=self.dialogue_context(session, snapshot=snapshot),
                )
                analysis = self._complete_explicit_numeric_analysis(session, analysis, normalized.text, snapshot)
                if (
                    analysis.decision == "active_session_feedback"
                    and self._feedback_analysis_is_confident(session, analysis, normalized.text)
                ):
                    analysis = self._guard_feedback_analysis(session, analysis, deterministic_patch, normalized.text, snapshot=snapshot)
                    analysis = self._resolve_protocol_arithmetic(session, analysis, normalized.text)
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
            except FormationFeedbackAmbiguousError:
                raise
            except Exception as exc:
                raise FormationFeedbackAmbiguousError([normalized.text], deterministic_patch,
                    reason_code="interpretation_failed") from exc

        if (interpreter is not None or _analysis_result is not None or not complete_coverage) and (
            analysis is None or analysis.decision != "active_session_feedback"
            or not self._feedback_analysis_is_confident(session, analysis, normalized.text)
        ):
            raise FormationFeedbackAmbiguousError([normalized.text], deterministic_patch,
                reason_code="low_confidence" if analysis is not None else "interpretation_failed")

        operation_types = {item.operation for item in patch.operations}
        state_only = bool(operation_types & _STATE_ONLY_FEEDBACK_OPERATIONS)
        brief_override: GroupBrief | None = None
        if not state_only and not patch.ambiguous_references:
            if analysis is not None and analysis.decision == "active_session_feedback" and self._feedback_analysis_is_confident(session, analysis, normalized.text):
                try:
                    # Compile the admitted proposal exactly once against the
                    # original state. Applying the rule patch first can silently
                    # couple min/max or erase requirements before validation.
                    brief_override = enrich_brief_with_llm(
                        session.brief, analysis, meta, snapshot,
                    )
                    if analysis.next_batch:
                        brief_override.recommendation_page = session.brief.recommendation_page + 1
                except ValueError as exc:
                    raise FormationFeedbackAmbiguousError([normalized.text], patch,
                        reason_code="llm_decision_conflict") from exc
            else:
                brief_override = apply_feedback_patch(session.brief, patch)
            if analysis is not None and not self._has_business_change(session.brief, brief_override):
                # Scores, rationale and interpretation metadata are advisory.
                # They cannot clear a selection or create a new recommendation revision.
                raise FormationFeedbackAmbiguousError([normalized.text], patch, reason_code="no_business_change")
        return self.apply_feedback(
            session_id,
            normalized,
            patch_override=patch,
            brief_override=brief_override,
            _preserve_llm_decision=analysis is not None,
        )

    async def respond_to_feedback_async(
        self, session_id: str,
        request: GroupFormationFeedbackRequest | dict[str, Any], *,
        force_mock: bool = False,
        _analysis_result: tuple[LLMGroupFormationAnalysis, dict[str, Any]] | None = None,
    ) -> GroupFormationDialogueResponse:
        """Answer or clarify without mutation; apply an explicit adjustment once."""
        started = time.monotonic()
        normalized = GroupFormationFeedbackRequest.model_validate(request)
        existing = self._find_event_result(session_id, normalized.source_message_id, actor_id=normalized.actor_id)
        session = existing or self._load_for_mutation(
            session_id, expected_revision=normalized.expected_revision,
            actor_id=normalized.actor_id, allow_inactive=True, allow_expired=True,
        )
        trace = FormationInterpretationTrace()

        def response(kind: str, content: str, updated: GroupFormationSession | None = None,
                     *, reason_code: str | None = None) -> GroupFormationDialogueResponse:
            trace.total_latency_ms = int((time.monotonic() - started) * 1000)
            if reason_code:
                trace.feedback_decision_reason = sanitize_feedback_reason(reason_code)
            result = GroupFormationDialogueResponse(
                session=updated or session, kind=kind, content=content,
                changes=self._brief_changes(session.brief, updated.brief) if updated else [],
                interpretation_trace=trace,
            )
            if kind != "updated":
                payload = self._require_store().append_formation_dialogue_event(
                    session_id=session.id, expected_revision=session.revision,
                    actor_id=normalized.actor_id, source_message_id=normalized.source_message_id,
                    payload={"kind": kind, "content": content, "sourceText": normalized.text,
                             "response": result.model_dump(by_alias=True)},
                )
                return GroupFormationDialogueResponse.model_validate(payload["response"])
            return result

        if existing is not None:
            event = self._require_store().load_formation_event(session.id, normalized.source_message_id)
            if event is not None and event.get("event_type") == "dialogue_response":
                return GroupFormationDialogueResponse.model_validate(event["payload"]["response"])
            return response("updated", self.render_session_message(existing), existing)
        text = normalized.text.strip()
        if self._feedback_reference_issue(session, text):
            return response("clarification", "请使用当前有效版本中的方案编号；编号越界、旧版方案或选择与修改混合时不会执行选择或建群。当前方案已保留。", reason_code="selection_invalid_or_stale")
        if self._unbound_member_reference(text):
            return response("clarification", "你指的是哪位 Agent？请给出成员名称；当前条件和方案已保留。", reason_code="unbound_member_reference")
        question_like = bool(re.match(r"^(?:为什么|为何|怎么只有|为啥|解释|说明一下|说说|能否解释)", text) or re.search(r"(?:各自|分别).{0,8}(?:负责|做什么)|推荐.{0,8}(?:理由|原因)", text))
        edit_like = bool(re.search(r"(?:另外|同时|然后|请|帮我|[？?。；;]).{0,8}(?:预算|成本|改|换|增加|加入|去掉|保留|调整|最多|至少)", text))
        if question_like and self._is_pure_explanation(text):
            return response("explanation", self._explain_recommendation(session), reason_code="explanation_requested")
        readonly_only = self._execution_deferred(text) or non_authorizing_change_text(text)
        if readonly_only and not (self.language_interpreter is not None or _analysis_result is not None):
            return response("clarification", "这句话是在否定、假设或询问某项调整，当前条件和已选方案不会改变。请明确说明要执行的修改。", reason_code=message_authorization_block_reason(text) or "readonly_request")
        if readonly_only and _analysis_result is None and len(text) <= 18 and not re.search(r"解释|影响|比较|区别|会怎样|会怎么样", text):
            return response("clarification", "已保留当前条件和方案，没有执行这项调整。", reason_code=message_authorization_block_reason(text) or "readonly_request")
        if re.fullmatch(r"(?:确认建群|确认创建|就这样建群|按这个方案建群)[。！!]?", text):
            if session.selected_recommendation_id:
                return response("confirmation", "已理解你要按所选方案建群，接下来检查并执行建群计划。")
            return response("clarification", "你希望使用第几个推荐方案建群？")
        try:
            patch = self._contextual_feedback_patch(session, text)
        except FormationFeedbackAmbiguousError as exc:
            return response("clarification", "无法核实所引用的历史条件，请明确给出本次修改的条件；当前方案已保留。", reason_code=exc.reason_code)
        if patch.ambiguous_references and re.fullmatch(
            r"(?:请|帮我)?(?:(?:选|选择|用|使用)?第?[一二三四五六七八九十\d]+(?:个)?(?:推荐)?方案|"
            r"(?:把)?(?:那个|这个|那位|这位|其中一个)(?:Agent|成员|角色)?(?:先)?(?:换掉|去掉|移除|保留))"
            r"[。！!？?]?", text, re.I,
        ):
            return response("clarification", "你指的是哪个方案或 Agent？请给出当前方案编号或成员名称，当前方案已保留。")
        operations = {item.operation for item in patch.operations}
        is_fast = (not readonly_only and not patch.ambiguous_references and operations <= _DETERMINISTIC_FEEDBACK_OPERATIONS
                   and self._feedback_has_complete_coverage(session, text))
        analysis_result = _analysis_result
        if not is_fast and self.language_interpreter is None and analysis_result is None:
            return response("clarification", "这次调整还有未明确的部分。请说明要修改的成员、职责或条件，当前方案已保留。", reason_code="interpreter_unavailable")
        if analysis_result is not None or (not is_fast and self.language_interpreter is not None):
            snapshot = self._llm_safe_snapshot(
                self.directory.snapshot(), brief=self._feedback_catalog_brief(session.brief), tenant_id=session.tenant_id,
                platform=session.platform, requester_id=session.requester_id,
                requester_permissions=session.requester_permissions,
            )
            try:
                analysis_result = analysis_result or await self.language_interpreter.interpret_feedback(
                    text=text, current=session.current_recommendation, snapshot=snapshot,
                    force_mock=force_mock, dialogue_context={**self.dialogue_context(session, snapshot=snapshot),
                        **({"readOnly": True, "responsePolicy": "explain_effects_only_do_not_modify"} if readonly_only else {})},
                )
                analysis, meta = analysis_result
                # Trace extraction must not apply or validate speculative
                # business fields before the service's value-free rejection
                # diagnostics. Preserve the original confidence and metadata.
                trace_analysis = LLMGroupFormationAnalysis(decision="explain_recommendation",
                    confidence=analysis.confidence, rationale=analysis.rationale)
                trace = enrich_brief_with_llm(session.brief, trace_analysis, meta, snapshot).interpretation_trace
                if readonly_only:
                    if analysis.decision == "explain_recommendation":
                        return response("explanation", "以下仅为解释，当前条件和方案未修改。" + (analysis.response_text or self._explain_recommendation(session)), reason_code=message_authorization_block_reason(text) or "readonly_request")
                    return response("clarification", "当前仅讨论这项调整的影响，条件和已选方案不会改变。请明确确认具体修改后再继续。", reason_code=message_authorization_block_reason(text) or "readonly_request")
                original_changes = len(analysis._protocol_changes)
                analysis = self._complete_explicit_numeric_analysis(session, analysis, text, snapshot)
                analysis_result = (analysis, meta)
                if len(analysis._protocol_changes) > original_changes:
                    trace.feedback_decision_reason = "numeric_slots_completed"
                if not self._feedback_analysis_is_confident(session, analysis, text):
                    return response("clarification", "你希望调整哪个成员或条件？其他已确定的要求会保留。", reason_code="low_confidence")
                if analysis.decision == "explain_recommendation":
                    return response("explanation", analysis.response_text or self._explain_recommendation(session), reason_code="explanation_requested")
                if analysis.decision == "confirm_group_formation":
                    if self.confirmation_requires_clarification(session, text, analysis):
                        return response("clarification", "这次消息还包含方案调整或不同的选择。请先确定要使用的方案，再确认建群。")
                    return response("confirmation" if session.selected_recommendation_id else "clarification",
                                    "已理解你要按所选方案建群。" if session.selected_recommendation_id else "你希望使用第几个推荐方案建群？")
                if analysis.decision != "active_session_feedback":
                    return response("clarification", (analysis.clarification_questions or [analysis.response_text or "你指的是哪个方案或 Agent？"])[0], reason_code="clarification_requested")
            except FormationFeedbackAmbiguousError as exc:
                return response("clarification", "这次调整存在未明确或相互冲突的条件，请说明具体修改；当前方案和条件会保留。", reason_code=exc.reason_code)
            except Exception as exc:
                trace = mark_llm_fallback(session.brief, exc).interpretation_trace
                return response("clarification", "暂时未能明确这次调整。请说明要保留或替换的 Agent，或希望修改的条件；当前方案已保留。", reason_code="interpretation_failed")
        try:
            updated = await self.apply_feedback_async(
                session_id, normalized, force_mock=force_mock, _analysis_result=analysis_result,
            )
        except FormationFeedbackAmbiguousError as exc:
            return response("clarification", self._feedback_clarification_content(session, exc), reason_code=exc.reason_code)
        completion_reason = trace.feedback_decision_reason
        if updated.recommendation_revision != session.recommendation_revision:
            trace = updated.brief.interpretation_trace.model_copy(deep=True)
        changes = self._brief_changes(session.brief, updated.brief)
        content = (("本次调整：\n" + "\n".join(changes) + "\n") if changes else "")
        return response("updated", content + self.render_session_message(updated), updated,
                        reason_code=completion_reason or "feedback_applied")

    @staticmethod
    def _feedback_clarification_content(session: GroupFormationSession, error: FormationFeedbackAmbiguousError) -> str:
        if error.reason_code == "conflicting_business_operations":
            requested = {item.operation: item.value for item in error.patch.operations
                         if item.operation in {"set_min_agents", "set_max_agents"}}
            minimum = requested.get("set_min_agents", session.brief.constraints.min_agents)
            maximum = requested.get("set_max_agents", session.brief.constraints.max_agents)
            if minimum > maximum:
                replacement = maximum if "set_max_agents" in requested else minimum
                return (f"人数条件需要确认：至少 {minimum} 位与最多 {maximum} 位不能同时满足。"
                        f"当前仍为 {session.brief.constraints.min_agents}–{session.brief.constraints.max_agents} 位，其他条件未修改。"
                        f"如果要替换原来的人数要求，可以说“改成恰好{replacement}位 Agent”；也可以同时给出新的下限和上限。")
        return "这次调整还有未明确的部分，请说明要修改的条件；当前方案和条件会保留。"

    def dialogue_context(self, session: GroupFormationSession, *, snapshot: AgentDirectorySnapshot | None = None) -> dict[str, Any]:
        """Build bounded, policy-safe context, never a serialized event log."""
        store = self._require_store()
        history = sorted(store.list_formation_recommendations(session.id), key=lambda item: item["recommendation_revision"])
        initial = self._history_snapshot(session, 1)
        previous = self._history_snapshot(session, session.recommendation_revision - 1)
        initial_revision = initial.recommendation_revision if initial else None
        previous_revision = previous.recommendation_revision if previous else None
        # The listing is intentionally bounded. Its oldest returned item is
        # not necessarily the first version of a long-running conversation.
        anchors = [initial.model_dump()] if initial else []
        history = list({item["recommendation_revision"]: item for item in [*anchors, *history[-3:]]}.values())
        snapshot = snapshot or self._llm_safe_snapshot(self.directory.snapshot(),
            brief=self._feedback_catalog_brief(session.brief), tenant_id=session.tenant_id, platform=session.platform,
            requester_id=session.requester_id, requester_permissions=session.requester_permissions)
        visible = {agent.id: agent for agent in snapshot.agents}
        allowed = set(visible)
        versions = []
        appearances: dict[str, list[int]] = {}
        for item in history:
            prior = FormationRecommendationSnapshot.model_validate(item)
            for team in prior.response.recommendations:
                for member in team.agents:
                    if member.agent_id in allowed:
                        appearances.setdefault(member.agent_id, []).append(prior.recommendation_revision)
            versions.append({
                "revision": prior.recommendation_revision,
                "isInitial": prior.recommendation_revision == initial_revision,
                "teams": [{"number": index, "id": team.id, "label": team.label,
                           "agentIds": [agent.agent_id for agent in team.agents if agent.agent_id in allowed]}
                          for index, team in enumerate(prior.response.recommendations, 1)],
            })
        agent_index = [{"id": agent_id, "displayName": visible[agent_id].display_name,
                        "roles": visible[agent_id].roles[:4],
                        "capabilities": [{"id": cap.id, "name": cap.name, "tags": cap.tags[:4]}
                                         for cap in visible[agent_id].capabilities[:8]],
                        "versions": sorted(set(revisions))}
                       for agent_id, revisions in list(appearances.items())[:40]]
        selected_number = next((index for index, team in enumerate(session.current_recommendation.recommendations, 1)
                                if team.id == session.selected_recommendation_id), None)
        events = store.list_formation_events(session.id, recent=True, limit=5)
        recent = [{"revision": event["session_revision"], "action": event["event_type"],
                   "request": str(event.get("payload", {}).get("text", event.get("payload", {}).get("sourceText", "")))[:200]}
                  for event in events]
        pending = session.brief.clarification_questions[:2]
        for event in reversed(events):
            if event["session_revision"] != session.revision:
                break
            last_payload = event.get("payload", {})
            if event.get("event_type") == "dialogue_response" and last_payload.get("kind") == "clarification":
                pending = [str(last_payload.get("content", ""))[:500]]
                break
        constraints = {key: {"value": value, "source": session.brief.constraint_sources.get(f"constraints.{key}", "effective_session_constraint")}
                       for key, value in session.brief.constraints.model_dump(by_alias=True).items()}
        if session.last_feedback_patch:
            for operation in session.last_feedback_patch.operations:
                if operation.path and operation.path.startswith("constraints."):
                    key = operation.path.split(".", 1)[1]
                    if key in constraints:
                        constraints[key]["source"] = "user_feedback"
                        constraints[key]["evidence"] = operation.evidence[:120]
        return {"currentRevision": session.recommendation_revision,
                "initialRevision": initial_revision, "previousRevision": previous_revision,
                "selectedRecommendationId": session.selected_recommendation_id,
                "selectedRecommendationNumber": selected_number,
                "selectedRecommendation": ({"revision": session.recommendation_revision,
                    "id": session.selected_recommendation_id, "number": selected_number} if selected_number is not None else None),
                "agentIndex": agent_index,
                "recentChanges": recent, "versions": versions,
                "pendingQuestions": pending,
                "constraintSources": constraints}

    def _guard_feedback_analysis(self, session: GroupFormationSession, analysis: LLMGroupFormationAnalysis,
                                 deterministic: FormationFeedbackPatch, text: str,
                                 snapshot: AgentDirectorySnapshot | None = None) -> LLMGroupFormationAnalysis:
        """Legacy validators may veto a proposal, never return a rewritten one."""
        checked = self._check_feedback_analysis(session, analysis.model_copy(deep=True), deterministic, text, snapshot)
        def decision(value):
            public = value.model_dump(exclude={"response_text", "rationale", "confidence"})
            return public, [change.model_dump() for change in value._protocol_changes]
        if decision(checked) != decision(analysis):
            raise FormationFeedbackAmbiguousError([text], deterministic, reason_code="llm_decision_conflict")
        return analysis

    def _check_feedback_analysis(self, session: GroupFormationSession, analysis: LLMGroupFormationAnalysis,
                                 deterministic: FormationFeedbackPatch, text: str,
                                 snapshot: AgentDirectorySnapshot | None = None) -> LLMGroupFormationAnalysis:
        if self._execution_deferred(text):
            raise FormationFeedbackAmbiguousError([text], deterministic,
                reason_code=message_authorization_block_reason(text) or "readonly_request")
        # Coverage is a veto, not an instruction to merge a rule-produced value.
        # A model that only proposes the second half of a budget + role request
        # must not commit a partial success. Explicit relative arithmetic is
        # already represented by a protocol change and remains executable.
        if (any(item.path == "constraints.maxEstimatedCost" for item in deterministic.operations)
                and analysis.constraints.max_estimated_cost is None
                and not any(item.field == "constraints.maxEstimatedCost" for item in analysis._protocol_changes)):
            raise FormationFeedbackAmbiguousError([text], deterministic,
                reason_code="missing_model_numeric_slot")
        if analysis._protocol_version == "v2":
            for item in analysis._protocol_changes:
                authorization = evaluate_change_authorization(item, text)
                if not authorization.allowed:
                    raise FormationFeedbackAmbiguousError([text], deterministic,
                        reason_code=source_rejection_reason(authorization.reason_code))
            try:
                validate_cross_field_changes(analysis._protocol_changes, session.brief)
            except ValueError as exc:
                raise FormationFeedbackAmbiguousError([text], deterministic,
                    reason_code="conflicting_business_operations") from exc
            deterministic_paths = {item.path for item in deterministic.operations if item.path}
            literal_agents = {name.casefold(): agent.agent_id for team in session.current_recommendation.recommendations
                              for agent in team.agents for name in (agent.agent_id, agent.display_name)}
            if snapshot is not None:
                literal_agents.update({name.casefold(): agent.id for agent in snapshot.agents
                                       for name in (agent.id, agent.display_name)})
            for change in analysis._protocol_changes:
                if isinstance(change, ScalarChange):
                    # This rollout only admits directly evidenced numbers/text.
                    # Policy/locale changes need the established explicit
                    # operation path; free-form unverified relaxations clarify.
                    if change.field in {"constraints.networkAccess", "constraints.dataClassification", "constraints.maxToolEffect",
                                        "constraints.region", "constraints.language", "constraints.currency"} and change.field not in deterministic_paths and not self._is_policy_tightening(session, change):
                        raise FormationFeedbackAmbiguousError([text], deterministic, reason_code="policy_relaxation_unproven")
                    if (change.field == "constraints.maxEstimatedCost" and re.search(r"一半|减半|砍半", change.evidence)
                            and change.field not in deterministic_paths and not analysis._protocol_relative_verified):
                        raise FormationFeedbackAmbiguousError([text], deterministic, reason_code="relative_budget_source_mismatch")
                elif change.field.endswith("AgentIds"):
                    if snapshot is None or not set(change.values) <= {agent.id for agent in snapshot.agents}:
                        raise FormationFeedbackAmbiguousError([text], deterministic, reason_code="unknown_agent")
                    clauses = change_source_clauses(change, text)
                    named = {agent_id for name, agent_id in literal_agents.items()
                             if any(name in clause.casefold() for clause in clauses)}
                    if named and not set(change.values) <= named:
                        raise FormationFeedbackAmbiguousError([text], deterministic, reason_code="agent_object_mismatch")
                    if any(re.search(r"上一版|上个版本|之前版本|第一版|首版|最初版|原始版", clause) for clause in clauses):
                        first_reference = any(re.search(r"第一版|首版|最初版|原始版", clause) for clause in clauses)
                        matching = self._history_snapshot(session, 1 if first_reference else session.recommendation_revision - 1)
                        prior = matching.response if matching else None
                        prior_ids = {agent.agent_id for team in prior.recommendations for agent in team.agents} if prior else set()
                        if not set(change.values) <= prior_ids:
                            raise FormationFeedbackAmbiguousError([text], deterministic, reason_code="history_reference_unproven")
                        described = set().union(*(capability_reference_ids(clause) for clause in clauses))
                        if described:
                            fitting = {agent.id for agent in snapshot.agents
                                       if described <= {cap.id for cap in agent.capabilities}}
                            if not set(change.values) <= fitting:
                                raise FormationFeedbackAmbiguousError([text], deterministic, reason_code="agent_object_mismatch")
                    if not named and any(re.fullmatch(r"(?:请|帮我)?(?:把)?(?:保留|移除|去掉|加入)?(?:那个|这个|那位|这位)(?:Agent|成员|角色)?(?:保留|移除|去掉|加入)?", clause.strip(), re.I) for clause in clauses):
                        raise FormationFeedbackAmbiguousError([text], deterministic, reason_code="unbound_member_reference")
                elif isinstance(change, ListChange) and change.op == "remove" and change.field.endswith("CapabilityIds"):
                    # The model resolves a capability reference; it need not
                    # repeat the legacy parser's prefix verb grammar. Restrict
                    # object matching to authorized removal clauses, so a kept
                    # capability in another clause cannot authorize its removal.
                    clauses = [clause for clause in change_source_clauses(change, text)
                               if change_matches_full_source(change.model_copy(update={"evidence": clause}), text)]
                    named = set().union(*(capability_reference_ids(clause) for clause in clauses))
                    if snapshot is not None:
                        named.update(capability.id for agent in snapshot.agents for capability in agent.capabilities
                                     if any(reference.casefold() in clause.casefold()
                                            for clause in clauses for reference in (capability.id, capability.name, *capability.tags)
                                            if reference))
                    # Removing an already absent, explicitly named capability
                    # is an idempotent no-op; directory membership is still
                    # checked below and a different source object is rejected.
                    if not named or not set(change.values) <= named:
                        raise FormationFeedbackAmbiguousError([text], deterministic, reason_code="capability_object_mismatch")
                if isinstance(change, ListChange) and change.field.endswith("CapabilityIds"):
                    known = {cap.id for agent in snapshot.agents for cap in agent.capabilities} if snapshot else set()
                    if not set(change.values) <= known:
                        raise FormationFeedbackAmbiguousError([text], deterministic, reason_code="unknown_capability")
                if isinstance(change, ListChange) and change.op == "remove" and change.field == "deliverables":
                    if not set(change.values) <= set(session.brief.deliverables):
                        raise FormationFeedbackAmbiguousError([text], deterministic, reason_code="deliverable_object_mismatch")
            # Typed v2 changes have already been independently authorized. Do
            # not run the legacy full-brief regex guards over sparse deltas, or
            # use unrelated v1 fields supplied by an internal caller as edits.
            if analysis._protocol_changes and (analysis.selected_recommendation_number is not None
                    or analysis.selected_recommendation_label or analysis.lifecycle_action != "none" or analysis.next_batch):
                raise FormationFeedbackAmbiguousError([text], deterministic, reason_code="conflicting_business_operations")
            if analysis._protocol_changes:
                return adapt_protocol_analysis(FeedbackAnalysisV2(action="update", confidence=analysis.confidence,
                    changes=analysis._protocol_changes, response=analysis.response_text))
            # Empty typed deltas do not authorize legacy full-brief properties.
            # Preserve only independently grounded lifecycle/selection actions.
            action = "explain"
            number = None
            if analysis.selected_recommendation_number is not None:
                number = analysis.selected_recommendation_number
                if (not 1 <= number <= len(session.current_recommendation.recommendations)
                        or not re.search(r"选|采用|使用|就用|按.{0,8}方案", text)
                        or non_authorizing_change_text(text)):
                    raise FormationFeedbackAmbiguousError([text], deterministic)
                action = "select"
            elif analysis.next_batch:
                exact = [operation for operation in self._verified_explicit_count_operations(text)
                         if operation.path == "maxRecommendations"]
                if exact:
                    return adapt_protocol_analysis(FeedbackAnalysisV2(action="update", confidence=analysis.confidence,
                        changes=[ScalarChange(kind="scalar", field="maxRecommendations", op="set",
                                              value=exact[0].value, evidence=exact[0].evidence)]))
                browsing = self._recommendation_browse_intent(text)
                if browsing is None:
                    raise FormationFeedbackAmbiguousError([text], deterministic, reason_code="action_not_authorized")
                if browsing == "expand" and session.brief.max_recommendations < 5:
                    return adapt_protocol_analysis(FeedbackAnalysisV2(action="update", confidence=analysis.confidence,
                        changes=[ScalarChange(kind="scalar", field="maxRecommendations", op="set",
                            value=min(5, max(4, session.brief.max_recommendations + 2)), evidence=text[:160])]))
                action = "next_batch"
            elif analysis.lifecycle_action != "none":
                operation = {"cancel": "cancel_session", "restore": "restore_session",
                             "restore_previous": "restore_previous_recommendation"}.get(analysis.lifecycle_action)
                if not operation or operation not in {item.operation for item in deterministic.operations}:
                    raise FormationFeedbackAmbiguousError([text], deterministic)
                action = analysis.lifecycle_action
            return adapt_protocol_analysis(FeedbackAnalysisV2(action=action, confidence=analysis.confidence,
                selection_number=number, response=analysis.response_text))
        result = analysis.model_copy(deep=True)
        allowed = set(analysis.changed_fields) | {item.path for item in deterministic.operations if item.path}
        deterministic_paths = {item.path for item in deterministic.operations if item.path}
        # changedFields is a helpful model annotation, not authority to invent
        # member operations. The user supplies the action; the model resolves
        # the role/name/history reference to a catalog ID.
        operations = {item.operation for item in deterministic.operations}
        member_evidence = {
            "required_agent_ids": bool(operations & {"require_agent"}) or bool(re.search(
                r"保留|固定|留住|留下|别换|别动|加入|加上|加回|增加|(?:能|可否|可以)?加.{0,8}(?:人|成员|角色|Agent)|要.{0,5}(?:参与|进群)", text, re.I)),
            "excluded_agent_ids": bool(operations & {"exclude_agent"}) or bool(re.search(
                r"去掉|移除|换掉|排除|拿掉|不用|不要.{0,10}(?:参与|进群)|不参与|不进群|别进|别.{0,3}参与", text, re.I)),
        }
        for name, evidenced in member_evidence.items():
            if not evidenced:
                existing = set(getattr(session.brief, name))
                setattr(result, name, [item for item in getattr(result, name) if item in existing])
        # A colloquial monetary limit is evidence for cost alone, even if the
        # model forgets changedFields. It does not unlock any other constraint.
        if re.search(r"(?:预算|成本|经费|费用|额度).{0,14}(?:改|调|只剩|只有|最多|不超过|上限|降|压|减|一半|\d)|"
                     r"(?:只能|最多|一共|总共).{0,8}(?:拿出|花|出|用|支付).{0,10}(?:元|块|钱|美元)|"
                     r"(?:拿出|花费|支付).{0,8}[零〇一二两三四五六七八九十百千\d]+(?:元|块|美元)", text):
            allowed.add("constraints.maxEstimatedCost")
        text_field_evidence = {
            "group_name_suggestion": r"(?:群名|小组名|团队名|名字)(?:字)?(?:改|换|叫|用|定|设)|(?:命名|取名|起名|改名)(?:为|叫|成|用)?",
            "goal": r"(?:目标|目的|任务).{0,6}(?:改|换|调整|变更)|(?:改|换|调整|变更).{0,6}(?:目标|目的|任务)",
            "deliverables": r"(?:成品|交付物|输出|报告|文案|格式).{0,10}(?:改|换|不要|别再)|"
                            r"(?:改成|换成|交付|输出|写成|产出).{0,12}(?:说明|报告|文案|手册|清单|文档)",
        }
        for name, evidence_pattern in text_field_evidence.items():
            alias = type(result).model_fields[name].alias or name
            if {name, alias} & allowed or re.search(evidence_pattern, text):
                allowed.add(alias)
                if name == "deliverables" and "deliverables" not in result.changed_fields:
                    result.changed_fields.append("deliverables")
            else:
                # Automatic paraphrases and naming suggestions are advisory,
                # not user-authorized edits to an existing collaboration brief.
                setattr(result, name, [] if name == "deliverables" else None)
        selection_paths = {"selectedRecommendationId", "selectedRecommendationNumber", "selectedRecommendationLabel"}
        if not (selection_paths & allowed or any(item.operation == "select_recommendation" for item in deterministic.operations)):
            result.selected_recommendation_number = None
            result.selected_recommendation_label = None
        preserve_all = bool(re.search(r"其他.{0,3}不变|其余.{0,3}不变|只(?:改|换|保留)", text))
        for name, field in type(result.constraints).model_fields.items():
            path = f"constraints.{field.alias or name}"
            if path in deterministic_paths or (path not in allowed and (path in session.brief.constraint_sources or preserve_all)):
                setattr(result.constraints, name, None)
        if "maxRecommendations" in deterministic_paths:
            result.max_recommendations = None
        if preserve_all:
            for name in ("goal", "deliverables", "required_capability_ids", "optional_capability_ids",
                         "excluded_capability_ids",
                         "preferred_roles", "optimization_preference", "max_recommendations"):
                field = type(result).model_fields[name]
                aliases = {field.alias or name, name,
                           {"required_agent_ids": "requiredAgentIds", "excluded_agent_ids": "excludedAgentIds",
                            "required_capability_ids": "requiredCapabilities", "excluded_capability_ids": "excludedCapabilities"}.get(name, name)}
                if not aliases & allowed:
                    setattr(result, name, [] if isinstance(getattr(result, name), list) else None)
        if result._protocol_version == "v2":
            admitted = []
            aliases = {field.alias or name: name for name, field in type(result).model_fields.items()}
            constraint_aliases = {field.alias or name: name for name, field in type(result.constraints).model_fields.items()}
            for change in result._protocol_changes:
                if isinstance(change, ScalarChange):
                    value = (getattr(result.constraints, constraint_aliases[change.field.split(".", 1)[1]])
                             if change.field.startswith("constraints.") else getattr(result, aliases[change.field]))
                    if value is None:
                        continue
                elif isinstance(change, ListChange) and change.op == "add" and change.field in {"requiredAgentIds", "excludedAgentIds"}:
                    change = change.model_copy(deep=True)
                    accepted = set(getattr(result, aliases[change.field]))
                    change.values = [item for item in change.values if item in accepted]
                    if not change.values:
                        continue
                admitted.append(change)
            result._protocol_changes = admitted
        return result

    @staticmethod
    def _is_policy_tightening(session: GroupFormationSession, change: ScalarChange) -> bool:
        constraints = session.brief.constraints
        if change.field == "constraints.networkAccess":
            return change.value == "forbidden" and constraints.network_access in {"unspecified", "allowed", "forbidden"}
        orders = {
            "constraints.dataClassification": (constraints.data_classification, ["public", "internal", "confidential", "restricted"], 1),
            "constraints.maxToolEffect": (constraints.max_tool_effect, ["none", "read_only", "reversible", "privileged", "destructive"], -1),
        }
        if change.field not in orders:
            return False
        current, ranking, direction = orders[change.field]
        return change.value in ranking and direction * (ranking.index(change.value) - ranking.index(current)) >= 0

    @staticmethod
    def _feedback_catalog_brief(brief: GroupBrief) -> GroupBrief:
        # User exclusions are editable preferences, not access grants. A prior
        # excluded member may be explicitly restored, but every tenant, identity,
        # permission, health and safety filter still runs on the fresh directory.
        return brief.model_copy(update={"excluded_agent_ids": [], "excluded_capabilities": []})

    @staticmethod
    def _recommendation_browse_intent(text: str) -> str | None:
        """Distinguish more visible choices from replacing the current page.

        Both are read-only recommendation operations, never changes to budget,
        team size, membership, selection or creation authority.
        """
        if any(change_matches_full_source(ScalarChange(kind="scalar", field=operation.path,
                op="set", value=operation.value, evidence=operation.evidence), text)
               for operation in explicit_recommendation_count_operations(text)):
            return "exact"
        if re.search(r"(?:不要|不用|不想|别|无需).{0,8}(?:展开|更多|比较|换|再看)|解释|什么含义", text):
            return None
        if re.search(r"选择面.{0,6}(?:展开|扩)|多.{0,6}(?:比较|看看|看).{0,8}(?:方案|组合|搭配)|更多.{0,5}(?:方案|组合|选择)|(?:方案|组合|选择).{0,6}(?:多一点|多一些|丰富)", text):
            return "expand"
        if re.search(r"换.{0,4}批|再.{0,4}批|(?:其他|别的|不同|另).{0,4}(?:方案|组合|搭配)", text):
            return "next_batch"
        return None

    def _resolve_protocol_arithmetic(self, session: GroupFormationSession, analysis: LLMGroupFormationAnalysis,
                                     text: str) -> LLMGroupFormationAnalysis:
        relative_types = (RelativeCostChange, RelativeCostOffsetChange)
        relative = [item for item in analysis._protocol_changes if isinstance(item, relative_types)]
        if not relative:
            return analysis
        patch = self._contextual_feedback_patch(session, text)
        current_currency = session.brief.constraints.currency.upper()
        if any(isinstance(item, ScalarChange) and item.field == "constraints.currency"
               and item.op != "keep" and item.value != current_currency for item in analysis._protocol_changes):
            raise FormationFeedbackAmbiguousError([text], patch, reason_code="relative_budget_currency_mismatch")
        result = analysis.model_copy(deep=True)
        changes = []
        for item in result._protocol_changes:
            if not isinstance(item, relative_types):
                changes.append(item)
                continue
            source_currency = relative_source_currency(item, text)
            if any(currency is not None and currency != current_currency for currency in (item.currency, source_currency)):
                raise FormationFeedbackAmbiguousError([text], patch, reason_code="relative_budget_currency_mismatch")
            if not change_matches_full_source(item, text):
                raise FormationFeedbackAmbiguousError([text], patch, reason_code="relative_budget_source_mismatch")
            basis_constraints = session.brief.constraints
            if item.basis in {"initial", "history"}:
                reference = 1 if item.basis == "initial" else item.basis_revision
                version = self._history_snapshot(session, reference)
                if item.basis == "history":
                    if reference >= session.recommendation_revision:
                        version = None
                    if re.search(r"上一版|前一版|上个版本|前个版本", relative_source_window(item, text)):
                        if reference != session.recommendation_revision - 1:
                            raise FormationFeedbackAmbiguousError([text], patch, reason_code="history_reference_unproven")
                if version is None:
                    raise FormationFeedbackAmbiguousError([text], patch, reason_code="relative_budget_basis_unavailable")
                basis_constraints = version.response.brief.constraints
            if basis_constraints.currency.upper() != current_currency:
                raise FormationFeedbackAmbiguousError([text], patch, reason_code="relative_budget_currency_mismatch")
            basis = basis_constraints.max_estimated_cost
            if basis is None:
                raise FormationFeedbackAmbiguousError([text], patch, reason_code="relative_budget_basis_unavailable")
            try:
                amount = Decimal(str(basis))
                if isinstance(item, RelativeCostChange):
                    amount *= Decimal(str(item.factor))
                else:
                    amount += Decimal(str(item.amount)) * (1 if item.direction == "add" else -1)
                if not amount.is_finite() or amount < 0 or amount > Decimal("1000000000"):
                    raise InvalidOperation
                amount = float(amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
            except (InvalidOperation, ValueError, OverflowError) as exc:
                raise FormationFeedbackAmbiguousError([text], patch, reason_code="relative_budget_out_of_range") from exc
            result.constraints.max_estimated_cost = amount
            changes.append(ScalarChange(kind="scalar", field="constraints.maxEstimatedCost", op="set", value=amount, evidence=item.evidence))
        result._protocol_changes = changes
        result._protocol_relative_verified = True
        return result

    @staticmethod
    def _has_business_change(before: GroupBrief, after: GroupBrief) -> bool:
        def effective(brief: GroupBrief) -> dict[str, Any]:
            values = brief.model_dump(include={
                "goal", "deliverables", "required_agent_ids", "excluded_agent_ids",
                "excluded_capabilities", "preferred_roles", "constraints",
                "optimization_preference", "max_recommendations", "recommendation_page",
                "group_name_suggestion",
            })
            values["required_capabilities"] = sorted(item.id for item in brief.required_capabilities)
            values["optional_capabilities"] = sorted(item.id for item in brief.optional_capabilities)
            return values
        return effective(before) != effective(after)

    def _contextual_feedback_patch(self, session: GroupFormationSession, text: str) -> FormationFeedbackPatch:
        current, text = self._resolve_feedback_context(session, text)
        return parse_feedback_patch(text, current=current, recommendation_revision=session.recommendation_revision)

    def _history_snapshot(self, session: GroupFormationSession,
                          recommendation_revision: int | None) -> FormationRecommendationSnapshot | None:
        """Resolve an exact persisted version, never the oldest pagination item."""
        if recommendation_revision is None or not 1 <= recommendation_revision <= session.recommendation_revision:
            return None
        record = self._require_store().get_formation_recommendation(session.id, recommendation_revision)
        if record is None:
            return None
        snapshot = FormationRecommendationSnapshot.model_validate(record)
        if snapshot.session_id != session.id or snapshot.recommendation_revision != recommendation_revision:
            return None
        return snapshot

    @staticmethod
    def _feedback_reference_issue(session: GroupFormationSession, text: str,
                                  patch: FormationFeedbackPatch | None = None) -> str | None:
        issue = selection_reference_issue(text, session.current_recommendation)
        if issue:
            return issue
        patch = patch or parse_feedback_patch(text, current=session.current_recommendation,
                                              recommendation_revision=session.recommendation_revision)
        selecting = any(item.operation == "select_recommendation" for item in patch.operations)
        confirming = bool(re.search(r"确认|建群|创建|confirm|create", text, re.I))
        if (selecting or confirming) and (not session.is_active or session.is_expired_at()):
            return "recommendation_session_inactive"
        if selecting:
            others = {item.operation for item in patch.operations} - {"select_recommendation", "clear_selection"}
            if others or re.search(r"[，,。；;]|另外|同时|然后|并且", text.rstrip("。！!")):
                return "selection_mixed_with_other_action"
        return None

    @staticmethod
    def _execution_deferred(text: str) -> bool:
        """Explicit whole-request withdrawal is authority, even after evidence.

        A negated *different field* is not a global veto. These phrases refer
        specifically to executing this turn or state that it is only a quote.
        """
        return message_authorization_block_reason(text) is not None

    def _feedback_has_complete_coverage(self, session: GroupFormationSession, text: str) -> bool:
        current, resolved = self._resolve_feedback_context(session, text)
        complete = feedback_has_complete_rule_coverage(
            resolved, current=current, recommendation_revision=session.recommendation_revision,
        )
        if explicit_member_count_operations(text) or explicit_recommendation_count_operations(text):
            # Only a completely accounted-for, independently authorized literal
            # headcount edit is deterministic. A number inside a broader semantic
            # request (or a recommendation-count request) still needs the LLM.
            if not complete:
                return False
            patch = parse_feedback_patch(resolved, current=current,
                                         recommendation_revision=session.recommendation_revision)
            if patch.ambiguous_references or any(operation.operation not in {
                "set_min_agents", "set_max_agents",
            } for operation in patch.operations):
                return False
            exact_headcount = ({item.path for item in patch.operations} == {
                "constraints.minAgents", "constraints.maxAgents",
            } and len({item.value for item in patch.operations}) == 1)
            if not exact_headcount and not all(re.search(r"上限|下限", operation.evidence) for operation in patch.operations):
                # Preserve the semantic path for contextual composition requests
                # such as making a team compact, even if a number is extractable.
                return False
            try:
                verified = self._verified_explicit_count_operations(text)
            except FormationFeedbackAmbiguousError:
                return False
            return bool(verified) and {(item.path, item.value) for item in patch.operations} == {
                (item.path, item.value) for item in verified
            }
        return complete

    @staticmethod
    def _verified_explicit_member_counts(text: str) -> list[FeedbackOperation]:
        result = []
        for operation in explicit_member_count_operations(text):
            change = ScalarChange(kind="scalar", field=operation.path, op="set",
                                  value=operation.value, evidence=operation.evidence)
            if change_matches_full_source(change, text):
                result.append(operation)
        return result

    @staticmethod
    def _verified_explicit_count_operations(text: str) -> list[FeedbackOperation]:
        result: dict[str, FeedbackOperation] = {}
        for operation in [*explicit_member_count_operations(text), *explicit_recommendation_count_operations(text)]:
            change = ScalarChange(kind="scalar", field=operation.path, op="set",
                                  value=operation.value, evidence=operation.evidence)
            if not change_matches_full_source(change, text):
                continue
            previous = result.get(operation.path)
            if previous is not None and previous.value != operation.value:
                raise FormationFeedbackAmbiguousError([text], FormationFeedbackPatch(operations=[
                    FeedbackOperation(operation="clear_selection", evidence="conflicting numeric constraints")]),
                                                     reason_code="numeric_slot_conflict")
            result[operation.path] = operation
        return list(result.values())

    def _complete_explicit_numeric_analysis(self, session: GroupFormationSession,
                                            analysis: LLMGroupFormationAnalysis, text: str,
                                            snapshot: AgentDirectorySnapshot) -> LLMGroupFormationAnalysis:
        """Validate literal slots; missing model slots require a new decision."""
        if analysis._protocol_version != "v2":
            return analysis
        operations = self._verified_explicit_count_operations(text)
        if not operations:
            return analysis
        patch = self._contextual_feedback_patch(session, text)
        if (analysis.selected_recommendation_number is not None or analysis.selected_recommendation_label
                or analysis.lifecycle_action != "none" or analysis.decision == "confirm_group_formation"):
            raise FormationFeedbackAmbiguousError([text], patch, reason_code="conflicting_business_operations")
        guarded = self._guard_feedback_analysis(session, analysis, patch, text, snapshot)
        changes = list(guarded._protocol_changes)
        for operation in operations:
            present = [change for change in changes if change.field == operation.path]
            if present:
                if any(not isinstance(change, ScalarChange) or change.op != "set"
                       or change.value != operation.value for change in present):
                    raise FormationFeedbackAmbiguousError([text], patch, reason_code="numeric_slot_conflict")
                continue
            raise FormationFeedbackAmbiguousError([text], patch, reason_code="missing_model_numeric_slot")
        try:
            validate_cross_field_changes(changes, session.brief)
            return analysis
        except ValueError as exc:
            raise FormationFeedbackAmbiguousError([text], patch, reason_code="conflicting_business_operations") from exc

    @staticmethod
    def _bare_member_action(text: str) -> str | None:
        object_ = r"(?:他|她|它|TA|那个|这个|那位|这位|其中一个)(?:Agent|成员|角色)?"
        action = r"(固定|保留|留住|留下|换掉|去掉|移除|排除|加入|加上)"
        suffix = r"(?:下来|到?(?:必选|必需|固定)(?:成员|角色|Agent)(?:列表)?)?"
        match = re.fullmatch(rf"(?:请|麻烦|帮我|请帮我)?(?:先)?(?:把)?{object_}(?:先)?{action}{suffix}(?:吧|一下)?|"
                             rf"(?:请|帮我)?(?:先)?{action}{object_}(?:吧|一下)?", text, re.I)
        if match:
            return next(value for value in match.groups() if value is not None)
        return None

    @staticmethod
    def _unbound_member_reference(text: str) -> bool:
        # A selected *team* is not a selected member. Bare pronouns carry no
        # object binding; persist the clarification so a subsequent name can
        # fill its pending operation using trusted dialogue history.
        return any(GroupFormationService._bare_member_action(clause) for clause in source_clauses(text)) or bool(
            re.search(r"(?:没|没有|尚未).{0,5}(?:说清|明确).{0,8}(?:谁|成员|对象)", text)
            and re.search(r"先问|请问|先.{0,3}澄清|不要替我指定", text))

    def _feedback_analysis_is_confident(self, session: GroupFormationSession,
                                        analysis: LLMGroupFormationAnalysis, text: str) -> bool:
        """A model's uncertainty cannot veto an independently proven number.

        Keep its original confidence for observability. Only a complete turn of
        literal numeric edits plus inert commentary qualifies; ordinary semantic
        changes still use the configured model-confidence threshold.
        """
        if analysis.confidence >= self._llm_minimum_confidence:
            return True
        changes = analysis._protocol_changes
        numeric_fields = {"constraints.minAgents", "constraints.maxAgents", "constraints.maxEstimatedCost", "maxRecommendations"}
        if (analysis._protocol_version != "v2" or analysis.decision != "active_session_feedback" or not changes
                or analysis.lifecycle_action != "none" or analysis.next_batch
                or analysis.selected_recommendation_number is not None or analysis.selected_recommendation_label
                or self._execution_deferred(text) or non_authorizing_change_text(text)
                or any(not isinstance(change, ScalarChange) or change.field not in numeric_fields
                       or not change_matches_full_source(change, text) for change in changes)):
            return False
        neutral = (
            r"(?:预算|成本|经费|费用|金额|人数|条件|要求)(?:上限)?(?:先|仍|依然)?(?:保持)?(?:照旧|不变|不用改|别动)|"
            r"(?:其他|其它|其余)(?:条件|要求|内容)?(?:都)?(?:保持)?(?:不变|照旧)|"
            r"(?:我)?(?:希望|想让|想要)?(?:这个|这支)?(?:团队|小组)(?:尽量|更|再)?(?:精干|精简|紧凑|小一些|小一点)|"
            r"(?:能|可以)(?:兼任|兼顾)的?工作让(?:同一位|同一个人|同一人)(?:兼着做|兼任|负责|处理)"
        )
        proved: dict[str, set[float]] = {}
        for clause in source_clauses(text):
            if re.fullmatch(neutral, clause):
                continue
            if non_authorizing_change_text(clause):
                return False
            operations = self._verified_explicit_count_operations(clause)
            raw = parse_feedback_patch(clause, current=session.current_recommendation,
                                       recommendation_revision=session.recommendation_revision)
            if not operations:
                if not feedback_has_complete_rule_coverage(clause, current=session.current_recommendation,
                                                          recommendation_revision=session.recommendation_revision):
                    return False
                operations = raw.operations
            remaining = clause
            for operation in operations:
                if operation.path not in numeric_fields:
                    return False
                value = operation.value.get("amount") if isinstance(operation.value, dict) else operation.value
                proved.setdefault(operation.path, set()).add(float(value))
                remaining = remaining.replace(operation.evidence, "", 1)
            if remaining.strip() and not re.fullmatch(r"(?:请|先|把|将|就好|了|吧|\s)+", remaining):
                return False
        return all(proved.get(change.field) == {float(change.value)} for change in changes)

    def _resolve_feedback_context(self, session: GroupFormationSession, text: str) -> tuple[GroupRecommendationResponse, str]:
        current = session.current_recommendation
        original_half = re.search(
            r"(?:预算|成本|经费|费用)(?:只剩|剩下|降到|减为|减少到|压到|砍到)?(?:最初|最早|原始|开始)(?:的)?一半(?:了)?",
            text,
        )
        if original_half:
            first = self._history_snapshot(session, 1)
            initial = first.response.brief.constraints if first else None
            reason = ("relative_budget_basis_unavailable" if initial is None or initial.max_estimated_cost is None
                      else "relative_budget_currency_mismatch" if initial.currency.upper() != session.brief.constraints.currency.upper()
                      else None)
            if reason:
                raise FormationFeedbackAmbiguousError([text], FormationFeedbackPatch(operations=[
                    FeedbackOperation(operation="clear_selection", evidence="unavailable historical budget")]), reason_code=reason)
            current = current.model_copy(deep=True)
            current.brief.constraints.max_estimated_cost = initial.max_estimated_cost
            # Resolve only the arithmetic reference; leave every other
            # clause untouched for complete-coverage/LLM interpretation.
            text = text[:original_half.start()] + "预算减半" + text[original_half.end():]
        if re.search(r"(?:保留|加入|加回|需要).{0,8}(?:上一版|上个版本|之前版本)", text):
            previous = self._history_snapshot(session, session.recommendation_revision - 1)
            if previous:
                prior = previous.response
                current = current.model_copy(update={"recommendations": [*current.recommendations, *prior.recommendations]})
                text = re.sub(r"(?:上一版|上个版本|之前版本)(?:的)?", "", text)
        # A bare name can fill the object of a specific unanswered adjustment.
        # It cannot manufacture an action from a generic question or explanation.
        known_names = {name.casefold(): agent.agent_id for team in current.recommendations
                       for agent in team.agents for name in (agent.agent_id, agent.display_name)}
        selected_id = known_names.get(text.strip().casefold())
        if selected_id:
            events = list(reversed(self._require_store().list_formation_events(session.id, recent=True, limit=20)))
            for event in events:
                if event["session_revision"] != session.revision:
                    break
                payload = event.get("payload", {})
                if event.get("event_type") != "dialogue_response" or payload.get("kind") != "clarification":
                    continue
                prior_text = str(payload.get("sourceText", "")).strip()
                operation = self._bare_member_action(prior_text.rstrip("。！!？?"))
                if operation:
                    text = ("保留" if operation in {"固定", "留下", "留住"} else operation) + selected_id
                break
        return current, text

    @staticmethod
    def _brief_changes(before: GroupBrief, after: GroupBrief) -> list[str]:
        labels = {"minAgents": "最少成员数", "maxAgents": "最多成员数", "maxEstimatedCost": "预算上限",
                  "currency": "预算币种", "language": "语言", "region": "地区", "dataClassification": "数据级别",
                  "networkAccess": "联网要求", "maxToolEffect": "工具操作范围"}
        old, new = before.constraints.model_dump(by_alias=True), after.constraints.model_dump(by_alias=True)
        changes = [f"{labels[key]}：{old[key]} → {new[key]}" for key in old if old[key] != new[key]]
        if (old["minAgents"] != new["minAgents"]
                and "new_upper_bound_replaces_size_preference" in after.interpretation_trace.rationale):
            changes.append(f"已按新的上限解除之前扩编或固定人数带来的规模要求，当前最低人数为 {new['minAgents']} 位。")
        for key, label in (("required_agent_ids", "必须保留的成员"), ("excluded_agent_ids", "排除的成员")):
            if getattr(before, key) != getattr(after, key):
                changes.append(f"{label}：{'、'.join(getattr(after, key)) or '无'}")
        if before.required_capabilities != after.required_capabilities:
            changes.append("已更新必需能力，其他未指定的条件保持不变。")
        if before.max_recommendations != after.max_recommendations:
            changes.append(f"推荐方案上限：{before.max_recommendations} → {after.max_recommendations}")
        if before.goal != after.goal:
            changes.append(f"协作目标：{after.goal}")
        return changes

    @staticmethod
    def confirmation_requires_clarification(session: GroupFormationSession, text: str,
                                          analysis: LLMGroupFormationAnalysis) -> bool:
        """Shared confirmation gate for standalone dialogue and scenario routing."""
        if analysis.decision != "confirm_group_formation" or not session.selected_recommendation_id:
            return True
        if GroupFormationService._execution_deferred(text):
            return True
        # The model cannot turn negation, hypotheticals or ordinary chat into
        # creation authority, even when it omits contradictory delta fields.
        if re.search(r"不要|别|不必|暂不|先不|不能|无需|取消|等等|再看看|考虑|想想|假设|如果|假如|万一|演示|示例|能否|能不能|是否|do not|don't|not yet|wait|suppose", text, re.I):
            return True
        if not re.search(r"确认|同意|可以|开始|就按|按.{0,8}(?:来|建)|照.{0,8}(?:来|建)|请落实|拉起来|建吧|创建|建群|confirm|create|go ahead", text, re.I):
            return True
        if re.search(r"(?:预算|成本|人数|成员|角色|方案).{0,8}(?:改|换|增|减|删|调整)|"
                     r"(?:改|换|增|減|删|调整).{0,8}(?:预算|成本|人数|成员|角色|方案)", text):
            return True
        teams = session.current_recommendation.recommendations
        selected = next((team for team in teams if team.id == session.selected_recommendation_id), None)
        number = analysis.selected_recommendation_number
        if (number is not None and (number > len(teams) or teams[number - 1].id != session.selected_recommendation_id)
                or analysis.selected_recommendation_label and (selected is None or selected.label != analysis.selected_recommendation_label)):
            return True
        if (analysis.changed_fields or analysis.lifecycle_action != "none" or analysis.next_batch
                or text.rstrip().endswith(("吗", "吗？", "吗?"))
                or re.search(r"为什么|为何|解释|另外|同时|暂时|先不|再想", text)):
            return True
        current_constraints = session.brief.constraints.model_dump()
        if any(value != current_constraints[key]
               for key, value in analysis.constraints.model_dump(exclude_none=True).items()):
            return True
        checks = ((analysis.required_agent_ids, session.brief.required_agent_ids),
                  (analysis.excluded_agent_ids, session.brief.excluded_agent_ids),
                  (analysis.required_capability_ids, [item.id for item in session.brief.required_capabilities]),
                  (analysis.excluded_capability_ids, session.brief.excluded_capabilities))
        return any(set(proposed) - set(current) for proposed, current in checks) or (
            analysis.max_recommendations is not None and analysis.max_recommendations != session.brief.max_recommendations
        )

    @staticmethod
    def _is_pure_explanation(text: str) -> bool:
        """A reason question only shortcuts when every clause stays read-only."""
        clauses = [part.strip() for part in re.split(r"[，,。；;！？!?]", text) if part.strip()]
        for clause in clauses:
            if re.fullmatch(r"(?:预算|成本|人数|条件|方案)(?:不会|不要|不应)(?:因此)?(?:修改|变化|改变|变动)(?:吧|吗)?", clause):
                continue
            if not re.fullmatch(
                r"(?:请)?(?:为什么|为何|怎么只有|为啥|解释|说明一下|说说|能否解释).+|"
                r".{0,12}(?:各自|分别).{0,8}(?:负责什么|做什么)|.{0,12}推荐.{0,8}(?:理由|原因)",
                clause,
            ):
                return False
            if re.search(r"(?:顺便|同时|另外|再帮我|请帮我|把).{0,30}(?:改|换|加|减|移除|保留)", clause):
                return False
        return bool(clauses)

    @staticmethod
    def _explain_recommendation(session: GroupFormationSession) -> str:
        teams = session.current_recommendation.recommendations
        if not teams:
            return "当前没有满足条件的完整方案，能力缺口：" + "、".join(session.current_recommendation.capability_gaps)
        team = next((item for item in teams if item.id == session.selected_recommendation_id), teams[0])
        members = "；".join(f"{agent.display_name}：{agent.reason}" for agent in team.agents)
        return f"当前方案围绕“{session.brief.goal}”分工：{members}。必需能力覆盖 {team.required_coverage:.0%}，预计成本 {team.estimated_cost:g} {team.currency}。推荐数量是上限，满足覆盖要求后不会添加没有额外贡献的成员。"

    async def interpret_session_action_async(
        self,
        session: GroupFormationSession,
        text: str,
        *,
        force_mock: bool = False,
        return_meta: bool = False,
    ) -> LLMGroupFormationAnalysis | tuple[LLMGroupFormationAnalysis, dict[str, Any]] | None:
        """Classify a narrow active-session action without mutating state."""
        if self._feedback_reference_issue(session, text) or self._execution_deferred(text) or self._unbound_member_reference(text):
            result = LLMGroupFormationAnalysis(decision="clarify_group_formation", confidence=1,
                clarification_questions=["请使用当前有效方案编号，并将选择和修改分开确认。"])
            return (result, {"llm_called": False, "provider": "deterministic"}) if return_meta else result
        interpreter = self.language_interpreter
        if interpreter is None:
            return None
        try:
            snapshot = self._llm_safe_snapshot(
                self.directory.snapshot(), brief=self._feedback_catalog_brief(session.brief), tenant_id=session.tenant_id,
                platform=session.platform, requester_id=session.requester_id,
                requester_permissions=session.requester_permissions,
            )
            analysis, _meta = await interpreter.interpret_feedback(
                text=text,
                current=session.current_recommendation,
                snapshot=snapshot,
                force_mock=force_mock,
                dialogue_context=self.dialogue_context(session, snapshot=snapshot),
            )
        except Exception:
            return None
        if not self._feedback_analysis_is_confident(session, analysis, text):
            return None
        return (analysis, _meta) if return_meta else analysis

    @property
    def _llm_minimum_confidence(self) -> float:
        if self.language_interpreter is None:
            # An explicitly supplied analysis is a supported host integration
            # path even without an interpreter instance. Use the same gate.
            try:
                return min(.95, max(.5, float(os.getenv("GM_GROUP_FORMATION_LLM_MIN_CONFIDENCE", ".72"))))
            except ValueError:
                return .72
        return self.language_interpreter.minimum_confidence

    @staticmethod
    def _llm_safe_snapshot(
        snapshot: AgentDirectorySnapshot,
        *,
        brief: GroupBrief,
        tenant_id: str,
        platform: str,
        requester_id: str,
        requester_permissions: list[str],
    ) -> AgentDirectorySnapshot:
        """Remove policy-ineligible Agent metadata before an external LLM call.

        The deterministic recommender still evaluates a fresh complete snapshot.
        This projection exists to ensure private, cross-tenant, unauthorized, or
        otherwise unusable Agent descriptions never enter the semantic prompt.
        """
        visible_agents = [
            agent
            for agent in snapshot.agents
            if agent_hard_filter_reason(
                agent,
                brief,
                tenant_id=tenant_id,
                platform=platform,
                requester_id=requester_id,
                requester_permissions=requester_permissions,
            )
            is None
        ]
        return snapshot.model_copy(update={"agents": visible_agents})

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
        lines = [
            f"协作需求背景：{response.brief.goal}",
            f"当前生效人数限制：{response.brief.constraints.min_agents}–{response.brief.constraints.max_agents} 位 Agent。"
            "需求背景中的旧人数或预算描述不覆盖当前条件；上限不表示必须配满。",
            "当前仅生成并保存组队方案，不会自动创建群或邀请成员。",
        ]
        if not response.recommendations:
            gaps = "、".join(response.capability_gaps) or "所需能力"
            lines.append(f"当前条件已保存，但目录中没有满足这些条件的可用组合，待解决能力：{gaps}。"
                         "没有自动放宽人数、预算、安全限制或移除必选成员；可以调整人数或明确调整要保留的分工/成员。")
            return "\n".join(lines)
        if all(team.missing_required_capabilities for team in response.recommendations):
            lines.append("当前人数限制已生效，但还不能同时覆盖全部必需分工。原分工要求已保留，"
                         "下面是部分覆盖的备选，不能直接确认建群；可以调整人数，或明确哪些分工可以取消。")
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
                f"已选择方案：{'、'.join(names)}。回复“确认建群”后会检查并执行建群计划；"
                "仅策略要求时需要额外审批，也可以继续调整或说“取消”。"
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
        *,
        reason_code: str = "clarification_requested",
    ) -> None:
        super().__init__("group_formation_feedback_ambiguous")
        self.references = references
        self.patch = patch
        self.reason_code = sanitize_feedback_reason(reason_code) or "clarification_requested"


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
        JsonAgentDirectory(path),
        store=store,
        language_interpreter=GroupFormationLLMInterpreter(),
    )
