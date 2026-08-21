from __future__ import annotations

"""The sole policy authority for Candidate -> Task formation.

The compiler consumes typed observations and directory/identity verdicts. It
never reads source message text and deliberately separates the right to form a
new low-risk task from rights to mutate shared state or execute external
effects.
"""

from dataclasses import dataclass
from typing import Any, Literal


@dataclass(frozen=True, slots=True)
class FormationPolicyInput:
    policy: Literal["manual", "assisted", "auto_authorized"]
    formation_signal: str
    event_type: str
    link_type: str
    exact_identity: bool
    candidate_is_new: bool
    candidate_has_target_task: bool
    actor_type: str
    directory_mutation_authority: bool
    formation_observation_verified: bool
    reason_codes: frozenset[str]
    substantive_fields: frozenset[str]
    formation_score: int
    readiness_score: int
    readiness_contract: str | None
    runnable: bool
    unresolved_conflicts: bool
    owner_identity_unresolved: bool
    terminal: bool
    execution_commitment: str
    execution_authority_verified: bool


@dataclass(frozen=True, slots=True)
class FormationVerdict:
    should_auto_promote: bool
    signal: str
    formation_authority: bool
    shared_mutation_authority: bool
    external_effect_authority: bool
    formation_ready: bool
    suggestion_ready: bool
    promotion_status: str
    promotion_trigger: str | None
    blockers: tuple[str, ...]
    authority_source: str
    summary: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "should_auto_promote": self.should_auto_promote,
            "signal": self.signal,
            "formation_authority": self.formation_authority,
            "shared_mutation_authority": self.shared_mutation_authority,
            "external_effect_authority": self.external_effect_authority,
            "formation_ready": self.formation_ready,
            "suggestion_ready": self.suggestion_ready,
            "promotion_status": self.promotion_status,
            "promotion_trigger": self.promotion_trigger,
            "blockers": list(self.blockers),
            "authority_source": self.authority_source,
            "summary": self.summary,
        }


_CLEAR_FORMATION_CUES = {
    "explicit_task_request",
    "explicit_task_formation",
    "explicit_task_confirmation",
    "natural_execution_commitment",
    "self_commitment",
    "authorized_explicit_agent_handoff",
    "agent_handoff_requested",
    "system_planning_requested",
    "autonomous_safe_execution",
    "autonomous_suggestion",
}
_SUBSTANTIVE_FIELDS = {
    "title",
    "objective",
    "deliverable",
    "scope",
    "inputs",
    "execution_steps",
    "acceptance_criteria",
    "constraints",
    "dependency",
    "risk",
}


def compile_formation_verdict(value: FormationPolicyInput) -> FormationVerdict:
    signal = value.formation_signal
    clear_cue = bool(value.reason_codes.intersection(_CLEAR_FORMATION_CUES))
    substantive = bool(value.substantive_fields.intersection(_SUBSTANTIVE_FIELDS))
    # Task formation records that a concrete unit of work exists.  It is not
    # an authorization to execute that work.  A human may therefore create a
    # formal, non-dispatched Task with an ordinary explicit request; the
    # separate execution-commitment compiler remains the sole authority for
    # Agent dispatch and other external effects.
    self_service_new_work = bool(
        value.link_type in {"new_intent", "candidate"}
        and value.actor_type == "human"
        and signal == "task_confirmed"
        and clear_cue
        and "proposal_only" not in value.reason_codes
    )
    formation_authority = bool(
        value.directory_mutation_authority
        or self_service_new_work
        or (
            value.formation_observation_verified
            and value.link_type in {"new_intent", "candidate"}
            and value.actor_type == "human"
        )
    )
    shared_mutation_authority = bool(value.directory_mutation_authority)
    external_effect_authority = False
    formation_ready = bool(
        signal == "task_confirmed"
        and substantive
        and value.exact_identity
        and not value.unresolved_conflicts
        and not value.owner_identity_unresolved
    )
    blockers: list[str] = []
    if value.candidate_has_target_task and not shared_mutation_authority:
        blockers.append("existing_task_change_requires_authority")
    if signal != "task_confirmed":
        blockers.append("missing_task_confirmation")
    if not clear_cue and not value.formation_observation_verified:
        blockers.append("missing_typed_formation_evidence")
    if not formation_authority:
        blockers.append("formation_authority_not_verified")
    if not value.exact_identity:
        blockers.append("non_exact_track_link")
    if not substantive:
        blockers.append("missing_substantive_task_fact")
    if value.unresolved_conflicts:
        blockers.append("unresolved_conflicts")
    if value.owner_identity_unresolved:
        blockers.append("owner_identity_unresolved")
    if "proposal_only" in value.reason_codes:
        blockers.append("proposal_only")
    if value.terminal or signal == "task_rejected" or value.event_type == "cancel":
        blockers.append("task_rejected")
    blockers = list(dict.fromkeys(blockers))

    should_promote = bool(
        value.policy == "auto_authorized"
        and formation_ready
        and formation_authority
        and not blockers
    )
    suggestion_ready = bool(
        value.runnable
        and not value.unresolved_conflicts
        and not value.terminal
    )
    if value.terminal or "task_rejected" in blockers:
        status = "rejected"
    elif should_promote:
        status = "auto_promoting"
    elif formation_ready and formation_authority:
        status = "ready_to_promote"
    elif signal == "task_confirmed":
        status = "awaiting_confirmation"
    else:
        status = "collecting"

    trigger = None
    if should_promote:
        trigger = (
            "self_service_explicit_work_request"
            if self_service_new_work and not value.directory_mutation_authority
            else "directory_authorized_task_formation"
        )
    authority_source = (
        "member_directory"
        if value.directory_mutation_authority
        else "self_service_formation"
        if self_service_new_work
        else "typed_formation_observation"
        if value.formation_observation_verified
        else "unverified"
    )
    if status == "rejected":
        summary = "该工作已被拒绝或取消，不再形成任务。"
    elif should_promote:
        summary = "明确工作请求、可识别任务事实与形成权限均已满足，自动建立正式任务。"
    elif blockers:
        summary = "任务暂未形成：" + "、".join(blockers) + "。"
    else:
        summary = "任务形成条件已满足，等待当前模式下的人工确认。"
    return FormationVerdict(
        should_auto_promote=should_promote,
        signal=signal,
        formation_authority=formation_authority,
        shared_mutation_authority=shared_mutation_authority,
        external_effect_authority=external_effect_authority,
        formation_ready=formation_ready,
        suggestion_ready=suggestion_ready,
        promotion_status=status,
        promotion_trigger=trigger,
        blockers=tuple(blockers),
        authority_source=authority_source,
        summary=summary,
    )


__all__ = [
    "FormationPolicyInput",
    "FormationVerdict",
    "compile_formation_verdict",
]
