from __future__ import annotations

import json

import pytest

from gmagent.domain_contracts import ObservedTaskDelta

from gmagent.schema import (
    CollaborationIntent,
    GmAgentDecision,
    IntentResult,
    ModelExecutionDecision,
    StructuredTaskDescription,
    TaskEvent,
)
from gmagent.task_delta_contract import (
    INTENT_DELTA_OUTPUT_SCHEMA,
    CollaborationSignal,
    IntentDeltaResult,
    TaskDelta,
    TaskFieldOperation,
    canonicalize_task_delta_transport_aliases,
    intent_delta_to_legacy,
    legacy_to_intent_delta,
)


def _envelope(*deltas: TaskDelta) -> IntentDeltaResult:
    return IntentDeltaResult(
        is_task_related=bool(deltas),
        message_role_in_task="new_task" if deltas else "irrelevant",
        task_deltas=list(deltas),
        context_links=[],
        collaboration_signal=CollaborationSignal(kind="none", confidence=1),
        execution_decision=ModelExecutionDecision(action="skip"),
    )


def test_v3_schema_has_one_task_fact_channel() -> None:
    properties = INTENT_DELTA_OUTPUT_SCHEMA["properties"]
    assert properties["schema_version"]["enum"] == ["3.0"]
    delta = properties["task_deltas"]["items"]["properties"]
    assert "field_ops" in delta
    assert "task_description" not in delta
    assert "affected_fields" not in delta
    assert "field_mutations" not in delta
    assert "gm_agent_decision" not in properties
    assert "should_gm_agent_speak" not in properties
    assert "execution_decision" not in properties
    assert delta["operation"]["enum"] == [
        "propose_update",
        "require_confirmation",
    ]
    assert "collaboration_signal" in properties
    collaboration = properties["collaboration_signal"]["properties"]
    assert {
        "work_ref_type",
        "work_ref_id",
        "task_delta_index",
        "blocking_fields",
        "evidence_message_ids",
    }.issubset(collaboration)
    assert len(json.dumps(INTENT_DELTA_OUTPUT_SCHEMA, ensure_ascii=False)) < 8500


def test_task_delta_stage_discards_legacy_execution_authority() -> None:
    value = IntentDeltaResult(
        is_task_related=False,
        message_role_in_task="irrelevant",
        task_deltas=[],
        context_links=[],
        collaboration_signal=CollaborationSignal(kind="none", confidence=1),
        execution_decision=ModelExecutionDecision(
            action="execute_agent",
            request_target="agent",
            addressing_basis="explicit_assistant_request",
            kind="query",
        ),
    )

    assert value.execution_decision.action == "skip"


def test_collaboration_signal_has_typed_work_reference_shape() -> None:
    signal = CollaborationSignal(
        kind="blocking_ambiguity",
        work_ref_type="task_delta",
        task_delta_index=0,
        blocking_fields=["scope", "scope"],
        evidence_message_ids=["m1", "m1"],
        confidence=0.9,
    )

    assert signal.blocking_fields == ["scope"]
    assert signal.evidence_message_ids == ["m1"]


def test_no_action_collaboration_cannot_hide_typed_medium_blocker() -> None:
    with pytest.raises(ValueError, match="kind none contradicts"):
        CollaborationSignal(
            kind="none",
            urgency="medium",
            work_ref_type="candidate",
            work_ref_id="candidate-api-migration",
            blocking_fields=["risk"],
            evidence_message_ids=["m-blocked"],
            reason_codes=["risk_or_blocker"],
            reason="The current work cannot continue.",
            confidence=0.8,
        )
    with pytest.raises(ValueError, match="requires work_ref_id"):
        CollaborationSignal(
            kind="blocking_ambiguity",
            work_ref_type="task",
            confidence=0.9,
        )


def test_same_work_without_identity_remains_parseable_for_semantic_gate() -> None:
    delta = TaskDelta(
        event_type="update",
        operation="propose_update",
        link_type="new_intent",
        link_id=None,
        work_relation="same_work",
        formation_signal="task_proposed",
        field_ops=[TaskFieldOperation(
            field="title",
            operation="set",
            value="快闪活动发布调整",
            evidence_message_ids=["m-identity"],
        )],
        evidence_message_ids=["m-identity"],
        confidence=0.9,
    )

    assert delta.work_relation == "same_work"


def test_v6_identity_never_rewrites_create_or_update_semantics() -> None:
    with pytest.raises(ValueError, match="new_intent cannot update"):
        ObservedTaskDelta(
            intent_key="payment_recovery",
            event_type="update",
            operation="propose_update",
            link_type="new_intent",
            link_id=None,
            work_relation="independent_work",
            task_kind="incident_response",
            formation_signal="task_confirmed",
            execution_commitment="approver_confirmation",
            field_ops=[TaskFieldOperation(
                field="title", operation="set", value="支付恢复包",
                semantic_key="title", evidence_message_ids=["m1"],
            )],
            evidence_message_ids=["m1"],
            confidence=0.9,
        )


