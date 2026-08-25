from __future__ import annotations

import re
from dataclasses import dataclass

from .schema import (
    CapabilityRequirement,
    GroupBrief,
    GroupFormationConstraints,
    GroupRecommendationRequest,
)


@dataclass(frozen=True)
class CapabilityRule:
    id: str
    pattern: re.Pattern[str]
    weight: float = 1.0


_CAPABILITY_RULES = [
    CapabilityRule(
        "data_analysis",
        re.compile(
            r"数据.{0,10}(?:分析|统计|洞察|归因|异常|趋势|指标)"
            r"|(?:分析|统计|洞察|归因|异常|趋势|指标).{0,10}数据"
            r"|指标|报表|SQL|退款|转化率|留存|漏斗|analy[sz]|metric",
            re.I,
        ),
    ),
    CapabilityRule("business_diagnosis", re.compile(r"原因|归因|诊断|根因|问题|改进|优化|为什么|diagnos|root cause", re.I), 0.95),
    CapabilityRule("research", re.compile(r"调研|研究|竞品|资料|市场|峰会|行业|research|competitor", re.I), 0.9),
    CapabilityRule(
        "realtime_information_lookup",
        re.compile(
            r"最新|实时|新闻|官网|公开信息|峰会|舆情|latest|realtime|web"
            r"|(?:需要|必须|可以)联网",
            re.I,
        ),
        0.9,
    ),
    CapabilityRule("content_writing", re.compile(r"文案|软文|稿件|撰写|写作|文章|邮件|write|draft|copy", re.I), 0.9),
    CapabilityRule(
        "report_generation",
        re.compile(
            r"报告|总结|汇总|结论|文档|汇报|report|summary"
            r"|(?:输出|给出|形成|撰写|生成).{0,8}(?:方案|报告|总结|结论)",
            re.I,
        ),
        0.8,
    ),
    CapabilityRule("software_development", re.compile(r"代码|开发|实现|接口|PR|bug|修复|程序|软件|code|develop|implement", re.I)),
    CapabilityRule("quality_review", re.compile(r"审核|复核|评审|校验|检查|review|verify|quality", re.I), 0.8),
    CapabilityRule("project_planning", re.compile(r"规划|计划|排期|里程碑|发布|上线|推进|plan|schedule|release", re.I), 0.85),
    CapabilityRule("customer_support", re.compile(r"客服|售后|工单|投诉|客户问题|customer support|ticket", re.I), 0.9),
    CapabilityRule("security_review", re.compile(r"安全|合规|权限|隐私|漏洞|风控|security|compliance", re.I), 0.95),
    CapabilityRule("visual_design", re.compile(r"设计|视觉|海报|图片|素材|UI|design|visual", re.I), 0.9),
    CapabilityRule("translation", re.compile(r"翻译|中英|英文|多语言|translate|translation", re.I), 0.9),
]


