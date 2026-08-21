from __future__ import annotations

from gmagent.canonical_projection import (
    project_authorized_commands_to_task_events,
    project_canonical_state_to_runtime_record,
)
from gmagent.schema import StructuredTaskDescription, TaskEvent
from gmagent.task_delta_reducer import (
    CanonicalCompetingOperation,
    CanonicalFact,
    CanonicalTaskProjection,
)


def test_candidate_projection_is_mechanical_and_preserves_competing_fact_outside_canonical() -> None:
    record = {
        "id": "candidate-1",
        "revision": 9,
        "status": "pending",
        "event": {
            "task_description": {
                "title": "旧标题",
                "owner": "旧负责人",
                "deadline": "周五",
                "constraints": ["旧约束"],
            },
        },
    }
    state = CanonicalTaskProjection(
        scalar_values={
            "title": "新标题",
            "owner": "正式负责人",
            "deadline": "周五",
        },
        collection_facts={
            "constraints": [CanonicalFact(
                id="fact-1",
                field="constraints",
                semantic_key="scope.production",
                value="仅限灰度",
                evidence_message_ids=["m1"],
            )],
        },
        competing_operations=[CanonicalCompetingOperation(
            id="proposal-1",
            command_id="command-1",
            field="deadline",
            operation="set",
            semantic_key="task.deadline",
            value="周四",
            conflict_key="scalar:deadline",
            evidence_message_ids=["m2"],
            reason_codes=["exclusive_change_requires_authority"],
        )],
        unresolved_conflict_keys=["scalar:deadline"],
        revision=10,
    )

    audit = project_canonical_state_to_runtime_record(
        record,
        state,
        record_type="candidate",
    )

    description = record["event"]["task_description"]
    assert audit["projected"] is True
    assert description["title"] == "新标题"
    assert description["owner"] == "正式负责人"
    assert description["deadline"] == "周五"
    assert description["constraints"] == ["仅限灰度"]
    assert description["priority"] == "normal"
    assert record["canonical_competing_operations"][0]["value"] == "周四"
    assert record["has_unresolved_conflicts"] is True
    assert record["revision"] == 10
    assert record["event"]["evidence_message_ids"] == ["m1"]
    assert record["field_items"] == [{
        "id": "fact-1",
        "field": "constraints",
        "semantic_key": "scope.production",
        "value_mode": "additive",
        "conflict_group": None,
        "value": "仅限灰度",
        "status": "active",
        "operation": "add",
        "source_message_id": "m1",
        "evidence_message_ids": ["m1"],
        "supersedes": [],
        "authority": "canonical_task_delta_reducer",
    }]


def test_projection_exposes_inactive_canonical_fact_id_for_exact_supersede() -> None:
    record = {
        "id": "task-1",
        "status": "active",
        "field_items": [{"id": "legacy-fact", "value": "旧范围"}],
    }
    state = CanonicalTaskProjection(
        collection_facts={
            "scope": [
                CanonicalFact(
                    id="canonical-old",
                    field="scope",
                    semantic_key="customer_scope",
                    value="北河与南江",
                    evidence_message_ids=["m1"],
                    active=False,
                ),
                CanonicalFact(
                    id="canonical-new",
                    field="scope",
                    semantic_key="customer_scope",
                    value="仅北河",
                    conflict_key="customer_scope",
                    evidence_message_ids=["m2"],
                ),
            ],
        },
        revision=2,
    )

    project_canonical_state_to_runtime_record(
        record,
        state,
        record_type="task",
    )

    assert record["scope"] == ["仅北河"]
    assert [item["id"] for item in record["field_items"]] == [
        "canonical-old",
        "canonical-new",
    ]
    assert [item["status"] for item in record["field_items"]] == [
        "superseded",
        "active",
    ]
    assert "legacy-fact" not in {
        item["id"] for item in record["field_items"]
    }


