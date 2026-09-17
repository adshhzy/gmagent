from __future__ import annotations

"""One bounded semantic revision after finite protocol rejection."""

import json
from typing import Any

from ..openai_compatible_chat import normalize_json_output
from ..structured_llm import run_structured_skill
from ..structured_output_normalizer import repair_common_structured_json_syntax
from ..protocol_compat.journal import invoke_with_compatibility
from .action_decision_validation import validate_action_decision
from .action_envelope import ActionDecisionEnvelope, parse_action_envelope_data
from .action_grounding import action_evidence_ids
from .action_retry_context import with_action_retry_context
from .action_recovery_context import build_action_recovery_context
from .action_arbiter_prompt_v65 import ACTION_ARBITER_V65_INSTRUCTIONS
from .action_revision_schema import scoped_revision_schema
from .action_wire_normalizer import normalize_action_wire_shape
from .action_approval_schema import validate_action_wire_schema
from ..lifecycle_contract.prompt import lifecycle_instructions
from ..lifecycle_contract.facts import acknowledgement_delta_indexes
from ..lifecycle_contract.atomicity import is_atomic_lifecycle_rejection


INSTRUCTIONS = ACTION_ARBITER_V65_INSTRUCTIONS + """

## 一次性协议修订
当前 ActionDecision 的部分提案未通过有限系统约束。immutable_observation 与 trusted_action_facts 不可修改。阅读 rejected_verdicts
的 code/path/message，重新输出完整 ActionDecision；保留仍有价值且已合法的独立提案，不得通过换一个动作名绕过仍成立的约束，也不得
伪造身份、权限、Agent、任务事实、开始请求或用户执行图。本次是同一 Action Arbiter 的一次有界重试，不是第二决策者。
被拒绝的原执行动作已经从本次 Schema 中移除，不得重复或改名绕过。只有当前消息直接要求 GM/Agent 现在执行、且说话人缺少可信权限时，
才用 request_authorization。若执行是你根据普通确认、需求陈述或边界补充自行推断的，不要制造群内授权噪音；按原语义选择静默、等待人类
或一次低风险建议。完整 user_defined 多 Agent 图的最终交接缺执行权时，用 propose_execution_plan 原样展示图并请有权者确认。
若因 DUPLICATE_ACTIVE_EXECUTION 被拒绝，保留合法状态更新并删除重复执行；除非用户明确询问状态，否则保持静默。
"""


async def revise_action_decision(
    payload: dict[str, Any],
    observation: Any,
    *,
    model: str,
    force_mock: bool,
) -> tuple[ActionDecisionEnvelope, dict[str, Any]]:
    output_schema = scoped_revision_schema(observation, payload)

    def parse(raw: str) -> ActionDecisionEnvelope:
        try:
            text = normalize_json_output(raw)
        except (json.JSONDecodeError, ValueError):
            text = repair_common_structured_json_syntax(raw)
        data = normalize_action_wire_shape(json.loads(text))
        validate_action_wire_schema(
            data, output_schema, error_prefix="action_provider_schema_mismatch",
        )
        result = parse_action_envelope_data(
            data, acknowledgement_delta_indexes=acknowledgement_delta_indexes(observation, payload),
        )
        if result.message_id != observation.message_id:
            raise ValueError("action_revision_message_id_mismatch")
        validate_action_decision(
            result,
            observation,
            payload,
            allowed_evidence_message_ids=action_evidence_ids(payload),
        )
        return result

    result, meta = await invoke_with_compatibility(
        run_structured_skill, compat_kind="action", compat_delta_count=len(observation.task_deltas), payload=payload,
        instructions=lifecycle_instructions(INSTRUCTIONS, observation, payload),
        output_name="gm_agent_action_revision_v65",
        output_schema=output_schema,
        parse_output=parse,
        model=model,
        force_mock=force_mock,
        mock_factory=lambda _payload: ActionDecisionEnvelope.model_validate(
            payload["current_action_decision"]
        ),
        tool_description="Revise rejected V6.5 action proposals once.",
        retry_limit=1,
        retry_structured_output=True,
        retry_payload_builder=lambda base, error, attempt: (
            with_action_retry_context(
                base, error, attempt, output_schema=output_schema,
            )
        ),
    )
    meta["action_decision_contract_version"] = "6.5"
    return result, meta


def build_revision_payload(
    base_payload: dict[str, Any],
    decision: ActionDecisionEnvelope,
    plan: Any,
) -> dict[str, Any]:
    return {
        **base_payload,
        "immutable_observation": base_payload.get("semantic_observation") or {},
        "current_action_decision": decision.model_dump(mode="json"),
        "rejected_verdicts": [
            verdict.model_dump(mode="json")
            for verdict in plan.verdicts
            if verdict.verdict != "ACCEPT"
        ],
        "recovery_context": build_action_recovery_context(plan),
    }


def action_rejection_count(plan: Any) -> int:
    return sum(
        verdict.proposal_kind in {"interaction", "state", "execution"}
        and verdict.verdict != "ACCEPT"
        for verdict in plan.verdicts
    )


def needs_action_revision(plan: Any) -> bool:
    if plan.status == "STALE":
        return False
    if plan.status == "REJECT":
        return is_atomic_lifecycle_rejection(plan)
    rejected = [
        verdict
        for verdict in plan.verdicts
        if verdict.proposal_kind in {"interaction", "state", "execution"}
        and verdict.verdict != "ACCEPT"
    ]
    if any(
        item.code == "DUPLICATE_ACTIVE_EXECUTION"
        for verdict in rejected
        for item in verdict.violations
    ):
        return False
    immutable_codes = {
        "TARGET_AGENT_NOT_FOUND",
        "AUTONOMOUS_EXECUTION_BOUNDARY_INCOMPLETE",
        "EXECUTION_NOT_READY",
    }
    if rejected and all(
        bool(codes := {item.code for item in verdict.violations})
        and codes.issubset(immutable_codes)
        for verdict in rejected
    ):
        return False
    return bool(rejected)


__all__ = [
    "INSTRUCTIONS",
    "action_rejection_count",
    "build_revision_payload",
    "needs_action_revision",
    "revise_action_decision",
]