def test_v6_existing_target_requires_exact_link_id() -> None:
    with pytest.raises(ValueError, match="exact non-empty link_id"):
        ObservedTaskDelta(
            intent_key="payment_recovery",
            event_type="update",
            operation="propose_update",
            link_type="task",
            link_id=None,
            work_relation="same_work",
            task_kind="incident_response",
            formation_signal="task_confirmed",
            execution_commitment="approver_confirmation",
            field_ops=[],
            evidence_message_ids=["m1"],
            confidence=0.9,
        )


@pytest.mark.parametrize(("trigger", "directive"), [
    ("deadline_only", "permission_only"),
    ("approval_only", "permission_only"),
    ("explicit_start", "proceed_now"),
    ("explicit_continue", "proceed_now"),
    ("explicit_no_wait", "proceed_now"),
    ("actual_reschedule", "proceed_now"),
    ("explicit_agent_handoff", "proceed_now"),
    ("none", "none"),
])
def test_v6_execution_directive_is_projected_from_semantic_trigger(
    trigger: str,
    directive: str,
) -> None:
    delta = ObservedTaskDelta(
        intent_key="payment_recovery",
        event_type="update",
        operation="propose_update",
        link_type="task",
        link_id="task-payment",
        work_relation="same_work",
        task_kind="incident_response",
        formation_signal="task_confirmed",
        execution_commitment="approver_confirmation",
        execution_trigger=trigger,
        execution_directive="proceed_now",  # Untrusted redundant input.
        field_ops=[],
        evidence_message_ids=["m1"],
        confidence=0.9,
    )

    assert delta.execution_directive == directive
    assert "execution_trigger" not in delta.to_task_delta().model_dump()


def test_v6_preserves_all_trigger_evidence_and_projects_strongest() -> None:
    delta = ObservedTaskDelta(
        intent_key="payment_recovery",
        event_type="update",
        operation="propose_update",
        link_type="task",
        link_id="task-payment",
        work_relation="same_work",
        task_kind="incident_response",
        formation_signal="task_confirmed",
        execution_commitment="approver_confirmation",
        execution_triggers=(
            "deadline_only", "explicit_continue", "explicit_no_wait",
        ),
        field_ops=[],
        evidence_message_ids=["m1"],
        confidence=0.9,
    )

    assert delta.execution_triggers == (
        "deadline_only", "explicit_continue", "explicit_no_wait",
    )
    assert delta.execution_trigger == "explicit_no_wait"
    assert delta.execution_directive == "proceed_now"


def test_collection_field_plural_aliases_are_transport_only() -> None:
    payload = {
        "task_deltas": [{
            "field_ops": [
                {"field": "constraint", "operation": "add", "value": "只读"},
                {"field": "dependencies", "operation": "add", "value": "SBOM"},
                {"field": "risks", "operation": "add", "value": "生产风险"},
            ]
        }]
    }
    canonicalizations: list[str] = []

    canonicalize_task_delta_transport_aliases(payload, canonicalizations)

    assert [item["field"] for item in payload["task_deltas"][0]["field_ops"]] == [
        "constraints",
        "dependency",
        "risk",
    ]
    assert canonicalizations == [
        "structural_work_relation_default:task_deltas[0]:same_work",
        "collection_field_alias:task_deltas[0].field_ops[0]:constraint->constraints",
        "collection_field_alias:task_deltas[0].field_ops[1]:dependencies->dependency",
        "collection_field_alias:task_deltas[0].field_ops[2]:risks->risk",
    ]


def test_empty_legacy_root_plan_and_field_op_keys_are_transport_only() -> None:
    payload = {
        "user_execution_plan": None,
        "task_deltas": [{
            "field_ops": [{
                "field": "title",
                "operation": "set",
                "value": "退款恢复",
                "operation_note": "",
                "evidence_message_ids_extra": [],
            }],
        }],
    }
    canonicalizations: list[str] = []

    canonicalize_task_delta_transport_aliases(payload, canonicalizations)

    assert "user_execution_plan" not in payload
    operation = payload["task_deltas"][0]["field_ops"][0]
    assert "operation_note" not in operation
    assert "evidence_message_ids_extra" not in operation
    assert "removed_empty_legacy_root_field:user_execution_plan" in canonicalizations
    assert any(
        item.endswith(".operation_note") for item in canonicalizations
    )
    assert any(
        item.endswith(".evidence_message_ids_extra") for item in canonicalizations
    )


