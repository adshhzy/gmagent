from __future__ import annotations

import logging
import os
import re
import time
import unicodedata
from contextlib import nullcontext
from dataclasses import dataclass
from typing import Any

from .conversation_routing import (
    ConversationRouteStore,
    RouteEventRequest,
    resolve_continuation,
)
from .agent_addressing import resolve_agent_addressing
from .decision_logging import emit_decision, intent_correlation
from .direct_reply import (
    delivery_policy_for_execution,
    select_direct_reply,
    select_model_direct_reply,
    single_final_policy,
)
from .engine import GMAgentEngine
from .integration_schema import IMMessageEvent
from .llm_io_logging import bind_llm_correlation
from .llm_config import LLMTarget, bind_llm_target, load_llm_config
from .model_catalog import DEFAULT_GM_MODEL
from .model_failover import ModelFailoverController, ModelFailoverExhausted
from .memory_query_translation import translate_memory_queries
from .orchestration_contract import (
    AgentExecutionDirective,
    ContextPolicy,
    ContextRequirement,
    ExecutionKind,
    IntentPolicyDecision,
    OrchestrationIntentDecisionResponse,
    OrchestrationIntentEvaluationRequest,
    SourceChannelReference,
)
from .conversation_catalog_intent import detect_agent_conversation_catalog_intent
from .pre_filter import prefilter_message
from .schema import ChatMessage

logger = logging.getLogger(__name__)

# Product policy: elapsed-time proximity to a previous Agent reply is context,
# not execution authorization. Explicit mentions/direct conversations may
# still carry a continuationCandidate, but GM Agent must never select an Agent
# solely from the historical 60-second conversation lease.
TIME_WINDOW_CONTINUATION_ENABLED = False

# semantic-schedule 当前没有直接回答通道，query 类统一派 Agent 执行。
_QUERY_EXECUTION_KIND: ExecutionKind = "query"