def test_task_projection_aggregates_only_accepted_canonical_evidence() -> None:
    record = {
        "id": "task-1",
        "status": "active",
        "evidence_message_ids": ["m0"],
    }
    state = CanonicalTaskProjection(
        scalar_values={"title": "排障与接入说明"},
        collection_facts={
            "risk": [CanonicalFact(
                id="risk-1",
                field="risk",
                semantic_key="permission.scope",
                value="可能缺少注册权限",
                evidence_message_ids=["m2"],
            )],
        },
        audit_log=[
            {
                "kind": "accepted_operation",
                "field": "title",
                "evidence_message_ids": ["m1"],
            },
            {
                "kind": "rejected_operation",
                "field": "deadline",
                "evidence_message_ids": ["m-rejected"],
            },
        ],
        revision=2,
    )

    audit = project_canonical_state_to_runtime_record(
        record,
        state,
        record_type="task",
    )

    assert record["evidence_message_ids"] == ["m0", "m2", "m1"]
    assert "m-rejected" not in record["evidence_message_ids"]
    assert "evidence_message_ids" in audit["changed_fields"]


def test_canonical_lifecycle_controls_runtime_terminal_state() -> None:
    candidate = {
        "id": "candidate-1",
        "status": "pending",
        "event": {"task_description": {"title": "待取消工作"}},
        "is_runnable": True,
        "suggestion_ready": True,
        "dispatch_ready": True,
    }
    cancelled = CanonicalTaskProjection(
        scalar_values={"title": "待取消工作"},
        lifecycle="cancelled",
        revision=2,
    )

    project_canonical_state_to_runtime_record(
        candidate,
        cancelled,
        record_type="candidate",
    )

    assert candidate["status"] == "ignored"
    assert candidate["track_state"] == "rejected"
    assert candidate["is_runnable"] is False
    assert candidate["suggestion_ready"] is False
    assert candidate["dispatch_ready"] is False


def test_goal_projection_is_explicitly_deferred_to_goal_reducer() -> None:
    goal = {"id": "goal-1", "goal": "保持不变"}
    result = project_canonical_state_to_runtime_record(
        goal,
        CanonicalTaskProjection(
            scalar_values={"title": "不能投影到 Goal"},
        ),
        record_type="goal",
    )

    assert result == {
        "projected": False,
        "reason": "unsupported_runtime_record_type",
        "record_type": "goal",
    }
    assert goal["goal"] == "保持不变"


def test_authorized_command_projection_hides_rejected_and_competing_facts() -> None:
    event = TaskEvent(
        event_type="deadline_change",
        operation="require_confirmation",
        affected_fields=["title", "owner", "deadline", "scope", "risk"],
        link_type="task",
        link_id="task-1",
        task_description=StructuredTaskDescription(
            title="支付恢复",
            owner="未登记的负责人",
            deadline="今晚",
            scope=["全量切换"],
            risks=["可能扩大影响"],
        ),
        evidence_message_ids=["m1"],
    )

    audit = project_authorized_commands_to_task_events(
        [event],
        [{
            "source_delta_index": 0,
            "work_key": "task:task-1",
            "accepted_ops": [{
                "field": "risk",
                "operation": "add",
                "value": "可能扩大影响",
                "semantic_key": "risk.blast_radius",
                "conflict_key": None,
                "target_fact_ids": [],
                "evidence_message_ids": ["m1"],
            }],
            "competing_ops": [{
                "field": "deadline",
                "operation": "set",
                "value": "今晚",
            }],
            "rejected_ops": [
                {
                    "field": "scope",
                    "operation": "set",
                    "value": "全量切换",
                },
                {
                    "field": "owner",
                    "operation": "set",
                    "value": "未登记的负责人",
                },
            ],
            "lifecycle_verdict": "none",
            "user_execution_plan_verdict": "none",
        }],
    )

    assert event.task_description.deadline is None
    assert event.task_description.owner is None
    assert event.task_description.scope == []
    assert event.task_description.risks == ["可能扩大影响"]
    assert event.affected_fields == ["title", "risk"]
    assert len(event.field_mutations) == 1
    assert event.field_mutations[0].field == "risks"
    assert audit["events"][0]["competingFields"] == ["deadline"]
    assert audit["events"][0]["rejectedFields"] == ["owner", "scope"]
