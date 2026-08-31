from __future__ import annotations

"""Map schema diagnostics to bounded contract guidance for one retry."""

import re
from typing import Any

from .contract_diagnostic import contract_error_code


def build_contract_retry_feedback(
    message_id: str,
    diagnostic: dict[str, Any],
    *,
    recovery_attempt: int = 1,
    repeated_error_count: int = 1,
    identity_options: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    error = str(diagnostic.get("error") or "")
    normalized = error.casefold()
    rules: list[str] = []

    def add(rule: str) -> None:
        if rule not in rules:
            rules.append(rule)

    for match in re.finditer(
        r"(?m)^([a-zA-Z_][\w.\d]+)\n\s+Input should be (.+?) "
        r"\[type=(?:literal_error|enum)",
        error,
    ):
        path, allowed = match.groups()
        add(f"字段 {path} {allowed}；不得再次使用报错值。")

    for match in re.finditer(
        r"(?m)^([a-zA-Z_][\w.\d]+)\n\s+Field required ",
        error,
    ):
        path = match.group(1)
        add(f"字段 {path} 是必填字段；必须在原位置补齐，不能删除整条 TaskDelta。")

    for match in re.finditer(
        r"([a-zA-Z_][\w.\d]*field_ops\.\d+\.operation):[^\n]*?"
        r"is not one of \[([^\]]+)\]",
        error,
    ):
        path, allowed = match.groups()
        add(
            f"字段 {path} 只能使用 [{allowed}] 中列出的 operation；"
            "title/objective/deliverable/owner/accountable_owner/"
            "execution_owner/deadline/priority 是标量字段，新增或替换当前值只能使用 "
            "set/supersede，不能使用 add。"
        )

    if "intent_key" in normalized and "field required" in normalized:
        add(
            "每个 task_deltas[] 都必须有 intent_key：使用简短稳定的 snake_case "
            "工作语义键；同一批中的同一工作必须复用同一个键。"
        )
    if "confidence" in normalized and "field required" in normalized:
        add(
            "每个 TaskDelta 和 MessageAct 都必须显式输出 0 到 1 的 confidence。"
        )

    error_code = contract_error_code(normalized)
    if error_code == "observation_root_extra_field":
        unexpected = re.findall(
            r"'([a-zA-Z_][\w]*)'", error.split("unexpected", 1)[0]
        )
        fields = "、".join(unexpected) or "报错字段"
        add(
            f"删除 Observation 根层额外字段 {fields}；根层只允许 message_id、"
            "message_acts、task_deltas、context_links。不要删除或改写四个合法字段中的语义。"
        )
    if error_code == "invalid_field_operation" and not any(
        "标量字段" in rule for rule in rules
    ):
        add(
            "field_ops.operation 必须使用对应字段 Schema 允许的枚举；标量字段只能使用 "
            "set/supersede/remove，集合字段才可使用 add。"
        )
    if error_code == "new_intent_create_missing_title":
        add(
            "new_intent + event_type=create 必须在同一 TaskDelta.field_ops 中包含且只包含一个 "
            "field=title、operation=set 的标题操作；标题概括当前消息中的实际工作，不得删除整条 TaskDelta。"
        )
    if error_code == "multiple_scalar_current_values":
        add(
            "同一 TaskDelta 的 title/objective/deliverable/owner/accountable_owner/"
            "execution_owner/deadline/priority 每个标量字段只能"
            "保留一个当前值；合并重复操作，只输出最终 set/supersede 值，历史值不要作为第二个当前操作。"
        )

    if any(value in normalized for value in (
        "new_intent requires independent_work",
        "new_intent must not carry link_id",
        "new_intent must create new work",
        "existing candidate/task references cannot use create",
        "candidate/task requires an exact link_id",
        "candidate/task requires same_work",
    )):
        add(
            "首次提出或没有精确工作 ID：link_type=new_intent、link_id=null、"
            "work_relation=independent_work、event_type=create；只有 work_items 提供精确 ID "
            "时才能使用 candidate/task，并必须填写该 link_id、same_work 且不能使用 create。"
        )
    if "independent_work" in normalized and "context" in normalized:
        add(
            "context_links.relation 只能是 references/asks_about/depends_on/"
            "impacts；independent_work 只能写在 TaskDelta.work_relation。"
        )
    if "explicit_cancellation" in normalized:
        add(
            "event_type=cancel 仅用于当前消息明确撤销，并在 reason_codes 中包含 "
            "explicit_cancellation；否则使用 update/block 或不输出 TaskDelta。"
        )
    if "scalar field" in normalized and "must use set or supersede" in normalized:
        add(
            "title/objective/deliverable/owner/accountable_owner/execution_owner/"
            "deadline/priority 是标量字段；"
            "写入时只能使用 set 或 supersede，不能使用 add。"
        )
    if "duplicate work identity" in normalized:
        add(
            "同一消息中指向同一 candidate/task/intent_key 的事实必须合并到一个 "
            "TaskDelta；把 field_ops、reason_codes 和 commitment_evidence 合并，不能拆成两条。"
        )
    if "duplicate intent_key" in normalized:
        add(
            "同一消息中相同 intent_key 只能有一个 TaskDelta；已有工作使用其精确 ID，"
            "把新交付名、字段和执行触发合并到该 delta，不得同时创建 new_intent。"
        )
    if "actual_reschedule requires a bounded calendar scope" in normalized:
        add(
            "actual_reschedule 必须在 field_ops 中输出 field=scope（不是 title/constraints），"
            "其 value 保留原会议/原时间、新时间和参与人或地点不变等已知边界；请求人不是 owner。"
        )
    if (
        re.search(r"(?m)^confidence\n", error)
        and "extra inputs are not permitted" in normalized
    ):
        add(
            "observation 根层只能有 message_id/message_acts/task_deltas/"
            "context_links；删除根层 confidence。confidence 只放在各 MessageAct、"
            "TaskDelta 或 context_link 内。"
        )
    if error_code == "invalid_work_identity":
        add(
            "existing work 和 context_links 只能逐字复制 identity_options 中同 type 的 ID；"
            "若当前话语无法唯一指向其中一项，删除该 link，而不是输出 null、标题或自造 ID。"
        )
    if re.search(r"(?m)^message_acts\.\d+\.durability\n", error):
        add(
            "durability 只能逐字使用 immediate/session/durable/scheduled；"
            "即时结果用 immediate，绝不能使用 instant/temporary 等近义词。"
        )
    if "new_intent cannot update existing work" in normalized:
        add(
            "new_intent 表示没有可更新的现存对象：若当前消息确实新建持久工作，改为"
            "event_type=create 并给出 title；若只是更新一次性会话结果且 work_items 没有精确"
            "目标，删除该 TaskDelta；若 work_items 有目标，引用其 candidate/task ID 并 update。"
        )
    if "new_intent cannot claim same_work" in normalized:
        add(
            "new_intent 没有现存对象，使用 independent_work；只有引用 work_items 中精确"
            "candidate/task ID 时才使用 same_work。不得用 same_work 暗示一个未提供的对象。"
        )
    if "existing work reference cannot create new work" in normalized:
        add(
            "candidate/task 已指向现存工作，只能用 update/block/unblock/cancel/complete 等"
            "生命周期事件；若当前消息确实建立一项独立新工作，改用 new_intent+create，"
            "不得让校验器替你改变创建或更新语义。"
        )
    if "existing work target requires one exact non-empty link_id" in normalized:
        add(
            "candidate/task 必须逐字复制 work_items 中同 type 的精确非空 ID；若没有精确"
            "目标，不得输出 candidate/task:null。当前消息只是一次性服务时删除 TaskDelta，"
            "确实新建持久工作时才使用 new_intent+create+title。"
        )
    if "child_work is declared only when creating a new work item" in normalized:
        add(
            "candidate/task 精确 ID 表示更新现有工作：使用 event_type=update、"
            "work_relation=same_work，parent_link_type/parent_link_id=null。child_work"
            "只用于 new_intent+create 的独立新子工作，不能让同一 ID 同时充当自身父项。"
        )
    if "work with an explicit current start must be task_confirmed" in normalized:
        add(
            "explicit_agent_handoff/start/continue/no_wait 表示当前工作已明确启动："
            "new_intent 或 candidate 的 formation_signal 必须是 task_confirmed。"
            "若原文其实没有当前启动语义，则保留 task_proposed 并删除错误的 start/handoff 证据。"
        )
    if "references unknown dependencies" in normalized:
        add(
            "user_execution_plan 中每个 deps ID 必须同时出现在本次 subtasks。更新既有用户图时，"
            "从 work_items.user_execution_plan 复制被依赖的既有节点并加入当前新增节点，保留原"
            " assigned_agent/deps；不得删除用户明确依赖来规避校验。"
        )
    if "user_defined subtask merge must assign an agent" in normalized:
        add(
            "user_defined 图要求每个执行节点（包括 merge）都有 assigned_agent。若用户只明确"
            "叶子 Agent 分工而未指定最终合并者，保留已知 subtasks/deps 并把 mode 改为 "
            "user_guided；不得虚构 merge Agent，也不得反复输出无 assigned_agent 的 user_defined。"
        )
    if "extra inputs are not permitted" in normalized and any(
        value in normalized
        for value in (
            "intent_key", "reason_codes", "reason_summary",
            "formation_signal", "execution_commitment",
        )
    ):
        add(
            "observation 根层只能有 message_id/message_acts/task_deltas/"
            "context_links；intent_key、reason_codes、reason_summary 等任务字段"
            "必须放回 task_deltas 数组元素内。"
        )
    if not rules:
        add(
            "逐项按 JSON Schema 修复报错路径；保留原语义，不新增 schema 外字段，"
            "不得用删除整条 observation 的方式规避校验。"
        )
    feedback = {
        "message_id": message_id,
        "category": diagnostic.get("category"),
        "error_code": error_code,
        "recovery_attempt": max(1, int(recovery_attempt)),
        "repeated_error_count": max(1, int(repeated_error_count)),
        "validation_error": error[:1200],
        "contract_rules": rules,
        "instruction": (
            "仅重输该消息的完整 observation。基于 rejected_observation 重判并修复列出的契约路径，"
            "保持原始话语语义和证据不变。不得通过删除本来有效的 TaskDelta 规避校验。"
        ),
    }
    rejected = diagnostic.get("invalid_observation")
    if isinstance(rejected, dict):
        feedback["rejected_observation"] = rejected
    if error_code == "invalid_work_identity" and identity_options:
        feedback["identity_options"] = identity_options
    return feedback


def diagnostic_fingerprint(diagnostic: dict[str, Any]) -> str:
    """Stable fingerprint for stopping deterministic repeated failures."""

    error = " ".join(str(diagnostic.get("error") or "").casefold().split())
    return "|".join((
        str(diagnostic.get("category") or ""),
        contract_error_code(error),
        error[:800],
    ))


__all__ = ["build_contract_retry_feedback", "diagnostic_fingerprint"]
