from __future__ import annotations

import json
import unittest

from gmagent.intent_skill import INTENT_SKILL_INSTRUCTIONS, build_intent_skill_payload
from gmagent.schema import (
    ChatMessage,
    INTENT_OUTPUT_SCHEMA,
    IntentResult,
    ModelExecutionDecision,
    StructuredTaskDescription,
    TaskEvent,
    UserExecutionPlan,
)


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
        self.assertIn("能力、容量或约束陈述不是 Agent", INTENT_SKILL_INSTRUCTIONS)
        self.assertIn("不得把事实所属方推断成任务 owner", INTENT_SKILL_INSTRUCTIONS)

    def test_prompt_requires_exact_track_ids_and_authority(self) -> None:
        self.assertIn("精确 task ID", INTENT_SKILL_INSTRUCTIONS)
        self.assertIn("candidate ID", INTENT_SKILL_INSTRUCTIONS)
        self.assertIn("link_id 绝不能填写标题或编造 ID", INTENT_SKILL_INSTRUCTIONS)
        self.assertIn("decision_authority=true", INTENT_SKILL_INSTRUCTIONS)
        self.assertIn("非决策者不能直接提交", INTENT_SKILL_INSTRUCTIONS)
        self.assertIn("确认某个 deadline/scope 值不等于确认任务成立", INTENT_SKILL_INSTRUCTIONS)
        self.assertIn("已经是正式 task 的字段更新必须为 none", INTENT_SKILL_INSTRUCTIONS)

    def test_prompt_prioritizes_clarification_for_competing_facts(self) -> None:
        self.assertIn("同一逻辑槽位只能取一个当前值", INTENT_SKILL_INSTRUCTIONS)
        self.assertIn("只有两个事实不能同时成立时才能共享 conflict_group", INTENT_SKILL_INSTRUCTIONS)
        self.assertIn("顺序步骤、并行步骤、源与目标", INTENT_SKILL_INSTRUCTIONS)
        self.assertIn("dry-run 与风险审查并行", INTENT_SKILL_INSTRUCTIONS)
        self.assertIn("全量切换改成 5%", INTENT_SKILL_INSTRUCTIONS)
        self.assertIn("用 ask_clarification", INTENT_SKILL_INSTRUCTIONS)

        mutation_schema = (
            INTENT_OUTPUT_SCHEMA["properties"]["task_events"]["items"]
            ["properties"]["field_mutations"]["items"]["properties"]
        )
        self.assertIn("可同时成立", mutation_schema["value_mode"]["description"])
        self.assertIn("顺序步骤", mutation_schema["conflict_group"]["description"])

    def test_prompt_uses_per_event_operations_and_structured_description(self) -> None:
        self.assertIn("每个 task_event 独立填写 operation", INTENT_SKILL_INSTRUCTIONS)
        self.assertIn("不要输出顶层 state_delta", INTENT_SKILL_INSTRUCTIONS)
        self.assertIn("task_description 只填写当前消息真正改变", INTENT_SKILL_INSTRUCTIONS)
        self.assertIn("reason_codes", INTENT_SKILL_INSTRUCTIONS)
        self.assertIn("new_intent 只能 propose_update/require_confirmation", INTENT_SKILL_INSTRUCTIONS)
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
        # The first-class direct-reply candidate adds bounded answer and safety
        # metadata to the otherwise unchanged strict intent schema.
        self.assertLess(len(compact_schema), 9800)
        self.assertIn("$defs", INTENT_OUTPUT_SCHEMA)
        self.assertIn("context_links", INTENT_OUTPUT_SCHEMA["properties"])
        self.assertIn("context_links", INTENT_SKILL_INSTRUCTIONS)
        self.assertIn("自然确认已收敛任务", INTENT_SKILL_INSTRUCTIONS)

    def test_schema_has_one_authoritative_model_execution_decision(self) -> None:
        execution_schema = INTENT_OUTPUT_SCHEMA["properties"]["execution_decision"]
        self.assertIn("execution_decision", INTENT_OUTPUT_SCHEMA["required"])
        self.assertEqual(
            ["direct_reply", "execute_agent", "skip"],
            execution_schema["properties"]["action"]["enum"],
        )
        self.assertIn("request_target", execution_schema["required"])
        self.assertIn("addressing_basis", execution_schema["required"])
        self.assertEqual(
            ["agent", "human_group", "unspecified"],
            execution_schema["properties"]["request_target"]["enum"],
        )
        self.assertIn("唯一模型语义授权", INTENT_SKILL_INSTRUCTIONS)
        self.assertIn(
            "task_events 只表示任务状态增量",
            INTENT_SKILL_INSTRUCTIONS,
        )
        with self.assertRaises(ValueError):
            ModelExecutionDecision(action="execute_agent", kind="none")
        with self.assertRaises(ValueError):
            ModelExecutionDecision(action="skip", kind="query")
        with self.assertRaises(ValueError):
            ModelExecutionDecision(
                action="execute_agent",
                request_target="human_group",
                addressing_basis="group_human_question",
                kind="query",
            )
        with self.assertRaises(ValueError):
            ModelExecutionDecision(
                action="execute_agent",
                request_target="agent",
                addressing_basis="none",
                kind="query",
            )
        valid = ModelExecutionDecision(
            action="execute_agent",
            request_target="agent",
            addressing_basis="explicit_assistant_request",
            kind="query",
        )
        self.assertEqual("agent", valid.request_target)

    def test_prompts_distinguish_human_group_questions_from_agent_requests(self) -> None:
        from gmagent.message_act_skill import MESSAGE_ACT_INSTRUCTIONS

        for prompt in (INTENT_SKILL_INSTRUCTIONS, MESSAGE_ACT_INSTRUCTIONS):
            self.assertIn("group_human_question", prompt)
            self.assertIn("active_agent_followup", prompt)
            self.assertIn("周末停车场维护吗", prompt)
            self.assertIn("问号", prompt)
            self.assertIn("请总结 Aurora 和 Borealis 项目的当前进展", prompt)
            self.assertIn("明确助手请求优先于", prompt)
            self.assertIn("不能撤销当前消息的执行授权", prompt)
            self.assertIn("no_state_change", prompt)

    def test_intent_contract_carries_atomic_user_execution_plan(self) -> None:
        description_schema = (
            INTENT_OUTPUT_SCHEMA["properties"]["task_events"]["items"]
            ["properties"]["task_description"]
        )
        self.assertIn("user_execution_plan", description_schema["required"])
        self.assertIn("user_execution_plan", description_schema["properties"])
        self.assertIn("mode=user_defined", INTENT_SKILL_INSTRUCTIONS)
        self.assertIn("mode=user_guided", INTENT_SKILL_INSTRUCTIONS)
        self.assertIn("preserve_topology=true", INTENT_SKILL_INSTRUCTIONS)
        self.assertIn("explicit_execution_plan", INTENT_SKILL_INSTRUCTIONS)
        self.assertIn("user_execution_plan=null", INTENT_SKILL_INSTRUCTIONS)
        self.assertIn("自然业务语言", INTENT_SKILL_INSTRUCTIONS)
        self.assertIn("system_planning_defaulted", INTENT_SKILL_INSTRUCTIONS)
        self.assertIn("不得要求用户补说", INTENT_SKILL_INSTRUCTIONS)

        plan = UserExecutionPlan.model_validate({
            "origin": "user",
            "mode": "user_defined",
            "preserve_topology": True,
            "subtasks": [{
                "id": "research",
                "label": "证据调研",
                "objective": "收集证据",
                "deliverable": "证据集",
                "assigned_agent": "ResearchAgent",
                "deps": [],
                "acceptance_criteria": ["来源明确"],
                "required_capabilities": ["research"],
            }],
        })
        event = TaskEvent(
            event_type="split",
            affected_fields=[],
            task_description=StructuredTaskDescription(
                title="发布评审",
                user_execution_plan=plan,
            ),
            reason_codes=["explicit_execution_plan"],
        )
        self.assertIn("execution_plan", event.affected_fields)

    def test_prompt_uses_authoritative_projection_and_dynamic_agent_roster(self) -> None:
        self.assertIn("当前权威投影", INTENT_SKILL_INSTRUCTIONS)
        self.assertIn("available_agents 中的精确 id/name", INTENT_SKILL_INSTRUCTIONS)
        self.assertIn("后端会把轨迹投影成完整任务描述", INTENT_SKILL_INSTRUCTIONS)
        self.assertNotIn("ResearchAgent", INTENT_SKILL_INSTRUCTIONS)

    def test_payload_compacts_duplicate_context_and_exposes_agents(self) -> None:
        message = ChatMessage(
            id="m1",
            groupId="group",
            author="Alice",
            authorId="user-alice",
            text="整理发布清单",
            timestamp="2026-07-12T09:00:00+08:00",
            metadata={"large": "ignored"},
        )
        payload = build_intent_skill_payload(
            current_message=message,
            recent_messages=[message],
            task_state_summary={},
            unresolved_candidates=[],
            group_members=[{
                "id": "agent-release",
                "name": "ReleaseAgent",
                "actor_type": "agent",
                "roles": ["release_assistant"],
                "metadata": {"capabilities": ["发布清单", "风险汇总"]},
            }],
            external_context={
                "contextVersion": "ctx-1",
                "recentMessages": [{"id": "duplicate"}],
                "memberProfiles": [{"id": "agent-release"}],
                "longTermMemories": [{"id": "mem-1", "text": "发布负责人"}],
            },
        )

        self.assertNotIn("metadata", payload["current_message"])
        self.assertEqual("ReleaseAgent", payload["available_agents"][0]["name"])
        self.assertNotIn("recentMessages", payload["context_engine"])
        self.assertNotIn("memberProfiles", payload["context_engine"])
        self.assertEqual("ctx-1", payload["context_engine"]["contextVersion"])

    def test_payload_orders_stable_group_prefix_before_turn_delta(self) -> None:
        message = ChatMessage(
            id="m-cache",
            groupId="group",
            author="Alice",
            text="继续处理",
            timestamp="2026-07-12T09:00:00+08:00",
        )
        payload = build_intent_skill_payload(
            current_message=message,
            recent_messages=[],
            task_state_summary={"task_index": [], "tasks": []},
            unresolved_candidates=[],
            prefilter_result={"should_analyze": True},
            group_members=[{
                "id": "agent-cache",
                "name": "CacheAgent",
                "actor_type": "agent",
                "metadata": {"capabilities": ["analysis"]},
            }],
            external_context={
                "conversationSummary": "稳定摘要",
                "contextVersion": "ctx-1",
                "generatedAt": "2026-07-12T09:00:00+08:00",
            },
        )

        keys = list(payload)
        self.assertLess(keys.index("group_members"), keys.index("task_state_summary"))
        self.assertLess(keys.index("available_agents"), keys.index("recent_messages"))
        self.assertLess(keys.index("recent_messages"), keys.index("current_message"))
        self.assertEqual("current_message", keys[-1])
        self.assertNotIn("generatedAt", payload["context_engine"])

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
        # The semantic fallback adds a small, explicit direct-reply contract;
        # keep the whole high-frequency prompt bounded after that addition.
        self.assertLess(len(INTENT_SKILL_INSTRUCTIONS), 7000)
        self.assertLess(len(INTENT_SKILL_INSTRUCTIONS.splitlines()), 125)


if __name__ == "__main__":
    unittest.main()
