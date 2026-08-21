from __future__ import annotations

import copy
import re
from typing import Iterable

from .schema import (
    CapabilityRequirement,
    FeedbackOperation,
    FormationFeedbackPatch,
    GroupBrief,
    GroupFormationConstraints,
    GroupRecommendationResponse,
)


_NUMBER_WORDS = {
    "一": 1,
    "二": 2,
    "两": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
}


def parse_feedback_patch(
    text: str,
    *,
    current: GroupRecommendationResponse,
    recommendation_revision: int,
) -> FormationFeedbackPatch:
    normalized = " ".join(str(text or "").strip().split())
    operations: list[FeedbackOperation] = []
    ambiguous: list[str] = []

    if _matches(normalized, r"^(?:取消|算了|不组了|不用组了|先不弄了)$"):
        operations.append(_op("cancel_session", evidence=normalized))
    if _matches(normalized, r"^(?:恢复|继续|继续推荐|接着选|重新开始)$"):
        operations.append(_op("restore_session", evidence=normalized))
    if _matches(normalized, r"(?:还是|恢复|回到|使用).{0,6}(?:上一版|上一个版本|之前版本)"):
        operations.append(_op("restore_previous_recommendation", evidence=normalized))

    recommendation_count = re.search(
        r"(?:给我|推荐|提供|想要|想看|需要|来)\s*"
        r"([一二两三四五\d]+)\s*(?:个|套|种)?\s*"
        r"(?:不同的?)?\s*(?:推荐)?\s*(?:方案|组合)",
        normalized,
        re.I,
    )
    if recommendation_count:
        operations.append(_op(
            "set_max_recommendations",
            path="maxRecommendations",
            value=max(1, min(5, _small_number(recommendation_count.group(1)))),
            evidence=recommendation_count.group(0),
        ))
    elif _matches(
        normalized,
        r"更多.{0,5}(?:方案|组合)|"
        r"(?:多|再)(?:给|推荐|提供|来).{0,8}(?:方案|组合)|"
        r"(?:方案|组合).{0,5}(?:多一点|多一些|更多)",
    ):
        operations.append(_op(
            "set_max_recommendations",
            path="maxRecommendations",
            value=min(5, max(4, current.brief.max_recommendations + 2)),
            evidence=normalized,
        ))
    elif _matches(
        normalized,
        r"(?:还有|有没有|看看).{0,5}(?:其他|其它|别的|更多).{0,3}"
        r"(?:方案|组合)|(?:其他|其它|别的)(?:方案|组合)",
    ):
        if current.brief.max_recommendations < 5:
            operations.append(_op(
                "set_max_recommendations",
                path="maxRecommendations",
                value=5,
                evidence=normalized,
            ))
        else:
            operations.append(_op(
                "next_recommendation_page",
                path="recommendationPage",
                value=current.brief.recommendation_page + 1,
                evidence=normalized,
            ))

    if _matches(
        normalized,
        r"(?:换|再来|重新推荐|再推荐)(?:一|另)?批|"
        r"(?:换|看看)(?:一|另)?批(?:不同的?)?(?:方案|组合)",
    ):
        operations.append(_op(
            "next_recommendation_page",
            path="recommendationPage",
            value=current.brief.recommendation_page + 1,
            evidence=normalized,
        ))

    max_agents = re.search(
        r"(?:最多|不超过|至多|控制在)\s*([一二两三四五六七八\d]+)\s*"
        r"(?:个|名|位)?\s*(?:Agent|智能体|机器人|助手)?",
        normalized,
        re.I,
    )
    if max_agents:
        operations.append(_op(
            "set_max_agents",
            path="constraints.maxAgents",
            value=_small_number(max_agents.group(1)),
            evidence=max_agents.group(0),
        ))

    minimum_agents = re.search(
        r"(?:至少|不少于|最少)\s*([一二两三四五六七八\d]+)\s*"
        r"(?:个|名|位)?\s*(?:Agent|智能体|机器人|助手)?|"
        r"([一二两三四五六七八\d]+)\s*(?:个|名|位)?\s*"
        r"(?:Agent|智能体|机器人|助手)?\s*(?:以上|起)",
        normalized,
        re.I,
    )
    exact_agents = re.search(
        r"(?<!不)(?:要|使用|安排|组成|组建|希望有|团队配|加到|增加到|"
        r"扩充到|调整为|改成|变成|就用|那就)\s*"
        r"([一二两三四五六七八\d]+)\s*"
        r"(?:个|名|位)?\s*(?:Agent|智能体|机器人|助手)",
        normalized,
        re.I,
    )
    relative_agents = re.search(
        r"(?:再|还)(?:加|加入|增加|安排)\s*"
        r"([一二两三四五六七八\d]+)\s*"
        r"(?:个|名|位)?\s*(?:Agent|智能体|机器人|助手)",
        normalized,
        re.I,
    )
    largest_current_team = max(
        (len(item.agents) for item in current.recommendations),
        default=current.brief.constraints.min_agents,
    )
    if minimum_agents:
        minimum_value = minimum_agents.group(1) or minimum_agents.group(2)
        operations.append(_op(
            "set_min_agents",
            path="constraints.minAgents",
            value=max(1, min(8, _small_number(minimum_value))),
            evidence=minimum_agents.group(0),
        ))
    elif exact_agents:
        exact_count = max(1, min(8, _small_number(exact_agents.group(1))))
        operations.extend([
            _op(
                "set_min_agents",
                path="constraints.minAgents",
                value=exact_count,
                evidence=exact_agents.group(0),
            ),
            _op(
                "set_max_agents",
                path="constraints.maxAgents",
                value=exact_count,
                evidence=exact_agents.group(0),
            ),
        ])
    elif relative_agents:
        target = min(
            8,
            largest_current_team + _small_number(relative_agents.group(1)),
        )
        operations.append(_op(
            "set_min_agents",
            path="constraints.minAgents",
            value=target,
            evidence=relative_agents.group(0),
        ))
    elif _matches(
        normalized,
        r"(?:加入|增加|加上|安排)?\s*更多(?:的)?\s*"
        r"(?:Agent|智能体|机器人|助手)|"
        r"(?:多|再)(?:加|加入|增加|安排|推荐|配置|选).{0,6}"
        r"(?:Agent|智能体|机器人|助手)|"
        r"(?:增加|扩充).{0,4}(?:Agent|智能体|机器人|助手).{0,4}(?:数量|人数)|"
        r"(?:方案里|组合里).{0,6}(?:Agent|智能体|机器人|助手).{0,4}(?:多|增加)|"
        r"(?:团队|阵容).{0,5}(?:大一点|更大|丰富|多一点)|"
        r"(?:Agent|智能体|机器人|助手).{0,5}(?:多一点|更多)",
    ):
        operations.append(_op(
            "set_min_agents",
            path="constraints.minAgents",
            value=min(8, largest_current_team + 1),
            evidence=normalized,
        ))

    max_cost = re.search(
        r"(?:预算|成本)(?:上限|最多|不超过|控制在|压到|降到)?\s*"
        r"(\d+(?:\.\d+)?)\s*(元|块|CNY|USD|美元)?",
        normalized,
        re.I,
    )
    if max_cost:
        currency = (
            "USD"
            if str(max_cost.group(2) or "").casefold() in {"usd", "美元"}
            else current.brief.constraints.currency
        )
        operations.append(_op(
            "set_max_cost",
            path="constraints.maxEstimatedCost",
            value={"amount": float(max_cost.group(1)), "currency": currency},
            evidence=max_cost.group(0),
        ))

    if _matches(normalized, r"不要联网|不能联网|禁止联网|离线|offline|no network"):
        operations.append(_op(
            "set_network_access",
            path="constraints.networkAccess",
            value="forbidden",
            evidence=normalized,
        ))
    elif _matches(normalized, r"必须联网|需要联网|要联网|查最新|实时信息"):
        operations.append(_op(
            "set_network_access",
            path="constraints.networkAccess",
            value="required",
            evidence=normalized,
        ))
    elif _matches(normalized, r"可以联网|允许联网"):
        operations.append(_op(
            "set_network_access",
            path="constraints.networkAccess",
            value="allowed",
            evidence=normalized,
        ))

    classification = _classification(normalized)
    if classification:
        operations.append(_op(
            "set_data_classification",
            path="constraints.dataClassification",
            value=classification,
            evidence=normalized,
        ))

    preference = _preference(normalized)
    if preference:
        operations.append(_op(
            "set_optimization_preference",
            path="optimizationPreference",
            value=preference,
            evidence=normalized,
        ))

    known_agents = _known_agents(current)
    for agent_id, names in known_agents.items():
        agent_pattern = "|".join(re.escape(item) for item in names if item)
        if not agent_pattern:
            continue
        requirement = re.search(
            rf"(?:保留|必须要|一定要|加上|加入|需要)\s*(?:{agent_pattern})"
            rf"|(?:{agent_pattern})\s*(?:保留|别换|必须)",
            normalized,
            re.I,
        )
        if requirement:
            operations.append(_op(
                "require_agent",
                path="requiredAgentIds",
                value=agent_id,
                evidence=requirement.group(0),
            ))
            continue
        exclusion = re.search(
            rf"(?:去掉|移除|不要|排除|换掉)\s*(?:{agent_pattern})"
            rf"|(?:{agent_pattern})\s*(?:去掉|移除|不要|排除|换掉)",
            normalized,
            re.I,
        )
        if exclusion:
            operations.append(_op(
                "exclude_agent",
                path="excludedAgentIds",
                value=agent_id,
                evidence=exclusion.group(0),
            ))

    ordinal = _selection_ordinal(normalized)
    if ordinal is not None:
        index = ordinal[0] - 1
        if 0 <= index < len(current.recommendations):
            operations.append(_op(
                "select_recommendation",
                path="selectedRecommendationId",
                value=current.recommendations[index].id,
                evidence=ordinal[1],
            ))
        else:
            ambiguous.append(ordinal[1])

    label_selection = _selection_by_label(normalized, current)
    if label_selection is not None:
        operations.append(_op(
            "select_recommendation",
            path="selectedRecommendationId",
            value=label_selection[0],
            evidence=label_selection[1],
        ))

    capability_operations, capability_conflicts = _capability_feedback(normalized)
    operations.extend(capability_operations)
    ambiguous.extend(capability_conflicts)
    if not operations and not ambiguous:
        ambiguous.append(normalized)
    return FormationFeedbackPatch(
        operations=_deduplicate_operations(operations) or [
            _op("clear_selection", evidence="unrecognized feedback")
        ],
        referenced_recommendation_revision=recommendation_revision,
        ambiguous_references=ambiguous,
    )


