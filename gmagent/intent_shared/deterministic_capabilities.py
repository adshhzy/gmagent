from __future__ import annotations

"""Small, exact local capabilities that do not require semantic routing."""

import re
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

from ..schema import ChatMessage, MessageAct


_EXACT_WEEKDAY_QUERY = re.compile(
    r"^(?:请问|请告诉我|麻烦问下)?\s*(?:今天|现在)(?:是)?"
    r"(?:星期几|周几)(?:来着)?"
    r"(?:[，,]\s*(?:我)?(?:真的)?(?:忙|累|困)?懵了?)?[\s?？。!！]*$",
    re.I,
)
_EXACT_DATE_QUERY = re.compile(
    r"^(?:请问|请告诉我|麻烦问下)?\s*(?:今天|现在)(?:是|的)?"
    r"(?:几号|什么日期|日期是什么)[\s?？。!！]*$",
    re.I,
)
_EXACT_TIME_QUERY = re.compile(
    r"^(?:请问|请告诉我|麻烦问下)?\s*(?:现在|当前)(?:是)?"
    r"(?:几点|什么时间|时间是什么)[\s?？。!！]*$",
    re.I,
)


@dataclass(frozen=True, slots=True)
class DeterministicCapabilityResult:
    capability: str
    message_act: MessageAct
    reply_text: str


def match_deterministic_capability(
    message: ChatMessage,
    *,
    now: datetime | None = None,
) -> DeterministicCapabilityResult | None:
    """Match only closed, exact queries and return their complete effect."""

    text = str(message.text or "").strip()
    capability: str | None = None
    if _EXACT_WEEKDAY_QUERY.fullmatch(text):
        capability = "local_weekday"
    elif _EXACT_DATE_QUERY.fullmatch(text):
        capability = "local_date"
    elif _EXACT_TIME_QUERY.fullmatch(text):
        capability = "local_time"
    if capability is None:
        return None

    current = now or datetime.now(ZoneInfo("Asia/Shanghai"))
    if capability == "local_weekday":
        weekday = "一二三四五六日"[current.weekday()]
        reply = f"今天是{current:%Y年%m月%d日}，星期{weekday}。"
    elif capability == "local_time":
        reply = f"现在是北京时间{current:%Y年%m月%d日 %H:%M}。"
    else:
        reply = f"今天是{current:%Y年%m月%d日}。"
    return DeterministicCapabilityResult(
        capability=capability,
        message_act=MessageAct(
            act_type="question",
            semantic_kind="informational_query",
            operation="open",
            link_type="new_goal",
            goal_key="date_time_query",
            goal=text,
            requested_effect="read_only",
            durability="immediate",
            required_capabilities=[],
            evidence_message_ids=[message.id],
            confidence=1.0,
        ),
        reply_text=reply,
    )


__all__ = [
    "DeterministicCapabilityResult",
    "match_deterministic_capability",
]
