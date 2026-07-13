from __future__ import annotations

import unittest

from gmagent.engine import (
    _enforce_downstream_impact_action,
    _has_convergence_signal,
    _infer_target_agent,
    _normalize_agent_task_action,
    _normalize_task_event_semantics,
    _repair_authoritative_context_updates,
    _repair_implementation_change_links,
)
from gmagent.schema import (
    ChatMessage,
    ContextLink,
    GmAgentDecision,
    IntentResult,
    StructuredTaskDescription,
    TaskEvent,
)


class EnginePolicyTest(unittest.TestCase):
    def message(self, text: str) -> ChatMessage:
        return ChatMessage(
            id="m1",
            groupId="engine-policy-test",
            author="Finance",
            text=text,
            timestamp="2026-07-13T00:00:00Z",
        )

    def runnable_result(self) -> IntentResult:
        return IntentResult(
            is_task_related=True,
            message_role_in_task="update_task",
            task_events=[TaskEvent(
                event_type="update",
                operation="propose_update",
                affected_fields=[
                    "title", "objective", "deliverable", "owner", "deadline", "scope",
                    "acceptance_criteria", "dependency",
                ],
                link_type="candidate",
                link_id="candidate_1",
                task_description=StructuredTaskDescription(
                    title="Reconciliation report",
                    objective="Explain discrepancies",
                    deliverable="Order reconciliation report",
                    owner="DataOpsAgent",
                    deadline="Friday 18:00",
                    scope=["Orders", "Refunds"],
                    inputs=["SQL", "Sample orders"],
                    acceptance_criteria=["Finance approves discrepancy explanations"],
                    dependencies=["Read-only replica access"],
                ),
                evidence_message_ids=["m1"],
                reason_codes=["existing_candidate_match", "agent_handoff_requested"],
                confidence=0.95,
            )],
            gm_agent_decision=GmAgentDecision(
                action="silence",
                reason="Task is ready",
                reason_codes=["agent_task_runnable"],
                confidence=0.9,
            ),
        )

    def test_permissive_agent_readiness_becomes_a_suggestion(self) -> None:
        message = self.message("数据齐了就可以交给 Agent 跑")
        result = self.runnable_result()
        meta: dict = {}

        _normalize_agent_task_action(
            result,
            {"matched_signals": ["agent_handoff"]},
            message,
            meta,
        )

        self.assertEqual("suggest_agent_task", result.gm_agent_decision.action)
        self.assertEqual("suggest_agent", result.gm_agent_decision.external_action)
        self.assertTrue(result.should_gm_agent_speak)
        self.assertEqual("agent_readiness_promoted_to_suggest_agent_task", meta["decision_override"])

    def test_explicit_imperative_can_dispatch(self) -> None:
        message = self.message("请让 DataOpsAgent 现在执行对账")
        result = self.runnable_result()
        meta: dict = {}

        _normalize_agent_task_action(
            result,
            {"matched_signals": ["agent_handoff"]},
            message,
            meta,
        )

        self.assertEqual("create_agent_task", result.gm_agent_decision.action)
        self.assertEqual("dispatch_agent", result.gm_agent_decision.external_action)
        self.assertFalse(result.should_gm_agent_speak)

    def test_sql_reconciliation_routes_to_data_ops_even_with_coverage_word(self) -> None:
        message = self.message("覆盖订单退款范围，并用 SQL 做对账")
        self.assertEqual("DataOpsAgent", _infer_target_agent(self.runnable_result(), message))

    def test_current_message_evidence_repairs_scalar_reason_codes_and_owner(self) -> None:
        message = ChatMessage(
            id="m1",
            groupId="engine-policy-test",
            author="PM-安",
            text="楚负责，竞品简报明天 10 点前要一页对比表和两条定位建议。",
            timestamp="2026-07-13T00:00:00Z",
        )
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="update_task",
            task_events=[TaskEvent(
                event_type="update",
                operation="propose_update",
                affected_fields=["deliverable", "owner", "deadline"],
                link_type="candidate",
                link_id="candidate_1",
                task_description=StructuredTaskDescription(
                    title="竞品简报",
                    deliverable="一页对比表和两条定位建议",
                    owner="楚",
                    deadline="明天 10 点前",
                ),
                evidence_message_ids=["m1"],
                confidence=0.9,
            )],
        )
        meta: dict = {}

        _normalize_task_event_semantics(
            result,
            message,
            meta,
            [
                {"name": "PM-安", "role": "product_manager"},
                {"name": "QA-楚", "role": "qa"},
            ],
        )

        event = result.task_events[0]
        self.assertEqual("QA-楚", event.owner)
        self.assertIn("QA-楚", event.participants)
        self.assertIn("explicit_owner", event.reason_codes)
        self.assertIn("explicit_deadline", event.reason_codes)
        self.assertIn("explicit_deliverable", event.reason_codes)

    def test_koujing_qile_promotes_runnable_research_task_to_suggestion(self) -> None:
        message = self.message("竞品简报明天 10 点前要一页对比表和两条定位建议，口径齐了。")
        result = self.runnable_result()
        result.task_events[0].task_description.title = "协作产品竞品定价定位"
        result.task_events[0].task_description.objective = "比较竞品价格并提出定位建议"
        result.task_events[0].task_description.deliverable = "一页对比表和两条定位建议"
        result.task_events[0].task_description.owner = None
        meta: dict = {}

        self.assertTrue(_has_convergence_signal(message.text))
        _normalize_agent_task_action(result, {"matched_signals": []}, message, meta)

        self.assertEqual("suggest_agent_task", result.gm_agent_decision.action)
        self.assertEqual("ResearchAgent", result.task_events[0].owner)
        self.assertIn("owner", result.task_events[0].affected_fields)
        self.assertIn("agent_task_runnable", result.task_events[0].reason_codes)
        self.assertEqual(
            "converged_task_promoted_to_suggest_agent_task",
            meta["decision_override"],
        )

    def test_cancelled_upstream_forces_downstream_risk_reminder(self) -> None:
        message = self.message("主库迁移取消，改为只读副本对账")
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="decision",
            task_events=[TaskEvent(
                event_type="cancel",
                operation="propose_update",
                affected_fields=["status"],
                link_type="candidate",
                link_id="migration",
                task_description=StructuredTaskDescription(title="主库迁移"),
                evidence_message_ids=["m1"],
                reason_codes=["explicit_cancellation", "authorized_decision"],
                confidence=0.98,
            )],
            context_links=[ContextLink(
                link_type="candidate",
                link_id="notice",
                task_title="客户公告",
                relation="impacts",
                reason_codes=["downstream_dependency_impact"],
                confidence=0.95,
            )],
            gm_agent_decision=GmAgentDecision(action="silence"),
        )
        meta: dict = {}

        _enforce_downstream_impact_action(
            result,
            message,
            [
                {"id": "migration", "status": "pending"},
                {"id": "notice", "status": "pending"},
            ],
            meta,
        )

        self.assertEqual("risk_reminder", result.gm_agent_decision.action)
        self.assertEqual("group_message", result.gm_agent_decision.external_action)
        self.assertIn("客户公告", result.gm_agent_decision.message_draft)
        self.assertTrue(result.should_gm_agent_speak)

    def test_internal_update_action_without_external_message_still_forces_reminder(self) -> None:
        message = self.message("主库迁移取消，改为只读副本对账")
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="decision",
            task_events=[TaskEvent(
                event_type="cancel",
                operation="propose_update",
                affected_fields=["status"],
                link_type="candidate",
                link_id="migration",
                task_description=StructuredTaskDescription(title="主库迁移"),
                evidence_message_ids=["m1"],
                reason_codes=["explicit_cancellation", "authorized_decision"],
                confidence=0.98,
            )],
            context_links=[ContextLink(
                link_type="candidate",
                link_id="notice",
                task_title="客户公告",
                relation="impacts",
                reason_codes=["downstream_dependency_impact"],
                confidence=0.95,
            )],
            gm_agent_decision=GmAgentDecision(
                action="update_task",
                external_action="none",
                internal_policy="observe",
            ),
        )
        meta: dict = {}

        _enforce_downstream_impact_action(
            result,
            message,
            [
                {"id": "migration", "status": "pending"},
                {"id": "notice", "status": "pending"},
            ],
            meta,
        )

        self.assertEqual("risk_reminder", result.gm_agent_decision.action)
        self.assertEqual("group_message", result.gm_agent_decision.external_action)
        self.assertIn("客户公告", result.gm_agent_decision.message_draft)

    def test_existing_group_sync_is_augmented_from_candidate_dependency(self) -> None:
        message = self.message("主库迁移取消，改为只读副本对账")
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="decision",
            task_events=[TaskEvent(
                event_type="cancel",
                operation="propose_update",
                affected_fields=["status"],
                link_type="candidate",
                link_id="migration",
                task_description=StructuredTaskDescription(title="账务库主库迁移"),
                evidence_message_ids=["m1"],
                reason_codes=["explicit_cancellation", "authorized_decision"],
                confidence=0.98,
            )],
            should_gm_agent_speak=True,
            gm_agent_decision=GmAgentDecision(
                action="group_sync",
                external_action="group_message",
                internal_policy="sync",
                target_scope="group",
                message_draft="同步：主库迁移已取消，对账改用只读副本。",
                reason="技术路线已变更",
                reason_codes=["explicit_cancellation"],
                confidence=0.95,
            ),
        )
        meta: dict = {}
        candidates = [
            {"id": "migration", "status": "pending"},
            {
                "id": "notice",
                "status": "pending",
                "event": {
                    "task_description": {
                        "title": "客户公告",
                        "dependencies": ["账务库主库迁移"],
                    },
                },
            },
        ]

        _enforce_downstream_impact_action(result, message, candidates, meta)

        self.assertEqual("group_sync", result.gm_agent_decision.action)
        self.assertIn("客户公告", result.gm_agent_decision.message_draft)
        self.assertIn("依赖", result.gm_agent_decision.message_draft)
        self.assertEqual("downstream_dependency_context_augmented", meta["decision_override"])

    def test_authoritative_acceptance_context_becomes_an_update_event(self) -> None:
        message = ChatMessage(
            id="m8",
            groupId="engine-policy-test",
            author="技术负责人-卓",
            text="确认：只保留只读副本对账，财务验收差异解释。",
            timestamp="2026-07-13T00:00:00Z",
        )
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="decision",
            context_links=[ContextLink(
                link_type="candidate",
                link_id="reconciliation",
                task_title="只读副本对账",
                relation="references",
                reason_codes=["context_reference"],
                confidence=0.96,
            )],
        )
        meta: dict = {}

        _repair_authoritative_context_updates(
            result,
            message,
            [
                {"name": "技术负责人-卓", "role": "technical_lead", "decision_authority": True},
                {"name": "财务-郑", "role": "finance_owner"},
            ],
            [{"id": "reconciliation", "status": "pending"}],
            meta,
        )

        self.assertEqual(1, len(result.task_events))
        event = result.task_events[0]
        self.assertEqual("reconciliation", event.link_id)
        self.assertIn("财务验收差异解释", event.task_description.acceptance_criteria)
        self.assertEqual(["财务-郑"], event.participants)
        self.assertEqual("authoritative_acceptance_context_promoted_to_event", meta["coverage_repair"])

    def test_implementation_change_reuses_context_linked_deliverable_track(self) -> None:
        message = self.message("主库迁移取消，改为只读副本做对账，不能碰主库写入。")
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="decision",
            task_events=[TaskEvent(
                event_type="create",
                operation="propose_update",
                affected_fields=["title", "objective", "owner", "scope", "constraints"],
                link_type="new_intent",
                formation_signal="task_proposed",
                task_description=StructuredTaskDescription(
                    title="只读副本做对账",
                    objective="改为使用只读副本对账",
                    owner="Finance",
                    scope=["使用只读副本做对账"],
                    constraints=["不能碰主库写入"],
                ),
                evidence_message_ids=["m1"],
                reason_codes=["explicit_task_formation", "explicit_constraint"],
                confidence=0.9,
            )],
            context_links=[ContextLink(
                link_type="candidate",
                link_id="reconciliation",
                task_title="订单、退款、优惠券对账报告",
                relation="impacts",
                reason_codes=["context_reference"],
                confidence=0.8,
            )],
        )
        candidates = [{
            "id": "reconciliation",
            "status": "pending",
            "event": {
                "task_description": {
                    "title": "订单、退款、优惠券对账报告",
                    "objective": "产出对账报告",
                    "deliverable": "对账报告",
                },
            },
        }]
        meta: dict = {}

        _repair_implementation_change_links(result, message, candidates, meta)

        event = result.task_events[0]
        self.assertEqual("update", event.event_type)
        self.assertEqual("candidate", event.link_type)
        self.assertEqual("reconciliation", event.link_id)
        self.assertEqual("订单、退款、优惠券对账报告", event.task_title)
        self.assertIsNone(event.owner)
        self.assertNotIn("explicit_task_formation", event.reason_codes)
        self.assertIn("implementation_change_to_candidate:reconciliation", meta["link_repairs"])


if __name__ == "__main__":
    unittest.main()
