from __future__ import annotations

from gmagent.mutation_authorization import compile_mutation_authorization
from gmagent.schema import ChatMessage
from gmagent.task_delta_reducer import (
    CanonicalFact,
    CanonicalTaskProjection,
    clone_projection_for_formation,
    projection_from_runtime_record,
    reduce_authorized_task_commands,
    shadow_reduce_authorized_commands,
    verify_authorized_reducer_replay,
)


def _message(author: str = "工程师-小周", author_id: str = "human-zhou") -> ChatMessage:
    return ChatMessage(
        id="m-auth-1",
        groupId="g-auth",
        author=author,
        authorId=author_id,
        text="这段原文不得被授权层解析。",
        timestamp="2026-08-17T10:00:00+08:00",
    )


def _member(*, authority: bool = False) -> dict:
    return {
        "id": "human-zhou",
        "name": "工程师-小周",
        "actorType": "human",
        "roles": ["decision_maker"] if authority else ["engineer"],
        "decisionAuthority": authority,
    }


def _candidate(*, revision: int = 3) -> dict:
    return {
        "id": "candidate-1",
        "revision": revision,
        "status": "pending",
        "event": {
            "task_description": {
                "title": "上线准备",
                "owner": "负责人-林姐",
                "deadline": "周五 18:00",
                "risks": ["存量风险"],
            },
            "evidence_message_ids": ["m-old"],
        },
    }


def _delta(*, operations: list[dict], event_type: str = "update") -> dict:
    return {
        "event_type": event_type,
        "operation": "propose_update",
        "link_type": "candidate",
        "link_id": "candidate-1",
        "work_relation": "same_work",
        "parent_link_type": None,
        "parent_link_id": None,
        "task_kind": "coordination_project",
        "formation_signal": (
            "task_rejected" if event_type == "cancel" else "none"
        ),
        "field_ops": operations,
        "user_execution_plan": None,
        "evidence_message_ids": ["m-auth-1"],
        "reason_codes": [],
        "reason_summary": "",
        "confidence": 0.95,
    }


def _runtime_records(candidate: dict | None = None) -> dict[str, dict]:
    record = candidate or _candidate()
    return {"candidate:candidate-1": record}


def test_unauthorized_exclusive_change_is_competing_but_additive_fact_is_accepted() -> None:
    delta = _delta(operations=[
        {
            "field": "deadline",
            "operation": "set",
            "value": "周四 18:00",
            "semantic_key": "task.deadline",
            "conflict_key": "scalar:deadline",
            "target_fact_ids": [],
            "evidence_message_ids": ["m-auth-1"],
            "reason": "",
        },
        {
            "field": "risk",
            "operation": "add",
            "value": "新发现的兼容性风险",
            "semantic_key": "risk.compatibility",
            "conflict_key": None,
            "target_fact_ids": [],
            "evidence_message_ids": ["m-auth-1"],
            "reason": "",
        },
    ])

    batch = compile_mutation_authorization(
        message=_message(),
        deltas=[delta],
        runtime_records=_runtime_records(),
        group_members=[_member(authority=False)],
    )
    command = batch.commands[0]

    assert command.expected_revision == 3
    assert command.authority_verified is False
    assert [item.field for item in command.accepted_ops] == ["risk"]
    assert [item.field for item in command.competing_ops] == ["deadline"]
    assert command.rejected_ops == []

    before = projection_from_runtime_record(
        _candidate(),
        record_type="candidate",
        record_id="candidate-1",
    )
    after = reduce_authorized_task_commands(before, batch.commands)

    assert after.scalar_values["deadline"] == "周五 18:00"
    assert "新发现的兼容性风险" in [
        item.value for item in after.collection_facts["risk"] if item.active
    ]
    assert after.competing_operations[0].value == "周四 18:00"
    assert "scalar:deadline" in after.unresolved_conflict_keys
    assert after.revision == 4


