from __future__ import annotations

import re


def is_natural_task_execution_commitment(text: str) -> bool:
    """Recognize a business execution commitment without requiring a GM-specific command."""
    normalized = str(text or "").strip()
    if not normalized:
        return False

    tentative = bool(re.search(
        r"(建议|要不|是否|能否|可以吗|行不行|先讨论|先看看|可以考虑|"
        r"待确认|还没定|尚未确定|之后再定)",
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
        r"(?:就)?按(?:这个|这些|上述|当前|此|新的|该).{0,20}"
        r"(?:推进|执行|落地|交付|开始|准备)|"
        r"(?:开始|直接|立即|现在开始).{0,12}(?:推进|执行|落地|准备)|"
        r"(?:可以|现在可以).{0,8}(?:开始|执行|推进)",
        normalized,
    ))
    confirmed_scope = bool(re.search(
        r"(目标|范围|边界|口径|验收|约束|条件|输入|方案|交付)"
        r".{0,32}(确认无误|已经确定|已确定|确认了|都定了|已定|齐了|不变|没有问题)",
        normalized,
    ))
    execution_or_delivery = bool(re.search(
        r"(推进|执行|落地|开始|准备好|交付|完成|产出|给我|提交)",
        normalized,
    ))
    deadline_delivery = bool(
        re.search(
            r"(今天|明天|今晚|明早|本周|这周|下周|周[一二三四五六日天]|"
            r"\d{1,2}[月/-]\d{1,2}日?|\d{1,2}[:：]\d{2})"
            r".{0,24}(前|之前|截止|内)",
            normalized,
        )
        and re.search(r"(给我|交付|完成|产出|提交|准备好|拿到|需要)", normalized)
    )
    return bool(
        direct_execution
        or (confirmed_scope and execution_or_delivery)
        or deadline_delivery
    )


def message_defines_execution_topology(text: str) -> bool:
    """Return True when the user supplied ordering, dependencies, or explicit subtask structure."""
    normalized = str(text or "").strip()
    if not normalized:
        return False
    if re.search(r"(?:→|->|=>)", normalized):
        return True
    if re.search(r"先.{2,100}(?:再|然后|之后).{2,100}", normalized):
        return True
    if re.search(
        r"(并行|串行|依赖|前置|后置|等待.{0,30}(?:完成|通过)后|"
        r"完成后再|通过后再).{0,80}",
        normalized,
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