def test_unique_nested_envelope_fields_are_projected_without_semantic_repair() -> None:
    collaboration = {
        "kind": "none",
        "target_user": None,
        "target_scope": "group",
        "urgency": "low",
        "work_ref_type": "none",
        "work_ref_id": None,
        "task_delta_index": None,
        "blocking_fields": [],
        "evidence_message_ids": ["m1"],
        "reason_codes": [],
        "reason": "",
        "confidence": 0.9,
    }
    payload = {
        "task_deltas": [{
            "field_ops": [],
            "context_links": [],
            "collaboration_signal": collaboration,
        }],
    }
    canonicalizations: list[str] = []

    canonicalize_task_delta_transport_aliases(payload, canonicalizations)

    assert payload["context_links"] == []
    assert payload["collaboration_signal"] == collaboration
    assert "context_links" not in payload["task_deltas"][0]
    assert "collaboration_signal" not in payload["task_deltas"][0]
    assert canonicalizations[:2] == [
        "unique_task_delta_envelope_field_projection:context_links",
        "unique_task_delta_envelope_field_projection:collaboration_signal",
    ]


def test_none_collaboration_drops_only_an_incomplete_optional_reference() -> None:
    payload = {
        "task_deltas": [],
        "collaboration_signal": {
            "kind": "none",
            "work_ref_type": "task",
            "work_ref_id": None,
            "task_delta_index": None,
        },
    }
    canonicalizations: list[str] = []

    canonicalize_task_delta_transport_aliases(payload, canonicalizations)

    assert payload["collaboration_signal"]["work_ref_type"] == "none"
    assert payload["collaboration_signal"]["work_ref_id"] is None
    assert payload["collaboration_signal"]["task_delta_index"] is None
    assert canonicalizations == ["normalized_none_collaboration_reference"]


def test_non_null_legacy_root_plan_still_fails_closed() -> None:
    payload = {
        "schema_version": "3.0",
        "is_task_related": False,
        "message_role_in_task": "irrelevant",
        "task_deltas": [],
        "context_links": [],
        "collaboration_signal": {
            "kind": "none",
            "confidence": 1,
        },
        "user_execution_plan": {"mode": "user_defined"},
    }
    canonicalizations: list[str] = []

    canonicalize_task_delta_transport_aliases(payload, canonicalizations)

    assert "user_execution_plan" in payload
    with pytest.raises(ValueError, match="Extra inputs"):
        IntentDeltaResult.model_validate(payload)


def test_closed_vocabulary_context_and_priority_aliases_are_transport_only() -> None:
    payload = {
        "context_links": [{"relation": "updates"}],
        "task_deltas": [{
            "field_ops": [{
                "field": "priority",
                "operation": "set",
                "value": "P0",
            }],
        }],
    }
    canonicalizations: list[str] = []

    canonicalize_task_delta_transport_aliases(payload, canonicalizations)

    assert payload["context_links"][0]["relation"] == "references"
    assert payload["task_deltas"][0]["field_ops"][0]["value"] == "urgent"
    assert canonicalizations == [
        "context_relation_alias:updates->references",
        "structural_work_relation_default:task_deltas[0]:same_work",
        "priority_alias:task_deltas[0].field_ops[0]:P0->urgent",
    ]


def test_capability_spelling_is_canonicalized_to_task_kind_family() -> None:
    payload = {
        "task_deltas": [{
            "task_kind": "campaign_coordination",
            "field_ops": [],
        }],
    }
    canonicalizations: list[str] = []

    canonicalize_task_delta_transport_aliases(payload, canonicalizations)

    assert payload["task_deltas"][0]["task_kind"] == "coordination_project"
    assert "task_kind_alias:task_deltas[0]:campaign_coordination->coordination_project" in canonicalizations


def test_multiple_deliverables_are_losslessly_coalesced_at_transport_boundary() -> None:
    payload = {
        "task_deltas": [{
            "field_ops": [
                {
                    "field": "deliverable",
                    "operation": "set",
                    "value": "差异结论",
                    "semantic_key": "conclusion",
                    "evidence_message_ids": ["m1"],
                    "reason": "需要说明差异",
                },
                {
                    "field": "deliverable",
                    "operation": "supersede",
                    "value": "复核清单",
                    "semantic_key": "review-list",
                    "target_fact_ids": ["fact-old"],
                    "evidence_message_ids": ["m1", "m2"],
                    "reason": "需要可复核",
                },
                {
                    "field": "risk",
                    "operation": "add",
                    "value": "重复退款",
                },
            ],
        }],
    }
    canonicalizations: list[str] = []

    canonicalize_task_delta_transport_aliases(payload, canonicalizations)

    field_ops = payload["task_deltas"][0]["field_ops"]
    assert field_ops == [
        {
            "field": "deliverable",
            "operation": "supersede",
            "value": "差异结论；复核清单",
            "semantic_key": "deliverable",
            "evidence_message_ids": ["m1", "m2"],
            "reason": "需要说明差异；需要可复核",
            "conflict_key": "scalar:deliverable",
            "target_fact_ids": ["fact-old"],
        },
        {
            "field": "risk",
            "operation": "add",
            "value": "重复退款",
        },
    ]
    assert canonicalizations == [
        "structural_work_relation_default:task_deltas[0]:same_work",
        "delta_evidence_derived_from_field_ops:task_deltas[0]",
        "composite_deliverable_coalesced:task_deltas[0].field_ops[0]"
    ]


