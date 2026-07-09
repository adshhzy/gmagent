from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime
from typing import Any

from .intent_skill import build_intent_skill_payload
from .openai_client import run_intent_skill
from .pre_filter import prefilter_message
from .schema import ChatMessage, ChatMessageIn, IntentResult
from .state_merger import TaskStateStore


class GMAgentEngine:
    def __init__(
        self,
        *,
        recent_message_limit: int = 20,
        expanded_recent_message_limit: int = 50,
        group_members: list[dict[str, Any]] | None = None,
    ) -> None:
        self.recent_message_limit = recent_message_limit
        self.expanded_recent_message_limit = expanded_recent_message_limit
        self.group_members = group_members or []
        self.store = TaskStateStore()

    def reset(self) -> None:
        self.store.reset()

    async def ingest_message(
        self,
        raw_message: ChatMessageIn | dict[str, Any],
        *,
        force_mock: bool = False,
    ) -> dict[str, Any]:
        message = _normalize_message(raw_message)
        prefilter = prefilter_message(message)
        recent_limit = (
            self.expanded_recent_message_limit
            if prefilter.priority == "high"
            else self.recent_message_limit
        )

        recent_messages = [
            ChatMessage.model_validate(item) for item in self.store.get_recent_messages(recent_limit)
        ]
        self.store.add_message(message)

        if not prefilter.should_analyze:
            decision = self.store.record_skipped(message, prefilter)
            return {
                "message": message.model_dump(by_alias=True),
                "prefilter": prefilter.to_dict(),
                "analyzed": False,
                "decision": decision,
                "snapshot": self.store.snapshot(),
            }

        payload = build_intent_skill_payload(
            current_message=message,
            recent_messages=recent_messages,
            task_state_summary=self.store.build_state_summary(),
            unresolved_candidates=self.store.get_unresolved_candidates(5),
            prefilter_result=prefilter.to_dict(),
            group_members=self.group_members,
        )

        result, meta = await run_intent_skill(payload, force_mock=force_mock)
        _normalize_agent_task_action(result, prefilter.to_dict(), message, meta)
        merge_result = self.store.merge_intent(message, result, meta)

        return {
            "message": message.model_dump(by_alias=True),
            "prefilter": prefilter.to_dict(),
            "analyzed": True,
            "model": meta,
            "skill_result": result.model_dump(),
            "merge_result": merge_result,
            "snapshot": self.store.snapshot(),
        }

    def snapshot(self) -> dict[str, Any]:
        return self.store.snapshot()


def _normalize_agent_task_action(
    result: IntentResult,
    prefilter: dict[str, Any],
    message: ChatMessage,
    meta: dict[str, Any],
) -> None:
    matched = set(prefilter.get("matched_signals") or prefilter.get("matchedSignals") or [])

    if (
        result.gm_agent_decision.action == "create_agent_task"
        and "agent_handoff" not in matched
        and "@GM" not in message.text
        and "GM Agent" not in message.text
    ):
        decision = result.gm_agent_decision
        decision.action = "suggest_agent_task"
        decision.target_scope = "group"
        _apply_inferred_target_agent(result, message)
        if not decision.message_draft:
            decision.message_draft = _build_suggestion_draft(result, _infer_target_agent(result, message))
        decision.reason = (
            "no explicit GM request or Agent handoff was detected; keep the "
            f"runnable task as a human-confirmed suggestion. {decision.reason}"
        ).strip()
        result.should_gm_agent_speak = True
        meta["decision_override"] = "auto_create_demoted_to_suggest_agent_task"
        return

    if "agent_handoff" not in matched:
        if _should_promote_converged_task_to_suggestion(result, message):
            target_agent = _apply_inferred_target_agent(result, message)
            decision = result.gm_agent_decision
            prior_action = decision.action
            decision.action = "suggest_agent_task"
            decision.target_scope = "group"
            decision.confidence = max(
                decision.confidence,
                max((event.confidence for event in result.task_events), default=0),
                0.86,
            )
            decision.message_draft = decision.message_draft or _build_suggestion_draft(result, target_agent)
            decision.reason = (
                "convergence signal plus runnable task fields detected; promoted "
                f"from {prior_action} to suggest_agent_task for human confirmation."
            )
            result.should_gm_agent_speak = True
            meta["decision_override"] = "converged_task_promoted_to_suggest_agent_task"
        return

    if result.gm_agent_decision.action in {"create_agent_task", "ask_clarification"}:
        if result.gm_agent_decision.action == "create_agent_task":
            _apply_inferred_target_agent(result, message)
        return

    if not result.task_events:
        return

    confidence = max((event.confidence for event in result.task_events), default=0)
    if confidence < 0.7:
        return

    decision = result.gm_agent_decision
    decision.action = "create_agent_task"
    decision.target_scope = "agent_only"
    _apply_inferred_target_agent(result, message)
    if not decision.message_draft:
        decision.message_draft = _build_suggestion_draft(result, _infer_target_agent(result, message))
    decision.confidence = max(decision.confidence, confidence, 0.85)
    decision.reason = (
        "prefilter detected an explicit Agent handoff, and the skill extracted "
        f"a runnable task event; promoted from model action to create_agent_task. {decision.reason}"
    ).strip()
    result.should_gm_agent_speak = False
    meta["decision_override"] = "agent_handoff_promoted_to_create_agent_task"


