from gmagent.policy_evidence import (
    compile_authorized_state_effect_plan,
    compile_formal_task_change_obligation,
    compile_guarded_high_risk_execution,
    compile_pending_execution_continuation,
    typed_human_delivery_proposal_in_progress,
)
from gmagent.task_readiness import project_result_readiness_profile
from gmagent.schema import (
    FieldMutation,
    IntentResult,
    MessageAct,
    MessageFact,
    StructuredTaskDescription,
    TaskEvent,
)


def test_typed_human_delivery_proposal_uses_observation_not_target_guess() -> None:
    result = IntentResult(message_acts=[MessageAct(
        act_type="refine",
        semantic_kind="durable_work",
        operation="refine",
        link_type="new_goal",
        goal_key="campaign-poster",
        goal="快闪活动海报重导",
        fact_updates=[
            MessageFact(key="deliverable", value="重导后的活动海报"),
            MessageFact(key="deadline", value="明天中午前"),
        ],
        evidence_message_ids=["m-poster"],
        confidence=0.9,
    )])

    assert typed_human_delivery_proposal_in_progress(
        result,
        author="设计-小葵",
        author_id="designer-xiaokui",
        group_members=[{
            "id": "designer-xiaokui",
            "name": "设计-小葵",
            "actor_type": "human",
        }],
    )


def test_pure_scope_question_is_not_a_committed_human_delivery() -> None:
    result = IntentResult(message_acts=[MessageAct(
        act_type="question",
        semantic_kind="coordination",
        operation="open",
        link_type="new_goal",
        goal_key="campaign-audience",
        goal="确认名单范围",
        fact_updates=[],
        evidence_message_ids=["m-audience"],
        confidence=0.9,
    )])

    assert not typed_human_delivery_proposal_in_progress(
        result,
        author="数据-大宇",
        author_id="data-dayu",
        group_members=[{
            "id": "data-dayu",
            "name": "数据-大宇",
            "actor_type": "human",
        }],
    )


def test_formal_task_contract_change_compiles_from_authority_verdict_only() -> None:
    projection = compile_formal_task_change_obligation({
        "mutation_authorization": {
            "commands": [{
                "source_delta_index": 0,
                "resolved_work_ref_type": "task",
                "resolved_work_ref_id": "task-dashboard",
                "identity_verdict": "resolved_exact",
                "authority_verified": False,
                "reason_codes": ["explicit_task_request"],
                "operation_verdicts": [{
                    "operation": {
                        "field": "scope",
                        "operation": "add",
                        "value": "按新老用户分层展示",
                    },
                    "verdict": "competing",
                    "reason_codes": [
                        "formal_task_contract_change_requires_authority"
                    ],
                }],
            }],
        },
    })

    assert projection["required"] is True
    assert projection["matches"] == [{
        "sourceDeltaIndex": 0,
        "workRefType": "task",
        "workRefId": "task-dashboard",
        "blockingFields": ["scope"],
    }]


def test_formal_task_change_obligation_rejects_model_reason_without_verdict() -> None:
    projection = compile_formal_task_change_obligation({
        "mutation_authorization": {
            "commands": [{
                "source_delta_index": 0,
                "resolved_work_ref_type": "task",
                "resolved_work_ref_id": "task-dashboard",
                "identity_verdict": "resolved_exact",
                "authority_verified": False,
                "reason_codes": ["explicit_task_request"],
                "operation_verdicts": [{
                    "operation": {"field": "scope"},
                    "verdict": "accepted",
                    "reason_codes": ["model_claimed_change"],
                }],
            }],
        },
    })

    assert projection["required"] is False


