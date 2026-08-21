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
    r"(领|接|做|跑|负责|承接|执行|生成|处理|完成|产出|干活|"
    r"analy[sz]e|draft|write|review|monitor|prepare|deliver|own)"
    r"|(@?[A-Za-z0-9_-]*Agent).{0,12}(请|帮我|帮忙|麻烦)?"
    r".{0,16}(整理|生成|输出|提交|检查|排查|修复|创建|处理|执行|完成|"
    r"analy[sz]e|draft|write|review|monitor|prepare|deliver|own)"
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
    hard_skip: bool = False

    def to_dict(self) -> dict[str, object]:
        return {
            "shouldAnalyze": self.should_analyze,
            "should_analyze": self.should_analyze,
            "reason": self.reason,
            "matchedSignals": self.matched_signals,
            "matched_signals": self.matched_signals,
            "priority": self.priority,
            "hardSkip": self.hard_skip,
            "hard_skip": self.hard_skip,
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
            r"(\d+(?:\.\d+)?\s*(?:%|笔|分钟|小时|天|元|万元|万|GB|MB|QPS|TPS)"
            r"|\u592a\u4f4e|\u592a\u9ad8|\u5168\u91cf|\u53ea\u76d1\u63a7|\u5148\u5168\u91cf"
            r"|\u6700\u7ec8\u53e3\u5f84|\u5b9a\u7a3f|\u8986\u76d6|\u53d6\u4ee3|\u4e0d\u518d"
            r"|预算(?:上限|最多|不超过)|最多|至少|不超过|不得超过)",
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
        "time_reference",
        re.compile(
            r"(今天|明天|后天|本周|这周|下周|周[一二三四五六日天]|"
            r"星期[一二三四五六日天]|月底|上午|下午|今晚|明早|"
            r"\d{1,2}[:：]\d{2}|\d{1,2}[./-]\d{1,2}|"
            r"today|tomorrow|this\s+week|next\s+week|"
            r"monday|tuesday|wednesday|thursday|friday|saturday|sunday)",
            re.I,
        ),
        "medium",
    ),
    Signal(
        "deadline",
        re.compile(
            r"(截止|deadline|due\s+date|EOD|COB|最晚|不晚于|到期|"
            r"(?:今天|明天|后天|本周|这周|下周|月底|"
            r"周[一二三四五六日天]|星期[一二三四五六日天]|"
            r"\d{1,2}[:：]\d{2}|\d{1,2}[./-]\d{1,2}).{0,12}"
            r"(?:前|之前|以内|完成|提交|交付|上线|发布|结束)|"
            r"(?:改到|改成|延期到|提前到|推迟到).{0,12}"
            r"(?:今天|明天|后天|本周|这周|下周|月底|"
            r"周[一二三四五六日天]|星期[一二三四五六日天]|"
            r"\d{1,2}[:：]\d{2}|\d{1,2}[./-]\d{1,2})|"
            r"\b(?:by|before|due)\s+(?:today|tomorrow|"
            r"monday|tuesday|wednesday|thursday|friday|saturday|sunday|"
            r"\d{4}-\d{1,2}-\d{1,2})\b)",
            re.I,
        ),
        "high",
    ),
    Signal(
        "owner",
        re.compile(
            r"(谁来|谁负责|谁接|谁跟|找人|安排人|需要有人|得有人|"
            r"(?:没人|没有人|无人|尚未有人|还没有人).{0,8}(?:负责|处理|跟进|认领|承接)|"
            r"负责|认领|owner|assignee|assign|交给|你来|我来|他来|她来|"
            r"我(?:能|可以|来).{0,10}(?:配|做|处理|负责|配置|发布|跟进)|"
            r"\b(?:someone|somebody)\b.{0,20}\b(?:own|handle|prepare|draft|"
            r"write|review|monitor|analy[sz]e)\b)",
            re.I,
        ),
        "high",
    ),
    Signal(
        "task_verb",
        re.compile(
            r"(帮我|帮忙|需要|要不|请|麻烦|推进|处理|整理|输出|提交|同步|跟进|确认|"
            r"review|评审|上线|发版|发布|排查|修复|实现|接入|对接|验证|测试|设计|"
            r"拉齐|生成|产出|起草|核对|复核|归因|补齐|补充|给到|看一下|查一下|"
            r"跑一下|做一下|弄一下|收集|汇总|梳理|拆一下|建一下|落地|执行|"
            r"创建|新建|发送|发给|导出|转换|转成|润色|改写|分析|看下|评估|"
            r"写|撰写|拉取|拉出来|分类|盯一下|监控|准备|完成|搞定|弄好|"
            r"\bcreate\b|\bprepare\b|\bdeliver\b|\bcomplete\b|\bimplement\b|"
            r"\banaly[sz]e\b|\bdraft\b|\bwrite\b|\breview\b|\bmonitor\b|"
            r"\bown\b|\binvestigate\b)",
            re.I,
        ),
        "medium",
    ),
    Signal(
        "implicit_work",
        re.compile(
            r"(找人|安排人|需要有人|得有人|"
            r"(?:没人|没有人|无人|尚未有人|还没有人).{0,10}"
            r"(?:负责|处理|跟进|认领|承接|配置|发布|创建|准备|补)|"
            r"(?:还没|尚未|没有).{0,12}(?:准备|完成|处理|跟进|产出)|"
            r"(?:来不及|赶不上).{0,12}(?:准备|完成|提交|交付)|"
            r"(?:盯一下|持续关注|随时同步)|"
            r"\b(?:have|need|find)\s+(?:someone|somebody)\b|"
            r"\b(?:still|not)\s+(?:ready|prepared|done)\b)",
            re.I,
        ),
        "high",
    ),
    Signal(
        "current_work_plan",
        re.compile(
            r"(?:"
            r"(?:我|我们)(?:原本|本来|原计划|准备|打算|计划|正准备).{0,28}"
            r"(?:发|发送|发布|提交|交付|上线|切换|产出|整理|通知)|"
            r"(?:我|我们)(?:刚|已经).{0,28}(?:复制|写|放|存|整理|准备).{0,18}"
            r"(?:草稿|稿件|通知|公告|模板).{0,14}(?:还没发|没发|未发|删|撤|作废)|"
            r"(?:今天|今晚|明天|明早|本周|下周|周[一二三四五六日天]|"
            r"\d{1,2}[:：]\d{2}|[一二两三四五六七八九十]{1,3}点(?:半)?)"
            r".{0,18}(?:版本|发布|上线|切换|通知|公告|报告|方案|交付)"
            r".{0,14}(?:全量|灰度|发|发布|上线|切|提交|交付|准备)"
            r")",
            re.I,
        ),
        "high",
    ),
    Signal(
        "multi_action",
        re.compile(
            r"((?:，|,|；|;|\n)\s*(?:再|然后|接着|同时|并且|并|最后|分别)"
            r"|(?:先|第一步|首先).{1,32}(?:再|然后|接着|其次|第二步|最后)"
            r"|\b(?:then|and\s+then|followed\s+by)\b"
            r"|(?:^|\n)\s*\d+[.)、]\s*.+(?:\n|；|;).*\d+[.)、]\s*)",
            re.I | re.S,
        ),
        "medium",
    ),
    Signal(
        "quoted_content",
        re.compile(r"(“[^”]{2,}”|‘[^’]{2,}’|\"[^\"]{2,}\"|'[^']{2,}')"),
        "medium",
    ),
    Signal(
        "reported_speech",
        re.compile(
            r"(转述|引用|复述|原话|刚才说|有人说|他说|她说|小\w{0,4}说|"
            r"\b(?:said|quoted|mentioned|reported)\b)",
            re.I,
        ),
        "medium",
    ),
    Signal(
        "negated_action",
        re.compile(
            r"(不是让|并非让|没让|不要|别|无需|不用|不需要|不要执行|仅供示例|"
            r"\b(?:do\s+not|don't|not\s+asking|never)\b)",
            re.I,
        ),
        "high",
    ),
    Signal(
        "hypothetical",
        re.compile(
            r"(^|[，,；;\s])(?:如果|假如|假设|倘若|万一|要是).{1,80}"
            r"(?:再|才|那么|就|可以|需要|安排|考虑)"
            r"|\b(?:if|suppose|assuming|in\s+case)\b",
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
    Signal(
        "approval",
        re.compile(
            r"(审批|批准|已批|批了|通过了|已通过|确认一下|过一下|签字|"
            r"可以做|准了|法务|财务|老板|leader|approve|approval)",
            re.I,
        ),
        "high",
    ),
    Signal(
        "decision",
        re.compile(
            r"(就这样定|这样定|那就这样|按这个|按这个口径|按(?:原|既定|当前)计划"
            r"(?:走|执行|推进|继续)|照(?:原|既定|当前)计划(?:走|执行|推进|继续)|"
            r"口径定了|确认按|确认执行|信息够了|信息齐了|规则齐了|"
            r"可以开始|可以跑|可以执行|不用等)",
            re.I,
        ),
        "high",
    ),
    Signal(
        "scope",
        re.compile(r"(范围|只看|仅看|必须|需要包含|字段|来源|公开|官网|帮助中心|新闻稿|引用|链接|unknown|不要编|验收|标准|口径)", re.I),
        "medium",
    ),
    Signal(
        "transformation_request",
        re.compile(
            r"(翻译|总结|概括|提取|解释|改写|润色|校对|OCR|"
            r"转成|转换成|转换为|转为|格式转换|压缩|解压|识别图片|"
            r"summarize|translate|rewrite|polish|proofread|convert)",
            re.I,
        ),
        "medium",
    ),
    Signal(
        "one_shot_action",
        re.compile(
            r"(创建|新建|生成|发送|发给|导出|下载|上传|查询|搜索|检索|"
            r"创建工单|建工单|开工单|create|send|export|download|upload)",
            re.I,
        ),
        "medium",
    ),
    Signal(
        "privileged_effect",
        re.compile(
            r"(开通|开放|授予|添加|移除|重置|修改|提升|降级|给).{0,16}"
            r"(权限|角色|管理员|白名单|账号|密钥|token|访问权)|"
            r"(?:请|麻烦|帮忙|给|执行|发起|安排|立即).{0,12}"
            r"(?:退款|打款|付款|转账|支付|发券|补偿|外发|群发)|"
            r"(?:退款|打款|付款|转账|支付|发券|补偿|外发|群发).{0,8}"
            r"(?:给|到|一下|操作|执行|客户|用户|账号)|"
            r"(发布到生产|"
            r"grant|permission|refund|payment)",
            re.I,
        ),
        "high",
    ),
    Signal(
        "destructive_effect",
        re.compile(
            r"(删除|清空|销毁|注销|永久移除|抹掉|不可恢复|"
            r"delete|drop|truncate|destroy|purge)",
            re.I,
        ),
        "high",
    ),
    Signal(
        "progress_update",
        re.compile(
            r"(已完成|已经完成|完成了|做完了|跑完了|已提交|已经提交|"
            r"已上线|已经上线|已生效|现在生效|生效了|已放行|卡点解了|"
            r"阻塞解了|阻塞解除|处理中|进行中|完成度|进度|执行失败|失败了|"
            r"成功了|done|completed|finished|failed|in\s+progress)",
            re.I,
        ),
        "medium",
    ),
    Signal(
        "cancel_followup",
        re.compile(
            r"(先不用|不用了|不用查|别查|别做|停止|算了|撤销|作废|"
            r"取消|暂停|cancel|stop|never\s+mind)",
            re.I,
        ),
        "high",
    ),
    Signal(
        "approval_ack",
        re.compile(
            r"^(同意|批准|确认|确认执行|确认继续|开始执行|可以执行|按这个执行|继续执行|没问题[，,]?(?:执行|做吧)?|"
            r"agree|approved?|confirmed?)$",
            re.I,
        ),
        "high",
    ),
    Signal(
        "context_reference",
        re.compile(
            r"(上面(?:的)?|前面(?:的)?|刚才(?:的)?|这个任务|那个任务|"
            r"这件事|那件事|同样|一样|照旧|"
            r"按前述|按上述|as\s+above|same\s+as)",
            re.I,
        ),
        "medium",
    ),
    Signal(
        "social_ping",
        re.compile(
            r"^(?:@\S+\s*)?(?:在吗|在不在|忙吗|有空吗|hello|hi|hey)[?？!！。.\s]*$",
            re.I,
        ),
        "medium",
    ),
    Signal(
        "deliverable",
        re.compile(
            r"(方案|文档|PRD|原型|demo|报告|列表|计划|排期|接口|脚本|代码|PR|MR|"
            r"版本|补丁|邮件|材料|初稿|摘要|表格|页面|流程|SOP|报价|结果|结论|"
            r"建议|看板|截图|录屏|软文|验收标准|名单|文案|稿件|媒体稿|白皮书|"
            r"(?:设计|开发|构建|实现|创建|新建).{0,20}(?:Agent|智能体)|"
            r"report|plan|checklist|runbook|document|script|patch|brief|"
            r"proposal|article|post|copy)",
            re.I,
        ),
        "medium",
    ),
    Signal("task_noun", re.compile(r"(任务|需求|用例|清单|核对|对账|调研|归因|复核|草稿|说明|价盘|交付物|问题|事故|风险|结论|字段|来源|引用|竞品|价格|客户|优惠券|发票|订单)", re.I), "medium"),
    Signal(
        "service_request",
        re.compile(
            r"(翻译|总结|概括|提取|解释|计算|换算|查询|搜索|检索|告诉我|提醒|润色|改写|"
            r"查一下|看一下|帮我查|帮忙查|"
            r"怎么|为什么|多少|哪(?:个|些|里|一步)?|谁|何时|几点|几号|"
            r"星期几|周几|怎么样|怎么办|是什么|什么意思|什么状态|"
            r"how|why|what|when|where|who|summarize|translate|explain)",
            re.I,
        ),
        "medium",
    ),
    Signal(
        "service_context",
        re.compile(
            r"(租户|tenant|报错码|错误码|request\s*id|requestId|请求ID|"
            r"账号|接口名|实例ID|工单号)",
            re.I,
        ),
        "medium",
    ),
    Signal(
        "english_request",
        re.compile(
            r"\b(please|could\s+you|can\s+you|would\s+you|summarize|translate|"
            r"explain|create|check|investigate|remind|delete|refund|grant|"
            r"export|update|cancel|approve|review|analy[sz]e|draft|write|"
            r"prepare|monitor|deliver|own)\b",
            re.I,
        ),
        "medium",
    ),
    Signal("question", re.compile(r"(吗|么|\?|？|能不能|可否|要不要|是不是|是否)"), "medium"),
]


def prefilter_message(message: ChatMessage, min_length: int = 2) -> PrefilterResult:
    text = (message.text or "").strip()
    metadata = message.metadata if isinstance(message.metadata, dict) else {}
    has_attachments = bool(metadata.get("attachments"))
    has_conversation_link = bool(
        message.reply_to_message_id
        or message.thread_id
    )
    is_agent_message = message.author_type in {"agent", "system"}

    if not text and not has_attachments:
        return _skipped("empty message")

    if (
        len(text) <= min_length
        and any(pattern.search(text) for pattern in TRIVIAL_PATTERNS)
        and not has_conversation_link
        and not is_agent_message
    ):
        return _skipped("short acknowledgement")

    if (
        len(text) <= 12
        and any(pattern.search(text) for pattern in TRIVIAL_PATTERNS)
        and not has_conversation_link
        and not is_agent_message
    ):
        return _skipped("trivial acknowledgement")

    if (
        _is_punctuation_or_emoji_only(text)
        and not has_conversation_link
        and not is_agent_message
        and not has_attachments
    ):
        return _skipped("punctuation only")

    matched = [signal.key for signal in SIGNALS if signal.pattern.search(text)]
    if has_attachments:
        matched.append("attachment")
    if message.reply_to_message_id:
        matched.append("reply_context")
    if message.thread_id:
        matched.append("thread_context")
    if is_agent_message:
        matched.append("agent_message")
    if any(
        str(value).strip().casefold() in {"gm", "gmagent", "gm-agent"}
        for value in message.mentions
    ) or re.search(r"@(?:GM|GMAgent|GM-Agent)\b", text, re.I):
        matched.append("gm_mention")
    matched = list(dict.fromkeys(matched))
    if matched:
        priority = (
            "high"
            if (
                any(
                    signal.priority == "high"
                    for signal in SIGNALS
                    if signal.key in matched
                )
                or any(
                    key in matched
                    for key in (
                        "reply_context",
                        "thread_context",
                        "agent_message",
                    )
                )
            )
            else "medium"
        )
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

    return _skipped("no task-like signal", hard_skip=False)


def has_explicit_agent_handoff(text: str | None) -> bool:
    """Return whether the text explicitly delegates work to an Agent.

    Generic capability or capacity statements such as ``系统能处理请求`` and
    ``仓库只能处理 900 单`` are deliberately excluded.
    """
    return bool(AGENT_HANDOFF_PATTERN.search((text or "").strip()))


def _skipped(reason: str, *, hard_skip: bool = True) -> PrefilterResult:
    return PrefilterResult(False, reason, [], "none", hard_skip)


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
