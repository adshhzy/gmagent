from __future__ import annotations

import ast
import operator
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Callable
from zoneinfo import ZoneInfo

from .orchestration_contract import (
    DeliveryPolicy,
    DirectReply,
    OrchestrationIntentEvaluationRequest,
)


_LOCAL_TIMEZONE = ZoneInfo("Asia/Shanghai")
_HAN_RE = re.compile(r"[\u4e00-\u9fff]")
_CONTEXT_REFERENCE_RE = re.compile(
    r"(上面|之前|刚才|前文|这个文件|该文件|above|previous|earlier|that file)",
    re.IGNORECASE,
)
_NON_DIRECT_REPLY_RE = re.compile(
    r"(天气|气温|预报|新闻|资讯|行情|业务数据|调研|研究|分析|比较|对比|检索|搜索|查询群|"
    r"总结|翻译|跨群|记忆|文件|文档|附件|图片|画图|生成图|报告|趋势|市场|竞品|"
    r"weather|forecast|news|research|investigate|analy[sz]e|compare|search|retrieve|"
    r"summari[sz]e|translate|cross[- ]group|memory|file|document|attachment|image|report|trend|market)",
    re.IGNORECASE,
)
_GREETING_RE = re.compile(
    r"^(你好|您好|嗨|哈喽|hello|hi|hey)(呀|啊|哦|！|!|。|\.)*$",
    re.IGNORECASE,
)
_IDENTITY_RE = re.compile(
    r"^(你是谁|介绍(一下)?你自己|who are you|introduce yourself)[？?!！。\s]*$",
    re.IGNORECASE,
)
_ARITHMETIC_HINT_RE = re.compile(
    r"^(?:请|帮我|帮忙)?\s*(?:计算|算一下|算算|what is|calculate)?\s*"
    r"(?P<expr>[0-9\s\.\+\-\*\/\(\)%]+)"
    r"(?:等于多少|是多少|的结果|等于|=|\?|？|please|\s)*$",
    re.IGNORECASE,
)
_ARITHMETIC_EXPRESSION_RE = re.compile(
    r"(?<![\w.])"
    r"(?P<expr>-?\d+(?:\.\d+)?(?:\s*[+\-*/%]\s*-?\d+(?:\.\d+)?)+)"
    r"(?![\w.])"
)
_WEEKDAY_RE = re.compile(
    r"(今天|今日).*(周几|星期几)|(?:what\s+day|day\s+of\s+the\s+week)",
    re.IGNORECASE,
)
_DATE_RE = re.compile(
    r"(今天|今日).*(几号|日期|多少号)|(?:what(?:'s| is)?\s+(?:today'?s\s+)?date)",
    re.IGNORECASE,
)
_TIME_RE = re.compile(
    r"(现在|当前).*(几点|时间)|(?:what(?:'s| is)?\s+the\s+time)",
    re.IGNORECASE,
)

_BINARY_OPERATORS: dict[type[ast.operator], Callable[[float, float], float]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.Mod: operator.mod,
}
_UNARY_OPERATORS: dict[type[ast.unaryop], Callable[[float], float]] = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}


@dataclass(frozen=True)
class DirectReplySelection:
    reply: DirectReply
    owner_agent_id: str


_MODEL_DIRECT_REPLY_MIN_CONFIDENCE = 0.90
_MODEL_NOMENTION_DIRECT_REPLY_MIN_CONFIDENCE = 0.95


def single_final_policy() -> DeliveryPolicy:
    return DeliveryPolicy(
        mode="single_final",
        opening_ack=False,
        progress_visible=False,
    )


def delivery_policy_for_execution(kind: str) -> DeliveryPolicy:
    if kind == "query":
        return single_final_policy()
    return DeliveryPolicy(
        mode="ack_then_final",
        opening_ack=True,
        progress_visible=True,
    )


