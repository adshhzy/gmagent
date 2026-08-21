from __future__ import annotations

"""Deterministic policy for safe, read-only help in an IM group.

The model describes the utterance as a typed ``MessageAct``.  This module does
not reinterpret the message text.  It decides whether GM may provide a safe
first response by combining that typed act with exact capability catalog data
from the group directory.

Domain guidance belongs to a capability profile, not to regular expressions in
the state merger.  Deployments may override the built-in profile on the
capability object with ``interaction_policy`` / ``interactionPolicy``.
"""

from dataclasses import dataclass
from typing import Any, Literal

from .group_member_policy import (
    is_agent_member,
    member_name,
    resolve_agent_for_capabilities,
    resolve_human_reference,
)
from .schema import IntentResult, MessageAct, ModelExecutionDecision


AssistanceMode = Literal["observe", "safe_first_response"]


@dataclass(frozen=True)
class CapabilityInteractionProfile:
    capability_id: str
    mode: AssistanceMode
    initial_response: str
    profile_source: str
    human_expert_roles: tuple[str, ...] = ()


@dataclass(frozen=True)
class ReadOnlyAssistanceDirective:
    action: Literal["direct_answer"]
    content: str
    capability_id: str
    target_agent: str
    reason_codes: tuple[str, ...]
    profile_source: str


_BUILTIN_PROFILES: dict[str, CapabilityInteractionProfile] = {
    "agent_registration_troubleshooting": CapabilityInteractionProfile(
        capability_id="agent_registration_troubleshooting",
        mode="safe_first_response",
        initial_response=(
            "这类问题通常先检查权限与租户配置是否匹配：确认账号或 "
            "service-account 具备 Agent 注册所需 scope、已加入目标租户的 "
            "allowlist，并且请求发往正确租户。请不要在群里粘贴完整 token；"
            "如果仍无法定位，可提供脱敏 request id 继续排查。"
        ),
        profile_source="builtin_capability_catalog",
        human_expert_roles=("platform_engineer", "platform_support"),
    ),
}


def decide_read_only_assistance(
    intent_result: IntentResult,
    *,
    group_members: list[dict[str, Any]],
    mentions: list[str] | None = None,
    author: str | None = None,
) -> ReadOnlyAssistanceDirective | None:
    """Return one high-precision, side-effect-free assistance directive.

    The policy is deliberately fail-closed:

    * an unconfirmed same-message diagnostic Candidate may be recorded in
      parallel, but confirmed/terminal/side-effect work stays in the task lane;
    * write-capable or durable Agent execution stays in the execution lane;
    * a typed ``execute_agent/query`` request may receive the same catalog-
      backed first response as a group query because it has no side effect;
    * an explicit human mention remains a human-to-human conversation;
    * only one typed query with one exact capability profile may auto-answer.
    """

    decision = intent_result.execution_decision
    if _mentions_human(mentions or [], group_members):
        return None

    eligible = [
        act
        for act in intent_result.message_acts
        if _eligible_read_only_act(act, decision)
    ]
    if len(eligible) != 1:
        return None
    act = eligible[0]
    if intent_result.task_events and not _parallel_diagnostic_candidate_is_safe(
        intent_result,
        act,
    ):
        return None
    capability_ids = list(dict.fromkeys(
        str(value or "").strip()
        for value in act.required_capabilities
        if str(value or "").strip()
    ))
    if len(capability_ids) != 1:
        return None

    target_agent = resolve_agent_for_capabilities(
        group_members,
        capability_ids,
    )
    if not target_agent:
        return None
    profile = _resolve_profile(
        capability_ids[0],
        target_agent=target_agent,
        group_members=group_members,
    )
    if (
        profile is None
        or profile.mode != "safe_first_response"
        or not profile.initial_response.strip()
    ):
        return None
    if _author_is_capable_human(
        author,
        capability_id=capability_ids[0],
        profile=profile,
        group_members=group_members,
    ):
        return None

    return ReadOnlyAssistanceDirective(
        action="direct_answer",
        content=profile.initial_response.strip(),
        capability_id=profile.capability_id,
        target_agent=target_agent,
        reason_codes=(
            "typed_read_only_query",
            "exact_group_capability_match",
            "safe_first_response_profile",
        ),
        profile_source=profile.profile_source,
    )


