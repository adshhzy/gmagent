from __future__ import annotations

"""One bounded LLM revision for proposals rejected by hard invariants."""

import json
from typing import Any

from ..openai_compatible_chat import normalize_json_output
from ..structured_llm import run_structured_skill
from ..structured_output_normalizer import repair_common_structured_json_syntax
from .action_context import (
    compact_group_directory,
    compact_recent_interventions,
    compact_recent_messages,
    compact_work_items,
)
from .contracts import ACTION_ENVELOPE_SCHEMA, UnifiedMessageObservationV6
from .action_envelope import (
    ActionDecisionEnvelope,
    mock_action_envelope,
    parse_action_envelope_data,
)
from .action_recovery_context import build_action_recovery_context
from .collaboration_context import build_collaboration_context
from .call_meta import merge_revision_meta
from .action_grounding import action_evidence_ids, validate_action_grounding
from .action_revision_schema_scope import scoped_revision_schema, validate_graph_handoff_confirmation

ACTION_REVISION_INSTRUCTIONS = """
你是 GM Agent 的动作复议器。语义观察 TaskDelta/MessageAct 已经完成且不可修改；后端也已经用可信运行时事实拒绝了
部分交互或执行提案。请结合当前消息、最近对话、群成员、工作上下文和 rejected_verdicts，重新输出 participation 和 proposals。

拒绝原因是硬边界，不能绕过或伪造身份、权限、Agent、能力、消息版本或风险事实。可见 interaction 的沉默不能吞掉
已经明确要求且满足硬边界的 execution。复议不是本地规则改写：请重新判断
在这些边界下是否还有一个对群有新增价值的合法动作；有立即动作时 disposition=act_now，没有立即动作但仍必须后续处理时
输出 disposition=defer/wait_human，真正没有价值才输出 disposition=silent。不要把校验失败伪装成“没有协作需要”。

- 被拒派发仅在明确请求推荐/确认、无权作者已给出完整 user_defined Agent 分工，或有权者已批准交接时降为 suggest；普通需求收集仍静默。
- AGENT_DISPATCH_REQUIRES_EXECUTION_AUTHORITY 不自动产生建议；自然补充/评审仍 wait_human/silent，但明确完整 Agent 分工不能无声丢失，须建议有权者确认。
- DECOMPOSITION_REQUIRES_EXECUTION_AUTHORITY 同样不能靠拆解绕过派发权限；普通成员补充规格时 defer/silent，只有当前明确请求审批才 request_approval。
- APPROVAL_REQUEST_REQUIRES_VISIBLE_INTERACTION 不能吞掉已授权执行：可信事实确认有权、auto_authorized、原 Delta=proceed_now 且目标精确时，改为 dispatch_agent/decompose_task；真的缺权限才输出配套可见问题的 request_approval。
- user_defined 图必须保留拓扑：有权时 dispatch_execution_graph，无权的明确分工用 suggest_agent_task 请求确认；user_guided 图用 decompose_task 补齐分配，不能压平为 dispatch_agent。
- AGENT_SUGGESTION_TARGET_REQUIRED 且目录确无精确 Agent 时不得输出空目标建议；若原动作实际是在协调近期交付缺少
  owner/deadline，改为 ask_clarification，一次问清缺项。没有此类缺口才 defer/silent。
- 未点名 Agent 的 research/洞察/外部核验派发被拒时，不因“交付物和 deadline 已齐”自动改成建议；只有当前明确问谁能做
  或已到明确交接边界才建议。
- 提前建议因交接边界不足被拒时，不得靠改写文案绕过：当前 delta 必须已经 task_confirmed，并由有权确认新增
  deliverable/deadline/acceptance_criteria 之一；否则 defer/wait_human 或真正静默。
- EXECUTION_GRAPH_REQUIRED 表示没有用户执行图：复杂且已确认的自主工作改为 decompose_task；单 Agent 工作改为 dispatch_agent，不得因动作类型选错而删除已经合法开始的执行。
- EXECUTION_NOT_READY、身份无法解析或仍在自然讨论时删除执行；不要把每个失败派发都转换成群消息。
- AUTONOMOUS_EXECUTION_BOUNDARY_INCOMPLETE 表示隐式自主派发仍缺稳定交付边界；保持静默或等待后续边界，
  不得降级成提前建议，也不得原样重试派发。
- 只有 immutable_observation.task_deltas=[] 的精确 @Agent 一次性只读请求才修订为 invoke_agent；它不引用 TaskDelta，
  instruction 必须完整。若存在 task_confirmed 的持久 TaskDelta 且 execution_commitment=agent_handoff，特别是出现
  ONE_SHOT_SOURCE_DELTA_NOT_ALLOWED 时，应引用原 delta 修订为 dispatch_agent，而不是删除执行或继续 invoke_agent；ONE_SHOT_READ_ONLY_REQUIRED 只把同一个 invoke_agent 的 effect_level 改为 read_only，不得删除明确请求或改成静默。
- 可见交互被收件人边界拒绝时，尊重人类对话线程，除非当前另有独立的紧急安全义务，否则静默。
recent_interventions 是已经发过的 GM 对外动作；当前没有新增事实时不要重复建议或提醒。proposals 中所有 reason_code
必须是简短稳定的 snake_case，长度不超过 64 字符；自然语言理由只放在 message_draft。
同一工作已经 suggest_agent_task 后，后续只是补充来源、格式、deadline 或验收而没有明确接受/拒绝该建议时，不得再建议；
保持静默等待人类确认。首次登记且未询问谁能做，也不得把被拒动作改成提前建议。
保持 source_delta_indexes、evidence_message_ids 与 immutable_observation 一致；工作建议必须引用相关 delta。状态由 TaskDelta
机械投影，禁止输出 state。按 Schema 在顶层输出 participation、interaction、execution，只输出 JSON Schema 对象。
除 invoke_agent 外，所有 execution.instruction 必须为 null；持久执行从被引用 TaskDelta 和 work_items 读取目标。
participation 只输出 disposition、basis、human_coverage、silence_risk、interruption_cost、证据、摘要和置信度。
不要输出 necessity、timing、deferred_action、deferred_delta_indexes、presentation、preferred_actions、work_delta_indexes 或
execution.required_capabilities；它们不是当前 provider 合同的字段。
Agent 建议在用户明确问谁能做时 timing_basis=explicit_agent_recommendation_request；真正到交接边界的成熟无人工作才用
mature_unowned_work。所有 suggest_agent_task 都必须填写目录中的精确 target_agent_refs。
已经明确点名 Agent，但因作者缺少权限而改为待确认建议时，timing_basis=
explicit_agent_handoff_confirmation，不要错用 mature_unowned_work。
建议文案必须基于 work_items 概括交付物，并带上 1–2 个最重要的已累积 constraints/acceptance_criteria，
不得只输出泛化的“建议承接，待确认”。
recovery_context.forbidden_unchanged_repeats 是本次复议的硬输入：只要相同 violation code 仍成立，就不能原样重复被拒动作。
特别是 AGENT_DISPATCH_REQUIRES_EXECUTION_AUTHORITY：只有显式推荐、完整 user_defined Agent 交接确认或已有权批准的交接才考虑一次 suggest_agent_task；
普通需求收集即使字段齐全也 defer/wait_human；人类已承接则静默。不要再次输出同一个 dispatch_agent。
""".strip()