def select_direct_reply(
    request: OrchestrationIntentEvaluationRequest,
    *,
    target_agent_ids: tuple[str, ...],
    routing_source: str,
) -> DirectReplySelection | None:
    """Return a deterministic direct answer only when ownership is unambiguous."""

    event = request.event
    if (
        event.content.attachments
        or event.content.reply_to_message_id
        or event.conversation.thread_id
        or _CONTEXT_REFERENCE_RE.search(event.content.text)
    ):
        return None

    owner_id = _select_owner(request, target_agent_ids)
    if not owner_id:
        return None
    owner = next((member for member in request.members if member.id == owner_id), None)
    if owner is None:
        return None

    text = _strip_addressing(event.content.text, owner.display_name)
    language = "zh" if _HAN_RE.search(text) else "en"
    addressed = routing_source in {
        "explicit_agent_mention",
        "named_agent",
        "direct_conversation",
    }

    if addressed and _GREETING_RE.fullmatch(text):
        answer = (
            f"你好，我是{owner.display_name}。有什么可以帮你？"
            if language == "zh"
            else f"Hello, I'm {owner.display_name}. How can I help?"
        )
        return _selection(owner_id, "greeting", answer, language)

    if addressed and _IDENTITY_RE.fullmatch(text):
        answer = _identity_answer(owner.display_name, owner.metadata, language)
        return _selection(owner_id, "identity", answer, language)

    arithmetic = _arithmetic_answer(text, language)
    if arithmetic is not None:
        return _selection(owner_id, "arithmetic", arithmetic, language)

    try:
        now = _event_local_time(event.timestamp)
    except ValueError:
        # The direct path must never turn a malformed upstream timestamp into
        # a failed message. Let the normal execution classifier decide instead.
        return None
    if _WEEKDAY_RE.search(text):
        weekdays = ["星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"]
        answer = (
            f"今天是{weekdays[now.weekday()]}。"
            if language == "zh"
            else f"Today is {now.strftime('%A')}."
        )
        return _selection(owner_id, "weekday", answer, language, now.isoformat())
    if _DATE_RE.search(text):
        answer = (
            f"今天是{now.year}年{now.month}月{now.day}日。"
            if language == "zh"
            else f"Today is {now.strftime('%B')} {now.day}, {now.year}."
        )
        return _selection(owner_id, "date", answer, language, now.isoformat())
    if _TIME_RE.search(text):
        answer = (
            f"现在是{now.hour:02d}:{now.minute:02d}。"
            if language == "zh"
            else f"It is {now.strftime('%H:%M')}."
        )
        return _selection(owner_id, "time", answer, language, now.isoformat())
    return None


