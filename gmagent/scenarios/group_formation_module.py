from __future__ import annotations

import asyncio
import os
import re
from dataclasses import replace

from ..integration_store import ProvisioningRevisionConflictError

from ..group_formation.feedback import parse_feedback_patch
from ..group_formation.provisioning import (
    GroupProvisioningService,
    ProvisioningApprovalRequiredError,
    ProvisioningStateError,
)
from ..group_formation.schema import (
    GroupFormationDialogueResponse,
    GroupFormationFeedbackRequest,
    GroupFormationSelectionRequest,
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
        r"按这个方案建群|"
        r"(?:按|用)?\s*(?:第\s*[一二三四五12345]\s*(?:套|个)?|这个|当前|"
        r"刚才(?:那个)?)?\s*(?:方案)?\s*(?:直接|现在)?\s*"
        r"(?:建群|拉群|创建(?:这个)?群)|"
        r"(?:可以|行|好|没问题|同意|确定)\s*[，,]?\s*"
        r"(?:就这样|就这些|按这个|照这个)?\s*[，,]?\s*"
        r"(?:建群|拉起来|组起来|创建(?:这个)?群)|"
        r"(?:拉起来|组起来))\s*[。！!吧]?\s*",
        str(text or ""),
        re.I,
    ) is not None


def _is_semantic_confirmation_candidate(text: str) -> bool:
    normalized = " ".join(str(text or "").strip().split())
    if not normalized or len(normalized) > 300:
        return False
    approval = re.search(
        r"可以|行|好|没问题|同意|确认|确定|认可|就这么|照此|按这个|"
        r"落地|落实|执行",
        normalized,
        re.I,
    )
    action = re.search(
        r"建群|拉群|创建|拉起来|组起来|开始|落地|落实|执行",
        normalized,
        re.I,
    )
    return bool(approval and action)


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
        r"当前|刚才|上一版|上一个|这个|这组|这个方案|推荐|方案|阵容|组合|团队|Agent|"
        r"人数|成员(?:数|数量|上限|下限)|职责|分工|能力要求|建群|组队",
        normalized,
        re.I,
    )
    has_change_signal = re.search(
        r"单薄|丰富|调整|修改|换|更多|更少|增加|减少|加入|去掉|不要|"
        r"需要|希望|偏向|成本|速度|质量|联网|专业|角色|方案|为什么|为何|解释|保留|不变|"
        r"设为|设成|改为|改成|补充|取消|删除",
        normalized,
        re.I,
    )
    return bool(has_session_object and has_change_signal)


def _is_explicit_session_resume(text: str) -> bool:
    """Returning to a conversation is not restoring a version or confirming it."""
    return re.fullmatch(
        r"\s*(?:请\s*)?(?:回到|返回|继续)\s*(?:(?:刚才|之前|原来|上次)的?)?\s*"
        r"(?:Agent\s*)?(?:建群|组队)(?:流程|会话|推荐|方案)?\s*[。.!！]?\s*",
        str(text or ""), re.I,
    ) is not None


