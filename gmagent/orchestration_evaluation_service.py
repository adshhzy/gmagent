from __future__ import annotations

import logging
import re
import time
from typing import Any

from .decision_logging import emit_decision, intent_correlation
from .llm_io_logging import bind_llm_correlation
from .engine import GMAgentEngine
from .integration_schema import IMMessageEvent
from .orchestration_contract import (
    ContextPolicy,
    ExecutionKind,
    OrchestrationIntentEvaluationRequest,
    OrchestrationIntentEvaluationResponse,
    OrchestrationIntentDecisionResponse,
    AgentExecutionDirective,
    RoutingHints,
)

logger = logging.getLogger(__name__)

# semantic-schedule 当前没有直接回答通道，query 类统一派 Agent 执行。
_QUERY_EXECUTION_KIND: ExecutionKind = "query"

# 判定"需要 Agent 执行"的语义类型（goal lane 的可执行语义）。
_EXECUTABLE_SEMANTIC_KINDS = {
    "informational_query",
    "realtime_query",
    "business_lookup",
    "diagnostic_request",
    "transformation_request",
    "one_shot_action",
    "scheduled_action",
    "privileged_action",
    "durable_work",
    "task_update",
}

# 明确的"不需要执行"动作。
_NON_EXECUTABLE_DECISION_ACTIONS = {"silence"}
_EXECUTABLE_ACT_TYPES = {
    "request",
    "question",
    "refine",
    "correct",
    "confirm",
    "cancel",
    "approve",
    "reject",
}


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
    ) -> None:
        self.default_model = default_model
        self.force_mock = force_mock

    async def evaluate(
        self,
        request: OrchestrationIntentEvaluationRequest,
        *,
        request_id: str | None = None,
        endpoint: str = "/api/v1/orchestration/intent-evaluations",
    ) -> OrchestrationIntentEvaluationResponse:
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
        normative_statement_only = _is_normative_statement_without_execution_request(
            request.event.content.text,
            routing_hints=request.routing_hints,
        )
        if normative_statement_only:
            diagnostics = {
                "route": "deterministic_skip",
                "rule": "normative_statement_only",
                "candidate_agent_ids": [
                    member.id
                    for member in request.members
                    if member.actor_type == "agent"
                ],
                "normative_statement_only": True,
            }
            context_policy = ContextPolicy(
                mode="current_message_only",
                reason_codes=["normative_statement_only"],
            )
            emit_decision(
                "gmagent.intent.prefilter",
                stage="prefilter",
                correlation=correlation,
                basis={"message_text": request.event.content.text},
                result={
                    "route": "deterministic_skip",
                    "matchedSignals": ["normative_statement_only"],
                },
            )
            emit_decision(
                "gmagent.intent.execution_decision",
                stage="execution_decision",
                correlation=correlation,
                basis={
                    "rule": "normative_statement_only",
                    "routing_hints": request.routing_hints.model_dump(by_alias=True),
                },
                result={
                    "needs_agent_execution": False,
                    "execution_kind": "none",
                    "confidence": 1.0,
                    "reason_codes": ["normative_statement_only"],
                    "primary_task": None,
                    "safety": None,
                },
            )
            emit_decision(
                "gmagent.intent.context_policy",
                stage="context_policy",
                correlation=correlation,
                basis={"execution_kind": "none", "diagnostics": diagnostics},
                result=context_policy.model_dump(by_alias=True),
            )
            response = OrchestrationIntentEvaluationResponse(
                needs_agent_execution=False,
                execution_kind="none",
                confidence=1.0,
                reason_codes=["normative_statement_only"],
                reason="Policy or constraint statement without an execution request",
                primary_task=None,
                safety=None,
                diagnostics=diagnostics,
                context_policy=context_policy,
            )
            emit_decision(
                "gmagent.intent.response",
                stage="api_output",
                correlation=correlation,
                basis={"endpoint": endpoint, "route": "deterministic_skip"},
                result={"status": 200},
                output_payload=response.model_dump(by_alias=True),
                duration_ms=int((time.monotonic() - started) * 1000),
            )
            return response

        engine = GMAgentEngine(group_members=_members_to_engine(request.members))
        if self.default_model:
            try:
                engine.set_model(self.default_model)
            except ValueError:
                logger.warning("orchestration model %r unavailable; using default", self.default_model)
        _preload_recent_messages(engine, request.recent_messages)

        event = request.event
        message = _event_to_chat_message(event)
        external_context: dict[str, Any] = {}
        if request.group_context.strip():
            external_context["conversationSummary"] = request.group_context
        if request.task_state_summary:
            external_context["taskStateSummary"] = request.task_state_summary
        if request.continuation_candidate:
            external_context["continuationCandidate"] = request.continuation_candidate

        try:
            with bind_llm_correlation(correlation):
                result = await engine.ingest_message(
                    message,
                    external_context=external_context or None,
                    force_mock=self.force_mock,
                )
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
        reason_codes = list(decision.get("reason_codes") or [])

        needs_execution, kind = _evaluate_execution_need(
            intent,
            result,
            routing_hints=request.routing_hints,
        )
        confidence = float(decision.get("confidence") or 0.0)
        if needs_execution:
            executable_acts = _executable_message_acts(intent)
            if executable_acts:
                confidence = max(
                    confidence,
                    max(float(act.get("confidence") or 0.0) for act in executable_acts),
                )
                if set(reason_codes).issubset({"no_state_change", "social_or_non_task"}):
                    reason_codes = ["executable_message_act"]
        primary_task = _primary_task(intent)
        primary_task_event = _primary_task_event(intent)

        safety = _extract_safety(decision, intent)
        # gmagent owns the final execution decision.  A safety escalation must
        # therefore be resolved here instead of asking semantic-schedule to
        # reinterpret safety metadata and override the returned action.
        if safety and safety.get("action") == "escalate":
            needs_execution = False
            kind = "none"
            primary_task = None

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
            "normative_statement_only": normative_statement_only,
        }
        context_policy = _select_context_policy(event, kind, diagnostics)
        emit_decision(
            "gmagent.intent.skill_result",
            stage="skill_result",
            correlation=correlation,
            basis={"route": routing, "model": meta.get("model") or self.default_model, "force_mock": self.force_mock},
            result={"message_acts": intent.get("message_acts") or [], "task_events": intent.get("task_events") or [], "gm_agent_decision": decision, "pipeline_meta": meta},
        )
        emit_decision(
            "gmagent.intent.execution_decision",
            stage="execution_decision",
            correlation=correlation,
            basis={"routing_hints": request.routing_hints.model_dump(by_alias=True), "routing": routing, "message_acts": intent.get("message_acts") or [], "task_events": intent.get("task_events") or [], "decision_action": decision.get("action")},
            result={"needs_agent_execution": needs_execution, "execution_kind": kind, "confidence": confidence, "reason_codes": reason_codes, "primary_task": primary_task, "safety": safety},
        )
        emit_decision(
            "gmagent.intent.context_policy",
            stage="context_policy",
            correlation=correlation,
            basis={"execution_kind": kind, "diagnostics": diagnostics, "thread_id": event.conversation.thread_id, "reply_to_message_id": event.content.reply_to_message_id, "attachment_count": len(event.content.attachments), "current_text": event.content.text},
            result=context_policy.model_dump(by_alias=True),
        )

        response = OrchestrationIntentEvaluationResponse(
            needs_agent_execution=needs_execution,
            execution_kind=kind,
            confidence=confidence,
            reason_codes=reason_codes,
            reason=str(decision.get("reason") or ""),
            primary_task=primary_task,
            primary_task_event=primary_task_event,
            safety=safety,
            diagnostics=diagnostics,
            context_policy=context_policy,
        )
        emit_decision(
            "gmagent.intent.response",
            stage="api_output",
            correlation=correlation,
            basis={"endpoint": endpoint},
            result={"status": 200},
            output_payload=response.model_dump(by_alias=True),
            duration_ms=int((time.monotonic() - started) * 1000),
        )
        return response

    async def decide(
        self,
        request: OrchestrationIntentEvaluationRequest,
    ) -> OrchestrationIntentDecisionResponse:
        """Return the minimal authoritative execution contract used by semantic-schedule."""

        correlation = intent_correlation(request)
        legacy = await self.evaluate(
            request,
            request_id=correlation["request_id"],
            endpoint="/api/v2/orchestration/intent-decisions",
        )
        execution = None
        action = "skip"
        safety_escalated = bool(
            legacy.safety and legacy.safety.get("action") == "escalate"
        )
        if legacy.needs_agent_execution and not safety_escalated:
            action = "execute_agent"
            execution = AgentExecutionDirective(
                kind=legacy.execution_kind,
                task=_execution_task(
                    legacy.primary_task,
                    legacy.primary_task_event,
                ),
                context_mode=legacy.context_policy.mode,
            )
        response = OrchestrationIntentDecisionResponse(
            decision_id=correlation["request_id"],
            action=action,
            execution=execution,
            safety=legacy.safety,
        )
        emit_decision(
            "gmagent.intent.final_decision",
            stage="final_decision",
            correlation=correlation,
            basis={
                "confidence": legacy.confidence,
                "reason_codes": legacy.reason_codes,
                "reason": legacy.reason,
                "diagnostics": legacy.diagnostics,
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


def _evaluate_execution_need(
    intent: dict[str, Any],
    result: dict[str, Any],
    *,
    routing_hints: RoutingHints,
) -> tuple[bool, ExecutionKind]:
    """Decide whether Agent execution is required.

    Unlike the persistent path, there is no candidate/task state and no
    direct-answer lane in the orchestrator, so every non-trivial request maps
    to Agent execution. Pure social/acknowledge/no-state messages return False.

    An explicit Agent @-mention is an execution signal even when the provider
    leaves semantic_kind unset. The Agent mention is derived from the caller's
    ``routing_hints`` (mentionRoute + mentionedAgentIds), NOT from the raw
    ``mention`` prefilter signal — the latter matches any ``@...`` including
    @human social pings.
    """
    task_events = intent.get("task_events") or []
    decision = intent.get("gm_agent_decision") or {}
    decision_action = str(decision.get("action") or "silence")
    # Agent 提及只能来自 routing_hints：mentionRoute 为 single/multi 且
    # mentionedAgentIds 非空才算。文本中的任意 @human 不是执行信号。
    agent_mentioned = (
        routing_hints.mention_route in {"single", "multi"}
        and bool(routing_hints.mentioned_agent_ids)
    )
    # 文本里确实出现了 @，但 routing_hints 确认没有 Agent 被提及：
    # 这是 @human 社交消息，上层已明确不触发 Agent 任务，应抑制执行。
    # 但真实 task_events（provider 判定的明确任务）仍应执行——例如
    # 用户在无 @ 场景直接下达命令。
    human_mention_only = routing_hints.addressing_mode == "human_only"
    routing = result.get("routing") or (result.get("model") or {}).get("routing") or {}
    no_mention_task_route = (
        routing_hints.no_mention_scheduling_enabled
        and routing_hints.addressing_mode == "none"
        and str(routing.get("route") or "") == "task_intent"
    )

    executable_acts = _executable_message_acts(intent)

    # 确定性执行信号：显式 Agent @ 提及，或路由已判定为任务意图
    # （仅当没有 @human 社交信号时路由才可作为执行依据）。
    strong_execution_signal = agent_mentioned or no_mention_task_route
    # task_events are state deltas, not execution commands. In this stateless
    # endpoint they may enrich primaryTask, but cannot independently launch an
    # Agent. Execution requires an addressed Agent, an enabled no-mention task
    # route, an executable message act, or an explicit internal dispatch
    # decision.
    internal_dispatch = decision_action == "create_agent_task" or str(
        decision.get("external_action") or ""
    ) == "dispatch_agent"
    if not executable_acts and not strong_execution_signal and not internal_dispatch:
        return False, "none"
    if human_mention_only and not internal_dispatch:
        # @human 社交消息（有 @ 但 routing_hints 确认无 Agent 提及）：
        # 不触发执行，除非 provider 明确产出了任务事件。
        return False, "none"
    if (
        decision_action in _NON_EXECUTABLE_DECISION_ACTIONS
        and not executable_acts
        and not strong_execution_signal
        and not internal_dispatch
    ):
        return False, "none"

    kinds = {str(act.get("semantic_kind") or "") for act in executable_acts}
    has_task_update = any(
        str(event.get("operation") or "") == "commit_update"
        for event in task_events
    )
    durable = any(kind in {"durable_work", "task_update"} for kind in kinds) or has_task_update
    scheduled = "scheduled_action" in kinds or "schedule" in {
        str(act.get("goal_key") or "") for act in executable_acts
    }
    one_shot = "one_shot_action" in kinds
    if scheduled:
        kind: ExecutionKind = "scheduled"
    elif durable:
        kind = "task_update" if has_task_update else "durable"
    elif one_shot:
        kind = "one_shot"
    elif agent_mentioned:
        # 显式 Agent @ 提及或路由判定任务，即使 provider 未产出语义类型也执行。
        kind = "durable"
    elif no_mention_task_route:
        kind = _QUERY_EXECUTION_KIND
    else:
        kind = _QUERY_EXECUTION_KIND
    return True, kind


def _executable_message_acts(intent: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        act
        for act in (intent.get("message_acts") or [])
        if str(act.get("act_type") or "") in _EXECUTABLE_ACT_TYPES
        and str(act.get("semantic_kind") or "") in _EXECUTABLE_SEMANTIC_KINDS
    ]


_EXPLICIT_EXECUTION_REQUEST = re.compile(
    r"^\s*(?:@\S+\s*)*(?:"
    r"请(?:你|帮|用|根据|总结|分析|生成|创建|整理|查询|修改|修复|执行|输出|列出|写|做)?|"
    r"帮忙|帮我|麻烦|能否|可以(?:帮|请)?|请问|告诉我|给我|"
    r"总结|分析|生成|创建|整理|查询|修改|修复|执行|输出|列出"
    r")",
    flags=re.IGNORECASE,
)
_NORMATIVE_STATEMENT = re.compile(
    r"(?:规范\s*[：:]|(?:必须|应当|应该|不得|不能|需要)(?:[^？?]*[。；;]|[^？?]*$))",
    flags=re.IGNORECASE,
)


def _is_normative_statement_without_execution_request(
    text: str,
    *,
    routing_hints: RoutingHints,
) -> bool:
    """Stop policy/fact statements from becoming no-mention Agent tasks.

    This is a final gmagent policy gate, not a semantic-schedule override. It
    only applies to the no-mention scheduling lane. Explicit Agent mentions,
    questions, and request-style utterances remain executable.
    """

    normalized = str(text or "").strip()
    if not normalized or not routing_hints.no_mention_scheduling_enabled:
        return False
    if routing_hints.mentioned_agent_ids or routing_hints.mention_route in {
        "single",
        "multi",
    }:
        return False
    if "?" in normalized or "？" in normalized:
        return False
    if _EXPLICIT_EXECUTION_REQUEST.search(normalized):
        return False
    return bool(_NORMATIVE_STATEMENT.search(normalized))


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
    "这个文件",
    "那个文件",
    "the above",
    "earlier",
    "previous",
    "continue",
    "conversation",
    "thread",
)


def _select_context_policy(
    event: IMMessageEvent,
    kind: ExecutionKind,
    diagnostics: dict[str, Any],
) -> ContextPolicy:
    """Return a conservative, explainable context-loading decision.

    Only an isolated read-only query/one-shot request may skip conversation and
    memory assembly. Threads, replies, attachments, durable work, and explicit
    references to prior chat always require full context.
    """
    reasons: list[str] = []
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
    if reasons:
        return ContextPolicy(mode="full_context", reason_codes=reasons)
    return ContextPolicy(
        mode="current_message_only",
        reason_codes=["isolated_read_only_request"],
    )


def _primary_task(intent: dict[str, Any]) -> dict[str, Any] | None:
    task_events = intent.get("task_events") or []
    for event in task_events:
        description = event.get("task_description")
        if isinstance(description, dict) and description.get("title"):
            return description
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
