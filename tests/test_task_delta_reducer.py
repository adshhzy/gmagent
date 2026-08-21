from __future__ import annotations

from gmagent.mutation_authorization import AuthorizedTaskCommand
from gmagent.task_delta_contract import TaskDelta, TaskFieldOperation
from gmagent.task_delta_reducer import (
    compare_reducer_shadows,
    projection_from_runtime_record,
    reduce_authorized_task_commands,
    reduce_task_deltas,
    shadow_reduce_task_deltas,
    verify_reducer_replay,
)


def _delta(*ops: TaskFieldOperation) -> TaskDelta:
    return TaskDelta(
        event_type="update",
        operation="propose_update",
        link_type="candidate",
        link_id="candidate-1",
        formation_signal="none",
        field_ops=list(ops),
        evidence_message_ids=["m1"],
        confidence=0.9,
    )


def test_reducer_replay_is_byte_stable_and_input_is_not_mutated() -> None:
    delta = _delta(
        TaskFieldOperation(
            field="deadline", operation="set", value="今天 17:00",
            semantic_key="deadline", evidence_message_ids=["m1"],
        ),
        TaskFieldOperation(
            field="constraints", operation="add", value="只读查询",
            semantic_key="access", evidence_message_ids=["m1"],
        ),
    )
    original = delta.model_dump()
    verification = verify_reducer_replay(None, [delta])
    assert verification["deterministic"] is True
    assert verification["first_hash"] == verification["second_hash"]
    assert delta.model_dump() == original


def test_reducer_supersedes_only_the_explicit_conflict_slot() -> None:
    initial = reduce_task_deltas(None, [_delta(
        TaskFieldOperation(
            field="constraints", operation="add", value="全量切换",
            semantic_key="rollout", conflict_key="rollout_mode",
        ),
        TaskFieldOperation(
            field="constraints", operation="add", value="保留回滚开关",
            semantic_key="rollback",
        ),
    )])
    updated = reduce_task_deltas(initial, [_delta(
        TaskFieldOperation(
            field="constraints", operation="supersede", value="5% canary",
            semantic_key="rollout", conflict_key="rollout_mode",
        ),
    )])
    active = [
        fact.value
        for fact in updated.collection_facts["constraints"]
        if fact.active
    ]
    assert active == ["保留回滚开关", "5% canary"]
    assert updated.unresolved_conflict_keys == []


def test_collection_set_replaces_only_the_same_typed_semantic_item() -> None:
    state = reduce_task_deltas(None, [_delta(
        TaskFieldOperation(
            field="scope", operation="set", value="本城会员",
            semantic_key="member_scope",
        ),
        TaskFieldOperation(
            field="scope", operation="set", value="名单去重",
            semantic_key="deduplicate",
        ),
        TaskFieldOperation(
            field="scope", operation="set", value="排除近 30 天投诉用户",
            semantic_key="complaint_exclusion",
        ),
    )])
    updated = reduce_task_deltas(state, [_delta(TaskFieldOperation(
        field="scope", operation="set", value="全省会员",
        semantic_key="member_scope",
    ))])

    assert [
        fact.value
        for fact in updated.collection_facts["scope"]
        if fact.active
    ] == ["名单去重", "排除近 30 天投诉用户", "全省会员"]


def test_collection_supersede_without_conflict_key_replaces_semantic_item() -> None:
    state = reduce_task_deltas(None, [_delta(
        TaskFieldOperation(
            field="execution_steps", operation="add", value="先生成旧版",
            semantic_key="generate_package",
        ),
        TaskFieldOperation(
            field="execution_steps", operation="add", value="法务复核",
            semantic_key="legal_review",
        ),
    )])
    updated = reduce_task_deltas(state, [_delta(TaskFieldOperation(
        field="execution_steps", operation="supersede", value="生成周六版",
        semantic_key="generate_package",
    ))])

    assert [
        fact.value
        for fact in updated.collection_facts["execution_steps"]
        if fact.active
    ] == ["法务复核", "生成周六版"]


def test_reducer_reports_unresolved_competing_values() -> None:
    state = reduce_task_deltas(None, [_delta(
        TaskFieldOperation(
            field="scope", operation="add", value="华东",
            semantic_key="region", conflict_key="deployment_region",
        ),
        TaskFieldOperation(
            field="scope", operation="add", value="华南",
            semantic_key="region", conflict_key="deployment_region",
        ),
    )])
    assert state.unresolved_conflict_keys == ["deployment_region"]