def _parallel_diagnostic_candidate_is_safe(
    intent_result: IntentResult,
    act: MessageAct,
) -> bool:
    """Allow a safe answer while retaining the same diagnostic work track.

    Hybrid routing can validly observe one utterance as both an immediate
    read-only question and a durable, still-unconfirmed diagnostic Candidate.
    Suppressing the answer merely because TaskDelta also preserved that work
    made the GM feel unresponsive.  Exact shared evidence and closed typed
    lifecycle/effect fields keep this exception fail-closed.
    """

    if len(intent_result.task_events) != 1:
        return False
    event = intent_result.task_events[0]
    if (
        event.event_type not in {"create", "update"}
        or event.operation not in {"propose_update", "require_confirmation"}
        or event.formation_signal not in {"none", "task_proposed"}
        or event.task_description.user_execution_plan is not None
        or set(event.reason_codes).intersection({
            "authorized_decision",
            "explicit_cancellation",
            "autonomous_safe_execution",
            "agent_handoff_requested",
        })
    ):
        return False
    return bool(
        set(act.evidence_message_ids).intersection(event.evidence_message_ids)
    )


def _eligible_read_only_act(
    act: MessageAct,
    decision: ModelExecutionDecision,
) -> bool:
    decision_allows_read_only_help = bool(
        (
            decision.action == "skip"
            and decision.request_target in {"human_group", "unspecified"}
        )
        or (
            decision.action == "execute_agent"
            and decision.kind == "query"
            and decision.request_target == "agent"
        )
    )
    return bool(
        act.act_type in {"question", "request"}
        and act.semantic_kind in {
            "diagnostic_request",
            "informational_query",
            "business_lookup",
            "realtime_query",
        }
        and act.operation in {"none", "open", "reference"}
        and act.link_type in {"none", "new_goal"}
        and act.requested_effect in {"none", "read_only"}
        and act.durability in {"immediate", "ephemeral", "session"}
        and act.confidence >= 0.65
        and decision_allows_read_only_help
    )


def _mentions_human(
    mentions: list[str],
    group_members: list[dict[str, Any]],
) -> bool:
    return any(
        resolve_human_reference(group_members, mention) is not None
        for mention in mentions
    )


def _resolve_profile(
    capability_id: str,
    *,
    target_agent: str,
    group_members: list[dict[str, Any]],
) -> CapabilityInteractionProfile | None:
    normalized_id = str(capability_id or "").strip().casefold()
    for member in group_members:
        if not is_agent_member(member) or member_name(member) != target_agent:
            continue
        metadata = (
            member.get("metadata")
            if isinstance(member.get("metadata"), dict)
            else {}
        )
        for capability in metadata.get("capabilities") or []:
            if not isinstance(capability, dict):
                continue
            if str(capability.get("id") or "").strip().casefold() != normalized_id:
                continue
            policy = capability.get("interaction_policy")
            if not isinstance(policy, dict):
                policy = capability.get("interactionPolicy")
            if not isinstance(policy, dict):
                continue
            mode = str(policy.get("mode") or "observe").strip()
            response = str(
                policy.get("initial_response")
                or policy.get("initialResponse")
                or ""
            ).strip()
            if mode not in {"observe", "safe_first_response"}:
                return None
            return CapabilityInteractionProfile(
                capability_id=capability_id,
                mode=mode,
                initial_response=response,
                profile_source="group_capability_catalog",
                human_expert_roles=tuple(
                    str(item).strip().casefold()
                    for item in (
                        policy.get("human_expert_roles")
                        or policy.get("humanExpertRoles")
                        or []
                    )
                    if str(item or "").strip()
                ),
            )
    return _BUILTIN_PROFILES.get(normalized_id)


def _author_is_capable_human(
    author: str | None,
    *,
    capability_id: str,
    profile: CapabilityInteractionProfile,
    group_members: list[dict[str, Any]],
) -> bool:
    resolved = resolve_human_reference(group_members, author)
    if not resolved:
        return False
    normalized_capability = str(capability_id or "").strip().casefold()
    expert_roles = set(profile.human_expert_roles)
    for member in group_members:
        if is_agent_member(member) or member_name(member) != resolved:
            continue
        metadata = (
            member.get("metadata")
            if isinstance(member.get("metadata"), dict)
            else {}
        )
        roles = {
            str(value).strip().casefold()
            for value in [
                member.get("role"), metadata.get("role"),
                *(member.get("roles") or []),
            ]
            if str(value or "").strip()
        }
        raw_capabilities = [
            *(member.get("capabilities") or []),
            *(metadata.get("capabilities") or []),
        ]
        capabilities = {
            str(
                value.get("id") if isinstance(value, dict) else value
            ).strip().casefold()
            for value in raw_capabilities
            if str(
                value.get("id") if isinstance(value, dict) else value
            ).strip()
        }
        return bool(
            normalized_capability in capabilities
            or roles.intersection(expert_roles)
        )
    return False


__all__ = [
    "CapabilityInteractionProfile",
    "ReadOnlyAssistanceDirective",
    "decide_read_only_assistance",
]