def test_authorized_state_effect_plan_commits_exact_task_update_only() -> None:
    meta = {
        "mutation_authorization": {
            "commands": [{
                "source_delta_index": 0,
                "resolved_work_ref_type": "task",
                "resolved_work_ref_id": "task-insight",
                "identity_verdict": "resolved_exact",
                "event_type": "update",
                "authority_verified": True,
                "eligible_for_reducer": True,
                "accepted_ops": [{"field": "deadline"}],
                "competing_ops": [],
                "rejected_ops": [],
            }],
        },
    }

    plan = compile_authorized_state_effect_plan(meta)

    assert plan["effects"] == [{
        "sourceDeltaIndex": 0,
        "effect": "commit_update",
        "workRefType": "task",
        "workRefId": "task-insight",
        "acceptedFields": ["deadline"],
    }]

    meta["mutation_authorization"]["commands"][0]["competing_ops"] = [
        {"field": "deadline"}
    ]
    assert compile_authorized_state_effect_plan(meta)["effects"] == []


def test_pending_execution_continuation_uses_persisted_assignment_and_missing_field() -> None:
    meta = {
        "state_effect_plan": {
            "effects": [{
                "sourceDeltaIndex": 0,
                "effect": "commit_update",
                "workRefType": "task",
                "workRefId": "task-insight",
                "acceptedFields": ["deadline", "acceptance_criteria"],
            }],
        },
    }
    tasks = {
        "task-insight": {
            "missing_fields": ["deadline", "risk_review"],
            "execution_assignment": {
                "owner": "科技洞察助手",
                "source": "capability_resolver",
                "status": "selected_for_planning",
            },
        },
    }

    projection = compile_pending_execution_continuation(meta, tasks=tasks)

    assert projection["eligible"] is True
    assert projection["matches"][0]["taskId"] == "task-insight"
    assert projection["matches"][0]["completedFields"] == ["deadline"]

    projection = compile_pending_execution_continuation(
        meta,
        tasks=tasks,
        active_agent_tasks=[{
            "source_task_id": "task-insight",
            "status": "queued",
        }],
    )
    assert projection["eligible"] is False


def test_promoted_candidate_formal_change_compiles_from_authority_audit() -> None:
    projection = compile_formal_task_change_obligation({
        "mutation_authorization": {
            "commands": [{
                "source_delta_index": 0,
                "resolved_work_ref_type": "candidate",
                "resolved_work_ref_id": "candidate-dashboard",
                "identity_verdict": "resolved_exact",
                "authority_verified": False,
                "authority_evidence": {"formal_work_record": True},
                "operation_verdicts": [{
                    "operation": {
                        "field": "scope",
                        "operation": "add",
                        "value": "按新老用户分层展示",
                    },
                    "verdict": "competing",
                    "reason_codes": [
                        "formal_task_contract_change_requires_authority"
                    ],
                }],
            }],
        },
    })

    assert projection["required"] is True
    assert projection["matches"][0]["workRefType"] == "candidate"


def test_guarded_high_risk_execution_requires_complete_typed_envelope() -> None:
    result = IntentResult(task_events=[TaskEvent(
        event_type="decision",
        operation="require_confirmation",
        link_type="candidate",
        link_id="candidate-incident",
        task_kind="incident_response",
        formation_signal="task_confirmed",
        task_description=StructuredTaskDescription(title="异常恢复"),
        evidence_message_ids=["m-incident"],
        confidence=0.95,
    )])
    meta = {
        "mutation_authorization": {
            "commands": [{
                "source_delta_index": 0,
                "resolved_work_ref_type": "candidate",
                "resolved_work_ref_id": "candidate-incident",
                "identity_verdict": "resolved_exact",
                "authority_verified": True,
                "eligible_for_reducer": True,
                "accepted_ops": [
                    {"field": "dependency"},
                    {"field": "execution_steps"},
                    {"field": "deadline"},
                    {"field": "deliverable"},
                ],
                "competing_ops": [],
                "rejected_ops": [],
            }],
        },
    }

    projection = compile_guarded_high_risk_execution(result, meta)

    assert projection["eligible"] is True
    assert projection["matches"][0]["sourceDeltaIndex"] == 0

    meta["mutation_authorization"]["commands"][0]["accepted_ops"].pop()
    assert compile_guarded_high_risk_execution(result, meta)["eligible"] is False