def test_reducer_removes_scalar_without_language_rules() -> None:
    state = reduce_task_deltas(None, [_delta(TaskFieldOperation(
        field="owner", operation="set", value="数据助手", semantic_key="owner",
    ))])
    removed = reduce_task_deltas(state, [_delta(TaskFieldOperation(
        field="owner", operation="remove", value="数据助手", semantic_key="owner",
    ))])
    assert "owner" not in removed.scalar_values


def test_reducer_removes_collection_fact_by_stable_semantic_key() -> None:
    state = reduce_task_deltas(None, [_delta(TaskFieldOperation(
        field="risk",
        operation="add",
        value="新客口径尚未裁决",
        semantic_key="new_customer_metric_ambiguity",
    ))])
    removed = reduce_task_deltas(state, [_delta(TaskFieldOperation(
        field="risk",
        operation="remove",
        value=None,
        semantic_key="new_customer_metric_ambiguity",
    ))])

    assert not any(
        fact.active for fact in removed.collection_facts["risk"]
    )


def test_retracting_all_typed_blocker_facts_closes_competing_blocked_state() -> None:
    reported = AuthorizedTaskCommand(
        command_id="command-report",
        source_message_id="m-risk",
        source_delta_index=0,
        source_delta_id="m-risk:0",
        resolved_work_ref_type="candidate",
        resolved_work_ref_id="candidate-1",
        work_key="candidate:candidate-1",
        identity_verdict="resolved_exact",
        expected_revision=0,
        event_type="block",
        formation_signal="none",
        lifecycle_value="blocked",
        lifecycle_verdict="competing",
        accepted_ops=[
            TaskFieldOperation(
                field="risk",
                operation="add",
                value="白名单未批准导致无法连接",
                semantic_key="access_blocked",
                evidence_message_ids=["m-risk"],
            ),
            TaskFieldOperation(
                field="dependency",
                operation="add",
                value="等待白名单批准",
                semantic_key="access_approval_pending",
                evidence_message_ids=["m-risk"],
            ),
        ],
        evidence_message_ids=["m-risk"],
    )
    state = reduce_authorized_task_commands(None, [reported])
    assert state.unresolved_conflict_keys == ["scalar:lifecycle"]

    resolved = AuthorizedTaskCommand(
        command_id="command-resolve",
        source_message_id="m-resolved",
        source_delta_index=0,
        source_delta_id="m-resolved:0",
        resolved_work_ref_type="candidate",
        resolved_work_ref_id="candidate-1",
        work_key="candidate:candidate-1",
        identity_verdict="resolved_exact",
        expected_revision=1,
        event_type="update",
        formation_signal="none",
        accepted_ops=[
            TaskFieldOperation(
                field="risk",
                operation="remove",
                value=None,
                semantic_key="access_blocked",
                evidence_message_ids=["m-resolved", "m-risk"],
            ),
            TaskFieldOperation(
                field="dependency",
                operation="remove",
                value=None,
                semantic_key="access_approval_pending",
                evidence_message_ids=["m-resolved", "m-risk"],
            ),
        ],
        evidence_message_ids=["m-resolved"],
    )
    final = reduce_authorized_task_commands(state, [resolved])

    assert final.unresolved_conflict_keys == []
    assert not any(item.active for item in final.competing_operations)
    assert any(
        item.get("resolution") == "supporting_blocker_facts_retracted"
        for item in final.audit_log
    )


def test_remove_falls_back_to_typed_value_when_legacy_fact_id_does_not_match() -> None:
    state = reduce_task_deltas(None, [_delta(TaskFieldOperation(
        field="risk",
        operation="add",
        value="新客口径尚未裁决",
        semantic_key="risk.metric_definition_conflict",
    ))])

    removed = reduce_task_deltas(state, [_delta(TaskFieldOperation(
        field="risk",
        operation="remove",
        value="新客口径尚未裁决",
        semantic_key="risk.metric_definition_conflict",
        target_fact_ids=["fact_from_legacy_projection"],
    ))])

    assert not any(fact.active for fact in removed.collection_facts["risk"])


