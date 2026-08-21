from __future__ import annotations

from dataclasses import FrozenInstanceError

import pytest

from gmagent.policy_verdict import (
    compile_policy_verdict,
    enforce_policy_verdict,
    enforce_policy_verdict_on_records,
)
from gmagent.schema import GmAgentDecision, IntentResult


def _result() -> IntentResult:
    return IntentResult(
        should_gm_agent_speak=True,
        gm_agent_decision=GmAgentDecision(
            action="ask_clarification",
            external_action="group_message",
            internal_policy="clarify",
            message_draft="请确认验收范围。",
            reason_codes=["requires_human_confirmation"],
        ),
    )


def test_policy_verdict_is_frozen_and_revision_is_stable() -> None:
    result = _result()
    meta = {
        "action_authority": "deterministic_policy",
        "state_effect_plan": {"effects": []},
    }

    first = compile_policy_verdict(result, meta)
    second = compile_policy_verdict(result, meta)

    assert first == second
    assert first.revision == second.revision
    assert first.risk_gate == "blocked"
    with pytest.raises(FrozenInstanceError):
        first.action = "silence"  # type: ignore[misc]


def test_policy_verdict_restores_compatibility_mutations() -> None:
    result = _result()
    verdict = compile_policy_verdict(
        result,
        {"action_authority": "deterministic_policy"},
    )
    result.gm_agent_decision.action = "silence"
    result.gm_agent_decision.external_action = "none"
    result.should_gm_agent_speak = False

    enforce_policy_verdict(result, verdict)
    decision: dict[str, object] = {}
    llm_call: dict[str, object] = {}
    enforce_policy_verdict_on_records(decision, llm_call, verdict)

    assert result.gm_agent_decision.action == "ask_clarification"
    assert result.should_gm_agent_speak is True
    assert decision["action"] == "ask_clarification"
    assert llm_call["gm_action"] == "ask_clarification"
    assert decision["policy_verdict_revision"] == verdict.revision
