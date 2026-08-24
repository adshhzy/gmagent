from __future__ import annotations

"""Hard IM addressee invariants for visible replies.

Conversation meaning belongs to the LLM.  This boundary only protects an
explicit human recipient or reply thread.  Human ownership is not a hard
silence rule: an owner may explicitly ask an Agent to help or request a
recommendation, so that semantic choice stays with the action model.
"""

from typing import Any, Iterable

from ..group_member_policy import explicitly_addressed_humans
from ..domain_contracts import UnifiedMessageObservation
from ..schema import ChatMessage
from .contracts import ReplyEligibilityFacts, ValidationContext, Violation


_GM_REFERENCES = {
    "gm", "gm agent", "gmagent", "gm_agent", "gm助手", "群助手",
}


def derive_reply_eligibility_facts(
    message: ChatMessage,
    group_members: Iterable[dict[str, Any]],
    prior_messages: Iterable[dict[str, Any]],
) -> ReplyEligibilityFacts:
    members = list(group_members)
    mentions = tuple(message.mentions or ())
    normalized_mentions = {
        str(value or "").strip().lstrip("@").casefold()
        for value in mentions
        if str(value or "").strip()
    }
    text = str(message.text or "").casefold()
    gm_addressed = bool(
        normalized_mentions.intersection(_GM_REFERENCES)
        or any(f"@{reference}" in text for reference in _GM_REFERENCES)
    )
    prior = list(prior_messages)
    reply_target = next(
        (
            item for item in reversed(prior)
            if str(item.get("id") or "")
            == str(message.reply_to_message_id or "")
        ),
        None,
    )
    return ReplyEligibilityFacts(
        explicit_human_refs=explicitly_addressed_humans(
            members,
            message.text,
            mentions,
        ),
        gm_explicitly_addressed=gm_addressed,
        reply_target_author=(
            (str(reply_target.get("author") or "") or None)
            if isinstance(reply_target, dict) else None
        ),
        reply_target_author_type=(
            str(
                reply_target.get("authorType")
                or reply_target.get("author_type")
                or "human"
            )
            if isinstance(reply_target, dict) else None
        ),
    )


def validate_reply_eligibility(
    decision_or_observation: Any,
    context: ValidationContext,
) -> tuple[Violation, ...]:
    proposal = decision_or_observation.proposals.interaction
    if proposal is None:
        return ()
    facts = context.reply_eligibility
    violations: list[Violation] = []
    agent_addressed = bool(context.explicit_agent_refs)
    if proposal.action == "direct_answer":
        if facts.explicit_human_refs and not (
            agent_addressed or facts.gm_explicitly_addressed
        ):
            violations.append(Violation(
                code="REPLY_RESERVED_FOR_HUMAN_ADDRESSEE",
                path="proposals.interaction.action",
                message="当前消息明确发给群内人员，GM 不应抢答。",
                details={"human_refs": list(facts.explicit_human_refs)},
            ))
        if (
            facts.reply_target_author_type == "human"
            and not (agent_addressed or facts.gm_explicitly_addressed)
        ):
            violations.append(Violation(
                code="REPLY_RESERVED_FOR_HUMAN_THREAD",
                path="proposals.interaction.action",
                message="当前消息在回复人类消息，未点名 GM/Agent 时不应插话。",
                details={"reply_target_author": facts.reply_target_author},
            ))
    return tuple(violations)


__all__ = [
    "derive_reply_eligibility_facts",
    "validate_reply_eligibility",
]