def test_later_authoritative_scalar_decision_retires_older_competing_proposal() -> None:
    proposed_delta = _delta(operations=[{
        "field": "deadline",
        "operation": "set",
        "value": "周四 18:00",
        "semantic_key": "task.deadline",
        "conflict_key": "scalar:deadline",
        "target_fact_ids": [],
        "evidence_message_ids": ["m-auth-1"],
        "reason": "普通成员提出改期建议",
    }])
    proposal_batch = compile_mutation_authorization(
        message=_message(),
        deltas=[proposed_delta],
        runtime_records=_runtime_records(),
        group_members=[_member(authority=False)],
    )
    before = projection_from_runtime_record(
        _candidate(),
        record_type="candidate",
        record_id="candidate-1",
    )
    proposed = reduce_authorized_task_commands(before, proposal_batch.commands)
    assert proposed.unresolved_conflict_keys == ["scalar:deadline"]
    assert proposed.competing_operations[0].active is True

    accepted_delta = _delta(operations=[{
        "field": "deadline",
        "operation": "set",
        "value": "周六 10:00",
        "semantic_key": "task.deadline",
        "conflict_key": "scalar:deadline",
        "target_fact_ids": [],
        "evidence_message_ids": ["m-auth-2"],
        "reason": "负责人给出最终时间",
    }])
    accepted_batch = compile_mutation_authorization(
        message=ChatMessage(
            id="m-auth-2",
            groupId="g-auth",
            author="工程师-小周",
            authorId="human-zhou",
            text="最终按周六十点执行。",
            timestamp="2026-08-17T10:01:00+08:00",
        ),
        deltas=[accepted_delta],
        runtime_records=_runtime_records(_candidate(revision=4)),
        group_members=[_member(authority=True)],
    )
    resolved = reduce_authorized_task_commands(
        proposed,
        accepted_batch.commands,
    )

    assert resolved.scalar_values["deadline"] == "周六 10:00"
    assert resolved.competing_operations[0].active is False
    assert resolved.unresolved_conflict_keys == []
    assert any(
        item.get("kind") == "resolved_competing_operation"
        for item in resolved.audit_log
    )


def test_fact_author_can_retract_own_additive_observation_by_exact_fact_id() -> None:
    candidate = _candidate(revision=3)
    candidate["event"]["field_mutations"] = [{
        "fact_id": "fact-whitelist-blocker",
        "field": "dependencies",
        "semantic_key": "dependency.whitelist_approval",
        "value": "等待生产白名单批准",
        "status": "active",
        "proposed_by": "安全-叶",
    }]
    delta = _delta(operations=[{
        "field": "dependency",
        "operation": "remove",
        "value": None,
        "semantic_key": "dependency.whitelist_approval",
        "conflict_key": None,
        "target_fact_ids": ["fact-whitelist-blocker"],
        "evidence_message_ids": ["m-security-2"],
        "reason": "原阻塞已解除",
    }])
    message = ChatMessage(
        id="m-security-2",
        groupId="g-auth",
        author="安全-叶",
        authorId="security-ye",
        text="白名单已经批准。",
        timestamp="2026-08-17T10:02:00+08:00",
    )
    member = {
        "id": "security-ye",
        "name": "安全-叶",
        "actorType": "human",
        "roles": ["security_reviewer"],
    }

    command = compile_mutation_authorization(
        message=message,
        deltas=[delta],
        runtime_records=_runtime_records(candidate),
        group_members=[member],
    ).commands[0]

    assert [item.field for item in command.accepted_ops] == ["dependency"]
    assert command.competing_ops == []
    assert command.authority_evidence[
        "fact_provenance_operation_fields"
    ] == ["dependency"]


def test_other_actor_cannot_retract_someone_elses_fact() -> None:
    candidate = _candidate(revision=3)
    candidate["event"]["field_mutations"] = [{
        "fact_id": "fact-whitelist-blocker",
        "field": "dependencies",
        "semantic_key": "dependency.whitelist_approval",
        "value": "等待生产白名单批准",
        "status": "active",
        "proposed_by": "安全-叶",
    }]
    delta = _delta(operations=[{
        "field": "dependency",
        "operation": "remove",
        "value": None,
        "semantic_key": "dependency.whitelist_approval",
        "conflict_key": None,
        "target_fact_ids": ["fact-whitelist-blocker"],
        "evidence_message_ids": ["m-auth-1"],
        "reason": "尝试解除他人报告的阻塞",
    }])

    command = compile_mutation_authorization(
        message=_message(),
        deltas=[delta],
        runtime_records=_runtime_records(candidate),
        group_members=[_member(authority=False)],
    ).commands[0]

    assert command.accepted_ops == []
    assert [item.field for item in command.competing_ops] == ["dependency"]