def test_authorized_goal_commit_requires_explicit_formation_boundary() -> None:
    with pytest.raises(ValueError, match="reserved for promotion"):
        TaskDelta(
            event_type="update",
            operation="commit_update",
            link_type="goal",
            link_id="goal-refund",
            formation_signal="none",
            field_ops=[],
            evidence_message_ids=["m1"],
            reason_codes=[
                "explicit_decision",
                "authorized_decision",
                "consensus_reached",
            ],
            confidence=0.95,
        )


def test_transport_normalizes_confirm_alias_and_non_promoting_goal_commit() -> None:
    payload = {
        "task_deltas": [{
            "event_type": "confirm",
            "operation": "commit_update",
            "link_type": "goal",
            "link_id": "goal-refund",
            "work_relation": "same_work",
            "formation_signal": "none",
            "field_ops": [],
        }]
    }
    canonicalizations: list[str] = []

    canonicalize_task_delta_transport_aliases(payload, canonicalizations)

    delta = payload["task_deltas"][0]
    assert delta["event_type"] == "decision"
    assert delta["operation"] == "propose_update"
    assert canonicalizations == [
        "event_type_alias:task_deltas[0]:confirm->decision",
        "goal_lifecycle_boundary:task_deltas[0]:commit_update->propose_update",
    ]

    delta = TaskDelta(
        event_type="update",
        operation="commit_update",
        link_type="goal",
        link_id="goal-refund",
        formation_signal="task_confirmed",
        field_ops=[],
        evidence_message_ids=["m1"],
        reason_codes=[
            "explicit_decision",
            "authorized_decision",
            "consensus_reached",
        ],
        confidence=0.95,
    )
    assert delta.formation_signal == "task_confirmed"


def test_ordinary_goal_fact_update_cannot_use_commit_operation() -> None:
    with pytest.raises(ValueError, match="reserved for promotion"):
        TaskDelta(
            event_type="update",
            operation="commit_update",
            link_type="goal",
            link_id="goal-refund",
            work_relation="same_work",
            formation_signal="none",
            field_ops=[TaskFieldOperation(
                field="deadline",
                operation="set",
                value="13:30",
                evidence_message_ids=["m1"],
            )],
            evidence_message_ids=["m1"],
            confidence=0.9,
        )


def test_terminal_goal_commit_is_not_a_task_promotion() -> None:
    delta = TaskDelta(
        event_type="cancel",
        operation="commit_update",
        link_type="goal",
        link_id="goal-coupon",
        work_relation="same_work",
        formation_signal="task_rejected",
        field_ops=[],
        evidence_message_ids=["m1"],
        reason_codes=["explicit_cancellation", "authorized_decision"],
        confidence=0.95,
    )

    assert delta.operation == "commit_update"
    assert delta.formation_signal == "task_rejected"


def test_root_scalar_bundle_is_deferred_to_identity_and_authority_layers() -> None:
    delta = TaskDelta(
        event_type="update",
        operation="propose_update",
        link_type="goal",
        link_id="goal-renewal",
        work_relation="same_work",
        formation_signal="none",
        field_ops=[
            TaskFieldOperation(
                field="owner",
                operation="set",
                value="运营-唐",
                evidence_message_ids=["m1"],
            ),
            TaskFieldOperation(
                field="deadline",
                operation="set",
                value="今天 17:00",
                evidence_message_ids=["m1"],
            ),
            TaskFieldOperation(
                field="scope",
                operation="add",
                value="ARR 十万以上且活跃下降超过 20%",
                evidence_message_ids=["m1"],
            ),
        ],
        evidence_message_ids=["m1"],
        reason_codes=["explicit_owner", "explicit_deadline"],
        confidence=0.9,
    )

    # The protocol layer cannot know whether the author owns the whole work or
    # only a child deliverable. Identity and directory-backed reducer policy
    # decide that later; rejecting here silently loses legitimate commitments.
    assert delta.link_id == "goal-renewal"
    assert {item.field for item in delta.field_ops} == {
        "owner",
        "deadline",
        "scope",
    }


def test_descriptive_priority_is_rejected_at_task_delta_boundary() -> None:
    with pytest.raises(ValueError, match="prioritization criteria"):
        TaskFieldOperation(
            field="priority",
            operation="set",
            value="优先处理 CVSS 9 分以上",
        )