def test_guarded_incident_accepts_acceptance_boundary_and_ordered_steps() -> None:
    result = IntentResult(task_events=[TaskEvent(
        event_type="decision",
        operation="require_confirmation",
        link_type="candidate",
        link_id="candidate-incident",
        task_kind="incident_response",
        formation_signal="task_confirmed",
        task_description=StructuredTaskDescription(title="退款异常恢复"),
        evidence_message_ids=["m-incident"],
        confidence=0.95,
    )])
    meta = {
        "mutation_authorization": {
            "commands": [{
                "source_delta_index": 0,
                "resolved_work_ref_type": "candidate",
                "resolved_work_ref_id": "candidate-incident",
                "identity_verdict": "resolved_exact",
                "authority_verified": True,
                "eligible_for_reducer": True,
                "accepted_ops": [
                    {"field": "deadline"},
                    {"field": "execution_steps"},
                    {"field": "acceptance_criteria"},
                ],
                "competing_ops": [],
                "rejected_ops": [],
            }],
        },
    }

    assert compile_guarded_high_risk_execution(result, meta)["eligible"] is True


def test_existing_work_human_step_is_typed_commitment_without_duplicate_act_facts() -> None:
    result = IntentResult(
        message_acts=[MessageAct(
            act_type="refine",
            semantic_kind="durable_work",
            operation="refine",
            link_type="new_goal",
            goal_key="campaign-poster",
            goal="快闪活动海报",
            fact_updates=[],
            evidence_message_ids=["m-poster-step"],
            confidence=0.9,
        )],
        task_events=[TaskEvent(
            event_type="update",
            operation="propose_update",
            affected_fields=["participants", "execution_steps", "scope"],
            link_type="candidate",
            link_id="candidate-campaign",
            work_relation="same_work",
            task_kind="coordination_project",
            formation_signal="none",
            task_description=StructuredTaskDescription(
                participants=["设计-小葵"],
                execution_steps=["完成海报重导"],
                scope=["文案选择待市场负责人确认"],
            ),
            evidence_message_ids=["m-poster-step"],
            confidence=0.9,
        )],
    )

    assert typed_human_delivery_proposal_in_progress(
        result,
        author="设计-小葵",
        author_id="designer-xiaokui",
        group_members=[{
            "id": "designer-xiaokui",
            "name": "设计-小葵",
            "actor_type": "human",
        }],
    )


def test_current_typed_delivery_suppresses_echo_without_repeated_participant() -> None:
    result = IntentResult(
        message_acts=[MessageAct(
            act_type="refine",
            semantic_kind="durable_work",
            operation="refine",
            link_type="goal",
            link_id="goal-campaign",
            goal_key="campaign-poster",
            goal="重导快闪活动海报",
            fact_updates=[],
            evidence_message_ids=["m-current-delivery"],
            confidence=0.9,
        )],
        task_events=[TaskEvent(
            event_type="update",
            operation="propose_update",
            affected_fields=["execution_steps", "deadline"],
            link_type="candidate",
            link_id="candidate-campaign",
            work_relation="same_work",
            task_kind="coordination_project",
            formation_signal="none",
            task_description=StructuredTaskDescription(
                execution_steps=["重导海报并交付"],
                deadline="明天中午前",
            ),
            evidence_message_ids=["m-current-delivery"],
            confidence=0.9,
        )],
    )

    assert typed_human_delivery_proposal_in_progress(
        result,
        author="设计-小葵",
        author_id="designer-xiaokui",
        message_id="m-current-delivery",
        group_members=[{
            "id": "designer-xiaokui",
            "name": "设计-小葵",
            "actor_type": "human",
        }],
    )


