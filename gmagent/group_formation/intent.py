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
_AGENT_TEAM = re.compile(
    r"(?:推荐|找|选|匹配|安排).{0,12}"
    r"(?:几个|一些|一组|合适的)?\s*(?:Agent|智能体|机器人|助手)"
    r"|(?:哪些|什么).{0,8}(?:Agent|智能体|机器人|助手).{0,12}"
    r"(?:合适|适合|一起|协作|组合|组队)",
    re.I,
)
_HYPOTHETICAL = re.compile(r"(?:如果|假如|假设|以后|将来|到时候).{0,24}(?:拉|建|组).{0,8}(?:群|团队)")
_REPORTED = re.compile(r"(?:只是|仅仅|仅是)?(?:转述|引用|复述).{0,30}(?:拉|建|组).{0,8}(?:群|团队)")
_NEGATED_CREATE = re.compile(r"(?:不要|别|无需|不用|不需要)\s*(?:拉|建|创建|组).{0,8}(?:群|团队)")


def detect_group_formation_intent(text: str) -> GroupFormationIntent:
    normalized = " ".join(str(text or "").strip().split())
    if not normalized or _HYPOTHETICAL.search(normalized) or _REPORTED.search(normalized):
        return GroupFormationIntent(matched=False)
    create_match = _GROUP_CREATE.search(normalized)
    recommend_match = _AGENT_TEAM.search(normalized)
    negated_create = _NEGATED_CREATE.search(normalized)
    if negated_create and not recommend_match:
        return GroupFormationIntent(matched=False)
    if not create_match and not recommend_match:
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
    purpose = re.sub(r"^(?:来|用于|为了|帮忙|一起|，|,|：|:|做|来做|去做)+", "", purpose).strip(" ，,。")
    if len(purpose) < 2:
        purpose = normalized
    return GroupFormationIntent(
        matched=True,
        confidence=confidence,
        purpose=purpose,
        reason_codes=tuple(reasons),
    )
