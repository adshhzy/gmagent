from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal


ConversationCatalogIntentKind = Literal["none", "agent_conversation_catalog"]


@dataclass(frozen=True)
class ConversationCatalogIntent:
    """Deterministic, side-effect-free detection for Agent membership queries.

    This module deliberately owns only conversation-catalog intent.  It does
    not decide whether a task executes, which Agent is selected, or how a
    named channel is resolved.
    """

    kind: ConversationCatalogIntentKind = "none"
    confidence: float = 0.0
    include_inactive: bool = False
    reason_codes: tuple[str, ...] = ()


_ADDRESS_PREFIX_RE = re.compile(r"(?:^|\s)@[A-Za-z0-9_.-]+(?=\s|$)")
_PUNCTUATION_RE = re.compile(r"[\s,，。.!！?？:：;；、\-—_]+")

_CONVERSATION_TERMS = (
    "\u7fa4\u804a",  # 群聊
    "\u7fa4",        # 群
    "\u9891\u9053",  # 频道
    "\u8ba8\u8bba\u7ec4",  # 讨论组
    "channel",
    "channels",
)
_MEMBERSHIP_TERMS = (
    "\u52a0\u5165",  # 加入
    "\u52a0\u4e86",  # 加了
    "\u6240\u5728",  # 所在
    "\u5728\u54ea",  # 在哪
    "\u53c2\u4e0e",  # 参与
    "\u5c5e\u4e8e",  # 属于
    "\u8d1f\u8d23",  # 负责
    "joined",
    "member of",
    "belong to",
)
_LIST_TERMS = (
    "\u54ea\u4e9b",  # 哪些
    "\u4ec0\u4e48",  # 什么
    "\u54ea\u51e0\u4e2a",  # 哪几个
    "\u51e0\u4e2a",  # 几个
    "\u6240\u6709",  # 所有
    "\u5168\u90e8",  # 全部
    "\u6e05\u5355",  # 清单
    "\u5217\u51fa",  # 列出
    "\u5217\u4e00\u4e0b",  # 列一下
    "\u5565",  # 啥
    "\u6709\u54ea",  # 有哪
    "\u90fd\u6709",  # 都有
    "which",
    "what",
    "list",
)
_MUTATION_TERMS = (
    "\u628a\u6211\u52a0",  # 把我加
    "\u5e2e\u6211\u52a0",  # 帮我加
    "\u9080\u8bf7\u6211",  # 邀请我
    "\u9000\u51fa",        # 退出
    "\u79fb\u51fa",        # 移出
    "add me",
    "invite me",
    "leave channel",
)
_CONTENT_QUERY_TERMS = (
    "\u804a\u4e86\u4ec0\u4e48",  # 聊了什么
    "\u8ba8\u8bba\u4e86\u4ec0\u4e48",  # 讨论了什么
    "\u5728\u8ba8\u8bba",  # 在讨论
    "\u63d0\u5230\u4e86\u4ec0\u4e48",  # 提到了什么
    "talked about",
    "discussed",
)
_INACTIVE_TERMS = (
    "\u4ee5\u524d",  # 以前
    "\u5386\u53f2",  # 历史
    "\u9000\u51fa\u8fc7",  # 退出过
    "previously",
    "historical",
)


def detect_agent_conversation_catalog_intent(text: str) -> ConversationCatalogIntent:
    """Recognize requests asking which conversations the target Agent joined."""

    normalized = _normalize(text)
    if not normalized:
        return ConversationCatalogIntent()
    if any(term in normalized for term in _MUTATION_TERMS):
        return ConversationCatalogIntent()
    if any(term in normalized for term in _CONTENT_QUERY_TERMS):
        return ConversationCatalogIntent()
    has_conversation = any(term in normalized for term in _CONVERSATION_TERMS)
    has_membership = any(term in normalized for term in _MEMBERSHIP_TERMS)
    has_list = any(term in normalized for term in _LIST_TERMS)
    has_membership_phrase = _terms_are_close(
        normalized,
        _MEMBERSHIP_TERMS,
        _CONVERSATION_TERMS,
        max_gap=12,
    )
    if not (has_conversation and has_membership and has_list and has_membership_phrase):
        return ConversationCatalogIntent()
    return ConversationCatalogIntent(
        kind="agent_conversation_catalog",
        confidence=0.99,
        include_inactive=any(term in normalized for term in _INACTIVE_TERMS),
        reason_codes=("explicit_agent_conversation_catalog_query",),
    )


def _normalize(text: str) -> str:
    value = _ADDRESS_PREFIX_RE.sub(" ", str(text or "").casefold())
    return _PUNCTUATION_RE.sub("", value)


def _terms_are_close(
    text: str,
    left_terms: tuple[str, ...],
    right_terms: tuple[str, ...],
    *,
    max_gap: int,
) -> bool:
    for left in left_terms:
        start = text.find(left)
        while start >= 0:
            left_end = start + len(left)
            for right in right_terms:
                right_start = text.find(right)
                while right_start >= 0:
                    gap = max(start, right_start) - min(left_end, right_start + len(right))
                    if gap <= max_gap:
                        return True
                    right_start = text.find(right, right_start + 1)
            start = text.find(left, start + 1)
    return False


__all__ = [
    "ConversationCatalogIntent",
    "detect_agent_conversation_catalog_intent",
]
