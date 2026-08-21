from __future__ import annotations

import unittest
from unittest.mock import patch

from gmagent.engine import (
    GMAgentEngine,
    _append_missing_guided_execution_steps,
    _agent_task_projection,
    _autonomy_risk_class,
    _enforce_collaboration_action,
    _enforce_downstream_impact_action,
    _enforce_group_safety_action,
    _enforce_intervention_obligation_policy,
    _enforce_routing_ambiguity_invariant,
    _enforce_unowned_privileged_dependency_reminder,
    _coalesce_overlapping_task_events,
    _capture_native_reducer_shadow,
    _distinct_task_act_tracks,
    _enrich_composite_task_evidence,
      _has_convergence_signal,
      _intervention_fingerprint,
    _infer_target_agent,
    _apply_group_autonomy_policy,
    _is_explicit_agent_dispatch,
    _is_natural_task_execution_commitment,
    _message_assigns_owner,
    _message_defines_execution_topology,
    _normalize_agent_task_action,
    _normalize_direct_goal_execution_lanes,
    _normalize_result_consistency,
    _normalize_single_explicit_deadline,
    _normalize_schedule_task_contract,
    _normalize_task_event_semantics,
    _prune_cross_track_execution_plan_leakage,
    _project_typed_message_facts_to_task_event,
    _reconcile_native_goal_terminal_projection,
    _reconcile_typed_cross_contract_confirmation,
    _restore_native_message_act_checkpoint,
    _restore_native_task_event_checkpoint,
    _reconcile_composite_task_policy,
    _reconcile_execution_plan_delta,
    _repair_authoritative_context_updates,
    _repair_authoritative_bundle_continuity,
    _repair_authorized_confirmation_to_existing_task,
    _repair_adjacent_formal_task_requirement_target,
    _repair_adjacent_formal_task_requirement_act,
    _repair_adjacent_goal_context_link,
    _repair_bundle_expansion_links,
    _repair_compound_independent_event_scope,
    _repair_explicit_independent_work_identity,
    _repair_distinct_communication_artifact_identity,
    _shape_composite_bundle_event,
    _repair_composite_task_milestone_deadlines,
    _repair_implementation_change_links,
    _repair_identity_sensitive_terminal_targets,
    _repair_natural_commitment_task_target,
    _repair_new_intent_continuation_links,
    _repair_missing_task_event_links,
    _reconcile_persistent_intervention_obligations,
    _restore_context_linked_blocker_event,
    _restore_context_linked_change_ticket_update,
    _restore_context_linked_resolution_event,
    _restore_explicit_dependency_work_track,
    _restore_material_incident_track,
    _repair_referenced_execution_plan_target,
    _restore_missing_authorized_composite_task_event,
    _restore_declared_work_plan_track,
    _restore_referenced_execution_plans,
    _route_batch_messages,
    _run_intent_postprocessor,
    _finalize_intent_trace,
    _finalize_native_reducer_shadow,
    _strip_repeated_event_content,
    _system_planning_root_event_indexes,
    _suppress_direct_goal_task_projection,
    _suppress_duplicate_bundle_child_facets,
    _suppress_mislinked_candidate_status_projection,
    _synthesize_bound_task_projection,
    _natural_commitment_authorizes_autonomous_dispatch,
    _typed_mutation_authorization_allows_task_commit,
    _typed_authorized_field_change,
    _is_low_risk_self_service_schedule_request,
)
from gmagent.execution_intent import has_explicit_execution_start_signal
from gmagent.pre_filter import prefilter_message
from gmagent.schema import (
    ChatMessage,
    CollaborationIntent,
    ContextLink,
    FieldMutation,
    GmAgentDecision,
    IntentResult,
    MessageAct,
    MessageFact,
    ModelExecutionDecision,
    StructuredTaskDescription,
    TaskEvent,
    UserExecutionPlan,
)
from gmagent.state_merger import (
    TaskStateStore,
    _reconcile_goal_candidate_lifecycle,
    _reconcile_work_intent_projections,
    _new_intent_conflicts_with_candidate,
    _new_task_record,
    _event_state_delta,
    _select_primary_agent_task_event_index,
)
from gmagent.task_delta_reducer import CanonicalFact, CanonicalTaskProjection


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

    def test_typed_authorized_named_agent_handoff_marks_atomic_dispatch(self) -> None:
        message = self.message("@GM 请立即派 DataOpsAgent 执行。")
        result = self.runnable_result()
        result.task_events[0].task_description.owner = "Finance"
        result.execution_decision = ModelExecutionDecision(
            action="execute_agent",
            request_target="agent",
            addressing_basis="explicit_agent_mention",
            kind="durable",
            reason_codes=["explicit_agent_request"],
            reason="The authorized actor directly requested Agent execution.",
            confidence=0.98,
        )
        meta = {"execution_decision_source": "message_act"}
        members = [
            {
                "id": "finance",
                "name": "Finance",
                "actor_type": "human",
                "role": "decision_maker",
                "decision_authority": True,
            },
            {
                "id": "data-agent",
                "name": "DataOpsAgent",
                "actor_type": "agent",
                "capabilities": ["data_analysis"],
            },
        ]

        _normalize_agent_task_action(
            result,
            {"matched_signals": ["agent_handoff"]},
            message,
            meta,
            group_members=members,
            formation_policy="auto_authorized",
        )

        self.assertEqual("create_agent_task", result.gm_agent_decision.action)
        self.assertEqual("DataOpsAgent", meta["explicit_execution_target"])
        self.assertEqual(
            "task_confirmed", result.task_events[0].formation_signal
        )
        self.assertEqual("Finance", result.task_events[0].owner)
        self.assertIn(
            "authorized_explicit_agent_handoff",
            result.task_events[0].reason_codes,
        )
        self.assertIn(
            "authorized_explicit_agent_handoff",
            result.gm_agent_decision.reason_codes,
        )

    def test_typed_generic_agent_handoff_uses_directory_match_for_atomic_dispatch(self) -> None:
        message = ChatMessage(
            id="m-generic-data-agent",
            groupId="engine-policy-test",
            author="值班-冉",
            authorId="incident-owner",
            text="@GM 先派数据 Agent，15 分钟内给我影响范围和最近 deploy。",
            timestamp="2026-07-23T14:05:00+08:00",
        )
        result = self.runnable_result()
        result.task_events[0].task_description.owner = None
        result.task_events[0].task_description.title = "结账接口 500 故障处置"
        result.task_events[0].task_description.deliverable = (
            "影响范围、开始时间和最近 deploy 分析结果"
        )
        result.execution_decision = ModelExecutionDecision(
            action="execute_agent",
            request_target="agent",
            addressing_basis="explicit_agent_mention",
            kind="durable",
            reason_codes=["gm_mention", "agent_handoff", "immediate_execution"],
            confidence=0.98,
        )
        meta = {"execution_decision_source": "message_act"}
        members = [
            {
                "id": "incident-owner",
                "name": "值班-冉",
                "actor_type": "human",
                "role": "incident_commander",
                "decision_authority": True,
            },
            {
                "id": "data-agent",
                "name": "数据运维助手",
                "actor_type": "agent",
                "metadata": {"capabilities": [{
                    "id": "data_analysis",
                    "name": "故障数据分析与影响范围定位",
                }]},
            },
        ]

        _normalize_agent_task_action(
            result,
            {"matched_signals": ["mention", "agent_handoff"]},
            message,
            meta,
            group_members=members,
            formation_policy="auto_authorized",
        )

        self.assertEqual("create_agent_task", result.gm_agent_decision.action)
        self.assertNotIn("explicit_execution_target", meta)
        self.assertEqual("数据运维助手", meta["suggested_target_agent"])
        self.assertEqual("task_confirmed", result.task_events[0].formation_signal)
        self.assertIn(
            "authorized_explicit_agent_handoff",
            result.task_events[0].reason_codes,
        )

    def test_typed_cross_contract_confirmation_accepts_colloquial_formation(self) -> None:
        message = self.message(
            "退款按发起退款时间算，最终字段和截止都确认，付费那份也建起来。"
        )
        result = IntentResult(
            is_task_related=True,
            message_acts=[MessageAct(
                act_type="confirm",
                semantic_kind="durable_work",
                operation="confirm",
                link_type="goal",
                link_id="goal-payment",
                evidence_message_ids=[message.id],
                confidence=0.9,
            )],
            task_events=[TaskEvent(
                event_type="decision",
                operation="require_confirmation",
                link_type="candidate",
                link_id="candidate-payment",
                formation_signal="task_confirmed",
                evidence_message_ids=[message.id],
                confidence=0.9,
            )],
            canonical_task_deltas=[{
                "link_type": "candidate",
                "link_id": "candidate-payment",
                "formation_signal": "task_confirmed",
            }],
        )
        meta: dict = {}

        _reconcile_typed_cross_contract_confirmation(result, message, meta)

        self.assertEqual([0], meta["cross_contract_confirmation"]["event_indexes"])

    def test_task_delta_cannot_self_assert_cross_contract_confirmation(self) -> None:
        message = self.message("只是继续补充退款口径。")
        result = IntentResult(
            is_task_related=True,
            task_events=[TaskEvent(
                event_type="update",
                operation="propose_update",
                link_type="candidate",
                link_id="candidate-payment",
                formation_signal="task_confirmed",
                evidence_message_ids=[message.id],
                confidence=0.9,
            )],
            canonical_task_deltas=[{
                "link_type": "candidate",
                "link_id": "candidate-payment",
                "formation_signal": "task_confirmed",
            }],
        )
        meta: dict = {}

        _reconcile_typed_cross_contract_confirmation(result, message, meta)

        self.assertNotIn("cross_contract_confirmation", meta)

    def test_durable_confirmation_accepts_explicit_task_request_reason_with_fields(self) -> None:
        message = self.message("最终字段和截止都确认，付费那份也建起来。")
        result = IntentResult(
            is_task_related=True,
            message_acts=[MessageAct(
                act_type="approve",
                semantic_kind="durable_work",
                operation="confirm",
                link_type="goal",
                link_id="goal-payment",
                evidence_message_ids=[message.id],
                confidence=0.95,
            )],
            task_events=[TaskEvent(
                event_type="decision",
                operation="require_confirmation",
                link_type="candidate",
                link_id="candidate-payment",
                formation_signal="task_confirmed",
                evidence_message_ids=[message.id],
                confidence=0.95,
            )],
            canonical_task_deltas=[{
                "event_type": "decision",
                "operation": "require_confirmation",
                "link_type": "candidate",
                "link_id": "candidate-payment",
                "formation_signal": "task_confirmed",
                "field_ops": [{
                    "field": "constraints",
                    "operation": "add",
                    "value": "退款按发起退款时间算",
                }],
                "reason_codes": [
                    "explicit_task_request",
                    "authorized_decision",
                ],
            }],
        )
        meta: dict = {}

        _reconcile_typed_cross_contract_confirmation(result, message, meta)

        self.assertEqual(
            [0],
            meta["cross_contract_confirmation"]["event_indexes"],
        )

    def test_field_confirmation_cannot_become_task_formation(self) -> None:
        message = self.message("可以，就这三场，每场先提三条真洞察。")
        result = IntentResult(
            is_task_related=True,
            message_acts=[MessageAct(
                act_type="confirm",
                semantic_kind="durable_work",
                operation="confirm",
                link_type="goal",
                link_id="goal-summit",
                evidence_message_ids=[message.id],
                confidence=0.9,
            )],
            task_events=[TaskEvent(
                event_type="decision",
                operation="require_confirmation",
                link_type="candidate",
                link_id="candidate-summit",
                formation_signal="task_confirmed",
                evidence_message_ids=[message.id],
                confidence=0.9,
            )],
            canonical_task_deltas=[{
                "link_type": "candidate",
                "link_id": "candidate-summit",
                "formation_signal": "task_confirmed",
                "field_ops": [{
                    "field": "scope",
                    "operation": "set",
                    "value": "三场峰会",
                }],
                "reason_codes": [
                    "explicit_confirmation",
                    "authorized_decision",
                    "consensus_reached",
                ],
            }],
        )
        meta: dict = {}

        _reconcile_typed_cross_contract_confirmation(result, message, meta)

        self.assertNotIn("cross_contract_confirmation", meta)
        self.assertEqual(
            [],
            meta["cross_contract_confirmation_assessment"][
                "formation_evidence_indexes"
            ],
        )

    def test_task_update_confirmation_cannot_authorize_work_formation(self) -> None:
        message = self.message(
            "就这么办：今晚不全量，10% 继续观察，支付和登录都要回归。"
        )
        result = IntentResult(
            is_task_related=True,
            message_acts=[MessageAct(
                act_type="approve",
                semantic_kind="task_update",
                operation="confirm",
                link_type="goal",
                link_id="goal-release",
                evidence_message_ids=[message.id],
                confidence=0.92,
            )],
            task_events=[TaskEvent(
                event_type="decision",
                operation="require_confirmation",
                link_type="candidate",
                link_id="candidate-release",
                formation_signal="task_confirmed",
                evidence_message_ids=[message.id],
                confidence=0.95,
            )],
            canonical_task_deltas=[{
                "link_type": "goal",
                "link_id": "goal-release",
                "formation_signal": "task_confirmed",
                "field_ops": [{
                    "field": "constraints",
                    "operation": "set",
                    "value": "今晚不全量，保留 10% 灰度",
                }],
                "reason_codes": [
                    "explicit_task_confirmation",
                    "authorized_decision",
                ],
            }],
        )
        meta: dict = {}

        _reconcile_typed_cross_contract_confirmation(result, message, meta)

        self.assertNotIn("cross_contract_confirmation", meta)
        self.assertEqual(
            0,
            meta["cross_contract_confirmation_assessment"]["confirming_act_count"],
        )

    def test_cross_contract_confirmation_uses_captured_contract_if_runtime_shadow_is_empty(self) -> None:
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="decision",
            message_acts=[MessageAct(
                act_type="confirm",
                semantic_kind="durable_work",
                operation="confirm",
                link_type="goal",
                link_id="goal-payment",
                goal="付费漏斗",
                evidence_message_ids=["m-confirm-payment"],
                confidence=0.95,
            )],
            task_events=[TaskEvent(
                event_type="update",
                operation="require_confirmation",
                affected_fields=["deadline"],
                link_type="candidate",
                link_id="candidate-payment",
                formation_signal="task_confirmed",
                task_description=StructuredTaskDescription(
                    title="付费漏斗",
                    deadline="周五下班前",
                ),
                evidence_message_ids=["m-confirm-payment"],
                confidence=0.95,
            )],
        )
        meta = {
            "task_delta_contract": {
                "source": "native_v3",
                "deltas": [{
                    "link_type": "candidate",
                    "link_id": "candidate-payment",
                    "formation_signal": "task_confirmed",
                }],
            },
        }
        message = ChatMessage(
            id="m-confirm-payment",
            groupId="g-confirm",
            author="支付-赵",
            text="那份也建起来。",
            timestamp="2026-08-17T10:00:00+08:00",
        )

        _reconcile_typed_cross_contract_confirmation(result, message, meta)

        self.assertEqual(
            [0],
            meta["cross_contract_confirmation"]["event_indexes"],
        )

    def test_authorized_typed_request_forms_exact_goal_candidate_lineage(self) -> None:
        message = self.message("另外把内部复盘挪到下周一十点，屋子和人不变。")
        result = IntentResult(
            is_task_related=True,
            message_acts=[MessageAct(
                act_type="request",
                semantic_kind="task_update",
                operation="refine",
                link_type="goal",
                link_id="goal-review",
                evidence_message_ids=[message.id],
                confidence=0.95,
            )],
            task_events=[TaskEvent(
                event_type="update",
                operation="propose_update",
                link_type="candidate",
                link_id="candidate-review",
                formation_signal="none",
                task_description=StructuredTaskDescription(
                    title="内部复盘改期",
                ),
                evidence_message_ids=[message.id],
                reason_codes=["authorized_decision"],
                confidence=0.95,
            )],
            canonical_task_deltas=[{
                "event_type": "update",
                "link_type": "candidate",
                "link_id": "candidate-review",
                "formation_signal": "none",
                "field_ops": [{
                    "field": "execution_steps",
                    "operation": "supersede",
                    "value": "挪到下周一十点",
                }],
                "reason_codes": ["authorized_decision"],
            }],
        )
        meta = {
            "work_identity_envelope": {
                "eligible_goal_context_refs": [{
                    "id": "goal-review",
                    "task_refs": [{
                        "type": "candidate",
                        "id": "candidate-review",
                    }],
                }],
            },
        }

        _reconcile_typed_cross_contract_confirmation(result, message, meta)

        self.assertEqual(
            [0],
            meta["cross_contract_confirmation"]["event_indexes"],
        )
        self.assertEqual(
            "task_confirmed",
            result.canonical_task_deltas[0]["formation_signal"],
        )
        self.assertEqual(
            "task_confirmed", result.task_events[0].formation_signal,
        )

    def test_autonomy_risk_inherits_effect_from_exact_work_lineage(self) -> None:
        result = self.runnable_result()
        result.message_acts = []
        result.task_events[0].link_type = "candidate"
        result.task_events[0].link_id = "candidate-access-help"
        store = TaskStateStore()
        store.candidates = [{
            "id": "candidate-access-help",
            "work_intent_id": "work-intent-access-help",
        }]
        store.goal_tracks = [{
            "id": "goal-access-help",
            "work_intent_id": "work-intent-access-help",
            "requested_effect": "reversible",
            "status": "authorized",
        }]

        self.assertEqual(
            "low",
            _autonomy_risk_class(
                result,
                state_store=store,
                candidate_context=store.candidates,
            ),
        )

    @staticmethod
    def mutation_commit_meta() -> dict:
        return {
            "mutation_authorization": {
                "commands": [{
                    "source_delta_index": 0,
                    "identity_verdict": "resolved_exact",
                    "eligible_for_reducer": True,
                    "authority_verified": True,
                    "accepted_ops": [{"field": "deadline"}],
                    "competing_ops": [],
                    "rejected_ops": [],
                    "lifecycle_verdict": "none",
                    "user_execution_plan_verdict": "none",
                }],
            },
        }

    def test_typed_mutation_authority_separates_policy_commit_from_ambiguity(self) -> None:
        result = self.runnable_result()
        result.task_events[0].operation = "propose_update"
        result.task_events[0].formation_signal = "task_confirmed"
        meta = self.mutation_commit_meta()

        self.assertTrue(
            _typed_mutation_authorization_allows_task_commit(result, meta)
        )

        result.task_events[0].formation_signal = "none"
        self.assertTrue(
            _typed_mutation_authorization_allows_task_commit(result, meta)
        )

        result.task_events[0].operation = "require_confirmation"
        self.assertTrue(
            _typed_mutation_authorization_allows_task_commit(result, meta)
        )

        result.task_events[0].reason_codes.append(
            "requires_human_confirmation"
        )
        self.assertFalse(
            _typed_mutation_authorization_allows_task_commit(result, meta)
        )

    def test_typed_commit_authority_avoids_redundant_autonomy_confirmation(self) -> None:
        message = ChatMessage(
            id="m-authorized-final-fields",
            groupId="engine-policy-test",
            author="项目负责人",
            authorId="project-owner",
            text=(
                "今天下班前给结论，范围只看测试租户，"
                "request id 私下传，群里不要出现完整 token。"
            ),
            timestamp="2026-08-17T10:00:00+08:00",
        )
        result = self.runnable_result()
        event = result.task_events[0]
        event.operation = "propose_update"
        event.formation_signal = "task_confirmed"
        event.task_description.owner = None
        event.reason_codes = [
            "authorized_decision",
            "existing_candidate_match",
        ]
        meta = self.mutation_commit_meta()
        candidate = {
            "id": "candidate_1",
            "status": "pending",
            "event": event.model_dump(),
        }
        members = [
            {
                "id": "project-owner",
                "name": "项目负责人",
                "actor_type": "human",
                "decision_authority": True,
            },
            {
                "id": "data-agent",
                "name": "DataOpsAgent",
                "actor_type": "agent",
            },
        ]

        _normalize_agent_task_action(
            result,
            {"matched_signals": ["deadline", "deliverable"]},
            message,
            meta,
            candidate_context=[candidate],
            group_members=members,
            formation_policy="auto_authorized",
        )

        self.assertEqual("create_agent_task", result.gm_agent_decision.action)
        self.assertFalse(result.should_gm_agent_speak)
        self.assertIn(
            "autonomous_safe_execution",
            result.gm_agent_decision.reason_codes,
        )
        self.assertEqual(
            "authorized_natural_commitment_defaulted_to_system_planning",
            meta["decision_override"],
        )

        _enforce_intervention_obligation_policy(
            result,
            message,
            meta,
            group_members=members,
            formation_policy="auto_authorized",
        )

        self.assertEqual("create_agent_task", result.gm_agent_decision.action)
        self.assertEqual(
            "allow_dispatch",
            meta["execution_effect_policy"]["action"],
        )
        self.assertTrue(
            meta["execution_effect_policy"]["evidence"][
                "mutationCommitAuthorized"
            ]
        )

    def test_native_reducer_is_canonical_effect_authority(self) -> None:
        store = TaskStateStore()
        store.candidates = [{
            "id": "candidate-1",
            "status": "pending",
            "event": {
                "task_description": {
                    "title": "上线准备包",
                    "constraints": ["仅使用周六版本"],
                }
            },
        }]
        event = TaskEvent(
            event_type="update",
            operation="propose_update",
            affected_fields=["risk"],
            link_type="candidate",
            link_id="candidate-1",
            task_description=StructuredTaskDescription(
                risks=["旧二维码可能误用"],
            ),
            field_mutations=[FieldMutation(
                field="risks",
                operation="add",
                semantic_key="campaign.old_qr",
                value="旧二维码可能误用",
                evidence_message_ids=["m1"],
            )],
            evidence_message_ids=["m1"],
            confidence=0.9,
        )

        result = IntentResult(
            task_events=[event],
            gm_agent_decision=GmAgentDecision(action="silence"),
        )
        meta = {
            "action_authority": "deterministic_policy",
            "task_delta_contract": {
                "source": "native_v3",
                "deltas": [{
                    "event_type": "update",
                    "operation": "propose_update",
                    "link_type": "candidate",
                    "link_id": "candidate-1",
                    "work_relation": "same_work",
                    "parent_link_type": None,
                    "parent_link_id": None,
                    "task_kind": "coordination_project",
                    "formation_signal": "none",
                    "field_ops": [{
                        "field": "risk",
                        "operation": "add",
                        "value": "旧二维码可能误用",
                        "semantic_key": "campaign.old_qr",
                        "conflict_key": None,
                        "target_fact_ids": [],
                        "evidence_message_ids": ["m1"],
                        "reason": "",
                    }],
                    "user_execution_plan": None,
                    "evidence_message_ids": ["m1"],
                    "reason_codes": [],
                    "reason_summary": "",
                    "confidence": 0.9,
                }],
            },
        }

        _capture_native_reducer_shadow(result, store, meta)
        _finalize_native_reducer_shadow(result, meta)

        shadow = meta["native_reducer_shadow"]
        self.assertTrue(shadow["effect_authority"])
        self.assertEqual("native_authorized_reducer", shadow["mode"])
        self.assertTrue(shadow["deterministic"])
        self.assertEqual(
            "resolved_exact",
            shadow["work_items"][0]["identity_status"],
        )
        self.assertEqual(
            "deterministic_policy",
            shadow["policy"]["authority"],
        )
        authorization = meta["mutation_authorization"]
        self.assertEqual("typed-directory-v1", authorization["policy_version"])
        self.assertEqual(1, authorization["accepted_operation_count"])
        self.assertEqual(0, authorization["competing_operation_count"])
        self.assertEqual(0, authorization["rejected_operation_count"])

    def test_native_goal_formation_forks_exact_canonical_facts(self) -> None:
        store = TaskStateStore()
        store.group_members = [{
            "name": "Finance",
            "actorType": "human",
            "decisionAuthority": True,
            "roles": ["decision_maker"],
        }]
        store.goal_tracks = [{
            "id": "goal-403",
            "status": "waiting",
            "semantic_kind": "diagnostic_request",
        }]
        source = CanonicalTaskProjection(
            collection_facts={
                "risk": [CanonicalFact(
                    id="goal-risk-403",
                    field="risk",
                    semantic_key="permission_scope",
                    value="service-account 可能缺少 agent:register scope",
                    evidence_message_ids=["m0"],
                )],
            },
            revision=3,
        )
        store.canonical_work_projections["goal:goal-403"] = (
            source.model_dump(mode="json")
        )
        native_delta = {
            "event_type": "update",
            "operation": "require_confirmation",
            "link_type": "goal",
            "link_id": "goal-403",
            "work_relation": "same_work",
            "parent_link_type": None,
            "parent_link_id": None,
            "task_kind": "access_operation",
            "formation_signal": "task_confirmed",
            "field_ops": [{
                "field": "deliverable",
                "operation": "set",
                "value": "Agent 注册 403 排障与接入说明",
                "semantic_key": "deliverable",
                "conflict_key": "scalar:deliverable",
                "target_fact_ids": [],
                "evidence_message_ids": ["m1"],
                "reason": "形成可交付产物",
            }],
            "user_execution_plan": None,
            "evidence_message_ids": ["m1"],
            "reason_codes": ["authorized_decision"],
            "reason_summary": "确认任务形成",
            "confidence": 0.95,
        }
        result = IntentResult(
            is_task_related=True,
            task_events=[TaskEvent(
                event_type="update",
                operation="require_confirmation",
                affected_fields=["deliverable"],
                link_type="new_intent",
                task_kind="access_operation",
                formation_signal="task_confirmed",
                task_description=StructuredTaskDescription(
                    title="Agent 注册 403 排障与接入说明",
                    deliverable="Agent 注册 403 排障与接入说明",
                ),
                evidence_message_ids=["m1"],
                reason_codes=["authorized_decision"],
                confidence=0.95,
            )],
            canonical_task_deltas=[native_delta],
            gm_agent_decision=GmAgentDecision(action="silence"),
        )
        meta = {
            "task_delta_contract": {
                "source": "native_v3",
                "deltas": [native_delta],
            },
            "work_identity_resolution": [{
                "event_index": 0,
                "outcome": "preserved_exact_goal_formation_shell",
                "resolved_link_type": "new_intent",
                "resolved_link_id": None,
            }],
        }

        _capture_native_reducer_shadow(
            result,
            store,
            meta,
            message=self.message("确认形成排障任务"),
        )

        work = meta["native_reducer_shadow"]["work_items"][0]
        self.assertTrue(work["formation_seeded"])
        self.assertEqual(
            "Agent 注册 403 排障与接入说明",
            work["projection"]["scalar_values"]["title"],
        )
        self.assertEqual(
            ["service-account 可能缺少 agent:register scope"],
            work["projection"]["collection_values"]["risk"],
        )
        self.assertEqual(
            "goal:goal-403",
            meta["canonical_formation_seeds"][0]["sourceWorkKey"],
        )

    def test_native_direct_path_bypasses_legacy_postprocessors(self) -> None:
        engine = GMAgentEngine()
        message = self.message("请整理一份上线清单，周五前给我。")
        engine.store.add_message(message)
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="new_task",
            task_events=[TaskEvent(
                event_type="create",
                operation="require_confirmation",
                link_type="new_intent",
                work_relation="independent_work",
                task_kind="coordination_project",
                formation_signal="task_proposed",
                affected_fields=["title", "deadline"],
                task_description=StructuredTaskDescription(
                    title="上线清单",
                    deadline="周五 18:00",
                ),
                evidence_message_ids=[message.id],
                confidence=0.95,
            )],
            canonical_task_deltas=[{
                "event_type": "create",
                "operation": "require_confirmation",
                "link_type": "new_intent",
                "link_id": None,
                "work_relation": "independent_work",
                "parent_link_type": None,
                "parent_link_id": None,
                "task_kind": "coordination_project",
                "formation_signal": "task_proposed",
                "field_ops": [
                    {
                        "field": "title",
                        "operation": "set",
                        "value": "上线清单",
                        "semantic_key": "task.title",
                        "conflict_key": "scalar:title",
                        "target_fact_ids": [],
                        "evidence_message_ids": [message.id],
                        "reason": "",
                    },
                    {
                        "field": "deadline",
                        "operation": "set",
                        "value": "周五 18:00",
                        "semantic_key": "task.deadline",
                        "conflict_key": "scalar:deadline",
                        "target_fact_ids": [],
                        "evidence_message_ids": [message.id],
                        "reason": "",
                    },
                ],
                "user_execution_plan": None,
                "evidence_message_ids": [message.id],
                "reason_codes": ["explicit_task_request"],
                "reason_summary": "",
                "confidence": 0.95,
            }],
            canonical_collaboration_signal={"kind": "none"},
            gm_agent_decision=GmAgentDecision(action="silence"),
        )
        meta = {"intent_contract_version": "3.0"}

        with patch.dict(
            "os.environ",
            {
                # Deprecated migration flags cannot demote the native path.
                "GM_NATIVE_BYPASS_LEGACY_POSTPROCESSORS": "0",
                "GM_NATIVE_REDUCER_EFFECT_AUTHORITY": "0",
            },
        ):
            analysis = engine._apply_intent_result(
                message,
                prefilter_message(message),
                result,
                meta,
            )

        assert analysis["model"]["native_direct_path"]["enabled"] is True
        assert analysis["model"].get("postprocessor_audit", []) == []
        assert analysis["model"]["native_reducer_shadow"]["deterministic"] is True
        assert analysis["model"]["policy_compiler"]["authority"] == (
            "deterministic_policy"
        )
        commit = analysis["model"]["canonical_reducer_commit"]
        assert commit["mode"] == "canonical_fact_authority"
        assert commit["effect_authority"] is True
        assert commit["executor"] == "native_effect_executor.v1"
        assert analysis["model"]["effect_executor"]["status"] == "committed"
        assert len(commit["stored_keys"]) == 1
        canonical_key = commit["stored_keys"][0]
        assert canonical_key.startswith("candidate:")
        assert engine.store.canonical_work_projections[canonical_key][
            "scalar_values"
        ]["deadline"] == "周五 18:00"
        restored = TaskStateStore()
        restored.restore(engine.store.snapshot())
        assert restored.canonical_work_projections == (
            engine.store.canonical_work_projections
        )

    def test_native_child_without_exact_parent_is_quarantined_not_failed(self) -> None:
        engine = GMAgentEngine()
        message = self.message("那个再加一个按地区的切片，可以吗？")
        engine.store.add_message(message)
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="ask_help",
            task_events=[TaskEvent(
                event_type="create",
                operation="propose_update",
                link_type="new_intent",
                work_relation="child_work",
                parent_link_type=None,
                parent_link_id=None,
                task_kind="data_analysis",
                formation_signal="task_proposed",
                affected_fields=["title", "deliverable"],
                task_description=StructuredTaskDescription(
                    title="按地区切片",
                    deliverable="按地区切片",
                ),
                evidence_message_ids=[message.id],
                confidence=0.82,
            )],
            canonical_task_deltas=[{
                "event_type": "create",
                "operation": "propose_update",
                "link_type": "new_intent",
                "link_id": None,
                "work_relation": "child_work",
                "parent_link_type": None,
                "parent_link_id": None,
                "task_kind": "data_analysis",
                "formation_signal": "task_proposed",
                "field_ops": [
                    {
                        "field": "title",
                        "operation": "set",
                        "value": "按地区切片",
                        "semantic_key": "task.title",
                        "conflict_key": None,
                        "target_fact_ids": [],
                        "evidence_message_ids": [message.id],
                        "reason": "指代目标不明确",
                    },
                    {
                        "field": "deliverable",
                        "operation": "set",
                        "value": "按地区切片",
                        "semantic_key": "task.deliverable",
                        "conflict_key": None,
                        "target_fact_ids": [],
                        "evidence_message_ids": [message.id],
                        "reason": "指代目标不明确",
                    },
                ],
                "user_execution_plan": None,
                "evidence_message_ids": [message.id],
                "reason_codes": ["blocking_ambiguity"],
                "reason_summary": "无法确定切片属于哪个工作",
                "confidence": 0.82,
            }],
            canonical_collaboration_signal={
                "kind": "blocking_ambiguity",
                "target_user": None,
                "target_scope": "group",
                "urgency": "medium",
                "work_ref_type": "none",
                "work_ref_id": None,
                "task_delta_index": None,
                "blocking_fields": ["scope"],
                "evidence_message_ids": [message.id],
                "reason_codes": ["blocking_ambiguity"],
                "reason": "无法确定需要增加切片的工作",
                "confidence": 0.9,
            },
            gm_agent_decision=GmAgentDecision(action="silence"),
        )

        with patch.dict(
            "os.environ",
            {"GM_NATIVE_BYPASS_LEGACY_POSTPROCESSORS": "1"},
        ):
            analysis = engine._apply_intent_result(
                message,
                prefilter_message(message),
                result,
                {"intent_contract_version": "3.0"},
            )

        assert engine.store.candidates == []
        assert engine.store.tasks == {}
        unresolved = analysis["model"]["unresolved_observation"]
        assert unresolved["state_projection_suppressed"] is True
        assert unresolved["suppressed_task_events"][0]["parent_link_id"] is None
        resolution = analysis["model"]["work_identity_resolution"][0]
        assert resolution["outcome"] == "invalid_child_parent_unresolved"

    def test_auto_authorized_policy_can_execute_low_risk_unaddressed_work(self) -> None:
        message = self.message("请在周五前形成订单对账报告，覆盖订单和退款，财务确认差异说明。")
        result = self.runnable_result()
        result.message_acts = [MessageAct(
            act_type="request",
            semantic_kind="durable_work",
            operation="open",
            link_type="new_goal",
            goal_key="reconciliation",
            goal="形成订单对账报告",
            requested_effect="reversible",
            durability="durable",
            evidence_message_ids=[message.id],
            confidence=0.95,
        )]
        meta: dict = {}

        applied = _apply_group_autonomy_policy(
            result,
            message,
            meta,
            formation_policy="auto_authorized",
            authorized_actor=True,
            state_store=None,
            candidate_context=None,
            group_members=[],
        )

        self.assertTrue(applied)
        self.assertEqual("create_agent_task", result.gm_agent_decision.action)
        self.assertIn("autonomous_safe_execution", result.gm_agent_decision.reason_codes)
        self.assertEqual("execute", meta["autonomy_policy"]["outcome"])

    def test_typed_child_work_cannot_become_a_top_level_agent_task(self) -> None:
        message = self.message("客服先写定向说明，作为退款恢复任务的一部分。")
        result = self.runnable_result()
        child = result.task_events[0]
        child.work_relation = "child_work"
        child.parent_link_type = "candidate"
        child.parent_link_id = "candidate-refund"
        result.gm_agent_decision.action = "create_agent_task"
        result.gm_agent_decision.message_draft = "已经单独创建客服通知任务。"
        meta: dict = {}

        applied = _apply_group_autonomy_policy(
            result,
            message,
            meta,
            formation_policy="auto_authorized",
            authorized_actor=True,
            state_store=None,
            candidate_context=None,
            group_members=[{
                "id": "refund-agent",
                "name": "退款处置助手",
                "actor_type": "agent",
            }],
        )

        self.assertTrue(applied)
        self.assertEqual("silence", result.gm_agent_decision.action)
        self.assertFalse(result.should_gm_agent_speak)
        self.assertEqual(
            "child_work_recorded_for_parent_planning",
            meta["autonomy_policy"]["outcome"],
        )

    def test_primary_execution_envelope_excludes_typed_child_work(self) -> None:
        child = self.runnable_result().task_events[0]
        child.work_relation = "child_work"
        child.parent_link_type = "candidate"
        child.parent_link_id = "candidate-refund"
        parent = self.runnable_result().task_events[0]
        parent.work_relation = "same_work"
        parent.link_type = "candidate"
        parent.link_id = "candidate-refund"

        self.assertEqual(
            1,
            _select_primary_agent_task_event_index([child, parent]),
        )
        self.assertIsNone(_select_primary_agent_task_event_index([child]))

    def test_task_state_separates_human_accountability_from_agent_execution(self) -> None:
        store = TaskStateStore(group_members=[
            {"id": "human-support", "name": "客服负责人", "actor_type": "human"},
            {"id": "agent-refund", "name": "退款统筹助手", "actor_type": "agent"},
        ])
        store.tasks["task-refund"] = _new_task_record(
            "task-refund",
            "退款异常恢复",
        )
        human_event = TaskEvent(
            event_type="assign",
            operation="commit_update",
            link_type="task",
            link_id="task-refund",
            task_description=StructuredTaskDescription(
                title="退款异常恢复",
                owner="客服负责人",
            ),
            evidence_message_ids=["m1"],
            confidence=0.95,
        )
        agent_event = TaskEvent(
            event_type="assign",
            operation="commit_update",
            link_type="task",
            link_id="task-refund",
            task_description=StructuredTaskDescription(
                title="退款异常恢复",
                owner="退款统筹助手",
            ),
            evidence_message_ids=["m2"],
            confidence=0.95,
        )

        store._commit_event(
            self.message("客服负责人牵头"),
            human_event,
            _event_state_delta(human_event),
            {},
        )
        task, _changes, _created = store._commit_event(
            ChatMessage(
                id="m2",
                groupId="engine-policy-test",
                author="Finance",
                text="退款统筹助手执行",
                timestamp="2026-07-13T00:01:00Z",
            ),
            agent_event,
            _event_state_delta(agent_event),
            {},
        )

        self.assertEqual("客服负责人", task["accountable_owner"])
        self.assertEqual("退款统筹助手", task["execution_owner"])

    def test_authorized_bounded_commitment_can_execute_when_effect_is_unspecified(self) -> None:
        message = self.message(
            "就这样推进：一点半先更客户，dry-run 通过再恢复，最后统一留档。"
        )
        result = self.runnable_result()
        result.message_acts = []
        result.canonical_collaboration_signal = {"kind": "none"}
        result.task_events[0].formation_signal = "task_confirmed"
        result.task_events[0].reason_codes.extend([
            "explicit_task_request",
            "authorized_decision",
        ])
        meta: dict = {}

        applied = _apply_group_autonomy_policy(
            result,
            message,
            meta,
            formation_policy="auto_authorized",
            authorized_actor=True,
            state_store=None,
            candidate_context=None,
            group_members=[{
                "id": "data-agent",
                "name": "DataOpsAgent",
                "actor_type": "agent",
            }],
        )

        self.assertTrue(applied)
        self.assertEqual("create_agent_task", result.gm_agent_decision.action)
        self.assertEqual("unknown", meta["autonomy_policy"]["risk"])
        self.assertEqual("execute", meta["autonomy_policy"]["outcome"])

    def test_typed_candidate_confirmation_is_a_work_request_for_autonomy(self) -> None:
        message = self.message(
            "一点半先更客户，三单 dry-run 通过再恢复，14:30 前收齐留档。"
        )
        result = self.runnable_result()
        result.message_role_in_task = "decision"
        result.task_events[0].task_description.owner = None
        result.task_events[0].formation_signal = "task_confirmed"
        result.task_events[0].reason_codes = [
            "explicit_task_formation",
            "authorized_decision",
        ]
        result.message_acts = [MessageAct(
            act_type="confirm",
            semantic_kind="durable_work",
            operation="confirm",
            link_type="goal",
            link_id="goal-refund",
            goal="处置退款异常",
            requested_effect="reversible",
            durability="durable",
            evidence_message_ids=[message.id],
            confidence=0.95,
        )]
        meta: dict = {}

        applied = _apply_group_autonomy_policy(
            result,
            message,
            meta,
            formation_policy="auto_authorized",
            authorized_actor=True,
            state_store=None,
            candidate_context=None,
            group_members=[{
                "id": "refund-agent",
                "name": "退款处置统筹助手",
                "actor_type": "agent",
            }],
        )

        self.assertTrue(applied)
        self.assertEqual("create_agent_task", result.gm_agent_decision.action)
        self.assertEqual("execute", meta["autonomy_policy"]["outcome"])

    def test_authorized_task_delta_confirmation_outranks_redundant_act_label(self) -> None:
        message = self.message(
            "就这样推进：一点半先更客户，三单 dry-run 通过再恢复，14:30 前收齐留档。"
        )
        result = self.runnable_result()
        result.message_role_in_task = "decision"
        result.task_events[0].task_description.owner = None
        result.task_events[0].formation_signal = "task_confirmed"
        result.task_events[0].reason_codes = [
            "authorized_decision",
            "existing_candidate_match",
        ]
        # The provider may describe the same turn as a local refinement in
        # MessageAct.  That redundant label must not veto an exact, fully
        # authorized TaskDelta confirmation.
        result.message_acts = [MessageAct(
            act_type="confirm",
            semantic_kind="task_update",
            operation="refine",
            link_type="goal",
            link_id="goal-refund",
            evidence_message_ids=[message.id],
            confidence=0.95,
        )]
        meta = self.mutation_commit_meta()

        applied = _apply_group_autonomy_policy(
            result,
            message,
            meta,
            formation_policy="auto_authorized",
            authorized_actor=True,
            state_store=None,
            candidate_context=None,
            group_members=[{
                "id": "refund-agent",
                "name": "退款处置统筹助手",
                "actor_type": "agent",
            }],
        )

        self.assertTrue(applied)
        self.assertEqual("create_agent_task", result.gm_agent_decision.action)
        self.assertEqual("execute", meta["autonomy_policy"]["outcome"])

    def test_typed_authority_acceptance_resolves_field_without_model_reason_code(self) -> None:
        meta = {
            "mutation_authorization": {
                "commands": [{
                    "source_delta_index": 0,
                    "identity_verdict": "resolved_exact",
                    "authority_verified": True,
                    "eligible_for_reducer": True,
                    "accepted_ops": [{"field": "deadline"}],
                    "competing_ops": [],
                    "rejected_ops": [],
                }],
            },
        }

        self.assertTrue(_typed_authorized_field_change(meta, {"deadline"}))
        self.assertFalse(_typed_authorized_field_change(meta, {"scope"}))

    def test_early_task_proposal_waits_for_contract_before_agent_suggestion(self) -> None:
        message = self.message(
            "这个需求得一起评估下，谁能帮我看？想做个专门盯科技峰会的东西。"
        )
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="ask_help",
            task_events=[TaskEvent(
                event_type="create",
                operation="propose_update",
                affected_fields=["title", "objective", "deliverable"],
                link_type="new_intent",
                formation_signal="task_proposed",
                task_description=StructuredTaskDescription(
                    title="科技峰会信息洞察",
                    objective="为软文准备素材",
                    deliverable="科技峰会公开信息素材",
                ),
                evidence_message_ids=[message.id],
                reason_codes=["explicit_task_request", "explicit_deliverable"],
                confidence=0.92,
            )],
            message_acts=[MessageAct(
                act_type="request",
                semantic_kind="durable_work",
                operation="open",
                link_type="new_goal",
                goal_key="conference_insight",
                goal="科技峰会信息洞察",
                requested_effect="reversible",
                durability="durable",
                evidence_message_ids=[message.id],
                confidence=0.92,
            )],
            gm_agent_decision=GmAgentDecision(
                action="suggest_agent_task",
                message_draft="可以交给 Agent。",
                confidence=0.8,
            ),
        )
        meta: dict = {}

        applied = _apply_group_autonomy_policy(
            result,
            message,
            meta,
            formation_policy="assisted",
            authorized_actor=False,
            state_store=None,
            candidate_context=None,
            group_members=[{
                "id": "agent-insight",
                "displayName": "科技洞察助手",
                "actorType": "agent",
                "metadata": {"capabilities": [{"name": "科技峰会公开信息洞察"}]},
            }],
        )

        self.assertTrue(applied)
        self.assertEqual("silence", result.gm_agent_decision.action)
        self.assertFalse(result.should_gm_agent_speak)
        self.assertEqual("record", meta["autonomy_policy"]["outcome"])

    def test_native_mature_task_proposal_enters_autonomy_without_message_act(self) -> None:
        message = self.message(
            "竞品那条周五 17 点前一张表和三条容错建议即可，范围和交付都定了。"
        )
        result = self.runnable_result()
        event = result.task_events[0]
        event.event_type = "update"
        event.operation = "propose_update"
        event.formation_signal = "task_proposed"
        event.reason_codes = ["existing_candidate_match"]
        event.task_description.owner = None
        event.task_description.deliverable = "一张竞品容错对照表与三条容错建议"
        event.task_description.deadline = "周五 17:00"
        event.task_description.acceptance_criteria = [
            "表格覆盖约定范围，并给出三条可操作建议"
        ]
        result.message_acts = []
        meta: dict = {}

        applied = _apply_group_autonomy_policy(
            result,
            message,
            meta,
            formation_policy="auto_authorized",
            authorized_actor=False,
            state_store=None,
            candidate_context=None,
            group_members=[{
                "id": "research-agent",
                "name": "调研助手",
                "actor_type": "agent",
            }],
        )

        self.assertTrue(applied)
        self.assertEqual("suggest_agent_task", result.gm_agent_decision.action)
        self.assertEqual("suggest_agent", result.gm_agent_decision.external_action)
        self.assertEqual("suggest", meta["autonomy_policy"]["outcome"])

    def test_native_confirmed_local_update_is_not_a_new_work_request(self) -> None:
        message = self.message("对，周六十点。周五那版先全部作废。")
        result = self.runnable_result()
        result.message_role_in_task = "decision"
        result.task_events[0].formation_signal = "task_confirmed"
        result.task_events[0].reason_codes = ["authorized_decision"]
        result.message_acts = []
        meta: dict = {}

        applied = _apply_group_autonomy_policy(
            result,
            message,
            meta,
            formation_policy="auto_authorized",
            authorized_actor=True,
            state_store=None,
            candidate_context=None,
            group_members=[{
                "id": "campaign-agent",
                "name": "活动统筹助手",
                "actor_type": "agent",
            }],
        )

        self.assertFalse(applied)
        self.assertEqual("silence", result.gm_agent_decision.action)

    def test_auto_authorized_policy_keeps_named_human_owner_in_control(self) -> None:
        message = self.message("确认订单对账报告由 Alice 负责，周五前交付。")
        result = self.runnable_result()
        result.task_events[0].task_description.owner = "Alice"
        result.task_events[0].formation_signal = "task_confirmed"
        result.task_events[0].reason_codes.extend([
            "explicit_task_request",
            "authorized_decision",
        ])
        result.message_acts = [MessageAct(
            act_type="request",
            semantic_kind="durable_work",
            operation="open",
            link_type="new_goal",
            goal_key="reconciliation",
            goal="形成订单对账报告",
            requested_effect="reversible",
            durability="durable",
            evidence_message_ids=[message.id],
            confidence=0.95,
        )]
        meta: dict = {}

        applied = _apply_group_autonomy_policy(
            result,
            message,
            meta,
            formation_policy="auto_authorized",
            authorized_actor=True,
            state_store=None,
            candidate_context=None,
            group_members=[
                {"id": "alice", "name": "Alice", "actor_type": "human"},
                {"id": "data-agent", "name": "DataOpsAgent", "actor_type": "agent"},
            ],
        )

        self.assertTrue(applied)
        self.assertEqual("silence", result.gm_agent_decision.action)
        self.assertEqual("human_owned_record", meta["autonomy_policy"]["outcome"])

    def test_auto_authorized_pilot_requires_suggestion_before_execution(self) -> None:
        message = self.message(
            "这周五前先给市场一版看看效果，能用我们再继续扩。"
        )
        result = self.runnable_result()
        result.task_events[0].task_description.owner = "DataOpsAgent"
        result.task_events[0].formation_signal = "task_confirmed"
        result.task_events[0].reason_codes.extend([
            "explicit_task_request",
            "authorized_decision",
        ])
        result.message_acts = [MessageAct(
            act_type="request",
            semantic_kind="durable_work",
            operation="open",
            link_type="new_goal",
            goal_key="pilot_brief",
            goal="形成市场试用简报",
            requested_effect="reversible",
            durability="durable",
            evidence_message_ids=[message.id],
            confidence=0.95,
        )]
        meta: dict = {}

        applied = _apply_group_autonomy_policy(
            result,
            message,
            meta,
            formation_policy="auto_authorized",
            authorized_actor=True,
            state_store=None,
            candidate_context=None,
            group_members=[
                {"id": "data-agent", "name": "DataOpsAgent", "actor_type": "agent"},
            ],
        )

        self.assertTrue(applied)
        self.assertEqual("suggest_agent_task", result.gm_agent_decision.action)
        self.assertEqual("suggest", meta["autonomy_policy"]["outcome"])

    def test_execution_advice_request_can_suggest_but_never_auto_dispatch(self) -> None:
        message = self.message(
            "信息已经齐了，可以交给合适的 Agent 执行，请先给出执行建议。"
        )
        result = self.runnable_result()
        result.message_role_in_task = "decision"
        result.task_events[0].formation_signal = "task_confirmed"
        result.message_acts = [MessageAct(
            act_type="request",
            semantic_kind="durable_work",
            operation="confirm",
            link_type="goal",
            link_id="goal-reconciliation",
            goal="形成订单对账报告",
            requested_effect="reversible",
            durability="durable",
            evidence_message_ids=[message.id],
            confidence=0.95,
        )]
        result.execution_decision = ModelExecutionDecision(
            action="skip",
            request_target="agent",
            addressing_basis="explicit_assistant_request",
            kind="advice",
            context_mode="full_context",
            reason="The user requested execution advice before dispatch.",
            confidence=0.96,
        )
        meta: dict = {}

        applied = _apply_group_autonomy_policy(
            result,
            message,
            meta,
            formation_policy="auto_authorized",
            authorized_actor=True,
            state_store=None,
            candidate_context=None,
            group_members=[{
                "id": "data-agent",
                "name": "DataOpsAgent",
                "actor_type": "agent",
            }],
        )

        self.assertTrue(applied)
        self.assertEqual("suggest_agent_task", result.gm_agent_decision.action)
        self.assertEqual("suggest_agent", result.gm_agent_decision.external_action)
        self.assertEqual("suggest", meta["autonomy_policy"]["outcome"])
        self.assertTrue(meta["autonomy_policy"]["executionAdviceOnly"])

    def test_local_task_update_confirmation_does_not_start_group_autonomy(self) -> None:
        message = self.message(
            "对，周六十点。周五那版先全部作废，别有人手快发出去了。"
        )
        result = self.runnable_result()
        result.message_role_in_task = "decision"
        result.task_events[0].formation_signal = "task_confirmed"
        result.task_events[0].reason_codes = [
            "explicit_decision",
            "authorized_decision",
        ]
        result.message_acts = [MessageAct(
            act_type="confirm",
            semantic_kind="task_update",
            operation="refine",
            link_type="goal",
            link_id="goal-campaign",
            evidence_message_ids=[message.id],
            confidence=0.95,
        )]
        meta: dict = {}

        applied = _apply_group_autonomy_policy(
            result,
            message,
            meta,
            formation_policy="auto_authorized",
            authorized_actor=True,
            state_store=None,
            candidate_context=None,
            group_members=[{
                "id": "campaign-agent",
                "name": "活动统筹助手",
                "actor_type": "agent",
            }],
        )

        self.assertFalse(applied)
        self.assertEqual("silence", result.gm_agent_decision.action)

    def test_unauthorized_explicit_agent_request_is_recorded_without_suggestion(self) -> None:
        message = self.message("我看信息差不多了，直接让数据运维助手跑吧。")
        result = self.runnable_result()
        result.task_events[0].operation = "commit_update"
        result.task_events[0].formation_signal = "task_confirmed"
        result.task_events[0].reason_codes.extend([
            "explicit_task_request",
            "agent_handoff_requested",
        ])
        result.message_acts = [MessageAct(
            act_type="request",
            semantic_kind="task_update",
            operation="confirm",
            link_type="goal",
            link_id="goal-reconciliation",
            goal="订单退款优惠券对账报告",
            requested_effect="read_only",
            durability="durable",
            evidence_message_ids=[message.id],
            confidence=0.95,
        )]
        result.gm_agent_decision = GmAgentDecision(
            action="suggest_agent_task",
            target_scope="group",
            message_draft="请确认是否让数据运维助手执行。",
            confidence=0.9,
        )
        meta: dict = {}

        applied = _apply_group_autonomy_policy(
            result,
            message,
            meta,
            formation_policy="auto_authorized",
            authorized_actor=False,
            state_store=None,
            candidate_context=None,
            group_members=[{
                "id": "data-agent",
                "name": "数据运维助手",
                "actor_type": "agent",
            }],
        )

        self.assertTrue(applied)
        self.assertEqual("silence", result.gm_agent_decision.action)
        self.assertFalse(result.should_gm_agent_speak)
        self.assertEqual(
            "unauthorized_agent_request_recorded",
            meta["autonomy_policy"]["outcome"],
        )

    def test_autonomous_execution_waits_while_task_mutation_needs_confirmation(self) -> None:
        message = ChatMessage(
            id="m-autonomy-awaiting-commit",
            groupId="engine-policy-test",
            author="项目负责人",
            authorId="project-owner",
            text="把排查做完并补齐接入说明。",
            timestamp="2026-08-17T10:00:00+08:00",
        )
        result = self.runnable_result()
        result.task_events[0].operation = "require_confirmation"
        result.task_events[0].formation_signal = "task_confirmed"
        result.gm_agent_decision = GmAgentDecision(
            action="create_agent_task",
            target_scope="agent_only",
            reason_codes=[
                "authorized_decision",
                "system_planning_requested",
                "autonomous_safe_execution",
                "agent_task_runnable",
            ],
            confidence=0.95,
        )
        meta: dict = {}

        _enforce_intervention_obligation_policy(
            result,
            message,
            meta,
            group_members=[
                {
                    "id": "project-owner",
                    "name": "项目负责人",
                    "actor_type": "human",
                    "decision_authority": True,
                },
                {"id": "support-agent", "name": "支持助手", "actor_type": "agent"},
            ],
            formation_policy="auto_authorized",
        )

        self.assertEqual("silence", result.gm_agent_decision.action)
        self.assertEqual(
            "defer_execution",
            meta["execution_effect_policy"]["action"],
        )
        self.assertEqual(
            "execution_effect_deferred_until_task_commit",
            meta["decision_override"],
        )
        self.assertFalse(result.should_gm_agent_speak)

    def test_policy_authorized_mutation_waits_for_complete_execution_contract(self) -> None:
        message = ChatMessage(
            id="m-autonomy-incomplete-contract",
            groupId="engine-policy-test",
            author="项目负责人",
            authorId="project-owner",
            text="把排查做完并补齐接入说明。",
            timestamp="2026-08-17T10:00:00+08:00",
        )
        result = self.runnable_result()
        result.task_events[0].operation = "require_confirmation"
        result.task_events[0].formation_signal = "task_confirmed"
        result.task_events[0].task_description.deadline = None
        result.gm_agent_decision = GmAgentDecision(
            action="create_agent_task",
            target_scope="agent_only",
            reason_codes=[
                "authorized_decision",
                "system_planning_requested",
                "autonomous_safe_execution",
                "agent_task_runnable",
            ],
            confidence=0.95,
        )
        meta = self.mutation_commit_meta()
        members = [
            {
                "id": "project-owner",
                "name": "项目负责人",
                "actor_type": "human",
                "decision_authority": True,
            },
            {"id": "support-agent", "name": "支持助手", "actor_type": "agent"},
        ]

        _enforce_intervention_obligation_policy(
            result,
            message,
            meta,
            group_members=members,
            formation_policy="auto_authorized",
        )

        self.assertEqual("silence", result.gm_agent_decision.action)
        self.assertEqual(
            "defer_execution",
            meta["execution_effect_policy"]["action"],
        )
        self.assertIn(
            "deadline",
            meta["execution_effect_policy"]["evidence"][
                "autonomousContractBlockers"
            ],
        )
        self.assertEqual(
            ["autonomous_execution_contract_incomplete"],
            meta["execution_effect_policy"]["reasonCodes"],
        )

    def test_auto_authorized_policy_suggests_privileged_work(self) -> None:
        message = self.message("请在周五前开通生产权限并形成验收记录。")
        result = self.runnable_result()
        result.message_acts = [MessageAct(
            act_type="request",
            semantic_kind="privileged_action",
            operation="open",
            link_type="new_goal",
            goal_key="production_access",
            goal="开通生产权限并形成验收记录",
            requested_effect="privileged",
            durability="durable",
            evidence_message_ids=[message.id],
            confidence=0.95,
        )]
        meta: dict = {}

        applied = _apply_group_autonomy_policy(
            result,
            message,
            meta,
            formation_policy="auto_authorized",
            authorized_actor=True,
            state_store=None,
            candidate_context=None,
            group_members=[],
        )

        self.assertTrue(applied)
        self.assertEqual("suggest_agent_task", result.gm_agent_decision.action)
        self.assertIn("requires_human_confirmation", result.gm_agent_decision.reason_codes)
        self.assertEqual("high", meta["autonomy_policy"]["risk"])

    def test_guarded_incident_bundle_dispatches_only_structural_root(self) -> None:
        message = self.message(
            "就这样推进：一点半先更客户，三单 dry-run 通过再恢复，"
            "14:30 前把清单、账务差异、恢复结果和通知留档收齐。"
        )
        parent = self.runnable_result().task_events[0]
        parent.event_type = "decision"
        parent.link_type = "candidate"
        parent.link_id = "candidate-refund"
        parent.task_kind = "incident_response"
        parent.formation_signal = "task_confirmed"
        parent.task_description.owner = None
        parent.task_description.dependencies = ["dry-run 通过后再恢复"]
        parent.task_description.execution_steps = ["先同步客户进展"]
        child = self.runnable_result().task_events[0]
        child.link_type = "candidate"
        child.link_id = "candidate-notice"
        child.task_kind = "external_publish"
        child.formation_signal = "task_confirmed"
        child.task_description.owner = None
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="decision",
            task_events=[parent, child],
            message_acts=[MessageAct(
                act_type="confirm",
                semantic_kind="durable_work",
                operation="confirm",
                link_type="goal",
                link_id="goal-refund",
                goal="退款异常恢复",
                requested_effect="privileged",
                durability="durable",
                evidence_message_ids=[message.id],
                confidence=0.95,
            )],
            gm_agent_decision=GmAgentDecision(action="silence"),
        )
        candidates = [
            {
                "id": "candidate-refund",
                "status": "merged",
                "target_task_id": "task-refund",
                "work_relation": "same_work",
                "required_capabilities": ["refund_coordination"],
                "primary_required_capability": "refund_coordination",
                "event": parent.model_dump(mode="json"),
                "history": [{"message_id": "m1"}, {"message_id": "m2"}],
            },
            {
                "id": "candidate-notice",
                "status": "merged",
                "target_task_id": "task-notice",
                "work_relation": "child_work",
                "parent_link_type": "candidate",
                "parent_link_id": "candidate-refund",
                "required_capabilities": ["customer_communication"],
                "primary_required_capability": "customer_communication",
                "event": child.model_dump(mode="json"),
                "history": [{"message_id": "m3"}],
            },
        ]
        meta = {
            "mutation_authorization": {
                "commands": [{
                    "source_delta_index": 0,
                    "resolved_work_ref_type": "candidate",
                    "resolved_work_ref_id": "candidate-refund",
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
        members = [
            {
                "id": "agent-refund",
                "displayName": "退款处置统筹助手",
                "actorType": "agent",
                "roles": ["refund_coordination"],
            },
            {
                "id": "agent-notice",
                "displayName": "客户沟通助手",
                "actorType": "agent",
                "roles": ["customer_communication"],
            },
        ]

        applied = _apply_group_autonomy_policy(
            result,
            message,
            meta,
            formation_policy="auto_authorized",
            authorized_actor=True,
            state_store=None,
            candidate_context=candidates,
            group_members=members,
        )

        self.assertTrue(applied)
        self.assertEqual("create_agent_task", result.gm_agent_decision.action)
        self.assertEqual("execute", meta["autonomy_policy"]["outcome"])
        self.assertEqual(
            "退款处置统筹助手",
            meta["autonomy_policy"]["targetAgent"],
        )
        self.assertEqual(
            [0], meta["system_planning_root_selection"]["selected_indexes"]
        )
        self.assertTrue(meta["guarded_high_risk_execution"]["eligible"])
        self.assertNotIn(
            "autonomous_safe_execution", result.task_events[1].reason_codes
        )

    def test_manual_policy_does_not_proactively_suggest_unaddressed_work(self) -> None:
        message = self.message("请在周五前形成订单对账报告。")
        result = self.runnable_result()
        result.gm_agent_decision.action = "suggest_agent_task"
        result.message_acts = [MessageAct(
            act_type="request",
            semantic_kind="durable_work",
            operation="open",
            link_type="new_goal",
            goal_key="reconciliation",
            goal="形成订单对账报告",
            requested_effect="reversible",
            durability="durable",
            evidence_message_ids=[message.id],
            confidence=0.95,
        )]
        meta: dict = {}

        _normalize_agent_task_action(
            result,
            {"matched_signals": []},
            message,
            meta,
            formation_policy="manual",
        )

        self.assertEqual("silence", result.gm_agent_decision.action)
        self.assertEqual(
            "manual_policy_records_without_agent_action",
            meta["decision_override"],
        )

    def test_additional_deliverable_detaches_from_copied_candidate(self) -> None:
        store = TaskStateStore()
        store.candidates.append({
            "id": "candidate-release",
            "status": "pending",
            "track_state": "active",
            "event": {"task_description": {
                "title": "智能搜索发布准入",
                "objective": "判断是否允许灰度",
            }},
        })
        message = self.message(
            "外部灰度前还要准备客户通知，包含功能变化、限制和反馈入口。"
        )
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="update_task",
            task_events=[TaskEvent(
                event_type="update",
                operation="propose_update",
                affected_fields=["scope"],
                link_type="candidate",
                link_id="candidate-release",
                formation_signal="none",
                task_description=StructuredTaskDescription(
                    title="智能搜索发布准入",
                    scope=["准备客户通知"],
                ),
                evidence_message_ids=[message.id],
                reason_codes=["existing_candidate_match"],
                confidence=0.9,
            )],
        )
        meta: dict = {}

        _repair_explicit_independent_work_identity(
            result, message, store, meta
        )

        event = result.task_events[0]
        self.assertEqual("new_intent", event.link_type)
        self.assertIsNone(event.link_id)
        self.assertEqual("客户通知", event.task_title)
        self.assertEqual("客户通知", event.task_description.deliverable)
        self.assertEqual("task_proposed", event.formation_signal)
        self.assertIn(
            "explicit_independent_work_identity_restored",
            meta["semantic_normalizations"],
        )

    def test_native_exact_identity_beats_independent_phrase_heuristic(self) -> None:
        store = TaskStateStore()
        store.candidates.append({
            "id": "candidate-vendor-review",
            "status": "pending",
            "event": {"task_description": {
                "title": "外部 AI 供应商受控试点评审包",
            }},
        })
        message = self.message(
            "合同里还要写安全事件通知时限、终止后的数据删除证明，以及我们能审计分包商。"
        )
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="update_task",
            task_events=[TaskEvent(
                event_type="update",
                operation="propose_update",
                affected_fields=["acceptance_criteria"],
                link_type="candidate",
                link_id="candidate-vendor-review",
                formation_signal="none",
                task_description=StructuredTaskDescription(
                    title="外部 AI 供应商受控试点评审包",
                    acceptance_criteria=["合同写明安全事件通知时限"],
                ),
                evidence_message_ids=[message.id],
                reason_codes=["existing_candidate_match"],
                confidence=0.95,
            )],
        )
        meta = {
            "task_delta_contract": {
                "source": "native_v3",
                "deltas": [{
                    "link_type": "candidate",
                    "link_id": "candidate-vendor-review",
                }],
            },
        }

        _repair_explicit_independent_work_identity(
            result, message, store, meta
        )

        event = result.task_events[0]
        self.assertEqual("candidate", event.link_type)
        self.assertEqual("candidate-vendor-review", event.link_id)
        self.assertEqual(
            "native_v3_exact_runtime_identity",
            meta["identity_repair_suppressions"][0]["reason"],
        )

    def test_customer_communication_artifact_detaches_from_incident(self) -> None:
        store = TaskStateStore()
        store.candidates.append({
            "id": "candidate-incident",
            "status": "pending",
            "event": {"task_description": {
                "title": "结账接口 500 故障处理",
                "objective": "排查故障并恢复服务",
            }},
        })
        message = self.message(
            "企业客户需要一段已知事实说明和临时替代支付方式，但不能承诺赔偿。"
        )
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="new_task",
            task_events=[TaskEvent(
                event_type="update",
                operation="propose_update",
                affected_fields=["deliverable", "constraints"],
                link_type="candidate",
                link_id="candidate-incident",
                formation_signal="task_proposed",
                task_description=StructuredTaskDescription(
                    title="结账接口 500 故障处理",
                    deliverable="面向企业客户的客户说明",
                    constraints=["不能承诺赔偿"],
                ),
                evidence_message_ids=[message.id],
                reason_codes=["existing_candidate_match"],
                confidence=0.9,
            )],
        )

        _repair_distinct_communication_artifact_identity(
            result, message, store, {}
        )

        event = result.task_events[0]
        self.assertEqual("new_intent", event.link_type)
        self.assertEqual("create", event.event_type)
        self.assertEqual("企业客户支付异常沟通说明", event.task_title)

    def test_customer_notice_detaches_from_data_migration(self) -> None:
        store = TaskStateStore()
        store.candidates.append({
            "id": "candidate-migration",
            "status": "pending",
            "event": {"task_description": {
                "title": "账务库主库迁移",
                "objective": "迁移账务库主库",
                "deadline": "周六凌晨",
            }},
        })
        message = self.message(
            "那我周五中午前写客户公告，说明停机窗口，等迁移确认后发。"
        )
        result = IntentResult(
            is_task_related=True,
            task_events=[TaskEvent(
                event_type="update",
                operation="propose_update",
                affected_fields=["deliverable", "owner", "deadline", "dependency"],
                link_type="candidate",
                link_id="candidate-migration",
                task_description=StructuredTaskDescription(
                    title="账务库主库迁移",
                    deliverable="客户公告",
                    owner="客户成功-朱",
                    deadline="周五中午前",
                    dependencies=[],
                ),
                evidence_message_ids=[message.id],
                reason_codes=["existing_candidate_match"],
                confidence=0.9,
            )],
        )

        _repair_distinct_communication_artifact_identity(
            result, message, store, {}
        )

        event = result.task_events[0]
        self.assertEqual("new_intent", event.link_type)
        self.assertEqual("create", event.event_type)
        self.assertEqual("客户公告", event.task_title)
        self.assertIn("账务库主库迁移", event.task_description.dependencies)

    def test_normative_approval_rule_is_not_projected_as_active_blocker(self) -> None:
        message = self.message(
            "客户说明发出前必须我审批，根因未确认时不能写成确定原因。"
        )
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="approval",
            context_links=[ContextLink(
                link_type="candidate",
                link_id="candidate-customer-note",
                task_title="企业客户支付异常沟通说明",
                relation="references",
                confidence=0.96,
            )],
        )
        meta: dict = {}

        _restore_context_linked_blocker_event(result, message, meta)

        self.assertEqual(1, len(result.task_events))
        event = result.task_events[0]
        self.assertEqual("update", event.event_type)
        self.assertNotIn("risk_or_blocker", event.reason_codes)
        self.assertIn("法务审批", event.task_description.dependencies)
        self.assertEqual("approval", result.message_role_in_task)

    def test_explicit_plan_rebinds_generic_projection_to_referenced_candidate(self) -> None:
        store = TaskStateStore()
        store.candidates.append({
            "id": "candidate-pilot",
            "status": "pending",
            "track_state": "active",
            "event": {"task_description": {
                "title": "智能搜索发布准入",
                "objective": "判断内部员工试点是否可开",
                "scope": ["内部员工试点"],
            }},
        })
        message = self.message(
            "内部试点按这个顺序执行：TestAgent 先整理证据，"
            "再由 RiskAgent 审查，最后汇总结论。"
        )
        plan = UserExecutionPlan.model_validate({
            "origin": "user",
            "mode": "user_defined",
            "preserve_topology": True,
            "subtasks": [{
                "id": "test_evidence",
                "label": "整理证据",
                "objective": "整理测试证据",
                "deliverable": "测试证据",
                "assigned_agent": "TestAgent",
                "deps": [],
                "acceptance_criteria": [],
                "required_capabilities": ["testing"],
            }],
        })
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="decision",
            context_links=[ContextLink(
                link_type="candidate",
                link_id="candidate-pilot",
                task_title="智能搜索发布准入",
                relation="references",
                confidence=0.97,
            )],
            task_events=[TaskEvent(
                event_type="create",
                operation="require_confirmation",
                affected_fields=["title", "execution_steps"],
                link_type="new_intent",
                formation_signal="task_confirmed",
                task_description=StructuredTaskDescription(
                    title="综合交付包",
                    user_execution_plan=plan,
                ),
                evidence_message_ids=[message.id],
                reason_codes=[
                    "authorized_decision",
                    "explicit_execution_plan",
                    "explicit_task_formation",
                ],
                confidence=0.97,
            )],
        )
        meta: dict = {}

        _repair_referenced_execution_plan_target(
            result, message, store, meta
        )

        event = result.task_events[0]
        self.assertEqual("candidate", event.link_type)
        self.assertEqual("candidate-pilot", event.link_id)
        self.assertEqual("update", event.event_type)
        self.assertEqual("智能搜索发布准入", event.task_title)
        self.assertNotIn("explicit_task_formation", event.reason_codes)
        self.assertIn("existing_candidate_match", event.reason_codes)

    def test_human_self_action_plus_scope_question_does_not_invoke_agent(self) -> None:
        store = TaskStateStore()
        previous = ChatMessage(
            id="m-prev",
            groupId="engine-policy-test",
            author="客服",
            text="支付工单增加，两家客户在问。",
            timestamp="2026-07-13T00:00:00Z",
        )
        current = ChatMessage(
            id="m-current",
            groupId="engine-policy-test",
            author="数据分析师",
            text="我先拉版本和渠道。支付方式也要拆吗？",
            timestamp="2026-07-13T00:00:01Z",
        )
        store.messages.extend([
            previous.model_dump(by_alias=True),
            current.model_dump(by_alias=True),
        ])
        store.goal_tracks.append({
            "id": "goal-incident",
            "semantic_key": "checkout-pay-incident",
            "semantic_kind": "task_update",
            "goal": "checkout-pay 支付成功率告警处置",
            "status": "ready",
            "facts": {"hypothesis": "检查 8.14 客户端版本变更"},
            "evidence_message_ids": [previous.id],
        })
        act = MessageAct(
            act_type="question",
            semantic_kind="diagnostic_request",
            operation="open",
            link_type="new_goal",
            goal_key="payment-method-analysis",
            goal=current.text,
            fact_updates=[],
            requested_effect="read_only",
            durability="session",
            required_capabilities=["incident_metrics"],
            evidence_message_ids=[current.id],
            confidence=0.9,
        )
        # The real provider includes both the started work and the scope
        # question as facts; one fact is enough to exercise adjacency repair.
        act.fact_updates.append(MessageFact(
            key="data_analysis_started",
            value="开始拉取版本和渠道数据",
        ))
        result = IntentResult(message_acts=[act])
        meta = {"adjacent_previous_message_id": previous.id}

        _repair_adjacent_goal_context_link(result, current, store, meta)

        self.assertEqual("goal", act.link_type)
        self.assertEqual("goal-incident", act.link_id)
        self.assertEqual("inform", act.act_type)
        self.assertEqual("task_update", act.semantic_kind)
        self.assertEqual("none", act.requested_effect)
        self.assertEqual([], act.required_capabilities)

    def test_candidate_absorption_supersedes_candidate_only_goal(self) -> None:
        goals = [{
            "id": "goal-quality",
            "semantic_key": "quality-dashboard",
            "semantic_kind": "durable_work",
            "goal": "质量看板",
            "status": "ready",
            "revision": 1,
            "task_refs": [{"type": "candidate", "id": "candidate-quality"}],
            "history": [],
        }]
        candidates = [{
            "id": "candidate-quality",
            "status": "merged",
            "track_state": "merged_into_task",
            "target_task_id": "task-migration-package",
        }]

        changed = _reconcile_goal_candidate_lifecycle(
            goals, candidates, message_id="m-package"
        )

        self.assertEqual(["goal-quality"], changed)
        self.assertEqual("superseded", goals[0]["status"])
        self.assertIn(
            {"type": "task", "id": "task-migration-package"},
            goals[0]["task_refs"],
        )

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

    def test_grounded_cancellation_detaches_from_unrelated_candidate(self) -> None:
        message = self.message("质量看板并入迁移验收，培训文档取消。")
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="cancel_task",
            task_events=[TaskEvent(
                event_type="create",
                operation="propose_update",
                affected_fields=["status"],
                link_type="candidate",
                link_id="candidate-migration",
                formation_signal="task_rejected",
                task_description=StructuredTaskDescription(title="培训文档"),
                evidence_message_ids=[message.id],
                reason_codes=["explicit_cancellation", "authorized_decision"],
                confidence=0.96,
            )],
        )
        candidates = [{
            "id": "candidate-migration",
            "status": "pending",
            "event": TaskEvent(
                task_description=StructuredTaskDescription(title="会员档案迁移"),
            ).model_dump(),
        }]
        store = TaskStateStore()
        store.candidates = candidates
        meta: dict = {}

        _repair_identity_sensitive_terminal_targets(
            result,
            message,
            store,
            meta,
        )

        event = result.task_events[0]
        self.assertEqual("cancel", event.event_type)
        self.assertIn("explicit_cancellation", event.reason_codes)
        self.assertEqual("new_intent", event.link_type)
        self.assertIsNone(event.link_id)
        self.assertIn(
            "terminal_target_detached:candidate:candidate-migration",
            meta["link_repairs"],
        )

    def test_grounded_cancellation_rebinds_to_unique_matching_candidate(self) -> None:
        message = self.message("会员档案迁移继续，培训文档取消。")
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="cancel_task",
            task_events=[TaskEvent(
                event_type="create",
                affected_fields=["status"],
                link_type="candidate",
                link_id="candidate-migration",
                formation_signal="task_rejected",
                task_description=StructuredTaskDescription(title="培训文档"),
                evidence_message_ids=[message.id],
                reason_codes=["explicit_cancellation"],
                confidence=0.96,
            )],
        )
        candidates = [
            {
                "id": "candidate-migration",
                "status": "pending",
                "event": TaskEvent(
                    task_description=StructuredTaskDescription(title="会员档案迁移"),
                ).model_dump(),
            },
            {
                "id": "candidate-training",
                "status": "pending",
                "event": TaskEvent(
                    task_description=StructuredTaskDescription(title="培训文档"),
                ).model_dump(),
            },
        ]
        store = TaskStateStore()
        store.candidates = candidates

        _repair_identity_sensitive_terminal_targets(
            result,
            message,
            store,
            {},
        )

        self.assertEqual("candidate", result.task_events[0].link_type)
        self.assertEqual("candidate-training", result.task_events[0].link_id)
        self.assertEqual("cancel", result.task_events[0].event_type)

    def test_compound_pivot_repairs_swapped_candidate_ids(self) -> None:
        message = self.message(
            "调整决定：这次只做内部员工试点；客户通知任务取消，"
            "发布准入改为验证内部试点是否可开。"
        )
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="decision",
            task_events=[
                TaskEvent(
                    event_type="cancel",
                    operation="require_confirmation",
                    affected_fields=["status"],
                    link_type="candidate",
                    link_id="candidate-release",
                    formation_signal="task_rejected",
                    task_description=StructuredTaskDescription(
                        title="客户灰度通知",
                    ),
                    evidence_message_ids=[message.id],
                    reason_codes=["authorized_decision"],
                    confidence=0.95,
                ),
                TaskEvent(
                    event_type="update",
                    operation="require_confirmation",
                    affected_fields=["objective", "scope"],
                    link_type="candidate",
                    link_id="candidate-notice",
                    task_description=StructuredTaskDescription(
                        title="智能搜索发布准入结论",
                        objective="验证内部员工试点是否可开",
                    ),
                    evidence_message_ids=[message.id],
                    reason_codes=["authorized_decision"],
                    confidence=0.95,
                ),
            ],
        )
        store = TaskStateStore()
        store.candidates = [
            {
                "id": "candidate-release",
                "status": "pending",
                "event": TaskEvent(
                    task_description=StructuredTaskDescription(
                        title="智能搜索发布准入结论",
                    ),
                ).model_dump(),
            },
            {
                "id": "candidate-notice",
                "status": "pending",
                "event": TaskEvent(
                    task_description=StructuredTaskDescription(
                        title="客户灰度通知",
                    ),
                ).model_dump(),
            },
        ]
        meta: dict = {}

        _repair_identity_sensitive_terminal_targets(
            result,
            message,
            store,
            meta,
        )

        self.assertEqual("candidate-notice", result.task_events[0].link_id)
        self.assertEqual("candidate-release", result.task_events[1].link_id)
        self.assertIn("explicit_cancellation", result.task_events[0].reason_codes)
        self.assertEqual(2, len(meta["link_repairs"]))

    def test_topology_target_prefers_unique_historical_candidate_evidence(self) -> None:
        message = self.message(
            "内部试点按这个顺序执行：TestAgent 先整理证据，"
            "然后 RiskAgent 审查，最后 CoordinatorAgent 汇总。"
        )
        plan = UserExecutionPlan.model_validate({
            "origin": "user",
            "mode": "user_guided",
            "preserve_topology": True,
            "subtasks": [{
                "id": "collect",
                "label": "整理证据",
                "assigned_agent": "TestAgent",
                "assignment_source": "explicit_user",
                "assignment_policy": "hard",
                "assignment_evidence_message_ids": [message.id],
                "deps": [],
            }],
        })
        result = IntentResult(task_events=[TaskEvent(
            event_type="update",
            operation="require_confirmation",
            affected_fields=["execution_plan"],
            link_type="candidate",
            link_id="candidate-notice",
            task_description=StructuredTaskDescription(
                title="客户灰度通知",
                user_execution_plan=plan,
            ),
            evidence_message_ids=[message.id, "m-release-proof"],
            confidence=0.95,
        )])
        store = TaskStateStore()
        store.candidates = [
            {
                "id": "candidate-release",
                "status": "pending",
                "event": TaskEvent(
                    task_description=StructuredTaskDescription(
                        title="智能搜索发布准入结论",
                    ),
                    evidence_message_ids=["m-release-proof"],
                ).model_dump(),
            },
            {
                "id": "candidate-notice",
                "status": "pending",
                "event": TaskEvent(
                    task_description=StructuredTaskDescription(
                        title="客户灰度通知",
                    ),
                    evidence_message_ids=["m-notice"],
                ).model_dump(),
            },
        ]
        meta: dict = {}

        _repair_referenced_execution_plan_target(result, message, store, meta)

        self.assertEqual("candidate-release", result.task_events[0].link_id)
        self.assertEqual(
            "智能搜索发布准入结论",
            result.task_events[0].task_description.title,
        )
        self.assertIn(
            "topology_target_restored_from_historical_evidence",
            meta["semantic_normalizations"],
        )

    def test_explicit_cancellation_synthesizes_omitted_task_and_goal_lanes(self) -> None:
        message = self.message(
            "质量看板并入迁移验收，不再作为独立任务；培训文档本期取消。"
        )
        result = IntentResult(is_task_related=True, message_role_in_task="decision")
        store = TaskStateStore()
        store.candidates = [{
            "id": "candidate-training",
            "status": "pending",
            "event": TaskEvent(
                task_description=StructuredTaskDescription(title="培训文档"),
            ).model_dump(),
        }]
        store.goal_tracks = [{
            "id": "goal-training",
            "semantic_key": "training_document",
            "semantic_kind": "durable_work",
            "goal": "制作迁移培训文档",
            "status": "ready",
            "durability": "durable",
            "task_refs": [{"type": "candidate", "id": "candidate-training"}],
        }]
        meta: dict = {}

        _repair_identity_sensitive_terminal_targets(result, message, store, meta)

        self.assertEqual(1, len(result.task_events))
        self.assertEqual("cancel", result.task_events[0].event_type)
        self.assertEqual("candidate-training", result.task_events[0].link_id)
        self.assertEqual(1, len(result.message_acts))
        self.assertEqual("cancel", result.message_acts[0].operation)
        self.assertEqual("goal-training", result.message_acts[0].link_id)
        self.assertIn(
            "synthesized_missing_terminal_projection:candidate-training",
            meta["link_repairs"],
        )

    def test_explicit_cancellation_synthesizes_goal_only_terminal_lane(self) -> None:
        message = self.message(
            "质量看板并入迁移验收；培训文档本期取消，等迁移稳定后另立。"
        )
        result = IntentResult(is_task_related=True, message_role_in_task="decision")
        store = TaskStateStore()
        store.goal_tracks = [{
            "id": "goal-training",
            "semantic_key": "training_document",
            "semantic_kind": "one_shot_action",
            "goal": "编写培训文档，向运营讲解新湖仓查询方式",
            "status": "ready",
            "durability": "session",
            "task_refs": [],
        }]
        meta: dict = {}

        _repair_identity_sensitive_terminal_targets(result, message, store, meta)

        self.assertEqual([], result.task_events)
        self.assertEqual(1, len(result.message_acts))
        self.assertEqual("cancel", result.message_acts[0].operation)
        self.assertEqual("goal-training", result.message_acts[0].link_id)
        self.assertIn(
            "synthesized_missing_goal_terminal_projection:goal-training",
            meta["link_repairs"],
        )

    def test_existing_task_cancel_replaces_ungrounded_goal_cancel_target(self) -> None:
        message = self.message(
            "质量看板并入迁移验收，不再作为独立任务；培训文档本期取消。"
        )
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="decision",
            task_events=[TaskEvent(
                event_type="cancel",
                operation="require_confirmation",
                affected_fields=["status"],
                link_type="candidate",
                link_id="candidate-training",
                formation_signal="task_rejected",
                task_description=StructuredTaskDescription(title="培训文档"),
                evidence_message_ids=[message.id],
                reason_codes=["explicit_cancellation"],
                confidence=0.98,
            )],
            message_acts=[MessageAct(
                act_type="cancel",
                semantic_kind="durable_work",
                operation="cancel",
                link_type="goal",
                link_id="goal-migration",
                goal_key="member_profile_migration",
                goal="完成会员画像迁移",
                requested_effect="reversible",
                durability="durable",
                evidence_message_ids=[message.id],
                confidence=0.95,
            )],
        )
        store = TaskStateStore()
        store.candidates = [{
            "id": "candidate-training",
            "status": "pending",
            "event": TaskEvent(
                task_description=StructuredTaskDescription(title="培训文档"),
            ).model_dump(),
        }]
        store.goal_tracks = [
            {
                "id": "goal-migration",
                "semantic_key": "member_profile_migration",
                "semantic_kind": "durable_work",
                "goal": "完成会员画像迁移",
                "status": "ready",
                "durability": "durable",
                "task_refs": [],
            },
            {
                "id": "goal-training",
                "semantic_key": "training_document",
                "semantic_kind": "durable_work",
                "goal": "制作迁移培训文档",
                "status": "ready",
                "durability": "durable",
                "task_refs": [
                    {"type": "candidate", "id": "candidate-training"}
                ],
            },
        ]
        meta: dict = {}

        _repair_identity_sensitive_terminal_targets(result, message, store, meta)

        self.assertEqual(1, len(result.task_events))
        self.assertEqual("candidate-training", result.task_events[0].link_id)
        self.assertEqual(1, len(result.message_acts))
        self.assertEqual("goal-training", result.message_acts[0].link_id)
        self.assertIn(
            "ungrounded_terminal_goal_act_removed:goal-migration",
            meta["terminal_goal_act_repairs"],
        )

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

    def test_explicit_agent_topology_is_restored_when_provider_omits_plan(self) -> None:
        members = [
            {"id": "agent-test", "name": "TestAgent", "actor_type": "agent"},
            {"id": "agent-risk", "name": "RiskAgent", "actor_type": "agent"},
            {
                "id": "agent-coordinator",
                "name": "CoordinatorAgent",
                "actor_type": "agent",
            },
        ]
        message = ChatMessage(
            id="m-topology",
            groupId="engine-policy-test",
            author="交付负责人",
            text=(
                "按这个顺序执行：TestAgent 先整理测试证据；"
                "完成后 RiskAgent 审查风险；最后 CoordinatorAgent 汇总结论。"
            ),
            timestamp="2026-08-02T10:00:00+08:00",
        )
        result = IntentResult(
            is_task_related=True,
            task_events=[TaskEvent(
                event_type="update",
                operation="require_confirmation",
                affected_fields=["title"],
                link_type="candidate",
                link_id="candidate-pilot",
                task_description=StructuredTaskDescription(title="内部试点准入"),
                evidence_message_ids=[message.id],
                confidence=0.95,
            )],
        )
        meta: dict = {}

        _reconcile_execution_plan_delta(
            result,
            message,
            TaskStateStore(group_members=members),
            members,
            meta,
        )

        plan = result.task_events[0].task_description.user_execution_plan
        self.assertIsNotNone(plan)
        self.assertEqual(3, len(plan.subtasks))
        self.assertEqual(
            ["agent-test", "agent-risk", "agent-coordinator"],
            [item.assigned_agent for item in plan.subtasks],
        )
        self.assertEqual(
            [[], [plan.subtasks[0].id], [plan.subtasks[1].id]],
            [item.deps for item in plan.subtasks],
        )

    def test_current_topology_is_not_copied_to_unrelated_open_tracks(self) -> None:
        members = [
            {"id": "agent-data", "name": "DataAgent", "actor_type": "agent"},
            {
                "id": "agent-engineering",
                "name": "EngineeringAgent",
                "actor_type": "agent",
            },
            {"id": "agent-test", "name": "TestAgent", "actor_type": "agent"},
            {
                "id": "agent-coordinator",
                "name": "CoordinatorAgent",
                "actor_type": "agent",
            },
        ]
        message = ChatMessage(
            id="m-hotfix",
            groupId="engine-policy-test",
            author="事故指挥官",
            text=(
                "方案改变：放弃整版回滚，改为最小热修。DataAgent 先确认"
                "影响范围和积压批次，EngineeringAgent 基于结论关闭 retry "
                "分支并清理积压，TestAgent 随后回归支付，CoordinatorAgent "
                "最后给恢复结论。严格按依赖执行。"
            ),
            timestamp="2026-08-02T10:00:00+08:00",
        )
        leaked_plan = UserExecutionPlan.model_validate({
            "origin": "user",
            "mode": "user_defined",
            "preserve_topology": True,
            "subtasks": [
                {
                    "id": "data",
                    "label": "确认影响范围和积压批次",
                    "assigned_agent": "agent-data",
                    "assignment_source": "explicit_user",
                    "assignment_policy": "hard",
                    "deps": [],
                },
                {
                    "id": "engineering",
                    "label": "关闭 retry 分支并清理积压",
                    "assigned_agent": "agent-engineering",
                    "assignment_source": "explicit_user",
                    "assignment_policy": "hard",
                    "deps": ["data"],
                },
                {
                    "id": "test",
                    "label": "回归支付",
                    "assigned_agent": "agent-test",
                    "assignment_source": "explicit_user",
                    "assignment_policy": "hard",
                    "deps": ["engineering"],
                },
                {
                    "id": "coordinate",
                    "label": "给恢复结论",
                    "assigned_agent": "agent-coordinator",
                    "assignment_source": "explicit_user",
                    "assignment_policy": "hard",
                    "deps": ["test"],
                },
            ],
        })
        store = TaskStateStore(group_members=members)
        for candidate_id, title, objective in (
            (
                "candidate-hotfix",
                "P0 支付回调延迟事故处置",
                "关闭 retry 分支、清理积压并恢复支付",
            ),
            (
                "candidate-customer",
                "客户故障说明与临时替代支付方案",
                "起草客户说明并审查承诺风险",
            ),
            (
                "candidate-postmortem",
                "事故复盘材料",
                "事故结束后整理复盘材料",
            ),
        ):
            store.candidates.append({
                "id": candidate_id,
                "event": {
                    "task_description": {
                        "title": title,
                        "objective": objective,
                    },
                },
            })
        result = IntentResult(
            is_task_related=True,
            task_events=[
                TaskEvent(
                    event_type="decision",
                    affected_fields=["execution_plan"],
                    link_type="candidate",
                    link_id=candidate_id,
                    formation_signal="task_confirmed",
                    task_description=StructuredTaskDescription(
                        title=title,
                        user_execution_plan=leaked_plan.model_copy(deep=True),
                    ),
                    evidence_message_ids=[message.id],
                    reason_codes=["explicit_execution_plan"],
                    confidence=confidence,
                )
                for candidate_id, title, confidence in (
                    ("candidate-hotfix", "P0 支付回调延迟事故处置", 0.92),
                    (
                        "candidate-customer",
                        "客户故障说明与临时替代支付方案",
                        0.90,
                    ),
                    ("candidate-postmortem", "事故复盘材料", 0.90),
                )
            ],
        )
        meta: dict = {}

        _prune_cross_track_execution_plan_leakage(
            result,
            message,
            store,
            members,
            meta,
        )

        self.assertEqual(1, len(result.task_events))
        self.assertEqual("candidate-hotfix", result.task_events[0].link_id)
        self.assertEqual(4, len(
            result.task_events[0].task_description.user_execution_plan.subtasks
        ))
        self.assertEqual(2, len([
            item
            for item in meta["semantic_normalizations"]
            if item.startswith("suppressed_repeated_topology_event:")
        ]))

    def test_final_reference_reuses_formal_task_and_persisted_user_plans(self) -> None:
        members = [
            {
                "id": "user-owner",
                "name": "交付负责人",
                "actor_type": "human",
                "decision_authority": True,
            },
            {"id": "agent-test", "name": "TestAgent", "actor_type": "agent"},
            {"id": "agent-risk", "name": "RiskAgent", "actor_type": "agent"},
            {
                "id": "agent-coordinator",
                "name": "CoordinatorAgent",
                "actor_type": "agent",
            },
            {
                "id": "agent-research",
                "name": "ResearchAgent",
                "actor_type": "agent",
            },
        ]

        def plan(*nodes: dict) -> dict:
            return {
                "origin": "user",
                "mode": "user_defined",
                "preserve_topology": True,
                "subtasks": list(nodes),
            }

        pilot_plan = plan(
            {
                "id": "evidence",
                "label": "整理准确率、权限隔离和回归证据",
                "assigned_agent": "agent-test",
                "assignment_source": "explicit_user",
                "assignment_policy": "hard",
                "assignment_evidence_message_ids": ["rp-009"],
                "deps": [],
            },
            {
                "id": "risk",
                "label": "审查跨租户缓存风险",
                "assigned_agent": "agent-risk",
                "assignment_source": "explicit_user",
                "assignment_policy": "hard",
                "assignment_evidence_message_ids": ["rp-009"],
                "deps": ["evidence"],
            },
            {
                "id": "summary",
                "label": "汇总是否允许内部试点",
                "assigned_agent": "agent-coordinator",
                "assignment_source": "explicit_user",
                "assignment_policy": "hard",
                "assignment_evidence_message_ids": ["rp-009"],
                "deps": ["risk"],
            },
        )
        pricing_plan = plan({
            "id": "research",
            "label": "收集三家竞品公开价盘",
            "assigned_agent": "agent-research",
            "assignment_source": "explicit_user",
            "assignment_policy": "hard",
            "assignment_evidence_message_ids": ["rp-010"],
            "deps": [],
        })
        store = TaskStateStore(group_members=members)
        store.tasks["task-pilot"] = {
            "id": "task-pilot",
            "title": "综合交付包",
            "objective": "判断智能搜索是否允许开启内部员工试点",
            "deliverable": "内部试点准入结论",
            "scope": ["检索准确率", "权限隔离", "回归测试"],
            "risks": ["跨租户缓存风险"],
            "evidence_message_ids": ["rp-004", "rp-009"],
            "user_execution_plan": pilot_plan,
            "status": "active",
        }
        store.candidates = [
            {
                "id": "candidate-pilot-parent",
                "status": "pending",
                "event": {
                    "task_description": {
                        "title": "智能搜索发布准入结论",
                        "objective": "验证内部试点是否可开",
                        "scope": ["权限隔离", "回归测试"],
                        "risks": ["跨租户缓存风险"],
                    },
                    "evidence_message_ids": ["rp-001", "rp-004", "rp-007"],
                },
            },
            {
                "id": "candidate-pricing",
                "status": "pending",
                "event": {
                    "task_description": {
                        "title": "竞品 AI 搜索价盘分析",
                        "objective": "比较三家竞品收费方式",
                        "user_execution_plan": pricing_plan,
                    },
                    "evidence_message_ids": ["rp-003", "rp-010"],
                },
            },
        ]
        message = ChatMessage(
            id="rp-011",
            groupId="engine-policy-test",
            author="交付负责人",
            authorId="user-owner",
            text="确认按上面两个最终方案执行；被取消的客户通知不要重新建立任务。",
            timestamp="2026-08-02T10:00:00+08:00",
        )
        result = IntentResult(
            is_task_related=True,
            task_events=[
                TaskEvent(
                    event_type="decision",
                    affected_fields=[],
                    link_type="candidate",
                    link_id="candidate-pilot-parent",
                    formation_signal="task_confirmed",
                    task_description=StructuredTaskDescription(
                        title="智能搜索发布准入结论"
                    ),
                    evidence_message_ids=[message.id],
                    reason_codes=["authorized_decision"],
                    confidence=0.92,
                ),
                TaskEvent(
                    event_type="decision",
                    affected_fields=[],
                    link_type="candidate",
                    link_id="candidate-pricing",
                    formation_signal="task_confirmed",
                    task_description=StructuredTaskDescription(
                        title="竞品 AI 搜索价盘分析"
                    ),
                    evidence_message_ids=[message.id],
                    reason_codes=["authorized_decision"],
                    confidence=0.92,
                ),
            ],
            gm_agent_decision=GmAgentDecision(action="silence"),
        )
        meta: dict = {}

        _repair_authorized_confirmation_to_existing_task(
            result,
            message,
            store,
            meta,
        )
        _restore_referenced_execution_plans(result, message, store, meta)
        _normalize_agent_task_action(
            result,
            {"matched_signals": ["task_confirmation"]},
            message,
            meta,
            group_members=members,
            state_store=store,
        )

        self.assertEqual("task", result.task_events[0].link_type)
        self.assertEqual("task-pilot", result.task_events[0].link_id)
        self.assertEqual("candidate", result.task_events[1].link_type)
        self.assertEqual(3, len(
            result.task_events[0].task_description.user_execution_plan.subtasks
        ))
        self.assertEqual(1, len(
            result.task_events[1].task_description.user_execution_plan.subtasks
        ))
        self.assertEqual("create_agent_task", result.gm_agent_decision.action)
        self.assertEqual(
            "authorized_execution_topology_dispatched",
            meta["decision_override"],
        )

    def test_referential_confirmation_recovers_omitted_plan_candidate_event(self) -> None:
        members = [{
            "id": "user-owner",
            "name": "交付负责人",
            "actor_type": "human",
            "decision_authority": True,
        }]
        plan = UserExecutionPlan.model_validate({
            "origin": "user",
            "mode": "user_guided",
            "preserve_topology": True,
            "subtasks": [{
                "id": "collect_prices",
                "label": "收集公开价盘",
                "assigned_agent": "ResearchAgent",
                "assignment_source": "explicit_user",
                "assignment_policy": "hard",
                "assignment_evidence_message_ids": ["rp-010"],
                "deps": [],
            }],
        })
        store = TaskStateStore(group_members=members)
        for prior in [
            ChatMessage(
                id="rp-009",
                groupId="engine-policy-test",
                author="交付负责人",
                text="内部试点按三个步骤执行。",
                timestamp="2026-08-02T09:58:00+08:00",
            ),
            ChatMessage(
                id="rp-010",
                groupId="engine-policy-test",
                author="产品负责人",
                text="定价任务先收集公开价盘，再分析并形成建议。",
                timestamp="2026-08-02T09:59:00+08:00",
            ),
        ]:
            store.add_message(prior)
        store.candidates = [{
            "id": "candidate-pricing",
            "status": "pending",
            "track_state": "pending_new_intent",
            "event": TaskEvent(
                event_type="decision",
                operation="require_confirmation",
                link_type="candidate",
                link_id="candidate-pricing",
                formation_signal="task_proposed",
                task_description=StructuredTaskDescription(
                    title="竞品 AI 搜索价盘分析",
                    objective="比较三家竞品收费方式",
                    deliverable="两条定价建议",
                    user_execution_plan=plan,
                ),
                evidence_message_ids=["rp-010"],
            ).model_dump(),
        }]
        message = ChatMessage(
            id="rp-011",
            groupId="engine-policy-test",
            author="交付负责人",
            authorId="user-owner",
            text="确认按上面两个最终方案执行。",
            timestamp="2026-08-02T10:00:00+08:00",
        )
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="approval",
            gm_agent_decision=GmAgentDecision(action="silence"),
        )
        meta: dict = {}

        _repair_authorized_confirmation_to_existing_task(
            result,
            message,
            store,
            meta,
        )

        self.assertEqual(1, len(result.task_events))
        self.assertEqual("candidate-pricing", result.task_events[0].link_id)
        self.assertEqual("task_confirmed", result.task_events[0].formation_signal)
        self.assertEqual(
            "user_guided",
            result.task_events[0].task_description.user_execution_plan.mode,
        )
        self.assertEqual(
            ["candidate-pricing"],
            meta["referenced_plan_confirmation_repairs"],
        )

    def test_referential_confirmation_promotes_linked_recent_pending_plan(self) -> None:
        members = [{
            "id": "user-owner",
            "name": "交付负责人",
            "actor_type": "human",
            "decision_authority": True,
        }]
        plan = UserExecutionPlan.model_validate({
            "origin": "user",
            "mode": "user_guided",
            "preserve_topology": True,
            "subtasks": [{
                "id": "collect_prices",
                "label": "收集公开价盘",
                "assigned_agent": "ResearchAgent",
                "assignment_source": "explicit_user",
                "assignment_policy": "hard",
                "assignment_evidence_message_ids": ["rp-010"],
                "deps": [],
            }],
        })
        store = TaskStateStore(group_members=members)
        store.add_message(ChatMessage(
            id="rp-010",
            groupId="engine-policy-test",
            author="产品负责人",
            text="定价任务先收集公开价盘，再分析并形成建议。",
            timestamp="2026-08-02T09:59:00+08:00",
        ))
        store.candidates = [{
            "id": "candidate-pricing",
            "status": "pending",
            "track_state": "pending_new_intent",
            "promotion_status": "collecting",
            "event": TaskEvent(
                event_type="update",
                operation="propose_update",
                link_type="candidate",
                link_id="candidate-pricing",
                formation_signal="task_proposed",
                task_description=StructuredTaskDescription(
                    title="竞品 AI 搜索价盘分析",
                    objective="比较三家竞品收费方式",
                    deliverable="两条定价建议",
                    user_execution_plan=plan,
                ),
                evidence_message_ids=["rp-010"],
            ).model_dump(),
        }]
        message = ChatMessage(
            id="rp-011",
            groupId="engine-policy-test",
            author="交付负责人",
            authorId="user-owner",
            text="确认按上面两个最终方案执行。",
            timestamp="2026-08-02T10:00:00+08:00",
        )
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="approval",
            context_links=[ContextLink(
                link_type="candidate",
                link_id="candidate-pricing",
                task_title="竞品 AI 搜索价盘分析",
                relation="references",
                confidence=0.9,
            )],
            gm_agent_decision=GmAgentDecision(action="silence"),
        )
        meta: dict = {}

        _repair_authorized_confirmation_to_existing_task(
            result,
            message,
            store,
            meta,
        )

        self.assertEqual(1, len(result.task_events))
        self.assertEqual("candidate-pricing", result.task_events[0].link_id)
        self.assertEqual("task_confirmed", result.task_events[0].formation_signal)
        self.assertEqual(
            ["candidate-pricing"],
            meta["referenced_plan_confirmation_repairs"],
        )

    def test_guided_plan_restores_user_steps_without_assigned_agents(self) -> None:
        message = ChatMessage(
            id="m-guided",
            groupId="engine-policy-test",
            author="产品负责人",
            text=(
                "ResearchAgent 先收集三家公开价盘，再做差异分析，"
                "最后形成两条定价建议；后两个环节由系统匹配合适 Agent。"
            ),
            timestamp="2026-08-02T10:00:00+08:00",
        )
        plan = UserExecutionPlan.model_validate({
            "origin": "user",
            "mode": "user_guided",
            "preserve_topology": True,
            "subtasks": [{
                "id": "collect_pricing",
                "label": "收集三家公开价盘",
                "objective": "收集三家公开价盘",
                "deliverable": "公开价盘证据",
                "assigned_agent": "agent-research",
                "assignment_source": "explicit_user",
                "assignment_policy": "hard",
                "assignment_evidence_message_ids": [message.id],
                "deps": [],
                "acceptance_criteria": [],
                "required_capabilities": ["research"],
            }],
        })
        result = IntentResult(
            is_task_related=True,
            task_events=[TaskEvent(
                event_type="update",
                operation="propose_update",
                affected_fields=["execution_steps", "execution_plan"],
                link_type="candidate",
                link_id="candidate-pricing",
                task_description=StructuredTaskDescription(
                    title="竞品价盘分析",
                    execution_steps=[
                        "ResearchAgent 收集三家公开价盘",
                        "差异分析",
                        "形成两条定价建议",
                    ],
                    user_execution_plan=plan,
                ),
                evidence_message_ids=[message.id],
                reason_codes=["explicit_execution_plan"],
                confidence=0.95,
            )],
        )
        meta: dict = {}

        _reconcile_execution_plan_delta(
            result,
            message,
            TaskStateStore(),
            [],
            meta,
        )

        reconciled = result.task_events[0].task_description.user_execution_plan
        self.assertEqual(3, len(reconciled.subtasks))
        self.assertEqual(
            ["agent-research", None, None],
            [item.assigned_agent for item in reconciled.subtasks],
        )
        self.assertEqual(
            [[], ["collect_pricing"], [reconciled.subtasks[1].id]],
            [item.deps for item in reconciled.subtasks],
        )

    def test_guided_plan_does_not_duplicate_system_assignment_renderings(self) -> None:
        message = ChatMessage(
            id="m-guided-complete",
            groupId="engine-policy-test",
            author="产品负责人",
            text=(
                "ResearchAgent 先收集三家公开价盘，再做差异分析，"
                "最后形成两条定价建议；后两个环节由系统匹配合适 Agent。"
            ),
            timestamp="2026-08-02T10:00:00+08:00",
        )
        plan = UserExecutionPlan.model_validate({
            "origin": "user",
            "mode": "user_guided",
            "preserve_topology": True,
            "subtasks": [
                {
                    "id": "collect",
                    "label": "收集三家公开价盘",
                    "objective": "收集三家竞品公开价盘",
                    "deliverable": "公开价盘证据",
                    "assigned_agent": "agent-research",
                    "assignment_source": "explicit_user",
                    "assignment_policy": "hard",
                    "assignment_evidence_message_ids": [message.id],
                    "deps": [],
                },
                {
                    "id": "analyze",
                    "label": "差异分析",
                    "objective": "对三家价盘做差异分析",
                    "deliverable": "差异分析结果",
                    "assigned_agent": None,
                    "assignment_source": "unassigned",
                    "assignment_policy": "auto",
                    "deps": ["collect"],
                },
                {
                    "id": "recommend",
                    "label": "形成两条定价建议",
                    "objective": "形成两条定价建议",
                    "deliverable": "两条定价建议",
                    "assigned_agent": None,
                    "assignment_source": "unassigned",
                    "assignment_policy": "auto",
                    "deps": ["analyze"],
                },
            ],
        })
        result = IntentResult(
            is_task_related=True,
            task_events=[TaskEvent(
                event_type="update",
                operation="propose_update",
                affected_fields=["execution_steps", "execution_plan"],
                link_type="candidate",
                link_id="candidate-pricing",
                task_description=StructuredTaskDescription(
                    title="竞品价盘分析",
                    execution_steps=[
                        "ResearchAgent 收集三家公开价盘",
                        "系统匹配合适 Agent 做差异分析",
                        "系统匹配合适 Agent 形成两条定价建议",
                    ],
                    user_execution_plan=plan,
                ),
                evidence_message_ids=[message.id],
                reason_codes=["explicit_execution_plan"],
                confidence=0.95,
            )],
        )
        meta: dict = {}

        _reconcile_execution_plan_delta(
            result,
            message,
            TaskStateStore(),
            [],
            meta,
        )

        reconciled = result.task_events[0].task_description.user_execution_plan
        self.assertEqual(["collect", "analyze", "recommend"], [
            item.id for item in reconciled.subtasks
        ])
        self.assertNotIn("semantic_normalizations", meta)

    def test_guided_plan_fuzzy_step_renderings_do_not_create_extra_nodes(self) -> None:
        plan = UserExecutionPlan.model_validate({
            "origin": "user",
            "mode": "user_guided",
            "preserve_topology": True,
            "subtasks": [
                {
                    "id": "collect",
                    "label": "收集价盘",
                    "objective": "收集三家公开价盘",
                    "assigned_agent": "agent-research",
                    "assignment_source": "explicit_user",
                    "assignment_policy": "hard",
                    "deps": [],
                },
                {
                    "id": "analyze",
                    "label": "差异分析",
                    "objective": "分析三家价盘差异",
                    "assigned_agent": None,
                    "assignment_source": "unassigned",
                    "assignment_policy": "auto",
                    "deps": ["collect"],
                },
                {
                    "id": "recommend",
                    "label": "定价建议",
                    "objective": "形成两条定价建议",
                    "assigned_agent": None,
                    "assignment_source": "unassigned",
                    "assignment_policy": "auto",
                    "deps": ["analyze"],
                },
                {
                    "id": "summary",
                    "label": "汇总决策",
                    "objective": "汇总判断是否允许开启内部试点",
                    "assigned_agent": None,
                    "assignment_source": "unassigned",
                    "assignment_policy": "auto",
                    "deps": ["recommend"],
                },
            ],
        })

        reconciled, appended = _append_missing_guided_execution_steps(
            plan,
            [
                "差分析（分析两家价盘差异）",
                "CoordinatorAgent 汇总是否允许开启内部试点",
            ],
        )

        self.assertEqual([], appended)
        self.assertEqual(4, len(reconciled.subtasks))

    def test_guided_plan_gate_condition_does_not_create_extra_node(self) -> None:
        plan = UserExecutionPlan.model_validate({
            "origin": "user",
            "mode": "user_guided",
            "preserve_topology": True,
            "subtasks": [
                {
                    "id": "writing-draft",
                    "label": "起草客户说明",
                    "objective": "根据已确认事实起草客户说明",
                    "assigned_agent": "agent-writing",
                    "assignment_source": "explicit_user",
                    "assignment_policy": "hard",
                    "deps": [],
                },
                {
                    "id": "risk-review",
                    "label": "风险审查",
                    "objective": "审查根因、赔偿和替代方案表述",
                    "assigned_agent": "agent-risk",
                    "assignment_source": "explicit_user",
                    "assignment_policy": "hard",
                    "deps": ["writing-draft"],
                },
            ],
        })

        reconciled, appended = _append_missing_guided_execution_steps(
            plan,
            ["审查通过才能发送"],
        )

        self.assertEqual([], appended)
        self.assertEqual(
            ["writing-draft", "risk-review"],
            [item.id for item in reconciled.subtasks],
        )
        self.assertEqual(
            ["审查通过才能发送"],
            reconciled.subtasks[-1].acceptance_criteria,
        )

        alternate, alternate_appended = _append_missing_guided_execution_steps(
            plan,
            ["审查通过后发送"],
        )
        self.assertEqual([], alternate_appended)
        self.assertEqual(
            ["审查通过后发送"],
            alternate.subtasks[-1].acceptance_criteria,
        )

    def test_guided_plan_keeps_explicitly_assigned_conditional_action_as_node(self) -> None:
        plan = UserExecutionPlan.model_validate({
            "origin": "user",
            "mode": "user_guided",
            "preserve_topology": True,
            "subtasks": [{
                "id": "risk-review",
                "label": "风险审查",
                "objective": "审查发布内容",
                "assigned_agent": "agent-risk",
                "assignment_source": "explicit_user",
                "assignment_policy": "hard",
                "deps": [],
            }],
        })

        reconciled, appended = _append_missing_guided_execution_steps(
            plan,
            ["审查通过后由 ReleaseAgent 发布"],
        )

        self.assertEqual(["user_step_2"], appended)
        self.assertEqual(2, len(reconciled.subtasks))

    def test_agent_subject_with_colloquial_give_verb_is_explicit_assignment(self) -> None:
        self.assertTrue(_message_assigns_owner(
            "CoordinatorAgent 最后给恢复结论。",
            "CoordinatorAgent",
            "事故指挥官",
        ))

    def test_authorized_natural_topology_commitment_dispatches_without_reconfirmation(self) -> None:
        members = [
            {
                "id": "user-owner",
                "name": "交付负责人",
                "actor_type": "human",
                "decision_authority": True,
            },
            {"id": "agent-test", "name": "TestAgent", "actor_type": "agent"},
            {"id": "agent-risk", "name": "RiskAgent", "actor_type": "agent"},
        ]
        message = ChatMessage(
            id="m-authorized-topology",
            groupId="engine-policy-test",
            author="交付负责人",
            authorId="user-owner",
            text=(
                "按这个顺序执行：TestAgent 先整理测试证据，"
                "完成后 RiskAgent 审查风险。"
            ),
            timestamp="2026-08-02T10:00:00+08:00",
        )
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="decision",
            task_events=[TaskEvent(
                event_type="update",
                operation="require_confirmation",
                affected_fields=["title", "execution_steps"],
                link_type="candidate",
                link_id="candidate-pilot",
                formation_signal="task_confirmed",
                task_description=StructuredTaskDescription(
                    title="内部试点准入",
                    execution_steps=[
                        "TestAgent 整理测试证据",
                        "RiskAgent 审查风险",
                    ],
                ),
                evidence_message_ids=[message.id],
                reason_codes=["authorized_decision", "requires_human_confirmation"],
                confidence=0.95,
            )],
            gm_agent_decision=GmAgentDecision(
                action="suggest_agent_task",
                reason_codes=["requires_human_confirmation"],
                confidence=0.9,
            ),
        )
        meta: dict = {}
        store = TaskStateStore(group_members=members)

        _reconcile_execution_plan_delta(result, message, store, members, meta)
        _normalize_task_event_semantics(result, message, meta, members)
        _normalize_agent_task_action(
            result,
            {"matched_signals": ["agent_handoff"]},
            message,
            meta,
            state_store=store,
            group_members=members,
        )

        self.assertEqual("create_agent_task", result.gm_agent_decision.action)
        self.assertEqual("task_confirmed", result.task_events[0].formation_signal)
        self.assertNotIn(
            "requires_human_confirmation",
            result.gm_agent_decision.reason_codes,
        )
        self.assertEqual(
            "authorized_execution_topology_dispatched",
            meta["decision_override"],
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

    def test_model_inferred_plan_without_user_topology_is_removed(self) -> None:
        message = ChatMessage(
            id="m-ownership-gap",
            groupId="engine-policy-test",
            author="Release operator",
            text=(
                "I can change the configuration, but I do not have permission "
                "to monitor the recovery queue. Who can help?"
            ),
            timestamp="2026-07-23T10:00:00+08:00",
        )
        plan = UserExecutionPlan.model_validate({
            "origin": "user",
            "mode": "user_guided",
            "preserve_topology": True,
            "subtasks": [
                {
                    "id": "config-change",
                    "label": "Change configuration",
                    "assigned_agent": "agent-release",
                    "assignment_source": "inferred_model",
                    "assignment_policy": "preferred",
                    "deps": [],
                },
                {
                    "id": "queue-monitoring",
                    "label": "Monitor recovery queue",
                    "assigned_agent": None,
                    "assignment_source": "unassigned",
                    "assignment_policy": "auto",
                    "deps": ["config-change"],
                },
            ],
        })
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="update_task",
            task_events=[TaskEvent(
                event_type="split",
                operation="propose_update",
                affected_fields=["execution_plan"],
                link_type="new_intent",
                task_description=StructuredTaskDescription(
                    title="Incident recovery",
                    user_execution_plan=plan,
                ),
                evidence_message_ids=[message.id],
                reason_codes=["explicit_execution_plan"],
                confidence=0.9,
            )],
        )
        members = [{
            "id": "agent-release",
            "name": "ReleaseAgent",
            "actor_type": "agent",
        }]
        meta: dict = {}

        _normalize_task_event_semantics(result, message, meta, members)

        event = result.task_events[0]
        self.assertIsNone(event.task_description.user_execution_plan)
        self.assertNotIn("execution_plan", event.affected_fields)
        self.assertNotIn("explicit_execution_plan", event.reason_codes)
        self.assertIn(
            "ungrounded_execution_plan_removed",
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
                    "capabilities": [{
                        "id": "order_reconciliation",
                        "name": "Order reconciliation report",
                    }],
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
        event.confidence = 0.3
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
                    "capabilities": [{
                        "id": "order_reconciliation",
                        "name": "Order reconciliation report",
                    }],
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
            formation_policy="auto_authorized",
        )

        self.assertEqual("create_agent_task", result.gm_agent_decision.action)
        self.assertFalse(result.should_gm_agent_speak)
        self.assertIsNone(event.task_description.owner)
        self.assertIsNone(event.task_description.user_execution_plan)
        self.assertEqual("task_confirmed", event.formation_signal)
        self.assertIn("system_planning_requested", event.reason_codes)
        self.assertIn("system_planning_defaulted", event.reason_codes)
        self.assertIn("natural_execution_commitment", event.reason_codes)
        self.assertGreaterEqual(event.confidence, 0.9)
        self.assertEqual(
            "authorized_natural_commitment_defaulted_to_system_planning",
            meta["decision_override"],
        )
        self.assertEqual("DataOpsAgent", meta["suggested_target_agent"])

    def test_existing_human_execution_lane_is_not_duplicated_by_system_planning(self) -> None:
        message = ChatMessage(
            id="m-human-lane-confirm",
            groupId="engine-policy-test",
            author="发布负责人-林姐",
            authorId="release-owner",
            text="就这么办：今晚不全量，10% 继续观察。支付和登录都要回归。",
            timestamp="2026-08-12T18:08:00+08:00",
        )
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="decision",
            task_events=[TaskEvent(
                event_type="decision",
                operation="commit_update",
                affected_fields=["scope", "execution_steps"],
                link_type="task",
                link_id="task-release",
                formation_signal="task_confirmed",
                task_description=StructuredTaskDescription(
                    title="发布风险评估",
                    scope=["保留 10% 灰度继续观察"],
                    execution_steps=["支付和登录都要回归"],
                ),
                evidence_message_ids=[message.id],
                reason_codes=["authorized_decision", "natural_execution_commitment"],
                confidence=0.95,
            )],
            gm_agent_decision=GmAgentDecision(action="silence"),
        )
        members = [
            {
                "id": "release-owner",
                "name": "发布负责人-林姐",
                "actor_type": "human",
                "decision_authority": True,
            },
            {"id": "qa-xb", "name": "测试-小北", "actor_type": "human"},
            {"id": "dev-az", "name": "研发-阿哲", "actor_type": "human"},
            {"id": "agent-risk", "name": "发布风险助手", "actor_type": "agent"},
        ]
        store = TaskStateStore(group_members=members)
        store.tasks["task-release"] = {
            "id": "task-release",
            "title": "发布风险评估",
            "deliverable": "风险客户、灰度指标和回滚条件评估包",
            "deadline": "2026-08-12T22:00:00+08:00",
            "participants": ["测试-小北", "研发-阿哲"],
            "execution_steps": ["小北做回归", "阿哲定位登录问题"],
            "acceptance_criteria": ["可支持继续发布决策"],
            "status": "active",
            "has_unresolved_conflicts": False,
        }
        meta: dict = {}

        _normalize_agent_task_action(
            result,
            {"matched_signals": ["deadline"]},
            message,
            meta,
            state_store=store,
            group_members=members,
            formation_policy="auto_authorized",
        )

        self.assertEqual("silence", result.gm_agent_decision.action)
        self.assertEqual(
            "existing_human_execution_lane",
            meta["natural_system_planning_suppressed"],
        )
        self.assertNotIn(
            "system_planning_defaulted",
            result.task_events[0].reason_codes,
        )

    def test_high_risk_human_work_does_not_trigger_unsolicited_agent_suggestion(self) -> None:
        message = ChatMessage(
            id="m-vendor-package",
            groupId="engine-policy-test",
            author="业务负责人-许总",
            authorId="business-owner",
            text=(
                "材料分头补但别散着交，下周三 18 点前收成一版：安全、合同、"
                "成本、试点运行手册和退出方案。"
            ),
            timestamp="2026-08-15T09:42:00+08:00",
        )
        result = self.runnable_result()
        result.message_role_in_task = "decision"
        event = result.task_events[0]
        event.task_description.owner = None
        event.task_description.title = "供应商受控试点可行性评估"
        event.task_description.deliverable = "安全、合同、成本、运行手册和退出方案"
        event.formation_signal = "task_confirmed"
        result.message_acts = [MessageAct(
            act_type="request",
            semantic_kind="durable_work",
            operation="open",
            requested_effect="privileged",
            durability="durable",
            evidence_message_ids=[message.id],
            confidence=0.95,
        )]
        result.execution_decision = ModelExecutionDecision(
            action="skip",
            request_target="human_group",
            addressing_basis="none",
            kind="none",
            reason_codes=["human_decision"],
            confidence=0.92,
        )
        members = [
            {
                "id": "business-owner",
                "name": "业务负责人-许总",
                "actor_type": "human",
                "decision_authority": True,
            },
            {"id": "vendor-agent", "name": "供应商接入统筹助手", "actor_type": "agent"},
        ]
        meta: dict = {}

        _normalize_agent_task_action(
            result,
            {"matched_signals": ["deadline", "deliverable"]},
            message,
            meta,
            group_members=members,
            formation_policy="auto_authorized",
        )

        self.assertEqual("silence", result.gm_agent_decision.action)
        self.assertEqual(
            "high_risk_human_work_recorded_without_agent_intervention",
            meta["decision_override"],
        )
        self.assertEqual("high", meta["autonomy_policy"]["risk"])

    def test_natural_system_planning_confirms_only_broadest_exact_lineage(self) -> None:
        message = ChatMessage(
            id="m-bundle-handoff",
            groupId="engine-policy-test",
            author="市场负责人",
            authorId="marketing-owner",
            text=(
                "嗯这些都收一下，明天下午四点前给我一个能照着走的包，"
                "按周六版本来，不用我再挨个点名。"
            ),
            timestamp="2026-08-12T10:08:00+08:00",
        )
        main_event = TaskEvent(
            event_type="update",
            operation="propose_update",
            link_type="candidate",
            link_id="candidate-campaign",
            work_relation="same_work",
            task_kind="coordination_project",
            formation_signal="none",
            affected_fields=[
                "deliverable", "deadline", "scope", "acceptance_criteria",
            ],
            task_description=StructuredTaskDescription(
                title="快闪活动周六上线准备",
                deliverable="可照走的完整交付包",
                deadline="明天下午四点前",
                scope=["按周六版本执行"],
                acceptance_criteria=["交付包完整可执行"],
                risks=["旧二维码仍可能被误用"],
            ),
            evidence_message_ids=[message.id],
            confidence=0.9,
        )
        checklist_event = TaskEvent(
            event_type="update",
            operation="propose_update",
            link_type="candidate",
            link_id="candidate-checklist",
            work_relation="same_work",
            task_kind="coordination_project",
            formation_signal="none",
            affected_fields=["deliverable", "deadline"],
            task_description=StructuredTaskDescription(
                title="上线前核对清单",
                deliverable="素材、名单、法务结论和回滚联系人清单",
                deadline="明天下午四点前",
                acceptance_criteria=["清单完整"],
            ),
            evidence_message_ids=[message.id],
            confidence=0.9,
        )
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="decision",
            task_events=[main_event, checklist_event],
            gm_agent_decision=GmAgentDecision(action="silence"),
        )
        candidates = [{
            "id": "candidate-campaign",
            "status": "pending",
            "origin_message_id": "m-campaign-start",
            "history": [
                {"message_id": message_id}
                for message_id in (
                    "m-campaign-start", "m-date", "m-poster", "m-legal",
                )
            ],
            "event": {
                **main_event.model_dump(mode="json"),
                "evidence_message_ids": [
                    "m-campaign-start", "m-date", "m-poster", "m-legal",
                ],
            },
        }, {
            "id": "candidate-checklist",
            "status": "pending",
            "origin_message_id": "m-checklist",
            "history": [{"message_id": "m-checklist"}],
            "event": {
                **checklist_event.model_dump(mode="json"),
                "evidence_message_ids": ["m-checklist"],
            },
        }]
        members = [{
            "id": "marketing-owner",
            "name": "市场负责人",
            "actor_type": "human",
            "decision_authority": True,
        }, {
            "id": "campaign-agent",
            "name": "活动统筹助手",
            "actor_type": "agent",
            "metadata": {"capabilities": [{
                "id": "campaign_coordination",
                "name": "活动统筹与交付整合",
            }]},
        }]
        store = TaskStateStore(group_members=members)
        store.candidates = candidates
        meta: dict = {}

        _normalize_agent_task_action(
            result,
            {"matched_signals": ["deadline", "deliverable"]},
            message,
            meta,
            candidate_context=candidates,
            state_store=store,
            group_members=members,
            formation_policy="auto_authorized",
        )

        self.assertEqual("create_agent_task", result.gm_agent_decision.action)
        self.assertEqual("task_confirmed", main_event.formation_signal)
        self.assertEqual("none", checklist_event.formation_signal)
        self.assertIn("agent_task_runnable", main_event.reason_codes)
        self.assertNotIn("agent_task_runnable", checklist_event.reason_codes)
        self.assertEqual(
            [0],
            meta["system_planning_root_selection"]["selected_indexes"],
        )
        self.assertEqual(
            "unique_broadest_exact_lineage",
            meta["system_planning_root_selection"]["verdict"],
        )

    def test_system_planning_uses_exact_typed_parent_as_single_execution_root(self) -> None:
        parent = TaskEvent(
            event_type="update",
            link_type="candidate",
            link_id="candidate-campaign",
            work_relation="same_work",
            task_description=StructuredTaskDescription(
                title="快闪活动周六上线准备",
                deliverable="可照走的上线包",
            ),
            evidence_message_ids=["m-final"],
            confidence=0.9,
        )
        existing_child = TaskEvent(
            event_type="update",
            link_type="candidate",
            link_id="candidate-checklist",
            work_relation="same_work",
            formation_signal="task_confirmed",
            task_description=StructuredTaskDescription(
                title="上线前清单",
                deadline="明天下午四点前",
            ),
            evidence_message_ids=["m-final"],
            confidence=0.9,
        )
        new_child = TaskEvent(
            event_type="create",
            link_type="new_intent",
            work_relation="child_work",
            parent_link_type="candidate",
            parent_link_id="candidate-campaign",
            formation_signal="task_proposed",
            task_description=StructuredTaskDescription(
                title="上线包整合",
                deadline="明天下午四点前",
            ),
            evidence_message_ids=["m-final"],
            confidence=0.9,
        )
        store = TaskStateStore()
        store.candidates = [{
            "id": "candidate-campaign",
            "status": "pending",
            "work_relation": "same_work",
            "event": parent.model_dump(mode="json"),
        }, {
            "id": "candidate-checklist",
            "status": "pending",
            "work_relation": "child_work",
            "parent_link_type": "candidate",
            "parent_link_id": "candidate-campaign",
            "event": existing_child.model_dump(mode="json"),
        }]
        result = IntentResult(task_events=[existing_child, parent, new_child])

        indexes, audit = _system_planning_root_event_indexes(
            result,
            candidate_context=store.candidates,
            state_store=store,
        )

        self.assertEqual({1}, indexes)
        self.assertEqual(
            "typed_parent_child_execution_root",
            audit["verdict"],
        )
        self.assertEqual([0, 2], audit["child_indexes"])

    def test_new_task_requester_is_not_inferred_as_accountable_owner(self) -> None:
        message = ChatMessage(
            id="m-requester-not-owner",
            groupId="engine-policy-test",
            author="市场负责人",
            authorId="marketing-owner",
            text="明天下午四点前给我一份可照着走的活动执行包，按这个推进。",
            timestamp="2026-08-12T10:08:00+08:00",
        )
        result = self.runnable_result()
        event = result.task_events[0]
        event.link_type = "new_intent"
        event.link_id = None
        event.task_description.owner = "市场负责人"
        event.task_description.deadline = "明天下午四点前"
        event.task_description.deliverable = "可照着走的活动执行包"
        event.reason_codes = [
            "explicit_task_request",
            "explicit_deliverable",
            "explicit_owner",
            "explicit_deadline",
        ]
        members = [{
            "id": "marketing-owner",
            "name": "市场负责人",
            "actor_type": "human",
            "decision_authority": True,
        }, {
            "id": "campaign-agent",
            "name": "活动统筹助手",
            "actor_type": "agent",
        }]
        meta: dict = {}

        _normalize_agent_task_action(
            result,
            {"matched_signals": ["deadline", "deliverable"]},
            message,
            meta,
            group_members=members,
            formation_policy="auto_authorized",
        )

        self.assertIsNone(event.task_description.owner)
        self.assertNotIn("explicit_owner", event.reason_codes)
        self.assertEqual("create_agent_task", result.gm_agent_decision.action)
        self.assertIn(
            "ungrounded_new_task_owner_removed_for_system_planning",
            meta["semantic_normalizations"],
        )

    def test_authorized_request_then_deadline_dispatches_in_auto_mode(self) -> None:
        message = ChatMessage(
            id="m-multiturn-deadline",
            groupId="engine-policy-test",
            author="项目-周姐",
            authorId="project-owner",
            text="今天下班前给结论，范围只看测试租户，群里不要出现完整 token。",
            timestamp="2026-08-14T10:10:00+08:00",
        )
        result = self.runnable_result()
        result.message_role_in_task = "update_task"
        event = result.task_events[0]
        event.link_id = "candidate-access"
        event.formation_signal = "task_confirmed"
        event.task_description.title = "Agent 注册 403 排障与接入说明补全"
        event.task_description.owner = None
        event.task_description.deadline = "今天下班前"
        event.reason_codes = [
            "explicit_deadline",
            "authorized_decision",
            "natural_execution_commitment",
        ]
        members = [
            {
                "id": "project-owner",
                "name": "项目-周姐",
                "actor_type": "human",
                "decision_authority": True,
            },
            {
                "id": "platform-agent",
                "name": "平台支持助手",
                "actor_type": "agent",
                "metadata": {"capabilities": [{
                    "id": "agent_registration_troubleshooting",
                    "name": "Agent 注册排障",
                }]},
            },
        ]
        candidates = [{
            "id": "candidate-access",
            "status": "pending",
            "event": {
                "task_description": {
                    "title": "Agent 注册 403 排障与接入说明补全",
                    "objective": "排查测试租户 Agent 注册 403",
                    "deliverable": "根因结论与接入说明",
                },
                "reason_codes": [
                    "explicit_task_request",
                    "explicit_deliverable",
                    "authorized_decision",
                ],
            },
        }]
        meta: dict = {}

        _normalize_agent_task_action(
            result,
            {"matched_signals": ["deadline"]},
            message,
            meta,
            candidate_context=candidates,
            group_members=members,
            formation_policy="auto_authorized",
        )

        self.assertEqual("create_agent_task", result.gm_agent_decision.action)
        self.assertFalse(result.should_gm_agent_speak)
        self.assertEqual(
            "authorized_natural_commitment_defaulted_to_system_planning",
            meta["decision_override"],
        )

    def test_requirement_update_waits_for_a_later_execution_confirmation(self) -> None:
        message = ChatMessage(
            id="m-package-requirements",
            groupId="engine-policy-test",
            author="值班负责人-阿策",
            authorId="incident-lead",
            text=(
                "十点前给我一个能执行也能转发的包：影响证据、变更对照、"
                "止损步骤、观察指标、客户口径。根因没确认就明确写没确认。"
            ),
            timestamp="2026-08-14T09:20:00+08:00",
        )
        result = self.runnable_result()
        result.message_role_in_task = "update_task"
        result.task_events[0].formation_signal = "task_confirmed"
        result.task_events[0].task_description.owner = None
        result.message_acts = [MessageAct(
            act_type="confirm",
            semantic_kind="durable_work",
            operation="confirm",
            link_type="goal",
            link_id="goal-payment",
            goal_key="payment-package",
            goal="形成支付异常处置包",
            requested_effect="reversible",
            durability="durable",
            evidence_message_ids=[message.id],
            confidence=0.95,
        )]
        result.gm_agent_decision = GmAgentDecision(action="silence")
        members = [
            {
                "id": "incident-lead",
                "name": "值班负责人-阿策",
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
            formation_policy="auto_authorized",
        )

        self.assertEqual("silence", result.gm_agent_decision.action)
        self.assertNotIn("system_planning_defaulted", result.task_events[0].reason_codes)

    def test_authorized_execution_start_allows_existing_task_dispatch(self) -> None:
        message = ChatMessage(
            id="m-package-start",
            groupId="engine-policy-test",
            author="值班负责人-阿策",
            authorId="incident-lead",
            text="嗯，就按这些往下做，9:45 先给客户一次更新，不用等大家再开会对一遍。",
            timestamp="2026-08-14T09:10:00+08:00",
        )
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="decision",
            task_events=[TaskEvent(
                event_type="update",
                operation="commit_update",
                affected_fields=["scope"],
                link_type="task",
                link_id="task-payment-package",
                formation_signal="task_confirmed",
                task_description=StructuredTaskDescription(title="事故处置与客户同步包"),
                evidence_message_ids=[message.id],
                reason_codes=[
                    "authorized_decision",
                    "natural_execution_commitment",
                    "system_planning_requested",
                ],
                confidence=0.95,
            )],
            gm_agent_decision=GmAgentDecision(
                action="create_agent_task",
                reason_codes=[
                    "authorized_decision",
                    "natural_execution_commitment",
                    "system_planning_requested",
                    "agent_task_runnable",
                    "autonomous_safe_execution",
                ],
            ),
        )
        meta: dict = {}
        members = [
            {
                "id": "incident-lead",
                "name": "值班负责人-阿策",
                "actor_type": "human",
                "decision_authority": True,
            },
            {"id": "agent-data", "name": "数据助手", "actor_type": "agent"},
        ]
        store = TaskStateStore(group_members=members)
        store.tasks["task-payment-package"] = {
            "id": "task-payment-package",
            "title": "事故处置与客户同步包",
            "objective": "完成事故处置并向客户同步",
            "deliverable": "事故处置与客户同步包",
            "owner": "值班负责人-阿策",
            "deadline": "2026-08-14T10:00:00+08:00",
            "acceptance_criteria": ["处置包可执行并完成客户同步"],
            "status": "active",
            "has_unresolved_conflicts": False,
        }

        _enforce_intervention_obligation_policy(
            result,
            message,
            meta,
            state_store=store,
            group_members=members,
            formation_policy="auto_authorized",
        )

        self.assertEqual("create_agent_task", result.gm_agent_decision.action)
        self.assertEqual(
            "execution_effect_allowed",
            meta["intervention_policy"]["verdict"],
        )
        self.assertEqual(
            "allow_dispatch",
            meta["execution_effect_policy"]["action"],
        )
        self.assertFalse(result.should_gm_agent_speak)

    def test_near_term_new_task_clarifies_missing_owner_and_deadline(self) -> None:
        message = ChatMessage(
            id="m-near-term-gap",
            groupId="engine-policy-test",
            author="销售-许",
            text="我们需要一份本周续费风险客户电话名单，销售下午要开始逐个跟进。",
            timestamp="2026-08-14T10:00:00+08:00",
        )
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="new_task",
            task_events=[TaskEvent(
                event_type="create",
                operation="propose_update",
                affected_fields=["title", "deliverable"],
                link_type="new_intent",
                task_description=StructuredTaskDescription(
                    title="本周续费风险客户电话名单",
                    deliverable="续费风险客户电话名单",
                ),
                evidence_message_ids=[message.id],
                reason_codes=["explicit_deliverable"],
                confidence=0.9,
            )],
            gm_agent_decision=GmAgentDecision(action="silence"),
        )
        meta: dict = {}

        _enforce_collaboration_action(result, message, [], meta)

        self.assertEqual("ask_clarification", result.gm_agent_decision.action)
        self.assertIn("负责人", result.gm_agent_decision.message_draft or "")
        self.assertIn("明确截止时间", result.gm_agent_decision.message_draft or "")
        self.assertEqual(
            "time_critical_missing_handoff_clarification",
            meta["decision_override"],
        )

    def test_model_clarification_for_near_term_missing_handoff_passes_final_gate(self) -> None:
        message = ChatMessage(
            id="m-near-term-model-ask",
            groupId="engine-policy-test",
            author="销售-许",
            text="我们需要一份本周续费风险客户电话名单，销售下午要开始逐个跟进。",
            timestamp="2026-08-14T10:00:00+08:00",
        )
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="new_task",
            task_events=[TaskEvent(
                event_type="create",
                operation="propose_update",
                affected_fields=["title", "deliverable"],
                link_type="new_intent",
                task_description=StructuredTaskDescription(title="续费风险客户电话名单"),
                evidence_message_ids=[message.id],
                reason_codes=["explicit_deliverable"],
                confidence=0.9,
            )],
            gm_agent_decision=GmAgentDecision(
                action="ask_clarification",
                message_draft="请明确负责人和具体截止时间。",
                reason_codes=["explicit_deliverable"],
            ),
        )
        meta: dict = {}

        _enforce_intervention_obligation_policy(
            result,
            message,
            meta,
            state_store=TaskStateStore(),
        )

        self.assertEqual("ask_clarification", result.gm_agent_decision.action)
        self.assertEqual("allow", meta["intervention_policy"]["verdict"])
        self.assertEqual(
            "execution_blocking_ambiguity",
            meta["intervention_policy"]["obligation"],
        )

    def test_non_urgent_idea_does_not_trigger_missing_field_clarification(self) -> None:
        message = ChatMessage(
            id="m-future-idea",
            groupId="engine-policy-test",
            author="产品-苏",
            text="以后想做一份行业大会洞察周报，先记一下。",
            timestamp="2026-08-14T10:00:00+08:00",
        )
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="new_task",
            task_events=[TaskEvent(
                event_type="create",
                operation="propose_update",
                affected_fields=["title"],
                link_type="new_intent",
                task_description=StructuredTaskDescription(title="行业大会洞察周报"),
                evidence_message_ids=[message.id],
                reason_codes=["explicit_deliverable"],
                confidence=0.85,
            )],
            gm_agent_decision=GmAgentDecision(action="silence"),
        )

        _enforce_collaboration_action(result, message, [], {})

        self.assertEqual("silence", result.gm_agent_decision.action)

    def test_non_urgent_explicit_deliverable_missing_fields_stays_silent(self) -> None:
        message = ChatMessage(
            id="m-explicit-incomplete-work",
            groupId="engine-policy-test",
            author="产品-苏",
            text="需要一份新用户激活漏斗看板，按渠道和地区切片。",
            timestamp="2026-08-14T10:00:00+08:00",
        )
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="new_task",
            task_events=[TaskEvent(
                event_type="create",
                operation="propose_update",
                affected_fields=["title", "deliverable", "acceptance_criteria"],
                link_type="new_intent",
                formation_signal="task_proposed",
                task_description=StructuredTaskDescription(
                    title="新用户激活漏斗看板",
                    deliverable="新用户激活漏斗看板",
                    acceptance_criteria=["按渠道和地区切片"],
                ),
                evidence_message_ids=[message.id],
                reason_codes=["explicit_task_request", "explicit_deliverable"],
                confidence=0.9,
            )],
            gm_agent_decision=GmAgentDecision(action="silence"),
        )
        meta: dict = {}

        _enforce_collaboration_action(result, message, [], meta)

        self.assertEqual("silence", result.gm_agent_decision.action)
        self.assertNotIn("decision_override", meta)

    def test_model_missing_field_question_for_non_urgent_first_request_is_suppressed(self) -> None:
        message = ChatMessage(
            id="m-model-generic-missing-fields",
            groupId="engine-policy-test",
            author="产品-苏",
            text="请准备高风险续费客户跟进名单。",
            timestamp="2026-08-14T10:00:00+08:00",
        )
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="new_task",
            task_events=[TaskEvent(
                event_type="create",
                operation="propose_update",
                affected_fields=["title", "deliverable"],
                link_type="new_intent",
                formation_signal="task_proposed",
                task_description=StructuredTaskDescription(
                    title="高风险续费客户跟进名单",
                    deliverable="高风险续费客户跟进名单",
                ),
                evidence_message_ids=[message.id],
                reason_codes=[
                    "explicit_task_request",
                    "missing_required_fields",
                    "requires_human_confirmation",
                ],
                confidence=0.9,
            )],
            gm_agent_decision=GmAgentDecision(
                action="ask_clarification",
                message_draft="请明确负责人和截止时间。",
                reason_codes=[
                    "missing_required_fields",
                    "requires_human_confirmation",
                ],
            ),
        )
        meta: dict = {}

        _enforce_intervention_obligation_policy(
            result,
            message,
            meta,
            state_store=TaskStateStore(),
        )

        self.assertEqual("silence", result.gm_agent_decision.action)
        self.assertEqual("suppress", meta["intervention_policy"]["verdict"])
        self.assertEqual("none", meta["intervention_policy"]["obligation"])

    def test_explicit_owner_and_deadline_do_not_trigger_redundant_clarification(self) -> None:
        message = ChatMessage(
            id="m-handoff-complete",
            groupId="engine-policy-test",
            author="负责人-韩",
            text="唐来出，今天 17:00 前发许。每个客户带客户经理和下一步电话建议。",
            timestamp="2026-08-14T10:05:00+08:00",
        )
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="new_task",
            task_events=[TaskEvent(
                event_type="update",
                operation="commit_update",
                affected_fields=["owner", "deadline"],
                link_type="new_intent",
                task_description=StructuredTaskDescription(title="续费风险客户名单"),
                evidence_message_ids=[message.id],
                reason_codes=["authorized_decision"],
                confidence=0.9,
            )],
            gm_agent_decision=GmAgentDecision(action="silence"),
        )

        _enforce_collaboration_action(result, message, [], {})

        self.assertEqual("silence", result.gm_agent_decision.action)

    def test_authorized_owner_deadline_handoff_resolves_vague_prior_deadline(self) -> None:
        message = ChatMessage(
            id="m-final-handoff",
            groupId="engine-policy-test",
            author="负责人-韩",
            authorId="lead-han",
            text="唐来出，今天 17:00 前发许。每个客户带客户经理和下一步电话建议。",
            timestamp="2026-08-14T10:05:00+08:00",
        )
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="decision",
            task_events=[TaskEvent(
                event_type="update",
                operation="require_confirmation",
                affected_fields=["owner", "deadline"],
                link_type="candidate",
                link_id="candidate-renewal",
                task_description=StructuredTaskDescription(
                    title="续费风险客户名单",
                    owner="运营-唐",
                    deadline="2026-08-14T17:00:00+08:00",
                ),
                evidence_message_ids=[message.id],
                reason_codes=["explicit_owner", "explicit_deadline", "competing_values"],
                confidence=0.95,
            )],
            gm_agent_decision=GmAgentDecision(action="silence"),
        )
        candidates = [{
            "id": "candidate-renewal",
            "status": "pending",
            "event": {"task_description": {"deadline": "本周"}},
        }]
        meta: dict = {}

        _enforce_collaboration_action(
            result,
            message,
            candidates,
            meta,
            group_members=[{
                "id": "lead-han",
                "name": "负责人-韩",
                "actor_type": "human",
                "decision_authority": True,
            }],
        )

        self.assertEqual("silence", result.gm_agent_decision.action)
        self.assertNotIn("competing_values", result.task_events[0].reason_codes)
        self.assertIn(
            "authorized_owner_deadline_handoff_resolved_prior_value",
            meta["semantic_normalizations"],
        )

    def test_authorized_execution_confirmation_resolves_prior_deadline(self) -> None:
        message = ChatMessage(
            id="m-final-execution-confirmation",
            groupId="engine-policy-test",
            author="产品负责人-宁姐",
            authorId="lead-ning",
            text=(
                "好，今天 18 点前把脱敏证据、复现结果和恢复方案收成一份，"
                "按刚才这个边界开始查。"
            ),
            timestamp="2026-08-15T16:00:00+08:00",
        )
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="decision",
            task_events=[TaskEvent(
                event_type="update",
                operation="require_confirmation",
                formation_signal="task_confirmed",
                affected_fields=["deliverable", "deadline", "scope"],
                link_type="candidate",
                link_id="candidate-export",
                task_description=StructuredTaskDescription(
                    title="报表导出故障排查",
                    deliverable="脱敏证据、复现结果和恢复方案",
                    deadline="2026-08-15T18:00:00+08:00",
                    scope=["企业租户、网页端、文件大于50MB"],
                ),
                evidence_message_ids=[message.id],
                reason_codes=[
                    "explicit_deadline",
                    "explicit_task_confirmation",
                    "authorized_decision",
                    "competing_values",
                ],
                confidence=0.95,
            )],
            gm_agent_decision=GmAgentDecision(action="silence"),
        )
        candidates = [{
            "id": "candidate-export",
            "status": "pending",
            "event": {"task_description": {
                "title": "报表导出故障排查",
                "deadline": "2026-08-15T17:30:00+08:00",
            }},
        }]
        meta: dict = {}

        _enforce_collaboration_action(
            result,
            message,
            candidates,
            meta,
            group_members=[{
                "id": "lead-ning",
                "name": "产品负责人-宁姐",
                "actor_type": "human",
                "decision_authority": True,
            }],
        )

        self.assertEqual("silence", result.gm_agent_decision.action)
        self.assertNotIn("competing_values", result.task_events[0].reason_codes)
        self.assertIn(
            "authorized_execution_confirmation_resolved_prior_value",
            meta["semantic_normalizations"],
        )

    def test_authorized_task_confirmation_resolves_prior_deadline_without_start_phrase(self) -> None:
        message = ChatMessage(
            id="m-formal-confirmation",
            groupId="engine-policy-test",
            author="负责人-韩",
            authorId="lead-han",
            text=(
                "确认建成正式任务，负责人运营-唐；截止今天 17:00；"
                "按 CRM 导出结果验收。"
            ),
            timestamp="2026-07-19T10:04:00+08:00",
        )
        event = TaskEvent(
            event_type="create",
            operation="require_confirmation",
            formation_signal="task_confirmed",
            affected_fields=["deliverable", "deadline"],
            link_type="candidate",
            link_id="candidate-renewal",
            task_description=StructuredTaskDescription(
                title="高风险续费客户跟进名单",
                deliverable="按 CRM 导出结果验收的高风险续费客户跟进名单",
                deadline="2026-07-19T17:00:00+08:00",
            ),
            evidence_message_ids=[message.id],
            reason_codes=[
                "explicit_deadline",
                "authorized_decision",
                "competing_values",
            ],
            confidence=0.95,
        )
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="approval",
            task_events=[event],
            gm_agent_decision=GmAgentDecision(action="silence"),
        )
        candidates = [{
            "id": "candidate-renewal",
            "status": "pending",
            "event": {"task_description": {
                "title": "高风险续费客户跟进名单",
                "deadline": "2026-07-18T17:00:00+08:00",
            }},
        }]
        meta: dict = {}

        _enforce_collaboration_action(
            result,
            message,
            candidates,
            meta,
            group_members=[{
                "id": "lead-han",
                "name": "负责人-韩",
                "actor_type": "human",
                "decision_authority": True,
            }],
        )

        self.assertEqual("silence", result.gm_agent_decision.action)
        self.assertNotIn("competing_values", event.reason_codes)
        self.assertIn(
            "authorized_execution_confirmation_resolved_prior_value",
            meta["semantic_normalizations"],
        )

    def test_external_pressure_and_missing_input_trigger_dependency_reminder(self) -> None:
        message = ChatMessage(
            id="m-customer-blocked",
            groupId="engine-policy-test",
            author="客户成功-安安",
            text="两家大客户已经问第二遍了，我能先写口径，但受影响名单还没人给我。",
            timestamp="2026-08-14T09:07:00+08:00",
        )
        result = IntentResult(
            message_role_in_task="raise_risk",
            gm_agent_decision=GmAgentDecision(action="silence"),
        )
        meta: dict = {}

        _enforce_collaboration_action(result, message, [], meta)

        self.assertEqual("risk_reminder", result.gm_agent_decision.action)
        self.assertIn("受影响客户名单", result.gm_agent_decision.message_draft or "")
        self.assertEqual(
            "externally_blocked_dependency_reminder",
            meta["decision_override"],
        )

    def test_declared_work_plan_is_restored_when_provider_omits_event(self) -> None:
        message = ChatMessage(
            id="m-plan",
            groupId="engine-policy-test",
            author="客户成功-糖糖",
            text="我原本准备八点半发全量通知，那我先不发？",
            timestamp="2026-08-12T18:03:30+08:00",
        )
        result = IntentResult()
        meta: dict = {}

        _restore_declared_work_plan_track(
            result,
            message,
            prefilter_message(message).to_dict(),
            meta,
        )

        self.assertEqual(1, len(result.task_events))
        event = result.task_events[0]
        self.assertEqual("原全量通知", event.task_title)
        self.assertEqual("task_proposed", event.formation_signal)
        self.assertEqual("客户成功-糖糖", event.task_description.owner)
        self.assertEqual("2026-08-12T20:30:00+08:00", event.task_description.deadline)
        self.assertIn("等待有权者确认", event.task_description.constraints[0])

    def test_declared_work_plan_repair_does_not_override_provider_event(self) -> None:
        message = ChatMessage(
            id="m-plan-existing",
            groupId="engine-policy-test",
            author="产品",
            text="今晚这个版本还是九点全量吧？",
            timestamp="2026-08-12T18:00:00+08:00",
        )
        existing = TaskEvent(
            event_type="create",
            link_type="new_intent",
            formation_signal="task_proposed",
            task_description=StructuredTaskDescription(title="今晚版本发布"),
            evidence_message_ids=[message.id],
        )
        result = IntentResult(task_events=[existing])

        _restore_declared_work_plan_track(
            result,
            message,
            prefilter_message(message).to_dict(),
            {},
        )

        self.assertIs(existing, result.task_events[0])

    def test_declared_work_plan_detaches_provider_mislink_to_nearby_task(self) -> None:
        message = ChatMessage(
            id="m-notice-plan",
            groupId="engine-policy-test",
            author="客服-小周",
            text="我刚把全量补偿通知那版复制到草稿了，还没发，现在删？",
            timestamp="2026-08-14T10:05:30+08:00",
        )
        mislinked = TaskEvent(
            event_type="update",
            link_type="candidate",
            link_id="candidate-incident",
            task_description=StructuredTaskDescription(
                title="未命名任务",
                deliverable="删除全量补偿通知草稿",
            ),
            evidence_message_ids=[message.id],
        )
        result = IntentResult(task_events=[mislinked])

        _restore_declared_work_plan_track(
            result,
            message,
            prefilter_message(message).to_dict(),
            {},
        )

        self.assertEqual(1, len(result.task_events))
        self.assertEqual("new_intent", result.task_events[0].link_type)
        self.assertEqual("全量补偿通知模板", result.task_events[0].task_title)

    def test_cancelled_artifact_without_downstream_evidence_stays_silent(self) -> None:
        message = ChatMessage(
            id="m-cancel-template",
            groupId="engine-policy-test",
            author="客服负责人",
            text="删掉，旧模板作废。这次只处理确认重复扣券的人。",
            timestamp="2026-08-14T10:07:00+08:00",
        )
        event = TaskEvent(
            event_type="cancel",
            link_type="candidate",
            link_id="candidate-template",
            task_description=StructuredTaskDescription(title="全量补偿通知模板"),
            evidence_message_ids=[message.id],
            reason_codes=["explicit_cancellation", "authorized_decision"],
        )
        result = IntentResult(task_events=[event])

        meta: dict = {}

        _enforce_collaboration_action(result, message, [], meta)

        self.assertEqual("silence", result.gm_agent_decision.action)
        self.assertEqual("none", result.gm_agent_decision.external_action)
        self.assertIn(
            "standalone_cancellation_recorded_without_echo",
            meta["semantic_normalizations"],
        )

    def test_generic_cancel_event_uses_linked_artifact_identity(self) -> None:
        message = ChatMessage(
            id="m-cancel-linked-template",
            groupId="engine-policy-test",
            author="客服负责人",
            text="删掉，旧模板作废。这次只处理确认重复扣券的人。",
            timestamp="2026-08-14T10:07:00+08:00",
        )
        store = TaskStateStore()
        store.candidates = [{
            "id": "candidate-template",
            "status": "pending",
            "track_state": "pending_new_intent",
            "event": {
                "task_description": {"title": "全量补偿通知模板"},
                "evidence_message_ids": ["m-plan"],
            },
        }]
        result = IntentResult(task_events=[TaskEvent(
            event_type="cancel",
            link_type="candidate",
            link_id="candidate-template",
            formation_signal="task_rejected",
            task_description=StructuredTaskDescription(title="未命名任务"),
            evidence_message_ids=[message.id],
            reason_codes=["authorized_decision"],
        )])

        _repair_identity_sensitive_terminal_targets(result, message, store, {})

        event = result.task_events[0]
        self.assertEqual("cancel", event.event_type)
        self.assertEqual("全量补偿通知模板", event.task_title)
        self.assertIn("explicit_cancellation", event.reason_codes)

    def test_compound_task_deadlines_are_scoped_to_their_clauses(self) -> None:
        message = ChatMessage(
            id="m-compound-deadlines",
            groupId="engine-policy-test",
            author="负责人",
            text=(
                "明天中午前给我北河使用数据和问题清单；另外把周五四点"
                "内部复盘挪到下周一十点，屋子和人都不变。"
            ),
            timestamp="2026-08-14T10:00:00+08:00",
        )
        events = [
            TaskEvent(
                event_type="create",
                link_type="new_intent",
                formation_signal="task_confirmed",
                task_description=StructuredTaskDescription(
                    title="北河使用复盘",
                    deliverable="北河使用数据和问题清单",
                    deadline="2026-08-18T10:00:00+08:00",
                ),
                evidence_message_ids=[message.id],
            ),
            TaskEvent(
                event_type="create",
                link_type="new_intent",
                formation_signal="task_confirmed",
                task_description=StructuredTaskDescription(
                    title="内部复盘",
                    deliverable="内部复盘更新日程",
                    deadline="2026-08-18T10:00:00+08:00",
                ),
                evidence_message_ids=[message.id],
            ),
        ]
        result = IntentResult(task_events=events)

        _repair_compound_independent_event_scope(
            result,
            message,
            TaskStateStore(),
            {},
        )

        business = next(
            event for event in result.task_events
            if event.task_description.deliverable == "北河使用数据和问题清单"
        )
        schedule = next(
            event for event in result.task_events if event.task_title == "内部复盘"
        )
        self.assertEqual("2026-08-15T12:00:00+08:00", business.deadline)
        self.assertEqual("立即", schedule.deadline)
        self.assertIn("新日程：下周一十点", schedule.task_description.scope)

    def test_assisted_natural_commitment_requires_confirmation(self) -> None:
        message = ChatMessage(
            id="m-assisted-plan",
            groupId="engine-policy-test",
            author="增长负责人",
            authorId="user-growth-owner",
            text="目标和边界都定了。明天 15:00 前给我诊断与优化包，按这个推进。",
            timestamp="2026-07-23T10:00:00+08:00",
        )
        result = self.runnable_result()
        result.task_events[0].task_description.owner = None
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
            formation_policy="assisted",
        )

        self.assertEqual("suggest_agent_task", result.gm_agent_decision.action)
        self.assertTrue(result.should_gm_agent_speak)
        self.assertIn(
            "requires_human_confirmation",
            result.gm_agent_decision.reason_codes,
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

    def test_natural_commitment_preserves_inherited_human_accountability_owner(self) -> None:
        message = ChatMessage(
            id="m-natural-human-owner",
            groupId="engine-policy-test",
            author="Incident Lead",
            authorId="user-incident-lead",
            text=(
                "确认：9:45 给客户更新，10:00 交付完整处置包；"
                "按现有信息立即执行，不再等待复核。"
            ),
            timestamp="2026-08-01T10:00:00+08:00",
        )
        event = self.runnable_result().task_events[0]
        event.link_id = "candidate-incident"
        event.task_description.owner = None
        event.affected_fields = [
            field for field in event.affected_fields if field != "owner"
        ]
        candidate_event = self.runnable_result().task_events[0]
        candidate_event.link_type = "new_intent"
        candidate_event.link_id = None
        candidate_event.task_description.owner = "Release Engineer"
        candidate_event.reason_codes = [
            *candidate_event.reason_codes,
            "explicit_owner",
        ]
        members = [
            {
                "id": "user-incident-lead",
                "name": "Incident Lead",
                "actor_type": "human",
                "decision_authority": True,
            },
            {
                "id": "user-release",
                "name": "Release Engineer",
                "actor_type": "human",
            },
            {
                "id": "agent-incident",
                "name": "IncidentCoordinatorAgent",
                "actor_type": "agent",
            },
        ]
        store = TaskStateStore(group_members=members)
        store.candidates.append({
            "id": "candidate-incident",
            "status": "pending",
            "event": candidate_event.model_dump(),
        })
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="decision",
            task_events=[event],
            gm_agent_decision=GmAgentDecision(
                action="silence",
                reason_codes=["authorized_decision"],
            ),
        )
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

        self.assertEqual("silence", result.gm_agent_decision.action)
        self.assertNotIn("human_accountability_owner_preserved", meta)
        self.assertNotIn(
            "system_planning_defaulted",
            result.gm_agent_decision.reason_codes,
        )

    def test_authorized_delivery_then_commitment_keeps_human_owner_and_dispatches_agent(self) -> None:
        message = ChatMessage(
            id="m-natural-authorized-human-owner",
            groupId="engine-policy-test",
            author="Incident Lead",
            authorId="user-incident-lead",
            text="就按这些往下做，9:45 先给客户更新，不用再开会复核。",
            timestamp="2026-08-01T10:00:00+08:00",
        )
        event = self.runnable_result().task_events[0]
        event.link_id = "candidate-incident"
        event.task_description.owner = None
        event.affected_fields = [
            field for field in event.affected_fields if field != "owner"
        ]
        event.reason_codes = [
            "existing_candidate_match",
            "explicit_decision",
            "authorized_decision",
            "consensus_reached",
        ]
        candidate_event = self.runnable_result().task_events[0]
        candidate_event.link_type = "new_intent"
        candidate_event.link_id = None
        candidate_event.task_description.owner = "Release Engineer"
        candidate_event.reason_codes = [
            *candidate_event.reason_codes,
            "explicit_task_request",
            "authorized_decision",
            "explicit_owner",
        ]
        members = [
            {
                "id": "user-incident-lead",
                "name": "Incident Lead",
                "actor_type": "human",
                "decision_authority": True,
            },
            {
                "id": "user-release",
                "name": "Release Engineer",
                "actor_type": "human",
            },
            {
                "id": "agent-incident",
                "name": "IncidentCoordinatorAgent",
                "actor_type": "agent",
            },
        ]
        store = TaskStateStore(group_members=members)
        store.candidates.append({
            "id": "candidate-incident",
            "status": "pending",
            "event": candidate_event.model_dump(),
        })
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="decision",
            task_events=[event],
            gm_agent_decision=GmAgentDecision(
                action="silence",
                reason_codes=["authorized_decision"],
            ),
        )
        meta: dict = {}

        _normalize_agent_task_action(
            result,
            {"matched_signals": ["deadline"]},
            message,
            meta,
            candidate_context=store.candidates,
            state_store=store,
            group_members=members,
            formation_policy="auto_authorized",
        )

        self.assertEqual("create_agent_task", result.gm_agent_decision.action)
        self.assertEqual(
            "dispatch_agent",
            result.gm_agent_decision.external_action,
        )
        self.assertEqual(
            "Release Engineer",
            meta["human_accountability_owner_preserved"],
        )
        self.assertIn(
            "system_planning_defaulted",
            result.gm_agent_decision.reason_codes,
        )

    def test_natural_commitment_preserves_composite_human_accountability_owner(self) -> None:
        message = ChatMessage(
            id="m-natural-composite-human-owner",
            groupId="engine-policy-test",
            author="值班负责人-阿策",
            authorId="user-incident-lead",
            text=(
                "就按刚才这些信息往下做，9:45 给客户一次更新，"
                "10 点把完整处置包给我；不要等大家再开会对一遍了。"
            ),
            timestamp="2026-08-01T09:30:00+08:00",
        )
        members = [
            {
                "id": "user-incident-lead",
                "name": "值班负责人-阿策",
                "actor_type": "human",
                "decision_authority": True,
            },
            {
                "id": "user-release",
                "name": "发布-小程",
                "actor_type": "human",
            },
            {
                "id": "user-dev",
                "name": "研发-老周",
                "actor_type": "human",
            },
            {
                "id": "agent-incident",
                "name": "IncidentCoordinatorAgent",
                "actor_type": "agent",
            },
        ]
        store = TaskStateStore(group_members=members)
        task = _new_task_record("task-incident-package", "事故处置与客户同步包")
        task.update({
            "objective": "整合事故影响、止损与客户同步材料",
            "deliverable": "完整事故处置包",
            "deadline": "2026-08-01T10:00:00+08:00",
            "scope": ["影响证据", "变更对照", "止损步骤", "客户口径"],
            "owner": "发布-小程（配置）、研发-老周（补单）",
            "status": "active",
            "is_runnable": True,
            "dispatch_ready": True,
            "suggestion_ready": True,
            "has_unresolved_conflicts": False,
            "user_execution_plan": None,
        })
        store.tasks[task["id"]] = task
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="decision",
            task_events=[TaskEvent(
                event_type="update",
                operation="commit_update",
                affected_fields=["scope"],
                link_type="task",
                link_id=task["id"],
                task_description=StructuredTaskDescription(
                    title=task["title"],
                    scope=["9:45 给客户一次更新"],
                ),
                evidence_message_ids=[message.id],
                reason_codes=["authorized_decision"],
                confidence=0.95,
            )],
            gm_agent_decision=GmAgentDecision(
                action="group_sync",
                message_draft="已确认执行路径。",
                reason_codes=["authorized_decision"],
                confidence=0.95,
            ),
        )
        meta: dict = {}

        _normalize_agent_task_action(
            result,
            {"matched_signals": ["deadline"]},
            message,
            meta,
            state_store=store,
            group_members=members,
        )

        self.assertEqual("group_sync", result.gm_agent_decision.action)
        self.assertNotIn("human_accountability_owner_preserved", meta)
        self.assertNotIn(
            "system_planning_defaulted",
            result.gm_agent_decision.reason_codes,
        )

    def test_natural_commitment_restores_event_from_single_formal_human_owned_task(
        self,
    ) -> None:
        message = ChatMessage(
            id="m-formal-natural-confirmation",
            groupId="engine-policy-test",
            author="Incident Lead",
            authorId="user-incident-lead",
            text=(
                "信息已经齐了，发布负责人继续对变更负责，其他工作按群内能力分工，"
                "现在就开始做，10点交付完整处置包。"
            ),
            timestamp="2026-08-01T10:00:00+08:00",
        )
        members = [
            {
                "id": "user-incident-lead",
                "name": "Incident Lead",
                "actor_type": "human",
                "decision_authority": True,
            },
            {
                "id": "user-release",
                "name": "Release Engineer",
                "actor_type": "human",
            },
            {
                "id": "agent-incident",
                "name": "IncidentCoordinatorAgent",
                "actor_type": "agent",
            },
        ]
        store = TaskStateStore(group_members=members)
        store.tasks["task-incident"] = {
            "id": "task-incident",
            "title": "checkout-pay 成功率下降事故排查",
            "objective": "恢复支付成功率",
            "deliverable": "完整处置包",
            "owner": "Release Engineer",
            "deadline": "10:00",
            "scope": ["影响证据", "变更对照", "完整处置包"],
            "status": "active",
            "is_runnable": True,
            "dispatch_ready": True,
            "has_unresolved_conflicts": False,
            "user_execution_plan": None,
        }
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="decision",
            task_events=[],
            gm_agent_decision=GmAgentDecision(
                action="silence",
                reason_codes=["authorized_decision"],
            ),
        )
        meta: dict = {}

        _normalize_agent_task_action(
            result,
            {"matched_signals": ["task_verb"]},
            message,
            meta,
            candidate_context=[],
            state_store=store,
            group_members=members,
        )

        self.assertEqual(1, len(result.task_events))
        self.assertEqual("task", result.task_events[0].link_type)
        self.assertEqual("task-incident", result.task_events[0].link_id)
        self.assertEqual("create_agent_task", result.gm_agent_decision.action)
        self.assertIn(
            "natural_commitment_event_restored_from_single_runnable_task",
            meta["semantic_normalizations"],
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
        self.assertTrue(_is_natural_task_execution_commitment(
            "就按刚才这些信息往下做，9:45 给客户更新，十点把完整处置包给我；不要等大家再开会。"
        ))
        self.assertTrue(_is_natural_task_execution_commitment(
            "十点前我要一个能直接执行和转发的包。"
        ))
        self.assertTrue(_is_natural_task_execution_commitment(
            "海报改成 1080×1440，logo 下移 24px，今天 3 点前回传。"
        ))
        self.assertTrue(_is_natural_task_execution_commitment(
            "严格按依赖执行。"
        ))
        self.assertTrue(_is_natural_task_execution_commitment(
            "确认按上面两个最终方案执行。"
        ))
        self.assertTrue(_is_natural_task_execution_commitment(
            "这周五下午三点前给市场一版，事实后面都带链接，能用我们再继续扩。"
        ))
        self.assertTrue(_is_natural_task_execution_commitment(
            "那按原计划走，做完给我核心报表一致的结论，回滚也确认能用。"
        ))
        self.assertTrue(_is_natural_task_execution_commitment(
            "帮我把今天三点的项目周会挪到明天十点半，参会人不变。"
        ))
        self.assertFalse(_is_natural_task_execution_commitment(
            "这个方案可以考虑，是否下周开始推进？"
        ))
        self.assertFalse(has_explicit_execution_start_signal(
            "十点前给我一个能执行也能转发的包：影响证据、变更对照和客户口径。"
        ))
        self.assertTrue(has_explicit_execution_start_signal(
            "嗯，就按这些往下做，9:45 先给客户一次更新。"
        ))
        self.assertTrue(has_explicit_execution_start_signal(
            "口径就按这些，明天中午前给产品和市场，会议直接用。"
        ))
        internal_pilot = (
            "内部试点按这个顺序执行：TestAgent 先整理准确率、权限隔离和回归证据；"
            "完成后 RiskAgent 审查跨租户缓存风险；最后 CoordinatorAgent "
            "汇总是否允许开启内部试点。周五 17 点前交付。"
        )
        self.assertTrue(_is_natural_task_execution_commitment(internal_pilot))
        self.assertTrue(_message_defines_execution_topology(internal_pilot))
        self.assertTrue(_message_defines_execution_topology(
            "先完成 dry-run，再做风险审查，通过后再切换。"
        ))
        self.assertFalse(_message_defines_execution_topology(
            "嗯，就按这些往下做，9:45 先给客户一次更新，不用等大家再开会对一遍。"
        ))
        self.assertFalse(_message_defines_execution_topology(
            "范围都定了，周五前把切换包准备好。"
        ))

    def test_goal_followup_with_explicit_topology_uses_hybrid_task_route(self) -> None:
        message = ChatMessage(
            id="m-pricing-plan",
            groupId="engine-policy-test",
            author="产品负责人",
            text=(
                "定价任务先由 ResearchAgent 收集三家公开价盘，再做差异分析，"
                "最后形成两条定价建议；后两个环节由系统匹配合适 Agent，"
                "步骤顺序不要改。"
            ),
            timestamp="2026-08-02T10:00:00+08:00",
        )
        contexts, decisions = _route_batch_messages(
            [message],
            [prefilter_message(message)],
            goal_tracks=[{
                "id": "goal-pricing",
                "status": "ready",
                "goal": "收集竞品 AI 搜索收费方式并做价盘分析",
                "semantic_kind": "one_shot_action",
                "evidence_message_ids": ["m-pricing-request"],
            }],
            tasks={},
            candidates=[],
        )

        self.assertEqual(1, len(contexts))
        self.assertTrue(decisions[0].needs_message_acts)
        self.assertTrue(decisions[0].needs_task_intent)
        self.assertIn(
            "explicit_execution_topology_requires_task_projection",
            decisions[0].reason_codes,
        )

    def test_explicit_chinese_clock_reconciles_provider_timezone(self) -> None:
        message = ChatMessage(
            id="m-deadline",
            groupId="engine-policy-test",
            author="负责人",
            text="十点前把完整处置包给我。",
            timestamp="2026-08-01T07:03:00Z",
        )

        deadline = _normalize_single_explicit_deadline(
            "十点前（2026-08-01T10:00:00Z）",
            message,
        )

        self.assertEqual("2026-08-01T10:00:00+08:00", deadline)

    def test_naive_iso_deadline_inherits_message_timezone(self) -> None:
        message = ChatMessage(
            id="m-local-deadline",
            groupId="engine-policy-test",
            author="owner",
            text="十点前把完整处置包给我。",
            timestamp="2026-07-31T09:20:20+08:00",
        )

        deadline = _normalize_single_explicit_deadline(
            "2026-07-31T10:00:00",
            message,
        )

        self.assertEqual("2026-07-31T10:00:00+08:00", deadline)

    def test_relative_weekday_deadline_is_anchored_to_message_time(self) -> None:
        message = ChatMessage(
            id="m-relative-weekday",
            groupId="engine-policy-test",
            author="负责人",
            text="周一 18 点前给我完整上线包。",
            timestamp="2026-07-31T10:26:00+08:00",
        )

        deadline = _normalize_single_explicit_deadline(
            "2026-07-31T18:00:00+08:00",
            message,
        )

        self.assertEqual("2026-08-03T18:00:00+08:00", deadline)

    def test_native_multi_task_deadline_is_not_overwritten_by_sibling_clock(self) -> None:
        message = ChatMessage(
            id="ptb_006",
            groupId="engine-policy-test",
            author="客户负责人-娟姐",
            text=(
                "那明天中午前给我北河的使用数据、问题清单和下周跟进项；"
                "哦对，另外把周五四点内部复盘挪到下周一十点，屋子和人都不变。"
            ),
            timestamp="2026-08-14T10:00:00+08:00",
        )
        event = TaskEvent(
            event_type="update",
            operation="propose_update",
            affected_fields=["deliverable", "deadline"],
            link_type="candidate",
            link_id="candidate-north-river",
            task_description=StructuredTaskDescription(
                title="北河失败调用问题复盘收口",
                deliverable="北河使用数据、问题清单和下周跟进项",
                deadline="2026-08-15T12:00:00+08:00",
            ),
            evidence_message_ids=[message.id],
            reason_codes=["explicit_deliverable", "explicit_deadline"],
            confidence=0.92,
        )
        result = IntentResult(task_events=[event])
        meta = {"task_delta_contract": {
            "source": "native_v3",
            "deltas": [{
                "link_type": "candidate",
                "link_id": "candidate-north-river",
                "field_ops": [{
                    "field": "deadline",
                    "operation": "set",
                    "value": "明天中午前",
                }],
            }],
        }}

        _normalize_task_event_semantics(result, message, meta, [])

        self.assertEqual(
            "2026-08-15T12:00:00+08:00",
            event.task_description.deadline,
        )
        self.assertNotIn(
            "provider_deadline_reconciled_with_message_time",
            meta.get("semantic_normalizations", []),
        )

    def test_chinese_afternoon_deadline_uses_24_hour_clock(self) -> None:
        message = ChatMessage(
            id="m-afternoon-deadline",
            groupId="engine-policy-test",
            author="负责人",
            text="明天下午四点前给我一版完整上线方案。",
            timestamp="2026-07-31T10:24:12+08:00",
        )

        deadline = _normalize_single_explicit_deadline(
            "2026-08-01T04:00:00+08:00",
            message,
        )

        self.assertEqual("2026-08-01T16:00:00+08:00", deadline)

    def test_omitted_explicit_deadline_is_recovered_for_task_event(self) -> None:
        message = ChatMessage(
            id="m-omitted-deadline",
            groupId="engine-policy-test",
            author="负责人",
            text=(
                "把数据、人群、预算和上线缺口收一下，"
                "明天下午四点前给我一版能直接执行的方案。"
            ),
            timestamp="2026-07-31T10:24:12+08:00",
        )
        result = IntentResult(task_events=[TaskEvent(
            event_type="create",
            link_type="new_intent",
            formation_signal="task_confirmed",
            task_description=StructuredTaskDescription(
                title="活动方案整合",
                deliverable="可直接执行的方案",
            ),
            evidence_message_ids=[message.id],
            reason_codes=["authorized_decision"],
        )])
        meta: dict = {}

        _normalize_task_event_semantics(result, message, meta, [])

        event = result.task_events[0]
        self.assertEqual(
            "2026-08-01T16:00:00+08:00",
            event.task_description.deadline,
        )
        self.assertIn("deadline", event.affected_fields)
        self.assertIn("explicit_deadline", event.reason_codes)
        self.assertIn(
            "omitted_deadline_recovered_from_current_message",
            meta["semantic_normalizations"],
        )

    def test_clock_fact_is_not_inferred_as_deadline(self) -> None:
        message = ChatMessage(
            id="m-clock-fact",
            groupId="engine-policy-test",
            author="数据",
            text="今天 09:01 开始出现支付失败，样本共 386 笔。",
            timestamp="2026-07-31T09:18:15+08:00",
        )
        result = IntentResult(task_events=[TaskEvent(
            event_type="update",
            link_type="new_intent",
            task_description=StructuredTaskDescription(title="支付影响分析"),
            evidence_message_ids=[message.id],
        )])

        _normalize_task_event_semantics(result, message, {}, [])

        self.assertIsNone(result.task_events[0].task_description.deadline)

    def test_reschedule_contract_separates_execution_sla_from_event_time(self) -> None:
        message = ChatMessage(
            id="m-reschedule-contract",
            groupId="engine-policy-test",
            author="项目负责人",
            text=(
                "帮我把今天三点的项目周会挪到明天十点半，还是海棠间，"
                "人别动；撞销售早会的话以周会为准。"
            ),
            timestamp="2026-08-12T08:57:00+08:00",
        )
        result = IntentResult(task_events=[TaskEvent(
            event_type="decision",
            link_type="new_intent",
            formation_signal="task_confirmed",
            task_description=StructuredTaskDescription(
                title="调整项目周会时间",
                deadline="2026-08-13T10:30:00+08:00",
            ),
            evidence_message_ids=[message.id],
        )])

        _normalize_schedule_task_contract(result, message, {})

        event = result.task_events[0]
        self.assertEqual("立即", event.task_description.deadline)
        self.assertIn(
            "原日程失效且新邀请发送给原参会人",
            event.task_description.acceptance_criteria,
        )
        self.assertTrue(any("销售早会" in item for item in event.task_description.risks))

    def test_composite_enterprise_bundle_preserves_business_objective(self) -> None:
        message = ChatMessage(
            id="m-enterprise-bundle",
            groupId="engine-policy-test",
            author="交付负责人",
            text=(
                "周一 18 点前给我一个上线包，数据映射、SSO、KMS 和日志、"
                "安全白名单、UAT、切换和回滚都要能对上。"
            ),
            timestamp="2026-07-31T10:26:00+08:00",
        )
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="new_task",
            task_events=[TaskEvent(
                event_type="create",
                operation="commit_update",
                affected_fields=["title", "objective", "deliverable", "scope"],
                link_type="new_intent",
                formation_signal="task_confirmed",
                task_description=StructuredTaskDescription(
                    title="准备北辰科技上线切换包",
                    objective=(
                        "完成北辰科技数据、集成、安全和业务验收准备，"
                        "形成可用于客户演示和正式上线的切换包。"
                    ),
                    deliverable="北辰科技上线切换包",
                    scope=["北辰科技一期上线"],
                ),
                evidence_message_ids=[message.id],
                confidence=0.96,
            )],
            gm_agent_decision=GmAgentDecision(action="create_agent_task"),
        )
        meta: dict = {}

        _shape_composite_bundle_event(
            result,
            message,
            TaskStateStore(),
            meta,
        )

        description = result.task_events[0].task_description
        self.assertEqual(
            "完成北辰科技数据、集成、安全和业务验收准备，"
            "形成可用于客户演示和正式上线的切换包。",
            description.objective,
        )
        self.assertEqual("北辰科技上线切换包", description.deliverable)
        self.assertIn("数据映射与迁移", description.scope)
        self.assertIn("身份与系统集成", description.scope)
        self.assertIn("安全与权限", description.scope)
        self.assertIn("测试与验收", description.scope)

    def test_incident_bundle_does_not_turn_orders_into_data_migration_scope(self) -> None:
        store = TaskStateStore()
        store.add_message(ChatMessage(
            id="m-incident-bundle",
            groupId="engine-policy-test",
            author="Finance",
            text="事故处置包需要包括影响证据、变更对照、止损步骤、观察指标和客户口径。",
            timestamp="2026-07-13T00:00:00Z",
        ))
        store.candidates.append({
            "id": "candidate-incident",
            "status": "pending",
            "event": {
                "task_description": {
                    "title": "checkout-pay 成功率下降事故排查",
                    "objective": "核定影响、变更关联和止损步骤",
                    "deliverable": "事故处置材料",
                    "scope": [
                        "失败订单 386 笔，用户工单 17 个",
                        "影响证据",
                        "变更对照",
                        "止损步骤",
                        "观察指标",
                        "客户口径",
                        "根因分析",
                    ],
                },
                "evidence_message_ids": ["m-incident-bundle"],
            },
        })
        message = self.message(
            "就按刚才这些信息往下做，9:45 给客户一次更新，"
            "10 点把完整处置包给我。"
        )
        event = TaskEvent(
            event_type="decision",
            operation="require_confirmation",
            affected_fields=["objective", "deliverable", "scope"],
            link_type="candidate",
            link_id="candidate-incident",
            formation_signal="task_confirmed",
            task_description=StructuredTaskDescription(
                title="事故处置包整合",
                deliverable="完整事故处置包",
                scope=[
                    "失败订单 386 笔，用户工单 17 个",
                    "影响证据",
                    "变更对照",
                    "止损步骤",
                    "观察指标",
                    "客户口径",
                    "根因分析",
                ],
            ),
            evidence_message_ids=[message.id],
            reason_codes=[
                "authorized_decision",
                "natural_execution_commitment",
            ],
            confidence=0.9,
        )
        result = IntentResult(task_events=[event])

        _shape_composite_bundle_event(result, message, store, {})

        self.assertIn("事故处置", event.task_description.objective)
        self.assertIn("影响证据", event.task_description.objective)
        self.assertNotIn("数据映射与迁移", event.task_description.objective)
        self.assertNotIn("数据映射与迁移", event.task_description.scope)

    def test_migration_bundle_does_not_turn_profile_entity_into_marketing_work(self) -> None:
        store = TaskStateStore()
        for message_id, text in (
            (
                "m-migration",
                "会员画像要从旧仓迁到新湖仓，先做 5% canary 再扩大。",
            ),
            (
                "m-acceptance",
                "验收要核对主键、标签并完成回滚演练。",
            ),
        ):
            store.add_message(ChatMessage(
                id=message_id,
                groupId="engine-policy-test",
                author="项目组",
                text=text,
                timestamp="2026-08-03T10:00:00+08:00",
            ))
        store.candidates.append({
            "id": "candidate-migration",
            "status": "pending",
            "event": {
                "task_description": {
                    "title": "会员画像数据迁移",
                    "objective": "使用冻结快照完成 canary 迁移与验收",
                    "deliverable": "会员画像迁移切换包",
                    "scope": ["会员画像数据", "5% canary", "回滚演练"],
                },
                "evidence_message_ids": ["m-migration", "m-acceptance"],
            },
        })
        message = self.message(
            "按新的 5% canary 方案推进，最终给我一份完整切换包。"
        )
        store.add_message(message)
        event = TaskEvent(
            event_type="decision",
            operation="commit_update",
            affected_fields=["objective", "deliverable", "scope"],
            link_type="candidate",
            link_id="candidate-migration",
            formation_signal="task_confirmed",
            task_description=StructuredTaskDescription(
                title="完整切换包",
                objective=(
                    "整合数据映射与迁移、测试与验收、切换与回滚、"
                    "观察指标、营销策略，形成可直接执行的完整交付物。"
                ),
                deliverable="完整切换包",
                scope=[
                    "数据映射与迁移",
                    "测试与验收",
                    "切换与回滚",
                    "观察指标",
                    "营销策略",
                    "会员画像数据",
                ],
            ),
            evidence_message_ids=[message.id],
            reason_codes=[
                "authorized_decision",
                "natural_execution_commitment",
            ],
            confidence=0.95,
        )
        result = IntentResult(task_events=[event])
        meta: dict = {}

        _shape_composite_bundle_event(result, message, store, meta)

        self.assertIn("数据映射与迁移", event.task_description.objective)
        self.assertIn("切换与回滚", event.task_description.objective)
        self.assertNotIn("营销策略", event.task_description.objective)
        self.assertNotIn("营销策略", event.task_description.scope)
        self.assertIn("会员画像数据", event.task_description.scope)
        self.assertEqual(
            ["营销策略"],
            meta["unsupported_bundle_domains_pruned"]["values"][-1:],
        )

    def test_same_candidate_events_coalesce_even_when_provider_titles_drift(self) -> None:
        message = self.message("按刚才的信息继续，十点交完整处置包。")
        parent = TaskEvent(
            event_type="decision",
            operation="require_confirmation",
            affected_fields=["objective", "scope"],
            link_type="candidate",
            link_id="candidate-incident",
            formation_signal="task_confirmed",
            task_description=StructuredTaskDescription(
                title="事故处置包整合",
                objective="整合影响证据、止损步骤和客户口径",
                scope=["影响证据", "止损步骤", "客户口径"],
            ),
            evidence_message_ids=[message.id],
            confidence=0.9,
        )
        shadow = TaskEvent(
            event_type="update",
            operation="require_confirmation",
            affected_fields=["scope", "constraints"],
            link_type="candidate",
            link_id="candidate-incident",
            formation_signal="task_confirmed",
            task_description=StructuredTaskDescription(
                title="checkout-pay 成功率下降事故排查",
                scope=["9:45 给客户更新"],
            ),
            field_mutations=[FieldMutation(
                field="constraints",
                operation="add",
                semantic_key="proceed_without_reopen",
                value="不再等大家开会确认",
                evidence_message_ids=[message.id],
            )],
            evidence_message_ids=[message.id],
            confidence=0.9,
        )
        result = IntentResult(task_events=[parent, shadow])

        _coalesce_overlapping_task_events(result, message, {})

        self.assertEqual(1, len(result.task_events))
        merged = result.task_events[0]
        self.assertEqual("事故处置包整合", merged.task_title)
        self.assertIn("9:45 给客户更新", merged.task_description.scope)
        self.assertEqual(
            "不再等大家开会确认",
            merged.field_mutations[0].value,
        )

    def test_conversational_bundle_replaces_narrow_identity_and_collects_evidence(self) -> None:
        store = TaskStateStore()
        for message_id, author, text in (
            (
                "m-poster",
                "市场",
                "把竖版海报改成 1080×1440，今天三点前回传。",
            ),
            (
                "m-data",
                "数据",
                "去年数据粗看完了：渠道成交率不同，预算有限不建议平均撒。",
            ),
            (
                "m-gap",
                "运营",
                "还差优惠配置、素材授权、落地页负责人和现场 checklist。",
            ),
        ):
            store.add_message(ChatMessage(
                id=message_id,
                groupId="engine-policy-test",
                author=author,
                text=text,
                timestamp="2026-07-31T10:00:00+08:00",
            ))
        store.goal_tracks.append({
            "id": "goal-poster",
            "goal": "调整竖版海报尺寸并回传",
            # Reproduce a provider-linked unrelated update that regressed the
            # Goal status even though its external command is still live.
            "status": "collecting",
            "execution_binding": {
                "command_id": "command-poster",
                "status": "requested",
            },
            "evidence_message_ids": ["m-poster"],
        })
        store.agent_tasks.append({
            "id": "agent-task-poster",
            "title": "竖版海报尺寸调整",
            "objective": "调整海报尺寸和 logo 位置",
            "deliverable": "调整后的竖版海报",
            "status": "awaiting_dispatch_authorization",
            "evidence_message_ids": ["m-poster"],
        })
        message = ChatMessage(
            id="m-bundle",
            groupId="engine-policy-test",
            author="负责人",
            text=(
                "就按今天聊出来的这些收一下，数据、人群、玩法、预算、合规和"
                "上线缺口都放进去，明天下午四点前给我一版团队拿来就能开干的。"
            ),
            timestamp="2026-07-31T10:30:00+08:00",
        )
        store.add_message(message)
        result = IntentResult(task_events=[TaskEvent(
            event_type="update",
            operation="commit_update",
            affected_fields=["deliverable", "scope", "deadline"],
            link_type="candidate",
            link_id="candidate-budget",
            formation_signal="task_confirmed",
            task_description=StructuredTaskDescription(
                title="活动预算与场租",
                objective="确认活动预算和场租",
                deliverable="覆盖数据、人群、玩法、预算、合规和上线缺口的执行方案",
                deadline="明天下午四点",
                scope=["数据", "人群", "玩法", "预算", "合规", "上线缺口"],
            ),
            evidence_message_ids=[message.id],
            reason_codes=["authorized_decision", "natural_execution_commitment"],
            confidence=0.95,
        )])
        meta: dict = {}

        _shape_composite_bundle_event(result, message, store, meta)
        _enrich_composite_task_evidence(result, message, store, meta)

        event = result.task_events[0]
        self.assertEqual("综合交付包", event.task_title)
        self.assertIn("营销策略", event.task_description.objective)
        self.assertIn("预算与成本", event.task_description.objective)
        self.assertIn("合规审查", event.task_description.objective)
        self.assertIn("m-data", event.evidence_message_ids)
        self.assertIn("m-gap", event.evidence_message_ids)
        self.assertNotIn("m-poster", event.evidence_message_ids)
        self.assertIn("m-poster", meta["composite_evidence_pruned"])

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

    def test_unowned_privileged_incident_dependency_forces_reminder(self) -> None:
        message = self.message(
            "我可以做配置，但补单这块我没权限，老周你那边有人吗？"
        )
        result = self.runnable_result()
        result.gm_agent_decision = GmAgentDecision(
            action="group_sync",
            message_draft="已记录配置负责人。",
            reason="同步进度",
            confidence=0.8,
        )
        meta: dict = {}

        _enforce_unowned_privileged_dependency_reminder(result, message, meta)

        self.assertEqual("risk_reminder", result.gm_agent_decision.action)
        self.assertIn("有权限", result.gm_agent_decision.message_draft)
        self.assertIn(
            "missing_required_fields",
            result.gm_agent_decision.reason_codes,
        )
        self.assertEqual(
            "unowned_privileged_dependency_risk_reminder",
            meta["decision_override"],
        )

    def test_permission_diagnostic_question_is_not_owner_gap_reminder(self) -> None:
        message = self.message("Agent 注册时提示没有权限，是什么问题？")
        result = self.runnable_result()
        original_action = result.gm_agent_decision.action
        meta: dict = {}

        _enforce_unowned_privileged_dependency_reminder(result, message, meta)

        self.assertEqual(original_action, result.gm_agent_decision.action)
        self.assertNotIn("decision_override", meta)

    def test_unowned_uat_admin_permission_forces_reminder(self) -> None:
        message = self.message(
            "新密码能登录但没有管理员权限，UAT 要建测试用户，这个权限现在也没人处理。"
        )
        result = self.runnable_result()
        meta: dict = {}

        _enforce_unowned_privileged_dependency_reminder(result, message, meta)

        self.assertEqual("risk_reminder", result.gm_agent_decision.action)
        self.assertTrue(result.should_gm_agent_speak)
        self.assertEqual(
            "unowned_privileged_dependency_risk_reminder",
            meta["decision_override"],
        )

    def test_time_critical_unowned_authorization_forces_reminder(self) -> None:
        message = self.message(
            "谁去找商场补授权？五点就截单，别到四点五十才发现没人问。"
        )
        result = self.runnable_result()
        meta: dict = {}

        _enforce_unowned_privileged_dependency_reminder(result, message, meta)

        self.assertEqual("risk_reminder", result.gm_agent_decision.action)
        self.assertTrue(result.should_gm_agent_speak)
        self.assertIn("missing_required_fields", result.gm_agent_decision.reason_codes)
        self.assertEqual(
            "unowned_privileged_dependency_risk_reminder",
            meta["decision_override"],
        )

    def test_unavailable_owner_and_missing_publish_permission_forces_reminder(self) -> None:
        message = self.message(
            "小唐请假，我也没权限发正式环境，这个上线动作现在没人接。"
        )
        result = self.runnable_result()
        meta: dict = {}

        _enforce_unowned_privileged_dependency_reminder(result, message, meta)

        self.assertEqual("risk_reminder", result.gm_agent_decision.action)
        self.assertTrue(result.should_gm_agent_speak)
        self.assertIn("risk_or_blocker", result.gm_agent_decision.reason_codes)
        self.assertEqual(
            "unowned_privileged_dependency_risk_reminder",
            meta["decision_override"],
        )

    def test_partial_owner_chain_with_external_input_deadline_forces_reminder(self) -> None:
        message = self.message(
            "平台侧我能配，CIDR 我拿不到，销售或客户成功得去问，而且安全审批最晚要留半天。"
        )
        result = self.runnable_result()
        meta: dict = {}

        _enforce_unowned_privileged_dependency_reminder(result, message, meta)

        self.assertEqual("risk_reminder", result.gm_agent_decision.action)
        self.assertIn("CIDR", result.gm_agent_decision.message_draft)
        self.assertEqual("partial_owner_chain_risk_reminder", meta["decision_override"])

    def test_composite_new_intent_does_not_merge_into_contract_candidate(self) -> None:
        candidate = {
            "event": {
                "task_description": {
                    "title": "北辰合同条款查询",
                    "objective": "核对合同上线日和延期条款",
                    "deliverable": "合同摘要",
                    "scope": ["合同", "补充协议", "手机号空值用 null"],
                }
            }
        }
        message = self.message(
            "周一前给我完整上线包，数据映射、SSO、KMS、UAT、切换回滚都要对上。"
        )
        event = TaskEvent(
            event_type="create",
            operation="propose_update",
            affected_fields=["title", "scope"],
            link_type="new_intent",
            task_description=StructuredTaskDescription(
                title="北辰上线包整合",
                scope=["数据映射", "SSO", "KMS", "UAT", "切换回滚"],
            ),
            evidence_message_ids=[message.id],
            reason_codes=["explicit_task_request"],
            confidence=0.9,
        )

        self.assertTrue(
            _new_intent_conflicts_with_candidate(candidate, message, event)
        )

    def test_direct_contract_lookup_suppresses_duplicate_task_candidate(self) -> None:
        message = self.message(
            "帮我查一下北辰合同和补充协议里的上线日、延期通知条款，中午前把原文位置和摘要放群文件。"
        )
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="new_task",
            task_events=[TaskEvent(
                event_type="create",
                operation="propose_update",
                affected_fields=["title", "objective", "deliverable", "deadline"],
                link_type="new_intent",
                formation_signal="task_proposed",
                task_description=StructuredTaskDescription(
                    title="北辰合同条款查询与摘要",
                    objective="查询北辰合同的上线日和延期通知条款",
                    deliverable="原文位置和摘要",
                    deadline="中午前",
                ),
                evidence_message_ids=[message.id],
                confidence=0.85,
            )],
            message_acts=[MessageAct(
                act_type="request",
                semantic_kind="business_lookup",
                operation="open",
                link_type="new_goal",
                goal_key="contract_lookup",
                goal="查询北辰合同的上线日和延期通知条款",
                requested_effect="reversible",
                durability="durable",
                required_capabilities=["contract_lookup"],
                evidence_message_ids=[message.id],
                confidence=0.95,
            )],
        )
        meta: dict = {}

        _suppress_direct_goal_task_projection(result, message, meta)

        self.assertEqual([], result.task_events)
        self.assertEqual("business_lookup", result.message_acts[0].semantic_kind)
        self.assertEqual("read_only", result.message_acts[0].requested_effect)
        self.assertEqual("session", result.message_acts[0].durability)
        self.assertIn(
            "direct_read_only_task_projection_suppressed",
            meta["semantic_normalizations"],
        )

    def test_direct_schedule_uses_task_lane_not_duplicate_goal_execution(self) -> None:
        message = self.message(
            "把今天 14:00 的支付复盘会挪到 16:30，海棠间和参会人不变。"
        )
        result = IntentResult(
            is_task_related=True,
            task_events=[TaskEvent(
                event_type="update",
                operation="require_confirmation",
                affected_fields=["title", "objective", "deadline"],
                link_type="new_intent",
                formation_signal="task_proposed",
                task_description=StructuredTaskDescription(
                    title="调整支付复盘会时间",
                    objective="将支付复盘会挪到 16:30",
                    deadline="2026-08-03T16:30:00+08:00",
                ),
                evidence_message_ids=[message.id],
            )],
            message_acts=[MessageAct(
                act_type="request",
                semantic_kind="task_update",
                operation="open",
                link_type="new_goal",
                goal_key="reschedule_review",
                goal="调整支付复盘会时间",
                requested_effect="reversible",
                durability="scheduled",
                required_capabilities=["schedule_update"],
                evidence_message_ids=[message.id],
                confidence=0.95,
            )],
        )
        meta: dict = {}

        _normalize_direct_goal_execution_lanes(result, message, meta)
        _suppress_direct_goal_task_projection(result, message, meta)

        self.assertEqual([], result.message_acts)
        self.assertEqual(1, len(result.task_events))
        self.assertEqual(
            "direct_scheduled_task_lane",
            meta["task_projection_guard"]["reason"],
        )
        self.assertIn(
            "duplicate_scheduled_goal_execution_suppressed",
            meta["semantic_normalizations"],
        )

    def test_final_bundle_commitment_rebinds_stale_candidate_to_formal_task(self) -> None:
        store = TaskStateStore()
        task = _new_task_record("task-golive", "北辰上线包整合")
        task.update({
            "objective": "整合数据映射、SSO、安全、UAT 和切换回滚",
            "deliverable": "完整上线切换包",
            "deadline": "2026-07-31T18:00:00+08:00",
            "scope": ["数据映射", "SSO", "KMS 和日志", "UAT", "切换回滚"],
            "status": "active",
        })
        store.tasks[task["id"]] = task
        message = self.message(
            "就按周二演示倒排，周一 18 点前把完整切换包收齐；卡点、负责人和最晚解决时间都写清楚。"
        )
        event = TaskEvent(
            event_type="update",
            operation="propose_update",
            affected_fields=["title", "deadline", "scope", "constraints"],
            link_type="candidate",
            link_id="candidate-contract",
            formation_signal="task_confirmed",
            task_description=StructuredTaskDescription(
                title="北辰合同条款查询与摘要",
                deadline="2026-07-31T18:00:00+08:00",
                scope=["完整切换包"],
                constraints=["按周二演示倒排并写清卡点和负责人"],
            ),
            evidence_message_ids=[message.id],
            reason_codes=["authorized_decision", "explicit_task_confirmation"],
            confidence=0.85,
        )
        result = IntentResult(task_events=[event])
        meta: dict = {}

        _repair_natural_commitment_task_target(result, message, store, meta)

        repaired = result.task_events[0]
        self.assertEqual("task", repaired.link_type)
        self.assertEqual("task-golive", repaired.link_id)
        self.assertEqual("commit_update", repaired.operation)
        self.assertEqual("none", repaired.formation_signal)
        self.assertEqual("北辰上线包整合", repaired.task_title)
        self.assertNotIn("title", repaired.affected_fields)
        self.assertGreaterEqual(repaired.confidence, 0.9)
        self.assertIn("context_reference", repaired.reason_codes)

    def test_authorized_narrow_milestone_commits_exact_task_link(self) -> None:
        store = TaskStateStore()
        task = _new_task_record("task-payment", "checkout-pay 事故处置包")
        task.update({
            "objective": "整合影响证据、变更对照、止损步骤和客户口径",
            "deliverable": "完整事故处置包",
            "scope": ["影响证据", "变更对照", "止损步骤", "客户口径"],
            "status": "active",
        })
        store.tasks[task["id"]] = task
        message = self.message(
            "就按这些信息往下做，9:45 给客户一次更新，10 点把完整处置包给我。"
        )
        event = TaskEvent(
            event_type="update",
            operation="propose_update",
            affected_fields=["scope"],
            link_type="task",
            link_id=task["id"],
            formation_signal="none",
            task_description=StructuredTaskDescription(
                title=task["title"],
                scope=["9:45 给客户一次更新"],
            ),
            evidence_message_ids=[message.id],
            reason_codes=[
                "authorized_decision",
                "natural_execution_commitment",
            ],
            confidence=0.85,
        )
        result = IntentResult(task_events=[event])

        _repair_natural_commitment_task_target(result, message, store, {})

        self.assertEqual("commit_update", event.operation)
        self.assertEqual("task", event.link_type)
        self.assertEqual(task["id"], event.link_id)
        self.assertIn("existing_task_match", event.reason_codes)

    def test_authorized_candidate_update_uses_canonical_task_and_prunes_ungrounded_domains(
        self,
    ) -> None:
        store = TaskStateStore()
        task = _new_task_record("task-payment", "checkout-pay 事故处置包")
        task.update({
            "objective": "整合影响证据、变更对照、止损步骤、观察指标和客户口径",
            "deliverable": "完整事故处置包",
            "scope": ["影响证据", "变更对照", "止损步骤", "客户口径"],
            "status": "active",
        })
        store.tasks[task["id"]] = task
        store.candidates.append({
            "id": "candidate-payment",
            "status": "pending",
            "target_task_id": task["id"],
            "event": {
                "task_description": {
                    "title": task["title"],
                    "objective": task["objective"],
                    "deliverable": task["deliverable"],
                    "scope": task["scope"],
                },
            },
        })
        message = self.message(
            "就按刚才这些信息往下做，9:45 给客户一次更新，"
            "10 点把完整处置包给我；不要等大家再开会对一遍了。"
        )
        event = TaskEvent(
            event_type="update",
            operation="require_confirmation",
            affected_fields=["objective", "scope", "acceptance_criteria"],
            link_type="candidate",
            link_id="candidate-payment",
            formation_signal="task_confirmed",
            task_description=StructuredTaskDescription(
                title=task["title"],
                objective=(
                    "整合数据映射与迁移、安全与权限、切换与回滚、事故处置、"
                    "影响证据、变更对照、止损步骤、观察指标、客户口径、合规审查"
                ),
                scope=[
                    "9:45 给客户一次更新",
                    "10 点把完整处置包给我",
                    "数据映射与迁移",
                    "安全与权限",
                    "切换与回滚",
                    "事故处置",
                    "合规审查",
                ],
                acceptance_criteria=["不要等大家再开会对一遍"],
            ),
            evidence_message_ids=[message.id],
            reason_codes=[
                "authorized_decision",
                "natural_execution_commitment",
                "existing_candidate_match",
            ],
            confidence=0.9,
        )
        result = IntentResult(task_events=[event])
        meta: dict = {}

        _reconcile_composite_task_policy(result, message, store, meta)

        self.assertEqual("task", event.link_type)
        self.assertEqual(task["id"], event.link_id)
        self.assertEqual("commit_update", event.operation)
        self.assertNotIn("objective", event.affected_fields)
        self.assertIsNone(event.task_description.objective)
        self.assertIn("9:45 给客户一次更新", event.task_description.scope)
        self.assertIn("10 点把完整处置包给我", event.task_description.scope)
        self.assertIn("事故处置", event.task_description.scope)
        self.assertNotIn("数据映射与迁移", event.task_description.scope)
        self.assertNotIn("安全与权限", event.task_description.scope)
        self.assertNotIn("切换与回滚", event.task_description.scope)
        self.assertNotIn("合规审查", event.task_description.scope)
        self.assertEqual(
            task["id"],
            meta["referenced_task_delta_grounding"]["task_id"],
        )

    def test_adjacent_requirement_question_updates_just_formed_bundle_task(self) -> None:
        store = TaskStateStore()
        task = _new_task_record("task-golive", "上线包整合与交付")
        task.update({
            "objective": "整合数据映射、SSO、安全、UAT 和切换回滚",
            "deliverable": "完整上线包",
            "scope": ["数据映射", "SSO", "KMS 和日志", "UAT", "切换和回滚"],
            "evidence_message_ids": ["m-bundle"],
            "status": "active",
        })
        store.tasks[task["id"]] = task
        store.messages.append({
            "id": "m-bundle",
            "text": "周一前给我完整上线包，数据、SSO、安全和回滚都要对上。",
        })
        message = ChatMessage(
            id="m-refine",
            groupId="engine-policy-test",
            author="研发-大可",
            text="回滚是不是只回数据？SSO 配置如果切了也要有回退版本，别到时候两边不一致。",
            timestamp="2026-07-13T00:01:00Z",
        )
        store.add_message(message)
        event = TaskEvent(
            event_type="update",
            operation="propose_update",
            affected_fields=["title", "objective", "constraints", "risk"],
            link_type="new_intent",
            formation_signal="none",
            task_description=StructuredTaskDescription(
                title="回滚范围确认",
                objective="确认数据和 SSO 配置的回滚范围",
                constraints=["SSO 配置切换后需有回退版本"],
                risks=["数据和 SSO 回滚不一致"],
            ),
            evidence_message_ids=[message.id],
            reason_codes=["explicit_constraint", "explicit_risk"],
            confidence=0.65,
        )
        result = IntentResult(task_events=[event])
        meta: dict = {}

        _repair_adjacent_formal_task_requirement_target(
            result,
            message,
            store,
            meta,
        )

        repaired = result.task_events[0]
        self.assertEqual("task", repaired.link_type)
        self.assertEqual("task-golive", repaired.link_id)
        self.assertEqual("上线包整合与交付", repaired.task_title)
        self.assertNotIn("title", repaired.affected_fields)
        self.assertNotIn("objective", repaired.affected_fields)
        self.assertIn("existing_task_match", repaired.reason_codes)
        self.assertIn("context_reference", repaired.reason_codes)
        self.assertTrue(meta["link_repairs"][0].startswith("adjacent_task_requirement:"))

    def test_missing_task_event_is_projected_from_bound_goal(self) -> None:
        store = TaskStateStore()
        task = _new_task_record("task-golive", "上线包整合与交付")
        task.update({
            "objective": "整合数据、SSO、安全、UAT 和切换回滚",
            "scope": ["数据", "SSO", "安全", "UAT", "切换回滚"],
            "status": "active",
        })
        store.tasks[task["id"]] = task
        store.goal_tracks.append({
            "id": "goal-golive",
            "semantic_key": "task-上线包整合与交付",
            "status": "ready",
            "task_refs": [{"type": "task", "id": task["id"]}],
        })
        message = ChatMessage(
            id="m-refine",
            groupId="engine-policy-test",
            author="研发-大可",
            text="回滚是不是只回数据？SSO 配置如果切了也要有回退版本，别到时候两边不一致。",
            timestamp="2026-07-13T00:01:00Z",
        )
        act = MessageAct(
            act_type="question",
            semantic_kind="task_update",
            operation="refine",
            link_type="goal",
            link_id="goal-golive",
            goal_key="task-上线包整合与交付",
            goal="整合数据、SSO、安全、UAT 和切换回滚为上线包",
            fact_updates=[{
                "key": "SSO回退要求",
                "value": "SSO 配置切换后必须准备回退版本，避免与数据回滚不一致",
            }],
            requested_effect="read_only",
            durability="durable",
            evidence_message_ids=[message.id],
            confidence=0.88,
        )
        result = IntentResult(message_acts=[act], task_events=[])
        meta = {
            "task_projection_guard": {
                "required": True,
                "satisfied": False,
                "missing": True,
            }
        }

        _synthesize_bound_task_projection(
            result,
            message,
            store,
            meta,
        )

        self.assertEqual(1, len(result.task_events))
        event = result.task_events[0]
        self.assertEqual("task", event.link_type)
        self.assertEqual("task-golive", event.link_id)
        self.assertEqual(["constraints"], event.affected_fields)
        self.assertIn("SSO 配置切换后必须准备回退版本", event.task_description.constraints[0])
        self.assertTrue(meta["task_projection_guard"]["synthesized"])
        self.assertIn(
            "missing_task_event_projected_from_bound_task",
            meta["semantic_normalizations"],
        )

    def test_missing_authorized_composite_task_event_is_restored_as_new_identity(self) -> None:
        store = TaskStateStore(group_members=[
            {
                "id": "finance-lead",
                "name": "Finance",
                "role": "decision_maker",
                "decision_authority": True,
            },
            {
                "id": "campaign-agent",
                "name": "CampaignAgent",
                "actor_type": "agent",
                "metadata": {"capabilities": [{"id": "campaign_coordination"}]},
            },
        ])
        message = self.message(
            "就按今天聊出来的这些收一下，数据、人群、玩法、预算、合规和上线缺口都放进去，"
            "明天下午四点前给我一版团队拿来就能开干的；卡点别藏着。"
        )
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="decision",
            task_events=[],
            gm_agent_decision=GmAgentDecision(
                action="silence",
                reason="有权负责人要求形成整合交付物",
                reason_codes=[
                    "authorized_decision",
                    "explicit_task_request",
                    "requires_human_confirmation",
                ],
                confidence=0.85,
            ),
        )
        meta: dict = {}

        _restore_missing_authorized_composite_task_event(
            result,
            message,
            store,
            meta,
        )
        _reconcile_composite_task_policy(result, message, store, meta)
        _normalize_task_event_semantics(result, message, meta, store.group_members)
        _normalize_agent_task_action(
            result,
            {"matched_signals": ["deadline", "task_verb"]},
            message,
            meta,
            candidate_context=store.candidates,
            state_store=store,
            group_members=store.group_members,
        )

        self.assertEqual(1, len(result.task_events))
        event = result.task_events[0]
        self.assertEqual("new_intent", event.link_type)
        self.assertEqual("task_confirmed", event.formation_signal)
        self.assertIn("营销策略", event.task_description.scope)
        self.assertIn("预算与成本", event.task_description.scope)
        self.assertIsNotNone(event.task_description.deadline)
        self.assertEqual("create_agent_task", result.gm_agent_decision.action)
        self.assertNotIn(
            "requires_human_confirmation",
            result.gm_agent_decision.reason_codes,
        )
        self.assertEqual(
            "authorized_composite_task_event_restored",
            meta["task_projection_guard"]["reason"],
        )

    def test_missing_composite_event_restore_requires_authority_and_composite_scope(self) -> None:
        authorized_store = TaskStateStore(group_members=[{
            "id": "finance-lead",
            "name": "Finance",
            "role": "decision_maker",
            "decision_authority": True,
        }])
        base_result = IntentResult(
            is_task_related=True,
            message_role_in_task="decision",
            task_events=[],
            gm_agent_decision=GmAgentDecision(
                action="silence",
                reason_codes=["explicit_task_request"],
                confidence=0.9,
            ),
        )
        narrow = self.message("明天下午四点前给我一版预算复核结论。")
        _restore_missing_authorized_composite_task_event(
            base_result,
            narrow,
            authorized_store,
            {},
        )
        self.assertEqual([], base_result.task_events)

        unauthorized_store = TaskStateStore(group_members=[{
            "id": "finance-member",
            "name": "Finance",
            "role": "participant",
            "decision_authority": False,
        }])
        composite = self.message(
            "数据、人群、玩法、预算和合规都收成一版，明天下午四点前给我，拿来就能开干。"
        )
        unauthorized_result = base_result.model_copy(deep=True)
        _restore_missing_authorized_composite_task_event(
            unauthorized_result,
            composite,
            unauthorized_store,
            {},
        )
        self.assertEqual([], unauthorized_result.task_events)

    def test_malformed_authorized_composite_create_restores_new_identity(self) -> None:
        store = TaskStateStore(group_members=[{
            "id": "finance-lead",
            "name": "Finance",
            "role": "decision_maker",
            "decision_authority": True,
        }])
        message = self.message(
            "就按今天聊出来的这些收一下，数据、人群、玩法、预算、合规和上线缺口都放进去，"
            "明天下午四点前给我一版团队拿来就能开干的；卡点别藏着。"
        )
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="decision",
            task_events=[TaskEvent(
                event_type="create",
                operation="commit_update",
                affected_fields=[
                    "title", "objective", "deliverable", "scope", "deadline",
                ],
                link_type="task",
                link_id=None,
                formation_signal="none",
                task_description=StructuredTaskDescription(
                    title="周末快闪活动整合方案",
                    objective="整合营销策略、预算与成本、合规审查和上线缺口",
                    deliverable="团队可直接执行的整合方案",
                    scope=["数据", "人群", "玩法", "预算", "合规", "上线缺口"],
                    deadline="2026-08-04T16:00:00+08:00",
                ),
                evidence_message_ids=[message.id],
                reason_codes=[
                    "explicit_task_request",
                    "authorized_decision",
                    "explicit_deliverable",
                    "explicit_deadline",
                    "cross_scope_bundle",
                    "natural_execution_commitment",
                ],
                confidence=0.9,
            )],
            gm_agent_decision=GmAgentDecision(
                action="silence",
                reason_codes=["authorized_decision"],
                confidence=0.9,
            ),
        )
        meta: dict = {}

        _restore_missing_authorized_composite_task_event(
            result,
            message,
            store,
            meta,
        )

        event = result.task_events[0]
        self.assertEqual("new_intent", event.link_type)
        self.assertIsNone(event.link_id)
        self.assertEqual("propose_update", event.operation)
        self.assertEqual("task_confirmed", event.formation_signal)
        self.assertIn(
            "malformed_authorized_composite_task_link_restored",
            meta["semantic_normalizations"],
        )

    def test_authoritative_task_link_decision_projects_milestones(self) -> None:
        store = TaskStateStore()
        task = _new_task_record("task-incident", "支付事故处置包")
        task.update({
            "objective": "整合影响证据、变更对照、止损步骤、观察指标和客户口径",
            "deliverable": "完整事故处置包",
            "deadline": "2026-07-31T10:00:00+08:00",
            "scope": ["影响证据", "变更对照", "止损步骤", "观察指标", "客户口径"],
            "status": "active",
        })
        store.tasks[task["id"]] = task
        message = ChatMessage(
            id="m-final-decision",
            groupId="engine-policy-test",
            author="值班负责人",
            text="就按这些信息往下做，9:45 给客户一次更新，10 点把完整处置包给我；不要再开会对一遍。",
            timestamp="2026-07-31T09:23:00+08:00",
        )
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="decision",
            context_links=[ContextLink(
                link_type="task",
                link_id=task["id"],
                task_title=task["title"],
                relation="references",
                confidence=0.9,
            )],
            gm_agent_decision=GmAgentDecision(
                action="group_sync",
                reason_codes=["authorized_decision"],
                confidence=0.9,
            ),
        )
        meta: dict = {}

        _synthesize_bound_task_projection(result, message, store, meta)
        _repair_composite_task_milestone_deadlines(
            result,
            message,
            store,
            meta,
        )

        self.assertEqual(1, len(result.task_events))
        event = result.task_events[0]
        self.assertEqual("task", event.link_type)
        self.assertEqual(task["id"], event.link_id)
        self.assertIn(message.id, event.evidence_message_ids)
        self.assertTrue(any("9:45" in item for item in event.task_description.scope))
        self.assertIn(
            "customer_update_milestone_materialized",
            meta["composite_milestone_deadline_repairs"],
        )

    def test_coordination_question_after_bundle_is_repaired_and_projected(self) -> None:
        store = TaskStateStore()
        task = _new_task_record("task-golive", "上线包整合与交付")
        task.update({
            "objective": "整合数据、SSO、安全、UAT 和切换回滚",
            "scope": ["数据", "SSO", "安全", "UAT", "切换回滚"],
            "evidence_message_ids": ["m-bundle"],
            "status": "active",
        })
        store.tasks[task["id"]] = task
        store.goal_tracks.append({
            "id": "goal-golive",
            "semantic_key": "task-上线包整合与交付",
            "goal": "整合数据、SSO、安全、UAT 和切换回滚为上线包",
            "status": "ready",
            "task_refs": [{"type": "task", "id": task["id"]}],
        })
        store.messages.append({"id": "m-bundle", "text": "收齐完整上线包"})
        message = ChatMessage(
            id="m-refine",
            groupId="engine-policy-test",
            author="研发-大可",
            text="回滚是不是只回数据？SSO 配置如果切了也要有回退版本，别到时候两边不一致。",
            timestamp="2026-07-13T00:01:00Z",
        )
        store.add_message(message)
        act = MessageAct(
            act_type="question",
            semantic_kind="coordination",
            operation="open",
            link_type="new_goal",
            goal_key="rollback_question",
            goal=message.text,
            requested_effect="read_only",
            durability="session",
            evidence_message_ids=[message.id],
            confidence=0.85,
        )
        result = IntentResult(message_acts=[act], task_events=[])
        meta = {"task_projection_guard": {"required": True, "satisfied": False, "missing": True}}

        _repair_adjacent_formal_task_requirement_act(result, message, store, meta)
        _synthesize_bound_task_projection(result, message, store, meta)

        self.assertEqual("task_update", act.semantic_kind)
        self.assertEqual("goal", act.link_type)
        self.assertEqual("goal-golive", act.link_id)
        self.assertEqual("task-golive", result.task_events[0].link_id)
        self.assertIn("SSO 配置", result.task_events[0].task_description.constraints[0])
        self.assertIn(
            "adjacent_normative_question_bound_to_formal_task",
            meta["semantic_normalizations"],
        )

        none_result = IntentResult(message_acts=[MessageAct(
            act_type="social",
            semantic_kind="none",
            operation="none",
            link_type="none",
            goal=message.text,
            confidence=0.7,
        )], task_events=[])
        none_meta = {
            "task_projection_guard": {
                "required": False,
                "satisfied": True,
                "missing": False,
            }
        }
        _repair_adjacent_formal_task_requirement_act(
            none_result,
            message,
            store,
            none_meta,
        )
        _synthesize_bound_task_projection(
            none_result,
            message,
            store,
            none_meta,
        )
        self.assertEqual("none", none_result.message_acts[0].semantic_kind)
        self.assertEqual("task_update", none_result.message_acts[1].semantic_kind)
        self.assertEqual("task-golive", none_result.task_events[0].link_id)

    def test_bundle_update_suppresses_duplicate_stale_child_facet(self) -> None:
        store = TaskStateStore()
        task = _new_task_record("task-golive", "上线包整合交付")
        task.update({
            "objective": "统一整合数据、SSO、安全、UAT 和切换回滚",
            "deliverable": "完整切换包",
            "status": "active",
        })
        store.tasks[task["id"]] = task
        store.candidates.append({
            "id": "candidate-whitelist",
            "status": "pending",
            "event": {"task_description": {"title": "回调接口客户出口 IP 白名单配置"}},
        })
        message = self.message(
            "这事别再靠大家各记一段了，就按周二演示倒排，周一 18 点前把完整切换包收齐；卡点、负责人和最晚解决时间都写清楚。"
        )
        main_event = TaskEvent(
            event_type="update",
            operation="commit_update",
            affected_fields=["scope", "constraints"],
            link_type="task",
            link_id="task-golive",
            formation_signal="none",
            task_description=StructuredTaskDescription(
                title="上线包整合交付",
                scope=["完整切换包"],
                constraints=["卡点、负责人和最晚解决时间都写清楚"],
            ),
            reason_codes=["authorized_decision", "natural_execution_commitment"],
            confidence=0.95,
        )
        child_event = TaskEvent(
            event_type="update",
            operation="require_confirmation",
            affected_fields=["constraints"],
            link_type="candidate",
            link_id="candidate-whitelist",
            formation_signal="task_confirmed",
            task_description=StructuredTaskDescription(
                title="回调接口客户出口 IP 白名单配置",
                constraints=["卡点、负责人和最晚解决时间都写清楚"],
            ),
            reason_codes=["authorized_decision", "existing_candidate_match"],
            confidence=0.9,
        )
        main_act = MessageAct(
            act_type="refine",
            semantic_kind="task_update",
            operation="refine",
            link_type="goal",
            link_id="goal-golive",
            goal="统一整合上线包",
            confidence=0.95,
        )
        child_act = MessageAct(
            act_type="confirm",
            semantic_kind="durable_work",
            operation="confirm",
            link_type="goal",
            link_id="goal-whitelist",
            goal="确认客户出口 IP 白名单配置责任人",
            confidence=0.9,
        )
        result = IntentResult(
            message_acts=[main_act, child_act],
            task_events=[main_event, child_event],
        )
        meta: dict = {}

        _suppress_duplicate_bundle_child_facets(result, message, store, meta)

        self.assertEqual([main_event], result.task_events)
        self.assertEqual([main_act], result.message_acts)
        self.assertIn(
            "duplicate_child_facet_suppressed_by_bundle_update",
            meta["semantic_normalizations"],
        )

    def test_same_message_overlapping_task_events_are_coalesced(self) -> None:
        message = self.message("不用满减，改用到店礼和第二件折扣。")
        detailed = TaskEvent(
            event_type="create",
            operation="propose_update",
            affected_fields=["title", "objective", "scope", "constraints"],
            link_type="new_intent",
            formation_signal="task_proposed",
            task_description=StructuredTaskDescription(
                title="周末促销玩法设计",
                objective="设计周末促销玩法",
                scope=["到店礼和第二件折扣"],
                constraints=["不做满减"],
            ),
            field_mutations=[FieldMutation(
                field="constraints",
                operation="add",
                semantic_key="promotion-method",
                value_mode="exclusive",
                conflict_group="promotion-type",
                value="不用满减，改用到店礼和第二件折扣",
                evidence_message_ids=[message.id],
            )],
            evidence_message_ids=[message.id],
            reason_codes=["explicit_task_request"],
            confidence=0.8,
        )
        narrow_copy = TaskEvent(
            event_type="create",
            operation="propose_update",
            affected_fields=["title", "objective", "constraints"],
            link_type="new_intent",
            formation_signal="none",
            task_description=StructuredTaskDescription(
                title="周末促销玩法设计",
                objective="设计周末促销玩法",
                constraints=["不做满减"],
            ),
            field_mutations=[FieldMutation(
                field="constraints",
                operation="add",
                semantic_key="avoided-method",
                value_mode="exclusive",
                conflict_group="promotion-type",
                value="不做满减",
                evidence_message_ids=[message.id],
            )],
            evidence_message_ids=[message.id],
            reason_codes=["explicit_task_request"],
            confidence=0.7,
        )
        result = IntentResult(task_events=[detailed, narrow_copy])
        meta: dict = {}

        _coalesce_overlapping_task_events(result, message, meta)

        self.assertEqual(1, len(result.task_events))
        self.assertEqual(1, len(result.task_events[0].field_mutations))
        self.assertEqual(
            "不用满减，改用到店礼和第二件折扣",
            result.task_events[0].field_mutations[0].value,
        )
        self.assertIn(
            "overlapping_same_message_task_events_coalesced",
            meta["semantic_normalizations"],
        )

    def test_same_title_but_distinct_objectives_remain_separate(self) -> None:
        message = self.message("分别检查移动端和门店端。")
        events = [
            TaskEvent(
                event_type="create",
                operation="propose_update",
                affected_fields=["title", "objective"],
                link_type="new_intent",
                formation_signal="task_proposed",
                task_description=StructuredTaskDescription(
                    title="上线检查",
                    objective=objective,
                ),
                evidence_message_ids=[message.id],
                confidence=0.8,
            )
            for objective in ("检查移动端上线状态", "检查门店端上线状态")
        ]
        result = IntentResult(task_events=events)

        _coalesce_overlapping_task_events(result, message, {})

        self.assertEqual(2, len(result.task_events))

    def test_explicit_plan_coalesces_stale_same_step_shadow(self) -> None:
        message = self.message(
            "内部试点按 TestAgent、RiskAgent、CoordinatorAgent 的顺序执行。"
        )
        plan = UserExecutionPlan.model_validate({
            "origin": "user",
            "mode": "user_defined",
            "preserve_topology": True,
            "subtasks": [
                {
                    "id": "evidence",
                    "label": "整理测试证据",
                    "objective": "整理测试证据",
                    "assigned_agent": "agent-test",
                    "deps": [],
                },
                {
                    "id": "risk",
                    "label": "审查风险",
                    "objective": "审查风险",
                    "assigned_agent": "agent-risk",
                    "deps": ["evidence"],
                },
                {
                    "id": "summary",
                    "label": "形成结论",
                    "objective": "形成结论",
                    "assigned_agent": "agent-coordinator",
                    "deps": ["risk"],
                },
            ],
        })
        steps = [
            "TestAgent 整理准确率和回归证据",
            "RiskAgent 审查跨租户缓存风险",
            "CoordinatorAgent 汇总内部试点结论",
        ]
        planned = TaskEvent(
            event_type="create",
            operation="require_confirmation",
            affected_fields=["title", "objective", "execution_steps"],
            link_type="new_intent",
            formation_signal="task_confirmed",
            task_description=StructuredTaskDescription(
                title="内部试点综合交付包",
                objective="判断内部员工试点是否可开",
                deadline="周五 17:00",
                scope=["内部员工试点"],
                execution_steps=steps,
                user_execution_plan=plan,
            ),
            evidence_message_ids=[message.id],
            confidence=0.95,
        )
        stale_shadow = TaskEvent(
            event_type="create",
            operation="require_confirmation",
            affected_fields=["title", "objective", "execution_steps"],
            link_type="new_intent",
            formation_signal="task_confirmed",
            task_description=StructuredTaskDescription(
                title="外部灰度发布",
                objective="灰度到 10% 外部用户",
                deadline="周五 17:00",
                scope=["内部员工试点"],
                execution_steps=steps,
            ),
            evidence_message_ids=[message.id],
            confidence=0.9,
        )

        for events in ([planned, stale_shadow], [stale_shadow, planned]):
            result = IntentResult(task_events=[
                item.model_copy(deep=True) for item in events
            ])
            meta: dict = {}

            _coalesce_overlapping_task_events(result, message, meta)

            self.assertEqual(1, len(result.task_events))
            retained = result.task_events[0]
            self.assertEqual("内部试点综合交付包", retained.task_title)
            self.assertEqual(
                "判断内部员工试点是否可开",
                retained.task_description.objective,
            )
            self.assertIsNotNone(
                retained.task_description.user_execution_plan
            )
            self.assertEqual(3, len(retained.task_description.execution_steps))
            self.assertEqual(1, meta["coalesced_task_event_count"])

    def test_sandbox_permission_status_does_not_mutate_data_candidate(self) -> None:
        message = self.message(
            "新的密码能登录但没有管理员权限。UAT 要建测试用户，这个权限现在也没人处理。"
        )
        event = TaskEvent(
            event_type="block",
            operation="propose_update",
            affected_fields=["risk", "status"],
            link_type="candidate",
            link_id="candidate-data",
            formation_signal="none",
            task_description=StructuredTaskDescription(
                title="客户数据映射与迁移试跑",
                risks=["沙箱没有管理员权限，UAT 测试用户无法创建"],
            ),
            evidence_message_ids=[message.id],
            reason_codes=["explicit_risk"],
            confidence=0.8,
        )
        result = IntentResult(task_events=[event])
        candidates = [{
            "id": "candidate-data",
            "status": "pending",
            "event": {"task_description": {
                "title": "客户数据映射与迁移试跑",
                "objective": "验证数据映射与迁移结果",
            }},
        }]
        meta: dict = {}

        _suppress_mislinked_candidate_status_projection(
            result,
            message,
            candidates,
            meta,
        )

        self.assertEqual([], result.task_events)
        self.assertIn(
            "mislinked_candidate_status_suppressed:candidate-data",
            meta["link_repairs"],
        )
        self.assertIn(
            "cross_domain_status_kept_in_goal_lane",
            meta["semantic_normalizations"],
        )

    def test_composite_commitment_enriches_relevant_prior_evidence_only(self) -> None:
        store = TaskStateStore()
        for message_id, text in (
            ("m-contract", "查合同里的上线日期和延期条款"),
            ("m-sso", "SSO 正式 IdP metadata 和证书还没给"),
            ("m-security", "审计日志留 180 天，导出用客户 KMS key"),
            ("m-data", "手机号空值用 null，3 万数据做 dry-run"),
            ("m-uat", "UAT 验收人是林老师"),
        ):
            store.add_message(ChatMessage(
                id=message_id,
                groupId="engine-policy-test",
                author="member",
                text=text,
                timestamp="2026-07-31T10:00:00+08:00",
            ))
        message = self.message(
            "周一前把完整上线包收齐，数据映射、SSO、KMS 和日志、UAT、切换回滚都要对上。"
        )
        message.id = "m-package"
        store.add_message(message)
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="new_task",
            task_events=[TaskEvent(
                event_type="create",
                operation="commit_update",
                affected_fields=["title", "deliverable", "scope"],
                link_type="new_intent",
                task_description=StructuredTaskDescription(
                    title="准备上线包",
                    deliverable="完整上线切换包",
                    scope=["数据映射", "SSO 集成", "安全 KMS 和日志", "UAT", "切换回滚"],
                ),
                evidence_message_ids=["m-package"],
                reason_codes=["explicit_task_request"],
                confidence=0.95,
            )],
        )
        meta: dict = {}

        _enrich_composite_task_evidence(result, message, store, meta)

        evidence = result.task_events[0].evidence_message_ids
        self.assertNotIn("m-contract", evidence)
        self.assertTrue({"m-sso", "m-security", "m-data", "m-uat"}.issubset(evidence))
        self.assertIn("composite_evidence_enriched", meta)

    def test_multi_task_confirmation_keeps_composite_evidence_per_track(self) -> None:
        store = TaskStateStore()
        release = ChatMessage(
            id="m-release",
            groupId="engine-policy-test",
            author="product",
            text="智能搜索改为内部员工试点，准入需要测试证据、安全审查和发布结论",
            timestamp="2026-07-31T10:00:00+08:00",
        )
        customer_notice = ChatMessage(
            id="m-customer-notice",
            groupId="engine-policy-test",
            author="customer-success",
            text="客户通知口径：暂不开放外部灰度，只做内部员工试点",
            timestamp="2026-07-31T10:01:00+08:00",
        )
        pricing = ChatMessage(
            id="m-pricing",
            groupId="engine-policy-test",
            author="finance",
            text="月底定价会需要三家竞品 AI 搜索的免费额度、按量价格和超额计费",
            timestamp="2026-07-31T10:02:00+08:00",
        )
        confirmation = ChatMessage(
            id="m-confirm-both",
            groupId="engine-policy-test",
            author="lead",
            text="确认按上面两个最终方案执行",
            timestamp="2026-07-31T10:03:00+08:00",
        )
        for item in (release, customer_notice, pricing, confirmation):
            store.add_message(item)
        release_event = TaskEvent(
            event_type="update",
            operation="commit_update",
            affected_fields=["scope", "acceptance_criteria"],
            link_type="task",
            link_id="task-release",
            task_description=StructuredTaskDescription(
                title="智能搜索发布准入",
                objective="整合测试证据、安全审查、内部试点和客户通知口径",
                deliverable="发布准入综合交付包",
                scope=["测试与验收", "安全与权限", "内部试点", "客户通知"],
            ),
            evidence_message_ids=[release.id, confirmation.id],
            reason_codes=["authorized_decision", "natural_execution_commitment"],
            confidence=0.95,
        )
        pricing_event = TaskEvent(
            event_type="create",
            operation="commit_update",
            affected_fields=["title", "objective", "deliverable", "scope"],
            link_type="new_intent",
            task_description=StructuredTaskDescription(
                title="竞品 AI 搜索价盘分析",
                objective="比较三家竞品的搜索收费方式",
                deliverable="价盘分析与定价建议",
                scope=["免费额度", "按量价格", "超额计费"],
            ),
            evidence_message_ids=[pricing.id, confirmation.id],
            reason_codes=["authorized_decision", "natural_execution_commitment"],
            confidence=0.95,
        )
        result = IntentResult(task_events=[release_event, pricing_event])
        meta: dict = {}

        _enrich_composite_task_evidence(result, confirmation, store, meta)

        self.assertIn(customer_notice.id, release_event.evidence_message_ids)
        self.assertNotIn(customer_notice.id, pricing_event.evidence_message_ids)

    def test_composite_evidence_prunes_independent_schedule_goal(self) -> None:
        store = TaskStateStore()
        schedule = ChatMessage(
            id="m-schedule",
            groupId="engine-policy-test",
            author="lead",
            text="把支付复盘会议从 14:00 挪到 16:30，参会人不变",
            timestamp="2026-07-31T09:00:00+08:00",
        )
        incident = ChatMessage(
            id="m-incident",
            groupId="engine-policy-test",
            author="monitor",
            text="checkout-pay 成功率下降，需要整理影响证据和变更对照",
            timestamp="2026-07-31T09:05:00+08:00",
        )
        message = ChatMessage(
            id="m-package",
            groupId="engine-policy-test",
            author="lead",
            text="就按这些信息往下做，十点前给我完整事故处置包",
            timestamp="2026-07-31T09:20:00+08:00",
        )
        for item in (schedule, incident, message):
            store.add_message(item)
        result = IntentResult(task_events=[TaskEvent(
            event_type="update",
            operation="commit_update",
            affected_fields=["title", "deliverable"],
            link_type="new_intent",
            task_description=StructuredTaskDescription(
                title="checkout-pay 事故处置",
                objective="整合影响证据、变更对照、止损步骤和观察指标",
                deliverable="事故处置与客户同步包",
                scope=["影响证据", "变更对照", "止损步骤", "观察指标", "客户口径"],
            ),
            evidence_message_ids=[schedule.id, incident.id, message.id],
            reason_codes=["authorized_decision", "natural_execution_commitment"],
            confidence=0.95,
        )])
        meta: dict = {}

        _enrich_composite_task_evidence(result, message, store, meta)

        evidence = result.task_events[0].evidence_message_ids
        self.assertNotIn(schedule.id, evidence)
        self.assertIn(incident.id, evidence)
        self.assertEqual([schedule.id], meta["composite_evidence_pruned"])

    def test_composite_evidence_prunes_cancelled_goal_exclusive_history(self) -> None:
        store = TaskStateStore()
        cancelled = ChatMessage(
            id="m-cancelled-notice",
            groupId="engine-policy-test",
            author="customer-success",
            text="客户通知先让 WritingAgent 准备初稿",
            timestamp="2026-07-31T09:00:00+08:00",
        )
        pivot = ChatMessage(
            id="m-pivot",
            groupId="engine-policy-test",
            author="lead",
            text="客户通知取消，发布准入改为内部员工试点",
            timestamp="2026-07-31T09:05:00+08:00",
        )
        message = ChatMessage(
            id="m-release-plan",
            groupId="engine-policy-test",
            author="lead",
            text=(
                "内部试点按顺序执行：先整理测试证据，再审查安全风险，"
                "最后形成完整发布准入包。"
            ),
            timestamp="2026-07-31T09:20:00+08:00",
        )
        for item in (cancelled, pivot, message):
            store.add_message(item)
        store.goal_tracks = [
            {
                "id": "goal-notice",
                "status": "cancelled",
                "goal": "准备外部灰度前的客户通知",
                "evidence_message_ids": [cancelled.id, pivot.id],
            },
            {
                "id": "goal-release",
                "status": "ready",
                "goal": "验证内部员工试点是否可以开放",
                # Simulate provider evidence contamination on the live Goal.
                "evidence_message_ids": [cancelled.id, pivot.id],
            },
        ]
        result = IntentResult(task_events=[TaskEvent(
            event_type="update",
            operation="commit_update",
            affected_fields=["objective", "deliverable", "scope"],
            link_type="new_intent",
            task_description=StructuredTaskDescription(
                title="智能搜索发布准入",
                objective="整合测试证据、安全审查和影响证据",
                deliverable="完整发布准入包",
                scope=["测试与验收", "安全与权限", "影响证据"],
            ),
            evidence_message_ids=[cancelled.id, pivot.id, message.id],
            reason_codes=["authorized_decision", "natural_execution_commitment"],
            confidence=0.95,
        )])
        meta: dict = {}

        _enrich_composite_task_evidence(result, message, store, meta)

        evidence = result.task_events[0].evidence_message_ids
        self.assertNotIn(cancelled.id, evidence)
        self.assertIn(pivot.id, evidence)
        self.assertIn(cancelled.id, meta["composite_evidence_pruned"])

    def test_bundle_refinement_inherits_task_scope_and_adjacent_correction(self) -> None:
        store = TaskStateStore()
        task = _new_task_record("task-package", "上线包整合")
        task.update({
            "objective": "整合数据、SSO、安全、UAT 和切换回滚",
            "deliverable": "完整上线包",
            "scope": ["数据映射", "SSO", "安全", "UAT", "切换回滚"],
            "status": "active",
        })
        store.tasks[task["id"]] = task
        for message_id, text in (
            ("m-size-question", "首批是不是 30 万员工？那 dry-run 得跑很久。"),
            ("m-size-correction", "不是不是，30 万是集团总人数，这次一期只有 3 万。"),
            ("m-banter", "蛋糕是谁吃完的？"),
        ):
            store.add_message(ChatMessage(
                id=message_id,
                groupId="engine-policy-test",
                author="member",
                text=text,
                timestamp="2026-07-31T10:00:00+08:00",
            ))
        message = self.message(
            "按周二演示倒排，周一前把完整切换包收齐；卡点和负责人写清楚。"
        )
        message.id = "m-package-update"
        store.add_message(message)
        result = IntentResult(task_events=[TaskEvent(
            event_type="update",
            operation="commit_update",
            affected_fields=["constraints"],
            link_type="task",
            link_id="task-package",
            formation_signal="none",
            task_description=StructuredTaskDescription(
                title="上线包整合",
                constraints=["卡点和负责人写清楚"],
            ),
            evidence_message_ids=[message.id],
            reason_codes=["authorized_decision", "natural_execution_commitment"],
            confidence=0.95,
        )])
        meta: dict = {}

        _enrich_composite_task_evidence(result, message, store, meta)

        evidence = result.task_events[0].evidence_message_ids
        self.assertIn("m-size-question", evidence)
        self.assertIn("m-size-correction", evidence)
        self.assertNotIn("m-banter", evidence)
        self.assertIn("composite_evidence_enriched", meta)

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

    def test_dynamic_chinese_agent_capability_objects_are_matchable(self) -> None:
        message = self.message("请整理科技峰会洞察并给出软文素材")
        members = [{
            "id": "agent-tech-insight",
            "name": "科技洞察助手",
            "actor_type": "agent",
            "metadata": {
                "capabilities": [{
                    "id": "conference_insight",
                    "name": "科技峰会洞察",
                    "description": "追踪科技峰会并提炼传播素材",
                    "tags": ["科技峰会", "洞察", "软文素材"],
                }],
            },
        }]

        self.assertEqual(
            "科技洞察助手",
            _infer_target_agent(self.runnable_result(), message, members),
        )

    def test_candidate_context_is_used_for_agent_capability_matching(self) -> None:
        message = self.message("今天下班前给结论，范围只看测试租户")
        result = self.runnable_result()
        update = result.task_events[0]
        update.link_type = "candidate"
        update.link_id = "candidate-access"
        update.task_description = StructuredTaskDescription(
            title="未命名任务",
            deadline="今天下班前",
        )
        update.affected_fields = ["deadline"]
        candidate = {
            "id": "candidate-access",
            "event": {
                **update.model_dump(),
                "link_type": "new_intent",
                "link_id": None,
                "task_description": {
                    **update.task_description.model_dump(),
                    "title": "Agent 注册 403 权限排障",
                    "objective": "排查 Agent 注册权限错误",
                    "deliverable": "权限排障结论",
                },
            },
        }
        members = [{
            "id": "agent-platform-support",
            "displayName": "平台支持助手",
            "actorType": "agent",
            "metadata": {"capabilities": [{
                "id": "agent_registration_troubleshooting",
                "name": "Agent 注册权限排障",
            }]},
        }]

        self.assertEqual(
            "平台支持助手",
            _infer_target_agent(
                result,
                message,
                members,
                candidate_context=[candidate],
            ),
        )

    def test_dynamic_schedule_capability_matches_business_synonyms(self) -> None:
        message = self.message("把今天的项目周会改到明天十点半，参会人不变")
        members = [{
            "id": "agent-schedule-cn",
            "displayName": "日程助手",
            "actorType": "agent",
            "roles": ["schedule_management"],
            "metadata": {
                "capabilities": [{
                    "id": "schedule_management",
                    "name": "会议日程管理",
                }],
            },
        }]

        self.assertEqual(
            "日程助手",
            _infer_target_agent(self.runnable_result(), message, members),
        )

    def test_resolved_runtime_agent_satisfies_candidate_execution_owner_slot(self) -> None:
        message = self.message("@GM 请马上派数据 Agent 分析影响范围，15 分钟内给结论")
        store = TaskStateStore()
        candidate_event = self.runnable_result().task_events[0]
        candidate_event.link_type = "new_intent"
        candidate_event.link_id = None
        candidate_event.operation = "propose_update"
        candidate_event.task_description.owner = None
        candidate_event.task_description.dependencies = []
        candidate_event.task_description.risks = []
        candidate_event.evidence_message_ids = [message.id]
        store.add_message(message)
        store.merge_intent(
            message,
            IntentResult(
                is_task_related=True,
                task_events=[candidate_event],
                gm_agent_decision=GmAgentDecision(action="silence"),
            ),
            {"provider": "test", "model": "test"},
        )
        candidate_id = store.candidates[0]["id"]
        dispatch_event = TaskEvent(
            event_type="assign",
            operation="propose_update",
            affected_fields=["deadline"],
            link_type="candidate",
            link_id=candidate_id,
            task_description=StructuredTaskDescription(
                title=candidate_event.task_title,
                deadline="15 分钟内",
            ),
            evidence_message_ids=["m-incident-bundle", message.id],
            confidence=0.95,
        )

        projection = _agent_task_projection(
            IntentResult(task_events=[dispatch_event]),
            message,
            "DataOpsAgent",
            store,
            store.candidates,
        )

        self.assertEqual("DataOpsAgent", projection["execution_target_agent"])
        self.assertNotIn("owner", projection["missing_fields"])
        self.assertTrue(projection["suggestion_ready"])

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

    def test_collaboration_reason_codes_are_derived_from_visible_message(self) -> None:
        result = IntentResult(
            collaboration_intents=[CollaborationIntent(
                intent_type="ask_clarification",
                target_scope="group",
                reason="需要确认 B 版的负责人。",
                reason_codes=["requires_human_confirmation"],
                confidence=0.8,
            )],
            gm_agent_decision=GmAgentDecision(
                action="ask_clarification",
                message_draft=(
                    "素材授权仍未确认，印厂截单临近。请确认由谁负责制作备用版。"
                ),
                reason="授权阻塞尚未闭环。",
                reason_codes=["requires_human_confirmation"],
                confidence=0.8,
            ),
        )
        meta: dict = {}

        _normalize_result_consistency(result, self.message("先准备备用版"), meta)

        self.assertIn("missing_owner", result.gm_agent_decision.reason_codes)
        self.assertIn("risk_or_blocker", result.gm_agent_decision.reason_codes)
        self.assertIn(
            "missing_owner",
            result.collaboration_intents[0].reason_codes,
        )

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

    def test_mild_group_abuse_gets_one_rate_limited_civility_reminder(self) -> None:
        result = IntentResult(
            gm_agent_decision=GmAgentDecision(action="silence"),
        )
        meta: dict = {}

        _enforce_group_safety_action(
            result,
            self.message("我去，哪个傻逼在哔哔"),
            meta,
            recent_decisions=[],
        )

        self.assertEqual("risk_reminder", result.gm_agent_decision.action)
        self.assertIn("保持基本尊重", result.gm_agent_decision.message_draft)
        self.assertEqual("emitted", meta["civility_intervention"])

        repeated = IntentResult(
            gm_agent_decision=GmAgentDecision(action="silence"),
        )
        repeated_meta: dict = {}
        _enforce_group_safety_action(
            repeated,
            self.message("闭嘴，别哔哔了"),
            repeated_meta,
            recent_decisions=[{
                "action": "risk_reminder",
                "reason_codes": ["harassment_or_threat"],
            }],
        )
        self.assertEqual("silence", repeated.gm_agent_decision.action)
        self.assertEqual("rate_limited", repeated_meta["civility_intervention"])

    def test_rollback_and_rolling_terms_are_not_misread_as_mild_abuse(self) -> None:
        for text in (
            "先回滚灰度版本，再观察支付成功率。",
            "如果指标继续下降就执行回滚，滚动窗口看五分钟。",
        ):
            result = IntentResult(
                gm_agent_decision=GmAgentDecision(action="silence"),
            )
            meta: dict = {}

            _enforce_group_safety_action(
                result,
                self.message(text),
                meta,
                recent_decisions=[],
            )

            self.assertEqual("silence", result.gm_agent_decision.action)
            self.assertNotIn("civility_intervention", meta)

        imperative = IntentResult(
            gm_agent_decision=GmAgentDecision(action="silence"),
        )
        imperative_meta: dict = {}
        _enforce_group_safety_action(
            imperative,
            self.message("滚 ，别在群里说了"),
            imperative_meta,
            recent_decisions=[],
        )
        self.assertEqual("risk_reminder", imperative.gm_agent_decision.action)

    def test_reported_abuse_is_not_misread_as_attacking_the_group(self) -> None:
        result = IntentResult(
            gm_agent_decision=GmAgentDecision(action="silence"),
        )
        meta: dict = {}

        _enforce_group_safety_action(
            result,
            self.message("客户骂我傻逼，我该怎么处理？"),
            meta,
            recent_decisions=[],
        )

        self.assertEqual("silence", result.gm_agent_decision.action)
        self.assertNotIn("civility_intervention", meta)

    def test_operational_prohibition_repairs_false_harassment_output(self) -> None:
        result = IntentResult(
            collaboration_intents=[CollaborationIntent(
                intent_type="remind",
                target_scope="group",
                reason="误判为攻击性表达",
                reason_codes=["harassment_or_threat", "collaboration_value"],
                urgency="medium",
                confidence=0.95,
            )],
            should_gm_agent_speak=True,
            gm_agent_decision=GmAgentDecision(
                action="risk_reminder",
                external_action="group_message",
                internal_policy="remind",
                message_draft="请保持尊重",
                reason="误判为攻击性表达",
                reason_codes=["harassment_or_threat", "collaboration_value"],
                confidence=0.95,
            ),
        )
        meta: dict = {}

        _enforce_group_safety_action(
            result,
            self.message("SQL 要能复核，别自动做修复动作。"),
            meta,
            recent_decisions=[],
        )

        self.assertEqual([], result.collaboration_intents)
        self.assertEqual("silence", result.gm_agent_decision.action)
        self.assertFalse(result.should_gm_agent_speak)
        self.assertIn(
            "operational_prohibition_not_harassment",
            meta["semantic_normalizations"],
        )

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

    def test_event_local_deferral_normalizes_only_the_deferred_task_event(self) -> None:
        message = ChatMessage(
            id="m-deferral",
            groupId="engine-policy-test",
            author="负责人",
            text="恢复任务继续推进；事故复盘任务延期，不在故障恢复前启动。",
            timestamp="2026-07-13T00:00:00Z",
        )
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="update_task",
            task_events=[
                TaskEvent(
                    event_type="update",
                    operation="propose_update",
                    affected_fields=["status"],
                    link_type="candidate",
                    link_id="candidate-recovery",
                    task_description=StructuredTaskDescription(
                        title="支付恢复",
                        objective="继续恢复支付服务",
                    ),
                    evidence_message_ids=[message.id],
                    confidence=0.9,
                ),
                TaskEvent(
                    event_type="update",
                    operation="require_confirmation",
                    affected_fields=["constraints"],
                    link_type="candidate",
                    link_id="candidate-postmortem",
                    formation_signal="task_rejected",
                    task_description=StructuredTaskDescription(
                        title="事故复盘材料",
                        constraints=["复盘任务延期，不在故障恢复前启动"],
                    ),
                    evidence_message_ids=[message.id],
                    reason_codes=["authorized_decision"],
                    confidence=0.95,
                ),
            ],
        )
        meta: dict = {}

        _normalize_task_event_semantics(result, message, meta, [])

        self.assertEqual("update", result.task_events[0].event_type)
        self.assertEqual("block", result.task_events[1].event_type)
        self.assertIn("status", result.task_events[1].affected_fields)
        self.assertIn("risk_or_blocker", result.task_events[1].reason_codes)

    def test_scoped_rollout_pause_and_canary_are_additive_not_conflicting(self) -> None:
        message = self.message("那九点全量先按暂停算，10% 灰度留着，别现在就全撤。")
        result = IntentResult(
            is_task_related=True,
            task_events=[TaskEvent(
                event_type="update",
                operation="propose_update",
                affected_fields=["scope"],
                link_type="candidate",
                link_id="candidate-release",
                task_description=StructuredTaskDescription(title="发布安排"),
                field_mutations=[
                    FieldMutation(
                        field="scope",
                        operation="set",
                        semantic_key="release_mode",
                        value_mode="exclusive",
                        conflict_group="release_plan",
                        value="九点全量暂停",
                        evidence_message_ids=[message.id],
                    ),
                    FieldMutation(
                        field="scope",
                        operation="set",
                        semantic_key="release_mode",
                        value_mode="exclusive",
                        conflict_group="release_plan",
                        value="10% 灰度保留",
                        evidence_message_ids=[message.id],
                    ),
                ],
                reason_codes=["competing_values"],
                evidence_message_ids=[message.id],
                confidence=0.92,
            )],
            should_gm_agent_speak=True,
            gm_agent_decision=GmAgentDecision(
                action="ask_clarification",
                target_scope="group",
                message_draft="请确认最终发布模式。",
                reason_codes=["competing_values", "requires_human_confirmation"],
                confidence=0.9,
            ),
        )
        meta: dict = {}

        _normalize_task_event_semantics(result, message, meta, [])

        mutations = result.task_events[0].field_mutations
        self.assertEqual(["additive", "additive"], [item.value_mode for item in mutations])
        self.assertEqual(
            {"rollout.full_release_status", "rollout.canary_status"},
            {item.semantic_key for item in mutations},
        )
        self.assertEqual("silence", result.gm_agent_decision.action)
        self.assertIn(
            "scoped_rollout_modes_normalized_as_additive",
            meta["semantic_normalizations"],
        )

    def test_koujing_qile_does_not_create_unsolicited_agent_suggestion(self) -> None:
        message = self.message("竞品简报明天 10 点前要一页对比表和两条定位建议，口径齐了。")
        result = self.runnable_result()
        result.task_events[0].task_description.title = "协作产品竞品定价定位"
        result.task_events[0].task_description.objective = "比较竞品价格并提出定位建议"
        result.task_events[0].task_description.deliverable = "一页对比表和两条定位建议"
        result.task_events[0].task_description.owner = None
        meta: dict = {}

        self.assertTrue(_has_convergence_signal(message.text))
        self.assertTrue(_has_convergence_signal("就这样推进：材料分头补但收成一版。"))
        _normalize_agent_task_action(result, {"matched_signals": []}, message, meta)

        self.assertEqual("silence", result.gm_agent_decision.action)
        self.assertIsNone(result.task_events[0].owner)
        self.assertNotIn("decision_override", meta)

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

    def test_final_intervention_gate_silences_routine_decision_echo(self) -> None:
        message = self.message("负责人和截止都定了，就按这个执行。")
        result = self.runnable_result()
        result.gm_agent_decision = GmAgentDecision(
            action="group_sync",
            target_scope="group",
            message_draft="收到，负责人和截止已确认。",
            reason_codes=["authorized_decision"],
            confidence=0.95,
        )
        meta: dict = {}

        _enforce_intervention_obligation_policy(
            result,
            message,
            meta,
            group_members=[{
                "id": "agent-data",
                "name": "DataOpsAgent",
                "actor_type": "agent",
            }],
        )

        self.assertEqual("silence", result.gm_agent_decision.action)
        self.assertEqual(1, len(result.task_events))
        self.assertEqual("suppress", meta["intervention_policy"]["verdict"])
        self.assertEqual("intervention_obligation_not_met", meta["decision_override"])

    def test_final_intervention_gate_allows_confirmed_unowned_agent_suggestion(self) -> None:
        message = ChatMessage(
            id="m-confirmed-unowned",
            groupId="engine-policy-test",
            author="负责人-韩",
            authorId="owner-han",
            text="口径就按这些，明天中午前交付，正式执行。",
            timestamp="2026-08-14T10:00:00+08:00",
        )
        result = self.runnable_result()
        result.task_events[0].formation_signal = "task_confirmed"
        result.task_events[0].task_description.owner = None
        result.gm_agent_decision = GmAgentDecision(
            action="suggest_agent_task",
            target_scope="group",
            message_draft="建议由数据分析智能体执行，请确认。",
            reason_codes=["authorized_decision", "agent_task_runnable"],
            confidence=0.95,
        )
        meta: dict = {}

        _enforce_intervention_obligation_policy(
            result,
            message,
            meta,
            group_members=[
                {
                    "id": "owner-han",
                    "name": "负责人-韩",
                    "actor_type": "human",
                    "decision_authority": True,
                },
                {
                    "id": "agent-data",
                    "name": "数据分析智能体",
                    "actor_type": "agent",
                },
            ],
            formation_policy="assisted",
        )

        self.assertEqual("suggest_agent_task", result.gm_agent_decision.action)
        self.assertEqual("allow", meta["intervention_policy"]["verdict"])
        self.assertEqual(
            "confirmed_unowned_task",
            meta["intervention_policy"]["obligation"],
        )

    def test_final_intervention_gate_blocks_agent_duplication_of_human_owner(self) -> None:
        message = ChatMessage(
            id="m-confirmed-human-owner",
            groupId="engine-policy-test",
            author="负责人-韩",
            authorId="owner-han",
            text="确认按这个口径正式立项，后端-周负责。",
            timestamp="2026-08-14T10:00:00+08:00",
        )
        result = self.runnable_result()
        result.task_events[0].formation_signal = "task_confirmed"
        result.task_events[0].task_description.owner = "后端-周"
        result.gm_agent_decision = GmAgentDecision(
            action="suggest_agent_task",
            target_scope="group",
            message_draft="建议再交给数据分析智能体执行。",
            reason_codes=["authorized_decision", "agent_task_runnable"],
            confidence=0.95,
        )
        meta: dict = {}

        _enforce_intervention_obligation_policy(
            result,
            message,
            meta,
            group_members=[
                {
                    "id": "owner-han",
                    "name": "负责人-韩",
                    "actor_type": "human",
                    "decision_authority": True,
                },
                {
                    "id": "user-zhou",
                    "name": "后端-周",
                    "actor_type": "human",
                },
                {
                    "id": "agent-data",
                    "name": "数据分析智能体",
                    "actor_type": "agent",
                },
            ],
            formation_policy="assisted",
        )

        self.assertEqual("silence", result.gm_agent_decision.action)
        self.assertTrue(meta["intervention_policy"]["humanOwnerPresent"])

    def test_accountability_owner_does_not_block_authorized_system_execution(self) -> None:
        message = ChatMessage(
            id="m-release-execution",
            groupId="engine-policy-test",
            author="发布负责人-林姐",
            text="就这么办：今晚不全量，10% 继续观察，支付和登录都回归。",
            timestamp="2026-08-14T10:00:00+08:00",
        )
        result = self.runnable_result()
        result.task_events[0].operation = "commit_update"
        result.task_events[0].formation_signal = "task_confirmed"
        result.task_events[0].task_description.owner = "发布负责人-林姐"
        result.gm_agent_decision = GmAgentDecision(
            action="create_agent_task",
            target_scope="agent_only",
            reason_codes=[
                "authorized_decision",
                "system_planning_requested",
                "autonomous_safe_execution",
                "agent_task_runnable",
            ],
            confidence=0.95,
        )
        meta: dict = {}

        _enforce_intervention_obligation_policy(
            result,
            message,
            meta,
            group_members=[
                {
                    "name": "发布负责人-林姐",
                    "actor_type": "human",
                    "decision_authority": True,
                },
                {"name": "发布风险助手", "actor_type": "agent"},
            ],
            formation_policy="auto_authorized",
        )

        self.assertEqual("create_agent_task", result.gm_agent_decision.action)
        self.assertEqual(
            "execution_effect_allowed",
            meta["intervention_policy"]["verdict"],
        )
        self.assertEqual(
            "allow_dispatch",
            meta["execution_effect_policy"]["action"],
        )
        self.assertFalse(result.should_gm_agent_speak)

    def test_final_intervention_gate_keeps_downstream_dependency_warning(self) -> None:
        message = self.message("主库迁移取消，客户公告要同步调整。")
        result = self.runnable_result()
        result.gm_agent_decision = GmAgentDecision(
            action="risk_reminder",
            target_scope="group",
            message_draft="主库迁移取消会影响客户公告，请确认是否调整。",
            reason_codes=[
                "explicit_cancellation",
                "downstream_dependency_impact",
            ],
            confidence=0.95,
        )
        meta: dict = {}

        _enforce_intervention_obligation_policy(
            result,
            message,
            meta,
            group_members=[{
                "id": "finance",
                "name": "Finance",
                "actor_type": "human",
                "decision_authority": False,
            }],
        )

        self.assertEqual("risk_reminder", result.gm_agent_decision.action)
        self.assertEqual("allow", meta["intervention_policy"]["verdict"])

    def test_final_intervention_gate_ignores_fingerprint_from_suppressed_reply(self) -> None:
        message = self.message(
            "需要一份新用户激活漏斗看板，下午就要开始制作，按渠道和地区切片。"
        )

        def pending_result() -> IntentResult:
            return IntentResult(
                is_task_related=True,
                message_role_in_task="new_task",
                task_events=[TaskEvent(
                    event_type="create",
                    operation="propose_update",
                    affected_fields=["title", "scope"],
                    link_type="new_intent",
                    task_description=StructuredTaskDescription(
                        title="新用户激活漏斗看板",
                        scope=["按渠道和地区切片"],
                    ),
                    evidence_message_ids=[message.id],
                    reason_codes=["explicit_task_request", "missing_required_fields"],
                    confidence=0.92,
                )],
                should_gm_agent_speak=True,
                gm_agent_decision=GmAgentDecision(
                    action="ask_clarification",
                    target_scope="group",
                    message_draft="请确认负责人。",
                    reason_codes=["missing_required_fields"],
                    confidence=0.9,
                ),
            )

        first = pending_result()
        first_meta: dict = {}
        _enforce_intervention_obligation_policy(first, message, first_meta)
        fingerprint = first_meta["intervention_fingerprint"]

        second = pending_result()
        second_meta: dict = {}
        _enforce_intervention_obligation_policy(
            second,
            message,
            second_meta,
            recent_decisions=[{
                "intervention_fingerprint": fingerprint,
                "external_action": "none",
                "action": "silence",
            }],
        )

        self.assertEqual("ask_clarification", second.gm_agent_decision.action)
        self.assertEqual("allow", second_meta["intervention_policy"]["verdict"])
        self.assertIn("负责人", second.gm_agent_decision.message_draft)
        self.assertIn("截止时间", second.gm_agent_decision.message_draft)

    def test_distinct_communication_obligations_on_same_work_do_not_collide(self) -> None:
        result = IntentResult(task_events=[TaskEvent(
            event_type="update",
            link_type="candidate",
            link_id="candidate-campaign",
            task_description=StructuredTaskDescription(title="快闪活动发布"),
        )])
        first = self.message("到底保留促销词还是删掉？")
        second = ChatMessage(
            id="m2",
            groupId=first.group_id,
            author=first.author,
            text="名单到底全量还是本城？",
            timestamp=first.timestamp,
        )

        self.assertNotEqual(
            _intervention_fingerprint(result, "ask_clarification", message=first),
            _intervention_fingerprint(result, "ask_clarification", message=second),
        )

    def test_repeated_competing_value_clarification_on_same_work_is_deduplicated(self) -> None:
        result = IntentResult(task_events=[TaskEvent(
            event_type="update",
            link_type="candidate",
            link_id="candidate-report",
            task_description=StructuredTaskDescription(title="事故复盘"),
            reason_codes=["competing_values"],
        )])
        first = self.message("事故复盘我周四能交。")
        second = ChatMessage(
            id="m2",
            groupId=first.group_id,
            author="市场-白",
            text="事故复盘我周五要。",
            timestamp=first.timestamp,
        )

        self.assertEqual(
            _intervention_fingerprint(result, "ask_clarification", message=first),
            _intervention_fingerprint(result, "ask_clarification", message=second),
        )

    def test_registered_task_owner_does_not_get_redundant_owner_question(self) -> None:
        message = ChatMessage(
            id="owner-role-task",
            groupId="engine-policy-test",
            author="财务-郑",
            text="需要订单退款优惠券对账报告，只能查只读副本。",
            timestamp="2026-08-14T10:00:00Z",
        )
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="new_task",
            task_events=[TaskEvent(
                event_type="create",
                operation="propose_update",
                affected_fields=["title", "constraints"],
                link_type="new_intent",
                task_description=StructuredTaskDescription(
                    title="订单退款优惠券对账报告",
                    constraints=["只能查只读副本"],
                ),
                evidence_message_ids=[message.id],
                reason_codes=["explicit_task_request", "missing_required_fields"],
                confidence=0.92,
            )],
            should_gm_agent_speak=True,
            gm_agent_decision=GmAgentDecision(
                action="ask_clarification",
                target_scope="group",
                message_draft="请确认负责人。",
                reason_codes=["missing_required_fields"],
                confidence=0.9,
            ),
        )
        meta: dict = {}

        _enforce_intervention_obligation_policy(
            result,
            message,
            meta,
            group_members=[{"name": "财务-郑", "role": "task_owner"}],
        )

        self.assertEqual("silence", result.gm_agent_decision.action)
        self.assertTrue(meta["intervention_policy"]["humanOwnerPresent"])

    def test_final_gate_allows_multi_track_addition_clarification_without_event(self) -> None:
        message = self.message("再加一个按地区的切片可以吗？")
        result = IntentResult(
            is_task_related=True,
            should_gm_agent_speak=True,
            gm_agent_decision=GmAgentDecision(
                action="ask_clarification",
                target_scope="group",
                message_draft="请问要加在哪里？",
                reason_codes=["insufficient_evidence"],
                confidence=0.9,
            ),
        )
        meta = {
            "routing_context": {
                "activeGoalCount": 3,
                "activeTaskCount": 2,
            },
        }

        _enforce_intervention_obligation_policy(result, message, meta)

        self.assertEqual("ask_clarification", result.gm_agent_decision.action)
        self.assertEqual("allow", meta["intervention_policy"]["verdict"])
        self.assertEqual(
            "execution_blocking_ambiguity",
            meta["intervention_policy"]["obligation"],
        )
        self.assertIn("哪个看板", result.gm_agent_decision.message_draft)

    def test_typed_multi_track_ambiguity_overrides_human_group_question_suppression(self) -> None:
        message = self.message("那个再加一个按地区的切片，可以吗？")
        result = IntentResult(
            is_task_related=True,
            message_acts=[MessageAct(
                act_type="question",
                semantic_kind="task_update",
                operation="refine",
                link_type="goal",
                link_id="goal-guessed",
                evidence_message_ids=[message.id],
                confidence=0.7,
            )],
            execution_decision=ModelExecutionDecision(
                action="skip",
                request_target="human_group",
                addressing_basis="group_human_question",
                kind="none",
                reason_codes=["group_human_question"],
                confidence=0.8,
            ),
            canonical_collaboration_signal={
                "kind": "blocking_ambiguity",
                "work_ref_type": "task_delta",
                "task_delta_index": 0,
                "blocking_fields": ["scope"],
            },
            should_gm_agent_speak=True,
            gm_agent_decision=GmAgentDecision(
                action="ask_clarification",
                target_scope="group",
                message_draft="请明确目标任务。",
                reason_codes=["requires_human_confirmation"],
                confidence=0.9,
            ),
        )
        meta = {
            "routing_context": {"activeGoalCount": 4, "activeTaskCount": 4},
            "routing": {
                "reasonCodes": [
                    "multi_track_deictic_update_requires_disambiguation"
                ]
            },
            "unresolved_observation": {
                "reason": "multi_track_deictic_update_requires_disambiguation"
            },
            "work_identity_envelope": {
                "eligible_existing_refs": [],
                "eligible_goal_context_refs": [],
            },
        }

        _enforce_intervention_obligation_policy(result, message, meta)

        self.assertEqual("ask_clarification", result.gm_agent_decision.action)
        self.assertEqual("allow", meta["intervention_policy"]["verdict"])
        self.assertTrue(
            meta["intervention_policy"]["evidence"]
            ["typedMultiTrackIdentityAmbiguity"]
        )

    def test_final_gate_defers_scope_choice_addressed_to_known_human(self) -> None:
        message = self.message(
            "名单我能出，但到底全量会员还是只要本城？还有投诉用户要不要排？"
        )
        result = IntentResult(
            is_task_related=True,
            message_acts=[MessageAct(
                act_type="question",
                semantic_kind="task_update",
                operation="refine",
                link_type="goal",
                link_id="goal-campaign",
                evidence_message_ids=[message.id],
                confidence=0.9,
            )],
            canonical_collaboration_signal={
                "kind": "blocking_ambiguity",
                "target_user": "数据-大宇",
                "work_ref_type": "candidate",
                "work_ref_id": "candidate-campaign",
                "blocking_fields": ["scope"],
            },
            context_links=[ContextLink(
                link_type="candidate",
                link_id="candidate-campaign",
                task_title="快闪活动名单",
                relation="references",
                reason_codes=["context_reference"],
                confidence=0.9,
            )],
            should_gm_agent_speak=True,
            gm_agent_decision=GmAgentDecision(
                action="ask_clarification",
                target_scope="group",
                message_draft="请确认名单范围。",
                reason_codes=["missing_required_fields"],
                confidence=0.9,
            ),
        )
        meta: dict = {}

        _enforce_intervention_obligation_policy(
            result,
            message,
            meta,
            group_members=[{"name": "数据-大宇"}],
        )

        self.assertEqual("silence", result.gm_agent_decision.action)
        self.assertEqual("suppress", meta["intervention_policy"]["verdict"])
        self.assertEqual(
            "human_target_already_addressed",
            meta["intervention_policy"]["obligation"],
        )

    def test_typed_scope_choice_addressed_to_human_target_is_suppressed(self) -> None:
        message = ChatMessage(
            id="m-campaign-scope",
            groupId="engine-policy-test",
            author="数据-大宇",
            authorId="data-dayu",
            text="名单我能出，但到底全量会员还是只要本城？还有投诉用户要不要排？",
            timestamp="2026-08-14T10:00:00+08:00",
        )
        result = IntentResult(
            is_task_related=True,
            message_acts=[MessageAct(
                act_type="question",
                semantic_kind="task_update",
                operation="refine",
                link_type="goal",
                link_id="goal-campaign",
                evidence_message_ids=[message.id],
                confidence=0.9,
            )],
            canonical_collaboration_signal={
                "kind": "blocking_ambiguity",
                "target_user": "市场-阿宁",
                "work_ref_type": "candidate",
                "work_ref_id": "candidate-campaign",
                "blocking_fields": ["scope"],
            },
            context_links=[ContextLink(
                link_type="candidate",
                link_id="candidate-campaign",
                task_title="快闪活动名单",
                relation="references",
                confidence=0.9,
            )],
            should_gm_agent_speak=True,
            gm_agent_decision=GmAgentDecision(
                action="ask_clarification",
                target_scope="group",
                message_draft="请确认名单范围。",
                reason_codes=[],
                confidence=0.9,
            ),
        )
        meta = {
            "model_execution_decision": {
                "action": "skip",
                "request_target": "human_group",
                "addressing_basis": "group_human_question",
                "reason_codes": ["group_human_question"],
            }
        }

        _enforce_intervention_obligation_policy(
            result,
            message,
            meta,
            group_members=[
                {"id": "data-dayu", "name": "数据-大宇"},
                {"id": "market-ning", "name": "市场-阿宁"},
            ],
        )

        self.assertEqual("silence", result.gm_agent_decision.action)
        self.assertEqual("suppress", meta["intervention_policy"]["verdict"])

    def test_clear_human_group_question_is_not_echoed_as_generic_ambiguity(self) -> None:
        message = ChatMessage(
            id="m-human-group-date-question",
            groupId="engine-policy-test",
            author="销售-老潘",
            text="所以改周六？客户已经问二维码什么时候能扫。",
            timestamp="2026-08-14T10:00:00+08:00",
        )
        result = IntentResult(
            is_task_related=True,
            canonical_collaboration_signal={
                "kind": "blocking_ambiguity",
                "work_ref_type": "goal",
                "work_ref_id": "goal-campaign",
            },
            context_links=[ContextLink(
                link_type="goal",
                link_id="goal-campaign",
                task_title="快闪活动改期",
                relation="asks_about",
                confidence=0.9,
            )],
            should_gm_agent_speak=True,
            gm_agent_decision=GmAgentDecision(
                action="ask_clarification",
                target_scope="group",
                message_draft="请明确发布日期。",
                reason_codes=["risk_or_blocker"],
                confidence=0.9,
            ),
        )
        meta = {
            "model_execution_decision": {
                "action": "skip",
                "request_target": "human_group",
                "addressing_basis": "group_human_question",
                "reason_codes": ["group_human_question"],
            }
        }

        _enforce_intervention_obligation_policy(result, message, meta)

        self.assertEqual("silence", result.gm_agent_decision.action)
        self.assertEqual("suppress", meta["intervention_policy"]["verdict"])
        self.assertEqual(
            "human_target_already_addressed",
            meta["intervention_policy"]["obligation"],
        )
        self.assertTrue(
            meta["intervention_policy"]["evidence"]
            ["ambiguityAlreadyAddressedToHuman"]
        )

    def test_typed_scope_choice_compiles_missing_relay_message(self) -> None:
        message = self.message(
            "名单我能出，但到底全量会员还是只要本城？还有投诉用户要不要排？"
        )
        result = IntentResult(
            is_task_related=True,
            message_acts=[MessageAct(
                act_type="question",
                semantic_kind="task_update",
                operation="refine",
                link_type="goal",
                link_id="goal-campaign",
                evidence_message_ids=[message.id],
                confidence=0.9,
            )],
            canonical_collaboration_signal={
                "kind": "blocking_ambiguity",
                "work_ref_type": "candidate",
                "work_ref_id": "candidate-campaign",
                "blocking_fields": ["scope"],
            },
            context_links=[ContextLink(
                link_type="candidate",
                link_id="candidate-campaign",
                task_title="快闪活动名单",
                relation="references",
                confidence=0.9,
            )],
            should_gm_agent_speak=True,
            gm_agent_decision=GmAgentDecision(
                action="ask_clarification",
                target_scope="group",
                message_draft=None,
                reason_codes=[],
                confidence=0.9,
            ),
        )
        meta: dict = {}

        _enforce_intervention_obligation_policy(result, message, meta)

        self.assertEqual("ask_clarification", result.gm_agent_decision.action)
        self.assertEqual("allow", meta["intervention_policy"]["verdict"])
        self.assertIn("名单范围", result.gm_agent_decision.message_draft)
        self.assertIn(
            "blocking_scope_clarification_compiled",
            meta["semantic_normalizations"],
        )

    def test_typed_scope_choice_on_unconfirmed_current_delta_is_suppressed(self) -> None:
        message = self.message(
            "名单我能出，但到底全量会员还是只要本城？还有投诉用户要不要排？"
        )
        result = IntentResult(
            is_task_related=True,
            message_acts=[MessageAct(
                act_type="question",
                semantic_kind="task_update",
                operation="refine",
                link_type="new_goal",
                goal_key="audience-scope",
                goal="确认名单范围",
                evidence_message_ids=[message.id],
                confidence=0.9,
            )],
            canonical_task_deltas=[{"link_type": "new_intent"}],
            canonical_collaboration_signal={
                "kind": "blocking_ambiguity",
                "work_ref_type": "task_delta",
                "task_delta_index": 0,
                "blocking_fields": ["scope"],
            },
            task_events=[TaskEvent(
                event_type="create",
                operation="propose_update",
                link_type="new_intent",
                work_relation="independent_work",
                formation_signal="task_proposed",
                task_description={"title": "名单输出"},
                reason_codes=["proposal_only", "missing_required_fields"],
            )],
            should_gm_agent_speak=True,
            gm_agent_decision=GmAgentDecision(
                action="ask_clarification",
                target_scope="group",
                message_draft=None,
                confidence=0.9,
            ),
        )
        meta: dict = {}

        _enforce_intervention_obligation_policy(result, message, meta)

        self.assertEqual("silence", result.gm_agent_decision.action)
        self.assertEqual("suppress", meta["intervention_policy"]["verdict"])
        self.assertTrue(
            meta["intervention_policy"]["evidence"]
            ["typedCollaborationReferenceValid"]
        )
        self.assertFalse(
            meta["intervention_policy"]["evidence"]
            ["typedCollaborationReferenceHasRuntimeProjection"]
        )

    def test_new_delta_blocker_without_typed_question_is_suppressed(self) -> None:
        message = self.message("快闪活动先别按周五发了，场地要晚一天。")
        result = IntentResult(
            is_task_related=True,
            message_acts=[MessageAct(
                act_type="inform",
                semantic_kind="task_update",
                operation="open",
                link_type="new_goal",
                goal_key="campaign-delay",
                goal="快闪活动延期",
                evidence_message_ids=[message.id],
                confidence=0.9,
            )],
            canonical_task_deltas=[{"link_type": "new_intent"}],
            canonical_collaboration_signal={
                "kind": "blocking_ambiguity",
                "work_ref_type": "task_delta",
                "task_delta_index": 0,
                "blocking_fields": ["deadline"],
            },
            should_gm_agent_speak=True,
            gm_agent_decision=GmAgentDecision(
                action="ask_clarification",
                target_scope="group",
                message_draft="请明确改到哪一天。",
                confidence=0.9,
            ),
        )
        meta: dict = {}

        _enforce_intervention_obligation_policy(result, message, meta)

        self.assertEqual("silence", result.gm_agent_decision.action)
        self.assertEqual("suppress", meta["intervention_policy"]["verdict"])
        self.assertFalse(
            meta["intervention_policy"]["evidence"]
            ["structuredBlockingAmbiguity"]
        )

    def test_accepted_current_delta_material_blocker_allows_first_turn_reminder(
        self,
    ) -> None:
        message = self.message("白名单还没批准，当前无法连接。")
        field_ops = [
            {
                "field": "risk",
                "operation": "add",
                "value": "白名单未批准导致当前无法连接",
                "semantic_key": "risk.whitelist_blocking_connection",
                "evidence_message_ids": [message.id],
            },
            {
                "field": "dependency",
                "operation": "add",
                "value": "等待生产白名单获批",
                "semantic_key": "dependency.whitelist_approval",
                "evidence_message_ids": [message.id],
            },
        ]
        result = IntentResult(
            is_task_related=True,
            canonical_task_deltas=[{
                "link_type": "new_intent",
                "field_ops": field_ops,
            }],
            canonical_collaboration_signal={
                "kind": "material_risk",
                "work_ref_type": "task_delta",
                "task_delta_index": 0,
                "blocking_fields": ["dependency"],
            },
            should_gm_agent_speak=True,
            gm_agent_decision=GmAgentDecision(
                action="risk_reminder",
                target_scope="group",
                message_draft="生产白名单尚未批准，当前连接受阻，请同步推动审批。",
                confidence=0.9,
            ),
        )
        meta = {
            "mutation_authorization": {
                "commands": [{
                    "source_delta_index": 0,
                    "eligible_for_reducer": True,
                    "accepted_ops": field_ops,
                }],
            },
        }

        _enforce_intervention_obligation_policy(result, message, meta)

        self.assertEqual("risk_reminder", result.gm_agent_decision.action)
        self.assertEqual("allow", meta["intervention_policy"]["verdict"])
        self.assertEqual(
            "material_unresolved_risk",
            meta["intervention_policy"]["obligation"],
        )
        self.assertTrue(
            meta["intervention_policy"]["evidence"]
            ["nativeCurrentDeltaMaterialBlocker"]
        )

    def test_current_delta_risk_without_accepted_cause_remains_suppressed(
        self,
    ) -> None:
        message = self.message("先把风险记一下，后面再看。")
        risk_op = {
            "field": "risk",
            "operation": "add",
            "value": "可能延期",
            "semantic_key": "risk.possible_delay",
            "evidence_message_ids": [message.id],
        }
        result = IntentResult(
            is_task_related=True,
            canonical_task_deltas=[{
                "link_type": "new_intent",
                "field_ops": [risk_op],
            }],
            canonical_collaboration_signal={
                "kind": "material_risk",
                "work_ref_type": "task_delta",
                "task_delta_index": 0,
                "blocking_fields": ["risk"],
            },
            should_gm_agent_speak=True,
            gm_agent_decision=GmAgentDecision(
                action="risk_reminder",
                target_scope="group",
                message_draft="请关注延期风险。",
                confidence=0.9,
            ),
        )
        meta = {
            "mutation_authorization": {
                "commands": [{
                    "source_delta_index": 0,
                    "eligible_for_reducer": True,
                    "accepted_ops": [risk_op],
                }],
            },
        }

        _enforce_intervention_obligation_policy(result, message, meta)

        self.assertEqual("silence", result.gm_agent_decision.action)
        self.assertEqual("suppress", meta["intervention_policy"]["verdict"])
        self.assertFalse(
            meta["intervention_policy"]["evidence"]
            ["nativeCurrentDeltaMaterialBlocker"]
        )

    def test_typed_scope_choice_without_work_reference_is_suppressed(self) -> None:
        message = self.message(
            "名单我能出，但到底全量会员还是只要本城？还有投诉用户要不要排？"
        )
        result = IntentResult(
            is_task_related=True,
            canonical_collaboration_signal={"kind": "blocking_ambiguity"},
            should_gm_agent_speak=True,
            gm_agent_decision=GmAgentDecision(
                action="ask_clarification",
                target_scope="group",
                message_draft=None,
                confidence=0.9,
            ),
        )
        meta = {
            "routing_context": {
                "activeGoalCount": 2,
                "activeTaskCount": 2,
            },
        }

        _enforce_intervention_obligation_policy(result, message, meta)

        self.assertEqual("silence", result.gm_agent_decision.action)
        self.assertEqual("suppress", meta["intervention_policy"]["verdict"])
        self.assertFalse(
            meta["intervention_policy"]["evidence"]
            ["typedCollaborationReferenceValid"]
        )

    def test_final_gate_suppresses_scope_question_while_goal_is_collecting(self) -> None:
        message = self.message(
            "名单我能出，但到底全量会员还是只要本城？还有投诉用户要不要排？"
        )
        result = IntentResult(
            is_task_related=True,
            message_acts=[MessageAct(
                act_type="question",
                semantic_kind="task_update",
                operation="refine",
                link_type="goal",
                link_id="goal-campaign",
                evidence_message_ids=[message.id],
                confidence=0.9,
            )],
            canonical_collaboration_signal={
                "kind": "blocking_ambiguity",
                "work_ref_type": "goal",
                "work_ref_id": "goal-campaign",
                "blocking_fields": ["scope"],
            },
            context_links=[ContextLink(
                link_type="goal",
                link_id="goal-campaign",
                task_title="快闪活动名单",
                relation="references",
                reason_codes=["context_reference"],
                confidence=0.9,
            )],
            should_gm_agent_speak=True,
            gm_agent_decision=GmAgentDecision(
                action="ask_clarification",
                target_scope="group",
                message_draft="请确认名单范围。",
                reason_codes=["insufficient_evidence"],
                confidence=0.9,
            ),
        )
        meta: dict = {
            "work_identity_envelope": {
                "eligible_goal_context_refs": [{
                    "type": "goal",
                    "id": "goal-campaign",
                    "status": "collecting",
                    "task_refs": [],
                    "history_count": 1,
                }],
            },
        }

        _enforce_intervention_obligation_policy(result, message, meta)

        self.assertEqual("silence", result.gm_agent_decision.action)
        self.assertEqual("suppress", meta["intervention_policy"]["verdict"])
        self.assertFalse(
            meta["intervention_policy"]["evidence"]
            ["typedCollaborationReferenceHasRuntimeProjection"]
        )

    def test_final_gate_rejects_blocking_ambiguity_without_typed_question(self) -> None:
        message = self.message("客户预热改期建议需要负责人确认。")
        result = self.runnable_result()
        result.canonical_collaboration_signal = {
            "kind": "blocking_ambiguity",
            "work_ref_type": "task",
            "work_ref_id": result.task_events[0].link_id,
        }
        result.gm_agent_decision = GmAgentDecision(
            action="ask_clarification",
            target_scope="group",
            message_draft="请负责人确认最终截止时间。",
            reason_codes=["requires_human_confirmation"],
            confidence=0.9,
        )
        meta: dict = {}

        _enforce_intervention_obligation_policy(result, message, meta)

        self.assertEqual("silence", result.gm_agent_decision.action)
        self.assertEqual("suppress", meta["intervention_policy"]["verdict"])
        self.assertFalse(
            meta["intervention_policy"]["evidence"]
            ["typedQuestionObservation"]
        )

    def test_final_gate_suppresses_ambiguity_already_addressed_to_known_human(self) -> None:
        message = self.message("海报明天中午前给，‘全网最低’还留吗？")
        result = IntentResult(
            is_task_related=True,
            canonical_collaboration_signal={
                "kind": "blocking_ambiguity",
                "target_user": "市场-阿宁",
                "work_ref_type": "candidate",
                "work_ref_id": "candidate-campaign",
            },
            context_links=[ContextLink(
                link_type="candidate",
                link_id="candidate-campaign",
                task_title="快闪活动发布",
                relation="references",
                confidence=0.9,
            )],
            should_gm_agent_speak=True,
            gm_agent_decision=GmAgentDecision(
                action="ask_clarification",
                target_scope="group",
                message_draft="请市场负责人确认。",
                reason_codes=["requires_human_confirmation"],
                confidence=0.9,
            ),
        )
        meta: dict = {}

        _enforce_intervention_obligation_policy(
            result,
            message,
            meta,
            group_members=[{
                "id": "market-ning",
                "name": "市场-阿宁",
            }],
        )

        self.assertEqual("silence", result.gm_agent_decision.action)
        self.assertEqual("suppress", meta["intervention_policy"]["verdict"])
        self.assertEqual(
            "human_target_already_addressed",
            meta["intervention_policy"]["obligation"],
        )

    def test_final_gate_suppresses_typed_human_delivery_question_without_target_guess(self) -> None:
        message = ChatMessage(
            id="m-poster",
            groupId="engine-policy-test",
            author="设计-小葵",
            authorId="designer-xiaokui",
            text="海报我重导，明天中午前给。‘全网最低’还留吗？",
            timestamp="2026-08-14T10:00:00+08:00",
        )
        result = IntentResult(
            is_task_related=True,
            canonical_collaboration_signal={
                "kind": "blocking_ambiguity",
                # Sampling may incorrectly point at the asker or omit the
                # target. Stable MessageAct evidence remains authoritative.
                "target_user": "设计-小葵",
                "work_ref_type": "candidate",
                "work_ref_id": "candidate-campaign",
                "blocking_fields": ["scope"],
            },
            message_acts=[MessageAct(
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
                evidence_message_ids=[message.id],
                confidence=0.9,
            )],
            context_links=[ContextLink(
                link_type="candidate",
                link_id="candidate-campaign",
                task_title="快闪活动发布",
                relation="references",
                confidence=0.9,
            )],
            should_gm_agent_speak=True,
            gm_agent_decision=GmAgentDecision(
                action="ask_clarification",
                target_scope="group",
                message_draft="请确认宣传语是否保留。",
                reason_codes=["requires_human_confirmation"],
                confidence=0.9,
            ),
        )
        meta: dict = {}

        _enforce_intervention_obligation_policy(
            result,
            message,
            meta,
            group_members=[{
                "id": "designer-xiaokui",
                "name": "设计-小葵",
                "actor_type": "human",
            }],
        )

        self.assertEqual("silence", result.gm_agent_decision.action)
        self.assertEqual(
            "human_proposal_under_discussion",
            meta["intervention_policy"]["obligation"],
        )
        self.assertTrue(
            meta["intervention_policy"]["evidence"]
            ["humanProposalUnderDiscussion"]
        )

    def test_final_gate_uses_typed_existing_work_step_when_message_act_facts_are_sparse(self) -> None:
        message = ChatMessage(
            id="m-poster-step",
            groupId="engine-policy-test",
            author="设计-小葵",
            authorId="designer-xiaokui",
            text="海报我重导，明天中午前给。‘全网最低’还留吗？",
            timestamp="2026-08-14T10:00:00+08:00",
        )
        result = IntentResult(
            is_task_related=True,
            canonical_collaboration_signal={
                "kind": "blocking_ambiguity",
                "target_user": None,
            },
            message_acts=[MessageAct(
                act_type="refine",
                semantic_kind="durable_work",
                operation="refine",
                link_type="new_goal",
                goal_key="campaign-poster",
                goal="快闪活动海报重导",
                fact_updates=[],
                evidence_message_ids=[message.id],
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
                    execution_steps=["海报重导，明天中午前交付"],
                    scope=["海报文案待市场负责人确认"],
                ),
                evidence_message_ids=[message.id],
                confidence=0.9,
            )],
            context_links=[ContextLink(
                link_type="candidate",
                link_id="candidate-campaign",
                task_title="快闪活动发布",
                relation="references",
                confidence=0.9,
            )],
            should_gm_agent_speak=True,
            gm_agent_decision=GmAgentDecision(
                action="ask_clarification",
                target_scope="group",
                message_draft="请确认宣传语是否保留。",
                reason_codes=["requires_human_confirmation"],
                confidence=0.9,
            ),
        )
        meta: dict = {}

        _enforce_intervention_obligation_policy(
            result,
            message,
            meta,
            group_members=[{
                "id": "designer-xiaokui",
                "name": "设计-小葵",
                "actor_type": "human",
            }],
        )

        self.assertEqual("silence", result.gm_agent_decision.action)
        self.assertTrue(
            meta["intervention_policy"]["evidence"]
            ["humanProposalUnderDiscussion"]
        )

    def test_final_gate_does_not_treat_asker_as_answering_human(self) -> None:
        message = ChatMessage(
            id="m-scope-asker",
            groupId="engine-policy-test",
            author="数据-大宇",
            authorId="data-dayu",
            text="名单我能出，但到底全量会员还是只要本城？",
            timestamp="2026-08-14T10:00:00+08:00",
        )
        result = IntentResult(
            is_task_related=True,
            message_acts=[MessageAct(
                act_type="question",
                semantic_kind="task_update",
                operation="refine",
                link_type="goal",
                link_id="goal-campaign",
                evidence_message_ids=[message.id],
                confidence=0.9,
            )],
            canonical_collaboration_signal={
                "kind": "blocking_ambiguity",
                "target_user": "数据-大宇",
                "work_ref_type": "candidate",
                "work_ref_id": "candidate-campaign",
                "blocking_fields": ["scope"],
            },
            context_links=[ContextLink(
                link_type="candidate",
                link_id="candidate-campaign",
                task_title="快闪活动名单",
                relation="references",
                confidence=0.9,
            )],
            should_gm_agent_speak=True,
            gm_agent_decision=GmAgentDecision(
                action="ask_clarification",
                target_scope="group",
                message_draft="请确认名单范围。",
                reason_codes=["requires_human_confirmation"],
                confidence=0.9,
            ),
        )
        meta: dict = {}

        _enforce_intervention_obligation_policy(
            result,
            message,
            meta,
            group_members=[{
                "id": "data-dayu",
                "name": "数据-大宇",
                "actor_type": "human",
            }],
        )

        self.assertEqual("ask_clarification", result.gm_agent_decision.action)
        self.assertEqual("allow", meta["intervention_policy"]["verdict"])
        self.assertEqual(
            "execution_blocking_ambiguity",
            meta["intervention_policy"]["obligation"],
        )

    def test_final_gate_suppresses_non_imminent_human_proposal_discussion(self) -> None:
        message = self.message(
            "demo 都通了，要不这周五直接接生产？先给一个小客户用也行。"
        )
        result = self.runnable_result()
        result.canonical_collaboration_signal = {
            "kind": "blocking_ambiguity",
            "target_user": None,
        }
        result.gm_agent_decision = GmAgentDecision(
            action="ask_clarification",
            target_scope="group",
            message_draft="请确认是否允许直接接生产。",
            reason_codes=["risk_or_blocker", "requires_human_confirmation"],
            confidence=0.9,
        )
        meta = {
            "model_execution_decision": {
                "action": "skip",
                "request_target": "human_group",
                "addressing_basis": "none",
                "kind": "none",
                "reason_codes": ["proposal_only"],
                "reason": "human proposal under discussion",
                "confidence": 0.8,
            }
        }

        _enforce_intervention_obligation_policy(result, message, meta)

        self.assertEqual("silence", result.gm_agent_decision.action)
        self.assertEqual("suppress", meta["intervention_policy"]["verdict"])
        self.assertEqual(
            "human_proposal_under_discussion",
            meta["intervention_policy"]["obligation"],
        )

    def test_final_gate_uses_typed_proposal_when_execution_lane_misses_it(self) -> None:
        message = self.message(
            "demo 都通了，要不这周五直接接生产？先给一个小客户用也行。"
        )
        result = self.runnable_result()
        result.task_events[0].reason_codes.append("proposal_only")
        result.canonical_collaboration_signal = {
            "kind": "blocking_ambiguity",
            "target_user": None,
        }
        result.gm_agent_decision = GmAgentDecision(
            action="ask_clarification",
            target_scope="group",
            message_draft="请确认是否允许直接接生产。",
            reason_codes=["risk_or_blocker", "requires_human_confirmation"],
            confidence=0.9,
        )
        meta: dict = {}

        _enforce_intervention_obligation_policy(
            result,
            message,
            meta,
            group_members=[{
                "id": "intern",
                "name": message.author,
                "actor_type": "human",
                "decision_authority": False,
            }],
        )

        self.assertEqual("silence", result.gm_agent_decision.action)
        self.assertEqual(
            "human_proposal_under_discussion",
            meta["intervention_policy"]["obligation"],
        )

    def test_converged_runnable_task_does_not_override_owner_clarification(self) -> None:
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

        self.assertEqual("ask_clarification", result.gm_agent_decision.action)
        self.assertIsNone(result.task_events[0].owner)
        self.assertEqual("请确认由谁执行", result.gm_agent_decision.message_draft)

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

    def test_group_human_question_does_not_trigger_early_gm_clarification(self) -> None:
        message = self.message("所以改周六？客户群里已经有人问二维码啥时候能扫。")
        result = self.runnable_result()
        result.task_events[0].affected_fields = ["deadline"]
        result.task_events[0].task_description.deadline = "周六"
        result.task_events[0].reason_codes = ["explicit_deadline"]
        result.execution_decision = ModelExecutionDecision(
            action="skip",
            request_target="human_group",
            addressing_basis="none",
            kind="none",
            reason_codes=["group_human_question"],
            reason="speaker asked the human group",
            confidence=0.9,
        )
        meta: dict = {}

        _enforce_collaboration_action(
            result,
            message,
            [{
                "id": "candidate_1",
                "status": "pending",
                "event": {"task_description": {
                    "title": "快闪活动排期调整",
                    "deadline": "周五",
                }},
            }],
            meta,
        )

        self.assertEqual("silence", result.gm_agent_decision.action)
        self.assertEqual(
            "group_human_question",
            meta["collaboration_policy_suppressed"],
        )

    def test_group_question_provider_alias_is_suppressed(self) -> None:
        message = self.message("所以改周六？客户群里已经有人问二维码啥时候能扫。")
        result = self.runnable_result()
        result.execution_decision = ModelExecutionDecision(
            action="skip",
            request_target="human_group",
            addressing_basis="group_human_question",
            kind="none",
            reason_codes=["group_question", "no_agent_mention"],
            reason="speaker asked the human group",
            confidence=0.9,
        )
        meta: dict = {}

        _enforce_collaboration_action(result, message, [], meta)

        self.assertEqual("silence", result.gm_agent_decision.action)
        self.assertEqual(
            "group_human_question",
            meta["collaboration_policy_suppressed"],
        )

    def test_typed_blocking_ambiguity_is_not_suppressed_as_group_question(self) -> None:
        message = self.message("再加一个按地区的切片可以吗？")
        result = self.runnable_result()
        result.execution_decision = ModelExecutionDecision(
            action="skip",
            request_target="human_group",
            addressing_basis="group_human_question",
            kind="none",
            reason_codes=["group_human_question"],
            reason="speaker asked the human group",
            confidence=0.9,
        )
        result.canonical_collaboration_signal = {
            "kind": "blocking_ambiguity",
            "target_user": None,
            "target_scope": "group",
            "urgency": "medium",
            "work_ref_type": "candidate",
            "work_ref_id": "candidate-activation",
            "task_delta_index": None,
            "blocking_fields": ["scope"],
            "evidence_message_ids": [message.id],
            "reason_codes": ["scope_ambiguity"],
            "reason": "两条活跃看板之间的范围指代不唯一",
            "confidence": 0.9,
        }
        result.gm_agent_decision = GmAgentDecision(
            action="ask_clarification",
            target_scope="group",
            message_draft="请明确要加到哪个看板。",
            reason_codes=["competing_values"],
            confidence=0.9,
        )
        meta: dict = {}

        _enforce_collaboration_action(result, message, [], meta)

        self.assertEqual("ask_clarification", result.gm_agent_decision.action)
        self.assertNotIn("collaboration_policy_suppressed", meta)

    def test_group_scope_choice_waits_for_the_human_group(self) -> None:
        message = self.message(
            "名单我能出，但到底全量会员还是只要本城？还有投诉用户要不要排？"
        )
        result = self.runnable_result()
        result.task_events[0].reason_codes = ["missing_required_fields"]
        result.execution_decision = ModelExecutionDecision(
            action="skip",
            request_target="human_group",
            addressing_basis="group_human_question",
            kind="none",
            reason_codes=["group_human_question"],
            reason="scope choice blocks the current task",
            confidence=0.9,
        )
        meta: dict = {}

        _enforce_collaboration_action(result, message, [], meta)

        self.assertEqual("silence", result.gm_agent_decision.action)
        self.assertEqual(
            "group_human_question",
            meta.get("collaboration_policy_suppressed"),
        )

    def test_native_acceptance_word_blocker_does_not_authorize_risk_reply(self) -> None:
        message = self.message(
            "每个阻塞项都得带证据和关闭条件。"
        )
        result = self.runnable_result()
        result.gm_agent_decision = GmAgentDecision(
            action="risk_reminder",
            target_scope="group",
            message_draft="请确认阻塞负责人。",
            reason_codes=["risk_or_blocker", "collaboration_value"],
            confidence=0.9,
        )
        meta = {
            "task_delta_contract": {
                "source": "native_v3",
                "deltas": [{"event_type": "update"}],
                "collaboration_signal": {"kind": "none"},
            }
        }

        _enforce_intervention_obligation_policy(result, message, meta)

        self.assertEqual("silence", result.gm_agent_decision.action)
        self.assertEqual("suppress", meta["intervention_policy"]["verdict"])

    def test_decision_level_competing_values_force_clarification(self) -> None:
        message = self.message("客户预热是周三，周二上午太赶，最好周三 15 点前。")
        result = self.runnable_result()
        result.task_events[0].affected_fields = ["deadline", "dependency"]
        result.task_events[0].task_description.deadline = "周三 15 点前"
        result.task_events[0].reason_codes = ["explicit_deadline"]
        result.gm_agent_decision.reason_codes = ["proposal_only", "competing_values"]

        _enforce_collaboration_action(
            result,
            message,
            [{
                "id": "candidate_1",
                "status": "pending",
                "event": {"task_description": {
                    "title": "夏季活动素材",
                    "deadline": "周二上午",
                }},
            }],
            {},
        )

        self.assertEqual("ask_clarification", result.gm_agent_decision.action)
        self.assertIn("截止时间存在冲突", result.gm_agent_decision.message_draft)

    def test_non_authoritative_alert_threshold_and_scope_change_is_clarified(self) -> None:
        message = ChatMessage(
            id="alert-policy-change",
            groupId="engine-policy-test",
            author="SRE-方",
            text="那按 3% 吧，先全量支付都监控，省得漏。",
            timestamp="2026-08-14T10:00:00Z",
        )
        result = self.runnable_result()
        result.task_events[0].affected_fields = ["constraints", "scope"]
        result.task_events[0].task_description.title = "支付拒付率异常告警"
        result.task_events[0].task_description.constraints = ["阈值改为 3%"]
        result.task_events[0].task_description.scope = ["全量支付都监控"]
        result.task_events[0].reason_codes = ["explicit_decision"]

        _enforce_collaboration_action(
            result,
            message,
            [{
                "id": "candidate_1",
                "status": "pending",
                "event": {"task_description": {
                    "title": "支付拒付率异常告警",
                    "constraints": ["五分钟窗口超过 1% 就报"],
                    "scope": ["只监控中国大陆信用卡"],
                }},
            }],
            {},
            group_members=[
                {"name": "SRE-方", "role": "sre"},
                {"name": "值班负责人-霍", "decision_authority": True},
            ],
        )

        self.assertEqual("ask_clarification", result.gm_agent_decision.action)
        self.assertIn("1%", result.gm_agent_decision.message_draft)
        self.assertIn("3%", result.gm_agent_decision.message_draft)
        self.assertIn("中国大陆信用卡", result.gm_agent_decision.message_draft)
        self.assertIn("全量支付", result.gm_agent_decision.message_draft)

    def test_rollout_percentages_do_not_conflict_with_success_rate(self) -> None:
        message = ChatMessage(
            id="rollout-ratios",
            groupId="engine-policy-test",
            author="发布-小程",
            text="昨晚支付路由从 10% 放到了 50%，这个更像根因。",
            timestamp="2026-08-14T10:00:00Z",
        )
        result = self.runnable_result()
        result.task_events[0].affected_fields = ["constraints"]
        result.task_events[0].task_description.title = "支付成功率下降排查"
        result.task_events[0].task_description.constraints = ["支付路由从 10% 放到 50%"]
        result.task_events[0].reason_codes = ["competing_values"]
        meta: dict = {}

        _enforce_collaboration_action(
            result,
            message,
            [{
                "id": "candidate_1",
                "status": "pending",
                "event": {"task_description": {
                    "title": "支付成功率下降排查",
                    "constraints": ["支付成功率降到 96.8%"],
                }},
            }],
            meta,
            group_members=[{"name": "发布-小程", "role": "release"}],
        )

        self.assertEqual("silence", result.gm_agent_decision.action)
        self.assertNotIn("decision_override", meta)

    def test_relative_day_with_added_time_is_not_a_deadline_conflict(self) -> None:
        message = ChatMessage(
            id="relative-deadline-refinement",
            groupId="engine-policy-test",
            author="产品-夏",
            text="发布说明明天 11 点前先有草稿。",
            timestamp="2026-07-23T14:10:00+08:00",
        )
        result = self.runnable_result()
        result.task_events[0].affected_fields = ["deadline"]
        result.task_events[0].task_description.title = "本周发布说明"
        result.task_events[0].task_description.deadline = "2026-07-24T11:00:00+08:00"
        result.task_events[0].reason_codes = ["explicit_deadline", "competing_values"]
        meta: dict = {}

        _enforce_collaboration_action(
            result,
            message,
            [{
                "id": "candidate_1",
                "status": "pending",
                "event": {"task_description": {
                    "title": "本周发布说明",
                    "deadline": "明天",
                }},
            }],
            meta,
        )

        self.assertEqual("silence", result.gm_agent_decision.action)
        self.assertNotIn("decision_override", meta)

    def test_weekday_with_added_time_is_not_a_deadline_conflict(self) -> None:
        message = ChatMessage(
            id="weekday-deadline-refinement",
            groupId="engine-policy-test",
            author="产品-孔",
            text="竞品做八家对比表，周五 10 点前。",
            timestamp="2026-07-21T10:00:00+08:00",
        )
        result = self.runnable_result()
        result.task_events[0].affected_fields = ["deadline"]
        result.task_events[0].task_description.title = "竞品AI套餐包装调研"
        result.task_events[0].task_description.deadline = "2026-07-24T10:00:00+08:00"
        result.task_events[0].reason_codes = ["explicit_deadline", "competing_values"]
        meta: dict = {}

        _enforce_collaboration_action(
            result,
            message,
            [{
                "id": "candidate_1",
                "status": "pending",
                "event": {"task_description": {
                    "title": "竞品AI套餐包装调研",
                    "deadline": "周五",
                }},
            }],
            meta,
        )

        self.assertEqual("silence", result.gm_agent_decision.action)
        self.assertNotIn("decision_override", meta)

    def test_observed_percentage_does_not_reopen_threshold_policy(self) -> None:
        message = ChatMessage(
            id="observed-percent",
            groupId="engine-policy-test",
            author="值班-小杜",
            text="现在华东二区失败率快 9%，但其他区域还是正常。",
            timestamp="2026-08-14T10:00:00Z",
        )
        result = self.runnable_result()
        result.task_events[0].affected_fields = ["risk"]
        result.task_events[0].task_description.title = "支付异常处置"
        result.task_events[0].task_description.constraints = ["华东二区失败率接近 9%"]
        result.task_events[0].reason_codes = ["competing_values"]
        meta: dict = {}

        _enforce_collaboration_action(
            result,
            message,
            [{
                "id": "candidate_1",
                "status": "pending",
                "event": {"task_description": {
                    "title": "支付异常处置",
                    "constraints": ["支付成功率低于 96.8% 时告警"],
                }},
            }],
            meta,
            group_members=[{"name": "值班-小杜", "role": "sre"}],
        )

        self.assertEqual("silence", result.gm_agent_decision.action)
        self.assertNotIn("decision_override", meta)

    def test_same_date_deadline_with_added_time_is_not_a_conflict(self) -> None:
        message = ChatMessage(
            id="deadline-refinement",
            groupId="engine-policy-test",
            author="发布-小程",
            text="验收报告今天 18:00 前给我。",
            timestamp="2026-07-16T09:00:00+08:00",
        )
        result = self.runnable_result()
        result.task_events[0].affected_fields = ["deadline"]
        result.task_events[0].task_description.title = "发布验收报告"
        result.task_events[0].task_description.deadline = "2026-07-16T18:00:00+08:00"
        result.task_events[0].reason_codes = ["explicit_deadline"]
        meta: dict = {}

        _enforce_collaboration_action(
            result,
            message,
            [{
                "id": "candidate_1",
                "status": "pending",
                "event": {"task_description": {
                    "title": "发布验收报告",
                    "deadline": "2026-07-16T00:00:00+08:00",
                }},
            }],
            meta,
        )

        self.assertEqual("silence", result.gm_agent_decision.action)
        self.assertNotIn("decision_override", meta)

    def test_repeated_cancellation_does_not_emit_a_second_group_sync(self) -> None:
        message = ChatMessage(
            id="cancel-repeat",
            groupId="engine-policy-test",
            author="负责人-周",
            text="主库迁移和原客户通知都取消，别再沿用旧稿。",
            timestamp="2026-08-14T10:00:00Z",
        )
        result = self.runnable_result()
        result.task_events = [
            TaskEvent(
                event_type="cancel",
                operation="commit_update",
                affected_fields=["status"],
                link_type="candidate",
                link_id="candidate_migration",
                task_description=StructuredTaskDescription(title="主库迁移"),
                evidence_message_ids=[message.id],
                reason_codes=["explicit_cancellation"],
                confidence=0.95,
            ),
            TaskEvent(
                event_type="cancel",
                operation="commit_update",
                affected_fields=["status"],
                link_type="candidate",
                link_id="candidate_notice",
                task_description=StructuredTaskDescription(title="客户通知"),
                evidence_message_ids=[message.id],
                reason_codes=["explicit_cancellation"],
                confidence=0.95,
            ),
        ]
        meta: dict = {}

        _enforce_collaboration_action(
            result,
            message,
            [],
            meta,
            recent_decisions=[{
                "external_action": "group_message",
                "reason_codes": ["explicit_cancellation", "downstream_dependency_impact"],
                "message_draft": "主库迁移取消会使客户公告失去依据，请停止发送旧稿。",
            }],
        )

        self.assertEqual("silence", result.gm_agent_decision.action)
        self.assertEqual(
            "standalone_cancellation_recorded_without_echo",
            meta["semantic_normalizations"][-1],
        )

    def test_unnamed_cancellation_does_not_echo_prior_grounded_warning(self) -> None:
        message = ChatMessage(
            id="cancel-unnamed-repeat",
            groupId="engine-policy-test",
            author="负责人-周",
            text="确认：迁移和对应客户公告都取消，只保留只读副本对账。",
            timestamp="2026-08-14T10:00:00Z",
        )
        result = self.runnable_result()
        result.task_events = [TaskEvent(
            event_type="cancel",
            operation="commit_update",
            affected_fields=["status"],
            link_type="candidate",
            link_id="candidate-migration",
            task_description=StructuredTaskDescription(title="未命名任务"),
            evidence_message_ids=[message.id],
            reason_codes=["explicit_cancellation"],
            confidence=0.95,
        )]
        meta: dict = {}

        _enforce_collaboration_action(
            result,
            message,
            [],
            meta,
            recent_decisions=[{
                "external_action": "group_message",
                "reason_codes": ["explicit_cancellation", "downstream_dependency_impact"],
                "message_draft": "主库迁移取消会使客户公告失去依据，请同步调整。",
            }],
        )

        self.assertEqual("silence", result.gm_agent_decision.action)
        self.assertEqual(
            "standalone_cancellation_recorded_without_echo",
            meta["semantic_normalizations"][-1],
        )

    def test_ungrounded_model_conflict_label_does_not_interrupt_fact_update(self) -> None:
        message = self.message(
            "灰度环境我 11 点前给楚，权益补偿队列是唯一需要盯的风险。"
        )
        result = self.runnable_result()
        result.task_events[0].affected_fields = ["dependency", "risk"]
        result.task_events[0].task_description.deadline = None
        result.task_events[0].task_description.dependencies = ["11 点前提供灰度环境"]
        result.task_events[0].task_description.risks = ["权益补偿队列积压"]
        result.task_events[0].reason_codes.append("competing_values")
        meta: dict = {}

        _enforce_collaboration_action(result, message, [], meta)

        self.assertEqual("silence", result.gm_agent_decision.action)
        self.assertNotIn("decision_override", meta)

    def test_ambiguous_scope_change_across_tracks_forces_clarification(self) -> None:
        message = self.message("再加一个按地区的切片可以吗？")
        result = self.runnable_result()
        result.task_events[0].affected_fields = ["scope"]
        result.task_events[0].link_type = "new_intent"
        result.task_events[0].link_id = None
        result.task_events[0].reason_codes = ["insufficient_evidence"]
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

    def test_ambiguous_scope_change_counts_formal_tasks_and_candidates(self) -> None:
        message = self.message("再加一个按地区的切片可以吗？")
        result = self.runnable_result()
        result.task_events[0].affected_fields = ["scope"]
        result.task_events[0].link_type = "new_intent"
        result.task_events[0].link_id = None
        result.task_events[0].reason_codes = ["insufficient_evidence"]
        meta: dict = {
            "routing_context": {
                "activeGoalCount": 1,
                "activeTaskCount": 1,
            },
        }

        _enforce_collaboration_action(
            result,
            message,
            [{
                "id": "candidate_1",
                "status": "pending",
                "event": {"task_description": {"title": "激活漏斗看板"}},
            }],
            meta,
        )

        self.assertEqual("ask_clarification", result.gm_agent_decision.action)
        self.assertIn("哪个看板", result.gm_agent_decision.message_draft)

    def test_affirmative_single_track_continuation_does_not_force_clarification(self) -> None:
        message = self.message(
            "对，一场一篇，800 到 1200 字；再加一页给销售转发的要点版。"
        )
        result = self.runnable_result()
        result.task_events[0].link_type = "candidate"
        result.task_events[0].link_id = "candidate_summit_content"
        result.task_events[0].affected_fields = ["acceptance_criteria", "deliverable"]
        result.task_events[0].reason_codes = [
            "existing_candidate_match",
            "authorized_decision",
        ]
        result.task_events[0].confidence = 0.92
        meta = {
            "routing_context": {
                "activeGoalCount": 2,
                "activeTaskCount": 1,
            },
        }

        _enforce_collaboration_action(
            result,
            message,
            [{
                "id": "candidate_summit_content",
                "status": "pending",
                "event": {"task_description": {"title": "峰会内容洞察"}},
            }],
            meta,
        )

        self.assertEqual("silence", result.gm_agent_decision.action)
        self.assertNotIn("decision_override", meta)

    def test_exact_existing_update_does_not_reopen_identity_from_addition_wording(self) -> None:
        message = self.message(
            "初看 iOS+微信最明显，华东二区快 9%，安卓基本正常。我再补订单数和客户名单。"
        )
        result = self.runnable_result()
        event = result.task_events[0]
        event.event_type = "update"
        event.link_type = "candidate"
        event.link_id = "candidate_payment_recovery"
        event.affected_fields = ["scope", "risks", "execution_steps"]
        event.reason_codes = ["existing_candidate_match"]
        event.confidence = 0.75
        meta = {
            "routing_context": {
                "activeGoalCount": 4,
                "activeTaskCount": 1,
            },
        }

        _enforce_collaboration_action(result, message, [], meta)

        self.assertEqual("silence", result.gm_agent_decision.action)
        self.assertNotIn("decision_override", meta)

    def test_multiple_exact_existing_updates_do_not_create_false_ambiguity(self) -> None:
        message = self.message(
            "对，一场一篇，800 到 1200 字，角度跟各自议题走；再加一页销售要点版。"
        )
        result = self.runnable_result()
        first = result.task_events[0]
        first.event_type = "update"
        first.link_type = "candidate"
        first.link_id = "candidate_content_pipeline"
        first.affected_fields = ["deliverable", "constraints"]
        first.reason_codes = ["existing_candidate_match"]
        first.confidence = 0.9
        result.task_events.append(TaskEvent(
            event_type="update",
            operation="propose_update",
            affected_fields=["deliverable"],
            link_type="candidate",
            link_id="candidate_sales_material",
            task_description=StructuredTaskDescription(
                title="销售转发要点版",
                deliverable="一页销售转发要点版",
            ),
            evidence_message_ids=[message.id],
            reason_codes=["existing_candidate_match"],
            confidence=0.75,
        ))
        meta = {
            "routing_context": {
                "activeGoalCount": 2,
                "activeTaskCount": 2,
            },
        }

        _enforce_collaboration_action(result, message, [], meta)

        self.assertEqual("silence", result.gm_agent_decision.action)
        self.assertNotIn("decision_override", meta)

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

    def test_cancelled_parent_uses_typed_child_lineage_for_risk_reminder(self) -> None:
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
                evidence_message_ids=[message.id],
                reason_codes=["explicit_cancellation", "authorized_decision"],
                confidence=0.98,
            )],
            gm_agent_decision=GmAgentDecision(action="silence"),
        )
        candidates = [
            {"id": "migration", "status": "pending"},
            {
                "id": "notice",
                "status": "pending",
                "work_relation": "child_work",
                "parent_link_type": "candidate",
                "parent_link_id": "migration",
                "event": {
                    "task_description": {"title": "客户停机公告"},
                },
            },
        ]
        meta: dict = {}

        _enforce_downstream_impact_action(
            result,
            message,
            candidates,
            meta,
        )

        self.assertEqual("risk_reminder", result.gm_agent_decision.action)
        self.assertIn("客户停机公告", result.gm_agent_decision.message_draft or "")
        self.assertEqual(
            "downstream_dependency_risk_reminder",
            meta["decision_override"],
        )

    def test_shared_person_name_does_not_invent_downstream_dependency(self) -> None:
        message = self.message("外宣先不做，没签完、没法务书面批准。")
        result = IntentResult(
            is_task_related=True,
            task_events=[TaskEvent(
                event_type="cancel",
                operation="propose_update",
                affected_fields=["status"],
                link_type="candidate",
                link_id="vendor-publicity",
                task_description=StructuredTaskDescription(
                    title="发布与孟经理供应商的合作案例（外宣）",
                ),
                evidence_message_ids=[message.id],
                reason_codes=["explicit_cancellation", "authorized_decision"],
                confidence=0.98,
            )],
            gm_agent_decision=GmAgentDecision(action="silence"),
        )
        candidates = [
            {"id": "vendor-publicity", "status": "pending"},
            {
                "id": "customer-summary",
                "status": "pending",
                "event": {"task_description": {
                    "title": "客服摘要试点：AI 服务接入可行性与缺口评估",
                    "dependencies": [
                        "孟经理确认邮件可用于训练",
                        "孟经理答复分包商审计条款",
                    ],
                }},
            },
        ]
        meta: dict = {}

        _enforce_downstream_impact_action(result, message, candidates, meta)

        self.assertEqual("silence", result.gm_agent_decision.action)
        self.assertNotIn("decision_override", meta)

    def test_unaddressed_group_question_does_not_repeat_empty_downstream_sync(self) -> None:
        message = self.message("那客户公告是不是就不用发了？")
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="ask_help",
            task_events=[TaskEvent(
                event_type="cancel",
                operation="require_confirmation",
                affected_fields=["status"],
                link_type="candidate",
                link_id="notice",
                formation_signal="task_rejected",
                evidence_message_ids=[message.id],
                reason_codes=[
                    "explicit_cancellation",
                    "existing_candidate_match",
                ],
                confidence=0.75,
            )],
            gm_agent_decision=GmAgentDecision(
                action="group_sync",
                external_action="group_message",
                internal_policy="sync",
                message_draft=None,
                reason_codes=["downstream_dependency_impact"],
                confidence=0.8,
            ),
        )
        meta = {
            "model_execution_decision": {
                "action": "skip",
                "request_target": "human_group",
                "addressing_basis": "group_human_question",
                "reason_codes": ["group_human_question"],
            },
            "task_delta_contract": {
                "source": "native_v3",
                "deltas": [{"event_type": "cancel", "field_ops": []}],
            },
        }

        _enforce_intervention_obligation_policy(
            result,
            message,
            meta,
            recent_decisions=[{
                "external_action": "group_message",
                "reason_codes": ["downstream_dependency_impact"],
            }],
        )

        self.assertEqual("silence", result.gm_agent_decision.action)
        self.assertEqual("suppress", meta["intervention_policy"]["verdict"])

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

    def test_cancelled_communication_template_uses_group_sync_not_risk_alarm(self) -> None:
        message = self.message(
            "删掉，旧模板作废。这次只对名单里确认重复扣券的人处理。"
        )
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="decision",
            task_events=[TaskEvent(
                event_type="cancel",
                operation="propose_update",
                affected_fields=["status"],
                link_type="candidate",
                link_id="old-notice",
                task_description=StructuredTaskDescription(
                    title="全量补偿通知模板"
                ),
                evidence_message_ids=[message.id],
                reason_codes=["explicit_cancellation", "authorized_decision"],
                confidence=0.98,
            )],
            context_links=[ContextLink(
                link_type="candidate",
                link_id="dedupe-list",
                task_title="重复扣券去重名单",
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
                {"id": "old-notice", "status": "pending"},
                {"id": "dedupe-list", "status": "pending"},
            ],
            meta,
        )

        self.assertEqual("group_sync", result.gm_agent_decision.action)
        self.assertEqual("group_message", result.gm_agent_decision.external_action)
        self.assertIn("旧模板作废", result.gm_agent_decision.message_draft)
        self.assertEqual(
            "downstream_communication_change_sync",
            meta["decision_override"],
        )

    def test_inflight_owned_communication_cancellation_requires_sync(self) -> None:
        message = ChatMessage(
            id="cancel-inflight-notice",
            groupId="engine-policy-test",
            author="发布负责人-林姐",
            text="全量通知取消，只对受影响客户点对点解释。",
            timestamp="2026-08-14T10:00:00+08:00",
        )
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="cancel_task",
            task_events=[TaskEvent(
                event_type="cancel",
                operation="require_confirmation",
                affected_fields=[],
                link_type="candidate",
                link_id="old-notice",
                formation_signal="task_rejected",
                task_description=StructuredTaskDescription(),
                evidence_message_ids=[message.id],
                reason_codes=["explicit_cancellation", "authorized_decision"],
                confidence=0.95,
            )],
            gm_agent_decision=GmAgentDecision(action="silence"),
        )
        candidates = [{
            "id": "old-notice",
            "status": "pending",
            "event": {
                "task_description": {
                    "title": "八点半全量通知",
                    "deliverable": "全量发布通知",
                    "owner": "客户成功-糖糖",
                    "deadline": "2026-08-14T20:30:00+08:00",
                    "participants": ["客户成功-糖糖"],
                    "execution_steps": ["通知草稿已经准备"],
                }
            },
        }]
        meta: dict = {}

        _enforce_downstream_impact_action(result, message, candidates, meta)

        self.assertEqual("group_sync", result.gm_agent_decision.action)
        self.assertEqual("group_message", result.gm_agent_decision.external_action)
        self.assertIn("旧全量公告必须作废", result.gm_agent_decision.message_draft)
        self.assertIn("旧模板", result.gm_agent_decision.message_draft)
        self.assertEqual(
            "inflight_communication_cancellation_sync",
            meta["decision_override"],
        )

    def test_unstarted_unowned_communication_cancellation_stays_silent(self) -> None:
        message = self.message("客户通知提案取消。")
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="cancel_task",
            task_events=[TaskEvent(
                event_type="cancel",
                operation="require_confirmation",
                affected_fields=[],
                link_type="candidate",
                link_id="notice-idea",
                formation_signal="task_rejected",
                task_description=StructuredTaskDescription(title="客户通知"),
                evidence_message_ids=[message.id],
                reason_codes=["explicit_cancellation", "authorized_decision"],
                confidence=0.95,
            )],
            gm_agent_decision=GmAgentDecision(action="silence"),
        )

        _enforce_downstream_impact_action(
            result,
            message,
            [{
                "id": "notice-idea",
                "status": "pending",
                "event": {"task_description": {"title": "客户通知"}},
            }],
            {},
        )

        self.assertEqual("silence", result.gm_agent_decision.action)

    def test_same_turn_replacement_scope_links_cancelled_template_downstream(self) -> None:
        message = self.message(
            "删掉，旧模板作废。这次只对名单里确认重复扣券的人处理。"
        )
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="decision",
            task_events=[
                TaskEvent(
                    event_type="cancel",
                    operation="require_confirmation",
                    affected_fields=["constraints"],
                    link_type="candidate",
                    link_id="old-notice",
                    formation_signal="task_rejected",
                    task_description=StructuredTaskDescription(
                        title="全量补偿通知模板",
                        constraints=["旧模板作废"],
                    ),
                    evidence_message_ids=[message.id],
                    reason_codes=["explicit_cancellation", "authorized_decision"],
                    confidence=0.98,
                ),
                TaskEvent(
                    event_type="update",
                    operation="require_confirmation",
                    affected_fields=["scope"],
                    link_type="candidate",
                    link_id="dedupe-list",
                    task_description=StructuredTaskDescription(
                        scope=["只处理名单里确认重复扣券的人"],
                    ),
                    evidence_message_ids=[message.id],
                    reason_codes=[
                        "authorized_decision",
                        "downstream_dependency_impact",
                    ],
                    confidence=0.95,
                ),
            ],
            gm_agent_decision=GmAgentDecision(action="silence"),
        )
        candidates = [
            {"id": "old-notice", "status": "pending"},
            {
                "id": "dedupe-list",
                "status": "pending",
                "event": {
                    "task_description": {"title": "重复扣券去重名单"}
                },
            },
        ]
        meta: dict = {}

        _enforce_downstream_impact_action(result, message, candidates, meta)

        self.assertEqual("group_sync", result.gm_agent_decision.action)
        self.assertIn("重复扣券去重名单", result.gm_agent_decision.message_draft)
        self.assertEqual(
            "downstream_communication_change_sync",
            meta["decision_override"],
        )

    def test_same_turn_cancel_and_unrelated_scope_update_stays_silent(self) -> None:
        message = self.message(
            "二十元券那个不要做，旧模板作废，这次只通知确认受影响的人。"
        )
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="decision",
            task_events=[
                TaskEvent(
                    event_type="cancel",
                    operation="require_confirmation",
                    affected_fields=["constraints"],
                    link_type="candidate",
                    link_id="coupon-notice",
                    formation_signal="task_rejected",
                    task_description=StructuredTaskDescription(
                        title="二十元补偿券通知模板",
                    ),
                    evidence_message_ids=[message.id],
                    reason_codes=["explicit_cancellation", "authorized_decision"],
                    confidence=0.98,
                ),
                TaskEvent(
                    event_type="update",
                    operation="require_confirmation",
                    affected_fields=["scope"],
                    link_type="candidate",
                    link_id="refund-recovery",
                    task_description=StructuredTaskDescription(
                        title="退款异常处置",
                        scope=["只通知确认受影响的人"],
                    ),
                    evidence_message_ids=[message.id],
                    reason_codes=["authorized_decision"],
                    confidence=0.95,
                ),
            ],
            gm_agent_decision=GmAgentDecision(action="silence"),
        )
        candidates = [
            {"id": "coupon-notice", "status": "pending"},
            {
                "id": "refund-recovery",
                "status": "pending",
                "event": {"task_description": {"title": "退款异常处置"}},
            },
        ]
        meta: dict = {}

        _enforce_downstream_impact_action(result, message, candidates, meta)

        self.assertEqual("silence", result.gm_agent_decision.action)
        self.assertNotIn("decision_override", meta)

    def test_downstream_update_event_does_not_hide_cancel_impact(self) -> None:
        message = self.message("主库迁移取消，改为只读副本对账")
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="decision",
            task_events=[
                TaskEvent(
                    event_type="cancel",
                    operation="propose_update",
                    affected_fields=["status"],
                    link_type="candidate",
                    link_id="migration",
                    task_description=StructuredTaskDescription(title="账务库主库迁移"),
                    evidence_message_ids=["m1"],
                    reason_codes=["explicit_cancellation", "authorized_decision"],
                    confidence=0.98,
                ),
                TaskEvent(
                    event_type="update",
                    operation="propose_update",
                    affected_fields=["dependency"],
                    link_type="candidate",
                    link_id="notice",
                    task_description=StructuredTaskDescription(
                        title="客户公告",
                        dependencies=["账务库主库迁移"],
                    ),
                    evidence_message_ids=["m1"],
                    reason_codes=["downstream_dependency_impact"],
                    confidence=0.9,
                ),
            ],
            gm_agent_decision=GmAgentDecision(action="silence"),
        )
        meta: dict = {}

        _enforce_downstream_impact_action(
            result,
            message,
            [{
                "id": "notice",
                "status": "pending",
                "event": {"task_description": {
                    "title": "客户公告",
                    "dependencies": ["账务库主库迁移"],
                }},
            }],
            meta,
        )

        self.assertEqual("risk_reminder", result.gm_agent_decision.action)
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

    def test_typed_downstream_sync_compiles_message_when_reason_already_names_child(self) -> None:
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
                evidence_message_ids=[message.id],
                reason_codes=["explicit_cancellation", "authorized_decision"],
                confidence=0.98,
            )],
            gm_agent_decision=GmAgentDecision(
                action="group_sync",
                external_action="group_message",
                internal_policy="sync",
                target_scope="group",
                message_draft=None,
                reason="主库迁移取消会影响客户停机公告。",
                reason_codes=["downstream_dependency_impact"],
                confidence=0.95,
            ),
        )
        candidates = [
            {"id": "migration", "status": "pending"},
            {
                "id": "notice",
                "status": "pending",
                "work_relation": "child_work",
                "parent_link_type": "candidate",
                "parent_link_id": "migration",
                "event": {"task_description": {"title": "客户停机公告"}},
            },
        ]
        meta: dict = {}

        _enforce_downstream_impact_action(result, message, candidates, meta)
        _enforce_intervention_obligation_policy(result, message, meta)

        self.assertEqual("group_sync", result.gm_agent_decision.action)
        self.assertIn("客户停机公告", result.gm_agent_decision.message_draft or "")
        self.assertEqual("allow", meta["intervention_policy"]["verdict"])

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

    def test_composite_bundle_is_not_merged_into_narrow_child_candidate(self) -> None:
        message = self.message(
            "十点前我要一个能直接执行和转发的包：影响证据、变更对照、止损步骤、观察指标、客户口径。"
        )
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="decision",
            task_events=[TaskEvent(
                event_type="update",
                operation="require_confirmation",
                affected_fields=["title", "deliverable", "deadline"],
                link_type="candidate",
                link_id="customer-note",
                formation_signal="task_confirmed",
                task_description=StructuredTaskDescription(
                    title="事故客户沟通初稿",
                    deliverable=(
                        "可直接执行和转发的完整处置包，包含影响证据、变更对照、"
                        "止损步骤、观察指标、客户口径"
                    ),
                    deadline="十点前",
                ),
                evidence_message_ids=[message.id],
                reason_codes=["authorized_decision", "existing_candidate_match"],
                confidence=0.94,
            )],
        )
        candidates = [{
            "id": "customer-note",
            "status": "pending",
            "event": {"task_description": {
                "title": "事故客户沟通初稿",
                "deliverable": "客户沟通初稿",
                "scope": ["客户沟通"],
            }},
        }]
        meta: dict = {}

        _repair_bundle_expansion_links(result, message, candidates, meta)

        event = result.task_events[0]
        self.assertEqual("new_intent", event.link_type)
        self.assertIsNone(event.link_id)
        self.assertEqual("create", event.event_type)
        self.assertEqual("可直接执行和转发的完整处置包", event.task_title)
        self.assertIn("cross_scope_bundle", event.reason_codes)
        self.assertIn(
            "bundle_expansion_to_new_intent:customer-note",
            meta["link_repairs"],
        )

    def test_enterprise_golive_bundle_is_detached_from_data_candidate(self) -> None:
        message = self.message(
            "周一 18 点前给我一个上线包，数据映射、SSO、KMS 和日志、"
            "安全白名单、UAT、切换和回滚都要能对上。"
        )
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="decision",
            task_events=[TaskEvent(
                event_type="update",
                operation="propose_update",
                affected_fields=["title", "objective", "deliverable", "scope"],
                link_type="candidate",
                link_id="data-validation",
                formation_signal="task_confirmed",
                task_description=StructuredTaskDescription(
                    title="客户数据映射验证与迁移结果核对",
                    objective="整合数据映射、SSO、安全、UAT 与切换回滚",
                    deliverable="周一 18 点前交付一个上线包",
                    scope=["数据映射", "SSO", "KMS 和日志", "安全白名单", "UAT", "切换回滚"],
                ),
                evidence_message_ids=[message.id],
                reason_codes=["authorized_decision", "existing_candidate_match"],
                confidence=0.9,
            )],
        )
        candidates = [{
            "id": "data-validation",
            "status": "pending",
            "event": {"task_description": {
                "title": "客户数据映射验证与迁移结果核对",
                "objective": "核对客户数据映射和迁移结果",
                "deliverable": "数据核对结果",
                "scope": ["数据映射", "UAT 抽样"],
            }},
        }]
        meta: dict = {}

        _repair_bundle_expansion_links(result, message, candidates, meta)

        event = result.task_events[0]
        self.assertEqual("new_intent", event.link_type)
        self.assertIsNone(event.link_id)
        self.assertEqual("create", event.event_type)
        self.assertNotEqual("客户数据映射验证与迁移结果核对", event.task_title)
        self.assertIn("上线包", event.task_title)
        self.assertIn("cross_scope_bundle", event.reason_codes)

    def test_confirmed_child_candidate_is_folded_into_existing_bundle_task(self) -> None:
        message = self.message(
            "就按刚才这些信息往下做，9:45 给客户更新，10 点把完整处置包给我。"
        )
        store = TaskStateStore()
        parent = _new_task_record("task-package", "事故处置包整合与交付")
        parent.update({
            "objective": "整合事故处置材料",
            "deliverable": "完整事故处置包",
            "scope": ["影响证据", "变更对照", "止损步骤", "观察指标", "客户口径"],
            "status": "active",
        })
        store.tasks[parent["id"]] = parent
        store.candidates.append({
            "id": "customer-comms",
            "status": "pending",
            "event": {"task_description": {
                "title": "客户沟通模板与受影响名单整理",
                "deliverable": "客户沟通模板",
                "scope": ["客户沟通"],
            }},
        })
        child = TaskEvent(
            event_type="update",
            operation="require_confirmation",
            affected_fields=["title", "deadline", "constraints"],
            link_type="candidate",
            link_id="customer-comms",
            formation_signal="task_confirmed",
            task_description=StructuredTaskDescription(
                title="客户沟通模板与受影响名单整理",
                deadline="2026-07-31T09:45:00+08:00",
                constraints=["客户口径需法务过审"],
            ),
            evidence_message_ids=[message.id],
            reason_codes=["authorized_decision", "existing_candidate_match"],
            confidence=0.94,
        )
        child.field_mutations.append(FieldMutation(
            field="constraints",
            operation="add",
            semantic_key="proceed_without_reopen",
            value="不再等待重复开会确认",
            evidence_message_ids=[message.id],
        ))
        parent_update = TaskEvent(
            event_type="update",
            operation="commit_update",
            affected_fields=["deadline"],
            link_type="task",
            link_id=parent["id"],
            task_description=StructuredTaskDescription(
                title=parent["title"],
                deadline="2026-07-31T10:00:00+08:00",
            ),
            evidence_message_ids=[message.id],
            reason_codes=["authorized_decision"],
            confidence=0.95,
        )
        result = IntentResult(
            is_task_related=True,
            task_events=[child, parent_update],
        )
        meta: dict = {}

        _reconcile_composite_task_policy(result, message, store, meta)

        self.assertEqual("task", child.link_type)
        self.assertEqual(parent["id"], child.link_id)
        self.assertEqual("commit_update", child.operation)
        self.assertEqual("none", child.formation_signal)
        self.assertNotIn("title", child.affected_fields)
        self.assertIn("child_bundle_merge", child.reason_codes)

    def test_three_domain_child_facet_is_folded_into_existing_bundle_task(self) -> None:
        message = self.message(
            "就按刚才这些信息往下做，10 点把完整处置包给我。"
        )
        store = TaskStateStore()
        parent = _new_task_record("task-package", "事故处置包整合与交付")
        parent.update({
            "objective": "整合事故处置材料",
            "deliverable": "完整事故处置包",
            "scope": ["影响证据", "变更对照", "止损步骤", "观察指标", "客户口径"],
            "status": "active",
        })
        store.tasks[parent["id"]] = parent
        store.candidates.append({
            "id": "customer-impact-change",
            "status": "pending",
            "event": {"task_description": {
                "title": "客户沟通、影响名单与变更确认",
                "deliverable": "客户沟通稿",
                "scope": ["客户沟通", "影响证据", "变更确认"],
            }},
        })
        child = TaskEvent(
            event_type="update",
            operation="require_confirmation",
            affected_fields=["title", "constraints"],
            link_type="candidate",
            link_id="customer-impact-change",
            formation_signal="task_confirmed",
            task_description=StructuredTaskDescription(
                title="客户沟通、影响名单与变更确认",
                constraints=["客户口径需法务过审"],
            ),
            evidence_message_ids=[message.id],
            reason_codes=["authorized_decision", "existing_candidate_match"],
            confidence=0.94,
        )
        parent_update = TaskEvent(
            event_type="update",
            operation="commit_update",
            affected_fields=["deadline"],
            link_type="task",
            link_id=parent["id"],
            task_description=StructuredTaskDescription(
                title=parent["title"],
                deadline="2026-07-31T10:00:00+08:00",
            ),
            evidence_message_ids=[message.id],
            reason_codes=["authorized_decision"],
            confidence=0.95,
        )
        result = IntentResult(
            is_task_related=True,
            task_events=[child, parent_update],
        )

        _reconcile_composite_task_policy(result, message, store, {})

        self.assertEqual("task", child.link_type)
        self.assertEqual(parent["id"], child.link_id)
        self.assertEqual("commit_update", child.operation)
        self.assertIn("child_bundle_merge", child.reason_codes)

    def test_final_commitment_prefers_composite_candidate_over_child_candidate(self) -> None:
        message = self.message(
            "就按刚才这些信息往下做，9:45 给客户一次更新，10 点把完整处置包给我；不要再开会对一遍。"
        )
        parent_evidence = [
            "m-alert",
            "m-change",
            "m-recovery",
            "m-comms",
            "m-customer",
            "m-legal",
        ]
        store = TaskStateStore()
        store.candidates.extend([
            {
                "id": "incident-package",
                "status": "pending",
                "event": {
                    "task_description": {
                        "title": "事故处置包整合",
                        "objective": "形成可执行和转发的事故处置包",
                        "deliverable": "完整处置包",
                        "scope": [
                            "影响证据",
                            "变更对照",
                            "止损步骤",
                            "观察指标",
                            "客户口径",
                        ],
                    },
                    "evidence_message_ids": parent_evidence,
                },
            },
            {
                "id": "customer-comms",
                "status": "pending",
                "event": {
                    "task_description": {
                        "title": "客户沟通口径包",
                        "objective": "先给客户一版已知影响，不必等根因",
                        "deliverable": "已知影响、临时建议和更新时间沟通稿",
                        "inputs": ["受影响客户名单"],
                        "constraints": ["客户口径需法务过目"],
                    },
                    "evidence_message_ids": ["m-customer", "m-legal"],
                },
            },
        ])
        parent = TaskEvent(
            event_type="update",
            operation="require_confirmation",
            affected_fields=["deadline", "deliverable"],
            link_type="candidate",
            link_id="incident-package",
            formation_signal="task_confirmed",
            task_description=StructuredTaskDescription(
                title="事故处置包整合",
                deliverable="完整处置包",
                deadline="2026-07-31T10:00:00+08:00",
            ),
            evidence_message_ids=[*parent_evidence, message.id],
            reason_codes=[
                "authorized_decision",
                "natural_execution_commitment",
            ],
            confidence=0.95,
        )
        child = TaskEvent(
            event_type="update",
            operation="require_confirmation",
            affected_fields=["deadline", "constraints"],
            link_type="candidate",
            link_id="customer-comms",
            formation_signal="task_confirmed",
            task_description=StructuredTaskDescription(
                title="客户沟通口径包",
                deadline="2026-07-31T09:45:00+08:00",
                constraints=["客户口径需法务过目"],
            ),
            evidence_message_ids=["m-customer", "m-legal", message.id],
            reason_codes=[
                "authorized_decision",
                "natural_execution_commitment",
            ],
            confidence=0.94,
        )
        child.field_mutations.append(FieldMutation(
            field="constraints",
            operation="add",
            semantic_key="proceed_without_reopen",
            value="不再等待重复开会确认",
            evidence_message_ids=[message.id],
        ))
        result = IntentResult(is_task_related=True, task_events=[child, parent])
        meta: dict = {}

        child_description = store.candidates[-1]["event"]["task_description"]
        child_description["dependencies"] = ["legal review"]
        child_description["risks"] = ["duplicate charge"]

        _reconcile_composite_task_policy(result, message, store, meta)

        self.assertEqual(1, len(result.task_events))
        selected = result.task_events[0]
        self.assertEqual("incident-package", selected.link_id)
        self.assertEqual("2026-07-31T10:00:00+08:00", selected.deadline)
        self.assertIn("受影响客户名单", selected.task_description.inputs)
        self.assertIn("客户口径需法务过目", selected.task_description.constraints)
        self.assertIn("cross_scope_bundle", selected.reason_codes)
        self.assertIn("dependency", selected.affected_fields)
        self.assertIn("risk", selected.affected_fields)
        self.assertIn("constraints", selected.affected_fields)
        self.assertTrue(any(
            mutation.value == "不再等待重复开会确认"
            for mutation in selected.field_mutations
        ))
        TaskEvent.model_validate(selected.model_dump())
        self.assertEqual(
            ["customer-comms"],
            meta["composite_task_arbitration"]["absorbed_candidate_ids"],
        )

    def test_composite_commitment_reuses_unique_goal_agent_envelope(self) -> None:
        message = self.message(
            "十点前我要一个能直接执行和转发的包：影响证据、变更对照、止损步骤、观察指标、客户口径。"
        )
        store = TaskStateStore()
        store.agent_tasks.append({
            "id": "agent-task-payment-goal",
            "source_goal_id": "goal-payment-incident",
            "status": "awaiting_dispatch_authorization",
            "title": "checkout-pay 成功率异常事故",
            "objective": "排查支付异常并完成止损",
            "deliverable": "事故排查结果",
            "evidence_message_ids": ["pay-005", "pay-013", "pay-016"],
            "evidence_context": [{
                "message_id": "pay-013",
                "text": (
                    "支付路由配置从 10% 放到 50%，需准备止损并观察成功率，"
                    "同步客户影响证据和沟通口径。"
                ),
            }],
        })
        event = TaskEvent(
            event_type="create",
            operation="commit_update",
            affected_fields=["deliverable"],
            link_type="new_intent",
            formation_signal="task_confirmed",
            task_description=StructuredTaskDescription(
                title="客户沟通临时版",
                objective="准备客户临时沟通材料",
                deliverable="客户沟通稿",
            ),
            evidence_message_ids=[message.id],
            reason_codes=[
                "authorized_decision",
                "natural_execution_commitment",
            ],
            confidence=0.95,
        )
        result = IntentResult(is_task_related=True, task_events=[event])
        meta: dict = {}

        _reconcile_composite_task_policy(result, message, store, meta)

        self.assertEqual(
            "agent-task-payment-goal",
            meta["preferred_agent_task_id"],
        )
        self.assertEqual(
            "checkout-pay 事故处置与客户同步包",
            event.task_title,
        )
        self.assertIn("影响证据", event.task_description.scope)
        self.assertIn("pay-013", event.evidence_message_ids)
        self.assertIn("cross_scope_bundle", event.reason_codes)
        TaskEvent.model_validate(event.model_dump())

    def test_explicit_incident_package_overwrites_narrow_customer_deliverable(self) -> None:
        message = self.message(
            "可以。十点前我要一个能直接执行和转发的包：影响证据、变更对照、"
            "止损步骤、观察指标、客户口径，没确认的地方就标没确认。"
        )
        event = TaskEvent(
            event_type="update",
            operation="propose_update",
            affected_fields=["deliverable", "scope"],
            link_type="candidate",
            link_id="candidate-payment",
            formation_signal="none",
            task_description=StructuredTaskDescription(
                title="checkout-pay 事故处置",
                deliverable="客户沟通一版",
                scope=["客户口径"],
            ),
            evidence_message_ids=[message.id],
            reason_codes=["existing_candidate_match"],
            confidence=0.96,
        )
        result = IntentResult(is_task_related=True, task_events=[event])
        meta: dict = {}

        _reconcile_composite_task_policy(
            result, message, TaskStateStore(), meta
        )

        self.assertEqual(
            "checkout-pay 事故处置与客户同步包",
            event.task_title,
        )
        self.assertEqual(
            "事故处置与客户同步包",
            event.task_description.deliverable,
        )
        self.assertIn("影响证据", event.task_description.scope)
        self.assertIn("止损步骤", event.task_description.scope)
        self.assertIn("explicit_task_request", event.reason_codes)
        self.assertIn("explicit_deliverable", event.reason_codes)
        round_tripped = TaskEvent.model_validate(event.model_dump())
        self.assertIn("cross_scope_bundle", round_tripped.reason_codes)

    def test_explicit_incident_package_replaces_narrow_chinese_action_title(self) -> None:
        message = self.message(
            "十点前给我一个完整包：影响证据、变更对照、止损步骤、"
            "观察指标、客户口径。"
        )
        event = TaskEvent(
            event_type="update",
            operation="propose_update",
            affected_fields=["deliverable"],
            link_type="candidate",
            link_id="candidate-payment",
            task_description=StructuredTaskDescription(
                title="支付路由回滚至10%并观察补单队列",
                deliverable="完整事故处置包",
            ),
            evidence_message_ids=[message.id],
            reason_codes=["existing_candidate_match"],
            confidence=0.9,
        )
        result = IntentResult(is_task_related=True, task_events=[event])

        _reconcile_composite_task_policy(
            result,
            message,
            TaskStateStore(),
            {},
        )

        self.assertEqual("事故处置与客户同步包", event.task_title)

    def test_customer_update_time_is_a_composite_task_milestone(self) -> None:
        message = self.message(
            "口径我先起了，名单还是没人给。大客户群里已经第二次追问，"
            "下次更新时间我先写 9:45？"
        )
        store = TaskStateStore()
        task = _new_task_record("task-payment", "checkout-pay 成功率下跌事故")
        task.update({
            "objective": "排查支付事故并完成止损",
            "deliverable": "完整事故处置包",
            "deadline": "2026-07-13T10:00:00+08:00",
            "scope": ["影响证据", "变更对照", "止损步骤", "客户口径"],
        })
        store.tasks[task["id"]] = task
        event = TaskEvent(
            event_type="update",
            operation="propose_update",
            affected_fields=["deadline"],
            link_type="task",
            link_id=task["id"],
            task_description=StructuredTaskDescription(
                title=task["title"],
                deadline="2026-07-13T09:45:00+08:00",
            ),
            evidence_message_ids=[message.id],
            reason_codes=["explicit_deadline"],
            confidence=0.9,
        )
        result = IntentResult(is_task_related=True, task_events=[event])
        meta: dict = {}

        _repair_composite_task_milestone_deadlines(result, message, store, meta)

        self.assertIsNone(event.task_description.deadline)
        self.assertNotIn("deadline", event.affected_fields)
        self.assertIn("scope", event.affected_fields)
        self.assertTrue(any("9:45" in item for item in event.task_description.scope))
        self.assertEqual(
            "milestone.customer_update",
            event.field_mutations[0].semantic_key,
        )
        self.assertIn(
            "customer_update_deadline_demoted_to_milestone",
            meta["composite_milestone_deadline_repairs"],
        )

    def test_input_handoff_clock_does_not_replace_task_deadline(self) -> None:
        message = ChatMessage(
            id="m-input-handoff",
            groupId="engine-policy-test",
            author="Dev-柏",
            text="灰度环境我 11 点前给楚，权益补偿队列是唯一需要盯的风险。",
            timestamp="2026-07-16T09:00:00+08:00",
        )
        store = TaskStateStore()
        store.candidates = [{
            "id": "candidate-smoke",
            "status": "pending",
            "event": {"task_description": {
                "title": "smoke 事故处置与客户同步包",
                "deliverable": "smoke 验收报告",
                "deadline": "今天",
            }},
        }]
        event = TaskEvent(
            event_type="update",
            operation="propose_update",
            affected_fields=["inputs", "deadline", "risk"],
            link_type="candidate",
            link_id="candidate-smoke",
            task_description=StructuredTaskDescription(
                title="smoke 事故处置与客户同步包",
                deadline="2026-07-16T11:00:00+08:00",
                inputs=["灰度环境"],
                risks=["权益补偿队列"],
            ),
            evidence_message_ids=[message.id],
            reason_codes=["explicit_deadline", "existing_candidate_match"],
            confidence=0.9,
        )
        result = IntentResult(is_task_related=True, task_events=[event])
        meta: dict = {}

        _repair_composite_task_milestone_deadlines(result, message, store, meta)

        self.assertIsNone(event.task_description.deadline)
        self.assertNotIn("deadline", event.affected_fields)
        self.assertIn("scope", event.affected_fields)
        self.assertTrue(any("灰度环境" in item for item in event.task_description.scope))
        self.assertEqual("milestone.input_handoff", event.field_mutations[-1].semantic_key)
        self.assertIn(
            "input_handoff_deadline_demoted_to_milestone",
            meta["composite_milestone_deadline_repairs"],
        )

    def test_input_handoff_repair_runs_after_continuation_link_recovery(self) -> None:
        message = ChatMessage(
            id="m-late-linked-handoff",
            groupId="engine-policy-test",
            author="Dev-柏",
            text="灰度环境我 11 点前给楚，权益补偿队列是唯一需要盯的风险。",
            timestamp="2026-07-16T09:00:00+08:00",
        )
        store = TaskStateStore()
        store.candidates = [{
            "id": "candidate-smoke",
            "status": "pending",
            "event": {"task_description": {
                "title": "smoke 事故处置与客户同步包",
                "deliverable": "smoke 验收报告",
                "deadline": "今天",
            }},
        }]
        event = TaskEvent(
            event_type="update",
            operation="propose_update",
            affected_fields=["deadline", "risk"],
            link_type="new_intent",
            task_description=StructuredTaskDescription(
                title="未命名任务",
                deadline="2026-07-16T11:00:00+08:00",
                risks=["权益补偿队列"],
            ),
            evidence_message_ids=[message.id],
            reason_codes=["explicit_deadline"],
            confidence=0.85,
        )
        result = IntentResult(
            is_task_related=True,
            task_events=[event],
            context_links=[ContextLink(
                link_type="candidate",
                link_id="candidate-smoke",
                task_title="smoke 事故处置与客户同步包",
                relation="references",
                confidence=0.9,
            )],
        )
        meta: dict = {}

        _repair_composite_task_milestone_deadlines(result, message, store, meta)
        self.assertEqual("new_intent", event.link_type)
        self.assertIsNotNone(event.task_description.deadline)

        # Simulate the identity stage binding the previously anonymous event.
        event.link_type = "candidate"
        event.link_id = "candidate-smoke"
        _repair_composite_task_milestone_deadlines(result, message, store, meta)

        self.assertEqual("candidate", event.link_type)
        self.assertEqual("candidate-smoke", event.link_id)
        self.assertIsNone(event.task_description.deadline)
        self.assertNotIn("deadline", event.affected_fields)

    def test_complete_package_clock_wins_over_customer_update_clock(self) -> None:
        message = self.message(
            "就按这个来，9:45 给客户一次更新，10 点把完整处置包给值班负责人。"
        )
        store = TaskStateStore()
        task = _new_task_record("task-payment", "checkout-pay 成功率下跌事故")
        task.update({
            "objective": "排查支付事故并完成止损",
            "deliverable": "完整事故处置包",
            "deadline": "2026-07-13T10:00:00+08:00",
            "scope": ["影响证据", "变更对照", "止损步骤", "客户口径"],
        })
        store.tasks[task["id"]] = task
        event = TaskEvent(
            event_type="update",
            operation="commit_update",
            affected_fields=["scope"],
            link_type="task",
            link_id=task["id"],
            task_description=StructuredTaskDescription(
                title=task["title"],
                scope=[
                    "9:45 给客户一次更新",
                    "10 点把完整处置包给值班负责人",
                ],
            ),
            evidence_message_ids=[message.id],
            reason_codes=["authorized_decision", "explicit_deadline"],
            confidence=0.95,
        )
        result = IntentResult(is_task_related=True, task_events=[event])
        meta: dict = {}

        _repair_composite_task_milestone_deadlines(result, message, store, meta)

        self.assertEqual(
            "2026-07-13T10:00:00+08:00",
            event.task_description.deadline,
        )
        self.assertIn("deadline", event.affected_fields)
        self.assertIn(
            "package_deadline_selected:10:00",
            meta["composite_milestone_deadline_repairs"],
        )

    def test_authoritative_collection_reuses_recent_operational_track(self) -> None:
        message = ChatMessage(
            id="m-collect",
            groupId="engine-policy-test",
            author="发布负责人",
            authorId="release-lead",
            text="今晚十点前把风险客户、灰度指标、回滚条件收成一份。",
            timestamp="2026-08-12T18:07:00+08:00",
        )
        store = TaskStateStore()
        store.group_members = [
            {
                "id": "release-lead",
                "name": "发布负责人",
                "actor_type": "human",
                "decision_authority": True,
            },
        ]
        store.messages = [
            {
                "id": "m-risk",
                "groupId": message.group_id,
                "author": "测试",
                "text": "安卓登录偶发失败，先保留灰度继续观察。",
                "timestamp": "2026-08-12T18:03:00+08:00",
            },
        ]
        store.candidates = [{
            "id": "candidate-release",
            "status": "pending",
            "track_state": "pending_new_intent",
            "updated_at": "2026-08-12T18:03:00+08:00",
            "message_id": "m-risk",
            "event": {
                "task_description": {
                    "title": "灰度发布风险观察",
                    "objective": "核定登录失败风险并决定是否继续发布",
                    "deliverable": "灰度风险结论",
                    "scope": ["灰度指标", "回滚条件"],
                },
                "evidence_message_ids": ["m-risk"],
            },
        }]
        event = TaskEvent(
            event_type="create",
            operation="propose_update",
            affected_fields=["title", "deliverable", "deadline", "scope"],
            link_type="new_intent",
            task_description=StructuredTaskDescription(
                title="发布决策汇总",
                deliverable="风险客户、灰度指标、回滚条件汇总",
                deadline="2026-08-12T22:00:00+08:00",
                scope=["风险客户", "灰度指标", "回滚条件"],
            ),
            evidence_message_ids=[message.id],
            reason_codes=["explicit_task_request", "explicit_deadline"],
            confidence=0.92,
        )
        result = IntentResult(is_task_related=True, task_events=[event])
        meta: dict = {}

        _repair_authoritative_bundle_continuity(
            result, message, store, meta
        )

        self.assertEqual("candidate", event.link_type)
        self.assertEqual("candidate-release", event.link_id)
        self.assertEqual("发布风险决策材料", event.task_description.title)
        self.assertEqual("task_confirmed", event.formation_signal)
        self.assertIn("m-risk", event.evidence_message_ids)

    def test_authoritative_collection_does_not_absorb_calendar_sibling(self) -> None:
        message = ChatMessage(
            id="m-collect",
            groupId="engine-policy-test",
            author="负责人",
            authorId="owner",
            text="今天五点前把客户风险和回滚条件汇总成一份。",
            timestamp="2026-08-12T14:00:00+08:00",
        )
        store = TaskStateStore()
        store.group_members = [{
            "id": "owner", "name": "负责人", "actor_type": "human",
            "decision_authority": True,
        }]
        store.candidates = [
            {
                "id": "candidate-risk",
                "status": "pending",
                "track_state": "pending_new_intent",
                "updated_at": "2026-08-12T13:00:00+08:00",
                "message_id": "m-risk",
                "event": {
                    "task_description": {
                        "title": "客户风险复盘",
                        "deliverable": "客户风险和回滚结论",
                    },
                    "evidence_message_ids": ["m-risk"],
                },
            },
            {
                "id": "candidate-calendar",
                "status": "pending",
                "track_state": "pending_new_intent",
                "updated_at": "2026-08-12T13:30:00+08:00",
                "message_id": "m-calendar",
                "event": {
                    "task_description": {
                        "title": "调整复盘会议",
                        "deliverable": "更新会议日程",
                    },
                    "evidence_message_ids": ["m-calendar"],
                },
            },
        ]
        event = TaskEvent(
            event_type="create",
            operation="propose_update",
            affected_fields=["title", "deliverable"],
            link_type="new_intent",
            task_description=StructuredTaskDescription(
                title="风险汇总",
                deliverable="客户风险和回滚条件汇总",
            ),
            evidence_message_ids=[message.id],
            reason_codes=["explicit_task_request"],
            confidence=0.9,
        )
        result = IntentResult(is_task_related=True, task_events=[event])

        _repair_authoritative_bundle_continuity(
            result, message, store, {}
        )

        self.assertEqual("candidate-risk", event.link_id)
        self.assertNotIn("m-calendar", event.evidence_message_ids)

    def test_authoritative_content_collection_reuses_evidence_linked_track(self) -> None:
        message = ChatMessage(
            id="psc-final",
            groupId="engine-policy-test",
            author="市场负责人",
            authorId="marketing-lead",
            text=(
                "下周二下午四点前把三场的来源、洞察、软文和销售版都收齐，"
                "合规过了再外发，直接按这个推进。"
            ),
            timestamp="2026-08-12T14:00:00+08:00",
        )
        store = TaskStateStore()
        store.group_members = [{
            "id": "marketing-lead",
            "name": "市场负责人",
            "actor_type": "human",
            "decision_authority": True,
        }]
        store.candidates = [{
            "id": "candidate-content",
            "status": "pending",
            "track_state": "pending_new_intent",
            "updated_at": "2026-08-12T13:30:00+08:00",
            "message_id": "psc-previous",
            "event": {
                "task_description": {
                    "title": "行业动态持续跟踪与内容转化",
                    "objective": "跟踪三场峰会并形成行业洞察",
                    "deliverable": "每场一篇文章和一页销售要点版",
                },
                "evidence_message_ids": ["psc-002", "psc-005", "psc-011"],
            },
        }]
        event = TaskEvent(
            event_type="create",
            operation="propose_update",
            affected_fields=["deliverable", "deadline", "acceptance_criteria"],
            link_type="new_intent",
            task_description=StructuredTaskDescription(
                title="科技峰会洞察内容包",
                deliverable="三场的来源、洞察、软文和销售版",
                deadline="2026-08-18T16:00:00+08:00",
                acceptance_criteria=["合规通过后再外发"],
            ),
            evidence_message_ids=[
                message.id,
                "psc-002",
                "psc-005",
                "psc-011",
            ],
            reason_codes=["explicit_task_request", "authorized_decision"],
            confidence=0.92,
        )
        result = IntentResult(is_task_related=True, task_events=[event])

        _repair_authoritative_bundle_continuity(result, message, store, {})

        self.assertEqual("candidate", event.link_type)
        self.assertEqual("candidate-content", event.link_id)
        self.assertEqual("task_confirmed", event.formation_signal)

    def test_material_active_incident_restores_silent_task_track(self) -> None:
        message = self.message(
            "结账接口 500 突增，多个客户支付失败，按 P0 处理。"
        )
        result = IntentResult()
        meta: dict = {}

        _restore_material_incident_track(result, message, meta)

        self.assertTrue(result.is_task_related)
        self.assertEqual("raise_risk", result.message_role_in_task)
        self.assertEqual(1, len(result.task_events))
        self.assertEqual("block", result.task_events[0].event_type)
        self.assertEqual("new_intent", result.task_events[0].link_type)
        self.assertIn("material_incident_track_restored", meta["semantic_normalizations"])

    def test_resolved_incident_does_not_restore_active_task_track(self) -> None:
        message = self.message(
            "结账接口 500 已恢复，多个客户刚才受影响，现在补复盘。"
        )
        result = IntentResult()

        _restore_material_incident_track(result, message, {})

        self.assertFalse(result.task_events)

    def test_explicit_dependency_requirement_restores_silent_work_track(self) -> None:
        message = self.message("合作方 API v2 迁移需要生产白名单。")
        result = IntentResult()
        meta: dict = {}

        _restore_explicit_dependency_work_track(result, message, meta)

        self.assertTrue(result.is_task_related)
        self.assertEqual("new_intent", result.task_events[0].link_type)
        self.assertEqual("合作方 API v2 迁移", result.task_events[0].task_title)
        self.assertEqual(
            ["生产安全组白名单"],
            result.task_events[0].task_description.dependencies,
        )
        self.assertEqual("silence", result.gm_agent_decision.action)

    def test_exact_context_link_projects_omitted_blocker_event(self) -> None:
        message = self.message("生产安全组白名单还没放行，联调卡在这里。")
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="raise_risk",
            context_links=[ContextLink(
                link_type="candidate",
                link_id="candidate-payment-recovery",
                task_title="支付异常恢复",
                relation="impacts",
                confidence=0.96,
            )],
        )
        meta: dict = {}

        _restore_context_linked_blocker_event(result, message, meta)

        self.assertEqual(1, len(result.task_events))
        event = result.task_events[0]
        self.assertEqual("candidate-payment-recovery", event.link_id)
        self.assertEqual("block", event.event_type)
        self.assertIn("risk_or_blocker", event.reason_codes)

    def test_context_linked_resolution_withdraws_resolved_dependency(self) -> None:
        message = self.message(
            "CHG-8821 已批，生产白名单现在生效，刚才那个卡点解了。"
        )
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="report_progress",
            context_links=[ContextLink(
                link_type="candidate",
                link_id="candidate-cutover",
                task_title="数仓只读副本切换",
                relation="references",
                confidence=0.96,
            )],
            gm_agent_decision=GmAgentDecision(
                action="silence",
                reason_codes=["authorized_decision", "risk_or_blocker"],
                confidence=0.93,
            ),
        )
        meta: dict = {}

        _restore_context_linked_resolution_event(result, message, meta)

        self.assertEqual("approval", result.message_role_in_task)
        self.assertEqual(1, len(result.task_events))
        event = result.task_events[0]
        self.assertEqual("candidate-cutover", event.link_id)
        self.assertEqual([], event.task_description.dependencies)
        self.assertEqual("dependencies", event.field_mutations[0].field)
        self.assertEqual("remove", event.field_mutations[0].operation)
        self.assertEqual(
            "production_security_allowlist",
            event.field_mutations[0].semantic_key,
        )
        self.assertIn(
            "context_linked_blocker_resolution_projected_to_task_event",
            meta["semantic_normalizations"],
        )

    def test_context_linked_production_change_ticket_is_projected(self) -> None:
        message = self.message(
            "还没，那是测试环境的。生产单号 CHG-8821，我刚补上。"
        )
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="report_progress",
            context_links=[ContextLink(
                link_type="candidate",
                link_id="candidate-cutover",
                task_title="数仓只读副本切换",
                relation="references",
                confidence=0.9,
            )],
        )
        meta: dict = {}

        _restore_context_linked_change_ticket_update(result, message, meta)

        self.assertEqual("update_task", result.message_role_in_task)
        self.assertEqual(1, len(result.task_events))
        event = result.task_events[0]
        self.assertEqual("candidate-cutover", event.link_id)
        self.assertEqual(
            ["生产变更单号 CHG-8821 已补齐"],
            event.task_description.constraints,
        )
        self.assertEqual("production_change_ticket", event.field_mutations[0].semantic_key)

    def test_new_intent_continuation_reuses_unique_semantic_track(self) -> None:
        store = TaskStateStore()
        store.candidates.extend([
            {
                "id": "candidate-weekly-brief",
                "status": "pending",
                "event": {"task_description": {
                    "title": "产品周报",
                    "objective": "整理产品周报并发给团队",
                    "deliverable": "产品周报",
                }},
            },
            {
                "id": "candidate-calendar",
                "status": "pending",
                "event": {"task_description": {
                    "title": "调整复盘会议",
                    "deliverable": "新会议日程",
                }},
            },
        ])
        message = self.message("就按这个口径，明天上午把产品周报发给我。")
        event = TaskEvent(
            event_type="create",
            operation="require_confirmation",
            affected_fields=["title", "deliverable", "deadline"],
            link_type="new_intent",
            formation_signal="task_confirmed",
            task_description=StructuredTaskDescription(
                title="产品周报交付",
                deliverable="产品周报",
                deadline="明天上午",
            ),
            evidence_message_ids=[message.id],
            confidence=0.93,
        )
        result = IntentResult(is_task_related=True, task_events=[event])

        _repair_new_intent_continuation_links(result, message, store, {})

        self.assertEqual("candidate", event.link_type)
        self.assertEqual("candidate-weekly-brief", event.link_id)
        self.assertEqual("产品周报", event.task_title)

    def test_explicit_independent_identity_cannot_be_reversed_by_continuation(self) -> None:
        store = TaskStateStore()
        store.candidates.append({
            "id": "candidate-activation-funnel",
            "status": "pending",
            "event": {"task_description": {
                "title": "新用户激活漏斗分析",
                "deliverable": "新用户激活漏斗",
                "deadline": "周四中午前",
            }},
        })
        message = self.message(
            "我也要一份付费转化漏斗，周五下班前，按支付方式切。"
        )
        event = TaskEvent(
            event_type="create",
            operation="propose_update",
            affected_fields=["title", "deliverable", "deadline"],
            link_type="new_intent",
            formation_signal="task_proposed",
            task_description=StructuredTaskDescription(
                title="付费转化漏斗分析",
                deliverable="付费转化漏斗",
                deadline="周五下班前",
            ),
            reason_codes=["explicit_task_request"],
            evidence_message_ids=[message.id],
            confidence=0.95,
        )
        result = IntentResult(is_task_related=True, task_events=[event])

        _repair_new_intent_continuation_links(
            result,
            message,
            store,
            {"work_identity_resolution": [{
                "event_index": 0,
                "outcome": "preserved_explicit_new_work",
            }]},
        )

        self.assertEqual("new_intent", event.link_type)
        self.assertIsNone(event.link_id)
        self.assertEqual("付费转化漏斗分析", event.task_title)

    def test_natural_commitment_distinguishes_spec_from_delivery_authority(self) -> None:
        self.assertFalse(_natural_commitment_authorizes_autonomous_dispatch(
            "先做个内部试点，能用再继续扩。"
        ))
        self.assertTrue(_natural_commitment_authorizes_autonomous_dispatch(
            "就按这个口径，明天中午前给我可用结论。"
        ))
        self.assertFalse(_natural_commitment_authorizes_autonomous_dispatch(
            "明天下午前给产品和市场一份调研结论，开会时用。"
        ))
        self.assertFalse(_natural_commitment_authorizes_autonomous_dispatch(
            "口径就按这些，明天中午前给产品和市场，会议直接用。"
        ))
        self.assertTrue(_natural_commitment_authorizes_autonomous_dispatch(
            "好，今天 18 点前把脱敏证据、复现结果和恢复方案收成一份，"
            "按刚才这个边界开始查。"
        ))
        self.assertTrue(_natural_commitment_authorizes_autonomous_dispatch(
            "这些都收一下，明天下午前给我一个能照着走的包，不用我再挨个点名。"
        ))
        self.assertTrue(_natural_commitment_authorizes_autonomous_dispatch(
            "就这样推进：材料分头补，下周三前收成一版。"
        ))
        self.assertTrue(_natural_commitment_authorizes_autonomous_dispatch(
            "材料分头补但别散着交，下周三 18 点前统一收成一版。"
        ))

    def test_scope_convergence_and_explicit_start_remain_distinguishable(self) -> None:
        self.assertTrue(has_explicit_execution_start_signal(
            "口径就按这些，明天中午前给产品和市场，会议直接用。"
        ))
        self.assertTrue(has_explicit_execution_start_signal(
            "按刚才这个边界开始查，今天 18 点前把恢复方案收成一份。"
        ))

    def test_known_human_can_use_low_risk_schedule_self_service(self) -> None:
        message = ChatMessage(
            id="schedule-self-service",
            groupId="engine-policy-test",
            author="销售-老潘",
            text="顺手把周五四点销售复盘挪到下周一十点半吧，人不变。",
            timestamp="2026-08-14T10:00:00Z",
        )
        result = IntentResult(
            is_task_related=True,
            task_events=[TaskEvent(
                event_type="create",
                operation="propose_update",
                affected_fields=["title", "deadline"],
                link_type="new_intent",
                work_relation="independent_work",
                task_kind="calendar_change",
                task_description=StructuredTaskDescription(
                    constraints=["target slot changed; participants unchanged"],
                    acceptance_criteria=["old invite invalidated and replacement sent"],
                    title="销售复盘会议改期",
                    deadline="下周一十点半",
                ),
                evidence_message_ids=[message.id],
                confidence=0.9,
            )],
        )

        self.assertTrue(_is_low_risk_self_service_schedule_request(
            result,
            message,
            [{"name": "销售-老潘", "role": "sales"}],
        ))
        _normalize_agent_task_action(
            result,
            {"matched_signals": []},
            message,
            {},
            group_members=[
                {
                    "name": "销售-老潘",
                    "role": "sales",
                    "actor_type": "human",
                },
                {
                    "name": "日程助手",
                    "actor_type": "agent",
                },
            ],
        )
        # The deterministic policy may annotate the request, but every reason
        # code must remain inside the public TaskEvent schema contract.
        IntentResult.model_validate(result.model_dump())
        self.assertNotIn(
            "self_service_schedule",
            result.task_events[0].reason_codes,
        )
        self.assertEqual("create_agent_task", result.gm_agent_decision.action)
        self.assertEqual("dispatch_agent", result.gm_agent_decision.external_action)

    def test_missing_candidate_id_on_first_commitment_recovers_new_intent(self) -> None:
        message = ChatMessage(
            id="missing-link-1",
            groupId="engine-policy-test",
            author="数据-小莫",
            text="今晚十点我切只读副本，老钱帮我盯下监控。",
            timestamp="2026-08-14T10:00:00Z",
        )
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="report_progress",
            task_events=[TaskEvent(
                event_type="update",
                operation="propose_update",
                affected_fields=["constraints", "deadline"],
                link_type="candidate",
                link_id=None,
                task_description=StructuredTaskDescription(
                    title="未命名任务",
                    constraints=["旧连接先别删"],
                ),
                evidence_message_ids=[message.id],
                reason_codes=["explicit_deadline", "explicit_execution_plan"],
                confidence=0.85,
            )],
        )
        meta: dict = {}

        _repair_missing_task_event_links(
            result,
            message,
            TaskStateStore(),
            meta,
        )

        event = result.task_events[0]
        self.assertEqual("new_intent", event.link_type)
        self.assertEqual("create", event.event_type)
        self.assertEqual("task_proposed", event.formation_signal)
        self.assertEqual("切换只读副本并监控", event.task_description.title)
        self.assertIn("explicit_task_request", event.reason_codes)

    def test_self_committed_author_is_recovered_as_task_owner(self) -> None:
        message = ChatMessage(
            id="self-owner-1",
            groupId="engine-policy-test",
            author="数据-小莫",
            text="今晚十点我切只读副本，老钱帮我盯下监控。",
            timestamp="2026-08-14T10:00:00Z",
        )
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="new_task",
            task_events=[TaskEvent(
                event_type="create",
                operation="propose_update",
                affected_fields=["title", "execution_steps"],
                link_type="new_intent",
                task_description=StructuredTaskDescription(
                    title="切换只读副本",
                    execution_steps=["今晚十点切换只读副本"],
                ),
                evidence_message_ids=[message.id],
                confidence=0.9,
            )],
        )

        _normalize_task_event_semantics(result, message, {}, [])

        event = result.task_events[0]
        self.assertEqual("数据-小莫", event.task_description.owner)
        self.assertIn("owner", event.affected_fields)
        self.assertIn("explicit_owner", event.reason_codes)
        self.assertIn("self_commitment", event.reason_codes)

    def test_persistent_blocker_obligation_normalizes_and_persists_topic(self) -> None:
        store = TaskStateStore(candidates=[{
            "id": "candidate-cutover",
            "work_intent_id": "work_intent-cutover",
            "status": "pending",
            "event": {"task_description": {"title": "只读副本切换"}},
        }])
        message = self.message("现在还动不了，新副本安全组没放行，连不上。")
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="raise_risk",
            task_events=[TaskEvent(
                event_type="block",
                operation="propose_update",
                affected_fields=["risk", "status"],
                link_type="candidate",
                link_id="candidate-cutover",
                task_description=StructuredTaskDescription(
                    title="只读副本切换",
                    risks=["新副本无法连接"],
                ),
                reason_codes=["risk_or_blocker", "existing_candidate_match"],
                evidence_message_ids=[message.id],
                confidence=0.95,
            )],
            gm_agent_decision=GmAgentDecision(
                action="risk_reminder",
                target_scope="group",
                message_draft="新副本安全组未放行，请尽快处理。",
                reason_codes=["risk_or_blocker"],
                confidence=0.9,
            ),
        )
        meta: dict = {}

        _reconcile_persistent_intervention_obligations(
            result,
            message,
            store,
            meta,
        )

        self.assertEqual(1, len(store.intervention_obligations))
        obligation = store.intervention_obligations[0]
        self.assertEqual("open", obligation["status"])
        self.assertEqual("work_intent-cutover", obligation["work_intent_id"])
        self.assertEqual(message.id, obligation["last_emitted_message_id"])
        self.assertIn("生产安全组白名单", result.gm_agent_decision.message_draft)
        restored = TaskStateStore()
        restored.restore(store.snapshot())
        self.assertEqual(obligation["id"], restored.intervention_obligations[0]["id"])

    def test_native_exact_ref_material_risk_without_delta_opens_obligation(self) -> None:
        store = TaskStateStore(candidates=[{
            "id": "candidate-allowlist",
            "work_intent_id": "work-intent-allowlist",
            "status": "pending",
            "event": {"task_description": {"title": "生产白名单申请"}},
        }])
        message = self.message("白名单还没批准，当前无法连接。")
        result = IntentResult(
            is_task_related=True,
            canonical_task_deltas=[],
            canonical_collaboration_signal={
                "kind": "material_risk",
                "work_ref_type": "candidate",
                "work_ref_id": "candidate-allowlist",
                "blocking_fields": ["dependency"],
                "evidence_message_ids": [message.id],
                "reason_codes": ["current_work_blocked"],
            },
            context_links=[ContextLink(
                link_type="candidate",
                link_id="candidate-allowlist",
                task_title="生产白名单申请",
            )],
            gm_agent_decision=GmAgentDecision(action="silence"),
        )
        meta = {
            "task_delta_contract": {
                "source": "native_v3",
                "deltas": [],
                "collaboration_signal": result.canonical_collaboration_signal,
            }
        }

        _reconcile_persistent_intervention_obligations(
            result,
            message,
            store,
            meta,
        )
        _enforce_intervention_obligation_policy(
            result,
            message,
            meta,
            state_store=store,
        )

        self.assertEqual("risk_reminder", result.gm_agent_decision.action)
        self.assertEqual("allow", meta["intervention_policy"]["verdict"])
        self.assertEqual("work-intent-allowlist", meta["intervention_obligation"]["workIntentId"])

    def test_native_constraint_does_not_open_persistent_blocker_obligation(self) -> None:
        store = TaskStateStore(candidates=[{
            "id": "candidate-pilot",
            "work_intent_id": "work-intent-pilot",
            "status": "pending",
            "event": {"task_description": {"title": "AI 客服摘要试点"}},
        }])
        message = self.message(
            "试点只能放合成数据或不可逆匿名化样本，真实工单不能直接喂。"
        )
        result = IntentResult(
            is_task_related=True,
            task_events=[TaskEvent(
                event_type="block",
                operation="propose_update",
                affected_fields=["constraints"],
                link_type="candidate",
                link_id="candidate-pilot",
                task_description=StructuredTaskDescription(
                    title="AI 客服摘要试点",
                    constraints=["真实工单不得直接使用"],
                ),
                reason_codes=["risk_or_blocker"],
                evidence_message_ids=[message.id],
                confidence=0.9,
            )],
            gm_agent_decision=GmAgentDecision(action="silence"),
        )
        meta = {
            "task_delta_contract": {
                "source": "native_v3",
                "deltas": [{"event_type": "update"}],
                "collaboration_signal": {"kind": "none"},
            }
        }

        _reconcile_persistent_intervention_obligations(
            result,
            message,
            store,
            meta,
        )

        self.assertEqual([], store.intervention_obligations)
        self.assertEqual(
            "native_constraint_without_active_blocker",
            meta["intervention_obligation_suppressed"],
        )

    def test_native_risk_fact_with_active_obstruction_opens_obligation(self) -> None:
        store = TaskStateStore(candidates=[{
            "id": "candidate-security",
            "work_intent_id": "work-intent-security",
            "status": "pending",
            "event": {"task_description": {"title": "生产依赖漏洞修复清单"}},
        }])
        message = self.message("生产依赖漏洞修复清单卡在生产白名单未开通。")
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="raise_risk",
            task_events=[TaskEvent(
                event_type="update",
                operation="propose_update",
                affected_fields=["risk"],
                link_type="candidate",
                link_id="candidate-security",
                task_description=StructuredTaskDescription(
                    risks=["生产白名单未开通，阻塞漏洞修复清单执行"],
                ),
                reason_codes=["explicit_risk", "existing_candidate_match"],
                evidence_message_ids=[message.id],
                confidence=0.9,
            )],
            gm_agent_decision=GmAgentDecision(action="silence"),
        )
        meta = {
            "task_delta_contract": {
                "source": "native_v3",
                "deltas": [{
                    "event_type": "update",
                    "field_ops": [{"field": "risk"}],
                }],
                "collaboration_signal": {"kind": "none"},
            }
        }

        _reconcile_persistent_intervention_obligations(
            result,
            message,
            store,
            meta,
        )
        _enforce_intervention_obligation_policy(
            result,
            message,
            meta,
            state_store=store,
        )

        self.assertEqual("risk_reminder", result.gm_agent_decision.action)
        self.assertEqual(1, len(store.intervention_obligations))
        self.assertEqual("open", store.intervention_obligations[0]["status"])
        self.assertEqual(
            "persistent_blocker_obligation_reminder",
            meta["decision_override"],
        )

    def test_native_acceptance_requirement_does_not_create_blocker_reminder(self) -> None:
        message = self.message(
            "我需要架构、数据流和审计清单，每个阻塞项都得带证据和关闭条件。"
        )
        result = IntentResult(
            is_task_related=True,
            task_events=[TaskEvent(
                event_type="update",
                operation="propose_update",
                affected_fields=["acceptance_criteria"],
                link_type="candidate",
                link_id="candidate-pilot",
                task_description=StructuredTaskDescription(
                    acceptance_criteria=["每个阻塞项带证据和关闭条件"],
                ),
                evidence_message_ids=[message.id],
                confidence=0.9,
            )],
            gm_agent_decision=GmAgentDecision(action="silence"),
        )
        meta = {
            "task_delta_contract": {
                "source": "native_v3",
                "deltas": [{"event_type": "update"}],
                "collaboration_signal": {"kind": "none"},
            }
        }

        _enforce_collaboration_action(
            result,
            message,
            [],
            meta,
        )

        self.assertEqual("silence", result.gm_agent_decision.action)
        self.assertEqual(
            "native_constraint_without_active_blocker",
            meta["collaboration_policy_suppressed"],
        )

    def test_persistent_blocker_obligation_suppresses_duplicate_and_resolves(self) -> None:
        store = TaskStateStore(candidates=[{
            "id": "candidate-cutover",
            "work_intent_id": "work_intent-cutover",
            "status": "pending",
            "event": {"task_description": {"title": "只读副本切换"}},
        }])

        def blocker_result(message_id: str) -> IntentResult:
            return IntentResult(
                is_task_related=True,
                message_role_in_task="raise_risk",
                task_events=[TaskEvent(
                    event_type="block",
                    operation="propose_update",
                    affected_fields=["risk", "status"],
                    link_type="candidate",
                    link_id="candidate-cutover",
                    task_description=StructuredTaskDescription(
                        title="只读副本切换",
                        risks=["新副本无法连接"],
                    ),
                    reason_codes=["risk_or_blocker"],
                    evidence_message_ids=[message_id],
                    confidence=0.95,
                )],
                gm_agent_decision=GmAgentDecision(
                    action="risk_reminder",
                    target_scope="group",
                    message_draft="请尽快处理安全组。",
                    reason_codes=["risk_or_blocker"],
                    confidence=0.9,
                ),
            )

        first = ChatMessage(
            id="blocker-1",
            groupId="engine-policy-test",
            author="运维",
            text="新副本安全组没放行，现在连不上。",
            timestamp="2026-08-14T10:00:00Z",
        )
        _reconcile_persistent_intervention_obligations(
            blocker_result(first.id), first, store, {}
        )
        second = ChatMessage(
            id="blocker-2",
            groupId="engine-policy-test",
            author="运维",
            text="安全组还是没放行，依然连不上。",
            timestamp="2026-08-14T10:01:00Z",
        )
        repeated = blocker_result(second.id)
        repeated_meta: dict = {}
        _reconcile_persistent_intervention_obligations(
            repeated, second, store, repeated_meta
        )
        self.assertEqual("silence", repeated.gm_agent_decision.action)
        self.assertEqual(
            "persistent_obligation_duplicate_suppressed",
            repeated_meta["decision_override"],
        )

        resolved_message = ChatMessage(
            id="blocker-3",
            groupId="engine-policy-test",
            author="安全负责人",
            text="生产白名单已经批准并生效，可以连接了。",
            timestamp="2026-08-14T10:02:00Z",
        )
        resolved_result = IntentResult(
            is_task_related=True,
            message_role_in_task="report_progress",
            context_links=[ContextLink(
                link_type="candidate",
                link_id="candidate-cutover",
                task_title="只读副本切换",
                relation="references",
                confidence=0.95,
            )],
            gm_agent_decision=GmAgentDecision(
                action="risk_reminder",
                target_scope="group",
                message_draft="请继续关注白名单。",
                reason_codes=["risk_or_blocker"],
                confidence=0.8,
            ),
        )
        resolved_meta: dict = {}
        _reconcile_persistent_intervention_obligations(
            resolved_result,
            resolved_message,
            store,
            resolved_meta,
        )
        self.assertEqual("resolved", store.intervention_obligations[0]["status"])
        self.assertEqual("silence", resolved_result.gm_agent_decision.action)
        self.assertEqual("resolved", resolved_meta["intervention_obligation"]["action"])

    def test_ambiguous_resolution_does_not_close_unlinked_obligations(self) -> None:
        store = TaskStateStore(intervention_obligations=[
            {
                "id": "obligation-a",
                "kind": "material_blocker",
                "work_intent_id": "work-a",
                "status": "open",
            },
            {
                "id": "obligation-b",
                "kind": "material_blocker",
                "work_intent_id": "work-b",
                "status": "open",
            },
        ])
        result = IntentResult()

        _reconcile_persistent_intervention_obligations(
            result,
            self.message("白名单已经放行了。"),
            store,
            {},
        )

        self.assertEqual(
            ["open", "open"],
            [item["status"] for item in store.intervention_obligations],
        )

    def test_future_approval_deadline_alone_does_not_justify_reminder(self) -> None:
        message = self.message("客户口径需要法务审批，9:45 前要完成。")
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="add_constraint",
            gm_agent_decision=GmAgentDecision(
                action="risk_reminder",
                target_scope="group",
                message_draft="请尽快确认法务审批。",
                reason_codes=["risk_or_blocker"],
                confidence=0.9,
            ),
        )
        meta: dict = {}

        _enforce_intervention_obligation_policy(
            result,
            message,
            meta,
            group_members=[{
                "id": "finance",
                "name": "Finance",
                "actor_type": "human",
                "decision_authority": False,
            }],
        )

        self.assertEqual("silence", result.gm_agent_decision.action)
        self.assertEqual("suppress", meta["intervention_policy"]["verdict"])

    def test_owned_timed_approval_handoff_justifies_reminder(self) -> None:
        message = self.message("客户口径，法务-顾负责审批，9:45 前完成。")
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="add_constraint",
            gm_agent_decision=GmAgentDecision(
                action="risk_reminder",
                target_scope="group",
                message_draft="法务审批已有负责人和时间，请按时交接。",
                reason_codes=["risk_or_blocker"],
                confidence=0.9,
            ),
        )
        meta: dict = {}

        _enforce_intervention_obligation_policy(
            result,
            message,
            meta,
            group_members=[{
                "id": "finance",
                "name": "Finance",
                "actor_type": "human",
                "decision_authority": False,
            }],
        )

        self.assertEqual("risk_reminder", result.gm_agent_decision.action)
        self.assertEqual("allow", meta["intervention_policy"]["verdict"])

    def test_native_none_signal_blocks_legacy_approval_handoff_reminder(self) -> None:
        message = self.message(
            "客户说明我来写，支持补受影响企业名单，今天 16:30 先给法务过。"
        )
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="add_constraint",
            task_events=[TaskEvent(
                event_type="update",
                link_type="candidate",
                link_id="candidate-note",
                work_relation="same_work",
                task_description=StructuredTaskDescription(owner="Finance"),
                reason_codes=["risk_or_blocker"],
                evidence_message_ids=[message.id],
            )],
            canonical_task_deltas=[{
                "link_type": "candidate",
                "link_id": "candidate-note",
                "field_ops": [
                    {"field": "owner", "operation": "set", "value": "Finance"},
                    {
                        "field": "dependency",
                        "operation": "add",
                        "value": "16:30 前给法务审批",
                        "semantic_key": "legal_approval_milestone",
                    },
                ],
            }],
            canonical_collaboration_signal={
                "kind": "none",
                "work_ref_type": "none",
                "reason_codes": ["acknowledgement_only"],
            },
            gm_agent_decision=GmAgentDecision(
                action="risk_reminder",
                target_scope="group",
                message_draft="请尽快完成法务审批。",
                reason_codes=["risk_or_blocker"],
                confidence=0.9,
            ),
        )
        meta = {
            "task_delta_contract": {
                "source": "native_v3",
                "deltas": result.canonical_task_deltas,
                "collaboration_signal": result.canonical_collaboration_signal,
            },
        }

        _enforce_intervention_obligation_policy(result, message, meta)

        self.assertEqual("silence", result.gm_agent_decision.action)
        self.assertEqual("suppress", meta["intervention_policy"]["verdict"])

    def test_native_none_signal_blocks_legacy_downstream_group_echo(self) -> None:
        message = self.message(
            "对，全量通知取消。真受影响的客户点对点解释。"
        )
        result = IntentResult(
            is_task_related=True,
            task_events=[TaskEvent(
                event_type="cancel",
                link_type="candidate",
                link_id="candidate-broadcast",
                work_relation="same_work",
                formation_signal="task_rejected",
                reason_codes=["explicit_cancellation"],
                evidence_message_ids=[message.id],
            )],
            canonical_collaboration_signal={
                "kind": "none",
                "work_ref_type": "none",
            },
            gm_agent_decision=GmAgentDecision(
                action="group_sync",
                target_scope="group",
                message_draft="已同步全量通知取消。",
                reason_codes=["downstream_dependency_impact"],
                confidence=0.9,
            ),
        )
        meta = {
            "task_delta_contract": {
                "source": "native_v3",
                "deltas": [{"event_type": "cancel"}],
                "collaboration_signal": result.canonical_collaboration_signal,
            },
        }

        _enforce_intervention_obligation_policy(result, message, meta)

        self.assertEqual("silence", result.gm_agent_decision.action)
        self.assertEqual("suppress", meta["intervention_policy"]["verdict"])

    def test_conflict_free_native_reducer_overrides_legacy_competing_label(self) -> None:
        message = self.message(
            "发布说明明天 11 点前先有草稿；事故没关闭前不能写已修复。"
        )
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="add_constraint",
            task_events=[TaskEvent(
                event_type="update",
                link_type="candidate",
                link_id="candidate-release-note",
                work_relation="same_work",
                task_description=StructuredTaskDescription(
                    deadline="2026-07-14T11:00:00Z",
                ),
                reason_codes=["competing_values", "requires_human_confirmation"],
                evidence_message_ids=[message.id],
            )],
            canonical_task_deltas=[{
                "link_type": "candidate",
                "link_id": "candidate-release-note",
                "field_ops": [{
                    "field": "deadline",
                    "operation": "supersede",
                    "value": "2026-07-14T11:00:00Z",
                }],
            }],
            canonical_collaboration_signal={
                "kind": "none",
                "work_ref_type": "candidate",
                "work_ref_id": "candidate-release-note",
            },
            gm_agent_decision=GmAgentDecision(
                action="ask_clarification",
                target_scope="group",
                message_draft="请确认最终截止时间。",
                reason_codes=["competing_values"],
                confidence=0.9,
            ),
        )
        meta = {
            "native_reducer_shadow": {
                "mode": "native_authorized_shadow",
                "deterministic": True,
                "missing_exact_reference_count": 0,
                "work_items": [{
                    "eligible_for_authority": True,
                    "projection": {
                        "unresolved_conflict_keys": [],
                        "competing_operations": [],
                    },
                    "replay": {"unresolved_conflict_keys": []},
                }],
            },
            "task_delta_contract": {
                "source": "native_v3",
                "deltas": result.canonical_task_deltas,
                "collaboration_signal": result.canonical_collaboration_signal,
            },
        }

        _enforce_intervention_obligation_policy(result, message, meta)

        self.assertEqual("silence", result.gm_agent_decision.action)
        self.assertEqual("suppress", meta["intervention_policy"]["verdict"])
        self.assertFalse(
            meta["intervention_policy"]["evidence"]["nativeReducerUnresolvedConflict"]
        )

    def test_work_intent_projection_binds_narrow_candidate_to_original_goal(self) -> None:
        goals = [
            {
                "id": "goal-weekly-brief",
                "work_intent_id": "work_intent_goal-weekly-brief",
                "semantic_key": "weekly_brief",
                "semantic_kind": "one_shot_action",
                "goal": (
                    "生成今日周报，包含新增、转化、收入数据，并说明哪个渠道"
                    "突然下降，控制在一页以内"
                ),
                "status": "waiting",
                "facts": {
                    "metrics_required": "新增、转化、收入",
                    "length_constraint": "一页以内",
                },
                "required_capabilities": ["weekly_metrics_brief"],
                "evidence_message_ids": ["pvw_002", "pvw_003", "pvw_004"],
                "task_refs": [],
                "revision": 3,
            },
            {
                "id": "goal-candidate-weekly",
                "semantic_key": "candidate_周报_candidate-weekly",
                "semantic_kind": "task_update",
                "goal": "周报",
                "status": "authorized",
                "facts": {"refund_reversal": "十点入仓"},
                "required_capabilities": ["weekly_metrics_brief"],
                "evidence_message_ids": ["pvw_005"],
                "task_refs": [{"type": "candidate", "id": "candidate-weekly"}],
                "revision": 1,
            },
        ]
        candidates = [{
            "id": "candidate-weekly",
            "work_intent_id": "work_intent_candidate-weekly",
            "status": "pending",
            "message_id": "pvw_005",
            "required_capabilities": ["weekly_metrics_brief"],
            "event": {
                "event_type": "update",
                "operation": "propose_update",
                "affected_fields": ["constraints"],
                "link_type": "new_intent",
                "formation_signal": "none",
                "task_description": {
                    "title": "周报",
                    "objective": None,
                    "deliverable": None,
                    "constraints": ["退款回冲十点入仓后再出"],
                },
                "evidence_message_ids": ["pvw_005"],
                "reason_codes": ["explicit_constraint"],
                "confidence": 0.8,
            },
            "history": [{"message_id": "pvw_005"}],
        }]

        reconciled = _reconcile_work_intent_projections(
            goals,
            candidates,
            {},
            message_id="pvw_005",
        )

        candidate = candidates[0]
        description = candidate["event"]["task_description"]
        self.assertEqual(
            "work_intent_goal-weekly-brief",
            candidate["work_intent_id"],
        )
        self.assertEqual("goal-weekly-brief", candidate["source_goal_id"])
        self.assertIn("生成今日周报", description["objective"])
        self.assertEqual("周报", description["deliverable"])
        self.assertIn("pvw_002", candidate["event"]["evidence_message_ids"])
        self.assertIn(
            {"type": "candidate", "id": "candidate-weekly"},
            goals[0]["task_refs"],
        )
        self.assertEqual("goal-weekly-brief", goals[1]["canonical_goal_id"])
        self.assertEqual(["work_intent_goal-weekly-brief"], reconciled)

    def test_work_intent_projection_fails_closed_on_two_equal_real_goals(self) -> None:
        goals = [
            {
                "id": "goal-weekly-a",
                "semantic_key": "weekly_a",
                "goal": "生成产品周报",
                "status": "waiting",
                "required_capabilities": ["weekly_metrics_brief"],
                "task_refs": [],
            },
            {
                "id": "goal-weekly-b",
                "semantic_key": "weekly_b",
                "goal": "生成产品周报",
                "status": "waiting",
                "required_capabilities": ["weekly_metrics_brief"],
                "task_refs": [],
            },
        ]
        candidates = [{
            "id": "candidate-weekly",
            "status": "pending",
            "message_id": "m-current",
            "required_capabilities": ["weekly_metrics_brief"],
            "event": {
                "task_description": {"title": "产品周报"},
                "evidence_message_ids": ["m-current"],
            },
        }]

        reconciled = _reconcile_work_intent_projections(
            goals,
            candidates,
            {},
            message_id="m-current",
        )

        self.assertEqual([], reconciled)
        self.assertNotIn("source_goal_id", candidates[0])

    def test_independent_candidate_does_not_fuzzy_merge_by_shared_date(self) -> None:
        goals = [
            {
                "id": "goal-campaign",
                "work_intent_id": "work-campaign",
                "semantic_key": "campaign_launch",
                "semantic_kind": "durable_work",
                "goal": "周五快闪活动发布",
                "status": "collecting",
                "facts": {"date": "2026-08-14 10:00"},
                "task_refs": [],
            },
            {
                "id": "goal-sales-review",
                "work_intent_id": "work-sales-review",
                "semantic_key": "candidate_sales_review",
                "semantic_kind": "durable_work",
                "goal": "销售复盘改期",
                "status": "ready",
                "facts": {},
                "task_refs": [{
                    "type": "candidate",
                    "id": "candidate-sales-review",
                }],
            },
        ]
        candidates = [{
            "id": "candidate-sales-review",
            "work_intent_id": "work-candidate-sales-review",
            "work_relation": "independent_work",
            "status": "pending",
            "message_id": "m-current",
            "event": {
                "work_relation": "independent_work",
                "task_description": {
                    "title": "销售复盘改期",
                    "constraints": [
                        "从 2026-08-14 16:00 改到下周一 10:30",
                    ],
                },
                "evidence_message_ids": ["m-current"],
            },
        }]

        reconciled = _reconcile_work_intent_projections(
            goals,
            candidates,
            {},
            message_id="m-current",
        )

        self.assertEqual([], goals[0]["task_refs"])
        self.assertEqual("goal-sales-review", candidates[0]["source_goal_id"])
        self.assertEqual(
            "work-sales-review",
            candidates[0]["work_intent_id"],
        )
        self.assertEqual(["work-sales-review"], reconciled)

    def test_same_message_independent_candidate_joins_parallel_message_act_goal(self) -> None:
        goals = [
            {
                "id": "goal-research",
                "work_intent_id": "work-research",
                "semantic_key": "competitor_pricing",
                "semantic_kind": "business_lookup",
                "goal": (
                    "在定价会前调研 Notion、Airtable、ClickUp 的 AI "
                    "加购价格和企业版是否 quote-only"
                ),
                "status": "collecting",
                "evidence_message_ids": ["irs_001"],
                "required_capabilities": ["research"],
                "task_refs": [],
            },
            {
                "id": "goal-synthetic",
                "work_intent_id": "work-synthetic",
                "semantic_key": "candidate_competitor_research",
                "semantic_kind": "durable_work",
                "goal": "竞品 AI 加购定价调研",
                "status": "ready",
                "evidence_message_ids": ["irs_001"],
                "task_refs": [{
                    "type": "candidate",
                    "id": "candidate-research",
                }],
            },
        ]
        candidates = [{
            "id": "candidate-research",
            "work_intent_id": "work-synthetic",
            "work_relation": "independent_work",
            "status": "pending",
            "message_id": "irs_001",
            "required_capabilities": ["research"],
            "event": {
                "work_relation": "independent_work",
                "task_description": {
                    "title": "竞品 AI 加购定价调研",
                    "objective": (
                        "调研 Notion、Airtable、ClickUp 的 AI 加购价格"
                    ),
                },
                "evidence_message_ids": ["irs_001"],
                "reason_codes": ["explicit_task_request"],
            },
            "history": [{"message_id": "irs_001"}],
        }]

        reconciled = _reconcile_work_intent_projections(
            goals,
            candidates,
            {},
            message_id="irs_001",
        )

        self.assertEqual("work-research", candidates[0]["work_intent_id"])
        self.assertEqual("goal-research", candidates[0]["source_goal_id"])
        self.assertIn(
            {"type": "candidate", "id": "candidate-research"},
            goals[0]["task_refs"],
        )
        self.assertEqual("goal-research", goals[1]["canonical_goal_id"])
        self.assertEqual(["work-research"], reconciled)

    def test_work_intent_projection_never_merges_one_shot_goal_into_candidate(self) -> None:
        goals = [{
            "id": "goal-coupon",
            "semantic_key": "coupon_broadcast",
            "semantic_kind": "one_shot_action",
            "goal": "给退款用户群发二十元优惠券",
            "status": "ready",
            "required_capabilities": ["customer_communication"],
            "evidence_message_ids": ["m-current"],
            "task_refs": [],
        }]
        candidates = [{
            "id": "candidate-refund",
            "status": "pending",
            "message_id": "m-current",
            "required_capabilities": ["customer_communication"],
            "event": {
                "task_description": {"title": "退款异常恢复与客户通知"},
                "evidence_message_ids": ["m-current"],
            },
        }]

        reconciled = _reconcile_work_intent_projections(
            goals,
            candidates,
            {},
            message_id="m-current",
        )

        self.assertEqual([], reconciled)
        self.assertEqual([], goals[0]["task_refs"])
        self.assertNotEqual(
            goals[0]["work_intent_id"],
            candidates[0]["work_intent_id"],
        )

    def test_postprocessor_audit_distinguishes_change_from_noop(self) -> None:
        result = IntentResult()
        meta: dict[str, object] = {}

        _run_intent_postprocessor(
            meta,
            result,
            layer="identity",
            name="noop",
            processor=lambda: None,
        )

        def mutate() -> None:
            result.is_task_related = True

        _run_intent_postprocessor(
            meta,
            result,
            layer="semantic_projection",
            name="mutation",
            processor=mutate,
        )
        _finalize_intent_trace(meta)

        self.assertFalse(meta["postprocessor_audit"][0]["changed"])
        self.assertTrue(meta["postprocessor_audit"][1]["changed"])
        self.assertEqual(
            {
                "instrumented_pass_count": 2,
                "changed_pass_count": 1,
                "noop_pass_count": 1,
                "noop_ratio": 0.5,
            },
            {
                key: meta["postprocessor_summary"][key]
                for key in (
                    "instrumented_pass_count",
                    "changed_pass_count",
                    "noop_pass_count",
                    "noop_ratio",
                )
            },
        )

    def test_agent_projection_uses_exact_typed_goal_facts_for_readiness(self) -> None:
        store = TaskStateStore()
        store.goal_tracks.append({
            "id": "goal-research",
            "status": "authorized",
            "revision": 4,
            "goal": "调研三家竞品 AI 加购价格",
            "semantic_key": "pricing_research",
            "task_facts": [
                {"field": "deliverable", "semantic_key": "deliverable", "value": "一页对比表与三条建议"},
                {"field": "scope", "semantic_key": "products", "value": "Notion、Airtable、ClickUp"},
                {"field": "acceptance_criteria", "semantic_key": "source_links", "value": "每项附官网链接"},
                {"field": "risk", "semantic_key": "missing_price", "value": "企业版可能不公开价格"},
            ],
            "evidence_message_ids": ["m-prior"],
        })
        event = TaskEvent(
            event_type="update",
            operation="require_confirmation",
            affected_fields=["title", "deadline"],
            link_type="new_intent",
            work_relation="same_work",
            formation_signal="task_confirmed",
            task_description=StructuredTaskDescription(
                title="调研三家竞品 AI 加购价格",
                deadline="2026-08-17T12:00:00+08:00",
            ),
            evidence_message_ids=["m-current"],
            # The exact typed Goal ContextLink is sufficient identity evidence;
            # an optional provider reason code must not gate the projection.
            reason_codes=["system_planning_requested"],
            confidence=0.9,
        )
        result = IntentResult(
            is_task_related=True,
            task_events=[event],
            context_links=[ContextLink(
                link_type="goal",
                link_id="goal-research",
                task_title="调研三家竞品 AI 加购价格",
                relation="references",
                confidence=1,
            )],
        )

        projection = _agent_task_projection(
            result,
            self.message("就按这些做，明天中午前给我。"),
            "调研助手",
            store,
            [],
        )

        self.assertTrue(projection["suggestion_ready"])
        self.assertGreaterEqual(projection["readiness_score"], 75)
        self.assertEqual("一页对比表与三条建议", projection["deliverable"])

    def test_typed_routing_ambiguity_suppresses_guessed_state_projection(self) -> None:
        result = IntentResult(
            is_task_related=True,
            task_events=[TaskEvent(
                event_type="update",
                operation="propose_update",
                affected_fields=["deliverable"],
                link_type="candidate",
                link_id="candidate-guessed",
                task_description=StructuredTaskDescription(
                    title="模型擅自选择的任务",
                    deliverable="按地区切片",
                ),
                evidence_message_ids=["m1"],
            )],
            gm_agent_decision=GmAgentDecision(action="silence"),
        )
        meta = {
            "routing": {
                "reasonCodes": [
                    "multi_track_deictic_update_requires_disambiguation"
                ]
            },
            "task_delta_contract": {"deltas": [{"link_id": "candidate-guessed"}]},
        }

        changed = _enforce_routing_ambiguity_invariant(
            result,
            self.message("那个再加一个按地区的切片，可以吗？"),
            meta,
        )

        self.assertTrue(changed)
        self.assertEqual([], result.task_events)
        self.assertEqual("ask_clarification", result.gm_agent_decision.action)
        self.assertEqual("group_message", result.gm_agent_decision.external_action)
        self.assertIn("哪个看板或任务", result.gm_agent_decision.message_draft)
        self.assertTrue(meta["unresolved_observation"]["state_projection_suppressed"])
        self.assertEqual(
            "candidate-guessed",
            meta["unresolved_observation"]["suppressed_task_events"][0]["link_id"],
        )

    def test_exact_candidate_identity_outranks_stale_router_ambiguity(self) -> None:
        result = IntentResult(
            is_task_related=True,
            task_events=[TaskEvent(
                event_type="update",
                operation="require_confirmation",
                affected_fields=["deliverable", "acceptance_criteria", "scope"],
                link_type="candidate",
                link_id="candidate-content-pipeline",
                task_description=StructuredTaskDescription(
                    title="峰会洞察内容管线",
                    deliverable="每场一篇文章并附销售要点版",
                ),
                evidence_message_ids=["m1"],
                reason_codes=["existing_candidate_match", "authorized_decision"],
                confidence=0.93,
            )],
            gm_agent_decision=GmAgentDecision(action="silence"),
        )
        meta = {
            "routing": {
                "reasonCodes": [
                    "multi_track_deictic_update_requires_disambiguation"
                ]
            },
            "work_identity_envelope": {
                "relation_reason_codes": ["state_title_match"],
            },
        }

        changed = _enforce_routing_ambiguity_invariant(
            result,
            self.message("对，一场一篇，再加一页给销售转发的要点版。"),
            meta,
        )

        self.assertFalse(changed)
        self.assertEqual(1, len(result.task_events))
        self.assertEqual("silence", result.gm_agent_decision.action)
        self.assertTrue(meta["routing_ambiguity_superseded_by_exact_identity"])

    def test_exact_allowlisted_goal_identity_outranks_router_ambiguity(self) -> None:
        result = IntentResult(
            is_task_related=True,
            gm_agent_decision=GmAgentDecision(action="silence"),
        )
        meta = {
            "routing": {
                "reasonCodes": [
                    "multi_track_deictic_update_requires_disambiguation"
                ]
            },
            "task_delta_contract": {
                "source": "native_v3",
                "deltas": [{
                    "event_type": "update",
                    "link_type": "goal",
                    "link_id": "goal-summit",
                    "field_ops": [{
                        "field": "deliverable",
                        "operation": "supersede",
                        "value": "每场一篇文章并附销售要点版",
                    }],
                }],
            },
            "work_identity_envelope": {
                "relation_reason_codes": ["reply_to_state_evidence"],
                "eligible_goal_context_refs": [{
                    "id": "goal-summit",
                    "title": "峰会洞察内容管线",
                }],
            },
        }

        changed = _enforce_routing_ambiguity_invariant(
            result,
            self.message("对，一场一篇，再加一页给销售转发的要点版。"),
            meta,
        )

        self.assertFalse(changed)
        self.assertEqual("silence", result.gm_agent_decision.action)
        self.assertIn(
            "exact_goal_identity_overrode_router_ambiguity",
            meta["semantic_normalizations"],
        )

    def test_model_exact_id_does_not_overrule_multi_track_ambiguity(self) -> None:
        result = IntentResult(
            is_task_related=True,
            task_events=[TaskEvent(
                event_type="update",
                operation="propose_update",
                affected_fields=["scope"],
                link_type="candidate",
                link_id="candidate-owned-by-author",
                task_description=StructuredTaskDescription(
                    title="新用户激活漏斗",
                    scope=["按地区切片"],
                ),
                evidence_message_ids=["m1"],
                reason_codes=["existing_candidate_match"],
                confidence=0.9,
            )],
            gm_agent_decision=GmAgentDecision(action="silence"),
        )
        meta = {
            "routing": {
                "reasonCodes": [
                    "multi_track_deictic_update_requires_disambiguation"
                ]
            },
            "work_identity_envelope": {
                "relation_reason_codes": [
                    "unique_active_work_owned_by_author",
                    "typed_act_exact_goal_reference",
                ],
            },
        }

        changed = _enforce_routing_ambiguity_invariant(
            result,
            self.message("再加一个按地区的切片可以吗？"),
            meta,
        )

        self.assertTrue(changed)
        self.assertEqual([], result.task_events)
        self.assertEqual("ask_clarification", result.gm_agent_decision.action)
        self.assertEqual(
            "missing_protocol_level_identity_proof",
            meta["router_ambiguity_exact_id_rejected"]["reason"],
        )

    def test_exact_work_identity_projects_typed_goal_facts_to_candidate(self) -> None:
        goals = [{
            "id": "goal-export",
            "work_intent_id": "work-export",
            "semantic_key": "export_diagnosis",
            "goal": "排查企业报表导出失败",
            "status": "authorized",
            "revision": 4,
            "required_capabilities": ["product_diagnosis"],
            "participants": ["客服-小满", "后端-老邓"],
            "task_facts": [
                {
                    "field": "constraints",
                    "semantic_key": "readonly",
                    "value": "只读查日志，不修改生产数据",
                    "message_id": "m2",
                },
                {
                    "field": "dependency",
                    "semantic_key": "request_ids",
                    "value": "客服提供脱敏 request_id",
                    "message_id": "m3",
                },
            ],
            "evidence_message_ids": ["m1", "m2", "m3"],
            "task_refs": [],
        }]
        candidates = [{
            "id": "candidate-export",
            "work_intent_id": "work-export",
            "status": "merged",
            "message_id": "m1",
            "event": {
                "task_description": {"title": "企业报表导出失败排查"},
                "evidence_message_ids": ["m1"],
            },
        }]

        reconciled = _reconcile_work_intent_projections(
            goals,
            candidates,
            {},
            message_id="m4",
        )

        description = candidates[0]["event"]["task_description"]
        self.assertEqual(["只读查日志，不修改生产数据"], description["constraints"])
        self.assertEqual(["客服提供脱敏 request_id"], description["dependencies"])
        self.assertEqual(["客服-小满", "后端-老邓"], description["participants"])
        self.assertEqual(["product_diagnosis"], candidates[0]["required_capabilities"])
        self.assertEqual("goal-export", candidates[0]["source_goal_id"])
        self.assertEqual(["work-export"], reconciled)

    def test_typed_message_fact_projects_without_language_reclassification(self) -> None:
        result = IntentResult(
            is_task_related=True,
            task_events=[TaskEvent(
                event_type="update",
                operation="propose_update",
                link_type="candidate",
                link_id="candidate-1",
                task_description=StructuredTaskDescription(title="导出故障排查"),
                evidence_message_ids=["m1"],
                confidence=0.9,
            )],
            message_acts=[MessageAct(
                act_type="refine",
                semantic_kind="durable_work",
                operation="refine",
                link_type="goal",
                link_id="goal-1",
                goal="排查导出故障",
                fact_updates=[MessageFact(
                    key="readonly",
                    value="只读查日志，不修改生产数据",
                    task_field="constraints",
                )],
                evidence_message_ids=["m1"],
            )],
        )
        meta: dict[str, object] = {}

        _project_typed_message_facts_to_task_event(result, self.message("只读查日志"), meta)

        event = result.task_events[0]
        self.assertEqual(
            ["只读查日志，不修改生产数据"],
            event.task_description.constraints,
        )
        self.assertEqual("constraints", event.field_mutations[0].field)
        self.assertIn(
            "typed_message_facts_projected_to_task_delta",
            meta["semantic_normalizations"],
        )

    def test_typed_message_facts_do_not_collapse_two_work_identities(self) -> None:
        result = IntentResult(
            is_task_related=True,
            task_events=[TaskEvent(
                event_type="update",
                operation="propose_update",
                link_type="candidate",
                link_id="candidate-customer",
                task_description=StructuredTaskDescription(
                    title="北河失败调用问题答复整理",
                    deliverable="北河使用数据、问题清单和下周跟进项",
                    deadline="2026-08-15T12:00:00+08:00",
                ),
                evidence_message_ids=["m1"],
                confidence=0.9,
            )],
            message_acts=[
                MessageAct(
                    act_type="request",
                    semantic_kind="durable_work",
                    operation="refine",
                    link_type="new_goal",
                    goal_key="customer-review",
                    goal="整理北河交付",
                    fact_updates=[MessageFact(
                        key="deliverable",
                        value="北河使用数据、问题清单和下周跟进项",
                        task_field="deliverable",
                    )],
                    evidence_message_ids=["m1"],
                ),
                MessageAct(
                    act_type="request",
                    semantic_kind="task_update",
                    operation="refine",
                    link_type="goal",
                    link_id="goal-schedule",
                    goal="调整内部复盘时间",
                    fact_updates=[MessageFact(
                        key="meeting_reschedule",
                        value="周五四点内部复盘挪到下周一十点，屋子和人都不变",
                        task_field="constraints",
                    )],
                    evidence_message_ids=["m1"],
                ),
            ],
        )
        message = self.message(
            "明天中午前给北河材料；另外把内部复盘挪到下周一十点。"
        )
        meta: dict[str, object] = {}

        _project_typed_message_facts_to_task_event(result, message, meta)

        self.assertEqual([], result.task_events[0].task_description.constraints)
        self.assertEqual(2, len(_distinct_task_act_tracks(result.message_acts)))
        self.assertEqual(
            "typed_message_fact_projection_requires_identity_split",
            meta["semantic_projection_gaps"][0]["kind"],
        )

    def test_native_checkpoint_discards_legacy_identity_rewrite(self) -> None:
        canonical = TaskEvent(
            event_type="create",
            operation="propose_update",
            affected_fields=["title", "deliverable"],
            link_type="new_intent",
            formation_signal="task_proposed",
            task_description=StructuredTaskDescription(
                title="供应商联合宣传合作案例发布",
                deliverable="合作案例文章",
            ),
            evidence_message_ids=["m1"],
            confidence=0.9,
        )
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="new_task",
            task_events=[canonical.model_copy(deep=True)],
        )
        result.task_events[0].event_type = "update"
        result.task_events[0].link_type = "candidate"
        result.task_events[0].link_id = "candidate_old"
        result.task_events[0].task_description.title = "旧试点评估"
        meta: dict[str, object] = {
            "postprocessor_audit": [{
                "layer": "identity",
                "name": "legacy_rewrite",
                "changed": True,
                "changed_paths": ["$.task_events[0].link_id"],
            }]
        }

        changed = _restore_native_task_event_checkpoint(
            result,
            [canonical],
            meta,
            checkpoint="identity_resolved_before_policy",
        )

        self.assertTrue(changed)
        self.assertEqual("create", result.task_events[0].event_type)
        self.assertEqual("new_intent", result.task_events[0].link_type)
        self.assertIsNone(result.task_events[0].link_id)
        self.assertEqual(
            "供应商联合宣传合作案例发布",
            result.task_events[0].task_title,
        )
        self.assertFalse(
            meta["native_task_projection_restorations"][0][
                "semantic_content_discarded"
            ]
        )
        self.assertTrue(
            meta["postprocessor_audit"][0][
                "reverted_by_native_checkpoint"
            ]
        )
        self.assertEqual(
            "identity_resolved_before_policy",
            meta["postprocessor_audit"][0]["reverted_at_checkpoint"],
        )

    def test_native_checkpoint_restores_terminal_goal_act(self) -> None:
        terminal = MessageAct(
            act_type="cancel",
            semantic_kind="one_shot_action",
            operation="cancel",
            link_type="goal",
            link_id="goal-coupon",
            goal="群发补偿券",
            evidence_message_ids=["m1"],
            confidence=0.95,
        )
        result = IntentResult(message_acts=[])
        meta: dict[str, object] = {}

        changed = _restore_native_message_act_checkpoint(
            result,
            [terminal],
            meta,
            checkpoint="typed_acts_before_policy",
        )

        self.assertTrue(changed)
        self.assertEqual(1, len(result.message_acts))
        self.assertEqual("cancel", result.message_acts[0].operation)
        self.assertEqual("goal-coupon", result.message_acts[0].link_id)
        self.assertFalse(
            meta["native_message_act_restorations"][0][
                "semantic_content_discarded"
            ]
        )

    def test_cardinality_mismatch_does_not_rewrite_only_task_event(self) -> None:
        store = TaskStateStore()
        store.candidates.append({
            "id": "candidate-customer",
            "status": "pending",
            "event": {"task_description": {
                "title": "北河失败调用问题答复整理",
            }},
        })
        result = IntentResult(
            is_task_related=True,
            task_events=[TaskEvent(
                event_type="update",
                operation="propose_update",
                link_type="candidate",
                link_id="candidate-customer",
                task_description=StructuredTaskDescription(
                    title="北河失败调用问题答复整理",
                    deliverable="北河使用数据、问题清单和下周跟进项",
                ),
                evidence_message_ids=["m1"],
                confidence=0.9,
            )],
            message_acts=[
                MessageAct(
                    act_type="request",
                    semantic_kind="durable_work",
                    operation="refine",
                    link_type="new_goal",
                    goal_key="customer-review",
                    goal="整理北河交付",
                    evidence_message_ids=["m1"],
                ),
                MessageAct(
                    act_type="request",
                    semantic_kind="task_update",
                    operation="refine",
                    link_type="goal",
                    link_id="goal-schedule",
                    goal="调整内部复盘时间",
                    evidence_message_ids=["m1"],
                ),
            ],
        )
        message = self.message(
            "明天中午前给北河材料；另外把周五四点内部复盘挪到下周一十点。"
        )
        meta: dict[str, object] = {}

        _repair_explicit_independent_work_identity(result, message, store, meta)

        self.assertEqual("candidate", result.task_events[0].link_type)
        self.assertEqual("candidate-customer", result.task_events[0].link_id)
        self.assertEqual(
            "北河失败调用问题答复整理",
            result.task_events[0].task_description.title,
        )
        self.assertEqual(
            "cross_contract_task_cardinality_mismatch",
            meta["semantic_projection_gaps"][0]["kind"],
        )

    def test_goal_only_cancellation_stays_out_of_task_reducer(self) -> None:
        store = TaskStateStore()
        store.goal_tracks.append({
            "id": "goal-coupon",
            "semantic_key": "coupon-proposal",
            "semantic_kind": "one_shot_action",
            "goal": "给所有退款用户发送二十元优惠券",
            "status": "ready",
            "requested_effect": "privileged",
            "durability": "session",
            "task_refs": [],
        })
        result = IntentResult(
            is_task_related=True,
            task_events=[TaskEvent(
                event_type="cancel",
                operation="propose_update",
                link_type="new_intent",
                formation_signal="task_rejected",
                task_description=StructuredTaskDescription(
                    title="给所有退款用户发送二十元优惠券",
                ),
                evidence_message_ids=["m1"],
                reason_codes=["explicit_cancellation"],
                confidence=0.97,
            )],
            message_acts=[MessageAct(
                act_type="cancel",
                semantic_kind="durable_work",
                operation="cancel",
                link_type="new_goal",
                goal_key="wrong-new-goal",
                goal="未命名任务",
                evidence_message_ids=["m1"],
            )],
        )
        meta = {
            "task_delta_contract": {
                "source": "native_v3",
                "deltas": [{
                    "event_type": "cancel",
                    "link_type": "goal",
                    "link_id": "goal-coupon",
                    "formation_signal": "task_rejected",
                    "confidence": 0.97,
                }],
            },
        }
        message = self.message("二十元券那个不要做，旧模板作废。")

        _reconcile_native_goal_terminal_projection(
            result,
            message,
            store,
            meta,
        )

        self.assertEqual([], result.task_events)
        self.assertEqual("goal", result.message_acts[0].link_type)
        self.assertEqual("goal-coupon", result.message_acts[0].link_id)
        self.assertEqual(
            "goal_terminal_delta_kept_out_of_task_reducer",
            meta["semantic_projection_suppressions"][0]["kind"],
        )

    def test_goal_only_cancellation_isolated_inside_multi_delta_message(self) -> None:
        store = TaskStateStore()
        store.goal_tracks.append({
            "id": "goal-coupon",
            "semantic_key": "coupon-proposal",
            "semantic_kind": "one_shot_action",
            "goal": "给所有退款用户发送二十元优惠券",
            "status": "ready",
            "requested_effect": "privileged",
            "durability": "session",
            "task_refs": [],
        })
        result = IntentResult(
            is_task_related=True,
            task_events=[
                TaskEvent(
                    event_type="cancel",
                    operation="propose_update",
                    link_type="new_intent",
                    formation_signal="task_rejected",
                    task_description=StructuredTaskDescription(
                        title="给所有退款用户发送二十元优惠券",
                    ),
                    evidence_message_ids=["m1"],
                    reason_codes=["explicit_cancellation"],
                    confidence=0.97,
                ),
                TaskEvent(
                    event_type="update",
                    operation="propose_update",
                    link_type="candidate",
                    link_id="candidate-refund",
                    formation_signal="none",
                    task_description=StructuredTaskDescription(
                        title="退款异常恢复",
                        scope=["只通知确认受影响的人"],
                    ),
                    evidence_message_ids=["m1"],
                    confidence=0.95,
                ),
            ],
            message_acts=[MessageAct(
                act_type="cancel",
                semantic_kind="one_shot_action",
                operation="cancel",
                link_type="new_goal",
                goal_key="wrong-new-goal",
                goal="未命名任务",
                evidence_message_ids=["m1"],
            )],
        )
        meta = {
            "task_delta_contract": {
                "source": "native_v3",
                "deltas": [
                    {
                        "event_type": "cancel",
                        "link_type": "goal",
                        "link_id": "goal-coupon",
                        "formation_signal": "task_rejected",
                        "confidence": 0.97,
                    },
                    {
                        "event_type": "update",
                        "link_type": "candidate",
                        "link_id": "candidate-refund",
                        "formation_signal": "none",
                        "confidence": 0.95,
                    },
                ],
            },
        }

        _reconcile_native_goal_terminal_projection(
            result,
            self.message("二十元券不要做，这次只通知确认受影响的人。"),
            store,
            meta,
        )

        self.assertEqual(1, len(result.task_events))
        self.assertEqual("candidate-refund", result.task_events[0].link_id)
        self.assertEqual("goal", result.message_acts[0].link_type)
        self.assertEqual("goal-coupon", result.message_acts[0].link_id)
        self.assertEqual(
            0,
            meta["semantic_projection_suppressions"][0]["delta_index"],
        )

    def test_non_task_goal_update_never_enters_candidate_reducer(self) -> None:
        store = TaskStateStore()
        store.goal_tracks.append({
            "id": "goal-coupon",
            "semantic_key": "coupon-proposal",
            "semantic_kind": "one_shot_action",
            "goal": "给所有退款用户发送二十元优惠券",
            "status": "ready",
            "requested_effect": "privileged",
            "durability": "session",
            "task_refs": [],
        })
        result = IntentResult(
            is_task_related=True,
            task_events=[TaskEvent(
                event_type="update",
                operation="propose_update",
                link_type="new_intent",
                formation_signal="none",
                task_description=StructuredTaskDescription(
                    title="给所有退款用户发送二十元优惠券",
                    constraints=["不得触达未受影响用户"],
                ),
                evidence_message_ids=["m1"],
                confidence=0.95,
            )],
        )
        meta = {
            "task_delta_contract": {
                "source": "native_v3",
                "deltas": [{
                    "event_type": "update",
                    "link_type": "goal",
                    "link_id": "goal-coupon",
                    "formation_signal": "none",
                    "field_ops": [{
                        "field": "constraints",
                        "operation": "add",
                        "semantic_key": "audience_boundary",
                        "value": "不得触达未受影响用户",
                    }],
                    "confidence": 0.95,
                }],
            },
        }

        _reconcile_native_goal_terminal_projection(
            result,
            self.message("先别全发，会触达未受影响用户。"),
            store,
            meta,
        )

        self.assertEqual([], result.task_events)
        self.assertEqual(1, len(result.message_acts))
        self.assertEqual("goal-coupon", result.message_acts[0].link_id)
        self.assertEqual(
            "不得触达未受影响用户",
            result.message_acts[0].fact_updates[0].value,
        )
        self.assertEqual(
            "non_task_goal_delta_kept_out_of_task_reducer",
            meta["semantic_projection_suppressions"][0]["kind"],
        )

    def test_durable_goal_refinement_without_formation_stays_in_goal_reducer(self) -> None:
        store = TaskStateStore()
        store.goal_tracks.append({
            "id": "goal-campaign",
            "semantic_key": "campaign-launch",
            "semantic_kind": "durable_work",
            "goal": "周六快闪上线",
            "status": "collecting",
            "requested_effect": "reversible",
            "durability": "durable",
            "task_refs": [],
        })
        result = IntentResult(
            is_task_related=True,
            task_events=[TaskEvent(
                event_type="update",
                operation="propose_update",
                link_type="new_intent",
                formation_signal="none",
                task_description=StructuredTaskDescription(
                    title="上线前核对清单",
                    deliverable="上线前核对清单",
                ),
                evidence_message_ids=["m1"],
                confidence=0.95,
            )],
        )
        meta = {
            "task_delta_contract": {
                "source": "native_v3",
                "deltas": [{
                    "event_type": "update",
                    "link_type": "goal",
                    "link_id": "goal-campaign",
                    "formation_signal": "none",
                    "field_ops": [{
                        "field": "deliverable",
                        "operation": "set",
                        "semantic_key": "launch.checklist",
                        "value": "上线前核对清单",
                    }],
                    "confidence": 0.95,
                }],
            },
        }

        _reconcile_native_goal_terminal_projection(
            result,
            self.message("上线前最好有一张核对清单。"),
            store,
            meta,
        )

        self.assertEqual([], result.task_events)
        self.assertEqual(1, len(result.message_acts))
        self.assertEqual("goal", result.message_acts[0].link_type)
        self.assertEqual("goal-campaign", result.message_acts[0].link_id)
        self.assertEqual(
            "上线前核对清单",
            result.message_acts[0].fact_updates[0].value,
        )
        self.assertEqual(
            "non_task_goal_delta_kept_out_of_task_reducer",
            meta["semantic_projection_suppressions"][0]["kind"],
        )

    def test_goal_terminal_delta_reuses_single_exact_candidate_lineage(self) -> None:
        store = TaskStateStore()
        store.candidates.append({
            "id": "candidate-production",
            "status": "pending",
            "event": {
                "task_description": {
                    "title": "AI 服务直接接入生产",
                },
            },
        })
        store.goal_tracks.append({
            "id": "goal-production",
            "semantic_key": "production-proposal",
            "semantic_kind": "durable_work",
            "goal": "AI 服务直接接入生产",
            "status": "ready",
            "requested_effect": "privileged",
            "durability": "durable",
            "task_refs": [{
                "type": "candidate",
                "id": "candidate-production",
            }],
        })
        result = IntentResult(
            is_task_related=True,
            task_events=[TaskEvent(
                event_type="cancel",
                operation="commit_update",
                link_type="new_intent",
                formation_signal="task_rejected",
                task_description=StructuredTaskDescription(
                    title="未命名任务",
                ),
                evidence_message_ids=["m1"],
                reason_codes=["authorized_decision", "risk_or_blocker"],
                confidence=0.95,
            )],
        )
        meta = {
            "task_delta_contract": {
                "source": "native_v3",
                "deltas": [{
                    "event_type": "cancel",
                    "operation": "commit_update",
                    "link_type": "goal",
                    "link_id": "goal-production",
                    "formation_signal": "task_rejected",
                    "confidence": 0.95,
                }],
            },
        }

        _reconcile_native_goal_terminal_projection(
            result,
            self.message("生产上线不在本次授权里，只能隔离试点。"),
            store,
            meta,
        )

        self.assertEqual(1, len(result.task_events))
        event = result.task_events[0]
        self.assertEqual("candidate", event.link_type)
        self.assertEqual("candidate-production", event.link_id)
        self.assertEqual("require_confirmation", event.operation)
        self.assertIn("existing_candidate_match", event.reason_codes)
        self.assertEqual(
            "goal_delta_projected_to_exact_runtime_lineage",
            meta["semantic_projection_suppressions"][0]["kind"],
        )

    def test_confirmed_goal_promotion_remains_in_task_reducer_lane(self) -> None:
        store = TaskStateStore()
        store.goal_tracks.append({
            "id": "goal-refund",
            "semantic_key": "refund-diagnostic",
            "semantic_kind": "diagnostic_request",
            "goal": "退款异常调查与恢复统筹",
            "status": "waiting",
            "requested_effect": "reversible",
            "durability": "durable",
            "task_refs": [],
        })
        result = IntentResult(
            is_task_related=True,
            message_role_in_task="decision",
            task_events=[TaskEvent(
                event_type="update",
                operation="commit_update",
                link_type="new_intent",
                formation_signal="task_confirmed",
                task_description=StructuredTaskDescription(
                    title="退款异常调查与恢复统筹",
                    deadline="14:30",
                ),
                evidence_message_ids=["m1"],
                reason_codes=["explicit_decision", "authorized_decision"],
                confidence=0.95,
            )],
            message_acts=[MessageAct(
                act_type="refine",
                semantic_kind="task_update",
                operation="refine",
                link_type="goal",
                link_id="goal-refund",
                goal="退款异常调查与恢复统筹",
                evidence_message_ids=["m1"],
            )],
        )
        meta = {
            "task_delta_contract": {
                "source": "native_v3",
                "deltas": [{
                    "event_type": "update",
                    "operation": "commit_update",
                    "link_type": "goal",
                    "link_id": "goal-refund",
                    "formation_signal": "task_confirmed",
                    "field_ops": [],
                    "confidence": 0.95,
                }],
            },
        }

        _reconcile_native_goal_terminal_projection(
            result,
            self.message("就这样推进，14:30前收齐留档。"),
            store,
            meta,
        )

        self.assertEqual(1, len(result.task_events))
        self.assertEqual("task_confirmed", result.task_events[0].formation_signal)
        self.assertNotIn("semantic_projection_suppressions", meta)


if __name__ == "__main__":
    unittest.main()
