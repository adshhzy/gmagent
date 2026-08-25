from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class GroupFormationIntent:
    matched: bool
    confidence: float = 0
    mode: Literal["recommend_only"] = "recommend_only"
    purpose: str = ""
    reason_codes: tuple[str, ...] = ()


_GROUP_CREATE = re.compile(
    r"(?:帮我|请|麻烦|想|要|需要)?\s*"
    r"(?:拉|建|创建|新建|组|组建|组织|搞)\s*(?:一个|个|支|一支)?\s*"
    r"(?:agent|智能体|机器人|助手)?\s*(?:协作)?\s*(?:群|团队|小组)",
    re.I,
)
_PROJECT_GROUP_CREATE = re.compile(
    r"(?:帮我|请|麻烦|想|要|需要)?\s*"
    r"(?:拉|建|创建|新建|组建)\s*(?:一个|个)?\s*"
    r"(?P<purpose>[\w\u4e00-\u9fff-]{1,24})项目群",
    re.I,
)
_AGENT_TEAM = re.compile(
    r"(?:推荐|找|选|匹配|安排|配置|配|召集|挑选).{0,12}"
    r"(?:几个|一些|一组|合适的)?\s*(?:Agent|智能体|机器人|助手)"
    r"|(?:哪些|什么).{0,8}(?:Agent|智能体|机器人|助手).{0,12}"
    r"(?:合适|适合|一起|协作|组合|组队)",
    re.I,
)
_AGENT_MARKER = re.compile(r"(?:Agent|智能体|机器人|助手)", re.I)
_DEFERRED = re.compile(
    r"(?:以后|将来|到时候|后面|之后|有需要时|需要的时候).{0,24}"
    r"(?:再\s*)?(?:拉|建|创建|组|组建).{0,8}(?:群|团队|小组)"
    r"|(?:如果|假如|假设).{0,18}(?:以后|将来|到时候|有需要|需要时).{0,18}"
    r"(?:拉|建|创建|组|组建).{0,8}(?:群|团队|小组)",
)
_REPORTED = re.compile(
    r"(?:只是|仅仅|仅是)?(?:转述|引用|复述).{0,30}"
    r"(?:拉|建|组).{0,8}(?:群|团队)"
    r"|(?:他说|她说|他们说|有人说|客户说|用户说|对方说|原话是|消息里说)"
    r".{0,6}[“\"『「].{0,30}"
    r"(?:拉|建|组).{0,16}(?:群|团队)",
)
_INFORMATIONAL = re.compile(
    r"(?:怎么|如何|怎样).{0,18}(?:拉|建|创建|组建).{0,16}(?:群|团队|小组)"
    r"|(?:拉|建|创建|组建).{0,8}(?:Agent|智能体|机器人|助手)?"
    r"(?:群|团队|小组).{0,12}(?:怎么做|如何做|步骤|流程|需要什么|是什么|"
    r"有必要吗|合适吗|好吗)"
    r"|(?:你觉得|是否|该不该|有没有必要).{0,18}"
    r"(?:拉|建|创建|组建).{0,12}(?:群|团队|小组)",
    re.I,
)
_NEGATED_CREATE = re.compile(
    r"(?:不要|别|无需|不用|不需要|不想|暂不|暂时不|先不)\s*"
    r"(?:再|现在)?\s*(?:拉|建|创建|组|组建|组织|搞).{0,8}"
    r"(?:Agent|智能体|机器人|助手)?\s*(?:协作)?\s*(?:群|团队|小组)",
    re.I,
)
_DENIED_REQUEST = re.compile(
    r"(?:不是|并非)\s*(?:让|要|叫)\s*(?:你)?\s*"
    r"(?:拉|建|创建|组|组建|组织|搞).{0,8}"
    r"(?:Agent|智能体|机器人|助手)?\s*(?:协作)?\s*(?:群|团队|小组)",
    re.I,
)
_HUMAN_GROUP = re.compile(
    r"(?:把|邀请|加|拉).{0,18}(?:进来|进群|入群|加入)"
    r"|(?:和|跟).{1,16}(?:讨论|开会|对齐|碰一下)",
)
_EXPLICIT_MEMBER_INVITE = re.compile(
    r"(?:把|邀请|加|[，,；;]\s*拉)(?P<members>.{1,24}?)"
    r"(?:进来|进群|入群|加入)",
    re.I,
)


def detect_group_formation_intent(text: str) -> GroupFormationIntent:
    normalized = " ".join(str(text or "").strip().split())
    if (
        not normalized
        or _DEFERRED.search(normalized)
        or _REPORTED.search(normalized)
        or _INFORMATIONAL.search(normalized)
        or _DENIED_REQUEST.search(normalized)
    ):
        return GroupFormationIntent(matched=False)
    create_match = _GROUP_CREATE.search(normalized) or _PROJECT_GROUP_CREATE.search(normalized)
    recommend_match = _AGENT_TEAM.search(normalized)
    negated_create = _NEGATED_CREATE.search(normalized)
    if negated_create and not recommend_match:
        return GroupFormationIntent(matched=False)
    if not create_match and not recommend_match:
        return GroupFormationIntent(matched=False)
    if create_match and not _AGENT_MARKER.search(normalized) and _HUMAN_GROUP.search(
        normalized
    ):
        return GroupFormationIntent(matched=False)
    invited_members = [
        match.group("members")
        for match in _EXPLICIT_MEMBER_INVITE.finditer(normalized)
    ]
    if any(not _AGENT_MARKER.search(members) for members in invited_members):
        return GroupFormationIntent(matched=False)
    reasons: list[str] = []
    confidence = 0.9
    if create_match and not negated_create:
        reasons.append("explicit_group_formation_request")
        confidence = 0.97
    if recommend_match:
        reasons.append("explicit_agent_team_recommendation")
        confidence = max(confidence, 0.95)
    if negated_create:
        reasons.append("recommendation_only_requested")
    purpose = normalized
    for pattern in (_NEGATED_CREATE, _GROUP_CREATE, _AGENT_TEAM):
        purpose = pattern.sub(" ", purpose, count=1)
    purpose = re.sub(
        r"^(?:(?:如果|要是)\s*(?:可以|方便)\s*[，,]?|"
        r"来|用于|为了|帮忙|一起|只|仅|，|,|：|:|做|来做|去做)+",
        "",
        purpose,
    ).strip(" ，,。")
    if len(purpose) < 2:
        purpose = normalized
    return GroupFormationIntent(
        matched=True,
        confidence=confidence,
        purpose=purpose,
        reason_codes=tuple(reasons),
    )
