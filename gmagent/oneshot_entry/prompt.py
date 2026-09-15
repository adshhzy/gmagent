"""One additional task declaration, with the original observer role scoped intact."""

REFERENCE_CONTRACT = """
context_links 是在册业务对象的关联，不是普通聊天的回复关系。
只引用本次输入和 Schema 允许的对象类型及精确 ID；session_execution 仅指输入中实际登记的 Agent 执行实例，不能拿人类聊天消息 ID 代替。
若没有合法在册对象，context_links 输出 []，不能填 candidate:null、消息 ID 或自造 ID。
多个真实候选仍按原协议保留合法的 asks_about，不猜选，也不因歧义清空关联。
仍完整识别当前话语；新任务按任务协议声明，不能为了给闲聊填写关联而捏造任务。
""".strip()

ENTRY_INSTRUCTIONS = """
本次仅给原语义观察器增加一种输出：new_one_shot（新的独立单次文本任务委托）。
每条消息只能选择下面一种输出，不能同时输出两种、不能丢掉同句其他工作。
1. regular：严格按下方原版规则输出原观察对象，不新增分支标记或字段。
2. new_one_shot：只输出 message_index 和 new_one_shot 对象，声明用户当前明确交办的新任务。

new_one_shot仅用于明确交给GM/Agent、或未指定真人的独立文本创作/翻译/改写/摘要委托，
且内容足够，一个目录Agent能够完成。可以使用已提供的原始材料；完整instruction保留所有实际要求。
任务应是新的独立交付，不涉及既有任务或既有Agent成果的查询、修改、取消、重试或续作。
未指定Agent不等于未委托；指定目录中的中文名称或别名不要求@。agent_ref引用实际目录ID，
capability_ids只引用该Agent实际匹配的能力ID；不能把文案能力当作查询实时数据、联网或编程能力。
明确给真人或真人已承接的工作、需求讨论、口径确认、未来工作计划、主动协作提醒均用regular。
多工作混合、多Agent编排、文件/工程交付、定时或外部操作、缺关键材料/能力/权限的请求也用regular。
日期/知识问答仍用regular，不在新分支生成答案、澄清、授权请求、建议、旧工作操作或回复文案。
有旧工作不禁止不相关的新文本任务，但相关并不代表重新委托；无法确定新建边界时用regular。
同批前句刚创建或修改的工作，后句追问不能当成新的new_one_shot；不能预演未返回的执行结果。
evidence_message_ids只列实际使用的当前及更早可见消息ID，不引用未来、任务ID或自造ID。
目录权限只是可执行上限，不证明用户在委托；常规主动协作仍由原Action Arbiter判断。

以下原版规则的角色限制、事实字段和协议只适用于regular；不得借新分支修改常规观察语义。
""".strip()


def instructions(legacy: str) -> str:
    return (ENTRY_INSTRUCTIONS + "\n\n<regular_observation>\n" + legacy
            + "\n</regular_observation>\n\n" + REFERENCE_CONTRACT)
