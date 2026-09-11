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
    "九": 9,
    "十": 10,
}


def explicit_recommendation_count_operations(text: str) -> list[FeedbackOperation]:
    """Exact number of visible alternatives, independent of team headcount.

    Extraction is not authorization: the service verifies each full source
    clause before using these operations. Do not clamp a user's quantity or
    reinterpret it as pagination.
    """
    number = r"([一二两三四五六七八九十\d]+)"
    alternatives = r"(?:推荐)?(?:方案|组合|搭配|搭法|选择|选项)"
    patterns = (
        rf"(?:展示|显示|列出|呈现|给我|给|提供|推荐|想看|要看|看看|看|需要|来)\s*(?:出|我|一下|一共|总共)?\s*{number}\s*(?:套|种|个)?\s*(?:不同的?)?\s*{alternatives}",
        rf"{alternatives}(?:数|数量|个数|上限)\s*(?:改为|改成|调整为|设为|定为|就留|只留|最多|为|是)\s*{number}\s*(?:套|种|个)?",
        rf"{alternatives}\s*(?:展示|显示|呈现|列出|提供)(?:为|成|到)?\s*{number}\s*(?:套|种|个)",
    )
    result = []
    for pattern in patterns:
        for match in re.finditer(pattern, text, re.I):
            token = match.group(1)
            count = int(token) if token.isdigit() else _NUMBER_WORDS.get(token, 0)
            if 1 <= count <= 5:
                result.append(_op("set_max_recommendations", path="maxRecommendations",
                                  value=count, evidence=match.group(0)))
    return _deduplicate_operations(result)


