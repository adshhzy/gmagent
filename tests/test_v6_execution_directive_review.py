from __future__ import annotations

import asyncio

import pytest

pytestmark = pytest.mark.skip(reason="Execution Directive Review retired in V6.5")
pytest.skip("Execution Directive Review retired in V6.5", allow_module_level=True)

import gmagent.intent_v6.execution_directive_review as review_module
from gmagent.task_delta_contract import TaskFieldOperation
from test_intent_v6_architecture import _observation


def test_directive_review_prompt_contrasts_start_and_specification() -> None:
    assert "直接按这个推进”=proceed_now" in review_module.INSTRUCTIONS
    assert "报告必须是 Word/PPT/十页" in review_module.INSTRUCTIONS
    assert "请先给执行建议”=permission_only" in review_module.INSTRUCTIONS


def _permission_observation():
    observation = _observation()
    delta = observation.task_deltas[0].model_copy(update={
        "event_type": "update", "link_type": "candidate",
        "link_id": "candidate-1", "work_relation": "same_work",
        "execution_commitment": "approver_confirmation",
        "execution_triggers": ("deadline_only", "approval_only"),
        "execution_trigger": "deadline_only",
        "execution_directive": "permission_only",
        "field_ops": [
            *observation.task_deltas[0].field_ops,
            TaskFieldOperation(
                field="deliverable", operation="set", value="汇总报告",
                semantic_key="deliverable", evidence_message_ids=["m1"],
            ),
        ],
    })
    return observation.model_copy(update={"task_deltas": [delta]})


def test_directive_review_uses_llm_decision_to_promote_explicit_start(
    monkeypatch,
) -> None:
    async def fake_run(*args, **kwargs):
        return review_module.DirectiveReview(
            message_id="m1",
            decisions=(review_module.DirectiveDecision(
                delta_index=0,
                directive="proceed_now",
                trigger="explicit_start",
                reason="当前明确要求按期汇总产出",
                confidence=0.98,
            ),),
        ), {"usage": {"input_tokens": 10, "output_tokens": 2}}

    monkeypatch.setattr(review_module, "run_structured_skill", fake_run)
    reviewed, meta = asyncio.run(review_module.review_execution_directive(
        {"messages": [{"message_id": "m1"}]},
        _permission_observation(),
        model="deepseek:deepseek-v4-flash",
        force_mock=False,
    ))

    delta = reviewed.task_deltas[0]
    assert delta.execution_directive == "proceed_now"
    assert delta.execution_trigger == "explicit_start"
    assert "explicit_start" in delta.execution_triggers
    assert "deadline_only" not in delta.execution_triggers
    assert meta["execution_directive_review_count"] == 1


def test_directive_review_is_not_called_outside_typed_boundary(
    monkeypatch,
) -> None:
    async def fail_if_called(*args, **kwargs):
        raise AssertionError("review should not run")

    monkeypatch.setattr(review_module, "run_structured_skill", fail_if_called)
    observation = _observation()
    reviewed, meta = asyncio.run(review_module.review_execution_directive(
        {}, observation, model="mock", force_mock=True,
    ))

    assert reviewed is observation
    assert meta == {}


def test_directive_review_can_veto_scope_only_false_start(monkeypatch) -> None:
    async def fake_run(*args, **kwargs):
        return review_module.DirectiveReview(
            message_id="m1",
            decisions=(review_module.DirectiveDecision(
                delta_index=0,
                directive="permission_only",
                trigger="approval_only",
                reason="当前只补受众与语气规格",
                confidence=0.99,
            ),),
        ), {"usage": {}}

    monkeypatch.setattr(review_module, "run_structured_skill", fake_run)
    observation = _observation()
    delta = observation.task_deltas[0].model_copy(update={
        "event_type": "update", "link_type": "candidate",
        "link_id": "candidate-1", "work_relation": "same_work",
        "execution_commitment": "approver_confirmation",
        "execution_triggers": ("explicit_continue",),
        "execution_trigger": "explicit_continue",
        "execution_directive": "proceed_now",
        "field_ops": [TaskFieldOperation(
            field="constraints", operation="add", value="面向技术负责人",
            semantic_key="audience", evidence_message_ids=["m1"],
        )],
    })
    reviewed, _ = asyncio.run(review_module.review_execution_directive(
        {"messages": [{"message_id": "m1"}]},
        observation.model_copy(update={"task_deltas": [delta]}),
        model="deepseek:deepseek-v4-flash",
        force_mock=False,
    ))

    assert reviewed.task_deltas[0].execution_directive == "permission_only"
    assert reviewed.task_deltas[0].execution_trigger == "approval_only"