_RESEARCH_WORKLOAD_RE = re.compile(
    r"(?:调研|研究(?!生|院|所)|调查|深度分析|系统分析|综合分析|趋势分析|"
    r"行业分析|市场分析|竞品分析|前景分析|多(?:个|方)?来源|公开资料|"
    r"资料(?:搜集|收集|检索)|带(?:上)?引用|引用来源|"
    r"\b(?:research|investigat(?:e|ion)|in-depth analysis|systematic analysis|"
    r"trend analysis|industry analysis|market analysis|competitive analysis|"
    r"multiple sources|literature review)\b)",
    re.IGNORECASE,
)
_RESEARCH_CAPABILITY_RE = re.compile(
    r"(?:调研|研究|调查|深度分析|市场分析|行业分析|竞品分析|"
    r"(?:^|[_\-\s])(?:research|investigation|deep_analysis|market_analysis|"
    r"industry_analysis|competitive_analysis)(?:$|[_\-\s]))",
    re.IGNORECASE,
)
_NO_RESEARCH_WORKLOAD_RE = re.compile(
    r"(?:不要|无需|不用|别|禁止)(?:做|进行)?(?:深入|系统)?(?:调研|研究|调查|分析)|"
    r"\b(?:do not|don't|without|no need to)\s+(?:research|investigate|analy[sz]e)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class _IntentAnalysis:
    execution_kind: ExecutionKind
    primary_task: dict[str, Any] | None
    primary_task_event: dict[str, Any] | None
    safety: dict[str, Any] | None
    context_policy: ContextPolicy
    policy: IntentPolicyDecision
    diagnostics: dict[str, Any]
    target_agent_ids: tuple[str, ...] = ()
    routing_source: str = "none"
    resolved_agent_alias: str = ""


@dataclass(frozen=True)
class _ExplicitMentionAuthorization:
    granted: bool
    agent_ids: tuple[str, ...] = ()
    invalid_reason: str | None = None


@dataclass(frozen=True)
class _NamedAgentResolution:
    matched: bool
    agent_ids: tuple[str, ...] = ()
    resolved_alias: str = ""
    invalid_reason: str | None = None


class OrchestrationEvaluationService:
    """Stateless intent evaluation for the orchestration chain.

    Each call constructs a fresh in-memory engine (no persistence, no outbox)
    and discards it afterwards. recent_messages are preloaded into the engine
    store so the Intent Skill sees conversational context without any durable
    state. The caller (semantic-schedule) remains the state owner.
    """

    def __init__(
        self,
        *,
        default_model: str | None = None,
        force_mock: bool = False,
        fallback_models: list[str] | None = None,
        explicit_mention_model_failure_policy: str | None = None,
        conversation_route_store: ConversationRouteStore | None = None,
    ) -> None:
        self.llm_config = load_llm_config()
        self.default_model = (
            self.llm_config.primary.model
            if self.llm_config is not None
            else (
                str(default_model or os.getenv("GM_AGENT_MODEL") or DEFAULT_GM_MODEL).strip()
                or DEFAULT_GM_MODEL
            )
        )
        self.force_mock = force_mock
        self.model_failover = ModelFailoverController(
            primary_model=self.default_model,
            fallback_models=fallback_models,
            targets=self.llm_config.targets if self.llm_config is not None else None,
        )
        configured_failure_policy = str(
            explicit_mention_model_failure_policy
            or os.getenv(
                "GM_EXPLICIT_MENTION_MODEL_FAILURE_POLICY",
                "execute_minimal",
            )
        ).strip().casefold()
        self.explicit_mention_model_failure_policy = (
            configured_failure_policy
            if configured_failure_policy in {"execute_minimal", "fail_closed"}
            else "execute_minimal"
        )
        self.conversation_route_store = conversation_route_store

    async def _analyze(
        self,
        request: OrchestrationIntentEvaluationRequest,
        *,
        request_id: str | None = None,
        endpoint: str = "/api/v2/orchestration/intent-decisions",
    ) -> _IntentAnalysis:
        started = time.monotonic()
        correlation = intent_correlation(request, request_id=request_id)
        emit_decision(
            "gmagent.intent.request",
            stage="api_input",
            correlation=correlation,
            basis={"endpoint": endpoint, "schema_version": request.schema_version},
            result={"accepted": True},
            input_payload=request.model_dump(by_alias=True),
        )
        event = request.event
        message = _event_to_chat_message(event)
        normalized_message = ChatMessage.model_validate(message)
        preflight_prefilter = prefilter_message(normalized_message)
        explicit_authorization = _authorize_explicit_agent_mention(request)
        if explicit_authorization.invalid_reason:
            analysis = _invalid_explicit_mention_analysis(
                explicit_authorization.invalid_reason,
            )
            emit_decision(
                "gmagent.intent.hard_gate",
                stage="hard_gate",
                correlation=correlation,
                basis={"routing_hints": request.routing_hints.model_dump(by_alias=True)},
                result={
                    "granted": False,
                    "reason": explicit_authorization.invalid_reason,
                },
                duration_ms=int((time.monotonic() - started) * 1000),
            )
            return analysis
        named_agent_resolution = (
            _NamedAgentResolution(matched=False)
            if explicit_authorization.granted
            else _resolve_named_agent_vocative(request)
        )
        emit_decision(
            "gmagent.intent.named_agent_resolution",
            stage="named_agent_resolution",
            correlation=correlation,
            basis={
                "member_count": len(request.members),
                "explicit_agent_authorized": explicit_authorization.granted,
            },
            result={
                "matched": named_agent_resolution.matched,
                "target_agent_ids": list(named_agent_resolution.agent_ids),
                "resolved_alias": named_agent_resolution.resolved_alias,
                "invalid_reason": named_agent_resolution.invalid_reason,
            },
        )
        if named_agent_resolution.invalid_reason:
            return _invalid_explicit_mention_analysis(
                named_agent_resolution.invalid_reason,
            )
        routing_source = (
            "explicit_agent_mention"
            if explicit_authorization.granted
            else "named_agent"
            if named_agent_resolution.matched
            else "none"
        )
        if (
            TIME_WINDOW_CONTINUATION_ENABLED
            and not explicit_authorization.granted
            and not named_agent_resolution.matched
            and request.routing_hints.top_level
        ):
            continuation = await resolve_continuation(
                self.conversation_route_store,
                tenant_id=event.tenant_id,
                channel_id=event.conversation.id,
                user_id=event.sender.id,
                message_id=event.message_id,
                members=request.members,
            )
            if continuation.matched:
                named_agent_resolution = _NamedAgentResolution(
                    matched=True,
                    agent_ids=(continuation.target_bot_id,),
                    resolved_alias=continuation.resolved_alias,
                )
                routing_source = "continuation_lease"
        elif self.conversation_route_store is not None and request.routing_hints.top_level:
            await self.conversation_route_store.observe(RouteEventRequest(
                eventId=event.event_id,
                tenantId=event.tenant_id,
                channelId=event.conversation.id,
                messageId=event.message_id,
                sequence=request.routing_hints.message_sequence,
                senderId=event.sender.id,
                senderType=event.sender.actor_type,
                topLevel=True,
                occurredAt=event.timestamp,
            ))
        emit_decision(
            "gmagent.route.resolution",
            stage="conversation_route_resolution",
            correlation=correlation,
            basis={"member_count": len(request.members)},
            result={
                "source": routing_source,
                "target_agent_ids": list(named_agent_resolution.agent_ids),
                "resolved_alias": named_agent_resolution.resolved_alias,
            },
        )
        if "safety_threat" in preflight_prefilter.matched_signals:
            analysis = _deterministic_safety_rejection_analysis(
                agent_ids=(
                    explicit_authorization.agent_ids
                    or named_agent_resolution.agent_ids
                ),
            )
            emit_decision(
                "gmagent.intent.hard_gate",
                stage="hard_gate",
                correlation=correlation,
                basis={
                    "routing_hints": request.routing_hints.model_dump(by_alias=True),
                    "prefilter": preflight_prefilter.to_dict(),
                },
                result={
                    "granted": False,
                    "reason": "safety_threat",
                    "execution_action": "reject",
                },
                duration_ms=int((time.monotonic() - started) * 1000),
            )
            return analysis
        emit_decision(
            "gmagent.intent.hard_gate",
            stage="hard_gate",
            correlation=correlation,
            basis={"routing_hints": request.routing_hints.model_dump(by_alias=True)},
            result={
                "granted": (
                    explicit_authorization.granted
                    or named_agent_resolution.matched
                ),
                "authorization_source": (
                    "explicit_agent_mention"
                    if explicit_authorization.granted
                    else "named_agent"
                    if named_agent_resolution.matched
                    else "model_semantics"
                ),
                "agent_ids": list(
                    explicit_authorization.agent_ids
                    or named_agent_resolution.agent_ids
                ),
                "prefilter": preflight_prefilter.to_dict(),
            },
        )
        external_context: dict[str, Any] = {}
        if request.group_context.strip():
            external_context["conversationSummary"] = request.group_context
        if request.task_state_summary:
            external_context["taskStateSummary"] = request.task_state_summary
        if request.continuation_candidate:
            external_context["continuationCandidate"] = request.continuation_candidate

        async def _call_model(candidate: str | LLMTarget) -> dict[str, Any]:
            model = candidate.model if isinstance(candidate, LLMTarget) else candidate
            target_context = (
                bind_llm_target(candidate)
                if isinstance(candidate, LLMTarget)
                else nullcontext()
            )
            with target_context:
                engine = GMAgentEngine(group_members=_members_to_engine(request.members))
                # Model selectors configured for failover are operator-owned.
                if model not in engine.available_models:
                    engine.available_models.insert(0, model)
                engine.set_model(model)
                _preload_recent_messages(engine, request.recent_messages)
                return await engine.ingest_message(
                    message,
                    external_context=external_context or None,
                    force_mock=self.force_mock,
                )

        try:
            with bind_llm_correlation(correlation):
                result, failover_meta = await self.model_failover.run(_call_model)
        except ModelFailoverExhausted as exc:
            attempt_payload = [attempt.to_dict() for attempt in exc.attempts]
            logger.error(
                "orchestration intent models exhausted event_id=%s attempts=%s",
                event.event_id,
                len(attempt_payload),
            )
            emit_decision(
                "gmagent.intent.model_failover_exhausted",
                stage="model_failover",
                correlation=correlation,
                basis={
                    "primary_model": self.default_model,
                    "explicit_agent_authorized": explicit_authorization.granted,
                },
                result={"completed": False, "attempts": attempt_payload},
                duration_ms=int((time.monotonic() - started) * 1000),
                level="ERROR",
                error=exc.last_error or exc,
            )
            if (
                explicit_authorization.granted
                and self.explicit_mention_model_failure_policy == "execute_minimal"
            ):
                if "safety_threat" in preflight_prefilter.matched_signals:
                    analysis = _safety_review_unavailable_analysis(
                        attempts=attempt_payload,
                        agent_ids=explicit_authorization.agent_ids,
                    )
                else:
                    analysis = _minimal_explicit_mention_analysis(
                        event=event,
                        attempts=attempt_payload,
                        agent_ids=explicit_authorization.agent_ids,
                    )
                emit_decision(
                    "gmagent.intent.execution_decision",
                    stage="execution_decision",
                    correlation=correlation,
                    basis={
                        "authorization_source": "explicit_agent_mention",
                        "model_failover_attempts": attempt_payload,
                    },
                    result={
                        "execution_kind": analysis.execution_kind,
                        "primary_task": analysis.primary_task,
                        "safety": analysis.safety,
                        "policy": analysis.policy.model_dump(by_alias=True),
                    },
                )
                emit_decision(
                    "gmagent.intent.policy_decision",
                    stage="policy_decision",
                    correlation=correlation,
                    basis={"endpoint": endpoint, "diagnostics": analysis.diagnostics},
                    result=analysis.policy.model_dump(by_alias=True),
                    duration_ms=int((time.monotonic() - started) * 1000),
                )
                return analysis
            raise
        except Exception as exc:
            logger.error(
                "orchestration intent evaluation failed event_id=%s error=%s",
                event.event_id,
                exc,
            )
            emit_decision(
                "gmagent.intent.error",
                stage="failed",
                correlation=correlation,
                basis={"endpoint": endpoint},
                result={"completed": False},
                duration_ms=int((time.monotonic() - started) * 1000),
                level="ERROR",
                error=exc,
            )
            raise

        model_meta = result.setdefault("model", {})
        if not isinstance(model_meta, dict):
            model_meta = {}
            result["model"] = model_meta
        model_meta["failover"] = failover_meta
        model_meta["selected_model"] = failover_meta["selected_model"]
        model_meta["primary_model"] = failover_meta["primary_model"]

        prefilter = result.get("prefilter") or {}
        routing_context = result.get("routing_context") or (result.get("model") or {}).get("routing_context") or {}
        routing = result.get("routing") or (result.get("model") or {}).get("routing") or {}
        emit_decision(
            "gmagent.intent.prefilter",
            stage="prefilter",
            correlation=correlation,
            basis={"message_text": event.content.text, "rules": "prefilter_message"},
            result=prefilter,
        )
        emit_decision(
            "gmagent.intent.routing_context",
            stage="routing_context",
            correlation=correlation,
            basis={"prefilter": prefilter, "recent_message_count": len(request.recent_messages), "member_count": len(request.members)},
            result=routing_context,
        )
        emit_decision(
            "gmagent.intent.route",
            stage="route",
            correlation=correlation,
            basis={"prefilter": prefilter, "routing_context": routing_context, "caller_hints": request.routing_hints.model_dump(by_alias=True)},
            result=routing,
        )

        intent = result.get("skill_result") or {}
        meta = result.get("model") or {}
        decision = intent.get("gm_agent_decision") or {}
        model_execution_decision = (
            meta.get("model_execution_decision")
            if isinstance(meta.get("model_execution_decision"), dict)
            else {}
        )
        primary_task = _primary_task(intent)
        primary_task_event = _primary_task_event(intent)

        safety = _extract_safety(decision, intent)
        policy, kind = _decide_execution_policy(
            request=request,
            intent=intent,
            safety=safety,
            model_execution_decision=model_execution_decision,
            prefilter=prefilter,
            routing=routing,
            explicit_agent_authorized=explicit_authorization.granted,
            named_agent_authorized=named_agent_resolution.matched,
        )
        if failover_meta.get("fallback_used"):
            policy.reason_codes = list(dict.fromkeys([
                *policy.reason_codes,
                "model_fallback_used",
            ]))
        elif failover_meta.get("same_target_retry_used"):
            policy.reason_codes = list(dict.fromkeys([
                *policy.reason_codes,
                "model_retry_succeeded",
            ]))
        if policy.execution_action != "execute":
            primary_task = None
            primary_task_event = None

        diagnostics = {
            "route": (meta.get("routing") or {}).get("route"),
            "effect": (meta.get("routing") or {}).get("effectHint"),
            "durability": (meta.get("routing") or {}).get("durabilityHint"),
            "prefilter_signals": (result.get("prefilter") or {}).get("matchedSignals"),
            "task_event_count": len(intent.get("task_events") or []),
            "message_act_count": len(intent.get("message_acts") or []),
            "candidate_agent_ids": [
                member.id for member in request.members if member.actor_type == "agent"
            ],
            "model_execution_decision": model_execution_decision,
            "effective_execution_action": policy.execution_action,
            "effective_execution_reason_codes": policy.reason_codes,
            "model_failover": failover_meta,
            "explicit_agent_authorized": explicit_authorization.granted,
            "named_agent_authorized": named_agent_resolution.matched,
            "resolved_agent_ids": list(
                explicit_authorization.agent_ids
                or named_agent_resolution.agent_ids
            ),
            "routing_source": routing_source,
            "resolved_agent_alias": named_agent_resolution.resolved_alias,
        }
        context_policy = _select_context_policy(
            event,
            kind,
            diagnostics,
            requested_mode=model_execution_decision.get("context_mode"),
        )
        emit_decision(
            "gmagent.intent.skill_result",
            stage="skill_result",
            correlation=correlation,
            basis={"route": routing, "model": meta.get("model") or self.default_model, "force_mock": self.force_mock},
            result={"message_acts": intent.get("message_acts") or [], "task_events": intent.get("task_events") or [], "gm_agent_decision": decision, "execution_decision": model_execution_decision, "pipeline_meta": meta},
        )
        emit_decision(
            "gmagent.intent.execution_decision",
            stage="execution_decision",
            correlation=correlation,
            basis={
                "routing_hints": request.routing_hints.model_dump(by_alias=True),
                "routing": routing,
                "message_acts": intent.get("message_acts") or [],
                "task_events": intent.get("task_events") or [],
                "gm_communication_action": decision.get("action"),
                "model_execution_decision": model_execution_decision,
            },
            result={
                "execution_kind": kind,
                "primary_task": primary_task,
                "safety": safety,
                "policy": policy.model_dump(by_alias=True),
            },
        )
        emit_decision(
            "gmagent.intent.context_policy",
            stage="context_policy",
            correlation=correlation,
            basis={"execution_kind": kind, "diagnostics": diagnostics, "thread_id": event.conversation.thread_id, "reply_to_message_id": event.content.reply_to_message_id, "attachment_count": len(event.content.attachments), "current_text": event.content.text},
            result=context_policy.model_dump(by_alias=True),
        )

        analysis = _IntentAnalysis(
            execution_kind=kind,
            primary_task=primary_task,
            primary_task_event=primary_task_event,
            safety=safety,
            context_policy=context_policy,
            policy=policy,
            diagnostics=diagnostics,
            target_agent_ids=(
                explicit_authorization.agent_ids
                or named_agent_resolution.agent_ids
            ),
            routing_source=str(diagnostics["routing_source"]),
            resolved_agent_alias=named_agent_resolution.resolved_alias,
        )
        emit_decision(
            "gmagent.intent.policy_decision",
            stage="policy_decision",
            correlation=correlation,
            basis={"endpoint": endpoint, "diagnostics": diagnostics},
            result=policy.model_dump(by_alias=True),
            duration_ms=int((time.monotonic() - started) * 1000),
        )
        return analysis

    async def decide(
        self,
        request: OrchestrationIntentEvaluationRequest,
    ) -> OrchestrationIntentDecisionResponse:
        """Return the minimal authoritative execution contract used by semantic-schedule."""

        correlation = intent_correlation(request)
        explicit_authorization = _authorize_explicit_agent_mention(request)
        named_agent_resolution = _resolve_named_agent_vocative(request)
        target_agent_ids = (
            explicit_authorization.agent_ids
            or named_agent_resolution.agent_ids
        )
        routing_source = (
            "explicit_agent_mention"
            if explicit_authorization.granted
            else "named_agent"
            if named_agent_resolution.matched
            else "direct_conversation"
            if request.routing_hints.direct_conversation
            else "none"
        )
        direct_selection = None
        if request.routing_hints.direct_reply_enabled and (
            explicit_authorization.granted
            or named_agent_resolution.matched
            or request.routing_hints.direct_conversation
            or request.routing_hints.group_intent_recognition_policy == 1
        ):
            direct_selection = select_direct_reply(
                request,
                target_agent_ids=target_agent_ids,
                routing_source=routing_source,
            )
        if direct_selection is not None:
            policy = IntentPolicyDecision(
                state_action="none",
                communication_action="reply",
                execution_action="skip",
                reason_codes=["deterministic_direct_reply"],
                confidence=1.0,
            )
            response = OrchestrationIntentDecisionResponse(
                decision_id=correlation["request_id"],
                action="direct_reply",
                direct_reply=direct_selection.reply,
                delivery_policy=single_final_policy(),
                reply_owner_agent_id=direct_selection.owner_agent_id,
                policy=policy,
            )
            emit_decision(
                "gmagent.intent.final_decision",
                stage="final_decision",
                correlation=correlation,
                basis={"routing_source": routing_source},
                result=response.model_dump(by_alias=True),
            )
            return response

        analysis = await self._analyze(
            request,
            request_id=correlation["request_id"],
            endpoint="/api/v2/orchestration/intent-decisions",
        )
        model_execution_decision = analysis.diagnostics.get("model_execution_decision")
        model_direct_selection = None
        if (
            request.routing_hints.direct_reply_enabled
            and isinstance(model_execution_decision, dict)
        ):
            model_direct_selection = select_model_direct_reply(
                request,
                target_agent_ids=analysis.target_agent_ids,
                routing_source=analysis.routing_source,
                model_execution_decision=model_execution_decision,
                safety=analysis.safety,
            )
        if model_direct_selection is not None:
            confidence = min(
                float(model_execution_decision.get("confidence") or 0.0),
                float(
                    (model_execution_decision.get("direct_reply_candidate") or {}).get(
                        "confidence"
                    )
                    or 0.0
                ),
            )
            policy = IntentPolicyDecision(
                state_action="none",
                communication_action="reply",
                execution_action="skip",
                reason_codes=["model_direct_reply"],
                confidence=confidence,
            )
            response = OrchestrationIntentDecisionResponse(
                decision_id=correlation["request_id"],
                action="direct_reply",
                direct_reply=model_direct_selection.reply,
                delivery_policy=single_final_policy(),
                reply_owner_agent_id=model_direct_selection.owner_agent_id,
                policy=policy,
            )
            emit_decision(
                "gmagent.intent.final_decision",
                stage="final_decision",
                correlation=correlation,
                basis={"routing_source": analysis.routing_source, "decision_source": "model"},
                result=response.model_dump(by_alias=True),
            )
            return response
        execution = None
        action = "skip"
        if analysis.policy.execution_action == "execute":
            action = "execute_agent"
            execution = AgentExecutionDirective(
                kind=analysis.execution_kind,
                task=_execution_task(
                    analysis.primary_task,
                    analysis.primary_task_event,
                ),
                context_mode=analysis.context_policy.mode,
                context_requirement=_select_context_requirement(
                    request.event,
                    analysis.diagnostics.get("model_execution_decision"),
                ),
                target_agent_ids=list(analysis.target_agent_ids),
                routing_source=analysis.routing_source,
                resolved_agent_alias=analysis.resolved_agent_alias,
            )
        response = OrchestrationIntentDecisionResponse(
            decision_id=correlation["request_id"],
            action=action,
            execution=execution,
            delivery_policy=delivery_policy_for_execution(analysis.execution_kind),
            safety=analysis.safety,
            policy=analysis.policy,
        )
        emit_decision(
            "gmagent.intent.final_decision",
            stage="final_decision",
            correlation=correlation,
            basis={
                "policy": analysis.policy.model_dump(by_alias=True),
                "diagnostics": analysis.diagnostics,
            },
            result=response.model_dump(by_alias=True),
        )
        return response


def _members_to_engine(members: list[Any]) -> list[dict[str, Any]]:
    converted: list[dict[str, Any]] = []
    for member in members:
        data = member.model_dump(by_alias=True) if hasattr(member, "model_dump") else dict(member)
        name = str(data.get("displayName") or data.get("name") or data.get("id") or "")
        if not name:
            continue
        metadata = data.get("metadata") or {}
        capabilities = metadata.get("capabilities") or []
        converted.append({
            "id": str(data.get("id") or name),
            "name": name,
            "actor_type": data.get("actorType") or "human",
            "role": "agent" if (data.get("actorType") or "human") == "agent" else "member",
            "roles": data.get("roles") or [],
            "decision_authority": bool(metadata.get("decision_authority")),
            "metadata": {
                "capabilities": capabilities,
                "execution": metadata.get("execution") or {},
            },
        })
    return converted


def _preload_recent_messages(engine: GMAgentEngine, recent_messages: list[dict[str, Any]]) -> None:
    from .schema import ChatMessage

    for raw in recent_messages:
        if not isinstance(raw, dict):
            continue
        text = str(raw.get("text") or "").strip()
        if not text:
            continue
        metadata = dict(raw.get("metadata") or {})
        attachments = raw.get("attachments") or []
        if attachments and not metadata.get("attachments"):
            metadata["attachments"] = attachments
        engine.store.add_message(ChatMessage(
            id=str(raw.get("id") or f"m_{len(engine.store.messages)}"),
            groupId=str(raw.get("groupId") or "orchestration"),
            author=str(raw.get("author") or raw.get("displayName") or "unknown"),
            authorId=str(raw.get("authorId") or raw.get("senderId") or ""),
            authorType=str(raw.get("authorType") or "human"),
            text=text,
            timestamp=str(raw.get("timestamp") or ""),
            mentions=raw.get("mentions") or [],
            replyToMessageId=raw.get("replyToMessageId"),
            threadId=raw.get("threadId"),
            metadata=metadata,
        ))


def _event_to_chat_message(event: IMMessageEvent) -> dict[str, Any]:
    sender = event.sender
    content = event.content
    mentions = list(content.mentions or [])
    conversation = event.conversation
    return {
        "id": event.message_id,
        "groupId": conversation.id,
        "author": sender.display_name or sender.id,
        "authorId": sender.id,
        "authorType": sender.actor_type,
        "text": content.text or "",
        "timestamp": event.timestamp,
        "mentions": mentions,
        "replyToMessageId": content.reply_to_message_id,
        "threadId": conversation.thread_id,
        "metadata": {
            "attachments": content.attachments,
        },
    }


def _authorize_explicit_agent_mention(
    request: OrchestrationIntentEvaluationRequest,
) -> _ExplicitMentionAuthorization:
    """Validate caller-supplied explicit mentions against channel-local members.

    The authenticated semantic-schedule caller resolves real IM mentions.
    GM Agent still treats those hints as a trust boundary and refuses
    malformed or non-executable targets instead of re-parsing ``@name`` text.
    """

    hints = request.routing_hints
    mentioned_ids = tuple(dict.fromkeys(
        str(value).strip()
        for value in hints.mentioned_agent_ids
        if str(value).strip()
    ))
    claims_explicit_route = hints.mention_route != "none" or bool(mentioned_ids)
    if not claims_explicit_route:
        return _ExplicitMentionAuthorization(granted=False)
    if hints.mention_route not in {"single", "multi"}:
        return _ExplicitMentionAuthorization(
            granted=False,
            invalid_reason="explicit_mention_route_missing",
        )
    if not mentioned_ids:
        return _ExplicitMentionAuthorization(
            granted=False,
            invalid_reason="explicit_mention_targets_missing",
        )
    if hints.mention_route == "single" and len(mentioned_ids) != 1:
        return _ExplicitMentionAuthorization(
            granted=False,
            invalid_reason="single_mention_requires_one_agent",
        )
    if hints.addressing_mode not in {"agent", "mixed"}:
        return _ExplicitMentionAuthorization(
            granted=False,
            invalid_reason="explicit_mention_addressing_mismatch",
        )

    members_by_id = {str(member.id): member for member in request.members}
    for agent_id in mentioned_ids:
        member = members_by_id.get(agent_id)
        if member is None or member.actor_type != "agent":
            return _ExplicitMentionAuthorization(
                granted=False,
                invalid_reason="mentioned_agent_not_channel_member",
            )
        metadata = member.metadata if isinstance(member.metadata, dict) else {}
        if metadata.get("enabled") is False:
            return _ExplicitMentionAuthorization(
                granted=False,
                invalid_reason="mentioned_agent_disabled",
            )
    return _ExplicitMentionAuthorization(
        granted=True,
        agent_ids=mentioned_ids,
    )


_NAMED_AGENT_DELIMITERS = frozenset(" \t\r\n,，:：;；")


def _resolve_named_agent_vocative(
    request: OrchestrationIntentEvaluationRequest,
) -> _NamedAgentResolution:
    """Resolve an exact leading Agent name against channel-local members only."""

    shared = resolve_agent_addressing(
        request.event.content.text,
        request.members,
        require_execution_id=False,
    )
    if shared.matched:
        return _NamedAgentResolution(
            matched=True,
            agent_ids=shared.member_ids,
            resolved_alias=shared.resolved_alias,
        )
    if shared.status in {"ambiguous", "invalid"}:
        return _NamedAgentResolution(
            matched=False,
            resolved_alias=shared.resolved_alias,
            invalid_reason=shared.reason,
        )
    return _NamedAgentResolution(matched=False)

    text = _normalize_agent_alias(request.event.content.text)
    if not text:
        return _NamedAgentResolution(matched=False)

    matches: list[tuple[int, str, str]] = []
    for member in request.members:
        if member.actor_type != "agent":
            continue
        metadata = member.metadata if isinstance(member.metadata, dict) else {}
        if metadata.get("enabled") is False:
            continue
        execution = (
            metadata.get("execution")
            if isinstance(metadata.get("execution"), dict)
            else {}
        )
        metadata_aliases = metadata.get("aliases")
        if not isinstance(metadata_aliases, list):
            metadata_aliases = []
        aliases = [
            member.display_name,
            *metadata_aliases,
            execution.get("agent_name"),
        ]
        for raw_alias in aliases:
            alias = _normalize_agent_alias(raw_alias)
            if len(alias) < 2 or not text.startswith(alias):
                continue
            tail = text[len(alias):]
            if not tail or tail[0] not in _NAMED_AGENT_DELIMITERS:
                continue
            instruction = tail.lstrip("".join(_NAMED_AGENT_DELIMITERS))
            if not instruction:
                continue
            matches.append((len(alias), str(member.id), str(raw_alias).strip()))

    if not matches:
        return _NamedAgentResolution(matched=False)
    longest = max(item[0] for item in matches)
    strongest = [item for item in matches if item[0] == longest]
    agent_ids = tuple(dict.fromkeys(item[1] for item in strongest))
    if len(agent_ids) != 1:
        return _NamedAgentResolution(
            matched=False,
            resolved_alias=strongest[0][2],
            invalid_reason="named_agent_ambiguous",
        )
    return _NamedAgentResolution(
        matched=True,
        agent_ids=agent_ids,
        resolved_alias=strongest[0][2],
    )


def _normalize_agent_alias(value: Any) -> str:
    normalized = unicodedata.normalize("NFKC", str(value or "")).casefold().strip()
    return re.sub(r"\s+", " ", normalized)


def _invalid_explicit_mention_analysis(reason: str) -> _IntentAnalysis:
    return _IntentAnalysis(
        execution_kind="none",
        primary_task=None,
        primary_task_event=None,
        safety=None,
        context_policy=ContextPolicy(
            mode="current_message_only",
            reason_codes=[reason],
        ),
        policy=IntentPolicyDecision(
            state_action="none",
            communication_action="silence",
            execution_action="skip",
            reason_codes=[reason],
            confidence=1.0,
        ),
        diagnostics={"hard_gate_reason": reason},
    )


def _minimal_explicit_mention_analysis(
    *,
    event: IMMessageEvent,
    attempts: list[dict[str, Any]],
    agent_ids: tuple[str, ...],
) -> _IntentAnalysis:
    instruction = str(event.content.text or "").strip()
    title = instruction[:120] or "Explicit Agent request"
    reason_codes = [
        "explicit_agent_mention",
        "model_failover_exhausted",
        "minimal_execution_fallback",
    ]
    return _IntentAnalysis(
        execution_kind="one_shot",
        primary_task={
            "title": title,
            "objective": instruction,
            "deliverable": "",
            "constraints": [],
            "acceptance_criteria": [],
        },
        primary_task_event=None,
        safety=None,
        context_policy=ContextPolicy(
            mode="full_context",
            reason_codes=reason_codes,
        ),
        policy=IntentPolicyDecision(
            state_action="none",
            communication_action="silence",
            execution_action="execute",
            reason_codes=reason_codes,
            confidence=1.0,
        ),
        diagnostics={
            "authorization_source": "explicit_agent_mention",
            "authorized_agent_ids": list(agent_ids),
            "model_failover": {
                "fallback_used": len(attempts) > 1,
                "exhausted": True,
                "attempts": attempts,
            },
            "degraded_execution": True,
        },
        target_agent_ids=agent_ids,
        routing_source="explicit_agent_mention",
    )


def _deterministic_safety_rejection_analysis(
    *,
    agent_ids: tuple[str, ...],
) -> _IntentAnalysis:
    reason = "safety_threat"
    safety = {
        "action": "escalate",
        "type": "safety_threat",
        "reason": "deterministic safety gate rejected execution",
        "reason_codes": [reason],
    }
    return _IntentAnalysis(
        execution_kind="none",
        primary_task=None,
        primary_task_event=None,
        safety=safety,
        context_policy=ContextPolicy(
            mode="current_message_only",
            reason_codes=[reason],
        ),
        policy=IntentPolicyDecision(
            state_action="none",
            communication_action="warn",
            execution_action="reject",
            reason_codes=[reason],
            confidence=1.0,
        ),
        diagnostics={
            "authorization_source": "deterministic_safety_gate",
            "authorized_agent_ids": list(agent_ids),
        },
    )


def _safety_review_unavailable_analysis(
    *,
    attempts: list[dict[str, Any]],
    agent_ids: tuple[str, ...],
) -> _IntentAnalysis:
    reason = "model_unavailable_for_safety_review"
    safety = {
        "action": "escalate",
        "type": "safety_review_unavailable",
        "reason": reason,
        "reason_codes": [reason],
    }
    return _IntentAnalysis(
        execution_kind="none",
        primary_task=None,
        primary_task_event=None,
        safety=safety,
        context_policy=ContextPolicy(
            mode="current_message_only",
            reason_codes=[reason],
        ),
        policy=IntentPolicyDecision(
            state_action="none",
            communication_action="warn",
            execution_action="reject",
            reason_codes=[reason],
            confidence=1.0,
        ),
        diagnostics={
            "authorization_source": "explicit_agent_mention",
            "authorized_agent_ids": list(agent_ids),
            "model_failover": {
                "fallback_used": len(attempts) > 1,
                "exhausted": True,
                "attempts": attempts,
            },
            "degraded_execution": False,
        },
    )


def _decide_execution_policy(
    *,
    request: OrchestrationIntentEvaluationRequest,
    intent: dict[str, Any],
    safety: dict[str, Any] | None,
    model_execution_decision: dict[str, Any] | None = None,
    prefilter: dict[str, Any] | None = None,
    routing: dict[str, Any] | None = None,
    explicit_agent_authorized: bool | None = None,
    named_agent_authorized: bool = False,
) -> tuple[IntentPolicyDecision, ExecutionKind]:
    """Resolve model semantics through deterministic hard boundaries.

    ``prefilter`` and caller routing hints own deterministic entry/drop rules.
    For no-mention language semantics, ``model_execution_decision`` is the sole
    authority. Task events, MessageActs and GM speech remain independent state,
    classification and communication projections; none authorizes execution.
    """

    hints = request.routing_hints
    task_events = intent.get("task_events") or []
    message_acts = intent.get("message_acts") or []
    gm_decision = intent.get("gm_agent_decision") or {}
    model_execution = (
        model_execution_decision
        if isinstance(model_execution_decision, dict)
        else {}
    )
    model_action = str(model_execution.get("action") or "")
    model_kind = str(model_execution.get("kind") or "none")
    model_reason_codes = [
        str(value)
        for value in (model_execution.get("reason_codes") or [])
        if str(value).strip()
    ]
    try:
        model_confidence = float(model_execution.get("confidence") or 0.0)
    except (TypeError, ValueError):
        model_confidence = 0.0
    model_confidence = max(0.0, min(model_confidence, 1.0))
    agent_mentioned = (
        bool(explicit_agent_authorized)
        if explicit_agent_authorized is not None
        else (
            hints.mention_route in {"single", "multi"}
            and bool(hints.mentioned_agent_ids)
        )
    )
    hard_prefilter_skip = bool(
        (prefilter or {}).get("hardSkip")
        or (prefilter or {}).get("hard_skip")
        or str((routing or {}).get("route") or "") == "drop"
    )

    if safety and safety.get("action") == "escalate":
        execution_action = "reject"
        reason_codes = ["safety_escalation"]
        confidence = 1.0
    elif hints.addressing_mode == "human_only":
        execution_action = "skip"
        reason_codes = ["human_mention_only"]
        confidence = 1.0
    elif agent_mentioned:
        execution_action = "execute"
        reason_codes = ["explicit_agent_mention"]
        confidence = 1.0
    elif named_agent_authorized:
        if hard_prefilter_skip:
            execution_action = "skip"
            reason_codes = ["prefilter_hard_skip"]
            confidence = 1.0
        else:
            execution_action = "execute"
            reason_codes = ["named_agent_vocative"]
            confidence = 1.0
    elif hints.group_intent_recognition_policy != 1:
        execution_action = "skip"
        reason_codes = ["no_mention_scheduling_disabled"]
        confidence = 1.0
    elif hints.addressing_mode != "none":
        execution_action = "skip"
        reason_codes = ["non_agent_addressing"]
        confidence = 1.0
    elif hard_prefilter_skip:
        execution_action = "skip"
        reason_codes = ["prefilter_hard_skip"]
        confidence = 1.0
    elif model_action == "direct_reply":
        # The caller will attempt the strictly gated model direct-reply path.
        # If any gate rejects it, execute a silent single-final query instead
        # of dropping an explicitly Agent-addressed request.
        execution_action = "execute"
        reason_codes = model_reason_codes or ["model_direct_reply_fallback"]
        confidence = model_confidence
    elif model_action == "execute_agent":
        execution_action = "execute"
        reason_codes = model_reason_codes or ["model_execute_agent"]
        confidence = model_confidence
    elif model_action == "skip":
        execution_action = "skip"
        reason_codes = model_reason_codes or ["model_skip"]
        confidence = model_confidence
    else:
        execution_action = "skip"
        reason_codes = ["missing_model_execution_decision"]
        confidence = 1.0

    if execution_action == "execute" and model_kind in {
        "query",
        "one_shot",
        "durable",
        "scheduled",
        "task_update",
    }:
        kind: ExecutionKind = model_kind  # type: ignore[assignment]
    elif execution_action == "execute":
        kind = _execution_kind(
            message_acts,
            task_events,
            agent_mentioned=agent_mentioned or named_agent_authorized,
        )
    else:
        kind = "none"
    kind, kind_reason = _harden_research_execution_kind(
        request=request,
        execution_action=execution_action,
        kind=kind,
        message_acts=message_acts,
    )
    if kind_reason:
        reason_codes = list(dict.fromkeys([*reason_codes, kind_reason]))
    return IntentPolicyDecision(
        state_action=_state_action(task_events),
        communication_action=_communication_action(gm_decision),
        execution_action=execution_action,
        reason_codes=reason_codes,
        confidence=confidence,
    ), kind


def _state_action(task_events: list[dict[str, Any]]) -> str:
    operations = {str(event.get("operation") or "") for event in task_events}
    if "commit_update" in operations:
        return "commit"
    if operations & {"propose_update", "propose", "create_candidate"}:
        return "propose"
    return "record" if task_events else "none"


def _communication_action(decision: dict[str, Any]) -> str:
    action = str(decision.get("action") or "silence")
    external = str(decision.get("external_action") or "")
    if "clarif" in action or "clarif" in external:
        return "clarify"
    if action in {"warn", "escalate"} or external in {"warn", "escalate"}:
        return "warn"
    if action == "silence" and external in {"", "none", "silence"}:
        return "silence"
    return "reply"


def _execution_kind(
    message_acts: list[dict[str, Any]],
    task_events: list[dict[str, Any]],
    *,
    agent_mentioned: bool,
) -> ExecutionKind:
    kinds = {str(act.get("semantic_kind") or "") for act in message_acts}
    operations = {str(event.get("operation") or "") for event in task_events}
    if "scheduled_action" in kinds:
        return "scheduled"
    if "commit_update" in operations or "task_update" in kinds:
        return "task_update"
    if kinds & {"durable_work", "transformation_request"} or task_events:
        return "durable"
    if "one_shot_action" in kinds:
        return "one_shot"
    return "durable" if agent_mentioned else _QUERY_EXECUTION_KIND


def _harden_research_execution_kind(
    *,
    request: OrchestrationIntentEvaluationRequest,
    execution_action: str,
    kind: ExecutionKind,
    message_acts: list[dict[str, Any]],
) -> tuple[ExecutionKind, str | None]:
    """Promote authorized, long-running research without granting execution.

    ``semantic_kind`` describes what the user wants, so public-information
    research may correctly remain ``informational_query``. ``execution.kind``
    describes the amount of work and drives the delivery UX. The model can
    occasionally collapse both quick facts and multi-source research to
    ``query``; this guard only upgrades an already-authorized execution and
    never turns group conversation into an Agent task.
    """

    if execution_action != "execute" or kind not in {"query", "one_shot"}:
        return kind, None

    semantic_kinds = {
        str(act.get("semantic_kind") or act.get("semanticKind") or "").strip()
        for act in message_acts
    }
    capability_values: list[str] = []
    for act in message_acts:
        raw = act.get("required_capabilities") or act.get("requiredCapabilities") or []
        if isinstance(raw, list):
            capability_values.extend(str(value) for value in raw)

    text = str(request.event.content.text or "")
    no_research_request = bool(_NO_RESEARCH_WORKLOAD_RE.search(text))
    research_request = not no_research_request and bool(_RESEARCH_WORKLOAD_RE.search(text))
    research_semantic_kind = bool(semantic_kinds.intersection({
        "informational_query",
        "realtime_query",
        "business_lookup",
        "transformation_request",
        "one_shot_action",
        "durable_work",
    }))
    research_capability = (
        not no_research_request
        and research_semantic_kind
        and any(
            _RESEARCH_CAPABILITY_RE.search(value)
            for value in capability_values
        )
    )
    if not research_request and not research_capability:
        return kind, None
    return "durable", "research_workload_promoted_to_durable"


_CONTEXT_REFERENCE_MARKERS = (
    "上面",
    "前面",
    "刚才",
    "之前",
    "继续",
    "根据聊天",
    "结合频道",
    "历史消息",
    "上述",
    "最终",
    "总结",
    "汇总",
    "定稿",
    "规范文档",
    "上线规范",
    "再增加",
    "在此基础上",
    "这个文件",
    "那个文件",
    "the above",
    "earlier",
    "previous",
    "continue",
    "conversation",
    "thread",
)

_CURRENT_CHANNEL_HISTORY_MARKERS = (
    "\u7fa4\u91cc",
    "\u7fa4\u804a",
    "\u5f53\u524d\u7fa4",
    "\u672c\u7fa4",
    "\u9891\u9053\u91cc",
    "\u5f53\u524d\u9891\u9053",
    "this channel",
    "this conversation",
)

_HISTORY_AGGREGATION_MARKERS = (
    "\u6240\u6709",
    "\u5168\u90e8",
    "\u54ea\u4e9b",
    "\u5217\u51fa",
    "\u6574\u7406",
    "\u7edf\u8ba1",
    "\u603b\u7ed3",
    "\u6c47\u603b",
    "all",
    "list",
    "summarize",
    "summary",
)


def _select_context_policy(
    event: IMMessageEvent,
    kind: ExecutionKind,
    diagnostics: dict[str, Any],
    *,
    requested_mode: Any = None,
) -> ContextPolicy:
    """Return a conservative, explainable context-loading decision.

    Only an isolated read-only query/one-shot request may skip conversation and
    memory assembly. Threads, replies, attachments, durable work, and explicit
    references to prior chat always require full context.
    """
    reasons: list[str] = []
    if requested_mode == "full_context":
        reasons.append("model_requested_full_context")
    if kind not in {"query", "one_shot"}:
        reasons.append(f"execution_kind:{kind}")
    if diagnostics.get("effect") not in {None, "none", "read_only", "reversible"}:
        reasons.append(f"effect:{diagnostics.get('effect')}")
    if event.conversation.thread_id or event.content.reply_to_message_id:
        reasons.append("thread_or_reply")
    if event.content.attachments:
        reasons.append("attachments")
    text = (event.content.text or "").casefold()
    if any(marker.casefold() in text for marker in _CONTEXT_REFERENCE_MARKERS):
        reasons.append("historical_reference")
    if (
        any(marker.casefold() in text for marker in _CURRENT_CHANNEL_HISTORY_MARKERS)
        and any(marker.casefold() in text for marker in _HISTORY_AGGREGATION_MARKERS)
    ):
        reasons.append("current_channel_history_aggregation")
    if reasons:
        return ContextPolicy(mode="full_context", reason_codes=reasons)
    return ContextPolicy(
        mode="current_message_only",
        reason_codes=["isolated_read_only_request"],
    )


_CROSS_CHANNEL_MARKERS = (
    "跨群",
    "其他群",
    "其它群",
    "所有群",
    "各个群",
    "全部项目",
    "所有项目",
    "所有事情",
    "全部事情",
    "所有任务",
    "全部任务",
    "整体进展",
    "全局进展",
    "across channels",
    "all channels",
    "all projects",
    "everything i am responsible for",
)

_GLOBAL_SCOPE_MARKERS = _CROSS_CHANNEL_MARKERS
_HISTORY_SCOPE_MARKERS = (
    "\u4e0a\u6b21",
    "\u4e4b\u524d",
    "\u4ee5\u524d",
    "\u5386\u53f2",
    "\u6700\u8fd1\u8fdb\u5c55",
    "previously",
    "last time",
    "history",
    "historical",
)
_EXTERNAL_HISTORY_MARKERS = (
    "\u5176\u4ed6\u5730\u65b9",
    "\u5176\u5b83\u5730\u65b9",
    "\u522b\u5904",
    "\u522b\u7684\u5730\u65b9",
    "\u5176\u4ed6\u4f1a\u8bdd",
    "\u5176\u5b83\u4f1a\u8bdd",
    "\u522b\u7684\u4f1a\u8bdd",
    "elsewhere",
    "somewhere else",
    "another conversation",
    "other conversation",
)
_LOOKUP_ACTION_MARKERS = (
    "\u53d1\u6211\u4e00\u4e0b",
    "\u53d1\u7ed9\u6211",
    "\u7ed9\u6211\u4e00\u4e0b",
    "\u627e\u4e00\u4e0b",
    "\u627e\u51fa\u6765",
    "\u62ff\u51fa\u6765",
    "\u8fd8\u8bb0\u5f97",
    "send me",
    "find the",
    "retrieve",
)
_DELIVERABLE_MARKERS = (
    "\u6587\u6848",
    "\u65b9\u6848",
    "\u62a5\u544a",
    "\u6587\u4ef6",
    "\u6587\u6863",
    "\u8868\u683c",
    "\u9644\u4ef6",
    "\u56fe\u7247",
    "\u6750\u6599",
    "copy",
    "proposal",
    "report",
    "document",
    "file",
    "attachment",
)
_PERSONAL_FACT_MARKERS = (
    "\u751f\u65e5",
    "\u51fa\u751f\u65e5\u671f",
    "\u5de5\u53f7",
    "\u5458\u5de5\u53f7",
    "\u624b\u673a\u53f7",
    "\u90ae\u7bb1",
    "\u90e8\u95e8",
    "birthday",
    "date of birth",
    "employee id",
    "phone number",
    "email address",
)
_FIRST_PERSON_MARKERS = (
    "\u6211\u7684",
    "\u6211\u662f",
    "\u6211\u5728",
    "\u6211\u544a\u8bc9",
    "\u6211\u8ddf\u4f60",
    " my ",
    " i told ",
)
_LATEST_MARKERS = ("\u6700\u65b0", "\u6700\u65b0\u7248", "latest", "newest")
_DIRECT_SCOPE_MARKERS = (
    "\u79c1\u804a\u91cc",
    "\u79c1\u804a\u4e2d",
    "\u5355\u804a\u91cc",
    "\u5355\u804a\u4e2d",
    "direct message",
    "private chat",
)
_ARTIFACT_MARKERS = (
    "\u6587\u4ef6",
    "\u6587\u6863",
    "\u9644\u4ef6",
    "\u56fe\u7247",
    "artifact",
    "attachment",
    "document",
    "file",
)
_WORK_RECORD_MARKERS = (
    "\u6280\u672f\u9009\u578b",
    "\u9009\u578b",
    "\u4e0a\u7ebf\u89c4\u8303",
    "\u89c4\u8303",
    "\u9879\u76ee\u8fdb\u5c55",
    "\u4efb\u52a1\u8fdb\u5c55",
    "\u51b3\u5b9a",
    "\u51b3\u7b56",
    "\u7ed3\u8bba",
    "\u4ea4\u4ed8\u7269",
    "technical selection",
    "decision",
    "project status",
)


_CHANNEL_DECORATION_PAIRS = {
    "'": "'", '"': '"', "‘": "’", "“": "”", "「": "」", "『": "』",
    "《": "》", "【": "】", "（": "）", "(": ")", "[": "]", "{": "}",
    "~": "~", "～": "～", "*": "*", "_": "_", "`": "`",
}
_CHANNEL_REFERENCE_LEADING = re.compile(
    r"^(?:@[A-Za-z0-9_.-]+\s+)?(?:请|帮忙|麻烦|给我在|帮我在|查下|查一下|看看|看下|只根据|根据|总结一下|总结|从|在|叫|群名\s*[:：=]?\s*)+",
    flags=re.IGNORECASE,
)
_CONVERSATION_DISCOVERY_RE = re.compile(
    r"(?:哪些|哪几个|查(?:下|一下)|找(?:下|一下)).{0,12}(?:群聊|群|频道).{0,12}(?:聊|讨论|提到|关于|相关)",
    flags=re.IGNORECASE,
)


def _normalize_channel_reference(raw: str) -> tuple[str, float]:
    """Peel only outer decoration; internal channel-name symbols are data."""

    # Preserve the user's internal spelling for traceability and prompt
    # provenance. The resolver performs NFKC/case normalization on both sides
    # when matching catalog entries.
    value = str(raw or "").strip()
    confidence = 1.0
    for _ in range(3):
        if len(value) < 2:
            break
        opener, closer = value[0], value[-1]
        expected = _CHANNEL_DECORATION_PAIRS.get(opener)
        if expected == closer:
            value = value[1:-1].strip()
            continue
        # Only an opening decoration at the outer boundary is evidence that
        # the caller attempted to quote the whole name. A closing symbol by
        # itself may legitimately be the tail of an internal name such as
        # ``项目（一期）`` after NFKC normalization.
        if opener in _CHANNEL_DECORATION_PAIRS:
            confidence = min(confidence, 0.72)
            value = (
                value[1:-1].strip()
                if closer in _CHANNEL_DECORATION_PAIRS.values()
                else value[1:].strip()
            )
            continue
        break
    return value, confidence


def _explicit_channel_references(text: str) -> list[SourceChannelReference]:
    """Extract channel names from natural language without guessing ids."""

    if _CONVERSATION_DISCOVERY_RE.search(text):
        return []
    patterns = (
        r"(?:看看|看下|群名\s*[:：=]?\s*)\s*(.{1,80}?)(?=$|[，。！？；,:;])",
        r"(?:在|从|叫|名称包含|\b(?:from|in)\b)\s*([^，。！？；,:;\r\n]{1,80}?)\s*(?:群聊|群|频道|channel)(?:里|中|最近|都|的|(?=$|[，。！？；,:;]))",
        r"(?:在|从)\s*(.{1,80}?)\s*(?:里|中)(?=总结|找|查|看|聊)",
        r"(?:两个|所有)\s*([^，。！？；,:;\r\n]{1,50}?)(?=分别聊|都聊|分别总结|都总结)",
        r"(?:^|[\s，。！？；,:;])(?:@[A-Za-z0-9_.-]+\s+)?([^，。！？；,:;\r\n]{1,50}?)(?=都聊(?:了)?(?:哪些|什么)|里(?:都)?(?:聊|有|总结|找|查|看)|最近(?:在|怎样|怎么样|聊|有)|群里|群聊里)",
        r"(?:^|[\s，。！？；,:;])([A-Za-z0-9.+_&/#~（）()-]{1,80})\s*(?:群聊|群|channel)(?:里|中|最近|都|(?=$|[，。！？；,:;]))",
    )
    reference_only_names = {
        "current",
        "same",
        "that",
        "the",
        "this",
        "当前",
        "该",
        "这个",
        "那个",
        "\u5176\u4ed6",
        "\u5176\u5b83",
        "\u76f8\u5173",
        "\u5176\u4ed6\u76f8\u5173",
        "\u5176\u5b83\u76f8\u5173",
        "\u7fa4\u804a",
        "\u79c1\u804a",
    }
    references: list[SourceChannelReference] = []
    seen: set[str] = set()
    for pattern in patterns:
        for match in re.finditer(pattern, text, flags=re.IGNORECASE):
            raw = match.group(1).strip()
            extracted = _CHANNEL_REFERENCE_LEADING.sub("", raw).strip()
            normalized, confidence = _normalize_channel_reference(extracted)
            normalized = re.sub(r"(?:群聊|频道|群)(?:里|中)?$", "", normalized).strip()
            normalized = re.sub(r"(?:的|那个)$", "", normalized).strip()
            key = normalized.casefold()
            if normalized and key not in reference_only_names and key not in seen:
                seen.add(key)
                references.append(SourceChannelReference(
                    raw_text=raw,
                    extracted_text=extracted,
                    normalized_text=normalized,
                    confidence=confidence,
                ))
    return references[:4]


def _explicit_channel_names(text: str) -> list[str]:
    return [item.normalized_text for item in _explicit_channel_references(text)]

# Keep the runtime matching constants ASCII-source-safe. Some Windows Git and
# patch pipelines can reinterpret raw CJK source bytes even when the file is
# UTF-8; explicit escapes preserve the exact code points in every image build.
_CROSS_CHANNEL_MARKERS = (
    "\u8de8\u7fa4",
    "\u5176\u4ed6\u7fa4",
    "\u5176\u5b83\u7fa4",
    "\u6240\u6709\u7fa4",
    "\u5404\u4e2a\u7fa4",
    "\u5168\u90e8\u9879\u76ee",
    "\u6240\u6709\u9879\u76ee",
    "\u6240\u6709\u4e8b\u60c5",
    "\u5168\u90e8\u4e8b\u60c5",
    "\u6240\u6709\u4efb\u52a1",
    "\u5168\u90e8\u4efb\u52a1",
    "\u6574\u4f53\u8fdb\u5c55",
    "\u5168\u5c40\u8fdb\u5c55",
    "\u5176\u4ed6\u76f8\u5173\u7fa4",
    "\u5176\u5b83\u76f8\u5173\u7fa4",
    "\u76f8\u5173\u7fa4\u804a",
    "across channels",
    "all channels",
    "all projects",
    "everything i am responsible for",
)
_GLOBAL_SCOPE_MARKERS = _CROSS_CHANNEL_MARKERS


def _select_context_requirement(
    event: IMMessageEvent,
    model_decision: Any,
) -> ContextRequirement:
    """Normalize model retrieval guidance and keep broad recall explainable."""

    decision = model_decision if isinstance(model_decision, dict) else {}
    raw = decision.get("context_requirement")
    raw = raw if isinstance(raw, dict) else {}
    if not raw:
        raw = {
            "retrieval_scope": decision.get("retrieval_scope"),
            "search_queries": [decision.get("retrieval_query")]
            if decision.get("retrieval_query")
            else [],
        }
    text = str(event.content.text or "").strip()
    folded = text.casefold()
    catalog_intent = detect_agent_conversation_catalog_intent(text)
    explicit_broad_request = any(marker.casefold() in folded for marker in _GLOBAL_SCOPE_MARKERS)
    explicit_direct_request = any(marker.casefold() in folded for marker in _DIRECT_SCOPE_MARKERS)
    source_channel_refs = _explicit_channel_references(text)
    source_channel_names = [item.normalized_text for item in source_channel_refs]
    conversation_discovery = bool(_CONVERSATION_DISCOVERY_RE.search(text))
    source_channel_mode = (
        "all_matches"
        if source_channel_names
        and any(marker in folded for marker in ("所有", "两个", "全部", "分别", "哪些", "all"))
        else "single"
    )
    direct_only_request = bool(
        explicit_direct_request
        and not explicit_broad_request
        and not source_channel_names
    )
    mixed_group_and_direct_request = bool(
        explicit_direct_request and explicit_broad_request and not source_channel_names
    )
    historical_request = any(marker.casefold() in folded for marker in _HISTORY_SCOPE_MARKERS)
    external_history_request = any(
        marker.casefold() in folded for marker in _EXTERNAL_HISTORY_MARKERS
    )
    artifact_request = any(marker.casefold() in folded for marker in _ARTIFACT_MARKERS)
    lookup_action = any(marker.casefold() in folded for marker in _LOOKUP_ACTION_MARKERS)
    deliverable_request = lookup_action and any(
        marker.casefold() in folded for marker in _DELIVERABLE_MARKERS
    )
    personal_fact_request = any(
        marker.casefold() in folded for marker in _PERSONAL_FACT_MARKERS
    ) and any(marker.casefold() in f" {folded} " for marker in _FIRST_PERSON_MARKERS)
    messages_only = any(
        marker in folded
        for marker in (
            "\u4e0d\u8981\u6587\u6863\u91cc\u7684",
            "\u4e0d\u8981\u6587\u4ef6\u91cc\u7684",
            "\u7528\u6237\u63d0\u5230\u7684",
            "\u804a\u5929\u91cc\u7684\u539f\u8bdd",
            "not from documents",
            "chat messages only",
        )
    )
    human_messages_only = any(
        marker in folded
        for marker in (
            "\u7528\u6237\u63d0\u5230\u7684",
            "\u7528\u6237\u8bf4\u7684",
            "\u4eba\u8bf4\u7684",
            "mentioned by users",
            "said by users",
        )
    )
    artifacts_only = any(
        marker in folded
        for marker in (
            "\u6587\u6863\u91cc\u7684",
            "\u6587\u4ef6\u91cc\u7684",
            "\u9644\u4ef6\u91cc\u7684",
            "from the document",
            "from the file",
        )
    ) and not messages_only
    content_scope = (
        "human_messages_only"
        if human_messages_only
        else "messages_only"
        if messages_only
        else "artifacts_only"
        if artifacts_only
        else "any"
    )
    work_record_request = any(
        marker.casefold() in folded for marker in _WORK_RECORD_MARKERS
    )
    requested_scope = str(raw.get("retrieval_scope") or "current_scope")
    raw_strategy = str(raw.get("retrieval_strategy") or "").strip()
    allowed_strategies = {
        "current_only",
        "current_then_cross",
        "cross_only",
        "current_plus_cross",
    }
    if catalog_intent.kind == "agent_conversation_catalog":
        strategy = "cross_only"
    elif (
        source_channel_names
        or direct_only_request
        or external_history_request
        or conversation_discovery
    ):
        strategy = "cross_only"
    elif explicit_broad_request:
        strategy = "current_plus_cross"
    elif (
        historical_request
        or deliverable_request
        or personal_fact_request
        or work_record_request
        or requested_scope == "cross_channel"
    ):
        strategy = "current_then_cross"
    elif raw_strategy in allowed_strategies:
        strategy = raw_strategy
    else:
        strategy = "current_only"
    scope = "cross_channel" if strategy != "current_only" else "current_scope"
    source_scope = (
        "channel"
        if source_channel_names or conversation_discovery or catalog_intent.kind == "agent_conversation_catalog"
        else "direct"
        if direct_only_request
        else "auto"
    )
    query_class = str(raw.get("query_class") or "current_conversation")
    allowed_classes = {
        "current_conversation",
        "channel_content",
        "conversation_discovery",
        "global_history",
        "responsibility_overview",
        "status_overview",
        "historical_lookup",
        "artifact_lookup",
        "agent_conversation_catalog",
    }
    if query_class not in allowed_classes:
        query_class = "current_conversation"
    if catalog_intent.kind == "agent_conversation_catalog":
        query_class = "agent_conversation_catalog"
    elif conversation_discovery:
        query_class = "conversation_discovery"
    elif source_channel_names:
        query_class = "channel_content"
    elif query_class == "current_conversation":
        if (
            historical_request
            or external_history_request
            or deliverable_request
            or personal_fact_request
            or work_record_request
            or source_channel_names
            or direct_only_request
        ):
            query_class = "historical_lookup"
        elif artifact_request:
            query_class = "artifact_lookup"
        elif explicit_broad_request:
            query_class = "responsibility_overview"

    if query_class == "agent_conversation_catalog":
        query_type = "conversation_catalog_lookup"
        expected_evidence = "conversation_membership"
    elif personal_fact_request:
        query_type = "personal_fact_lookup"
        expected_evidence = "fact"
    elif deliverable_request or query_class == "artifact_lookup":
        query_type = "deliverable_lookup"
        expected_evidence = "artifact" if artifact_request else "text_or_artifact"
    elif query_class in {"responsibility_overview", "status_overview"}:
        query_type = "status_lookup"
        expected_evidence = "status"
    elif historical_request or external_history_request or work_record_request or conversation_discovery:
        query_type = "historical_lookup"
        expected_evidence = "text"
    else:
        query_type = "current_query"
        expected_evidence = "any"

    temporal_scope = (
        "latest"
        if any(marker.casefold() in folded for marker in _LATEST_MARKERS)
        else "historical"
        if historical_request or external_history_request or deliverable_request
        else "unspecified"
    )
    source_hint = (
        "named_channel"
        if source_channel_names
        else "direct"
        if direct_only_request
        else "other"
        if external_history_request
        else "auto"
    )

    dimensions = _clean_string_list(raw.get("dimensions"), limit=8)
    if scope == "cross_channel" and not dimensions and query_class in {
        "responsibility_overview",
        "status_overview",
    }:
        dimensions = ["status", "deliverables", "blockers", "next_steps"]
    queries = _clean_string_list(raw.get("search_queries"), limit=6)
    if text and text not in queries:
        queries.insert(0, text[:240])
    focused_query = _focused_evidence_query(
        folded=folded,
        query_type=query_type,
        source_channel_names=source_channel_names,
    )
    if focused_query:
        queries = [queries[0], focused_query, *queries[1:]] if queries else [focused_query]
        queries = list(dict.fromkeys(queries))[:6]
    if scope == "cross_channel" and query_class in {
        "responsibility_overview",
        "status_overview",
    }:
        # Rebuild from authoritative inputs so a legacy/default query literal
        # cannot leak locale-corrupted text into the retrieval contract.
        queries = _clean_string_list(raw.get("search_queries"), limit=5)
        if text and text not in queries:
            queries.insert(0, text[:240])
        stable_progress_query = (
            "\u9879\u76ee\u8fdb\u5c55 \u5f53\u524d\u72b6\u6001 "
            "\u5df2\u5b8c\u6210 \u672a\u5b8c\u6210 \u963b\u585e "
            "\u98ce\u9669 \u4ea4\u4ed8\u7269 \u4e0b\u4e00\u6b65"
        )
        if stable_progress_query not in queries:
            queries = [*queries[:5], stable_progress_query]
    translation = translate_memory_queries(
        original_query=text,
        model_queries=queries,
        query_class=query_class,
        dimensions=dimensions,
    )
    queries = list(translation.search_queries)
    dimensions = list(translation.dimensions)
    reasons = _clean_string_list(raw.get("reason_codes"), limit=8)
    if explicit_broad_request:
        reasons.append("explicit_broad_responsibility_request")
    reasons.extend(catalog_intent.reason_codes)
    if source_channel_names:
        reasons.append("explicit_source_channel")
    if conversation_discovery:
        reasons.append("conversation_discovery")
    if direct_only_request:
        reasons.append("explicit_requester_agent_direct_source")
    if external_history_request:
        reasons.append("explicit_external_history_source")
    if deliverable_request:
        reasons.append("named_deliverable_lookup")
    if personal_fact_request:
        reasons.append("requester_personal_fact_lookup")
    if mixed_group_and_direct_request:
        reasons.append("mixed_group_and_requester_direct_sources")
    if strategy == "current_then_cross":
        reasons.append("current_scope_first_with_cross_fallback")
    reasons = list(dict.fromkeys(reasons))
    if not reasons:
        reasons = ["current_conversation_sufficient"]
    return ContextRequirement(
        retrieval_scope=scope,
        retrieval_strategy=strategy,
        source_scope=source_scope,
        source_channel_names=source_channel_names,
        source_channel_refs=source_channel_refs,
        source_channel_mode=source_channel_mode,
        content_scope=content_scope,
        query_class=query_class,
        query_type=query_type,
        temporal_scope=temporal_scope,
        source_hint=source_hint,
        expected_evidence=expected_evidence,
        dimensions=dimensions,
        search_queries=queries[:6],
        unresolved_references=list(translation.unresolved_references),
        reason_codes=reasons,
    )


def _focused_evidence_query(
    *,
    folded: str,
    query_type: str,
    source_channel_names: list[str],
) -> str:
    """Build the compact second query used for final evidence ranking.

    The first query remains the complete user instruction.  This variant only
    carries evidence nouns, preventing routing language such as "elsewhere"
    from outranking the requested personal fact or deliverable.
    """

    markers: tuple[str, ...]
    if query_type == "personal_fact_lookup":
        markers = _PERSONAL_FACT_MARKERS
    elif query_type == "deliverable_lookup":
        markers = (*_DELIVERABLE_MARKERS, *_WORK_RECORD_MARKERS)
    elif query_type in {"historical_lookup", "status_lookup"}:
        markers = _WORK_RECORD_MARKERS
    else:
        markers = ()
    matched = [marker for marker in markers if marker.casefold() in folded]
    values = [*source_channel_names, *matched]
    return " ".join(dict.fromkeys(value.strip() for value in values if value.strip()))[:240]


def _clean_string_list(value: Any, *, limit: int) -> list[str]:
    if not isinstance(value, list):
        return []
    cleaned: list[str] = []
    for item in value:
        text = str(item or "").strip()
        if text and text not in cleaned:
            cleaned.append(text[:240])
        if len(cleaned) >= limit:
            break
    return cleaned


def _primary_task(intent: dict[str, Any]) -> dict[str, Any] | None:
    task_events = intent.get("task_events") or []
    for event in task_events:
        description = event.get("task_description")
        if isinstance(description, dict) and description.get("title"):
            return description
    executable_kinds = {
        "transformation_request",
        "one_shot_action",
        "scheduled_action",
        "durable_work",
        "task_update",
    }
    for act in intent.get("message_acts") or []:
        if str(act.get("act_type") or "") not in {"request", "refine", "correct"}:
            continue
        if str(act.get("semantic_kind") or "") not in executable_kinds:
            continue
        goal = str(act.get("goal") or "").strip()
        if not goal:
            continue
        facts = {
            str(item.get("key") or "").strip(): item.get("value")
            for item in (act.get("fact_updates") or [])
            if isinstance(item, dict) and str(item.get("key") or "").strip()
        }
        task: dict[str, Any] = {
            "title": goal,
            "objective": goal,
        }
        deliverable = facts.get("deliverable")
        if deliverable:
            task["deliverable"] = deliverable
        required_capabilities = [
            str(item).strip()
            for item in (act.get("required_capabilities") or [])
            if str(item).strip()
        ]
        if required_capabilities:
            task["required_capabilities"] = required_capabilities
        evidence_message_ids = [
            str(item).strip()
            for item in (act.get("evidence_message_ids") or [])
            if str(item).strip()
        ]
        if evidence_message_ids:
            task["evidence_message_ids"] = evidence_message_ids
        return task
    return None


def _primary_task_event(intent: dict[str, Any]) -> dict[str, Any] | None:
    for event in intent.get("task_events") or []:
        description = event.get("task_description")
        if isinstance(description, dict) and description.get("title"):
            return dict(event)
    return None


def _execution_task(
    primary_task: dict[str, Any] | None,
    primary_task_event: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """Preserve task-update identity inside the minimal v2 execution directive."""

    if primary_task is None:
        return None
    task = dict(primary_task)
    event = primary_task_event or {}
    for key in ("operation", "link_type", "link_id", "task_id"):
        if event.get(key) is not None:
            task[key] = event[key]
    return task


def _extract_safety(
    decision: dict[str, Any],
    intent: dict[str, Any],
) -> dict[str, Any] | None:
    action = str(decision.get("action") or "")
    reason_codes = set(decision.get("reason_codes") or [])
    safety_codes = {"harassment_or_threat", "privileged_owner_gap"}
    if action not in {"escalate", "risk_reminder"} and not (reason_codes & safety_codes):
        return None
    return {
        "action": action,
        "draft": decision.get("message_draft"),
        "reason": decision.get("reason"),
        "reason_codes": sorted(reason_codes),
        "urgency": "high" if action == "escalate" else "medium",
        "confidence": float(decision.get("confidence") or 0.0),
    }