def explicit_member_count_operations(text: str) -> list[FeedbackOperation]:
    """Extract explicit headcounts, never counts of alternatives or currency.

    Kept separate from fast-path coverage: contextual prose still reaches the
    interpreter, while its explicit numeric limit can be checked/completed by
    the host after interpretation.
    """
    number = r"([一二两三四五六七八九十\d]+)(?![\d.])"
    prefix = r"(?:(?:请先|请|麻烦|帮我|先|现在|那就)\s*)?(?:(?:把|将)\s*)?"
    subject = r"(?:每(?:种|套|个)(?:方案|组合|团队|小组)?|每(?:个)?方案|席位(?:数)?|名额|人数|成员(?:人数|数量|数)?|(?:Agent|智能体|机器人|助手)\s*(?:人数|数量|数)?|(?:团队|小组)(?:规模|人数|成员数)?)"
    assignment = r"(?:(?:调整|修改|设置|更改|变更|设定|放宽|提高|提升|降低|缩减|减少|增加|扩展|扩充|改|设|定|调)(?:为|成|到|至)|为|是|[:：])"
    member_unit = r"(?:个\s*(?:人|成员|Agent|智能体|机器人|助手)?|(?:名|位)\s*(?:成员|Agent|智能体|机器人|助手)?|人|席位|Agent|智能体|机器人|助手)"
    # No trailing decimal/second quantity or object is swallowed: an omitted
    # unit is safe only with an explicit headcount subject and a token boundary.
    next_slot = rf"(?:{subject}|预算|成本|方案(?:数|数量)|组合(?:数|数量))"
    ending = rf"(?=\s*(?:$|[，,。；;！？!?]|就好|即可|就行|吧|并且|而且|同时|另外|以及|(?:和|且|并)\s*{next_slot}))"
    patterns = (
        ("set_max_agents", rf"{prefix}{subject}\s*(?:的\s*)?(?:上限|最多|至多|不超过|不高于)\s*(?:{assignment}\s*)?{number}\s*(?:{member_unit})?{ending}"),
        ("set_min_agents", rf"{prefix}{subject}\s*(?:的\s*)?(?:下限|至少|最少|不少于|不低于)\s*(?:{assignment}\s*)?{number}\s*(?:{member_unit})?{ending}"),
        ("set_max_agents", rf"{prefix}{subject}\s*(?:最多|至多|不超过|上限(?:为|是)?)(?:还是|仍然|仍|就|仅|只)?(?:能|可以)?(?:留|坐下|容纳|安排|有)?\s*{number}\s*(?:个(?:人|成员|Agent)?|名(?:成员)?|位(?:成员)?|人|席位)"),
        ("set_max_agents", rf"{prefix}(?:团队|小组)(?:规模|人数)?\s*(?:压到|缩到|缩减到|减少到)\s*{number}\s*(?:个(?:人|成员|Agent)?|名(?:成员)?|位(?:成员)?|人)"),
        ("exact", rf"{prefix}(?:席位|人数|成员数)\s*(?:就留|只留|仅留|保留|定为|限定为)\s*{number}\s*(?:个(?:人|成员|Agent)?|名(?:成员)?|位(?:成员)?|人|席位)"),
        ("exact", rf"(?:^|(?<=[，,。；;！？!?]))\s*{prefix}"
                  rf"(?:(?:改成|改为|调整为|设为|定为)\s*)?(?:恰好|正好|固定为)\s*"
                  rf"{number}\s*(?:(?:个|名|位)\s*)?(?:成员|Agent|智能体|机器人|助手|人){ending}"),
        # In "给我一个4个成员的方案", 一 is the article for the requested
        # solution, while 四 binds to its members. Keep the complete noun phrase
        # as evidence so the protocol cannot borrow the article as a headcount
        # or reinterpret the member count as a number of alternatives.
        ("exact", rf"{prefix}(?:给我|给|推荐|提供|来|想要|需要|要)\s*"
                  rf"(?:(?:一|1)\s*(?:个|套|种)\s*)?"
                  rf"(?:(?:包含|配有|由|恰好|正好|固定|仅有|总共|一共)\s*)?"
                  rf"{number}\s*(?:(?:个|名|位)\s*)?(?:成员|Agent|智能体|机器人|助手|人)"
                  rf"\s*(?:组成)?\s*(?:的)?\s*(?:方案|团队|小组|组合){ending}"),
    )
    operations = []
    wrong_object_tail = r"(?!\s*(?:[.\d]|元|块|美元|CNY|USD|方案|组合|搭配|选项|选择|套|种))"
    for operation, pattern in patterns:
        for match in re.finditer(pattern + wrong_object_tail, text, re.I):
            count = _small_number(match.group(1))
            if not 1 <= count <= 8:
                continue
            kinds = ("set_min_agents", "set_max_agents") if operation == "exact" else (operation,)
            for kind in kinds:
                operations.append(_op(kind, path="constraints.minAgents" if kind == "set_min_agents" else "constraints.maxAgents",
                                      value=count, evidence=match.group(0)))
    # A subjectless upper/lower bound requires a human-member unit; "上限3"
    # alone could mean money or recommendation count and is not inferred here.
    for clause in re.split(r"[，,。；;！？!?]|但是|并且|而且|同时|另外|以及|但", text):
        for kind, bound in (("set_max_agents", "上限|最多|至多|不超过|不高于"),
                            ("set_min_agents", "下限|至少|最少|不少于|不低于")):
            match = re.fullmatch(rf"\s*{prefix}(?:{bound})\s*(?:{assignment}\s*)?{number}\s*"
                                 rf"(?:人|名|位|名\s*(?:成员|Agent)|位\s*(?:成员|Agent)|个\s*(?:人|成员|Agent)|Agent|智能体)\s*(?:就好|即可|就行|吧)?\s*", clause, re.I)
            if match and 1 <= (count := _small_number(match.group(1))) <= 8:
                operations.append(_op(kind, path="constraints.minAgents" if kind == "set_min_agents" else "constraints.maxAgents",
                                      value=count, evidence=match.group(0).strip()))
    return _deduplicate_operations(operations)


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

    recommendation_counts = explicit_recommendation_count_operations(normalized)
    if recommendation_counts:
        operations.extend(recommendation_counts)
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
        r"(?:最多|不超过|至多|控制在)\s*([一二两三四五六七八\d]+)(?![\d.])"
        r"(?!(?:\s*(?:个|套|种))?\s*(?:不同的?)?(?:方案|组合|搭配|搭法|选择|选项))\s*"
        r"(?:个|名|位)?\s*(?:Agent|智能体|机器人|助手)?(?![\d.]|元|块|CNY|USD|美元|套|种|方案|组合|搭配|搭法|选择|选项)",
        normalized,
        re.I,
    )
    if max_agents and not re.search(r"(?:预算|成本)\s*$", normalized[:max_agents.start()]):
        operations.append(_op(
            "set_max_agents",
            path="constraints.maxAgents",
            value=_small_number(max_agents.group(1)),
            evidence=max_agents.group(0),
        ))
    explicit_member_counts = explicit_member_count_operations(normalized)
    operations.extend(explicit_member_counts)

    minimum_agents = re.search(
        r"(?:至少|不少于|最少)\s*([一二两三四五六七八\d]+)(?![\d.])"
        r"(?!(?:\s*(?:个|套|种))?\s*(?:方案|组合|选项)|\s*(?:元|块|CNY|USD|美元))\s*"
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
    if exact_agents and any(exact_agents.group(0) in operation.evidence for operation in explicit_member_counts):
        # "上限调整为3位Agent" is not an exact three-person team. Never add
        # an opposite-bound edit by reinterpreting the assignment substring.
        exact_agents = None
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
            value=_small_number(minimum_value),
            evidence=minimum_agents.group(0),
        ))
    elif exact_agents:
        exact_count = _small_number(exact_agents.group(1))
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
        r"(?:预算|成本)(?:上限|最多|不超过|控制在|压到|降到|改成|调整为|改为)?\s*"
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
    elif _matches(normalized, r"(?:预算|成本).{0,4}(?:减半|一半|砍半)") and current.brief.constraints.max_estimated_cost is not None:
        operations.append(_op("set_max_cost", path="constraints.maxEstimatedCost",
                              value={"amount": current.brief.constraints.max_estimated_cost / 2,
                                     "currency": current.brief.constraints.currency}, evidence=normalized))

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
    explicit_values: dict[str, set[int]] = {}
    for operation in operations:
        if operation.operation in {"set_min_agents", "set_max_agents"}:
            explicit_values.setdefault(operation.operation, set()).add(int(operation.value))
    if any(len(values) > 1 for values in explicit_values.values()):
        ambiguous.append("conflicting member-count assignments")
    if any(not 1 <= value <= 8 for values in explicit_values.values() for value in values):
        ambiguous.append("member count outside supported range")
    if (len(explicit_values.get("set_min_agents", set())) == 1
            and len(explicit_values.get("set_max_agents", set())) == 1
            and next(iter(explicit_values["set_min_agents"])) > next(iter(explicit_values["set_max_agents"]))):
        ambiguous.append("minimum member count exceeds maximum")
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
        if operation.path:
            result.constraint_sources[operation.path] = operation.evidence[:200] or "user_feedback"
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


