from __future__ import annotations

import re


_GOAL_MUTATION_TEXT = re.compile(
    r"(改成|改为|换成|改用|取消|停止|确认|批准|执行|开始|重试|再试|"
    r"重新执行|重新开始)",
    re.I,
)

_GOAL_INQUIRY_PATTERNS: tuple[tuple[str, str], ...] = (
    (
        "failure_reason",
        r"(?:失败|报错|未成功|没成功|不能|无法|没能|卡住|卡在|"
        r"未生成|没生成).{0,12}(?:原因|为什么|为何)|"
        r"(?:为什么|为何|怎么会).{0,18}(?:失败|报错|未成功|没成功|"
        r"不能|无法|没能|卡住|卡在|未生成|没生成)|失败原因|报错原因",
    ),
    (
        "missing_requirements",
        r"(缺什么|缺少什么|还差什么|需要补充|需要提供|前置条件)",
    ),
    (
        "required_capabilities",
        r"(需要什么.{0,8}(能力|Agent|agent|智能体)|"
        r"什么样.{0,8}(Agent|agent|智能体)|哪些能力)",
    ),
    (
        "candidate_agents",
        r"(谁能做|谁可以|谁来(?:做|负责|承接|处理)|哪个.{0,8}(Agent|agent|智能体)|"
        r"哪些.{0,8}(Agent|agent|智能体)|谁合适)",
    ),
    (
        "next_steps",
        r"(下一步|接下来|怎么办|怎么处理|如何解决|如何继续)",
    ),
    (
        "current_status",
        r"(现在.{0,6}(怎样|怎么样|状态|到哪|进度)|"
        r"目前.{0,6}(怎样|怎么样|状态|到哪|进度)|到哪一步)",
    ),
    (
        "assignment_explanation",
        r"(为什么.{0,12}(选|分配|交给)|为何.{0,12}(选|分配|交给))",
    ),
    (
        "owner_summary",
        r"(负责人|责任人|owner|谁负责)",
    ),
    (
        "decision_and_conflicts",
        r"(决策点|待确认|谁拍板|冲突|卡点|阻塞)",
    ),
    (
        "executability",
        r"(可执行|能否执行|是否可执行|执行条件)",
    ),
)

_GOAL_INQUIRY_UTTERANCE = re.compile(
    r"(为什么|为何|失败原因|怎么会.{0,8}(失败|报错)|"
    r"缺什么|缺少什么|还差什么|需要补充什么|需要提供什么|"
    r"需要什么.{0,8}(能力|Agent|agent|智能体)|"
    r"什么样.{0,8}(Agent|agent|智能体)|哪些能力|谁能做|谁可以|"
    r"谁来(?:做|负责|承接|处理)|"
    r"哪个.{0,8}(Agent|agent|智能体)|谁合适|下一步|接下来|怎么办|"
    r"现在.{0,6}(怎样|怎么样|状态|到哪|进度)|"
    r"目前.{0,6}(怎样|怎么样|状态|到哪|进度)|到哪一步|"
    r"(?:总结|汇总|同步|梳理|判断|说明|指出).{0,36}"
    r"(?:负责人|责任人|owner|决策点|待确认|冲突|卡点|可执行|执行条件))",
    re.I,
)

_TRACKED_WORK = (
    r"(?:当前|现在|目前|这个|该|上述|前面|刚才|已有)?\s*"
    r"(?:任务|事项|工作|goal|runbook|执行图|任务图|计划|方案|需求)"
)
_WORK_STATE_FIELDS = (
    r"(?:状态|进度|阶段|到哪|可执行|能否执行|是否可执行|缺(?:少|失|什么)?|"
    r"owner|负责人|责任人|验收标准|决策点|待确认|卡点|阻塞|冲突|"
    r"失败原因|问题|下一步)"
)
_WORK_STATE_READ_VERBS = r"(?:总结|汇总|同步|梳理|判断|说明|指出|告诉|看下|看看|查询)"
_COORDINATION_STATE_FIELDS = (
    r"(?:当前)?(?:owner|负责人|责任人|决策点|待确认(?:的问题|事项)?|"
    r"缺失项|卡点|回滚条件冲突|验收标准)"
)

