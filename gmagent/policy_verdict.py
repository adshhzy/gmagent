from __future__ import annotations

"""Immutable outward-action contract compiled by deterministic policy."""

import hashlib
import json
from dataclasses import asdict, dataclass
from typing import Any

from .schema import IntentResult


@dataclass(frozen=True, slots=True)
class PolicyVerdict:
    schema_version: str
    authority: str
    action: str
    external_action: str
    internal_policy: str
    should_speak: bool
    message_draft: str | None
    reason_codes: tuple[str, ...]
    selected_agent: str | None
    requires_planning: bool
    risk_gate: str
    collaboration_signal: dict[str, Any]
    execution_effect: dict[str, Any]
    state_effect_plan: dict[str, Any]
    override_chain: tuple[str, ...]
    revision: str

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["reason_codes"] = list(self.reason_codes)
        payload["override_chain"] = list(self.override_chain)
        return payload


def compile_policy_verdict(
    result: IntentResult,
    meta: dict[str, Any],
) -> PolicyVerdict:
    decision = result.gm_agent_decision
    stable_payload = {
        "authority": meta.get("action_authority")
        or "legacy_compatibility",
        "action": decision.action,
        "external_action": decision.external_action,
        "internal_policy": decision.internal_policy,
        "should_speak": bool(result.should_gm_agent_speak),
        "message_draft": decision.message_draft,
        "reason_codes": list(decision.reason_codes),
        "selected_agent": meta.get("suggested_target_agent"),
        "collaboration_signal": meta.get("model_collaboration_signal")
        or (meta.get("task_delta_contract") or {}).get(
            "collaboration_signal"
        )
        or {},
        "execution_effect": meta.get("execution_effect_policy") or {},
        "state_effect_plan": meta.get("state_effect_plan") or {},
        "override_chain": list(meta.get("decision_override_chain") or []),
    }
    encoded = json.dumps(
        stable_payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    risk_gate = (
        "blocked"
        if set(decision.reason_codes).intersection({
            "high_risk_operation",
            "requires_human_confirmation",
            "policy_blocked",
            "unresolved_conflicts",
        })
        else "passed"
    )
    return PolicyVerdict(
        schema_version="1.0",
        authority=str(stable_payload["authority"]),
        action=str(decision.action),
        external_action=str(decision.external_action),
        internal_policy=str(decision.internal_policy),
        should_speak=bool(result.should_gm_agent_speak),
        message_draft=decision.message_draft,
        reason_codes=tuple(str(item) for item in decision.reason_codes),
        selected_agent=(
            str(meta.get("suggested_target_agent"))
            if meta.get("suggested_target_agent") else None
        ),
        requires_planning=decision.action in {
            "create_agent_task", "suggest_agent_task"
        },
        risk_gate=risk_gate,
        collaboration_signal=dict(stable_payload["collaboration_signal"]),
        execution_effect=dict(stable_payload["execution_effect"]),
        state_effect_plan=dict(stable_payload["state_effect_plan"]),
        override_chain=tuple(stable_payload["override_chain"]),
        revision=hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:20],
    )


def enforce_policy_verdict(
    result: IntentResult,
    verdict: PolicyVerdict | dict[str, Any],
) -> None:
    """Restore the one authoritative action after compatibility adapters run."""

    payload = verdict.to_dict() if isinstance(verdict, PolicyVerdict) else verdict
    decision = result.gm_agent_decision
    decision.action = str(payload.get("action") or "silence")
    decision.external_action = str(
        payload.get("external_action") or "none"
    )
    decision.internal_policy = str(
        payload.get("internal_policy") or "ignore"
    )
    decision.message_draft = payload.get("message_draft")
    decision.reason_codes = [
        str(item) for item in payload.get("reason_codes") or []
    ]
    result.should_gm_agent_speak = bool(payload.get("should_speak"))


def enforce_policy_verdict_on_records(
    decision: dict[str, Any],
    llm_call: dict[str, Any],
    verdict: PolicyVerdict | dict[str, Any],
) -> None:
    """Keep persisted compatibility records aligned with PolicyVerdict."""

    payload = verdict.to_dict() if isinstance(verdict, PolicyVerdict) else verdict
    canonical = {
        "action": payload.get("action") or "silence",
        "effective_action": payload.get("action") or "silence",
        "external_action": payload.get("external_action") or "none",
        "effective_external_action": payload.get("external_action") or "none",
        "internal_policy": payload.get("internal_policy") or "ignore",
        "should_speak": bool(payload.get("should_speak")),
        "message_draft": payload.get("message_draft"),
        "reason_codes": list(payload.get("reason_codes") or []),
        "policy_verdict_revision": payload.get("revision"),
        "action_authority": payload.get("authority"),
    }
    decision.update(canonical)
    llm_call.update({
        "gm_action": canonical["action"],
        "effective_action": canonical["effective_action"],
        "external_action": canonical["external_action"],
        "effective_external_action": canonical[
            "effective_external_action"
        ],
        "should_speak": canonical["should_speak"],
        "message_draft": canonical["message_draft"],
        "gm_reason_codes": canonical["reason_codes"],
        "policy_verdict_revision": canonical[
            "policy_verdict_revision"
        ],
        "action_authority": canonical["action_authority"],
    })


__all__ = [
    "PolicyVerdict",
    "compile_policy_verdict",
    "enforce_policy_verdict",
    "enforce_policy_verdict_on_records",
]