def test_existing_work_scalar_delivery_bundle_suppresses_immediate_echo() -> None:
    result = IntentResult(
        message_acts=[MessageAct(
            act_type="refine",
            semantic_kind="durable_work",
            operation="refine",
            link_type="goal",
            link_id="goal-campaign",
            goal_key="campaign-poster",
            goal="重导快闪活动海报",
            fact_updates=[],
            evidence_message_ids=["m-scalar-delivery"],
            confidence=0.9,
        )],
        task_events=[TaskEvent(
            event_type="update",
            operation="propose_update",
            affected_fields=["deliverable", "owner", "deadline"],
            link_type="candidate",
            link_id="candidate-campaign",
            work_relation="same_work",
            task_kind="coordination_project",
            formation_signal="none",
            task_description=StructuredTaskDescription(
                deliverable="快闪活动海报",
                owner="设计-小葵",
                deadline="明天中午前",
            ),
            evidence_message_ids=["m-scalar-delivery"],
            confidence=0.9,
        )],
    )

    assert typed_human_delivery_proposal_in_progress(
        result,
        author="设计-小葵",
        author_id="designer-xiaokui",
        message_id="m-scalar-delivery",
        group_members=[{
            "id": "designer-xiaokui",
            "name": "设计-小葵",
            "actor_type": "human",
        }],
    )


def test_existing_work_scalar_delivery_does_not_require_duplicate_message_act() -> None:
    result = IntentResult(task_events=[TaskEvent(
        event_type="update",
        operation="propose_update",
        affected_fields=["participants", "deliverable", "deadline"],
        link_type="candidate",
        link_id="candidate-campaign",
        work_relation="same_work",
        task_kind="coordination_project",
        formation_signal="none",
        task_description=StructuredTaskDescription(
            participants=["设计-小葵"],
            deliverable="重导海报",
            deadline="明天中午前",
        ),
        evidence_message_ids=["m-task-only-delivery"],
        confidence=0.9,
    )])

    assert typed_human_delivery_proposal_in_progress(
        result,
        author="设计-小葵",
        author_id="designer-xiaokui",
        message_id="m-task-only-delivery",
        group_members=[{
            "id": "designer-xiaokui",
            "name": "设计-小葵",
            "actor_type": "human",
        }],
    )


def test_child_work_scalar_delivery_is_a_bounded_human_proposal() -> None:
    result = IntentResult(
        message_acts=[MessageAct(
            act_type="question",
            semantic_kind="task_update",
            operation="refine",
            link_type="goal",
            link_id="goal-campaign",
            goal_key="goal-campaign",
            goal="快闪活动发布",
            evidence_message_ids=["m-child-poster"],
            confidence=0.9,
        )],
        task_events=[TaskEvent(
            event_type="create",
            operation="propose_update",
            affected_fields=["deliverable", "owner", "deadline"],
            link_type="new_intent",
            work_relation="child_work",
            parent_link_type="candidate",
            parent_link_id="candidate-campaign",
            task_kind="document_generation",
            formation_signal="task_proposed",
            task_description=StructuredTaskDescription(
                deliverable="重导海报",
                owner="设计-小葵",
                deadline="明天中午前",
            ),
            evidence_message_ids=["m-child-poster"],
            confidence=0.9,
        )],
    )

    assert typed_human_delivery_proposal_in_progress(
        result,
        author="设计-小葵",
        author_id="designer-xiaokui",
        message_id="m-child-poster",
        group_members=[{
            "id": "designer-xiaokui",
            "name": "设计-小葵",
            "actor_type": "human",
        }],
    )


def test_task_only_bounded_step_suppresses_immediate_echo() -> None:
    result = IntentResult(task_events=[TaskEvent(
        event_type="update",
        operation="propose_update",
        affected_fields=["execution_steps", "deadline"],
        link_type="candidate",
        link_id="candidate-campaign",
        work_relation="same_work",
        task_kind="coordination_project",
        formation_signal="none",
        task_description=StructuredTaskDescription(
            execution_steps=["设计重导海报"],
            deadline="明天中午前",
        ),
        evidence_message_ids=["m-task-only-step"],
        confidence=0.9,
    )])

    assert typed_human_delivery_proposal_in_progress(
        result,
        author="设计-小葵",
        author_id="designer-xiaokui",
        message_id="m-task-only-step",
        group_members=[{
            "id": "designer-xiaokui",
            "name": "设计-小葵",
            "actor_type": "human",
        }],
    )


