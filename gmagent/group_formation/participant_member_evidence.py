"""Shared source vocabulary for validation and non-executable reminders.

These predicates do not propose edits or resolve people. The model's operation
remains unchanged; source checks can only permit validation or reject it.
"""
from __future__ import annotations

import re

from .participant_names import mask_name_values


MEMBER_REMOVE_VERBS = r"去掉|移除|删除|删掉|踢出|排除|去除|剔除"
MEMBER_OBJECT_VERBS = r"拉上|拉|加上|加入|加进来|加进群|邀请|带上|加|" + MEMBER_REMOVE_VERBS


def removal_denied(text):
    """A polite 能不能 request is not the negative 不能 instruction."""
    text = re.sub(r"^(?:(?:请|麻烦|帮我|帮忙)\s*)*(?:能不能|可不可以)", "", text)
    return bool(re.search(
        r"(?:不要|不用|不必|无需|不能|不可|别|勿|不)"
        r"(?:再|继续|给我|帮我|为我|替我|去|要)*"
        r"(?:(?:从|在)(?:当前|这个|这份|本次|候选|成员|人员|的)*(?:名单|方案|群)(?:中|里|内)?)?"
        r"(?:(?:把|将)[^，,；;。！？!?\n]{1,60}?)?"
        rf"(?:{MEMBER_REMOVE_VERBS})", text))


def member_data_or_fact(text):
    """Literal field values and completed-action checks are not member edits."""
    text = mask_name_values(text)
    frame = re.sub(r'[“「"]([^”」"]+)[”」"]', "[literal reference]", text)
    if re.search(r"(?:群的用途|群用途|用途|建群目的|目的)(?:也|先|就|主要)?"
                 r"(?:改为|改成|换成|设为|设置为|还是|仍是|是|为|[：:])", frame):
        return True
    if re.search(r"(?:了(?:吗|么|没|没有|吧)|过(?:吗|么|没|没有)|对吧|对不对)[?？。！! ]*$", text):
        return True
    return bool(re.fullmatch(r"(?:我)?(?:只是说说|随口说说)(?:而已)?[^，,；;。！？!?\n]*", text))
