from __future__ import annotations

import copy
import json
import os
import re
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from ..model_catalog import DEFAULT_GM_MODEL
from ..structured_llm import run_structured_skill


STATUS_SCENARIO_TYPES = (
    "meeting.daily_standup",
    "report.daily_project_status",
    "report.weekly_project_status",
)

_SCENE_PATTERNS = {
    "meeting.daily_standup": re.compile(
        r"晨会|早会|站会|daily\s*standup|stand-?up",
        re.I,
    ),
    "report.daily_project_status": re.compile(
        r"项目日报|工作日报|进展日报|日报",
        re.I,
    ),
    "report.weekly_project_status": re.compile(
        r"项目周报|工作周报|进展周报|周报",
        re.I,
    ),
}
_START_PATTERNS = {
    "meeting.daily_standup": re.compile(
        r"(?:开|发起|开始|启动|组织|召开|安排|进行).{0,8}"
        r"(?:晨会|早会|站会|daily\s*standup)"
        r"|(?:让|请|叫).{0,12}(?:Agent|智能体|大家|各位).{0,12}"
        r"(?:汇报|报告|同步).{0,12}(?:进展|工作|状态)"
        r"|(?:收集|汇总).{0,12}(?:各|所有|每个).{0,12}"
        r"(?:Agent|智能体).{0,12}(?:进展|汇报|工作)",
        re.I,
    ),
    "report.daily_project_status": re.compile(
        r"(?:生成|整理|汇总|出|做|发布|发).{0,8}(?:项目|工作|进展)?日报"
        r"|(?:项目|工作|进展)?日报.{0,8}(?:生成|整理|汇总|发布|发)",
        re.I,
    ),
    "report.weekly_project_status": re.compile(
        r"(?:生成|整理|汇总|出|做|发布|发).{0,8}(?:项目|工作|进展)?周报"
        r"|(?:项目|工作|进展)?周报.{0,8}(?:生成|整理|汇总|发布|发)",
        re.I,
    ),
}
_SCHEDULE = re.compile(
    r"每天|每日|每个工作日|每周|定时|自动|固定时间|"
    r"(?:周|星期)[一二三四五六日天1-7].{0,8}(?:点|:)",
    re.I,
)
_NEGATED = re.compile(
    r"(?:不要|别|无需|不用|不需要|不想|暂不|暂时不|先不|停止)"
    r".{0,12}(?:开|发起|开始|生成|整理|发布|安排|自动)?"
    r".{0,8}(?:晨会|早会|站会|日报|周报)",
    re.I,
)
_HYPOTHETICAL = re.compile(
    r"(?:如果|假如|假设|要是|以后|将来|到时候).{0,28}"
    r"(?:晨会|早会|站会|日报|周报)",
    re.I,
)
_QUOTED = re.compile(
    r"(?:他说|她说|他们说|有人说|客户说|原话是|消息里说).{0,10}"
    r"[“\"『「].{0,50}(?:晨会|早会|站会|日报|周报)",
    re.I,
)
_INFORMATIONAL = re.compile(
    r"(?:怎么|如何|怎样|什么是|为什么|是否|要不要|该不该|有没有必要)"
    r".{0,24}(?:晨会|早会|站会|日报|周报)"
    r"|(?:晨会|早会|站会|日报|周报).{0,20}"
    r"(?:怎么开|怎么做|如何做|是什么|几点|模板|流程|有必要吗|好吗)"
    r"|(?:刚才|上次|之前).{0,8}(?:晨会|早会|站会).{0,12}"
    r"(?:说了什么|内容|纪要|总结)",
    re.I,
)
_WEAK_STANDUP = re.compile(
    r"(?:让|请).{0,12}(?:大家|各位|Agent|智能体).{0,12}"
    r"(?:汇报|同步|说一下).{0,12}(?:昨天|今天|近期|进展|工作|状态)",
    re.I,
)


