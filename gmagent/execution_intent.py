from __future__ import annotations

import re


def has_explicit_execution_start_signal(text: str) -> bool:
    """Recognize an instruction that settles discussion and starts execution.

    A deadline or a requested deliverable alone can describe a task, but it does
    not necessarily authorize GM to take over an already active human workflow.
    This narrower signal is used by the dispatch policy for that distinction.
    """
    normalized = str(text or "").strip()
    if not normalized:
        return False

    tentative = bool(re.search(
        r"(建议|要不|可以吗|行不行|先讨论|先看看|可以考虑|"
        r"待确认|还没定|尚未确定|之后再定)|"
        r"(?:是否|能否)[^，,；;。\n]{0,24}"
        r"(?:开始|推进|执行|落地|交付|派发|创建任务)",
        normalized,
    ))
    deferred = bool(re.search(
        r"(先不|暂不|不要|停止|取消).{0,16}(推进|执行|开始|落地|交付)|"
        r"(等|待).{0,16}(确认|审批|授权|决定).{0,12}(后|通过后)?再"
        r".{0,12}(推进|执行|开始|落地|交付)",
        normalized,
    ))
    if tentative or deferred:
        return False

    direct_execution = bool(re.search(
        r"(?:就这么办|就按这个办)(?:[：:，,。]|$)|"
        r"按(?:这|此)版(?:走|执行|推进)|"
        r"(?:就)?按(?:这个|这些|上述|当前|此|新的|该|刚才(?:这些)?|前面(?:这些)?)"
        r".{0,24}(?:推进|执行|落地|交付|开始|准备|往下做|做下去)|"
        r"(?:确认)?(?:严格)?按(?:照)?(?:上面|前面|既定|最终|当前|该)?"
        r".{0,16}(?:方案|计划|顺序|步骤|依赖(?:关系)?|拓扑|安排|要求|约束)"
        r".{0,16}(?:推进|执行|落地|交付|开始|往下做)|"
        r"(?:确认)?(?:严格)?按(?:照)?(?:依赖(?:关系)?|顺序|步骤|拓扑)"
        r".{0,12}(?:推进|执行|落地|开始)|"
        r"(?:开始|直接|立即|现在(?:就)?开始).{0,12}(?:做|推进|执行|落地|准备)|"
        r"现在就.{0,8}(?:做|推进|执行|落地|开始)|"
        r"(?:可以|现在可以).{0,8}(?:开始|执行|推进)|"
        r"(?:按|照)(?:原|既定|当前)计划(?:走|执行|推进|继续)|"
        r"(?:帮我|请|麻烦)?(?:把|将).{1,32}(?:会议|周会|例会|评审会|复盘)"
        r".{0,12}(?:挪到|改到|调整到|改成|安排到|约到|取消)",
        normalized,
    ))
    confirmed_scope = bool(re.search(
        r"(目标|范围|边界|口径|验收|约束|条件|输入|信息|材料|方案|交付)"
        r".{0,32}(确认无误|已经确定|已确定|确认了|都定了|已定|齐了|不变|没有问题)",
        normalized,
    ))
    execution_or_delivery = bool(re.search(
        r"(推进|执行|落地|开始|准备好|交付|完成|产出|给我|提交|收齐|收成|汇总成|整理成)",
        normalized,
    ))
    convergence_instruction = bool(re.search(
        r"(?:目标|范围|边界|口径|验收|约束|条件|输入|信息|材料|方案|交付)"
        r".{0,16}(?:就按|按)(?:这些|这个|上述|当前|前面|刚才)"
        r"(?:.{0,24}(?:推进|执行|落地|开始|往下做))?",
        normalized,
    ))
    return bool(
        direct_execution
        or convergence_instruction
        or (confirmed_scope and execution_or_delivery)
    )


def is_natural_task_execution_commitment(text: str) -> bool:
    """Recognize a business execution commitment without requiring a GM-specific command."""
    normalized = str(text or "").strip()
    if not normalized:
        return False

    explicit_start = has_explicit_execution_start_signal(normalized)
    deadline_delivery = bool(
        re.search(
            r"(今天|明天|今晚|明早|本周|这周|下周|周[一二三四五六日天]|"
            r"\d{1,2}[月/-]\d{1,2}日?|\d{1,2}[:：]\d{2}|"
            r"[一二两三四五六七八九十]{1,3}点(?:半|[一二三四五六七八九十]{1,3}分)?)"
            r".{0,24}(前|之前|截止|内)",
            normalized,
        )
        and re.search(
            r"(给(?:我|我们|[A-Za-z0-9_\-\u4e00-\u9fff]{1,12})|我要|交付|完成|产出|提交|准备好|拿到|需要|收齐|"
            r"回传|发回|发我|交回|收成|汇总成|整理成)",
            normalized,
        )
    )
    return bool(explicit_start or deadline_delivery)


def message_defines_execution_topology(text: str) -> bool:
    """Return True when the user supplied ordering, dependencies, or explicit subtask structure."""
    normalized = str(text or "").strip()
    if not normalized:
        return False
    if re.search(r"(?:→|->|=>)", normalized):
        return True
    if re.search(
        r"按.{0,10}(?:顺序|依赖(?:关系)?|步骤|拓扑).{0,10}(?:执行|推进|开始)|"
        r"先.{1,120}(?:完成|通过)后.{1,120}最后|"
        r"(?:完成|通过)后\s*[A-Za-z0-9_-]*Agent\b",
        normalized,
        re.I,
    ):
        return True
    generic_sequence = re.search(r"先.{2,100}(?:再|然后|之后).{2,100}", normalized)
    coordination_bypass = re.search(
        r"先.{1,60}(?:，|,|；|;).{0,20}(?:不用|不要|无需)"
        r".{0,16}(?:等|再|重新).{0,24}(?:开会|讨论|确认|评审|对一遍)",
        normalized,
    )
    if generic_sequence and not coordination_bypass:
        return True
    if re.search(
        r"(并行|串行|依赖|前置|后置|等待.{0,30}(?:完成|通过)后|"
        r"完成后再|通过后再|(?:完成|通过)后.{0,40}"
        r"(?:Agent|agent|智能体|审查|验证|汇总|执行|开始|发送)).{0,80}",
        normalized,
        re.I,
    ):
        return True
    if len(re.findall(
        r"(?:步骤|阶段|子任务|第)\s*[一二三四五六七八九十\d]+",
        normalized,
        re.I,
    )) >= 2:
        return True
    return bool(re.search(
        r"(?:拆成|拆为|分成|分为).{0,100}(?:、|；|;).{1,100}",
        normalized,
    ))
