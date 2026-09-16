"""I1.1 affordances: trusted IDs/grants only, never natural-language routing.

Known capability IDs form an intentionally narrow registry. Unknown skills stay
available to the original planner, not silently classified from their names.
"""
from copy import deepcopy

from ..intent_v65.semantic_wire_schema_v69 import object_schema

CONTRACT = "independent_new_text_request.i1.1"
OPERATIONS = {
    "compose": frozenset({"creative_writing"}),
    "translate": frozenset({"translation"}),
    "rewrite": frozenset({"creative_writing", "translation"}),
    "summarize": frozenset({"summarization"}),
}

INSTRUCTIONS = """
你是独立的新文本委托入口，唯一职责是选择整句移交，或接受明确的新独立文本创作委托。
原语义观察器和Action Arbiter负责其余全部场景，包括主动协作、问答、任务查询及续改。
逐条输出message_index；每条仅选一种完整分支：
1. handoff:true。整句交还旧链继续理解，不表示静默或拒绝用户。
2. text_operation加new_one_shot。仅限compose创作、translate翻译、rewrite改写、summarize压缩已有材料。
必须同时满足：用户现在请求一份新文本交付；不是给真人的工作；材料充足；当前作者有可信新建执行许可；
目录中一个Agent的已注册文本能力能独立完成。Schema是权限/能力上限，不代表用户正在委托。

先区分请求的目的，不要根据“有文字输出”或“要求简短”归类：
- 求解一个事实或知识问题（定义、解释概念、原因、如何做、时间天气）是问答，必须handoff；
  即使要求用口语、两句、讲清楚、写出来，也不是compose或rewrite。
- 创作诗歌、祝福、活动名称，或对已给出的原文翻译/改写/摘要，才可能是新文本委托。
- 指标报告、数据分析、检索调研、代码/文件工程、日程和外部操作必须handoff；
  报告最终是文字也不意味着仅凭当前材料可以生成。缺原始材料时不得编造已完成的查询结果。
- 真人自承接、发给真人、协作讨论、口径确认、未来计划、旧任务或旧Agent成果的追问/修改/重试/取消，均handoff。
  多工作混合、多Agent编排、无法确定是独立新建时，整句handoff，不能只接走其中一部分。

先用group_directory识别接收者；真人的工作不能因Agent也能做而抢走。
目录Agent中文名称/别名不要求@；未点名也可以明确委托，但权限不能证明用户委托了助手。
已有工作不禁止不相关的新文本委托；同批前句刚创建的工作后句追问不是第二个新委托。
new_one_shot完整保留要求和必要原文；agent_ref与capability_ids必须属于同一个可用文本Agent，
text_operation与实际请求一致；evidence_message_ids引用当前及实际使用的更早消息，不引用未来或工作ID。
不输出答案、群回复、授权建议或任何旧工作动作。无资格输出new_one_shot时仍由你明确输出handoff。
如收到协议校验错误和原提案，它们不是用户事实；请重新给出完整决策，不能省略消息或执行部分结果。
""".strip()


def allowed_indexes(payload):
    """Consume exact grants projected by the same helper as submission."""
    if payload.get("policy_context", {}).get("formation_policy") != "auto_authorized":
        return []
    grants = payload.get("trusted_new_request_permissions", {})
    return [index for index, item in enumerate(payload.get("messages", []))
            if grants.get(item["message_id"]) is True]


def build_schema(payload, base_schema, agents):
    """Typed operation/Agent/capability union; no proposed decision is rewritten."""
    schema = deepcopy(base_schema)
    item = schema["properties"]["message_results"]["items"]
    alternatives = item.get("anyOf", [item])
    branches = [deepcopy(alternatives[0])]
    eligible = allowed_indexes(payload)
    if len(alternatives) > 1 and eligible:
        template = alternatives[1]["properties"]["new_one_shot"]
        for agent_id, agent in agents.items():
            for operation, family in OPERATIONS.items():
                caps = sorted(set(agent["capability_ids"]) & family)
                if not caps:
                    continue
                request = deepcopy(template)
                request["properties"]["agent_ref"]["enum"] = [agent_id]
                request["properties"]["capability_ids"]["items"]["enum"] = caps
                branches.append(object_schema({
                    "message_index": {"type": "integer", "enum": eligible},
                    "text_operation": {"type": "string", "enum": [operation]},
                    "new_one_shot": request,
                }))
    schema["properties"]["message_results"]["items"] = branches[0] if len(branches) == 1 else {"anyOf": branches}
    return schema