def apply_feedback_patch(
    brief: GroupBrief,
    patch: FormationFeedbackPatch,
) -> GroupBrief:
    result = brief.model_copy(deep=True)
    constraints = result.constraints.model_copy(deep=True)
    result.constraints = constraints
    required = {item.id: item for item in result.required_capabilities}
    excluded_agents = list(result.excluded_agent_ids)
    required_agents = list(result.required_agent_ids)
    excluded_capabilities = list(result.excluded_capabilities)
    if any(
        operation.operation != "next_recommendation_page"
        for operation in patch.operations
    ):
        result.recommendation_page = 0
    for operation in patch.operations:
        value = operation.value
        if operation.operation == "set_min_agents":
            constraints.min_agents = max(1, min(8, int(value)))
            constraints.max_agents = max(
                constraints.max_agents,
                constraints.min_agents,
            )
        elif operation.operation == "set_max_agents":
            constraints.max_agents = max(1, min(8, int(value)))
            constraints.min_agents = min(
                constraints.min_agents,
                constraints.max_agents,
            )
        elif operation.operation == "set_max_recommendations":
            result.max_recommendations = max(1, min(5, int(value)))
        elif operation.operation == "next_recommendation_page":
            result.recommendation_page = max(
                result.recommendation_page + 1,
                int(value or 0),
            )
        elif operation.operation == "set_max_cost":
            if isinstance(value, dict):
                constraints.max_estimated_cost = float(value["amount"])
                constraints.currency = str(value.get("currency") or constraints.currency)
        elif operation.operation == "set_network_access":
            constraints.network_access = str(value)  # type: ignore[assignment]
        elif operation.operation == "set_data_classification":
            constraints.data_classification = str(value)  # type: ignore[assignment]
        elif operation.operation == "set_optimization_preference":
            result.optimization_preference = str(value)  # type: ignore[assignment]
        elif operation.operation == "exclude_agent":
            agent_id = str(value)
            excluded_agents.append(agent_id)
            required_agents = [item for item in required_agents if item != agent_id]
        elif operation.operation == "require_agent":
            agent_id = str(value)
            required_agents.append(agent_id)
            excluded_agents = [item for item in excluded_agents if item != agent_id]
        elif operation.operation == "add_required_capability":
            capability_id = str(value)
            required[capability_id] = CapabilityRequirement(
                id=capability_id,
                weight=1,
                evidence=operation.evidence,
            )
            excluded_capabilities = [
                item for item in excluded_capabilities if item != capability_id
            ]
        elif operation.operation == "remove_required_capability":
            required.pop(str(value), None)
        elif operation.operation == "exclude_capability":
            capability_id = str(value)
            excluded_capabilities.append(capability_id)
            required.pop(capability_id, None)
    result.required_capabilities = list(required.values())
    result.excluded_agent_ids = _unique(excluded_agents)
    result.required_agent_ids = _unique(required_agents)
    result.excluded_capabilities = _unique(excluded_capabilities)
    return result


