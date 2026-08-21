from __future__ import annotations

"""One typed, deterministic authority for GM's outward action.

The semantic model reports observations.  This compiler consumes only those
typed observations plus directory/persistence projections; it never reads the
source utterance and never repairs task facts.  Exactly one verdict is emitted
for the effect layer.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Iterable

from ...group_member_policy import (
    resolve_agent_for_capabilities,
    resolve_agent_reference,
)
from ...schema import GmAgentDecision, IntentResult, split_gm_action
from ...task_capabilities import capability_requirements_for_task_kind
from ...task_readiness import score_task_readiness


@dataclass(frozen=True, slots=True)
class DecisionPolicyInput:
    formation_policy: str
    group_members: tuple[dict[str, Any], ...]
    explicit_execution_target: str | None = None
    explicit_execution_targets: tuple[str, ...] = ()
    explicit_handoff_evidence: bool = False
    authorized_confirmation_delta_indexes: tuple[int, ...] = ()
    authorized_execution_delta_indexes: tuple[int, ...] = ()
    authorized_autonomy_request_delta_indexes: tuple[int, ...] = ()
    recent_decisions: tuple[dict[str, Any], ...] = ()
    available_work_items: tuple[dict[str, Any], ...] = ()
    read_only_assistance: dict[str, Any] | None = None
    now: datetime | None = None


@dataclass(frozen=True, slots=True)
class DecisionVerdict:
    action: str
    target_scope: str
    message_draft: str | None
    reason: str
    reason_codes: tuple[str, ...]
    confidence: float
    selected_agent: str | None = None
    selected_agents_by_delta: tuple[str | None, ...] = ()
    execution_readiness: tuple[dict[str, Any], ...] = ()

    @property
    def should_speak(self) -> bool:
        return bool(self.message_draft) and self.action not in {
            "silence", "hold", "create_agent_task"
        }

    def to_dict(self) -> dict[str, Any]:
        external, internal = split_gm_action(self.action)
        return {
            "action": self.action,
            "external_action": external,
            "internal_policy": internal,
            "target_scope": self.target_scope,
            "message_draft": self.message_draft,
            "reason": self.reason,
            "reason_codes": list(self.reason_codes),
            "confidence": self.confidence,
            "selected_agent": self.selected_agent,
            "selected_agents_by_delta": list(self.selected_agents_by_delta),
            "execution_readiness": [
                dict(item) for item in self.execution_readiness
            ],
            "should_speak": self.should_speak,
        }


def compile_decision_verdict(
    result: IntentResult,
    value: DecisionPolicyInput,
) -> DecisionVerdict:
    signal = dict(result.canonical_collaboration_signal or {})
    signal_kind = str(signal.get("kind") or "none")
    execution = result.execution_decision
    deltas = [
        item for item in result.canonical_task_deltas
        if isinstance(item, dict)
    ]
    # Do not fall back from execution authority to the legacy formation/
    # confirmation index.  An empty execution set is meaningful: it says that
    # the observation may form or update a Task but must not dispatch it.
    authorized_execution_indexes = set(
        value.authorized_execution_delta_indexes
    )
    authorized_autonomy_request_indexes = set(
        value.authorized_autonomy_request_delta_indexes
    )

    deterministic_answer = _deterministic_answer(result, value.now)
    if deterministic_answer:
        return DecisionVerdict(
            action="group_sync",
            target_scope="group",
            message_draft=deterministic_answer,
            reason="精确只读查询可由确定性能力直接回答。",
            reason_codes=("collaboration_value", "no_state_change"),
            confidence=1.0,
        )

    if value.read_only_assistance:
        assistance = value.read_only_assistance
        return DecisionVerdict(
            action="direct_answer",
            target_scope="group",
            message_draft=str(assistance.get("content") or "").strip(),
            reason="类型化只读问题命中群内能力目录的安全首答策略。",
            # Capability-profile diagnostics are preserved in policy metadata;
            # the public decision contract uses its stable vocabulary.
            reason_codes=("collaboration_value", "context_reference"),
            confidence=0.96,
            selected_agent=str(
                assistance.get("target_agent") or ""
            ).strip() or None,
        )

    if signal_kind == "blocking_ambiguity" and _is_material_downstream_blocker(
        signal,
        deltas,
    ):
        blocker = _downstream_blocker_label(signal, deltas)
        return DecisionVerdict(
            action="risk_reminder",
            target_scope=str(signal.get("target_scope") or "group"),
            message_draft=(
                f"{blocker}尚未到位，已阻塞下游交付；请明确提供方和补齐时间。"
            ),
            reason="现有工作缺少会直接阻塞下游交付的关键输入。",
            reason_codes=("risk_or_blocker", "downstream_dependency_impact"),
            confidence=max(float(signal.get("confidence") or 0), 0.9),
        )
    if signal_kind == "blocking_ambiguity" and _signal_requires_immediate_reply(
        signal,
        deltas,
    ):
        missing = "、".join(
            str(item) for item in signal.get("blocking_fields") or []
        ) or "关键条件"
        return DecisionVerdict(
            action="ask_clarification",
            target_scope=str(signal.get("target_scope") or "group"),
            message_draft=f"继续处理前还需要确认：{missing}。请补充或由负责人定稿。",
            reason="类型化协作信号表明缺少会阻断执行的必要条件。",
            reason_codes=("missing_required_fields", "requires_human_confirmation"),
            confidence=max(float(signal.get("confidence") or 0), 0.9),
        )
    if signal_kind == "material_risk" and _signal_requires_immediate_reply(
        signal,
        deltas,
    ):
        return DecisionVerdict(
            action="risk_reminder",
            target_scope=str(signal.get("target_scope") or "group"),
            message_draft="这里存在尚未解除的关键风险，请负责人确认处置边界后再继续执行。",
            reason="类型化协作信号报告了实质性风险。",
            reason_codes=("risk_or_blocker", "requires_human_confirmation"),
            confidence=max(float(signal.get("confidence") or 0), 0.9),
        )
    if signal_kind == "coordination_change" and _coordination_requires_reply(
        signal,
        deltas,
    ):
        return DecisionVerdict(
            action="group_sync",
            target_scope=str(signal.get("target_scope") or "group"),
            message_draft="相关分工或依赖发生变化，请受影响成员同步确认后再按新安排推进。",
            reason="类型化协作信号表明跨成员安排需要同步。",
            reason_codes=("collaboration_value", "downstream_dependency_impact"),
            confidence=max(float(signal.get("confidence") or 0), 0.86),
        )

    if execution.request_target == "human_group" and execution.action == "skip":
        return _silence("消息明确面向群内成员，GM 不抢答。")

    if execution.action == "execute_agent":
        actionable_request = bool(
            deltas
            or any(
                act.act_type in {"question", "request", "refine", "confirm", "approve"}
                for act in result.message_acts
            )
        )
        if not actionable_request:
            return _silence(
                "消息是回答或告知，不构成新的 Agent 执行请求。"
            )
        high_risk = any(
            act.requested_effect in {"privileged", "destructive"}
            for act in result.message_acts
        )
        if high_risk:
            return DecisionVerdict(
                action="private_confirm",
                target_scope="private",
                message_draft="该请求涉及高权限或不可逆操作，请授权人确认范围后再执行。",
                reason="执行请求已识别，但外部效果权限尚未得到独立确认。",
                reason_codes=(
                    "requires_human_confirmation",
                    "unauthorized_sensitive_change",
                ),
                confidence=0.98,
            )

        selected_agents = _select_agents_by_delta(
            result,
            value.group_members,
            explicit_execution_target=value.explicit_execution_target,
            explicit_execution_targets=value.explicit_execution_targets,
            available_work_items=value.available_work_items,
        )
        selected_agent = _first_selected_agent(selected_agents)
        confirmed = any(
            str(delta.get("formation_signal") or "none") == "task_confirmed"
            for delta in deltas
        )
        execution_readiness = evaluate_delta_readiness(
            deltas,
            group_members=value.group_members,
            selected_agents_by_delta=selected_agents,
            available_work_items=value.available_work_items,
        )
        execution_readiness = _apply_scoped_handoff_readiness(
            deltas,
            selected_agents,
            execution_readiness,
            allow_new_intent=True,
        )
        all_confirmed_runnable = _all_confirmed_actionable_runnable(
            execution_readiness
        )
        scoped_handoff_items = [
            item for item in execution_readiness
            if item.get("readiness_contract") in {
                "scoped_agent_handoff.v1",
                "explicit_agent_handoff.v1",
            }
        ]
        scoped_handoff_runnable = bool(
            scoped_handoff_items
            and all(
                item.get("actionable")
                and item.get("is_runnable")
                and item.get("selected_agent")
                for item in scoped_handoff_items
            )
        )
        actionable_indexes = {
            int(item.get("delta_index"))
            for item in execution_readiness
            if isinstance(item.get("delta_index"), int)
            and item.get("actionable")
            and item.get("is_runnable")
            and item.get("selected_agent")
            and (
                item.get("formation_signal") == "task_confirmed"
                or item.get("readiness_contract") in {
                    "scoped_agent_handoff.v1",
                    "explicit_agent_handoff.v1",
                }
            )
        }
        execution_authorized = bool(
            actionable_indexes
            and actionable_indexes.issubset(authorized_execution_indexes)
        )
        can_form = bool(
            deltas
            and (
                (confirmed and all_confirmed_runnable)
                or scoped_handoff_runnable
            )
            and execution_authorized
            and value.formation_policy == "auto_authorized"
            and (
                _all_confirmed_deltas_have_agents(deltas, selected_agents)
                if confirmed and not scoped_handoff_runnable
                else all(
                    item.get("selected_agent") is not None
                    for item in scoped_handoff_items
                )
            )
        )
        if can_form:
            return DecisionVerdict(
                action="create_agent_task",
                target_scope="agent_only",
                message_draft=None,
                reason="明确 Agent 请求已形成可持久化工作，由执行层创建规划信封。",
                reason_codes=(
                    "authorized_decision",
                    "agent_handoff_requested",
                    "autonomous_safe_execution",
                    "group_autonomy_policy",
                ),
                confidence=max(execution.confidence, 0.9),
                selected_agent=selected_agent,
                selected_agents_by_delta=selected_agents,
                execution_readiness=execution_readiness,
            )
        if deltas:
            missing = sorted({
                str(field)
                for item in execution_readiness
                for field in item.get("missing_fields") or []
                if str(field or "").strip()
            })
            return DecisionVerdict(
                action="suggest_agent_task",
                target_scope="group",
                message_draft=(
                    "我已识别出这项工作；继续执行前还需要补齐："
                    + "、".join(missing)
                    + "。"
                    if missing
                    else "我已识别出这项工作；当前先保留为候选，补齐确认或执行条件后即可交给合适的 Agent。"
                ),
                reason="工作语义存在，但统一可执行性合同尚未全部满足。",
                reason_codes=(
                    "agent_handoff_requested",
                    "requires_human_confirmation",
                    "missing_required_fields",
                ),
                confidence=max(execution.confidence, 0.82),
                selected_agent=selected_agent,
                selected_agents_by_delta=selected_agents,
                execution_readiness=execution_readiness,
            )
        # A direct read-only or one-shot Agent request need not manufacture a
        # durable TaskDelta. It still requires a concrete execution target;
        # the effect layer must never discover that prerequisite too late.
        if selected_agent is None:
            return DecisionVerdict(
                action="suggest_agent_task",
                target_scope="group",
                message_draft="我识别到了执行请求，但群内还没有匹配到可执行的 Agent，请先确认由谁承接。",
                reason="直接执行请求缺少可验证的群内 Agent 目标。",
                reason_codes=(
                    "agent_handoff_requested",
                    "missing_required_fields",
                ),
                confidence=max(execution.confidence, 0.9),
            )
        return DecisionVerdict(
            action="create_agent_task",
            target_scope="agent_only",
            message_draft=None,
            reason="明确 Agent 请求属于即时执行，不需要形成持久任务状态。",
            reason_codes=("authorized_decision", "agent_handoff_requested"),
            confidence=max(execution.confidence, 0.86),
            selected_agent=selected_agent,
        )

    if signal_kind == "agent_handoff" and deltas:
        selected_agents = _select_agents_by_delta(
            result,
            value.group_members,
            explicit_execution_target=value.explicit_execution_target,
            explicit_execution_targets=value.explicit_execution_targets,
            available_work_items=value.available_work_items,
        )
        selected_agent = _first_selected_agent(selected_agents)
        execution_readiness = evaluate_delta_readiness(
            deltas,
            group_members=value.group_members,
            selected_agents_by_delta=selected_agents,
            available_work_items=value.available_work_items,
        )
        execution_readiness = _apply_scoped_handoff_readiness(
            deltas,
            selected_agents,
            execution_readiness,
        )
        runnable = _all_confirmed_actionable_runnable(execution_readiness)
        explicit_human_owner = _has_explicit_human_owner(
            result,
            value.group_members,
        )
        if explicit_human_owner:
            return _silence("工作已由群内人类成员明确承接，GM 不重复派发。")
        explicit_agent_owner = _has_explicit_agent_owner(
            result,
            value.group_members,
        )
        explicit_handoff_authority = bool(
            value.explicit_handoff_evidence
            or value.explicit_execution_target
            or value.explicit_execution_targets
            or explicit_agent_owner
        )
        confirmed_after_discussion = _has_authorized_execution_confirmation(
            deltas, "explicit_task_confirmation",
            authorized_indexes=tuple(authorized_execution_indexes),
        )
        explicit_handoff_request = (
            "agent_handoff_requested"
            in {str(item) for item in signal.get("reason_codes") or []}
        )
        dispatchable_indexes = _eligible_handoff_delta_indexes(
            deltas,
            selected_agents,
            execution_readiness,
        )
        fully_typed_authorized_handoff = bool(
            dispatchable_indexes
            and set(dispatchable_indexes).issubset(
                authorized_execution_indexes
            )
            and all(
                str(deltas[index].get("formation_signal") or "")
                == "task_confirmed"
                for index in dispatchable_indexes
            )
        )
        if (
            value.formation_policy == "auto_authorized"
            and dispatchable_indexes
            and set(dispatchable_indexes).issubset(
                authorized_execution_indexes
            )
            and (
                explicit_handoff_authority
                or fully_typed_authorized_handoff
            )
            and (
                explicit_agent_owner
                or explicit_handoff_request
                or fully_typed_authorized_handoff
            )
        ):
            return DecisionVerdict(
                action="create_agent_task",
                target_scope="agent_only",
                message_draft=None,
                reason="已确认的低风险工作具备 Agent 承接信号和完整执行条件。",
                reason_codes=(
                    "authorized_decision",
                    "agent_handoff_requested",
                    "autonomous_safe_execution",
                    "group_autonomy_policy",
                ),
                confidence=max(float(signal.get("confidence") or 0), 0.9),
                selected_agent=selected_agent,
                selected_agents_by_delta=selected_agents,
                execution_readiness=execution_readiness,
            )
        research_handoff = any(
            str(delta.get("task_kind") or "") == "research"
            for delta in deltas
        )
        if (
            confirmed_after_discussion
            and research_handoff
            and runnable
            and selected_agent is not None
        ):
            return DecisionVerdict(
                action="suggest_agent_task",
                target_scope="group",
                message_draft="任务条件已经收敛，我可以交给群内合适的 Agent 执行。",
                reason="讨论后的明确确认形成了可执行工作，适合提供一次 Agent 承接建议。",
                reason_codes=(
                    "agent_handoff_requested",
                    "explicit_task_confirmation",
                ),
                confidence=0.9,
                selected_agent=selected_agent,
                selected_agents_by_delta=selected_agents,
                execution_readiness=execution_readiness,
            )
        if selected_agent is None:
            return _silence("没有唯一可验证的 Agent 承接者，不向群内输出猜测性建议。")
        return DecisionVerdict(
            action="silence",
            target_scope="agent_only",
            message_draft=None,
            reason="Agent 承接价值只是语义观察；尚无派发授权或讨论收敛证据。",
            reason_codes=("no_state_change",),
            confidence=1.0,
            selected_agent=selected_agent,
            selected_agents_by_delta=selected_agents,
            execution_readiness=execution_readiness,
        )

    # An explicit, confirmed and runnable low-risk work request does not need
    # the user to name an Agent.  FormationPolicy owns whether it becomes a
    # Task; this policy independently chooses a capable group Agent.  An
    # explicit human owner suppresses autonomous dispatch.
    if deltas and value.formation_policy == "auto_authorized":
        confirmed = any(
            str(delta.get("formation_signal") or "none") == "task_confirmed"
            for delta in deltas
        )
        high_risk = any(
            act.requested_effect in {"privileged", "destructive"}
            for act in result.message_acts
        )
        selected_agents = _select_agents_by_delta(
            result,
            value.group_members,
            explicit_execution_target=value.explicit_execution_target,
            explicit_execution_targets=value.explicit_execution_targets,
            available_work_items=value.available_work_items,
        )
        selected_agent = _first_selected_agent(selected_agents)
        execution_readiness = evaluate_delta_readiness(
            deltas,
            group_members=value.group_members,
            selected_agents_by_delta=selected_agents,
            available_work_items=value.available_work_items,
        )
        runnable = _all_confirmed_actionable_runnable(execution_readiness)
        confirmed_after_discussion = _has_authorized_execution_confirmation(
            deltas, "explicit_task_confirmation",
            authorized_indexes=tuple(authorized_execution_indexes),
        )
        raw_eligible_indexes = _eligible_confirmed_delta_indexes(
            deltas,
            selected_agents,
            execution_readiness,
        )
        eligible_indexes = tuple(
            index for index in raw_eligible_indexes
            if index in authorized_execution_indexes
        )
        orchestration_work = any(
            str(delta.get("task_kind") or "") in {
                "coordination_project", "multi_agent_project"
            }
            for delta in deltas
        )
        multi_work_request = len([
            delta for delta in deltas
            if str(delta.get("formation_signal") or "") == "task_confirmed"
            and _delta_is_actionable(delta)
        ]) > 1
        autonomy_scope = bool(orchestration_work or multi_work_request)
        effective_orchestration_authority = {
            *authorized_execution_indexes,
            *(
                authorized_autonomy_request_indexes
                if autonomy_scope else set()
            ),
        }
        orchestration_indexes = tuple(
            index
            for index in raw_eligible_indexes
            if index in effective_orchestration_authority
        )
        if (
            confirmed
            and not high_risk
            and orchestration_indexes
            and set(raw_eligible_indexes).issubset(
                effective_orchestration_authority
            )
            and not _has_explicit_human_owner(result, value.group_members)
            and (orchestration_work or multi_work_request)
        ):
            system_planning = any(
                bool(item.get("system_planning_ready"))
                for item in execution_readiness
                if int(item.get("delta_index") or 0)
                in orchestration_indexes
            )
            return DecisionVerdict(
                action="create_agent_task",
                target_scope="agent_only",
                message_draft=None,
                reason="已确认的多工作或统筹工作可由能力目录确定性分派。",
                reason_codes=(
                    "authorized_decision",
                    "autonomous_safe_execution",
                    "group_autonomy_policy",
                    *(("system_planning_requested",) if system_planning else ()),
                ),
                confidence=0.9,
                selected_agent=selected_agent,
                selected_agents_by_delta=selected_agents,
                execution_readiness=execution_readiness,
            )

        # A complete first-turn request is valuable work evidence but not a
        # dispatch authorization. Offer one bounded suggestion only for a new
        # independent work item; updates to an incident/candidate remain quiet
        # until an authorized commitment arrives.
        request_only_indexes = [
            index for index, delta in enumerate(deltas)
            if str(delta.get("execution_commitment") or "none")
            == "request_only"
            and str(delta.get("link_type") or "") == "new_intent"
            and str(delta.get("formation_signal") or "")
            == "task_confirmed"
            and index < len(selected_agents)
            and selected_agents[index] is not None
            and any(
                int(item.get("delta_index") or -1) == index
                and item.get("actionable")
                and item.get("is_runnable")
                for item in execution_readiness
            )
        ]
        if (
            request_only_indexes
            and not high_risk
            and not _has_explicit_human_owner(result, value.group_members)
        ):
            return DecisionVerdict(
                action="suggest_agent_task",
                target_scope="group",
                message_draft=(
                    "这项需求已经足够清晰，我可以交给群内匹配的 Agent；"
                    "你确认后我再派发。"
                ),
                reason=(
                    "新工作规格已完整，但当前消息只是交付请求，不是立即执行授权。"
                ),
                reason_codes=(
                    "agent_handoff_requested",
                    "requires_human_confirmation",
                    "request_is_not_execution_authorization",
                ),
                confidence=0.9,
                selected_agent=selected_agent,
                selected_agents_by_delta=selected_agents,
                execution_readiness=execution_readiness,
            )
        confirmed_actionable_indexes = [
            index for index, delta in enumerate(deltas)
            if str(delta.get("formation_signal") or "") == "task_confirmed"
            and _delta_is_actionable(delta)
        ]
        converged_incident = bool(
            len(confirmed_actionable_indexes) == 1
            and (incident_index := confirmed_actionable_indexes[0])
            < len(selected_agents)
            and selected_agents[incident_index] is not None
            and incident_index in eligible_indexes
            and str(deltas[incident_index].get("task_kind") or "")
            == "incident_response"
            and str(deltas[incident_index].get("link_type") or "")
            in {"candidate", "task"}
            and {
                "explicit_task_confirmation", "natural_execution_commitment",
            }.intersection({
                str(code)
                for code in deltas[incident_index].get("reason_codes") or []
            })
        )
        if (
            converged_incident
            and not high_risk
            and not _has_explicit_human_owner(result, value.group_members)
        ):
            return DecisionVerdict(
                action="create_agent_task",
                target_scope="agent_only",
                message_draft=None,
                reason="已收敛的低风险故障处置具备明确 Agent 能力与执行条件。",
                reason_codes=(
                    "authorized_decision",
                    "autonomous_safe_execution",
                    "group_autonomy_policy",
                    "natural_execution_commitment",
                ),
                confidence=0.92,
                selected_agent=selected_agent,
                selected_agents_by_delta=selected_agents,
                execution_readiness=execution_readiness,
            )
        if (
            confirmed
            and not high_risk
            and runnable
            and _all_confirmed_deltas_have_agents(deltas, selected_agents)
            and not _has_explicit_human_owner(result, value.group_members)
            and (
                confirmed_after_discussion
                or _has_converged_research_spec(
                    deltas, execution_readiness,
                )
            )
            and any(
                str(delta.get("task_kind") or "") == "research"
                for delta in deltas
            )
        ):
            return DecisionVerdict(
                action="suggest_agent_task",
                target_scope="group",
                message_draft="任务条件已经确认，我可以按群内能力交给合适的 Agent 执行。",
                reason="讨论收敛后的工作已可执行，系统提供一次能力匹配建议。",
                reason_codes=(
                    "agent_handoff_requested",
                    "explicit_task_confirmation",
                ),
                confidence=0.9,
                selected_agent=selected_agent,
                selected_agents_by_delta=selected_agents,
                execution_readiness=execution_readiness,
            )

    # Task extraction and outward interruption are deliberately independent.
    # Quietly persisting a candidate/task is the normal path for an ordinary
    # work request that has no collaboration obligation.
    return _silence(
        "没有类型化协作义务或明确 Agent 执行请求；仅更新工作状态。"
        if deltas else "未观察到需要 GM 介入的动作。"
    )


def apply_decision_verdict(
    result: IntentResult,
    verdict: DecisionVerdict,
) -> None:
    external, internal = split_gm_action(verdict.action)
    result.gm_agent_decision = GmAgentDecision(
        action=verdict.action,  # type: ignore[arg-type]
        external_action=external,  # type: ignore[arg-type]
        internal_policy=internal,  # type: ignore[arg-type]
        target_scope=verdict.target_scope,  # type: ignore[arg-type]
        message_draft=verdict.message_draft,
        reason=verdict.reason,
        reason_codes=list(verdict.reason_codes),  # type: ignore[arg-type]
        confidence=verdict.confidence,
    )
    result.should_gm_agent_speak = verdict.should_speak
    result.collaboration_intents = []


def _select_agents_by_delta(
    result: IntentResult,
    members: Iterable[dict[str, Any]],
    *,
    explicit_execution_target: str | None,
    explicit_execution_targets: tuple[str, ...] = (),
    available_work_items: tuple[dict[str, Any], ...] = (),
) -> tuple[str | None, ...]:
    member_list = list(members)
    explicit_target = resolve_agent_reference(
        member_list,
        explicit_execution_target,
    )
    per_act_targets = tuple(
        resolve_agent_reference(member_list, item)
        for item in explicit_execution_targets
    )
    deltas = [
        item for item in result.canonical_task_deltas
        if isinstance(item, dict)
    ]
    message_required = {
        str(capability)
        for act in result.message_acts
        for capability in act.required_capabilities
        if str(capability or "").strip()
    }
    selections: list[str | None] = []
    for delta_index, delta in enumerate(deltas):
        owners = [
            str(op.get("value") or "")
            for op in delta.get("field_ops") or []
            if isinstance(op, dict) and op.get("field") == "owner"
        ]
        owner_target = next((
            resolved
            for owner in owners
            if (resolved := resolve_agent_reference(member_list, owner))
        ), None)
        if owner_target:
            selections.append(owner_target)
            continue
        required = {
            str(item).strip()
            for item in delta.get("required_capabilities") or []
            if str(item or "").strip()
        }
        if not required:
            seed = _existing_work_seed(delta, available_work_items)
            required.update(
                str(item).strip()
                for item in seed.get("required_capabilities") or []
                if str(item or "").strip()
            )
        required.update(capability_requirements_for_task_kind(
            delta.get("task_kind")
        ))
        if len(deltas) == 1:
            required.update(message_required)
        selections.append(
            resolve_agent_for_capabilities(member_list, sorted(required))
            or (
                per_act_targets[delta_index]
                if delta_index < len(per_act_targets)
                else None
            )
            or (explicit_target if len(deltas) == 1 else None)
            or (
                _sole_agent_reference(member_list)
                if len(deltas) == 1 and not required
                else None
            )
        )
    if selections:
        return tuple(selections)
    return (explicit_target,) if explicit_target else ()


def _first_selected_agent(values: tuple[str | None, ...]) -> str | None:
    return next((item for item in values if item), None)


def _sole_agent_reference(
    members: list[dict[str, Any]],
) -> str | None:
    agents = [
        member
        for member in members
        if str(
            member.get("actor_type") or member.get("actorType") or ""
        ).casefold() == "agent"
    ]
    if len(agents) != 1:
        return None
    member = agents[0]
    reference = str(
        member.get("id")
        or member.get("displayName")
        or member.get("name")
        or ""
    ).strip()
    return resolve_agent_reference(members, reference) if reference else None


def _all_confirmed_deltas_have_agents(
    deltas: list[dict[str, Any]],
    selected_agents: tuple[str | None, ...],
) -> bool:
    confirmed_indexes = [
        index
        for index, delta in enumerate(deltas)
        if str(delta.get("formation_signal") or "none") == "task_confirmed"
        and _delta_is_actionable(delta)
    ]
    return bool(confirmed_indexes) and all(
        index < len(selected_agents) and selected_agents[index] is not None
        for index in confirmed_indexes
    )


def _eligible_confirmed_delta_indexes(
    deltas: list[dict[str, Any]],
    selected_agents: tuple[str | None, ...],
    readiness: tuple[dict[str, Any], ...],
) -> tuple[int, ...]:
    readiness_by_index = {
        int(item.get("delta_index")): item
        for item in readiness
        if isinstance(item.get("delta_index"), int)
    }
    return tuple(
        index
        for index, delta in enumerate(deltas)
        if str(delta.get("formation_signal") or "") == "task_confirmed"
        and bool(readiness_by_index.get(index, {}).get("actionable"))
        and index < len(selected_agents)
        and bool(readiness_by_index.get(index, {}).get("is_runnable"))
        and (
            selected_agents[index] is not None
            or bool(
                readiness_by_index.get(index, {}).get(
                    "system_planning_ready"
                )
            )
        )
    )


def _eligible_handoff_delta_indexes(
    deltas: list[dict[str, Any]],
    selected_agents: tuple[str | None, ...],
    readiness: tuple[dict[str, Any], ...],
) -> tuple[int, ...]:
    readiness_by_index = {
        int(item.get("delta_index")): item
        for item in readiness
        if isinstance(item.get("delta_index"), int)
    }
    return tuple(
        index
        for index, _delta in enumerate(deltas)
        if index < len(selected_agents)
        and selected_agents[index] is not None
        and bool(readiness_by_index.get(index, {}).get("actionable"))
        and bool(readiness_by_index.get(index, {}).get("is_runnable"))
    )


def _all_confirmed_actionable_runnable(
    readiness: tuple[dict[str, Any], ...],
) -> bool:
    confirmed = [
        item for item in readiness
        if item.get("formation_signal") == "task_confirmed"
        and item.get("actionable")
    ]
    return bool(confirmed) and all(item.get("is_runnable") for item in confirmed)


def _has_converged_research_spec(
    deltas: list[dict[str, Any]],
    readiness: tuple[dict[str, Any], ...],
) -> bool:
    """A safe suggestion needs specification convergence, not dispatch power."""

    readiness_by_index = {
        int(item.get("delta_index")): item
        for item in readiness
        if isinstance(item.get("delta_index"), int)
    }
    for index, delta in enumerate(deltas):
        if (
            str(delta.get("task_kind") or "") != "research"
            or str(delta.get("formation_signal") or "") != "task_confirmed"
            or str(delta.get("link_type") or "") not in {
                "candidate", "task",
            }
        ):
            continue
        item = readiness_by_index.get(index, {})
        if not item.get("actionable") or not item.get("is_runnable"):
            continue
        fields = {
            str(operation.get("field") or "")
            for operation in delta.get("field_ops") or []
            if isinstance(operation, dict)
        }
        # A deliverable-only refinement is common mid-discussion and should
        # not trigger a premature suggestion.  A deadline on an already
        # runnable research track is the stable typed convergence boundary.
        if "deadline" in fields:
            return True
    return False


def _delta_is_actionable(delta: dict[str, Any]) -> bool:
    return bool(
        delta.get("field_ops")
        or delta.get("user_execution_plan")
        or str(delta.get("execution_commitment") or "none") in {
            "proposer_commitment", "approver_confirmation",
            "agent_handoff", "cancellation",
        }
        or str(delta.get("event_type") or "") in {
            "cancel", "assign", "deadline_change", "block",
            "approval_required", "complete",
        }
    )


def _apply_scoped_handoff_readiness(
    deltas: list[dict[str, Any]],
    selected_agents: tuple[str | None, ...],
    readiness: tuple[dict[str, Any], ...],
    *,
    allow_new_intent: bool = False,
) -> tuple[dict[str, Any], ...]:
    """Authorize a bounded typed sub-action, never an incomplete parent."""

    actionable_fields = {
        "objective", "deliverable", "scope", "inputs", "execution_steps",
    }
    updated: list[dict[str, Any]] = []
    for item in readiness:
        projected = dict(item)
        index = int(item.get("delta_index") or 0)
        delta = deltas[index] if 0 <= index < len(deltas) else {}
        fields = {
            str(operation.get("field") or "")
            for operation in delta.get("field_ops") or []
            if isinstance(operation, dict)
            and operation.get("operation") != "remove"
        }
        scoped_existing = bool(
            str(delta.get("link_type") or "") in {"task", "candidate"}
            and index < len(selected_agents)
            and selected_agents[index] is not None
            and delta.get("required_capabilities")
            and fields.intersection(actionable_fields)
            and delta.get("evidence_message_ids")
        )
        direct_new = bool(
            allow_new_intent
            and str(delta.get("link_type") or "") == "new_intent"
            and str(delta.get("formation_signal") or "") == "task_confirmed"
            and index < len(selected_agents)
            and selected_agents[index] is not None
            and "title" in fields
            and (
                fields.intersection({
                    "objective", "deliverable", "scope", "inputs",
                    "execution_steps",
                })
                or (
                    str(delta.get("work_relation") or "") == "child_work"
                    and str(delta.get("parent_link_type") or "")
                    in {"goal", "candidate", "task"}
                    and str(delta.get("parent_link_id") or "").strip()
                    and "explicit_deliverable"
                    in {str(code) for code in delta.get("reason_codes") or []}
                )
            )
            and delta.get("evidence_message_ids")
        )
        if scoped_existing or direct_new:
            projected.update({
                "score": 100,
                "is_runnable": True,
                "missing_fields": [],
                "readiness_contract": (
                    "explicit_agent_handoff.v1"
                    if direct_new
                    else "scoped_agent_handoff.v1"
                ),
                "scoped_parent_work": scoped_existing,
            })
        updated.append(projected)
    return tuple(updated)


def _has_explicit_human_owner(
    result: IntentResult,
    members: Iterable[dict[str, Any]],
) -> bool:
    member_list = list(members)
    owners = [
        str(operation.get("value") or "").strip()
        for delta in result.canonical_task_deltas
        if isinstance(delta, dict)
        for operation in delta.get("field_ops") or []
        if isinstance(operation, dict)
        and operation.get("field") == "owner"
        and str(operation.get("value") or "").strip()
    ]
    return any(
        resolve_agent_reference(member_list, owner) is None
        for owner in owners
    )


def _has_explicit_agent_owner(
    result: IntentResult,
    members: Iterable[dict[str, Any]],
) -> bool:
    member_list = list(members)
    owners = [
        str(operation.get("value") or "").strip()
        for delta in result.canonical_task_deltas
        if isinstance(delta, dict)
        for operation in delta.get("field_ops") or []
        if isinstance(operation, dict)
        and operation.get("field") == "owner"
        and str(operation.get("value") or "").strip()
    ]
    return bool(owners) and all(
        resolve_agent_reference(member_list, owner) is not None
        for owner in owners
    )


def _has_reason_code(deltas: list[dict[str, Any]], code: str) -> bool:
    return any(
        code in {str(item) for item in delta.get("reason_codes") or []}
        for delta in deltas
    )


def _has_authorized_reason_code(
    deltas: list[dict[str, Any]],
    code: str,
    *,
    authorized_indexes: tuple[int, ...],
) -> bool:
    authorized = set(authorized_indexes)
    return any(
        index in authorized
        and code in {str(item) for item in delta.get("reason_codes") or []}
        for index, delta in enumerate(deltas)
    )


def _has_authorized_execution_confirmation(
    deltas: list[dict[str, Any]],
    code: str,
    *,
    authorized_indexes: tuple[int, ...],
) -> bool:
    """Distinguish final go-ahead from an authorized fact refinement."""

    authorized = set(authorized_indexes)
    convergence_fields = {"deadline", "owner"}
    for index, delta in enumerate(deltas):
        if index not in authorized:
            continue
        if str(delta.get("execution_commitment") or "none") not in {
            "approver_confirmation", "agent_handoff",
        }:
            continue
        if code not in {
            str(item) for item in delta.get("reason_codes") or []
        } and str(delta.get("execution_commitment") or "") != (
            "approver_confirmation"
        ):
            continue
        fields = {
            str(operation.get("field") or "")
            for operation in delta.get("field_ops") or []
            if isinstance(operation, dict)
        }
        if (
            str(delta.get("link_type") or "") == "new_intent"
            or
            not fields
            or fields.intersection(convergence_fields)
            or str(delta.get("event_type") or "") == "decision"
            or "natural_execution_commitment" in {
                str(item) for item in delta.get("reason_codes") or []
            }
        ):
            return True
    return False


def _signal_requires_immediate_reply(
    signal: dict[str, Any],
    deltas: list[dict[str, Any]],
) -> bool:
    """Prevent a collaboration observation from becoming an automatic reply."""

    confidence = float(signal.get("confidence") or 0)
    urgency = str(signal.get("urgency") or "low")
    existing_work = str(signal.get("work_ref_type") or "none") in {
        "candidate", "task",
    }
    resolved_by_current_authority = any(
        str(delta.get("formation_signal") or "") == "task_rejected"
        or str(delta.get("event_type") or "") == "cancel"
        for delta in deltas
    )
    bounded_by_current_constraint = any(
        str(operation.get("field") or "") == "constraints"
        and operation.get("operation") in {"set", "add", "supersede"}
        for delta in deltas
        for operation in delta.get("field_ops") or []
        if isinstance(operation, dict)
    )
    return bool(
        confidence >= 0.85
        and urgency == "high"
        and (existing_work or not deltas)
        and not resolved_by_current_authority
        and not bounded_by_current_constraint
    )


def _is_material_downstream_blocker(
    signal: dict[str, Any],
    deltas: list[dict[str, Any]],
) -> bool:
    """Escalate a known missing input, not an ordinary unresolved choice."""

    existing_work = str(signal.get("work_ref_type") or "none") in {
        "candidate", "task",
    }
    downstream_impact = any(
        "downstream_dependency_impact" in {
            str(code) for code in delta.get("reason_codes") or []
        }
        for delta in deltas
    )
    return bool(
        existing_work
        and signal.get("blocking_fields")
        and downstream_impact
        and float(signal.get("confidence") or 0) >= 0.65
    )


def _downstream_blocker_label(
    signal: dict[str, Any],
    deltas: list[dict[str, Any]],
) -> str:
    values = [
        str(operation.get("value") or "").strip()
        for delta in deltas
        for operation in delta.get("field_ops") or []
        if isinstance(operation, dict)
        and str(operation.get("value") or "").strip()
        and "downstream_dependency_impact" in {
            str(code) for code in delta.get("reason_codes") or []
        }
    ]
    if values:
        return values[0]
    fields = [
        str(item).strip()
        for item in signal.get("blocking_fields") or []
        if str(item or "").strip()
    ]
    return "、".join(fields) or "关键输入"


def _coordination_requires_reply(
    signal: dict[str, Any],
    deltas: list[dict[str, Any]],
) -> bool:
    if (
        float(signal.get("confidence") or 0) < 0.85
        or str(signal.get("urgency") or "low") not in {"medium", "high"}
    ):
        return False
    delta_index = signal.get("task_delta_index")
    if isinstance(delta_index, int) and 0 <= delta_index < len(deltas):
        return str(deltas[delta_index].get("task_kind") or "") == "calendar_change"
    return bool(
        str(signal.get("work_ref_type") or "none") in {"candidate", "task"}
        and str(signal.get("urgency") or "low") == "high"
        and "downstream_dependency_impact" in {
            str(item) for item in signal.get("reason_codes") or []
        }
    )


def evaluate_delta_readiness(
    deltas: list[dict[str, Any]],
    *,
    group_members: Iterable[dict[str, Any]],
    selected_agent: str | None = None,
    selected_agents_by_delta: tuple[str | None, ...] = (),
    available_work_items: tuple[dict[str, Any], ...] = (),
) -> tuple[dict[str, Any], ...]:
    """Project typed TaskDelta facts into the shared readiness authority."""

    members = list(group_members)
    results: list[dict[str, Any]] = []
    collection_fields = {
        "participants": "participants",
        "scope": "scope",
        "inputs": "inputs",
        "execution_steps": "execution_steps",
        "acceptance_criteria": "acceptance_criteria",
        "constraints": "constraints",
        "dependency": "dependencies",
        "risk": "risks",
    }
    for index, delta in enumerate(deltas):
        actionable = _delta_is_actionable(delta)
        task: dict[str, Any] = _existing_work_seed(
            delta,
            available_work_items,
        )
        declared_task_kind = str(delta.get("task_kind") or "general")
        persisted_task_kind = str(task.get("task_kind") or "general")
        effective_task_kind = (
            persisted_task_kind
            if declared_task_kind == "general"
            and persisted_task_kind != "general"
            else declared_task_kind
        )
        seed_status = str(task.get("status") or "active")
        prospective_active = bool(
            str(delta.get("formation_signal") or "") == "task_confirmed"
            and str(delta.get("event_type") or "") not in {
                "cancel", "complete",
            }
            and seed_status in {
                "pending", "merged", "awaiting_confirmation",
            }
        )
        task.update({
            # A generic update is not evidence that a previously typed work
            # item changed families.  Keeping the persisted family ensures
            # Policy Compiler and the effect adapter evaluate one readiness
            # contract instead of a permissive generic view followed by a
            # stricter persisted view.
            "task_kind": effective_task_kind,
            "status": "active" if prospective_active else seed_status,
            "has_unresolved_conflicts": bool(
                task.get("has_unresolved_conflicts")
            ),
            "evidence_message_ids": list(
                dict.fromkeys([
                    *(task.get("evidence_message_ids") or []),
                    *(delta.get("evidence_message_ids") or []),
                ])
            ),
            "user_execution_plan": (
                delta.get("user_execution_plan")
                or task.get("user_execution_plan")
            ),
        })
        for operation in delta.get("field_ops") or []:
            if not isinstance(operation, dict):
                continue
            field = str(operation.get("field") or "")
            value = operation.get("value")
            if operation.get("operation") == "remove":
                if field in {
                    "title", "objective", "deliverable", "owner", "deadline",
                    "priority",
                }:
                    task.pop(field, None)
                elif field in collection_fields:
                    stored = collection_fields[field]
                    task[stored] = [
                        item for item in task.get(stored) or []
                        if str(item) != str(value)
                    ]
                continue
            if field in {
                "title", "objective", "deliverable", "owner", "deadline",
                "priority",
            }:
                task[field] = value
            elif field in collection_fields and str(value or "").strip():
                task.setdefault(collection_fields[field], []).append(value)
        delta_agent = (
            selected_agents_by_delta[index]
            if index < len(selected_agents_by_delta)
            else selected_agent
        )
        if delta_agent and not str(task.get("owner") or "").strip():
            task["execution_owner"] = delta_agent
        required_capabilities = [
            str(item).strip()
            for item in delta.get("required_capabilities") or []
            if str(item or "").strip()
        ]
        confirmed_actionable_count = sum(
            1
            for candidate in deltas
            if str(candidate.get("formation_signal") or "")
            == "task_confirmed"
            and _delta_is_actionable(candidate)
        )
        system_planning_ready = bool(
            (
                task["task_kind"] in {
                    "coordination_project", "multi_agent_project"
                }
                and (
                    (
                        required_capabilities
                        and _capabilities_collectively_covered(
                            members,
                            required_capabilities,
                        )
                    )
                    or _agent_member_count(members) >= 2
                )
            )
            or (
                confirmed_actionable_count > 1
                and _agent_member_count(members) >= 2
            )
        )
        if system_planning_ready:
            task["reason_codes"] = [
                *(task.get("reason_codes") or []),
                "system_planning_requested",
            ]
        readiness = score_task_readiness(task, members)
        results.append({
            "delta_index": index,
            "actionable": actionable,
            "formation_signal": str(
                delta.get("formation_signal") or "none"
            ),
            "task_kind": task["task_kind"],
            "selected_agent": delta_agent,
            "system_planning_ready": system_planning_ready,
            "score": int(readiness.get("score") or 0),
            "is_runnable": bool(readiness.get("is_runnable")),
            "missing_fields": list(
                readiness.get("missing_fields") or []
            ),
            "readiness_contract": readiness.get("readiness_contract"),
        })
    return tuple(results)


def _capabilities_collectively_covered(
    members: list[dict[str, Any]],
    required_capabilities: list[str],
) -> bool:
    available: set[str] = set()
    for member in members:
        actor_type = str(
            member.get("actor_type") or member.get("actorType") or ""
        ).casefold()
        if actor_type != "agent":
            continue
        metadata = (
            member.get("metadata")
            if isinstance(member.get("metadata"), dict)
            else {}
        )
        for capability in [
            *(member.get("capabilities") or []),
            *(metadata.get("capabilities") or []),
        ]:
            value = (
                capability.get("id")
                if isinstance(capability, dict)
                else capability
            )
            if str(value or "").strip():
                available.add(str(value).strip().casefold())
    return {
        str(item).strip().casefold()
        for item in required_capabilities
    }.issubset(available)


def _agent_member_count(members: list[dict[str, Any]]) -> int:
    return sum(
        1
        for member in members
        if str(
            member.get("actor_type") or member.get("actorType") or ""
        ).casefold() == "agent"
    )


def _existing_work_seed(
    delta: dict[str, Any],
    available_work_items: tuple[dict[str, Any], ...],
) -> dict[str, Any]:
    link_type = str(delta.get("link_type") or "")
    link_id = str(delta.get("link_id") or "")
    if link_type not in {"goal", "candidate", "task"} or not link_id:
        return {}
    record = next((
        item for item in available_work_items
        if str(item.get("_record_type") or "") == link_type
        and str(item.get("id") or "") == link_id
    ), None)
    if not isinstance(record, dict):
        return {}
    event = record.get("event") if isinstance(record.get("event"), dict) else {}
    description = (
        event.get("task_description")
        if isinstance(event.get("task_description"), dict)
        else {}
    )
    seed = dict(record)
    if str(seed.get("status") or "") in {
        "", "open", "pending", "ready", "confirmed", "proposed"
    }:
        seed["status"] = "active"
    for field in (
        "title", "objective", "deliverable", "owner", "participants",
        "deadline", "priority", "scope", "inputs", "execution_steps",
        "acceptance_criteria", "constraints", "dependencies", "risks",
        "user_execution_plan",
    ):
        if seed.get(field) in (None, "", [], {}) and description.get(field) not in (
            None, "", [], {},
        ):
            seed[field] = description[field]
    return seed


def _deterministic_answer(
    result: IntentResult,
    now: datetime | None,
) -> str | None:
    if now is None:
        return None
    keys = {
        str(act.goal_key or "")
        for act in result.message_acts
        if act.semantic_kind == "informational_query"
        and act.requested_effect == "read_only"
    }
    if "date_time_query" not in keys:
        return None
    weekday = "一二三四五六日"[now.weekday()]
    return f"今天是{now:%Y年%m月%d日}，星期{weekday}。"


def _silence(reason: str) -> DecisionVerdict:
    return DecisionVerdict(
        action="silence",
        target_scope="agent_only",
        message_draft=None,
        reason=reason,
        reason_codes=("no_state_change",),
        confidence=1.0,
    )


__all__ = [
    "DecisionPolicyInput",
    "DecisionVerdict",
    "apply_decision_verdict",
    "compile_decision_verdict",
    "evaluate_delta_readiness",
]
