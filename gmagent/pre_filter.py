from __future__ import annotations

import re
from dataclasses import dataclass, field

from .schema import ChatMessage


TRIVIAL_PATTERNS = [
    re.compile(r"^(ok|okay|k|yes|yep|no|done|thx|thanks)$", re.I),
    re.compile(r"^(收到|好的|好|嗯|嗯嗯|可以|行|没问题|辛苦|谢谢|了解|明白|赞|哈哈|哈哈哈|hh|1)$", re.I),
]

PUNCT_OR_EMOJI_ONLY = re.compile(r"^[\s!,.?;:，。！？、~～…（）()【】\[\]{}\-_=+|/\\]+$")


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
        "agent_handoff",
        re.compile(
            r"((Agent|agent|智能体|机器人|助手).{0,16}(领|接|做|跑|执行|生成|处理|完成|产出|干活)"
            r"|((领一下|接一下|认领|派发).{0,16}(任务|活|这个))"
            r"|((交给|让|给).{0,16}(Agent|agent|智能体|机器人|助手))"
            r"|((任务|活|这个).{0,16}(Agent|agent|智能体|机器人|助手)))",
            re.I,
        ),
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
    Signal("owner", re.compile(r"(谁来|谁负责|负责|owner|assignee|assign|交给|你来|我来|他来|她来)", re.I), "high"),
    Signal(
        "task_verb",
        re.compile(
            r"(帮我|帮忙|需要|要不|请|麻烦|推进|处理|整理|输出|提交|同步|跟进|确认|review|评审|上线|发版|发布|排查|修复|实现|接入|对接|验证|测试|设计|拉齐|生成|产出|起草|核对|复核|归因)",
            re.I,
        ),
        "medium",
    ),
    Signal(
        "risk",
        re.compile(r"(风险|卡住|阻塞|blocked|blocker|依赖|等.*确认|不确定|来不及|延期|问题|故障|异常|bug|事故)", re.I),
        "high",
    ),
    Signal("change", re.compile(r"(改成|变更|调整|先别|取消|暂停|重做|换成|不要|不行|推迟|提前|delay|cancel|change)", re.I), "high"),
    Signal("approval", re.compile(r"(审批|批准|确认一下|过一下|签字|法务|财务|老板|leader|approve|approval)", re.I), "high"),
    Signal(
        "deliverable",
        re.compile(r"(方案|文档|PRD|原型|demo|报告|列表|计划|排期|接口|脚本|代码|PR|MR|版本|补丁|邮件|材料|初稿)", re.I),
        "medium",
    ),
    Signal("task_noun", re.compile(r"(任务|用例|清单|核对|对账|调研|归因|复核|草稿|说明|价盘|交付物)", re.I), "medium"),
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

    if PUNCT_OR_EMOJI_ONLY.search(text):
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

    return _skipped("no task-like signal")


def _skipped(reason: str) -> PrefilterResult:
    return PrefilterResult(False, reason, [], "none")
