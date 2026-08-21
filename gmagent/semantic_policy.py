from __future__ import annotations

import re
from collections.abc import Collection
from typing import Literal


# One canonical vocabulary is shared by routing repair, task reconciliation,
# goal correlation, and state merge.  Profiles select relevant domains without
# redefining the same regular expressions in every stage.
WORK_DOMAIN_PATTERNS: dict[str, str] = {
    "contract": r"合同|补充协议|协议|条款|contract|agreement",
    "data": r"(?<![a-z])data(?![a-z])|mapping|migration|etl|数据|字段|映射|迁移|迁(?:到|入|往)|旧仓|新仓|湖仓|空值|null|部门编码|dry.?run|跑批|批次|订单|工单",
    "integration": r"integration|sso|identity|idp|SSO|IdP|metadata|元数据|证书|回调|登录|401|集成|单点登录",
    "security": r"security|compliance|kms|permission|KMS|审计日志|日志保留|白名单|CIDR|管理员权限|权限|安全|加密|密钥|出口\s*IP",
    "testing": r"acceptance|uat|test|qa|UAT|验收|测试用户|测试账号|测试|回归|核验|签字|签署|抽样|失败重跑",
    "cutover": r"coordination|go.?live|cutover|上线包|切换包|上线|切换|回滚包|倒排|收齐|演示",
    "incident": r"incident|root.?cause|diagnos|故障|异常|事故|告警|抖动|成功率|失败率|扣款",
    "evidence": r"evidence|metrics?|影响|证据|指标|监控|告警|数据|工单|订单|区域",
    "change": r"deployment|release_diff|change_diff|变更|发布|版本|配置|对照",
    "recovery": r"recovery|mitigation|止损|恢复|回滚|降回|补单|处置|修复",
    "observation": r"observation|monitor|validation|观察|监控|验证|成功率|错误率|失败率|重复扣款",
    "communication": (
        r"communication|report|writing|公告|通知|话术|客户沟通|客户口径|"
        r"客服口径|沟通|客户|报告|摘要|复盘|更新时间|文章|软文|写作|"
        r"内容(?:撰写|转化|产出|创作|策划)"
    ),
    "analysis": r"analysis|diagnos|research|benchmark|根因|原因|复盘|分析|诊断|排查|调研|研究|洞察|对比",
    "schedule": r"schedule|calendar|meeting|会议|日程|改期|挪到|预约|参会|会议室",
    "marketing": r"audience|segment|channel|promotion|offer|creative|resize|design|growth|funnel|conversion|market|competitive|营销|活动|投放|渠道|促销|优惠|折扣|券|满减|海报|素材|KV|文案|人群|受众|客群|分群|画像",
    "budget": r"budget|cost|finance|预算|成本|报价|费用|ROI",
    "compliance": r"合规|法务|版权|隐私|监管|审批",
}

# Work-domain overlap is intentionally broad for retrieval, but too permissive
# for lifecycle identity. A release decision and its customer notice share
# communication context while remaining independently cancellable artifacts.
ARTIFACT_IDENTITY_PATTERNS: dict[str, str] = {
    "notification": r"通知|公告|客户沟通|客户口径|notice|notification|announcement",
    "template": r"模板|template",
    "document": r"文档|说明(?:书|文档)?|材料|document|manual",
    "postmortem": r"复盘|事故回顾|根因回顾|postmortem|root.?cause.?review|\bRCA\b",
    "dashboard": r"看板|仪表盘|dashboard",
    "report": r"报告|简报|report|brief",
    "analysis": r"分析|调研|评估|analysis|research|assessment",
    "plan": r"方案|计划|排期|plan|proposal|schedule",
    "checklist": r"清单|checklist",
    "draft": r"初稿|草稿|稿件|draft",
    "conclusion": r"结论|裁决|conclusion|decision",
    "code_asset": r"脚本|接口|页面|代码|script|\bapi\b|code|page",
}

DOMAIN_PROFILES: dict[str, frozenset[str]] = {
    "all": frozenset(WORK_DOMAIN_PATTERNS),
    "bundle": frozenset({
        "evidence", "change", "recovery", "observation",
        "communication", "analysis", "testing",
    }),
    "execution": frozenset({
        "contract", "data", "integration", "security",
        "testing", "cutover", "incident", "communication", "schedule",
    }),
    "evidence": frozenset(WORK_DOMAIN_PATTERNS),
    "incident": frozenset({
        "incident", "evidence", "change", "recovery",
        "observation", "communication", "analysis",
    }),
}