def test_accepted_deliverable_repairs_missing_display_title_on_existing_work() -> None:
    partial = _candidate(revision=3)
    partial["event"]["task_description"]["title"] = None
    delta = _delta(operations=[{
        "field": "deliverable",
        "operation": "set",
        "value": "一份可直接执行的上线整合包",
        "semantic_key": "task.deliverable",
        "conflict_key": "scalar:deliverable",
        "target_fact_ids": [],
        "evidence_message_ids": ["m-auth-1"],
        "reason": "负责人确认最终交付物",
    }])
    batch = compile_mutation_authorization(
        message=_message(),
        deltas=[delta],
        runtime_records=_runtime_records(partial),
        group_members=[_member(authority=True)],
    )
    before = projection_from_runtime_record(
        partial,
        record_type="candidate",
        record_id="candidate-1",
    )
    after = reduce_authorized_task_commands(before, batch.commands)

    assert after.scalar_values["deliverable"] == "一份可直接执行的上线整合包"
    assert after.scalar_values["title"] == "一份可直接执行的上线整合包"
    assert any(
        item.get("kind") == "derived_display_identity"
        for item in after.audit_log
    )


def test_model_authority_reason_cannot_grant_directory_authority() -> None:
    delta = _delta(operations=[{
        "field": "owner",
        "operation": "set",
        "value": "工程师-小周",
        "semantic_key": "task.owner",
        "conflict_key": "scalar:owner",
        "target_fact_ids": [],
        "evidence_message_ids": ["m-auth-1"],
        "reason": "",
    }])
    delta["reason_codes"] = ["authorized_decision", "explicit_owner"]

    command = compile_mutation_authorization(
        message=_message(),
        deltas=[delta],
        runtime_records=_runtime_records(),
        group_members=[_member(authority=False)],
    ).commands[0]

    assert command.authority_verified is False
    assert command.accepted_ops == []
    assert [item.field for item in command.competing_ops] == ["owner"]


def test_free_form_owner_phrase_is_rejected_by_closed_group_directory() -> None:
    delta = _delta(operations=[{
        "field": "owner",
        "operation": "set",
        "value": "需要一起评估、寻找承接者",
        "semantic_key": "task.owner",
        "conflict_key": "scalar:owner",
        "target_fact_ids": [],
        "evidence_message_ids": ["m-auth-1"],
        "reason": "模型把承接请求误写成负责人",
    }])

    command = compile_mutation_authorization(
        message=_message(),
        deltas=[delta],
        runtime_records=_runtime_records(),
        group_members=[
            _member(authority=True),
            {
                "id": "agent-insight",
                "name": "科技洞察助手",
                "actorType": "agent",
            },
        ],
    ).commands[0]

    assert command.accepted_ops == []
    assert command.competing_ops == []
    assert [item.value for item in command.rejected_ops] == [
        "需要一起评估、寻找承接者"
    ]
    owner_audit = command.operation_verdicts[0]
    assert owner_audit.verdict == "rejected"
    assert owner_audit.reason_codes == ["owner_identity_not_in_directory"]


def test_owner_alias_is_canonicalized_before_authorization() -> None:
    delta = _delta(operations=[{
        "field": "owner",
        "operation": "set",
        "value": "@洞察",
        "semantic_key": "task.owner",
        "conflict_key": "scalar:owner",
        "target_fact_ids": [],
        "evidence_message_ids": ["m-auth-1"],
        "reason": "指定群内助手",
    }])

    command = compile_mutation_authorization(
        message=_message(),
        deltas=[delta],
        runtime_records=_runtime_records(),
        group_members=[
            _member(authority=True),
            {
                "id": "agent-insight",
                "name": "科技洞察助手",
                "aliases": ["洞察"],
                "actorType": "agent",
            },
        ],
    ).commands[0]

    assert [item.value for item in command.accepted_ops] == ["科技洞察助手"]
    assert "owner_identity_canonicalized" in (
        command.operation_verdicts[0].reason_codes
    )


