from __future__ import annotations

from gmagent.action_protocol import ValidationContext, compile_action_plan
from gmagent.action_protocol.contracts import ReplyEligibilityFacts
from gmagent.domain_contracts import (
    ActionProposalSet,
    ExecutionProposal,
    UnifiedMessageObservation,
)
from gmagent.runtime.effect_executor import execute_action_plan
from gmagent.runtime.state_store import RuntimeStateStore
from gmagent.schema import ChatMessage, IntentResult, MessageAct


def _members() -> tuple[dict, ...]:
    return (
        {
            "id": "agent-hermes",
            "name": "赫尔墨斯助手",
            "actorType": "agent",
            "metadata": {"capabilities": [{"id": "report_generation"}]},
        },
        {"id": "human-requester", "name": "小白", "actorType": "human"},
    )


def _proposal(**overrides) -> ExecutionProposal:
    values = {
        "proposal_id": "invoke-1",
        "action": "invoke_agent",
        "source_delta_indexes": (),
        "target_agent_refs": ("赫尔墨斯助手",),
        "required_capabilities": ("report_generation",),
        "effect_level": "read_only",
        "instruction": "比较三种迁移方案并给出决策矩阵。",
        "evidence_message_ids": ("m1",),
        "reason_code": "explicit_read_only_agent_request",
        "confidence": 0.96,
    }
    values.update(overrides)
    return ExecutionProposal(**values)


def _observation(proposal: ExecutionProposal | None = None):
    return UnifiedMessageObservation(
        message_id="m1",
        message_acts=[MessageAct(
            act_type="request",
            semantic_kind="informational_query",
            requested_effect="read_only",
            durability="immediate",
            addressed_agent_ref="赫尔墨斯助手",
            evidence_message_ids=["m1"],
            confidence=0.96,
        )],
        task_deltas=[],
        context_links=[],
        proposals=ActionProposalSet(
            execution=((proposal or _proposal()),),
        ),
    )


def _context(**overrides) -> ValidationContext:
    values = {
        "message_id": "m1",
        "group_id": "g1",
        "author": "小白",
        "group_members": _members(),
        "explicit_agent_refs": ("赫尔墨斯助手",),
    }
    values.update(overrides)
    return ValidationContext(**values)


def test_invoke_agent_is_a_read_only_non_task_contract() -> None:
    proposal = _proposal()

    assert proposal.source_delta_indexes == ()
    assert proposal.effect_level == "read_only"
    assert proposal.instruction

    malformed = _proposal(
        effect_level="internal_reversible",
        instruction=None,
        source_delta_indexes=(0,),
    )
    observation = _observation().model_copy(update={
        "proposals": ActionProposalSet(execution=(malformed,)),
    })
    plan = compile_action_plan(
        observation,
        _context(),
    )
    verdict = next(
        item for item in plan.verdicts if item.proposal_id == "invoke-1"
    )
    assert verdict.verdict == "NEEDS_REVISION"
    assert {item.code for item in verdict.violations}.issuperset({
        "ONE_SHOT_SOURCE_DELTA_NOT_ALLOWED",
        "ONE_SHOT_READ_ONLY_REQUIRED",
        "ONE_SHOT_INSTRUCTION_REQUIRED",
    })


def test_exact_agent_addressee_can_invoke_without_dispatch_authority() -> None:
    plan = compile_action_plan(_observation(), _context())

    assert plan.status == "ACCEPT"
    assert [item.action for item in plan.execution_actions] == ["invoke_agent"]


def test_model_cannot_invent_an_unaddressed_agent_invocation() -> None:
    plan = compile_action_plan(
        _observation(),
        _context(explicit_agent_refs=()),
    )

    verdict = next(
        item for item in plan.verdicts if item.proposal_id == "invoke-1"
    )
    assert verdict.verdict == "NEEDS_REVISION"
    assert {item.code for item in verdict.violations} == {
        "AGENT_INVOCATION_REQUIRES_EXPLICIT_ADDRESSEE",
    }


def test_gm_addressed_query_may_route_to_a_read_only_agent() -> None:
    plan = compile_action_plan(
        _observation(),
        _context(
            explicit_agent_refs=(),
            reply_eligibility=ReplyEligibilityFacts(
                gm_explicitly_addressed=True,
            ),
        ),
    )

    assert plan.status == "ACCEPT"


def test_invoke_agent_projects_an_ephemeral_one_shot_envelope() -> None:
    observation = _observation()
    context = _context()
    plan = compile_action_plan(observation, context)
    store = RuntimeStateStore(group_members=list(_members()))
    message = ChatMessage(
        id="m1",
        groupId="g1",
        author="小白",
        authorId="human-requester",
        text="@赫尔墨斯助手 请比较三种迁移方案",
        timestamp="2026-08-20T09:00:00+08:00",
        mentions=["赫尔墨斯助手"],
    )
    store.add_message(message)

    result = execute_action_plan(
        store,
        message,
        observation,
        IntentResult(),
        plan,
        {"provider": "test", "model": "test"},
    )

    envelope = result["agent_tasks"][0]
    decision = result["decision"]
    assert envelope["status"] == "ready_to_dispatch"
    assert envelope["execution_kind"] == "one_shot"
    assert envelope["persistence"] == "ephemeral"
    assert envelope["formal_task_required"] is False
    assert envelope["source_task_id"] is None
    assert envelope["objective"] == _proposal().instruction
    assert store.tasks == {}
    assert store.candidates == []
    assert decision["action"] == "execute_agent"
    assert decision["external_action"] == "none"
    assert decision["execution_kind"] == "one_shot"
    assert decision["should_speak"] is False
