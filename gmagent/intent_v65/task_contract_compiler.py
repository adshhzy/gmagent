from __future__ import annotations

"""LLM-backed incremental task-contract compilation."""

import json
from typing import Any

from ..openai_compatible_chat import normalize_json_output
from ..structured_llm import run_structured_skill
from ..structured_output_normalizer import repair_common_structured_json_syntax
from .schema_validation import validate_schema_data
from .task_contract_schema import (
    CompiledTaskContract, TaskContractCompilation, task_contract_output_schema,
)


TASK_CONTRACT_COMPILER_INSTRUCTIONS = """
你是 GM Agent 的增量任务合同编译器。语义观察器已经决定工作身份、生命周期和 contract_boundary；你只把证据转换成类型化事实操作。

边界：
- 不决定 GM 是否发言、是否派发、选择哪个 Agent、是否授权，也不修改 delta_index、boundary、工作身份或生命周期。
- 只使用 evidence_messages、current_work 和 target_deltas 中已有事实；每项操作必须引用真实 evidence_message_ids。
- current_work 是已持久化合同。不要重复没有变化的事实；create 边界则完整编译现有证据中的合同。
- scalar_sets 设置或替换单值事实；collection_additions 新增原子事实。只有证据明确撤销旧事实且 current_work 给出其 fact id 时才删除。
- 不得补充用户未给出的时间、人员、结果、数据或承诺。没有明确截止时间时不输出 deadline；“以后、尽快、上线前”不是具体日期。
- priority 只在原文明示等级或紧急程度时输出 low/normal/high/urgent。

事实分类：
- scope=做或不做的业务范围；constraints=必须遵守的边界；dependency=开始或完成所依赖的条件；risk=潜在损害或失败条件；acceptance_criteria=如何验证完成。
- 同一原子事实可分别写入多个集合字段，例如“失败用例必须关联问题单和修复版本”可同时属于 constraints、dependency、acceptance_criteria。
- 保留数字、格式、排除项、来源、质量门槛、附件类型和最终集成交付；不要为填满字段虚构事实。
- accountable_owner/execution_owner 只来自明确的人类承诺或分配。participants/reviewers/approvers/delivery_recipients 使用 human_directory 的精确 member_ref。
- 纯闲聊者、旁观者和仅作最终批准的人不能自动成为 participants；目录 Agent 不能被写入人类角色。

输出前复核当前边界新增、替换或撤销的交付物、范围、依赖、风险、验收证据和责任角色是否覆盖；删除操作必须引用精确 fact id。
只输出 Schema 要求的 JSON，不输出解释或动作建议。
""".strip()


async def compile_task_contracts(
    payload: dict[str, Any],
    *,
    delta_indexes: list[int],
    evidence_ids: list[str],
    member_refs: list[str],
    boundaries: dict[int, str],
    fact_ids: list[str],
    model: str,
    force_mock: bool,
) -> tuple[TaskContractCompilation, dict[str, Any]]:
    schema = task_contract_output_schema(
        delta_indexes=delta_indexes,
        boundaries=boundaries,
        evidence_ids=evidence_ids,
        member_refs=member_refs,
        fact_ids=fact_ids,
    )

    def parse(raw: str) -> TaskContractCompilation:
        try:
            text = normalize_json_output(raw)
        except (json.JSONDecodeError, ValueError):
            text = repair_common_structured_json_syntax(raw)
        data = json.loads(text)
        validate_schema_data(
            data, schema,
            error_prefix="task_contract_provider_schema_mismatch",
        )
        result = TaskContractCompilation.model_validate(data)
        indexes = [item.delta_index for item in result.contracts]
        if indexes != delta_indexes:
            raise ValueError("task_contract_delta_coverage_mismatch")
        return result

    result, meta = await run_structured_skill(
        payload,
        instructions=TASK_CONTRACT_COMPILER_INSTRUCTIONS,
        output_name="gm_agent_task_contract_v611",
        output_schema=schema,
        parse_output=parse,
        model=model,
        force_mock=force_mock,
        mock_factory=lambda _payload: TaskContractCompilation(contracts=tuple(
            CompiledTaskContract(
                delta_index=index,
                boundary=boundaries[index],
                scalar_sets=(), scalar_removals=(),
                collection_additions=(), collection_removals=(),
            )
            for index in delta_indexes
        )),
        tool_description="Compile grounded incremental task-contract facts.",
        retry_limit=1,
        retry_structured_output=True,
        max_output_tokens=2600,
    )
    meta["task_contract_compiler_version"] = "6.11"
    meta["task_contract_delta_count"] = len(delta_indexes)
    meta["prompt_budget"] = {
        "static_instruction_chars": len(TASK_CONTRACT_COMPILER_INSTRUCTIONS),
        "dynamic_payload_chars": len(json.dumps(
            payload, ensure_ascii=False, separators=(",", ":"),
        )),
        "output_token_budget": 2600,
    }
    return result, meta


__all__ = ["TASK_CONTRACT_COMPILER_INSTRUCTIONS", "compile_task_contracts"]
