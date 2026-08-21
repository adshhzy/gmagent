from __future__ import annotations

"""Cost routing only; this module is not allowed to decide business intent."""

from dataclasses import asdict, dataclass
from typing import Any, Literal

from .prefilter import PrefilterResult
from ..schema import ChatMessage, MessageAct
from .deterministic_capabilities import match_deterministic_capability


@dataclass(frozen=True, slots=True)
class CostRoute:
    mode: Literal["drop", "deterministic", "semantic"]
    context_budget: Literal["none", "small", "standard"]
    reason_codes: tuple[str, ...]
    deterministic_act: MessageAct | None = None
    deterministic_reply: str | None = None
    deterministic_capability: str | None = None
    contract_version: str = "5.2"

    @property
    def should_analyze(self) -> bool:
        return self.mode != "drop"

    @property
    def needs_provider(self) -> bool:
        return self.mode == "semantic"

    def to_dict(self) -> dict[str, Any]:
        return {
            "route": (
                f"unified_semantic_v{self.contract_version.split('.')[0]}"
                if self.mode == "semantic" else self.mode
            ),
            "mode": self.mode,
            "contextBudget": self.context_budget,
            "reasonCodes": list(self.reason_codes),
            "shouldAnalyze": self.should_analyze,
            "needsProvider": self.needs_provider,
            "needsMessageActs": self.needs_provider,
            "needsTaskIntent": self.needs_provider,
            "contractVersion": self.contract_version,
            "deterministicCapability": self.deterministic_capability,
        }


def decide_cost_route(
    message: ChatMessage,
    prefilter: PrefilterResult,
    *,
    contract_version: str = "5.2",
) -> CostRoute:
    structural = bool(
        message.reply_to_message_id
        or message.thread_id
        or message.mentions
        or message.metadata.get("attachments")
    )
    if prefilter.hard_skip and not structural:
        return CostRoute(
            mode="drop",
            context_budget="none",
            reason_codes=("hard_skip",),
            contract_version=contract_version,
        )
    deterministic = match_deterministic_capability(message)
    if deterministic is not None:
        return CostRoute(
            mode="deterministic",
            context_budget="none",
            reason_codes=("exact_deterministic_query",),
            deterministic_act=deterministic.message_act,
            deterministic_reply=deterministic.reply_text,
            deterministic_capability=deterministic.capability,
            contract_version=contract_version,
        )
    context_budget = (
        "standard"
        if structural or set(prefilter.matched_signals).intersection({
            "task_signal", "task_change", "agent_handoff", "reply_context",
            "thread_context", "safety_threat", "deadline", "decision",
        })
        else "small"
    )
    return CostRoute(
        mode="semantic",
        context_budget=context_budget,
        reason_codes=("nontrivial_semantic_observation",),
        contract_version=contract_version,
    )


__all__ = ["CostRoute", "decide_cost_route"]