def _known_agents(
    response: GroupRecommendationResponse,
) -> dict[str, set[str]]:
    result: dict[str, set[str]] = {}
    for team in response.recommendations:
        for agent in team.agents:
            result.setdefault(agent.agent_id, set()).update({
                agent.agent_id,
                agent.display_name,
            })
    return result


def _classification(text: str) -> str | None:
    if _matches(text, r"高度敏感|受限|restricted"):
        return "restricted"
    if _matches(text, r"机密|confidential"):
        return "confidential"
    if _matches(text, r"内部数据|内部资料|internal"):
        return "internal"
    if _matches(text, r"公开数据|公开资料|public"):
        return "public"
    return None


def _preference(text: str) -> str | None:
    if _matches(text, r"更便宜|便宜点|成本优先|省钱|最低成本"):
        return "cost"
    if _matches(text, r"质量优先|效果最好|能力最强|最可靠"):
        return "quality"
    if _matches(text, r"速度优先|快一点|最快|低延迟"):
        return "speed"
    if _matches(text, r"均衡|平衡"):
        return "balanced"
    return None


def _capability_feedback(
    text: str,
) -> tuple[list[FeedbackOperation], list[str]]:
    capability_aliases = {
        "data_analysis": ("数据分析", "指标分析", "SQL"),
        "business_diagnosis": ("业务诊断", "归因", "根因分析"),
        "research": ("调研", "研究", "竞品分析"),
        "realtime_information_lookup": ("实时信息", "最新信息", "联网检索"),
        "content_writing": ("文案", "写作", "软文"),
        "report_generation": ("报告", "总结", "汇报"),
        "software_development": ("开发", "代码", "实现"),
        "quality_review": ("审核", "复核", "评审"),
        "project_planning": ("项目规划", "排期", "计划"),
        "customer_support": ("客服", "售后", "工单"),
        "security_review": ("安全", "合规", "权限评审"),
        "visual_design": ("视觉设计", "海报", "UI设计"),
        "translation": ("翻译", "中英", "英文"),
    }
    operations: list[FeedbackOperation] = []
    conflicts: list[str] = []
    for capability_id, aliases in capability_aliases.items():
        pattern = "|".join(re.escape(item) for item in aliases)
        exclusion = re.search(
            rf"(?:不要|排除|无需|去掉|不需要)[^，,。；;但]{{0,16}}(?:{pattern})",
            text,
            re.I,
        )
        addition = re.search(
            rf"(?:增加|加上|(?<!不)需要|补一个|再要)[^，,。；;但]{{0,16}}(?:{pattern})",
            text,
            re.I,
        )
        if exclusion and addition:
            conflicts.append(
                f"{exclusion.group(0)} / {addition.group(0)}"
            )
            continue
        if exclusion is not None:
            operations.append(_op(
                "exclude_capability",
                value=capability_id,
                evidence=exclusion.group(0),
            ))
        elif addition is not None:
            operations.append(_op(
                "add_required_capability",
                value=capability_id,
                evidence=addition.group(0),
            ))
    return operations, conflicts