ActionRevision = ActionDecisionEnvelope

ACTION_REVISION_SCHEMA = ACTION_ENVELOPE_SCHEMA

async def revise_action_proposals(
    payload: dict[str, Any],
    observation: UnifiedMessageObservationV6,
    *,
    model: str,
    force_mock: bool,
) -> tuple[ActionDecisionEnvelope, dict[str, Any]]:
    def parse(raw: str) -> ActionRevision:
        try:
            text = normalize_json_output(raw)
        except (json.JSONDecodeError, ValueError):
            text = repair_common_structured_json_syntax(raw)
        result = parse_action_envelope_data(json.loads(text))
        if result.message_id != observation.message_id:
            raise ValueError("action_revision_message_id_mismatch")
        validate_action_grounding(
            result, observation,
            allowed_evidence_message_ids=action_evidence_ids(payload),
            recent_interventions=payload.get("recent_interventions") or [],
            action_payload=payload,
        )
        validate_graph_handoff_confirmation(result, observation, payload)
        return result

    result, meta = await run_structured_skill(
        payload,
        instructions=ACTION_REVISION_INSTRUCTIONS,
        output_name="gm_agent_action_revision_v6",
        output_schema=scoped_revision_schema(observation, payload),
        parse_output=parse,
        model=model,
        force_mock=force_mock,
        mock_factory=lambda _payload: mock_action_envelope(
            observation.message_id,
            observation.participation,
            observation.proposals,
        ),
        tool_description="Revise only rejected GM Agent action proposals.",
        # A revision is already an exceptional path.  Permit one bounded
        # schema-feedback retry so providers that omit a conditionally
        # required nested field (for example suggestion target_agent_refs)
        # can correct the typed proposal instead of losing the interaction.
        retry_limit=1,
        retry_structured_output=True,
    )
    meta["intervention_disposition"] = result.intervention_disposition
    meta["action_decision_contract_version"] = "6.1"
    return result, meta


