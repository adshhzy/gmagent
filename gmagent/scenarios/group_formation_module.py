from __future__ import annotations

import os
import re
from contextlib import nullcontext

from ..group_formation.feedback import parse_feedback_patch
from ..group_formation.provisioning import (
    GroupProvisioningService,
    ProvisioningApprovalRequiredError,
    ProvisioningStateError,
)
from ..group_formation.schema import (
    GroupFormationFeedbackRequest,
    GroupFormationSession,
    GroupFormationSessionCreateRequest,
    GroupProvisioningPlan,
)
from ..group_formation.service import (
    FormationFeedbackAmbiguousError,
    FormationStateError,
    GroupFormationService,
)
from .module_runtime import (
    ScenarioClaim,
    ScenarioDecisionProjection,
    ScenarioDispatchContext,
    ScenarioDispatchResult,
    ScenarioInstanceProjection,
    ScenarioModuleDescriptor,
)


GROUP_FORMATION_SCENARIO_TYPE = "collaboration.group_formation"


def _env_bool(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _is_provisioning_confirmation(text: str) -> bool:
    return re.fullmatch(
        r"\s*(?:确认建群|确认并建群|开始建群|创建这个群|就按这个建群|"
        r"按这个方案建群)\s*[。！!]?\s*",
        str(text or ""),
    ) is not None


def _is_explicit_new_formation_request(text: str) -> bool:
    """Distinguish a fresh group request from feedback on the active session."""
    return re.search(
        r"(?:重新|另外|另行|新开|再)\s*(?:帮我)?\s*"
        r"(?:拉|建|创建|新建|组建).{0,12}(?:群|团队|小组)|"
        r"(?:拉|建|创建|新建|组建)\s*(?:一个|个)?\s*新(?:的)?\s*"
        r"(?:Agent|智能体|机器人|助手)?.{0,4}(?:群|团队|小组)",
        str(text or ""),
        re.I,
    ) is not None


def _is_semantic_session_feedback_candidate(text: str) -> bool:
    """Narrow LLM gate for free-form feedback on an active formation session."""

    normalized = " ".join(str(text or "").strip().split())
    if not normalized or len(normalized) > 1_000:
        return False
    has_session_object = re.search(
        r"当前|刚才|这个|这组|这个方案|推荐|方案|阵容|组合|团队|Agent",
        normalized,
        re.I,
    )
    has_change_signal = re.search(
        r"单薄|丰富|调整|修改|换|更多|更少|增加|减少|加入|去掉|不要|"
        r"需要|希望|偏向|成本|速度|质量|联网|专业|角色|方案",
        normalized,
        re.I,
    )
    return bool(has_session_object and has_change_signal)


class GroupFormationScenarioModule:
    """Interactive special-scenario adapter over the existing formation services.

    It owns scenario matching and state transitions, while the underlying services
    continue to own their dedicated session/provisioning persistence models.
    """

    _descriptor = ScenarioModuleDescriptor(
        scenarioType=GROUP_FORMATION_SCENARIO_TYPE,
        version="1.0.0",
        title="自然语言 Agent 建群",
        moduleKind="interactive",
        triggerMode="pre_intent",
        stateModel="dedicated",
        capabilities=[
            "natural_language_trigger",
            "llm_semantic_understanding",
            "agent_recommendation",
            "revisioned_feedback",
            "team_selection",
            "controlled_provisioning",
        ],
        uiRenderer="group_formation",
    )

    def __init__(
        self,
        formation_service: GroupFormationService,
        provisioning_service: GroupProvisioningService,
    ) -> None:
        self.formation_service = formation_service
        self.provisioning_service = provisioning_service

    @property
    def descriptor(self) -> ScenarioModuleDescriptor:
        return self._descriptor

    def precheck(
        self,
        context: ScenarioDispatchContext,
    ) -> ScenarioClaim | None:
        """Return a read-only ownership claim before any session mutation.

        Merely having an active formation session never claims ordinary chat.
        An unthreaded message must parse as deterministic feedback; ambiguous
        prose is left to the generic intent pipeline.
        """

        if context.requester_type != "human" or context.has_attachments:
            return None
        if _is_provisioning_confirmation(context.text):
            session = self._related_session(context)
            if session is None:
                return None
            return ScenarioClaim(
                scenario_type=GROUP_FORMATION_SCENARIO_TYPE,
                status="ready",
                action="confirm_provisioning",
                rule_score=1.0,
                confidence=1.0,
                strength=(
                    "correlated_session"
                    if context.reply_to_message_id
                    else "deterministic_feedback"
                ),
                reason_codes=("group_provisioning_confirmation",),
                parameters={"session": session},
                priority=100,
            )

        intent = self.formation_service.detect_intent(context.text)
        if not _is_explicit_new_formation_request(context.text):
            session = self._related_session(context)
            if session is not None:
                patch = parse_feedback_patch(
                    context.text,
                    current=session.current_recommendation,
                    recommendation_revision=session.recommendation_revision,
                )
                deterministic = not patch.ambiguous_references and bool(
                    patch.operations
                )
                if deterministic or context.reply_to_message_id:
                    return ScenarioClaim(
                        scenario_type=GROUP_FORMATION_SCENARIO_TYPE,
                        status="ready",
                        action="session_feedback",
                        rule_score=1.0 if context.reply_to_message_id else 0.98,
                        confidence=1.0,
                        strength=(
                            "correlated_session"
                            if context.reply_to_message_id
                            else "deterministic_feedback"
                        ),
                        reason_codes=("group_formation_session_feedback",),
                        parameters={"session": session},
                        priority=100,
                    )
                if _is_semantic_session_feedback_candidate(context.text):
                    return ScenarioClaim(
                        scenario_type=GROUP_FORMATION_SCENARIO_TYPE,
                        status="ready",
                        action="session_feedback",
                        rule_score=0.74,
                        confidence=0.74,
                        strength="semantic_candidate",
                        reason_codes=(
                            "group_formation_feedback_semantic_candidate",
                        ),
                        parameters={"session": session},
                        priority=70,
                    )

        if intent.matched:
            return ScenarioClaim(
                scenario_type=GROUP_FORMATION_SCENARIO_TYPE,
                status="ready",
                action="start",
                rule_score=intent.confidence,
                confidence=intent.confidence,
                strength="explicit_action",
                reason_codes=tuple(intent.reason_codes),
                evidence_spans=(context.text,),
                parameters={"purpose": intent.purpose, "deterministic": True},
                priority=80,
            )
        if not self.formation_service.is_llm_candidate(context.text):
            return None
        return ScenarioClaim(
            scenario_type=GROUP_FORMATION_SCENARIO_TYPE,
            status="candidate",
            action="start",
            rule_score=0.58,
            confidence=0.58,
            strength="semantic_candidate",
            reason_codes=("group_formation_semantic_candidate",),
            evidence_spans=(context.text,),
            parameters={"purpose": context.text, "deterministic": False},
            requires_llm=True,
            priority=50,
        )

    async def refine(
        self,
        context: ScenarioDispatchContext,
        claim: ScenarioClaim,
        *,
        force_mock: bool = False,
    ) -> ScenarioClaim | None:
        """Use at most one catalog-aware LLM pass for a weak formation claim."""

        if not claim.requires_llm:
            return claim
        with self._directory_scope(context):
            prepared = await self.formation_service.prepare_session_async(
                self._session_request(context, context.text),
                force_mock=force_mock,
                require_detected_intent=True,
            )
        if prepared is None:
            return None
        normalized, response = prepared
        trace = response.brief.interpretation_trace
        return ScenarioClaim(
            scenario_type=claim.scenario_type,
            status="ready",
            action="start",
            rule_score=claim.rule_score,
            confidence=(
                trace.confidence
                or self.formation_service._llm_minimum_confidence
            ),
            strength="semantic_candidate",
            reason_codes=("llm_group_formation_request",),
            evidence_spans=claim.evidence_spans,
            parameters={
                "purpose": context.text,
                "deterministic": False,
                "preparedRequest": normalized,
                "preparedResponse": response,
            },
            requires_llm=False,
            priority=claim.priority,
        )

    def handle(
        self,
        context: ScenarioDispatchContext,
        claim: ScenarioClaim,
    ) -> ScenarioDispatchResult | None:
        if claim.action == "confirm_provisioning":
            return self._confirm_provisioning(context)
        if claim.action == "session_feedback":
            session = claim.parameters.get("session")
            if not isinstance(session, GroupFormationSession):
                return None
            try:
                updated = self.formation_service.apply_feedback(
                    session.id,
                    self._feedback_request(context, session),
                )
            except FormationFeedbackAmbiguousError:
                return self._clarification_result(context, session)
            except FormationStateError:
                return None
            return self._formation_result(
                context,
                updated,
                reason_codes=claim.reason_codes,
                confidence=claim.confidence,
            )
        if claim.action != "start":
            return None
        with self._directory_scope(context):
            session = self.formation_service.create_session(
                self._session_request(
                    context,
                    str(claim.parameters.get("purpose") or context.text),
                )
            )
        return self._formation_result(
            context,
            session,
            reason_codes=claim.reason_codes,
            confidence=claim.confidence,
        )

    async def handle_async(
        self,
        context: ScenarioDispatchContext,
        claim: ScenarioClaim,
        *,
        force_mock: bool = False,
    ) -> ScenarioDispatchResult | None:
        if claim.action == "confirm_provisioning":
            return self._confirm_provisioning(context)
        if claim.action == "session_feedback":
            session = claim.parameters.get("session")
            if not isinstance(session, GroupFormationSession):
                return None
            try:
                updated = await self.formation_service.apply_feedback_async(
                    session.id,
                    self._feedback_request(context, session),
                    force_mock=force_mock,
                )
            except FormationFeedbackAmbiguousError:
                if not context.reply_to_message_id:
                    return None
                return self._clarification_result(context, session)
            except FormationStateError:
                return None
            return self._formation_result(
                context,
                updated,
                reason_codes=claim.reason_codes,
                confidence=claim.confidence,
            )
        if claim.action != "start":
            return None
        prepared_request = claim.parameters.get("preparedRequest")
        prepared_response = claim.parameters.get("preparedResponse")
        if prepared_request is not None and prepared_response is not None:
            session = self.formation_service.create_prepared_session(
                prepared_request,
                prepared_response,
            )
        elif _env_bool(
            "GM_SPECIAL_SCENARIO_ENRICH_STRONG_GROUP_FORMATION",
            True,
        ):
            with self._directory_scope(context):
                session = await self.formation_service.create_session_async(
                    self._session_request(
                        context,
                        str(claim.parameters.get("purpose") or context.text),
                    ),
                    force_mock=force_mock,
                    require_detected_intent=False,
                )
            if session is None:
                return None
        else:
            session = self.formation_service.create_session(
                self._session_request(
                    context,
                    str(claim.parameters.get("purpose") or context.text),
                )
            )
        return self._formation_result(
            context,
            session,
            reason_codes=claim.reason_codes,
            confidence=claim.confidence,
        )

    def _related_session(
        self,
        context: ScenarioDispatchContext,
    ) -> GroupFormationSession | None:
        include_inactive = bool(
            re.fullmatch(
                r"\s*(?:恢复|继续|继续推荐|接着选|重新开始)\s*",
                context.text,
            )
        )
        return self.formation_service.find_session_for_message(
            origin_group_key=context.origin_group_key,
            requester_id=context.requester_id,
            reply_to_message_id=context.reply_to_message_id,
            include_inactive=include_inactive,
        )

    def _directory_scope(self, context: ScenarioDispatchContext):
        use_members = getattr(self.formation_service.directory, "use_members", None)
        return use_members(context.group_members) if callable(use_members) else nullcontext()

    @staticmethod
    def _session_request(
        context: ScenarioDispatchContext,
        purpose: str,
    ) -> GroupFormationSessionCreateRequest:
        return GroupFormationSessionCreateRequest(
            tenant_id=context.tenant_id,
            platform=context.platform,
            purpose=purpose,
            requester_id=context.requester_id,
            requester_permissions=list(context.requester_permissions),
            source_message_id=context.message_id,
            origin_group_key=context.origin_group_key,
        )

    @staticmethod
    def _feedback_request(
        context: ScenarioDispatchContext,
        session: GroupFormationSession,
    ) -> GroupFormationFeedbackRequest:
        return GroupFormationFeedbackRequest(
            expected_revision=session.revision,
            text=context.text,
            actor_id=context.requester_id,
            source_message_id=context.message_id,
        )

    def try_handle(
        self,
        context: ScenarioDispatchContext,
    ) -> ScenarioDispatchResult | None:
        if context.requester_type != "human" or context.has_attachments:
            return None
        if _is_provisioning_confirmation(context.text):
            return self._confirm_provisioning(context)

        intent = self.formation_service.detect_intent(context.text)
        session: GroupFormationSession | None = None
        explicit_session_reply = bool(context.reply_to_message_id)
        if not _is_explicit_new_formation_request(context.text):
            include_inactive = bool(
                re.search(r"^(?:恢复|继续|继续推荐|接着选|重新开始)$", context.text)
            )
            session = self.formation_service.find_session_for_message(
                origin_group_key=context.origin_group_key,
                requester_id=context.requester_id,
                reply_to_message_id=context.reply_to_message_id,
                include_inactive=include_inactive,
            )
            if session is not None:
                patch = parse_feedback_patch(
                    context.text,
                    current=session.current_recommendation,
                    recommendation_revision=session.recommendation_revision,
                )
                if not patch.ambiguous_references or explicit_session_reply:
                    try:
                        session = self.formation_service.apply_feedback(
                            session.id,
                            GroupFormationFeedbackRequest(
                                expected_revision=session.revision,
                                text=context.text,
                                actor_id=context.requester_id,
                                source_message_id=context.message_id,
                            ),
                        )
                    except FormationFeedbackAmbiguousError:
                        return self._clarification_result(context, session)
                    except FormationStateError:
                        return None
                    return self._formation_result(
                        context,
                        session,
                        reason_codes=("group_formation_session_feedback",),
                        confidence=1.0,
                    )
        if not intent.matched:
            return None
        session = self.formation_service.create_session(
            GroupFormationSessionCreateRequest(
                tenant_id=context.tenant_id,
                platform=context.platform,
                purpose=intent.purpose,
                requester_id=context.requester_id,
                requester_permissions=list(context.requester_permissions),
                source_message_id=context.message_id,
                origin_group_key=context.origin_group_key,
            )
        )
        reason_codes = tuple(intent.reason_codes)
        confidence = intent.confidence
        return self._formation_result(
            context,
            session,
            reason_codes=reason_codes,
            confidence=confidence,
        )

    async def try_handle_async(
        self,
        context: ScenarioDispatchContext,
        *,
        force_mock: bool = False,
    ) -> ScenarioDispatchResult | None:
        """LLM-enhanced path used by asynchronous IM/API runtimes.

        The synchronous path remains deterministic for compatibility with
        direct domain-service callers and administrative projections.
        """
        if context.requester_type != "human" or context.has_attachments:
            return None
        if _is_provisioning_confirmation(context.text):
            return self._confirm_provisioning(context)

        intent = self.formation_service.detect_intent(context.text)
        explicit_session_reply = bool(context.reply_to_message_id)
        if not _is_explicit_new_formation_request(context.text):
            include_inactive = bool(
                re.search(r"^(?:恢复|继续|继续推荐|接着选|重新开始)$", context.text)
            )
            session = self.formation_service.find_session_for_message(
                origin_group_key=context.origin_group_key,
                requester_id=context.requester_id,
                reply_to_message_id=context.reply_to_message_id,
                include_inactive=include_inactive,
            )
            if session is not None:
                try:
                    session = await self.formation_service.apply_feedback_async(
                        session.id,
                        GroupFormationFeedbackRequest(
                            expected_revision=session.revision,
                            text=context.text,
                            actor_id=context.requester_id,
                            source_message_id=context.message_id,
                        ),
                        force_mock=force_mock,
                    )
                except FormationFeedbackAmbiguousError:
                    if not explicit_session_reply:
                        return None
                    return self._clarification_result(context, session)
                except FormationStateError:
                    return None
                return self._formation_result(
                    context,
                    session,
                    reason_codes=("group_formation_session_feedback",),
                    confidence=1.0,
                )

        if (
            not intent.matched
            and not self.formation_service.is_llm_candidate(context.text)
        ):
            return None
        session = await self.formation_service.create_session_async(
            GroupFormationSessionCreateRequest(
                tenant_id=context.tenant_id,
                platform=context.platform,
                purpose=context.text,
                requester_id=context.requester_id,
                requester_permissions=list(context.requester_permissions),
                source_message_id=context.message_id,
                origin_group_key=context.origin_group_key,
            ),
            force_mock=force_mock,
            require_detected_intent=True,
        )
        if session is None:
            return None
        llm_trace = session.brief.interpretation_trace
        llm_only = not intent.matched and llm_trace.mode == "structured_llm"
        return self._formation_result(
            context,
            session,
            reason_codes=(
                ("llm_group_formation_request",)
                if llm_only
                else tuple(intent.reason_codes)
            ),
            confidence=(
                llm_trace.confidence or 0.72
                if llm_only
                else intent.confidence
            ),
        )

    def project_instance(self, instance_id: str) -> ScenarioInstanceProjection | None:
        if instance_id.startswith("gfs_"):
            try:
                session = self.formation_service.get_session(instance_id)
            except KeyError:
                return None
            if not isinstance(session, GroupFormationSession):
                session = session.session
            return self._session_projection(session)
        try:
            plan = self.provisioning_service.get_plan(instance_id)
        except KeyError:
            return None
        if not isinstance(plan, GroupProvisioningPlan):
            plan = plan.plan
        return self._plan_projection(plan)

    def _confirm_provisioning(
        self,
        context: ScenarioDispatchContext,
    ) -> ScenarioDispatchResult | None:
        selected_session = self.formation_service.find_session_for_message(
            origin_group_key=context.origin_group_key,
            requester_id=context.requester_id,
            reply_to_message_id=context.reply_to_message_id,
        )
        if selected_session is None:
            return None
        if selected_session.status != "selected":
            return self._provisioning_result(
                context,
                plan=None,
                session=selected_session,
                content="请先在当前组队会话中选择一个完整方案，再确认建群。",
                reason_codes=("group_provisioning_selection_required",),
            )
        try:
            plan = self.provisioning_service.confirm_session(
                selected_session,
                actor_id=context.requester_id,
                actor_permissions=list(context.requester_permissions),
                source_message_id=context.message_id,
            )
        except (ProvisioningApprovalRequiredError, ProvisioningStateError) as exc:
            return self._provisioning_result(
                context,
                plan=None,
                session=selected_session,
                content=f"建群计划暂时无法执行：{exc}。",
                reason_codes=("group_provisioning_blocked",),
            )
        return self._provisioning_result(
            context,
            plan=plan,
            session=selected_session,
            content=self.provisioning_service.render_plan_message(plan),
            reason_codes=(f"group_provisioning_{plan.status}",),
        )

    def _formation_result(
        self,
        context: ScenarioDispatchContext,
        session: GroupFormationSession,
        *,
        reason_codes: tuple[str, ...],
        confidence: float,
    ) -> ScenarioDispatchResult:
        return ScenarioDispatchResult(
            descriptor=self.descriptor,
            projection=self._session_projection(session),
            route="group_formation",
            content=self.formation_service.render_session_message(session),
            reason_codes=reason_codes,
            confidence=confidence,
            decision=ScenarioDecisionProjection(
                action="suggest_agent_task",
                external_action="suggest_agent",
                internal_policy="observe",
                state_effect="none",
                reason="phase-two revisioned Agent team formation session",
                source="group_formation",
            ),
            matched_signal="group_formation",
            prefilter_reason="group_formation_session",
            routing_context={
                "groupFormationSessionId": session.id,
                "sessionRevision": session.revision,
                "recommendationRevision": session.recommendation_revision,
            },
            message_metadata={"groupFormationSessionId": session.id},
            compatibility_payload={
                "groupFormation": session.model_dump(by_alias=True),
                "recommendation": session.current_recommendation.model_dump(
                    by_alias=True
                ),
            },
        )

    def _clarification_result(
        self,
        context: ScenarioDispatchContext,
        session: GroupFormationSession,
    ) -> ScenarioDispatchResult:
        return ScenarioDispatchResult(
            descriptor=self.descriptor,
            projection=self._session_projection(session, phase="clarification"),
            route="group_formation",
            content=(
                "我没能把这条回复映射为明确的组队调整。你可以说“最多两个”、"
                "“不要联网”、“再给我更多方案”、“加入更多 Agent”、"
                "“换一批”或“选第二个方案”。"
            ),
            reason_codes=("group_formation_feedback_ambiguous",),
            confidence=1.0,
            decision=ScenarioDecisionProjection(
                action="ask_clarification",
                external_action="group_message",
                internal_policy="clarify",
                state_effect="none",
                reason="group formation feedback is ambiguous",
                source="group_formation",
            ),
            matched_signal="group_formation",
            prefilter_reason="group_formation_feedback_ambiguous",
            routing_context={"groupFormationSessionId": session.id},
            message_metadata={"groupFormationSessionId": session.id},
        )

    def _provisioning_result(
        self,
        context: ScenarioDispatchContext,
        *,
        plan: GroupProvisioningPlan | None,
        session: GroupFormationSession | None,
        content: str,
        reason_codes: tuple[str, ...],
    ) -> ScenarioDispatchResult:
        projection = (
            self._plan_projection(plan)
            if plan is not None
            else ScenarioInstanceProjection(
                scenarioType=GROUP_FORMATION_SCENARIO_TYPE,
                moduleKind="interactive",
                moduleVersion=self.descriptor.version,
                instanceId=session.id if session else None,
                rootInstanceId=session.id if session else None,
                phase="provisioning",
                status="blocked" if session else "selection_required",
                revision=session.revision if session else None,
                originGroupKey=context.origin_group_key,
                uiRenderer=self.descriptor.ui_renderer,
            )
        )
        routing_context: dict[str, object] = {}
        metadata: dict[str, object] = {}
        compatibility: dict[str, object] = {}
        if plan is not None:
            routing_context = {
                "groupFormationSessionId": plan.session_id,
                "groupProvisioningPlanId": plan.id,
                "planRevision": plan.revision,
            }
            metadata = {
                "groupFormationSessionId": plan.session_id,
                "groupProvisioningPlanId": plan.id,
            }
            compatibility["groupProvisioning"] = plan.model_dump(by_alias=True)
        return ScenarioDispatchResult(
            descriptor=self.descriptor,
            projection=projection,
            route="group_provisioning",
            content=content,
            reason_codes=reason_codes,
            confidence=1.0,
            decision=ScenarioDecisionProjection(
                action="provision_agent_group",
                external_action="group_message",
                internal_policy="execute" if plan is not None else "clarify",
                state_effect="group_provisioning",
                reason="phase-three controlled Agent group provisioning",
                source="group_provisioning",
            ),
            matched_signal="group_provisioning",
            prefilter_reason="group_provisioning_confirmation",
            routing_context=routing_context,
            message_metadata=metadata,
            compatibility_payload=compatibility,
        )

    def _session_projection(
        self,
        session: GroupFormationSession,
        *,
        phase: str = "formation",
    ) -> ScenarioInstanceProjection:
        return ScenarioInstanceProjection(
            scenarioType=GROUP_FORMATION_SCENARIO_TYPE,
            moduleKind="interactive",
            moduleVersion=self.descriptor.version,
            instanceId=session.id,
            rootInstanceId=session.id,
            phase=phase,
            status=session.status,
            revision=session.revision,
            originGroupKey=session.origin_group_key,
            uiRenderer=self.descriptor.ui_renderer,
            attributes={"recommendationRevision": session.recommendation_revision},
        )

    def _plan_projection(
        self,
        plan: GroupProvisioningPlan,
    ) -> ScenarioInstanceProjection:
        try:
            session = self.formation_service.get_session(plan.session_id)
        except KeyError:
            origin_group_key = None
        else:
            if not isinstance(session, GroupFormationSession):
                session = session.session
            origin_group_key = session.origin_group_key
        return ScenarioInstanceProjection(
            scenarioType=GROUP_FORMATION_SCENARIO_TYPE,
            moduleKind="interactive",
            moduleVersion=self.descriptor.version,
            instanceId=plan.id,
            rootInstanceId=plan.session_id,
            phase="provisioning",
            status=plan.status,
            revision=plan.revision,
            originGroupKey=origin_group_key,
            uiRenderer=self.descriptor.ui_renderer,
            attributes={
                "externalGroupId": plan.external_group_id,
                "groupKey": plan.group_key,
            },
        )
