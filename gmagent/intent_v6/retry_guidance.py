from __future__ import annotations

"""Map schema diagnostics to bounded contract guidance for one retry."""

import re
from typing import Any


def build_contract_retry_feedback(
    message_id: str,
    diagnostic: dict[str, Any],
    *,
    recovery_attempt: int = 1,
    repeated_error_count: int = 1,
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

    if "intent_key" in normalized and "field required" in normalized:
        add(
            "每个 task_deltas[] 都必须有 intent_key：使用简短稳定的 snake_case "
            "工作语义键；同一批中的同一工作必须复用同一个键。"
        )
    if "confidence" in normalized and "field required" in normalized:
        add(
            "每个 TaskDelta 和 MessageAct 都必须显式输出 0 到 1 的 confidence。"
        )

    error_code = _contract_error_code(normalized)
    if error_code == "new_intent_create_missing_title":
        add(
            "new_intent + event_type=create 必须在同一 TaskDelta.field_ops 中包含且只包含一个 "
            "field=title、operation=set 的标题操作；标题概括当前消息中的实际工作，不得删除整条 TaskDelta。"
        )
    if error_code == "multiple_scalar_current_values":
        add(
            "同一 TaskDelta 的 title/objective/deliverable/owner/deadline/priority 每个标量字段只能"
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
            "title/objective/deliverable/owner/deadline/priority 是标量字段；"
            "写入时只能使用 set 或 supersede，不能使用 add。"
        )
    if "duplicate work identity" in normalized:
        add(
            "同一消息中指向同一 candidate/task/intent_key 的事实必须合并到一个 "
            "TaskDelta；把 field_ops、reason_codes 和 execution_triggers 合并，不能拆成两条。"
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
    if "self_owner_requires_proposer_commitment" in normalized:
        add(
            "只有作者原话明确“我来/我负责”时才能把作者写入 owner，并标 proposer_commitment；"
            "作者只是审批、定稿、补 deadline 或验收时，删除该 owner field_op，不能猜测自我承接。"
        )
    if "task_delta_requires_durable_message_act" in normalized:
        add(
            "TaskDelta 表示跨消息保存或执行的工作，必须有对应 MessageAct.durability="
            "durable/scheduled；若只是本轮回答或一次性 Agent 结果，则保留 durability="
            "immediate/session 并删除误生成的 TaskDelta。"
        )
    if "durable_semantic_kind_requires_durable_lifecycle" in normalized:
        add(
            "semantic_kind=durable_work/task_update 时 durability 必须是 durable；"
            "日历修改可使用 scheduled。"
        )
    if "one_shot_action_cannot_be_durable" in normalized:
        add(
            "semantic_kind=one_shot_action 只用于当前群内一次性结果，durability 必须是"
            " immediate/session，且不要为该请求创建 TaskDelta。"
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
            "仅重输该消息的完整 observation。基于 rejected_observation 就地修复列出的契约路径，"
            "保持原始语义和证据不变；不得通过删除有效 TaskDelta 规避校验。"
        ),
    }
    rejected = diagnostic.get("invalid_observation")
    if isinstance(rejected, dict):
        feedback["rejected_observation"] = rejected
    return feedback


def diagnostic_fingerprint(diagnostic: dict[str, Any]) -> str:
    """Stable fingerprint for stopping deterministic repeated failures."""

    error = " ".join(str(diagnostic.get("error") or "").casefold().split())
    return "|".join((
        str(diagnostic.get("category") or ""),
        _contract_error_code(error),
        error[:800],
    ))


def _contract_error_code(normalized_error: str) -> str:
    if "new_intent create requires a title field operation" in normalized_error:
        return "new_intent_create_missing_title"
    if "multiple current values for scalar field" in normalized_error:
        return "multiple_scalar_current_values"
    if "duplicate work identity" in normalized_error:
        return "duplicate_work_identity"
    if "duplicate intent_key" in normalized_error:
        return "duplicate_intent_key"
    if "self_owner_requires_proposer_commitment" in normalized_error:
        return "self_owner_requires_proposer_commitment"
    if "task_delta_requires_durable_message_act" in normalized_error:
        return "task_delta_requires_durable_message_act"
    if "durable_semantic_kind_requires_durable_lifecycle" in normalized_error:
        return "durable_semantic_kind_requires_durable_lifecycle"
    if "one_shot_action_cannot_be_durable" in normalized_error:
        return "one_shot_action_cannot_be_durable"
    if "actual_reschedule requires a bounded calendar scope" in normalized_error:
        return "actual_reschedule_missing_scope"
    if "field required" in normalized_error:
        return "missing_required_field"
    if "literal_error" in normalized_error or "input should be" in normalized_error:
        return "invalid_enum_value"
    return "contract_validation_error"


__all__ = ["build_contract_retry_feedback", "diagnostic_fingerprint"]