def select_model_direct_reply(
    request: OrchestrationIntentEvaluationRequest,
    *,
    target_agent_ids: tuple[str, ...],
    routing_source: str,
    model_execution_decision: dict,
    safety: dict | None = None,
) -> DirectReplySelection | None:
    """Validate a model-proposed direct answer through deterministic boundaries.

    The model is allowed to fill gaps in the phrase rules, but it never owns
    routing, identity facts, time facts, arithmetic execution, or eligibility.
    A rejected candidate falls back to the normal single-final Agent path.
    """

    if str(model_execution_decision.get("action") or "") != "direct_reply":
        return None
    if safety and str(safety.get("action") or "") in {"escalate", "reject"}:
        return None
    if str(model_execution_decision.get("request_target") or "") != "agent":
        return None
    if str(model_execution_decision.get("addressing_basis") or "") not in {
        "explicit_agent_mention",
        "agent_vocative",
        "explicit_assistant_request",
        "active_agent_followup",
    }:
        return None

    event = request.event
    if (
        event.content.attachments
        or event.content.reply_to_message_id
        or event.conversation.thread_id
        or _CONTEXT_REFERENCE_RE.search(event.content.text)
        or _NON_DIRECT_REPLY_RE.search(event.content.text)
    ):
        return None

    candidate = model_execution_decision.get("direct_reply_candidate")
    if not isinstance(candidate, dict):
        return None
    if candidate.get("requires_external_data") or candidate.get("requires_context"):
        return None
    try:
        confidence = min(
            float(model_execution_decision.get("confidence") or 0.0),
            float(candidate.get("confidence") or 0.0),
        )
    except (TypeError, ValueError):
        return None
    threshold = (
        _MODEL_NOMENTION_DIRECT_REPLY_MIN_CONFIDENCE
        if routing_source == "none"
        else _MODEL_DIRECT_REPLY_MIN_CONFIDENCE
    )
    if confidence < threshold:
        return None

    owner_id = _select_owner(request, target_agent_ids)
    if not owner_id:
        return None
    owner = next((member for member in request.members if member.id == owner_id), None)
    if owner is None:
        return None

    text = _strip_addressing(event.content.text, owner.display_name)
    language = "zh" if _HAN_RE.search(text) else "en"
    kind = str(candidate.get("kind") or "")
    answer_source = "deterministic"
    as_of: str | None = None
    if kind == "greeting":
        answer = (
            f"你好，我是{owner.display_name}。有什么可以帮你？"
            if language == "zh"
            else f"Hello, I'm {owner.display_name}. How can I help?"
        )
    elif kind == "identity":
        answer = _identity_answer(owner.display_name, owner.metadata, language)
    elif kind == "arithmetic":
        # Natural wording is the model fallback's purpose, but arithmetic
        # execution remains deterministic. Extract one unambiguous expression
        # from the user request and ignore the model's proposed numeric text.
        answer = _arithmetic_answer_from_request(text, language)
        if answer is None:
            return None
    elif kind == "weekday":
        try:
            now = _event_local_time(event.timestamp)
        except ValueError:
            return None
        weekdays = ["星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"]
        answer = f"今天是{weekdays[now.weekday()]}。" if language == "zh" else f"Today is {now.strftime('%A')}."
        as_of = now.isoformat()
    elif kind == "date":
        try:
            now = _event_local_time(event.timestamp)
        except ValueError:
            return None
        answer = f"今天是{now.year}年{now.month}月{now.day}日。" if language == "zh" else f"Today is {now.strftime('%B')} {now.day}, {now.year}."
        as_of = now.isoformat()
    elif kind == "time":
        try:
            now = _event_local_time(event.timestamp)
        except ValueError:
            return None
        answer = f"现在是{now.hour:02d}:{now.minute:02d}。" if language == "zh" else f"It is {now.strftime('%H:%M')}."
        as_of = now.isoformat()
    elif kind == "general_qa":
        answer = " ".join(str(candidate.get("text") or "").split()).strip()
        if not answer or len(answer) > 500:
            return None
        if language == "zh" and not _HAN_RE.search(answer):
            return None
        if language == "en" and _HAN_RE.search(answer):
            return None
        answer_source = "model"
    else:
        return None

    return DirectReplySelection(
        reply=DirectReply(
            kind=kind,
            text=answer,
            decision_source="model",
            answer_source=answer_source,
            language=language,
            as_of=as_of,
        ),
        owner_agent_id=owner_id,
    )


def _select_owner(
    request: OrchestrationIntentEvaluationRequest,
    target_agent_ids: tuple[str, ...],
) -> str:
    unique_targets = tuple(dict.fromkeys(target_agent_ids))
    if len(unique_targets) == 1:
        return unique_targets[0]
    if unique_targets:
        return ""
    agents = [
        member.id
        for member in request.members
        if member.actor_type == "agent"
        and not (
            isinstance(member.metadata, dict)
            and member.metadata.get("enabled") is False
        )
    ]
    return agents[0] if len(agents) == 1 else ""


def _strip_addressing(text: str, owner_name: str) -> str:
    normalized = text.strip()
    if owner_name.strip():
        owner = owner_name.strip()
        normalized = re.sub(
            rf"^@?{re.escape(owner)}(?:[\s,，:：]+|$)",
            "",
            normalized,
            count=1,
            flags=re.IGNORECASE,
        ).strip()
        if normalized.casefold().startswith(owner.casefold()):
            normalized = normalized[len(owner):].lstrip(" \t,，:：").strip()
    normalized = re.sub(r"^@[^\s,，:：]+[\s,，:：]+", "", normalized, count=1).strip()
    return normalized


