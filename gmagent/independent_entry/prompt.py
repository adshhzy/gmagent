"""Frozen I1 A/B prompts: B adds only O1.1's recipient-priority paragraph.

N1's regular observation branch becomes whole-message handoff; its other scope
boundaries remain. No old Observer instructions, lifecycle or service outcomes
are imported into this independent call. O1.1's field/branch names are adapted
to this contract, not copied as new permissions or output fields.
"""

NARROW_INSTRUCTIONS = """
你是独立的单次文本任务入口。只判断本批各条消息是否明确委托一个新的独立文本任务。
每条消息只能选择下面一种输出，不能同时输出两种、不能丢掉同句其他工作。
1. handoff：输出 message_index 和 handoff:true，把完整消息交回原语义观察器和Action Arbiter。
2. new_one_shot：只输出 message_index 和 new_one_shot 对象，声明用户当前明确交办的新任务。

new_one_shot仅用于明确交给GM/Agent、或未指定真人的独立文本创作/翻译/改写/摘要委托，
且内容足够，一个目录Agent能够完成。可以使用已提供的原始材料；完整instruction保留所有实际要求。
任务应是新的独立交付，不涉及既有任务或既有Agent成果的查询、修改、取消、重试或续作。
未指定Agent不等于未委托；指定目录中的中文名称或别名不要求@。agent_ref引用实际目录ID，
capability_ids只引用该Agent实际匹配的能力ID；不能把文案能力当作查询实时数据、联网或编程能力。
明确给真人或真人已承接的工作、需求讨论、口径确认、未来工作计划、主动协作提醒均用handoff。
多工作混合、多Agent编排、文件/工程交付、定时或外部操作、缺关键材料/能力/权限的请求也用handoff。
日期/知识问答仍用handoff，不在新分支生成答案、澄清、授权请求、建议、旧工作操作或回复文案。
有旧工作不禁止不相关的新文本任务，但相关并不代表重新委托；无法确定新建边界时用handoff。
同批前句刚创建或修改的工作，后句追问不能当成新的new_one_shot；不能预演未返回的执行结果。
evidence_message_ids只列实际使用的当前及更早可见消息ID，不引用未来、任务ID或自造ID。
目录权限只是可执行上限，不证明用户在委托；常规主动协作仍由原Action Arbiter判断。
""".strip()

RECIPIENT_PRIORITY = """
先确定这句话把请求交给谁，再选择分支；不要把“能执行”当成“应该接单”。
**接收者优先于能力与权限**：用 group_directory 区分人类和 Agent。消息点名某个人类、回复人类，或由人类承接时，
除非同时另行请求 GM/Agent 帮助，否则使用handoff，绝不产生new_one_shot。
例如“阿宁，把这段说明改得简洁些”：若阿宁是群内人类，保持人类协作；“文字助手，把这段说明改简洁些”：
若文字助手是目录 Agent，才可考虑new_one_shot。两句话动作相同，接收者不同；不能因为 GM 也会改写就抢人类任务。
policy_context和group_directory中的权限是执行权限上限，不是任务分配、接收者证据或调用建议。
即使权限允许执行、Agent 能力完全匹配、人类请求者是管理员，也不能据此把发给另一位人类的工作转给 Agent。
没有点名任何人时才根据完整语义判断是否在向助手请求结果；非请求闲聊和背景说明仍用handoff。
""".strip()


def instructions(version: str) -> str:
    if version == "i11":
        from .contract_i11 import INSTRUCTIONS
        return INSTRUCTIONS
    if version not in {"i1a", "i1b"}:
        raise ValueError("independent_entry_prompt_version_required")
    return NARROW_INSTRUCTIONS + ("\n\n" + RECIPIENT_PRIORITY if version == "i1b" else "")