def feedback_has_complete_rule_coverage(
    text: str, *, current: GroupRecommendationResponse, recommendation_revision: int,
) -> bool:
    """Only atomic, fully accounted-for adjustments qualify for the fast path.

    A partial regex match is not evidence that the remainder of a user turn was
    understood. Compound turns with an uncovered clause must use the semantic
    interpreter instead of silently dropping that clause.
    """
    if parse_feedback_patch(text, current=current, recommendation_revision=recommendation_revision).ambiguous_references:
        # Each clause may be individually literal while the complete set of
        # assignments conflicts. Clause coverage never overrides that conflict.
        return False
    neutral = r"(?:其他|其它|其余)(?:的)?(?:条件|要求|内容)?(?:保持)?(?:不变|照旧)|任务目标照旧|人数不用改"
    clauses = re.split(r"[，,。；;！？!?]|但是|并且|而且|同时|另外|以及|但", text)
    meaningful = 0
    for clause in clauses:
        clause = re.sub(neutral, "", clause).strip()
        clause = re.sub(r"^(?:也可以|也|请|麻烦)\s*", "", clause)
        clause = re.sub(r"^我(?=想看|想要|希望|要)", "", clause)
        clause = re.sub(r"^重新确认[:：]\s*", "", clause)
        if clause in {"刚才预算说低了", "改口一下", "改主意了", "改口了",
                      "再考虑了一下", "优先考虑质量", "交付比较急"}:
            continue
        if not clause:
            continue
        if re.fullmatch(r"(?:为什么|为何|为啥)(?:只有[一二两三四五\d]+个?(?:Agent|成员)|推荐(?:这个|这套|方案[一二两三四五\d]+))|(?:解释一下|说明一下)?推荐(?:理由|原因)|(?:各自|分别)(?:负责|做)什么", clause, flags=re.I):
            continue
        meaningful += 1
        patch = parse_feedback_patch(clause, current=current,
                                     recommendation_revision=recommendation_revision)
        if patch.ambiguous_references:
            return False
        remaining = clause
        for operation in patch.operations:
            evidence = operation.evidence.strip()
            if not evidence:
                continue
            if evidence == clause and operation.operation in {
                "set_min_agents", "set_max_agents", "set_max_recommendations", "next_recommendation_page",
                "set_network_access", "set_data_classification", "set_optimization_preference",
                "restore_previous_recommendation", "set_max_cost",
            }:
                if not _atomic_feedback_clause(clause):
                    continue
            remaining = remaining.replace(evidence, "", 1)
        remaining = re.sub(r"\s+", "", remaining)
        if (len(patch.operations) >= 2 and re.fullmatch(r"(?:和|且|并)+", remaining)
                and all(operation.operation in {"set_min_agents", "set_max_agents", "set_max_recommendations", "set_max_cost"}
                        for operation in patch.operations)):
            remaining = ""
        if remaining and not re.fullmatch(
            r"(?:(?:我)?(?:想要|希望|要)|请|麻烦|帮我|给我|的|方案|组合|Agent|智能体|机器人|助手|角色|成员|能力|工作|了|吧)+",
            remaining, flags=re.I,
        ):
            return False
    return meaningful > 0