def test_current_participant_and_typed_time_prove_bounded_handoff() -> None:
    result = IntentResult(task_events=[TaskEvent(
        event_type="update",
        operation="propose_update",
        affected_fields=["participants", "deadline"],
        link_type="candidate",
        link_id="candidate-campaign",
        work_relation="same_work",
        task_kind="coordination_project",
        formation_signal="none",
        task_description=StructuredTaskDescription(
            participants=["设计-小葵"],
            deadline="明天中午前",
        ),
        evidence_message_ids=["m-participant-time"],
        confidence=0.9,
    )])

    assert typed_human_delivery_proposal_in_progress(
        result,
        author="设计-小葵",
        author_id="designer-xiaokui",
        message_id="m-participant-time",
        group_members=[{
            "id": "designer-xiaokui",
            "name": "设计-小葵",
            "actor_type": "human",
        }],
    )


def test_task_update_act_and_bounded_scalar_delivery_suppress_echo() -> None:
    result = IntentResult(
        message_acts=[MessageAct(
            act_type="inform",
            semantic_kind="task_update",
            operation="refine",
            link_type="goal",
            link_id="goal-campaign",
            goal_key="campaign",
            goal="快闪活动",
            evidence_message_ids=["m-task-update-delivery"],
            confidence=0.9,
        )],
        task_events=[TaskEvent(
            event_type="update",
            operation="propose_update",
            affected_fields=["deliverable", "deadline"],
            link_type="candidate",
            link_id="candidate-campaign",
            work_relation="same_work",
            task_kind="coordination_project",
            formation_signal="none",
            task_description=StructuredTaskDescription(
                deliverable="设计重导海报",
                deadline="明天中午前",
            ),
            evidence_message_ids=["m-task-update-delivery"],
            confidence=0.9,
        )],
    )

    assert typed_human_delivery_proposal_in_progress(
        result,
        author="设计-小葵",
        author_id="designer-xiaokui",
        message_id="m-task-update-delivery",
        group_members=[{
            "id": "designer-xiaokui",
            "name": "设计-小葵",
            "actor_type": "human",
        }],
    )


def test_typed_milestone_key_proves_bounded_human_delivery() -> None:
    result = IntentResult(
        message_acts=[MessageAct(
            act_type="refine",
            semantic_kind="durable_work",
            operation="refine",
            link_type="goal",
            link_id="goal-campaign",
            goal_key="campaign-poster",
            goal="重导快闪活动海报",
            fact_updates=[],
            evidence_message_ids=["m-poster-milestone"],
            confidence=0.9,
        )],
        task_events=[TaskEvent(
            event_type="update",
            operation="propose_update",
            affected_fields=[
                "participants", "deliverable", "acceptance_criteria",
            ],
            link_type="candidate",
            link_id="candidate-campaign",
            work_relation="same_work",
            task_kind="coordination_project",
            formation_signal="none",
            task_description=StructuredTaskDescription(
                deliverable="活动海报",
                participants=["设计-小葵"],
                acceptance_criteria=["海报按约定时间交付"],
            ),
            field_mutations=[FieldMutation(
                field="acceptance_criteria",
                operation="add",
                semantic_key="poster_deadline",
                value="海报按约定时间交付",
                evidence_message_ids=["m-poster-milestone"],
            )],
            evidence_message_ids=["m-poster-milestone"],
            confidence=0.9,
        )],
    )

    assert typed_human_delivery_proposal_in_progress(
        result,
        author="设计-小葵",
        author_id="designer-xiaokui",
        message_id="m-poster-milestone",
        group_members=[{
            "id": "designer-xiaokui",
            "name": "设计-小葵",
            "actor_type": "human",
        }],
    )