def test_diagnostic_deadline_reason_does_not_override_task_facts() -> None:
    delta = TaskDelta(
        event_type="update",
        operation="propose_update",
        link_type="candidate",
        link_id="candidate-report",
        work_relation="same_work",
        formation_signal="none",
        field_ops=[
            TaskFieldOperation(
                field="owner",
                operation="set",
                value="设计-姚",
                evidence_message_ids=["m1"],
            )
        ],
        evidence_message_ids=["m1"],
        reason_codes=["explicit_owner", "explicit_deadline"],
        confidence=0.8,
    )
    assert {item.field for item in delta.field_ops} == {"owner"}
    assert "explicit_deadline" in delta.reason_codes


def test_unique_exact_context_link_fills_omitted_delta_link_id() -> None:
    payload = {
        "task_deltas": [{
            "link_type": "candidate",
            "link_id": None,
            "field_ops": [],
        }],
        "context_links": [{
            "link_type": "candidate",
            "link_id": "candidate-1",
            "task_title": "业务周报",
        }],
    }
    canonicalizations: list[str] = []

    canonicalize_task_delta_transport_aliases(payload, canonicalizations)

    assert payload["task_deltas"][0]["link_id"] == "candidate-1"
    assert canonicalizations == [
        "structural_work_relation_default:task_deltas[0]:same_work",
        "exact_context_link_id_projection:task_deltas[0].link_id"
    ]


def test_unique_exact_context_identity_corrects_missing_cross_type_link() -> None:
    payload = {
        "task_deltas": [{
            "link_type": "task",
            "link_id": None,
            "work_relation": "same_work",
            "operation": "propose_update",
            "field_ops": [],
        }],
        "context_links": [{
            "link_type": "goal",
            "link_id": "goal-campaign",
            "task_title": "快闪活动发布计划",
        }],
    }
    canonicalizations: list[str] = []

    canonicalize_task_delta_transport_aliases(payload, canonicalizations)

    assert payload["task_deltas"][0]["link_type"] == "goal"
    assert payload["task_deltas"][0]["link_id"] == "goal-campaign"
    assert canonicalizations == [
        "unique_exact_context_identity_projection:task_deltas[0]:task->goal",
    ]


def test_multiple_context_identities_do_not_guess_missing_cross_type_link() -> None:
    payload = {
        "task_deltas": [{
            "link_type": "task",
            "link_id": None,
            "work_relation": "same_work",
            "field_ops": [],
        }],
        "context_links": [
            {"link_type": "goal", "link_id": "goal-a"},
            {"link_type": "candidate", "link_id": "candidate-b"},
        ],
    }
    canonicalizations: list[str] = []

    canonicalize_task_delta_transport_aliases(payload, canonicalizations)

    assert payload["task_deltas"][0]["link_type"] == "task"
    assert payload["task_deltas"][0]["link_id"] is None
    assert canonicalizations == []


def test_work_relation_is_a_required_provider_contract() -> None:
    delta_schema = INTENT_DELTA_OUTPUT_SCHEMA["properties"]["task_deltas"][
        "items"
    ]

    assert "work_relation" in delta_schema["required"]
    assert delta_schema["properties"]["work_relation"]["enum"] == [
        "same_work",
        "child_work",
        "independent_work",
    ]
    assert "parent_link_type" in delta_schema["required"]
    assert "parent_link_id" in delta_schema["required"]


def test_child_work_missing_parent_is_preserved_for_identity_quarantine() -> None:
    child_without_parent = TaskDelta(
        event_type="create",
        operation="propose_update",
        link_type="new_intent",
        link_id=None,
        work_relation="child_work",
        parent_link_type=None,
        parent_link_id=None,
        formation_signal="task_proposed",
        evidence_message_ids=["m1"],
        confidence=0.9,
    )

    assert child_without_parent.work_relation == "child_work"
    assert child_without_parent.parent_link_type is None
    assert child_without_parent.parent_link_id is None


def test_child_work_accepts_an_exact_non_self_parent() -> None:

    child = TaskDelta(
        event_type="create",
        operation="propose_update",
        link_type="new_intent",
        link_id=None,
        work_relation="child_work",
        parent_link_type="candidate",
        parent_link_id="candidate-parent",
        formation_signal="task_proposed",
        evidence_message_ids=["m1"],
        confidence=0.9,
    )

    assert child.parent_link_type == "candidate"
    assert child.parent_link_id == "candidate-parent"


def test_milestone_time_cannot_overwrite_work_item_deadline() -> None:
    with pytest.raises(ValueError, match="milestone-scoped time"):
        TaskFieldOperation(
            field="deadline",
            operation="set",
            value="周五中午",
            semantic_key="milestone.customer_notice",
            evidence_message_ids=["m1"],
        )

    step = TaskFieldOperation(
        field="execution_steps",
        operation="add",
        value="周五中午前写好客户公告",
        semantic_key="milestone.customer_notice",
        evidence_message_ids=["m1"],
    )
    assert step.field == "execution_steps"

    with pytest.raises(ValueError, match="milestone-scoped time"):
        TaskFieldOperation(
            field="deadline",
            operation="set",
            value="半小时左右",
            semantic_key="failure_split_eta",
            evidence_message_ids=["m1"],
        )


