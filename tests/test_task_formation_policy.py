from __future__ import annotations

import unittest

from gmagent.schema import (
    ChatMessage,
    GmAgentDecision,
    IntentResult,
    StructuredTaskDescription,
    TaskEvent,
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


if __name__ == "__main__":
    unittest.main()