def needs_action_revision(
    plan: Any,
) -> bool:
    if plan.status in {"STALE", "REJECT"}:
        return False
    rejected = [
        verdict
        for verdict in plan.verdicts
        if verdict.proposal_kind in {"interaction", "execution"}
        and verdict.verdict != "ACCEPT"
    ]
    immutable_readiness = {
        "AUTONOMOUS_EXECUTION_BOUNDARY_INCOMPLETE", "EXECUTION_NOT_READY",
    }
    if rejected and all(
        bool(codes := {item.code for item in verdict.violations})
        and codes.issubset(immutable_readiness)
        for verdict in rejected
    ):
        # Keep the semantic state update, reject the premature side effect and
        # wait for another message. A revision cannot manufacture the missing
        # boundary and used to turn this into noisy clarification text.
        return False
    if rejected and all(
        "TARGET_AGENT_NOT_FOUND" in {
            item.code for item in verdict.violations
        }
        and {item.code for item in verdict.violations}.issubset({
            "TARGET_AGENT_NOT_FOUND",
            *immutable_readiness,
        })
        for verdict in rejected
    ):
        # Identity is closed-world. A retry cannot turn a human or invented
        # name into an Agent and previously produced a redundant group recap.
        return False
    return action_rejection_count(plan) > 0


def action_rejection_count(plan: Any) -> int:
    return sum(
        verdict.proposal_kind in {"interaction", "execution"}
        and verdict.verdict != "ACCEPT"
        for verdict in plan.verdicts
    )


def build_action_revision_payload(
    message: Any,
    observation: Any,
    plan: Any,
    recent_messages: list[dict[str, Any]],
    group_members: list[dict[str, Any]],
    work_items: list[dict[str, Any]],
    formation_policy: str,
    trusted_runtime_facts: dict[str, Any] | None = None,
    recent_interventions: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "current_message": message.model_dump(by_alias=True),
        "recent_messages": compact_recent_messages(recent_messages),
        "recent_interventions": compact_recent_interventions(
            recent_interventions or []
        ),
        "group_directory": compact_group_directory(
            group_members,
            current_actor_refs=tuple(filter(None, (
                getattr(message, "author", None),
                getattr(message, "author_id", None),
            ))),
        ),
        "work_items": compact_work_items(work_items, observation),
        "policy_context": {"formation_policy": formation_policy},
        "trusted_action_facts": trusted_runtime_facts or {},
        "collaboration_context": build_collaboration_context(
            observation,
            work_items,
            trusted_runtime_facts or {},
        ),
        "immutable_observation": observation.model_dump(mode="json"),
        "rejected_verdicts": [
            verdict.model_dump(mode="json")
            for verdict in plan.verdicts
            if verdict.proposal_kind in {"interaction", "execution"}
            and verdict.verdict != "ACCEPT"
        ],
        "recovery_context": build_action_recovery_context(plan),
    }


__all__ = [
    "ACTION_REVISION_INSTRUCTIONS",
    "ACTION_REVISION_SCHEMA",
    "action_rejection_count",
    "build_action_revision_payload",
    "merge_revision_meta",
    "needs_action_revision",
    "revise_action_proposals",
]