def test_non_authoritative_formal_task_scope_expansion_is_competing() -> None:
    delta = _delta(operations=[{
        "field": "scope",
        "operation": "add",
        "value": "按新老用户分层展示",
        "semantic_key": "scope.user_segment",
        "conflict_key": None,
        "target_fact_ids": [],
        "evidence_message_ids": ["m-auth-1"],
        "reason": "新增正式任务范围",
    }])
    delta["link_type"] = "task"
    delta["link_id"] = "task-1"
    delta["reason_codes"] = ["explicit_task_request"]
    task = {
        "id": "task-1",
        "revision": 2,
        "status": "active",
        "title": "周活跃漏斗看板",
        "scope": ["注册到激活漏斗"],
    }

    command = compile_mutation_authorization(
        message=_message(),
        deltas=[delta],
        runtime_records={"task:task-1": task},
        group_members=[_member(authority=False)],
    ).commands[0]

    assert command.accepted_ops == []
    assert [item.field for item in command.competing_ops] == ["scope"]
    assert command.operation_verdicts[0].reason_codes == [
        "formal_task_contract_change_requires_authority"
    ]


def test_promoted_candidate_keeps_formal_task_contract_boundary() -> None:
    delta = _delta(operations=[{
        "field": "scope",
        "operation": "add",
        "value": "按新老用户分层展示",
        "semantic_key": "scope.user_segment",
        "conflict_key": None,
        "target_fact_ids": [],
        "evidence_message_ids": ["m-auth-1"],
        "reason": "扩展已成立任务的范围",
    }])
    delta["link_id"] = "candidate-promoted"
    candidate = {
        "id": "candidate-promoted",
        "revision": 3,
        "status": "pending",
        "target_task_id": "task-dashboard",
        "merged_task_id": "task-dashboard",
        "event": {
            "task_description": {
                "title": "周活跃漏斗看板",
                "scope": ["注册到激活漏斗"],
            },
        },
    }

    command = compile_mutation_authorization(
        message=_message(),
        deltas=[delta],
        runtime_records={"candidate:candidate-promoted": candidate},
        group_members=[_member(authority=False)],
    ).commands[0]

    assert [item.field for item in command.competing_ops] == ["scope"]
    assert command.authority_evidence["formal_work_record"] is True


def test_directory_authority_can_apply_exclusive_and_terminal_changes() -> None:
    delta = _delta(
        event_type="cancel",
        operations=[{
            "field": "deadline",
            "operation": "set",
            "value": "周四 18:00",
            "semantic_key": "task.deadline",
            "conflict_key": "scalar:deadline",
            "target_fact_ids": [],
            "evidence_message_ids": ["m-auth-1"],
            "reason": "",
        }],
    )
    delta["reason_codes"] = ["explicit_cancellation", "authorized_decision"]
    batch = compile_mutation_authorization(
        message=_message(),
        deltas=[delta],
        runtime_records=_runtime_records(),
        group_members=[_member(authority=True)],
    )
    command = batch.commands[0]

    assert command.authority_verified is True
    assert [item.field for item in command.accepted_ops] == ["deadline"]
    assert command.lifecycle_verdict == "accepted"
    assert command.lifecycle_value == "cancelled"

    before = projection_from_runtime_record(
        _candidate(),
        record_type="candidate",
        record_id="candidate-1",
    )
    after = reduce_authorized_task_commands(before, batch.commands)
    assert after.scalar_values["deadline"] == "周四 18:00"
    assert after.lifecycle == "cancelled"
    assert after.revision == 4


def test_missing_exact_reference_is_rejected_without_state_mutation() -> None:
    delta = _delta(operations=[{
        "field": "risk",
        "operation": "add",
        "value": "不存在轨迹上的风险",
        "semantic_key": "risk.missing",
        "conflict_key": None,
        "target_fact_ids": [],
        "evidence_message_ids": ["m-auth-1"],
        "reason": "",
    }])
    batch = compile_mutation_authorization(
        message=_message(),
        deltas=[delta],
        runtime_records={},
        group_members=[_member(authority=True)],
    )
    command = batch.commands[0]

    assert command.identity_verdict == "missing_exact_reference"
    assert command.eligible_for_reducer is False
    assert [item.field for item in command.rejected_ops] == ["risk"]

    after = reduce_authorized_task_commands(None, batch.commands)
    assert after.scalar_values == {}
    assert after.collection_facts == {}
    assert after.revision == 0
    assert after.audit_log[0]["kind"] == "rejected_command"


