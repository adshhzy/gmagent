from __future__ import annotations

from gmagent.action_protocol.helpers import effective_task_from_delta
from gmagent.intent_v6.contracts import ObservedTaskDelta
from gmagent.task_delta_contract import TaskFieldOperation
from gmagent.task_delta_projection import project_task_delta


def _delta(*operations: TaskFieldOperation) -> ObservedTaskDelta:
    return ObservedTaskDelta(
        intent_key="release",
        event_type="update",
        operation="propose_update",
        link_type="task",
        link_id="task-1",
        work_relation="same_work",
        task_kind="coordination_project",
        required_capabilities=["release"],
        formation_signal="task_confirmed",
        execution_commitment="none",
        field_ops=list(operations),
        evidence_message_ids=["m2"],
        reason_codes=["scope_updated"],
        reason_summary="更新发布范围。",
        confidence=0.9,
    )


def test_shared_projection_applies_set_remove_and_scalar_updates() -> None:
    current = {
        "id": "task-1",
        "type": "task",
        "status": "blocked",
        "scope": ["旧范围", "保留范围"],
        "constraints": ["旧约束"],
        "deadline": "周五",
        "required_capabilities": ["review"],
        "evidence_message_ids": ["m1"],
        "confidence": 0.7,
    }
    delta = _delta(
        TaskFieldOperation(
            field="scope", operation="set", value="新范围",
            evidence_message_ids=["m2"],
        ),
        TaskFieldOperation(
            field="constraints", operation="remove", value="旧约束",
            semantic_key="constraint:old", evidence_message_ids=["m2"],
        ),
        TaskFieldOperation(
            field="deadline", operation="supersede", value="下周一",
            evidence_message_ids=["m2"],
        ),
    )

    projected = project_task_delta(current, delta)

    assert projected["scope"] == ["新范围"]
    assert projected["constraints"] == []
    assert projected["deadline"] == "下周一"
    assert projected["status"] == "blocked"
    assert projected["required_capabilities"] == ["review", "release"]
    assert projected["evidence_message_ids"] == ["m1", "m2"]
    assert current["scope"] == ["旧范围", "保留范围"]


def test_policy_preflight_uses_the_same_projection_semantics() -> None:
    current = {
        "type": "task",
        "id": "task-1",
        "status": "active",
        "scope": ["旧范围"],
        "constraints": ["旧约束"],
    }
    delta = _delta(
        TaskFieldOperation(
            field="scope", operation="set", value="新范围",
            evidence_message_ids=["m2"],
        ),
        TaskFieldOperation(
            field="constraints", operation="remove", value="旧约束",
            semantic_key="constraint:old", evidence_message_ids=["m2"],
        ),
    )
    context = type("Context", (), {
        "work_items": (current,),
        "batch_work_refs": {},
    })()

    assert effective_task_from_delta(delta, context) == project_task_delta(
        current,
        delta,
    )