# Composite tasks need a second semantic boundary above individual keyword
# domains.  Words such as ``订单`` and ``画像`` are legitimate business
# entities in several task families; by themselves they must not expand an
# incident into a data-migration package or a migration into a marketing plan.
#
# The family vocabulary is intentionally small and evidence-oriented.  It is
# shared by runtime shaping and acceptance validation so the producer and the
# oracle do not grow separate collections of one-off exceptions.
TASK_DOMAIN_FAMILY_DOMAINS: dict[str, frozenset[str]] = {
    "incident": frozenset({
        "incident", "evidence", "change", "recovery", "observation",
        "communication", "analysis", "schedule", "compliance",
    }),
    "delivery": frozenset({
        "contract", "data", "integration", "security", "testing",
        "cutover", "evidence", "change", "recovery", "observation",
        "communication", "analysis", "schedule", "budget", "compliance",
    }),
    "marketing": frozenset({
        "marketing", "budget", "compliance", "communication", "analysis",
        "schedule", "evidence", "testing", "observation",
    }),
}

_INCIDENT_FAMILY_ANCHOR = (
    r"incident|outage|hotfix|故障|事故|告警|成功率|失败率|错误率|"
    r"\bP[01]\b|热修|积压|重复(?:发放|扣款|入账)|"
    r"重复扣款|(?:系统|服务|支付|接口|交易|订单).{0,4}异常|"
    r"(?:系统|服务|支付|接口|交易|订单|请求).{0,4}(?:失败|抖动|不可用)|"
    r"异常(?:率|升高|下降|波动|暴增)|抖动"
)
_DELIVERY_CORE_FAMILY_ANCHOR = (
    r"migration|mapping|lakehouse|warehouse|go.?live|cutover|"
    r"迁移|迁(?:到|入|往)|旧仓|新仓|湖仓|数据映射|字段映射|"
    r"SSO|IdP|单点登录|系统集成|接口集成|"
    # ``客户端上线`` is release evidence inside many incidents, not an
    # enterprise customer go-live.  Keep ``客户上线`` while preventing the
    # shared lexical prefix from widening an incident into delivery work.
    r"(?:系统|服务|平台|产品|项目|客户(?!端)).{0,4}上线|"
    r"上线(?:切换|发布|部署)|投产|切换|合同|协议"
)
_DELIVERY_CHANGE_FAMILY_ANCHOR = (
    r"deployment|release|version|rollback|canary|dry.?run|"
    r"版本|变更|回滚|灰度|部署"
)
_DELIVERY_AMBIGUOUS_LAUNCH_ANCHOR = r"发布|上线包|上线准备|上线缺口"
_MARKETING_FAMILY_ANCHOR = (
    r"campaign|marketing|promotion|creative|growth|funnel|conversion|"
    r"营销|活动|投放|推广|促销|优惠|折扣|优惠券|满减|海报|素材|"
    r"(?:^|[^A-Za-z])KV(?:[^A-Za-z]|$)|创意"
)
_MARKETING_CONTEXT_ANCHORS = (
    r"人群|受众|客群|分群|画像|segment|audience",
    r"玩法|优惠|折扣|券|满减|海报|素材|creative|offer",
    r"渠道|投放|触达|推广|channel|promotion",
    r"预算|成本|ROI|budget",
)

_TASK_DEFERRAL_PATTERN = (
    r"(?:任务|工作|复盘|项目|处理|执行|方案).{0,18}"
    r"(?:先)?(?:延期|延后|推迟|暂缓|暂停|暂不|先不)"
    r"|(?:延期|延后|推迟|暂缓|暂停|暂不|先不).{0,18}"
    r"(?:任务|工作|复盘|项目|启动|执行|开展|推进)"
    r"|不在.{0,32}(?:前|之前)(?:启动|执行|开展|推进)"
    r"|待.{0,24}(?:完成|恢复|确认|解除)后(?:再)?(?:启动|执行|开展|推进)"
)

SPECIFIC_DOMAIN_PATTERNS: dict[str, str] = {
    "contract_terms": r"合同|协议|条款|contract|agreement",
    "sandbox_access": r"沙箱|401|管理员权限|登录|密码|测试用户|测试账号",
    "security_controls": r"KMS|审计日志|白名单|CIDR|加密|密钥|出口\s*IP",
    "identity_integration": r"SSO|IdP|metadata|元数据|证书|单点登录",
    "data_mapping": r"数据映射|字段|部门编码|空值|dry.?run|跑批",
    "uat_acceptance": r"UAT|验收人|验收签字|验收测试|业务验收|客户验收",
    "cutover_package": r"上线包|切换包|完整切换|回滚包",
    # Marketing is one broad work domain but its executable facets are not
    # interchangeable. A channel analyst does not cover audience research or
    # promotion design merely because all three are "marketing" work.
    "marketing_audience": (
        r"audience(?:_research)?|segment(?:ation)?|人群|受众|客群|分群|画像"
    ),
    "marketing_promotion": (
        r"promotion(?:_design)?|促销|玩法|优惠|折扣|优惠券|满减"
    ),
    "marketing_channel_analysis": (
        r"channel_performance|channel.?analysis|渠道(?:效果|表现|归因|分析)|归因"
    ),
}

