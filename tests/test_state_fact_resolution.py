from __future__ import annotations

import unittest

from gmagent.schema import ChatMessage, FieldMutation, IntentResult, StateDelta, TaskEvent
from gmagent.state_merger import TaskStateStore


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

    def merge(self, message: ChatMessage, event: TaskEvent, operation: str) -> dict:
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="decision",
            task_events=[event],
            state_delta=StateDelta(
                operation=operation,
                affected_fields=["constraints"],
                reason="test",
                confidence=0.95,
            ),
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
                task_title="Payment decline alert",
                task_ref_id="task_alert",
                owner="SRE",
                deadline="today 18:00",
                constraints=["Publish the alert configuration"],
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
            "commit_update",
        )

        proposal_message = self.message("m2", "Analyst")
        self.merge(
            proposal_message,
            TaskEvent(
                event_type="update",
                task_title="Payment decline alert",
                task_ref_id="task_alert",
                constraints=["Alert above 1 percent", "Monitor all payments"],
                risks=["One percent creates small-sample noise"],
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
            "require_confirmation",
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
                task_title="Payment decline alert",
                task_ref_id="task_alert",
                constraints=[
                    "Alert above 2 percent with at least 100 samples",
                    "Monitor mainland credit cards only",
                ],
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
            "commit_update",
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
                task_title="Alert policy",
                task_ref_id="task_conflict",
                owner="SRE",
                deadline="today",
                constraints=["Threshold 1 percent"],
                field_mutations=[
                    FieldMutation(
                        field="constraints",
                        operation="add",
                        semantic_key="alert.threshold",
                        value="Threshold 1 percent",
                        evidence_message_ids=["m1"],
                    )
                ],
                evidence_message_ids=["m1"],
                confidence=0.95,
            ),
            "commit_update",
        )

        second_message = self.message("m2", "SRE")
        self.merge(
            second_message,
            TaskEvent(
                event_type="update",
                task_title="Alert policy",
                task_ref_id="task_conflict",
                constraints=["Threshold 3 percent"],
                field_mutations=[
                    FieldMutation(
                        field="constraints",
                        operation="add",
                        semantic_key="alert.threshold",
                        value="Threshold 3 percent",
                        evidence_message_ids=["m2"],
                    )
                ],
                evidence_message_ids=["m2"],
                confidence=0.95,
            ),
            "commit_update",
        )

        task = self.store.tasks["task_conflict"]
        self.assertTrue(task["has_unresolved_conflicts"])
        self.assertEqual("alert.threshold", task["conflicts"][0]["semantic_key"])
        self.assertFalse(task["is_runnable"])


if __name__ == "__main__":
    unittest.main()