def test_exact_goal_formation_seed_preserves_facts_and_derives_display_title() -> None:
    delta = _delta(operations=[
        {
            "field": "deliverable",
            "operation": "set",
            "value": "Agent 注册 403 排障与接入说明",
            "semantic_key": "deliverable",
            "conflict_key": "scalar:deliverable",
            "target_fact_ids": [],
            "evidence_message_ids": ["m-auth-1"],
            "reason": "形成可交付产物",
        },
        {
            "field": "objective",
            "operation": "set",
            "value": "解决注册 403 并避免重复踩坑",
            "semantic_key": "objective",
            "conflict_key": "scalar:objective",
            "target_fact_ids": [],
            "evidence_message_ids": ["m-auth-1"],
            "reason": "明确目标",
        },
    ])
    delta.update({
        "link_type": "new_intent",
        "link_id": None,
        "formation_signal": "task_confirmed",
    })
    batch = compile_mutation_authorization(
        message=_message(),
        deltas=[delta],
        runtime_records={},
        group_members=[_member(authority=True)],
    )
    command = batch.commands[0]
    source = CanonicalTaskProjection(
        collection_facts={
            "risk": [CanonicalFact(
                id="goal-risk-1",
                field="risk",
                semantic_key="permission_scope",
                value="service-account 可能缺少 agent:register scope",
                evidence_message_ids=["m-old"],
            )],
        },
        revision=4,
    )
    seed = clone_projection_for_formation(
        source,
        source_work_key="goal:goal-registration",
    )

    shadow = shadow_reduce_authorized_commands(
        batch.commands,
        canonical_states={},
        formation_seeds={command.work_key: seed},
    )

    work = shadow["work_items"][0]
    projection = work["projection"]
    assert work["formation_seeded"] is True
    assert projection["scalar_values"]["title"] == (
        "Agent 注册 403 排障与接入说明"
    )
    assert projection["scalar_values"]["deliverable"] == (
        "Agent 注册 403 排障与接入说明"
    )
    assert projection["collection_values"]["risk"] == [
        "service-account 可能缺少 agent:register scope"
    ]
    assert work["canonical_state"]["revision"] == 1
    assert work["canonical_state"]["audit_log"][0]["kind"] == (
        "formation_seed"
    )
    assert any(
        entry.get("kind") == "derived_display_identity"
        for entry in work["canonical_state"]["audit_log"]
    )


def test_revision_conflict_rejects_stale_command_deterministically() -> None:
    delta = _delta(operations=[{
        "field": "risk",
        "operation": "add",
        "value": "并发风险",
        "semantic_key": "risk.concurrent",
        "conflict_key": None,
        "target_fact_ids": [],
        "evidence_message_ids": ["m-auth-1"],
        "reason": "",
    }])
    batch = compile_mutation_authorization(
        message=_message(),
        deltas=[delta],
        runtime_records=_runtime_records(_candidate(revision=3)),
        group_members=[_member(authority=False)],
    )
    newer_state = projection_from_runtime_record(
        _candidate(revision=4),
        record_type="candidate",
        record_id="candidate-1",
    )

    after = reduce_authorized_task_commands(newer_state, batch.commands)

    assert after.revision == 4
    assert "并发风险" not in [
        item.value for item in after.collection_facts.get("risk", [])
    ]
    assert "revision_conflict" in after.audit_log[-1]["reason"]
    assert verify_authorized_reducer_replay(
        newer_state,
        batch.commands,
    )["deterministic"] is True


def test_command_ids_and_sequential_revisions_are_stable() -> None:
    first = _delta(operations=[{
        "field": "risk",
        "operation": "add",
        "value": "风险 A",
        "semantic_key": "risk.a",
        "conflict_key": None,
        "target_fact_ids": [],
        "evidence_message_ids": ["m-auth-1"],
        "reason": "",
    }])
    second = _delta(operations=[{
        "field": "risk",
        "operation": "add",
        "value": "风险 B",
        "semantic_key": "risk.b",
        "conflict_key": None,
        "target_fact_ids": [],
        "evidence_message_ids": ["m-auth-1"],
        "reason": "",
    }])
    kwargs = {
        "message": _message(),
        "deltas": [first, second],
        "runtime_records": _runtime_records(),
        "group_members": [_member(authority=False)],
    }

    one = compile_mutation_authorization(**kwargs)
    two = compile_mutation_authorization(**kwargs)

    assert [item.command_id for item in one.commands] == [
        item.command_id for item in two.commands
    ]
    assert [item.expected_revision for item in one.commands] == [3, 4]
    before = projection_from_runtime_record(
        _candidate(),
        record_type="candidate",
        record_id="candidate-1",
    )
    after = reduce_authorized_task_commands(before, one.commands)
    assert after.revision == 5
    assert verify_authorized_reducer_replay(before, one.commands)["deterministic"]