def test_independent_work_cannot_mutate_existing_identity() -> None:
    with pytest.raises(ValueError, match="must use link_type new_intent"):
        TaskDelta(
            event_type="update",
            operation="propose_update",
            link_type="candidate",
            link_id="candidate-1",
            work_relation="independent_work",
            formation_signal="none",
            evidence_message_ids=["m1"],
            confidence=0.9,
        )


def test_existing_identity_relation_is_structurally_normalized_at_transport() -> None:
    payload = {
        "task_deltas": [{
            "event_type": "cancel",
            "operation": "propose_update",
            "link_type": "goal",
            "link_id": "goal-coupon",
            "work_relation": "independent_work",
            "parent_link_type": None,
            "parent_link_id": None,
            "formation_signal": "task_rejected",
            "field_ops": [],
            "evidence_message_ids": ["m1"],
            "reason_codes": ["explicit_cancellation"],
            "reason_summary": "cancel the exact proposal",
            "confidence": 0.95,
        }],
    }
    canonicalizations: list[str] = []

    canonicalize_task_delta_transport_aliases(payload, canonicalizations)

    assert payload["task_deltas"][0]["work_relation"] == "same_work"
    assert canonicalizations == [
        "existing_identity_relation_normalized:"
        "task_deltas[0]:independent_work->same_work"
    ]
    IntentDeltaResult.model_validate({
        "schema_version": "3.0",
        "is_task_related": True,
        "message_role_in_task": "cancel_task",
        "task_deltas": payload["task_deltas"],
        "context_links": [],
        "collaboration_signal": {
            "kind": "none",
            "target_user": None,
            "target_scope": "group",
            "urgency": "low",
            "reason_codes": [],
            "reason": "",
            "confidence": 0.9,
        },
        "execution_decision": {
            "action": "skip",
            "kind": "none",
            "context_mode": "current_message_only",
            "retrieval_scope": "current_scope",
            "retrieval_query": None,
            "request_target": "human_group",
            "addressing_basis": "group_human_question",
            "reason_codes": [],
            "reason": "",
            "confidence": 0.9,
        },
    })


def test_empty_delta_evidence_is_losslessly_derived_from_field_operations() -> None:
    payload = {
        "task_deltas": [{
            "link_type": "goal",
            "link_id": "goal-refund",
            "work_relation": "same_work",
            "evidence_message_ids": [],
            "field_ops": [
                {"field": "deadline", "evidence_message_ids": ["m16"]},
                {"field": "execution_steps", "evidence_message_ids": ["m16", "m15"]},
            ],
        }],
    }
    canonicalizations: list[str] = []

    canonicalize_task_delta_transport_aliases(payload, canonicalizations)

    assert payload["task_deltas"][0]["evidence_message_ids"] == ["m16", "m15"]
    assert "delta_evidence_derived_from_field_ops:task_deltas[0]" in canonicalizations


def test_goal_identity_is_supported_at_both_typed_input_boundaries() -> None:
    context_enum = INTENT_DELTA_OUTPUT_SCHEMA["properties"]["context_links"][
        "items"
    ]["properties"]["link_type"]["enum"]
    delta_enum = INTENT_DELTA_OUTPUT_SCHEMA["properties"]["task_deltas"][
        "items"
    ]["properties"]["link_type"]["enum"]
    assert "goal" in context_enum
    assert "goal" in delta_enum


def test_goal_delta_is_projected_before_legacy_task_reducer() -> None:
    delta = TaskDelta(
        event_type="update",
        operation="propose_update",
        link_type="goal",
        link_id="goal-1",
        formation_signal="none",
        field_ops=[TaskFieldOperation(
            field="risk",
            operation="add",
            value="异步压缩改动尚未证实",
            evidence_message_ids=["m1"],
        )],
        evidence_message_ids=["m1"],
        confidence=0.9,
    )

    legacy = intent_delta_to_legacy(_envelope(delta))

    assert legacy.task_events[0].link_type == "new_intent"
    assert legacy.task_events[0].link_id is None
    assert any(
        item.link_type == "goal" and item.link_id == "goal-1"
        for item in legacy.context_links
    )
    assert legacy.canonical_task_deltas[0]["link_type"] == "goal"


def test_missing_candidate_id_is_parseable_for_identity_resolution() -> None:
    delta = TaskDelta(
        event_type="update",
        operation="propose_update",
        link_type="candidate",
        link_id=None,
        formation_signal="none",
        field_ops=[],
        evidence_message_ids=["m1"],
        confidence=0.7,
    )

    assert delta.link_type == "candidate"
    assert delta.link_id is None