# Specific facets are useful when validating executable coverage, but sibling
# facets must not be treated as unrelated conversation topics.  Keep this
# taxonomy beside the classifiers so routing, Goal identity repair, and task
# planning cannot silently invent different notions of the same work family.
SPECIFIC_DOMAIN_FAMILIES: dict[str, str] = {
    "contract_terms": "legal",
    "sandbox_access": "access",
    "security_controls": "security",
    "identity_integration": "integration",
    "data_mapping": "data",
    "uat_acceptance": "testing",
    "cutover_package": "cutover",
    "marketing_audience": "marketing",
    "marketing_promotion": "marketing",
    "marketing_channel_analysis": "marketing",
}

BUNDLE_MARKER_PATTERN = (
    r"完整|统一|综合|整体|全量|端到端|整合|汇总|收齐|"
    r"可直接执行|可直接转发|直接执行|直接转发|执行和转发|"
    r"处置包|交付包|材料包|汇总包|上线包|切换包|一个.{0,16}包|"
    r"(?:这些|以上|前面|刚才|今天聊).{0,24}(?:收一下|收拢|整合|汇总|放进去|合在一起)|"
    r"(?:都|全部).{0,12}(?:放进去|纳入|覆盖|包含)|"
    r"拿来就能(?:开干|执行|落地)"
)

# A non-work social exchange may still contain prices, times, questions and
# interpersonal coordination words such as "who wants to join".  Those surface
# forms are not execution intent.  Keep this vocabulary centralized so routing,
# MessageAct repair and Goal orchestration do not grow divergent one-off lists.
_NON_WORK_SOCIAL_TOPIC_PATTERN = (
    r"咖啡|奶茶|饮料|茶饮|早餐|午饭|午餐|晚饭|晚餐|夜宵|外卖|"
    r"零食|蛋糕|水果|甜点|吃饭|喝一杯|拼单|聚餐|"
    r"电影|追剧|游戏|唱歌|KTV|健身|球赛|周末去哪|"
    r"拼车|打车钱|车费|AA|红包|请客"
)
_NON_WORK_SOCIAL_INTERACTION_PATTERN = (
    r"有没有人|谁(?:要|想|一起|来)|一起|拼(?:单|车)|"
    r"给你|放(?:在|到)|到了|拿(?:走|来)|先欠着|跟你算|"
    r"不加糖|少冰|加冰|请客|约(?:饭|电影|球)"
)
_GENERIC_WORK_COMMITMENT_PATTERN = (
    r"任务|需求|项目|交付|验收|方案|报告|文档|代码|接口|上线|发布|"
    r"排查|修复|测试|复核|调研|分析|负责人|截止|工单|客户|Agent|智能体"
)

# A short chat message can introduce a second, independently manageable work
# item without using formal workflow language. Keep this grammar centralized:
# routing uses it to request durable intent extraction, while identity repair
# uses the extracted label to stop an additive deliverable being folded into
# the currently active task merely because both share business context.
_INDEPENDENT_WORK_INTRO_PATTERN = re.compile(
    r"(?:新增(?:一项|一个)?|我也(?:要|想要|需要)|还(?:要|得|需要|想(?:要)?)(?:顺手)?|另外(?:再)?|另一个(?:事|事情)?|另(?:外)?|单独|独立|顺手(?:再)?|顺带(?:再)?)"
    r"(?:明确)?(?:提(?:一个|一项)?|新增|新建|创建|做|准备|产出|起草|编写|整理|看|查|调研|对比)?"
    r"\s*(?:一个|一项|一份|一版|一套)?\s*",
    re.I,
)
_INDEPENDENT_SCHEDULE_ACTION_PATTERN = re.compile(
    r"(?:挪到|改到|调整到|改成|安排到|约到|取消)",
    re.I,
)
_CALENDAR_SUBJECT_PATTERN = re.compile(
    r"([A-Za-z0-9_\-\u4e00-\u9fff]{2,24}?(?:会议|周会|例会|评审会|复盘会|复盘))$",
    re.I,
)
_LEADING_CALENDAR_TIME_PATTERN = re.compile(
    r"^(?:把|将)?(?:今天|明天|后天|本周|这周|下周|周[一二三四五六日天]|"
    r"星期[一二三四五六日天])?(?:上午|中午|下午|晚上|晚间)?"
    r"(?:\d{1,2}(?:[:：]\d{1,2})?|[一二两三四五六七八九十]{1,3}点(?:半)?)?(?:的)?",
    re.I,
)
_INDEPENDENT_WORK_LABEL_PATTERN = re.compile(
    r"([A-Za-z0-9_\-\u4e00-\u9fff]{2,24}?"
    r"(?:任务|文档|报告|看板|通知|分析|调研|方案|清单|计划|说明|初稿|"
    r"结论|材料|脚本|接口|页面|漏斗|指南|预案|名单|排查|邮件素材|素材|邮件|定位|Agent|智能体))",
    re.I,
)