def test_product_manager_has_scoped_fields_without_lifecycle_authority() -> None:
    delta = _delta(operations=[{
        "field": "deliverable",
        "operation": "set",
        "value": "一张对比表和三条建议",
        "semantic_key": "task.deliverable",
        "conflict_key": "scalar:deliverable",
        "target_fact_ids": [],
        "evidence_message_ids": ["m-auth-1"],
        "reason": "",
    }])
    delta["task_kind"] = "research"
    member = {
        "id": "product-xia",
        "name": "产品-夏",
        "actorType": "human",
        "roles": ["product_manager"],
    }

    command = compile_mutation_authorization(
        message=_message("产品-夏", "product-xia"),
        deltas=[delta],
        runtime_records=_runtime_records(),
        group_members=[member],
    ).commands[0]

    assert command.authority_verified is False
    assert [item.field for item in command.accepted_ops] == ["deliverable"]
    assert command.competing_ops == []
    assert command.authority_evidence["scoped_operation_fields"] == ["deliverable"]


def test_product_manager_scope_does_not_cover_incident_mutation() -> None:
    delta = _delta(operations=[{
        "field": "deadline",
        "operation": "set",
        "value": "十分钟内",
        "semantic_key": "task.deadline",
        "conflict_key": "scalar:deadline",
        "target_fact_ids": [],
        "evidence_message_ids": ["m-auth-1"],
        "reason": "",
    }])
    delta["task_kind"] = "incident_response"
    member = {
        "id": "product-xia",
        "name": "产品-夏",
        "actorType": "human",
        "roles": ["product_manager"],
    }

    command = compile_mutation_authorization(
        message=_message("产品-夏", "product-xia"),
        deltas=[delta],
        runtime_records=_runtime_records(),
        group_members=[member],
    ).commands[0]

    assert command.accepted_ops == []
    assert [item.field for item in command.competing_ops] == ["deadline"]


def test_directory_can_configure_exact_task_and_field_authority() -> None:
    delta = _delta(operations=[{
        "field": "deadline",
        "operation": "set",
        "value": "周四 18:00",
        "semantic_key": "task.deadline",
        "conflict_key": "scalar:deadline",
        "target_fact_ids": [],
        "evidence_message_ids": ["m-auth-1"],
        "reason": "",
    }])
    member = {
        "id": "human-zhou",
        "name": "工程师-小周",
        "actorType": "human",
        "metadata": {
            "mutation_authority": {
                "task_kinds": ["coordination_project"],
                "fields": ["deadline"],
            },
        },
    }

    command = compile_mutation_authorization(
        message=_message(),
        deltas=[delta],
        runtime_records=_runtime_records(),
        group_members=[member],
    ).commands[0]

    assert [item.field for item in command.accepted_ops] == ["deadline"]
    assert command.authority_evidence["scoped_operation_fields"] == ["deadline"]


def test_security_reviewer_can_resolve_access_operation_dependency_only() -> None:
    delta = _delta(operations=[{
        "field": "dependency",
        "operation": "remove",
        "value": None,
        "semantic_key": "access_authorization",
        "conflict_key": None,
        "target_fact_ids": ["fact-access-pending"],
        "evidence_message_ids": ["m-auth-1"],
        "reason": "批准已生效",
    }])
    delta["task_kind"] = "access_operation"
    reviewer = {
        "id": "human-zhou",
        "name": "工程师-小周",
        "actorType": "human",
        "roles": ["security_reviewer"],
    }

    command = compile_mutation_authorization(
        message=_message(),
        deltas=[delta],
        runtime_records=_runtime_records(),
        group_members=[reviewer],
    ).commands[0]

    assert command.authority_verified is False
    assert [item.field for item in command.accepted_ops] == ["dependency"]
    assert command.competing_ops == []
    assert command.authority_evidence["scoped_operation_fields"] == ["dependency"]