def _selection_ordinal(text: str) -> tuple[int, str] | None:
    patterns = (
        r"(?:选|选择|用|就要|采用)\s*(?:第)?([一二两三四五\d]+)\s*"
        r"(?:个|套|项|号)?\s*(?:方案|组合)",
        r"(?:方案|组合)\s*(?:第)?([一二两三四五\d]+)\s*(?:号)?",
        r"(?:选|选择|就要|采用)\s*(?:第)?([一二两三四五\d]+)\s*(?:号)?\s*$",
    )
    for pattern in patterns:
        match = re.search(pattern, text)
        if match is not None:
            return _small_number(match.group(1)), match.group(0)
    return None


def _selection_by_label(
    text: str,
    current: GroupRecommendationResponse,
) -> tuple[str, str] | None:
    aliases = {
        "compact": ("精简方案", "最小方案", "紧凑方案"),
        "balanced": ("均衡方案", "平衡方案"),
        "enhanced": ("增强方案", "完整方案", "高配方案"),
    }
    for label, names in aliases.items():
        evidence = next(
            (
                name
                for name in names
                if name in text and _matches(text, rf"(?:选|选择|采用|使用|就要).{{0,6}}{name}")
            ),
            None,
        )
        if evidence is None:
            continue
        recommendation = next(
            (item for item in current.recommendations if item.label == label),
            None,
        )
        if recommendation is not None:
            return recommendation.id, evidence
    return None


def _op(
    operation: str,
    *,
    path: str | None = None,
    value: object = None,
    evidence: str,
) -> FeedbackOperation:
    return FeedbackOperation(
        operation=operation,
        path=path,
        value=copy.deepcopy(value),
        evidence=evidence,
    )


def _deduplicate_operations(
    operations: Iterable[FeedbackOperation],
) -> list[FeedbackOperation]:
    result: list[FeedbackOperation] = []
    seen: set[tuple[str, str]] = set()
    for operation in operations:
        key = (operation.operation, repr(operation.value))
        if key in seen:
            continue
        seen.add(key)
        result.append(operation)
    return result


def _small_number(value: str) -> int:
    if value.isdigit():
        return int(value)
    return _NUMBER_WORDS.get(value, 1)


def _matches(text: str, pattern: str) -> bool:
    return re.search(pattern, text, re.I) is not None


def _unique(values: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(item for item in values if item))