def _atomic_feedback_clause(text: str) -> bool:
    # Reuse the same slot grammar as extraction: a full literal headcount
    # statement is atomic, but quoted/conditional/consultative prose is not.
    if any(operation.evidence.strip() == text.strip() for operation in explicit_member_count_operations(text)):
        return True
    return bool(re.fullmatch(
        r"(?:预算|成本)(?:上限|最多|不超过|控制在|压到|降到|改成|调整为|改为)?\s*\d+(?:\.\d+)?\s*(?:元|块|CNY|USD|美元)?|"
        r"(?:预算|成本)(?:减少到|降到|减少|降低|砍到)?(?:减半|一半|砍半)|"
        r"(?:不要|不能|禁止|必须|需要|要|可以|允许)联网|离线|offline|no network|查最新|实时信息|"
        r"(?:使用|改成|调整为)?(?:公开|内部|机密|高度敏感|受限)(?:数据|资料)?|"
        r"更便宜|便宜点|成本优先|省钱|最低成本|质量优先|效果最好|能力最强|最可靠|速度优先|快一点|最快|低延迟|均衡|平衡|"
        r"(?:还是|恢复|回到|使用)(?:上一版|上一个版本|之前版本)|"
        r"(?:请|帮我|再)?(?:给我|给|推荐|提供|想要|想看|需要|来)?(?:更多|多一点|多一些|[一二两三四五\d]+)(?:的)?(?:个|套|种)?(?:不同的?)?(?:推荐)?(?:方案|组合)|"
        r"(?:还有|有没有|看看)?(?:其他|其它|别的|更多)(?:方案|组合)|"
        r"(?:换|再来|重新推荐|再推荐|看看)(?:一|另)?批(?:不同的?)?(?:方案|组合)?|"
        r"(?:加入|增加|加上|安排)?更多(?:的)?\s*(?:Agent|智能体|机器人|助手)|"
        r"(?:多|再)(?:加|加入|增加|安排|推荐|配置|选)(?:一[些点]|几[个位名]?|[一二两三四五六七八\d]+[个位名]?)?(?:Agent|智能体|机器人|助手)|"
        r"(?:团队|阵容)(?:再|要|可以)?(?:大一点|更大|丰富|多一点)|"
        r"(?:最多|不超过|至多|控制在|至少|不少于|最少|要|使用|安排|组成|组建|希望有|团队配|加到|增加到|扩充到|调整为|改成|变成|就用|那就)\s*[一二两三四五六七八\d]+\s*(?:个|名|位)?\s*(?:Agent|智能体|机器人|助手)?|"
        r"[一二两三四五六七八\d]+\s*(?:个|名|位)?\s*(?:Agent|智能体|机器人|助手)?\s*(?:以上|起)",
        text.strip(), flags=re.I,
    ))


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