@dataclass(frozen=True)
class RuleTrigger:
    matched: bool
    explicit: bool = False
    action: Literal["start", "create_schedule"] = "start"
    score: float = 0
    reason_codes: tuple[str, ...] = ()
    evidence: tuple[str, ...] = ()
    needs_llm: bool = False


def detect_status_trigger(text: str, scenario_type: str) -> RuleTrigger:
    normalized = " ".join(str(text or "").strip().split())
    if not normalized or len(normalized) > 2_000:
        return RuleTrigger(matched=False)
    scene = _SCENE_PATTERNS[scenario_type].search(normalized)
    weak_standup = (
        scenario_type == "meeting.daily_standup"
        and _WEAK_STANDUP.search(normalized)
    )
    if not scene and not weak_standup:
        return RuleTrigger(matched=False)
    if (
        _NEGATED.search(normalized)
        or _HYPOTHETICAL.search(normalized)
        or _QUOTED.search(normalized)
        or _INFORMATIONAL.search(normalized)
    ):
        return RuleTrigger(matched=False)
    start = _START_PATTERNS[scenario_type].search(normalized)
    scheduled = bool(_SCHEDULE.search(normalized))
    if start:
        return RuleTrigger(
            matched=True,
            explicit=True,
            action="create_schedule" if scheduled else "start",
            score=0.98 if not scheduled else 0.99,
            reason_codes=(
                "explicit_status_collection_action",
                "scheduled_status_collection" if scheduled else "one_shot_status_collection",
            ),
            evidence=(start.group(0),),
        )
    return RuleTrigger(
        matched=True,
        explicit=False,
        action="create_schedule" if scheduled else "start",
        score=0.62,
        reason_codes=("status_collection_semantic_candidate",),
        evidence=((scene or weak_standup).group(0),),
        needs_llm=True,
    )


class CompactStatusTriggerDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["start", "create_schedule", "not_special_scenario"]
    scenario_type: Literal[
        "meeting.daily_standup",
        "report.daily_project_status",
        "report.weekly_project_status",
    ] = Field(alias="scenarioType")
    confidence: float = Field(ge=0, le=1)
    explicit_action: bool = Field(alias="explicitAction")
    project_raw: str | None = Field(default=None, max_length=120, alias="projectRaw")
    time_window_raw: str | None = Field(
        default=None,
        max_length=120,
        alias="timeWindowRaw",
    )
    schedule_raw: str | None = Field(
        default=None,
        max_length=120,
        alias="scheduleRaw",
    )
    negated: bool = False
    hypothetical: bool = False
    quoted: bool = False
    reason_codes: list[str] = Field(
        default_factory=list,
        max_length=4,
        alias="reasonCodes",
    )


_INSTRUCTIONS = """
判断当前一条中文 IM 消息是否正在明确发起候选特殊场景。只做路由，不做任务拆解。
候选场景只有：项目晨会、项目日报、项目周报。区分当前执行请求与询问、教程、回顾、
否定、假设、未来讨论和他人引述。只有用户明确要求现在执行或建立每日/每周计划时才命中。
不要发明项目、时间或计划；未出现时返回 null。输出严格符合给定 schema。
""".strip()