def _should_promote_converged_task_to_suggestion(result: IntentResult, message: ChatMessage) -> bool:
    if result.gm_agent_decision.action in {"create_agent_task", "suggest_agent_task", "ask_clarification"}:
        return False
    if not result.task_events or not _has_convergence_signal(message.text):
        return False

    confidence = max((event.confidence for event in result.task_events), default=0)
    if confidence < 0.78:
        return False

    target_agent = _infer_target_agent(result, message)
    if not target_agent:
        return False

    combined = _combined_task_text(result, message)
    has_deadline = bool(
        any(event.deadline for event in result.task_events)
        or re.search(r"(今天|明天|今晚|明早|本周|这周|下周|截止|\d{1,2}[:：]\d{2})", combined)
    )
    has_deliverable = bool(
        re.search(r"(报告|用例|清单|草稿|说明|邮件|价盘|建议|SQL|表格|发布说明|核对)", combined, re.I)
    )
    has_constraints = any(event.constraints or event.dependencies or event.risks for event in result.task_events)
    return has_deadline and has_deliverable and has_constraints


def _apply_inferred_target_agent(result: IntentResult, message: ChatMessage) -> str | None:
    target_agent = _infer_target_agent(result, message)
    if not target_agent:
        return None

    for event in result.task_events:
        if event.owner and not event.owner.endswith("Agent"):
            event.participants = _unique([*event.participants, event.owner])
        event.owner = target_agent
    return target_agent


def _infer_target_agent(result: IntentResult, message: ChatMessage) -> str | None:
    text = _combined_task_text(result, message)
    explicit = re.search(r"\b([A-Za-z][A-Za-z0-9_-]*Agent)\b", text)
    if explicit:
        return explicit.group(1)
    if re.search(r"(竞品|价格|价盘|公开来源|引用链接|调研|官网|帮助中心|新闻稿)", text, re.I):
        return "ResearchAgent"
    if re.search(r"(用例|测试|冒烟|回归|P0|P1|覆盖|QA)", text, re.I):
        return "TestCaseAgent"
    if re.search(r"(核对|对账|SQL|流水|订单|异常|read replica|只读|汇总|脱敏)", text, re.I):
        return "DataOpsAgent"
    if re.search(r"(邮件|草稿|发布说明|公告|客户|标题|文案|changelog)", text, re.I):
        return "WritingAgent"
    if re.search(r"(纪要|总结|行动项|决策|recap)", text, re.I):
        return "SummaryAgent"
    return None


def _combined_task_text(result: IntentResult, message: ChatMessage) -> str:
    parts = [message.text, result.gm_agent_decision.message_draft or "", result.gm_agent_decision.reason or ""]
    for event in result.task_events:
        parts.extend([
            event.task_title or "",
            event.owner or "",
            event.deadline or "",
            " ".join(event.participants),
            " ".join(event.constraints),
            " ".join(event.dependencies),
            " ".join(event.risks),
        ])
    return "\n".join(part for part in parts if part)


def _has_convergence_signal(text: str) -> bool:
    return bool(re.search(r"(那就这样定|这样定|按这个口径|规则齐了|信息齐了|信息够了|就按这个|口径定了)", text))


def _build_suggestion_draft(result: IntentResult, target_agent: str | None) -> str:
    event = result.task_events[0] if result.task_events else None
    title = event.task_title if event else "未命名任务"
    deadline = event.deadline if event else None
    constraints = "；".join(event.constraints[:5]) if event and event.constraints else "见群聊上下文"
    dependencies = "；".join(event.dependencies[:4]) if event and event.dependencies else "无明确阻塞依赖"
    risks = "；".join(event.risks[:4]) if event and event.risks else "暂无明确风险"
    evidence = "，".join(event.evidence_message_ids) if event and event.evidence_message_ids else "见最近上下文"
    return (
        f"当前任务信息已基本完整，建议交给 {target_agent or 'GeneralTaskAgent'} 执行。请确认是否执行：\n"
        f"- 任务：{title}\n"
        f"- 执行者：{target_agent or 'GeneralTaskAgent'}\n"
        f"- 截止：{deadline or '见群聊约定'}\n"
        f"- 要求：{constraints}\n"
        f"- 依赖：{dependencies}\n"
        f"- 风险：{risks}\n"
        f"- 证据：{evidence}"
    )


def _unique(values: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        normalized = str(value).strip()
        if normalized and normalized not in seen:
            result.append(normalized)
            seen.add(normalized)
    return result


def _normalize_message(raw_message: ChatMessageIn | dict[str, Any]) -> ChatMessage:
    if isinstance(raw_message, ChatMessageIn):
        parsed = raw_message
    else:
        parsed = ChatMessageIn.model_validate(raw_message)

    now = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    return ChatMessage(
        id=parsed.id or f"m_{uuid.uuid4().hex[:10]}",
        groupId=parsed.group_id or "default",
        author=parsed.author or "anonymous",
        text=parsed.text or "",
        timestamp=parsed.timestamp or now,
    )
