"""Missing facts cannot be supplied by rereading the same utterance."""
import asyncio
from dataclasses import replace
import json

from gmagent.group_formation.participant_operations import compile_operations
from gmagent.group_formation.participant_pending import pending_requirement
from gmagent.group_formation.participant_semantic_retry import bounded_typed_proposal
from test_participant_operations import fixture


def test_missing_base_preserves_first_valid_delta_and_asks_without_second_call(fixture):
    context, draft, resolver = fixture
    context = replace(context, text="再增加一个Agent")
    assert draft.target_agents is None and draft.agent_policy == "requested"
    calls = []
    async def caller(payload, **kwargs):
        calls.append(payload)
        # A second read would produce an invalid shape; it must never occur.
        raw = json.dumps({"route": "related", "draft": 1, "ask": None, "actions": [
            {"kind": "quantity", "target": "agent", "relation": "delta", "value": 1,
             "evidence": context.text}]}) if len(calls) == 1 else "{}"
        return kwargs["parse_output"](raw), {"usage": {"input_tokens": 100, "output_tokens": 40}}
    parsed, meta = asyncio.run(bounded_typed_proposal({"text": context.text}, caller=caller,
        compile_proposal=lambda p: compile_operations(p, context, [draft], resolver),
        model="synthetic", timeout=3, budget=256, repair=True))
    assert len(calls) == 1
    rejected, _ = compile_operations(parsed, context, [draft], resolver)
    assert rejected.action == "clarify" and rejected.semantic_metrics["rejectionCode"] == "count_base"
    assert rejected.semantic_metrics["decisionAudit"]["proposedOperations"][0]["value"] == 1
    assert rejected.semantic_metrics["decisionAudit"]["effectiveOperations"] == []
    assert pending_requirement(context, rejected)["reason"] == "count_base"
    assert meta["usage"] == {"input_tokens": 100, "output_tokens": 40}