class CompactStatusTriggerInterpreter:
    """One-message semantic fallback with a deliberately tiny prompt payload."""

    def __init__(
        self,
        *,
        model: str | None = None,
        enabled: bool | None = None,
        minimum_confidence: float | None = None,
    ) -> None:
        self.model = str(
            model
            or os.getenv("GM_SPECIAL_SCENARIO_TRIGGER_MODEL")
            or os.getenv("GM_AGENT_MODEL")
            or DEFAULT_GM_MODEL
        ).strip()
        self.enabled = (
            _env_bool("GM_SPECIAL_SCENARIO_TRIGGER_LLM_ENABLED", True)
            if enabled is None
            else enabled
        )
        try:
            configured = float(
                os.getenv("GM_SPECIAL_SCENARIO_TRIGGER_MIN_CONFIDENCE", "0.86")
            )
        except ValueError:
            configured = 0.86
        self.minimum_confidence = max(
            0.7,
            min(0.98, configured if minimum_confidence is None else minimum_confidence),
        )
        self.calls = 0
        self.last_request_character_count = 0

    async def interpret(
        self,
        *,
        text: str,
        candidate_scenario_type: str,
        candidate_action: str,
        known_project_names: list[str],
        timezone_name: str,
        force_mock: bool = False,
    ) -> CompactStatusTriggerDecision | None:
        if not self.enabled:
            return None
        payload = {
            "message": text[:2_000],
            "candidateScenarioType": candidate_scenario_type,
            "candidateAction": candidate_action,
            "knownProjectNames": known_project_names[:8],
            "timezone": timezone_name,
        }
        schema = _strict_schema()
        self.calls += 1
        self.last_request_character_count = sum((
            len(_INSTRUCTIONS),
            len(json.dumps(payload, ensure_ascii=False, separators=(",", ":"))),
            len(json.dumps(schema, ensure_ascii=False, separators=(",", ":"))),
        ))
        decision, _ = await run_structured_skill(
            payload,
            instructions=_INSTRUCTIONS,
            output_name="special_scenario_trigger",
            output_schema=schema,
            parse_output=_parse_decision,
            model=self.model,
            force_mock=force_mock,
            mock_factory=lambda _: _mock_decision(
                text,
                candidate_scenario_type,
                candidate_action,
            ),
            reasoning_effort="low",
            timeout_seconds=_timeout_seconds(),
            retry_limit=0,
            tool_description="Classify one compact special-scenario trigger.",
        )
        if (
            decision.decision == "not_special_scenario"
            or not decision.explicit_action
            or decision.negated
            or decision.hypothetical
            or decision.quoted
            or decision.confidence < self.minimum_confidence
        ):
            return None
        return decision


def _parse_decision(output_text: str) -> CompactStatusTriggerDecision:
    return CompactStatusTriggerDecision.model_validate_json(output_text)


def _strict_schema() -> dict[str, Any]:
    schema = copy.deepcopy(
        CompactStatusTriggerDecision.model_json_schema(by_alias=True)
    )

    def visit(node: Any) -> None:
        if isinstance(node, dict):
            properties = node.get("properties")
            if isinstance(properties, dict):
                node["additionalProperties"] = False
                node["required"] = list(properties)
            for value in node.values():
                visit(value)
        elif isinstance(node, list):
            for value in node:
                visit(value)

    visit(schema)
    return schema


def _mock_decision(
    text: str,
    scenario_type: str,
    candidate_action: str,
) -> CompactStatusTriggerDecision:
    rule = detect_status_trigger(text, scenario_type)
    explicit = rule.matched and not (
        _NEGATED.search(text)
        or _HYPOTHETICAL.search(text)
        or _QUOTED.search(text)
        or _INFORMATIONAL.search(text)
    )
    return CompactStatusTriggerDecision(
        decision=(
            candidate_action
            if explicit
            else "not_special_scenario"
        ),
        scenarioType=scenario_type,
        confidence=0.91 if explicit else 0.1,
        explicitAction=explicit,
        projectRaw=None,
        timeWindowRaw=None,
        scheduleRaw=None,
        negated=bool(_NEGATED.search(text)),
        hypothetical=bool(_HYPOTHETICAL.search(text)),
        quoted=bool(_QUOTED.search(text)),
        reasonCodes=["compact_mock_semantic_match"] if explicit else [],
    )


def _env_bool(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _timeout_seconds() -> float:
    try:
        return max(
            1.0,
            min(
                float(os.getenv("GM_SPECIAL_SCENARIO_TRIGGER_TIMEOUT_SECONDS", "8")),
                30.0,
            ),
        )
    except ValueError:
        return 8.0


__all__ = [
    "CompactStatusTriggerDecision",
    "CompactStatusTriggerInterpreter",
    "RuleTrigger",
    "STATUS_SCENARIO_TYPES",
    "detect_status_trigger",
]