def build_group_brief(request: GroupRecommendationRequest) -> GroupBrief:
    text = " ".join(request.purpose.strip().split())
    requirements: list[CapabilityRequirement] = []
    seen: set[str] = set()
    for rule in _CAPABILITY_RULES:
        match = rule.pattern.search(text)
        if not match or rule.id in seen:
            continue
        seen.add(rule.id)
        requirements.append(CapabilityRequirement(
            id=rule.id,
            weight=rule.weight,
            evidence=match.group(0),
        ))
    if re.search(r"(?:把|将).{0,12}调研报告.{0,12}(?:翻译|改写|校对)", text, re.I):
        requirements = [
            item for item in requirements if item.id != "research"
        ]
    for capability_id in request.required_capability_ids:
        normalized = capability_id.strip()
        if normalized and normalized.casefold() not in {item.id.casefold() for item in requirements}:
            requirements.append(CapabilityRequirement(id=normalized, weight=1, evidence="explicit API constraint"))
    if not requirements:
        requirements.append(CapabilityRequirement(
            id="general_execution",
            weight=1,
            evidence=text[:200],
        ))

    optional: list[CapabilityRequirement] = []
    required_ids = {item.id.casefold() for item in requirements}
    for capability_id in request.optional_capability_ids:
        normalized = capability_id.strip()
        if normalized and normalized.casefold() not in required_ids:
            optional.append(CapabilityRequirement(id=normalized, weight=0.5, evidence="explicit API preference"))
    if "report_generation" not in required_ids and any(
        item.id in {"data_analysis", "business_diagnosis", "research"}
        for item in requirements
    ):
        optional.append(CapabilityRequirement(id="report_generation", weight=0.45, evidence="useful synthesis capability"))
    if "quality_review" not in required_ids and len(requirements) >= 3:
        optional.append(CapabilityRequirement(id="quality_review", weight=0.35, evidence="multi-capability quality assurance"))

    extracted_constraints = _extract_constraints(text)
    constraints = request.constraint_overrides or extracted_constraints
    excluded = list(dict.fromkeys(request.excluded_agent_ids))
    deliverables = _extract_deliverables(text)
    return GroupBrief(
        goal=text,
        deliverables=deliverables,
        required_capabilities=requirements,
        optional_capabilities=optional,
        constraints=constraints,
        excluded_agent_ids=excluded,
        group_name_suggestion=_group_name(text),
        max_recommendations=request.max_recommendations,
        clarification_questions=(
            ["当前目的较宽泛；可以补充期望交付物，以获得更精确的 Agent 组合。"]
            if requirements[0].id == "general_execution"
            else []
        ),
    )


def _extract_constraints(text: str) -> GroupFormationConstraints:
    max_agents = 3
    match = re.search(r"(?:最多|不超过|至多)\s*([一二两三四五六七八\d]+)\s*(?:个|名|位)?\s*(?:Agent|智能体|机器人|助手)?", text, re.I)
    if match:
        max_agents = max(1, min(8, _parse_small_number(match.group(1))))
    cost_match = re.search(r"(?:预算|成本)(?:上限|最多|不超过|控制在)?\s*(\d+(?:\.\d+)?)\s*(元|块|CNY|USD|美元)?", text, re.I)
    max_cost = float(cost_match.group(1)) if cost_match else None
    currency = "USD" if cost_match and str(cost_match.group(2) or "").lower() in {"usd", "美元"} else "CNY"
    network_access = "unspecified"
    if re.search(r"不要联网|不能联网|禁止联网|离线|offline|no network", text, re.I):
        network_access = "forbidden"
    elif re.search(r"需要联网|必须联网|查最新|实时信息|官网|公开信息", text, re.I):
        network_access = "required"
    classification = "internal"
    if re.search(r"公开数据|公开信息|public data", text, re.I):
        classification = "public"
    elif re.search(r"机密|confidential", text, re.I):
        classification = "confidential"
    elif re.search(r"高度敏感|受限|restricted", text, re.I):
        classification = "restricted"
    return GroupFormationConstraints(
        max_agents=max_agents,
        max_estimated_cost=max_cost,
        currency=currency,
        network_access=network_access,
        data_classification=classification,
    )


def _parse_small_number(value: str) -> int:
    mapping = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8}
    return mapping.get(value, int(value) if value.isdigit() else 3)


def _extract_deliverables(text: str) -> list[str]:
    result: list[str] = []
    candidates = [
        ("分析报告", r"分析|数据|指标|归因"),
        ("改进建议", r"建议|改进|优化|方案"),
        ("调研结论", r"调研|研究|竞品|市场"),
        ("内容稿件", r"文案|软文|稿件|文章"),
        ("实施方案", r"开发|实现|上线|发布|计划"),
    ]
    for label, pattern in candidates:
        if re.search(pattern, text, re.I):
            result.append(label)
    return result[:5]


def _group_name(text: str) -> str:
    cleaned = re.sub(r"(?:请|帮我|帮忙|想|需要|拉|建|创建|一个|个|Agent|智能体|协作|群|团队)", "", text, flags=re.I)
    cleaned = re.sub(r"\s+", "", cleaned).strip("，。,:：")
    return f"{cleaned[:18]}协作群" if cleaned else "Agent 协作群"