_EXPLICIT_WORK_REQUEST = re.compile(
    r"(?:^|[，,；;。！？!?\s])(?:请|麻烦|劳烦|拜托|帮我|帮忙|替我|给我)"
    r".{0,48}(?:查|查询|核验|分析|评估|总结|汇总|整理|生成|输出|制作|"
    r"撰写|设计|形成|开通|搭建|建立|排查|处理|执行|创建|完成|交付|"
    r"跟进|看(?:一下|看)?)|"
    r"(?:查一下|帮忙看|帮我看|分析一下|评估一下|总结一下|整理一份|"
    r"生成一份|输出一份|做一份|创建一个|处理一下)",
    re.I,
)

_EXPLICIT_OWNERSHIP_REQUEST = re.compile(
    r"(?:谁|哪位).{0,12}(?:来|能|可以|适合|负责|承接|处理|帮忙|一起)|"
    r"(?:有没有|有无).{0,12}(?:人|同学|Agent|agent|智能体).{0,12}"
    r"(?:能|可以|负责|承接|处理|帮忙|一起)|"
    r"(?:需要|想找).{0,12}(?:人|同学|Agent|agent|智能体).{0,12}"
    r"(?:负责|承接|协作|评估|处理)",
    re.I,
)


def goal_inquiry_query_types(text: str) -> list[str]:
    normalized = str(text or "").strip()
    if not normalized:
        return []
    return [
        query_type
        for query_type, pattern in _GOAL_INQUIRY_PATTERNS
        if re.search(pattern, normalized, re.I)
    ]


def is_goal_inquiry_text(text: str) -> bool:
    """Recognize a read-only meta-question about already tracked work."""
    normalized = str(text or "").strip()
    return bool(
        normalized
        and not _GOAL_MUTATION_TEXT.search(normalized)
        and _GOAL_INQUIRY_UTTERANCE.search(normalized)
    )


def is_internal_work_state_inquiry_text(text: str) -> bool:
    """Recognize control-plane reads about work already tracked by GM.

    This intentionally excludes generic external diagnostics such as
    ``为什么支付接口失败``.  The utterance must either name tracked work plus
    one of its state fields, or explicitly ask to read coordination fields.
    """
    normalized = str(text or "").strip()
    # Do not reuse the broad mutation exclusion here: coordination reads often
    # contain noun phrases such as ``待确认事项`` or ``必须确认的问题``.  The Goal
    # layer separately rejects actual cancel/confirm/resolve operations.
    if not normalized:
        return False
    if re.search(
        rf"{_TRACKED_WORK}.{{0,28}}{_WORK_STATE_FIELDS}|"
        rf"{_WORK_STATE_FIELDS}.{{0,24}}{_TRACKED_WORK}",
        normalized,
        re.I,
    ):
        return True
    return bool(re.search(
        rf"{_WORK_STATE_READ_VERBS}.{{0,36}}{_COORDINATION_STATE_FIELDS}|"
        rf"{_COORDINATION_STATE_FIELDS}.{{0,36}}{_WORK_STATE_READ_VERBS}",
        normalized,
        re.I,
    ))


def is_explicit_work_request_text(text: str) -> bool:
    """Return whether the utterance directly asks somebody to do concrete work.

    Aspirational statements such as ``想看一份报告`` intentionally do not
    match.  In a group chat they are useful task evidence, but they are not by
    themselves an obligation for GM to interrupt the ongoing conversation.
    """

    normalized = str(text or "").strip()
    return bool(normalized and _EXPLICIT_WORK_REQUEST.search(normalized))


def is_explicit_ownership_request_text(text: str) -> bool:
    """Return whether the group explicitly asks who can take the work."""

    normalized = str(text or "").strip()
    if not normalized or re.search(r"(吃饭|奶茶|咖啡|拼车|团购|电影|游戏)", normalized):
        return False
    return bool(_EXPLICIT_OWNERSHIP_REQUEST.search(normalized))
