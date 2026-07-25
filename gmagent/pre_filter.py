from __future__ import annotations

import re
from dataclasses import dataclass, field

from .schema import ChatMessage


TRIVIAL_PATTERNS = [
    re.compile(r"^(ok|okay|k|yes|yep|no|done|thx|thanks)$", re.I),
    re.compile(r"^(收到|好的|好|嗯|嗯嗯|可以|行|没问题|辛苦|谢谢|了解|明白|赞|哈哈|哈哈哈|hh|1)$", re.I),
]

PUNCT_OR_EMOJI_ONLY = re.compile(r"^[\s!,.?;:，。！？、~～…（）()【】\[\]{}\-_=+|/\\]+$")
CONTENT_CHAR = re.compile(r"[A-Za-z0-9\u4e00-\u9fff]")
CHINESE_CHAR = re.compile(r"[\u4e00-\u9fff]")

AGENT_HANDOFF_PATTERN = re.compile(
    r"((Agent|agent|智能体|机器人|助手).{0,16}"
    r"(领|接|做|跑|负责|承接|执行|生成|处理|完成|产出|干活)"
    r"|((领一下|接一下|认领|派发).{0,16}(任务|活|这个))"
    r"|((派|派给|指派).{0,16}(Agent|agent|智能体|机器人|助手))"
    r"|((交给|让|给).{0,16}(Agent|agent|智能体|机器人|助手))"
    r"|((由|指定|安排).{0,16}[A-Za-z0-9_-]*Agent.{0,8}"
    r"(负责|承接|执行|处理|完成)?)"
    r"|((任务|活|这个).{0,16}(Agent|agent|智能体|机器人|助手)))",
    re.I,
)


@dataclass(frozen=True)
class Signal:
    key: str
    pattern: re.Pattern[str]
    priority: str


@dataclass
class PrefilterResult:
    should_analyze: bool
    reason: str
    matched_signals: list[str] = field(default_factory=list)
    priority: str = "none"

    def to_dict(self) -> dict[str, object]:
        return {
            "shouldAnalyze": self.should_analyze,
            "should_analyze": self.should_analyze,
            "reason": self.reason,
            "matchedSignals": self.matched_signals,
            "matched_signals": self.matched_signals,
            "priority": self.priority,
        }


SIGNALS = [
    Signal("mention", re.compile(r"@\S+"), "high"),
    Signal(
        "safety_threat",
        re.compile(
            r"((杀|弄死|打死|废了|砍|揍).{0,6}(你|他|她|人)"
            r"|(你|他|她).{0,8}(等着|走着瞧|别想.{0,6}离开)"
            r"|(线下堵|天台见|现实里.{0,6}(收拾|解决)))",
            re.I,
        ),
        "high",
    ),
    Signal(
        "numeric_policy",
        re.compile(
            r"(\d+(?:\.\d+)?\s*(?:%|\u7b14|\u5206\u949f|\u5c0f\u65f6|\u5929)"
            r"|\u592a\u4f4e|\u592a\u9ad8|\u5168\u91cf|\u53ea\u76d1\u63a7|\u5148\u5168\u91cf"
            r"|\u6700\u7ec8\u53e3\u5f84|\u5b9a\u7a3f|\u8986\u76d6|\u53d6\u4ee3|\u4e0d\u518d)",
            re.I,
        ),
        "high",
    ),
    Signal(
        "agent_handoff",
        AGENT_HANDOFF_PATTERN,
        "high",
    ),
    Signal(
        "deadline",
        re.compile(
            r"(今天|明天|后天|本周|这周|下周|周[一二三四五六日天]|星期[一二三四五六日天]|月底|上午|下午|今晚|明早|截止|deadline|EOD|COB|\d{1,2}[:：]\d{2}|\d{1,2}[./-]\d{1,2})",
            re.I,
        ),
        "high",
    ),
    Signal("owner", re.compile(r"(谁来|谁负责|谁接|谁跟|负责|认领|owner|assignee|assign|交给|你来|我来|他来|她来)", re.I), "high"),
    Signal(
        "task_verb",
        re.compile(
            r"(帮我|帮忙|需要|要不|请|麻烦|推进|处理|整理|输出|提交|同步|跟进|确认|review|评审|上线|发版|发布|排查|修复|实现|接入|对接|验证|测试|设计|拉齐|生成|产出|起草|核对|复核|归因|补齐|补充|给到|看一下|查一下|跑一下|做一下|弄一下|收集|汇总|梳理|拆一下|建一下|落地|执行)",
            re.I,
        ),
        "medium",
    ),
    Signal(
        "risk",
        re.compile(
            r"(风险|卡住|卡在|卡着|受阻|阻塞|blocked|blocker|依赖|依赖未满足|"
            r"等.*确认|等待审批|待审批|白名单|未批准|没批|未开通|不能连|无法连接|"
            r"前置条件|不确定|来不及|延期|延迟|问题|故障|异常|bug|事故)",
            re.I,
        ),
        "high",
    ),
    Signal("change", re.compile(r"(改成|变更|调整|先别|取消|暂停|重做|换成|不要|不行|推迟|提前|delay|cancel|change)", re.I), "high"),
    Signal("approval", re.compile(r"(审批|批准|确认一下|过一下|签字|法务|财务|老板|leader|approve|approval)", re.I), "high"),
    Signal(
        "decision",
        re.compile(r"(就这样定|这样定|那就这样|按这个|按这个口径|口径定了|确认按|信息够了|信息齐了|规则齐了|可以开始|可以跑|可以执行|不用等)", re.I),
        "high",
    ),
    Signal(
        "scope",
        re.compile(r"(范围|只看|仅看|必须|需要包含|字段|来源|公开|官网|帮助中心|新闻稿|引用|链接|unknown|不要编|验收|标准|口径)", re.I),
        "medium",
    ),
    Signal(
        "deliverable",
        re.compile(r"(方案|文档|PRD|原型|demo|报告|列表|计划|排期|接口|脚本|代码|PR|MR|版本|补丁|邮件|材料|初稿|摘要|表格|页面|流程|SOP|报价|结果|结论|建议|看板|截图|录屏|验收标准)", re.I),
        "medium",
    ),
    Signal("task_noun", re.compile(r"(任务|需求|用例|清单|核对|对账|调研|归因|复核|草稿|说明|价盘|交付物|问题|事故|风险|结论|字段|来源|引用|竞品|价格|客户|优惠券|发票|订单)", re.I), "medium"),
    Signal("question", re.compile(r"(吗|么|\?|？|能不能|可否|要不要|是不是|是否)"), "medium"),
]