def _identity_answer(
    display_name: str,
    metadata: dict,
    language: str,
) -> str:
    identity = metadata.get("publicIdentity") or metadata.get("public_identity") or {}
    if not isinstance(identity, dict):
        identity = {}
    platform = _single_line(identity.get("platform"))
    description = _single_line(
        identity.get("description") or metadata.get("description")
    )
    capabilities = _public_capabilities(identity.get("capabilities"))
    if not capabilities:
        capabilities = _public_capabilities(
            metadata.get("capabilities"),
            allow_plain_strings=False,
        )

    if language == "zh":
        identity_text = (
            f"一个由 {platform} 平台提供的 AI Agent"
            if platform
            else "一个 AI Agent"
        )
        if description:
            return f"我是{display_name}，{identity_text}，{description.rstrip('。')}。"
        if capabilities:
            return (
                f"我是{display_name}，{identity_text}，"
                f"主要擅长{'、'.join(capabilities[:3])}。"
            )
        return f"我是{display_name}，{identity_text}。有什么可以帮你？"

    identity_text = (
        f"an AI Agent provided through {platform}"
        if platform
        else "an AI Agent"
    )
    if description:
        return f"I'm {display_name}, {identity_text}. {description.rstrip('.')}."
    if capabilities:
        return (
            f"I'm {display_name}, {identity_text}. "
            f"I specialize in {', '.join(capabilities[:3])}."
        )
    return f"I'm {display_name}, {identity_text}. How can I help?"


def _single_line(value: object) -> str:
    return " ".join(str(value or "").split())[:160]


def _public_capabilities(
    value: object,
    *,
    allow_plain_strings: bool = True,
) -> list[str]:
    if not isinstance(value, list):
        return []
    capabilities: list[str] = []
    for item in value:
        if isinstance(item, dict):
            label = _single_line(item.get("name") or item.get("displayName"))
        elif allow_plain_strings:
            label = _single_line(item)
        else:
            label = ""
        if not label or label in capabilities:
            continue
        capabilities.append(label)
        if len(capabilities) == 3:
            break
    return capabilities


def _arithmetic_answer(text: str, language: str) -> str | None:
    match = _ARITHMETIC_HINT_RE.fullmatch(text.strip())
    if not match:
        return None
    expression = match.group("expr").strip()
    if not expression or len(expression) > 64:
        return None
    try:
        value = _evaluate_arithmetic(ast.parse(expression, mode="eval").body)
    except (SyntaxError, TypeError, ValueError, ZeroDivisionError, OverflowError):
        return None
    rendered = str(int(value)) if float(value).is_integer() else f"{value:.10g}"
    return f"结果是 {rendered}。" if language == "zh" else f"The result is {rendered}."


def _arithmetic_answer_from_request(text: str, language: str) -> str | None:
    normalized = text.replace("×", "*").replace("÷", "/")
    expressions = {
        match.group("expr").strip()
        for match in _ARITHMETIC_EXPRESSION_RE.finditer(normalized)
        if match.group("expr").strip()
    }
    if len(expressions) != 1:
        return None
    return _arithmetic_answer(next(iter(expressions)), language)


def _evaluate_arithmetic(node: ast.AST) -> float:
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        value = float(node.value)
        if abs(value) > 1e12:
            raise ValueError("operand is too large")
        return value
    if isinstance(node, ast.BinOp) and type(node.op) in _BINARY_OPERATORS:
        value = _BINARY_OPERATORS[type(node.op)](
            _evaluate_arithmetic(node.left),
            _evaluate_arithmetic(node.right),
        )
        if abs(value) > 1e12:
            raise ValueError("result is too large")
        return value
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY_OPERATORS:
        return _UNARY_OPERATORS[type(node.op)](_evaluate_arithmetic(node.operand))
    raise ValueError("unsupported arithmetic expression")


def _event_local_time(timestamp: str) -> datetime:
    parsed = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=_LOCAL_TIMEZONE)
    return parsed.astimezone(_LOCAL_TIMEZONE)


def _selection(
    owner_id: str,
    kind: str,
    text: str,
    language: str,
    as_of: str | None = None,
) -> DirectReplySelection:
    return DirectReplySelection(
        reply=DirectReply(
            kind=kind,
            text=text,
            language=language,
            as_of=as_of,
        ),
        owner_agent_id=owner_id,
    )
