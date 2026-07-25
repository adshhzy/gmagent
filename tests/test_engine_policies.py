from __future__ import annotations

import unittest

from gmagent.engine import (
    _enforce_collaboration_action,
    _enforce_downstream_impact_action,
    _enforce_group_safety_action,
    _has_convergence_signal,
    _infer_target_agent,
    _is_explicit_agent_dispatch,
    _is_natural_task_execution_commitment,
    _message_defines_execution_topology,
    _normalize_agent_task_action,
    _normalize_result_consistency,
    _normalize_task_event_semantics,
    _reconcile_execution_plan_delta,
    _repair_authoritative_context_updates,
    _repair_implementation_change_links,
    _strip_repeated_event_content,
)
from gmagent.schema import (
    ChatMessage,
    ContextLink,
    GmAgentDecision,
    IntentResult,
    StructuredTaskDescription,
    TaskEvent,
    UserExecutionPlan,
)
from gmagent.state_merger import TaskStateStore, _new_task_record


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

    def test_capacity_statement_cannot_promote_silence_to_agent_task(self) -> None:
        message = self.message(
            "今天仓库额外只能处理 900 单，冷链订单不能转仓，普通件可以转到苏州仓。"
        )
        result = self.runnable_result()
        meta: dict = {}

        _normalize_agent_task_action(
            result,
            {"matched_signals": ["agent_handoff", "numeric_policy"]},
            message,
            meta,
        )

        self.assertEqual("silence", result.gm_agent_decision.action)
        self.assertEqual(["agent_handoff"], meta["ignored_prefilter_signals"])
        self.assertEqual("absent", meta["agent_handoff_evidence"])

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

    def test_authoritative_agent_chain_is_an_explicit_dispatch(self) -> None:
        self.assertTrue(_is_explicit_agent_dispatch(
            "客户说明由 WritingAgent 起草，再由 RiskAgent 审查，通过后发送。"
        ))

    def test_explicit_agent_steps_augment_existing_atomic_execution_plan(self) -> None:
        members = [
            {
                "id": "agent-data",
                "name": "DataAgent",
                "actor_type": "agent",
                "metadata": {
                    "capabilities": [{"id": "incident_analysis"}],
                },
            },
            {
                "id": "agent-writing",
                "name": "WritingAgent",
                "actor_type": "agent",
                "metadata": {
                    "capabilities": [{"id": "communication"}],
                },
            },
            {
                "id": "agent-risk",
                "name": "RiskAgent",
                "actor_type": "agent",
                "metadata": {
                    "capabilities": [{"id": "risk_review"}],
                },
            },
        ]
        store = TaskStateStore(group_members=members)
        store.candidates.append({
            "id": "candidate-incident",
            "event": {
                "task_description": {
                    "user_execution_plan": {
                        "origin": "user",
                        "mode": "user_guided",
                        "preserve_topology": True,
                        "subtasks": [{
                            "id": "impact_analysis",
                            "label": "影响分析",
                            "objective": "确认影响范围",
                            "deliverable": "影响报告",
                            "assigned_agent": "agent-data",
                            "assignment_source": "inferred_model",
                            "assignment_policy": "preferred",
                            "assignment_evidence_message_ids": [],
                            "deps": [],
                            "acceptance_criteria": [],
                            "required_capabilities": ["incident_analysis"],
                        }],
                    },
                },
            },
        })
        message = ChatMessage(
            id="m-plan-update",
            groupId="engine-policy-test",
            author="事故指挥官",
            text=(
                "客户说明由 WritingAgent 根据已确认事实起草，"
                "再由 RiskAgent 审查；审查通过才能发送。"
            ),
            timestamp="2026-07-23T10:00:00Z",
        )
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="update_task",
            task_events=[TaskEvent(
                event_type="split",
                operation="propose_update",
                affected_fields=["execution_steps"],
                link_type="candidate",
                link_id="candidate-incident",
                task_description=StructuredTaskDescription(
                    title="P0 事故处置",
                    execution_steps=[
                        "客户说明：WritingAgent起草→RiskAgent审查→审查通过后发送"
                    ],
                ),
                evidence_message_ids=[message.id],
                reason_codes=["existing_candidate_match"],
                confidence=0.96,
            )],
        )
        meta: dict = {}

        _reconcile_execution_plan_delta(result, message, store, members, meta)

        plan = result.task_events[0].task_description.user_execution_plan
        self.assertIsNotNone(plan)
        subtasks = plan.subtasks
        self.assertEqual(
            ["impact_analysis", "writing_task", "risk_task"],
            [item.id for item in subtasks],
        )
        self.assertEqual([], subtasks[1].deps)
        self.assertEqual(["writing_task"], subtasks[2].deps)
        self.assertEqual("agent-writing", subtasks[1].assigned_agent)
        self.assertEqual("agent-risk", subtasks[2].assigned_agent)
        self.assertEqual("hard", subtasks[1].assignment_policy)
        self.assertIn("execution_plan", result.task_events[0].affected_fields)
        self.assertIn(
            "execution_plan_augmented_from_explicit_agent_steps:2",
            meta["semantic_normalizations"],
        )

    def test_unstated_cross_branch_dependency_is_removed_from_revised_plan(self) -> None:
        members = [
            {
                "id": "agent-coordinator",
                "name": "CoordinatorAgent",
                "actor_type": "agent",
            },
            {
                "id": "agent-writing",
                "name": "WritingAgent",
                "actor_type": "agent",
            },
            {
                "id": "agent-risk",
                "name": "RiskAgent",
                "actor_type": "agent",
            },
        ]
        base_plan = {
            "origin": "user",
            "mode": "user_guided",
            "preserve_topology": True,
            "subtasks": [{
                "id": "recovery_conclusion",
                "label": "给出恢复结论",
                "objective": "给出恢复结论",
                "deliverable": "恢复结论",
                "assigned_agent": "agent-coordinator",
                "assignment_source": "inferred_model",
                "assignment_policy": "preferred",
                "assignment_evidence_message_ids": [],
                "deps": [],
                "acceptance_criteria": [],
                "required_capabilities": [],
            }],
        }
        store = TaskStateStore(group_members=members)
        store.candidates.append({
            "id": "candidate-incident",
            "event": {"task_description": {"user_execution_plan": base_plan}},
        })
        revised_plan = UserExecutionPlan.model_validate({
            **base_plan,
            "subtasks": [
                *base_plan["subtasks"],
                {
                    "id": "writing",
                    "label": "起草客户说明",
                    "objective": "起草客户说明",
                    "deliverable": "客户说明",
                    "assigned_agent": "agent-writing",
                    "assignment_source": "explicit_user",
                    "assignment_policy": "hard",
                    "assignment_evidence_message_ids": ["m-plan-update"],
                    "deps": ["recovery_conclusion"],
                    "acceptance_criteria": [],
                    "required_capabilities": [],
                },
                {
                    "id": "risk_review",
                    "label": "审查客户说明",
                    "objective": "审查客户说明",
                    "deliverable": "审查结论",
                    "assigned_agent": "agent-risk",
                    "assignment_source": "explicit_user",
                    "assignment_policy": "hard",
                    "assignment_evidence_message_ids": ["m-plan-update"],
                    "deps": ["writing"],
                    "acceptance_criteria": [],
                    "required_capabilities": [],
                },
            ],
        })
        message = ChatMessage(
            id="m-plan-update",
            groupId="engine-policy-test",
            author="事故指挥官",
            text="客户说明由 WritingAgent 根据已确认事实起草，再由 RiskAgent 审查。",
            timestamp="2026-07-23T10:00:00Z",
        )
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="update_task",
            task_events=[TaskEvent(
                event_type="split",
                operation="propose_update",
                affected_fields=["execution_plan"],
                link_type="candidate",
                link_id="candidate-incident",
                task_description=StructuredTaskDescription(
                    title="P0 事故处置",
                    user_execution_plan=revised_plan,
                ),
                evidence_message_ids=[message.id],
                reason_codes=["existing_candidate_match"],
                confidence=0.96,
            )],
        )
        meta: dict = {}

        _reconcile_execution_plan_delta(result, message, store, members, meta)

        subtasks = result.task_events[0].task_description.user_execution_plan.subtasks
        self.assertEqual([], subtasks[1].deps)
        self.assertEqual(["writing"], subtasks[2].deps)
        self.assertIn(
            "unsupported_cross_branch_dependencies_removed:writing<-recovery_conclusion",
            meta["semantic_normalizations"],
        )

    def test_partial_revised_plan_restores_omitted_existing_nodes(self) -> None:
        members = [
            {
                "id": "agent-data",
                "name": "DataAgent",
                "actor_type": "agent",
            },
            {
                "id": "agent-writing",
                "name": "WritingAgent",
                "actor_type": "agent",
            },
            {
                "id": "agent-risk",
                "name": "RiskAgent",
                "actor_type": "agent",
            },
        ]
        base_plan = {
            "origin": "user",
            "mode": "user_guided",
            "preserve_topology": True,
            "subtasks": [{
                "id": "impact_analysis",
                "label": "影响分析",
                "objective": "确认影响范围",
                "deliverable": "影响报告",
                "assigned_agent": "agent-data",
                "assignment_source": "inferred_model",
                "assignment_policy": "preferred",
                "assignment_evidence_message_ids": [],
                "deps": [],
                "acceptance_criteria": [],
                "required_capabilities": [],
            }],
        }
        store = TaskStateStore(group_members=members)
        store.candidates.append({
            "id": "candidate-incident",
            "event": {"task_description": {"user_execution_plan": base_plan}},
        })
        partial_plan = UserExecutionPlan.model_validate({
            "origin": "user",
            "mode": "user_defined",
            "preserve_topology": True,
            "subtasks": [
                {
                    "id": "writing",
                    "label": "起草客户说明",
                    "assigned_agent": "agent-writing",
                    "assignment_source": "explicit_user",
                    "assignment_policy": "hard",
                    "assignment_evidence_message_ids": ["m-plan-update"],
                    "deps": [],
                },
                {
                    "id": "risk_review",
                    "label": "审查客户说明",
                    "assigned_agent": "agent-risk",
                    "assignment_source": "explicit_user",
                    "assignment_policy": "hard",
                    "assignment_evidence_message_ids": ["m-plan-update"],
                    "deps": ["writing"],
                },
            ],
        })
        message = ChatMessage(
            id="m-plan-update",
            groupId="engine-policy-test",
            author="事故指挥官",
            text="客户说明由 WritingAgent 起草，再由 RiskAgent 审查。",
            timestamp="2026-07-23T10:00:00Z",
        )
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="update_task",
            task_events=[TaskEvent(
                event_type="split",
                operation="propose_update",
                affected_fields=["execution_plan"],
                link_type="candidate",
                link_id="candidate-incident",
                task_description=StructuredTaskDescription(
                    title="P0 事故处置",
                    user_execution_plan=partial_plan,
                ),
                evidence_message_ids=[message.id],
                reason_codes=["existing_candidate_match"],
                confidence=0.96,
            )],
        )
        meta: dict = {}

        _reconcile_execution_plan_delta(result, message, store, members, meta)

        plan = result.task_events[0].task_description.user_execution_plan
        self.assertEqual(
            ["impact_analysis", "writing", "risk_review"],
            [item.id for item in plan.subtasks],
        )
        self.assertEqual("user_guided", plan.mode)
        self.assertIn(
            "omitted_base_execution_plan_nodes_restored:impact_analysis",
            meta["semantic_normalizations"],
        )

    def test_system_planning_request_drops_model_invented_user_plan(self) -> None:
        message = ChatMessage(
            id="m-plan",
            groupId="engine-policy-test",
            author="项目负责人",
            authorId="user-owner",
            text="请系统根据群里 Agent 的能力合理拆解并分配。",
            timestamp="2026-07-23T10:00:00+08:00",
        )
        plan = UserExecutionPlan.model_validate({
            "origin": "user",
            "mode": "user_defined",
            "preserve_topology": True,
            "subtasks": [{
                "id": "canary_validation",
                "label": "Canary 验证",
                "objective": "验证迁移结果",
                "deliverable": "验证报告",
                "assigned_agent": "agent-migration",
                "deps": [],
                "acceptance_criteria": [],
                "required_capabilities": [
                    "migration",
                    "migration_validation",
                ],
            }],
        })
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="add_constraint",
            task_events=[TaskEvent(
                event_type="split",
                operation="commit_update",
                affected_fields=["execution_plan"],
                link_type="task",
                link_id="task-migration",
                task_description=StructuredTaskDescription(
                    title="迁移任务",
                    user_execution_plan=plan,
                ),
                evidence_message_ids=["m-plan"],
                reason_codes=[
                    "explicit_execution_plan",
                    "explicit_owner",
                    "authorized_decision",
                ],
                confidence=0.95,
            )],
            gm_agent_decision=GmAgentDecision(
                action="silence",
                reason_codes=[],
            ),
        )
        meta: dict = {}
        members = [
            {
                "id": "user-owner",
                "name": "项目负责人",
                "actor_type": "human",
                "decision_authority": True,
            },
            {
                "id": "agent-migration",
                "name": "MigrationAgent",
                "actor_type": "agent",
            },
        ]

        _normalize_task_event_semantics(result, message, meta, members)

        normalized_plan = result.task_events[0].task_description.user_execution_plan
        self.assertIsNone(normalized_plan)
        self.assertIsNone(result.task_events[0].task_description.owner)
        self.assertNotIn(
            "execution_plan",
            result.task_events[0].affected_fields,
        )
        self.assertNotIn(
            "explicit_owner",
            result.task_events[0].reason_codes,
        )
        self.assertNotIn(
            "explicit_execution_plan",
            result.task_events[0].reason_codes,
        )
        self.assertIn(
            "system_planning_requested",
            result.task_events[0].reason_codes,
        )
        self.assertIn(
            "system_planning_delegation_verified",
            meta["semantic_normalizations"],
        )

    def test_authorized_system_planning_dispatch_does_not_infer_single_agent(self) -> None:
        message = ChatMessage(
            id="m-system-plan",
            groupId="engine-policy-test",
            author="增长负责人",
            authorId="user-growth-owner",
            text=(
                "请 GM Agent 现在创建任务，自主确定子任务、并行关系和依赖，"
                "根据群内能力完成分配；我不指定 Agent，也不提供任务图。"
            ),
            timestamp="2026-07-23T10:00:00+08:00",
        )
        result = self.runnable_result()
        result.task_events[0].task_description.owner = "DataOpsAgent"
        result.task_events[0].task_description.user_execution_plan = (
            UserExecutionPlan.model_validate({
                "origin": "user",
                "mode": "user_guided",
                "preserve_topology": True,
                "subtasks": [{
                    "id": "invented_analysis",
                    "label": "模型擅自生成的分析节点",
                    "assigned_agent": "agent-data",
                    "deps": [],
                }],
            })
        )
        result.task_events[0].affected_fields.extend([
            "execution_plan",
            "owner",
        ])
        result.gm_agent_decision.action = "create_agent_task"
        members = [
            {
                "id": "user-growth-owner",
                "name": "增长负责人",
                "actor_type": "human",
                "decision_authority": True,
            },
            {
                "id": "agent-data",
                "name": "DataOpsAgent",
                "actor_type": "agent",
                "metadata": {
                    "capabilities": [{"id": "data_analysis"}],
                },
            },
        ]
        meta: dict = {}

        _normalize_task_event_semantics(result, message, meta, members)
        _normalize_agent_task_action(
            result,
            {"matched_signals": ["mention", "agent_handoff"]},
            message,
            meta,
            group_members=members,
        )

        event = result.task_events[0]
        self.assertEqual("create_agent_task", result.gm_agent_decision.action)
        self.assertEqual(
            "authorized_system_planning_request_dispatched",
            meta["decision_override"],
        )
        self.assertIsNone(event.task_description.user_execution_plan)
        self.assertIsNone(event.task_description.owner)
        self.assertNotIn("execution_plan", event.affected_fields)
        self.assertNotIn("owner", event.affected_fields)
        self.assertIn("system_planning_requested", event.reason_codes)
        self.assertIn(
            "system_planning_requested",
            result.gm_agent_decision.reason_codes,
        )

    def test_authorized_natural_commitment_defaults_to_system_planning(self) -> None:
        message = ChatMessage(
            id="m-natural-plan",
            groupId="engine-policy-test",
            author="增长负责人",
            authorId="user-growth-owner",
            text=(
                "目标和边界都定了。明天 15:00 前给我一份可落地的"
                "诊断与优化包，按这个推进。"
            ),
            timestamp="2026-07-23T10:00:00+08:00",
        )
        result = self.runnable_result()
        event = result.task_events[0]
        event.task_description.owner = None
        event.affected_fields = [
            field for field in event.affected_fields if field != "owner"
        ]
        members = [
            {
                "id": "user-growth-owner",
                "name": "增长负责人",
                "actor_type": "human",
                "decision_authority": True,
            },
            {
                "id": "agent-data",
                "name": "DataOpsAgent",
                "actor_type": "agent",
                "metadata": {
                    "capabilities": [{"id": "data_analysis"}],
                },
            },
        ]
        meta: dict = {}

        _normalize_agent_task_action(
            result,
            {"matched_signals": ["deadline"]},
            message,
            meta,
            group_members=members,
        )

        self.assertEqual("create_agent_task", result.gm_agent_decision.action)
        self.assertFalse(result.should_gm_agent_speak)
        self.assertIsNone(event.task_description.owner)
        self.assertIsNone(event.task_description.user_execution_plan)
        self.assertEqual("task_confirmed", event.formation_signal)
        self.assertIn("system_planning_requested", event.reason_codes)
        self.assertIn("system_planning_defaulted", event.reason_codes)
        self.assertIn("natural_execution_commitment", event.reason_codes)
        self.assertEqual(
            "authorized_natural_commitment_defaulted_to_system_planning",
            meta["decision_override"],
        )

    def test_model_inferred_agent_owner_is_not_persisted_as_user_fact(self) -> None:
        message = ChatMessage(
            id="m-inferred-owner",
            groupId="engine-policy-test",
            author="增长负责人",
            authorId="user-growth-owner",
            text="今天 18:00 前给我一份订单恢复包，包含数据分析和客户通知。",
            timestamp="2026-07-23T10:00:00+08:00",
        )
        result = self.runnable_result()
        result.task_events[0].task_description.owner = "DataOpsAgent"
        result.task_events[0].reason_codes.append("explicit_owner")
        meta: dict = {}
        members = [
            {
                "id": "user-growth-owner",
                "name": "增长负责人",
                "actor_type": "human",
                "decision_authority": True,
            },
            {
                "id": "agent-data",
                "name": "DataOpsAgent",
                "actor_type": "agent",
            },
        ]

        _normalize_task_event_semantics(result, message, meta, members)

        event = result.task_events[0]
        self.assertIsNone(event.task_description.owner)
        self.assertNotIn("owner", event.affected_fields)
        self.assertNotIn("explicit_owner", event.reason_codes)
        self.assertIn(
            "unsupported_inferred_agent_owner_removed",
            meta["semantic_normalizations"],
        )

    def test_non_authority_natural_commitment_cannot_dispatch(self) -> None:
        message = ChatMessage(
            id="m-natural-observer",
            groupId="engine-policy-test",
            author="Observer",
            authorId="user-observer",
            text="范围都定了，明天 15:00 前给我结果，按这个推进。",
            timestamp="2026-07-23T10:00:00+08:00",
        )
        result = self.runnable_result()
        result.task_events[0].task_description.owner = None
        result.gm_agent_decision.action = "create_agent_task"
        members = [
            {
                "id": "user-observer",
                "name": "Observer",
                "actor_type": "human",
                "decision_authority": False,
            },
            {
                "id": "agent-data",
                "name": "DataOpsAgent",
                "actor_type": "agent",
            },
        ]
        meta: dict = {}

        _normalize_agent_task_action(
            result,
            {"matched_signals": ["deadline"]},
            message,
            meta,
            group_members=members,
        )

        self.assertNotEqual("create_agent_task", result.gm_agent_decision.action)
        self.assertNotIn(
            "system_planning_defaulted",
            result.gm_agent_decision.reason_codes,
        )
        self.assertNotIn(
            "system_planning_defaulted",
            result.task_events[0].reason_codes,
        )

    def test_natural_commitment_recovers_single_complete_candidate_when_llm_omits_event(
        self,
    ) -> None:
        message = ChatMessage(
            id="m-natural-recovery",
            groupId="engine-policy-test",
            author="增长负责人",
            authorId="user-growth-owner",
            text=(
                "范围都定了，明天 15:00 前给我 Reconciliation report，"
                "按这个推进。"
            ),
            timestamp="2026-07-23T10:00:00+08:00",
        )
        candidate_event = self.runnable_result().task_events[0]
        candidate_event.link_type = "new_intent"
        candidate_event.link_id = None
        candidate_event.task_description.owner = None
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="decision",
            task_events=[],
            gm_agent_decision=GmAgentDecision(
                action="silence",
                reason_codes=[],
            ),
        )
        members = [
            {
                "id": "user-growth-owner",
                "name": "增长负责人",
                "actor_type": "human",
                "decision_authority": True,
            },
            {
                "id": "agent-data",
                "name": "DataOpsAgent",
                "actor_type": "agent",
            },
        ]
        meta: dict = {}

        _normalize_agent_task_action(
            result,
            {"matched_signals": ["deadline"]},
            message,
            meta,
            candidate_context=[{
                "id": "candidate-reconciliation",
                "status": "pending",
                "event": candidate_event.model_dump(),
            }],
            group_members=members,
        )

        self.assertEqual(1, len(result.task_events))
        self.assertEqual(
            "candidate-reconciliation",
            result.task_events[0].link_id,
        )
        self.assertEqual("create_agent_task", result.gm_agent_decision.action)
        self.assertIn(
            "natural_commitment_event_restored_from_single_runnable_candidate",
            meta["semantic_normalizations"],
        )

    def test_natural_commitment_repairs_legacy_inferred_candidate_owner(self) -> None:
        message = ChatMessage(
            id="m-natural-legacy-owner",
            groupId="engine-policy-test",
            author="增长负责人",
            authorId="user-growth-owner",
            text=(
                "范围都定了，明天 15:00 前给我 Reconciliation report，"
                "按这个推进。"
            ),
            timestamp="2026-07-23T10:00:00+08:00",
        )
        candidate_event = self.runnable_result().task_events[0]
        candidate_event.link_type = "new_intent"
        candidate_event.link_id = None
        candidate_event.task_description.owner = "DataOpsAgent"
        candidate_event.reason_codes = [
            *candidate_event.reason_codes,
            "explicit_owner",
        ]
        candidate = {
            "id": "candidate-legacy-inferred-owner",
            "status": "pending",
            "message_id": "m-candidate-source",
            "event": candidate_event.model_dump(),
        }
        store = TaskStateStore()
        store.messages.append({
            "id": "m-candidate-source",
            "groupId": "engine-policy-test",
            "author": "运营",
            "text": "订单数据和验收条件已经补充完整。",
            "timestamp": "2026-07-23T09:00:00+08:00",
        })
        store.candidates.append(candidate)
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="decision",
            task_events=[],
            gm_agent_decision=GmAgentDecision(action="silence", reason_codes=[]),
        )
        members = [
            {
                "id": "user-growth-owner",
                "name": "增长负责人",
                "actor_type": "human",
                "decision_authority": True,
            },
            {
                "id": "agent-data",
                "name": "DataOpsAgent",
                "actor_type": "agent",
            },
        ]
        meta: dict = {}

        _normalize_agent_task_action(
            result,
            {"matched_signals": ["deadline"]},
            message,
            meta,
            candidate_context=store.candidates,
            state_store=store,
            group_members=members,
        )

        self.assertEqual("create_agent_task", result.gm_agent_decision.action)
        self.assertIsNone(result.task_events[0].task_description.owner)
        self.assertIn(
            "system_planning_defaulted",
            result.task_events[0].reason_codes,
        )

    def test_natural_commitment_does_not_guess_between_multiple_candidates(
        self,
    ) -> None:
        message = ChatMessage(
            id="m-natural-ambiguous",
            groupId="engine-policy-test",
            author="增长负责人",
            authorId="user-growth-owner",
            text="明天 15:00 前给我 Reconciliation report，按这个推进。",
            timestamp="2026-07-23T10:00:00+08:00",
        )
        candidate_event = self.runnable_result().task_events[0]
        candidate_event.link_type = "new_intent"
        candidate_event.link_id = None
        candidate_event.task_description.owner = None
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="decision",
            task_events=[],
        )
        members = [
            {
                "id": "user-growth-owner",
                "name": "增长负责人",
                "actor_type": "human",
                "decision_authority": True,
            },
            {
                "id": "agent-data",
                "name": "DataOpsAgent",
                "actor_type": "agent",
            },
        ]
        candidates = [
            {
                "id": candidate_id,
                "status": "pending",
                "event": candidate_event.model_dump(),
            }
            for candidate_id in ("candidate-a", "candidate-b")
        ]

        _normalize_agent_task_action(
            result,
            {"matched_signals": ["deadline"]},
            message,
            {},
            candidate_context=candidates,
            group_members=members,
        )

        self.assertEqual([], result.task_events)
        self.assertNotEqual("create_agent_task", result.gm_agent_decision.action)

    def test_explicit_agent_owner_overrides_natural_system_default(self) -> None:
        message = ChatMessage(
            id="m-natural-owner",
            groupId="engine-policy-test",
            author="增长负责人",
            authorId="user-growth-owner",
            text="范围都定了，按这个推进，由 DataOpsAgent 负责执行。",
            timestamp="2026-07-23T10:00:00+08:00",
        )
        result = self.runnable_result()
        members = [
            {
                "id": "user-growth-owner",
                "name": "增长负责人",
                "actor_type": "human",
                "decision_authority": True,
            },
            {
                "id": "agent-data",
                "name": "DataOpsAgent",
                "actor_type": "agent",
            },
        ]
        meta: dict = {}

        _normalize_agent_task_action(
            result,
            {"matched_signals": ["agent_handoff"]},
            message,
            meta,
            group_members=members,
        )

        self.assertEqual("create_agent_task", result.gm_agent_decision.action)
        self.assertEqual("DataOpsAgent", result.task_events[0].owner)
        self.assertNotIn(
            "system_planning_defaulted",
            result.gm_agent_decision.reason_codes,
        )

    def test_user_supplied_topology_overrides_natural_system_default(self) -> None:
        message = ChatMessage(
            id="m-natural-topology",
            groupId="engine-policy-test",
            author="增长负责人",
            authorId="user-growth-owner",
            text=(
                "先完成漏斗诊断，再形成实验方案，评审通过后上线。"
                "按这个推进，明天 15:00 前给我优化包。"
            ),
            timestamp="2026-07-23T10:00:00+08:00",
        )
        result = self.runnable_result()
        result.task_events[0].task_description.owner = None
        result.task_events[0].task_description.user_execution_plan = (
            UserExecutionPlan.model_validate({
                "origin": "user",
                "mode": "user_guided",
                "preserve_topology": True,
                "subtasks": [
                    {
                        "id": "diagnosis",
                        "label": "漏斗诊断",
                        "deps": [],
                    },
                    {
                        "id": "experiment",
                        "label": "实验方案",
                        "deps": ["diagnosis"],
                    },
                    {
                        "id": "launch",
                        "label": "评审后上线",
                        "deps": ["experiment"],
                    },
                ],
            })
        )
        members = [
            {
                "id": "user-growth-owner",
                "name": "增长负责人",
                "actor_type": "human",
                "decision_authority": True,
            },
            {
                "id": "agent-data",
                "name": "DataOpsAgent",
                "actor_type": "agent",
            },
        ]
        meta: dict = {}

        _normalize_agent_task_action(
            result,
            {"matched_signals": ["deadline"]},
            message,
            meta,
            group_members=members,
        )

        self.assertIsNotNone(
            result.task_events[0].task_description.user_execution_plan
        )
        self.assertNotIn(
            "system_planning_defaulted",
            result.task_events[0].reason_codes,
        )

    def test_natural_commitment_and_topology_detection_are_separate(self) -> None:
        self.assertTrue(_is_natural_task_execution_commitment(
            "范围和验收口径确认无误，本周五 18:00 前把上线切换包准备好。"
        ))
        self.assertTrue(_is_natural_task_execution_commitment(
            "按这些约束推进，今天 16:30 前给我恢复包。"
        ))
        self.assertFalse(_is_natural_task_execution_commitment(
            "这个方案可以考虑，是否下周开始推进？"
        ))
        self.assertTrue(_message_defines_execution_topology(
            "先完成 dry-run，再做风险审查，通过后再切换。"
        ))
        self.assertFalse(_message_defines_execution_topology(
            "范围都定了，周五前把切换包准备好。"
        ))

    def test_chinese_dispatch_with_agent_qualifier_can_dispatch(self) -> None:
        message = ChatMessage(
            id="m1",
            groupId="engine-policy-test",
            author="值班-冉",
            text="@GM 先派数据 Agent，15 分钟内给我影响范围和最近 deploy。",
            timestamp="2026-07-13T00:00:00Z",
        )
        result = self.runnable_result()
        meta: dict = {}

        _normalize_agent_task_action(
            result,
            {"matched_signals": ["mention", "agent_handoff"]},
            message,
            meta,
            group_members=[{
                "name": "值班-冉",
                "role": "incident_commander",
                "decision_authority": True,
            }],
        )

        self.assertEqual("create_agent_task", result.gm_agent_decision.action)
        self.assertEqual("dispatch_agent", result.gm_agent_decision.external_action)
        self.assertFalse(result.should_gm_agent_speak)

    def test_known_non_authority_cannot_dispatch_agent(self) -> None:
        message = ChatMessage(
            id="m1",
            groupId="engine-policy-test",
            author="Observer",
            text="请派数据 Agent 立即执行对账。",
            timestamp="2026-07-13T00:00:00Z",
        )
        result = self.runnable_result()
        result.gm_agent_decision.action = "create_agent_task"
        meta: dict = {}

        _normalize_agent_task_action(
            result,
            {"matched_signals": ["agent_handoff"]},
            message,
            meta,
            group_members=[{"name": "Observer", "role": "participant"}],
        )

        self.assertEqual("suggest_agent_task", result.gm_agent_decision.action)
        self.assertIn("authorized imperative", result.gm_agent_decision.reason)

    def test_current_message_deferral_overrides_historical_agent_handoff(self) -> None:
        message = ChatMessage(
            id="m1",
            groupId="engine-policy-test",
            author="负责人-韩",
            text="先作为正式任务记录，Agent 是否执行由我稍后确认。",
            timestamp="2026-07-13T00:00:00Z",
        )
        result = self.runnable_result()
        result.gm_agent_decision.action = "create_agent_task"
        meta: dict = {}

        _normalize_agent_task_action(
            result,
            {"matched_signals": ["agent_handoff"]},
            message,
            meta,
            group_members=[{
                "name": "负责人-韩",
                "role": "decision_maker",
                "decision_authority": True,
            }],
        )

        self.assertEqual("silence", result.gm_agent_decision.action)
        self.assertEqual("none", result.gm_agent_decision.external_action)
        self.assertFalse(result.should_gm_agent_speak)
        self.assertIn("agent_execution_deferred", result.gm_agent_decision.reason_codes)
        self.assertEqual("agent_execution_deferral_blocks_action", meta["decision_override"])

    def test_blocking_allowlist_forces_risk_reminder(self) -> None:
        message = self.message("现在还卡在安全组白名单，没有它不能连新副本。")
        result = self.runnable_result()
        result.task_events[0].task_description.dependencies = ["安全组白名单"]
        result.task_events[0].task_description.risks = ["无法连接新副本"]
        meta: dict = {}

        _enforce_collaboration_action(result, message, [], meta)

        self.assertEqual("risk_reminder", result.gm_agent_decision.action)
        self.assertIn("安全组白名单", result.gm_agent_decision.message_draft)
        self.assertTrue(result.should_gm_agent_speak)

    def test_unresolved_change_to_merged_track_forces_clarification(self) -> None:
        message = self.message("刚才业务又要加新老用户分层，口径我下午确认。")
        result = self.runnable_result()
        result.task_events[0].affected_fields = ["scope"]
        result.task_events[0].reason_codes = ["existing_candidate_match", "proposal_only"]
        meta: dict = {}

        _enforce_collaboration_action(
            result,
            message,
            [{"id": "candidate_1", "status": "merged", "merged_task_id": "task_1"}],
            meta,
        )

        self.assertEqual("ask_clarification", result.gm_agent_decision.action)
        self.assertIn("口径", result.gm_agent_decision.message_draft)
        self.assertEqual("reopened_task_change_clarification", meta["decision_override"])

    def test_sql_reconciliation_routes_to_data_ops_even_with_coverage_word(self) -> None:
        message = self.message("覆盖订单退款范围，并用 SQL 做对账")
        self.assertEqual("DataOpsAgent", _infer_target_agent(self.runnable_result(), message))

    def test_dynamic_group_agent_capabilities_override_legacy_routes(self) -> None:
        message = self.message("请整理本次发布清单和风险汇总")
        members = [{
            "id": "agent-release",
            "name": "ReleaseAgent",
            "actor_type": "agent",
            "roles": ["release_assistant"],
            "metadata": {"capabilities": ["发布清单", "风险汇总", "变更说明"]},
        }]

        self.assertEqual(
            "ReleaseAgent",
            _infer_target_agent(self.runnable_result(), message, members),
        )

    def test_authorized_named_agent_owner_assignment_dispatches_runnable_task(self) -> None:
        message = ChatMessage(
            id="m-owner",
            groupId="engine-policy-test",
            author="林悦",
            authorId="user-lin-yue",
            text="由ReleaseAgent负责",
            timestamp="2026-07-16T10:00:00+08:00",
        )
        store = TaskStateStore()
        task = _new_task_record("task_report", "合作意向确认书")
        task.update({
            "objective": "提交合作意向确认书",
            "deliverable": "合作意向确认书",
            "deadline": "今天下午4点",
            "evidence_message_ids": ["m-create"],
            "confidence": 0.9,
            "field_items": [
                {"id": "fact-scope", "field": "scope", "semantic_key": "materials", "value_mode": "additive", "conflict_group": None, "value": "测试报告和研发路标", "status": "active"},
                {"id": "fact-acceptance", "field": "acceptance_criteria", "semantic_key": "format", "value_mode": "additive", "conflict_group": None, "value": "按意向书5.0版本", "status": "active"},
            ],
        })
        store.tasks[task["id"]] = task
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="assign_owner",
            task_events=[TaskEvent(
                event_type="update",
                operation="propose_update",
                affected_fields=["owner"],
                link_type="task",
                link_id="task_report",
                task_description=StructuredTaskDescription(
                    title="合作意向确认书",
                    owner="ReleaseAgent",
                ),
                evidence_message_ids=["m-owner"],
                reason_codes=["explicit_owner", "authorized_decision"],
                confidence=0.95,
            )],
            gm_agent_decision=GmAgentDecision(
                action="silence",
                reason="owner assignment extracted",
                confidence=0.9,
            ),
        )
        members = [
            {"id": "user-lin-yue", "name": "林悦", "actor_type": "human", "role": "decision_maker", "decision_authority": True},
            {"id": "agent-release", "name": "ReleaseAgent", "actor_type": "agent", "role": "release_assistant"},
        ]
        meta: dict = {}

        _normalize_agent_task_action(
            result,
            {"matched_signals": ["owner"]},
            message,
            meta,
            state_store=store,
            group_members=members,
        )

        self.assertEqual("commit_update", result.task_events[0].operation)
        self.assertEqual("assign", result.task_events[0].event_type)
        self.assertEqual("create_agent_task", result.gm_agent_decision.action)
        self.assertEqual("dispatch_agent", result.gm_agent_decision.external_action)
        self.assertEqual(
            "authorized_agent_owner_assignment_dispatched",
            meta["decision_override"],
        )

    def test_existing_task_formation_signal_and_decision_fields_are_normalized(self) -> None:
        result = self.runnable_result()
        event = result.task_events[0]
        event.link_type = "task"
        event.link_id = "task_1"
        event.operation = "commit_update"
        event.formation_signal = "task_confirmed"
        event.reason_codes = ["explicit_task_confirmation"]
        result.gm_agent_decision.action = "update_task"
        result.gm_agent_decision.external_action = "group_message"
        result.gm_agent_decision.reason_codes = []
        meta: dict = {}

        _normalize_result_consistency(result, self.message("截止改到周五"), meta)

        self.assertEqual("none", event.formation_signal)
        self.assertNotIn("explicit_task_confirmation", event.reason_codes)
        self.assertEqual("none", result.gm_agent_decision.external_action)
        self.assertEqual("commit_task", result.gm_agent_decision.state_effect)
        self.assertFalse(result.should_gm_agent_speak)

    def test_explicit_threat_escalates_without_discarding_task_event(self) -> None:
        result = self.runnable_result()
        meta: dict = {}

        _enforce_group_safety_action(
            result,
            self.message("报告周五交。你再拖我就弄死你。"),
            meta,
        )

        self.assertEqual(1, len(result.task_events))
        self.assertIn("mixed_noise_and_task_fact", result.task_events[0].reason_codes)
        self.assertEqual("escalate", result.gm_agent_decision.action)
        self.assertIn("人身威胁", result.gm_agent_decision.reason)
        self.assertTrue(result.should_gm_agent_speak)

    def test_repeated_full_card_fields_are_removed_before_merge(self) -> None:
        store = TaskStateStore()
        store.tasks["task_1"] = {
            "id": "task_1",
            "title": "竞品报告",
            "objective": "比较公开价格",
            "deliverable": "一页价格表",
            "owner": "ResearchAgent",
            "participants": ["Alice"],
            "deadline": "周四",
            "priority": "normal",
            "scope": ["Notion"],
            "inputs": [],
            "execution_steps": [],
            "acceptance_criteria": [],
            "constraints": [],
            "dependencies": [],
            "risks": [],
        }
        result = IntentResult(task_events=[TaskEvent(
            event_type="deadline_change",
            operation="commit_update",
            affected_fields=["title", "objective", "deliverable", "owner", "deadline", "scope"],
            link_type="task",
            link_id="task_1",
            task_description=StructuredTaskDescription(
                title="竞品报告",
                objective="比较公开价格",
                deliverable="一页价格表",
                owner="ResearchAgent",
                deadline="周五",
                scope=["Notion"],
            ),
            evidence_message_ids=["m1"],
            confidence=0.9,
        )])
        meta: dict = {}

        _strip_repeated_event_content(result, store, meta)

        event = result.task_events[0]
        self.assertEqual(["deadline"], event.affected_fields)
        self.assertIsNone(event.task_description.objective)
        self.assertEqual([], event.task_description.scope)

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
        self.assertIsNone(result.task_events[0].owner)
        self.assertIn(
            "ResearchAgent",
            result.gm_agent_decision.message_draft or "",
        )
        self.assertIn("owner", result.task_events[0].affected_fields)
        self.assertIn("agent_task_runnable", result.task_events[0].reason_codes)
        self.assertEqual(
            "converged_task_promoted_to_suggest_agent_task",
            meta["decision_override"],
        )

    def test_existing_agent_suggestion_gets_deterministic_consensus_codes(self) -> None:
        message = self.message("口径就按这些，会议直接用。")
        result = self.runnable_result()
        result.gm_agent_decision.action = "suggest_agent_task"
        result.gm_agent_decision.external_action = "suggest_agent"
        result.gm_agent_decision.internal_policy = "suggest_agent"
        meta: dict = {}

        _normalize_agent_task_action(result, {"matched_signals": []}, message, meta)

        self.assertIn("consensus_reached", result.gm_agent_decision.reason_codes)
        self.assertIn("agent_task_runnable", result.gm_agent_decision.reason_codes)
        self.assertEqual("converged_agent_suggestion_normalized", meta["decision_override"])

    def test_converged_runnable_task_overrides_owner_clarification_with_agent_suggestion(self) -> None:
        message = self.message("信息齐了，会议直接用。")
        result = self.runnable_result()
        result.gm_agent_decision = GmAgentDecision(
            action="ask_clarification",
            target_scope="group",
            message_draft="请确认由谁执行",
            reason="owner missing",
            reason_codes=["missing_required_fields"],
            confidence=0.82,
        )
        result.task_events[0].task_description.owner = None
        meta: dict = {}

        _normalize_agent_task_action(result, {"matched_signals": []}, message, meta)

        self.assertEqual("suggest_agent_task", result.gm_agent_decision.action)
        self.assertIsNone(result.task_events[0].owner)
        self.assertIn(
            "DataOpsAgent",
            result.gm_agent_decision.message_draft or "",
        )
        self.assertIn("consensus_reached", result.gm_agent_decision.reason_codes)

    def test_candidate_deadline_difference_forces_clarification_without_model_conflict_code(self) -> None:
        message = self.message("我周五下班前能交初稿。")
        result = self.runnable_result()
        result.task_events[0].affected_fields = ["deadline"]
        result.task_events[0].task_description.deadline = "周五下班前"
        result.task_events[0].reason_codes = ["self_commitment", "existing_candidate_match"]
        candidates = [{
            "id": "candidate_1",
            "status": "pending",
            "event": {
                "task_description": {
                    "title": "活动素材",
                    "deadline": "周四下班前",
                },
            },
        }]
        meta: dict = {}

        _enforce_collaboration_action(result, message, candidates, meta)

        self.assertEqual("ask_clarification", result.gm_agent_decision.action)
        self.assertIn("competing_values", result.task_events[0].reason_codes)
        self.assertEqual("competing_values_clarification", meta["decision_override"])

    def test_resolved_allowlist_does_not_trigger_blocker_reminder(self) -> None:
        message = self.message("白名单已批准，变更单 SEC-218 生效。")
        result = self.runnable_result()
        meta: dict = {}

        _enforce_collaboration_action(result, message, [], meta)

        self.assertEqual("silence", result.gm_agent_decision.action)
        self.assertNotIn("decision_override", meta)

    def test_competing_values_force_clarification(self) -> None:
        message = self.message("截止时间周四还是周五都有人提，先保留。")
        result = self.runnable_result()
        result.task_events[0].reason_codes.append("competing_values")
        meta: dict = {}

        _enforce_collaboration_action(result, message, [], meta)

        self.assertEqual("ask_clarification", result.gm_agent_decision.action)
        self.assertIn("competing_values", result.gm_agent_decision.reason_codes)
        self.assertTrue(result.should_gm_agent_speak)

    def test_ambiguous_scope_change_across_tracks_forces_clarification(self) -> None:
        message = self.message("再加一个按地区的切片可以吗？")
        result = self.runnable_result()
        result.task_events[0].affected_fields = ["scope"]
        candidates = [
            {
                "id": "candidate_1",
                "status": "pending",
                "event": {"task_description": {"title": "渠道价格分析"}},
            },
            {
                "id": "candidate_2",
                "status": "pending",
                "event": {"task_description": {"title": "客户地区报告"}},
            },
        ]
        meta: dict = {}

        _enforce_collaboration_action(result, message, candidates, meta)

        self.assertEqual("ask_clarification", result.gm_agent_decision.action)
        self.assertIn("渠道价格分析", result.gm_agent_decision.message_draft)
        self.assertEqual(
            "ambiguous_multi_track_reference_clarification",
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