def test_supersede_falls_back_to_semantic_key_for_legacy_fact_id() -> None:
    state = reduce_task_deltas(None, [_delta(
        TaskFieldOperation(
            field="scope",
            operation="add",
            value="新增、转化、收入指标",
            semantic_key="scope",
        ),
        TaskFieldOperation(
            field="scope",
            operation="add",
            value="保留渠道异常说明",
            semantic_key="channel_anomaly",
        ),
    )])

    updated = reduce_task_deltas(state, [_delta(TaskFieldOperation(
        field="scope",
        operation="supersede",
        value="新增、转化、收入指标；新客按首次付费",
        semantic_key="scope",
        target_fact_ids=["fact_from_legacy_projection"],
    ))])

    assert [
        fact.value for fact in updated.collection_facts["scope"] if fact.active
    ] == ["保留渠道异常说明", "新增、转化、收入指标；新客按首次付费"]


def test_runtime_projection_uses_only_typed_task_fields() -> None:
    projection = projection_from_runtime_record(
        {
            "status": "active",
            "title": "上线准备包",
            "deadline": "周五 16:00",
            "constraints": ["仅使用周六版本"],
            "dependencies": ["法务审批"],
            "risks": ["旧二维码可能误用"],
            "evidence_message_ids": ["m1"],
        },
        record_type="task",
        record_id="task-campaign",
    )

    assert projection.scalar_values == {
        "title": "上线准备包",
        "deadline": "周五 16:00",
    }
    assert [
        fact.value for fact in projection.collection_facts["dependency"]
    ] == ["法务审批"]
    assert [fact.value for fact in projection.collection_facts["risk"]] == [
        "旧二维码可能误用"
    ]


def test_native_shadow_reduces_each_exact_work_identity_independently() -> None:
    task_update = _delta(TaskFieldOperation(
        field="deadline",
        operation="supersede",
        value="周六 10:00",
        semantic_key="task.deadline",
        evidence_message_ids=["m2"],
    ))
    new_work = TaskDelta(
        event_type="create",
        operation="propose_update",
        link_type="new_intent",
        link_id=None,
        work_relation="independent_work",
        formation_signal="task_proposed",
        field_ops=[TaskFieldOperation(
            field="title",
            operation="set",
            value="调整销售复盘会",
            semantic_key="task.title",
            evidence_message_ids=["m2"],
        )],
        evidence_message_ids=["m2"],
        confidence=0.9,
    )

    shadow = shadow_reduce_task_deltas(
        [task_update, new_work],
        {
            "candidate:candidate-1": {
                "status": "pending",
                "event": {
                    "task_description": {
                        "title": "上线准备包",
                        "deadline": "周五 16:00",
                    }
                },
            }
        },
    )

    assert shadow["deterministic"] is True
    assert shadow["work_item_count"] == 2
    assert shadow["missing_exact_reference_count"] == 0
    items = {item["work_key"]: item for item in shadow["work_items"]}
    assert items["candidate:candidate-1"]["identity_status"] == "resolved_exact"
    assert items["candidate:candidate-1"]["projection"]["scalar_values"][
        "deadline"
    ] == "周六 10:00"
    assert items["new_intent:1"]["identity_status"] == "new_identity"


def test_native_shadow_never_authorizes_missing_exact_reference() -> None:
    shadow = shadow_reduce_task_deltas([_delta(TaskFieldOperation(
        field="constraints",
        operation="add",
        value="仅使用脱敏数据",
        semantic_key="data.boundary",
    ))])

    assert shadow["deterministic"] is True
    assert shadow["missing_exact_reference_count"] == 1
    assert shadow["work_items"][0]["eligible_for_authority"] is False


def test_shadow_comparison_classifies_identity_and_fact_drift() -> None:
    native = shadow_reduce_task_deltas([_delta(TaskFieldOperation(
        field="constraints",
        operation="add",
        value="仅使用脱敏数据",
        semantic_key="data.boundary",
    ))], {"candidate:candidate-1": {"status": "pending"}})
    compatibility_delta = _delta(TaskFieldOperation(
        field="constraints",
        operation="add",
        value="允许真实数据",
        semantic_key="data.boundary",
    ))
    compatibility_delta.link_id = "candidate-2"
    compatibility = shadow_reduce_task_deltas(
        [compatibility_delta],
        {"candidate:candidate-2": {"status": "pending"}},
    )

    comparison = compare_reducer_shadows(native, compatibility)

    assert comparison["equivalent"] is False
    assert comparison["differences"][-1]["layer"] == "identity"
