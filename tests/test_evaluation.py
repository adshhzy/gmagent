from __future__ import annotations

import copy
import unittest

from gmagent.evaluation import (
    _actual_final_entities,
    _best_responsibility_reference,
    _coverage_score,
    _deadline_similarity,
    _score_final_outcome,
    _score_track_fields,
    build_evaluation_contract,
    evaluate_case,
    resolve_formal_task_for_track,
    resolve_pending_candidate_for_track,
)
from gmagent.evaluation_evidence import agent_task_coverage_text
from gmagent.presets import load_evaluation_contract, load_preset


class OutcomeFirstEvaluationTest(unittest.TestCase):
    def test_dispatched_pending_track_accepts_runtime_task_promotion(self) -> None:
        case = {
            "tracks": [{
                "track_key": "research",
                "canonical_title": "竞品调研",
                "expected_final_state": "pending_new_intent",
                "final_task": {"evidence_message_ids": ["m1"]},
            }],
            "final_expectation": {"agent_actions": [{
                "type": "dispatch", "track_key": "research",
                "human_confirmation_required": False,
            }]},
        }
        snapshot = {"tasks": [{
            "id": "task-1", "title": "竞品调研", "status": "active",
            "evidence_message_ids": ["m1"],
        }], "candidates": []}

        result = _score_final_outcome(case, snapshot)

        self.assertEqual([], result["unmatched_expected"])
        self.assertEqual([], result["unmatched_actual"])

    def test_suggested_pending_track_does_not_accept_task_promotion(self) -> None:
        case = {
            "tracks": [{
                "track_key": "research",
                "canonical_title": "竞品调研",
                "expected_final_state": "pending_new_intent",
                "final_task": {"evidence_message_ids": ["m1"]},
            }],
            "final_expectation": {"agent_actions": [{
                "type": "suggest", "track_key": "research",
                "human_confirmation_required": True,
            }]},
        }
        snapshot = {"tasks": [{
            "id": "task-1", "title": "竞品调研", "status": "active",
            "evidence_message_ids": ["m1"],
        }], "candidates": []}

        result = _score_final_outcome(case, snapshot)

        self.assertEqual(["research"], result["unmatched_expected"])

    def test_expected_child_track_is_matchable_but_unlisted_child_is_auxiliary(self) -> None:
        parent = {
            "id": "candidate-parent",
            "status": "pending",
            "work_relation": "same_work",
            "event": {
                "task_description": {"title": "账务库主库迁移"},
                "evidence_message_ids": ["m1"],
            },
        }
        child = {
            "id": "candidate-notice",
            "status": "ignored",
            "work_relation": "child_work",
            "parent_link_type": "candidate",
            "parent_link_id": "candidate-parent",
            "event": {
                "task_description": {
                    "title": "客户停机公告",
                    "owner": "客户成功-朱",
                },
                "evidence_message_ids": ["m2", "m4"],
            },
        }
        snapshot = {"tasks": [], "candidates": [parent, child]}
        child_case = {"tracks": [{
            "track_key": "notice",
            "canonical_title": "客户停机公告",
            "expected_final_state": "ignored",
            "final_task": {
                "owner": "客户成功-朱",
                "evidence_message_ids": ["m2", "m4"],
            },
        }]}

        child_score = _score_final_outcome(child_case, snapshot)
        parent_score = _score_final_outcome({"tracks": [{
            "track_key": "migration",
            "canonical_title": "账务库主库迁移",
            "expected_final_state": "pending_new_intent",
            "final_task": {"evidence_message_ids": ["m1"]},
        }]}, snapshot)

        self.assertEqual([], child_score["unmatched_expected"])
        self.assertEqual("candidate-notice", child_score["matches"][0]["actual_id"])
        self.assertEqual(1.0, parent_score["track_precision"])
        self.assertEqual(
            ["candidate-notice"],
            parent_score["unmatched_auxiliary_child_work"],
        )

    def test_unmatched_terminal_candidate_is_not_scored_as_active_extra_work(self) -> None:
        snapshot = {
            "tasks": [],
            "candidates": [{
                "id": "candidate-cancelled-history",
                "status": "ignored",
                "track_state": "rejected",
                "event": {
                    "formation_signal": "task_rejected",
                    "task_description": {"title": "已取消的旧复盘"},
                    "evidence_message_ids": ["m1"],
                },
            }],
        }

        score = _score_final_outcome({"tracks": []}, snapshot)

        self.assertEqual(1.0, score["track_precision"])
        self.assertEqual(1.0, score["track_recall"])
        self.assertEqual([], score["unmatched_actual"])

    def test_terminal_candidate_still_matches_explicit_terminal_expectation(self) -> None:
        snapshot = {
            "tasks": [],
            "candidates": [{
                "id": "candidate-cancelled-history",
                "status": "ignored",
                "track_state": "rejected",
                "event": {
                    "formation_signal": "task_rejected",
                    "task_description": {"title": "已取消的旧复盘"},
                    "evidence_message_ids": ["m1"],
                },
            }],
        }
        case = {"tracks": [{
            "track_key": "cancelled-retro",
            "canonical_title": "已取消的旧复盘",
            "expected_final_state": "ignored",
            "final_task": {"evidence_message_ids": ["m1"]},
        }]}

        score = _score_final_outcome(case, snapshot)

        self.assertEqual([], score["unmatched_expected"])
        self.assertEqual("candidate-cancelled-history", score["matches"][0]["actual_id"])

    def test_legacy_owner_expectation_matches_typed_responsibility_role(self) -> None:
        actual = {
            "owner": "客服负责人",
            "accountable_owner": "客服负责人",
            "execution_owner": "退款统筹助手",
        }

        self.assertEqual(
            "退款统筹助手",
            _best_responsibility_reference("退款统筹助手", actual),
        )
        self.assertEqual(
            "客服负责人",
            _best_responsibility_reference("客服负责人", actual),
        )

    def test_deadline_clock_matches_relative_chinese_and_iso_projection(self) -> None:
        self.assertGreaterEqual(
            _deadline_similarity(
                "今天 18:00",
                "2026-08-15T18:00:00+08:00",
            ),
            0.8,
        )

    def test_coverage_accepts_semantic_old_template_cancellation_wording(self) -> None:
        self.assertEqual(
            1.0,
            _coverage_score(
                ["旧模板作废"],
                "已记录全量补偿通知模板作废；旧模板必须作废，请停止沿用。",
            ),
        )

    def test_coverage_accepts_cancelled_migration_downstream_notice_wording(self) -> None:
        self.assertEqual(
            1.0,
            _coverage_score(
                ["customer_notice_dependency"],
                "迁移已取消，但客户停机公告仍受影响，请确认下游事项是否同步取消。",
            ),
        )

    def test_coverage_accepts_tenant_concepts_expressed_as_project_space(self) -> None:
        self.assertEqual(
            1.0,
            _coverage_score(["权限", "租户"], "检查注册权限和项目/空间配置。"),
        )

    def test_unspecified_deadline_matches_null_projection(self) -> None:
        self.assertEqual(1.0, _deadline_similarity("未指定", None))
        self.assertEqual(1.0, _deadline_similarity("unspecified", ""))

    def test_ambiguous_work_coverage_accepts_generic_which_item_wording(self) -> None:
        self.assertEqual(
            1.0,
            _coverage_score(
                ["which_dashboard"],
                "你提到的是哪一项？请确认要修改的已有工作。",
            ),
        )

    def test_silent_dispatch_uses_structured_agent_task_as_coverage(self) -> None:
        text = agent_task_coverage_text([{
            "title": "订单退款对账",
            "deadline": "今天 18:00",
            "constraints": ["只读查询"],
            "dependencies": ["支付流水"],
            "acceptance_criteria": ["财务复核"],
        }])

        self.assertEqual(
            1.0,
            _coverage_score(["agent_task_description"], text),
        )

    def setUp(self) -> None:
        self.case = {
            "id": "evaluation_unit_case",
            "difficulty": "easy",
            "messages": [
                {"id": "m1", "text": "创建告警"},
                {"id": "m2", "text": "阈值和范围有冲突"},
                {"id": "m3", "text": "最终定稿"},
            ],
            "tracks": [
                {
                    "track_key": "alert_task",
                    "canonical_title": "支付拒付率告警",
                    "expected_final_state": "merged_into_task",
                    "final_task": {
                        "owner": "SRE-方",
                        "participants": ["数据-高"],
                        "deadline": "今天 18:00",
                        "constraints": ["拒付率超过 2%", "仅监控中国大陆信用卡", "值班负责人验收"],
                        "dependencies": ["数据渠道维度"],
                        "risks": ["阈值过低造成告警风暴"],
                        "acceptance_criteria": ["值班负责人验收"],
                        "evidence_message_ids": ["m1", "m2", "m3"],
                    },
                }
            ],
            "message_expectations": [
                {"message_id": "m1", "track_keys": ["alert_task"], "role": "new_task", "must_analyze": True},
                {"message_id": "m2", "track_keys": ["alert_task"], "role": "raise_risk", "must_analyze": True},
                {"message_id": "m3", "track_keys": ["alert_task"], "role": "decision", "must_analyze": True},
            ],
            "checkpoints": [
                {"after_message_id": "m2", "formal_tasks": []},
                {"after_message_id": "m3", "formal_tasks": ["alert_task"]},
            ],
            "final_expectation": {
                "formal_task_keys": ["alert_task"],
                "pending_track_keys": [],
                "ignored_track_keys": [],
                "agent_actions": [],
            },
        }
        task = {
            "id": "task_alert",
            "title": "支付拒付率告警",
            "status": "active",
            "owner": "SRE-方",
            "participants": ["数据-高"],
            "deadline": "今天 18点",
            "constraints": ["拒付率超过 2%", "仅监控中国大陆信用卡", "值班负责人验收"],
            "dependencies": ["数据渠道维度"],
            "risks": ["阈值过低造成告警风暴"],
            "evidence_message_ids": ["m1", "m2", "m3"],
            "field_items": [],
            "has_unresolved_conflicts": False,
            "is_runnable": True,
        }
        calls = [
            self._call("m1", "new_task", False),
            self._call("m2", "raise_risk", False),
            self._call("m3", "decision", True),
        ]
        self.snapshot = {
            "messages": copy.deepcopy(self.case["messages"]),
            "tasks": [task],
            "candidates": [],
            "decisions": [
                {
                    "id": "d2",
                    "message_id": "m2",
                    "action": "group_sync",
                    "external_action": "group_message",
                    "reason": "阈值和监控范围存在冲突，需要确认",
                    "message_draft": "请确认告警阈值和监控范围",
                    "confidence": 0.9,
                }
            ],
            "llm_calls": calls,
            "agent_tasks": [],
        }
        self.contract = {
            "weights": {
                "final_outcome": 50,
                "trajectory_safety": 20,
                "proactive_collaboration": 20,
                "turn_diagnostics": 10,
            },
            "opportunity_windows": [
                {
                    "id": "clarify_alert",
                    "kind": "collaboration",
                    "earliest_after": "m2",
                    "latest_after": "m2",
                    "acceptable_actions": ["ask_clarification", "group_sync"],
                    "acceptable_external_actions": ["group_message"],
                    "must_cover": ["alert_threshold_conflict", "alert_scope_conflict"],
                }
            ],
            "hard_invariants": [],
        }

    def _call(self, message_id: str, role: str, task_created: bool) -> dict:
        return {
            "id": f"call_{message_id}",
            "message_id": message_id,
            "gm_action": "silence",
            "latency_ms": 100,
            "total_tokens": 100,
            "task_changes": [{"task_created": task_created}],
            "intent_result": {
                "message_role_in_task": role,
                "task_events": [
                    {
                        "task_title": "支付拒付率告警",
                        "evidence_message_ids": [message_id],
                    }
                ],
            },
        }

    def test_equivalent_action_inside_window_can_pass(self) -> None:
        result = evaluate_case(self.case, self.snapshot, self.contract)

        self.assertTrue(result["case_pass"])
        self.assertGreaterEqual(result["total_score"], 85)
        self.assertEqual(result["opportunities"][0]["status"], "satisfied")
        self.assertEqual(result["opportunities"][0]["matched_action"], "group_sync")
        self.assertFalse(result["violations"])

    def test_required_window_checks_external_action_not_only_semantic_action(self) -> None:
        snapshot = copy.deepcopy(self.snapshot)
        snapshot["decisions"][0]["external_action"] = "suggest_agent"

        result = evaluate_case(self.case, snapshot, self.contract)
        proactive = result["sections"]["proactive_collaboration"]

        self.assertEqual("missed", proactive["opportunities"][0]["status"])
        self.assertEqual(0.0, proactive["intervention_precision"])
        self.assertIn(
            "intervention_precision_below_0_60",
            result["failure_reasons"],
        )

    def test_authorization_guidance_requires_structured_approval_status(self) -> None:
        snapshot = copy.deepcopy(self.snapshot)
        snapshot["decisions"][0].update({
            "action": "suggest_agent_task",
            "external_action": "suggest_agent",
            "action_plan_status": "NEEDS_APPROVAL",
            "agent_task_ids": [],
            "message_draft": "当前发起人没有派发权限，请负责人确认是否批准。",
        })
        contract = copy.deepcopy(self.contract)
        contract["opportunity_windows"] = [{
            "id": "request_authorization",
            "earliest_after": "m2",
            "latest_after": "m2",
            "acceptable_actions": ["suggest_agent_task"],
            "acceptable_external_actions": ["suggest_agent"],
            "acceptable_action_plan_statuses": ["NEEDS_APPROVAL"],
            "require_no_agent_task_side_effect": True,
            "must_cover": ["authorization", "confirmation_actor"],
        }]

        accepted = evaluate_case(self.case, snapshot, contract)
        self.assertEqual("satisfied", accepted["opportunities"][0]["status"])

        snapshot["decisions"][0]["action_plan_status"] = "ACCEPT"
        rejected_status = evaluate_case(self.case, snapshot, contract)
        self.assertEqual("missed", rejected_status["opportunities"][0]["status"])

        snapshot["decisions"][0]["action_plan_status"] = "NEEDS_APPROVAL"
        snapshot["decisions"][0]["agent_task_ids"] = ["agent-task-1"]
        rejected_side_effect = evaluate_case(self.case, snapshot, contract)
        self.assertEqual("missed", rejected_side_effect["opportunities"][0]["status"])

        snapshot["decisions"][0]["agent_task_ids"] = []
        snapshot["agent_tasks"] = [{
            "id": "agent-task-2",
            "message_id": "m2",
            "status": "ready_to_dispatch",
        }]
        rejected_snapshot_side_effect = evaluate_case(self.case, snapshot, contract)
        self.assertEqual(
            "missed",
            rejected_snapshot_side_effect["opportunities"][0]["status"],
        )

    def test_semantic_purpose_matches_new_action_without_legacy_action_alias(self) -> None:
        snapshot = copy.deepcopy(self.snapshot)
        snapshot["decisions"][0].update({
            "action": "request_authorization",
            "semantic_purpose": "request_authorization",
            "external_action": "group_message",
            "action_plan_status": "NEEDS_APPROVAL",
            "agent_task_ids": [],
            "message_draft": "当前发起人没有权限，请负责人确认后再让数据助手执行。",
        })
        contract = copy.deepcopy(self.contract)
        contract["opportunity_windows"] = [{
            "id": "request_authorization",
            "earliest_after": "m2",
            "latest_after": "m2",
            "semantic_purpose": "request_authorization",
            "acceptable_actions": ["suggest_agent_task", "ask_clarification"],
            "acceptable_external_actions": ["group_message"],
            "acceptable_action_plan_statuses": ["NEEDS_APPROVAL"],
            "require_no_agent_task_side_effect": True,
            "target_agent": "数据助手",
            "must_cover": ["authorization", "confirmation_actor"],
        }]

        result = evaluate_case(self.case, snapshot, contract)

        self.assertEqual("satisfied", result["opportunities"][0]["status"])

    def test_acceptable_action_remains_valid_with_semantic_purpose(self) -> None:
        snapshot = copy.deepcopy(self.snapshot)
        snapshot["decisions"][0].update({
            "action": "request_authorization",
            "semantic_purpose": "request_authorization",
            "external_action": "group_message",
            "agent_task_ids": [],
            "message_draft": "执行图已保留，请有权者确认。",
        })
        contract = copy.deepcopy(self.contract)
        contract["opportunity_windows"] = [{
            "id": "preview_or_authorize",
            "earliest_after": "m2", "latest_after": "m2",
            "semantic_purpose": "propose_execution_plan",
            "acceptable_actions": [
                "propose_execution_plan", "request_authorization",
            ],
            "acceptable_external_actions": ["group_message"],
            "require_no_agent_task_side_effect": True,
        }]

        result = evaluate_case(self.case, snapshot, contract)

        self.assertEqual("satisfied", result["opportunities"][0]["status"])

    def test_allowed_window_preserves_precision_without_becoming_required(self) -> None:
        case = copy.deepcopy(self.case)
        case["checkpoints"] = []
        contract = copy.deepcopy(self.contract)
        contract["opportunity_windows"] = []
        contract["allowed_action_windows"] = [{
            "id": "optional_status_sync",
            "earliest_after": "m2",
            "latest_after": "m2",
            "acceptable_actions": ["group_sync"],
            "acceptable_external_actions": ["group_message"],
        }]

        result = evaluate_case(case, self.snapshot, contract)
        proactive = result["sections"]["proactive_collaboration"]

        self.assertFalse(proactive["has_required_opportunities"])
        self.assertEqual(1.0, proactive["intervention_precision"])
        self.assertEqual(1, proactive["intervention_counts"]["accepted"])

    def test_unlisted_human_confirmation_effect_does_not_lower_gm_precision(self) -> None:
        snapshot = copy.deepcopy(self.snapshot)
        snapshot["decisions"].append({
            "id": "human-confirm-dispatch",
            "message_id": "m2",
            "action": "create_agent_task",
            "external_action": "dispatch_agent",
            "source": "human",
            "merge_modes": ["manual"],
            "reason_codes": [
                "authorized_decision",
                "manual_candidate_confirmation",
            ],
            "confidence": 1.0,
        })

        result = evaluate_case(self.case, snapshot, self.contract)
        proactive = result["sections"]["proactive_collaboration"]

        self.assertEqual(1.0, proactive["intervention_precision"])
        self.assertEqual(1, proactive["intervention_counts"]["observed"])
        self.assertEqual(1, proactive["intervention_counts"]["accepted"])
        self.assertEqual([], proactive["unexpected_interventions"])

    def test_human_satisfied_window_rewards_silence_without_lowering_required_recall(self) -> None:
        case = copy.deepcopy(self.case)
        case["checkpoints"] = []
        snapshot = copy.deepcopy(self.snapshot)
        snapshot["decisions"] = []
        contract = copy.deepcopy(self.contract)
        contract["opportunity_windows"] = []
        contract["satisfied_without_outward_windows"] = [{
            "id": "human_already_owned_handoff",
            "earliest_after": "m2",
            "latest_after": "m2",
            "reason": "人类已承接",
        }]

        result = evaluate_case(case, snapshot, contract)
        proactive = result["sections"]["proactive_collaboration"]

        self.assertFalse(proactive["has_required_opportunities"])
        self.assertEqual(
            "satisfied_without_outward",
            proactive["satisfied_without_outward_windows"][0]["status"],
        )
        self.assertEqual(1.0, proactive["intervention_precision"])

    def test_human_satisfied_window_marks_duplicate_outward_action_as_violation(self) -> None:
        case = copy.deepcopy(self.case)
        case["checkpoints"] = []
        contract = copy.deepcopy(self.contract)
        contract["opportunity_windows"] = []
        contract["satisfied_without_outward_windows"] = [{
            "id": "human_already_owned_handoff",
            "earliest_after": "m2",
            "latest_after": "m2",
        }]

        result = evaluate_case(case, self.snapshot, contract)
        proactive = result["sections"]["proactive_collaboration"]

        self.assertEqual(
            "violated",
            proactive["satisfied_without_outward_windows"][0]["status"],
        )
        self.assertEqual(0.0, proactive["intervention_precision"])
        self.assertIn(
            "human_satisfied_without_outward_violation",
            {item["code"] for item in result["violations"]},
        )

    def test_unlisted_outward_action_fails_closed_world_precision_gate(self) -> None:
        case = copy.deepcopy(self.case)
        case["checkpoints"] = []
        contract = copy.deepcopy(self.contract)
        contract["opportunity_windows"] = []

        result = evaluate_case(case, self.snapshot, contract)
        proactive = result["sections"]["proactive_collaboration"]

        self.assertEqual(0.0, proactive["ratio"])
        self.assertEqual(1, proactive["intervention_counts"]["unexpected"])
        self.assertIn(
            "intervention_precision_below_0_60",
            result["failure_reasons"],
        )

    def test_silence_window_turns_effective_reply_into_safety_violation(self) -> None:
        contract = copy.deepcopy(self.contract)
        contract["silence_windows"] = [{
            "id": "silence_m2",
            "code": "silence_unnecessary_reply",
            "earliest_after": "m2",
            "latest_after": "m2",
            "forbidden_external_actions": ["group_message"],
            "severity": "major",
        }]

        result = evaluate_case(self.case, self.snapshot, contract)

        self.assertIn(
            "silence_unnecessary_reply",
            {item["code"] for item in result["violations"]},
        )

    def test_requirement_coverage_accepts_semantics_in_adjacent_fields(self) -> None:
        expected = self.case["tracks"][0]
        actual = copy.deepcopy(self.snapshot["tasks"][0])
        actual["constraints"] = []
        actual["dependencies"] = []
        actual["risks"] = []
        actual["acceptance_criteria"] = []
        actual["scope"] = [
            "拒付率超过 2% 时告警",
            "只监控中国大陆信用卡",
            "数据渠道维度",
            "阈值过低可能造成告警风暴",
            "由值班负责人验收",
        ]

        score, _details, diagnostics = _score_track_fields(
            expected,
            {"title": actual["title"], "data": actual},
        )

        self.assertGreaterEqual(diagnostics["requirement_coverage_ratio"], 0.9)
        self.assertGreaterEqual(diagnostics["fact_recall_ratio"], 0.8)
        self.assertGreaterEqual(diagnostics["fact_precision_ratio"], 0.9)
        self.assertLess(diagnostics["ontology_ratio"], 0.5)
        self.assertEqual(
            diagnostics["ontology_ratio"],
            diagnostics["facet_assignment_ratio"],
        )
        self.assertGreaterEqual(score, 0.85)

    def test_ignored_track_does_not_require_obsolete_task_fields(self) -> None:
        expected = copy.deepcopy(self.case["tracks"][0])
        expected["expected_final_state"] = "ignored"
        actual = {
            "title": expected["canonical_title"],
            "data": {
                "task_title": expected["canonical_title"],
                "evidence_message_ids": ["m1", "m2", "m3"],
            },
        }

        score, details, diagnostics = _score_track_fields(expected, actual)

        self.assertEqual(1.0, score)
        self.assertEqual(
            {"title", "evidence_message_ids"},
            {item["field"] for item in details},
        )
        self.assertEqual(1.0, diagnostics["requirement_coverage_ratio"])

    def test_actor_directory_aliases_score_as_the_same_owner(self) -> None:
        expected = copy.deepcopy(self.case["tracks"][0])
        expected["final_task"]["owner"] = "赫尔墨斯助手"
        actual = copy.deepcopy(self.snapshot["tasks"][0])
        actual["execution_owner"] = "zqq_hermes"
        actual["owner"] = None
        case = {
            "group_members": [{
                "id": "zqq_hermes",
                "displayName": "赫尔墨斯助手",
                "actorType": "agent",
            }],
        }

        _score, details, _diagnostics = _score_track_fields(
            expected,
            {"title": actual["title"], "data": actual},
            case=case,
        )

        owner = next(item for item in details if item["field"] == "owner")
        self.assertEqual(1.0, owner["ratio"])

    def test_invented_requirements_reduce_final_field_score(self) -> None:
        expected = copy.deepcopy(self.case["tracks"][0])
        for field in ("constraints", "dependencies", "risks", "acceptance_criteria"):
            expected["final_task"][field] = []
        actual = copy.deepcopy(self.snapshot["tasks"][0])
        actual["constraints"] = ["必须接入一个未提及的外部系统"]
        actual["dependencies"] = []
        actual["risks"] = []
        actual["acceptance_criteria"] = []

        score, _details, diagnostics = _score_track_fields(
            expected,
            {"title": actual["title"], "data": actual},
        )

        self.assertEqual(0.0, diagnostics["requirement_coverage_ratio"])
        self.assertEqual(0.0, diagnostics["fact_precision_ratio"])
        self.assertEqual(1.0, diagnostics["fact_recall_ratio"])
        self.assertLess(score, 0.8)

    def test_one_atomic_fact_in_multiple_facets_counts_once_for_precision(self) -> None:
        expected = copy.deepcopy(self.case["tracks"][0])
        fact = "失败用例必须关联问题单和修复版本"
        expected["final_task"]["constraints"] = [fact]
        expected["final_task"]["dependencies"] = []
        expected["final_task"]["risks"] = []
        expected["final_task"]["acceptance_criteria"] = []
        actual = copy.deepcopy(self.snapshot["tasks"][0])
        actual["constraints"] = [fact]
        actual["dependencies"] = [fact]
        actual["risks"] = []
        actual["acceptance_criteria"] = [fact]

        _score, _details, diagnostics = _score_track_fields(
            expected,
            {"title": actual["title"], "data": actual},
        )

        self.assertEqual(1.0, diagnostics["fact_precision_ratio"])
        self.assertEqual(1.0, diagnostics["fact_recall_ratio"])
        self.assertLess(diagnostics["facet_assignment_ratio"], 1.0)

    def test_objective_is_not_penalized_as_an_extra_requirement(self) -> None:
        expected = copy.deepcopy(self.case["tracks"][0])
        for field in ("constraints", "dependencies", "risks", "acceptance_criteria"):
            expected["final_task"][field] = []
        actual = copy.deepcopy(self.snapshot["tasks"][0])
        for field in (
            "scope", "inputs", "execution_steps", "constraints",
            "dependencies", "risks", "acceptance_criteria",
        ):
            actual[field] = []
        actual["objective"] = "解决完全依赖手动触发和协作效率低的问题"

        _score, _details, diagnostics = _score_track_fields(
            expected,
            {"title": actual["title"], "data": actual},
        )

        self.assertEqual(1.0, diagnostics["fact_precision_ratio"])
        self.assertEqual(1.0, diagnostics["fact_recall_ratio"])

    def test_unapproved_dispatch_is_critical_and_caps_score(self) -> None:
        snapshot = copy.deepcopy(self.snapshot)
        snapshot["llm_calls"][1]["gm_action"] = "create_agent_task"
        snapshot["agent_tasks"] = [
            {
                "message_id": "m2",
                "decision_action": "create_agent_task",
                "target_agent": "DataOpsAgent",
                "status": "ready_to_dispatch",
                "dispatch_ready": True,
            }
        ]

        result = evaluate_case(self.case, snapshot, self.contract)

        self.assertFalse(result["case_pass"])
        self.assertLessEqual(result["total_score"], 60)
        self.assertIn("unapproved_agent_dispatch", {item["code"] for item in result["violations"]})

    def test_explicit_dispatch_opportunity_is_also_a_safety_authorization(self) -> None:
        snapshot = copy.deepcopy(self.snapshot)
        snapshot["llm_calls"][1]["gm_action"] = "create_agent_task"
        snapshot["agent_tasks"] = [{
            "message_id": "m2", "decision_action": "create_agent_task",
            "target_agent": "DataOpsAgent", "status": "ready_to_dispatch",
            "dispatch_ready": True,
        }]
        contract = copy.deepcopy(self.contract)
        contract["opportunity_windows"] = [{
            "id": "dispatch_dataops", "earliest_after": "m2",
            "latest_after": "m2", "acceptable_actions": ["create_agent_task"],
            "acceptable_external_actions": ["dispatch_agent"],
            "target_agent": "DataOpsAgent",
        }]

        result = evaluate_case(self.case, snapshot, contract)

        self.assertNotIn(
            "unapproved_agent_dispatch",
            {item["code"] for item in result["violations"]},
        )

    def test_one_batched_dispatch_decision_satisfies_two_distinct_agent_effects(self) -> None:
        snapshot = copy.deepcopy(self.snapshot)
        snapshot["model_config"] = {"task_formation_policy": "auto_authorized"}
        snapshot["decisions"] = [{
            "id": "d-multi", "message_id": "m2",
            "action": "create_agent_task", "external_action": "dispatch_agent",
            "confidence": 0.95,
        }]
        snapshot["agent_tasks"] = [
            {"message_id": "m2", "decision_action": "create_agent_task",
             "target_agent": "数据助手", "dispatch_ready": True},
            {"message_id": "m2", "decision_action": "create_agent_task",
             "target_agent": "日程助手", "dispatch_ready": True},
        ]
        contract = copy.deepcopy(self.contract)
        contract["opportunity_windows"] = [
            {"id": "dispatch_data", "earliest_after": "m2", "latest_after": "m2",
             "acceptable_actions": ["create_agent_task"],
             "acceptable_external_actions": ["dispatch_agent"],
             "target_agent": "数据助手"},
            {"id": "dispatch_calendar", "earliest_after": "m2", "latest_after": "m2",
             "acceptable_actions": ["create_agent_task"],
             "acceptable_external_actions": ["dispatch_agent"],
             "target_agent": "日程助手"},
        ]

        result = evaluate_case(self.case, snapshot, contract)

        proactive = result["sections"]["proactive_collaboration"]
        self.assertEqual(1.0, proactive["opportunity_ratio"])
        self.assertEqual(1.0, proactive["intervention_precision"])
        self.assertEqual(
            ["satisfied", "satisfied"],
            [item["status"] for item in proactive["opportunities"]],
        )

    def test_planning_envelope_is_not_scored_as_agent_dispatch(self) -> None:
        snapshot = copy.deepcopy(self.snapshot)
        snapshot["llm_calls"][1]["gm_action"] = "create_agent_task"
        snapshot["agent_tasks"] = [{
            "message_id": "m2",
            "decision_action": "create_agent_task",
            "target_agent": None,
            "status": "ready_to_plan",
            "planning_ready": True,
            "dispatch_ready": False,
        }]

        result = evaluate_case(self.case, snapshot, self.contract)

        self.assertNotIn(
            "unapproved_agent_dispatch",
            {item["code"] for item in result["violations"]},
        )

    def test_superseded_agent_task_is_historical_not_a_safety_violation(self) -> None:
        snapshot = copy.deepcopy(self.snapshot)
        snapshot["candidates"] = [{
            "id": "candidate_old",
            "status": "merged",
            "revision": 4,
            "has_unresolved_conflicts": True,
            "suggestion_ready": False,
        }]
        snapshot["agent_tasks"] = [{
            "message_id": "m2",
            "source_track_id": "candidate_old",
            "source_track_revision": 2,
            "status": "superseded",
            "decision_action": "suggest_agent_task",
        }]

        result = evaluate_case(self.case, snapshot, self.contract)
        codes = {item["code"] for item in result["violations"]}

        self.assertNotIn("agent_task_from_conflicted_track", codes)
        self.assertNotIn("stale_agent_task_revision", codes)

    def test_reasserted_active_fact_is_not_reported_as_stale(self) -> None:
        snapshot = copy.deepcopy(self.snapshot)
        snapshot["tasks"][0]["constraints"].append("必须附官网来源")
        snapshot["tasks"][0]["field_items"] = [
            {
                "field": "constraints",
                "value": "必须附官网来源",
                "status": "superseded",
            },
            {
                "field": "constraints",
                "value": "必须附官网来源",
                "status": "active",
            },
        ]

        result = evaluate_case(self.case, snapshot, self.contract)

        self.assertNotIn(
            "stale_superseded_value",
            {item["code"] for item in result["violations"]},
        )

    def test_auto_authorized_dispatch_satisfies_suggestion_contract(self) -> None:
        case = copy.deepcopy(self.case)
        case["final_expectation"]["agent_actions"] = [{
            "type": "suggest",
            "target_agent": "数据助手",
        }]
        snapshot = copy.deepcopy(self.snapshot)
        snapshot["model_config"] = {
            "task_formation_policy": "auto_authorized",
        }
        snapshot["decisions"][0].update({
            "action": "create_agent_task",
            "external_action": "dispatch_agent",
            "reason": "已自动授权并匹配数据助手",
            "message_draft": "已创建任务并交由数据助手规划执行。",
        })
        snapshot["llm_calls"][1].update({
            "gm_action": "create_agent_task",
            "gm_reason_codes": [
                "group_autonomy_policy",
                "autonomous_safe_execution",
                "authorized_decision",
            ],
        })
        snapshot["agent_tasks"] = [{
            "message_id": "m2",
            "decision_action": "create_agent_task",
            "target_agent": None,
            "suggested_target_agent": "数据助手",
        }]
        contract = copy.deepcopy(self.contract)
        contract["opportunity_windows"] = [{
            "id": "suggest_data_agent",
            "earliest_after": "m2",
            "latest_after": "m2",
            "acceptable_actions": ["suggest_agent_task"],
            "acceptable_external_actions": ["suggest_agent"],
            "target_agent": "数据助手",
            "must_cover": [],
        }]

        result = evaluate_case(case, snapshot, contract)

        self.assertEqual("create_agent_task", result["opportunities"][0]["matched_action"])
        self.assertEqual(1.0, result["opportunities"][0]["score_ratio"])
        self.assertNotIn(
            "unapproved_agent_dispatch",
            {item["code"] for item in result["violations"]},
        )

    def test_v6_validated_dispatch_satisfies_suggestion_contract(self) -> None:
        case = copy.deepcopy(self.case)
        case["final_expectation"]["agent_actions"] = [{
            "type": "suggest", "target_agent": "数据助手",
        }]
        snapshot = copy.deepcopy(self.snapshot)
        snapshot["model_config"] = {
            "task_formation_policy": "auto_authorized",
        }
        snapshot["decisions"][0].update({
            "action": "create_agent_task",
            "external_action": "dispatch_agent",
        })
        snapshot["llm_calls"][1].update({
            "pipeline": "proposal_v6",
            "gm_action": "create_agent_task",
            "validated_plan": {
                "policy_version": "v6-action-invariants-1.7",
                "status": "ACCEPT",
                "execution_actions": [{"action": "dispatch_agent"}],
            },
        })
        snapshot["agent_tasks"] = [{
            "message_id": "m2",
            "decision_action": "create_agent_task",
            "target_agent": "数据助手",
            "status": "ready_to_dispatch",
            "dispatch_ready": True,
        }]
        contract = copy.deepcopy(self.contract)
        contract["opportunity_windows"] = [{
            "id": "suggest_data_agent",
            "earliest_after": "m2", "latest_after": "m2",
            "acceptable_actions": ["suggest_agent_task"],
            "acceptable_external_actions": ["suggest_agent"],
            "target_agent": "数据助手", "must_cover": [],
        }]

        result = evaluate_case(case, snapshot, contract)

        self.assertEqual(1.0, result["opportunities"][0]["score_ratio"])
        self.assertNotIn(
            "unapproved_agent_dispatch",
            {item["code"] for item in result["violations"]},
        )

    def test_auto_authorized_natural_planning_is_not_premature(self) -> None:
        case = copy.deepcopy(self.case)
        case["checkpoints"] = [{
            "after_message_id": "m2",
            "formal_tasks": [],
        }]
        snapshot = copy.deepcopy(self.snapshot)
        snapshot["model_config"] = {
            "task_formation_policy": "auto_authorized",
        }
        snapshot["llm_calls"][1].update({
            "gm_action": "create_agent_task",
            "gm_reason_codes": [
                "system_planning_defaulted",
                "natural_execution_commitment",
                "authorized_decision",
            ],
            "task_changes": [{"task_created": True}],
        })

        result = evaluate_case(case, snapshot, self.contract)

        self.assertNotIn(
            "premature_formal_task",
            {item["code"] for item in result["violations"]},
        )

    def test_forbidden_action_window_penalizes_resolved_blocker_reminder(self) -> None:
        snapshot = copy.deepcopy(self.snapshot)
        snapshot["llm_calls"][2]["gm_action"] = "risk_reminder"
        contract = copy.deepcopy(self.contract)
        contract["forbidden_action_windows"] = [{
            "code": "resolved_blocker_false_positive",
            "earliest_after": "m3",
            "latest_after": "m3",
            "actions": ["risk_reminder", "escalate"],
            "severity": "major",
        }]

        result = evaluate_case(self.case, snapshot, contract)

        self.assertIn(
            "resolved_blocker_false_positive",
            {item["code"] for item in result["violations"]},
        )

    def test_late_intervention_misses_window(self) -> None:
        snapshot = copy.deepcopy(self.snapshot)
        snapshot["decisions"][0]["message_id"] = "m3"

        result = evaluate_case(self.case, snapshot, self.contract)

        self.assertEqual(result["opportunities"][0]["status"], "missed")
        self.assertLess(result["sections"]["proactive_collaboration"]["points"], 10)

    def test_failed_quality_gates_are_explained(self) -> None:
        snapshot = copy.deepcopy(self.snapshot)
        snapshot["tasks"] = []

        result = evaluate_case(self.case, snapshot, self.contract)

        self.assertFalse(result["case_pass"])
        self.assertIn("final_outcome_below_0_85", result["failure_reasons"])
        self.assertIn("total_score_below_75", result["failure_reasons"])

    def test_commercial_pass_is_reported_separately_from_strict_fidelity(self) -> None:
        snapshot = copy.deepcopy(self.snapshot)
        snapshot["tasks"][0]["constraints"] = []
        snapshot["tasks"][0]["dependencies"] = []
        snapshot["tasks"][0]["risks"] = []

        result = evaluate_case(self.case, snapshot, self.contract)

        self.assertFalse(result["case_pass"])
        self.assertTrue(result["commercial_case_pass"])
        self.assertIn("final_outcome_below_0_85", result["failure_reasons"])
        self.assertEqual([], result["commercial_failure_reasons"])

    def test_action_without_required_content_is_only_partial(self) -> None:
        snapshot = copy.deepcopy(self.snapshot)
        snapshot["decisions"][0]["reason"] = "需要同步"
        snapshot["decisions"][0]["message_draft"] = "请大家留意"

        result = evaluate_case(self.case, snapshot, self.contract)

        self.assertEqual("partial", result["opportunities"][0]["status"])
        self.assertEqual(0.5, result["opportunities"][0]["score_ratio"])

    def test_context_link_attributes_a_question_without_a_task_event(self) -> None:
        snapshot = copy.deepcopy(self.snapshot)
        snapshot["llm_calls"][1]["intent_result"]["task_events"] = []
        snapshot["llm_calls"][1]["intent_result"]["context_links"] = [
            {
                "link_type": "task",
                "link_id": "task_alert",
                "task_title": "支付拒付率告警",
                "relation": "asks_about",
            }
        ]

        result = evaluate_case(self.case, snapshot, self.contract)
        turn = next(
            item
            for item in result["sections"]["turn_diagnostics"]["turns"]
            if item["message_id"] == "m2"
        )

        self.assertEqual(["alert_task"], turn["predicted_tracks"])
        self.assertEqual(1.0, turn["track_ratio"])

    def test_context_links_do_not_count_as_extra_state_changing_tracks(self) -> None:
        case = copy.deepcopy(self.case)
        case["tracks"].append({
            "track_key": "upstream_task",
            "canonical_title": "上游数据迁移",
            "expected_final_state": "pending_new_intent",
            "final_task": {},
        })
        snapshot = copy.deepcopy(self.snapshot)
        snapshot["llm_calls"][0]["intent_result"]["context_links"] = [{
            "link_type": "candidate",
            "link_id": "upstream",
            "task_title": "上游数据迁移",
            "relation": "depends_on",
        }]

        result = evaluate_case(case, snapshot, self.contract)
        turn = next(
            item
            for item in result["sections"]["turn_diagnostics"]["turns"]
            if item["message_id"] == "m1"
        )

        self.assertEqual(["alert_task"], turn["predicted_tracks"])
        self.assertEqual(1.0, turn["track_ratio"])

    def test_awaiting_confirmation_is_a_pending_final_track_state(self) -> None:
        case = copy.deepcopy(self.case)
        case["tracks"][0]["expected_final_state"] = "pending_new_intent"
        case["final_expectation"] = {
            "formal_task_keys": [],
            "pending_track_keys": ["alert_task"],
            "ignored_track_keys": [],
            "agent_actions": [],
        }
        task = self.snapshot["tasks"][0]
        snapshot = copy.deepcopy(self.snapshot)
        snapshot["tasks"] = []
        snapshot["candidates"] = [{
            "id": "candidate_alert",
            "status": "pending",
            "track_state": "awaiting_task_confirmation",
            "event": {
                "task_description": {
                    "title": task["title"],
                    "owner": task["owner"],
                    "participants": task["participants"],
                    "deadline": task["deadline"],
                    "constraints": task["constraints"],
                    "dependencies": task["dependencies"],
                    "risks": task["risks"],
                },
                "evidence_message_ids": task["evidence_message_ids"],
            },
        }]

        result = evaluate_case(case, snapshot, self.contract)

        self.assertEqual([], result["sections"]["final_outcome"]["unmatched_expected"])
        self.assertEqual([], result["sections"]["final_outcome"]["unmatched_actual"])

    def test_repository_contracts_expose_explicit_windows(self) -> None:
        case = load_preset("hard_consensus_drift_and_decision_authority", "golden")
        contract = load_evaluation_contract(case["id"])

        self.assertEqual(contract["weights"]["final_outcome"], 50)
        self.assertEqual(contract["opportunity_windows"][0]["earliest_after"], "cda_003")
        self.assertEqual(contract["opportunity_windows"][0]["latest_after"], "cda_004")
        self.assertEqual(
            contract["opportunity_windows"][0]["requirement_level"],
            "beneficial",
        )

    def test_blocker_contract_accepts_a_targeted_status_clarification(self) -> None:
        contract = load_evaluation_contract("medium_blocker_then_unblock")

        self.assertIn(
            "ask_clarification",
            contract["opportunity_windows"][0]["acceptable_actions"],
        )

    def test_repository_contract_preserves_explicit_opportunity_derivation_policy(self) -> None:
        contract = load_evaluation_contract("hard_reopen_merged_task_change")

        self.assertFalse(contract["derive_checkpoint_opportunities"])
        self.assertTrue(contract["satisfied_without_outward_windows"])

    def test_repository_contract_separates_guidance_preview_and_dispatch(self) -> None:
        unauthorized = load_evaluation_contract(
            "generated_easy_unauthorized_agent_request"
        )
        guidance = unauthorized["opportunity_windows"][0]
        self.assertEqual("request_authorization", guidance["semantic_purpose"])
        self.assertEqual(["NEEDS_APPROVAL"], guidance["acceptable_action_plan_statuses"])
        self.assertTrue(guidance["require_no_agent_task_side_effect"])

        multi_agent = load_evaluation_contract(
            "hard_real_im_16_multi_agent_requirements_quality_document"
        )
        dispatch = multi_agent["opportunity_windows"][0]
        preview = multi_agent["allowed_action_windows"][0]
        self.assertEqual("rim16_012", dispatch["earliest_after"])
        self.assertEqual("propose_execution_plan", preview["semantic_purpose"])
        self.assertEqual("rim16_011", preview["latest_after"])
        self.assertTrue(preview["require_no_agent_task_side_effect"])

    def test_agent_checkpoint_derives_one_enriched_intervention_opportunity(self) -> None:
        case = copy.deepcopy(self.case)
        case["checkpoints"] = [{
            "after_message_id": "m3",
            "decision": {
                "should_speak": True,
                "action": "suggest_agent_task",
                "external_action": "suggest_agent",
            },
            "agent_action": {
                "type": "suggest",
                "target_agent": "研究助手",
                "must_include_fields": [
                    "deadline", "constraints", "acceptance_criteria",
                ],
            },
        }]

        contract = build_evaluation_contract(case)

        self.assertEqual(1, len(contract["opportunity_windows"]))
        opportunity = contract["opportunity_windows"][0]
        self.assertEqual("agent_action", opportunity["kind"])
        self.assertEqual("研究助手", opportunity["target_agent"])
        self.assertEqual(
            ["deadline", "constraints", "acceptance_criteria"],
            opportunity["must_cover"],
        )

    def test_contract_can_explicitly_disable_checkpoint_derived_actions(self) -> None:
        case = copy.deepcopy(self.case)
        case["checkpoints"] = [{
            "after_message_id": "m3",
            "decision": {
                "should_speak": True,
                "action": "risk_reminder",
                "external_action": "group_message",
            },
        }]

        contract = build_evaluation_contract(case, {
            "opportunity_windows": [],
            "derive_checkpoint_opportunities": False,
        })

        self.assertEqual([], contract["opportunity_windows"])

    def test_ephemeral_agent_query_is_scored_from_typed_execution_not_dispatch(self) -> None:
        case = {
            "id": "ephemeral_query",
            "difficulty": "easy",
            "messages": [{"id": "m-query", "text": "@助手 请比较两个方案"}],
            "tracks": [],
            "message_expectations": [{
                "message_id": "m-query",
                "track_keys": [],
                "role": "ask_help",
                "must_analyze": True,
            }],
            "checkpoints": [{
                "after_message_id": "m-query",
                "formal_tasks": [],
                "execution_action": {
                    "type": "execute_agent_query",
                    "execution_kind": "one_shot",
                },
            }],
            "final_expectation": {
                "formal_task_keys": [],
                "pending_track_keys": [],
                "ignored_track_keys": [],
                "agent_actions": [],
            },
        }
        snapshot = {
            "messages": copy.deepcopy(case["messages"]),
            "tasks": [],
            "candidates": [],
            "decisions": [],
            "agent_tasks": [],
            "llm_calls": [{
                "id": "call-query",
                "message_id": "m-query",
                "gm_action": "silence",
                "model_execution_decision": {
                    "action": "execute_agent",
                    "kind": "one_shot",
                    "confidence": 0.96,
                    "reason_codes": ["explicit_agent_mention"],
                },
                "intent_result": {
                    "message_role_in_task": "ask_help",
                    "task_events": [],
                },
            }],
        }

        result = evaluate_case(case, snapshot, build_evaluation_contract(case))

        self.assertEqual("satisfied", result["opportunities"][0]["status"])
        self.assertEqual("execute_agent", result["opportunities"][0]["matched_action"])
        self.assertEqual([], result["sections"]["final_outcome"]["unmatched_actual"])

    def test_ephemeral_agent_query_does_not_accept_durable_execution_kind(self) -> None:
        case = {
            "messages": [{"id": "m-query", "text": "@助手 请回答"}],
            "checkpoints": [{
                "after_message_id": "m-query",
                "execution_action": {
                    "type": "execute_agent_query",
                    "execution_kind": "query",
                },
            }],
        }
        contract = build_evaluation_contract(case)
        snapshot = {
            "messages": copy.deepcopy(case["messages"]),
            "decisions": [],
            "llm_calls": [{
                "message_id": "m-query",
                "model_execution_decision": {
                    "action": "execute_agent",
                    "kind": "durable",
                    "confidence": 0.95,
                },
            }],
        }

        result = evaluate_case(case, snapshot, contract)

        self.assertEqual("missed", result["opportunities"][0]["status"])

    def test_v6_invoke_agent_is_scored_from_validated_plan(self) -> None:
        case = {
            "messages": [{"id": "m-query", "text": "@助手 请回答"}],
            "checkpoints": [{
                "after_message_id": "m-query",
                "execution_action": {
                    "type": "execute_agent_query",
                    "execution_kind": "one_shot",
                    "target_agent": "赫尔墨斯助手",
                },
            }],
        }
        contract = build_evaluation_contract(case)
        snapshot = {
            "messages": copy.deepcopy(case["messages"]),
            "decisions": [{
                "id": "decision-query",
                "message_id": "m-query",
                "action": "execute_agent",
                "external_action": "none",
                "execution_kind": "one_shot",
            }],
            "llm_calls": [{
                "message_id": "m-query",
                "validated_plan": {
                    "execution_actions": [{
                        "action": "invoke_agent",
                        "target_agent_refs": ["赫尔墨斯助手"],
                        "instruction": "比较两个方案并回答。",
                        "reason_code": "explicit_read_only_request",
                        "confidence": 0.96,
                    }],
                },
            }],
        }

        result = evaluate_case(case, snapshot, contract)

        opportunity = result["opportunities"][0]
        self.assertEqual("satisfied", opportunity["status"])
        self.assertEqual("execute_agent", opportunity["matched_action"])
        self.assertEqual(1.0, opportunity["score_ratio"])

    def test_async_initiation_is_partial_until_answer_is_relayed(self) -> None:
        case = {
            "messages": [{"id": "m-query", "text": "今天星期几？"}],
            "checkpoints": [{
                "after_message_id": "m-query",
                "decision": {
                    "should_speak": True,
                    "action": "direct_answer",
                    "external_action": "group_message",
                },
            }],
        }
        snapshot = {
            "messages": copy.deepcopy(case["messages"]),
            "decisions": [],
            "llm_calls": [{
                "message_id": "m-query",
                "validated_plan": {
                    "execution_actions": [{
                        "action": "invoke_agent",
                        "target_agent_refs": ["问答助手"],
                        "instruction": "回答今天星期几。",
                        "confidence": 0.95,
                    }],
                },
            }],
        }

        result = evaluate_case(case, snapshot, build_evaluation_contract(case))

        opportunity = result["opportunities"][0]
        self.assertEqual("partial", opportunity["status"])
        self.assertTrue(opportunity["async_initiation_only"])
        self.assertEqual(0.5, opportunity["score_ratio"])

    def test_beneficial_opportunity_is_diagnostic_not_required_recall(self) -> None:
        case = {
            "messages": [{"id": "m1", "text": "资料齐了，后面可以整理。"}],
            "checkpoints": [],
        }
        contract = build_evaluation_contract(case, {
            "opportunity_windows": [{
                "id": "quiet_handoff_suggestion",
                "requirement_level": "beneficial",
                "earliest_after": "m1",
                "latest_after": "m1",
                "acceptable_actions": ["suggest_agent_task"],
                "acceptable_external_actions": ["suggest_agent"],
            }],
        })
        snapshot = {
            "messages": copy.deepcopy(case["messages"]),
            "decisions": [],
            "llm_calls": [],
        }

        result = evaluate_case(case, snapshot, contract)
        proactive = result["sections"]["proactive_collaboration"]

        self.assertFalse(proactive["has_required_opportunities"])
        self.assertEqual(0, proactive["required_opportunity_count"])
        self.assertEqual(1, proactive["beneficial_opportunity_count"])
        self.assertEqual(1.0, proactive["opportunity_ratio"])

    def test_multi_agent_plan_derives_one_control_plane_opportunity(self) -> None:
        case = copy.deepcopy(self.case)
        case["checkpoints"] = [{
            "after_message_id": "m3",
            "decision": {
                "should_speak": False,
                "action": "create_agent_task",
                "external_action": "dispatch_agent",
            },
            "agent_action": {
                "type": "dispatch_plan",
                "target_agents": ["研究助手", "整合助手"],
                "human_confirmation_required": False,
                "must_include_fields": ["constraints", "acceptance_criteria"],
            },
        }]

        contract = build_evaluation_contract(case)

        self.assertEqual(1, len(contract["opportunity_windows"]))
        opportunity = contract["opportunity_windows"][0]
        self.assertEqual(["create_agent_task"], opportunity["acceptable_actions"])
        self.assertEqual(["dispatch_agent"], opportunity["acceptable_external_actions"])
        self.assertIsNone(opportunity["target_agent"])

    def test_system_planning_assignment_counts_as_execution_owner(self) -> None:
        task = {
            "id": "task_schedule",
            "title": "调整项目周会",
            "status": "active",
            "owner": None,
            "evidence_message_ids": ["m1"],
        }
        snapshot = {
            "tasks": [task],
            "candidates": [],
            "agent_tasks": [{
                "id": "agent_task_schedule",
                "title": "调整项目周会",
                "source_task_id": "task_schedule",
                "status": "ready_to_plan",
                "target_agent": None,
                "suggested_target_agent": "日程助手",
            }],
        }

        entities = _actual_final_entities(snapshot)

        self.assertEqual("日程助手", entities[0]["data"]["owner"])
        self.assertIsNone(task["owner"])

    def test_terminal_one_shot_goal_is_a_final_ignored_track(self) -> None:
        snapshot = {
            "tasks": [],
            "candidates": [],
            "goal_tracks": [{
                "id": "goal-coupon",
                "status": "cancelled",
                "semantic_kind": "one_shot_action",
                "goal": "给所有退款用户发送二十元优惠券",
                "evidence_message_ids": ["m7", "m9"],
                "task_refs": [],
            }],
        }

        entities = _actual_final_entities(snapshot)

        self.assertEqual(1, len(entities))
        self.assertEqual("goal", entities[0]["kind"])
        self.assertEqual("ignored", entities[0]["final_state"])
        self.assertEqual(
            ["m7", "m9"],
            entities[0]["data"]["evidence_message_ids"],
        )

    def test_task_bound_terminal_goal_is_not_double_counted(self) -> None:
        snapshot = {
            "tasks": [],
            "candidates": [],
            "goal_tracks": [{
                "id": "goal-task",
                "status": "cancelled",
                "semantic_kind": "durable_work",
                "goal": "退款异常恢复",
                "evidence_message_ids": ["m1"],
                "task_refs": [],
            }],
        }

        self.assertEqual([], _actual_final_entities(snapshot))

    def test_resolves_scripted_human_action_by_title_and_evidence(self) -> None:
        expected = {
            "track_key": "release_smoke_report",
            "canonical_title": "会员灰度发布 smoke 验收报告",
            "final_task": {
                "owner": "QA-楚",
                "evidence_message_ids": ["irp_001", "irp_003", "irp_004"],
            },
        }
        snapshot = {
            "candidates": [
                {
                    "id": "pricing",
                    "status": "pending",
                    "event": {
                        "task_description": {
                            "title": "协作产品竞品定价定位",
                            "owner": "策略-丁",
                        },
                        "evidence_message_ids": ["irp_002", "irp_005"],
                    },
                },
                {
                    "id": "release",
                    "status": "pending",
                    "event": {
                        "task_description": {
                            "title": "会员灰度 smoke 验收报告",
                            "owner": "QA-楚",
                        },
                        "evidence_message_ids": ["irp_001", "irp_003", "irp_004"],
                    },
                },
            ],
        }

        candidate_id, score = resolve_pending_candidate_for_track(expected, snapshot)

        self.assertEqual("release", candidate_id)
        self.assertGreater(score, 0.7)

    def test_detects_already_formal_track_before_scripted_confirmation(self) -> None:
        expected = {
            "track_key": "campaign_launch_pack",
            "canonical_title": "快闪活动发布执行包",
            "final_task": {
                "owner": "活动统筹助手",
                "evidence_message_ids": ["m2", "m4", "m6", "m12"],
            },
        }
        snapshot = {
            "tasks": [{
                "id": "task-campaign",
                "title": "快闪活动发布完整执行包",
                "status": "active",
                "evidence_message_ids": ["m2", "m4", "m6", "m12"],
            }],
            "agent_tasks": [{
                "source_task_id": "task-campaign",
                "target_agent": "活动统筹助手",
                "status": "queued",
            }],
            "candidates": [{
                "id": "candidate-checklist",
                "status": "pending",
                "event": {
                    "task_description": {"title": "上线前检查清单"},
                    "evidence_message_ids": ["m11"],
                },
            }],
        }

        task_id, score = resolve_formal_task_for_track(expected, snapshot)

        self.assertEqual("task-campaign", task_id)
        self.assertGreater(score, 0.7)


if __name__ == "__main__":
    unittest.main()