def _capability_aliases() -> dict[str, tuple[str, ...]]:
    return {
        "data_analysis": ("数据分析", "指标分析", "SQL"),
        "business_diagnosis": ("业务诊断", "归因", "根因分析"),
        "research": ("调研", "研究", "竞品分析"),
        "realtime_information_lookup": ("实时信息", "最新信息", "联网检索"),
        "content_writing": ("文案", "写作", "软文", "写稿"),
        "report_generation": ("报告", "总结", "汇报"),
        "software_development": ("开发", "代码", "实现"),
        "quality_review": ("审核", "复核", "评审"),
        "project_planning": ("项目规划", "排期", "计划"),
        "customer_support": ("客服", "售后", "工单"),
        "security_review": ("安全", "合规", "权限评审"),
        "visual_design": ("视觉设计", "海报", "UI设计"),
        "translation": ("翻译", "中英", "英文", "双语", "语言转换", "语种转换"),
    }


def capability_reference_ids(text: str) -> set[str]:
    """Resolve capability objects independently of add/remove word order.

    This is a reference lexicon, not permission to perform an operation; typed
    source authorization and the host's current requirement/directory checks
    separately establish which changes are allowed.
    """
    return {capability_id for capability_id, aliases in _capability_aliases().items()
            if any(alias.casefold() in text.casefold() for alias in (capability_id, *aliases))}


def _capability_feedback(
    text: str,
) -> tuple[list[FeedbackOperation], list[str]]:
    operations: list[FeedbackOperation] = []
    conflicts: list[str] = []
    for capability_id, aliases in _capability_aliases().items():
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
    return next(iter(_selection_ordinals(text)), None)


def _selection_ordinals(text: str) -> list[tuple[int, str]]:
    # Recognize invalid ordinals too: rejecting them must not depend on an LLM
    # or silently turn an unknown Chinese number into the first recommendation.
    number = r"(?:[+-]?\d+|负?[零〇一二两三四五六七八九十百]+)"
    version = r"(?:(?:上一版|上个版本|旧版|之前版本)(?:的)?)?"
    patterns = (
        rf"(?:选择|选|使用|用|就要|采用|按|照)\s*{version}(?:第)?({number})\s*"
        rf"(?:个|套|项|号)?\s*(?:推荐)?(?:方案|组合)?(?!\s*(?:Agent|智能体|成员|角色|人))(?=$|[\s，,。；;！？!?]|直接|现在|建群|拉群|创建|并|然)",
        rf"^(?:选|选择|使用|采用)?(?:方案|组合)\s*(?:第)?({number})\s*(?:号)?[。！!？?]?$",
        rf"^第({number})(?:个|套|项|号)(?:推荐)?(?:方案|组合)?[。！!？?]?$",
    )
    result = []
    for pattern in patterns:
        for match in re.finditer(pattern, text):
            value = match.group(1)
            if re.fullmatch(r"[+-]?\d+", value):
                ordinal = int(value)
            else:
                sign = -1 if value.startswith("负") else 1
                numeral = value.removeprefix("负")
                if numeral in {"零", "〇"}:
                    ordinal = 0
                elif numeral in _NUMBER_WORDS or numeral == "九":
                    ordinal = sign * {**_NUMBER_WORDS, "九": 9}[numeral]
                else:
                    # Every remaining recognized Chinese ordinal is >= 10,
                    # outside the maximum five current recommendations.
                    ordinal = sign * 10
            result.append((ordinal, match.group(0)))
    return result


def selection_reference_issue(text: str, current: GroupRecommendationResponse) -> str | None:
    ordinals = _selection_ordinals(text)
    if any(not 1 <= number <= len(current.recommendations) for number, _ in ordinals):
        return "recommendation_number_out_of_range"
    if ordinals and re.search(r"上一版|上个版本|旧版|之前版本|过期", text):
        return "recommendation_not_in_current_revision"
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
    return _NUMBER_WORDS.get(value, 0)


def _matches(text: str, pattern: str) -> bool:
    return re.search(pattern, text, re.I) is not None


def _unique(values: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(item for item in values if item))