_IDENTIFIER_STOP_WORDS = {
    "agent", "task", "goal", "error", "status", "report", "update",
    "data", "test", "customer", "system", "release", "incident",
    "none", "null", "true", "false",
}


def classify_work_domains(
    text: str,
    *,
    profile: Literal["all", "bundle", "execution", "evidence", "incident"] = "all",
) -> set[str]:
    allowed = DOMAIN_PROFILES[profile]
    value = str(text or "")
    return {
        domain
        for domain in allowed
        if re.search(WORK_DOMAIN_PATTERNS[domain], value, re.I)
    }


def classify_artifact_identities(text: str) -> set[str]:
    """Return narrow deliverable identities, distinct from work domains."""
    value = str(text or "")
    return {
        identity
        for identity, pattern in ARTIFACT_IDENTITY_PATTERNS.items()
        if re.search(pattern, value, re.I)
    }


def looks_like_non_work_social_coordination(text: str) -> bool:
    """Return true only for clearly personal/social, non-executable coordination.

    This is deliberately a two-factor category: a lifestyle topic and an
    interpersonal exchange marker must both be present.  Any recognized work
    domain or generic work commitment wins, so meetings, incident ownership,
    deliverables and task coordination remain trackable.
    """
    value = str(text or "").strip()
    if not value:
        return False
    if classify_work_domains(value, profile="all"):
        return False
    if re.search(_GENERIC_WORK_COMMITMENT_PATTERN, value, re.I):
        return False
    return bool(
        re.search(_NON_WORK_SOCIAL_TOPIC_PATTERN, value, re.I)
        and re.search(_NON_WORK_SOCIAL_INTERACTION_PATTERN, value, re.I)
    )


def extract_explicit_independent_work_label(text: str) -> str | None:
    """Extract a plainly introduced additional work item, if one exists.

    The result is intentionally limited to artifact/task nouns and an explicit
    additive or independence marker. A bare ``补充验收标准`` therefore stays a
    refinement, while ``另外提一个培训文档任务`` and ``另做一份价盘分析`` are
    recognized as independently cancellable work identities.
    """
    for clause in re.split(r"[，,；;。！？!?\n]+", str(text or "")):
        marker = _INDEPENDENT_WORK_INTRO_PATTERN.search(clause)
        if marker is None:
            continue
        suffix = clause[marker.end():].strip()
        suffix = re.split(
            r"(?:包含|包括|用来|用于|给|面向|等发布|等上线|等完成)",
            suffix,
            maxsplit=1,
        )[0].strip()
        # Colloquial research requests often name the research object but omit
        # the formal artifact noun: ``还想顺手看五家竞品……``.  The additive
        # marker already establishes a separate work identity, so normalize
        # the common competitive-research object into a stable label instead
        # of folding it into the nearest incident or delivery task.
        if re.search(r"竞品|竞争对手", suffix, re.I) and re.search(
            r"看|查|调研|对比|比较|截图|公开流程|公开资料",
            clause,
            re.I,
        ):
            subject = re.search(
                r"(?:[一二两三四五六七八九十\d]+家)?(?:竞品|竞争对手)"
                r"([A-Za-z0-9_\-\u4e00-\u9fff]{0,12}?)(?:是否|有没有|能否|的|，|,|$)",
                suffix,
                re.I,
            )
            focus = str(subject.group(1) or "").strip() if subject else ""
            return f"竞品{focus}流程调研" if focus else "竞品公开资料调研"
        schedule_action = _INDEPENDENT_SCHEDULE_ACTION_PATTERN.search(suffix)
        if schedule_action is not None:
            subject = suffix[:schedule_action.start()].strip()
            subject = _LEADING_CALENDAR_TIME_PATTERN.sub("", subject).strip()
            schedule_label = _CALENDAR_SUBJECT_PATTERN.fullmatch(subject)
            if schedule_label is not None:
                return str(schedule_label.group(1) or "").strip()
        match = _INDEPENDENT_WORK_LABEL_PATTERN.search(suffix)
        if match is None:
            continue
        # ``另外请核对风险清单里的负责人`` adds a fact to an already
        # referenced artifact; it does not introduce a separately cancellable
        # ``风险清单`` task.  Possessive/location particles immediately after
        # the artifact noun are structural reference evidence, so keep the
        # utterance on the existing-work lane.  This is a relation boundary,
        # not a domain-keyword exception.
        trailing = suffix[match.end():].lstrip()
        if re.match(r"(?:里|中|内|上|当中)(?:的)?", trailing):
            continue
        label = str(match.group(1) or "").strip()
        label = re.sub(r"(?:工作)?任务$", "", label).strip() or label
        if re.fullmatch(r"(?:把|将)?(?:这|这个|该|当前|原来|原有|上述)(?:个)?", label):
            continue
        return label
    return None