def prefilter_message(message: ChatMessage, min_length: int = 2) -> PrefilterResult:
    text = (message.text or "").strip()

    if not text:
        return _skipped("empty message")

    if len(text) <= min_length and any(pattern.search(text) for pattern in TRIVIAL_PATTERNS):
        return _skipped("short acknowledgement")

    if len(text) <= 12 and any(pattern.search(text) for pattern in TRIVIAL_PATTERNS):
        return _skipped("trivial acknowledgement")

    if _is_punctuation_or_emoji_only(text):
        return _skipped("punctuation only")

    matched = [signal.key for signal in SIGNALS if signal.pattern.search(text)]
    if matched:
        priority = "high" if any(signal.priority == "high" for signal in SIGNALS if signal.key in matched) else "medium"
        return PrefilterResult(
            should_analyze=True,
            reason=f"matched signals: {', '.join(matched)}",
            matched_signals=matched,
            priority=priority,
        )

    if len(text) >= 48:
        return PrefilterResult(
            should_analyze=True,
            reason="long message fallback",
            matched_signals=["long_message"],
            priority="low",
        )

    if CHINESE_CHAR.search(text) and len(text) >= 18 and _looks_like_chinese_work_context(text):
        return PrefilterResult(
            should_analyze=True,
            reason="chinese work-context fallback",
            matched_signals=["chinese_work_context"],
            priority="low",
        )

    return _skipped("no task-like signal")


def has_explicit_agent_handoff(text: str | None) -> bool:
    """Return whether the text explicitly delegates work to an Agent.

    Generic capability or capacity statements such as ``系统能处理请求`` and
    ``仓库只能处理 900 单`` are deliberately excluded.
    """
    return bool(AGENT_HANDOFF_PATTERN.search((text or "").strip()))


def _skipped(reason: str) -> PrefilterResult:
    return PrefilterResult(False, reason, [], "none")


def _is_punctuation_or_emoji_only(text: str) -> bool:
    if CONTENT_CHAR.search(text):
        return False
    return bool(PUNCT_OR_EMOJI_ONLY.fullmatch(text)) or not any(char.isalnum() for char in text)


def _looks_like_chinese_work_context(text: str) -> bool:
    return bool(
        re.search(
            r"(明天|今天|本周|周[一二三四五六日天]|范围|字段|来源|链接|表格|报告|报表|"
            r"方案|用例|调研|测试|上线|客户|价格|页面|接口|数据|确认|复核|整理|输出|"
            r"审批|法务|安全组|白名单|依赖|阻塞|无法|不能|未开通)",
            text,
        )
    )
