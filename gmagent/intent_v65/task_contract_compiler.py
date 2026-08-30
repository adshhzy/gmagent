from __future__ import annotations

"""LLM-backed task contract compilation at durable formation boundaries."""

import json
from typing import Any

from ..openai_compatible_chat import normalize_json_output
from ..structured_llm import run_structured_skill
from ..structured_output_normalizer import repair_common_structured_json_syntax
from .schema_validation import validate_schema_data
from .task_contract_schema import (
    CompiledTaskContract,
    TaskContractCompilation,
    task_contract_output_schema,
)


TASK_CONTRACT_COMPILER_INSTRUCTIONS = """
你是 GM Agent 的任务合同编译器。输入中的语义观察器已经决定工作身份和生命周期；你只把证据中的任务事实整理成完整、可验收的任务合同。

边界：
- 不决定 GM 是否发言、是否派发、选择哪个 Agent、是否授权，也不修改 delta_index、工作身份或生命周期。
- 只使用 evidence_messages、current_work 和 target_deltas 中已有事实；每项输出必须引用真实 evidence_message_ids。
- title/objective/deliverable 可以对原文作简洁合并，但不得补充用户没有给出的时间、人员、结果、数据或承诺。
- 没有明确截止时间时不要输出 deadline；不要把“以后、尽快、上线前”改造成具体日期。
- priority 只允许 low/normal/high/urgent；只有原文明确表达等级或紧急程度时才输出。

事实编译：
- requirement_facts 是原子事实。一个事实可以同时拥有多个 facets；例如“失败用例必须关联问题单和修复版本”既可属于 constraints，也可属于 acceptance_criteria/dependency。若原子事实本身就是交付物，也允许使用 deliverable facet；有完整合并值时仍应同时输出 deliverable 标量字段。
- scope 表示要做/不做的业务范围；constraints 表示必须遵守的边界；dependency 表示开始或完成依赖的输入/条件；risk 表示不确定性、失败条件或潜在损害；acceptance_criteria 表示如何验证交付完成。
- 不要为了填满字段虚构分类。保留数字、格式、排除项、来源要求、质量门槛、附件类型和最终集成交付。
- 参与人不是所有发言者。只有其输入被纳入当前任务合同、明确承担执行/整合，或承担审核/批准/接收角色时才输出 role_facts。
- 对任务范围给出实质需求、测试条件或验收标准的人可以是 participants；纯闲聊、反问、旁观和仅作最终批准的人不能自动成为 participants。
- accountable_owner/execution_owner 是各自独立的单值可空字段，只能来自明确的人类承诺或分配；不得把它们写进 role_facts。目录 Agent 的执行归属由 Action Arbiter 决定，不能在这里推断。
- 参与人、审核人、批准人、交付接收人既可用目录 member_ref 写入 role_facts，也可将原文中的明确角色称谓分别写入 participants/reviewers/approvers/delivery_recipients facet；不得把目录 Agent 放进这些人类协作角色。

完整性复核：
1. 核心交付物和可编辑附件/格式是否保留；
2. 范围、明确不做项、依赖、风险和验收证据是否保留；
3. 任务相关贡献者和明确责任角色是否保留；
4. 每项事实是否有对应原始消息证据。

只输出 Schema 要求的 JSON，不输出解释或动作建议。
""".strip()


async def compile_task_contracts(
    payload: dict[str, Any],
    *,
    delta_indexes: list[int],
    evidence_ids: list[str],
    member_refs: list[str],
    model: str,
    force_mock: bool,
) -> tuple[TaskContractCompilation, dict[str, Any]]:
    schema = task_contract_output_schema(
        delta_indexes=delta_indexes,
        evidence_ids=evidence_ids,
        member_refs=member_refs,
    )

    def parse(raw: str) -> TaskContractCompilation:
        try:
            text = normalize_json_output(raw)
        except (json.JSONDecodeError, ValueError):
            text = repair_common_structured_json_syntax(raw)
        data = json.loads(text)
        validate_schema_data(
            data,
            schema,
            error_prefix="task_contract_provider_schema_mismatch",
        )
        result = TaskContractCompilation.model_validate(data)
        indexes = [item.delta_index for item in result.contracts]
        if sorted(indexes) != sorted(delta_indexes):
            raise ValueError("task_contract_delta_coverage_mismatch")
        return result

    result, meta = await run_structured_skill(
        payload,
        instructions=TASK_CONTRACT_COMPILER_INSTRUCTIONS,
        output_name="gm_agent_task_contract_v610",
        output_schema=schema,
        parse_output=parse,
        model=model,
        force_mock=force_mock,
        mock_factory=lambda _payload: TaskContractCompilation(contracts=tuple(
            CompiledTaskContract(
                delta_index=index,
                title=None,
                objective=None,
                deliverable=None,
                deadline=None,
                priority=None,
                requirement_facts=(),
                accountable_owner=None,
                execution_owner=None,
                role_facts=(),
            )
            for index in delta_indexes
        )),
        tool_description="Compile grounded work facts into a task contract.",
        retry_limit=1,
        retry_structured_output=True,
        max_output_tokens=4096,
    )
    meta["task_contract_compiler_version"] = "6.10"
    meta["task_contract_delta_count"] = len(delta_indexes)
    meta["prompt_budget"] = {
        "static_instruction_chars": len(TASK_CONTRACT_COMPILER_INSTRUCTIONS),
        "dynamic_payload_chars": len(json.dumps(
            payload, ensure_ascii=False, separators=(",", ":"),
        )),
        "output_token_budget": 4096,
    }
    return result, meta


__all__ = ["TASK_CONTRACT_COMPILER_INSTRUCTIONS", "compile_task_contracts"]