def has_explicit_independent_work_marker(text: str) -> bool:
    """Return whether the utterance explicitly introduces another work item.

    This marker is intentionally weaker than label extraction.  Identity code
    may use it only together with typed model evidence (a create/new_intent
    TaskEvent carrying explicit_task_request), so colloquial introductions do
    not require an ever-growing artifact-noun parser.
    """

    return bool(_INDEPENDENT_WORK_INTRO_PATTERN.search(str(text or "")))


def classify_task_domain_families(text: str) -> set[str]:
    """Classify only strongly grounded composite-task families.

    Broad domain keywords remain useful for retrieval, but family membership
    requires an execution anchor.  In particular, ``会员画像`` does not by
    itself establish marketing work, and ``订单/工单`` does not establish data
    migration.  An incident may mention a release or rollback as evidence; a
    change-only delivery signal is therefore suppressed when incident evidence
    is present, unless a core delivery anchor is also explicit.
    """
    value = str(text or "")
    incident = bool(re.search(_INCIDENT_FAMILY_ANCHOR, value, re.I))
    delivery_core = bool(
        re.search(_DELIVERY_CORE_FAMILY_ANCHOR, value, re.I)
    )
    delivery_change = bool(
        re.search(_DELIVERY_CHANGE_FAMILY_ANCHOR, value, re.I)
    )
    marketing_context_count = sum(
        bool(re.search(pattern, value, re.I))
        for pattern in _MARKETING_CONTEXT_ANCHORS
    )
    marketing = bool(
        re.search(_MARKETING_FAMILY_ANCHOR, value, re.I)
        or marketing_context_count >= 2
    )
    delivery_ambiguous = bool(
        re.search(_DELIVERY_AMBIGUOUS_LAUNCH_ANCHOR, value, re.I)
    )

    families: set[str] = set()
    if incident:
        families.add("incident")
    if (
        delivery_core
        or (delivery_change and not incident)
        or (delivery_ambiguous and not incident and not marketing)
    ):
        families.add("delivery")
    if marketing:
        families.add("marketing")
    return families


def resolve_composite_work_domains(
    semantic_text: str,
    *,
    evidence_text: str | None = None,
    authority_text: str = "",
) -> set[str]:
    """Resolve bundle domains within task families grounded by user evidence.

    ``semantic_text`` may contain provider-normalized task fields and is used
    to discover detailed domains.  Family authority, however, comes from the
    original evidence transcript (plus the current utterance).  This lets a
    provider normalize a grounded concept while preventing a hallucinated or
    lexically ambiguous domain from widening the executable task.
    """
    raw_domains = classify_work_domains(
        " ".join([str(semantic_text or ""), str(authority_text or "")]),
        profile="all",
    )
    grounding_text = " ".join([
        str(evidence_text if evidence_text is not None else semantic_text or ""),
        str(authority_text or ""),
    ])
    families = classify_task_domain_families(grounding_text)
    if not families:
        return raw_domains
    allowed_domains = set().union(*(
        TASK_DOMAIN_FAMILY_DOMAINS[family]
        for family in families
    ))
    return raw_domains & allowed_domains


def unsupported_composite_work_domains(
    semantic_text: str,
    *,
    evidence_text: str | None = None,
    authority_text: str = "",
) -> set[str]:
    """Return only domains that cross an evidence-grounded family boundary."""
    raw_domains = classify_work_domains(
        " ".join([str(semantic_text or ""), str(authority_text or "")]),
        profile="all",
    )
    grounding_text = " ".join([
        str(evidence_text if evidence_text is not None else semantic_text or ""),
        str(authority_text or ""),
    ])
    families = classify_task_domain_families(grounding_text)
    if not families:
        return set()
    allowed_domains = set().union(*(
        TASK_DOMAIN_FAMILY_DOMAINS[family]
        for family in families
    ))
    return raw_domains - allowed_domains