def test_candidate_originator_can_confirm_exact_pending_candidate_with_typed_agreement() -> None:
    candidate = _candidate()
    candidate.update({
        "origin_message_id": "m-origin",
        "history": [{
            "message_id": "m-origin",
            "event": {
                "task_description": {"participants": ["工程师-小周"]},
                "field_mutations": [{"proposed_by": "工程师-小周"}],
            },
        }],
    })
    delta = _delta(operations=[{
        "field": "deadline",
        "operation": "set",
        "value": "周四 18:00",
        "semantic_key": "task.deadline",
        "conflict_key": "scalar:deadline",
        "target_fact_ids": [],
        "evidence_message_ids": ["m-auth-1"],
        "reason": "",
    }])
    delta["formation_signal"] = "task_confirmed"

    command = compile_mutation_authorization(
        message=_message(),
        deltas=[delta],
        runtime_records=_runtime_records(candidate),
        group_members=[_member(authority=False)],
        verified_confirmation_delta_indexes={0},
    ).commands[0]

    assert command.authority_verified is True
    assert command.authority_evidence["basis"] == (
        "candidate_originator_typed_confirmation"
    )
    assert [item.field for item in command.accepted_ops] == ["deadline"]


def test_candidate_originator_can_refine_own_pending_candidate_fields() -> None:
    candidate = _candidate()
    candidate.update({
        "origin_message_id": "m-origin",
        "history": [{
            "message_id": "m-origin",
            "event": {
                "field_mutations": [{"proposed_by": "工程师-小周"}],
            },
        }],
    })
    delta = _delta(operations=[{
        "field": "deadline",
        "operation": "set",
        "value": "周四 18:00",
        "semantic_key": "task.deadline",
        "conflict_key": "scalar:deadline",
        "target_fact_ids": [],
        "evidence_message_ids": ["m-auth-1"],
        "reason": "补充自己提案的截止时间",
    }])

    command = compile_mutation_authorization(
        message=_message(),
        deltas=[delta],
        runtime_records=_runtime_records(candidate),
        group_members=[_member(authority=False)],
    ).commands[0]

    assert command.authority_verified is False
    assert [item.field for item in command.accepted_ops] == ["deadline"]
    assert command.competing_ops == []
    assert command.authority_evidence[
        "candidate_originator_field_authority"
    ] is True


def test_candidate_originator_confirmation_uses_resolved_goal_lineage() -> None:
    candidate = _candidate()
    candidate.update({
        "origin_message_id": "m-origin",
        "history": [{
            "message_id": "m-origin",
            "event": {
                "task_description": {"participants": ["工程师-小周"]},
                "field_mutations": [{"proposed_by": "工程师-小周"}],
            },
        }],
    })
    delta = _delta(operations=[{
        "field": "deadline",
        "operation": "set",
        "value": "周四 18:00",
        "semantic_key": "task.deadline",
        "conflict_key": "scalar:deadline",
        "target_fact_ids": [],
        "evidence_message_ids": ["m-auth-1"],
        "reason": "",
    }])
    delta.update({
        "link_type": "goal",
        "link_id": "goal-payment",
        "formation_signal": "task_confirmed",
    })

    command = compile_mutation_authorization(
        message=_message(),
        deltas=[delta],
        runtime_records=_runtime_records(candidate),
        group_members=[_member(authority=False)],
        identity_resolutions=[{
            "event_index": 0,
            "outcome": "resolved_exact_goal_lineage",
            "resolved_link_type": "candidate",
            "resolved_link_id": candidate["id"],
        }],
        verified_confirmation_delta_indexes={0},
    ).commands[0]

    assert command.resolved_work_ref_type == "candidate"
    assert command.authority_verified is True
    assert command.authority_evidence["basis"] == (
        "candidate_originator_typed_confirmation"
    )
    assert [item.field for item in command.accepted_ops] == ["deadline"]


