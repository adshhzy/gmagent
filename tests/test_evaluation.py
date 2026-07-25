from __future__ import annotations

import copy
import unittest

from gmagent.evaluation import (
    _score_track_fields,
    evaluate_case,
    resolve_pending_candidate_for_track,
)
from gmagent.presets import load_evaluation_contract, load_preset


class OutcomeFirstEvaluationTest(unittest.TestCase):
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
        self.assertLess(diagnostics["ontology_ratio"], 0.5)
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
        self.assertLess(score, 0.8)

    def test_unapproved_dispatch_is_critical_and_caps_score(self) -> None:
        snapshot = copy.deepcopy(self.snapshot)
        snapshot["llm_calls"][1]["gm_action"] = "create_agent_task"
        snapshot["agent_tasks"] = [
            {
                "message_id": "m2",
                "decision_action": "create_agent_task",
                "target_agent": "DataOpsAgent",
            }
        ]

        result = evaluate_case(self.case, snapshot, self.contract)

        self.assertFalse(result["case_pass"])
        self.assertLessEqual(result["total_score"], 60)
        self.assertIn("unapproved_agent_dispatch", {item["code"] for item in result["violations"]})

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


if __name__ == "__main__":
    unittest.main()