def classify_specific_domains(text: str) -> set[str]:
    value = str(text or "")
    return {
        domain
        for domain, pattern in SPECIFIC_DOMAIN_PATTERNS.items()
        if re.search(pattern, value, re.I)
    }


def looks_like_task_deferral(text: str) -> bool:
    """Recognize an execution lifecycle deferral, not a mention of delay terms."""

    value = str(text or "").strip()
    if not value:
        return False
    # Contract language such as ``延期通知条款`` describes a lookup subject,
    # not an instruction to defer the lookup itself.
    if re.search(r"延期.{0,8}(?:通知)?条款", value) and not re.search(
        r"(?:任务|执行|启动|开展|推进).{0,18}(?:延期|暂缓|暂停|推迟)",
        value,
    ):
        return False
    # Scope exclusions such as ``南江数据先别混`` or ``先不合并其他客户``
    # constrain the contents of an active task; they do not defer execution of
    # that task.  Keep the decision local to the clause that contains the
    # execution object instead of letting ``先别/先不`` leak across an event's
    # title, constraint and reason-summary concatenation.
    clauses = [
        clause.strip()
        for clause in re.split(r"[，,；;。！？!?\n]+", value)
        if clause.strip()
    ]
    lifecycle_noun = r"任务|工作|复盘|项目|处理|执行|方案|启动|开展|推进|培训"
    deferral = r"延期|延后|推迟|暂缓|暂停|暂不|先不|先别|不在.{0,12}(?:前|之前)"
    for clause in clauses:
        if not re.search(lifecycle_noun, clause, re.I):
            continue
        if re.search(
            rf"(?:{lifecycle_noun}).{{0,18}}(?:{deferral})|"
            rf"(?:{deferral}).{{0,18}}(?:{lifecycle_noun})",
            clause,
            re.I,
        ):
            return True
    return False


def specific_domain_families(domains: Collection[str]) -> set[str]:
    """Collapse executable facets into stable topical identity families."""

    return {
        family
        for domain in domains
        if (family := SPECIFIC_DOMAIN_FAMILIES.get(str(domain)))
    }


def looks_like_composite_bundle(
    text: str,
    *,
    domains: Collection[str] | None = None,
    minimum_domains: int = 3,
) -> bool:
    value = str(text or "")
    resolved_domains = (
        set(domains)
        if domains is not None
        else classify_work_domains(value, profile="bundle")
    )
    return len(resolved_domains) >= minimum_domains and has_bundle_marker(value)


def is_narrower_bundle_facet(
    child_text: str,
    parent_text: str,
    *,
    child_domains: Collection[str] | None = None,
    parent_domains: Collection[str] | None = None,
) -> bool:
    """Whether ``child_text`` is a semantic facet of a broader task bundle.

    Domain overlap is evaluated proportionally rather than by a fixed domain
    count.  This keeps a legitimate three-domain facet attachable to a broader
    incident package while rejecting an unrelated task that merely shares one
    generic domain such as communication or testing.
    """
    resolved_child = (
        set(child_domains)
        if child_domains is not None
        else classify_work_domains(child_text, profile="bundle")
    )
    resolved_parent = (
        set(parent_domains)
        if parent_domains is not None
        else classify_work_domains(parent_text, profile="bundle")
    )
    shared_domains = resolved_child.intersection(resolved_parent)
    parent_is_composite = bool(
        len(resolved_parent) >= 3 or has_bundle_marker(parent_text)
    )
    return bool(
        resolved_child
        and parent_is_composite
        and not looks_like_composite_bundle(
            child_text,
            domains=resolved_child,
        )
        and shared_domains
        and len(shared_domains) * 2 >= len(resolved_child)
        and len(resolved_parent) > len(shared_domains)
    )


def has_bundle_marker(text: str) -> bool:
    value = str(text or "")
    # Scope words are contextual. "不全量" is a release-mode constraint and
    # "不要出现完整 token" is a security constraint; neither authorizes
    # widening one focused task into a cross-domain delivery bundle.
    value = re.sub(
        r"(?:不|别|不要|停止|暂停|取消|禁止|未|非)\s*全量",
        " ",
        value,
        flags=re.I,
    )
    value = re.sub(
        r"完整\s*(?:token|request\s*id|密钥|凭证|口令|密码|值|日志)",
        " ",
        value,
        flags=re.I,
    )
    return bool(re.search(BUNDLE_MARKER_PATTERN, value, re.I))