def test_candidate_originator_task_delta_alone_updates_fields_but_not_authority() -> None:
    candidate = _candidate()
    candidate.update({
        "origin_message_id": "m-origin",
        "history": [{
            "message_id": "m-origin",
            "event": {"field_mutations": [{"proposed_by": "工程师-小周"}]},
        }],
    })
    delta = _delta(operations=[{
        "field": "deadline",
        "operation": "set",
        "value": "周四 18:00",
        "semantic_key": "task.deadline",
        "conflict_key": "scalar:deadline",
        "target_fact_ids": [],
        "evidence_message_ids": ["m-auth-1"],
        "reason": "",
    }])
    delta["formation_signal"] = "task_confirmed"

    command = compile_mutation_authorization(
        message=_message(),
        deltas=[delta],
        runtime_records=_runtime_records(candidate),
        group_members=[_member(authority=False)],
    ).commands[0]

    assert command.authority_verified is False
    assert [item.field for item in command.accepted_ops] == ["deadline"]
    assert command.competing_ops == []
    assert command.authority_evidence[
        "candidate_originator_field_authority"
    ] is True


def test_complete_request_is_not_execution_authorization_even_for_decision_maker() -> None:
    delta = _delta(operations=[])
    delta.update({
        "formation_signal": "task_confirmed",
        "execution_commitment": "request_only",
    })

    command = compile_mutation_authorization(
        message=_message(),
        deltas=[delta],
        runtime_records=_runtime_records(),
        group_members=[_member(authority=True)],
    ).commands[0]

    assert command.authority_verified is True
    assert command.execution_commitment == "request_only"
    assert command.execution_commitment_verdict == "request_only"
    assert command.execution_commitment_reason_codes == [
        "request_is_not_execution_authorization"
    ]


def test_candidate_originator_approver_confirmation_authorizes_execution() -> None:
    candidate = _candidate()
    candidate.update({
        "origin_message_id": "m-origin",
        "history": [{
            "message_id": "m-origin",
            "event": {
                "field_mutations": [{"proposed_by": "工程师-小周"}],
            },
        }],
    })
    delta = _delta(operations=[])
    delta.update({
        "formation_signal": "task_confirmed",
        "execution_commitment": "approver_confirmation",
    })

    command = compile_mutation_authorization(
        message=_message(),
        deltas=[delta],
        runtime_records=_runtime_records(candidate),
        group_members=[_member(authority=False)],
    ).commands[0]

    assert command.authority_verified is True
    assert command.execution_commitment_verdict == "accepted"
    assert "existing_work_authority_verified" in (
        command.execution_commitment_reason_codes
    )


def test_non_origin_participant_cannot_confirm_candidate_with_typed_agreement() -> None:
    candidate = _candidate()
    candidate.update({
        "origin_message_id": "m-origin",
        "history": [{
            "message_id": "m-origin",
            "event": {"field_mutations": [{"proposed_by": "需求-小王"}]},
        }],
    })
    delta = _delta(operations=[])
    delta["formation_signal"] = "task_confirmed"

    command = compile_mutation_authorization(
        message=_message(),
        deltas=[delta],
        runtime_records=_runtime_records(candidate),
        group_members=[_member(authority=False)],
        verified_confirmation_delta_indexes={0},
    ).commands[0]

    assert command.authority_verified is False


def test_typed_origin_provenance_outranks_broad_participant_list() -> None:
    candidate = _candidate()
    candidate.update({
        "origin_message_id": "m-origin",
        "history": [{
            "message_id": "m-origin",
            "event": {
                "task_description": {"participants": ["工程师-小周"]},
                "field_mutations": [{"proposed_by": "需求-小王"}],
            },
        }],
    })
    delta = _delta(operations=[{
        "field": "deadline",
        "operation": "set",
        "value": "周四 18:00",
        "semantic_key": "task.deadline",
        "conflict_key": "scalar:deadline",
        "target_fact_ids": [],
        "evidence_message_ids": ["m-auth-1"],
        "reason": "",
    }])

    command = compile_mutation_authorization(
        message=_message(),
        deltas=[delta],
        runtime_records=_runtime_records(candidate),
        group_members=[_member(authority=False)],
    ).commands[0]

    assert command.authority_verified is False
    assert command.accepted_ops == []
    assert [item.field for item in command.competing_ops] == ["deadline"]
    assert command.authority_evidence[
        "candidate_originator_field_authority"
    ] is False
    assert command.authority_evidence["basis"] == "none"
