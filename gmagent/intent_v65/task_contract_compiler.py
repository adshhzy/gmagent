from __future__ import annotations

"""LLM-backed evidence-driven task-contract compilation."""

import json
from typing import Any

from ..openai_compatible_chat import normalize_json_output
from ..structured_llm import run_structured_skill
from ..structured_output_normalizer import repair_common_structured_json_syntax
from .schema_validation import validate_schema_data
from .task_contract_schema import (
    CanonicalTaskContract, CompiledTaskContract, TaskContractCompilation,
    task_contract_output_schema,
)


TASK_CONTRACT_COMPILER_INSTRUCTIONS = """
你是 GM Agent 的任务合同编译器。语义观察器已经决定工作身份、生命周期和 contract_boundary；你只在形成边界把完整证据链编译成类型化事实操作。

边界：
- 不决定 GM 是否发言、是否派发、选择哪个 Agent、是否授权，也不修改 delta_index、boundary、工作身份或生命周期。
- 只使用 evidence_messages、current_contracts 和 target_deltas 中已有事实；每项操作必须引用真实 evidence_message_ids。
- evidence_messages.relation=lineage/current 是已建立的直接证据；formation_context 是尚未投影到工作但可能属于同一目标的群聊上下文。你必须按语义判断其是否属于 target_deltas/current_contracts：属于同一目标的早期需求、规范、范围、风险和验收可写入合同并引用原消息；交错出现的其他工作、闲聊不得写入。
- current_contracts 是形成前的已持久化合同，observed_fact_ops 是本轮 Observer 已提取的最小事实。canonical 必须输出形成后完整的高价值合同快照，不是只输出本条消息的增量；没有证据的单值写 null，集合写空数组。
- canonical 中每个非空值必须引用直接支持它的 evidence_message_ids。只有证据明确撤销旧事实且 current_contracts.fact_index 给出其 fact id 时才输出 removal。
- 不得补充用户未给出的时间、人员、结果、数据或承诺。没有明确截止时间时不输出 deadline；“以后、尽快、上线前”不是具体日期。
- priority 只在原文明示等级或紧急程度时输出 low/normal/high/urgent。

事实分类：
- scope=做或不做的业务范围；constraints=必须遵守的边界；dependency=开始或完成所依赖的条件；risk=潜在损害或失败条件；acceptance_criteria=如何验证完成。
- 同一原子事实可分别写入多个集合字段，例如“失败用例必须关联问题单和修复版本”可同时属于 constraints、dependency、acceptance_criteria。
- title/objective/deliverable 保留产物名称、版本、格式、对象和独特目的；不要改写成宽泛主题。
- 保留数字、格式、排除项、来源、质量门槛、附件类型、阶段顺序和最终集成交付；明确担忧或失败模式写入 risk，明确前置输入或阶段顺序写入 dependency。
- accountable_owner 只使用 human_directory 的精确 member_ref；execution_owner 使用 execution_directory，可为明确承接执行的人或 Agent。
- participants 是对范围、素材、实现、验证或交付作出明确贡献的人；reviewers/approvers/delivery_recipients 仍只使用 human_directory。纯闲聊者、旁观者和仅作最终批准的人不能自动成为 participants，目录 Agent 不能写入这些人类角色。

canonical 中 title、deliverable、责任角色、deadline、participants、constraints、dependencies、risks、acceptance_criteria 是一次完整清单。已有事实和证据中新事实要合并；已撤销内容不得保留。不要把执行步骤只留在原字段：明确阶段顺序也写入 dependencies，明确失败模式也写入 risks，明确完成标准也写入 acceptance_criteria。
输出前逐条扫描全部 evidence_messages，先筛出与目标同一工作的证据，再复核标题、交付物、责任、期限、每位明确贡献者、每项约束、依赖、风险和验收标准是否进入 canonical；删除操作必须引用精确 fact id。
只输出 Schema 要求的 JSON，不输出解释或动作建议。
""".strip()


async def compile_task_contracts(
    payload: dict[str, Any],
    *,
    delta_indexes: list[int],
    evidence_ids: list[str],
    member_refs: list[str],
    execution_refs: list[str],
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
        execution_refs=execution_refs,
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
        output_name="gm_agent_task_contract_v613",
        output_schema=schema,
        parse_output=parse,
        model=model,
        force_mock=force_mock,
        mock_factory=lambda _payload: TaskContractCompilation(contracts=tuple(
            CompiledTaskContract(
                delta_index=index,
                boundary=boundaries[index],
                canonical=CanonicalTaskContract(
                    title=None, deliverable=None, accountable_owner=None,
                    execution_owner=None, deadline=None, participants=(),
                    constraints=(), dependencies=(), risks=(),
                    acceptance_criteria=(),
                ),
                scalar_removals=(), collection_removals=(),
            )
            for index in delta_indexes
        )),
        tool_description="Compile grounded incremental task-contract facts.",
        retry_limit=1,
        retry_structured_output=True,
        max_output_tokens=2600,
    )
    meta["task_contract_compiler_version"] = "6.13"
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