def extract_distinctive_identifiers(text: str) -> set[str]:
    return {
        token.casefold()
        for token in re.findall(r"[A-Za-z][A-Za-z0-9_.-]{2,}", str(text or ""))
        if token.casefold() not in _IDENTIFIER_STOP_WORDS
        and not re.fullmatch(r"v?\d+(?:\.\d+)+", token, re.I)
    }


def normalize_semantic_text(value: object) -> str:
    return re.sub(
        r"[^0-9a-z\u4e00-\u9fff]+",
        "",
        str(value or "").casefold(),
    )


_PLAN_REPLACEMENT_PATTERN = re.compile(
    r"(?:放弃|停用|废弃|不要|不再).{0,40}(?:改为|改成|换成|替换为|切换到|采用)|"
    r"(?:改为|改成|换成|替换为|切换到).{0,40}(?:方案|计划|流程|步骤|执行)|"
    r"(?:abandon|drop|retire|stop using|no longer).{0,80}"
    r"(?:replace with|switch to|use instead|instead)|"
    r"(?:replace|switch).{0,40}(?:plan|approach|workflow|steps)",
    re.I,
)


def message_expresses_plan_replacement(message_text: str) -> bool:
    """Return whether an utterance explicitly replaces an earlier plan.

    A complete topology is not automatically a replacement because users may
    append a branch. Replacement semantics therefore require an explicit pivot
    in the same utterance.
    """

    return bool(_PLAN_REPLACEMENT_PATTERN.search(str(message_text or "")))


def semantic_ngram_containment(
    left: object,
    right: object,
    *,
    n: int = 2,
) -> float:
    """Return a symmetric short-text containment score.

    Task titles are usually compact labels rather than natural-language
    documents.  Character n-grams work for Chinese and mixed identifiers while
    avoiding a second, stage-specific token vocabulary.  Exact containment is
    intentionally strongest so terse labels such as ``UAT`` still correlate.
    """
    left_text = normalize_semantic_text(left)
    right_text = normalize_semantic_text(right)
    if not left_text or not right_text:
        return 0.0
    if left_text in right_text or right_text in left_text:
        return 1.0
    width = max(1, int(n))
    left_grams = {
        left_text[index:index + width]
        for index in range(max(1, len(left_text) - width + 1))
        if len(left_text[index:index + width]) == width
    }
    right_grams = {
        right_text[index:index + width]
        for index in range(max(1, len(right_text) - width + 1))
        if len(right_text[index:index + width]) == width
    }
    if not left_grams or not right_grams:
        return 0.0
    return len(left_grams.intersection(right_grams)) / max(
        1,
        min(len(left_grams), len(right_grams)),
    )


def semantic_texts_match(
    left: object,
    right: object,
    *,
    minimum_containment: float = 0.5,
    minimum_shared_bigrams: int = 2,
) -> bool:
    """Conservatively decide whether two labels identify the same work item."""
    left_text = normalize_semantic_text(left)
    right_text = normalize_semantic_text(right)
    if not left_text or not right_text:
        return False
    if left_text in right_text or right_text in left_text:
        return True
    left_grams = {
        left_text[index:index + 2]
        for index in range(max(0, len(left_text) - 1))
    }
    right_grams = {
        right_text[index:index + 2]
        for index in range(max(0, len(right_text) - 1))
    }
    if len(left_grams.intersection(right_grams)) < minimum_shared_bigrams:
        return False
    return semantic_ngram_containment(left_text, right_text) >= minimum_containment


def semantic_anchor_is_shared(
    left: object,
    right: object,
    *,
    minimum_contiguous_chars: int = 4,
) -> bool:
    """Detect a distinctive contiguous anchor inside differently worded labels."""
    left_text = normalize_semantic_text(left)
    right_text = normalize_semantic_text(right)
    if not left_text or not right_text:
        return False
    if left_text in right_text or right_text in left_text:
        return True
    previous = [0] * (len(right_text) + 1)
    longest = 0
    for left_char in left_text:
        current = [0]
        for index, right_char in enumerate(right_text, start=1):
            value = previous[index - 1] + 1 if left_char == right_char else 0
            current.append(value)
            longest = max(longest, value)
        previous = current
    return longest >= max(2, int(minimum_contiguous_chars))


_TERMINAL_ACTION_PATTERN = re.compile(
    r"取消|撤销|停止|终止|作废|废止|不再(?:单独)?(?:推进|执行|开展|制作|保留|做)|"
    r"cancel(?:led|ed|ing)?|revoke(?:d)?|withdraw(?:n)?|terminate(?:d)?|"
    r"stop(?:ped|ping)?|drop(?:ped|ping)?|no\s+longer",
    re.I,
)