def _is_unthreaded_acknowledgement(context: ScenarioDispatchContext) -> bool:
    # A plain acknowledgement has no object. Do not infer either a restore or
    # external creation from the existence of an otherwise unrelated session.
    return not context.reply_to_message_id and re.fullmatch(
        r"\s*(?:继续|好的?|行|嗯|收到|[A-Za-z])\s*[。.!！]?\s*", context.text,
    ) is not None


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
        *,
        background_provisioning: bool = False,
        participant_service=None,
    ) -> None:
        self.formation_service = formation_service
        self.provisioning_service = provisioning_service
        self.background_provisioning = background_provisioning
        self.participant_service = participant_service
        if participant_service is not None:
            self._descriptor = self._descriptor.model_copy(update={
                "title": "自然语言建群与成员组织", "version": "1.3.0",
                "capabilities": [*self._descriptor.capabilities,
                    "named_human_drafts", "zero_agent_groups", "mock_human_group_creation",
                    "directory_role_resolution", "mixed_agent_recommendations",
                    "compact_participant_operations", "readonly_formation_queries",
                    "explicit_participant_count_targets"],
            })

    @property
    def descriptor(self) -> ScenarioModuleDescriptor:
        return self._descriptor

    def precheck(
        self,
        context: ScenarioDispatchContext,
    ) -> ScenarioClaim | None:
        """Return a read-only ownership claim before any session mutation.

        Merely having an active formation session never claims ordinary chat.
        An unthreaded message needs a concrete formation action or field; its
        sole persisted session is resolved independently of intervening chat.
        """

        if self.participant_service:
            if context.external_context.get("participantMemberEditor") is not None:
                return ScenarioClaim(scenario_type=GROUP_FORMATION_SCENARIO_TYPE,
                    status="ready", action="participant_member_editor", rule_score=1.0,
                    confidence=1.0, strength="explicit_action", requires_llm=False,
                    reason_codes=("participant_member_editor",), priority=200)
            from ..group_formation.continuation import route_plan
            plan = route_plan(self.participant_service, context)
            # A scoped participant claim owns the unified dialogue. Legacy
            # compatibility must not shadow it based on participant vocabulary.
            legacy = self._related_session(context)
            if plan:
                return ScenarioClaim(
                    scenario_type=GROUP_FORMATION_SCENARIO_TYPE, status="candidate" if plan["kind"] == "weak" else "ready",
                    action="participant_continuation" if plan["kind"] == "weak" else "participant_ambiguity" if plan["kind"] == "ambiguity" else "participant_draft",
                    rule_score=.65 if plan["kind"] == "weak" else .98, confidence=.98,
                    strength="semantic_candidate" if plan["kind"] == "weak" else "correlated_session" if plan.get("correlated") else "explicit_action",
                    requires_llm=plan["kind"] == "weak",
                    reason_codes=("participant_group_formation",),
                    parameters={**plan, "precedingAgentSessionId": legacy.id if legacy else None},
                )
        if context.requester_type != "human" or context.has_attachments:
            return None
        if _is_unthreaded_acknowledgement(context):
            return None
        if _is_explicit_session_resume(context.text):
            session = self._related_session(context)
            if session is None or not session.is_active:
                return None
            return ScenarioClaim(
                scenario_type=GROUP_FORMATION_SCENARIO_TYPE,
                status="ready", action="resume_session", rule_score=1.0, confidence=1.0,
                strength="correlated_session" if context.reply_to_message_id else "deterministic_feedback",
                reason_codes=("group_formation_session_resume",),
                parameters={"session": session}, priority=100,
            )
        if _is_provisioning_confirmation(context.text):
            session = self._related_session(context)
            if session is None:
                return None
            patch = parse_feedback_patch(
                context.text,
                current=session.current_recommendation,
                recommendation_revision=session.recommendation_revision,
            )
            selects_recommendation = any(
                item.operation == "select_recommendation"
                for item in patch.operations
            )
            return ScenarioClaim(
                scenario_type=GROUP_FORMATION_SCENARIO_TYPE,
                status="ready",
                action=(
                    "select_and_confirm"
                    if selects_recommendation
                    else "confirm_provisioning"
                ),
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
                if _is_semantic_confirmation_candidate(context.text):
                    return ScenarioClaim(
                        scenario_type=GROUP_FORMATION_SCENARIO_TYPE,
                        status="candidate",
                        action="session_action",
                        rule_score=0.68,
                        confidence=0.68,
                        strength="semantic_candidate",
                        reason_codes=(
                            "group_provisioning_semantic_confirmation_candidate",
                        ),
                        parameters={"session": session},
                        requires_llm=True,
                        priority=75,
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

        if self.participant_service:
            # Semantic-only starts use the same operation parser and lifecycle
            # as lexical starts, never the legacy session/card implementation.
            if not intent.matched and not self.formation_service.is_llm_candidate(context.text):
                return None
            return ScenarioClaim(
                scenario_type=GROUP_FORMATION_SCENARIO_TYPE, status="candidate",
                action="participant_initial", rule_score=.58, confidence=.58,
                strength="semantic_candidate", requires_llm=True,
                reason_codes=("participant_initial_semantic_candidate",),
                parameters={"precedingAgentSessionId": legacy.id if legacy else None},
                priority=50,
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
        if claim.action == "participant_initial":
            from ..group_formation.continuation import is_recent, setting
            service = self.participant_service
            edit, mode = await service.interpret(context, None, force_mock=force_mock)
            if edit.action == "ignore":
                return None
            if edit.action != "start":
                return replace(claim, action="participant_ambiguity", status="ready", requires_llm=False,
                    parameters={"reason": edit.clarification_reason or "请明确是否新建一个群，以及群用途和希望邀请的成员。",
                                "preparedEdit": edit, "rejectionCode": "initial_start_required"})
            # Recheck objective capacity only, not the original prose. A model
            # start remains a new draft, never permission to overwrite another.
            active_count = sum(d.status not in {"created", "cancelled"} and is_recent(d)
                for d in service.repository.list_drafts(context))
            if active_count >= setting("GM_PARTICIPANT_MAX_ACTIVE_DRAFTS", 2, 1, 5):
                return replace(claim, action="participant_ambiguity", status="ready", requires_llm=False,
                    parameters={"reason": "活跃建群请求已达上限，请先暂停或完成一份草稿；原名单未修改。",
                                "preparedEdit": edit, "rejectionCode": "active_draft_limit"})
            plan = {"kind": "start", "draft": service.repository.load(context)}
            return replace(claim, action="participant_draft", status="ready", requires_llm=False,
                parameters={**claim.parameters, **plan, "preparedEdit": edit, "parserMode": mode})
        if claim.action == "participant_continuation":
            service = self.participant_service
            candidates = claim.parameters["drafts"]
            edit, mode = await service.interpret(context, candidates[0], force_mock=force_mock, route_candidates=candidates)
            if mode == "mock_clarification" and claim.parameters.get("routeReason") == "single_draft_start_collision":
                # No semantic decision was made in mock mode. Do not turn the
                # unavailable parser into an unrelated verdict or generic task.
                return replace(claim, action="participant_ambiguity", status="ready", requires_llm=False,
                    parameters={**claim.parameters, "reason": "模拟模式未调用建群解析，请明确查看、继续原草稿或另外新建；原草稿未修改。"})
            if edit.action == "ignore":
                return None
            if (claim.parameters.get("routeReason") == "single_draft_start_collision"
                    and edit.action == "clarify" and not edit.target_draft_id):
                # Ownership itself is unresolved (old draft vs new request).
                # Do not bind an unaddressed refusal to the sole candidate and
                # persist its opaque amendment there. Strong owned edits retain
                # their existing pending-requirement handling.
                return replace(claim, action="participant_ambiguity", status="ready", requires_llm=False,
                    parameters={**claim.parameters, "preparedEdit": edit,
                                "rejectionCode": "unbound_start_collision",
                                "reason": edit.clarification_reason or "尚未确定本条建群请求的归属，原草稿未修改。"})
            target = next((d for d in candidates if d.id == edit.target_draft_id), None)
            if target is None and len(candidates) == 1:
                target = candidates[0]
            if target is None:
                return replace(claim, action="participant_ambiguity", status="ready", requires_llm=False,
                    parameters={**claim.parameters, "reason": edit.clarification_reason or "请指定要继续的建群草稿。"})
            return replace(claim, action="participant_draft", status="ready", requires_llm=False,
                parameters={**claim.parameters, "draft": target, "preparedEdit": edit, "parserMode": mode})
        if claim.action == "session_action":
            session = claim.parameters.get("session")
            if not isinstance(session, GroupFormationSession):
                return None
            analysis_result = await self.formation_service.interpret_session_action_async(
                session,
                context.text,
                force_mock=force_mock,
                return_meta=True,
            )
            if analysis_result is None:
                return None
            analysis, _meta = analysis_result
            if analysis is None or analysis.decision != "confirm_group_formation":
                return None
            return ScenarioClaim(
                scenario_type=claim.scenario_type,
                status="ready",
                # Reuse the same parsed result through the dialogue authorization
                # guard. A confirmation containing edits must not bypass it.
                action="session_feedback",
                rule_score=claim.rule_score,
                confidence=analysis.confidence,
                strength="semantic_candidate",
                reason_codes=("llm_group_provisioning_confirmation",),
                evidence_spans=claim.evidence_spans,
                parameters={
                    "session": session,
                    "preparedAnalysisResult": analysis_result,
                },
                requires_llm=False,
                priority=claim.priority,
            )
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
        if claim.action == "participant_member_editor":
            return self._member_editor_result(context)
        if claim.action == "participant_ambiguity":
            return self._participant_ambiguity(context, claim)
        if claim.action == "participant_draft":
            service = self.participant_service
            draft = claim.parameters.get("draft")
            # The previous pointer is needed for CAS only. A new request must
            # never interpret omitted fields using another draft's contents.
            edit, complete = service.parse(context, None if claim.parameters.get("kind") == "start" else draft)
            if claim.parameters.get("kind") != "start" and draft and edit.action == "start":
                edit.action = "edit"
            if not complete:
                from ..group_formation.participants import ParticipantEdit
                edit = ParticipantEdit(action="clarify")
            if claim.parameters.get("kind") == "start" and edit.action == "clarify":
                return self._participant_ambiguity(context, replace(claim, parameters={
                    "reason": edit.clarification_reason or "建群需求尚不明确，请补充群用途和准备邀请的人；尚未修改任何草稿。"}))
            if claim.parameters.get("kind") == "start" and edit.action == "edit":
                edit.action = "start"
            if edit.action == "ignore":
                return self._participant_unapplied(context, claim, draft)
            if draft and claim.parameters.get("replyRevision") not in {None, draft.revision}:
                current = draft.model_copy(deep=True)
                current.issues = ["你回复的是旧版卡片，请核对当前名单后再操作；本条未执行。"]
                return self._participant_result(current)
            return self._participant_result(service.apply(context, edit,
                draft_id=draft.id if draft and edit.action != "start" else None, expected_revision=draft.revision if draft else 0,
                preceding_agent_session_id=claim.parameters.get("precedingAgentSessionId")))
        if claim.action == "resume_session":
            return self._resume_session_result(context, claim)
        if claim.action == "confirm_provisioning":
            return self._confirm_provisioning(context)
        if claim.action == "select_and_confirm":
            return self._select_and_confirm(
                context,
                claim.parameters.get("session"),
                recommendation_number=claim.parameters.get(
                    "selectedRecommendationNumber"
                ),
            )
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
        if claim.action == "participant_member_editor":
            return self._member_editor_result(context)
        if claim.action == "participant_ambiguity":
            return self._participant_ambiguity(context, claim)
        if claim.action == "participant_draft":
            service = self.participant_service
            prior = claim.parameters.get("draft")
            if prior and claim.parameters.get("replyRevision") not in {None, prior.revision}:
                current = prior.model_copy(deep=True)
                current.issues = ["你回复的是旧版卡片，请核对当前名单后再操作；本条未执行。"]
                return self._participant_result(current)
            if claim.parameters.get("preparedEdit") is not None:
                edit, mode = claim.parameters["preparedEdit"], claim.parameters["parserMode"]
            else:
                edit, mode = await service.interpret(context,
                    None if claim.parameters.get("kind") == "start" else prior, force_mock=force_mock)
            if edit.action == "ignore":
                # A strong/explicit ownership claim cannot become a generic
                # task mutation when semantic parsing refuses the operation.
                # Weak unrelated chat still falls through in refine().
                return self._participant_unapplied(context, claim, prior)
            if claim.parameters.get("kind") == "start" and edit.action == "clarify":
                return self._participant_ambiguity(context, replace(claim, parameters={
                    "reason": edit.clarification_reason or "建群需求解析暂未完成，请补充群用途和准备邀请的人；原草稿未修改。"}))
            if claim.parameters.get("kind") == "start" and edit.action == "edit":
                if mode != "deterministic":
                    return self._participant_ambiguity(context, replace(claim, parameters={
                        "reason": "解析提案缺少新建动作，未新建或修改草稿。",
                        "preparedEdit": edit, "rejectionCode": "initial_start_required"}))
                edit.action = "start"
            if claim.parameters.get("kind") != "start" and prior and edit.action == "start":
                if mode != "deterministic":
                    from ..group_formation.continuation import is_recent, setting
                    active_count = sum(d.status not in {"created", "cancelled"} and is_recent(d)
                        for d in service.repository.list_drafts(context))
                    if active_count >= setting("GM_PARTICIPANT_MAX_ACTIVE_DRAFTS", 2, 1, 5):
                        return self._participant_ambiguity(context, replace(claim, parameters={
                            "reason": "活跃建群请求已达上限，请先暂停或完成一份草稿；原名单未修改。",
                            "preparedEdit": edit, "rejectionCode": "active_draft_limit"}))
                    prior = service.repository.load(context)
                else:
                    edit.action = "edit"
            agent_recommendation = await service.prepare_agent_recommendation(context, prior, edit, force_mock=force_mock) if edit.action in {"start", "edit"} else None
            try:
                draft = await asyncio.to_thread(service.apply, context, edit, mode,
                    expected_revision=prior.revision if prior else 0,
                    draft_id=prior.id if prior and edit.action != "start" else None,
                    preceding_agent_session_id=claim.parameters.get("precedingAgentSessionId"),
                    agent_recommendation=agent_recommendation)
            except ValueError as exc:
                if str(exc) == "draft_not_resumable":
                    # The transaction rejected a now-missing/terminal draft.
                    # Preserve the model proposal and render an unexecuted
                    # refusal; never reopen, retry, or edit the terminal state.
                    return self._participant_ambiguity(context, replace(claim, parameters={
                        "reason": "这份建群草稿已结束或当前不可恢复，本条恢复及同批修改均未执行；请核对最新状态。",
                        "preparedEdit": edit, "rejectionCode": "draft_not_resumable"}))
                if str(exc) != "draft_revision_conflict":
                    raise
                draft = service.repository.load(context, prior.id if prior else None).model_copy(deep=True)
                draft.issues = ["名单已被另一条消息更新，本条修改未执行；请核对当前版本后重试。"]
            return self._participant_result(draft)
        if claim.action == "resume_session":
            return self._resume_session_result(context, claim)
        if claim.action == "confirm_provisioning":
            return await asyncio.to_thread(self._confirm_provisioning, context)
        if claim.action == "select_and_confirm":
            return await asyncio.to_thread(
                self._select_and_confirm,
                context,
                claim.parameters.get("session"),
                recommendation_number=claim.parameters.get(
                    "selectedRecommendationNumber"
                ),
            )
        if claim.action == "session_feedback":
            session = claim.parameters.get("session")
            if not isinstance(session, GroupFormationSession):
                return None
            try:
                reply = await self.formation_service.respond_to_feedback_async(
                    session.id,
                    self._feedback_request(context, session),
                    force_mock=force_mock,
                    _analysis_result=claim.parameters.get("preparedAnalysisResult"),
                )
            except FormationFeedbackAmbiguousError:
                if not context.reply_to_message_id:
                    return None
                return self._clarification_result(context, session)
            except FormationStateError:
                return None
            if reply.kind == "confirmation":
                return await asyncio.to_thread(
                    self._confirm_provisioning, context, confirmed_session=reply.session,
                )
            return self._dialogue_result(
                context,
                reply,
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
        """Compatibility entry point with the same ownership gate as the gateway."""
        claim = self.precheck(context)
        if claim is None or claim.requires_llm:
            return None
        return self.handle(context, claim)

    async def try_handle_async(
        self,
        context: ScenarioDispatchContext,
        *,
        force_mock: bool = False,
    ) -> ScenarioDispatchResult | None:
        """Keep legacy callers on the shared precheck/refine/handle contract."""
        claim = self.precheck(context)
        if claim is None:
            return None
        if claim.requires_llm:
            claim = await self.refine(context, claim, force_mock=force_mock)
        if claim is None:
            return None
        return await self.handle_async(context, claim, force_mock=force_mock)

    def _resume_session_result(
        self,
        context: ScenarioDispatchContext,
        claim: ScenarioClaim,
    ) -> ScenarioDispatchResult | None:
        # Re-resolve by the caller's exact scope at handling time. A competing
        # new session, cancellation or stale/foreign reply cannot broaden access.
        session = self._related_session(context)
        claimed_session = claim.parameters.get("session")
        if (
            session is None or not session.is_active
            or not isinstance(claimed_session, GroupFormationSession)
            or session.id != claimed_session.id
        ):
            return None
        return self._dialogue_result(
            context,
            GroupFormationDialogueResponse(
                session=session,
                kind="explanation",
                content=(
                    "已回到之前的 Agent 组队会话，当前方案和选择保持不变。"
                    "你可以继续调整人数、职责、预算或选择方案；实际建群须在卡片上点击确认。"
                ),
            ),
            reason_codes=claim.reason_codes,
            confidence=1.0,
        )

    def _participant_unapplied(self, context, claim, draft) -> ScenarioDispatchResult:
        reason = "尚未确认这句话要执行的建群操作，本条未修改草稿；请说明要调整的成员、数量或群用途。"
        if draft is not None and claim.parameters.get("kind") != "start":
            current = draft.model_copy(deep=True)
            current.issues = [reason]
            return self._participant_result(current)
        return self._participant_ambiguity(context, replace(claim, parameters={"reason": reason}))

    def _participant_ambiguity(self, context, claim) -> ScenarioDispatchResult:
        drafts = claim.parameters.get("drafts", [])
        message = claim.parameters.get("reason", "请指定要继续哪个建群请求。")
        payload = {}
        edit = claim.parameters.get("preparedEdit")
        if edit is not None and claim.parameters.get("rejectionCode"):
            # Compilation approval is not execution. An objective host refusal
            # records the original proposal separately and executes nothing.
            payload["participantDecisionRejection"] = {
                "schemaVersion": "participant-host-rejection/1",
                "rejectionCode": claim.parameters["rejectionCode"],
                "proposedAction": edit.action,
                "proposedRoute": edit.semantic_metrics.get("proposedRoute"),
                "proposedOperations": edit.semantic_metrics.get("proposedOperations", edit.semantic_operations),
                "proposedLegacyEdit": edit.semantic_metrics.get("proposedLegacyEdit"),
                "approvedOperations": [], "executedOperations": [],
                "noEffectOperations": [], "derivedEffects": [], "outcome": "rejected",
            }
        if drafts:
            message += "\n" + "\n".join(f"• {d.display_name}（{d.id}）" for d in drafts[:5])
        return ScenarioDispatchResult(
            descriptor=self.descriptor,
            projection=ScenarioInstanceProjection(scenarioType=GROUP_FORMATION_SCENARIO_TYPE,
                moduleKind="interactive", moduleVersion=self.descriptor.version,
                phase="participants", status="needs_input", originGroupKey=context.origin_group_key,
                uiRenderer="participant_group_formation"),
            route="group_formation", content=message, reason_codes=("participant_session_ambiguity",), confidence=1.0,
            decision=ScenarioDecisionProjection(action="respond", external_action="group_message",
                internal_policy="clarify", state_effect="none", reason="participant session requires disambiguation",
                source="group_formation"), matched_signal="group_formation",
            prefilter_reason="participant_session_ambiguity", compatibility_payload=payload, outcome="needs_clarification")

    def _member_editor_result(self, context):
        from ..group_formation.member_editor import update_members, editor_error_message
        raw = context.external_context["participantMemberEditor"]
        try:
            draft = update_members(self.participant_service, context, raw)
            outcome = {"applied": True, "operationId": raw.get("operationId"), "revision": draft.revision}
        except ValueError as exc:
            draft = self.participant_service.repository.load(context, raw.get("draftId"))
            if draft is None:
                raise ValueError("draft_not_found") from None
            draft = draft.model_copy(deep=True)
            outcome = {"applied": False, "code": str(exc), "revision": draft.revision, "message": editor_error_message(str(exc))}
            draft.operation_notice = outcome["message"]
        result = self._participant_result(draft)
        return replace(result, compatibility_payload={**result.compatibility_payload, "memberEdit": outcome})

    def _participant_result(self, draft) -> ScenarioDispatchResult:
        payload = draft.model_dump(by_alias=True)
        return ScenarioDispatchResult(
            descriptor=self.descriptor,
            projection=ScenarioInstanceProjection(
                scenarioType=GROUP_FORMATION_SCENARIO_TYPE, moduleKind="interactive",
                moduleVersion=self.descriptor.version, instanceId=draft.id,
                rootInstanceId=draft.id, phase="participants", status=draft.status,
                revision=draft.revision, originGroupKey=draft.origin_group_key,
                uiRenderer="participant_group_formation", attributes={"groupDraft": payload},
            ),
            route="group_formation", content=self.participant_service.content(draft),
            reason_codes=("participant_group_formation",), confidence=1.0,
            decision=ScenarioDecisionProjection(action="respond", external_action="group_message",
                internal_policy="clarify" if draft.issues else "respond", state_effect="none",
                reason="participant draft handled independently of generic intent", source="group_formation"),
            matched_signal="group_formation", prefilter_reason="participant_group_formation",
            compatibility_payload={"groupDraft": payload},
            outcome="needs_clarification" if draft.issues else "handled",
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
        *,
        confirmed_session: GroupFormationSession | None = None,
    ) -> ScenarioDispatchResult | None:
        selected_session = confirmed_session or self.formation_service.find_session_for_message(
            origin_group_key=context.origin_group_key,
            requester_id=context.requester_id,
            reply_to_message_id=context.reply_to_message_id,
        )
        if selected_session is None:
            return None
        if confirmed_session is not None:
            # The interpreted object can be stale after a concurrent edit.
            # Refresh only the read projection, never execute a changed plan.
            try:
                current = self.formation_service.get_session(selected_session.id)
            except KeyError:
                current = None
            if current is not None and not isinstance(current, GroupFormationSession):
                current = current.session
            if current is None or (current.tenant_id, current.platform, current.origin_group_key,
                    current.requester_id) != (context.tenant_id, context.platform, context.origin_group_key,
                    context.requester_id):
                return self._provisioning_result(context, plan=None, session=None,
                    content="当前建群会话已不可用，请查看本群最新卡片。",
                    reason_codes=("group_provisioning_blocked", "card_confirmation_scope_mismatch"))
            if current.revision != selected_session.revision:
                from ..group_formation.participant_creation_policy import CARD_CONFIRMATION_NOTICE
                result = self._formation_result(context, current,
                    reason_codes=("group_provisioning_blocked", "card_confirmation_required", "group_formation_card_refreshed"),
                    confidence=1.0)
                return replace(result, content="组队方案已更新，请先核对最新卡片。" + CARD_CONFIRMATION_NOTICE,
                    compatibility_payload={**result.compatibility_payload,
                        "creationGate": {"policy": "card_only/1", "status": "awaiting_card_confirmation",
                            "authorized": False, "requestedAction": "create", "requiredAction": "card_confirm"},
                        "executionAudit": {"source": "non_card_request", "executedActions": [],
                            "deferredActions": ["create"], "outcome": "awaiting_card_confirmation"}})
            selected_session = current
        if selected_session.status != "selected":
            return self._provisioning_result(
                context,
                plan=None,
                session=selected_session,
                content="请先在当前组队会话中选择一个完整方案；请在卡片上点击确认建群。",
                reason_codes=("group_provisioning_selection_required",),
            )
        # GF38: both deterministic text confirmation and LLM confirmation
        # arrive here. Neither carries the trusted card-click authority.
        from ..group_formation.participant_creation_policy import CARD_CONFIRMATION_NOTICE
        result = self._formation_result(context, selected_session,
            reason_codes=("card_confirmation_required",), confidence=1.0)
        return replace(result, content=CARD_CONFIRMATION_NOTICE,
            compatibility_payload={**result.compatibility_payload,
                "creationGate": {"policy": "card_only/1", "status": "awaiting_card_confirmation",
                    "authorized": False, "requestedAction": "create", "requiredAction": "card_confirm"},
                "executionAudit": {"source": "non_card_request", "executedActions": [],
                    "deferredActions": ["create"], "outcome": "awaiting_card_confirmation"}})

    def _select_and_confirm(
        self,
        context: ScenarioDispatchContext,
        session: object,
        *,
        recommendation_number: object = None,
    ) -> ScenarioDispatchResult | None:
        if not isinstance(session, GroupFormationSession):
            session = self._related_session(context)
        if not isinstance(session, GroupFormationSession):
            return None
        try:
            if isinstance(recommendation_number, int):
                index = recommendation_number - 1
                if index < 0 or index >= len(
                    session.current_recommendation.recommendations
                ):
                    return self._clarification_result(context, session)
                recommendation = (
                    session.current_recommendation.recommendations[index]
                )
                session = self.formation_service.select_recommendation(
                    session.id,
                    GroupFormationSelectionRequest(
                        expected_revision=session.revision,
                        recommendation_id=recommendation.id,
                        actor_id=context.requester_id,
                        source_message_id=context.message_id,
                    ),
                )
            else:
                session = self.formation_service.apply_feedback(
                    session.id,
                    self._feedback_request(context, session),
                )
        except (FormationFeedbackAmbiguousError, FormationStateError):
            return self._clarification_result(context, session)
        return self._confirm_provisioning(context, confirmed_session=session)

    def _dialogue_result(
        self,
        context: ScenarioDispatchContext,
        reply: GroupFormationDialogueResponse,
        *,
        reason_codes: tuple[str, ...],
        confidence: float,
    ) -> ScenarioDispatchResult:
        result = self._formation_result(
            context, reply.session, reason_codes=reason_codes, confidence=confidence,
        )
        decision = result.decision
        projection = result.projection
        if reply.kind in {"explanation", "clarification"}:
            decision = ScenarioDecisionProjection(
                action="ask_clarification" if reply.kind == "clarification" else "reply",
                external_action="group_message",
                internal_policy="clarify" if reply.kind == "clarification" else "observe",
                state_effect="none",
                reason=f"group formation {reply.kind}",
                source="group_formation",
            )
            projection = self._session_projection(reply.session, phase=reply.kind)
        # Explanations and clarifications are replies, never provisioning authority.
        return replace(
            result,
            content=reply.content,
            decision=decision,
            projection=projection,
            outcome="needs_clarification" if reply.kind == "clarification" else "handled",
            reason_codes=(*reason_codes, f"group_formation_{reply.kind}"),
            compatibility_payload={
                **result.compatibility_payload,
                "groupFormationDialogue": reply.model_dump(by_alias=True),
            },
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
