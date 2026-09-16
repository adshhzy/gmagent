"""I1.2 field-update instructions and equivalent schema, never output repairs."""
from copy import deepcopy

from . import enabled
from ..intent_v65.semantic_scenario_scope import execution_followup_applicable


UPDATE_INSTRUCTIONS = """
## 既有工作字段修订合同
以下只约束你决定要修改的既有工作，不要求对闲聊/新话题输出更新，不改变工作归属或启动条件。
先逐字段判断本句是在追加、整体替换还是删除，不能让一个字段的修订方式支配其他字段：
- title/objective/deliverable/owner/accountable_owner/execution_owner/deadline/priority 是标量。
  对旧交付物增加组成部分时，用一次 set 写出保留原交付物并加入新部分的完整当前值；不使用 add。
- constraints/scope/inputs/acceptance_criteria/dependency/risk 等是集合。
  补充新条件用 add，只写新增项；set 是替换整个字段现有集合，不是“设置一条新的条件”。
  只有本句确实要求替换原集合时才用 set；supersede/remove 也必须对应被替换/撤销的原事实。
未要求改变的旧约束、权限边界和验收要求保持原意；无需重复输出它们，更不能因补充格式而删除它们。
若校验只指出某个标量操作非法，逐字段复核并重输完整 observation；不要机械地把所有 add 都改成 set。
修订消息只是事实变更，不代表已通知执行器、已执行或已验收，观察器不生成回复或后续动作。
""".strip()


def applies(payload):
    return enabled() and execution_followup_applicable(payload)


def field_operation_schema(base, payload, scalar_fields, collection_fields):
    """Same accepted value space as old allOf, with explicit typed branches."""
    if not applies(payload):
        return base
    scalar, collection = deepcopy(base), deepcopy(base)
    for branch in (scalar, collection):
        branch.pop("allOf", None)
    scalar["properties"]["field"]["enum"] = list(scalar_fields)
    scalar["properties"]["operation"]["enum"] = ["set", "supersede", "remove"]
    scalar["description"] = "Scalar current value. set/supersede is the complete resulting value, preserving unchanged content."
    collection["properties"]["field"]["enum"] = list(collection_fields)
    collection["description"] = "Collection fact. add appends; set replaces the entire existing collection, not just one added fact."
    return {"anyOf": [scalar, collection]}


def retry_feedback(feedback, payload):
    if not applies(payload):
        return feedback
    # Diagnostic metadata only. Preserve the complete rejected proposal; the
    # model, not this helper, re-decides both the operation and its content.
    result = deepcopy(feedback)
    result["field_update_contract"] = (
        "Repair each field independently. A scalar add error does not invalidate "
        "collection add. Collection set REPLACES the whole prior collection. "
        "Preserve unchanged constraints and grounded semantics; return the complete "
        "observation. No part of the rejected proposal has been executed."
    )
    return result