_EXPLICIT_CANCELLATION_PATTERN = re.compile(
    r"取消|撤销|停止|终止|作废|废止|"
    r"cancel(?:led|ed|ing)?|revoke(?:d)?|withdraw(?:n)?|terminate(?:d)?|"
    r"stop(?:ped|ping)?|drop(?:ped|ping)?",
    re.I,
)

_CONTEXTUAL_TERMINAL_ACTION_PATTERN = re.compile(
    r"(?:先|暂时|暂且|目前)?(?:不用|不需要|别再)[^，,；;。！？!?\n]{0,8}"
    r"(?:查|做|处理|推进|执行|跟进|继续)|"
    r"(?:先|暂时|暂且)[^，,；;。！？!?\n]{0,8}(?:停|搁置)|算了|"
    r"(?:do\s+not|don't|no\s+need\s+to|stop).{0,16}"
    r"(?:check|investigate|process|proceed|continue)",
    re.I,
)


def contextual_terminal_action_is_grounded(message_text: str) -> bool:
    """Recognize an explicit stop whose target is supplied by adjacency.

    This helper proves only the terminal action, never its identity. Callers
    must independently prove that the immediately preceding context belongs to
    exactly the same persisted Goal.
    """
    text = str(message_text or "")
    return bool(
        _CONTEXTUAL_TERMINAL_ACTION_PATTERN.search(text)
        or (
            _TERMINAL_ACTION_PATTERN.search(text)
            and re.search(
                r"(?:旧|原)(?:模板|稿|版本|公告|通知|话术)|"
                r"(?:这|那)(?:版|份|个)(?:模板|稿|公告|通知)?",
                text,
                re.I,
            )
        )
    )


def terminal_action_target_is_grounded(
    target: object,
    message_text: str,
    *,
    minimum_containment: float = 0.5,
) -> bool:
    """Whether ``target`` is named in a terminal-action clause of the message.

    Runtime IDs remain authoritative for ordinary updates.  Cancellation and
    rejection are identity-sensitive and destructive, so a provider title may
    override an ID only when the user explicitly named that title in the same
    cancellation clause.
    """
    target_text = normalize_semantic_text(target)
    if not target_text:
        return False
    clauses = [
        clause.strip()
        for clause in re.split(r"[，,；;。！？!?\n]+", str(message_text or ""))
        if clause.strip() and _TERMINAL_ACTION_PATTERN.search(clause)
    ]
    return any(
        semantic_texts_match(
            target_text, clause,
            minimum_containment=minimum_containment,
            minimum_shared_bigrams=2,
        )
        or semantic_anchor_is_shared(target_text, clause)
        for clause in clauses
    )


def explicit_cancellation_target_is_grounded(
    target: object,
    message_text: str,
) -> bool:
    """Whether a named target occurs in an unambiguous cancellation clause.

    This intentionally excludes broad ``no longer`` wording: phrases such as
    "no longer an independent product; merge into acceptance" are scope
    reframes, not cancellations of the underlying work.
    """
    target_text = normalize_semantic_text(target)
    if not target_text:
        return False
    clauses = [
        clause.strip()
        for clause in re.split(r"[，,；;。！？!?\n]+", str(message_text or ""))
        if clause.strip() and _EXPLICIT_CANCELLATION_PATTERN.search(clause)
    ]
    return any(
        semantic_texts_match(
            target_text, clause,
            minimum_containment=0.5, minimum_shared_bigrams=2,
        )
        or semantic_anchor_is_shared(target_text, clause)
        for clause in clauses
    )


def scalar_is_grounded(value: object, message_text: str) -> bool:
    """Whether a provider scalar is directly supported by the current message.

    Exact normalized text is strongest.  Compound labels may also be supported
    by all of their explicit parts.  A synthesized package label is accepted only
    when at least three independent domains occur in both value and message.
    """
    normalized_value = normalize_semantic_text(value)
    normalized_message = normalize_semantic_text(message_text)
    if not normalized_value or not normalized_message:
        return False
    if normalized_value in normalized_message:
        return True

    parts = [
        normalize_semantic_text(item)
        for item in re.split(r"[+＋、，；;和与/]", str(value or ""))
        if len(normalize_semantic_text(item)) >= 2
    ]
    if len(parts) >= 2 and all(part in normalized_message for part in parts):
        return True

    value_domains = classify_work_domains(str(value or ""), profile="bundle")
    message_domains = classify_work_domains(message_text, profile="bundle")
    return bool(
        len(value_domains) >= 3
        and re.search(r"包|交付物|报告|方案", normalized_value, re.I)
        and value_domains.issubset(message_domains)
    )
