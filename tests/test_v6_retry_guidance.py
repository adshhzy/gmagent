from __future__ import annotations

import pytest

from gmagent.intent_v6.retry_guidance import build_contract_retry_feedback


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (
            "context_links.0.relation input_value='independent_work'",
            "context_links.relation",
        ),
        (
            "cancel requires reason_code explicit_cancellation",
            "explicit_cancellation",
        ),
        (
            "task_deltas.0.task_kind\n  Input should be 'general', "
            "'research' or 'document_generation' "
            "[type=literal_error, input_value='analysis_report']",
            "字段 task_deltas.0.task_kind",
        ),
        (
            "message_acts.0.durability\n  Input should be 'immediate', "
            "'session', 'durable' or 'scheduled' [type=literal_error, "
            "input_value='instant']",
            "绝不能使用 instant",
        ),
        (
            "confidence\n  Extra inputs are not permitted "
            "[type=extra_forbidden, input_value=1.0]",
            "删除根层 confidence",
        ),
        (
            "semantic_provider_schema_mismatch:$:Additional properties are "
            "not allowed ('reason_codes' was unexpected)",
            "reason_codes",
        ),
        (
            "Value error, candidate/task requires an exact link_id",
            "link_type=new_intent",
        ),
        (
            "Value error, scalar field deliverable must use set or supersede",
            "标量字段",
        ),
        (
            "semantic_provider_schema_mismatch:task_deltas.0.field_ops.1."
            "operation:'add' is not one of ['set', 'supersede', 'remove']",
            "不能使用 add",
        ),
        (
            "task_deltas.0.intent_key\n  Field required "
            "[type=missing, input_value={}, input_type=dict]",
            "intent_key",
        ),
        (
            "task_deltas.0.confidence\n  Field required "
            "[type=missing, input_value={}, input_type=dict]",
            "confidence",
        ),
        (
            "Value error, one message must combine duplicate work identity "
            "into one TaskDelta",
            "必须合并到一个",
        ),
        (
            "Value error, new_intent create requires a title field operation",
            "field=title",
        ),
        (
            "Value error, multiple current values for scalar field owner",
            "只能保留一个当前值",
        ),
        (
            "Value error, actual_reschedule requires a bounded calendar scope",
            "field=scope",
        ),
        (
            "Value error, child_work is declared only when creating a new work item",
            "event_type=update",
        ),
        (
            "Value error, new_intent cannot update existing work; use create "
            "with a title or reference one exact existing target",
            "删除该 TaskDelta",
        ),
        (
            "Value error, new_intent cannot claim same_work; reference one "
            "exact existing target or use independent_work",
            "不得用 same_work",
        ),
        (
            "Value error, existing work reference cannot create new work; "
            "use an update event or new_intent",
            "不得让校验器替你改变",
        ),
        (
            "Value error, existing work target requires one exact non-empty link_id",
            "candidate/task:null",
        ),
        (
            "Value error, work with an explicit current start must be task_confirmed",
            "formation_signal 必须是 task_confirmed",
        ),
        (
            "Value error, user_defined subtask merge must assign an Agent",
            "mode 改为 user_guided",
        ),
    ],
)
def test_retry_guidance_targets_contract_path(error: str, expected: str) -> None:
    feedback = build_contract_retry_feedback(
        "m1",
        {"category": "message_schema_validation", "error": error},
    )

    assert feedback["message_id"] == "m1"
    assert any(expected in rule for rule in feedback["contract_rules"])
    assert "保持原始话语语义" in feedback["instruction"]


def test_retry_guidance_preserves_rejected_observation_and_attempt() -> None:
    rejected = {"message_id": "m1", "task_deltas": [{"event_type": "create"}]}
    feedback = build_contract_retry_feedback(
        "m1",
        {
            "category": "message_schema_validation",
            "error": "new_intent create requires a title field operation",
            "invalid_observation": rejected,
        },
        recovery_attempt=2,
    )

    assert feedback["error_code"] == "new_intent_create_missing_title"
    assert feedback["recovery_attempt"] == 2
    assert feedback["rejected_observation"] == rejected
