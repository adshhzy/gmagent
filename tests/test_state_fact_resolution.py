from __future__ import annotations

import unittest

from gmagent.fact_semantics import (
    fact_values_equivalent,
    repair_composable_conflict_groups,
)
from gmagent.schema import (
    ChatMessage,
    FieldMutation,
    GmAgentDecision,
    IntentResult,
    MessageAct,
    StructuredTaskDescription,
    TaskEvent,
)
from gmagent.state_merger import (
    TaskStateStore,
    _active_fact_values,
    _arbitrate_goal_interactions,
    _find_active_fact_conflicts,
    _merge_candidate_event,
    _new_task_record,
    _project_candidate_list_field,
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

    def test_selection_rule_and_generic_complement_are_equivalent(self) -> None:
        self.assertTrue(fact_values_equivalent(
            "只包含 ARR 超过十万且活跃下降超过 20% 的客户",
            "排除不符合条件的客户",
        ))

    def test_child_candidate_update_preserves_replayable_creation_lineage(self) -> None:
        child = TaskEvent(
            event_type="create",
            operation="propose_update",
            link_type="new_intent",
            work_relation="child_work",
            parent_link_type="candidate",
            parent_link_id="candidate-parent",
            formation_signal="task_proposed",
            task_description={
                "title": "客户公告",
                "deliverable": "客户公告稿",
            },
            evidence_message_ids=["m1"],
            confidence=0.9,
        )
        existing = _merge_candidate_event({}, child, self.message("m1", "客服"))
        update = TaskEvent(
            event_type="update",
            operation="propose_update",
            link_type="candidate",
            link_id="candidate-child",
            work_relation="same_work",
            task_description={"deadline": "10:00"},
            evidence_message_ids=["m2"],
            reason_codes=["explicit_deadline", "existing_candidate_match"],
            confidence=0.9,
        )

        merged = _merge_candidate_event(
            existing,
            update,
            self.message("m2", "负责人"),
        )

        self.assertEqual("child_work", merged["work_relation"])
        self.assertEqual("new_intent", merged["link_type"])
        self.assertIsNone(merged["link_id"])
        self.assertEqual("candidate-parent", merged["parent_link_id"])
        self.assertEqual("10:00", merged["task_description"]["deadline"])
        # The persisted record is valid on every later read/replay.
        TaskEvent.model_validate(merged)

    def test_selection_rule_and_named_exclusion_are_not_collapsed(self) -> None:
        self.assertFalse(fact_values_equivalent(
            "只包含 ARR 超过十万的客户",
            "排除华北地区客户",
        ))

    def test_status_rumour_does_not_emit_no_executable_agent_reply(self) -> None:
        message = ChatMessage(
            id="status-rumour",
            groupId="fact-resolution-test",
            author="业务-小吴",
            text="听说白名单下午已经过了？",
            timestamp="2026-08-12T15:00:00+08:00",
        )
        intent_result = IntentResult(message_acts=[MessageAct(
            act_type="question",
            semantic_kind="informational_query",
            operation="refine",
            link_type="goal",
            link_id="goal_switch_replica",
            requested_effect="read_only",
            evidence_message_ids=[message.id],
            confidence=0.9,
        )])
        goal_result = {
            "actionPlan": {
                "effective_interaction_commands": [{
                    "id": "interaction_no_agent",
                    "goal_id": "goal_switch_replica",
                    "interaction_type": "no_executable_agent",
                    "content": "当前群内没有可执行 Agent。",
                }],
                "suppressed_commands": [],
            },
        }
        meta: dict = {}

        _arbitrate_goal_interactions(
            message=message,
            intent_result=intent_result,
            goal_result=goal_result,
            recent_decisions=[],
            meta=meta,
        )

        self.assertEqual(
            [],
            goal_result["actionPlan"]["effective_interaction_commands"],
        )
        self.assertEqual(1, meta["goal_intervention_policy"]["suppressed"])

    def test_same_event_collection_replacement_is_not_a_scalar_conflict(self) -> None:
        records = [
            {
                "field": "scope",
                "operation": "supersede",
                "semantic_key": "pricing_dimensions",
                "value_mode": "exclusive",
                "conflict_group": "pricing_dimensions",
                "value": "免费额度",
                "source_message_id": "m-reframe",
            },
            {
                "field": "scope",
                "operation": "add",
                "semantic_key": "pricing_dimensions",
                "value_mode": "exclusive",
                "conflict_group": "pricing_dimensions",
                "value": "按量价格",
                "source_message_id": "m-reframe",
            },
            {
                "field": "scope",
                "operation": "add",
                "semantic_key": "pricing_dimensions",
                "value_mode": "exclusive",
                "conflict_group": "pricing_dimensions",
                "value": "超额计费",
                "source_message_id": "m-reframe",
            },
        ]

        repairs = repair_composable_conflict_groups(records)

        self.assertEqual(
            ["split_composable_conflict_group:scope:pricing_dimensions"],
            repairs,
        )
        self.assertTrue(all(item["value_mode"] == "additive" for item in records))
        self.assertTrue(all(item["conflict_group"] is None for item in records))

    def test_independent_exclusive_values_remain_a_real_conflict(self) -> None:
        records = [
            {
                "field": "scope",
                "operation": "add",
                "semantic_key": "rollout_scope",
                "value_mode": "exclusive",
                "conflict_group": "rollout_scope",
                "value": "外部灰度",
                "source_message_id": "m-a",
            },
            {
                "field": "scope",
                "operation": "add",
                "semantic_key": "rollout_scope",
                "value_mode": "exclusive",
                "conflict_group": "rollout_scope",
                "value": "内部试点",
                "source_message_id": "m-b",
            },
        ]

        self.assertEqual([], repair_composable_conflict_groups(records))
        self.assertTrue(all(item["value_mode"] == "exclusive" for item in records))

    def test_impact_scope_and_detail_are_composable_evidence(self) -> None:
        records = [
            {
                "field": "scope",
                "operation": "add",
                "semantic_key": "impact_scope",
                "value_mode": "exclusive",
                "conflict_group": "impact_analysis",
                "value": "iOS + 微信最明显，华东二区失败率接近 9%",
                "source_message_id": "m-impact-scope",
            },
            {
                "field": "scope",
                "operation": "add",
                "semantic_key": "impact_detail",
                "value_mode": "exclusive",
                "conflict_group": "impact_analysis",
                "value": "失败订单 386 笔，华东二区占 61%",
                "source_message_id": "m-impact-detail",
            },
        ]

        repairs = repair_composable_conflict_groups(records)

        self.assertEqual(
            ["split_composable_conflict_group:scope:impact_analysis"],
            repairs,
        )
        self.assertTrue(all(item["value_mode"] == "additive" for item in records))
        self.assertTrue(all(item["conflict_group"] is None for item in records))

    def test_exclusive_set_replaces_same_conflict_group_across_semantic_keys(self) -> None:
        projected = _project_candidate_list_field(
            ["旧方案", "新方案"],
            [
                {
                    "fact_id": "fact-old",
                    "field": "scope",
                    "operation": "add",
                    "semantic_key": "legacy_approach",
                    "value_mode": "exclusive",
                    "conflict_group": "implementation_approach",
                    "value": "旧方案",
                },
                {
                    "fact_id": "fact-new",
                    "field": "scope",
                    "operation": "set",
                    "semantic_key": "current_approach",
                    "value_mode": "exclusive",
                    "conflict_group": "implementation_approach",
                    "value": "新方案",
                },
            ],
            "scope",
        )

        self.assertEqual(["新方案"], projected)

    def test_candidate_preview_set_replaces_same_decision_slot_across_semantic_keys(self) -> None:
        self.store.group_members = [{
            "name": "Owner",
            "decision_authority": True,
        }]
        first = self.message("m-dashboard-proposal", "Operations")
        created = self.store.merge_intent(
            first,
            IntentResult(
                is_task_related=True,
                message_role_in_task="new_task",
                task_events=[TaskEvent(
                    event_type="create",
                    operation="propose_update",
                    affected_fields=["title", "scope"],
                    link_type="new_intent",
                    formation_signal="task_proposed",
                    task_description=StructuredTaskDescription(
                        title="Migration package",
                        scope=["Quality dashboard as a migration acceptance attachment"],
                    ),
                    field_mutations=[FieldMutation(
                        field="scope",
                        operation="set",
                        semantic_key="dashboard_form",
                        value_mode="exclusive",
                        conflict_group="dashboard_form",
                        value="Quality dashboard as a migration acceptance attachment",
                        evidence_message_ids=[first.id],
                    )],
                    evidence_message_ids=[first.id],
                    confidence=0.9,
                )],
            ),
            {"provider": "test", "model": "test"},
        )
        candidate_id = created["mergeActions"][0]["candidate_id"]

        final = self.message("m-dashboard-confirmed", "Owner")
        self.merge(final, TaskEvent(
            event_type="update",
            operation="propose_update",
            affected_fields=["scope"],
            link_type="candidate",
            link_id=candidate_id,
            task_description=StructuredTaskDescription(
                title="Migration package",
                scope=["Merge the dashboard into migration acceptance"],
            ),
            field_mutations=[FieldMutation(
                field="scope",
                operation="set",
                semantic_key="dashboard_integration",
                value_mode="exclusive",
                conflict_group="dashboard_form",
                value="Merge the dashboard into migration acceptance",
                evidence_message_ids=[final.id],
            )],
            evidence_message_ids=[final.id],
            reason_codes=["authorized_decision"],
            confidence=0.96,
        ))

        candidate = self.store.candidates[0]
        self.assertFalse(candidate["has_unresolved_conflicts"])
        self.assertEqual(
            ["Merge the dashboard into migration acceptance"],
            candidate["event"]["task_description"]["scope"],
        )

    def test_authorized_complete_plan_replacement_drops_stale_execution_steps(self) -> None:
        existing = TaskEvent(
            event_type="update",
            operation="propose_update",
            affected_fields=["title", "execution_steps"],
            link_type="new_intent",
            formation_signal="task_proposed",
            task_description=StructuredTaskDescription(
                title="服务恢复",
                execution_steps=["执行旧方案", "核对旧方案结果"],
            ),
            field_mutations=[FieldMutation(
                fact_id="fact-old-step",
                field="execution_steps",
                operation="add",
                semantic_key="legacy_step",
                value="执行旧方案",
            )],
            evidence_message_ids=["m-old"],
            reason_codes=["explicit_task_request"],
            confidence=0.8,
        ).model_dump()
        message = ChatMessage(
            id="m-replace",
            groupId="fact-resolution-test",
            author="Commander",
            text="放弃旧方案，改为新方案：DataAgent 先核对，EngineeringAgent 再实施。",
            timestamp="2026-07-10T00:01:00Z",
        )
        replacement = TaskEvent(
            event_type="decision",
            operation="propose_update",
            affected_fields=["execution_plan", "execution_steps"],
            link_type="candidate",
            link_id="candidate-recovery",
            formation_signal="task_confirmed",
            task_description=StructuredTaskDescription(
                title="服务恢复",
                execution_steps=["DataAgent 核对影响", "EngineeringAgent 实施新方案"],
                user_execution_plan={
                    "origin": "user",
                    "mode": "user_defined",
                    "preserve_topology": True,
                    "subtasks": [
                        {
                            "id": "check",
                            "label": "核对影响",
                            "assigned_agent": "agent-data",
                            "assignment_source": "explicit_user",
                            "assignment_policy": "hard",
                            "deps": [],
                        },
                        {
                            "id": "apply",
                            "label": "实施新方案",
                            "assigned_agent": "agent-engineering",
                            "assignment_source": "explicit_user",
                            "assignment_policy": "hard",
                            "deps": ["check"],
                        },
                    ],
                },
            ),
            evidence_message_ids=[message.id],
            reason_codes=[
                "authorized_decision",
                "explicit_execution_plan",
                "explicit_task_confirmation",
            ],
            confidence=0.95,
        )

        merged = _merge_candidate_event(existing, replacement, message)

        self.assertEqual(
            ["DataAgent 核对影响", "EngineeringAgent 实施新方案"],
            merged["task_description"]["execution_steps"],
        )

    def test_later_candidate_update_preserves_verified_formation_signal(self) -> None:
        store = TaskStateStore(
            formation_policy="auto_authorized",
            group_members=[{
                "id": "commander",
                "name": "Commander",
                "actor_type": "human",
                "decision_authority": True,
            }],
        )
        confirmed = TaskEvent(
            event_type="decision",
            operation="propose_update",
            affected_fields=["title", "deliverable", "deadline", "execution_plan"],
            link_type="candidate",
            link_id="candidate-recovery",
            formation_signal="task_confirmed",
            task_description=StructuredTaskDescription(
                title="服务恢复",
                deliverable="恢复结论",
                deadline="30 分钟内",
                user_execution_plan={
                    "origin": "user",
                    "mode": "user_defined",
                    "preserve_topology": True,
                    "subtasks": [{
                        "id": "recover",
                        "label": "恢复服务",
                        "assigned_agent": "agent-engineering",
                        "assignment_source": "explicit_user",
                        "assignment_policy": "hard",
                        "deps": [],
                    }],
                },
            ),
            evidence_message_ids=["m-confirm"],
            reason_codes=[
                "authorized_decision",
                "explicit_task_confirmation",
                "explicit_execution_plan",
            ],
            confidence=0.95,
        )
        candidate = {
            "id": "candidate-recovery",
            "status": "pending",
            "event": confirmed.model_dump(),
            "formation_signal": "task_confirmed",
        }
        message = ChatMessage(
            id="m-deadline",
            groupId="fact-resolution-test",
            author="Commander",
            text="恢复结论改成 20 分钟内给出。",
            timestamp="2026-07-10T00:02:00Z",
        )
        deadline_update = TaskEvent(
            event_type="deadline_change",
            operation="propose_update",
            affected_fields=["deadline"],
            link_type="candidate",
            link_id="candidate-recovery",
            formation_signal="none",
            task_description=StructuredTaskDescription(
                title="服务恢复",
                deadline="20 分钟内",
            ),
            evidence_message_ids=[message.id],
            reason_codes=["authorized_decision", "existing_candidate_match"],
            confidence=0.95,
        )

        assessment = store._assess_candidate_promotion(
            candidate,
            message,
            deadline_update,
            GmAgentDecision(action="silence"),
            candidate_updated=True,
        )

        self.assertEqual(
            "task_confirmed",
            assessment["candidate_fields"]["formation_signal"],
        )
        self.assertNotIn(
            "missing_task_confirmation",
            assessment["candidate_fields"]["promotion_blockers"],
        )

    def test_formal_task_update_does_not_absorb_candidate_bound_to_another_task(self) -> None:
        message = ChatMessage(
            id="m-shared-update",
            groupId="fact-resolution-test",
            author="Commander",
            text="恢复任务 30 分钟，客户说明 20 分钟。",
            timestamp="2026-07-10T00:03:00Z",
        )
        self.store.candidates.append({
            "id": "candidate-customer-notice",
            "status": "pending",
            "group_id": message.group_id,
            "message_id": message.id,
            "merged_task_id": "task-customer-notice",
            "target_task_id": "task-customer-notice",
            "event": TaskEvent(
                event_type="update",
                operation="require_confirmation",
                affected_fields=["deadline", "execution_plan"],
                link_type="task",
                link_id="task-customer-notice",
                task_description=StructuredTaskDescription(
                    title="客户说明",
                    deadline="20 分钟",
                    execution_steps=["WritingAgent 起草", "RiskAgent 审查"],
                    user_execution_plan={
                        "origin": "user",
                        "mode": "user_defined",
                        "preserve_topology": True,
                        "subtasks": [{
                            "id": "write",
                            "label": "起草",
                            "assigned_agent": "agent-writing",
                            "assignment_source": "explicit_user",
                            "assignment_policy": "hard",
                            "deps": [],
                        }],
                    },
                ),
                evidence_message_ids=[message.id],
                reason_codes=["authorized_decision", "explicit_execution_plan"],
                confidence=0.95,
            ).model_dump(),
        })
        self.store.tasks["task-recovery"] = _new_task_record(
            "task-recovery", "事故恢复"
        )
        recovery_update = TaskEvent(
            event_type="update",
            operation="commit_update",
            affected_fields=["deadline"],
            link_type="task",
            link_id="task-recovery",
            task_description=StructuredTaskDescription(
                title="事故恢复",
                deadline="30 分钟",
            ),
            evidence_message_ids=[message.id],
            reason_codes=["authorized_decision"],
            confidence=0.95,
        )

        merged = self.store._merge_event_with_candidate_context(
            message,
            recovery_update,
        )
        resolved = self.store._mark_related_candidates_merged(
            message,
            merged,
            "task-recovery",
        )

        self.assertIsNone(merged.task_description.user_execution_plan)
        self.assertEqual([], merged.task_description.execution_steps)
        self.assertEqual([], resolved)
        self.assertEqual(
            "task-customer-notice",
            self.store.candidates[0]["target_task_id"],
        )

    def test_same_message_sibling_candidates_do_not_merge_into_unrelated_formal_task(self) -> None:
        message = self.message("m-incident-deadlines", "IncidentCommander")
        self.store.tasks["task-hotfix"] = _new_task_record(
            "task-hotfix", "最小热修方案"
        )
        self.store.candidates.extend([
            {
                "id": "candidate-notice",
                "status": "pending",
                "group_id": message.group_id,
                "message_id": message.id,
                "origin_message_id": "m-customer-request",
                "event": TaskEvent(
                    event_type="update",
                    operation="require_confirmation",
                    affected_fields=["deadline"],
                    link_type="candidate",
                    link_id="candidate-notice",
                    task_description=StructuredTaskDescription(
                        title="客户故障说明与替代支付说明",
                        deadline="20 分钟",
                    ),
                    evidence_message_ids=["m-customer-request", message.id],
                    confidence=0.9,
                ).model_dump(),
            },
            {
                "id": "candidate-postmortem",
                "status": "pending",
                "group_id": message.group_id,
                "message_id": message.id,
                "origin_message_id": "m-postmortem-request",
                "event": TaskEvent(
                    event_type="block",
                    operation="propose_update",
                    affected_fields=["status"],
                    link_type="candidate",
                    link_id="candidate-postmortem",
                    task_description=StructuredTaskDescription(title="事故复盘材料"),
                    evidence_message_ids=["m-postmortem-request", message.id],
                    confidence=0.9,
                ).model_dump(),
            },
        ])
        hotfix_update = TaskEvent(
            event_type="deadline_change",
            operation="commit_update",
            affected_fields=["deadline"],
            link_type="task",
            link_id="task-hotfix",
            task_description=StructuredTaskDescription(
                title="最小热修方案",
                deadline="30 分钟",
            ),
            evidence_message_ids=[message.id],
            reason_codes=["authorized_decision"],
            confidence=0.95,
        )

        resolved = self.store._mark_related_candidates_merged(
            message,
            hotfix_update,
            "task-hotfix",
        )

        self.assertEqual([], resolved)
        self.assertTrue(all(
            candidate["status"] == "pending"
            for candidate in self.store.candidates
        ))

    def test_formal_task_scalars_are_not_replaced_by_narrow_candidate_context(self) -> None:
        message = self.message("m-formal-package-update", "IncidentCommander")
        task = _new_task_record("task-package", "完整事故处置包")
        task.update({
            "objective": "完成止损并形成完整处置包",
            "deliverable": "完整事故处置包",
            "deadline": "2026-07-31T10:00:00+08:00",
            "scope": ["影响证据", "止损步骤", "客户口径"],
        })
        self.store.tasks[task["id"]] = task
        self.store.candidates.append({
            "id": "candidate-customer-update",
            "status": "pending",
            "message_id": "m-customer-update",
            "event": TaskEvent(
                event_type="update",
                operation="propose_update",
                affected_fields=["deliverable", "deadline", "constraints"],
                link_type="new_intent",
                task_description=StructuredTaskDescription(
                    title="客户更新口径",
                    deliverable="9:45 客户更新稿",
                    deadline="2026-07-31T09:45:00+08:00",
                    constraints=["须经法务过目"],
                ),
                evidence_message_ids=["m-customer-update", message.id],
                reason_codes=["explicit_deliverable", "explicit_deadline"],
                confidence=0.9,
            ).model_dump(),
        })
        update = TaskEvent(
            event_type="update",
            operation="commit_update",
            affected_fields=["scope"],
            link_type="task",
            link_id=task["id"],
            task_description=StructuredTaskDescription(
                title=task["title"],
                scope=["9:45 给客户一次阶段更新"],
            ),
            evidence_message_ids=[message.id, "m-customer-update"],
            reason_codes=["authorized_decision", "existing_task_match"],
            confidence=0.95,
        )

        merged_event = self.store._merge_event_with_candidate_context(message, update)

        self.assertIsNone(merged_event.task_description.deliverable)
        self.assertIsNone(merged_event.task_description.deadline)
        self.merge(message, update)
        self.assertEqual("完整事故处置包", self.store.tasks[task["id"]]["deliverable"])
        self.assertEqual(
            "2026-07-31T10:00:00+08:00",
            self.store.tasks[task["id"]]["deadline"],
        )

    def test_explicit_bundle_replaces_narrow_candidate_scalar_fields(self) -> None:
        first_message = self.message("m1", "CustomerSuccess")
        first = self.store.merge_intent(
            first_message,
            IntentResult(
                is_task_related=True,
                message_role_in_task="new_task",
                task_events=[TaskEvent(
                    event_type="create",
                    operation="propose_update",
                    affected_fields=["title", "objective", "deliverable"],
                    link_type="new_intent",
                    task_description=StructuredTaskDescription(
                        title="checkout-pay 成功率下跌事故",
                        objective="排查支付成功率下跌",
                        deliverable="客户沟通一版",
                    ),
                    evidence_message_ids=[first_message.id],
                    reason_codes=["explicit_task_request", "explicit_deliverable"],
                    confidence=0.9,
                )],
            ),
            {"provider": "test", "model": "test"},
        )
        candidate_id = first["mergeActions"][0]["candidate_id"]
        second_message = ChatMessage(
            id="m2",
            groupId="fact-resolution-test",
            author="IncidentCommander",
            text=(
                "十点前给我一个可直接执行和转发的包：影响证据、变更对照、"
                "止损步骤、观察指标、客户口径。"
            ),
            timestamp="2026-07-10T00:00:00Z",
        )
        self.store.add_message(second_message)
        self.merge(
            second_message,
            TaskEvent(
                event_type="update",
                operation="propose_update",
                affected_fields=["title", "objective", "deliverable", "scope"],
                link_type="candidate",
                link_id=candidate_id,
                task_description=StructuredTaskDescription(
                    title="checkout-pay 事故处置与客户同步包",
                    objective="整合影响证据、变更对照、止损步骤、观察指标和客户口径",
                    deliverable="事故处置与客户同步包",
                    scope=["影响证据", "变更对照", "止损步骤", "观察指标", "客户口径"],
                ),
                evidence_message_ids=[second_message.id],
                reason_codes=[
                    "explicit_task_request",
                    "explicit_deliverable",
                ],
                confidence=0.95,
            ),
        )

        description = self.store.candidates[0]["event"]["task_description"]
        self.assertEqual("checkout-pay 事故处置与客户同步包", description["title"])
        self.assertEqual("事故处置与客户同步包", description["deliverable"])
        self.assertIn("影响证据", description["objective"])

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

    def test_authorized_scalar_confirmation_supersedes_tentative_wording(self) -> None:
        first = self.message("m-time-proposal", "CustomerSuccess")
        self.merge(first, TaskEvent(
            event_type="create",
            operation="propose_update",
            affected_fields=["scope"],
            link_type="new_intent",
            formation_signal="task_proposed",
            task_description=StructuredTaskDescription(
                title="Customer incident update",
            ),
            field_mutations=[FieldMutation(
                field="scope",
                operation="add",
                semantic_key="customer_update_time_proposal",
                value_mode="exclusive",
                conflict_group="next_update_time",
                value="下次更新时间先写 9:45（待确认）",
                evidence_message_ids=[first.id],
            )],
            evidence_message_ids=[first.id],
            reason_codes=["proposal_only"],
            confidence=0.85,
        ))
        candidate_id = self.store.candidates[0]["id"]
        final = self.message("m-time-confirmed", "IncidentLead")
        self.merge(final, TaskEvent(
            event_type="update",
            operation="propose_update",
            affected_fields=["scope"],
            link_type="candidate",
            link_id=candidate_id,
            task_description=StructuredTaskDescription(
                title="Customer incident update",
            ),
            field_mutations=[FieldMutation(
                field="scope",
                operation="add",
                semantic_key="customer_update_time",
                value_mode="exclusive",
                conflict_group="next_update_time",
                value="9:45 给客户一次更新",
                evidence_message_ids=[final.id],
            )],
            evidence_message_ids=[final.id],
            reason_codes=["authorized_decision", "explicit_deadline"],
            confidence=0.95,
        ))

        mutations = self.store.candidates[0]["event"]["field_mutations"]
        facts = [
            {
                "id": item["fact_id"],
                "field": item["field"],
                "semantic_key": item["semantic_key"],
                "value_mode": item["value_mode"],
                "conflict_group": item["conflict_group"],
                "value": item["value"],
                "status": "active",
            }
            for item in mutations
        ]
        self.assertEqual([], _find_active_fact_conflicts(facts))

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

    def test_negative_decision_and_detailed_replacement_are_not_a_conflict(self) -> None:
        facts = [
            {
                "id": "fact_1",
                "field": "constraints",
                "semantic_key": "promotion-method",
                "value_mode": "exclusive",
                "conflict_group": "promotion-type",
                "value": "不用满减，改用到店礼 + 第二件折扣",
                "status": "active",
            },
            {
                "id": "fact_2",
                "field": "constraints",
                "semantic_key": "avoided-method",
                "value_mode": "exclusive",
                "conflict_group": "promotion-type",
                "value": "不做满减",
                "status": "active",
            },
        ]

        self.assertEqual([], _find_active_fact_conflicts(facts))

    def test_different_explicit_replacements_remain_a_conflict(self) -> None:
        facts = [
            {
                "id": "fact_1",
                "field": "constraints",
                "semantic_key": "promotion-method",
                "value_mode": "exclusive",
                "conflict_group": "promotion-type",
                "value": "不用满减，改用到店礼",
                "status": "active",
            },
            {
                "id": "fact_2",
                "field": "constraints",
                "semantic_key": "promotion-method",
                "value_mode": "exclusive",
                "conflict_group": "promotion-type",
                "value": "不做满减，改用买一送一",
                "status": "active",
            },
        ]

        self.assertEqual(1, len(_find_active_fact_conflicts(facts)))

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

    def test_composable_execution_steps_do_not_create_false_conflict(self) -> None:
        message = self.message("m_composable_steps", "项目负责人")
        self.merge(
            message,
            TaskEvent(
                event_type="create",
                operation="commit_update",
                affected_fields=["title", "owner", "deadline", "execution_steps"],
                link_type="task",
                link_id="task_migration_steps",
                task_description=StructuredTaskDescription(
                    title="会员画像迁移",
                    owner="MigrationAgent",
                    deadline="周五 18 点",
                    execution_steps=[
                        "先迁 5% 会员做 canary",
                        "验证一天后再扩大",
                    ],
                ),
                field_mutations=[
                    FieldMutation(
                        field="execution_steps",
                        operation="supersede",
                        semantic_key="step_canary_5pct",
                        value_mode="exclusive",
                        conflict_group="migration_strategy",
                        value="先迁 5% 会员做 canary",
                        target_fact_ids=["old_full_cutover"],
                        evidence_message_ids=["m_composable_steps"],
                    ),
                    FieldMutation(
                        field="execution_steps",
                        operation="supersede",
                        semantic_key="step_validate_one_day",
                        value_mode="exclusive",
                        conflict_group="migration_strategy",
                        value="验证一天后再扩大",
                        target_fact_ids=["old_immediate_expansion"],
                        evidence_message_ids=["m_composable_steps"],
                    ),
                ],
                evidence_message_ids=["m_composable_steps"],
                confidence=0.95,
            ),
        )

        task = self.store.tasks["task_migration_steps"]
        self.assertFalse(task["has_unresolved_conflicts"])
        active = [
            item for item in task["field_items"]
            if item["status"] == "active" and item["field"] == "execution_steps"
        ]
        self.assertEqual(
            {"step_canary_5pct", "step_validate_one_day"},
            {item["conflict_group"] for item in active},
        )

    def test_source_and_target_scope_facts_do_not_conflict(self) -> None:
        facts = [
            {
                "id": "source_fact",
                "field": "scope",
                "semantic_key": "source_system",
                "value_mode": "exclusive",
                "conflict_group": "source_target",
                "value": "旧仓",
                "status": "active",
            },
            {
                "id": "target_fact",
                "field": "scope",
                "semantic_key": "target_system",
                "value_mode": "exclusive",
                "conflict_group": "source_target",
                "value": "新湖仓",
                "status": "active",
            },
        ]

        self.assertEqual([], _find_active_fact_conflicts(facts))

    def test_breakdown_dimensions_and_results_do_not_conflict(self) -> None:
        facts = [
            {
                "id": "dimension_fact",
                "field": "scope",
                "semantic_key": "breakdown_dimensions",
                "value_mode": "exclusive",
                "conflict_group": "payment_breakdown",
                "value": "按版本、渠道和支付方式拆分",
                "status": "active",
            },
            {
                "id": "result_fact",
                "field": "scope",
                "semantic_key": "breakdown_result",
                "value_mode": "exclusive",
                "conflict_group": "payment_breakdown",
                "value": "iOS + 微信最明显，安卓基本正常",
                "status": "active",
            },
        ]

        self.assertEqual([], _find_active_fact_conflicts(facts))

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

        handoff_message = self.message(
            "m2",
            "Please let DataOpsAgent run the reconciliation by Friday 18:00.",
        )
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
                    reason_codes=[
                        "authorized_decision",
                        "agent_handoff_requested",
                        "agent_task_runnable",
                    ],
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

    def test_restore_reconciles_missing_agent_task_for_authorized_agent_owner(self) -> None:
        task = _new_task_record("task_report", "合作意向确认书")
        task.update({
            "objective": "提交合作意向确认书",
            "deliverable": "合作意向确认书",
            "owner": "ReleaseAgent",
            "deadline": "今天下午4点",
            "evidence_message_ids": ["m-owner"],
            "confidence": 0.95,
            "readiness_score": 91,
            "spec_readiness_score": 91,
            "is_runnable": True,
            "suggestion_ready": True,
            "dispatch_ready": True,
            "authorization_status": "verified",
            "missing_fields": [],
            "readiness_summary": "任务信息已基本完整。",
            "history": [{
                "at": "2026-07-16T10:00:00+08:00",
                "message_id": "m-owner",
                "event_type": "assign",
                "reason_codes": ["explicit_owner", "authorized_decision"],
                "authority_actor": "林悦",
            }],
        })
        snapshot = {
            "tasks": [task],
            "agentTasks": [],
            "groupMembers": [
                {"id": "user-lin-yue", "name": "林悦", "actor_type": "human", "decision_authority": True},
                {"id": "agent-release", "name": "ReleaseAgent", "actor_type": "agent"},
            ],
        }
        restored = TaskStateStore()

        restored.restore(snapshot)

        self.assertEqual(1, len(restored.agent_tasks))
        agent_task = restored.agent_tasks[0]
        self.assertEqual("task_report", agent_task["source_task_id"])
        self.assertEqual("ReleaseAgent", agent_task["target_agent"])
        self.assertEqual("ready_to_dispatch", agent_task["status"])
        self.assertEqual("create_agent_task", agent_task["decision_action"])

        restored.restore(restored.snapshot())
        self.assertEqual(1, len(restored.agent_tasks))

    def test_restore_creates_ready_to_plan_envelope_without_fake_owner(self) -> None:
        task = _new_task_record("task_migration", "会员画像迁移")
        task.update({
            "objective": "完成会员画像迁移",
            "deliverable": "切换包",
            "owner": None,
            "deadline": "周五 18 点",
            "evidence_message_ids": ["m-plan"],
            "confidence": 0.95,
            "readiness_score": 90,
            "spec_readiness_score": 90,
            "is_runnable": True,
            "suggestion_ready": True,
            "dispatch_ready": True,
            "authorization_status": "verified",
            "missing_fields": ["owner"],
            "readiness_summary": "任务规格完整，可以进入系统规划。",
            "user_execution_plan": {
                "origin": "user",
                "mode": "user_guided",
                "preserve_topology": True,
                "subtasks": [{
                    "id": "canary_validation",
                    "label": "Canary 验证",
                    "objective": "验证迁移结果",
                    "deliverable": "验证报告",
                    "assigned_agent": None,
                    "assignment_source": "unassigned",
                    "assignment_policy": "auto",
                    "assignment_evidence_message_ids": [],
                    "deps": [],
                    "acceptance_criteria": [],
                    "required_capabilities": ["migration_validation"],
                }],
            },
            "history": [{
                "at": "2026-07-23T10:00:00+08:00",
                "message_id": "m-plan",
                "event_type": "split",
                "reason_codes": [
                    "explicit_execution_plan",
                    "authorized_decision",
                ],
                "authority_actor": "项目负责人",
            }],
        })
        restored = TaskStateStore()

        restored.restore({
            "tasks": [task],
            "agentTasks": [],
            "groupMembers": [
                {
                    "id": "user-owner",
                    "name": "项目负责人",
                    "actor_type": "human",
                    "decision_authority": True,
                },
                {
                    "id": "agent-test",
                    "name": "TestAgent",
                    "actor_type": "agent",
                },
            ],
        })

        self.assertEqual(1, len(restored.agent_tasks))
        agent_task = restored.agent_tasks[0]
        self.assertIsNone(agent_task["target_agent"])
        self.assertEqual("ready_to_plan", agent_task["status"])
        self.assertTrue(agent_task["planning_ready"])
        self.assertFalse(agent_task["dispatch_ready"])

    def test_restore_downgrades_legacy_guided_bindings_to_preferences(self) -> None:
        restored = TaskStateStore()
        restored.restore({
            "tasks": [],
            "agentTasks": [{
                "id": "agent_task_legacy",
                "title": "迁移任务",
                "status": "ready_to_dispatch",
                "dispatch_ready": True,
                "suggestion_ready": True,
                "readiness_score": 90,
                "reason_codes": [
                    "explicit_owner",
                    "authorized_decision",
                ],
                "decision_reason": "restored runnable task already has an authorized Agent owner",
                "description": (
                    "已形成可执行任务，按用户指定的执行计划派发给各 Agent：\n"
                    "- 执行者：GeneralTaskAgent"
                ),
                "user_execution_plan": {
                    "origin": "user",
                    "mode": "user_guided",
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
                },
            }],
        })

        agent_task = restored.agent_tasks[0]
        subtask = agent_task["user_execution_plan"]["subtasks"][0]
        self.assertEqual("inferred_model", subtask["assignment_source"])
        self.assertEqual("preferred", subtask["assignment_policy"])
        self.assertEqual("ready_to_plan", agent_task["status"])
        self.assertTrue(agent_task["planning_ready"])
        self.assertFalse(agent_task["dispatch_ready"])
        self.assertNotIn("explicit_owner", agent_task["reason_codes"])
        self.assertIn("explicit_execution_plan", agent_task["reason_codes"])
        self.assertIn("由执行图逐节点分配", agent_task["description"])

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

    def test_build_state_summary_tolerates_sparse_persisted_task(self) -> None:
        self.store.tasks["task-sparse"] = {
            "id": "task-sparse",
            "title": "长期内容跟踪",
            "status": "active",
        }

        summary = self.store.build_state_summary()
        task = next(
            item for item in summary["tasks"] if item["id"] == "task-sparse"
        )

        self.assertIsNone(task["deadline"])
        self.assertIsNone(task["owner"])
        self.assertEqual([], task["participants"])
        self.assertEqual([], task["risks"])
        self.assertEqual([], task["dependencies"])
        self.assertEqual("normal", task["priority"])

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

    def test_candidate_strategy_refinement_supersedes_older_semantic_key_family(self) -> None:
        self.store.group_members = [{
            "name": "MigrationLead",
            "decision_authority": True,
        }]
        first = self.message("m-cutover-full", "MigrationLead")
        created = self.store.merge_intent(
            first,
            IntentResult(
                is_task_related=True,
                message_role_in_task="new_task",
                task_events=[TaskEvent(
                    event_type="create",
                    operation="propose_update",
                    affected_fields=["title", "execution_steps"],
                    link_type="new_intent",
                    formation_signal="task_proposed",
                    task_description=StructuredTaskDescription(
                        title="会员档案迁移",
                        execution_steps=["一次性全量切换"],
                    ),
                    field_mutations=[FieldMutation(
                        field="execution_steps",
                        operation="add",
                        semantic_key="cutover",
                        value_mode="exclusive",
                        conflict_group="migration_strategy",
                        value="一次性全量切换",
                        evidence_message_ids=[first.id],
                    )],
                    evidence_message_ids=[first.id],
                    reason_codes=["proposal_only"],
                    confidence=0.88,
                )],
            ),
            {"provider": "test", "model": "test"},
        )
        candidate_id = created["mergeActions"][0]["candidate_id"]
        final = self.message("m-cutover-canary", "MigrationLead")
        self.merge(final, TaskEvent(
            event_type="decision",
            operation="propose_update",
            affected_fields=["execution_steps"],
            link_type="candidate",
            link_id=candidate_id,
            task_description=StructuredTaskDescription(
                title="会员档案迁移",
                execution_steps=["先做 5% canary，验证后扩大"],
            ),
            field_mutations=[FieldMutation(
                field="execution_steps",
                operation="supersede",
                semantic_key="cutover_strategy",
                value_mode="exclusive",
                conflict_group="migration_strategy",
                value="先做 5% canary，验证后扩大",
                evidence_message_ids=[final.id],
            )],
            evidence_message_ids=[final.id],
            reason_codes=["authorized_decision"],
            confidence=0.96,
        ))

        description = self.store.candidates[0]["event"]["task_description"]
        self.assertNotIn("一次性全量切换", description["execution_steps"])
        self.assertEqual(["先做 5% canary，验证后扩大"], description["execution_steps"])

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
                formation_signal="task_rejected",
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
                formation_signal="task_rejected",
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

    def test_cancel_event_closes_candidate_when_redundant_rejection_signal_is_omitted(self) -> None:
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
                        title="Migration notice",
                        deliverable="Customer notice",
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
                task_description=StructuredTaskDescription(title="Migration notice"),
                evidence_message_ids=["m2"],
                reason_codes=[
                    "explicit_cancellation", "authorized_decision", "existing_candidate_match",
                ],
                confidence=0.96,
            ),
        )

        candidate = self.store.candidates[0]
        self.assertEqual("ignored", candidate["status"])
        self.assertEqual("task_rejected", candidate["formation_signal"])
        self.assertEqual(
            "mark_ignored",
            result["mergeActions"][0]["candidate_lifecycle_transition"],
        )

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
                formation_signal="task_rejected",
                task_description=StructuredTaskDescription(title="Migration"),
                evidence_message_ids=["m2"],
                reason_codes=["existing_candidate_match"],
                confidence=0.96,
            ),
        )

        self.assertEqual("mark_ignored", result["mergeActions"][0]["candidate_lifecycle_transition"])
        self.assertEqual("ignored", self.store.candidates[0]["status"])


if __name__ == "__main__":
    unittest.main()
