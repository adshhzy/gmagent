from __future__ import annotations

import unittest

from gmagent.schema import (
    ChatMessage,
    FieldMutation,
    GmAgentDecision,
    IntentResult,
    StructuredTaskDescription,
    TaskEvent,
)
from gmagent.state_merger import (
    TaskStateStore,
    _active_fact_values,
    _find_active_fact_conflicts,
    _new_task_record,
)


class TaskFactResolutionTest(unittest.TestCase):
    def setUp(self) -> None:
        self.store = TaskStateStore()

    def message(self, message_id: str, author: str) -> ChatMessage:
        message = ChatMessage(
            id=message_id,
            groupId="fact-resolution-test",
            author=author,
            text=message_id,
            timestamp="2026-07-10T00:00:00Z",
        )
        self.store.add_message(message)
        return message

    def merge(self, message: ChatMessage, event: TaskEvent) -> dict:
        # Fact-resolution tests seed a trusted formal task before exercising updates.
        if (
            event.event_type == "create"
            and event.link_type == "task"
            and event.link_id
            and event.link_id not in self.store.tasks
        ):
            self.store.tasks[event.link_id] = _new_task_record(event.link_id, event.task_title)
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="decision",
            task_events=[event],
        )
        return self.store.merge_intent(
            message,
            result,
            {"provider": "test", "model": "test"},
        )

    def test_final_decision_supersedes_pending_proposal(self) -> None:
        create_message = self.message("m1", "SRE")
        self.merge(
            create_message,
            TaskEvent(
                event_type="create",
                operation="commit_update",
                affected_fields=["title", "owner", "deadline", "constraints"],
                link_type="task",
                link_id="task_alert",
                task_description=StructuredTaskDescription(
                    title="Payment decline alert",
                    owner="SRE",
                    deadline="today 18:00",
                    constraints=["Publish the alert configuration"],
                ),
                field_mutations=[
                    FieldMutation(
                        field="constraints",
                        operation="add",
                        semantic_key="delivery.configuration",
                        value="Publish the alert configuration",
                        evidence_message_ids=["m1"],
                    )
                ],
                evidence_message_ids=["m1"],
                confidence=0.95,
            ),
        )

        proposal_message = self.message("m2", "Analyst")
        self.merge(
            proposal_message,
            TaskEvent(
                event_type="update",
                operation="require_confirmation",
                affected_fields=["constraints", "risk"],
                link_type="task",
                link_id="task_alert",
                task_description=StructuredTaskDescription(
                    title="Payment decline alert",
                    constraints=["Alert above 1 percent", "Monitor all payments"],
                    risks=["One percent creates small-sample noise"],
                ),
                field_mutations=[
                    FieldMutation(
                        field="constraints",
                        operation="add",
                        semantic_key="alert.threshold",
                        value="Alert above 1 percent",
                        evidence_message_ids=["m2"],
                    ),
                    FieldMutation(
                        field="constraints",
                        operation="add",
                        semantic_key="alert.scope.payment.full",
                        value="Monitor all payments",
                        evidence_message_ids=["m2"],
                    ),
                    FieldMutation(
                        field="risks",
                        operation="add",
                        semantic_key="alert.noise.small_sample",
                        value="One percent creates small-sample noise",
                        evidence_message_ids=["m2"],
                    ),
                ],
                evidence_message_ids=["m2"],
                confidence=0.88,
            ),
        )

        pending_mutations = self.store.candidates[0]["event"]["field_mutations"]
        risk_fact_id = next(
            item["fact_id"] for item in pending_mutations if item["field"] == "risks"
        )

        decision_message = self.message("m3", "DecisionOwner")
        merge_result = self.merge(
            decision_message,
            TaskEvent(
                event_type="decision",
                operation="commit_update",
                affected_fields=["constraints", "risk"],
                link_type="task",
                link_id="task_alert",
                task_description=StructuredTaskDescription(
                    title="Payment decline alert",
                    constraints=[
                        "Alert above 2 percent with at least 100 samples",
                        "Monitor mainland credit cards only",
                    ],
                ),
                field_mutations=[
                    FieldMutation(
                        field="constraints",
                        operation="set",
                        semantic_key="alert.threshold",
                        value="Alert above 2 percent with at least 100 samples",
                        reason="final owner decision",
                        evidence_message_ids=["m3"],
                    ),
                    FieldMutation(
                        field="constraints",
                        operation="supersede",
                        semantic_key="alert.scope.region_card_type",
                        value="Monitor mainland credit cards only",
                        reason="final owner scope decision",
                        evidence_message_ids=["m3"],
                    ),
                    FieldMutation(
                        field="risks",
                        operation="remove",
                        semantic_key="alert.noise.small_sample",
                        value=None,
                        target_fact_ids=[risk_fact_id],
                        reason="minimum sample count resolves this temporary risk",
                        evidence_message_ids=["m3"],
                    ),
                ],
                evidence_message_ids=["m1", "m2", "m3"],
                confidence=0.96,
            ),
        )

        task = self.store.tasks["task_alert"]
        self.assertIn("Alert above 2 percent with at least 100 samples", task["constraints"])
        self.assertNotIn("Alert above 1 percent", task["constraints"])
        self.assertNotIn("Monitor all payments", task["constraints"])
        self.assertIn("Monitor mainland credit cards only", task["constraints"])
        self.assertNotIn("One percent creates small-sample noise", task["risks"])
        self.assertNotIn("Alert above 1 percent", task["description"])
        self.assertFalse(task["has_unresolved_conflicts"])

        old_fact = next(item for item in task["field_items"] if item["value"] == "Alert above 1 percent")
        self.assertEqual("superseded", old_fact["status"])
        self.assertEqual("m3", old_fact["resolved_by_message_id"])
        self.assertEqual(len(task["field_items"]), len({item["id"] for item in task["field_items"]}))

        changes = merge_result["mergeActions"][0]["task_changes"]
        resolution = next(item for item in changes if item["change_type"] == "fact_resolution")
        self.assertEqual(["Alert above 1 percent"], resolution["removed"])
        self.assertEqual(["Alert above 2 percent with at least 100 samples"], resolution["added"])

    def test_parallel_active_values_are_an_unresolved_conflict(self) -> None:
        first_message = self.message("m1", "SRE")
        self.merge(
            first_message,
            TaskEvent(
                event_type="create",
                operation="commit_update",
                affected_fields=["title", "owner", "deadline", "constraints"],
                link_type="task",
                link_id="task_conflict",
                task_description=StructuredTaskDescription(
                    title="Alert policy",
                    owner="SRE",
                    deadline="today",
                    constraints=["Threshold 1 percent"],
                ),
                field_mutations=[
                    FieldMutation(
                        field="constraints",
                        operation="add",
                        semantic_key="alert.threshold",
                        value_mode="exclusive",
                        conflict_group="alert.threshold",
                        value="Threshold 1 percent",
                        evidence_message_ids=["m1"],
                    )
                ],
                evidence_message_ids=["m1"],
                confidence=0.95,
            ),
        )

        second_message = self.message("m2", "SRE")
        self.merge(
            second_message,
            TaskEvent(
                event_type="update",
                operation="commit_update",
                affected_fields=["constraints"],
                link_type="task",
                link_id="task_conflict",
                task_description=StructuredTaskDescription(
                    title="Alert policy",
                    constraints=["Threshold 3 percent"],
                ),
                field_mutations=[
                    FieldMutation(
                        field="constraints",
                        operation="add",
                        semantic_key="alert.threshold",
                        value_mode="exclusive",
                        conflict_group="alert.threshold",
                        value="Threshold 3 percent",
                        evidence_message_ids=["m2"],
                    )
                ],
                evidence_message_ids=["m2"],
                confidence=0.95,
            ),
        )

        task = self.store.tasks["task_conflict"]
        self.assertTrue(task["has_unresolved_conflicts"])
        self.assertEqual("alert.threshold", task["conflicts"][0]["semantic_key"])
        self.assertFalse(task["is_runnable"])

    def test_equivalent_exclusive_wording_is_not_a_conflict(self) -> None:
        facts = [
            {
                "id": "fact_1",
                "field": "constraints",
                "semantic_key": "customer_communication.approval_requirement",
                "value_mode": "exclusive",
                "conflict_group": "customer_communication.approval_requirement",
                "value": "客户说明发出前必须经法务审批",
                "status": "active",
            },
            {
                "id": "fact_2",
                "field": "constraints",
                "semantic_key": "customer_communication.approval_requirement",
                "value_mode": "exclusive",
                "conflict_group": "customer_communication.approval_requirement",
                "value": "客户说明发出前必须经法务-叶审批",
                "status": "active",
            },
        ]

        self.assertEqual([], _find_active_fact_conflicts(facts))
        self.assertEqual(
            ["客户说明发出前必须经法务-叶审批"],
            _active_fact_values(facts, "constraints"),
        )

    def test_material_numeric_difference_remains_a_conflict(self) -> None:
        facts = [
            {
                "id": "fact_1",
                "field": "constraints",
                "semantic_key": "alert.threshold",
                "value_mode": "exclusive",
                "conflict_group": "alert.threshold",
                "value": "拒付率超过 1% 告警",
                "status": "active",
            },
            {
                "id": "fact_2",
                "field": "constraints",
                "semantic_key": "alert.threshold",
                "value_mode": "exclusive",
                "conflict_group": "alert.threshold",
                "value": "拒付率超过 2% 告警",
                "status": "active",
            },
        ]

        conflicts = _find_active_fact_conflicts(facts)

        self.assertEqual(1, len(conflicts))
        self.assertEqual(["拒付率超过 1% 告警", "拒付率超过 2% 告警"], conflicts[0]["values"])

    def test_additive_values_with_same_semantic_key_do_not_conflict(self) -> None:
        message = self.message("m_additive", "Finance")
        self.merge(
            message,
            TaskEvent(
                event_type="create",
                operation="commit_update",
                affected_fields=["title", "owner", "deadline", "inputs", "acceptance_criteria"],
                link_type="task",
                link_id="task_additive",
                task_description=StructuredTaskDescription(
                    title="Reconciliation",
                    owner="DataOpsAgent",
                    deadline="Friday",
                    inputs=["Orders", "Refunds", "Coupons"],
                    acceptance_criteria=["Explain each discrepancy"],
                ),
                field_mutations=[
                    FieldMutation(
                        field="inputs",
                        semantic_key="reconciliation.inputs",
                        value_mode="additive",
                        value=value,
                        evidence_message_ids=["m_additive"],
                    )
                    for value in ["Orders", "Refunds", "Coupons"]
                ],
                evidence_message_ids=["m_additive"],
                confidence=0.95,
            ),
        )

        task = self.store.tasks["task_additive"]
        self.assertFalse(task["has_unresolved_conflicts"])
        self.assertEqual(["Orders", "Refunds", "Coupons"], task["inputs"])

    def test_mixed_event_operations_do_not_share_a_global_commit_policy(self) -> None:
        seed_message = self.message("m1", "Owner")
        self.merge(
            seed_message,
            TaskEvent(
                event_type="create",
                operation="commit_update",
                affected_fields=["title", "objective", "deliverable", "owner", "deadline"],
                link_type="task",
                link_id="task_existing",
                task_description=StructuredTaskDescription(
                    title="Existing task",
                    objective="Ship the release",
                    deliverable="Release package",
                    owner="Owner",
                    deadline="Friday",
                    scope=["Web"],
                    acceptance_criteria=["Smoke test passes"],
                ),
                evidence_message_ids=["m1"],
                reason_codes=["explicit_task_request", "explicit_owner", "explicit_deadline"],
                confidence=0.96,
            ),
        )

        mixed_message = self.message("m2", "DecisionOwner")
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="decision",
            task_events=[
                TaskEvent(
                    event_type="create",
                    operation="propose_update",
                    affected_fields=["title", "deliverable"],
                    link_type="new_intent",
                    link_id=None,
                    task_description=StructuredTaskDescription(
                        title="Follow-up report",
                        deliverable="Post-release report",
                    ),
                    evidence_message_ids=["m2"],
                    reason_codes=["explicit_deliverable", "requires_human_confirmation"],
                    confidence=0.9,
                ),
                TaskEvent(
                    event_type="deadline_change",
                    operation="commit_update",
                    affected_fields=["deadline"],
                    link_type="task",
                    link_id="task_existing",
                    task_description=StructuredTaskDescription(
                        title="Existing task",
                        deadline="Thursday",
                    ),
                    evidence_message_ids=["m2"],
                    reason_codes=["existing_task_match", "authorized_decision", "explicit_deadline"],
                    confidence=0.96,
                ),
            ],
        )
        merge_result = self.store.merge_intent(
            mixed_message,
            result,
            {"provider": "test", "model": "test"},
        )

        self.assertEqual("require_confirmation", result.state_delta.operation)
        self.assertEqual(["candidate", "committed"], [item["mode"] for item in merge_result["mergeActions"]])
        self.assertEqual("Thursday", self.store.tasks["task_existing"]["deadline"])
        self.assertEqual("Ship the release", self.store.tasks["task_existing"]["objective"])
        self.assertEqual("Release package", self.store.tasks["task_existing"]["deliverable"])
        self.assertEqual(1, len(self.store.candidates))

    def test_explicit_candidate_link_updates_the_same_track(self) -> None:
        first_message = self.message("m1", "A")
        first_result = self.store.merge_intent(
            first_message,
            IntentResult(
                is_task_related=True,
                message_role_in_task="new_task",
                task_events=[TaskEvent(
                    event_type="create",
                    operation="propose_update",
                    affected_fields=["title", "deliverable"],
                    link_type="new_intent",
                    link_id=None,
                    task_description=StructuredTaskDescription(title="Research", deliverable="Report"),
                    evidence_message_ids=["m1"],
                    reason_codes=["explicit_task_request", "explicit_deliverable"],
                    confidence=0.9,
                )],
            ),
            {"provider": "test", "model": "test"},
        )
        candidate_id = first_result["mergeActions"][0]["candidate_id"]

        second_message = self.message("m2", "B")
        second_result = self.store.merge_intent(
            second_message,
            IntentResult(
                is_task_related=True,
                message_role_in_task="set_deadline",
                task_events=[TaskEvent(
                    event_type="deadline_change",
                    operation="require_confirmation",
                    affected_fields=["deadline"],
                    link_type="candidate",
                    link_id=candidate_id,
                    task_description=StructuredTaskDescription(
                        title="Research",
                        deliverable="Tomorrow",
                        deadline="Tomorrow",
                    ),
                    evidence_message_ids=["m2"],
                    reason_codes=["existing_candidate_match", "explicit_deadline"],
                    confidence=0.9,
                )],
            ),
            {"provider": "test", "model": "test"},
        )

        action = second_result["mergeActions"][0]
        self.assertEqual("candidate", action["mode"])
        self.assertTrue(action["candidate_updated"])
        self.assertEqual(candidate_id, action["candidate_id"])
        self.assertEqual(1, len(self.store.candidates))
        description = self.store.candidates[0]["event"]["task_description"]
        self.assertEqual("Report", description["deliverable"])
        self.assertEqual("Tomorrow", description["deadline"])

    def test_agent_task_uses_accumulated_candidate_description(self) -> None:
        first_message = self.message("m1", "Finance")
        first_result = self.store.merge_intent(
            first_message,
            IntentResult(
                is_task_related=True,
                message_role_in_task="new_task",
                task_events=[TaskEvent(
                    event_type="create",
                    operation="propose_update",
                    affected_fields=[
                        "title", "objective", "deliverable", "scope",
                        "acceptance_criteria", "dependency", "risk",
                    ],
                    link_type="new_intent",
                    task_description=StructuredTaskDescription(
                        title="Reconciliation report",
                        objective="Explain payment discrepancies",
                        deliverable="Order and refund reconciliation report",
                        scope=["Orders", "Refunds"],
                        acceptance_criteria=["Each discrepancy includes SQL and a sample order"],
                        dependencies=["Read-only replica access"],
                        risks=["Replica lag"],
                    ),
                    evidence_message_ids=["m1"],
                    reason_codes=["explicit_task_request", "explicit_deliverable"],
                    confidence=0.9,
                )],
            ),
            {"provider": "test", "model": "test"},
        )
        candidate_id = first_result["mergeActions"][0]["candidate_id"]

        handoff_message = self.message("m2", "PM")
        handoff_result = self.store.merge_intent(
            handoff_message,
            IntentResult(
                is_task_related=True,
                message_role_in_task="ask_help",
                task_events=[TaskEvent(
                    event_type="update",
                    operation="propose_update",
                    affected_fields=["owner", "deadline", "execution_steps"],
                    link_type="candidate",
                    link_id=candidate_id,
                    task_description=StructuredTaskDescription(
                        title="Reconciliation report",
                        owner="DataOpsAgent",
                        deadline="Friday 18:00",
                        execution_steps=["Run the reconciliation after access is granted"],
                    ),
                    evidence_message_ids=["m2"],
                    reason_codes=[
                        "existing_candidate_match", "agent_handoff_requested",
                        "explicit_owner", "explicit_deadline",
                    ],
                    confidence=0.95,
                )],
                should_gm_agent_speak=False,
                gm_agent_decision=GmAgentDecision(
                    action="create_agent_task",
                    target_scope="agent_only",
                    reason="Dispatch the accumulated task",
                    reason_codes=["agent_handoff_requested", "agent_task_runnable"],
                    confidence=0.95,
                ),
            ),
            {"provider": "test", "model": "test"},
        )

        agent_task = handoff_result["agentTask"]
        self.assertEqual("Explain payment discrepancies", agent_task["objective"])
        self.assertEqual("Order and refund reconciliation report", agent_task["deliverable"])
        self.assertEqual(["Orders", "Refunds"], agent_task["scope"])
        self.assertEqual("DataOpsAgent", agent_task["target_agent"])
        self.assertIn("Each discrepancy includes SQL", agent_task["description"])
        self.assertNotIn("见群聊上下文", agent_task["description"])
        self.assertNotIn("见任务描述", agent_task["description"])

    def test_prompt_context_does_not_duplicate_or_expand_candidate_records(self) -> None:
        message = self.message("m1", "PM")
        self.store.merge_intent(
            message,
            IntentResult(
                is_task_related=True,
                message_role_in_task="new_task",
                task_events=[TaskEvent(
                    event_type="create",
                    operation="propose_update",
                    affected_fields=["title", "deliverable", "scope"],
                    link_type="new_intent",
                    task_description=StructuredTaskDescription(
                        title="Compact context",
                        deliverable="Report",
                        scope=["Web"],
                    ),
                    field_mutations=[FieldMutation(
                        field="scope",
                        operation="add",
                        semantic_key="report.scope",
                        value="Web",
                        reason="verbose reason that should not be repeated in prompt context",
                        evidence_message_ids=["m1"],
                    )],
                    evidence_message_ids=["m1"],
                    reason_codes=["explicit_task_request", "explicit_deliverable"],
                    confidence=0.9,
                )],
            ),
            {"provider": "test", "model": "test"},
        )

        summary = self.store.build_state_summary()
        unresolved = self.store.get_unresolved_candidates()
        self.assertNotIn("pending_candidates", summary)
        self.assertNotIn("task_title", unresolved[0])
        self.assertNotIn("owner", unresolved[0])
        self.assertNotIn("objective", unresolved[0]["task_description"])
        mutation = unresolved[0]["field_mutations"][0]
        self.assertEqual(
            {"fact_id", "field", "operation", "semantic_key", "value_mode", "value"},
            set(mutation),
        )

    def test_candidate_mutations_materialize_the_current_projection(self) -> None:
        create_message = self.message("m1", "Data")
        create_result = self.store.merge_intent(
            create_message,
            IntentResult(
                is_task_related=True,
                message_role_in_task="new_task",
                task_events=[TaskEvent(
                    event_type="create",
                    operation="propose_update",
                    affected_fields=["title", "scope"],
                    link_type="new_intent",
                    task_description=StructuredTaskDescription(title="Reconciliation"),
                    field_mutations=[FieldMutation(
                        field="scope",
                        operation="add",
                        semantic_key="scope.orders",
                        value="Orders",
                        evidence_message_ids=["m1"],
                    )],
                    evidence_message_ids=["m1"],
                    reason_codes=["explicit_task_request", "explicit_deliverable"],
                    confidence=0.9,
                )],
            ),
            {"provider": "test", "model": "test"},
        )
        candidate_id = create_result["mergeActions"][0]["candidate_id"]
        scope_fact_id = self.store.candidates[0]["event"]["field_mutations"][0]["fact_id"]
        self.assertEqual(
            "Reconciliation",
            self.store.candidates[0]["event"]["task_description"]["title"],
        )
        self.assertEqual(["Data"], self.store.candidates[0]["event"]["task_description"]["participants"])
        self.assertEqual(["Orders"], self.store.candidates[0]["event"]["task_description"]["scope"])

        update_message = self.message("m2", "Data")
        self.merge(
            update_message,
            TaskEvent(
                event_type="update",
                operation="propose_update",
                affected_fields=["scope", "risk"],
                link_type="candidate",
                link_id=candidate_id,
                task_description=StructuredTaskDescription(title="Reconciliation"),
                field_mutations=[
                    FieldMutation(
                        field="scope",
                        operation="remove",
                        semantic_key="scope.orders",
                        target_fact_ids=[scope_fact_id],
                        evidence_message_ids=["m2"],
                    ),
                    FieldMutation(
                        field="risks",
                        operation="add",
                        semantic_key="risk.replica_lag",
                        value="Replica lag may cause temporary differences",
                        evidence_message_ids=["m2"],
                    ),
                ],
                evidence_message_ids=["m2"],
                reason_codes=["existing_candidate_match", "explicit_risk"],
                confidence=0.9,
            ),
        )

        description = self.store.candidates[0]["event"]["task_description"]
        self.assertEqual([], description["scope"])
        self.assertEqual(["Replica lag may cause temporary differences"], description["risks"])

    def test_authorized_candidate_cancel_closes_but_keeps_a_linkable_track(self) -> None:
        create_message = self.message("m1", "Owner")
        create_result = self.store.merge_intent(
            create_message,
            IntentResult(
                is_task_related=True,
                message_role_in_task="new_task",
                task_events=[TaskEvent(
                    event_type="create",
                    operation="propose_update",
                    affected_fields=["title", "deliverable"],
                    link_type="new_intent",
                    task_description=StructuredTaskDescription(
                        title="Migration",
                        deliverable="Migrated database",
                    ),
                    evidence_message_ids=["m1"],
                    reason_codes=["explicit_deliverable"],
                    confidence=0.9,
                )],
            ),
            {"provider": "test", "model": "test"},
        )
        candidate_id = create_result["mergeActions"][0]["candidate_id"]

        cancel_message = self.message("m2", "DecisionOwner")
        result = self.merge(
            cancel_message,
            TaskEvent(
                event_type="cancel",
                operation="propose_update",
                affected_fields=["status"],
                link_type="candidate",
                link_id=candidate_id,
                task_description=StructuredTaskDescription(title="Migration"),
                evidence_message_ids=["m2"],
                reason_codes=[
                    "explicit_cancellation", "authorized_decision", "existing_candidate_match",
                ],
                confidence=0.96,
            ),
        )

        candidate = self.store.candidates[0]
        self.assertEqual("ignored", candidate["status"])
        self.assertEqual("ignored", candidate["track_state"])
        self.assertEqual("rejected", candidate["promotion_status"])
        self.assertEqual("cancel", candidate["last_event_type"])
        self.assertFalse(candidate["suggestion_ready"])
        self.assertFalse(candidate["dispatch_ready"])
        self.assertFalse(candidate["is_runnable"])
        self.assertEqual(
            "mark_ignored",
            result["mergeActions"][0]["candidate_lifecycle_transition"],
        )
        self.assertEqual([], self.store.get_unresolved_candidates())
        linkable = self.store.get_unresolved_candidates(include_recent_ignored=True)
        self.assertEqual(candidate_id, linkable[0]["id"])
        self.assertEqual("ignored", linkable[0]["status"])

        repeat_message = self.message("m3", "DecisionOwner")
        self.merge(
            repeat_message,
            TaskEvent(
                event_type="cancel",
                operation="propose_update",
                affected_fields=["status"],
                link_type="candidate",
                link_id=candidate_id,
                task_description=StructuredTaskDescription(title="Migration"),
                evidence_message_ids=["m3"],
                reason_codes=[
                    "explicit_cancellation", "authorized_decision", "existing_candidate_match",
                ],
                confidence=0.96,
            ),
        )
        self.assertEqual(1, len(self.store.candidates))
        self.assertEqual("ignored", self.store.candidates[0]["status"])

    def test_member_authority_closes_candidate_without_model_authority_code(self) -> None:
        self.store.group_members = [
            {"name": "TechLead", "role": "technical_lead", "decision_authority": True},
        ]
        create_message = self.message("m1", "Owner")
        create_result = self.merge(
            create_message,
            TaskEvent(
                event_type="create",
                operation="propose_update",
                affected_fields=["title", "deliverable"],
                link_type="new_intent",
                task_description=StructuredTaskDescription(
                    title="Migration",
                    deliverable="Migrated database",
                ),
                evidence_message_ids=["m1"],
                reason_codes=["explicit_deliverable"],
                confidence=0.9,
            ),
        )
        candidate_id = create_result["mergeActions"][0]["candidate_id"]
        cancel_message = self.message("m2", "TechLead")
        result = self.merge(
            cancel_message,
            TaskEvent(
                event_type="cancel",
                operation="propose_update",
                affected_fields=["status"],
                link_type="candidate",
                link_id=candidate_id,
                task_description=StructuredTaskDescription(title="Migration"),
                evidence_message_ids=["m2"],
                reason_codes=["explicit_cancellation", "existing_candidate_match"],
                confidence=0.96,
            ),
        )

        self.assertEqual("mark_ignored", result["mergeActions"][0]["candidate_lifecycle_transition"])
        self.assertEqual("ignored", self.store.candidates[0]["status"])


if __name__ == "__main__":
    unittest.main()
