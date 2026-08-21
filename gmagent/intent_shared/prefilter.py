from __future__ import annotations

"""Conservative V6 prefilter.

This component may drop only messages whose lack of semantic work is
provable from their shape.  Its optional signals influence context budget
only; they never classify intent, form a task, or choose an action.  The
larger historical rule catalogue remains isolated behind the V5 pipeline.
"""

import re
from dataclasses import dataclass, field

from ..schema import ChatMessage


_ACK_ONLY = re.compile(
    r"^(?:ok|okay|k|yes|yep|done|thx|thanks|收到|好的?|嗯+|可以|行|"
    r"没问题|辛苦|谢谢|了解|明白|赞|哈哈+|hh|1)$",
    re.I,
)
_CONTENT = re.compile(r"[A-Za-z0-9\u4e00-\u9fff]")
_COST_HINTS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("safety_threat", re.compile(r"(?:威胁|人身安全|泄露|删库|转账|诈骗|攻击)", re.I)),
    ("deadline", re.compile(r"(?:截止|deadline|今天|明天|本周|下周|\d{1,2}[点号月日:])", re.I)),
    ("decision", re.compile(r"(?:确认|批准|同意|拍板|决定)", re.I)),
    ("task_change", re.compile(r"(?:取消|暂停|恢复|改为|调整|延期|提前)", re.I)),
    ("task_signal", re.compile(r"(?:请|麻烦|帮忙|需要|安排|负责|处理|整理|分析|设计|修复|排查|生成|交付)", re.I)),
)


@dataclass(slots=True)
class PrefilterResult:
    should_analyze: bool
    reason: str
    matched_signals: list[str] = field(default_factory=list)
    priority: str = "none"
    hard_skip: bool = False

    def to_dict(self) -> dict[str, object]:
        return {
            "shouldAnalyze": self.should_analyze,
            "should_analyze": self.should_analyze,
            "reason": self.reason,
            "matchedSignals": self.matched_signals,
            "matched_signals": self.matched_signals,
            "priority": self.priority,
            "hardSkip": self.hard_skip,
            "hard_skip": self.hard_skip,
            "contractVersion": "v6-shape-only-1",
        }


def prefilter_message(message: ChatMessage) -> PrefilterResult:
    text = str(message.text or "").strip()
    metadata = message.metadata if isinstance(message.metadata, dict) else {}
    structural = bool(
        message.reply_to_message_id
        or message.thread_id
        or message.mentions
        or metadata.get("attachments")
        or message.author_type in {"agent", "system"}
    )
    if not text and not metadata.get("attachments"):
        return _hard_skip("empty_message")
    if not structural and _ACK_ONLY.fullmatch(text):
        return _hard_skip("exact_acknowledgement")
    if not structural and text and not _CONTENT.search(text):
        return _hard_skip("non_semantic_symbols")

    signals: list[str] = []
    if message.reply_to_message_id:
        signals.append("reply_context")
    if message.thread_id:
        signals.append("thread_context")
    if message.mentions:
        signals.append("agent_handoff")
    signals.extend(
        name for name, pattern in _COST_HINTS if pattern.search(text)
    )
    signals = list(dict.fromkeys(signals))
    return PrefilterResult(
        should_analyze=True,
        reason="semantic_provider_required",
        matched_signals=signals,
        priority="high" if structural else ("medium" if signals else "low"),
        hard_skip=False,
    )


def _hard_skip(reason: str) -> PrefilterResult:
    return PrefilterResult(
        should_analyze=False,
        reason=reason,
        hard_skip=True,
    )


__all__ = ["PrefilterResult", "prefilter_message"]
