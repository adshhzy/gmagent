from __future__ import annotations

import logging
import re
import time
import unicodedata
from dataclasses import dataclass
from typing import Any

from .decision_logging import emit_decision, intent_correlation
from .llm_io_logging import bind_llm_correlation
from .engine import GMAgentEngine
from .integration_schema import IMMessageEvent
from .orchestration_contract import (
    ContextPolicy,
    ExecutionKind,
    OrchestrationIntentEvaluationRequest,
    OrchestrationIntentDecisionResponse,
    AgentExecutionDirective,
    IntentPolicyDecision,
    RoutingHints,
)

logger = logging.getLogger(__name__)

# semantic-schedule 当前没有直接回答通道，query 类统一派 Agent 执行。
_QUERY_EXECUTION_KIND: ExecutionKind = "query"


@dataclass(frozen=True)
class _IntentAnalysis:
    execution_kind: ExecutionKind
    primary_task: dict[str, Any] | None
    primary_task_event: dict[str, Any] | None
    safety: dict[str, Any] | None
    context_policy: ContextPolicy
    policy: IntentPolicyDecision
    diagnostics: dict[str, Any]


@dataclass(frozen=True)
class _ExecutionRequestEvidence:
    authorized: bool
    addressed_to_agent: bool
    matched_rule: str | None
    deliverable_signal: bool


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
        normative_statement_only = _is_normative_statement_without_execution_request(
            request.event.content.text,
            routing_hints=request.routing_hints,
        )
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
        primary_task = _primary_task(intent)
        primary_task_event = _primary_task_event(intent)

        safety = _extract_safety(decision, intent)
        policy, kind = _decide_execution_policy(
            request=request,
            intent=intent,
            safety=safety,
            normative_statement_only=normative_statement_only,
        )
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
            "normative_statement_only": normative_statement_only,
            "execution_request": _execution_request_diagnostics(request),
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
            basis={
                "routing_hints": request.routing_hints.model_dump(by_alias=True),
                "routing": routing,
                "message_acts": intent.get("message_acts") or [],
                "task_events": intent.get("task_events") or [],
                "gm_communication_action": decision.get("action"),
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
        analysis = await self._analyze(
            request,
            request_id=correlation["request_id"],
            endpoint="/api/v2/orchestration/intent-decisions",
        )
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
            )
        response = OrchestrationIntentDecisionResponse(
            decision_id=correlation["request_id"],
            action=action,
            execution=execution,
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


def _decide_execution_policy(
    *,
    request: OrchestrationIntentEvaluationRequest,
    intent: dict[str, Any],
    safety: dict[str, Any] | None,
    normative_statement_only: bool,
) -> tuple[IntentPolicyDecision, ExecutionKind]:
    """Apply the sole authorization policy for downstream Agent execution.

    MessageAct, TaskEvent, routing, and GM speech remain useful semantic
    evidence, but none of them is an alternate execution authority.
    """

    hints = request.routing_hints
    text = request.event.content.text or ""
    task_events = intent.get("task_events") or []
    message_acts = intent.get("message_acts") or []
    gm_decision = intent.get("gm_agent_decision") or {}
    agent_mentioned = (
        hints.mention_route in {"single", "multi"}
        and bool(hints.mentioned_agent_ids)
    )
    execution_request = _execution_request_evidence(request)
    explicit_request = execution_request.authorized
    explicit_continuation = bool(
        request.continuation_candidate
    ) and _has_context_reference(text)

    if safety and safety.get("action") == "escalate":
        execution_action = "reject"
        reason_codes = ["safety_escalation"]
    elif hints.addressing_mode == "human_only":
        execution_action = "skip"
        reason_codes = ["human_mention_only"]
    elif agent_mentioned:
        execution_action = "execute"
        reason_codes = ["explicit_agent_mention"]
    elif not hints.no_mention_scheduling_enabled:
        execution_action = "skip"
        reason_codes = ["no_mention_scheduling_disabled"]
    elif hints.addressing_mode != "none":
        execution_action = "skip"
        reason_codes = ["non_agent_addressing"]
    elif explicit_continuation:
        execution_action = "execute"
        reason_codes = ["explicit_task_continuation"]
    elif explicit_request:
        execution_action = "execute"
        reason_codes = [
            "explicit_agent_vocative_request"
            if execution_request.addressed_to_agent
            else "explicit_execution_request"
        ]
    elif normative_statement_only:
        execution_action = "skip"
        reason_codes = ["normative_statement_only"]
    else:
        execution_action = "skip"
        reason_codes = ["no_execution_authorization"]

    kind = _execution_kind(message_acts, task_events, agent_mentioned=agent_mentioned)
    if execution_action != "execute":
        kind = "none"
    confidence = 0.95 if reason_codes == ["no_execution_authorization"] else 1.0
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


_EXPLICIT_EXECUTION_REQUEST = re.compile(
    r"^\s*(?:@\S+\s*)*(?:"
    r"请(?:你|帮|用|根据|依据|结合|总结|分析|生成|创建|整理|查询|修改|修复|执行|输出|列出|写|做)|"
    r"帮忙|帮我|麻烦|能否(?:帮|请)|可以(?:帮|请)|请问|告诉我|给我|替我|"
    r"总结|分析|生成|创建|整理|查询|查一下|修改|修复|执行|输出|列出|撰写|导出|制作|"
    r"please\b|could\s+you\b|can\s+you\b|would\s+you\b|"
    r"summari[sz]e\b|analy[sz]e\b|generate\b|create\b|update\b|modify\b|"
    r"fix\b|export\b|write\b|build\b|produce\b"
    r")",
    flags=re.IGNORECASE,
)
_WEAK_EXECUTION_REQUEST = re.compile(
    r"^\s*(?:看看|看下|看一下|瞧瞧)",
    flags=re.IGNORECASE,
)
_OBJECT_EXECUTION_REQUEST = re.compile(
    r"^\s*(?:把|将)",
    flags=re.IGNORECASE,
)
_DELIVERABLE_SIGNAL = re.compile(
    r"(?:文档|表格|报告|文件|附件|上传|交付物|"
    r"\.txt\b|\.xlsx\b|\.xls\b|\.docx\b|\.pdf\b|\.pptx\b|\.md\b)",
    flags=re.IGNORECASE,
)
_DOWNSTREAM_EXECUTION_ACTION = re.compile(
    r"(?:帮忙|帮我|总结|分析|生成|创建|整理|查询|查一下|修改|修复|执行|"
    r"输出|列出|撰写|导出|制作|上传|保存|写入|发我|发送|提供|"
    r"summari[sz]e\b|analy[sz]e\b|generate\b|create\b|update\b|modify\b|"
    r"fix\b|export\b|write\b|build\b|produce\b|upload\b|save\b)",
    flags=re.IGNORECASE,
)
_GENERIC_AGENT_VOCATIVE = re.compile(
    r"^\s*(?:agent|ai|助手|智能助手)\s*[,，:：]\s*",
    flags=re.IGNORECASE,
)
_NORMATIVE_STATEMENT = re.compile(
    r"(?:规范\s*[：:]|上线前|(?:必须|应当|应该|不得|不能|需要|要有|要构建|要做完|要具备)"
    r"(?:[^？?]*[。；;]|[^？?]*$))",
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


def _has_explicit_execution_request(text: str) -> bool:
    """Backward-compatible predicate for callers without channel membership."""

    normalized = unicodedata.normalize("NFKC", str(text or "")).strip()
    return bool(_EXPLICIT_EXECUTION_REQUEST.search(normalized))


def _execution_request_evidence(
    request: OrchestrationIntentEvaluationRequest,
) -> _ExecutionRequestEvidence:
    normalized = unicodedata.normalize(
        "NFKC",
        str(request.event.content.text or ""),
    ).strip()
    remaining, addressed_to_agent, vocative_rule = _strip_agent_vocative(
        normalized,
        request,
    )
    deliverable_signal = bool(_DELIVERABLE_SIGNAL.search(remaining))
    if _EXPLICIT_EXECUTION_REQUEST.search(remaining):
        return _ExecutionRequestEvidence(
            authorized=True,
            addressed_to_agent=addressed_to_agent,
            matched_rule=vocative_rule or "strong_request_verb",
            deliverable_signal=deliverable_signal,
        )
    if _WEAK_EXECUTION_REQUEST.search(remaining) and (
        addressed_to_agent
        or deliverable_signal
        or bool(_DOWNSTREAM_EXECUTION_ACTION.search(remaining))
    ):
        return _ExecutionRequestEvidence(
            authorized=True,
            addressed_to_agent=addressed_to_agent,
            matched_rule=vocative_rule or "weak_request_with_execution_signal",
            deliverable_signal=deliverable_signal,
        )
    if (
        _OBJECT_EXECUTION_REQUEST.search(remaining)
        and deliverable_signal
        and _DOWNSTREAM_EXECUTION_ACTION.search(remaining)
    ):
        return _ExecutionRequestEvidence(
            authorized=True,
            addressed_to_agent=addressed_to_agent,
            matched_rule="object_request_with_deliverable",
            deliverable_signal=True,
        )
    return _ExecutionRequestEvidence(
        authorized=False,
        addressed_to_agent=addressed_to_agent,
        matched_rule=vocative_rule,
        deliverable_signal=deliverable_signal,
    )


def _strip_agent_vocative(
    text: str,
    request: OrchestrationIntentEvaluationRequest,
) -> tuple[str, bool, str | None]:
    generic = _GENERIC_AGENT_VOCATIVE.match(text)
    if generic:
        return text[generic.end():].lstrip(), True, "generic_agent_vocative"

    aliases = sorted(
        {
            unicodedata.normalize("NFKC", member.display_name).strip()
            for member in request.members
            if member.actor_type == "agent" and member.display_name.strip()
        },
        key=len,
        reverse=True,
    )
    for alias in aliases:
        match = re.match(
            rf"^\s*{re.escape(alias)}\s*[,，:：]\s*",
            text,
            flags=re.IGNORECASE,
        )
        if match:
            return text[match.end():].lstrip(), True, "channel_agent_name_vocative"
    return text, False, None


def _execution_request_diagnostics(
    request: OrchestrationIntentEvaluationRequest,
) -> dict[str, Any]:
    evidence = _execution_request_evidence(request)
    return {
        "authorized": evidence.authorized,
        "addressedToAgent": evidence.addressed_to_agent,
        "matchedRule": evidence.matched_rule,
        "deliverableSignal": evidence.deliverable_signal,
    }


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


def _has_context_reference(text: str) -> bool:
    normalized = str(text or "").strip().lower()
    return any(marker.lower() in normalized for marker in _CONTEXT_REFERENCE_MARKERS)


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