def test_candidate_cancellation_derives_rejected_formation_signal() -> None:
    delta = TaskDelta(
        event_type="cancel",
        operation="propose_update",
        link_type="candidate",
        link_id="candidate-1",
        formation_signal="none",
        field_ops=[],
        evidence_message_ids=["m1"],
        reason_codes=["explicit_cancellation", "authorized_decision"],
        confidence=0.95,
    )

    assert delta.formation_signal == "task_rejected"


def test_cancel_requires_explicit_cancellation_evidence() -> None:
    with pytest.raises(ValueError, match="requires explicit_cancellation"):
        TaskDelta(
            event_type="cancel",
            operation="propose_update",
            link_type="task",
            link_id="task-1",
            formation_signal="task_rejected",
            field_ops=[TaskFieldOperation(
                field="constraints",
                operation="add",
                value="仅允许隔离试点",
                semantic_key="deployment_boundary",
                evidence_message_ids=["m2"],
            )],
            evidence_message_ids=["m2"],
            reason_codes=["explicit_constraint", "authorized_decision"],
            confidence=0.95,
        )


def test_unresolved_cancellation_requires_prior_proposal_provenance() -> None:
    with pytest.raises(ValueError, match="prior proposal evidence"):
        TaskDelta(
            event_type="cancel",
            operation="propose_update",
            link_type="new_intent",
            link_id=None,
            work_relation="independent_work",
            formation_signal="task_rejected",
            field_ops=[],
            evidence_message_ids=["m2"],
            reason_codes=["explicit_cancellation"],
            confidence=0.95,
        )

    delta = TaskDelta(
        event_type="cancel",
        operation="propose_update",
        link_type="new_intent",
        link_id=None,
        work_relation="independent_work",
        formation_signal="task_rejected",
        field_ops=[],
        evidence_message_ids=["m2", "m1"],
        reason_codes=["explicit_cancellation"],
        confidence=0.95,
    )
    assert delta.evidence_message_ids == ["m2", "m1"]


def test_authorized_runnable_candidate_decision_requires_confirmation() -> None:
    with pytest.raises(ValueError, match="requires formation_signal task_confirmed"):
        TaskDelta(
            event_type="update",
            operation="propose_update",
            link_type="candidate",
            link_id="candidate-1",
            formation_signal="none",
            field_ops=[],
            evidence_message_ids=["m1"],
            reason_codes=[
                "explicit_decision",
                "authorized_decision",
                "agent_task_runnable",
            ],
            confidence=0.95,
        )


def test_remove_can_use_stable_semantic_key_without_runtime_fact_id() -> None:
    operation = TaskFieldOperation(
        field="risk",
        operation="remove",
        value=None,
        semantic_key="new_customer_metric_ambiguity",
        evidence_message_ids=["m2"],
    )

    assert operation.target_fact_ids == []


def test_delta_adapter_projects_collection_once_and_preserves_operation() -> None:
    delta = TaskDelta(
        event_type="create",
        operation="propose_update",
        link_type="new_intent",
        link_id=None,
        formation_signal="task_proposed",
        field_ops=[
            TaskFieldOperation(
                field="title",
                operation="set",
                value="支付异常排查",
                semantic_key="title",
                evidence_message_ids=["m1"],
            ),
            TaskFieldOperation(
                field="constraints",
                operation="add",
                value="只读查询生产日志",
                semantic_key="production_access",
                evidence_message_ids=["m1"],
            ),
        ],
        evidence_message_ids=["m1"],
        reason_codes=["explicit_task_request"],
        confidence=0.95,
    )
    legacy = intent_delta_to_legacy(_envelope(delta))
    event = legacy.task_events[0]
    assert event.task_description.title == "支付异常排查"
    assert event.task_description.constraints == ["只读查询生产日志"]
    assert len(event.field_mutations) == 1
    assert event.field_mutations[0].semantic_key == "production_access"
    assert legacy.canonical_task_deltas == [delta.model_dump()]


def test_legacy_shadow_adapter_deduplicates_description_and_mutation() -> None:
    legacy = IntentResult(
        is_task_related=True,
        message_role_in_task="new_task",
        task_events=[TaskEvent(
            event_type="create",
            operation="propose_update",
            link_type="new_intent",
            formation_signal="task_proposed",
            task_description=StructuredTaskDescription(
                title="支付异常排查",
                constraints=["只读查询生产日志"],
            ),
            field_mutations=[{
                "field": "constraints",
                "operation": "add",
                "semantic_key": "production_access",
                "value_mode": "additive",
                "conflict_group": None,
                "value": "只读查询生产日志",
                "target_fact_ids": [],
                "reason": "用户约束",
                "evidence_message_ids": ["m1"],
            }],
            evidence_message_ids=["m1"],
            confidence=0.9,
        )],
    )
    delta = legacy_to_intent_delta(legacy).task_deltas[0]
    values = [
        (item.field, item.value)
        for item in delta.field_ops
        if item.field == "constraints"
    ]
    assert values == [("constraints", "只读查询生产日志")]


