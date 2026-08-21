from __future__ import annotations

import unittest

from gmagent.schema import (
    ChatMessage,
    FieldMutation,
    GmAgentDecision,
    IntentResult,
    StructuredTaskDescription,
    TaskEvent,
    UserExecutionPlan,
    UserPlanSubtask,
)
from gmagent.state_merger import (
    TaskStateStore,
    _agent_task_creation_gate,
    _agent_task_work_identity_matches,
    _composite_bundle_absorption_reasons,
    _enrich_candidate_from_goal_projection,
    _goal_envelope_semantically_matches_formal_task,
    _merge_candidate_event,
    _score_task_readiness,
    _score_task_formation,
)
from gmagent.task_readiness import score_task_readiness


def test_document_generation_readiness_does_not_invent_deadline_requirement():
    readiness = score_task_readiness({
        "task_kind": "document_generation",
        "title": "整理需求清单",
        "deliverable": "可编辑 Excel 需求清单",
        "execution_owner": "赫尔墨斯助手",
        "evidence_message_ids": ["m-doc"],
        "status": "active",
    }, [{
        "id": "hermes", "displayName": "赫尔墨斯助手",
        "actorType": "agent",
    }])
    assert readiness["readiness_contract"] == "document_generation.v1"
    assert readiness["is_runnable"] is True
    assert "deadline" not in readiness["missing_fields"]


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
            group_members=[
                {"name": "Alice", "role": "decision_maker", "decision_authority": True},
                {"name": "Bob", "actorType": "human"},
                {"name": "ResearchAgent", "actorType": "agent"},
            ],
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

    def test_agent_task_gate_uses_directory_authority_when_model_omits_code(self) -> None:
        event = self.event(
            formation_signal="task_confirmed",
            reason_codes=["explicit_owner", "agent_task_runnable"],
        )
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="decision",
            task_events=[event],
            gm_agent_decision=GmAgentDecision(
                action="create_agent_task",
                external_action="dispatch_agent",
                internal_policy="dispatch_agent",
                reason_codes=["agent_handoff_requested"],
            ),
        )
        message = self.message(
            "m-directory-authority",
            "@GM 立即派数据运维助手执行。",
            author="负责人-韩",
        )

        gate = _agent_task_creation_gate(
            message=message,
            decision=result.gm_agent_decision,
            intent_result=result,
            invariant_reconciled=False,
            group_members=[{
                "name": "负责人-韩",
                "role": "decision_maker",
                "decision_authority": True,
            }],
        )

        self.assertTrue(gate["allowed"])
        self.assertEqual(
            "authorized_explicit_agent_handoff",
            gate["trigger_type"],
        )

    def test_authorized_durable_agent_handoff_commits_task_and_keeps_human_owner(
        self,
    ) -> None:
        store = TaskStateStore(
            formation_policy="auto_authorized",
            group_members=[
                {
                    "name": "Alice",
                    "role": "decision_maker",
                    "decision_authority": True,
                    "actor_type": "human",
                },
                {"name": "Bob", "actor_type": "human"},
                {
                    "name": "DataOpsAgent",
                    "actor_type": "agent",
                    "capabilities": ["data_analysis"],
                },
            ],
        )
        event = self.event(
            formation_signal="task_confirmed",
            reason_codes=[
                "explicit_task_request",
                "authorized_decision",
                "authorized_explicit_agent_handoff",
                "agent_handoff_requested",
                "agent_task_runnable",
            ],
        )
        event.task_description.owner = "Bob"
        event.task_kind = "data_analysis"
        message = self.message(
            "m-atomic-dispatch",
            "@GM 请立即派 DataOpsAgent 执行。",
            author="Alice",
        )
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="decision",
            task_events=[event],
            gm_agent_decision=GmAgentDecision(
                action="create_agent_task",
                external_action="dispatch_agent",
                internal_policy="dispatch_agent",
                reason_codes=[
                    "authorized_decision",
                    "authorized_explicit_agent_handoff",
                    "agent_handoff_requested",
                    "agent_task_runnable",
                ],
                confidence=0.95,
            ),
        )

        store.add_message(message)
        merged = store.merge_intent(
            message,
            result,
            {
                "provider": "test",
                "model": "test",
                "explicit_execution_target": "DataOpsAgent",
            },
        )

        self.assertEqual("committed", merged["mergeActions"][0]["mode"])
        self.assertEqual(1, len(store.tasks))
        task = next(iter(store.tasks.values()))
        self.assertEqual("Bob", task["owner"])
        self.assertEqual(1, len(store.agent_tasks), merged)
        self.assertEqual("DataOpsAgent", store.agent_tasks[0]["target_agent"])
        self.assertNotEqual("superseded", store.agent_tasks[0]["status"])

    def test_goal_projection_prefers_typed_deliverable_over_title_fallback(self) -> None:
        candidate = {
            "status": "pending",
            "has_unresolved_conflicts": False,
            "event": {
                "task_description": {
                    "title": "竞品 AI 加购价格调研",
                    "deliverable": None,
                    "deadline": "2026-08-17T12:00:00+08:00",
                },
                "field_mutations": [],
                "evidence_message_ids": ["m-current"],
                "affected_fields": ["title"],
                "reason_codes": ["system_planning_requested"],
            }
        }
        goal = {
            "id": "goal-research",
            "revision": 3,
            "goal": "调研三家竞品 AI 加购价格",
            "semantic_key": "pricing_research",
            "task_facts": [{
                "field": "deliverable",
                "semantic_key": "deliverable",
                "value": "一页对比表与三条定价建议",
                "message_id": "m-prior",
            }, {
                "field": "acceptance_criteria",
                "semantic_key": "source_links",
                "value": "每个价格字段附官网链接",
                "message_id": "m-prior",
            }, {
                "field": "risk",
                "semantic_key": "unknown_values",
                "value": "公开资料可能缺少企业版价格",
                "message_id": "m-prior",
            }],
            "evidence_message_ids": ["m-prior"],
        }

        _enrich_candidate_from_goal_projection(
            candidate,
            goal,
            message_id="m-current",
        )

        self.assertEqual(
            "一页对比表与三条定价建议",
            candidate["event"]["task_description"]["deliverable"],
        )
        self.assertTrue(candidate["suggestion_ready"])
        self.assertGreaterEqual(candidate["readiness_score"], 75)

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

    def test_unresolved_owner_phrase_cannot_make_task_runnable_or_promote(self) -> None:
        store = self.store("auto_authorized")
        event = self.event(formation_signal="task_confirmed")
        event.task_description.owner = "运营负责人-晴姐确认范围定义"

        result = self.merge(
            store,
            self.message("m1", "晴姐确认范围后再推进退款恢复方案。"),
            event,
        )

        action = result["mergeActions"][0]
        self.assertEqual("candidate", action["mode"])
        self.assertIn("owner_identity_unresolved", action["promotion_blockers"])
        self.assertEqual([], list(store.tasks.values()))
        self.assertEqual(
            "运营负责人-晴姐确认范围定义",
            store.candidates[0]["event"]["task_description"]["owner"],
        )

    def test_typed_calendar_readiness_and_policy_dispatch_form_atomically(self) -> None:
        store = TaskStateStore(
            formation_policy="auto_authorized",
            group_members=[
                {
                    "id": "sales-pan",
                    "name": "销售-老潘",
                    "actor_type": "human",
                    "role": "sales",
                },
                {
                    "id": "calendar-agent",
                    "name": "日程助手",
                    "actor_type": "agent",
                    "skills": ["schedule_management"],
                },
            ],
        )
        message = self.message(
            "m-calendar",
            "顺手把周五四点销售复盘挪到下周一十点半吧，人不变。",
            author="销售-老潘",
        )
        event = TaskEvent(
            event_type="create",
            operation="propose_update",
            link_type="new_intent",
            work_relation="independent_work",
            task_kind="calendar_change",
            formation_signal="task_confirmed",
            task_description=StructuredTaskDescription(
                title="销售复盘改期",
                constraints=["从周五16:00改到下周一10:30，参会人不变"],
                acceptance_criteria=["旧邀请失效且新邀请已发送"],
            ),
            evidence_message_ids=[message.id],
            reason_codes=[
                "natural_execution_commitment",
                "explicit_task_confirmation",
                "authorized_decision",
                "system_planning_requested",
                "agent_task_runnable",
                "group_autonomy_policy",
                "autonomous_safe_execution",
            ],
            # Model confidence is advisory and must not become a second
            # formation authority after typed readiness and policy approval.
            confidence=0.55,
        )
        store.add_message(message)

        merged = store.merge_intent(
            message,
            IntentResult(
                is_task_related=True,
                message_role_in_task="decision",
                task_events=[event],
                gm_agent_decision=GmAgentDecision(
                    action="create_agent_task",
                    external_action="dispatch_agent",
                    internal_policy="dispatch_agent",
                    reason_codes=[
                        "natural_execution_commitment",
                        "explicit_task_confirmation",
                        "authorized_decision",
                        "system_planning_requested",
                        "agent_task_runnable",
                        "group_autonomy_policy",
                        "autonomous_safe_execution",
                    ],
                ),
            ),
            {
                "provider": "test",
                "model": "test",
                "action_authority": "deterministic_policy",
            },
        )

        action = merged["mergeActions"][0]
        self.assertEqual("committed", action["mode"])
        self.assertEqual("automatic", action["promotion_mode"])
        self.assertEqual(1, len(store.tasks))
        self.assertEqual(1, len(store.agent_tasks))
        self.assertEqual(
            store.agent_tasks[0]["id"],
            merged["llmCall"]["agent_task_id"],
        )
        self.assertEqual(
            "calendar_change.v1",
            store.candidates[0]["formation_contract"],
        )
        self.assertEqual(
            "policy_verdict",
            store.candidates[0]["authority_source"],
        )

    def test_user_guided_plan_counts_as_a_plannable_owner_for_formation(self) -> None:
        event = TaskEvent(
            event_type="decision",
            operation="require_confirmation",
            affected_fields=["execution_plan"],
            link_type="candidate",
            link_id="candidate-pricing",
            formation_signal="task_confirmed",
            task_description=StructuredTaskDescription(title="竞品价盘分析"),
            evidence_message_ids=["m-confirm"],
            reason_codes=["authorized_decision", "explicit_execution_plan"],
            confidence=0.95,
        )
        task = {
            "title": "竞品价盘分析",
            "objective": "比较三家竞品价盘",
            "deliverable": "价盘差异与定价建议",
            "deadline": "下周一 10:00",
            "evidence_message_ids": ["m-plan", "m-confirm"],
            "user_execution_plan": {
                "origin": "user",
                "mode": "user_guided",
                "preserve_topology": True,
                "subtasks": [
                    {
                        "id": "collect",
                        "label": "收集价盘",
                        "assigned_agent": "agent-research",
                        "assignment_source": "explicit_user",
                        "assignment_policy": "hard",
                        "deps": [],
                    },
                    {
                        "id": "analyze",
                        "label": "分析差异",
                        "assigned_agent": None,
                        "assignment_source": "unassigned",
                        "assignment_policy": "auto",
                        "deps": ["collect"],
                    },
                ],
            },
        }

        formation = _score_task_formation(task, event)

        self.assertEqual(100, formation["score"])
        self.assertNotIn("owner", formation["missing_fields"])
        self.assertNotIn("task_request", formation["missing_fields"])

    def test_fully_human_plan_never_creates_agent_execution_envelope(self) -> None:
        store = TaskStateStore(
            formation_policy="auto_authorized",
            group_members=[
                {
                    "id": "lead-helen",
                    "name": "Lead-Helen",
                    "actor_type": "human",
                    "decision_authority": True,
                },
                {"id": "dev-bob", "name": "Dev-Bob", "actor_type": "human"},
                {"id": "ops-frank", "name": "Ops-Frank", "actor_type": "human"},
            ],
        )
        message = self.message(
            "m-human-plan",
            "先准备回滚，我来裁决；Bob 同步风险，Frank 给 dry-run 结果。",
            author="Lead-Helen",
        )
        event = TaskEvent(
            event_type="create",
            operation="require_confirmation",
            affected_fields=[
                "title", "objective", "deliverable", "owner", "deadline",
                "execution_plan", "acceptance_criteria",
            ],
            link_type="new_intent",
            formation_signal="task_confirmed",
            task_description=StructuredTaskDescription(
                title="支付故障回滚决策",
                objective="准备回滚材料并完成最终裁决",
                deliverable="回滚决策和 dry-run 结果",
                owner="Lead-Helen",
                deadline="10 分钟内",
                acceptance_criteria=["Helen 完成回滚裁决"],
                user_execution_plan=UserExecutionPlan(
                    origin="user",
                    mode="user_guided",
                    preserve_topology=True,
                    subtasks=[
                        UserPlanSubtask(
                            id="risk",
                            label="同步热修风险",
                            assigned_agent="Dev-Bob",
                            assignment_source="explicit_user",
                            assignment_policy="preferred",
                        ),
                        UserPlanSubtask(
                            id="dry_run",
                            label="提供 dry-run 结果",
                            assigned_agent="Ops-Frank",
                            assignment_source="explicit_user",
                            assignment_policy="preferred",
                        ),
                        UserPlanSubtask(
                            id="decision",
                            label="作出回滚裁决",
                            assigned_agent="Lead-Helen",
                            assignment_source="explicit_user",
                            assignment_policy="preferred",
                            deps=["risk", "dry_run"],
                        ),
                    ],
                ),
            ),
            evidence_message_ids=[message.id],
            reason_codes=[
                "explicit_task_request",
                "explicit_execution_plan",
                "explicit_owner",
                "explicit_deadline",
                "authorized_decision",
            ],
            confidence=0.96,
        )

        result = self.merge(store, message, event)

        self.assertEqual("committed", result["mergeActions"][0]["mode"])
        self.assertEqual(1, len(store.tasks))
        self.assertEqual([], store.agent_tasks)
        self.assertTrue(store.goal_tracks)
        self.assertTrue(all(
            goal.get("multi_agent_planning_authorized") is False
            for goal in store.goal_tracks
        ))
        self.assertNotEqual("create_agent_task", result["decision"]["effective_action"])

    def test_authorized_same_title_confirmation_relinks_and_promotes_candidate(self) -> None:
        store = self.store("auto_authorized")
        proposed = self.event(
            formation_signal="task_proposed",
            reason_codes=["explicit_task_request", "explicit_deliverable"],
        )
        proposed.operation = "propose_update"
        first = self.merge(
            store,
            self.message("m1", "建议先准备灰度验收报告。"),
            proposed,
        )
        self.assertEqual("candidate", first["mergeActions"][0]["mode"])

        confirmed = self.event(
            formation_signal="task_confirmed",
            link_type="new_intent",
            reason_codes=[
                "authorized_decision",
                "explicit_task_confirmation",
                "natural_execution_commitment",
                "explicit_owner",
            ],
        )
        confirmed.operation = "require_confirmation"
        result = self.merge(
            store,
            self.message(
                "m2",
                "确认按这个执行：Bob 负责灰度验收报告，今天 18 点前完成。",
            ),
            confirmed,
        )

        action = result["mergeActions"][0]
        self.assertEqual("committed", action["mode"])
        self.assertNotIn("non_exact_track_link", action["promotion_blockers"])
        self.assertEqual(1, len(store.tasks))
        self.assertEqual(
            "authorized_durable_task_confirmation",
            action["promotion_trigger"],
        )

    def test_initial_assignment_does_not_imply_durable_task_record(self) -> None:
        store = self.store("auto_authorized")
        event = self.event(
            formation_signal="task_confirmed",
            reason_codes=[
                "authorized_decision",
                "explicit_task_request",
                "explicit_task_confirmation",
                "explicit_owner",
            ],
        )
        event.operation = "require_confirmation"

        result = self.merge(
            store,
            self.message(
                "m-initial-assignment",
                "本周要一个周活跃漏斗看板，Bob 负责，周四中午前给我。",
            ),
            event,
        )

        action = result["mergeActions"][0]
        self.assertEqual("candidate", action["mode"])
        self.assertEqual({}, store.tasks)
        self.assertIn(
            "formal_task_record_not_requested",
            action["promotion_blockers"],
        )

    def test_confirmed_composite_new_intent_does_not_reuse_narrow_candidate_from_shared_evidence(self) -> None:
        store = self.store("auto_authorized")
        narrow = self.event(
            formation_signal="task_proposed",
            reason_codes=["explicit_task_request", "explicit_deliverable"],
        )
        narrow.task_description.title = "活动预算复核"
        narrow.task_description.objective = "复核秋季活动预算"
        narrow.task_description.deliverable = "预算复核结论"
        narrow.task_description.scope = ["预算"]
        narrow.evidence_message_ids = ["m-budget"]
        first = self.merge(
            store,
            self.message("m-budget", "预算这块先复核一下，别超了。"),
            narrow,
        )
        narrow_candidate_id = first["mergeActions"][0]["candidate_id"]

        composite = self.event(
            formation_signal="task_confirmed",
            reason_codes=[
                "authorized_decision",
                "explicit_task_confirmation",
                "natural_execution_commitment",
                "system_planning_requested",
                "agent_task_runnable",
                "explicit_owner",
                "explicit_deadline",
            ],
        )
        composite.operation = "require_confirmation"
        composite.task_description.title = "秋季发布活动整合交付包"
        composite.task_description.objective = "完成受众、渠道、创意、预算与合规的整合交付"
        composite.task_description.deliverable = "可执行的秋季发布活动整合交付包"
        composite.task_description.scope = ["受众研究", "渠道分析", "创意设计", "预算", "合规"]
        composite.evidence_message_ids = ["m-budget", "m-launch"]
        result = self.merge(
            store,
            self.message(
                "m-launch",
                "确认创建秋季发布活动整合交付任务，由 Bob 负责，今天 18 点前把受众、渠道、创意、预算和合规一起交付。",
            ),
            composite,
        )

        action = result["mergeActions"][0]
        self.assertEqual("committed", action["mode"])
        self.assertNotEqual(narrow_candidate_id, action["candidate_id"])
        self.assertEqual("秋季发布活动整合交付包", store.tasks[action["task_id"]]["title"])
        self.assertEqual(
            "活动预算复核",
            next(
                candidate for candidate in store.candidates
                if candidate["id"] == narrow_candidate_id
            )["event"]["task_description"]["title"],
        )

    def test_non_exact_candidate_link_cannot_bypass_formal_task_formation(self) -> None:
        store = self.store("auto_authorized")
        message = self.message("m-ambiguous", "按刚才聊的整体安排创建任务并交给 Agent。")
        event = self.event(
            formation_signal="task_confirmed",
            reason_codes=[
                "authorized_decision",
                "system_planning_requested",
                "agent_task_runnable",
            ],
        )
        intent = IntentResult(
            is_task_related=True,
            message_role_in_task="decision",
            task_events=[event],
            gm_agent_decision=GmAgentDecision(
                action="create_agent_task",
                reason="创建 Agent 任务",
                reason_codes=list(event.reason_codes),
                confidence=0.95,
            ),
        )
        meta: dict = {"provider": "test", "model": "test"}

        result = store._record_agent_task_if_ready(
            message,
            intent,
            meta,
            [{
                "candidate_id": "candidate-ambiguous",
                "mode": "candidate",
                "promotion_blockers": ["non_exact_track_link"],
            }],
        )

        self.assertIsNone(result)
        self.assertEqual([], store.agent_tasks)
        self.assertEqual("silence", intent.gm_agent_decision.action)
        self.assertEqual(
            "blocked_by_ambiguous_track_identity",
            meta["agent_task_record_action"],
        )

    def test_exact_task_update_can_dispatch_despite_legacy_candidate_wrapper(self) -> None:
        store = self.store("auto_authorized")
        task_id = "task-existing"
        store.tasks[task_id] = {
            "id": task_id,
            "title": "重复扣券恢复包",
            "objective": "形成去重名单、原因、分层处理与客服话术",
            "deliverable": "重复扣券恢复包",
            "deadline": "2026-08-17T16:00:00+08:00",
            "status": "active",
            "is_runnable": True,
            "suggestion_ready": True,
            "reason_codes": [],
            "history": [],
        }
        message = self.message(
            "m-exact-task",
            "四点前收成一份，确认链路关了以后直接按这版走。",
        )
        event = self.event(
            formation_signal="task_confirmed",
            reason_codes=[
                "authorized_decision",
                "system_planning_requested",
                "agent_task_runnable",
                "autonomous_safe_execution",
            ],
        )
        event.link_type = "task"
        event.link_id = task_id
        event.operation = "require_confirmation"
        intent = IntentResult(
            is_task_related=True,
            message_role_in_task="decision",
            task_events=[event],
            gm_agent_decision=GmAgentDecision(
                action="create_agent_task",
                reason="交给系统规划器",
                reason_codes=list(event.reason_codes),
                confidence=0.95,
            ),
        )
        meta: dict = {
            "provider": "test",
            "model": "test",
            "intervention_policy": {"verdict": "execution_effect_allowed"},
        }

        result = store._record_agent_task_if_ready(
            message,
            intent,
            meta,
            [{
                "candidate_id": "candidate-update",
                "target_task_id": task_id,
                "mode": "candidate",
                "promotion_blockers": ["non_exact_track_link"],
            }],
        )

        self.assertIsNotNone(result)
        self.assertNotEqual(
            "blocked_by_ambiguous_track_identity",
            meta.get("agent_task_record_action"),
        )
        self.assertEqual(task_id, result["source_task_id"])

    def test_agent_task_gate_recomputes_readiness_instead_of_using_stale_flags(self) -> None:
        store = self.store("auto_authorized")
        task_id = "task-stale-readiness"
        store.tasks[task_id] = {
            "id": task_id,
            "title": "架构评审材料",
            "task_kind": "document_generation",
            "deliverable": "架构评审材料 PDF",
            "execution_owner": "ResearchAgent",
            "evidence_message_ids": ["m-start"],
            "status": "active",
            "has_unresolved_conflicts": False,
            # Deliberately stale persisted projection. The effect gate must
            # recompute from canonical facts before deciding.
            "is_runnable": False,
            "suggestion_ready": False,
            "readiness_score": 20,
            "missing_fields": ["owner", "deliverable"],
            "history": [],
        }
        event = self.event(
            formation_signal="task_confirmed",
            link_type="task",
            link_id=task_id,
            reason_codes=[
                "authorized_decision", "agent_handoff_requested",
                "agent_task_runnable",
            ],
        )
        event.task_kind = "document_generation"
        event.task_description.owner = "ResearchAgent"
        intent = IntentResult(
            is_task_related=True,
            message_role_in_task="decision",
            task_events=[event],
            gm_agent_decision=GmAgentDecision(
                action="create_agent_task",
                reason_codes=[
                    "authorized_decision", "agent_handoff_requested",
                    "agent_task_runnable",
                ],
                confidence=0.95,
            ),
        )
        recorded = store._record_agent_task_if_ready(
            self.message("m-recompute", "交给 ResearchAgent 生成评审材料。"),
            intent,
            {"suggested_target_agent": "ResearchAgent"},
            [{"task_id": task_id, "mode": "committed"}],
        )
        self.assertIsNotNone(recorded)
        self.assertEqual("ResearchAgent", recorded["target_agent"])

    def test_scoped_candidate_handoff_bypasses_incomplete_parent_readiness(self) -> None:
        store = self.store("auto_authorized")
        candidate_id = "candidate-parent"
        store.candidates.append({
            "id": candidate_id,
            "status": "pending",
            "suggestion_ready": False,
            "has_unresolved_conflicts": False,
            "task_kind": "document_generation",
            "title": "迁移方案讨论",
            "event": {"evidence_message_ids": ["m-start"]},
        })
        event = self.event(
            formation_signal="task_confirmed",
            link_type="candidate",
            link_id=candidate_id,
            reason_codes=[
                "authorized_decision", "agent_handoff_requested",
                "agent_task_runnable",
            ],
        )
        event.task_kind = "document_generation"
        event.required_capabilities = ["research"]
        event.task_description.owner = "ResearchAgent"
        event.task_description.deliverable = "三方案对比材料"
        intent = IntentResult(
            is_task_related=True,
            message_role_in_task="decision",
            task_events=[event],
            gm_agent_decision=GmAgentDecision(
                action="create_agent_task",
                reason_codes=[
                    "authorized_decision", "agent_handoff_requested",
                    "agent_task_runnable",
                ],
                confidence=0.95,
            ),
        )
        meta = {
            "suggested_target_agent": "ResearchAgent",
            "scoped_handoff_delta_indexes": [0],
            "decision_policy_v5": {"execution_readiness": [{
                "delta_index": 0,
                "actionable": True,
                "is_runnable": True,
                "readiness_contract": "scoped_agent_handoff.v1",
            }]},
        }
        recorded = store._record_agent_task_if_ready(
            self.message("m-scoped-candidate", "请 ResearchAgent 输出三方案对比材料。"),
            intent,
            meta,
            [{"candidate_id": candidate_id, "mode": "candidate"}],
        )
        self.assertIsNotNone(recorded)
        self.assertEqual(candidate_id, recorded["source_track_id"])

    def test_state_merger_cannot_resurrect_deferred_execution_effect(self) -> None:
        store = self.store("auto_authorized")
        task_id = "task-research"
        store.tasks[task_id] = {
            "id": task_id,
            "title": "科技峰会素材库",
            "objective": "形成公开信息素材",
            "deliverable": "三篇软文提纲",
            "deadline": None,
            "status": "active",
            "is_runnable": True,
            "suggestion_ready": True,
            "reason_codes": ["system_planning_requested"],
            "history": [],
        }
        message = self.message("m-deferred", "先给三篇提纲看效果。")
        event = self.event(
            formation_signal="task_confirmed",
            reason_codes=[
                "authorized_decision",
                "system_planning_requested",
                "agent_task_runnable",
            ],
        )
        event.link_type = "task"
        event.link_id = task_id
        intent = IntentResult(
            is_task_related=True,
            message_role_in_task="decision",
            task_events=[event],
            gm_agent_decision=GmAgentDecision(
                action="silence",
                reason="execution contract is incomplete",
                reason_codes=["requires_human_confirmation"],
                confidence=0.95,
            ),
        )
        meta = {
            "provider": "test",
            "model": "test",
            "action_authority": "deterministic_policy",
            "execution_effect_policy": {
                "action": "defer_execution",
                "effectAllowed": False,
                "reasonCodes": ["autonomous_execution_contract_incomplete"],
            },
        }

        result = store._record_agent_task_if_ready(
            message,
            intent,
            meta,
            [{"task_id": task_id, "mode": "committed"}],
        )

        self.assertIsNone(result)
        self.assertEqual([], store.agent_tasks)
        self.assertEqual("silence", intent.gm_agent_decision.action)
        self.assertEqual(
            "suppressed_by_execution_effect_policy",
            meta["agent_task_record_action"],
        )

    def test_composite_auto_promotion_absorbs_covered_child_candidates_only(self) -> None:
        store = self.store("auto_authorized")
        child_specs = [
            (
                "m-data",
                "字段映射校验",
                "校验客户数据字段映射与迁移批次",
                ["数据映射", "迁移批次"],
            ),
            (
                "m-security",
                "KMS 与审计日志核验",
                "核验 KMS 加密和审计日志留存",
                ["KMS 加密", "审计日志"],
            ),
            (
                "m-uat",
                "UAT 验收",
                "完成 UAT 测试用户与关键场景验收",
                ["UAT", "验收测试"],
            ),
            (
                "m-contract",
                "合同上线日期查询",
                "查询合同和补充协议约定的上线日期",
                ["合同", "补充协议"],
            ),
        ]
        for message_id, title, deliverable, scope in child_specs:
            event = self.event(formation_signal="task_proposed")
            event.task_description.title = title
            event.task_description.objective = deliverable
            event.task_description.deliverable = deliverable
            event.task_description.scope = scope
            event.task_description.owner = None
            event.task_description.participants = []
            event.task_description.deadline = None
            event.affected_fields = ["title", "objective", "deliverable", "scope"]
            event.reason_codes = ["explicit_deliverable"]
            event.evidence_message_ids = [message_id]
            result = self.merge(
                store,
                self.message(message_id, deliverable),
                event,
            )
            self.assertEqual("candidate", result["mergeActions"][0]["mode"])

        bundle = self.event(formation_signal="task_confirmed")
        bundle.task_description.title = "北辰上线包整合"
        bundle.task_description.objective = (
            "整合数据映射、SSO 集成、KMS 审计和 UAT 验收信息"
        )
        bundle.task_description.deliverable = "完整北辰上线包与切换包"
        bundle.task_description.scope = [
            "数据映射与迁移",
            "SSO 集成",
            "KMS 与审计日志",
            "UAT 验收",
            "上线切换与回滚",
        ]
        bundle.evidence_message_ids = [
            "m-data",
            "m-security",
            "m-uat",
            "m-bundle",
        ]
        covered_before_commit = {
            candidate["event"]["task_description"]["title"]: (
                _composite_bundle_absorption_reasons(candidate, bundle)
            )
            for candidate in store.candidates
        }
        self.assertTrue(
            covered_before_commit["字段映射校验"],
            next(
                candidate
                for candidate in store.candidates
                if candidate["event"]["task_description"]["title"] == "字段映射校验"
            ),
        )
        self.assertTrue(covered_before_commit["KMS 与审计日志核验"])
        self.assertTrue(covered_before_commit["UAT 验收"])
        self.assertEqual([], covered_before_commit["合同上线日期查询"])
        result = self.merge(
            store,
            self.message(
                "m-bundle",
                "确认创建任务：现在把数据、SSO、安全和 UAT 整合成完整上线包。",
            ),
            bundle,
        )

        action = result["mergeActions"][0]
        self.assertEqual("committed", action["mode"])
        by_title = {
            candidate["event"]["task_description"]["title"]: candidate
            for candidate in store.candidates
        }
        for title in {
            "字段映射校验",
            "KMS 与审计日志核验",
            "UAT 验收",
            "北辰上线包整合",
        }:
            self.assertEqual("merged", by_title[title]["status"], title)
            self.assertEqual("merged_into_task", by_title[title]["track_state"])
        self.assertEqual("pending", by_title["合同上线日期查询"]["status"])
        self.assertIn(
            "composite_bundle_absorbs_child",
            by_title["字段映射校验"]["merge_reason_codes"],
        )
        self.assertEqual(4, len(action["resolved_candidate_ids"]))
        committed = store.tasks[action["task_id"]]
        self.assertTrue(
            any("数据映射" in item for item in committed["scope"])
        )
        self.assertIn("KMS 加密", committed["scope"])
        self.assertTrue(any("UAT" in item for item in committed["scope"]))
        self.assertNotIn("合同", committed["scope"])

    def test_contextual_title_only_event_does_not_create_phantom_candidate(self) -> None:
        store = self.store("auto_authorized")
        event = TaskEvent(
            event_type="update",
            operation="propose_update",
            affected_fields=["title"],
            link_type="new_intent",
            formation_signal="none",
            task_description=StructuredTaskDescription(
                title="Payment review meeting reschedule",
            ),
            evidence_message_ids=["m-correction"],
            reason_codes=["explicit_task_request"],
            confidence=0.7,
        )

        result = self.merge(
            store,
            self.message(
                "m-correction",
                "FYI, the release version was 8.14, not 8.13.",
            ),
            event,
        )

        self.assertEqual("ignored", result["mergeActions"][0]["mode"])
        self.assertEqual([], store.candidates)

    def test_compound_confirmation_envelopes_the_complete_parent_task(self) -> None:
        store = TaskStateStore(
            formation_policy="auto_authorized",
            group_members=[
                {
                    "id": "alice",
                    "name": "Alice",
                    "actor_type": "human",
                    "role": "decision_maker",
                    "decision_authority": True,
                },
                {
                    "id": "incident-agent",
                    "name": "IncidentCoordinatorAgent",
                    "actor_type": "agent",
                },
            ],
        )
        message = self.message(
            "m-compound-package",
            "客户沟通稿 9:45，事故处置包 10:00 前整合完成，现在执行。",
        )
        customer_note = self.event(formation_signal="task_confirmed")
        customer_note.task_description.title = "客户沟通稿"
        customer_note.task_description.deliverable = "客户沟通稿"
        customer_note.task_description.deadline = "今天 09:45"
        customer_note.task_description.owner = "IncidentCoordinatorAgent"
        package = self.event(formation_signal="task_confirmed")
        package.task_description.title = "事故处置包整合"
        package.task_description.objective = "整合指标、发布差异、恢复方案与客户同步材料"
        package.task_description.deliverable = "完整事故处置与客户同步包"
        package.task_description.deadline = "今天 10:00"
        package.task_description.owner = "IncidentCoordinatorAgent"
        package.task_description.scope = ["指标", "发布差异", "恢复方案", "客户沟通"]
        package.task_description.acceptance_criteria = [
            "结论有证据",
            "回滚与观察方案可执行",
            "客户同步口径一致",
        ]
        store.add_message(message)

        result = store.merge_intent(
            message,
            IntentResult(
                is_task_related=True,
                message_role_in_task="decision",
                task_events=[customer_note, package],
                gm_agent_decision=GmAgentDecision(
                    action="update_task",
                    reason_codes=["authorized_decision"],
                    confidence=0.95,
                ),
            ),
            {"provider": "test", "model": "test"},
        )

        self.assertEqual(2, len(result["mergeActions"]))
        self.assertEqual(1, len(store.agent_tasks))
        self.assertEqual(2, len(store.tasks))
        self.assertEqual(
            "事故处置包整合",
            store.tasks[store.agent_tasks[0]["source_task_id"]]["title"],
        )

    def test_runtime_invariant_creates_envelopes_for_independent_formal_tasks(self) -> None:
        members = [
            {"id": "agent-test", "name": "TestAgent", "actor_type": "agent"},
            {
                "id": "agent-research",
                "name": "ResearchAgent",
                "actor_type": "agent",
            },
        ]
        store = TaskStateStore(group_members=members)

        def task(task_id: str, title: str, owner: str) -> dict:
            return {
                "id": task_id,
                "title": title,
                "objective": f"完成{title}",
                "deliverable": f"{title}结论",
                "owner": owner,
                "deadline": "2026-08-07T17:00:00+08:00",
                "scope": [title],
                "acceptance_criteria": ["结论可核验"],
                "evidence_message_ids": ["m-final"],
                "status": "active",
                "dispatch_ready": True,
                "has_unresolved_conflicts": False,
                "confidence": 0.95,
                "history": [{
                    "event_type": "create",
                    "message_id": "m-final",
                    "at": "2026-08-02T10:00:00+08:00",
                    "reason_codes": [
                        "authorized_decision",
                        "explicit_owner",
                    ],
                }],
            }

        store.tasks = {
            "task-pilot": task("task-pilot", "内部试点准入", "TestAgent"),
            "task-pricing": task(
                "task-pricing",
                "竞品价盘分析",
                "ResearchAgent",
            ),
        }

        created = store._reconcile_agent_task_invariants()

        self.assertEqual(2, len(created))
        self.assertEqual(
            {"task-pilot", "task-pricing"},
            {item["source_task_id"] for item in store.agent_tasks},
        )

    def test_authorized_commit_clears_stale_premerge_competing_value_prompt(self) -> None:
        store = self.store("auto_authorized")
        store.tasks = {
            "task-a": {"id": "task-a", "has_unresolved_conflicts": False},
            "task-b": {"id": "task-b", "has_unresolved_conflicts": False},
        }
        intent = IntentResult(
            is_task_related=True,
            task_events=[
                self.event(formation_signal="task_confirmed"),
                self.event(formation_signal="task_confirmed"),
            ],
            should_gm_agent_speak=True,
            gm_agent_decision=GmAgentDecision(
                action="ask_clarification",
                target_scope="group",
                reason_codes=[
                    "authorized_decision",
                    "competing_values",
                    "requires_human_confirmation",
                ],
                confidence=0.92,
            ),
        )
        meta: dict = {}

        store._reconcile_post_merge_conflict_action(
            intent,
            [
                {
                    "mode": "committed",
                    "task_id": "task-a",
                    "authority_verified": True,
                },
                {
                    "mode": "committed",
                    "task_id": "task-b",
                    "authority_verified": True,
                },
            ],
            meta,
        )

        self.assertEqual("silence", intent.gm_agent_decision.action)
        self.assertFalse(intent.should_gm_agent_speak)
        self.assertNotIn(
            "competing_values",
            intent.gm_agent_decision.reason_codes,
        )
        self.assertEqual(
            "canonical_state_cleared_stale_clarification",
            meta["decision_override"],
        )

    def test_formal_task_change_obligation_survives_empty_conflict_projection(self) -> None:
        store = self.store("auto_authorized")
        store.tasks = {
            "task-a": {"id": "task-a", "has_unresolved_conflicts": False},
        }
        intent = IntentResult(
            is_task_related=True,
            task_events=[self.event(formation_signal="none")],
            should_gm_agent_speak=True,
            gm_agent_decision=GmAgentDecision(
                action="ask_clarification",
                target_scope="group",
                message_draft="已成立任务收到范围变更，请负责人确认。",
                reason_codes=[
                    "competing_values",
                    "requires_human_confirmation",
                ],
                confidence=0.96,
            ),
        )
        meta = {
            "formal_task_change_obligation": {"required": True},
            "intervention_policy": {
                "verdict": "allow",
                "obligation": "reopened_task_scope_change",
            },
        }

        store._reconcile_post_merge_conflict_action(
            intent,
            [{"mode": "candidate", "task_id": "task-a"}],
            meta,
        )

        self.assertEqual("ask_clarification", intent.gm_agent_decision.action)
        self.assertTrue(intent.should_gm_agent_speak)
        self.assertIn(
            "formal_task_change_clarification_preserved",
            meta["semantic_normalizations"],
        )

    def test_model_declared_authority_does_not_clear_blocking_clarification(self) -> None:
        store = self.store("auto_authorized")
        store.tasks = {
            "task-a": {"id": "task-a", "has_unresolved_conflicts": False},
        }
        event = self.event(
            formation_signal="none",
            reason_codes=["authorized_decision", "competing_values"],
        )
        intent = IntentResult(
            is_task_related=True,
            task_events=[event],
            should_gm_agent_speak=True,
            gm_agent_decision=GmAgentDecision(
                action="ask_clarification",
                target_scope="group",
                message_draft="普通成员提出了另一套阈值，请负责人确认。",
                reason_codes=[
                    "authorized_decision",
                    "competing_values",
                    "requires_human_confirmation",
                ],
                confidence=0.92,
            ),
        )
        meta = {
            "intervention_policy": {
                "verdict": "allow",
                "obligation": "execution_blocking_ambiguity",
            },
        }

        store._reconcile_post_merge_conflict_action(
            intent,
            [{
                "mode": "candidate",
                "task_id": "task-a",
                "authority_verified": False,
            }],
            meta,
        )

        self.assertEqual("ask_clarification", intent.gm_agent_decision.action)
        self.assertTrue(intent.should_gm_agent_speak)
        self.assertIn(
            "non_authoritative_conflict_kept_for_clarification",
            meta["semantic_normalizations"],
        )

    def test_rejected_non_authoritative_value_keeps_collaboration_clarification(self) -> None:
        store = self.store("auto_authorized")
        store.tasks = {
            "task-a": {"id": "task-a", "has_unresolved_conflicts": False},
        }
        event = self.event(formation_signal="none")
        event.reason_codes = ["unauthorized_sensitive_change", "competing_values"]
        intent = IntentResult(
            is_task_related=True,
            task_events=[event],
            should_gm_agent_speak=True,
            gm_agent_decision=GmAgentDecision(
                action="ask_clarification",
                target_scope="group",
                message_draft="两个截止时间互相冲突，请负责人确认。",
                reason_codes=[
                    "unauthorized_sensitive_change",
                    "competing_values",
                    "requires_human_confirmation",
                ],
                confidence=0.92,
            ),
        )
        meta: dict = {}

        store._reconcile_post_merge_conflict_action(
            intent,
            [{"mode": "committed", "task_id": "task-a"}],
            meta,
        )

        self.assertEqual("ask_clarification", intent.gm_agent_decision.action)
        self.assertTrue(intent.should_gm_agent_speak)
        self.assertIn(
            "non_authoritative_conflict_kept_for_clarification",
            meta["semantic_normalizations"],
        )

    def test_deterministic_blocking_obligation_survives_reason_code_cleanup(self) -> None:
        store = self.store("auto_authorized")
        store.tasks = {
            "task-a": {"id": "task-a", "has_unresolved_conflicts": False},
        }
        intent = IntentResult(
            is_task_related=True,
            task_events=[self.event(formation_signal="none")],
            should_gm_agent_speak=True,
            gm_agent_decision=GmAgentDecision(
                action="ask_clarification",
                target_scope="group",
                message_draft="截止时间存在冲突，请负责人确认。",
                reason_codes=["competing_values", "requires_human_confirmation"],
                confidence=0.92,
            ),
        )
        intent.task_events[0].reason_codes = []
        meta = {
            "intervention_policy": {
                "verdict": "allow",
                "obligation": "execution_blocking_ambiguity",
            },
        }

        store._reconcile_post_merge_conflict_action(
            intent,
            [{"mode": "committed", "task_id": "task-a"}],
            meta,
        )

        self.assertEqual("ask_clarification", intent.gm_agent_decision.action)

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
        self.assertEqual("candidate", action["mode"])
        self.assertFalse(action["task_created"])
        self.assertEqual("task_confirmed", store.candidates[0]["formation_signal"])
        self.assertIn(
            "owner_identity_unresolved",
            store.candidates[0]["promotion_blockers"],
        )
        self.assertIsNotNone(result["agent_task"])
        self.assertEqual("pending_human_confirmation", result["agent_task"]["status"])

    def test_authorized_agent_suggestion_keeps_candidate_until_formal_record_request_for_all_providers(self) -> None:
        for provider in [
            "openai", "deepseek", "modelarts", "bailian", "volcengine"
        ]:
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
                self.assertEqual("candidate", action["mode"])
                self.assertFalse(action["task_created"])
                self.assertEqual(0, len(store.tasks))
                self.assertEqual(
                    "awaiting_task_confirmation",
                    store.candidates[0]["track_state"],
                )
                self.assertIn(
                    "formal_task_record_not_requested",
                    store.candidates[0]["promotion_blockers"],
                )

                agent_task = result["agent_task"]
                self.assertIsNotNone(agent_task)
                self.assertEqual("pending_human_confirmation", agent_task["status"])
                self.assertFalse(agent_task["dispatch_ready"])
                self.assertIsNone(agent_task["source_task_id"])
                self.assertEqual(action["candidate_id"], agent_task["source_track_id"])
                self.assertEqual(provider, agent_task["source"])

    def test_autonomous_suggestion_can_form_confirmed_task_without_dispatching(self) -> None:
        store = self.store("auto_authorized")
        event = self.event(
            formation_signal="task_confirmed",
            reason_codes=[
                "authorized_decision",
                "agent_task_runnable",
                "group_autonomy_policy",
                "autonomous_suggestion",
            ],
        )
        event.task_description.owner = None
        message = self.message(
            "m-suggest",
            "竞品调研范围和交付都定了，周五下午五点前给一张表。",
        )
        store.add_message(message)

        result = store.merge_intent(
            message,
            IntentResult(
                is_task_related=True,
                message_role_in_task="decision",
                task_events=[event],
                gm_agent_decision=GmAgentDecision(
                    action="suggest_agent_task",
                    external_action="suggest_agent",
                    reason_codes=[
                        "authorized_decision",
                        "agent_task_runnable",
                        "group_autonomy_policy",
                        "autonomous_suggestion",
                    ],
                ),
            ),
            {"provider": "test", "model": "test"},
        )

        action = result["mergeActions"][0]
        self.assertEqual("committed", action["mode"])
        self.assertEqual(1, len(store.tasks))
        self.assertEqual(
            "authorized_durable_task_confirmation",
            action["promotion_trigger"],
        )
        self.assertEqual("pending_human_confirmation", result["agent_task"]["status"])
        self.assertEqual(action["task_id"], result["agent_task"]["source_task_id"])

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

        self.assertEqual("candidate", result["mergeActions"][0]["mode"])
        self.assertIn(
            "formal_task_record_not_requested",
            store.candidates[0]["promotion_blockers"],
        )
        self.assertEqual("pending_human_confirmation", result["agent_task"]["status"])

    def test_typed_cross_contract_confirmation_can_form_exact_candidate_without_regex(self) -> None:
        store = self.store("auto_authorized")
        event = self.event(
            formation_signal="task_confirmed",
            link_type="candidate",
            link_id="candidate-payment",
            reason_codes=["existing_candidate_match"],
        )
        candidate = {
            "id": "candidate-payment",
            "status": "pending",
            "event": event.model_dump(),
            "formation_signal": "task_proposed",
        }
        message = self.message("m1", "那份也建起来。")

        assessment = store._assess_candidate_promotion(
            candidate,
            message,
            event,
            GmAgentDecision(action="silence"),
            candidate_updated=True,
            authority_verified=True,
            cross_contract_confirmation_verified=True,
        )

        self.assertTrue(assessment["should_auto_promote"])
        self.assertEqual(
            [],
            assessment["candidate_fields"]["promotion_blockers"],
        )
        self.assertEqual(
            "typed_cross_contract_confirmation",
            assessment["candidate_fields"]["promotion_trigger"],
        )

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
        self.assertEqual(
            second["mergeActions"][0]["task_id"],
            second["agent_task"]["source_task_id"],
        )
        self.assertEqual(candidate_id, second["agent_task"]["source_track_id"])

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

    def test_agent_ready_deliverable_can_form_durable_task_without_magic_words(self) -> None:
        store = TaskStateStore(
            formation_policy="auto_authorized",
            group_members=[
                {
                    "name": "Alice",
                    "actor_type": "human",
                    "role": "decision_maker",
                    "decision_authority": True,
                },
                {
                    "name": "DataBriefAgent",
                    "actor_type": "agent",
                },
            ],
        )
        event = self.event(
            formation_signal="task_confirmed",
            reason_codes=[
                "explicit_task_request",
                "explicit_deliverable",
                "explicit_deadline",
                "authorized_decision",
                "explicit_task_confirmation",
                "agent_task_runnable",
                "group_autonomy_policy",
                "autonomous_safe_execution",
            ],
        )
        event.task_description.title = "增长周报与异常摘要"
        event.task_description.objective = "形成可用于晚间复盘的增长周报"
        event.task_description.deliverable = "一页增长周报"
        event.task_description.owner = None
        message = self.message(
            "m-weekly",
            "行，数据齐了再出，下午五点前给我，晚上的复盘直接用。",
        )
        store.add_message(message)

        result = store.merge_intent(
            message,
            IntentResult(
                is_task_related=True,
                message_role_in_task="decision",
                task_events=[event],
                gm_agent_decision=GmAgentDecision(
                    action="create_agent_task",
                    reason_codes=[
                        "agent_task_runnable",
                        "group_autonomy_policy",
                        "autonomous_safe_execution",
                    ],
                    confidence=0.95,
                ),
            ),
            {"provider": "test", "model": "test"},
        )

        self.assertEqual("committed", result["mergeActions"][0]["mode"])
        task = next(iter(store.tasks.values()))
        self.assertEqual("增长周报与异常摘要", task["title"])
        self.assertEqual(
            "autonomous_durable_deliverable",
            result["mergeActions"][0]["promotion_trigger"],
        )

    def test_transient_diagnostic_execution_does_not_create_formal_task(self) -> None:
        store = TaskStateStore(
            formation_policy="auto_authorized",
            group_members=[
                {
                    "name": "Alice",
                    "actor_type": "human",
                    "role": "decision_maker",
                    "decision_authority": True,
                },
                {"name": "PlatformSupportAgent", "actor_type": "agent"},
            ],
        )
        event = self.event(
            formation_signal="task_confirmed",
            reason_codes=[
                "explicit_task_request",
                "explicit_deliverable",
                "explicit_deadline",
                "authorized_decision",
                "explicit_task_confirmation",
                "agent_task_runnable",
                "group_autonomy_policy",
                "autonomous_safe_execution",
            ],
        )
        event.task_description.title = "排查 Agent 注册 403"
        event.task_description.objective = "定位测试租户权限配置问题"
        event.task_description.deliverable = "403 根因与修复步骤"
        event.task_description.owner = None
        message = self.message(
            "m-access",
            "今天下班前给结论，只看测试租户，request id 私下传。",
        )
        store.add_message(message)

        result = store.merge_intent(
            message,
            IntentResult(
                is_task_related=True,
                message_role_in_task="decision",
                task_events=[event],
                gm_agent_decision=GmAgentDecision(
                    action="create_agent_task",
                    reason_codes=[
                        "agent_task_runnable",
                        "group_autonomy_policy",
                        "autonomous_safe_execution",
                    ],
                    confidence=0.95,
                ),
            ),
            {"provider": "test", "model": "test"},
        )

        self.assertEqual("candidate", result["mergeActions"][0]["mode"])
        self.assertEqual({}, store.tasks)
        self.assertIn(
            "formal_task_record_not_requested",
            result["mergeActions"][0]["promotion_blockers"],
        )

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

        store._reconcile_post_merge_conflict_action(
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

    def test_authorized_scope_pivot_replaces_stale_candidate_semantics(self) -> None:
        message = self.message(
            "m2",
            "调整决定：不做外部 10% 灰度，改成内部员工试点。",
            author="交付负责人",
        )
        existing = TaskEvent(
            event_type="create",
            operation="propose_update",
            affected_fields=[
                "title", "objective", "deliverable", "owner", "scope",
            ],
            link_type="new_intent",
            formation_signal="task_proposed",
            task_description=StructuredTaskDescription(
                title="智能搜索外部灰度准入",
                objective="评估灰度到 10% 外部用户的发布准入",
                deliverable="外部灰度准入结论",
                owner="WritingAgent",
                scope=["智能搜索灰度到 10% 外部用户"],
            ),
            field_mutations=[FieldMutation(
                field="scope",
                operation="add",
                semantic_key="gray_scope",
                value_mode="additive",
                value="灰度到 10% 外部用户",
                evidence_message_ids=["m1"],
            )],
            evidence_message_ids=["m1"],
            confidence=0.9,
        ).model_dump()
        pivot = TaskEvent(
            event_type="update",
            operation="propose_update",
            affected_fields=["scope", "objective", "deliverable"],
            link_type="candidate",
            link_id="candidate-release",
            formation_signal="task_confirmed",
            task_description=StructuredTaskDescription(
                title="智能搜索内部试点准入",
                objective="验证内部员工试点是否可开",
                deliverable="内部试点开放准入结论",
                scope=["内部员工试点"],
            ),
            field_mutations=[FieldMutation(
                field="scope",
                operation="supersede",
                semantic_key="gray_scope",
                value_mode="exclusive",
                conflict_group="gray_scope_decision",
                value="内部员工试点",
                evidence_message_ids=[message.id],
            )],
            evidence_message_ids=[message.id],
            reason_codes=["authorized_decision", "explicit_constraint"],
            confidence=0.95,
        )

        merged = _merge_candidate_event(existing, pivot, message)
        description = merged["task_description"]

        self.assertEqual("验证内部员工试点是否可开", description["objective"])
        self.assertEqual("内部试点开放准入结论", description["deliverable"])
        self.assertIsNone(description["owner"])
        self.assertEqual(["内部员工试点"], description["scope"])

    def test_model_declared_authority_cannot_replace_candidate_scope(self) -> None:
        message = self.message(
            "m2",
            "我建议把告警阈值从 1% 改成 3%，范围也改成全部支付。",
            author="普通成员",
        )
        existing = TaskEvent(
            event_type="create",
            operation="propose_update",
            affected_fields=["title", "scope"],
            link_type="new_intent",
            formation_signal="task_proposed",
            task_description=StructuredTaskDescription(
                title="拒付告警",
                objective="建立拒付告警",
                scope=["大陆信用卡且失败率超过 1%"],
            ),
            field_mutations=[FieldMutation(
                field="scope",
                operation="add",
                semantic_key="alert.threshold",
                value_mode="exclusive",
                conflict_group="alert.threshold",
                value="失败率超过 1%",
                evidence_message_ids=["m1"],
            )],
            evidence_message_ids=["m1"],
            confidence=0.9,
        ).model_dump()
        proposal = TaskEvent(
            event_type="update",
            operation="propose_update",
            affected_fields=["scope"],
            link_type="candidate",
            link_id="candidate-alert",
            formation_signal="none",
            task_description=StructuredTaskDescription(
                title="拒付告警",
                scope=["全部支付且失败率超过 3%"],
            ),
            field_mutations=[FieldMutation(
                field="scope",
                operation="supersede",
                semantic_key="alert.threshold",
                value_mode="exclusive",
                conflict_group="alert.threshold",
                value="失败率超过 3%",
                evidence_message_ids=[message.id],
            )],
            evidence_message_ids=[message.id],
            reason_codes=["authorized_decision", "competing_values"],
            confidence=0.95,
        )

        merged = _merge_candidate_event(
            existing,
            proposal,
            message,
            authority_verified=False,
        )

        self.assertIn("失败率超过 1%", merged["task_description"]["scope"])
        self.assertIn("失败率超过 3%", merged["task_description"]["scope"])
        operations = [
            item["operation"]
            for item in merged["field_mutations"]
            if item.get("value") == "失败率超过 3%"
        ]
        self.assertEqual(["add"], operations)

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

    def test_scoped_security_lead_can_veto_candidate_without_global_formation_authority(self) -> None:
        store = TaskStateStore(
            formation_policy="auto_authorized",
            group_members=[
                {"name": "业务实习生-小齐", "role": "business_intern"},
                {"name": "安全负责人-老秦", "role": "security_lead"},
            ],
        )
        proposal_message = self.message(
            "m-proposal",
            "demo 通了，要不周五直接接生产？",
            author="业务实习生-小齐",
        )
        proposal = TaskEvent(
            event_type="create",
            operation="propose_update",
            affected_fields=["title", "deadline"],
            link_type="new_intent",
            formation_signal="task_proposed",
            task_description=StructuredTaskDescription(
                title="AI 服务直接接入生产",
                deadline="本周五",
            ),
            evidence_message_ids=[proposal_message.id],
            reason_codes=["explicit_task_request", "explicit_deadline", "proposal_only"],
            confidence=0.92,
        )
        self.merge(store, proposal_message, proposal)
        candidate_id = store.candidates[0]["id"]

        veto_message = self.message(
            "m-veto",
            "不行，生产上线不在本次授权里，只能隔离试点。",
            author="安全负责人-老秦",
        )
        veto = TaskEvent(
            event_type="cancel",
            operation="require_confirmation",
            affected_fields=["status"],
            link_type="candidate",
            link_id=candidate_id,
            formation_signal="task_rejected",
            task_description=StructuredTaskDescription(title="AI 服务直接接入生产"),
            evidence_message_ids=[veto_message.id],
            reason_codes=[
                "authorized_decision",
                "risk_or_blocker",
                "explicit_constraint",
            ],
            # Provider-side structural recovery may conservatively default
            # advisory confidence to 0.75. Exact-ID vetoes from a directory-
            # verified control owner must still be deterministic.
            confidence=0.75,
        )
        self.merge(store, veto_message, veto)

        self.assertTrue(store.candidates[0]["authority_verified"])
        self.assertEqual("ignored", store.candidates[0]["track_state"])
        self.assertEqual("task_rejected", store.candidates[0]["formation_signal"])

        # The same scoped role must not be treated as a general task-forming
        # decision maker for an unrelated durable work proposal.
        unrelated_message = self.message(
            "m-unrelated",
            "新建一项市场周报任务。",
            author="安全负责人-老秦",
        )
        unrelated = self.event(formation_signal="task_confirmed")
        unrelated.reason_codes = [
            "explicit_task_request",
            "explicit_deliverable",
            "explicit_task_confirmation",
        ]
        self.merge(store, unrelated_message, unrelated)
        self.assertFalse(store.candidates[-1]["authority_verified"])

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
        store.set_formation_context(group_members=[
            {
                "name": "Alice",
                "actor_type": "human",
                "role": "decision_maker",
                "decision_authority": True,
            },
            {
                "name": "DataOpsAgent",
                "actor_type": "agent",
                "skills": ["analysis"],
            },
        ])
        event = self.event(
            formation_signal="task_confirmed",
            reason_codes=[
                "explicit_task_request",
                "explicit_deliverable",
                "explicit_owner",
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
        confirm_message = self.message("m-confirm", "就按这版执行。", "web-ui")
        store.add_message(confirm_message)
        store.candidates[0]["message_id"] = confirm_message.id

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
        self.assertEqual("m-confirm", agent_task["message_id"])
        self.assertEqual("create_agent_task", confirmed["decision"]["action"])
        self.assertEqual(
            "authorize_planning",
            confirmed["decision"]["state_effect"],
        )
        self.assertEqual(
            "dispatch_agent",
            confirmed["decision"]["external_action"],
        )
        self.assertEqual("agent_only", confirmed["decision"]["target_scope"])
        self.assertFalse(confirmed["decision"]["should_speak"])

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

    def test_manual_candidate_confirmation_creates_missing_planning_envelope(
        self,
    ) -> None:
        store = self.store("assisted")
        store.set_formation_context(group_members=[
            {
                "name": "Alice",
                "actor_type": "human",
                "role": "decision_maker",
                "decision_authority": True,
            },
            {
                "name": "DataOpsAgent",
                "actor_type": "agent",
                "skills": ["analysis"],
            },
        ])
        event = self.event(
            formation_signal="task_confirmed",
            reason_codes=[
                "explicit_task_request",
                "explicit_deliverable",
                "explicit_deadline",
                "authorized_decision",
                "system_planning_requested",
                "agent_task_runnable",
            ],
        )
        event.task_description.owner = None
        message = self.message("m1", "今天完成灰度验收报告。")
        store.add_message(message)
        merged = store.merge_intent(
            message,
            IntentResult(
                is_task_related=True,
                message_role_in_task="decision",
                task_events=[event],
                gm_agent_decision=GmAgentDecision(action="silence"),
            ),
            {"provider": "test", "model": "test"},
        )
        candidate_id = merged["mergeActions"][0]["candidate_id"]
        store.agent_tasks.clear()

        confirmed = store.confirm_candidate(candidate_id, actor="web-ui")

        self.assertEqual(1, len(store.agent_tasks))
        agent_task = store.agent_tasks[0]
        self.assertEqual("ready_to_plan", agent_task["status"])
        self.assertTrue(agent_task["planning_ready"])
        self.assertEqual(confirmed["task"]["id"], agent_task["source_task_id"])
        self.assertEqual("create_agent_task", confirmed["decision"]["action"])
        self.assertEqual(
            "dispatch_agent",
            confirmed["decision"]["external_action"],
        )

    def test_manual_candidate_confirmation_cannot_plan_from_conflicted_track(
        self,
    ) -> None:
        store = self.store("assisted")
        store.set_formation_context(group_members=[
            {
                "name": "Alice",
                "actor_type": "human",
                "role": "decision_maker",
                "decision_authority": True,
            },
            {
                "name": "DataOpsAgent",
                "actor_type": "agent",
                "skills": ["analysis"],
            },
        ])
        event = self.event(
            formation_signal="task_confirmed",
            reason_codes=[
                "explicit_task_request",
                "explicit_deliverable",
                "explicit_deadline",
                "authorized_decision",
                "system_planning_requested",
                "agent_task_runnable",
            ],
        )
        event.task_description.owner = None
        message = self.message("m-conflicted", "今天完成灰度验收报告。")
        store.add_message(message)
        merged = store.merge_intent(
            message,
            IntentResult(
                is_task_related=True,
                message_role_in_task="decision",
                task_events=[event],
                gm_agent_decision=GmAgentDecision(action="silence"),
            ),
            {"provider": "test", "model": "test"},
        )
        candidate_id = merged["mergeActions"][0]["candidate_id"]
        candidate = store.candidates[0]
        candidate["has_unresolved_conflicts"] = True
        candidate["canonical_unresolved_conflict_keys"] = ["scalar:deadline"]
        candidate["execution_blocker"] = "unresolved_conflicts"
        store.agent_tasks.clear()

        confirmed = store.confirm_candidate(candidate_id, actor="web-ui")

        self.assertEqual(1, len(store.agent_tasks))
        self.assertEqual("planning_blocked", store.agent_tasks[0]["status"])
        self.assertFalse(store.agent_tasks[0]["planning_ready"])
        self.assertFalse(store.agent_tasks[0]["dispatch_ready"])
        self.assertTrue(store.agent_tasks[0]["blocked_by_conflict"])
        self.assertEqual("confirm_candidate", confirmed["decision"]["action"])
        self.assertEqual("commit_task", confirmed["decision"]["state_effect"])

    def test_manual_candidate_confirmation_keeps_human_owned_task_out_of_agent_queue(
        self,
    ) -> None:
        store = TaskStateStore(
            formation_policy="assisted",
            group_members=[
                {
                    "name": "负责人-韩",
                    "actor_type": "human",
                    "decision_authority": True,
                },
                {
                    "name": "运营-唐",
                    "actor_type": "human",
                },
            ],
        )
        event = self.event(
            formation_signal="task_confirmed",
            reason_codes=[
                "natural_execution_commitment",
                "explicit_deliverable",
                "explicit_owner",
                "explicit_deadline",
                "authorized_decision",
            ],
        )
        event.task_description.owner = "运营-唐"
        message = self.message(
            "m-human-owner",
            "唐来出，今天 17:00 前发许。",
            "负责人-韩",
        )
        store.add_message(message)
        merged = store.merge_intent(
            message,
            IntentResult(
                is_task_related=True,
                message_role_in_task="decision",
                task_events=[event],
                gm_agent_decision=GmAgentDecision(action="silence"),
            ),
            {"provider": "test", "model": "test"},
        )
        candidate_id = merged["mergeActions"][0]["candidate_id"]

        confirmed = store.confirm_candidate(candidate_id, actor="负责人-韩")

        self.assertEqual("运营-唐", confirmed["task"]["owner"])
        self.assertEqual([], store.agent_tasks)
        self.assertEqual("confirm_candidate", confirmed["decision"]["action"])
        self.assertEqual("commit_task", confirmed["decision"]["state_effect"])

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
                    "natural_execution_commitment",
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
        self.assertTrue(first_intent.should_gm_agent_speak)
        self.assertIn("已更新", first_intent.gm_agent_decision.message_draft)

        second["status"] = "awaiting_dispatch_authorization"
        candidate["revision"] = 3
        third = store._record_agent_task_if_ready(
            self.message("m-plan-3", "补充最终交付时限。"),
            first_intent,
            {"provider": "test", "model": "test"},
            [{"candidate_id": candidate["id"], "mode": "candidate"}],
        )

        self.assertEqual(1, len(store.agent_tasks))
        self.assertEqual(original_id, third["id"])
        self.assertEqual(3, third["source_track_revision"])
        self.assertEqual(2, third["refresh_count"])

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

    def test_system_planning_derives_capability_hint_when_model_omits_agent(self) -> None:
        store = TaskStateStore(
            formation_policy="auto_authorized",
            group_members=[
                {
                    "name": "Incident Lead",
                    "actor_type": "human",
                    "decision_authority": True,
                },
                {
                    "id": "agent-payment-analysis",
                    "displayName": "支付分析助手",
                    "actorType": "agent",
                    "roles": ["payment_data_analysis"],
                    "metadata": {
                        "capabilities": [{
                            "id": "payment_analysis",
                            "name": "支付异常分析",
                        }],
                    },
                },
            ],
        )
        event = TaskEvent(
            event_type="create",
            operation="propose_update",
            affected_fields=["title", "objective", "deliverable", "deadline"],
            link_type="new_intent",
            formation_signal="task_confirmed",
            task_description=StructuredTaskDescription(
                # Deliberately omit the catalog wording "支付异常分析" so
                # this test proves exact capability-ID routing rather than
                # the free-text fallback.
                title="成功率下降处置",
                objective="定位成功率下降原因",
                deliverable="处置包",
                deadline="2026-08-16T10:00:00+08:00",
            ),
            evidence_message_ids=["m-payment"],
            reason_codes=[
                "authorized_decision",
                "system_planning_requested",
                "natural_execution_commitment",
                "agent_task_runnable",
            ],
            confidence=0.95,
        )
        store.candidates.append({
            "id": "candidate-payment",
            "status": "pending",
            "revision": 1,
            "event": event.model_dump(),
            "required_capabilities": ["payment_analysis"],
            "spec_readiness_score": 100,
            "readiness_score": 100,
            "suggestion_ready": True,
            "missing_fields": [],
            "readiness_summary": "ready",
            "has_unresolved_conflicts": False,
        })
        intent = IntentResult(
            is_task_related=True,
            message_role_in_task="decision",
            task_events=[event],
            gm_agent_decision=GmAgentDecision(
                action="create_agent_task",
                target_scope="agent_only",
                reason_codes=[
                    "authorized_decision",
                    "system_planning_requested",
                    "natural_execution_commitment",
                    "agent_task_runnable",
                ],
                confidence=0.95,
            ),
        )

        agent_task = store._record_agent_task_if_ready(
            self.message(
                "m-payment",
                "支付成功率异常，按现有方案直接处理。",
                author="Incident Lead",
            ),
            intent,
            {"provider": "test", "model": "test"},
            [{"candidate_id": "candidate-payment", "mode": "candidate"}],
        )

        self.assertIsNotNone(agent_task)
        self.assertEqual("ready_to_plan", agent_task["status"])
        self.assertIsNone(agent_task["target_agent"])
        self.assertEqual("支付分析助手", agent_task["suggested_target_agent"])

    def test_system_planning_envelope_allows_human_accountability_owner(self) -> None:
        store = TaskStateStore(
            formation_policy="auto_authorized",
            group_members=[
                {
                    "id": "incident-lead",
                    "name": "Incident Lead",
                    "actor_type": "human",
                    "decision_authority": True,
                },
                {
                    "id": "release-owner",
                    "name": "Release Engineer",
                    "actor_type": "human",
                },
                {
                    "id": "incident-agent",
                    "name": "IncidentCoordinatorAgent",
                    "actor_type": "agent",
                },
            ],
        )
        event = self.event(
            formation_signal="task_confirmed",
            reason_codes=[
                "authorized_decision",
                "system_planning_requested",
                "system_planning_defaulted",
                "natural_execution_commitment",
                "agent_task_runnable",
            ],
        )
        event.task_description.owner = "Release Engineer"
        task_id = "task-payment-incident"
        store.tasks[task_id] = {
            "id": task_id,
            "title": event.task_title,
            "objective": event.task_description.objective,
            "deliverable": event.task_description.deliverable,
            "owner": "Release Engineer",
            "status": "active",
            "is_runnable": True,
            "dispatch_ready": True,
            "has_unresolved_conflicts": False,
            "readiness_score": 100,
            "missing_fields": [],
            "history": [{
                "message_id": "m-human-owner",
                "reason_codes": list(event.reason_codes),
            }],
        }
        event.link_type = "task"
        event.link_id = task_id
        intent = IntentResult(
            is_task_related=True,
            message_role_in_task="decision",
            task_events=[event],
            gm_agent_decision=GmAgentDecision(
                action="silence",
                reason_codes=["authorized_decision"],
            ),
        )

        agent_task = store._record_agent_task_if_ready(
            self.message(
                "m-human-owner",
                "按现有信息立即执行，不再等待复核。",
                author="Incident Lead",
            ),
            intent,
            {"provider": "test", "model": "test"},
            [{"task_id": task_id, "mode": "committed"}],
        )

        self.assertIsNotNone(agent_task)
        self.assertEqual("ready_to_plan", agent_task["status"])
        self.assertIsNone(agent_task["target_agent"])

    def test_committed_task_coalesces_with_matching_goal_agent_envelope(self) -> None:
        store = self.store("auto_authorized")
        event = self.event(
            formation_signal="task_confirmed",
            reason_codes=[
                "authorized_decision",
                "system_planning_requested",
                "natural_execution_commitment",
                "agent_task_runnable",
            ],
        )
        event.task_description.title = "支付事故原因排查与止损"
        event.task_description.objective = "定位支付事故原因并完成止损"
        event.task_description.deliverable = "支付事故处置包"
        event.task_description.deadline = "2026-07-31T09:45:00+08:00"
        event.task_description.owner = None
        event.evidence_message_ids = ["pay-009", "pay-010", "pay-016"]
        task_id = "task-payment-incident"
        store.tasks[task_id] = {
            "id": task_id,
            "title": event.task_title,
            "objective": event.task_description.objective,
            "deliverable": event.task_description.deliverable,
            "deadline": "2026-07-31T10:00:00+08:00",
            "owner": None,
            "status": "active",
            "is_runnable": True,
            "dispatch_ready": True,
            "readiness_score": 100,
            "missing_fields": [],
            "readiness_summary": "可执行",
            "reason_codes": list(event.reason_codes),
        }
        original_id = "agent-task-goal-payment"
        store.agent_tasks.append({
            "id": original_id,
            "created_at": "2026-07-13T00:00:00Z",
            "status": "awaiting_dispatch_authorization",
            "source_goal_id": "goal-payment-incident",
            "source_goal_revision": 4,
            "title": "checkout-pay 成功率事故排查",
            "objective": "排查 checkout-pay 成功率下降事故",
            "deliverable": "事故排查结果",
            "target_agent": None,
            "evidence_message_ids": [
                "pay-005", "pay-009", "pay-010", "pay-016"
            ],
            "planning": {"status": "planned", "plan_id": "old-plan"},
            "provenance_history": [],
        })
        self.assertTrue(_agent_task_work_identity_matches(
            store.agent_tasks[0],
            {
                "title": event.task_title,
                "objective": event.task_description.objective,
                "deliverable": event.task_description.deliverable,
                "target_agent": None,
                "evidence_message_ids": [
                    "pay-009", "pay-010", "pay-016", "pay-023"
                ],
            },
        ))
        message = self.message(
            "pay-023",
            "十点前给我支付事故影响证据、止损步骤和客户口径。",
        )
        intent = IntentResult(
            is_task_related=True,
            message_role_in_task="decision",
            task_events=[event],
            gm_agent_decision=GmAgentDecision(
                action="create_agent_task",
                target_scope="agent_only",
                reason="已授权系统规划",
                reason_codes=list(event.reason_codes),
                confidence=0.95,
            ),
        )

        result = store._record_agent_task_if_ready(
            message,
            intent,
            {"provider": "test", "model": "test"},
            [{"task_id": task_id, "mode": "committed"}],
        )

        self.assertEqual(1, len(store.agent_tasks))
        self.assertEqual(original_id, result["id"])
        self.assertEqual(task_id, result["source_task_id"])
        self.assertIsNone(result["source_goal_id"])
        self.assertEqual(
            ["goal-payment-incident"],
            result["absorbed_source_goal_ids"],
        )
        self.assertEqual("2026-07-31T10:00:00+08:00", result["deadline"])
        self.assertTrue(result["identity_coalesced"])
        self.assertEqual("old-plan", result["superseded_planning"]["plan_id"])
        self.assertNotIn("planning", result)

    def test_older_formal_task_snapshot_cannot_overwrite_newer_candidate_refresh(
        self,
    ) -> None:
        store = self.store("auto_authorized")
        old_message = self.message(
            "pay-023",
            "十点前形成完整事故处置包。",
        )
        new_message = self.message(
            "pay-026",
            "9:45 给客户更新，10 点交完整处置包，不再等开会。",
        )
        store.add_message(old_message)
        store.add_message(new_message)
        task_id = "task-payment-package"
        store.tasks[task_id] = {
            "id": task_id,
            "revision": 1,
            "title": "checkout-pay 事故处置包",
            "objective": "整合影响证据、止损步骤和客户口径",
            "deliverable": "完整事故处置包",
            "deadline": "2026-07-31T10:00:00+08:00",
            "scope": ["影响证据", "止损步骤", "客户口径"],
            "acceptance_criteria": ["可执行、可转发"],
            "constraints": [],
            "dependencies": [],
            "risks": [],
            "participants": [],
            "inputs": [],
            "execution_steps": [],
            "evidence_message_ids": [old_message.id],
            "status": "active",
            "is_runnable": True,
            "dispatch_ready": True,
            "readiness_score": 100,
            "missing_fields": [],
            "readiness_summary": "可执行",
            "reason_codes": [
                "authorized_decision",
                "system_planning_requested",
            ],
        }
        store.candidates.append({
            "id": "candidate-payment-package",
            "status": "pending",
            "target_task_id": task_id,
            "revision": 3,
        })
        store.agent_tasks.append({
            "id": "agent-task-payment-package",
            "revision": 2,
            "created_at": "2026-07-13T00:00:00Z",
            "status": "ready_to_plan",
            "source_track_id": "candidate-payment-package",
            "source_track_revision": 3,
            "source_task_id": None,
            "title": "checkout-pay 事故处置包",
            "objective": "整合影响证据、止损步骤和客户口径",
            "deliverable": "完整事故处置包",
            "deadline": "2026-07-31T10:00:00+08:00",
            "scope": [
                "影响证据",
                "止损步骤",
                "客户口径",
                "9:45 给客户更新",
            ],
            "acceptance_criteria": ["可执行、可转发", "不再等待开会"],
            "target_agent": None,
            "evidence_message_ids": [old_message.id, new_message.id],
            "refresh_message_id": new_message.id,
            "provenance_history": [{
                "record_action": "refreshed",
                "message_id": new_message.id,
            }],
        })
        event = TaskEvent(
            event_type="update",
            operation="commit_update",
            affected_fields=["scope"],
            link_type="task",
            link_id=task_id,
            formation_signal="none",
            task_description=StructuredTaskDescription(
                title="checkout-pay 事故处置包",
                scope=["影响证据", "止损步骤", "客户口径"],
            ),
            evidence_message_ids=[old_message.id],
            reason_codes=[
                "authorized_decision",
                "system_planning_requested",
                "natural_execution_commitment",
                "agent_task_runnable",
            ],
            confidence=0.95,
        )
        intent = IntentResult(
            is_task_related=True,
            message_role_in_task="decision",
            task_events=[event],
            gm_agent_decision=GmAgentDecision(
                action="create_agent_task",
                reason="已授权系统规划",
                reason_codes=list(event.reason_codes),
                confidence=0.95,
            ),
        )

        result = store._record_agent_task_if_ready(
            old_message,
            intent,
            {"provider": "test", "model": "test"},
            [{"task_id": task_id, "mode": "committed"}],
        )

        self.assertEqual(new_message.id, result["refresh_message_id"])
        self.assertIn(new_message.id, result["evidence_message_ids"])
        self.assertIn("9:45 给客户更新", result["scope"])
        self.assertEqual(2, result["revision"])
        self.assertEqual(
            "stale_snapshot_ignored",
            result["provenance_history"][-1]["record_action"],
        )

    def test_composite_candidate_coalesces_pre_dispatch_goal_envelope(self) -> None:
        store = self.store("auto_authorized")
        candidate_id = "candidate-payment-package"
        store.candidates.append({
            "id": candidate_id,
            "status": "pending",
            "has_unresolved_conflicts": False,
            "suggestion_ready": True,
            "spec_readiness_score": 100,
            "readiness_score": 100,
            "missing_fields": [],
            "readiness_summary": "可执行",
            "revision": 2,
        })
        original_id = "agent-task-incident-investigation"
        store.agent_tasks.append({
            "id": original_id,
            "created_at": "2026-07-13T00:00:00Z",
            "status": "awaiting_dispatch_authorization",
            "source_goal_id": "goal-payment-incident",
            "source_goal_revision": 3,
            "title": "checkout-pay 成功率异常下降排查",
            "objective": "排查 checkout-pay 成功率下降并评估影响",
            "deliverable": "事故排查结果",
            "target_agent": None,
            "evidence_message_ids": ["pay-005", "pay-006", "pay-007"],
            "planning": {"status": "planned", "plan_id": "investigation-plan"},
            "provenance_history": [],
        })
        event = self.event(
            formation_signal="task_confirmed",
            link_type="candidate",
            link_id=candidate_id,
            reason_codes=[
                "authorized_decision",
                "system_planning_requested",
                "natural_execution_commitment",
                "agent_task_runnable",
            ],
        )
        event.task_description.title = "checkout-pay 事故处置与客户同步包"
        event.task_description.objective = (
            "整合影响证据、变更对照、止损步骤、观察指标和客户口径"
        )
        event.task_description.deliverable = "事故处置与客户同步包"
        event.task_description.owner = None
        event.evidence_message_ids = [
            "pay-005", "pay-006", "pay-007", "pay-023",
        ]
        message = self.message(
            "pay-023",
            "十点前给我影响证据、变更对照、止损步骤、观察指标和客户口径。",
            author="Incident Lead",
        )
        intent = IntentResult(
            is_task_related=True,
            message_role_in_task="decision",
            task_events=[event],
            gm_agent_decision=GmAgentDecision(
                action="create_agent_task",
                target_scope="agent_only",
                reason="已授权系统规划完整事故处置包",
                reason_codes=list(event.reason_codes),
                confidence=0.95,
            ),
        )

        result = store._record_agent_task_if_ready(
            message,
            intent,
            {
                "provider": "test",
                "model": "test",
                "preferred_agent_task_id": original_id,
            },
            [{"candidate_id": candidate_id, "mode": "candidate"}],
        )

        self.assertEqual(1, len(store.agent_tasks))
        self.assertEqual(original_id, result["id"])
        self.assertEqual(candidate_id, result["source_track_id"])
        self.assertIsNone(result["source_goal_id"])
        self.assertEqual(
            ["goal-payment-incident"],
            result["absorbed_source_goal_ids"],
        )
        self.assertEqual(
            "investigation-plan",
            result["superseded_planning"]["plan_id"],
        )
        self.assertNotIn("planning", result)

    def test_restore_supersedes_duplicate_track_and_task_envelopes(self) -> None:
        store = self.store("auto_authorized")
        task_id = "task-golive-package"
        store.tasks[task_id] = {
            "id": task_id,
            "title": "上线包整合交付",
            "objective": "整合数据、SSO、安全、UAT 和切换回滚",
            "deliverable": "完整上线切换包",
            "status": "active",
            "reason_codes": ["authorized_decision", "system_planning_requested"],
        }
        store.candidates.append({
            "id": "candidate-golive",
            "status": "merged",
            "target_task_id": task_id,
            "merged_task_id": task_id,
        })
        common = {
            "status": "awaiting_dispatch_authorization",
            "title": "上线包整合交付",
            "objective": "整合数据、SSO、安全、UAT 和切换回滚",
            "deliverable": "完整上线切换包",
            "target_agent": None,
            "evidence_message_ids": ["golive_021", "golive_026"],
            "reason_codes": ["authorized_decision", "system_planning_requested"],
            "provenance_history": [],
        }
        store.agent_tasks.extend([
            {
                **common,
                "id": "agent-task-original",
                "created_at": "2026-08-01T14:17:00Z",
                "source_track_id": "candidate-golive",
                "source_task_id": None,
            },
            {
                **common,
                "id": "agent-task-duplicate",
                "created_at": "2026-08-01T14:23:00Z",
                "source_track_id": None,
                "source_task_id": task_id,
            },
        ])

        store._reconcile_agent_task_invariants()

        original, duplicate = store.agent_tasks
        self.assertEqual(task_id, original["source_task_id"])
        self.assertTrue(original["identity_coalesced"])
        self.assertEqual("superseded", duplicate["status"])
        self.assertEqual(original["id"], duplicate["superseded_by_agent_task_id"])
        self.assertEqual(
            1,
            len([
                item for item in store.agent_tasks
                if item["status"] != "superseded"
            ]),
        )

    def test_goal_task_identity_accepts_strong_title_with_one_bridge_message(
        self,
    ) -> None:
        self.assertTrue(_agent_task_work_identity_matches(
            {
                "title": "checkout-pay 成功率下降排查",
                "objective": "排查 checkout-pay 成功率下降",
                "deliverable": "排查结果",
                "evidence_message_ids": ["pay-008", "pay-009"],
            },
            {
                "title": "支付成功率下降事故排查",
                "objective": "定位支付成功率下降原因",
                "deliverable": "事故处置包",
                "evidence_message_ids": ["pay-008", "pay-017"],
            },
        ))

    def test_goal_task_identity_accepts_two_specific_facets_without_bridge_message(
        self,
    ) -> None:
        goal_envelope = {
            "source_goal_id": "goal-pricing",
            "title": "月底定价会缺三家竞品 AI 搜索收费方式，需做一份价盘分析",
            "objective": "收集三家竞品 AI 搜索收费方式",
            "deliverable": "价盘分析",
            "evidence_message_ids": ["rp-003"],
        }
        formal_task_envelope = {
            "source_task_id": "task-pricing",
            "title": "定价调研",
            "objective": "比较智能搜索免费额度、按量价格和超额计费",
            "deliverable": "两条定价建议",
            "evidence_message_ids": ["rp-008", "rp-010", "rp-011"],
        }

        self.assertTrue(_goal_envelope_semantically_matches_formal_task(
            goal_envelope,
            formal_task_envelope,
        ))
        self.assertFalse(_goal_envelope_semantically_matches_formal_task(
            goal_envelope,
            {
                "source_task_id": "task-pilot",
                "title": "智能搜索内部试点准入",
                "objective": "判断是否允许开启内部试点",
                "deliverable": "准入结论",
            },
        ))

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

        self.assertEqual("candidate", merge_result["mergeActions"][0]["mode"])
        self.assertEqual(0, len(store.tasks))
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

    def test_restore_rebinds_single_candidate_envelope_to_formal_task(self) -> None:
        store = self.store("auto_authorized")
        task_id = "task-release"
        store.tasks[task_id] = {
            "id": task_id,
            "revision": 4,
            "title": "Release readiness",
            "status": "active",
            "history": [],
        }
        store.candidates.append({
            "id": "candidate-release",
            "status": "pending",
            "track_state": "reopened_task_change",
            "target_task_id": task_id,
        })
        store.agent_tasks.append({
            "id": "agent-task-release",
            "source_track_id": "candidate-release",
            "source_task_id": None,
            "source_goal_id": "goal-old",
            "source_goal_revision": 2,
            "status": "awaiting_dispatch_authorization",
            "title": "Release readiness",
            "created_at": "2026-08-03T09:00:00Z",
            "reason_codes": [],
        })

        store._reconcile_agent_task_invariants()

        envelope = store.agent_tasks[0]
        self.assertEqual(task_id, envelope["source_task_id"])
        self.assertEqual(4, envelope["source_task_revision"])
        self.assertIsNone(envelope["source_goal_id"])
        self.assertIn(
            "rebound_candidate_envelope_to_formal_task",
            envelope["reason_codes"],
        )

    def test_authorized_confirmation_commits_reopened_task_change(self) -> None:
        store = self.store("auto_authorized")
        task_id = "task-summit-content"
        store.tasks[task_id] = {
            "id": task_id,
            "revision": 1,
            "title": "峰会行业洞察转化",
            "objective": "提炼行业洞察并转化为文章",
            "deliverable": "行业洞察文章",
            "status": "active",
            "participants": [],
            "scope": [],
            "inputs": [],
            "execution_steps": [],
            "acceptance_criteria": [],
            "constraints": [],
            "dependencies": [],
            "risks": [],
            "evidence_message_ids": ["m-old"],
        }
        pending_event = self.event(
            formation_signal="task_proposed",
            link_type="candidate",
            link_id="candidate-summit-content",
        )
        pending_event.task_kind = "document_generation"
        pending_event.task_description.title = "峰会行业洞察转化"
        pending_event.task_description.objective = "提炼行业洞察并转化为文章"
        pending_event.task_description.deliverable = "行业洞察文章"
        pending_event.task_description.owner = None
        store.candidates.append({
            "id": "candidate-summit-content",
            "work_intent_id": "work-intent-summit-content",
            "status": "pending",
            "target_task_id": task_id,
            "merged_task_id": task_id,
            "revision": 2,
            "event": pending_event.model_dump(),
            "history": [],
        })
        event = self.event(
            formation_signal="task_confirmed",
            link_type="candidate",
            link_id="candidate-summit-content",
            reason_codes=[
                "explicit_decision",
                "authorized_decision",
                "consensus_reached",
                "existing_candidate_match",
                "group_autonomy_policy",
                "agent_task_runnable",
                "system_planning_requested",
                "natural_execution_commitment",
                "autonomous_safe_execution",
            ],
        )
        event.task_kind = "document_generation"
        event.task_description.title = "峰会行业洞察转化"
        event.task_description.objective = "提炼行业洞察并转化为文章"
        event.task_description.deliverable = "三场峰会洞察文章与销售要点版"
        event.task_description.owner = None
        event.operation = "require_confirmation"
        message = self.message(
            "m-confirm-reopened",
            "下周二四点前收齐三场洞察文章和销售版，直接按这个推进。",
        )
        store.add_message(message)

        merged = store.merge_intent(
            message,
            IntentResult(
                is_task_related=True,
                message_role_in_task="decision",
                task_events=[event],
                gm_agent_decision=GmAgentDecision(
                    action="create_agent_task",
                    target_scope="agent_only",
                    reason_codes=list(event.reason_codes),
                    confidence=0.95,
                ),
            ),
            {"provider": "test", "model": "test"},
        )

        self.assertEqual("committed", merged["mergeActions"][0]["mode"])
        candidate = store.candidates[0]
        self.assertEqual("merged", candidate["status"])
        self.assertEqual(task_id, candidate["merged_task_id"])
        self.assertGreater(store.tasks[task_id]["revision"], 1)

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

    def test_intervention_suppression_defers_formal_task_agent_envelope(self) -> None:
        store = TaskStateStore(
            formation_policy="auto_authorized",
            group_members=[{
                "id": "agent-ops",
                "name": "FulfillmentOpsAgent",
                "actor_type": "agent",
            }],
        )
        task_id = "task-payment-package"
        store.tasks[task_id] = {
            "id": task_id,
            "title": "支付事故处置包",
            "objective": "形成事故处置包",
            "deliverable": "事故处置包",
            "owner": "FulfillmentOpsAgent",
            "status": "active",
            "dispatch_ready": True,
            "has_unresolved_conflicts": False,
            "history": [{
                "reason_codes": ["authorized_decision", "explicit_owner"],
            }],
        }
        self.assertTrue(store._task_qualifies_for_agent_envelope(store.tasks[task_id]))
        message = self.message("m-defer-dispatch", "十点前给我完整处置包。")
        intent = IntentResult(
            is_task_related=True,
            message_role_in_task="decision",
            task_events=[self.event(
                formation_signal="task_confirmed",
                link_type="task",
                link_id=task_id,
            )],
            gm_agent_decision=GmAgentDecision(action="silence"),
        )
        meta = {
            "intervention_policy": {
                "verdict": "suppress",
                "reason": "no_response_obligation",
                "suppressedAction": "create_agent_task",
            },
        }
        merge_actions = [{"task_id": task_id, "mode": "committed"}]

        store._apply_intervention_dispatch_state(
            message,
            intent,
            merge_actions,
            meta,
        )
        recorded = store._record_agent_task_if_ready(
            message,
            intent,
            meta,
            merge_actions,
        )

        self.assertIsNone(recorded)
        self.assertTrue(store.tasks[task_id]["agent_dispatch_deferred"])
        self.assertFalse(store._task_qualifies_for_agent_envelope(store.tasks[task_id]))
        self.assertEqual([], store._reconcile_agent_task_invariants())
        self.assertEqual([], store.agent_tasks)
        self.assertEqual(
            "suppressed_by_intervention_policy",
            meta["agent_task_record_action"],
        )

    def test_direct_dispatch_without_agent_or_plan_is_blocked(self) -> None:
        store = TaskStateStore(
            formation_policy="auto_authorized",
            group_members=[{
                "id": "agent-insight",
                "name": "洞察助手",
                "actor_type": "agent",
            }],
        )
        event = self.event(
            formation_signal="task_confirmed",
            reason_codes=[
                "explicit_task_request",
                "authorized_decision",
                "agent_handoff_requested",
                "agent_task_runnable",
            ],
        )
        event.task_description.owner = None
        message = self.message(
            "m-no-target",
            "请交给 Agent 执行，现在开始整理这份报告。",
        )
        intent = IntentResult(
            is_task_related=True,
            message_role_in_task="decision",
            task_events=[event],
            should_gm_agent_speak=False,
            gm_agent_decision=GmAgentDecision(
                action="create_agent_task",
                reason_codes=[
                    "authorized_decision",
                    "agent_handoff_requested",
                    "agent_task_runnable",
                ],
                confidence=0.95,
            ),
        )
        meta: dict = {}

        agent_task = store._record_agent_task_if_ready(
            message,
            intent,
            meta,
            [],
        )

        self.assertIsNone(agent_task)
        self.assertEqual("ask_clarification", intent.gm_agent_decision.action)
        self.assertTrue(intent.should_gm_agent_speak)
        self.assertEqual(
            "blocked_missing_execution_target",
            meta["agent_task_record_action"],
        )

    def test_chinese_agent_owner_resolves_through_group_directory(self) -> None:
        store = TaskStateStore(
            formation_policy="auto_authorized",
            group_members=[{
                "id": "agent-insight",
                "name": "洞察助手",
                "actor_type": "agent",
            }],
        )
        event = self.event(
            formation_signal="task_confirmed",
            reason_codes=[
                "explicit_task_request",
                "explicit_owner",
                "authorized_decision",
                "agent_handoff_requested",
                "agent_task_runnable",
            ],
        )
        event.task_description.owner = "洞察助手"
        message = self.message("m-cn-agent", "请洞察助手现在整理这份报告。")
        intent = IntentResult(
            is_task_related=True,
            message_role_in_task="decision",
            task_events=[event],
            gm_agent_decision=GmAgentDecision(
                action="create_agent_task",
                reason_codes=[
                    "explicit_owner",
                    "authorized_decision",
                    "agent_handoff_requested",
                    "agent_task_runnable",
                ],
                confidence=0.95,
            ),
        )

        agent_task = store._record_agent_task_if_ready(
            message,
            intent,
            {},
            [],
        )

        self.assertIsNotNone(agent_task)
        self.assertEqual("洞察助手", agent_task["target_agent"])
        self.assertEqual("ready_to_dispatch", agent_task["status"])
        self.assertTrue(agent_task["dispatch_ready"])

    def test_explicit_plan_core_can_run_without_optional_schedule_fields(self) -> None:
        readiness = _score_task_readiness({
            "title": "竞品价盘分析",
            "objective": "比较三家竞品的 AI 搜索收费方式",
            "deliverable": "竞品价盘对比和两条定价建议",
            "scope": ["免费额度", "按量价格", "超额计费"],
            "evidence_message_ids": ["m-plan", "m-confirm"],
            "status": "active",
            "has_unresolved_conflicts": False,
            "user_execution_plan": {
                "origin": "user",
                "mode": "user_guided",
                "preserve_topology": True,
                "subtasks": [
                    {
                        "id": "research",
                        "label": "收集公开价格",
                        "assigned_agent": "ResearchAgent",
                        "assignment_policy": "hard",
                        "deps": [],
                    },
                    {
                        "id": "analysis",
                        "label": "归一化价盘",
                        "assigned_agent": None,
                        "assignment_policy": "auto",
                        "deps": ["research"],
                    },
                    {
                        "id": "recommend",
                        "label": "形成定价建议",
                        "assigned_agent": None,
                        "assignment_policy": "auto",
                        "deps": ["analysis"],
                    },
                ],
            },
        })

        self.assertTrue(readiness["is_runnable"])
        self.assertIn("deadline", readiness["missing_fields"])
        self.assertIn("acceptance_criteria", readiness["missing_fields"])

    def test_reconcile_refreshes_stale_pending_envelope_for_runnable_task(self) -> None:
        store = TaskStateStore(group_members=[{
            "id": "agent-research",
            "name": "ResearchAgent",
            "actor_type": "agent",
        }])
        task_id = "task-pricing"
        store.tasks[task_id] = {
            "id": task_id,
            "title": "竞品价盘分析",
            "objective": "比较三家竞品收费方式",
            "deliverable": "价盘分析和两条建议",
            "scope": ["免费额度", "按量价格", "超额计费"],
            "evidence_message_ids": ["m-plan", "m-confirm"],
            "status": "active",
            "dispatch_ready": True,
            "has_unresolved_conflicts": False,
            "confidence": 0.95,
            "user_execution_plan": {
                "origin": "user",
                "mode": "user_guided",
                "preserve_topology": True,
                "subtasks": [{
                    "id": "research",
                    "label": "收集公开价格",
                    "assigned_agent": "ResearchAgent",
                    "assignment_source": "explicit_user",
                    "assignment_policy": "hard",
                    "deps": [],
                }],
            },
            "history": [{
                "event_type": "decision",
                "message_id": "m-confirm",
                "at": "2026-08-02T10:00:00+08:00",
                "reason_codes": [
                    "authorized_decision",
                    "explicit_execution_plan",
                ],
            }],
        }
        store.agent_tasks.append({
            "id": "agent-task-pricing",
            "source_task_id": task_id,
            "status": "pending_human_confirmation",
            "title": "竞品价盘分析",
            "evidence_message_ids": ["m-plan"],
            "created_at": "2026-08-02T09:00:00+08:00",
            "provenance_history": [],
        })

        reconciled = store._reconcile_agent_task_invariants()

        self.assertEqual(["agent-task-pricing"], reconciled)
        self.assertEqual(1, len(store.agent_tasks))
        self.assertEqual("ready_to_plan", store.agent_tasks[0]["status"])
        self.assertTrue(store.agent_tasks[0]["planning_ready"])
        self.assertEqual(task_id, store.agent_tasks[0]["source_task_id"])

    def test_ignored_task_projection_cannot_leave_orphan_agent_task(self) -> None:
        store = self.store("auto_authorized")
        event = self.event(formation_signal="task_confirmed")
        message = self.message("m-low-confidence", "按这个方案执行。")
        intent = IntentResult(
            is_task_related=True,
            message_role_in_task="decision",
            task_events=[event],
            gm_agent_decision=GmAgentDecision(
                action="create_agent_task",
                target_scope="agent_only",
                reason_codes=[
                    "authorized_decision",
                    "agent_handoff_requested",
                    "agent_task_runnable",
                ],
                confidence=0.9,
            ),
        )
        meta: dict = {}

        agent_task = store._record_agent_task_if_ready(
            message,
            intent,
            meta,
            [{"mode": "ignored", "reason": "low_confidence"}],
        )

        self.assertIsNone(agent_task)
        self.assertEqual([], store.agent_tasks)
        self.assertEqual("blocked_by_task_projection", meta["agent_task_record_action"])
        self.assertEqual("silence", intent.gm_agent_decision.action)

    def test_restore_normalization_does_not_authorize_or_resurrect_guided_suggestion(
        self,
    ) -> None:
        guided_plan = {
            "origin": "user",
            "mode": "user_guided",
            "preserve_topology": True,
            "subtasks": [{
                "id": "draft",
                "label": "准备初稿",
                "assigned_agent": "WritingAgent",
                "assignment_source": "explicit_user",
                "assignment_policy": "hard",
                "deps": [],
            }],
        }
        store = TaskStateStore()
        store.agent_tasks = [
            {
                "id": "suggestion",
                "status": "pending_human_confirmation",
                "effective_action": "suggest_agent_task",
                "planning_ready": False,
                "dispatch_ready": False,
                "user_execution_plan": guided_plan,
            },
            {
                "id": "cancelled",
                "status": "superseded",
                "effective_action": "suggest_agent_task",
                "planning_ready": False,
                "dispatch_ready": False,
                "user_execution_plan": guided_plan,
            },
        ]

        store._normalize_restored_guided_plans()

        self.assertEqual("pending_human_confirmation", store.agent_tasks[0]["status"])
        self.assertFalse(store.agent_tasks[0]["planning_ready"])
        self.assertEqual("superseded", store.agent_tasks[1]["status"])
        self.assertFalse(store.agent_tasks[1]["planning_ready"])

    def test_candidate_refresh_cannot_downgrade_authorized_execution_envelope(
        self,
    ) -> None:
        store = TaskStateStore()
        task_id = "task-pilot"
        candidate = {
            "id": "candidate-pilot",
            "status": "merged",
            "target_task_id": task_id,
            "revision": 3,
        }
        store.tasks[task_id] = {
            "id": task_id,
            "title": "内部试点准入",
            "status": "active",
            "is_runnable": True,
        }
        store.agent_tasks.append({
            "id": "agent-task-pilot",
            "source_track_id": candidate["id"],
            "source_task_id": task_id,
            "status": "ready_to_dispatch",
            "effective_action": "create_agent_task",
            "planning_ready": False,
            "dispatch_ready": True,
        })

        store._refresh_agent_tasks_for_candidate(
            candidate,
            self.message("m-confirm", "确认按内部试点方案执行。"),
        )

        self.assertEqual("ready_to_dispatch", store.agent_tasks[0]["status"])
        self.assertTrue(store.agent_tasks[0]["dispatch_ready"])

    def test_pending_candidate_revision_supersedes_authorized_stale_envelope(
        self,
    ) -> None:
        store = TaskStateStore()
        task_id = "task-campaign"
        candidate = {
            "id": "candidate-campaign",
            "status": "pending",
            "target_task_id": task_id,
            "revision": 3,
        }
        store.tasks[task_id] = {
            "id": task_id,
            "title": "快闪活动",
            "status": "active",
            "is_runnable": True,
            "dispatch_ready": True,
        }
        store.agent_tasks.append({
            "id": "agent-task-campaign",
            "source_track_id": candidate["id"],
            "source_track_revision": 2,
            "source_task_id": task_id,
            "status": "ready_to_plan",
            "effective_action": "create_agent_task",
            "planning_ready": True,
            "dispatch_ready": False,
        })

        store._refresh_agent_tasks_for_candidate(
            candidate,
            self.message("m-refine", "范围有更新，等待确认。"),
        )

        self.assertEqual("superseded", store.agent_tasks[0]["status"])
        self.assertFalse(store.agent_tasks[0]["planning_ready"])
        self.assertEqual(
            "source_track_revision_changed",
            store.agent_tasks[0]["superseded_reason"],
        )
        self.assertTrue(store.tasks[task_id]["agent_dispatch_deferred"])
        self.assertEqual(
            "pending_source_track_revision",
            store.tasks[task_id]["agent_dispatch_deferred_reason"],
        )

    def test_linked_update_cannot_reopen_a_different_cancelled_candidate(self) -> None:
        store = self.store("auto_authorized")
        message = self.message("m-final", "确认按价盘方案执行。")
        store.candidates = [
            {
                "id": "candidate-cancelled-notice",
                "status": "ignored",
                "group_id": message.group_id,
                "updated_at": "2026-08-02T09:00:00Z",
                "event": {
                    "link_id": "candidate-cancelled-notice",
                    "task_description": {"title": "已取消的客户通知"},
                    "evidence_message_ids": ["m-final"],
                },
            },
            {
                "id": "candidate-pricing",
                "status": "pending",
                "group_id": message.group_id,
                "updated_at": "2026-08-02T10:00:00Z",
                "event": {
                    "link_id": "candidate-pricing",
                    "task_description": {"title": "竞品价盘分析"},
                    "evidence_message_ids": ["m-final"],
                },
            },
        ]
        event = TaskEvent(
            event_type="decision",
            operation="propose_update",
            affected_fields=["status"],
            link_type="candidate",
            link_id="candidate-pricing",
            task_description=StructuredTaskDescription(title="竞品价盘分析"),
            evidence_message_ids=["m-final"],
            reason_codes=["authorized_decision"],
            confidence=0.95,
        )

        match = store._find_matching_candidate_match(
            message,
            event,
            allow_merged_ref_match=True,
        )

        self.assertIsNotNone(match)
        self.assertEqual("candidate-pricing", match["candidate"]["id"])
        self.assertEqual("ignored", store.candidates[0]["status"])

    def test_same_message_update_cannot_reopen_just_cancelled_candidate(self) -> None:
        store = self.store("auto_authorized")
        first_message = self.message(
            "m-notice-plan",
            "我准备八点半发全量通知。",
            author="客服-糖糖",
        )
        initial = TaskEvent(
            event_type="create",
            operation="propose_update",
            affected_fields=["title", "deliverable", "owner"],
            link_type="new_intent",
            formation_signal="task_proposed",
            task_description=StructuredTaskDescription(
                title="八点半全量通知",
                deliverable="全量发布通知",
                owner="客服-糖糖",
            ),
            evidence_message_ids=[first_message.id],
            reason_codes=["explicit_task_request", "explicit_deliverable"],
            confidence=0.9,
        )
        self.merge(store, first_message, initial)
        candidate_id = store.candidates[0]["id"]

        decision_message = self.message(
            "m-notice-cancel",
            "全量通知取消，只对受影响客户点对点解释。",
        )
        store.add_message(decision_message)
        cancel = TaskEvent(
            event_type="cancel",
            operation="require_confirmation",
            affected_fields=[],
            link_type="candidate",
            link_id=candidate_id,
            formation_signal="task_rejected",
            task_description=StructuredTaskDescription(title="八点半全量通知"),
            evidence_message_ids=[decision_message.id],
            reason_codes=["explicit_cancellation", "authorized_decision"],
            confidence=0.95,
        )
        replacement_detail = TaskEvent(
            event_type="update",
            operation="propose_update",
            affected_fields=["scope"],
            link_type="candidate",
            link_id=candidate_id,
            formation_signal="none",
            task_description=StructuredTaskDescription(
                scope=["只对受影响客户点对点解释"],
            ),
            evidence_message_ids=[decision_message.id],
            reason_codes=["authorized_decision"],
            confidence=0.9,
        )

        store.merge_intent(
            decision_message,
            IntentResult(
                is_task_related=True,
                message_role_in_task="cancel_task",
                task_events=[cancel, replacement_detail],
            ),
            {"provider": "test", "model": "test"},
        )

        candidate = store.candidates[0]
        self.assertEqual("ignored", candidate["status"])
        self.assertEqual("ignored", candidate["track_state"])
        self.assertNotIn("reopened_message_id", candidate)


if __name__ == "__main__":
    unittest.main()
