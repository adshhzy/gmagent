from __future__ import annotations

import unittest

from gmagent.schema import (
    ChatMessage,
    GmAgentDecision,
    IntentResult,
    StructuredTaskDescription,
    TaskEvent,
    UserExecutionPlan,
    UserPlanSubtask,
)
from gmagent.state_merger import TaskStateStore


class TaskFormationPolicyTest(unittest.TestCase):
    def message(self, message_id: str, text: str, author: str = "Alice") -> ChatMessage:
        return ChatMessage(
            id=message_id,
            groupId="formation-policy-test",
            author=author,
            text=text,
            timestamp="2026-07-13T00:00:00Z",
        )

    def event(
        self,
        *,
        formation_signal: str,
        link_type: str = "new_intent",
        link_id: str | None = None,
        reason_codes: list[str] | None = None,
    ) -> TaskEvent:
        return TaskEvent(
            event_type="create" if link_type == "new_intent" else "decision",
            operation="propose_update",
            affected_fields=[
                "title", "objective", "deliverable", "owner", "deadline", "scope",
                "acceptance_criteria",
            ],
            link_type=link_type,
            link_id=link_id,
            formation_signal=formation_signal,
            task_description=StructuredTaskDescription(
                title="灰度验收报告",
                objective="确认灰度发布满足上线条件",
                deliverable="灰度验收报告",
                owner="Bob",
                deadline="今天 18:00",
                scope=["支付", "权益发放"],
                acceptance_criteria=["支付与权益发放 smoke 通过"],
                risks=["补偿队列需要观察"],
            ),
            evidence_message_ids=["m1"],
            reason_codes=reason_codes or [
                "explicit_task_request",
                "explicit_deliverable",
                "explicit_owner",
                "explicit_deadline",
                "explicit_decision",
                "authorized_decision",
                "explicit_task_confirmation",
            ],
            confidence=0.92,
        )

    def merge(self, store: TaskStateStore, message: ChatMessage, event: TaskEvent) -> dict:
        store.add_message(message)
        return store.merge_intent(
            message,
            IntentResult(
                is_task_related=True,
                message_role_in_task="decision",
                task_events=[event],
            ),
            {"provider": "test", "model": "test"},
        )

    def store(self, policy: str) -> TaskStateStore:
        return TaskStateStore(
            formation_policy=policy,
            group_members=[{"name": "Alice", "role": "decision_maker", "decision_authority": True}],
        )

    def test_assisted_policy_marks_mature_track_ready_without_creating_task(self) -> None:
        store = self.store("assisted")
        result = self.merge(
            store,
            self.message("m1", "确认立项，Bob 负责灰度验收报告，今天 18 点前完成。"),
            self.event(formation_signal="task_confirmed"),
        )

        self.assertEqual("candidate", result["mergeActions"][0]["mode"])
        self.assertEqual([], list(store.tasks.values()))
        candidate = store.candidates[0]
        self.assertGreaterEqual(candidate["formation_score"], 75)
        self.assertEqual("ready_to_promote", candidate["track_state"])
        self.assertTrue(candidate["authority_verified"])

    def test_auto_authorized_policy_promotes_complete_authorized_task(self) -> None:
        store = self.store("auto_authorized")
        result = self.merge(
            store,
            self.message("m1", "确认立项，Bob 负责灰度验收报告，今天 18 点前完成。"),
            self.event(formation_signal="task_confirmed"),
        )

        action = result["mergeActions"][0]
        self.assertEqual("committed", action["mode"])
        self.assertEqual("automatic", action["promotion_mode"])
        self.assertTrue(action["task_created"])
        self.assertEqual(1, len(store.tasks))
        self.assertEqual("merged_into_task", store.candidates[0]["track_state"])
        self.assertEqual(1, store.metrics["autoPromotedTasks"])
        self.assertEqual([], store.agent_tasks)

    def test_authorized_system_planning_request_forms_agent_task(self) -> None:
        store = self.store("auto_authorized")
        event = self.event(
            formation_signal="none",
            reason_codes=[
                "explicit_deliverable",
                "explicit_owner",
                "explicit_deadline",
                "explicit_execution_plan",
                "authorized_decision",
            ],
        )
        event.task_description.owner = None
        event.task_description.title = "会员画像迁移"
        event.task_description.objective = "将会员画像迁移到新湖仓"
        event.task_description.deliverable = "切换包"
        event.task_description.user_execution_plan = UserExecutionPlan(
            origin="user",
            mode="user_defined",
            preserve_topology=True,
            subtasks=[
                UserPlanSubtask(
                    id="dry_run",
                    label="迁移 dry-run",
                    assigned_agent="MigrationAgent",
                    required_capabilities=["migration"],
                ),
                UserPlanSubtask(
                    id="risk_review",
                    label="风险审查",
                    assigned_agent="RiskAgent",
                    required_capabilities=["risk_review"],
                ),
                UserPlanSubtask(
                    id="canary",
                    label="Canary 验证",
                    assigned_agent="TestAgent",
                    deps=["dry_run", "risk_review"],
                    required_capabilities=["migration_validation"],
                ),
            ],
        )
        message = self.message(
            "m1",
            "请系统根据群里 Agent 的能力合理拆解迁移任务，最终给我一份切换包。",
        )
        store.add_message(message)

        result = store.merge_intent(
            message,
            IntentResult(
                is_task_related=True,
                message_role_in_task="decision",
                task_events=[event],
                should_gm_agent_speak=True,
                gm_agent_decision=GmAgentDecision(
                    action="suggest_agent_task",
                    external_action="suggest_agent",
                    internal_policy="suggest_agent",
                    state_effect="update_intent_track",
                    target_scope="group",
                    message_draft="建议按群内 Agent 能力执行迁移任务。",
                    reason="任务已收敛",
                    reason_codes=["authorized_decision"],
                    confidence=0.93,
                ),
            ),
            {"provider": "deepseek", "model": "deepseek-v4-pro"},
        )

        action = result["mergeActions"][0]
        self.assertEqual("committed", action["mode"])
        self.assertTrue(action["task_created"])
        self.assertEqual("automatic", action["promotion_mode"])
        self.assertEqual("task_confirmed", store.candidates[0]["formation_signal"])
        self.assertEqual([], store.candidates[0]["promotion_blockers"])
        self.assertIsNotNone(result["agent_task"])
        self.assertEqual("pending_human_confirmation", result["agent_task"]["status"])

    def test_authorized_agent_suggestion_forms_task_before_dispatch_for_all_providers(self) -> None:
        for provider in ["openai", "deepseek", "modelarts", "bailian"]:
            with self.subTest(provider=provider):
                store = self.store("auto_authorized")
                event = self.event(
                    formation_signal="task_proposed",
                    reason_codes=[
                        "explicit_task_request",
                        "explicit_deliverable",
                        "explicit_owner",
                        "explicit_deadline",
                        "explicit_task_formation",
                        "authorized_decision",
                        "agent_task_runnable",
                    ],
                )
                event.task_description.owner = "ResearchAgent"
                message = self.message(
                    "m1",
                    "竞品简报明天十点前交付一页对比表和两条定位建议，口径齐了。",
                )
                store.add_message(message)

                result = store.merge_intent(
                    message,
                    IntentResult(
                        is_task_related=True,
                        message_role_in_task="decision",
                        task_events=[event],
                        should_gm_agent_speak=True,
                        gm_agent_decision=GmAgentDecision(
                            action="suggest_agent_task",
                            external_action="suggest_agent",
                            internal_policy="suggest_agent",
                            state_effect="update_intent_track",
                            target_scope="group",
                            message_draft="建议交给 ResearchAgent 执行，请确认。",
                            reason="任务信息和共识均已完整",
                            reason_codes=["consensus_reached", "agent_task_runnable"],
                            confidence=0.9,
                        ),
                    ),
                    {"provider": provider, "model": f"{provider}-test"},
                )

                action = result["mergeActions"][0]
                self.assertEqual("committed", action["mode"])
                self.assertEqual("agent_suggestion", action["promotion_trigger"])
                self.assertTrue(action["task_created"])
                self.assertEqual(1, len(store.tasks))
                self.assertEqual("merged_into_task", store.candidates[0]["track_state"])
                self.assertEqual([], store.candidates[0]["promotion_blockers"])

                agent_task = result["agent_task"]
                self.assertIsNotNone(agent_task)
                self.assertEqual("pending_human_confirmation", agent_task["status"])
                self.assertFalse(agent_task["dispatch_ready"])
                self.assertEqual(action["task_id"], agent_task["source_task_id"])
                self.assertEqual(action["candidate_id"], agent_task["source_track_id"])
                self.assertEqual(provider, agent_task["source"])

    def test_agent_suggestion_does_not_form_task_without_authority(self) -> None:
        store = TaskStateStore(
            formation_policy="auto_authorized",
            group_members=[{"name": "Alice", "role": "participant"}],
        )
        event = self.event(
            formation_signal="task_proposed",
            reason_codes=[
                "explicit_task_request",
                "explicit_deliverable",
                "explicit_owner",
                "explicit_deadline",
                "agent_task_runnable",
            ],
        )
        event.task_description.owner = "ResearchAgent"
        message = self.message("m1", "竞品简报信息齐了，可以建议 Agent 执行。")
        store.add_message(message)

        result = store.merge_intent(
            message,
            IntentResult(
                is_task_related=True,
                message_role_in_task="decision",
                task_events=[event],
                should_gm_agent_speak=True,
                gm_agent_decision=GmAgentDecision(
                    action="suggest_agent_task",
                    reason_codes=["consensus_reached", "agent_task_runnable"],
                    confidence=0.9,
                ),
            ),
            {"provider": "openai", "model": "test"},
        )

        self.assertEqual("candidate", result["mergeActions"][0]["mode"])
        self.assertEqual([], list(store.tasks.values()))
        self.assertIn("authority_not_verified", store.candidates[0]["promotion_blockers"])

    def test_agent_suggestion_does_not_form_task_without_consensus_signal(self) -> None:
        store = self.store("auto_authorized")
        event = self.event(
            formation_signal="task_proposed",
            reason_codes=[
                "explicit_task_request",
                "explicit_deliverable",
                "explicit_owner",
                "explicit_deadline",
                "authorized_decision",
                "agent_task_runnable",
            ],
        )
        event.task_description.owner = "ResearchAgent"
        message = self.message("m1", "竞品简报信息差不多了，可以考虑 Agent 执行。")
        store.add_message(message)

        result = store.merge_intent(
            message,
            IntentResult(
                is_task_related=True,
                message_role_in_task="decision",
                task_events=[event],
                should_gm_agent_speak=True,
                gm_agent_decision=GmAgentDecision(
                    action="suggest_agent_task",
                    reason_codes=["agent_task_runnable"],
                    confidence=0.9,
                ),
            ),
            {"provider": "deepseek", "model": "test"},
        )

        self.assertEqual("candidate", result["mergeActions"][0]["mode"])
        self.assertEqual([], list(store.tasks.values()))
        self.assertIn("missing_task_confirmation", store.candidates[0]["promotion_blockers"])

    def test_authoritative_convergence_overrides_provider_formation_labels(self) -> None:
        store = self.store("auto_authorized")
        event = self.event(
            formation_signal="task_confirmed",
            reason_codes=[
                "explicit_task_request",
                "explicit_deliverable",
                "explicit_owner",
                "explicit_deadline",
                "explicit_task_confirmation",
                "authorized_decision",
                "agent_task_runnable",
                "proposal_only",
            ],
        )
        event.task_description.owner = "ResearchAgent"
        message = self.message(
            "m1",
            "口径就按这些，明天中午前给产品和市场，会议直接用。",
        )
        store.add_message(message)

        result = store.merge_intent(
            message,
            IntentResult(
                is_task_related=True,
                message_role_in_task="decision",
                task_events=[event],
                should_gm_agent_speak=True,
                gm_agent_decision=GmAgentDecision(
                    action="suggest_agent_task",
                    reason_codes=["consensus_reached", "agent_task_runnable"],
                    confidence=0.9,
                ),
            ),
            {"provider": "provider-agnostic", "model": "test"},
        )

        self.assertEqual("committed", result["mergeActions"][0]["mode"])
        self.assertEqual("agent_suggestion", result["mergeActions"][0]["promotion_trigger"])
        self.assertEqual([], store.candidates[0]["promotion_blockers"])
        self.assertEqual("pending_human_confirmation", result["agent_task"]["status"])

    def test_task_formation_reuses_existing_agent_suggestion(self) -> None:
        store = self.store("auto_authorized")
        first_event = self.event(
            formation_signal="task_proposed",
            reason_codes=[
                "explicit_task_request",
                "explicit_deliverable",
                "explicit_owner",
                "explicit_deadline",
                "authorized_decision",
                "agent_task_runnable",
            ],
        )
        first_event.task_description.owner = "ResearchAgent"
        first_message = self.message("m1", "先准备竞品调研，信息基本齐了。")
        store.add_message(first_message)
        first = store.merge_intent(
            first_message,
            IntentResult(
                is_task_related=True,
                message_role_in_task="decision",
                task_events=[first_event],
                should_gm_agent_speak=True,
                gm_agent_decision=GmAgentDecision(
                    action="suggest_agent_task",
                    reason_codes=["agent_task_runnable"],
                    confidence=0.9,
                ),
            ),
            {"provider": "deepseek", "model": "test"},
        )
        candidate_id = first["mergeActions"][0]["candidate_id"]
        agent_task_id = first["agent_task"]["id"]

        second_event = self.event(
            formation_signal="task_proposed",
            link_type="candidate",
            link_id=candidate_id,
            reason_codes=[
                "explicit_task_request",
                "explicit_deliverable",
                "explicit_owner",
                "explicit_deadline",
                "explicit_task_formation",
                "authorized_decision",
                "agent_task_runnable",
            ],
        )
        second_event.task_description.owner = "ResearchAgent"
        second_event.evidence_message_ids = ["m2"]
        second_message = self.message("m2", "交付和范围都定了，口径齐了。")
        store.add_message(second_message)
        second = store.merge_intent(
            second_message,
            IntentResult(
                is_task_related=True,
                message_role_in_task="decision",
                task_events=[second_event],
                should_gm_agent_speak=True,
                gm_agent_decision=GmAgentDecision(
                    action="suggest_agent_task",
                    reason_codes=["consensus_reached", "agent_task_runnable"],
                    confidence=0.9,
                ),
            ),
            {"provider": "deepseek", "model": "test"},
        )

        self.assertEqual("committed", second["mergeActions"][0]["mode"])
        self.assertEqual(1, len(store.agent_tasks))
        self.assertEqual(agent_task_id, second["agent_task"]["id"])
        self.assertEqual("pending_human_confirmation", second["agent_task"]["status"])
        self.assertEqual(second["mergeActions"][0]["task_id"], second["agent_task"]["source_task_id"])
        self.assertTrue(second["agent_task"]["rebound_after_task_formation"])

    def test_proposal_only_never_auto_promotes(self) -> None:
        store = self.store("auto_authorized")
        result = self.merge(
            store,
            self.message("m1", "要不让 Bob 今天做完灰度验收报告？"),
            self.event(
                formation_signal="task_proposed",
                reason_codes=[
                    "explicit_task_request", "explicit_deliverable", "explicit_owner",
                    "explicit_deadline", "proposal_only",
                ],
            ),
        )

        self.assertEqual("candidate", result["mergeActions"][0]["mode"])
        self.assertEqual(0, len(store.tasks))
        self.assertIn("proposal_only", store.candidates[0]["promotion_blockers"])

    def test_explicit_confirmation_without_verified_authority_stays_candidate(self) -> None:
        store = TaskStateStore(
            formation_policy="auto_authorized",
            group_members=[{"name": "Alice", "role": "participant"}],
        )
        result = self.merge(
            store,
            self.message("m1", "确认立项，Bob 负责灰度验收报告，今天 18 点前完成。"),
            self.event(formation_signal="task_confirmed"),
        )

        self.assertEqual("candidate", result["mergeActions"][0]["mode"])
        self.assertEqual(0, len(store.tasks))
        self.assertIn("authority_not_verified", store.candidates[0]["promotion_blockers"])

    def test_exact_authorized_confirmation_promotes_existing_candidate(self) -> None:
        store = self.store("auto_authorized")
        first = self.merge(
            store,
            self.message("m1", "建议 Bob 今天完成灰度验收报告。"),
            self.event(
                formation_signal="task_proposed",
                reason_codes=[
                    "explicit_task_request", "explicit_deliverable", "explicit_owner",
                    "explicit_deadline", "proposal_only",
                ],
            ),
        )
        candidate_id = first["mergeActions"][0]["candidate_id"]

        confirmed = self.event(
            formation_signal="task_confirmed",
            link_type="candidate",
            link_id=candidate_id,
        )
        confirmed.evidence_message_ids = ["m2"]
        second = self.merge(
            store,
            self.message("m2", "信息确认，就按这个执行，建成正式任务。"),
            confirmed,
        )

        self.assertEqual("committed", second["mergeActions"][0]["mode"])
        self.assertEqual(candidate_id, second["mergeActions"][0]["candidate_id"])
        self.assertEqual(1, len(store.tasks))
        self.assertEqual(1, len(store.candidates))

    def test_authorized_build_it_as_formal_task_promotes_existing_candidate(self) -> None:
        store = self.store("auto_authorized")
        first = self.merge(
            store,
            self.message("m1", "建议 Bob 今天完成灰度验收报告。"),
            self.event(
                formation_signal="task_proposed",
                reason_codes=[
                    "explicit_task_request", "explicit_deliverable", "explicit_owner",
                    "explicit_deadline", "proposal_only",
                ],
            ),
        )
        candidate_id = first["mergeActions"][0]["candidate_id"]
        confirmed = self.event(
            formation_signal="task_confirmed",
            link_type="candidate",
            link_id=candidate_id,
        )
        confirmed.evidence_message_ids = ["m2"]

        second = self.merge(
            store,
            self.message("m2", "这些够了，作为正式任务建起来。"),
            confirmed,
        )

        self.assertEqual("committed", second["mergeActions"][0]["mode"])
        self.assertEqual(1, len(store.tasks))

    def test_post_merge_conflict_overrides_silent_decision(self) -> None:
        store = self.store("assisted")
        store.candidates.append({
            "id": "candidate_conflict",
            "status": "pending",
            "has_unresolved_conflicts": True,
            "conflicts": [{"field": "deadline", "values": ["周四", "周五"]}],
            "event": {"task_description": {"title": "发布计划"}},
        })
        intent = IntentResult(
            is_task_related=True,
            gm_agent_decision=GmAgentDecision(action="silence"),
        )
        meta: dict = {}

        store._enforce_post_merge_conflict_action(
            intent,
            [{"candidate_id": "candidate_conflict", "mode": "candidate"}],
            meta,
        )

        self.assertEqual("ask_clarification", intent.gm_agent_decision.action)
        self.assertIn("周四", intent.gm_agent_decision.message_draft)
        self.assertTrue(intent.should_gm_agent_speak)

    def test_historical_plan_does_not_auto_promote_from_model_signal(self) -> None:
        store = self.store("auto_authorized")
        event = self.event(
            formation_signal="task_confirmed",
            reason_codes=[
                "explicit_task_request", "explicit_deliverable", "explicit_owner",
                "explicit_deadline", "self_commitment", "explicit_task_formation",
            ],
        )
        event.task_description.owner = "Alice"
        result = self.merge(
            store,
            self.message("m1", "原计划今天 18 点前做灰度验收报告，我负责。"),
            event,
        )

        self.assertEqual("candidate", result["mergeActions"][0]["mode"])
        self.assertEqual([], list(store.tasks.values()))
        self.assertEqual("task_proposed", store.candidates[0]["formation_signal"])
        self.assertIn("formation_not_explicit", store.candidates[0]["promotion_blockers"])

    def test_generic_authorized_scope_confirmation_is_not_task_formation(self) -> None:
        store = self.store("auto_authorized")
        result = self.merge(
            store,
            self.message("m1", "确认：只保留只读副本对账，财务验收差异解释。"),
            self.event(
                formation_signal="task_confirmed",
                reason_codes=[
                    "explicit_decision", "authorized_decision", "explicit_constraint",
                ],
            ),
        )

        self.assertEqual("candidate", result["mergeActions"][0]["mode"])
        self.assertEqual([], list(store.tasks.values()))
        self.assertIn("formation_not_explicit", store.candidates[0]["promotion_blockers"])

    def test_commit_to_missing_task_id_cannot_create_formal_task(self) -> None:
        store = self.store("auto_authorized")
        event = self.event(
            formation_signal="task_rejected",
            link_type="task",
            link_id="task_missing",
            reason_codes=["explicit_cancellation", "authorized_decision"],
        )
        event.operation = "commit_update"
        event.event_type = "cancel"
        result = self.merge(store, self.message("m1", "这个任务取消。"), event)

        self.assertEqual("candidate", result["mergeActions"][0]["mode"])
        self.assertEqual([], list(store.tasks.values()))

    def test_pending_agent_suggestion_refreshes_with_candidate_revision(self) -> None:
        store = self.store("assisted")
        first_event = self.event(
            formation_signal="task_proposed",
            reason_codes=["explicit_task_request", "explicit_deliverable", "agent_handoff_requested"],
        )
        first_event.task_description.owner = "DataOpsAgent"
        first_event.evidence_message_ids = ["m1"]
        first_message = self.message("m1", "数据齐了可以交给 Agent 跑。")
        store.add_message(first_message)
        store.merge_intent(
            first_message,
            IntentResult(
                is_task_related=True,
                message_role_in_task="decision",
                task_events=[first_event],
                should_gm_agent_speak=True,
                gm_agent_decision=GmAgentDecision(
                    action="suggest_agent_task",
                    external_action="suggest_agent",
                    internal_policy="suggest_agent",
                    state_effect="new_intent_track",
                    target_scope="group",
                    message_draft="建议交给 DataOpsAgent 执行，请确认。",
                    reason="任务已可运行",
                    reason_codes=["agent_task_runnable"],
                    confidence=0.9,
                ),
            ),
            {"provider": "test", "model": "test"},
        )
        candidate_id = store.candidates[0]["id"]
        self.assertEqual(1, len(store.agent_tasks))
        self.assertEqual(1, store.agent_tasks[0]["source_track_revision"])

        update_event = TaskEvent(
            event_type="update",
            operation="propose_update",
            affected_fields=["acceptance_criteria"],
            link_type="candidate",
            link_id=candidate_id,
            formation_signal="none",
            task_description=StructuredTaskDescription(
                title="灰度验收报告",
                acceptance_criteria=["财务确认差异解释"],
            ),
            evidence_message_ids=["m2"],
            reason_codes=["existing_candidate_match", "explicit_constraint"],
            confidence=0.92,
        )
        second_message = self.message("m2", "补充：财务确认差异解释。")
        self.merge(store, second_message, update_event)

        self.assertEqual(2, store.candidates[0]["revision"])
        self.assertEqual(2, store.agent_tasks[0]["source_track_revision"])
        self.assertIn("财务确认差异解释", store.agent_tasks[0]["acceptance_criteria"])
        self.assertEqual("pending_human_confirmation", store.agent_tasks[0]["status"])

    def test_manual_candidate_confirmation_authorizes_existing_agent_task_planning(
        self,
    ) -> None:
        store = self.store("assisted")
        event = self.event(
            formation_signal="task_confirmed",
            reason_codes=[
                "explicit_task_request",
                "explicit_deliverable",
                "explicit_deadline",
                "authorized_decision",
                "agent_task_runnable",
            ],
        )
        event.task_description.owner = "DataOpsAgent"
        message = self.message("m1", "数据、范围和截止时间都齐了，建议开始处理。")
        store.add_message(message)
        result = store.merge_intent(
            message,
            IntentResult(
                is_task_related=True,
                message_role_in_task="decision",
                task_events=[event],
                should_gm_agent_speak=True,
                gm_agent_decision=GmAgentDecision(
                    action="suggest_agent_task",
                    reason_codes=[
                        "agent_task_runnable",
                        "requires_human_confirmation",
                    ],
                    confidence=0.9,
                ),
            ),
            {"provider": "test", "model": "test"},
        )
        candidate_id = result["mergeActions"][0]["candidate_id"]

        confirmed = store.confirm_candidate(candidate_id, actor="web-ui")

        agent_task = store.agent_tasks[0]
        self.assertEqual("ready_to_plan", agent_task["status"])
        self.assertTrue(agent_task["planning_ready"])
        self.assertFalse(agent_task["dispatch_ready"])
        self.assertEqual("create_agent_task", agent_task["decision_action"])
        self.assertEqual(confirmed["task"]["id"], agent_task["source_task_id"])
        self.assertIsNone(agent_task["target_agent"])
        self.assertEqual("DataOpsAgent", agent_task["suggested_target_agent"])
        self.assertIsNone(confirmed["task"]["owner"])
        self.assertEqual("DataOpsAgent", confirmed["task"]["suggested_owner"])
        self.assertIn(
            "system_planning_requested",
            confirmed["task"]["reason_codes"],
        )

    def test_pending_agent_task_can_be_confirmed_for_execution_graph_planning(
        self,
    ) -> None:
        store = self.store("assisted")
        store.agent_tasks.append({
            "id": "agent-task-pending",
            "message_id": "m1",
            "title": "履约恢复包",
            "target_agent": "FulfillmentOpsAgent",
            "suggestion_ready": True,
            "planning_ready": False,
            "dispatch_ready": False,
            "reason_codes": [
                "agent_task_runnable",
                "requires_human_confirmation",
            ],
            "status": "pending_human_confirmation",
        })

        result = store.confirm_agent_task(
            "agent-task-pending",
            actor="web-ui",
        )

        agent_task = result["agent_task"]
        self.assertEqual("ready_to_plan", agent_task["status"])
        self.assertTrue(agent_task["planning_ready"])
        self.assertFalse(agent_task["dispatch_ready"])
        self.assertIsNone(agent_task["target_agent"])
        self.assertEqual(
            "FulfillmentOpsAgent",
            agent_task["suggested_target_agent"],
        )
        self.assertEqual("authorize_planning", result["decision"]["state_effect"])

    def test_ready_to_plan_agent_task_is_reused_for_same_track_revision(self) -> None:
        store = self.store("assisted")
        plan = UserExecutionPlan(
            origin="user",
            mode="user_guided",
            preserve_topology=True,
            subtasks=[
                UserPlanSubtask(
                    id="impact_analysis",
                    label="影响分析",
                    assigned_agent="DataOpsAgent",
                    required_capabilities=["analysis"],
                ),
            ],
        )
        event = self.event(
            formation_signal="task_confirmed",
            reason_codes=[
                "explicit_task_request",
                "explicit_execution_plan",
                "authorized_decision",
                "agent_task_runnable",
            ],
        )
        event.task_description.owner = None
        event.task_description.user_execution_plan = plan
        event.affected_fields.append("execution_plan")
        candidate = {
            "id": "candidate-ready-plan",
            "status": "pending",
            "revision": 1,
            "event": event.model_dump(),
            "suggestion_ready": True,
            "spec_readiness_score": 100,
            "missing_fields": [],
            "readiness_summary": "可执行",
            "has_unresolved_conflicts": False,
        }
        store.candidates.append(candidate)
        first_message = self.message(
            "m-plan-1",
            "请 DataOpsAgent 按计划执行。",
        )
        first_intent = IntentResult(
            is_task_related=True,
            message_role_in_task="decision",
            task_events=[event],
            gm_agent_decision=GmAgentDecision(
                action="create_agent_task",
                target_scope="agent_only",
                reason="已授权执行",
                reason_codes=[
                    "authorized_decision",
                    "agent_handoff_requested",
                    "agent_task_runnable",
                ],
                confidence=0.96,
            ),
        )

        first = store._record_agent_task_if_ready(
            first_message,
            first_intent,
            {"provider": "test", "model": "test"},
            [{"candidate_id": candidate["id"], "mode": "candidate"}],
        )
        self.assertIsNotNone(first)
        self.assertEqual("ready_to_plan", first["status"])
        original_id = first["id"]

        candidate["revision"] = 2
        second_message = self.message(
            "m-plan-2",
            "补充客户说明执行链。",
        )
        second = store._record_agent_task_if_ready(
            second_message,
            first_intent,
            {"provider": "test", "model": "test"},
            [{"candidate_id": candidate["id"], "mode": "candidate"}],
        )

        self.assertEqual(1, len(store.agent_tasks))
        self.assertEqual(original_id, second["id"])
        self.assertEqual(2, second["source_track_revision"])
        self.assertEqual(1, second["refresh_count"])

    def test_natural_execution_commitment_creates_ready_to_plan_without_user_topology(
        self,
    ) -> None:
        store = self.store("auto_authorized")
        event = self.event(
            formation_signal="task_confirmed",
            reason_codes=[
                "explicit_task_confirmation",
                "explicit_deadline",
                "authorized_decision",
                "system_planning_requested",
                "system_planning_defaulted",
                "natural_execution_commitment",
                "agent_task_runnable",
            ],
        )
        event.task_description.owner = None
        event.task_description.user_execution_plan = None
        event.affected_fields = [
            field
            for field in event.affected_fields
            if field not in {"owner", "execution_plan"}
        ]
        message = self.message(
            "m-system-plan",
            "范围和验收口径确认无误，本周五 18:00 前把上线切换包准备好。",
        )
        intent = IntentResult(
            is_task_related=True,
            message_role_in_task="decision",
            task_events=[event],
            should_gm_agent_speak=False,
            gm_agent_decision=GmAgentDecision(
                action="create_agent_task",
                target_scope="agent_only",
                reason="已授权系统自主规划",
                reason_codes=[
                    "authorized_decision",
                    "system_planning_requested",
                    "system_planning_defaulted",
                    "natural_execution_commitment",
                    "agent_handoff_requested",
                    "agent_task_runnable",
                ],
                confidence=0.96,
            ),
        )

        agent_task = store._record_agent_task_if_ready(
            message,
            intent,
            {"provider": "test", "model": "test"},
            [],
        )

        self.assertIsNotNone(agent_task)
        self.assertEqual("ready_to_plan", agent_task["status"])
        self.assertTrue(agent_task["planning_ready"])
        self.assertFalse(agent_task["dispatch_ready"])
        self.assertIsNone(agent_task["target_agent"])
        self.assertIsNone(agent_task["user_execution_plan"])
        self.assertIn("自主生成执行图", agent_task["description"])
        self.assertIn("由执行图逐节点分配", agent_task["description"])

    def test_natural_system_planning_commitment_promotes_track_and_records_envelope(
        self,
    ) -> None:
        store = self.store("auto_authorized")
        store.set_formation_context(group_members=[
            {
                "id": "user-alice",
                "name": "Alice",
                "actor_type": "human",
                "decision_authority": True,
            },
            {
                "id": "agent-data",
                "name": "DataOpsAgent",
                "actor_type": "agent",
            },
        ])
        event = self.event(
            formation_signal="task_confirmed",
            reason_codes=[
                "explicit_task_confirmation",
                "explicit_deliverable",
                "explicit_deadline",
                "authorized_decision",
                "system_planning_requested",
                "system_planning_defaulted",
                "natural_execution_commitment",
                "agent_handoff_requested",
                "agent_task_runnable",
            ],
        )
        event.task_description.owner = None
        event.affected_fields = [
            field for field in event.affected_fields if field != "owner"
        ]
        message = self.message(
            "m-natural-merge",
            "范围和验收口径确认无误，今天 18:00 前把验收报告准备好。",
        )
        intent = IntentResult(
            is_task_related=True,
            message_role_in_task="decision",
            task_events=[event],
            should_gm_agent_speak=False,
            gm_agent_decision=GmAgentDecision(
                action="create_agent_task",
                target_scope="agent_only",
                reason="授权后的自然执行确认默认进入系统规划",
                reason_codes=[
                    "explicit_task_confirmation",
                    "authorized_decision",
                    "system_planning_requested",
                    "system_planning_defaulted",
                    "natural_execution_commitment",
                    "agent_handoff_requested",
                    "agent_task_runnable",
                ],
                confidence=0.96,
            ),
        )

        store.add_message(message)
        meta = {
            "provider": "test",
            "model": "test",
            "model_action": "silence",
            "model_external_action": "none",
        }
        merge_result = store.merge_intent(
            message,
            intent,
            meta,
        )

        self.assertEqual("committed", merge_result["mergeActions"][0]["mode"])
        self.assertEqual(1, len(store.tasks))
        self.assertEqual(1, len(store.agent_tasks))
        self.assertEqual("ready_to_plan", store.agent_tasks[0]["status"])
        self.assertIsNone(store.agent_tasks[0]["target_agent"])
        self.assertEqual("silence", store.agent_tasks[0]["model_action"])
        self.assertEqual(
            "create_agent_task",
            store.agent_tasks[0]["effective_action"],
        )
        self.assertEqual(
            "authorized_system_planning",
            store.agent_tasks[0]["trigger_type"],
        )
        self.assertEqual(
            "m-natural-merge",
            store.agent_tasks[0]["created_from_message_id"],
        )
        self.assertEqual(
            merge_result["llm_call"]["id"],
            store.agent_tasks[0]["created_from_llm_call_id"],
        )
        self.assertEqual(
            store.agent_tasks[0]["id"],
            merge_result["llm_call"]["agent_task_id"],
        )

    def test_capacity_constraint_cannot_create_agent_task_envelope(self) -> None:
        store = self.store("assisted")
        event = self.event(
            formation_signal="none",
            reason_codes=[
                "explicit_constraint",
                "agent_handoff_requested",
                "agent_task_runnable",
            ],
        )
        event.task_description.owner = "FulfillmentOpsAgent"
        message = self.message(
            "m-capacity",
            "今天仓库额外只能处理 900 单，冷链订单不能转仓，普通件可以转到苏州仓。",
        )
        intent = IntentResult(
            is_task_related=True,
            message_role_in_task="update_task",
            task_events=[event],
            should_gm_agent_speak=True,
            gm_agent_decision=GmAgentDecision(
                action="suggest_agent_task",
                reason="模型把容量事实误判为 Agent 接手",
                reason_codes=[
                    "agent_handoff_requested",
                    "agent_task_runnable",
                    "requires_human_confirmation",
                ],
                confidence=0.9,
            ),
        )
        meta = {
            "provider": "test",
            "model": "test",
            "model_action": "silence",
            "model_external_action": "none",
        }

        agent_task = store._record_agent_task_if_ready(
            message,
            intent,
            meta,
            [],
        )

        self.assertIsNone(agent_task)
        self.assertEqual("silence", intent.gm_agent_decision.action)
        self.assertEqual("blocked", meta["agent_task_record_action"])
        self.assertFalse(meta["agent_task_gate"]["allowed"])
        self.assertEqual(
            "agent_task_creation_blocked_missing_authorization",
            meta["decision_override"],
        )


if __name__ == "__main__":
    unittest.main()