def test_scalar_conflicts_and_duplicate_operations_fail_closed() -> None:
    common = {
        "event_type": "deadline_change",
        "operation": "propose_update",
        "link_type": "candidate",
        "link_id": "candidate-1",
        "formation_signal": "none",
        "evidence_message_ids": ["m1"],
        "confidence": 0.8,
    }
    with pytest.raises(ValueError, match="multiple current values"):
        TaskDelta(**common, field_ops=[
            TaskFieldOperation(
                field="deadline", operation="set", value="今天 17:00",
            ),
            TaskFieldOperation(
                field="deadline", operation="set", value="明天 10:00",
            ),
        ])


def test_scalar_removal_is_retained_in_canonical_shadow() -> None:
    delta = TaskDelta(
        event_type="update",
        operation="propose_update",
        link_type="candidate",
        link_id="candidate-1",
        formation_signal="none",
        field_ops=[TaskFieldOperation(
            field="deadline",
            operation="remove",
            value="今天 17:00",
            semantic_key="deadline",
        )],
        evidence_message_ids=["m1"],
        confidence=0.9,
    )
    legacy = intent_delta_to_legacy(_envelope(delta))
    assert legacy.canonical_task_deltas[0]["field_ops"][0]["operation"] == "remove"
    # The historical v2 projection has no scalar-removal representation; the
    # canonical shadow is therefore the lossless source during migration.
    assert legacy.task_events[0].task_description.deadline is None


def test_v3_collaboration_signal_cannot_directly_authorize_dispatch() -> None:
    value = IntentDeltaResult(
        is_task_related=True,
        message_role_in_task="decision",
        task_deltas=[],
        context_links=[],
        collaboration_signal=CollaborationSignal(
            kind="agent_handoff",
            target_scope="agent_only",
            reason_codes=["agent_handoff_requested"],
            reason="用户询问 Agent 承接",
            confidence=0.9,
        ),
        execution_decision=ModelExecutionDecision(action="skip"),
    )
    legacy = intent_delta_to_legacy(value)
    assert legacy.gm_agent_decision.action == "suggest_agent_task"
    assert legacy.gm_agent_decision.action != "create_agent_task"
    assert legacy.canonical_collaboration_signal["kind"] == "agent_handoff"


def test_direct_answer_signal_stays_out_of_gm_collaboration_lane() -> None:
    value = IntentDeltaResult(
        is_task_related=False,
        message_role_in_task="irrelevant",
        task_deltas=[],
        context_links=[],
        collaboration_signal=CollaborationSignal(
            kind="direct_answer_request", confidence=0.95,
        ),
        execution_decision=ModelExecutionDecision(
            action="execute_agent",
            request_target="agent",
            addressing_basis="explicit_assistant_request",
            kind="query",
        ),
    )
    legacy = intent_delta_to_legacy(value)
    assert legacy.gm_agent_decision.action == "silence"
    # Task extraction no longer authors direct execution.  The MessageAct
    # observation is the only model input consumed by Policy Compiler.
    assert legacy.execution_decision.action == "skip"


def test_confirmed_calendar_change_schema_preserves_incomplete_observation() -> None:
    common = {
        "event_type": "create",
        "operation": "propose_update",
        "link_type": "new_intent",
        "link_id": None,
        "work_relation": "independent_work",
        "task_kind": "calendar_change",
        "formation_signal": "task_confirmed",
        "evidence_message_ids": ["m-calendar"],
        "reason_codes": ["agent_task_runnable"],
        "confidence": 0.9,
    }
    incomplete = TaskDelta(**common, field_ops=[
        TaskFieldOperation(
            field="title",
            operation="set",
            value="销售复盘改期",
            evidence_message_ids=["m-calendar"],
        ),
        TaskFieldOperation(
            field="constraints",
            operation="add",
            value="改到下周一 10:30，参会人不变",
            evidence_message_ids=["m-calendar"],
        ),
    ])
    assert incomplete.task_kind == "calendar_change"

    valid = TaskDelta(**common, field_ops=[
        TaskFieldOperation(
            field="title",
            operation="set",
            value="销售复盘改期",
            evidence_message_ids=["m-calendar"],
        ),
        TaskFieldOperation(
            field="constraints",
            operation="add",
            value="改到下周一 10:30，参会人不变",
            evidence_message_ids=["m-calendar"],
        ),
        TaskFieldOperation(
            field="acceptance_criteria",
            operation="add",
            value="旧邀请失效且新邀请已发送给原参会人",
            evidence_message_ids=["m-calendar"],
        ),
    ])
    assert valid.task_kind == "calendar_change"
    CollaborationSignal,
