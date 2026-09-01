from __future__ import annotations

"""LLM compiler for the orthogonal V6.14 task-contract ontology."""

import json
from typing import Any

from ..openai_compatible_chat import normalize_json_output
from ..structured_llm import run_structured_skill
from ..structured_output_normalizer import repair_common_structured_json_syntax
from .schema_validation import validate_schema_data
from .task_contract_v2_schema import (
    CanonicalTaskContractV2,
    CompiledTaskContractV2,
    TaskContractCompilationV2,
    task_contract_v2_output_schema,
)


TASK_CONTRACT_V2_INSTRUCTIONS = """
你是 GM Agent V6.14 任务合同编译器。Observer 已决定工作身份、生命周期和 contract_boundary；你只把同一工作的直接证据编译成完整、最小、类型化的合同快照。

权限边界：
- 不决定 GM 是否发言、是否派发、选择哪个 Agent 或是否授权，不修改 delta_index、boundary、工作身份和生命周期。
- 只使用 evidence_messages、current_contracts、target_deltas 已有事实。每个非空值必须引用直接支持它的 evidence_message_ids；不得按常识补充时间、人员、数据、结果或质量要求。
- lineage/current 是已建立证据；formation_context 只有与目标明确属于同一工作时才可使用。交错的其他任务和闲聊不得进入合同。
- canonical 是形成边界后的完整高价值快照，不是当前消息增量。无证据的单值为 null，集合为空数组。只有证据明确撤销旧事实且 fact_index 提供 fact id 时才输出 removal。

正交合同本体：
- requirements 表示必须满足的规范性要求。applies_at=execution 是执行方法或过程要求；completion 是交付完成时可观察的条件；continuous 是整个执行期间持续成立的不变量。
- prerequisites 只表示外部输入、上游结果或门禁条件。needed_before=start 表示开始前必须具备；completion 表示完成或外发前必须具备。任务内部执行步骤不算 prerequisite。
- risks 只表示尚未发生、具有不确定性并可能造成损害的失败情景。已经发生的问题、立项目的和普通困难不是 risk。
- 一条语义事实只能出现一次。不要因为它可以从多个角度描述，就在 requirements、prerequisites、risks 中复制或改写后重复输出。
- 对 current_contracts.values 中已经建立的集合事实，若仍然有效且需要重新归类，保持原 value 文本不变。这样投影层才能按完全相等的结构化值精确退役旧分类；不要为了润色而改写。

归类顺序：
1. 若句子同时包含风险和处置要求，拆成 risk 情景与 requirement 处置，两者不是同一事实。
2. “某条件满足后才能开始/交付”优先写 prerequisite，不再重复写成 requirement。
3. “必须/不得/需要包含”写 requirement；通过 applies_at 表示执行或完成阶段，不再另建验收字段。
4. 做什么或不做什么的对象范围若已在 observed_fact_ops.scope 中表达，不要改写成 requirement。
5. 明确的先后执行动作若已在 execution_steps 中表达，不要改写成 prerequisite 或 requirement。

示例：
- “所有关键结论标注来源和数据时间”只写 requirement，applies_at=completion。
- “法务确认后才能外发”只写 prerequisite，needed_before=completion。
- “区域价格可能不同，若不同需注明”写一条 risk“区域价格可能不同”和一条 completion requirement“区域价格不同时注明”。
- “失败用例关联问题单和修复版本”只写 completion requirement。

title/deliverable 保留产物名称、版本、格式、对象和独特目的。accountable_owner 只用 human_directory；execution_owner 使用 execution_directory。participants 可使用 execution_directory 中的人或 Agent，但仅包含明确贡献范围、素材、实现、验证或交付的执行者，纯旁观者和仅批准者不自动加入。

输出前逐条检查：事实是否属于当前工作；是否有直接证据；是否与单值、scope 或 execution_steps 重复；是否被跨集合重复；时点枚举是否准确。只输出 Schema JSON，不输出解释或动作建议。
""".strip()


async def compile_task_contracts_v2(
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
) -> tuple[TaskContractCompilationV2, dict[str, Any]]:
    schema = task_contract_v2_output_schema(
        delta_indexes=delta_indexes,
        boundaries=boundaries,
        evidence_ids=evidence_ids,
        member_refs=member_refs,
        execution_refs=execution_refs,
        fact_ids=fact_ids,
    )

    def parse(raw: str) -> TaskContractCompilationV2:
        try:
            text = normalize_json_output(raw)
        except (json.JSONDecodeError, ValueError):
            text = repair_common_structured_json_syntax(raw)
        data = json.loads(text)
        validate_schema_data(
            data, schema,
            error_prefix="task_contract_v2_provider_schema_mismatch",
        )
        result = TaskContractCompilationV2.model_validate(data)
        if [item.delta_index for item in result.contracts] != delta_indexes:
            raise ValueError("task_contract_v2_delta_coverage_mismatch")
        return result

    result, meta = await run_structured_skill(
        payload,
        instructions=TASK_CONTRACT_V2_INSTRUCTIONS,
        output_name="gm_agent_task_contract_v614",
        output_schema=schema,
        parse_output=parse,
        model=model,
        force_mock=force_mock,
        mock_factory=lambda _payload: TaskContractCompilationV2(
            contracts=tuple(
                CompiledTaskContractV2(
                    delta_index=index,
                    boundary=boundaries[index],
                    canonical=CanonicalTaskContractV2(
                        title=None, deliverable=None, accountable_owner=None,
                        execution_owner=None, deadline=None, participants=(),
                        requirements=(), prerequisites=(), risks=(),
                    ),
                    scalar_removals=(), collection_removals=(),
                )
                for index in delta_indexes
            ),
        ),
        tool_description="Compile an evidence-grounded orthogonal task contract.",
        retry_limit=1,
        retry_structured_output=True,
        max_output_tokens=2400,
    )
    meta["task_contract_compiler_version"] = "6.14"
    meta["task_contract_ontology_version"] = "2"
    meta["task_contract_delta_count"] = len(delta_indexes)
    meta["prompt_budget"] = {
        "static_instruction_chars": len(TASK_CONTRACT_V2_INSTRUCTIONS),
        "dynamic_payload_chars": len(json.dumps(
            payload, ensure_ascii=False, separators=(",", ":"),
        )),
        "output_token_budget": 2400,
    }
    return result, meta


__all__ = ["TASK_CONTRACT_V2_INSTRUCTIONS", "compile_task_contracts_v2"]