def test_low_risk_schedule_uses_its_own_typed_readiness_contract() -> None:
    result = IntentResult(task_events=[TaskEvent(
        event_type="create",
        operation="propose_update",
        affected_fields=["title", "deadline"],
        link_type="new_intent",
        work_relation="independent_work",
        task_kind="calendar_change",
        task_description=StructuredTaskDescription(
            title="销售复盘改期",
            constraints=["从周五 16:00 改到下周一 10:30，参会人不变"],
            acceptance_criteria=["旧邀请失效且新邀请已发送给原参会人"],
        ),
        evidence_message_ids=["m-schedule"],
        confidence=0.9,
    )])
    projection = {
        "readiness_score": 65,
        "missing_fields": ["owner", "scope"],
        "suggestion_ready": False,
        "status": "active",
        "has_unresolved_conflicts": False,
    }

    updated = project_result_readiness_profile(projection, result)

    assert updated["suggestion_ready"] is True
    assert updated["readiness_score"] == 100
    assert updated["missing_fields"] == []
    assert updated["readiness_contract"] == "calendar_change.v1"
    assert projection["suggestion_ready"] is False


def test_calendar_readiness_accepts_deadline_and_participants_without_redundant_constraints() -> None:
    result = IntentResult(task_events=[TaskEvent(
        event_type="create",
        operation="propose_update",
        affected_fields=["title", "deadline", "participants"],
        link_type="new_intent",
        work_relation="independent_work",
        task_kind="calendar_change",
        task_description=StructuredTaskDescription(
            title="创建评审会",
            deadline="下周二上午十点",
            participants=["产品组"],
        ),
        evidence_message_ids=["m-schedule-typed"],
        confidence=0.9,
    )])
    updated = project_result_readiness_profile({
        "readiness_score": 55,
        "missing_fields": ["acceptance_criteria"],
        "suggestion_ready": False,
        "status": "active",
        "has_unresolved_conflicts": False,
    }, result)

    assert updated["suggestion_ready"] is True
    assert updated["missing_fields"] == []
    assert updated["completion_contract_source"] is None
    assert updated["completion_contract"] == []


def test_general_task_keeps_generic_readiness_unchanged() -> None:
    result = IntentResult(task_events=[TaskEvent(
        event_type="create",
        operation="propose_update",
        affected_fields=["title"],
        link_type="new_intent",
        work_relation="independent_work",
        task_kind="general",
        task_description=StructuredTaskDescription(title="待讨论事项"),
        evidence_message_ids=["m-general"],
        confidence=0.9,
    )])
    projection = {
        "readiness_score": 30,
        "missing_fields": ["owner", "deadline"],
        "suggestion_ready": False,
    }

    assert project_result_readiness_profile(projection, result) == projection


def test_calendar_profile_does_not_invent_execution_contract() -> None:
    result = IntentResult(task_events=[TaskEvent(
        event_type="create",
        operation="propose_update",
        affected_fields=["title", "constraints"],
        link_type="new_intent",
        work_relation="independent_work",
        task_kind="calendar_change",
        task_description=StructuredTaskDescription(
            title="销售复盘改期",
            constraints=["从周五 16:00 改到下周一 10:30，参会人不变"],
        ),
        evidence_message_ids=["m-schedule-default-contract"],
        confidence=0.9,
    )])
    projection = {
        "readiness_score": 60,
        "missing_fields": ["acceptance_criteria"],
        "suggestion_ready": False,
        "status": "active",
        "has_unresolved_conflicts": False,
    }

    updated = project_result_readiness_profile(projection, result)

    assert updated["suggestion_ready"] is True
    assert updated["completion_contract_source"] is None
    assert updated["completion_contract"] == []
    assert result.task_events[0].task_description.acceptance_criteria == []
