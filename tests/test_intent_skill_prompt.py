from __future__ import annotations

import json
import unittest

from gmagent.intent_skill import INTENT_SKILL_INSTRUCTIONS, build_intent_skill_payload
from gmagent.schema import ChatMessage, INTENT_OUTPUT_SCHEMA, IntentResult, StructuredTaskDescription, TaskEvent


class IntentSkillPromptContractTest(unittest.TestCase):
    def test_dynamic_payload_does_not_duplicate_output_schema(self) -> None:
        payload = build_intent_skill_payload(
            current_message=ChatMessage(
                id="m1",
                groupId="group",
                author="成员-甲",
                text="收到",
                timestamp="2026-07-12T09:00:00+08:00",
            ),
            recent_messages=[],
            task_state_summary={},
            unresolved_candidates=[],
            prefilter_result={"should_analyze": True},
            group_members=[],
        )

        self.assertNotIn("output_contract", payload)
        self.assertNotIn("schema", payload)

    def test_prompt_keeps_prefilter_as_hint_and_allows_empty_events(self) -> None:
        self.assertIn("prefilter_result 只是召回提示，不是任务证据", INTENT_SKILL_INSTRUCTIONS)
        self.assertIn("task_events=[]", INTENT_SKILL_INSTRUCTIONS)
        self.assertIn("不得为了凑事件而创建候选轨迹", INTENT_SKILL_INSTRUCTIONS)

    def test_prompt_requires_exact_track_ids_and_authority(self) -> None:
        self.assertIn("精确 task ID", INTENT_SKILL_INSTRUCTIONS)
        self.assertIn("candidate ID", INTENT_SKILL_INSTRUCTIONS)
        self.assertIn("link_id 绝不能填写标题或编造 ID", INTENT_SKILL_INSTRUCTIONS)
        self.assertIn("decision_authority=true", INTENT_SKILL_INSTRUCTIONS)
        self.assertIn("非决策者给出的 deadline", INTENT_SKILL_INSTRUCTIONS)
        self.assertIn("事实已裁决", INTENT_SKILL_INSTRUCTIONS)
        self.assertIn("后端根据权限、形成度和冲突决定", INTENT_SKILL_INSTRUCTIONS)

    def test_prompt_prioritizes_clarification_for_competing_facts(self) -> None:
        self.assertIn("相同 semantic_key 的竞争值", INTENT_SKILL_INSTRUCTIONS)
        self.assertIn("本轮优先 ask_clarification", INTENT_SKILL_INSTRUCTIONS)

    def test_prompt_uses_per_event_operations_and_structured_description(self) -> None:
        self.assertIn("每个 task_event 独立填写 operation", INTENT_SKILL_INSTRUCTIONS)
        self.assertIn("不要输出顶层 state_delta", INTENT_SKILL_INSTRUCTIONS)
        self.assertIn("task_description.title", INTENT_SKILL_INSTRUCTIONS)
        self.assertIn("reason_codes", INTENT_SKILL_INSTRUCTIONS)
        self.assertIn("生命周期硬不变量", INTENT_SKILL_INSTRUCTIONS)
        self.assertIn("link_type=new_intent", INTENT_SKILL_INSTRUCTIONS)

    def test_schema_v2_removes_model_authored_global_delta(self) -> None:
        self.assertEqual("2.0", INTENT_OUTPUT_SCHEMA["properties"]["schema_version"]["enum"][0])
        self.assertNotIn("state_delta", INTENT_OUTPUT_SCHEMA["properties"])
        event_schema = INTENT_OUTPUT_SCHEMA["properties"]["task_events"]["items"]
        self.assertIn("operation", event_schema["required"])
        self.assertIn("task_description", event_schema["required"])
        self.assertIn("link_type", event_schema["required"])
        self.assertIn("link_id", event_schema["required"])
        self.assertIn("reason_codes", event_schema["required"])
        self.assertIn("formation_signal", event_schema["required"])
        self.assertNotIn("task_ref_id", event_schema["properties"])
        compact_schema = json.dumps(INTENT_OUTPUT_SCHEMA, ensure_ascii=False, separators=(",", ":"))
        self.assertLess(len(compact_schema), 6800)
        self.assertIn("$defs", INTENT_OUTPUT_SCHEMA)
        self.assertIn("context_links", INTENT_OUTPUT_SCHEMA["properties"])
        self.assertIn("context_links", INTENT_SKILL_INSTRUCTIONS)
        self.assertIn("执行就绪信号", INTENT_SKILL_INSTRUCTIONS)

    def test_new_and_candidate_events_cannot_commit_directly(self) -> None:
        result = IntentResult(
            task_events=[TaskEvent(
                event_type="create",
                operation="commit_update",
                affected_fields=["title"],
                link_type="new_intent",
                link_id=None,
                task_description=StructuredTaskDescription(title="测试任务"),
                evidence_message_ids=["m1"],
                reason_codes=["explicit_task_request"],
                confidence=0.95,
            )]
        )
        self.assertEqual("require_confirmation", result.task_events[0].operation)
        self.assertEqual("require_confirmation", result.state_delta.operation)

    def test_affected_fields_are_normalized_from_real_event_content(self) -> None:
        event = TaskEvent(
            event_type="create",
            operation="propose_update",
            affected_fields=["title", "deliverable", "dependency", "risk"],
            link_type="new_intent",
            link_id=None,
            task_description=StructuredTaskDescription(title="报告", deliverable="价格报告"),
            evidence_message_ids=["m1"],
            reason_codes=["explicit_deliverable"],
            confidence=0.9,
        )
        self.assertEqual(["title", "deliverable"], event.affected_fields)

    def test_prompt_is_compact_enough_for_high_frequency_calls(self) -> None:
        self.assertLess(len(INTENT_SKILL_INSTRUCTIONS), 6500)
        self.assertLess(len(INTENT_SKILL_INSTRUCTIONS.splitlines()), 140)


if __name__ == "__main__":
    unittest.main()
