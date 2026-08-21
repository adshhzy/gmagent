from __future__ import annotations

import asyncio
import tempfile
from pathlib import Path

from gmagent.core_service import GMAgentCoreService
from gmagent.engine import GMAgentEngine
from gmagent.integration_schema import GoalExecutionEvent, IMMessageEvent
from gmagent.goal_orchestration import (
    _act_authorizes_execution,
    _coalesce_dependent_goal_acts,
    _drop_duplicate_cross_goal_facets,
    _effective_commands,
    finalize_batch_action_plans,
    _match_agent,
    _new_goal,
    _plan_goal_actions,
    _repair_orphan_adjacent_fact_correction,
    _repair_serial_adjacent_answer_link,
    _required_capability_concepts,
    merge_message_acts,
)
from gmagent.pre_filter import prefilter_message
from gmagent.schema import (
    ChatMessage,
    ContextLink,
    GmAgentDecision,
    IntentResult,
    MessageAct,
    MessageFact,
    ModelExecutionDecision,
    StructuredTaskDescription,
    TaskEvent,
)
from gmagent.state_merger import (
    TaskStateStore,
    _arbitrate_goal_interactions,
    _goal_action_owns_initial_execution,
    _project_goal_action_plan,
    _suppress_goal_execution_without_model_authorization,
    _suppress_goal_work_for_blocking_decision,
)


def test_goal_capability_clarification_is_suppressed_for_human_fact_answer() -> None:
    message = _message(
        "本城会员，去重，近 30 天投诉的先排掉。旧二维码也列成风险。",
        "m-human-answer",
    )
    intent = IntentResult(
        message_acts=[MessageAct(
            act_type="correct",
            semantic_kind="task_update",
            operation="resolve",
            link_type="goal",
            link_id="goal-list",
            goal_key="list-scope",
            requested_effect="reversible",
            durability="durable",
            evidence_message_ids=[message.id],
        )],
        execution_decision=ModelExecutionDecision(
            action="skip",
            request_target="unspecified",
            addressing_basis="none",
            kind="none",
            reason_codes=["no_agent_mention", "group_member_discussion"],
        ),
    )
    plan = {
        "effective_interaction_commands": [{
            "id": "interaction-list-capability",
            "interaction_type": "requirements_unresolved",
            "goal_id": "goal-list",
            "content": "请补充期望产物、范围或专业要求。",
        }],
        "suppressed_commands": [],
    }
    meta: dict = {}

    _arbitrate_goal_interactions(
        message=message,
        intent_result=intent,
        goal_result={"actionPlan": plan},
        recent_decisions=[],
        meta=meta,
    )

    assert plan["effective_interaction_commands"] == []
    assert meta["goal_intervention_policy"]["verdicts"][0][
        "reason"
    ] == "no_response_obligation"


def test_goal_capability_clarification_is_allowed_for_typed_agent_request() -> None:
    message = _message("请帮我把上线包整理出来。", "m-agent-request")
    interaction = {
        "id": "interaction-package-capability",
        "interaction_type": "requirements_unresolved",
        "goal_id": "goal-package",
        "content": "请补充期望产物、范围或专业要求。",
    }
    intent = IntentResult(
        message_acts=[MessageAct(
            act_type="request",
            semantic_kind="durable_work",
            operation="open",
            link_type="goal",
            link_id="goal-package",
            goal_key="package",
            requested_effect="reversible",
            durability="durable",
            evidence_message_ids=[message.id],
        )],
        execution_decision=ModelExecutionDecision(
            action="execute_agent",
            request_target="agent",
            addressing_basis="explicit_assistant_request",
            kind="durable",
        ),
    )
    plan = {
        "effective_interaction_commands": [interaction],
        "suppressed_commands": [],
    }
    meta: dict = {}

    _arbitrate_goal_interactions(
        message=message,
        intent_result=intent,
        goal_result={"actionPlan": plan},
        recent_decisions=[],
        meta=meta,
    )

    assert plan["effective_interaction_commands"][0]["id"] == interaction["id"]
    assert plan["effective_interaction_commands"][0][
        "response_obligation"
    ] == "blocking_reply_to_explicit_request"
    assert meta["goal_intervention_policy"]["allowed"] == 1
from gmagent.task_decomposer import TaskDecomposer


def _message(text: str, message_id: str = "m1") -> ChatMessage:
    return ChatMessage(
        id=message_id,
        groupId="goal-test",
        author="Alice",
        text=text,
        timestamp="2026-07-29T09:00:00+08:00",
    )


def _support_agent() -> dict:
    return {
        "id": "platform-support",
        "name": "PlatformSupportAgent",
        "actor_type": "agent",
        "metadata": {
            "capabilities": [
                {
                    "id": "agent_registry.read",
                    "name": "Agent 注册查询",
                    "description": "查询 Agent 注册和权限错误",
                }
            ]
        },
    }


def _merge_goal_acts_for_lineage_test(
    *,
    goals: list[dict],
    message: ChatMessage,
    acts: list[MessageAct],
    history: list[ChatMessage],
) -> dict:
    return merge_message_acts(
        goal_tracks=goals,
        action_plans=[],
        goal_attempts=[],
        goal_diagnoses=[],
        goal_inquiries=[],
        message=message,
        intent_result=IntentResult(message_acts=acts),
        task_merge_actions=[],
        group_members=[],
        message_history=[item.model_dump(mode="json") for item in history],
    )


def test_unaddressed_group_human_query_does_not_create_executable_goal() -> None:
    message = _message("今天周会还是三点对吧？", "m-human-question")
    goals: list[dict] = []
    action_plans: list[dict] = []
    intent = IntentResult(
        message_acts=[MessageAct(
            act_type="question",
            semantic_kind="informational_query",
            operation="open",
            link_type="new_goal",
            goal_key="informational_query_m-human-question_1",
            goal=message.text,
            requested_effect="read_only",
            durability="session",
            evidence_message_ids=[message.id],
            confidence=0.9,
        )],
        execution_decision=ModelExecutionDecision(
            action="skip",
            request_target="human_group",
            addressing_basis="group_human_question",
            kind="none",
            reason_codes=["group_human_question", "no_agent_mention"],
            confidence=0.92,
        ),
    )

    result = merge_message_acts(
        goal_tracks=goals,
        action_plans=action_plans,
        goal_attempts=[],
        goal_diagnoses=[],
        goal_inquiries=[],
        message=message,
        intent_result=intent,
        task_merge_actions=[],
        group_members=[],
        message_history=[message.model_dump(mode="json")],
    )

    assert goals == []
    assert result["goalActions"] == [{
        "act_index": 0,
        "mode": "observed",
        "goal_id": None,
        "semantic_kind": "informational_query",
        "reason": "unaddressed_group_human_query",
    }]
    assert action_plans[0]["goal_ids"] == []
    assert action_plans[0]["execution_commands"] == []
    assert action_plans[0]["interaction_commands"] == []


def test_authorized_gm_read_only_answer_keeps_session_goal_lineage() -> None:
    message = _message(
        "我注册 Agent 一直 403，提示没权限，这一般是哪儿没配呀？",
        "m-gm-diagnostic-question",
    )
    goals: list[dict] = []
    action_plans: list[dict] = []
    intent = IntentResult(
        message_acts=[MessageAct(
            act_type="question",
            semantic_kind="diagnostic_request",
            operation="open",
            link_type="new_goal",
            goal_key="agent-registration-403-diagnosis",
            goal="诊断 Agent 注册 403 无权限的配置原因",
            requested_effect="read_only",
            durability="session",
            required_capabilities=["agent_registration_troubleshooting"],
            evidence_message_ids=[message.id],
            confidence=0.9,
        )],
        execution_decision=ModelExecutionDecision(
            action="skip",
            request_target="human_group",
            addressing_basis="group_human_question",
            kind="none",
            reason_codes=["group_human_question", "no_agent_mention"],
            confidence=0.92,
        ),
    )

    result = merge_message_acts(
        goal_tracks=goals,
        action_plans=action_plans,
        goal_attempts=[],
        goal_diagnoses=[],
        goal_inquiries=[],
        message=message,
        intent_result=intent,
        task_merge_actions=[],
        group_members=[],
        message_history=[message.model_dump(mode="json")],
        gm_read_only_assistance_authorized=True,
    )

    assert len(goals) == 1
    assert goals[0]["semantic_kind"] == "diagnostic_request"
    assert goals[0]["durability"] == "session"
    assert result["goalActions"][0]["mode"] == "created"
    assert result["goalActions"][0]["goal_id"] == goals[0]["id"]
    assert action_plans[0]["execution_commands"] == []


def test_immediate_group_human_query_does_not_create_executable_goal() -> None:
    message = _message("名单范围按哪个口径？", "m-immediate-human-question")
    goals: list[dict] = []
    action_plans: list[dict] = []
    intent = IntentResult(
        message_acts=[MessageAct(
            act_type="question",
            semantic_kind="informational_query",
            operation="none",
            link_type="none",
            goal_key="informational_query_m-immediate-human-question_1",
            goal=message.text,
            requested_effect="read_only",
            durability="immediate",
            evidence_message_ids=[message.id],
            confidence=0.9,
        )],
        execution_decision=ModelExecutionDecision(
            action="skip",
            request_target="human_group",
            addressing_basis="group_human_question",
            kind="none",
            reason_codes=["group_human_question", "no_agent_mention"],
            confidence=0.92,
        ),
    )

    result = merge_message_acts(
        goal_tracks=goals,
        action_plans=action_plans,
        goal_attempts=[],
        goal_diagnoses=[],
        goal_inquiries=[],
        message=message,
        intent_result=intent,
        task_merge_actions=[],
        group_members=[],
        message_history=[message.model_dump(mode="json")],
    )

    assert goals == []
    assert result["goalActions"][0]["reason"] == (
        "unaddressed_group_human_query"
    )
    assert action_plans[0]["goal_ids"] == []


def test_coordination_question_to_human_group_does_not_open_goal() -> None:
    message = _message(
        "名单我能出，但到底全量还是本城？投诉用户要不要排？",
        "m-human-coordination-question",
    )
    goals: list[dict] = []
    action_plans: list[dict] = []
    intent = IntentResult(
        message_acts=[MessageAct(
            act_type="question",
            semantic_kind="coordination",
            operation="open",
            link_type="new_goal",
            goal_key="list-scope-question",
            goal=message.text,
            requested_effect="read_only",
            durability="session",
            evidence_message_ids=[message.id],
            confidence=0.9,
        )],
        execution_decision=ModelExecutionDecision(
            action="skip",
            request_target="unspecified",
            addressing_basis="none",
            kind="none",
            reason_codes=["group_human_question"],
            confidence=0.9,
        ),
    )

    result = merge_message_acts(
        goal_tracks=goals,
        action_plans=action_plans,
        goal_attempts=[],
        goal_diagnoses=[],
        goal_inquiries=[],
        message=message,
        intent_result=intent,
        task_merge_actions=[],
        group_members=[],
        message_history=[message.model_dump(mode="json")],
    )

    assert goals == []
    assert result["goalActions"][0]["reason"] == (
        "unaddressed_group_human_query"
    )
    assert action_plans[0]["interaction_commands"] == []


def test_group_human_question_with_exact_goal_link_remains_an_inquiry() -> None:
    opening = _message("支付事故恢复包", "m-work")
    goal = _new_goal(opening, MessageAct(
        act_type="request",
        semantic_kind="durable_work",
        operation="open",
        link_type="new_goal",
        goal_key="payment_recovery",
        goal="支付事故恢复包",
        evidence_message_ids=[opening.id],
        confidence=0.9,
    ))
    goals = [goal]
    question = _message("这个包现在谁负责？", "m-linked-question")
    intent = IntentResult(
        message_acts=[MessageAct(
            act_type="question",
            semantic_kind="informational_query",
            operation="reference",
            link_type="goal",
            link_id=goal["id"],
            goal_key=goal["semantic_key"],
            goal="查询支付事故恢复包负责人",
            requested_effect="read_only",
            durability="session",
            evidence_message_ids=[question.id],
            confidence=0.9,
        )],
        execution_decision=ModelExecutionDecision(
            action="skip",
            request_target="human_group",
            addressing_basis="group_human_question",
            kind="none",
            reason_codes=["group_human_question"],
            confidence=0.9,
        ),
    )

    merge_message_acts(
        goal_tracks=goals,
        action_plans=[],
        goal_attempts=[],
        goal_diagnoses=[],
        goal_inquiries=[],
        message=question,
        intent_result=intent,
        task_merge_actions=[],
        group_members=[],
        message_history=[
            opening.model_dump(mode="json"),
            question.model_dump(mode="json"),
        ],
    )

    assert len(goals) == 1
    assert goals[0]["id"] == goal["id"]


def test_child_clarification_projects_typed_answer_to_parent_work() -> None:
    opening = _message("周报今天还是要的", "m-open")
    parent = _new_goal(opening, MessageAct(
        act_type="request",
        semantic_kind="durable_work",
        operation="open",
        link_type="new_goal",
        goal_key="weekly_brief",
        goal="业务指标周报",
        evidence_message_ids=[opening.id],
        confidence=0.9,
    ))
    goals = [parent]
    question = _message("新客按注册还是付费？", "m-question")
    _merge_goal_acts_for_lineage_test(
        goals=goals,
        message=question,
        acts=[MessageAct(
            act_type="question",
            semantic_kind="informational_query",
            operation="open",
            link_type="new_goal",
            goal_key="informational_query_m-question_1",
            goal="业务指标周报",
            evidence_message_ids=[question.id],
            confidence=0.9,
        )],
        history=[opening, question],
    )
    query = goals[-1]
    assert query["parent_goal_id"] == parent["id"]

    answer = _message("按首次付费，自然周。", "m-answer")
    _merge_goal_acts_for_lineage_test(
        goals=goals,
        message=answer,
        acts=[MessageAct(
            act_type="answer",
            semantic_kind="informational_query",
            operation="resolve",
            link_type="goal",
            link_id=query["id"],
            goal_key=query["semantic_key"],
            fact_updates=[
                MessageFact(
                    key="metric_definition",
                    value="新客按首次付费",
                    task_field="constraints",
                ),
                MessageFact(
                    key="time_scope",
                    value="自然周",
                    task_field="constraints",
                ),
            ],
            evidence_message_ids=[answer.id],
            confidence=0.95,
        )],
        history=[opening, question, answer],
    )

    assert query["status"] == "completed"
    assert parent["status"] != "completed"
    assert {
        (item["semantic_key"], item["value"])
        for item in parent["task_facts"]
    } >= {
        ("metric_definition", "新客按首次付费"),
        ("time_scope", "自然周"),
    }


def test_unambiguous_task_update_refines_sole_active_work_goal() -> None:
    opening = _message("周报今天还是要的", "m-open")
    parent = _new_goal(opening, MessageAct(
        act_type="request",
        semantic_kind="durable_work",
        operation="open",
        link_type="new_goal",
        goal_key="weekly_brief",
        goal="业务指标周报",
        evidence_message_ids=[opening.id],
        confidence=0.9,
    ))
    goals = [parent]
    update = _message("数据没齐之前先不往群外发。", "m-update")
    _merge_goal_acts_for_lineage_test(
        goals=goals,
        message=update,
        acts=[MessageAct(
            act_type="inform",
            semantic_kind="task_update",
            operation="open",
            link_type="new_goal",
            goal_key="task_update_m-update_1",
            goal=update.text,
            fact_updates=[MessageFact(
                key="external_dispatch_hold",
                value="数据未齐之前暂不向群外发送",
                task_field="constraints",
            )],
            evidence_message_ids=[update.id],
            confidence=0.9,
        )],
        history=[opening, update],
    )

    assert len(goals) == 1
    assert any(
        item["semantic_key"] == "external_dispatch_hold"
        for item in parent["task_facts"]
    )


def test_adjacent_answer_prefers_goal_anchored_on_previous_message() -> None:
    previous = _message(
        "要，尤其微信和公司转账。昨天是不是发了 8.13？",
        "m-version-question",
    )
    answer = _message(
        "上条口径纠正一下：昨晚灰度的是 8.14，不是 8.13，8.13 周二就全量了。",
        "m-version-answer",
    )
    older_incident = {
        "id": "goal-payment-incident",
        "semantic_key": "payment_incident",
        "semantic_kind": "diagnostic_request",
        "goal": "诊断支付成功率下降",
        "status": "collecting",
        "anchor_message_id": "m-incident",
        "evidence_message_ids": ["m-incident", previous.id],
    }
    adjacent_query = {
        "id": "goal-release-version",
        "semantic_key": "release_version",
        "semantic_kind": "informational_query",
        "goal": "确认昨晚发布的版本",
        "status": "queued",
        "anchor_message_id": previous.id,
        "evidence_message_ids": [previous.id],
    }
    act = MessageAct(
        act_type="correct",
        semantic_kind="diagnostic_request",
        operation="correct",
        link_type="goal",
        link_id=older_incident["id"],
        evidence_message_ids=[answer.id],
        confidence=0.9,
    )

    _repair_serial_adjacent_answer_link(
        act,
        message=answer,
        goal_tracks=[older_incident, adjacent_query],
        message_history=[previous.model_dump(mode="json"), answer.model_dump(mode="json")],
    )

    assert act.link_id == adjacent_query["id"]
    assert act.operation == "resolve"
    assert act.semantic_kind == "informational_query"

    command = {
        "id": "command-release-version",
        "command_type": "invoke_agent",
        "goal_id": adjacent_query["id"],
        "based_on_revision": 1,
        "status": "requested",
    }
    final_goal = {
        **adjacent_query,
        "revision": 2,
        "status": "completed",
        "execution_binding": {
            "command_id": command["id"],
            "status": "requested",
        },
    }
    effective, suppressed = _effective_commands(
        [command],
        {adjacent_query["id"]: final_goal},
    )
    assert effective == []
    assert suppressed[0]["reason"] == "superseded_within_batch"


def test_orphan_adjacent_correction_with_empty_goal_link_stays_observational() -> None:
    question = _message(
        "你们现在按 8 万做方案吗？我表里看到的是 6 万。",
        "m-budget-question",
    )
    correction = _message(
        "纠正一下，财务最终批的是 6 万，以 6 万为准。",
        "m-budget-answer",
    )
    act = MessageAct(
        act_type="correct",
        semantic_kind="business_lookup",
        operation="correct",
        link_type="goal",
        link_id=None,
        goal="财务最终批准的活动预算",
        required_capabilities=["campaign_budget_review"],
        evidence_message_ids=[correction.id],
        confidence=0.9,
    )

    _repair_orphan_adjacent_fact_correction(
        act,
        message=correction,
        goal_tracks=[],
        message_history=[
            question.model_dump(mode="json"),
            correction.model_dump(mode="json"),
        ],
    )

    assert act.semantic_kind == "none"
    assert act.operation == "none"
    assert act.link_type == "none"
    assert act.required_capabilities == []


def test_same_message_research_input_is_coalesced_into_downstream_deliverable() -> None:
    message = _message(
        "月底定价会还缺三家竞品的 AI 搜索收费方式，另做一份价盘分析。"
    )
    acts = [
        MessageAct(
            act_type="request",
            semantic_kind="informational_query",
            operation="open",
            link_type="new_goal",
            goal="调研三家竞品的 AI 搜索收费方式",
            fact_updates=[MessageFact(
                key="research_target",
                value="三家竞品的 AI 搜索收费方式",
            )],
            requested_effect="read_only",
            durability="session",
            required_capabilities=["research"],
            evidence_message_ids=[message.id],
            confidence=0.9,
        ),
        MessageAct(
            act_type="request",
            semantic_kind="transformation_request",
            operation="open",
            link_type="new_goal",
            goal="做一份价盘分析",
            fact_updates=[
                MessageFact(key="deliverable", value="价盘分析报告"),
                MessageFact(
                    key="context",
                    value="基于竞品 AI 搜索收费方式调研结果，用于月底定价会",
                ),
            ],
            requested_effect="read_only",
            durability="session",
            required_capabilities=["data_analysis", "pricing_strategy"],
            evidence_message_ids=[message.id],
            confidence=0.85,
        ),
    ]

    merged = _coalesce_dependent_goal_acts(acts, message=message)

    assert len(merged) == 1
    assert merged[0].semantic_kind == "transformation_request"
    assert merged[0].required_capabilities == [
        "research",
        "data_analysis",
        "pricing_strategy",
    ]
    assert {item.key for item in merged[0].fact_updates} == {
        "research_target",
        "deliverable",
        "context",
    }
    assert "调研三家竞品" in str(merged[0].goal)


def test_linked_internal_state_request_drops_duplicate_coordination_goal() -> None:
    message = _message(
        "@GM 如果当前任务已经能执行，请同步一下；缺 owner 也请指出。",
        "m-state-sync",
    )
    acts = [
        MessageAct(
            act_type="request",
            semantic_kind="coordination",
            operation="open",
            link_type="new_goal",
            goal_key="coordination_state_sync",
            goal=message.text,
            fact_updates=[MessageFact(
                key="state_summary",
                value="缺 owner 时指出",
            )],
            requested_effect="read_only",
            durability="session",
            evidence_message_ids=[message.id],
            confidence=0.55,
        ),
        MessageAct(
            act_type="request",
            semantic_kind="coordination",
            operation="reference",
            link_type="goal",
            link_id="goal-existing",
            goal_key="existing_task",
            goal="交付客户看板",
            requested_effect="read_only",
            durability="session",
            evidence_message_ids=[message.id],
            confidence=0.55,
        ),
    ]

    retained = _drop_duplicate_cross_goal_facets(acts, message=message)

    assert len(retained) == 1
    assert retained[0].link_id == "goal-existing"


def test_empty_zero_confidence_shadow_does_not_open_duplicate_goal() -> None:
    message = _message("Add an independent migration quality dashboard", "m-quality")
    acts = [
        MessageAct(
            act_type="request",
            semantic_kind="durable_work",
            operation="open",
            link_type="new_goal",
            goal_key="task-migration-quality-dashboard",
            goal="Show migration data quality",
            fact_updates=[MessageFact(
                key="deliverable",
                value="Independent migration quality dashboard",
            )],
            evidence_message_ids=[message.id],
            confidence=0.9,
        ),
        MessageAct(
            act_type="request",
            semantic_kind="durable_work",
            operation="open",
            link_type="new_goal",
            goal_key="task-quality-dashboard",
            goal="Quality dashboard",
            evidence_message_ids=[message.id],
            confidence=0.0,
        ),
    ]

    retained = _drop_duplicate_cross_goal_facets(acts, message=message)

    assert len(retained) == 1
    assert retained[0].fact_updates[0].key == "deliverable"


def test_independent_same_message_goals_are_not_coalesced_without_dependency() -> None:
    message = _message("查一下竞品价格，另外准备明天的会议纪要。")
    acts = [
        MessageAct(
            act_type="request",
            semantic_kind="informational_query",
            operation="open",
            link_type="new_goal",
            goal="查竞品价格",
            required_capabilities=["research"],
        ),
        MessageAct(
            act_type="request",
            semantic_kind="transformation_request",
            operation="open",
            link_type="new_goal",
            goal="准备会议纪要",
            fact_updates=[MessageFact(key="deliverable", value="会议纪要")],
            required_capabilities=["writing"],
        ),
    ]

    assert len(_coalesce_dependent_goal_acts(acts, message=message)) == 2


def test_same_message_explicit_multi_agent_assignments_stay_independent_and_dispatch() -> None:
    members = [
        {
            "id": "alice",
            "name": "Alice",
            "actor_type": "human",
            "role": "incident_commander",
            "decision_authority": True,
        },
        {
            "id": "agent-customer-comms",
            "name": "CustomerCommsAgent",
            "actor_type": "agent",
            "metadata": {
                "capabilities": [
                    {"id": "customer_communication", "name": "客户沟通与报告生成"},
                ],
            },
        },
        {
            "id": "agent-incident-metrics",
            "name": "IncidentMetricsAgent",
            "actor_type": "agent",
            "metadata": {
                "capabilities": [
                    {"id": "incident_metrics", "name": "事故指标与数据分析"},
                ],
            },
        },
        {
            "id": "agent-recovery-plan",
            "name": "RecoveryPlanAgent",
            "actor_type": "agent",
            "metadata": {
                "capabilities": [
                    {"id": "incident_recovery", "name": "事故恢复与修复计划"},
                ],
            },
        },
    ]
    engine = GMAgentEngine(group_members=members)
    message = ChatMessage(
        id="m-three-agent-assignments",
        groupId="goal-test",
        author="Alice",
        authorId="alice",
        text=(
            "@CustomerCommsAgent 帮我生成一份支付界面的客户满意度报告；"
            "@IncidentMetricsAgent 帮我生成一份最近支付页面故障的事故分析报告；"
            "@RecoveryPlanAgent 给我出一份修复计划"
        ),
        timestamp="2026-08-04T16:58:40+08:00",
        mentions=[
            "agent-customer-comms",
            "agent-incident-metrics",
            "agent-recovery-plan",
        ],
    )
    goals = [
        (
            "one_shot_action",
            "支付界面客户满意度报告",
            "生成支付界面客户满意度调研/分析报告",
            "支付界面的客户满意度报告",
            "CustomerCommsAgent",
            "customer_communication",
        ),
        (
            "durable_work",
            "支付页面故障事故分析报告",
            "生成最近支付页面故障的事故分析报告",
            "支付页面故障的事故分析报告",
            "IncidentMetricsAgent",
            "incident_metrics",
        ),
        (
            "durable_work",
            "支付页面故障修复计划",
            "针对支付页面故障制定修复计划",
            "支付页面故障的修复计划",
            "RecoveryPlanAgent",
            "incident_recovery",
        ),
    ]
    result = IntentResult(
        is_task_related=True,
        message_role_in_task="new_task",
        message_acts=[
            MessageAct(
                act_type="request",
                semantic_kind=semantic_kind,
                operation="open",
                link_type="new_goal",
                goal_key=f"assignment-{index}",
                goal=objective,
                fact_updates=[
                    MessageFact(key="target_agent", value=agent),
                ],
                requested_effect="reversible",
                durability="durable",
                required_capabilities=[capability],
                evidence_message_ids=[message.id],
                confidence=0.95,
            )
            for index, (
                semantic_kind,
                _title,
                objective,
                _deliverable,
                agent,
                capability,
            ) in enumerate(goals)
        ],
        task_events=[
            TaskEvent(
                event_type="create",
                operation="require_confirmation",
                affected_fields=["title", "objective", "deliverable"],
                link_type="new_intent",
                formation_signal="task_confirmed",
                task_description=StructuredTaskDescription(
                    title=title,
                    objective=objective,
                    deliverable=deliverable,
                ),
                evidence_message_ids=[message.id],
                reason_codes=[
                    "authorized_decision",
                    "requires_human_confirmation",
                    "agent_task_runnable",
                ],
                confidence=0.9,
            )
            for (
                _semantic_kind,
                title,
                objective,
                deliverable,
                _agent,
                _capability,
            ) in goals
        ],
        should_gm_agent_speak=True,
        gm_agent_decision=GmAgentDecision(
            action="ask_clarification",
            target_scope="group",
            message_draft="任务还缺少 owner。",
            reason="任务还缺少 owner。",
            reason_codes=[
                "authorized_decision",
                "missing_required_fields",
                "requires_human_confirmation",
            ],
                confidence=0.9,
            ),
            execution_decision=ModelExecutionDecision(
                action="execute_agent",
                request_target="agent",
                addressing_basis="explicit_agent_mention",
                kind="durable",
                reason_codes=["explicit_agent_mention"],
                reason="three Agents are explicitly addressed",
                confidence=1.0,
            ),
        )

    analysis = engine._apply_intent_result(
        message,
        prefilter_message(message),
        result,
        {"provider": "test", "model": "message-act-stub"},
        message_already_added=False,
    )

    snapshot = engine.snapshot()
    assert len(snapshot["candidates"]) == 3
    assert len(snapshot["goalTracks"]) == 3
    assert [
        item["event"]["task_description"]["owner"]
        for item in snapshot["candidates"]
    ] == [item[4] for item in goals]
    plan = analysis["merge_result"]["actionPlan"]
    commands = plan["effective_execution_commands"]
    assert len(commands) == 3
    assert [item["executor"]["name"] for item in commands] == [
        item[4] for item in goals
    ]
    assert plan["suppressed_commands"] == []
    decision = analysis["merge_result"]["decision"]
    assert decision["should_speak"] is True
    assert "3 项" in decision["message_draft"]
    for item in goals:
        assert item[4] in decision["message_draft"]


def _report_agents() -> list[dict]:
    return [
        {
            "id": "agent-data",
            "name": "DataAgent",
            "actor_type": "agent",
            "metadata": {
                "capabilities": [{
                    "id": "incident_analysis",
                    "name": "问题分析与归类",
                }],
                "execution": {
                    "backend": "hermes",
                    "agent_key": "data",
                },
            },
        },
        {
            "id": "agent-writing",
            "name": "WritingAgent",
            "actor_type": "agent",
            "metadata": {
                "capabilities": [{
                    "id": "communication",
                    "name": "报告与沟通写作",
                }],
                "execution": {
                    "backend": "hermes",
                    "agent_key": "writing",
                },
            },
        },
    ]


def test_information_query_does_not_require_dag_for_verification_alone() -> None:
    result = _match_agent(
        {
            "semantic_kind": "informational_query",
            "goal": "核对去年快闪渠道归因",
            "required_capabilities": ["channel_performance_analysis"],
            "required_capability_concepts": ["source_verification"],
        },
        [
            {
                "id": "agent-channel-data",
                "name": "ChannelDataAgent",
                "actor_type": "agent",
                "metadata": {"capabilities": [{
                    "id": "channel_performance_analysis",
                    "name": "渠道效果分析",
                }]},
            },
            {
                "id": "agent-verification",
                "name": "VerificationAgent",
                "actor_type": "agent",
                "metadata": {"capabilities": [{
                    "id": "source_check",
                    "name": "消息来源与事实核验",
                }]},
            },
        ],
    )

    assert result["status"] == "selected"
    assert result["selected_agent"]["id"] == "agent-channel-data"
    assert result["selection_reason"] == (
        "informational_query_primary_capability_fallback"
    )


def test_direct_goal_execution_suppresses_duplicate_legacy_agent_task() -> None:
    store = TaskStateStore(
        formation_policy="auto_authorized",
        group_members=[
            {
                "id": "alice",
                "name": "Alice",
                "actor_type": "human",
                "decision_authority": True,
            },
            {
                "id": "agent-creative",
                "name": "CreativeAgent",
                "actor_type": "agent",
                "metadata": {
                    "capabilities": [{"id": "creative_resize", "name": "海报调整"}],
                    "execution": {"backend": "hermes", "agent_key": "creative"},
                },
            },
        ],
    )
    message = _message(
        "把海报改成 1080×1440，今天三点前回传。",
        "m-direct-single-task",
    )
    store.add_message(message)
    event = TaskEvent(
        event_type="create",
        operation="require_confirmation",
        affected_fields=["title", "objective", "deliverable", "deadline"],
        link_type="new_intent",
        formation_signal="task_confirmed",
        task_description=StructuredTaskDescription(
            title="海报尺寸调整",
            objective="把海报调整为 1080×1440",
            deliverable="调整后的海报",
            deadline="今天三点前",
            execution_steps=["调整海报尺寸"],
        ),
        evidence_message_ids=[message.id],
        reason_codes=[
            "authorized_decision",
            "explicit_task_confirmation",
            "agent_handoff_requested",
            "agent_task_runnable",
        ],
        confidence=0.95,
    )
    act = MessageAct(
        act_type="request",
        semantic_kind="one_shot_action",
        operation="open",
        link_type="new_goal",
        goal_key="resize_poster",
        goal="把海报调整为 1080×1440，今天三点前回传",
        requested_effect="reversible",
        durability="session",
        required_capabilities=["creative_resize"],
        evidence_message_ids=[message.id],
        confidence=0.95,
    )
    result = store.merge_intent(
        message,
        IntentResult(
            is_task_related=True,
            message_role_in_task="decision",
            message_acts=[act],
            task_events=[event],
            should_gm_agent_speak=True,
            gm_agent_decision=GmAgentDecision(
                action="create_agent_task",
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

    assert result["actionPlan"]["execution_commands"][0]["command_type"] == "invoke_agent"
    assert result["agentTask"] is None
    assert result["decision"]["action"] == "invoke_agent"
    assert result["decision"]["external_action"] == "dispatch_agent"
    assert result["decision"]["agent_task_id"] is None
    assert result["decision"]["execution_command_ids"] == [
        result["actionPlan"]["execution_commands"][0]["id"]
    ]
    assert store.agent_tasks == []
    assert store.tasks == {}
    assert len(store.candidates) == 1
    restored = TaskStateStore(group_members=store.group_members)
    restored.restore(store.snapshot())
    assert restored.agent_tasks == []
    assert (
        result["llmCall"]["agent_task_record_action"]
        == "suppressed_by_goal_execution"
    )


def test_durable_formal_task_projects_goal_execution_to_agent_task() -> None:
    store = TaskStateStore(
        formation_policy="auto_authorized",
        group_members=[
            {
                "id": "alice",
                "name": "Alice",
                "actor_type": "human",
                "decision_authority": True,
            },
            {
                "id": "agent-creative",
                "name": "CreativeAgent",
                "actor_type": "agent",
                "metadata": {
                    "capabilities": [
                        {"id": "creative_resize", "name": "海报调整"}
                    ],
                    "execution": {
                        "backend": "hermes",
                        "agent_key": "creative",
                    },
                },
            },
        ],
    )
    proposal_message = _message(
        "上线前先准备一份海报成稿。",
        "m-durable-single-task-proposal",
    )
    store.add_message(proposal_message)
    proposal = store.merge_intent(
        proposal_message,
        IntentResult(
            is_task_related=True,
            message_role_in_task="new_task",
            message_acts=[MessageAct(
                act_type="request",
                semantic_kind="one_shot_action",
                operation="refine",
                link_type="new_goal",
                goal_key="resize_poster_durable",
                goal="把海报调整为 1080×1440 并给出成稿",
                fact_updates=[{
                    "key": "poster_deliverable",
                    "value": "1080×1440 海报成稿",
                    "task_field": "deliverable",
                }, {
                    "key": "poster_timing",
                    "value": "上线前",
                    "task_field": "deadline",
                }],
                requested_effect="reversible",
                durability="durable",
                required_capabilities=["creative_resize"],
                evidence_message_ids=[proposal_message.id],
                confidence=0.82,
            )],
            task_events=[TaskEvent(
                event_type="create",
                operation="propose_update",
                affected_fields=["title", "objective", "deliverable"],
                link_type="new_intent",
                formation_signal="task_proposed",
                task_description=StructuredTaskDescription(
                    title="海报尺寸调整",
                    objective="把海报调整为 1080×1440",
                    deliverable="调整后的海报成稿",
                    acceptance_criteria=["尺寸为 1080×1440"],
                ),
                evidence_message_ids=[proposal_message.id],
                reason_codes=[
                    "explicit_task_request",
                    "explicit_deliverable",
                ],
                confidence=0.9,
            )],
            should_gm_agent_speak=False,
            gm_agent_decision=GmAgentDecision(action="silence"),
        ),
        {"provider": "test", "model": "test"},
    )
    candidate_id = proposal["mergeActions"][0]["candidate_id"]
    goal_id = proposal["goalActions"][0]["goal_id"]
    message = _message(
        "就按前面那版，今天三点前给我成稿。",
        "m-durable-single-task",
    )
    store.add_message(message)
    event = TaskEvent(
        event_type="update",
        operation="require_confirmation",
        affected_fields=[
            "title",
            "objective",
            "deliverable",
            "deadline",
        ],
        link_type="candidate",
        link_id=candidate_id,
        formation_signal="task_confirmed",
        task_description=StructuredTaskDescription(
            title="未命名任务",
            deadline="今天三点前",
        ),
        evidence_message_ids=[message.id],
        reason_codes=[
            "authorized_decision",
            "explicit_task_request",
            "explicit_task_confirmation",
            "explicit_deadline",
            "explicit_deliverable",
            "system_planning_requested",
            "natural_execution_commitment",
            "agent_handoff_requested",
            "agent_task_runnable",
            "group_autonomy_policy",
            "autonomous_safe_execution",
        ],
        confidence=0.95,
    )
    act = MessageAct(
        act_type="request",
        semantic_kind="one_shot_action",
        operation="refine",
        link_type="goal",
        link_id=goal_id,
        goal_key="resize_poster_durable",
        goal="把海报调整为 1080×1440，今天三点前给出成稿",
        fact_updates=[{
            "key": "delivery_deadline",
            "value": "今天三点前",
            "task_field": "deadline",
        }],
        requested_effect="reversible",
        durability="durable",
        required_capabilities=["creative_resize"],
        evidence_message_ids=[message.id],
        confidence=0.95,
    )

    result = store.merge_intent(
        message,
        IntentResult(
            is_task_related=True,
            message_role_in_task="decision",
            message_acts=[act],
            task_events=[event],
            should_gm_agent_speak=True,
            gm_agent_decision=GmAgentDecision(
                action="create_agent_task",
                reason_codes=[
                    "authorized_decision",
                    "system_planning_requested",
                    "natural_execution_commitment",
                    "agent_handoff_requested",
                    "agent_task_runnable",
                    "group_autonomy_policy",
                    "autonomous_safe_execution",
                ],
                confidence=0.95,
            ),
        ),
        {"provider": "test", "model": "test"},
    )

    assert len(store.tasks) == 1
    assert result["agentTask"] is not None
    agent_task = result["agentTask"]
    assert agent_task["source_task_id"] in store.tasks
    assert agent_task["suggested_target_agent"] == "CreativeAgent"
    assert result["decision"]["action"] == "create_agent_task"
    assert result["decision"]["agent_task_id"] == agent_task["id"]
    assert result["actionPlan"]["effective_execution_commands"], result[
        "actionPlan"
    ]
    command = result["actionPlan"]["effective_execution_commands"][0]
    assert command["projected_agent_task_id"] == agent_task["id"]
    assert command["effect_authority"] == "agent_task"
    assert result["actionPlan"]["effective_interaction_commands"] == []
    task = store.tasks[agent_task["source_task_id"]]
    assert task["execution_projection"]["path"] == "agent_task"
    assert task["execution_projection"]["agent_task_id"] == agent_task["id"]


def test_suppressed_goal_command_does_not_own_initial_execution() -> None:
    suppressed = {
        "command_type": "invoke_agent",
        "status": "suppressed",
        "executor": {"id": "agent-platform", "name": "平台支持助手"},
    }
    plan = {
        "batch_finalized": False,
        "execution_commands": [suppressed],
        "effective_execution_commands": [],
    }

    assert _goal_action_owns_initial_execution({"actionPlan": plan}) is False


def test_effective_goal_command_still_owns_initial_execution() -> None:
    requested = {
        "command_type": "invoke_agent",
        "status": "requested",
        "executor": {"id": "agent-platform", "name": "平台支持助手"},
    }
    plan = {
        "batch_finalized": False,
        "execution_commands": [requested],
        "effective_execution_commands": [requested],
    }

    assert _goal_action_owns_initial_execution({"actionPlan": plan}) is True


def test_sibling_goal_evidence_does_not_claim_broad_formal_task_execution() -> None:
    store = TaskStateStore()
    task = {
        "id": "task-campaign-bundle",
        "title": "周末快闪促销玩法设计",
        "objective": "形成完整快闪活动方案",
        "deliverable": "数据、人群、玩法、预算、合规和上线缺口的综合交付包",
        "evidence_message_ids": ["m-bundle", "m-data-1", "m-data-2"],
        "history": [{
            "message_id": "m-bundle",
            "event_type": "create",
        }],
    }
    store.goal_tracks = [{
        "id": "goal-channel-attribution",
        "goal": "去年商场快闪归因：小红书还是公众号带来更多流量",
        "anchor_message_id": "m-data-question",
        "evidence_message_ids": ["m-data-question", "m-data-1", "m-data-2"],
        "task_refs": [],
        "execution_binding": {
            "command_id": "command-channel-attribution",
            "status": "requested",
        },
    }]

    assert store._task_has_canonical_goal_execution(task) is False
    assert "execution_projection" not in task


def test_not_authorized_goal_binding_does_not_claim_formal_task_execution() -> None:
    store = TaskStateStore()
    task = {
        "id": "task-access-help",
        "title": "排查 Agent 注册 403",
        "objective": "排查 Agent 注册 403 权限问题",
        "deliverable": "权限排查结论",
        "evidence_message_ids": ["m-access"],
        "history": [{"message_id": "m-access", "event_type": "create"}],
    }
    store.goal_tracks = [{
        "id": "goal-access-help",
        "goal": "排查 Agent 注册 403 权限问题",
        "anchor_message_id": "m-access",
        "evidence_message_ids": ["m-access"],
        "task_refs": [{"type": "task", "id": "task-access-help"}],
        "execution_binding": {
            "command_id": "command-access-help",
            "status": "not_authorized",
        },
    }]

    assert store._task_has_canonical_goal_execution(task) is False
    assert "execution_projection" not in task


def test_risk_decision_suppresses_goal_start_command() -> None:
    command = {
        "id": "command-auth",
        "command_type": "invoke_agent",
        "goal_id": "goal-auth",
        "based_on_revision": 2,
        "status": "requested",
        "payload": {"goal": "安排人去补授权"},
    }
    plan = {
        "execution_commands": [command],
        "effective_execution_commands": [command.copy()],
        "interaction_commands": [{
            "id": "interaction-auth-accepted",
            "interaction_type": "accepted",
            "goal_id": "goal-auth",
            "content": "已提交执行请求。",
            "status": "requested",
        }],
        "effective_interaction_commands": [{
            "id": "interaction-auth-accepted",
            "interaction_type": "accepted",
            "goal_id": "goal-auth",
            "content": "已提交执行请求。",
            "status": "requested",
        }],
        "planning_requests": [{
            "id": "planning-auth",
            "request_type": "create_multi_agent_plan",
            "goal_id": "goal-auth",
            "status": "requested",
        }],
        "effective_planning_requests": [{
            "id": "planning-auth",
            "request_type": "create_multi_agent_plan",
            "goal_id": "goal-auth",
            "status": "requested",
        }],
        "suppressed_commands": [],
    }
    goal = {
        "id": "goal-auth",
        "status": "queued",
        "execution_binding": {
            "command_id": "command-auth",
            "status": "requested",
        },
    }
    meta: dict[str, object] = {}

    decision = GmAgentDecision(
        action="risk_reminder",
        reason="需要先明确能联系商场的负责人",
        reason_codes=["missing_required_fields", "risk_or_blocker"],
    )
    decision.reason_codes.append("missing_owner")  # derived policy code
    _suppress_goal_work_for_blocking_decision(
        decision,
        {"actionPlan": plan},
        [goal],
        meta,
    )

    assert plan["execution_commands"] == []
    assert plan["effective_execution_commands"] == []
    assert plan["planning_requests"] == []
    assert plan["effective_planning_requests"] == []
    assert plan["interaction_commands"] == []
    assert plan["effective_interaction_commands"] == []
    assert len(plan["suppressed_commands"]) == 3
    assert plan["suppressed_commands"][0]["status"] == "suppressed"
    assert goal["status"] == "waiting"
    assert goal["blocking_diagnosis"]["code"] == "owner_required"


def test_model_only_owner_gap_does_not_block_uniquely_matched_read_only_agent() -> None:
    command = {
        "id": "command-contract-lookup",
        "command_type": "invoke_agent",
        "goal_id": "goal-contract-lookup",
        "effect_level": "read_only",
        "executor": {
            "id": "agent-contract-lookup",
            "name": "ContractLookupAgent",
        },
        "status": "requested",
    }
    plan = {
        "execution_commands": [command],
        "effective_execution_commands": [command.copy()],
        "planning_requests": [],
        "effective_planning_requests": [],
        "suppressed_commands": [],
    }
    goal = {
        "id": "goal-contract-lookup",
        "status": "queued",
        "execution_binding": {
            "command_id": command["id"],
            "status": "requested",
        },
    }
    decision = GmAgentDecision(
        action="ask_clarification",
        reason="需要用户指定由谁查询合同",
        reason_codes=["no_state_change"],
    )
    decision.reason_codes.insert(0, "missing_owner")  # derived policy code
    meta: dict[str, object] = {}

    _suppress_goal_work_for_blocking_decision(
        decision,
        {"actionPlan": plan},
        [goal],
        meta,
    )

    assert plan["execution_commands"] == [command]
    assert goal["status"] == "queued"
    assert meta["blocking_decision_arbitration"] == {
        "outcome": "owner_resolved_by_capability_match",
        "model_action": "ask_clarification",
        "model_reason_codes": ["missing_owner", "no_state_change"],
        "command_ids": [command["id"]],
        "executor_ids": ["agent-contract-lookup"],
    }


def test_data_aggregation_is_not_misread_as_conversation_summarization() -> None:
    concepts = _required_capability_concepts(
        "按渠道和日期汇总数据金额并生成核对报告"
    )

    assert "conversation_summarization" not in concepts
    assert "report_generation" in concepts
    assert "data_analysis" in concepts


def test_data_agent_can_generate_a_data_analysis_report() -> None:
    result = _match_agent(
        {
            "semantic_kind": "durable_work",
            "goal": "分析支付异常并生成核对报告",
            "required_capabilities": ["data_analysis"],
            "required_capability_concepts": [
                "data_analysis",
                "issue_clustering",
                "report_generation",
            ],
        },
        [{
            "id": "agent-dataops",
            "name": "DataOpsAgent",
            "actor_type": "agent",
            "metadata": {"capabilities": [{
                "id": "data_analysis",
                "name": "数据分析",
            }]},
        }],
    )

    assert result["status"] == "selected"
    assert result["selected_agent"]["id"] == "agent-dataops"


def test_exact_support_capability_is_not_vetoed_by_generic_prose_concepts() -> None:
    result = _match_agent(
        {
            "semantic_kind": "diagnostic_request",
            "goal": "排清 Agent 注册 403 问题并补一份接入说明文档",
            "required_capabilities": ["agent_registration_troubleshooting"],
            "required_capability_concepts": [
                "issue_clustering",
                "report_generation",
                "issue_resolution",
            ],
        },
        [{
            "id": "agent-platform-support",
            "name": "平台支持助手",
            "actor_type": "agent",
            "metadata": {"capabilities": [{
                "id": "agent_registration_troubleshooting",
                "name": "Agent 注册权限排障",
            }]},
        }],
    )

    assert result["status"] == "selected"
    assert result["selected_agent"]["id"] == "agent-platform-support"
    assert set(result["advisory_capability_concepts"]) == {
        "issue_clustering",
        "report_generation",
        "issue_resolution",
    }
    assert result["missing_capabilities"] == []


def test_system_gm_account_named_agent_is_never_an_execution_candidate() -> None:
    result = _match_agent(
        {
            "semantic_kind": "diagnostic_request",
            "goal": "明确客户健康分算法口径",
            "required_capabilities": [],
            "required_capability_concepts": ["data_analysis"],
        },
        [{
            "id": "system-gm-agent",
            "name": "GM-Agent",
            "actor_type": "system",
            "metadata": {"system_actor": True},
        }],
    )

    assert result["status"] == "no_executable_agent"
    assert result["selected_agent"] is None


def _intent_with_act(act: MessageAct) -> IntentResult:
    return IntentResult(
        is_task_related=False,
        message_role_in_task="irrelevant",
        message_acts=[act],
        task_events=[],
        should_gm_agent_speak=False,
        gm_agent_decision=GmAgentDecision(action="silence"),
    )


def _merge_acts_for_test(
    *,
    goal_tracks: list[dict],
    message: ChatMessage,
    intent_result: IntentResult,
    task_merge_actions: list[dict] | None = None,
    group_members: list[dict] | None = None,
    message_history: list[dict] | None = None,
) -> dict:
    return merge_message_acts(
        goal_tracks=goal_tracks,
        action_plans=[],
        goal_attempts=[],
        goal_diagnoses=[],
        goal_inquiries=[],
        message=message,
        intent_result=intent_result,
        task_merge_actions=task_merge_actions or [],
        group_members=group_members or [],
        message_history=message_history or [],
    )


def test_task_projection_relinks_model_goal_id_to_authoritative_candidate_goal() -> None:
    unrelated = _new_goal(
        _message("分析渠道归因", "m-channel"),
        MessageAct(
            act_type="request",
            semantic_kind="business_lookup",
            operation="open",
            link_type="new_goal",
            goal_key="channel_attribution",
            goal="分析渠道归因",
            requested_effect="read_only",
            durability="session",
            evidence_message_ids=["m-channel"],
            confidence=0.9,
        ),
    )
    task_goal = _new_goal(
        _message("设计快闪活动", "m-campaign"),
        MessageAct(
                act_type="request",
            semantic_kind="durable_work",
            operation="open",
            link_type="new_goal",
            goal_key="task-campaign",
            goal="设计快闪活动",
            requested_effect="reversible",
            durability="durable",
            evidence_message_ids=["m-campaign"],
            confidence=0.9,
        ),
    )
    task_goal["task_refs"] = [{"type": "candidate", "id": "candidate-1"}]
    message = _message("还差落地页发布和现场清单", "m-gap")
    event = TaskEvent(
        event_type="update",
        operation="propose_update",
        affected_fields=["risk"],
        link_type="candidate",
        link_id="candidate-1",
        task_description=StructuredTaskDescription(title="设计快闪活动"),
        evidence_message_ids=[message.id],
        confidence=0.9,
    )
    act = MessageAct(
        act_type="refine",
        semantic_kind="task_update",
        operation="refine",
        link_type="goal",
        link_id=unrelated["id"],
        goal_key=unrelated["semantic_key"],
        goal=unrelated["goal"],
        fact_updates=[MessageFact(key="remaining_gaps", value="落地页发布和现场清单")],
        requested_effect="read_only",
        durability="durable",
        evidence_message_ids=[message.id],
        confidence=0.9,
    )

    _merge_acts_for_test(
        goal_tracks=[unrelated, task_goal],
        message=message,
        intent_result=IntentResult(message_acts=[act], task_events=[event]),
        task_merge_actions=[{"candidate_id": "candidate-1"}],
    )

    assert "remaining_gaps" not in unrelated["facts"]
    assert task_goal["facts"]["remaining_gaps"] == "落地页发布和现场清单"


def test_task_objective_correction_aligns_projected_goal_description() -> None:
    opening = _message("先准备外部灰度准入。", "m-open-release")
    goal = _new_goal(
        opening,
        MessageAct(
            act_type="request",
            semantic_kind="durable_work",
            operation="open",
            link_type="new_goal",
            goal_key="release_readiness",
            goal="判断外部灰度是否可以开放",
            requested_effect="reversible",
            durability="durable",
            evidence_message_ids=[opening.id],
            confidence=0.9,
        ),
    )
    goal["task_refs"] = [{"type": "candidate", "id": "candidate-release"}]
    pivot = _message("改成只验证内部员工试点。", "m-pivot-release")
    event = TaskEvent(
        event_type="update",
        operation="require_confirmation",
        affected_fields=["objective", "scope"],
        link_type="candidate",
        link_id="candidate-release",
        task_description=StructuredTaskDescription(
            title="发布准入",
            objective="验证内部员工试点是否可以开放",
            scope=["内部员工试点"],
        ),
        evidence_message_ids=[pivot.id],
        confidence=0.9,
    )
    act = MessageAct(
        act_type="correct",
        semantic_kind="task_update",
        operation="correct",
        link_type="goal",
        link_id=goal["id"],
        goal_key=goal["semantic_key"],
        goal=goal["goal"],
        fact_updates=[MessageFact(key="release_target", value="内部员工试点")],
        requested_effect="read_only",
        durability="durable",
        evidence_message_ids=[pivot.id],
        confidence=0.9,
    )

    _merge_acts_for_test(
        goal_tracks=[goal],
        message=pivot,
        intent_result=IntentResult(message_acts=[act], task_events=[event]),
        task_merge_actions=[{"candidate_id": "candidate-release"}],
    )

    assert goal["goal"] == "验证内部员工试点是否可以开放"


def test_new_candidate_identity_cannot_be_recorrelated_to_copied_goal_id() -> None:
    original = _new_goal(
        _message("会员画像从旧仓迁到新湖仓", "m-migration"),
        MessageAct(
            act_type="request",
            semantic_kind="durable_work",
            operation="open",
            link_type="new_goal",
            goal_key="member_profile_migration",
            goal="会员画像从旧仓迁到新湖仓",
            requested_effect="reversible",
            durability="durable",
            evidence_message_ids=["m-migration"],
            confidence=0.9,
        ),
    )
    original["task_refs"] = [{"type": "candidate", "id": "candidate-migration"}]
    message = _message(
        "迁移后还需要一个独立质量看板，展示行数和空值率。",
        "m-quality",
    )
    event = TaskEvent(
        event_type="create",
        operation="propose_update",
        affected_fields=["title", "deliverable"],
        link_type="new_intent",
        formation_signal="task_proposed",
        task_description=StructuredTaskDescription(
            title="独立质量看板",
            objective="展示迁移后的数据质量",
            deliverable="质量看板",
        ),
        evidence_message_ids=[message.id],
        confidence=0.9,
    )
    copied_act = MessageAct(
        act_type="request",
        semantic_kind="durable_work",
        operation="refine",
        link_type="goal",
        link_id=original["id"],
        goal_key=original["semantic_key"],
        goal=original["goal"],
        requested_effect="reversible",
        durability="durable",
        evidence_message_ids=[message.id],
        confidence=0.9,
    )
    goals = [original]

    result = _merge_acts_for_test(
        goal_tracks=goals,
        message=message,
        intent_result=IntentResult(message_acts=[copied_act], task_events=[event]),
        task_merge_actions=[{"candidate_id": "candidate-quality"}],
        message_history=[message.model_dump()],
    )

    assert len(goals) == 2
    assert original["task_refs"] == [
        {"type": "candidate", "id": "candidate-migration"}
    ]
    assert goals[1]["task_refs"] == [
        {"type": "candidate", "id": "candidate-quality"}
    ]
    assert goals[1]["goal"] == "展示迁移后的数据质量"
    assert result["goalActions"][0]["mode"] == "created"


def test_duplicate_cross_goal_facet_does_not_contaminate_prior_goal() -> None:
    poster = _new_goal(
        _message("调整竖版海报", "m-poster"),
        MessageAct(
            act_type="request",
            semantic_kind="one_shot_action",
            operation="open",
            link_type="new_goal",
            goal_key="poster_resize",
            goal="调整竖版海报",
            requested_effect="reversible",
            durability="immediate",
            required_capabilities=["creative_resize"],
            evidence_message_ids=["m-poster"],
            confidence=0.9,
        ),
    )
    message = _message(
        "落地页原负责人今天请假，我也没有正式环境发布权限。",
        "m-permission",
    )
    duplicate_refine = MessageAct(
        act_type="inform",
        semantic_kind="task_update",
        operation="refine",
        link_type="goal",
        link_id=poster["id"],
        goal_key=poster["semantic_key"],
        goal=poster["goal"],
        fact_updates=[MessageFact(key="publish_permission", value="没有正式环境发布权限")],
        requested_effect="read_only",
        durability="durable",
        evidence_message_ids=[message.id],
        confidence=0.8,
    )
    local_status = MessageAct(
        act_type="question",
        semantic_kind="diagnostic_request",
        operation="open",
        link_type="new_goal",
        goal_key="landing_page_permission",
        goal="确认落地页发布权限和负责人",
        fact_updates=[MessageFact(key="publisher_no_permission", value="没有正式环境发布权限")],
        requested_effect="read_only",
        durability="durable",
        required_capabilities=["campaign_coordination"],
        evidence_message_ids=[message.id],
        confidence=0.8,
    )

    goals = [poster]
    result = _merge_acts_for_test(
        goal_tracks=goals,
        message=message,
        intent_result=IntentResult(
            message_acts=[duplicate_refine, local_status],
            task_events=[],
        ),
        group_members=[{
            "id": "campaign-agent",
            "name": "CampaignAgent",
            "actor_type": "agent",
            "metadata": {"capabilities": [{"id": "campaign_coordination"}]},
        }],
    )

    assert "publish_permission" not in poster["facts"]
    assert len(result["actionPlan"]["execution_commands"]) == 0
    permission_goal = next(goal for goal in goals if goal["id"] != poster["id"])
    assert permission_goal["status"] == "collecting"


def test_human_assignment_question_requests_owner_instead_of_invoking_agent() -> None:
    message = _message(
        "优惠券库存谁配？测试环境还是 20 张，落地页也是旧活动。",
        "m-owner-gap",
    )
    act = MessageAct(
        act_type="question",
        semantic_kind="business_lookup",
        operation="open",
        link_type="new_goal",
        goal_key="coupon_inventory_setup",
        goal="配置优惠券库存并更新落地页",
        requested_effect="reversible",
        durability="durable",
        required_capabilities=["campaign_coordination"],
        evidence_message_ids=[message.id],
        confidence=0.9,
    )

    result = _merge_acts_for_test(
        goal_tracks=[],
        message=message,
        intent_result=IntentResult(message_acts=[act], task_events=[]),
        group_members=[{
            "id": "campaign-agent",
            "name": "CampaignAgent",
            "actor_type": "agent",
            "metadata": {"capabilities": [{"id": "campaign_coordination"}]},
        }],
    )

    plan = result["actionPlan"]
    assert plan["execution_commands"] == []
    assert plan["interaction_commands"][0]["interaction_type"] == "ownership_gap"


def test_retrospective_group_fact_question_does_not_create_work() -> None:
    message = _message(
        "顺便问下，现场样品谁拿走了？我下午访谈要用，桌上只剩空盒。",
        "m-sample-owner-history",
    )
    act = MessageAct(
        # Reproduce the provider over-label seen in a real long-chat run.
        act_type="request",
        semantic_kind="one_shot_action",
        operation="open",
        link_type="new_goal",
        goal_key="sample_possession",
        goal="确认现场样品由谁拿走",
        requested_effect="read_only",
        durability="immediate",
        evidence_message_ids=[message.id],
        confidence=0.9,
    )

    goals: list[dict] = []
    result = _merge_acts_for_test(
        goal_tracks=goals,
        message=message,
        intent_result=IntentResult(message_acts=[act], task_events=[]),
        group_members=[_support_agent()],
    )

    plan = result["actionPlan"]
    assert plan["execution_commands"] == []
    assert plan["planning_requests"] == []
    assert plan["interaction_commands"] == []
    assert result["goalAttempts"][0]["outcome"] == (
        "human_group_fact_question_observed"
    )
    assert goals[0]["multi_agent_planning_authorized"] is False


def test_prospective_assignment_and_retrospective_identity_are_distinct() -> None:
    from gmagent.goal_orchestration import _looks_like_human_assignment_question

    assert _looks_like_human_assignment_question("这件事谁负责？")
    assert _looks_like_human_assignment_question("谁来拿样品去访谈？")
    assert _looks_like_human_assignment_question("谁去找商场补授权？")
    assert _looks_like_human_assignment_question("谁去问客户确认范围？")
    assert not _looks_like_human_assignment_question("现场样品谁拿走了？")
    assert not _looks_like_human_assignment_question("这份文件谁改的？")


def test_external_outreach_owner_question_does_not_invoke_domain_agent() -> None:
    message = _message(
        "谁去找商场补授权？五点就截单，别到四点五十才发现没人问。",
        "m-external-owner-gap",
    )
    act = MessageAct(
        act_type="request",
        semantic_kind="one_shot_action",
        operation="open",
        link_type="new_goal",
        goal_key="asset_authorization_outreach",
        goal="联系商场补齐素材商业使用授权",
        requested_effect="reversible",
        durability="session",
        required_capabilities=["marketing_compliance"],
        evidence_message_ids=[message.id],
        confidence=0.9,
    )

    result = _merge_acts_for_test(
        goal_tracks=[],
        message=message,
        intent_result=IntentResult(message_acts=[act], task_events=[]),
        group_members=[{
            "id": "compliance-agent",
            "name": "ComplianceAgent",
            "actor_type": "agent",
            "metadata": {"capabilities": [{"id": "marketing_compliance"}]},
        }],
    )

    plan = result["actionPlan"]
    assert plan["execution_commands"] == []
    assert plan["interaction_commands"][0]["interaction_type"] == "ownership_gap"


def test_completed_lookup_inform_enriches_without_reopening_execution() -> None:
    question = _message(
        "去年活动到底哪个渠道成交更多？",
        "m-channel-question",
    )
    goal = _new_goal(
        question,
        MessageAct(
            act_type="question",
            semantic_kind="business_lookup",
            operation="open",
            link_type="new_goal",
            goal_key="channel_attribution",
            goal="比较去年活动渠道成交表现",
            requested_effect="read_only",
            durability="session",
            required_capabilities=["channel_performance_analysis"],
            evidence_message_ids=[question.id],
            confidence=0.9,
        ),
    )
    goal["status"] = "completed"
    update = _message(
        "去年活动渠道补充：商场画像偏 25-32 岁，周末亲子客也不少。",
        "m-channel-context",
    )
    act = MessageAct(
        act_type="inform",
        semantic_kind="business_lookup",
        operation="refine",
        link_type="goal",
        link_id=goal["id"],
        goal_key=goal["semantic_key"],
        goal=goal["goal"],
        fact_updates=[MessageFact(key="audience", value="25-32 岁及亲子客")],
        requested_effect="read_only",
        durability="session",
        required_capabilities=["channel_performance_analysis"],
        evidence_message_ids=[update.id],
        confidence=0.85,
    )

    result = _merge_acts_for_test(
        goal_tracks=[goal],
        message=update,
        intent_result=IntentResult(message_acts=[act], task_events=[]),
        group_members=[{
            "id": "channel-agent",
            "name": "ChannelAgent",
            "actor_type": "agent",
            "metadata": {
                "capabilities": [{"id": "channel_performance_analysis"}],
            },
        }],
    )

    assert goal["status"] == "completed"
    assert goal["facts"]["audience"] == "25-32 岁及亲子客"
    assert result["actionPlan"]["execution_commands"] == []


def test_risk_fact_does_not_invoke_matching_domain_agent() -> None:
    message = _message(
        "KV 乐队现场图没有确认商业授权，未确认前不要下印。",
        "m-authorization-risk",
    )
    act = MessageAct(
        act_type="inform",
        semantic_kind="diagnostic_request",
        operation="open",
        link_type="new_goal",
        goal_key="kv_image_authorization",
        goal="确认 KV 乐队现场图的商业使用授权范围",
        fact_updates=[
            MessageFact(key="authorization", value="未确认"),
            MessageFact(key="print_hold", value="未确认前不要下印"),
        ],
        requested_effect="read_only",
        durability="session",
        required_capabilities=["marketing_compliance"],
        evidence_message_ids=[message.id],
        confidence=0.9,
    )

    result = _merge_acts_for_test(
        goal_tracks=[],
        message=message,
        intent_result=IntentResult(message_acts=[act], task_events=[]),
        group_members=[{
            "id": "compliance-agent",
            "name": "ComplianceAgent",
            "actor_type": "agent",
            "metadata": {"capabilities": [{"id": "marketing_compliance"}]},
        }],
    )

    assert result["actionPlan"]["execution_commands"] == []
    assert result["goalAttempts"][0]["outcome"] == (
        "fact_recorded_without_execution_authority"
    )


def test_orphan_refinement_does_not_invoke_matching_agent() -> None:
    message = _message(
        "方案里把赠品成本、券核销上限和最坏情况都算进去。",
        "m-budget-constraint",
    )
    act = MessageAct(
        act_type="refine",
        semantic_kind="one_shot_action",
        operation="open",
        link_type="new_goal",
        goal_key="campaign_budget_constraint",
        goal=message.text,
        fact_updates=[
            MessageFact(key="cost_items", value="赠品成本和券核销上限"),
        ],
        requested_effect="reversible",
        durability="durable",
        required_capabilities=["campaign_budget_review"],
        evidence_message_ids=[message.id],
        confidence=0.95,
    )

    result = _merge_acts_for_test(
        goal_tracks=[],
        message=message,
        intent_result=IntentResult(message_acts=[act], task_events=[]),
        group_members=[{
            "id": "budget-agent",
            "name": "BudgetAgent",
            "actor_type": "agent",
            "metadata": {
                "capabilities": [{"id": "campaign_budget_review"}],
            },
        }],
    )

    assert result["actionPlan"]["execution_commands"] == []
    assert result["goalAttempts"][0]["outcome"] == (
        "orphan_refinement_recorded_without_execution_authority"
    )


def test_explicit_objective_correction_updates_canonical_goal_description() -> None:
    original = _message(
        "下周要把智能搜索灰度到 10% 外部用户。",
        "m-release-open",
    )
    goal = _new_goal(
        original,
        MessageAct(
            act_type="request",
            semantic_kind="durable_work",
            operation="open",
            link_type="new_goal",
            goal_key="search_release",
            goal="确定智能搜索外部 10% 灰度是否准予发布",
            requested_effect="reversible",
            durability="durable",
            evidence_message_ids=[original.id],
            confidence=0.95,
        ),
    )
    correction = _message(
        "这次不做外部灰度，只验证内部员工试点是否可开。",
        "m-release-pivot",
    )
    act = MessageAct(
        act_type="refine",
        semantic_kind="task_update",
        operation="correct",
        link_type="goal",
        link_id=goal["id"],
        goal_key=goal["semantic_key"],
        goal=goal["goal"],
        fact_updates=[MessageFact(
            key="objective_correction",
            value="验证内部员工试点是否可开",
        )],
        requested_effect="read_only",
        durability="durable",
        evidence_message_ids=[correction.id],
        confidence=0.95,
    )

    _merge_acts_for_test(
        goal_tracks=[goal],
        message=correction,
        intent_result=IntentResult(message_acts=[act], task_events=[]),
    )

    assert goal["goal"] == "验证内部员工试点是否可开"


def test_explicit_goal_update_refinement_updates_canonical_description() -> None:
    original = _message("先评估外部灰度条件。", "m-goal-update-open")
    goal = _new_goal(
        original,
        MessageAct(
            act_type="request",
            semantic_kind="durable_work",
            operation="open",
            link_type="new_goal",
            goal_key="release_readiness",
            goal="评估外部灰度条件",
            requested_effect="read_only",
            durability="durable",
            evidence_message_ids=[original.id],
            confidence=0.9,
        ),
    )
    update = _message("改为验证内部员工试点是否可开。", "m-goal-update")

    _merge_acts_for_test(
        goal_tracks=[goal],
        message=update,
        intent_result=IntentResult(message_acts=[MessageAct(
            act_type="refine",
            semantic_kind="task_update",
            operation="refine",
            link_type="goal",
            link_id=goal["id"],
            goal_key=goal["semantic_key"],
            goal=goal["goal"],
            fact_updates=[MessageFact(
                key="approval_goal_update",
                value="验证内部员工试点是否可开",
            )],
            requested_effect="read_only",
            durability="durable",
            evidence_message_ids=[update.id],
            confidence=0.9,
        )]),
        message_history=[
            original.model_dump(mode="json"),
            update.model_dump(mode="json"),
        ],
    )

    assert goal["goal"] == "验证内部员工试点是否可开"


def test_explicit_target_change_refinement_updates_canonical_description() -> None:
    original = _message("先评估外部灰度条件。", "m-target-change-open")
    goal = _new_goal(
        original,
        MessageAct(
            act_type="request",
            semantic_kind="durable_work",
            operation="open",
            link_type="new_goal",
            goal_key="release_readiness",
            goal="评估外部灰度条件",
            requested_effect="read_only",
            durability="durable",
            evidence_message_ids=[original.id],
            confidence=0.9,
        ),
    )
    update = _message("发布准入改为验证内部试点是否可开。", "m-target-change")

    _merge_acts_for_test(
        goal_tracks=[goal],
        message=update,
        intent_result=IntentResult(message_acts=[MessageAct(
            act_type="refine",
            semantic_kind="task_update",
            operation="refine",
            link_type="goal",
            link_id=goal["id"],
            goal_key=goal["semantic_key"],
            goal=goal["goal"],
            fact_updates=[MessageFact(
                key="admission_target_change",
                value="发布准入改为验证内部试点是否可开",
            )],
            requested_effect="read_only",
            durability="durable",
            evidence_message_ids=[update.id],
            confidence=0.9,
        )]),
        message_history=[
            original.model_dump(mode="json"),
            update.model_dump(mode="json"),
        ],
    )

    assert goal["goal"] == "发布准入改为验证内部试点是否可开"


def test_adjacent_location_inform_resolves_diagnostic_question() -> None:
    question = _message(
        "谁把客户沙箱密码换了？昨晚还能登，今早一直 401。",
        "m-question",
    )
    diagnostic = _new_goal(
        question,
        MessageAct(
            act_type="question",
            semantic_kind="diagnostic_request",
            operation="open",
            link_type="new_goal",
            goal_key="sandbox_401",
            goal="排查客户沙箱登录 401 和密码轮换",
            requested_effect="read_only",
            durability="session",
            evidence_message_ids=[question.id],
            confidence=0.95,
        ),
    )
    answer = _message(
        "在 1Password 的‘北辰-测试’里，昨天轮换了，别用群文件旧表。",
        "m-answer",
    )
    act = MessageAct(
        act_type="inform",
        semantic_kind="diagnostic_request",
        operation="refine",
        link_type="goal",
        link_id=diagnostic["id"],
        goal_key=diagnostic["semantic_key"],
        goal=diagnostic["goal"],
        requested_effect="read_only",
        durability="session",
        evidence_message_ids=[answer.id],
        confidence=0.9,
    )

    result = _merge_acts_for_test(
        goal_tracks=[diagnostic],
        message=answer,
        intent_result=IntentResult(message_acts=[act], task_events=[]),
        message_history=[question.model_dump(by_alias=True)],
    )

    assert diagnostic["status"] == "completed"
    assert result["actionPlan"]["execution_commands"] == []
    assert result["actionPlan"]["interaction_commands"] == []


def test_stale_contract_goal_link_is_detached_for_sso_status() -> None:
    contract = _new_goal(
        _message("查询北辰合同上线条款", "m-contract"),
        MessageAct(
            act_type="request",
            semantic_kind="business_lookup",
            operation="open",
            link_type="new_goal",
            goal_key="contract_lookup",
            goal="查询北辰合同上线条款",
            required_capabilities=["contract_lookup"],
            requested_effect="read_only",
            durability="session",
            evidence_message_ids=["m-contract"],
            confidence=0.95,
        ),
    )
    message = _message(
        "北辰 SSO 还是测试 IdP，正式 metadata 和证书都没给。",
        "m-sso",
    )
    act = MessageAct(
        act_type="inform",
        semantic_kind="task_update",
        operation="refine",
        link_type="goal",
        link_id=contract["id"],
        goal_key=contract["semantic_key"],
        goal=contract["goal"],
        fact_updates=[MessageFact(key="sso_status", value="正式 metadata 和证书未提供")],
        requested_effect="read_only",
        durability="durable",
        evidence_message_ids=[message.id],
        confidence=0.9,
    )
    goals = [contract]

    result = _merge_acts_for_test(
        goal_tracks=goals,
        message=message,
        intent_result=IntentResult(message_acts=[act], task_events=[]),
        group_members=[
            {
                "id": "contract-agent",
                "name": "ContractAgent",
                "actor_type": "agent",
                "metadata": {"capabilities": [{"id": "contract_lookup", "name": "合同查询"}]},
            },
            {
                "id": "integration-agent",
                "name": "IntegrationAgent",
                "actor_type": "agent",
                "metadata": {"capabilities": [{"id": "enterprise_integration", "name": "SSO 集成"}]},
            },
        ],
    )

    assert "sso_status" not in contract["facts"]
    assert len(goals) == 2
    assert goals[-1]["required_capabilities"] == ["enterprise_integration"]
    assert result["actionPlan"]["interaction_commands"] == []


def test_sandbox_permission_facet_is_rebound_from_stale_kms_goal() -> None:
    sandbox = _new_goal(
        _message("客户沙箱登录返回 401，帮忙确认账号状态。", "m-sandbox"),
        MessageAct(
            act_type="question",
            semantic_kind="diagnostic_request",
            operation="open",
            link_type="new_goal",
            goal_key="sandbox_access",
            goal="排查客户沙箱登录和账号权限",
            requested_effect="read_only",
            durability="session",
            evidence_message_ids=["m-sandbox"],
            confidence=0.95,
        ),
    )
    security = _new_goal(
        _message("确认 KMS 密钥和审计日志保留 180 天。", "m-security"),
        MessageAct(
            act_type="request",
            semantic_kind="durable_work",
            operation="open",
            link_type="new_goal",
            goal_key="security_controls",
            goal="确认 KMS 密钥和审计日志配置",
            requested_effect="reversible",
            durability="durable",
            evidence_message_ids=["m-security"],
            confidence=0.95,
        ),
    )
    message = _message(
        "新密码能登录但没有管理员权限，UAT 要建测试用户，这个权限没人处理。",
        "m-permission",
    )
    diagnostic = MessageAct(
        act_type="inform",
        semantic_kind="diagnostic_request",
        operation="refine",
        link_type="goal",
        link_id=sandbox["id"],
        goal_key=sandbox["semantic_key"],
        goal=sandbox["goal"],
        fact_updates=[MessageFact(key="access_status", value="新密码能登录但没有管理员权限")],
        requested_effect="read_only",
        durability="session",
        evidence_message_ids=[message.id],
        confidence=0.9,
    )
    stale_durable_facet = MessageAct(
        act_type="inform",
        semantic_kind="durable_work",
        operation="refine",
        link_type="goal",
        link_id=security["id"],
        goal_key=security["semantic_key"],
        goal=security["goal"],
        fact_updates=[MessageFact(key="missing_owner", value="管理员权限授予没人处理")],
        requested_effect="privileged",
        durability="durable",
        evidence_message_ids=[message.id],
        confidence=0.88,
    )
    goals = [sandbox, security]

    result = _merge_acts_for_test(
        goal_tracks=goals,
        message=message,
        intent_result=IntentResult(
            message_acts=[diagnostic, stale_durable_facet],
            task_events=[],
        ),
    )

    assert "access_status" not in sandbox["facts"]
    assert "missing_owner" not in security["facts"]
    assert len(goals) == 3
    permission = goals[-1]
    assert permission["semantic_kind"] == "coordination"
    assert "UAT 沙箱管理员权限" in permission["goal"]
    assert permission["facts"]["ownership_gap"] == "UAT 测试用户权限处理无人负责"
    interactions = result["actionPlan"]["interaction_commands"]
    assert len(interactions) == 1
    assert interactions[0]["goal_id"] == permission["id"]
    assert interactions[0]["interaction_type"] == "ownership_gap"


def test_unowned_durable_status_is_owner_gap_not_projection_error() -> None:
    message = _message(
        "新密码能登录但没有管理员权限，UAT 要建测试用户，这个权限现在也没人处理。",
        "m-uat-owner",
    )
    act = MessageAct(
        act_type="inform",
        semantic_kind="task_update",
        operation="open",
        link_type="new_goal",
        goal_key="uat_admin_permission",
        goal="补齐 UAT 沙箱管理员权限",
        requested_effect="privileged",
        durability="durable",
        evidence_message_ids=[message.id],
        confidence=0.95,
    )

    result = _merge_acts_for_test(
        goal_tracks=[],
        message=message,
        intent_result=IntentResult(message_acts=[act], task_events=[]),
    )

    assert result["actionPlan"]["execution_commands"] == []
    assert result["actionPlan"]["interaction_commands"][0]["interaction_type"] == "ownership_gap"


def test_human_writer_with_missing_input_owner_does_not_dispatch_agent() -> None:
    message = _message(
        "客户那边别等根因了，先给一版已知影响、临时建议和下次更新时间。"
        "我写可以，但受影响名单谁给我？",
        "m-customer-owner-gap",
    )
    act = MessageAct(
        act_type="request",
        semantic_kind="one_shot_action",
        operation="open",
        link_type="new_goal",
        goal_key="customer_comms_impact_update",
        goal="生成客户已知影响、临时建议和下次更新时间，需要受影响名单",
        fact_updates=[
            MessageFact(key="writer_availability", value="客户成功-安安可写"),
            MessageFact(key="open_item", value="受影响名单无人提供"),
        ],
        requested_effect="read_only",
        durability="session",
        required_capabilities=["customer_communication"],
        evidence_message_ids=[message.id],
        confidence=0.9,
    )
    goals: list[dict] = []

    result = _merge_acts_for_test(
        goal_tracks=goals,
        message=message,
        intent_result=IntentResult(message_acts=[act], task_events=[]),
        group_members=[{
            "id": "customer-comms-agent",
            "name": "CustomerCommsAgent",
            "actor_type": "agent",
            "metadata": {"capabilities": [{"id": "customer_communication"}]},
        }],
    )

    assert result["actionPlan"]["execution_commands"] == []
    assert goals[0]["status"] == "waiting"
    assert result["actionPlan"]["interaction_commands"][0]["interaction_type"] == "ownership_gap"


def test_composite_incident_task_reuses_alert_goal_and_absorbs_recent_child_goal() -> None:
    alert_goal = _new_goal(
        _message("checkout-pay 成功率告警", "pay-005"),
        MessageAct(
            act_type="inform",
            semantic_kind="safety",
            operation="open",
            link_type="new_goal",
            goal_key="checkout_pay_success_degradation",
            goal="checkout-pay 成功率从 99.71% 下降到 96.84%",
            fact_updates=[MessageFact(key="service", value="checkout-pay")],
            requested_effect="read_only",
            durability="durable",
            evidence_message_ids=["pay-005"],
            confidence=0.9,
        ),
    )
    child_goal = _new_goal(
        _message("客户沟通缺受影响名单", "pay-017"),
        MessageAct(
            act_type="request",
            semantic_kind="one_shot_action",
            operation="open",
            link_type="new_goal",
            goal_key="customer_comms_impact_update",
            goal="生成客户已知影响、临时建议和下次更新时间，需要受影响名单",
            fact_updates=[MessageFact(key="open_item", value="受影响名单无人提供")],
            requested_effect="read_only",
            durability="session",
            required_capabilities=["customer_communication"],
            evidence_message_ids=["pay-017"],
            confidence=0.9,
        ),
    )
    message = _message(
        "十点前我要一个能直接执行和转发的包：影响证据、变更对照、"
        "止损步骤、观察指标、客户口径。",
        "pay-023",
    )
    event = TaskEvent(
        event_type="create",
        operation="propose_update",
        affected_fields=["title", "objective", "deliverable", "scope"],
        link_type="candidate",
        link_id="candidate-payment",
        formation_signal="task_confirmed",
        task_description=StructuredTaskDescription(
            title="checkout-pay 事故处置与客户同步包",
            objective="整合影响证据、变更对照、止损步骤、观察指标和客户口径",
            deliverable="事故处置与客户同步包",
            scope=["影响证据", "变更对照", "止损步骤", "观察指标", "客户口径"],
        ),
        evidence_message_ids=[message.id],
        reason_codes=[
            "explicit_task_request",
            "explicit_deliverable",
            "cross_scope_bundle",
            "authorized_decision",
        ],
        confidence=0.95,
    )
    act = MessageAct(
        act_type="confirm",
        semantic_kind="durable_work",
        operation="confirm",
        link_type="new_goal",
        goal_key="task-checkout-pay-incident-package",
        goal=event.task_description.objective,
        requested_effect="reversible",
        durability="durable",
        evidence_message_ids=[message.id],
        confidence=0.95,
    )
    goals = [alert_goal, child_goal]
    history = [{"id": f"pay-{index:03d}"} for index in range(5, 24)]

    result = _merge_acts_for_test(
        goal_tracks=goals,
        message=message,
        intent_result=IntentResult(message_acts=[act], task_events=[event]),
        task_merge_actions=[{"task_id": "task-payment"}],
        message_history=history,
    )

    assert len(goals) == 2
    assert alert_goal["task_refs"] == [{"type": "task", "id": "task-payment"}]
    assert child_goal["status"] == "superseded"
    assert child_goal["superseded_by_goal_id"] == alert_goal["id"]
    assert child_goal["id"] in alert_goal["absorbed_goal_ids"]
    assert result["goalActions"][0]["absorbed_goal_ids"] == [child_goal["id"]]


def test_composite_task_absorbs_goal_bound_to_resolved_candidate() -> None:
    child_message = _message("做一个独立质量看板。", "migration-002")
    child_goal = _new_goal(child_message, MessageAct(
        act_type="request",
        semantic_kind="durable_work",
        operation="open",
        link_type="new_goal",
        goal_key="migration_quality_dashboard",
        goal="展示迁移后的行数、空值率和标签分布",
        requested_effect="reversible",
        durability="durable",
        evidence_message_ids=[child_message.id],
        confidence=0.9,
    ))
    child_goal["task_refs"] = [{
        "type": "candidate",
        "id": "candidate-quality-dashboard",
    }]
    message = _message(
        "形成完整切换包，整合数据迁移、测试验收、切换回滚和质量指标。",
        "migration-010",
    )
    event = TaskEvent(
        event_type="create",
        operation="propose_update",
        affected_fields=["title", "objective", "deliverable", "scope"],
        link_type="new_intent",
        formation_signal="task_confirmed",
        task_description=StructuredTaskDescription(
            title="完整切换包",
            objective="整合数据迁移、测试验收、切换回滚和质量指标",
            deliverable="完整切换包",
            scope=["数据迁移", "测试验收", "切换回滚", "质量指标"],
        ),
        evidence_message_ids=[message.id, child_message.id],
        reason_codes=["cross_scope_bundle", "authorized_decision"],
        confidence=0.95,
    )
    act = MessageAct(
        act_type="confirm",
        semantic_kind="durable_work",
        operation="confirm",
        link_type="new_goal",
        goal_key="complete_cutover_package",
        goal=event.task_description.objective,
        requested_effect="reversible",
        durability="durable",
        evidence_message_ids=[message.id],
        confidence=0.95,
    )
    goals = [child_goal]

    result = _merge_acts_for_test(
        goal_tracks=goals,
        message=message,
        intent_result=IntentResult(message_acts=[act], task_events=[event]),
        task_merge_actions=[{
            "task_id": "task-cutover",
            "resolved_candidate_ids": ["candidate-quality-dashboard"],
        }],
        message_history=[
            {"id": child_message.id},
            {"id": message.id},
        ],
    )

    parent = next(goal for goal in goals if goal is not child_goal)
    assert child_goal["status"] == "superseded"
    assert child_goal["superseded_by_goal_id"] == parent["id"]
    assert result["goalActions"][0]["absorbed_goal_ids"] == [child_goal["id"]]


def test_composite_task_absorbs_explicitly_cited_old_unbound_facet() -> None:
    child_message = _message(
        "Design the promotion mechanics for the launch",
        "campaign-009",
    )
    child_goal = _new_goal(child_message, MessageAct(
        act_type="request",
        semantic_kind="coordination",
        operation="open",
        link_type="new_goal",
        goal_key="promotion-mechanics",
        goal="Design a second-item discount promotion",
        requested_effect="reversible",
        durability="durable",
        evidence_message_ids=[child_message.id],
        confidence=0.9,
    ))
    message = _message(
        "Collect everything into one executable campaign package",
        "campaign-026",
    )
    event = TaskEvent(
        event_type="create",
        operation="propose_update",
        affected_fields=["title", "objective", "deliverable", "scope"],
        link_type="new_intent",
        formation_signal="task_confirmed",
        task_description=StructuredTaskDescription(
            title="Campaign execution package",
            objective="Integrate strategy, budget, compliance, and launch gaps",
            deliverable="Executable campaign package",
            scope=["marketing strategy", "budget", "compliance", "launch gaps"],
        ),
        evidence_message_ids=[message.id, child_message.id],
        reason_codes=["cross_scope_bundle", "authorized_decision"],
        confidence=0.95,
    )
    act = MessageAct(
        act_type="confirm",
        semantic_kind="durable_work",
        operation="confirm",
        link_type="new_goal",
        goal_key="campaign-package",
        goal=event.task_description.objective,
        requested_effect="reversible",
        durability="durable",
        evidence_message_ids=[message.id, child_message.id],
        confidence=0.95,
    )
    history = [
        {"id": child_message.id},
        *[{"id": f"campaign-{index:03d}"} for index in range(10, 26)],
        {"id": message.id},
    ]

    result = _merge_acts_for_test(
        goal_tracks=[child_goal],
        message=message,
        intent_result=IntentResult(message_acts=[act], task_events=[event]),
        task_merge_actions=[{"task_id": "task-campaign"}],
        message_history=history,
    )

    assert child_goal["status"] == "superseded"
    assert result["goalActions"][0]["absorbed_goal_ids"] == [child_goal["id"]]


def test_adjacent_generic_incident_update_correlates_without_service_name() -> None:
    alert_goal = _new_goal(
        _message("checkout-pay 成功率告警", "pay-005"),
        MessageAct(
            act_type="inform",
            semantic_kind="safety",
            operation="open",
            link_type="new_goal",
            goal_key="checkout_pay_success_degradation",
            goal="checkout-pay 成功率从 99.71% 下降到 96.84%",
            fact_updates=[MessageFact(key="service", value="checkout-pay")],
            requested_effect="read_only",
            durability="durable",
            evidence_message_ids=["pay-005"],
            confidence=0.9,
        ),
    )
    message = _message(
        "先别一键回滚，我来排查这次支付事故和昨晚的配置变更。",
        "pay-006",
    )
    act = MessageAct(
        act_type="refine",
        semantic_kind="diagnostic_request",
        operation="open",
        link_type="new_goal",
        goal_key="payment_incident_investigation",
        goal="排查支付事故和配置变更",
        requested_effect="read_only",
        durability="session",
        evidence_message_ids=[message.id],
        confidence=0.9,
    )
    goals = [alert_goal]

    result = _merge_acts_for_test(
        goal_tracks=goals,
        message=message,
        intent_result=IntentResult(message_acts=[act], task_events=[]),
        message_history=[
            {"id": "pay-005", "text": "checkout-pay 成功率告警"},
            {"id": "pay-006", "text": message.text},
        ],
    )

    assert len(goals) == 1
    assert result["goalActions"][0]["goal_id"] == alert_goal["id"]
    assert set(alert_goal["evidence_message_ids"]) == {"pay-005", "pay-006"}


def test_late_composite_task_correlates_by_shared_evidence() -> None:
    alert_goal = _new_goal(
        _message("checkout-pay 成功率告警", "pay-005"),
        MessageAct(
            act_type="inform",
            semantic_kind="safety",
            operation="open",
            link_type="new_goal",
            goal_key="checkout_pay_success_degradation",
            goal="checkout-pay 成功率异常，需要定位并止损",
            requested_effect="read_only",
            durability="durable",
            evidence_message_ids=["pay-005"],
            confidence=0.9,
        ),
    )
    message = _message(
        "十点前把影响证据、变更对照、止损步骤、观察指标和客户口径整成完整处置包。",
        "pay-023",
    )
    event = TaskEvent(
        event_type="create",
        operation="commit_update",
        affected_fields=["title", "deliverable", "scope"],
        link_type="new_intent",
        formation_signal="task_confirmed",
        task_description=StructuredTaskDescription(
            title="事故处置包整合交付",
            deliverable="完整处置包",
            scope=["影响证据", "变更对照", "止损步骤", "观察指标", "客户口径"],
        ),
        evidence_message_ids=["pay-005", "pay-023"],
        reason_codes=["authorized_decision", "cross_scope_bundle"],
        confidence=0.95,
    )
    act = MessageAct(
        act_type="confirm",
        semantic_kind="durable_work",
        operation="confirm",
        link_type="new_goal",
        goal_key="incident_package_delivery",
        goal="整合完整事故处置包",
        requested_effect="reversible",
        durability="durable",
        evidence_message_ids=["pay-005", "pay-023"],
        confidence=0.95,
    )
    goals = [alert_goal]
    history = [{"id": f"pay-{index:03d}"} for index in range(5, 24)]

    result = _merge_acts_for_test(
        goal_tracks=goals,
        message=message,
        intent_result=IntentResult(message_acts=[act], task_events=[event]),
        task_merge_actions=[{"task_id": "task-payment"}],
        message_history=history,
    )

    assert len(goals) == 1
    assert alert_goal["task_refs"] == [{"type": "task", "id": "task-payment"}]
    assert result["goalActions"][0]["goal_id"] == alert_goal["id"]


def test_promoted_task_reuses_goal_bound_to_source_candidate() -> None:
    message = _message("确认按现有信息推进并形成正式任务。", "m-promote")
    event = TaskEvent(
        event_type="create",
        operation="commit_update",
        affected_fields=["title"],
        link_type="new_intent",
        formation_signal="task_confirmed",
        task_description=StructuredTaskDescription(title="事故处置任务"),
        evidence_message_ids=[message.id],
        reason_codes=["authorized_decision"],
        confidence=0.95,
    )
    existing = _new_goal(
        _message("事故线索收集中", "m-candidate"),
        MessageAct(
            act_type="refine",
            semantic_kind="diagnostic_request",
            operation="open",
            link_type="new_goal",
            goal_key="incident-investigation",
            goal="排查事故线索",
            requested_effect="read_only",
            durability="durable",
            evidence_message_ids=["m-candidate"],
            confidence=0.9,
        ),
    )
    existing["task_refs"] = [{"type": "candidate", "id": "candidate-1"}]
    act = MessageAct(
        act_type="confirm",
        semantic_kind="durable_work",
        operation="confirm",
        link_type="new_goal",
        goal_key="formal-incident-task",
        goal="事故处置任务",
        requested_effect="reversible",
        durability="durable",
        evidence_message_ids=[message.id],
        confidence=0.95,
    )
    goals = [existing]

    result = _merge_acts_for_test(
        goal_tracks=goals,
        message=message,
        intent_result=IntentResult(message_acts=[act], task_events=[event]),
        task_merge_actions=[{
            "task_id": "task-1",
            "candidate_id": "candidate-1",
            "promotion_mode": "automatic",
        }],
    )

    assert len(goals) == 1
    assert existing["task_refs"] == [
        {"type": "candidate", "id": "candidate-1"},
        {"type": "task", "id": "task-1"},
    ]
    assert result["goalActions"][0]["goal_id"] == existing["id"]


def test_related_ownership_gaps_emit_one_group_reminder() -> None:
    message = _message(
        "沙箱没有管理员权限，UAT 要建测试用户，这个权限现在也没人处理。",
        "m-owner-gap",
    )
    access = MessageAct(
        act_type="refine",
        semantic_kind="diagnostic_request",
        operation="open",
        link_type="new_goal",
        goal_key="sandbox_access",
        goal="排查沙箱管理员权限",
        fact_updates=[MessageFact(key="access_status", value="没有管理员权限")],
        requested_effect="privileged",
        durability="session",
        evidence_message_ids=[message.id],
        confidence=0.9,
    )
    uat = MessageAct(
        act_type="refine",
        semantic_kind="durable_work",
        operation="open",
        link_type="new_goal",
        goal_key="uat_test_users",
        goal="为 UAT 创建测试用户",
        fact_updates=[MessageFact(key="missing_owner", value="权限处理无人负责")],
        requested_effect="privileged",
        durability="durable",
        evidence_message_ids=[message.id],
        confidence=0.9,
    )

    result = _merge_acts_for_test(
        goal_tracks=[],
        message=message,
        intent_result=IntentResult(message_acts=[access, uat], task_events=[]),
    )

    interactions = result["actionPlan"]["interaction_commands"]
    assert len(interactions) == 1
    assert interactions[0]["interaction_type"] == "ownership_gap"
    assert len(interactions[0]["related_goal_ids"]) == 2
    assert "统一认领" in interactions[0]["content"]


def test_hallucinated_lookup_shadow_is_dropped_when_task_refinement_covers_facts() -> None:
    message = _message(
        "回滚是不是只回数据？SSO 配置如果切了也要有回退版本，别到时候两边不一致。",
        "m-rollback",
    )
    stale_query = MessageAct(
        act_type="question",
        semantic_kind="informational_query",
        operation="open",
        link_type="new_goal",
        goal_key="informational_query_m_rollback_1",
        goal="为 SSO 回调接口添加客户出口 IP 白名单",
        fact_updates=[MessageFact(
            key="rollback_scope_question",
            value="回滚是否只回数据？SSO 配置切换需有回退版本，避免两边不一致",
        )],
        requested_effect="read_only",
        durability="session",
        evidence_message_ids=[message.id],
        confidence=0.88,
    )
    refinement = MessageAct(
        act_type="refine",
        semantic_kind="task_update",
        operation="refine",
        link_type="new_goal",
        goal_key="task-回滚范围确认",
        goal="确认回滚是否只回数据，SSO 配置切换后需有回退版本",
        fact_updates=[MessageFact(
            key="rollback_requirement",
            value="SSO 配置切换需准备回退版本，回滚应与数据回滚协调防止不一致",
        )],
        requested_effect="read_only",
        durability="durable",
        required_capabilities=["enterprise_integration"],
        evidence_message_ids=[message.id],
        confidence=0.85,
    )
    intent = IntentResult(
        message_acts=[stale_query, refinement],
        task_events=[],
    )
    goals: list[dict] = []

    result = _merge_acts_for_test(
        goal_tracks=goals,
        message=message,
        intent_result=intent,
    )

    assert intent.message_acts == [refinement]
    assert len(goals) == 1
    assert "白名单" not in goals[0]["goal"]
    assert result["actionPlan"]["execution_commands"] == []


def test_duplicate_new_query_is_folded_into_linked_active_goal() -> None:
    seed_message = _message(
        "支付成功率下降，先排查版本、渠道和支付方式。",
        "pay-005",
    )
    seed_act = MessageAct(
        act_type="request",
        semantic_kind="diagnostic_request",
        operation="open",
        link_type="new_goal",
        goal_key="checkout_pay_incident",
        goal="checkout-pay 支付成功率下降事故排查与处理",
        fact_updates=[
            MessageFact(
                key="incident_signal",
                value="checkout-pay 支付成功率下降",
            ),
            MessageFact(
                key="analysis_scope",
                value="按客户端版本、渠道和支付方式排查",
            ),
        ],
        requested_effect="read_only",
        durability="durable",
        evidence_message_ids=[seed_message.id],
        confidence=0.9,
    )
    goal = _new_goal(seed_message, seed_act)
    goal["status"] = "ready"
    message = _message(
        "要按支付方式拆，尤其微信和公司转账。昨天是不是发了 8.13？",
        "pay-009",
    )
    linked = MessageAct(
        act_type="request",
        semantic_kind="informational_query",
        operation="reference",
        link_type="goal",
        link_id=goal["id"],
        goal_key="checkout_pay_incident",
        goal="checkout-pay 支付成功率下降事故排查与处理",
        fact_updates=[
            MessageFact(
                key="analysis_scope_payment_method",
                value="需要按支付方式拆解，尤其微信和公司转账",
            ),
            MessageFact(
                key="release_version_question",
                value="昨天是否发了8.13",
            ),
        ],
        requested_effect="read_only",
        durability="durable",
        evidence_message_ids=[message.id],
        confidence=0.9,
    )
    duplicate = MessageAct(
        act_type="question",
        semantic_kind="informational_query",
        operation="open",
        link_type="new_goal",
        goal_key="informational_query_pay_009_2",
        goal="checkout-pay 支付成功率下降事故排查与处理",
        fact_updates=[MessageFact(
            key="release_question",
            value="昨天是否发布了8.13",
        )],
        requested_effect="read_only",
        durability="durable",
        required_capabilities=["deployment_diff"],
        evidence_message_ids=[message.id],
        confidence=0.9,
    )
    intent = IntentResult(message_acts=[linked, duplicate], task_events=[])
    goals = [goal]

    result = _merge_acts_for_test(
        goal_tracks=goals,
        message=message,
        intent_result=intent,
    )

    assert len(intent.message_acts) == 1
    assert intent.message_acts[0].link_id == goal["id"]
    assert len(goals) == 1
    assert result["actionPlan"]["execution_commands"] == []


def test_prefilter_recalls_transformations_and_service_context() -> None:
    assert prefilter_message(_message("把这段英文翻译成中文")).should_analyze
    assert prefilter_message(_message("把刚才内容总结成三点")).should_analyze
    assert prefilter_message(_message("租户是 acme")).should_analyze


def test_compound_coordination_act_cannot_downgrade_durable_goal() -> None:
    store = TaskStateStore()
    message = _message(
        "这个需求需要一起来评估一下，谁来帮我看？需求："
        "设计一个洞察Agent，专门用来洞察各种科技峰会，帮我撰写软文。",
        "m-insight-agent",
    )
    store.add_message(message)
    result = store.merge_intent(
        message,
        IntentResult(
            message_acts=[
                MessageAct(
                    act_type="request",
                    semantic_kind="durable_work",
                    operation="open",
                    link_type="new_goal",
                    goal_key="insight_agent_design",
                    goal="设计洞察 Agent，洞察科技峰会并撰写软文",
                    fact_updates=[{
                        "key": "requirement",
                        "value": "洞察科技峰会并撰写软文",
                    }],
                    requested_effect="reversible",
                    durability="durable",
                    required_capabilities=[
                        "research",
                        "synthesis",
                        "communication",
                    ],
                    evidence_message_ids=[message.id],
                    confidence=0.95,
                ),
                MessageAct(
                    act_type="question",
                    semantic_kind="coordination",
                    operation="open",
                    link_type="new_goal",
                    goal_key="insight_agent_design",
                    goal="谁来帮我评估这个需求",
                    fact_updates=[{
                        "key": "coordination_request",
                        "value": "寻找合适的协作 Agent",
                    }],
                    requested_effect="read_only",
                    durability="immediate",
                    evidence_message_ids=[message.id],
                    confidence=0.9,
                ),
            ],
        ),
        {"provider": "test", "model": "message-act-stub"},
    )

    assert len(store.goal_tracks) == 1
    goal = store.goal_tracks[0]
    assert goal["semantic_kind"] == "durable_work"
    assert goal["durability"] == "durable"
    assert goal["requested_effect"] == "reversible"
    assert goal["goal"] == "设计洞察 Agent，洞察科技峰会并撰写软文"
    assert goal["status"] == "waiting"
    assert set(goal["required_capabilities"]) == {
        "research",
        "synthesis",
        "communication",
    }
    assert goal["facts"]["coordination_request"] == "寻找合适的协作 Agent"
    interactions = result["actionPlan"]["interaction_commands"]
    assert [item["interaction_type"] for item in interactions] == [
        "task_projection_pending"
    ]
    assert store.goal_diagnoses[0]["code"] == "task_projection_missing"


def test_simple_date_question_uses_goal_direct_answer_without_task() -> None:
    engine = GMAgentEngine()

    result = asyncio.run(engine.ingest_message(
        {
            "id": "m-date",
            "groupId": "goal-test",
            "author": "Alice",
            "text": "今天是星期几？",
            "timestamp": "2026-07-29T09:00:00+08:00",
        },
        force_mock=True,
    ))

    snapshot = result["snapshot"]
    assert snapshot["tasks"] == []
    assert snapshot["candidates"] == []
    assert len(snapshot["goalTracks"]) == 1
    assert snapshot["goalTracks"][0]["semantic_kind"] == "informational_query"
    assert snapshot["goalTracks"][0]["status"] == "completed"
    plan = result["merge_result"]["actionPlan"]
    assert plan["execution_commands"] == []
    assert plan["interaction_commands"][0]["interaction_type"] == "direct_answer"
    assert "星期" in plan["interaction_commands"][0]["content"]
    decision = result["merge_result"]["decision"]
    assert decision["model_action"] == "silence"
    assert decision["effective_action"] == "direct_answer"
    assert decision["external_action"] == "group_message"
    assert decision["should_speak"] is True
    assert "星期" in decision["message_draft"]
    assert decision["decision_override"] == "goal_action_plan_authoritative"
    assert result["merge_result"]["llmCall"]["gm_action"] == "direct_answer"


def test_weekday_question_without_punctuation_survives_inform_mislabel() -> None:
    store = TaskStateStore()
    message = _message("今天是星期几", "m-weekday-no-punctuation")
    store.add_message(message)

    result = store.merge_intent(
        message,
        _intent_with_act(MessageAct(
            act_type="inform",
            semantic_kind="informational_query",
            operation="open",
            link_type="new_goal",
            goal_key="weekday_query",
            goal="查询今天是星期几",
            requested_effect="read_only",
            durability="immediate",
            evidence_message_ids=[message.id],
            confidence=0.94,
        )),
        {"provider": "test", "model": "message-act-stub"},
    )

    assert store.goal_tracks[0]["status"] == "completed"
    assert result["actionPlan"]["execution_commands"] == []
    assert result["actionPlan"]["interaction_commands"][0][
        "interaction_type"
    ] == "direct_answer"


def test_group_local_information_question_is_observed_without_gm_interruption() -> None:
    store = TaskStateStore(group_members=[{
        "id": "research-agent",
        "name": "ResearchAgent",
        "actor_type": "agent",
        "metadata": {"capabilities": [{
            "id": "public_search",
            "name": "公开信息检索与调研",
        }]},
    }])
    message = _message(
        "早上好，茶水间那盒写着‘别动’的蛋糕真不能动吗？",
        "m-local-social-query",
    )
    store.add_message(message)

    result = store.merge_intent(
        message,
        _intent_with_act(MessageAct(
            act_type="question",
            semantic_kind="informational_query",
            operation="open",
            link_type="new_goal",
            goal_key="local_cake_question",
            goal="确认茶水间那盒蛋糕能否移动",
            requested_effect="read_only",
            durability="immediate",
            evidence_message_ids=[message.id],
            confidence=0.92,
        )),
        {"provider": "test", "model": "message-act-stub"},
    )

    assert result["actionPlan"]["execution_commands"] == []
    assert result["actionPlan"]["interaction_commands"] == []
    assert store.goal_tracks[0]["query_profile"]["information_scope"] == (
        "conversation_or_local"
    )


def test_generic_public_fact_question_routes_to_research_capability() -> None:
    store = TaskStateStore(group_members=[{
        "id": "research-agent",
        "name": "ResearchAgent",
        "actor_type": "agent",
        "metadata": {"capabilities": [{
            "id": "public_search",
            "name": "公开信息检索与调研",
        }]},
    }])
    message = _message("法国的首都是哪里？", "m-public-fact-query")
    store.add_message(message)

    result = store.merge_intent(
        message,
        _intent_with_act(MessageAct(
            act_type="question",
            semantic_kind="informational_query",
            operation="open",
            link_type="new_goal",
            goal_key="france_capital",
            goal="查询法国的首都",
            requested_effect="read_only",
            durability="immediate",
            evidence_message_ids=[message.id],
            confidence=0.95,
        )),
        {"provider": "test", "model": "message-act-stub"},
    )

    command = result["actionPlan"]["execution_commands"][0]
    assert command["executor"]["id"] == "research-agent"
    assert "public_information_search" in (
        store.goal_tracks[0]["required_capability_concepts"]
    )


def test_goal_planning_projection_preserves_concurrent_risk_reminder() -> None:
    decision = {
        "action": "risk_reminder",
        "external_action": "group_message",
        "internal_policy": "remind",
        "should_speak": True,
        "target_scope": "group",
        "message_draft": "补单观察仍缺少有权限的负责人，请先明确承接人。",
        "reason": "高权限依赖尚未闭环",
        "reason_codes": ["risk_or_blocker", "collaboration_value"],
        "confidence": 0.98,
        "decision_override": "unowned_privileged_dependency_risk_reminder",
        "decision_override_chain": [],
    }
    llm_call: dict = {}
    plan = {
        "id": "plan-risk-and-planning",
        "goal_ids": ["goal-payment"],
        "effective_execution_commands": [],
        "effective_interaction_commands": [],
        "effective_planning_requests": [{
            "request_type": "create_multi_agent_plan",
        }],
    }

    _project_goal_action_plan(
        decision=decision,
        llm_call=llm_call,
        goal_result={"actionPlan": plan},
    )

    assert decision["effective_action"] == "create_agent_task"
    assert decision["external_action"] == "group_message"
    assert decision["should_speak"] is True
    assert "缺少有权限的负责人" in decision["message_draft"]
    assert "unowned_privileged_dependency_risk_reminder" in (
        decision["decision_override_chain"]
    )
    assert llm_call["should_speak"] is True


def test_risk_reminder_preempts_lower_priority_goal_clarification() -> None:
    decision = {
        "action": "risk_reminder",
        "external_action": "group_message",
        "internal_policy": "remind",
        "should_speak": True,
        "target_scope": "group",
        "message_draft": "正式环境发布仍没有可用且有权限的负责人，请立即明确承接人。",
        "reason": "原负责人不可用且当前发言人没有发布权限",
        "reason_codes": ["risk_or_blocker", "missing_required_fields"],
        "confidence": 0.98,
        "decision_override": "unowned_privileged_dependency_risk_reminder",
        "decision_override_chain": [],
    }
    llm_call: dict = {}
    interaction = {
        "id": "interaction-requirements",
        "interaction_type": "requirements_unresolved",
        "goal_id": "goal-release",
        "content": "请补充期望产物和范围。",
        "target_scope": "group",
    }
    plan = {
        "id": "plan-risk-and-requirements",
        "goal_ids": ["goal-release"],
        "effective_execution_commands": [],
        "effective_interaction_commands": [interaction],
        "effective_planning_requests": [],
    }

    _project_goal_action_plan(
        decision=decision,
        llm_call=llm_call,
        goal_result={"actionPlan": plan},
    )

    assert decision["effective_action"] == "risk_reminder"
    assert decision["message_draft"].startswith("正式环境发布")
    assert interaction["interaction_type"] == "ownership_gap"
    assert interaction["content"] == decision["message_draft"]
    assert llm_call["gm_action"] == "risk_reminder"


def test_goal_execution_does_not_hide_concurrent_formal_task_action() -> None:
    decision = {
        "action": "create_agent_task",
        "effective_action": "create_agent_task",
        "external_action": "dispatch_agent",
        "effective_external_action": "dispatch_agent",
        "internal_policy": "dispatch_agent",
        "effective_internal_policy": "dispatch_agent",
        "should_speak": False,
        "message_draft": "已创建客户复盘任务。",
        "reason": "主任务已达到派发条件",
        "reason_codes": ["agent_task_runnable"],
        "decision_override_chain": [],
    }
    llm_call: dict = {"agent_task_id": "agent-task-formal"}
    plan = {
        "effective_execution_commands": [{
            "command_type": "invoke_agent",
            "goal_id": "goal-schedule",
            "executor": {"id": "schedule-agent"},
        }],
        "effective_interaction_commands": [{
            "interaction_type": "accepted",
            "content": "日程调整已接收。",
        }],
        "effective_planning_requests": [],
    }

    _project_goal_action_plan(
        decision=decision,
        llm_call=llm_call,
        goal_result={"actionPlan": plan},
    )

    assert decision["effective_action"] == "create_agent_task"
    assert decision["external_action"] == "dispatch_agent"
    assert decision["goal_action_concurrent"] is True
    assert decision["execution_command_types"] == ["invoke_agent"]
    assert "formal_task_action_preserved_alongside_goal_plan" in (
        decision["decision_override_chain"]
    )


def test_deterministic_policy_clarification_owns_goal_interaction_effect() -> None:
    decision = {
        "action": "ask_clarification",
        "effective_action": "ask_clarification",
        "external_action": "group_message",
        "effective_external_action": "group_message",
        "internal_policy": "clarify",
        "effective_internal_policy": "clarify",
        "should_speak": True,
        "target_scope": "group",
        "message_draft": "请确认名单范围：全量会员还是仅本城，并说明是否排除投诉用户。",
        "reason": "名单范围会阻塞执行。",
        "reason_codes": ["risk_or_blocker"],
        "decision_override_chain": [],
    }
    llm_call: dict = {"action_authority": "deterministic_policy"}
    interaction = {
        "id": "interaction-generic",
        "interaction_type": "requirements_unresolved",
        "goal_id": "goal-list",
        "content": "请补充期望产物或专业要求。",
    }
    plan = {
        "effective_execution_commands": [],
        "effective_interaction_commands": [interaction],
        "effective_planning_requests": [],
    }

    _project_goal_action_plan(
        decision=decision,
        llm_call=llm_call,
        goal_result={"actionPlan": plan},
    )

    assert decision["action"] == "ask_clarification"
    assert "名单范围" in decision["message_draft"]
    assert plan["effective_interaction_commands"] == []
    assert plan["projected_interaction_commands"][0][
        "effect_authority"
    ] == "policy_verdict"
    assert llm_call["goal_interaction_projected_to_policy"] is True


def test_batch_suppression_does_not_restore_superseded_model_clarification() -> None:
    decision = {
        "action": "ask_clarification",
        "effective_action": "ask_clarification",
        "external_action": "group_message",
        "effective_external_action": "group_message",
        "internal_policy": "clarify",
        "effective_internal_policy": "clarify",
        "state_effect": "none",
        "should_speak": True,
        "target_scope": "group",
        "message_draft": "请补充负责人。",
        "reason": "负责人缺失",
        "reason_codes": ["missing_required_fields"],
        "confidence": 0.8,
        "model_action": "ask_clarification",
        "model_external_action": "group_message",
        "model_internal_policy": "clarify",
        "model_state_effect": "none",
        "model_should_speak": True,
        "model_target_scope": "group",
        "model_message_draft": "请补充负责人。",
        "model_reason": "负责人缺失",
        "model_reason_codes": ["missing_required_fields"],
        "model_confidence": 0.8,
        "goal_projection_applied": True,
        "decision_override_chain": ["goal_action_plan_authoritative"],
    }
    llm_call: dict = {}
    plan = {
        "effective_execution_commands": [],
        "effective_interaction_commands": [],
        "effective_planning_requests": [],
        "suppressed_commands": [{"id": "stale-clarification"}],
    }

    _project_goal_action_plan(
        decision=decision,
        llm_call=llm_call,
        goal_result={"actionPlan": plan},
    )

    assert decision["effective_action"] == "silence"
    assert decision["should_speak"] is False
    assert decision["message_draft"] is None


def test_scheduled_action_binds_a_capable_agent_instead_of_null_executor() -> None:
    store = TaskStateStore(group_members=[{
        "id": "agent-schedule",
        "name": "ScheduleAgent",
        "actor_type": "agent",
        "metadata": {"capabilities": [{
            "id": "schedule_update",
            "name": "日程与提醒",
        }]},
    }])
    message = _message("今天 9:50 提醒我同步支付事故进展。", "m-schedule")
    store.add_message(message)

    result = store.merge_intent(
        message,
        _intent_with_act(MessageAct(
            act_type="request",
            semantic_kind="scheduled_action",
            operation="open",
            link_type="new_goal",
            goal_key="payment_incident_reminder",
            goal="提醒同步支付事故进展",
            fact_updates=[{"key": "deadline", "value": "今天 09:50"}],
            required_capabilities=["schedule_update"],
            requested_effect="reversible",
            durability="scheduled",
            evidence_message_ids=[message.id],
            confidence=0.96,
        )),
        {"provider": "test", "model": "message-act-stub"},
    )

    command = result["actionPlan"]["execution_commands"][0]
    assert command["command_type"] == "schedule"
    assert command["executor"]["name"] == "ScheduleAgent"
    assert "ScheduleAgent" in result["actionPlan"]["interaction_commands"][0]["content"]


def test_colloquial_meeting_move_authorizes_schedule_agent() -> None:
    store = TaskStateStore(group_members=[{
        "id": "agent-schedule",
        "name": "ScheduleAgent",
        "actor_type": "agent",
        "metadata": {"capabilities": [{
            "id": "schedule_update",
            "name": "会议日程调整",
        }]},
    }])
    message = _message(
        "顺手帮我把今天的支付复盘会从 14:00 挪到 16:30，还是海棠间，参会人不变。",
        "m-colloquial-reschedule",
    )
    store.add_message(message)
    result = store.merge_intent(
        message,
        _intent_with_act(MessageAct(
            act_type="request",
            semantic_kind="one_shot_action",
            operation="open",
            link_type="new_goal",
            goal_key="meeting_reschedule",
            goal="把支付复盘会从 14:00 挪到 16:30",
            requested_effect="reversible",
            durability="immediate",
            required_capabilities=["schedule_update"],
            evidence_message_ids=[message.id],
            confidence=0.95,
        )),
        {"provider": "test", "model": "message-act-stub"},
    )

    command = result["actionPlan"]["execution_commands"][0]
    assert command["command_type"] == "invoke_agent"
    assert command["executor"]["name"] == "ScheduleAgent"
    assert store.goal_tracks[0]["status"] == "queued"


def test_same_incident_work_and_diagnostic_facets_share_one_goal() -> None:
    store = TaskStateStore()
    message = _message(
        "支付回调延迟从 2s 升到 40s，需要先处置并定位根因。",
        "m-incident-dual-facet",
    )
    store.add_message(message)
    store.merge_intent(
        message,
        IntentResult(
            is_task_related=True,
                message_role_in_task="new_task",
            message_acts=[
                MessageAct(
                    act_type="request",
                    semantic_kind="durable_work",
                    operation="open",
                    link_type="new_goal",
                    goal_key="payment_incident_work",
                    goal="处置支付回调延迟故障",
                    requested_effect="reversible",
                    durability="durable",
                    evidence_message_ids=[message.id],
                    confidence=0.9,
                ),
                MessageAct(
                    act_type="request",
                    semantic_kind="diagnostic_request",
                    operation="open",
                    link_type="new_goal",
                    goal_key="payment_incident_diagnosis",
                    goal="定位支付回调延迟根因",
                    requested_effect="read_only",
                    durability="durable",
                    evidence_message_ids=[message.id],
                    confidence=0.85,
                ),
            ],
        ),
        {"provider": "test", "model": "message-act-stub"},
    )

    assert len(store.goal_tracks) == 1
    assert store.goal_tracks[0]["semantic_kind"] == "durable_work"


def test_task_reference_does_not_reopen_cancelled_goal() -> None:
    initial = _message("准备客户通知初稿。", "m-notice-open")
    goal = _new_goal(initial, MessageAct(
        act_type="request",
        semantic_kind="durable_work",
        operation="open",
        link_type="new_goal",
        goal_key="customer_notice",
        goal="准备客户通知初稿",
        requested_effect="reversible",
        durability="durable",
        evidence_message_ids=[initial.id],
        confidence=0.9,
    ))
    goal["task_refs"] = [{"type": "candidate", "id": "candidate-notice"}]
    message = _message(
        "客户通知任务取消，不需要再写。",
        "m-notice-cancel",
    )
    intent = IntentResult(
        is_task_related=True,
        message_role_in_task="cancel_task",
        message_acts=[MessageAct(
            act_type="request",
            semantic_kind="durable_work",
            operation="open",
            link_type="goal",
            link_id=goal["id"],
            goal_key=goal["semantic_key"],
            goal=goal["goal"],
            requested_effect="reversible",
            durability="durable",
            evidence_message_ids=[message.id],
            confidence=0.95,
        )],
        task_events=[TaskEvent(
            event_type="create",
            operation="propose_update",
            affected_fields=["status"],
            link_type="candidate",
            link_id="candidate-notice",
            formation_signal="task_rejected",
            task_description=StructuredTaskDescription(title="客户通知初稿"),
            evidence_message_ids=[message.id],
            confidence=0.95,
        )],
    )
    result = merge_message_acts(
        goal_tracks=[goal],
        action_plans=[],
        goal_attempts=[],
        goal_diagnoses=[],
        goal_inquiries=[],
        message=message,
        intent_result=intent,
        task_merge_actions=[{"candidate_id": "candidate-notice"}],
        group_members=[],
        message_history=[initial.model_dump(), message.model_dump()],
    )

    assert goal["status"] == "cancelled"
    assert result["goalActions"][0]["status"] == "cancelled"


def test_waiting_goal_without_bound_execution_cancels_without_false_ack() -> None:
    message = _message("确认：客户公告取消。", "m-cancel-waiting")
    goal = _new_goal(message, MessageAct(
        act_type="question",
        semantic_kind="informational_query",
        operation="open",
        link_type="new_goal",
        goal_key="customer_notice_question",
        goal="客户公告是不是不用发了",
        requested_effect="read_only",
        durability="session",
        evidence_message_ids=[message.id],
        confidence=0.9,
    ))
    goal["status"] = "cancelled"
    goal["last_execution_command_id"] = None

    commands, interactions, outcome = _plan_goal_actions(
        goal=goal,
        act=MessageAct(
            act_type="cancel",
            semantic_kind="informational_query",
            operation="cancel",
            link_type="goal",
            link_id=goal["id"],
            evidence_message_ids=[message.id],
            confidence=0.95,
        ),
        message=message,
        group_members=[],
        prior_status="waiting",
        message_history=[message.model_dump()],
        action_plans=[],
        mutation={"change_type": "cancel"},
    )

    assert commands == []
    assert interactions == []
    assert outcome["outcome"] == "cancelled"


def test_terminal_task_title_rebinds_cancel_act_to_the_named_goal() -> None:
    opened = _message("准备会员档案迁移和培训文档。", "m-open-work")
    migration = _new_goal(opened, MessageAct(
        act_type="request",
        semantic_kind="durable_work",
        operation="open",
        link_type="new_goal",
        goal_key="member_profile_migration",
        goal="完成会员档案迁移",
        requested_effect="reversible",
        durability="durable",
        evidence_message_ids=[opened.id],
        confidence=0.9,
    ))
    migration["task_refs"] = [{"type": "candidate", "id": "candidate-migration"}]
    training = _new_goal(opened, MessageAct(
        act_type="request",
        semantic_kind="durable_work",
        operation="open",
        link_type="new_goal",
        goal_key="training_document",
        goal="制作迁移培训文档",
        requested_effect="reversible",
        durability="durable",
        evidence_message_ids=[opened.id],
        confidence=0.9,
    ))
    message = _message(
        "质量看板并入迁移验收，培训文档取消。",
        "m-cancel-training",
    )
    intent = IntentResult(
        is_task_related=True,
        message_role_in_task="cancel_task",
        message_acts=[MessageAct(
            act_type="cancel",
            semantic_kind="durable_work",
            operation="cancel",
            link_type="goal",
            link_id=migration["id"],
            goal_key=migration["semantic_key"],
            goal=migration["goal"],
            requested_effect="reversible",
            durability="durable",
            evidence_message_ids=[message.id],
            confidence=0.96,
        )],
        task_events=[TaskEvent(
            event_type="cancel",
            operation="require_confirmation",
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

    result = merge_message_acts(
        goal_tracks=[migration, training],
        action_plans=[],
        goal_attempts=[],
        goal_diagnoses=[],
        goal_inquiries=[],
        message=message,
        intent_result=intent,
        task_merge_actions=[{"candidate_id": "candidate-migration"}],
        group_members=[],
        message_history=[opened.model_dump(), message.model_dump()],
    )

    assert migration["status"] in {"collecting", "ready"}
    assert training["status"] == "cancelled"
    assert intent.message_acts[0].operation == "cancel"
    assert intent.message_acts[0].link_id == training["id"]
    assert result["goalActions"][0]["goal_id"] == training["id"]


def test_compound_task_events_fill_missing_message_act_and_preserve_each_lane() -> None:
    opened = _message("准备质量看板和培训文档。", "m-open-two-tracks")
    quality = _new_goal(opened, MessageAct(
        act_type="request",
        semantic_kind="durable_work",
        operation="open",
        link_type="new_goal",
        goal_key="quality_dashboard",
        goal="制作迁移质量看板",
        requested_effect="reversible",
        durability="durable",
        evidence_message_ids=[opened.id],
        confidence=0.9,
    ))
    quality["task_refs"] = [{"type": "candidate", "id": "candidate-quality"}]
    training = _new_goal(opened, MessageAct(
        act_type="request",
        semantic_kind="durable_work",
        operation="open",
        link_type="new_goal",
        goal_key="training_document",
        goal="制作迁移培训文档",
        requested_effect="reversible",
        durability="durable",
        evidence_message_ids=[opened.id],
        confidence=0.9,
    ))
    training["task_refs"] = [{"type": "candidate", "id": "candidate-training"}]
    message = _message("质量看板并入迁移验收，培训文档取消。", "m-two-event-one-act")
    intent = IntentResult(
        is_task_related=True,
        message_role_in_task="cancel_task",
        message_acts=[MessageAct(
            act_type="refine",
            semantic_kind="durable_work",
            operation="refine",
            link_type="goal",
            link_id=quality["id"],
            goal_key=quality["semantic_key"],
            goal=quality["goal"],
            requested_effect="reversible",
            durability="durable",
            evidence_message_ids=[message.id],
            confidence=0.95,
        )],
        task_events=[
            TaskEvent(
                event_type="merge",
                operation="require_confirmation",
                affected_fields=["status"],
                link_type="candidate",
                link_id="candidate-quality",
                formation_signal="task_proposed",
                task_description=StructuredTaskDescription(title="质量看板"),
                evidence_message_ids=[message.id],
                reason_codes=["authorized_decision"],
                confidence=0.95,
            ),
            TaskEvent(
                event_type="cancel",
                operation="require_confirmation",
                affected_fields=["status"],
                link_type="candidate",
                link_id="candidate-training",
                formation_signal="task_rejected",
                task_description=StructuredTaskDescription(title="培训文档"),
                evidence_message_ids=[message.id],
                reason_codes=["explicit_cancellation", "authorized_decision"],
                confidence=0.96,
            ),
        ],
    )

    result = merge_message_acts(
        goal_tracks=[quality, training],
        action_plans=[],
        goal_attempts=[],
        goal_diagnoses=[],
        goal_inquiries=[],
        message=message,
        intent_result=intent,
        task_merge_actions=[
            {"candidate_id": "candidate-quality"},
            {"candidate_id": "candidate-training"},
        ],
        group_members=[],
        message_history=[opened.model_dump(), message.model_dump()],
    )

    assert len(intent.message_acts) == 2
    assert quality["status"] in {"collecting", "ready"}
    assert training["status"] == "cancelled"
    assert [item["goal_id"] for item in result["goalActions"]] == [
        quality["id"],
        training["id"],
    ]


def test_explicit_task_deferral_suspends_only_the_linked_goal() -> None:
    opened = _message("先准备恢复方案和事故复盘。", "m-open-recovery")
    recovery = _new_goal(opened, MessageAct(
        act_type="request",
        semantic_kind="durable_work",
        operation="open",
        link_type="new_goal",
        goal_key="recovery",
        goal="支付恢复",
        requested_effect="reversible",
        durability="durable",
        evidence_message_ids=[opened.id],
        confidence=0.9,
    ))
    postmortem = _new_goal(opened, MessageAct(
        act_type="request",
        semantic_kind="durable_work",
        operation="open",
        link_type="new_goal",
        goal_key="incident_postmortem",
        goal="事故复盘材料",
        requested_effect="reversible",
        durability="durable",
        evidence_message_ids=[opened.id],
        confidence=0.9,
    ))
    postmortem["task_refs"] = [{"type": "candidate", "id": "candidate-postmortem"}]
    message = _message("事故复盘任务延期，不在故障恢复前启动。", "m-defer-postmortem")
    intent = IntentResult(
        is_task_related=True,
        message_role_in_task="update_task",
        message_acts=[MessageAct(
            act_type="refine",
            semantic_kind="durable_work",
            operation="refine",
            link_type="goal",
            link_id=postmortem["id"],
            goal_key=postmortem["semantic_key"],
            goal=postmortem["goal"],
            requested_effect="reversible",
            durability="durable",
            evidence_message_ids=[message.id],
            confidence=0.95,
        )],
        task_events=[TaskEvent(
            event_type="block",
            operation="require_confirmation",
            affected_fields=["status", "constraints"],
            link_type="candidate",
            link_id="candidate-postmortem",
            formation_signal="task_rejected",
            task_description=StructuredTaskDescription(
                title="事故复盘材料",
                constraints=["复盘任务延期，不在故障恢复前启动"],
            ),
            evidence_message_ids=[message.id],
            reason_codes=["risk_or_blocker", "authorized_decision"],
            confidence=0.95,
        )],
    )

    merge_message_acts(
        goal_tracks=[recovery, postmortem],
        action_plans=[],
        goal_attempts=[],
        goal_diagnoses=[],
        goal_inquiries=[],
        message=message,
        intent_result=intent,
        task_merge_actions=[{"candidate_id": "candidate-postmortem"}],
        group_members=[],
        message_history=[opened.model_dump(), message.model_dump()],
    )

    assert recovery["status"] != "suspended"
    assert postmortem["status"] == "suspended"
    assert postmortem["last_mutation"]["change_type"] == "task_deferred"


def test_new_goal_reference_operation_is_repaired_before_direct_answer() -> None:
    store = TaskStateStore()
    request = _message("今天是星期几啊？", "m-date-reference")
    store.add_message(request)
    result = store.merge_intent(
        request,
        _intent_with_act(MessageAct(
            act_type="question",
            semantic_kind="informational_query",
            operation="reference",
            link_type="new_goal",
            goal_key="weekday_query",
            goal="查询今天是星期几",
            requested_effect="read_only",
            durability="immediate",
            evidence_message_ids=[request.id],
            confidence=0.95,
        )),
        {"provider": "test", "model": "message-act-stub"},
    )

    assert len(store.goal_tracks) == 1
    assert store.goal_tracks[0]["status"] == "completed"
    assert result["actionPlan"]["interaction_commands"][0][
        "interaction_type"
    ] == "direct_answer"
    assert result["decision"]["effective_action"] == "direct_answer"


def test_fact_correction_does_not_complete_parent_durable_goal() -> None:
    store = TaskStateStore()
    opened = _message(
        "Investigate the checkout incident and prepare a recovery package.",
        "m-incident-open",
    )
    store.add_message(opened)
    store.merge_intent(
        opened,
        _intent_with_act(MessageAct(
            act_type="request",
            semantic_kind="durable_work",
            operation="open",
            link_type="new_goal",
            goal_key="checkout_incident",
            goal="Investigate checkout incident",
            requested_effect="reversible",
            durability="durable",
            evidence_message_ids=[opened.id],
            confidence=0.95,
        )),
        {"provider": "test", "model": "message-act-stub"},
    )
    goal = store.goal_tracks[0]
    prior_status = goal["status"]

    correction = _message(
        "Correction: the canary version was 8.14, not 8.13.",
        "m-version-correction",
    )
    store.add_message(correction)
    store.merge_intent(
        correction,
        _intent_with_act(MessageAct(
            act_type="correct",
            semantic_kind="durable_work",
            operation="resolve",
            link_type="goal",
            link_id=goal["id"],
            goal_key="checkout_incident",
            goal="Investigate checkout incident",
            fact_updates=[{"key": "canary_version", "value": "8.14"}],
            requested_effect="reversible",
            durability="durable",
            evidence_message_ids=[correction.id],
            confidence=0.98,
        )),
        {"provider": "test", "model": "message-act-stub"},
    )

    assert goal["status"] == prior_status
    assert goal["status"] != "completed"
    assert goal["facts"]["canary_version"] == "8.14"


def test_fact_correction_does_not_complete_multi_capability_diagnostic_goal() -> None:
    opened = _message(
        "排查 checkout-pay 成功率下降并评估影响。",
        "m-diagnostic-open",
    )
    goal = _new_goal(
        opened,
        MessageAct(
            act_type="request",
            semantic_kind="diagnostic_request",
            operation="open",
            link_type="new_goal",
            goal_key="checkout_incident",
            goal="排查 checkout-pay 成功率下降事故",
            required_capabilities=["incident_metrics", "incident_coordination"],
            requested_effect="read_only",
            durability="session",
            evidence_message_ids=[opened.id],
            confidence=0.95,
        ),
    )
    goal["status"] = "queued"
    goal["multi_agent_planning_authorized"] = True
    goal["facts"]["client_version_question"] = "事故是否由 8.13 灰度引起"
    store = TaskStateStore()
    store.goal_tracks = [goal]
    store.add_message(opened)
    store.agent_tasks = [{
        "id": "agent-task-incident",
        "source_goal_id": goal["id"],
        "source_goal_revision": goal["revision"],
        "status": "ready_to_plan",
        "planning_ready": True,
    }]
    correction = _message(
        "上条口径纠正一下：昨晚灰度的是 8.14，不是 8.13。",
        "m-diagnostic-correction",
    )
    store.add_message(correction)

    store.merge_intent(
        correction,
        _intent_with_act(MessageAct(
            act_type="correct",
            semantic_kind="diagnostic_request",
            operation="resolve",
            link_type="goal",
            link_id=goal["id"],
            goal_key=goal["semantic_key"],
            goal=goal["goal"],
            fact_updates=[{"key": "canary_version", "value": "8.14"}],
            required_capabilities=["incident_metrics"],
            requested_effect="read_only",
            durability="session",
            evidence_message_ids=[correction.id],
            confidence=0.98,
        )),
        {"provider": "test", "model": "message-act-stub"},
    )

    assert goal["status"] != "completed"
    assert goal["facts"]["canary_version"] == "8.14"
    assert store.agent_tasks[0]["status"] != "completed"


def test_explicit_closure_can_complete_multi_capability_diagnostic_goal() -> None:
    opened = _message("排查支付事故。", "m-diagnostic-open-complete")
    goal = _new_goal(
        opened,
        MessageAct(
            act_type="request",
            semantic_kind="diagnostic_request",
            operation="open",
            link_type="new_goal",
            goal_key="payment_incident",
            goal="排查支付事故",
            required_capabilities=["incident_metrics", "incident_coordination"],
            requested_effect="read_only",
            durability="session",
            evidence_message_ids=[opened.id],
            confidence=0.95,
        ),
    )
    goal["status"] = "queued"
    goal["multi_agent_planning_authorized"] = True
    store = TaskStateStore()
    store.goal_tracks = [goal]
    store.add_message(opened)
    store.agent_tasks = [{
        "id": "agent-task-incident-complete",
        "source_goal_id": goal["id"],
        "source_goal_revision": goal["revision"],
        "status": "ready_to_plan",
        "planning_ready": True,
    }]
    closure = _message(
        "checkout-pay 问题已经修复并恢复正常，可以关闭。",
        "m-diagnostic-complete",
    )
    store.add_message(closure)

    store.merge_intent(
        closure,
        _intent_with_act(MessageAct(
            act_type="correct",
            semantic_kind="diagnostic_request",
            operation="resolve",
            link_type="goal",
            link_id=goal["id"],
            goal_key=goal["semantic_key"],
            goal=goal["goal"],
            fact_updates=[{"key": "resolution", "value": "已恢复正常"}],
            requested_effect="read_only",
            durability="session",
            evidence_message_ids=[closure.id],
            confidence=0.99,
        )),
        {"provider": "test", "model": "message-act-stub"},
    )

    assert goal["status"] == "completed"
    assert store.agent_tasks[0]["status"] == "completed"


def test_event_query_clarifies_scope_then_dispatches_research_with_provenance() -> None:
    store = TaskStateStore(group_members=[
        {
            "id": "agent-research",
            "name": "ResearchAgent",
            "actor_type": "agent",
            "metadata": {
                "capabilities": [{
                    "id": "research",
                    "name": "公开资料调研",
                }],
                "execution": {
                    "backend": "hermes",
                    "agent_key": "research",
                },
            },
        },
        {
            "id": "agent-test",
            "name": "TestAgent",
            "actor_type": "agent",
            "metadata": {
                "capabilities": [{
                    "id": "testing",
                    "name": "测试与证据核验",
                }],
            },
        },
    ])
    question = _message(
        "昨天上海那边发生了什么事情？",
        "m-shanghai-event",
    )
    store.add_message(question)
    first = store.merge_intent(
        question,
        _intent_with_act(MessageAct(
            act_type="request",
            semantic_kind="informational_query",
            operation="open",
            link_type="new_goal",
            goal_key="yesterday_shanghai_incident",
            goal="了解昨天上海地区发生的事件/情况",
            fact_updates=[
                {"key": "location", "value": "上海"},
                {"key": "timeframe", "value": "昨天（2026-07-29）"},
            ],
            requested_effect="read_only",
            durability="session",
            evidence_message_ids=[question.id],
            confidence=0.9,
        )),
        {"provider": "test", "model": "message-act-stub"},
    )

    goal = store.goal_tracks[0]
    first_interaction = first["actionPlan"]["interaction_commands"][0]
    assert first["actionPlan"]["execution_commands"] == []
    assert first_interaction["interaction_type"] == "missing_context"
    assert "具体地点、机构名称或事件线索" in first_interaction["content"]
    assert first_interaction["reply_to_message_id"] == question.id
    assert goal["query_profile"]["query_type"] == "event_lookup"
    assert goal["query_profile"]["missing_slots"] == [
        "specific_event_scope"
    ]
    assert "public_information_search" in goal[
        "required_capability_concepts"
    ]

    clue = ChatMessage(
        id="m-shanghai-event-clue",
        groupId="goal-test",
        author="Security",
        text="听说研发中心那里有人晕倒了",
        timestamp="2026-07-29T09:01:00+08:00",
    )
    store.add_message(clue)
    second = store.merge_intent(
        clue,
        _intent_with_act(MessageAct(
            act_type="inform",
            semantic_kind="informational_query",
            operation="refine",
            link_type="goal",
            link_id=goal["id"],
            goal_key=goal["semantic_key"],
            fact_updates=[{
                "key": "incident_detail",
                "value": "听说研发中心有人晕倒了",
            }],
            requested_effect="read_only",
            durability="session",
            evidence_message_ids=[question.id, clue.id],
            confidence=0.88,
        )),
        {"provider": "test", "model": "message-act-stub"},
    )

    command = second["actionPlan"]["execution_commands"][0]
    interaction = second["actionPlan"]["interaction_commands"][0]
    assert command["command_type"] == "invoke_agent"
    assert command["executor"]["name"] == "ResearchAgent"
    assert command["payload"]["query_profile"]["answer_mode"] == (
        "research_then_reply"
    )
    assert command["payload"]["query_profile"]["source_requirement"] == (
        "authoritative_or_two_independent_sources"
    )
    assert command["payload"]["fact_provenance"]["incident_detail"][
        "epistemic_status"
    ] == "unverified"
    assert interaction["interaction_type"] == "research_started"
    assert "未经核实" in interaction["content"]
    assert interaction["reply_to_message_id"] == clue.id
    assert goal["status"] == "queued"
    assert goal["query_profile"]["missing_slots"] == []
    assert goal["query_profile"]["epistemic_status"] == "unverified"
    assert {
        "public_information_search",
        "source_verification",
        "internal_incident_lookup",
    }.issubset(set(goal["required_capability_concepts"]))
    assert store.tasks == {}
    assert store.candidates == []
    assert store.agent_tasks == []


def test_material_refinement_does_not_repeat_identical_interaction() -> None:
    members = [
        {
            "id": f"agent-{name.lower()}",
            "name": f"{name}Agent",
            "actor_type": "agent",
            "metadata": {"capabilities": []},
        }
        for name in ("Alpha", "Beta")
    ]
    store = TaskStateStore(group_members=members)
    request = _message("帮我处理一下这份材料", "m-generic-request")
    store.add_message(request)
    first = store.merge_intent(
        request,
        _intent_with_act(MessageAct(
            act_type="request",
            semantic_kind="one_shot_action",
            operation="open",
            link_type="new_goal",
            goal_key="generic_material",
            goal="处理这份材料",
            requested_effect="read_only",
            durability="session",
            evidence_message_ids=[request.id],
            confidence=0.9,
        )),
        {"provider": "test", "model": "message-act-stub"},
    )
    first_interaction = first["actionPlan"]["interaction_commands"][0]
    goal = store.goal_tracks[0]

    refinement = _message("材料来自官网", "m-generic-refinement")
    store.add_message(refinement)
    second = store.merge_intent(
        refinement,
        _intent_with_act(MessageAct(
            act_type="inform",
            semantic_kind="one_shot_action",
            operation="refine",
            link_type="goal",
            link_id=goal["id"],
            goal_key=goal["semantic_key"],
            fact_updates=[{"key": "source", "value": "官网"}],
            requested_effect="read_only",
            durability="session",
            evidence_message_ids=[request.id, refinement.id],
            confidence=0.9,
        )),
        {"provider": "test", "model": "message-act-stub"},
    )
    second_interaction = second["actionPlan"]["interaction_commands"][0]

    assert second_interaction["content"] != first_interaction["content"]
    assert second_interaction["content"].startswith("已记录这条新增信息")
    assert second_interaction["reply_to_message_id"] == refinement.id
    assert second_interaction[
        "revised_from_duplicate_interaction_id"
    ] == first_interaction["id"]


def test_goal_interaction_outbox_keeps_action_plan_identity_for_im_rendering() -> None:
    with tempfile.TemporaryDirectory() as temp_dir:
        core = GMAgentCoreService(db_path=Path(temp_dir) / "gmagent.db")
        inbound = IMMessageEvent.model_validate({
            "eventId": "evt-date-outbox",
            "tenantId": "tenant-im-feed",
            "platform": "test-im",
            "conversation": {"id": "group-im-feed"},
            "messageId": "msg-date-outbox",
            "sender": {
                "id": "alice",
                "displayName": "Alice",
                "actorType": "human",
            },
            "content": {"text": "今天是星期几？"},
            "timestamp": "2026-07-29T09:00:00+08:00",
            "forceMock": True,
        })

        response = asyncio.run(core.ingest_im_event(inbound))
        group_key = response["group"]["groupKey"]
        action_plan = response["analysis"]["merge_result"]["actionPlan"]
        interaction = action_plan["effective_interaction_commands"][0]
        im_items = core.store.list_outbox(
            group_key=group_key,
            channel="im",
        )

        assert len(im_items) == 1
        payload = im_items[0]["payload"]
        assert payload["actionPlanId"] == action_plan["id"]
        assert payload["interactionId"] == interaction["id"]
        assert payload["interactionType"] == "direct_answer"
        assert payload["replyToMessageId"] == "msg-date-outbox"
        assert "星期" in payload["content"]


def test_untyped_mock_diagnostic_fails_closed_without_text_heuristic() -> None:
    engine = GMAgentEngine(group_members=[_support_agent()])

    result = asyncio.run(engine.ingest_message(
        {
            "id": "m-permission",
            "groupId": "goal-test",
            "author": "Alice",
            "text": "我 Agent 注册时提示没有权限，是什么问题？",
            "timestamp": "2026-07-29T09:00:00+08:00",
        },
        force_mock=True,
    ))

    snapshot = result["snapshot"]
    assert snapshot["tasks"] == []
    assert snapshot["candidates"] == []
    goal = snapshot["goalTracks"][0]
    assert goal["semantic_kind"] == "diagnostic_request"
    assert goal["status"] == "collecting"
    plan = result["merge_result"]["actionPlan"]
    assert plan["effective_execution_commands"] == []
    assert plan["effective_interaction_commands"] == []
    decision = result["merge_result"]["decision"]
    assert decision["effective_action"] == "silence"
    assert decision["external_action"] == "none"


def test_execution_suppression_does_not_invent_a_text_based_answer() -> None:
    message = _message(
        "我注册 Agent 一直 403，提示没权限，这一般是哪儿没配呀？",
        "m-diagnostic-execute",
    )
    command = {
        "id": "command-diagnostic",
        "goal_id": "goal-diagnostic",
        "command_type": "invoke_agent",
        "status": "requested",
    }
    interaction = {
        "id": "interaction-diagnostic",
        "goal_id": "goal-diagnostic",
        "interaction_type": "accepted",
        "content": "已提交 Agent。",
    }
    plan = {
        "execution_commands": [dict(command)],
        "effective_execution_commands": [dict(command)],
        "interaction_commands": [dict(interaction)],
        "effective_interaction_commands": [dict(interaction)],
    }
    goal_result = {"actionPlan": plan}
    goals = [{
        "id": "goal-diagnostic",
        "status": "queued",
        "execution_binding": {"command_id": "command-diagnostic"},
    }]
    meta: dict = {}

    _suppress_goal_execution_without_model_authorization(
        {"action": "execute_agent"},
        goal_result,
        goals,
        message,
        meta,
    )

    assert plan["execution_commands"] == []
    assert plan["effective_execution_commands"] == []
    assert plan["interaction_commands"] == []
    assert plan["effective_interaction_commands"] == []
    assert meta["goal_execution_authorization"]["replacement"] == "observe"


def test_unaddressed_human_deliverable_request_cannot_dispatch_agent() -> None:
    message = ChatMessage(
        id="m-human-deliverable",
        groupId="release-group",
        author="客户成功-糖糖",
        text="收到，旧稿我标作废。那给我一份可能受影响的客户名单和解释口径就行。",
        timestamp="2026-08-12T18:06:00+08:00",
    )
    command = {
        "id": "command-release-risk",
        "goal_id": "goal-release-risk",
        "command_type": "invoke_agent",
        "status": "requested",
    }
    interaction = {
        "id": "interaction-release-risk",
        "goal_id": "goal-release-risk",
        "interaction_type": "accepted",
        "content": "已向发布风险助手提交。",
    }
    plan = {
        "execution_commands": [dict(command)],
        "effective_execution_commands": [dict(command)],
        "interaction_commands": [dict(interaction)],
        "effective_interaction_commands": [dict(interaction)],
    }
    meta: dict = {}

    _suppress_goal_execution_without_model_authorization(
        {
            "action": "execute_agent",
            "addressing_basis": "explicit_assistant_request",
        },
        {"actionPlan": plan},
        [{
            "id": "goal-release-risk",
            "status": "queued",
            "execution_binding": {"command_id": "command-release-risk"},
        }],
        message,
        meta,
        group_members=[
            {"name": "客户成功-糖糖", "role": "customer_success"},
            {
                "id": "agent-release-risk",
                "displayName": "发布风险助手",
                "actorType": "agent",
            },
        ],
    )

    assert plan["effective_execution_commands"] == []
    assert plan["effective_interaction_commands"] == []
    assert meta["goal_execution_authorization"] == {
        "verdict": "suppressed",
        "modelExecutionAction": "execute_agent",
        "observableAuthority": False,
        "commandIds": ["command-release-risk"],
        "replacement": "observe",
    }


def test_missing_history_is_diagnosed_before_agent_matching() -> None:
    store = TaskStateStore(group_members=_report_agents())
    message = _message("总结一下群内提出的问题，出一份报告", "m-summary")
    store.add_message(message)

    result = store.merge_intent(
        message,
        _intent_with_act(MessageAct(
            act_type="request",
            semantic_kind="one_shot_action",
            operation="open",
            link_type="new_goal",
            goal_key="summary_report",
            goal="总结群内提出的问题并出一份报告",
            requested_effect="read_only",
            durability="immediate",
            evidence_message_ids=[message.id],
            confidence=0.92,
        )),
        {"provider": "test", "model": "message-act-stub"},
    )

    goal = store.goal_tracks[0]
    diagnosis = store.goal_diagnoses[0]
    attempt = store.goal_attempts[0]
    interaction = result["actionPlan"]["interaction_commands"][0]
    assert goal["status"] == "waiting"
    assert goal["semantic_kind"] == "one_shot_action"
    assert diagnosis["code"] == "missing_context"
    assert diagnosis["stage"] == "input_preflight"
    assert diagnosis["missing_inputs"][0]["type"] == "group_message_history"
    assert {
        "conversation_summarization",
        "issue_clustering",
        "report_generation",
    }.issubset(set(diagnosis["required_capability_concepts"]))
    assert {item["name"] for item in diagnosis["agent_matches"] if item["matched"]} == {
        "DataAgent",
        "WritingAgent",
    }
    assert attempt["diagnosis_id"] == diagnosis["id"]
    assert interaction["interaction_type"] == "missing_context"
    assert "历史群聊内容" in interaction["content"]
    assert result["actionPlan"]["execution_commands"] == []


def test_goal_capability_inquiry_is_read_only_and_does_not_retry() -> None:
    store = TaskStateStore(group_members=_report_agents())
    first = _message("总结一下群内提出的问题，出一份报告", "m-summary")
    store.add_message(first)
    store.merge_intent(
        first,
        _intent_with_act(MessageAct(
            act_type="request",
            semantic_kind="one_shot_action",
            operation="open",
            link_type="new_goal",
            goal_key="summary_report",
            goal="总结群内提出的问题并出一份报告",
            requested_effect="read_only",
            durability="immediate",
            evidence_message_ids=[first.id],
            confidence=0.92,
        )),
        {"provider": "test", "model": "message-act-stub"},
    )
    goal = store.goal_tracks[0]
    original_revision = goal["revision"]
    original_kind = goal["semantic_kind"]
    original_attempt_count = len(store.goal_attempts)

    second = _message("你需要什么样能力的 Agent？", "m-capability")
    store.add_message(second)
    result = store.merge_intent(
        second,
        _intent_with_act(MessageAct(
            act_type="question",
            semantic_kind="informational_query",
            operation="refine",
            link_type="goal",
            link_id=goal["id"],
            goal_key=goal["semantic_key"],
            goal=goal["goal"],
            requested_effect="read_only",
            durability="immediate",
            evidence_message_ids=[first.id, second.id],
            confidence=0.9,
        )),
        {"provider": "test", "model": "message-act-stub"},
    )

    interaction = result["actionPlan"]["interaction_commands"][0]
    inquiry = store.goal_inquiries[0]
    assert goal["revision"] == original_revision
    assert goal["semantic_kind"] == original_kind
    assert len(store.goal_attempts) == original_attempt_count
    assert inquiry["read_only"] is True
    assert inquiry["query_types"] == ["required_capabilities"]
    assert inquiry["diagnosis_id"] == store.goal_diagnoses[0]["id"]
    assert interaction["interaction_type"] == "goal_diagnosis_answer"
    assert "群聊内容读取与摘要" in interaction["content"]
    assert "问题提取与归类" in interaction["content"]
    assert "报告组织与生成" in interaction["content"]
    assert "DataAgent" in interaction["content"]
    assert "WritingAgent" in interaction["content"]
    assert "真正阻塞" in interaction["content"]
    assert result["actionPlan"]["execution_commands"] == []
    restored = TaskStateStore(group_members=_report_agents())
    restored.restore(store.snapshot())
    assert restored.goal_attempts[0]["id"] == store.goal_attempts[0]["id"]
    assert restored.goal_diagnoses[0]["id"] == store.goal_diagnoses[0]["id"]
    assert restored.goal_inquiries[0]["id"] == store.goal_inquiries[0]["id"]


def test_batched_goal_inquiry_reuses_goal_and_consolidates_group_reply() -> None:
    engine = GMAgentEngine(group_members=_report_agents())

    result = asyncio.run(engine.ingest_message_batch(
        [
            {
                "id": "m-batch-summary",
                "groupId": "goal-test",
                "author": "Alice",
                "text": "总结一下群内提出的问题，出一份报告",
                "timestamp": "2026-07-29T09:00:00+08:00",
                "metadata": {"sequence": 1},
            },
            {
                "id": "m-batch-capability",
                "groupId": "goal-test",
                "author": "Alice",
                "text": "你需要什么样能力的 Agent？",
                "timestamp": "2026-07-29T09:00:01+08:00",
                "metadata": {"sequence": 2},
            },
        ],
        force_mock=True,
        batch_id="batch-goal-diagnosis",
    ))

    snapshot = result["snapshot"]
    assert len(snapshot["goalTracks"]) == 1
    assert len(snapshot["goalAttempts"]) == 1
    assert len(snapshot["goalDiagnoses"]) == 1
    assert len(snapshot["goalInquiries"]) == 1
    first_plan = result["items"][0]["analysis"]["merge_result"]["actionPlan"]
    second_plan = result["items"][1]["analysis"]["merge_result"]["actionPlan"]
    assert first_plan["effective_interaction_commands"] == []
    assert first_plan["suppressed_commands"][0]["reason"] == (
        "consolidated_by_later_goal_inquiry"
    )
    answer = second_plan["effective_interaction_commands"][0]
    assert answer["interaction_type"] == "goal_diagnosis_answer"
    assert "DataAgent" in answer["content"]
    assert "WritingAgent" in answer["content"]
    assert second_plan["effective_execution_commands"] == []


def test_empty_capability_list_never_means_capability_unavailable() -> None:
    store = TaskStateStore(group_members=_report_agents())
    context = _message("刚才讨论了登录失败和结算超时。", "m-context")
    store.add_message(context)
    request = _message("总结一下群内提出的问题，出一份报告", "m-summary")
    store.add_message(request)

    result = store.merge_intent(
        request,
        _intent_with_act(MessageAct(
            act_type="request",
            semantic_kind="one_shot_action",
            operation="open",
            link_type="new_goal",
            goal_key="summary_report",
            goal="总结群内提出的问题并出一份报告",
            requested_effect="read_only",
            durability="immediate",
            required_capabilities=[],
            evidence_message_ids=[request.id],
            confidence=0.92,
        )),
        {"provider": "test", "model": "message-act-stub"},
    )

    diagnosis = store.goal_diagnoses[0]
    interaction = result["actionPlan"]["interaction_commands"][0]
    assert diagnosis["code"] == "multi_agent_required"
    assert interaction["interaction_type"] == "planning_requested"
    assert interaction["interaction_type"] != "capability_unavailable"
    assert len(result["actionPlan"]["planning_requests"]) == 1
    assert len(store.agent_tasks) == 1
    agent_task = store.agent_tasks[0]
    assert agent_task["status"] == "ready_to_plan"
    assert agent_task["planning_ready"] is True
    assert agent_task["source_goal_id"] == store.goal_tracks[0]["id"]
    assert {item["name"] for item in agent_task["recommended_team"]} == {
        "DataAgent",
        "WritingAgent",
    }
    assert result["decision"]["effective_action"] == "create_agent_task"
    graph_result = asyncio.run(TaskDecomposer().decompose(
        agent_task,
        group_members=_report_agents(),
        group_key="goal-test",
        model="mock",
        source_agent_task_id=agent_task["id"],
        force_mock=True,
        persist=False,
    ))
    assert graph_result.graph["nodes"]
    assert {item.agent_id for item in graph_result.assignments}.issubset({
        "agent-data",
        "agent-writing",
    })


def test_goal_planning_reuses_preexisting_formal_task_envelope() -> None:
    store = TaskStateStore()
    message = _message(
        "回滚也要覆盖 SSO 配置版本，别让数据和身份两边不一致。",
        "golive-022",
    )
    for message_id, text in (
        ("golive-006", "北辰上线需要数据映射、SSO、安全和 UAT。"),
        ("golive-021", "周一 18 点前整合完整上线包。"),
        (message.id, message.text),
    ):
        store.add_message(_message(text, message_id))
    goal_id = "goal-golive"
    store.goal_tracks = [{
        "id": goal_id,
        "revision": 4,
        "goal": "周一 18 点前整合上线包，覆盖数据、SSO、安全、UAT 和回滚",
        "facts": {"deliverable": "完整可执行上线包"},
        "evidence_message_ids": ["golive-006", "golive-021", message.id],
    }]
    formal_id = "agent-task-formal-golive"
    store.agent_tasks = [{
        "id": formal_id,
        "created_at": "2026-07-29T08:00:00Z",
        "updated_at": "2026-07-29T08:00:00Z",
        "status": "awaiting_dispatch_authorization",
        "source_task_id": "task-golive",
        "source_track_id": "candidate-golive",
        "source_goal_id": None,
        "title": "北辰上线包整合",
        "objective": "整合数据映射、SSO、安全、UAT、切换和回滚",
        "deliverable": "完整可执行上线包",
        "target_agent": None,
        "evidence_message_ids": ["golive-006", "golive-021"],
        "provenance_history": [],
        "reason_codes": ["system_planning_requested"],
    }]
    goal_result = {
        "goalActions": [],
        "actionPlan": {
            "effective_planning_requests": [{
                "id": "planning-golive-r4",
                "goal_id": goal_id,
                "request_type": "revise_multi_agent_plan",
                "objective": (
                    "周一 18 点前整合上线包，覆盖数据映射、SSO、安全、"
                    "UAT、切换和回滚"
                ),
                "evidence_message_ids": [
                    "golive-006", "golive-021", message.id,
                ],
                "recommended_team": [],
            }],
        },
    }
    meta: dict[str, object] = {"provider": "test", "model": "test"}

    result = store._record_goal_agent_task_if_requested(
        message,
        IntentResult(),
        meta,
        goal_result,
    )

    assert result is store.agent_tasks[0]
    assert len(store.agent_tasks) == 1
    assert result["id"] == formal_id
    assert result["source_task_id"] == "task-golive"
    assert result["source_goal_id"] is None
    assert result["absorbed_source_goal_ids"] == [goal_id]
    assert result["goal_planning_revisions"] == {goal_id: 4}
    assert message.id in result["evidence_message_ids"]
    assert meta["agent_task_record_action"] == "coalesced"


def test_multi_agent_capability_observation_waits_for_explicit_request() -> None:
    store = TaskStateStore(group_members=_report_agents())
    monitor = _message(
        "监控告警：登录错误与结算超时同时升高。",
        "m-monitor-observation",
    )
    store.add_message(monitor)

    observed = store.merge_intent(
        monitor,
        _intent_with_act(MessageAct(
            act_type="inform",
            semantic_kind="diagnostic_request",
            operation="open",
            link_type="new_goal",
            goal_key="incident_observation",
            goal="分析登录错误与结算超时",
            required_capabilities=["incident_analysis", "communication"],
            requested_effect="read_only",
            durability="session",
            evidence_message_ids=[monitor.id],
            confidence=0.95,
        )),
        {"provider": "test", "model": "message-act-stub"},
    )

    assert observed["actionPlan"]["planning_requests"] == []
    assert observed["actionPlan"]["interaction_commands"] == []
    assert store.agent_tasks == []
    assert store.goal_tracks[0]["status"] == "collecting"

    request = _message("请开始分析并整理一份处置报告。", "m-incident-request")
    store.add_message(request)
    requested = store.merge_intent(
        request,
        _intent_with_act(MessageAct(
            act_type="request",
            semantic_kind="diagnostic_request",
            operation="refine",
            link_type="goal",
            link_id=store.goal_tracks[0]["id"],
            goal_key=store.goal_tracks[0]["semantic_key"],
            goal="分析登录错误与结算超时并形成处置报告",
            required_capabilities=["incident_analysis", "communication"],
            requested_effect="read_only",
            durability="session",
            evidence_message_ids=[monitor.id, request.id],
            confidence=0.95,
        )),
        {"provider": "test", "model": "message-act-stub"},
    )

    assert len(requested["actionPlan"]["planning_requests"]) == 1
    assert len(store.agent_tasks) == 1


def test_tentative_request_label_does_not_authorize_multi_agent_planning() -> None:
    store = TaskStateStore(group_members=_report_agents())
    context = _message(
        "刚才讨论了登录失败、结算超时和各自的影响数据。",
        "m-tentative-context",
    )
    store.add_message(context)
    proposal = _message(
        "要不先把群里提到的问题整理一下，再考虑要不要出报告？",
        "m-tentative-report",
    )
    store.add_message(proposal)

    result = store.merge_intent(
        proposal,
        _intent_with_act(MessageAct(
            # Deliberately reproduce a provider mislabel: the semantic guard
            # must still honor the tentative language in the source message.
            act_type="request",
            semantic_kind="one_shot_action",
            operation="open",
            link_type="new_goal",
            goal_key="tentative_summary_report",
            goal="整理群内问题并形成报告",
            requested_effect="read_only",
            durability="session",
            required_capabilities=["incident_analysis", "communication"],
            evidence_message_ids=[proposal.id],
            confidence=0.9,
        )),
        {"provider": "test", "model": "message-act-stub"},
    )

    assert result["actionPlan"]["planning_requests"] == []
    assert store.agent_tasks == []
    assert store.goal_tracks[0]["multi_agent_planning_authorized"] is False
    assert store.goal_tracks[0]["status"] == "collecting"


def test_self_execution_commitment_does_not_authorize_agent_work() -> None:
    act = MessageAct(
        act_type="request",
        semantic_kind="one_shot_action",
        operation="open",
        link_type="new_goal",
        goal_key="uat_acceptance",
        goal="完成 UAT 验收测试并确认验收人",
        requested_effect="read_only",
        durability="session",
        required_capabilities=["data_analysis", "acceptance_testing"],
        evidence_message_ids=["m-self-commitment"],
        confidence=0.9,
    )

    assert _act_authorizes_execution(_message(
        "那 UAT 时间很紧。我至少要测登录、权限同步、3 万数据抽样、"
        "日志导出和失败重跑。验收人还是客户的林老师吗？",
        "m-self-commitment",
    ), act) is False


def test_internal_question_followed_by_deadline_does_not_authorize_work() -> None:
    act = MessageAct(
        act_type="request",
        semantic_kind="durable_work",
        operation="open",
        link_type="new_goal",
        goal_key="image_authorization",
        goal="补齐商场图片商业授权",
        requested_effect="reversible",
        durability="durable",
        evidence_message_ids=["m-owner-question-deadline"],
        confidence=0.9,
    )

    assert _act_authorizes_execution(_message(
        "谁去找商场补授权？五点就截单，别到四点五十才发现没人问。",
        "m-owner-question-deadline",
    ), act) is False


def test_explicit_delegation_overrides_self_execution_context() -> None:
    act = MessageAct(
        act_type="request",
        semantic_kind="one_shot_action",
        operation="open",
        link_type="new_goal",
        goal_key="uat_result_summary",
        goal="整理 UAT 结果",
        evidence_message_ids=["m-delegated"],
        confidence=0.9,
    )

    assert _act_authorizes_execution(_message(
        "登录和权限同步我来测，麻烦帮我整理结果和失败项。",
        "m-delegated",
    ), act) is True


def test_factual_confirmation_does_not_authorize_execution() -> None:
    factual = MessageAct(
        # Deliberately reproduce a provider mislabel.  A factual answer must
        # not inherit execution authority merely from the act_type value.
        act_type="confirm",
        semantic_kind="durable_work",
        operation="confirm",
        link_type="goal",
        link_id="goal-uat",
        goal="确认 UAT 验收人",
        evidence_message_ids=["m-factual-confirmation"],
        confidence=0.9,
    )
    executable = factual.model_copy(update={
        "evidence_message_ids": ["m-execution-confirmation"],
    })

    assert _act_authorizes_execution(_message(
        "对，验收人是林老师，陈总只看演示。",
        "m-factual-confirmation",
    ), factual) is False
    assert _act_authorizes_execution(_message(
        "确认按这个方案执行。",
        "m-execution-confirmation",
    ), executable) is True


def test_provider_labelled_safety_constraint_does_not_authorize_execution() -> None:
    act = MessageAct(
        # Reproduce a provider error from a real migration chat: a safety fact
        # is a Goal constraint, not an instruction to export production data.
        act_type="request",
        semantic_kind="safety",
        operation="open",
        link_type="new_goal",
        goal_key="migration_export_approval",
        goal="生产数据导出需要安全审批",
        requested_effect="privileged",
        durability="session",
        evidence_message_ids=["m-export-approval"],
        confidence=0.93,
    )

    assert _act_authorizes_execution(_message(
        "生产数据导出需要安全审批，审批单现在还没看到，未审批不能做全量导出。",
        "m-export-approval",
    ), act) is False


def test_internal_state_summary_preserves_goal_and_model_grounded_reply() -> None:
    store = TaskStateStore(group_members=[{
        "id": "user-helen",
        "name": "Lead-Helen",
        "actor_type": "human",
        "decision_authority": True,
    }])
    initial = _message(
        "支付回调故障正在处理中，Helen 负责最终裁决。",
        "m-incident-state",
    )
    store.add_message(initial)
    store.merge_intent(
        initial,
        _intent_with_act(MessageAct(
            act_type="inform",
            semantic_kind="durable_work",
            operation="open",
            link_type="new_goal",
            goal_key="payment_incident",
            goal="处置支付回调故障",
            requested_effect="reversible",
            durability="durable",
            evidence_message_ids=[initial.id],
            confidence=0.95,
        )),
        {"provider": "test", "model": "message-act-stub"},
    )
    goal = store.goal_tracks[0]
    original_revision = goal["revision"]
    original_kind = goal["semantic_kind"]
    draft = (
        "当前责任人：Helen（回滚裁决）；决策点：是否回滚；"
        "10 分钟内必须确认回滚方案。"
    )
    request = _message(
        "@GM 请在群里总结当前责任人、决策点和 10 分钟内必须确认的问题。",
        "m-incident-summary",
    )
    store.add_message(request)
    result = store.merge_intent(
        request,
        IntentResult(
            is_task_related=False,
            message_role_in_task="ask_help",
            message_acts=[MessageAct(
                # Reproduce a second provider inconsistency: ``open`` and a
                # weaker kind must not rewrite the linked durable Goal.
                act_type="request",
                semantic_kind="one_shot_action",
                operation="open",
                link_type="goal",
                link_id=goal["id"],
                goal_key=goal["semantic_key"],
                goal="总结故障任务状态",
                requested_effect="read_only",
                durability="immediate",
                evidence_message_ids=[request.id],
                confidence=0.94,
            )],
            task_events=[],
            should_gm_agent_speak=True,
            gm_agent_decision=GmAgentDecision(
                action="group_sync",
                target_scope="group",
                message_draft=draft,
                reason="用户请求读取当前任务状态",
                confidence=0.96,
            ),
        ),
        {"provider": "test", "model": "message-act-stub"},
    )

    assert goal["revision"] == original_revision
    assert goal["semantic_kind"] == original_kind
    assert goal["multi_agent_planning_authorized"] is False
    assert result["actionPlan"]["execution_commands"] == []
    assert result["actionPlan"]["planning_requests"] == []
    assert result["actionPlan"]["interaction_commands"] == []
    assert result["decision"]["effective_action"] == "group_sync"
    assert result["decision"]["message_draft"] == draft
    assert store.goal_inquiries[-1]["response_source"] == "model_grounded_state"


def test_unlinked_read_only_transformation_is_bound_to_only_active_goal() -> None:
    store = TaskStateStore(group_members=[{
        "id": "user-helen",
        "name": "Lead-Helen",
        "actor_type": "human",
        "decision_authority": True,
    }])
    initial = _message(
        "支付回调故障正在处理中，Helen 负责最终裁决。",
        "m-incident-state-unlinked",
    )
    store.add_message(initial)
    store.merge_intent(
        initial,
        _intent_with_act(MessageAct(
            act_type="inform",
            semantic_kind="durable_work",
            operation="open",
            link_type="new_goal",
            goal_key="payment_incident_unlinked",
            goal="处置支付回调故障",
            requested_effect="reversible",
            durability="durable",
            evidence_message_ids=[initial.id],
            confidence=0.95,
        )),
        {"provider": "test", "model": "message-act-stub"},
    )
    goal = store.goal_tracks[0]
    original_revision = goal["revision"]
    request = _message(
        "@GM 请在群里总结当前责任人、决策点和 10 分钟内必须确认的问题。",
        "m-incident-summary-unlinked",
    )
    store.add_message(request)
    draft = "责任人 Helen；决策点是是否回滚；10 分钟内确认回滚方案。"
    result = store.merge_intent(
        request,
        IntentResult(
            is_task_related=False,
            message_role_in_task="ask_help",
            message_acts=[MessageAct(
                act_type="request",
                semantic_kind="transformation_request",
                operation="open",
                link_type="new_goal",
                goal_key="summary_incident_status",
                goal="总结当前责任人和决策点",
                fact_updates=[
                    MessageFact(key="deliverable", value="群内状态总结"),
                    MessageFact(key="deadline", value="10分钟内"),
                ],
                requested_effect="read_only",
                durability="durable",
                evidence_message_ids=[request.id],
                confidence=0.94,
            )],
            task_events=[],
            should_gm_agent_speak=True,
            gm_agent_decision=GmAgentDecision(
                action="group_sync",
                target_scope="group",
                message_draft=draft,
                reason="读取已有任务状态",
                confidence=0.96,
            ),
        ),
        {"provider": "test", "model": "message-act-stub"},
    )

    assert len(store.goal_tracks) == 1
    assert goal["revision"] == original_revision
    assert store.goal_inquiries[-1]["response_source"] == "model_grounded_state"
    assert result["actionPlan"]["interaction_commands"] == []
    assert result["decision"]["message_draft"] == draft


def test_unlinked_state_read_binds_to_uniquely_recent_goal_among_many() -> None:
    store = TaskStateStore(group_members=[{
        "id": "user-helen",
        "name": "Lead-Helen",
        "actor_type": "human",
    }])
    old_message = _message("设计客户活动海报。", "m-old-goal")
    store.add_message(old_message)
    store.merge_intent(
        old_message,
        _intent_with_act(MessageAct(
            act_type="request",
            semantic_kind="durable_work",
            operation="open",
            link_type="new_goal",
            goal_key="campaign_poster",
            goal="设计客户活动海报",
            requested_effect="reversible",
            durability="durable",
            evidence_message_ids=[old_message.id],
            confidence=0.9,
        )),
        {"provider": "test", "model": "message-act-stub"},
    )
    current_message = _message("处置支付回调故障。", "m-current-goal")
    store.add_message(current_message)
    store.merge_intent(
        current_message,
        _intent_with_act(MessageAct(
            act_type="request",
            semantic_kind="durable_work",
            operation="open",
            link_type="new_goal",
            goal_key="payment_incident_recent",
            goal="处置支付回调故障",
            requested_effect="reversible",
            durability="durable",
            evidence_message_ids=[current_message.id],
            confidence=0.9,
        )),
        {"provider": "test", "model": "message-act-stub"},
    )
    current_goal = store.goal_tracks[-1]
    update = _message("故障失败率仍在上涨。", "m-current-update")
    store.add_message(update)
    store.merge_intent(
        update,
        _intent_with_act(MessageAct(
            act_type="inform",
            semantic_kind="task_update",
            operation="refine",
            link_type="goal",
            link_id=current_goal["id"],
            goal_key=current_goal["semantic_key"],
            goal=current_goal["goal"],
            fact_updates=[MessageFact(key="impact", value="失败率仍在上涨")],
            requested_effect="reversible",
            durability="durable",
            evidence_message_ids=[update.id],
            confidence=0.9,
        )),
        {"provider": "test", "model": "message-act-stub"},
    )
    request = _message(
        "@GM 请总结当前责任人、决策点和待确认的问题。",
        "m-current-summary",
    )
    store.add_message(request)
    result = store.merge_intent(
        request,
        IntentResult(
            is_task_related=False,
            message_role_in_task="ask_help",
            message_acts=[MessageAct(
                act_type="request",
                semantic_kind="transformation_request",
                operation="open",
                link_type="none",
                goal_key="current_state_summary",
                goal="总结当前责任人和决策点",
                requested_effect="read_only",
                durability="immediate",
                evidence_message_ids=[request.id],
                confidence=0.9,
            )],
            should_gm_agent_speak=True,
            gm_agent_decision=GmAgentDecision(
                action="group_sync",
                target_scope="group",
                message_draft="当前故障责任人与决策点汇总。",
                reason="读取当前主题状态",
                confidence=0.9,
            ),
        ),
        {"provider": "test", "model": "message-act-stub"},
    )

    assert len(store.goal_tracks) == 2
    assert store.goal_inquiries[-1]["goal_id"] == current_goal["id"]
    assert result["decision"]["message_draft"] == "当前故障责任人与决策点汇总。"


def test_owner_inquiry_does_not_duplicate_actionable_ownership_reply() -> None:
    store = TaskStateStore(group_members=[{
        "id": "user-pm",
        "name": "PM-Alice",
        "actor_type": "human",
        "decision_authority": True,
    }])
    initial = _message("支付故障正在处理。", "m-owner-gap-goal")
    store.add_message(initial)
    store.merge_intent(
        initial,
        _intent_with_act(MessageAct(
            act_type="request",
            semantic_kind="durable_work",
            operation="open",
            link_type="new_goal",
            goal_key="payment_owner_gap",
            goal="处置支付故障",
            requested_effect="reversible",
            durability="durable",
            evidence_message_ids=[initial.id],
            confidence=0.9,
        )),
        {"provider": "test", "model": "message-act-stub"},
    )
    goal = store.goal_tracks[0]
    request = _message(
        "先止血，用户失败不能继续扩大。谁来做最终方案？",
        "m-owner-gap-question",
    )
    store.add_message(request)
    result = store.merge_intent(
        request,
        IntentResult(
            is_task_related=True,
            message_role_in_task="ask_help",
            message_acts=[
                MessageAct(
                    act_type="inform",
                    semantic_kind="coordination",
                    operation="refine",
                    link_type="goal",
                    link_id=goal["id"],
                    goal_key=goal["semantic_key"],
                    goal=goal["goal"],
                    fact_updates=[MessageFact(
                        key="owner_request",
                        value="需要有人做最终方案",
                    )],
                    requested_effect="read_only",
                    durability="durable",
                    evidence_message_ids=[request.id],
                    confidence=0.9,
                ),
                MessageAct(
                    act_type="question",
                    semantic_kind="coordination",
                    operation="reference",
                    link_type="goal",
                    link_id=goal["id"],
                    goal_key=goal["semantic_key"],
                    goal="谁来做最终方案",
                    requested_effect="read_only",
                    durability="durable",
                    evidence_message_ids=[request.id],
                    confidence=0.9,
                ),
            ],
            should_gm_agent_speak=False,
        ),
        {"provider": "test", "model": "message-act-stub"},
    )

    interactions = result["actionPlan"]["interaction_commands"]
    assert [item["interaction_type"] for item in interactions] == [
        "ownership_gap"
    ]
    assert store.goal_inquiries[-1]["query_types"] == ["candidate_agents"]


def test_tentative_request_label_does_not_invoke_single_agent() -> None:
    store = TaskStateStore(group_members=[{
        "id": "agent-creative",
        "name": "CreativeAgent",
        "actor_type": "agent",
        "metadata": {
            "capabilities": [{"id": "creative_resize", "name": "海报调整"}],
        },
    }])
    proposal = _message(
        "要不先准备一个不用那张图的 B 版？",
        "m-tentative-single-agent",
    )
    store.add_message(proposal)

    result = store.merge_intent(
        proposal,
        _intent_with_act(MessageAct(
            # A provider may overstate a proposal as a committed request.
            act_type="request",
            semantic_kind="one_shot_action",
            operation="open",
            link_type="new_goal",
            goal_key="poster_version_b",
            goal="准备一个不用当前图片的 B 版海报",
            requested_effect="reversible",
            durability="session",
            required_capabilities=["creative_resize"],
            evidence_message_ids=[proposal.id],
            confidence=0.9,
        )),
        {"provider": "test", "model": "message-act-stub"},
    )

    assert result["actionPlan"]["execution_commands"] == []
    assert result["actionPlan"]["planning_requests"] == []
    assert store.agent_tasks == []
    assert store.goal_tracks[0]["status"] == "collecting"


def test_polite_modal_service_request_still_invokes_single_agent() -> None:
    store = TaskStateStore(group_members=[{
        "id": "agent-contract",
        "name": "ContractLookupAgent",
        "actor_type": "agent",
        "metadata": {
            "capabilities": [{"id": "contract_lookup", "name": "合同查询"}],
        },
    }])
    request = _message(
        "能不能帮我查一下合同里的续费日期？",
        "m-polite-modal-request",
    )
    store.add_message(request)

    result = store.merge_intent(
        request,
        _intent_with_act(MessageAct(
            act_type="request",
            semantic_kind="business_lookup",
            operation="open",
            link_type="new_goal",
            goal_key="contract_renewal_date",
            goal="查询合同里的续费日期",
            requested_effect="read_only",
            durability="session",
            required_capabilities=["contract_lookup"],
            evidence_message_ids=[request.id],
            confidence=0.95,
        )),
        {"provider": "test", "model": "message-act-stub"},
    )

    commands = result["actionPlan"]["execution_commands"]
    assert len(commands) == 1
    assert commands[0]["command_type"] == "invoke_agent"
    assert commands[0]["executor"]["id"] == "agent-contract"


def test_single_agent_monitoring_observation_does_not_dispatch_implicitly() -> None:
    store = TaskStateStore(group_members=[_support_agent()])
    monitor = _message(
        "监控告警：Agent 注册接口 403 比例突然升高。",
        "m-single-monitor-observation",
    )
    store.add_message(monitor)

    observed = store.merge_intent(
        monitor,
        _intent_with_act(MessageAct(
            act_type="inform",
            semantic_kind="diagnostic_request",
            operation="open",
            link_type="new_goal",
            goal_key="registry_403_observation",
            goal="排查 Agent 注册接口 403 告警",
            required_capabilities=["agent_registry.read"],
            requested_effect="read_only",
            durability="session",
            evidence_message_ids=[monitor.id],
            confidence=0.95,
        )),
        {"provider": "test", "model": "message-act-stub"},
    )

    assert observed["actionPlan"]["execution_commands"] == []
    assert observed["actionPlan"]["interaction_commands"] == []
    assert store.goal_tracks[0]["status"] == "collecting"


def test_conversation_correction_resolves_information_query_without_redispatch() -> None:
    release_agent = {
        "id": "agent-release",
        "name": "ReleaseDiffAgent",
        "actor_type": "agent",
        "metadata": {"capabilities": [{
            "id": "release_analysis",
            "name": "发布差异分析",
        }]},
    }
    store = TaskStateStore(group_members=[release_agent])
    question = _message("昨晚灰度的版本是多少？", "m-release-question")
    store.add_message(question)
    first = store.merge_intent(
        question,
        _intent_with_act(MessageAct(
            act_type="question",
            semantic_kind="informational_query",
            operation="open",
            link_type="new_goal",
            goal_key="release_version_query",
            goal="查询昨晚灰度版本",
            fact_updates=[{"key": "timeframe", "value": "昨晚"}],
            required_capabilities=["release_analysis"],
            requested_effect="read_only",
            durability="session",
            evidence_message_ids=[question.id],
            confidence=0.95,
        )),
        {"provider": "test", "model": "message-act-stub"},
    )
    prior_command = first["actionPlan"]["execution_commands"][0]

    correction = _message("昨晚灰度是 8.14，不是 8.13。", "m-release-correction")
    store.add_message(correction)
    second = store.merge_intent(
        correction,
        _intent_with_act(MessageAct(
            act_type="correct",
            semantic_kind="informational_query",
            operation="correct",
            link_type="goal",
            link_id=store.goal_tracks[0]["id"],
            goal_key=store.goal_tracks[0]["semantic_key"],
            fact_updates=[{"key": "release_version", "value": "8.14"}],
            requested_effect="read_only",
            durability="session",
            evidence_message_ids=[question.id, correction.id],
            confidence=0.98,
        )),
        {"provider": "test", "model": "message-act-stub"},
    )

    commands = second["actionPlan"]["execution_commands"]
    assert [item["command_type"] for item in commands] == ["cancel_execution"]
    assert commands[0]["payload"]["supersedes_command_id"] == prior_command["id"]
    assert second["actionPlan"]["interaction_commands"] == []
    assert store.goal_tracks[0]["status"] == "completed"


def test_adjacent_fact_correction_without_prior_goal_is_observed_not_opened() -> None:
    question = _message("首批是不是 30 万？", "m-volume-question")
    correction = _message(
        "不是，刚才说错了，是第一阶段 3 万，不是群总量 30 万。",
        "m-volume-correction",
    )
    goals: list[dict] = []
    intent = _intent_with_act(MessageAct(
        act_type="correct",
        semantic_kind="informational_query",
        operation="open",
        link_type="new_goal",
        goal_key="phase_one_volume_correction",
        goal="确认首批数据量",
        fact_updates=[{"key": "phase_one_volume", "value": "3 万"}],
        requested_effect="read_only",
        durability="session",
        evidence_message_ids=[correction.id],
        confidence=0.98,
    ))

    result = _merge_acts_for_test(
        goal_tracks=goals,
        message=correction,
        intent_result=intent,
        message_history=[question.model_dump(by_alias=False)],
    )

    assert goals == []
    assert result["goalActions"] == [{
        "act_index": 0,
        "mode": "observed",
        "goal_id": None,
        "semantic_kind": "none",
    }]
    repaired = intent.message_acts[0]
    assert repaired.semantic_kind == "none"
    assert repaired.link_type == "none"
    assert repaired.operation == "none"
    assert repaired.evidence_message_ids == [correction.id, question.id]


def test_customer_just_replied_resolves_adjacent_coordination_question() -> None:
    question = _message(
        "手机号空值是填 null 还是空串没定，部门编码也有 17 个找不到新值。",
        "m-mapping-question",
    )
    goal = _new_goal(
        question,
        MessageAct(
            act_type="question",
            semantic_kind="coordination",
            operation="open",
            link_type="new_goal",
            goal_key="mapping_rules",
            goal="确认客户数据映射规则",
            requested_effect="read_only",
            durability="session",
            evidence_message_ids=[question.id],
            confidence=0.95,
        ),
    )
    answer = _message(
        "客户刚回：手机号就 null，部门编码对不上先进待确认清单，不要猜。",
        "m-mapping-answer",
    )
    intent = _intent_with_act(MessageAct(
        act_type="inform",
        semantic_kind="coordination",
        operation="refine",
        link_type="new_goal",
        goal_key="mapping_rule_update",
        goal="更新客户数据映射规则",
        fact_updates=[
            {"key": "phone_null", "value": "null"},
            {"key": "department_code", "value": "待确认清单，不猜测"},
        ],
        requested_effect="read_only",
        durability="session",
        evidence_message_ids=[answer.id],
        confidence=0.98,
    ))

    result = _merge_acts_for_test(
        goal_tracks=[goal],
        message=answer,
        intent_result=intent,
        message_history=[question.model_dump(by_alias=False)],
    )

    assert result["goalActions"][0]["mode"] == "updated"
    assert goal["status"] == "completed"
    repaired = intent.message_acts[0]
    assert repaired.link_type == "goal"
    assert repaired.link_id == goal["id"]
    assert repaired.operation == "resolve"


def test_explicit_human_assignments_close_prior_owner_diagnostic() -> None:
    store = TaskStateStore()
    question = _message(
        "谁接回滚执行和补单观察？十分钟内要动的话现在得定人。",
        "m-owner-question",
    )
    store.add_message(question)
    store.merge_intent(
        question,
        _intent_with_act(MessageAct(
            act_type="question",
            semantic_kind="diagnostic_request",
            operation="open",
            link_type="new_goal",
            goal_key="rollback_ownership",
            goal="谁接回滚执行和补单观察",
            requested_effect="read_only",
            durability="session",
            evidence_message_ids=[question.id],
            confidence=0.96,
        )),
        {"provider": "test", "model": "message-act-stub"},
    )
    answer = _message(
        "我让小郭盯补单了，小程先把路由降到 10%，分两次做。",
        "m-owner-answer",
    )
    store.add_message(answer)
    result = store.merge_intent(
        answer,
        _intent_with_act(MessageAct(
            act_type="inform",
            semantic_kind="durable_work",
            operation="refine",
            link_type="new_goal",
            goal_key="incident_recovery",
            goal="执行事故止损",
            requested_effect="reversible",
            durability="durable",
            evidence_message_ids=[answer.id],
            confidence=0.95,
        )),
        {"provider": "test", "model": "message-act-stub"},
    )

    owner_goal = store.goal_tracks[0]
    assert owner_goal["status"] == "completed"
    assert answer.id in owner_goal["evidence_message_ids"]
    assert any(
        item["goal_id"] == owner_goal["id"] and item["mode"] == "updated"
        for item in result["goalActions"]
    )
    assert any(
        goal["semantic_key"] == "incident_recovery"
        for goal in store.goal_tracks
    )


def test_tentative_correction_refines_lookup_without_cancelling_verification() -> None:
    contract_agent = {
        "id": "agent-contract",
        "name": "ContractLookupAgent",
        "actor_type": "agent",
        "metadata": {"capabilities": [{
            "id": "contract_lookup",
            "name": "合同条款查询",
            "description": "查询合同、补充协议和约定日期",
        }]},
    }
    store = TaskStateStore(group_members=[contract_agent])
    question = _message("帮我查北辰合同约定的上线日。", "m-contract-question")
    store.add_message(question)
    first_intent = _intent_with_act(MessageAct(
            act_type="request",
            semantic_kind="durable_work",
            operation="open",
            link_type="new_goal",
            goal_key="contract_date",
            goal="查询北辰合同约定的上线日",
            required_capabilities=["contract_lookup"],
            requested_effect="read_only",
            durability="durable",
            evidence_message_ids=[question.id],
            confidence=0.95,
        ))
    first_intent.is_task_related = True
    first_intent.message_role_in_task = "new_task"
    first_intent.task_events = [TaskEvent(
        event_type="create",
        operation="require_confirmation",
        affected_fields=["title", "objective", "deliverable", "deadline"],
        link_type="new_intent",
        task_description=StructuredTaskDescription(
            title="查询北辰合同约定的上线日",
            objective="查询北辰合同约定的上线日",
            deliverable="合同原文位置和摘要",
            deadline="中午前",
        ),
        evidence_message_ids=[question.id],
        confidence=0.9,
    )]
    first = store.merge_intent(
        question,
        first_intent,
        {"provider": "test", "model": "message-act-stub"},
    )
    assert first["actionPlan"]["execution_commands"], first["actionPlan"]
    assert first["actionPlan"]["execution_commands"][0]["command_type"] == "invoke_agent"

    correction = _message(
        "补充协议好像改到 8 月 12 日了，先别拿 15 日对外说。",
        "m-contract-tentative",
    )
    store.add_message(correction)
    second = store.merge_intent(
        correction,
        _intent_with_act(MessageAct(
            act_type="correct",
            semantic_kind="informational_query",
            operation="correct",
            link_type="goal",
            link_id=store.goal_tracks[0]["id"],
            goal_key=store.goal_tracks[0]["semantic_key"],
            fact_updates=[{"key": "possible_date", "value": "可能是 8 月 12 日"}],
            required_capabilities=["contract_lookup"],
            requested_effect="read_only",
            durability="durable",
            evidence_message_ids=[question.id, correction.id],
            confidence=0.88,
        )),
        {"provider": "test", "model": "message-act-stub"},
    )

    command_types = [
        item["command_type"]
        for item in second["actionPlan"]["execution_commands"]
    ]
    assert "cancel_execution" not in command_types
    assert command_types == ["revise_execution"]
    assert store.goal_tracks[0]["status"] == "queued"


def test_read_only_requirement_question_does_not_emit_projection_error() -> None:
    message = _message(
        "UAT 至少测登录和权限同步，验收人还是林老师吗？",
        "m-uat-confirmation",
    )
    goals: list[dict] = []
    result = _merge_acts_for_test(
        goal_tracks=goals,
        message=message,
        intent_result=_intent_with_act(MessageAct(
            act_type="request",
            semantic_kind="durable_work",
            operation="open",
            link_type="new_goal",
            goal_key="uat_plan",
            goal="确认 UAT 范围和验收人",
            requested_effect="read_only",
            durability="durable",
            required_capabilities=["acceptance_validation"],
            evidence_message_ids=[message.id],
            confidence=0.85,
        )),
    )

    assert result["actionPlan"]["interaction_commands"] == []
    assert goals[0]["status"] == "collecting"


def test_same_message_owner_gap_survives_duplicate_facet_revision() -> None:
    command = {
        "id": "interaction-owner-gap",
        "interaction_type": "ownership_gap",
        "goal_id": "goal-permission",
        "based_on_revision": 3,
        "reply_to_message_id": "m-permission",
    }
    final_goal = {
        "id": "goal-permission",
        "revision": 4,
        "history": [{"message_id": "m-permission"}],
        "blocking_diagnosis": {"code": "owner_required"},
    }

    effective, suppressed = _effective_commands(
        [command],
        {"goal-permission": final_goal},
    )

    assert effective == [command]
    assert suppressed == []


def test_owner_gap_survives_later_unrelated_revision_until_resolved() -> None:
    older = {
        "id": "interaction-owner-gap-old",
        "interaction_type": "ownership_gap",
        "goal_id": "goal-permission",
        "based_on_revision": 3,
        "reply_to_message_id": "m-owner-gap",
    }
    latest = {
        "id": "interaction-owner-gap-latest",
        "interaction_type": "ownership_gap",
        "goal_id": "goal-permission",
        "based_on_revision": 4,
        "reply_to_message_id": "m-owner-gap-2",
    }
    final_goal = {
        "id": "goal-permission",
        "revision": 6,
        "history": [{"message_id": "m-unrelated-requirement"}],
        "blocking_diagnosis": {"code": "owner_required"},
    }

    effective, suppressed = _effective_commands(
        [older, latest],
        {"goal-permission": final_goal},
        latest_ownership_interactions={
            "goal-permission": "interaction-owner-gap-latest",
        },
    )

    assert effective == [latest]
    assert suppressed[0]["reason"] == "consolidated_by_later_ownership_gap"


def test_owner_gap_is_suppressed_after_diagnosis_is_resolved() -> None:
    command = {
        "id": "interaction-owner-gap",
        "interaction_type": "ownership_gap",
        "goal_id": "goal-permission",
        "based_on_revision": 3,
        "reply_to_message_id": "m-owner-gap",
    }
    final_goal = {
        "id": "goal-permission",
        "revision": 4,
        "blocking_diagnosis": None,
    }

    effective, suppressed = _effective_commands(
        [command],
        {"goal-permission": final_goal},
        latest_ownership_interactions={
            "goal-permission": "interaction-owner-gap",
        },
    )

    assert effective == []
    assert suppressed[0]["reason"] == "superseded_within_batch"


def test_multi_agent_goal_refinement_refreshes_same_planning_task() -> None:
    store = TaskStateStore(group_members=_report_agents())
    context = _message("刚才讨论了登录失败和结算超时。", "m-context")
    store.add_message(context)
    request = _message("总结群里的问题，生成一份报告", "m-report")
    store.add_message(request)
    first = store.merge_intent(
        request,
        _intent_with_act(MessageAct(
            act_type="request",
            semantic_kind="one_shot_action",
            operation="open",
            link_type="new_goal",
            goal_key="daily_report",
            goal="总结群里的问题并生成一份报告",
            requested_effect="read_only",
            durability="immediate",
            evidence_message_ids=[request.id],
            confidence=0.94,
        )),
        {"provider": "test", "model": "message-act-stub"},
    )
    goal = store.goal_tracks[0]
    task_id = first["agentTask"]["id"]

    refinement = _message("报告里给每个问题补充合理答案", "m-report-answer")
    store.add_message(refinement)
    second = store.merge_intent(
        refinement,
        _intent_with_act(MessageAct(
            act_type="refine",
            semantic_kind="one_shot_action",
            operation="refine",
            link_type="goal",
            link_id=goal["id"],
            goal_key=goal["semantic_key"],
            goal="报告里给每个问题补充合理答案",
            requested_effect="read_only",
            durability="immediate",
            evidence_message_ids=[request.id, refinement.id],
            confidence=0.93,
        )),
        {"provider": "test", "model": "message-act-stub"},
    )

    assert len(store.agent_tasks) == 1
    assert second["agentTask"]["id"] == task_id
    assert second["agentTask"]["source_goal_revision"] == 2
    assert second["agentTask"]["refresh_count"] == 1
    assert second["agentTask"]["planning_request_type"] == (
        "revise_multi_agent_plan"
    )
    assert len(first["actionPlan"]["interaction_commands"]) == 1
    assert second["actionPlan"]["interaction_commands"] == []
    assert "问题解答与解决方案" in {
        item
        for item in second["actionPlan"]["planning_requests"][0][
            "required_capability_concepts"
        ]
    } or "issue_resolution" in second["actionPlan"]["planning_requests"][0][
        "required_capability_concepts"
    ]


def test_embedded_information_question_does_not_rename_incident_goal() -> None:
    store = TaskStateStore(group_members=_report_agents())
    alert = _message("监控告警：支付成功率下降。", "m-alert")
    store.add_message(alert)
    store.merge_intent(
        alert,
        _intent_with_act(MessageAct(
            act_type="inform",
            semantic_kind="diagnostic_request",
            operation="open",
            link_type="new_goal",
            goal_key="payment_incident",
            goal="排查支付成功率下降",
            requested_effect="read_only",
            durability="session",
            evidence_message_ids=[alert.id],
            confidence=0.95,
        )),
        {"provider": "test", "model": "message-act-stub"},
    )
    incident = store.goal_tracks[0]
    question = _message("要拆渠道。昨天是不是发了 8.13？", "m-version-question")
    store.add_message(question)
    store.merge_intent(
        question,
        _intent_with_act(MessageAct(
            act_type="question",
            semantic_kind="informational_query",
            operation="reference",
            link_type="goal",
            link_id=incident["id"],
            goal_key=incident["semantic_key"],
            goal="确认昨天是否发布了 8.13",
            requested_effect="read_only",
            durability="session",
            evidence_message_ids=[question.id],
            confidence=0.94,
        )),
        {"provider": "test", "model": "message-act-stub"},
    )

    assert len(store.goal_tracks) == 2
    assert incident["goal"] == "排查支付成功率下降"
    query = store.goal_tracks[1]
    assert query["semantic_kind"] == "informational_query"

    correction = _message(
        "上条口径纠正一下：昨晚灰度的是 8.14，不是 8.13。",
        "m-version-answer",
    )
    store.add_message(correction)
    store.merge_intent(
        correction,
        _intent_with_act(MessageAct(
            act_type="correct",
            semantic_kind="diagnostic_request",
            operation="correct",
            link_type="goal",
            link_id=incident["id"],
            goal_key=incident["semantic_key"],
            goal=incident["goal"],
            requested_effect="read_only",
            durability="session",
            evidence_message_ids=[correction.id],
            confidence=0.96,
        )),
        {"provider": "test", "model": "message-act-stub"},
    )

    assert query["status"] == "completed"
    assert incident["goal"] == "排查支付成功率下降"


def test_research_capability_does_not_claim_realtime_lookup() -> None:
    store = TaskStateStore(group_members=[{
        "id": "agent-research",
        "name": "ResearchAgent",
        "actor_type": "agent",
        "metadata": {
            "capabilities": [{
                "id": "research",
                "name": "公开资料调研",
            }],
        },
    }])
    request = _message("今天东莞的天气怎么样？", "m-weather")
    store.add_message(request)
    result = store.merge_intent(
        request,
        _intent_with_act(MessageAct(
            act_type="question",
            semantic_kind="informational_query",
            operation="open",
            link_type="new_goal",
            goal_key="dongguan_weather",
            goal="查询今天东莞的天气",
            requested_effect="read_only",
            durability="immediate",
            evidence_message_ids=[request.id],
            confidence=0.96,
        )),
        {"provider": "test", "model": "message-act-stub"},
    )

    assert store.goal_diagnoses[0]["code"] == "capability_unavailable"
    assert result["actionPlan"]["execution_commands"] == []
    assert result["actionPlan"]["planning_requests"] == []
    assert store.agent_tasks == []


def test_latest_five_message_flow_blocks_stale_graph_on_new_realtime_requirement() -> None:
    members = [
        *_report_agents(),
        {
            "id": "agent-research",
            "name": "ResearchAgent",
            "actor_type": "agent",
            "metadata": {
                "capabilities": [{
                    "id": "research",
                    "name": "问题调研与解答",
                }],
                "execution": {
                    "backend": "hermes",
                    "agent_key": "research",
                },
            },
        },
    ]
    store = TaskStateStore(group_members=members)
    weekday = _message("今天是星期几啊？", "m-weekday")
    abuse = _message("我去，哪个傻逼在哔哔", "m-abuse")
    weather = _message("今天东莞的天气怎么样啊？", "m-weather")
    report = _message("总结一下群里今天提了什么问题，生成一份报告", "m-report")
    for item in (weekday, abuse, weather, report):
        store.add_message(item)

    report_result = store.merge_intent(
        report,
        _intent_with_act(MessageAct(
            act_type="request",
            semantic_kind="one_shot_action",
            operation="open",
            link_type="new_goal",
            goal_key="daily_question_report",
            goal="总结群里今天提了什么问题并生成一份报告",
            requested_effect="read_only",
            durability="session",
            evidence_message_ids=[
                weekday.id,
                abuse.id,
                weather.id,
                report.id,
            ],
            confidence=0.95,
        )),
        {"provider": "test", "model": "message-act-stub"},
    )
    goal = store.goal_tracks[0]
    task_id = report_result["agentTask"]["id"]
    assert report_result["agentTask"]["status"] == "ready_to_plan"

    refinement = _message(
        "报告里面对每个问题给出合理的答案",
        "m-report-answers",
    )
    store.add_message(refinement)
    refined = store.merge_intent(
        refinement,
        _intent_with_act(MessageAct(
            act_type="refine",
            semantic_kind="one_shot_action",
            operation="refine",
            link_type="goal",
            link_id=goal["id"],
            goal_key=goal["semantic_key"],
            goal="报告里面对每个问题给出合理的答案",
            requested_effect="read_only",
            durability="session",
            evidence_message_ids=[
                weekday.id,
                weather.id,
                report.id,
                refinement.id,
            ],
            confidence=0.95,
        )),
        {"provider": "test", "model": "message-act-stub"},
    )

    diagnosis = refined["goalDiagnoses"][0]
    agent_task = refined["agentTask"]
    assert diagnosis["code"] == "capability_unavailable"
    assert "realtime_information_lookup" in diagnosis["missing_capabilities"]
    assert len(store.agent_tasks) == 1
    assert agent_task["id"] == task_id
    assert agent_task["status"] == "planning_blocked"
    assert agent_task["planning_ready"] is False
    assert agent_task["last_plannable_goal_revision"] == 1
    assert agent_task["source_goal_revision"] == 2
    assert agent_task["planning_blocked_code"] == "capability_unavailable"
    assert refined["decision"]["effective_action"] == "capability_unavailable"


def test_queued_goal_refinement_revises_instead_of_invoking_twice() -> None:
    store = TaskStateStore(group_members=[_support_agent()])
    request = _message("请查一下 Agent 注册权限问题。", "m-revise-request")
    store.add_message(request)
    first = store.merge_intent(
        request,
        _intent_with_act(MessageAct(
            act_type="request",
            semantic_kind="diagnostic_request",
            operation="open",
            link_type="new_goal",
            goal_key="agent_registry_permission",
            goal="排查 Agent 注册权限问题",
            requested_effect="read_only",
            durability="session",
            required_capabilities=["agent_registry.read"],
            evidence_message_ids=[request.id],
            confidence=0.94,
        )),
        {"provider": "test", "model": "message-act-stub"},
    )
    goal = store.goal_tracks[0]
    original = first["actionPlan"]["execution_commands"][0]

    refinement = _message("租户是 acme。", "m-revise-fact")
    store.add_message(refinement)
    second = store.merge_intent(
        refinement,
        _intent_with_act(MessageAct(
            act_type="refine",
            semantic_kind="diagnostic_request",
            operation="refine",
            link_type="goal",
            link_id=goal["id"],
            goal_key=goal["semantic_key"],
            goal=goal["goal"],
            fact_updates=[{"key": "tenant", "value": "acme"}],
            requested_effect="read_only",
            durability="session",
            required_capabilities=["agent_registry.read"],
            evidence_message_ids=[request.id, refinement.id],
            confidence=0.93,
        )),
        {"provider": "test", "model": "message-act-stub"},
    )

    revised = second["actionPlan"]["execution_commands"][0]
    interaction = second["actionPlan"]["interaction_commands"][0]
    assert revised["command_type"] == "revise_execution"
    assert revised["payload"]["target_command_id"] == original["id"]
    assert revised["payload"]["facts"]["tenant"] == "acme"
    assert original["status"] == "superseded"
    assert original["superseded_by"] == revised["id"]
    assert goal["status"] == "queued"
    assert goal["execution_generation"] == 1
    assert goal["execution_binding"]["command_id"] == revised["id"]
    assert interaction["interaction_type"] == "execution_superseded"


def test_running_goal_refinement_uses_amend_execution() -> None:
    store = TaskStateStore(group_members=[_support_agent()])
    request = _message("请查一下 Agent 注册权限问题。", "m-amend-request")
    store.add_message(request)
    first = store.merge_intent(
        request,
        _intent_with_act(MessageAct(
            act_type="request",
            semantic_kind="diagnostic_request",
            operation="open",
            link_type="new_goal",
            goal_key="agent_registry_permission",
            goal="排查 Agent 注册权限问题",
            requested_effect="read_only",
            durability="session",
            required_capabilities=["agent_registry.read"],
            evidence_message_ids=[request.id],
            confidence=0.94,
        )),
        {"provider": "test", "model": "message-act-stub"},
    )
    goal = store.goal_tracks[0]
    original = first["actionPlan"]["execution_commands"][0]
    original["status"] = "running"
    original["execution_id"] = "execution-running"
    goal["status"] = "executing"
    goal["execution_binding"]["status"] = "running"
    goal["execution_binding"]["execution_id"] = "execution-running"

    refinement = _message("报错码是 403。", "m-amend-fact")
    store.add_message(refinement)
    second = store.merge_intent(
        refinement,
        _intent_with_act(MessageAct(
            act_type="refine",
            semantic_kind="diagnostic_request",
            operation="refine",
            link_type="goal",
            link_id=goal["id"],
            goal_key=goal["semantic_key"],
            goal=goal["goal"],
            fact_updates=[{"key": "error_code", "value": "403"}],
            requested_effect="read_only",
            durability="session",
            required_capabilities=["agent_registry.read"],
            evidence_message_ids=[request.id, refinement.id],
            confidence=0.93,
        )),
        {"provider": "test", "model": "message-act-stub"},
    )

    amended = second["actionPlan"]["execution_commands"][0]
    assert amended["command_type"] == "amend_execution"
    assert amended["payload"]["target_execution_id"] == "execution-running"
    assert amended["payload"]["facts"]["error_code"] == "403"
    assert goal["status"] == "executing"
    assert goal["execution_generation"] == 1
    assert (
        second["actionPlan"]["interaction_commands"][0]["interaction_type"]
        == "execution_amended"
    )


def test_report_answer_refinement_blocks_stale_plan_when_weather_location_missing() -> None:
    store = TaskStateStore(group_members=_report_agents())
    weekday = _message("今天是星期几？", "m-report-weekday")
    weather = _message("今天天气怎么样？", "m-report-weather")
    request = _message("总结一下群内提的问题，生成一份报告", "m-report-request")
    for item in (weekday, weather, request):
        store.add_message(item)
    first = store.merge_intent(
        request,
        _intent_with_act(MessageAct(
            act_type="request",
            semantic_kind="one_shot_action",
            operation="open",
            link_type="new_goal",
            goal_key="summary_report",
            goal="总结群内提出的问题并生成一份报告",
            requested_effect="read_only",
            durability="session",
            required_capabilities=["communication"],
            evidence_message_ids=[weekday.id, weather.id, request.id],
            confidence=0.94,
        )),
        {"provider": "test", "model": "message-act-stub"},
    )
    goal = store.goal_tracks[0]
    original_task = first["agentTask"]
    assert original_task["status"] == "ready_to_plan"
    assert first["actionPlan"]["execution_commands"] == []

    refinement = _message(
        "这份报告里面注意要包含一些合理的对问题的解答",
        "m-report-refine",
    )
    store.add_message(refinement)
    second = store.merge_intent(
        refinement,
        _intent_with_act(MessageAct(
            act_type="refine",
            semantic_kind="one_shot_action",
            operation="refine",
            link_type="goal",
            link_id=goal["id"],
            goal_key=goal["semantic_key"],
            goal="这份报告里面注意要包含一些合理的对问题的解答",
            requested_effect="read_only",
            durability="session",
            required_capabilities=["communication"],
            evidence_message_ids=[request.id, refinement.id],
            confidence=0.9,
        )),
        {"provider": "test", "model": "message-act-stub"},
    )

    diagnosis = store.goal_diagnoses[-1]
    assert second["actionPlan"]["execution_commands"] == []
    assert second["agentTask"]["id"] == original_task["id"]
    assert second["agentTask"]["status"] == "planning_blocked"
    assert second["agentTask"]["last_plannable_goal_revision"] == 1
    assert goal["status"] == "waiting"
    assert goal["goal"] == "总结群内提出的问题并生成一份报告"
    assert (
        goal["facts"]["requirement_revision_2"]
        == "这份报告里面注意要包含一些合理的对问题的解答"
    )
    assert diagnosis["code"] == "missing_required_input"
    assert diagnosis["missing_inputs"][0]["type"] == "weather_location"
    assert "城市或地区" in second["actionPlan"]["interaction_commands"][0]["content"]
    assert not any(
        command["command_type"] == "invoke_agent"
        for command in second["actionPlan"]["execution_commands"]
    )


def test_batch_refinement_and_cancellation_suppress_stale_invocations() -> None:
    engine = GMAgentEngine(group_members=[_support_agent()])

    result = asyncio.run(engine.ingest_message_batch(
        [
            {
                "id": "m-batch-1",
                "groupId": "goal-test",
                "author": "Alice",
                "text": "请查一下 Agent 注册权限问题。",
                "timestamp": "2026-07-29T09:00:00+08:00",
                "metadata": {"sequence": 1},
            },
            {
                "id": "m-batch-2",
                "groupId": "goal-test",
                "author": "Alice",
                "text": "租户是 acme，报错码 403。",
                "timestamp": "2026-07-29T09:00:01+08:00",
                "metadata": {"sequence": 2},
            },
            {
                "id": "m-batch-3",
                "groupId": "goal-test",
                "author": "Alice",
                "text": "先不用查了，我选错账号了。",
                "timestamp": "2026-07-29T09:00:02+08:00",
                "metadata": {"sequence": 3},
            },
        ],
        force_mock=True,
        batch_id="batch-goal-test",
    ))

    goal = result["snapshot"]["goalTracks"][0]
    assert goal["status"] == "cancelled"
    assert goal["facts"]["tenant"] == "acme"
    assert goal["facts"]["error_code"] == "403"
    first_plan = result["items"][0]["analysis"]["merge_result"]["actionPlan"]
    second_plan = result["items"][1]["analysis"]["merge_result"]["actionPlan"]
    final_plan = result["items"][2]["analysis"]["merge_result"]["actionPlan"]
    assert first_plan["effective_execution_commands"] == []
    assert second_plan["effective_execution_commands"] == []
    assert final_plan["effective_execution_commands"][0]["command_type"] == "cancel_execution"
    first_decision = result["items"][0]["analysis"]["merge_result"]["decision"]
    second_decision = result["items"][1]["analysis"]["merge_result"]["decision"]
    final_decision = result["items"][2]["analysis"]["merge_result"]["decision"]
    assert first_decision["effective_action"] != "invoke_agent"
    assert second_decision["effective_action"] != "invoke_agent"
    # The first turn may now be denied before an ActionPlan command is ever
    # projected (for example by the observable authorization gate).  Batch
    # correctness is the absence of an effective stale invocation, not one
    # historical override label from the later suppression implementation.
    assert first_plan["batch_finalized"] is True
    assert final_decision["effective_action"] == "cancel_execution"


def test_goal_execution_command_and_receipt_complete_the_service_loop() -> None:
    with tempfile.TemporaryDirectory() as temp_dir:
        core = GMAgentCoreService(db_path=Path(temp_dir) / "gmagent.db")
        inbound = IMMessageEvent.model_validate(
            {
                "eventId": "evt-goal-request",
                "tenantId": "tenant-goal",
                "platform": "test-im",
                "conversation": {"id": "goal-service-loop"},
                "messageId": "msg-goal-request",
                "sender": {
                    "id": "alice",
                    "displayName": "Alice",
                    "actorType": "human",
                },
                "members": [
                    {
                        "id": "alice",
                        "displayName": "Alice",
                        "actorType": "human",
                    },
                    {
                        "id": "platform-support",
                        "displayName": "PlatformSupportAgent",
                        "actorType": "agent",
                        "metadata": _support_agent()["metadata"],
                    },
                ],
                "content": {
                    "text": "@PlatformSupportAgent 请排查 Agent 注册权限问题。"
                },
                "timestamp": "2026-07-29T09:00:00+08:00",
                "forceMock": True,
            }
        )

        response = asyncio.run(core.ingest_im_event(inbound))
        group_key = response["group"]["groupKey"]
        action_plan = response["analysis"]["merge_result"]["actionPlan"]
        command = action_plan["effective_execution_commands"][0]
        goal_id = command["goal_id"]
        command_id = command["id"]
        requested = core.store.list_outbox(
            group_key=group_key,
            channel="task",
        )
        assert any(
            item["eventType"] == "gm.goal-execution.requested"
            and item["payload"]["goalId"] == goal_id
            and item["payload"]["command"]["executor"]["id"]
            == "platform-support"
            for item in requested
        )

        receipt = GoalExecutionEvent.model_validate(
            {
                "eventId": "evt-goal-completed",
                "groupKey": group_key,
                "goalId": goal_id,
                "commandId": command_id,
                "executionId": "execution-goal-1",
                "status": "completed",
                "result": {
                    "answer": "该租户缺少 agent.register 权限，请管理员补充授权。"
                },
            }
        )
        completed = asyncio.run(core.apply_goal_execution_event(receipt))

        assert completed["changed"]["goal"]["status"] == "completed"
        assert (
            core.state(group_key)["goalTracks"][0]["execution"]["execution_id"]
            == "execution-goal-1"
        )
        emitted = core.store.list_outbox(group_key=group_key)
        assert any(
            item["eventType"] == "gm.goal-execution.observed"
            for item in emitted
        )
        assert any(
            item["eventType"] == "gm.collaboration.requested"
            and item["payload"].get("interactionType") == "completed"
            and "agent.register" in item["payload"]["content"]
            for item in emitted
        )

        replay = asyncio.run(core.apply_goal_execution_event(receipt))
        assert replay["duplicate"] is True


def test_outbox_supersedes_pending_revision_and_ignores_stale_receipt() -> None:
    with tempfile.TemporaryDirectory() as temp_dir:
        core = GMAgentCoreService(db_path=Path(temp_dir) / "gmagent.db")
        members = [
            {
                "id": "alice",
                "displayName": "Alice",
                "actorType": "human",
            },
            {
                "id": "platform-support",
                "displayName": "PlatformSupportAgent",
                "actorType": "agent",
                "metadata": _support_agent()["metadata"],
            },
        ]
        first_event = IMMessageEvent.model_validate({
            "eventId": "evt-revision-first",
            "tenantId": "tenant-revision",
            "platform": "test-im",
            "conversation": {"id": "goal-revision-loop"},
            "messageId": "msg-revision-first",
            "sender": members[0],
            "members": members,
            "content": {
                "text": "@PlatformSupportAgent 请排查 Agent 注册权限问题。"
            },
            "sequence": 1,
            "forceMock": True,
        })
        first = asyncio.run(core.ingest_im_event(first_event))
        group_key = first["group"]["groupKey"]
        original = first["analysis"]["merge_result"]["actionPlan"][
            "effective_execution_commands"
        ][0]

        second_event = IMMessageEvent.model_validate({
            "eventId": "evt-revision-second",
            "tenantId": "tenant-revision",
            "platform": "test-im",
            "conversation": {"id": "goal-revision-loop"},
            "messageId": "msg-revision-second",
            "sender": members[0],
            "content": {"text": "租户是 acme"},
            "sequence": 2,
            "forceMock": True,
        })
        second = asyncio.run(core.ingest_im_event(second_event))
        revised = second["analysis"]["merge_result"]["actionPlan"][
            "effective_execution_commands"
        ][0]
        assert revised["command_type"] == "revise_execution"

        task_outbox = core.store.list_outbox(
            group_key=group_key,
            channel="task",
            status=None,
        )
        old_outbox = next(
            item
            for item in task_outbox
            if item["payload"]["command"]["id"] == original["id"]
        )
        new_outbox = next(
            item
            for item in task_outbox
            if item["payload"]["command"]["id"] == revised["id"]
        )
        assert old_outbox["status"] == "superseded"
        assert (
            old_outbox["payload"]["supersededByCommandId"]
            == revised["id"]
        )
        assert new_outbox["status"] == "pending"
        assert new_outbox["eventType"] == "gm.goal-execution.revision-requested"

        stale = asyncio.run(core.apply_goal_execution_event(
            GoalExecutionEvent.model_validate({
                "eventId": "evt-stale-completion",
                "groupKey": group_key,
                "goalId": original["goal_id"],
                "commandId": original["id"],
                "executionId": "execution-old-version",
                "status": "completed",
                "result": {"answer": "旧版本结果"},
            })
        ))
        assert stale["changed"]["stale"] is True
        current_goal = core.state(group_key)["goalTracks"][0]
        assert current_goal["status"] == "queued"
        assert current_goal["revision"] == 2
        assert (
            current_goal["execution_binding"]["command_id"]
            == revised["id"]
        )


def test_privileged_goal_requires_confirmation_from_authorized_member() -> None:
    engine = GMAgentEngine(
        group_members=[
            _support_agent(),
            {
                "id": "alice",
                "name": "Alice",
                "actor_type": "human",
                "role": "member",
            },
            {
                "id": "boss",
                "name": "Bob",
                "actor_type": "human",
                "role": "decision_maker",
                "decision_authority": True,
            },
        ]
    )

    requested = asyncio.run(
        engine.ingest_message(
            {
                "id": "m-privileged-1",
                "groupId": "goal-test",
                "author": "Alice",
                "authorId": "alice",
                "text": "请给测试账号开通管理员权限",
                "timestamp": "2026-07-29T09:00:00+08:00",
            },
            force_mock=True,
        )
    )
    assert (
        requested["snapshot"]["goalTracks"][0]["status"]
        == "awaiting_confirmation"
    )
    assert (
        requested["merge_result"]["actionPlan"]["execution_commands"] == []
    )

    unauthorized = asyncio.run(
        engine.ingest_message(
            {
                "id": "m-privileged-2",
                "groupId": "goal-test",
                "author": "Alice",
                "authorId": "alice",
                "text": "确认执行",
                "timestamp": "2026-07-29T09:00:01+08:00",
            },
            force_mock=True,
        )
    )
    assert (
        unauthorized["snapshot"]["goalTracks"][0]["status"]
        == "awaiting_confirmation"
    )
    assert (
        unauthorized["merge_result"]["actionPlan"]["interaction_commands"][0][
            "interaction_type"
        ]
        == "authorization_required"
    )

    authorized = asyncio.run(
        engine.ingest_message(
            {
                "id": "m-privileged-3",
                "groupId": "goal-test",
                "author": "Bob",
                "authorId": "boss",
                "text": "确认执行",
                "timestamp": "2026-07-29T09:00:02+08:00",
            },
            force_mock=True,
        )
    )
    goal = authorized["snapshot"]["goalTracks"][0]
    command = authorized["merge_result"]["actionPlan"][
        "execution_commands"
    ][0]
    assert goal["status"] == "queued"
    assert command["command_type"] == "invoke_agent"
    assert command["effect_level"] == "privileged"


def test_batch_context_rebases_still_bound_execution_command() -> None:
    command = {
        "id": "command-contract",
        "command_type": "invoke_agent",
        "goal_id": "goal-contract",
        "based_on_revision": 1,
        "idempotency_key": "goal-contract:1:invoke_agent",
        "payload": {"goal": "lookup contract", "facts": {"term": "date"}},
    }
    final_goal = {
        "id": "goal-contract",
        "goal": "lookup contract terms",
        "status": "ready",
        "revision": 3,
        "facts": {
            "term": "date",
            "unverified_hint": "the amendment may say August 12",
        },
        "required_capabilities": ["contract_lookup"],
        "execution_binding": {
            "command_id": "command-contract",
            "goal_revision": 1,
            "status": "requested",
        },
    }

    effective, suppressed = _effective_commands(
        [command],
        {"goal-contract": final_goal},
    )

    assert suppressed == []
    assert effective[0]["based_on_revision"] == 3
    assert effective[0]["idempotency_key"] == "goal-contract:3:invoke_agent"
    assert effective[0]["payload"]["facts"]["unverified_hint"].endswith(
        "August 12"
    )
    assert final_goal["execution_binding"]["goal_revision"] == 3


def test_batch_tentative_query_hint_rebases_original_lookup_command() -> None:
    command = {
        "id": "command-contract",
        "command_type": "invoke_agent",
        "goal_id": "goal-contract",
        "based_on_revision": 1,
        "idempotency_key": "goal-contract:1:invoke_agent",
        "payload": {"goal": "查询合同承诺日期", "facts": {}},
        "status": "requested",
    }
    first_plan = {
        "id": "plan-request",
        "execution_commands": [command],
        "interaction_commands": [],
        "planning_requests": [],
    }
    hint_plan = {
        "id": "plan-hint",
        "execution_commands": [],
        "interaction_commands": [],
        "planning_requests": [],
    }
    projected = [
        {"analysis": {"merge_result": {
            "actionPlan": first_plan,
            "goalActions": [],
        }}},
        {"analysis": {"merge_result": {
            "actionPlan": hint_plan,
            "goalActions": [{
                "goal_id": "goal-contract",
                "goal_revision": 2,
                "mutation": {
                    "change_type": "requirements_refinement",
                    "changed_fields": ["goal", "facts.expected_go_live_date"],
                    "requires_replan": False,
                    "previous_status": "queued",
                    "new_status": "queued",
                },
            }],
        }}},
    ]
    final_goal = {
        "id": "goal-contract",
        "goal": "查询合同承诺日期，并核实群内提到的 8 月 12 日",
        "status": "queued",
        "revision": 2,
        "facts": {"expected_go_live_date": "8 月 12 日，尚未核实"},
        "required_capabilities": ["contract_lookup"],
        "execution_binding": {
            "command_id": command["id"],
            "goal_revision": 1,
            "status": "requested",
        },
    }

    finalize_batch_action_plans(
        projected,
        goal_tracks=[final_goal],
        action_plans=[first_plan, hint_plan],
    )

    assert first_plan["suppressed_commands"] == []
    effective = first_plan["effective_execution_commands"]
    assert len(effective) == 1
    assert effective[0]["based_on_revision"] == 2
    assert effective[0]["payload"]["facts"]["expected_go_live_date"].endswith(
        "尚未核实"
    )


def test_batch_material_goal_change_does_not_rebase_stale_command() -> None:
    command = {
        "id": "command-compliance",
        "command_type": "invoke_agent",
        "goal_id": "goal-compliance",
        "based_on_revision": 1,
        "idempotency_key": "goal-compliance:1:invoke_agent",
        "payload": {"goal": "review image authorization", "facts": {}},
    }
    final_goal = {
        "id": "goal-compliance",
        "goal": "assign a human to acquire authorization",
        "status": "ready",
        "revision": 3,
        "facts": {"missing_owner": True},
        "execution_binding": {
            "command_id": "command-compliance",
            "goal_revision": 1,
            "status": "requested",
        },
    }

    effective, suppressed = _effective_commands(
        [command],
        {"goal-compliance": final_goal},
        unsafe_rebase_revisions={"goal-compliance": {2, 3}},
    )

    assert effective == []
    assert suppressed[0]["reason"] == "superseded_within_batch"


def test_batch_intra_cohort_revision_materializes_one_final_root_command() -> None:
    original = {
        "id": "command-contract-v1",
        "command_type": "invoke_agent",
        "goal_id": "goal-contract",
        "based_on_revision": 1,
        "status": "superseded",
        "payload": {"goal": "lookup contract", "facts": {"date": "unknown"}},
    }
    revision = {
        "id": "command-contract-v2",
        "command_type": "revise_execution",
        "goal_id": "goal-contract",
        "based_on_revision": 2,
        "status": "requested",
        "payload": {
            "goal": "lookup contract",
            "facts": {"date": "August 15, unverified"},
            "target_command_id": original["id"],
            "supersedes_command_id": original["id"],
            "target_execution_id": None,
            "changes": {"changed_fields": ["facts.date"]},
        },
        "supersedes_command_ids": [original["id"]],
    }
    final_goal = {
        "id": "goal-contract",
        "goal": "lookup the final contract commitment",
        "status": "queued",
        "revision": 3,
        "facts": {"date": "August 12 in the amendment"},
        "required_capabilities": ["contract_lookup"],
        "execution_binding": {
            "command_id": revision["id"],
            "goal_revision": 2,
            "status": "revision_requested",
        },
    }

    effective, suppressed = _effective_commands(
        [revision],
        {"goal-contract": final_goal},
        cohort_execution_commands={
            original["id"]: original,
            revision["id"]: revision,
        },
    )

    assert suppressed == []
    assert effective[0]["command_type"] == "invoke_agent"
    assert effective[0]["based_on_revision"] == 3
    assert effective[0]["payload"]["facts"]["date"] == (
        "August 12 in the amendment"
    )
    assert "target_command_id" not in effective[0]["payload"]
    assert effective[0]["idempotency_key"] == "goal-contract:3:invoke_agent"
    assert final_goal["execution_binding"]["status"] == "requested"


def test_batch_latest_execution_update_interaction_rebases_with_context() -> None:
    interaction = {
        "id": "interaction-contract-v2",
        "interaction_type": "execution_superseded",
        "goal_id": "goal-contract",
        "based_on_revision": 2,
        "status": "requested",
        "content": "已合并最新要求，将按最新版本处理。",
    }
    final_goal = {
        "id": "goal-contract",
        "status": "queued",
        "revision": 3,
        "execution_binding": {
            "command_id": "command-contract-v2",
            "goal_revision": 2,
            "status": "revision_requested",
        },
    }

    effective, suppressed = _effective_commands(
        [interaction],
        {"goal-contract": final_goal},
    )

    assert suppressed == []
    assert effective[0]["based_on_revision"] == 3
    assert effective[0]["interaction_type"] == "execution_superseded"


def test_goal_reference_preserves_active_execution_contract() -> None:
    store = TaskStateStore(group_members=[_support_agent()])
    request = _message("请查一下 Agent 注册权限问题。", "m-contract-open")
    store.add_message(request)
    first = store.merge_intent(
        request,
        _intent_with_act(MessageAct(
            act_type="request",
            semantic_kind="diagnostic_request",
            operation="open",
            link_type="new_goal",
            goal_key="agent_registry_permission",
            goal="排查 Agent 注册权限问题",
            requested_effect="read_only",
            durability="session",
            required_capabilities=["agent_registry.read"],
            evidence_message_ids=[request.id],
            confidence=0.94,
        )),
        {"provider": "test", "model": "message-act-stub"},
    )
    goal = store.goal_tracks[0]
    assert first["actionPlan"]["execution_commands"]
    assert goal["status"] == "queued"

    context = _message("补充一下，租户可能是 acme。", "m-contract-context")
    store.add_message(context)
    store.merge_intent(
        context,
        _intent_with_act(MessageAct(
            act_type="inform",
            semantic_kind="informational_query",
            operation="reference",
            link_type="goal",
            link_id=goal["id"],
            goal_key=goal["semantic_key"],
            fact_updates=[{"key": "possible_tenant", "value": "acme，未确认"}],
            requested_effect="none",
            durability="immediate",
            evidence_message_ids=[request.id, context.id],
            confidence=0.88,
        )),
        {"provider": "test", "model": "message-act-stub"},
    )

    assert goal["status"] == "queued"
    assert goal["durability"] == "session"
    assert goal["requested_effect"] == "read_only"
    assert goal["last_mutation"]["changed_fields"] == ["facts.possible_tenant"]
    assert goal["last_mutation"]["requires_replan"] is False
def test_completed_lookup_refinement_enriches_without_reopening_execution() -> None:
    question = _message("去年小红书还是公众号成交更好？", "q1")
    goal = _new_goal(question, MessageAct(
        act_type="question",
        semantic_kind="informational_query",
        operation="open",
        link_type="new_goal",
        goal_key="channel_attribution",
        goal="比较小红书和公众号成交归因",
        requested_effect="read_only",
        durability="session",
        evidence_message_ids=[question.id],
        confidence=0.9,
    ))
    goal["status"] = "completed"
    refinement = _message("本次客群不同，亲子客停留更久。", "q3")

    _merge_acts_for_test(
        goal_tracks=[goal],
        message=refinement,
        intent_result=IntentResult(message_acts=[MessageAct(
            act_type="refine",
            semantic_kind="informational_query",
            operation="refine",
            link_type="goal",
            link_id=goal["id"],
            goal_key="channel_attribution",
            goal="比较小红书和公众号成交归因",
            fact_updates=[MessageFact(key="audience", value="亲子客停留更久")],
            requested_effect="read_only",
            durability="session",
            evidence_message_ids=[refinement.id],
            confidence=0.9,
        )]),
        message_history=[{"id": question.id}, {"id": refinement.id}],
    )

    assert goal["status"] == "completed"
    assert goal["facts"]["audience"] == "亲子客停留更久"


def test_one_shot_action_with_formal_task_delegates_to_task_control_plane() -> None:
    message = _message(
        "把数据、人群、预算和合规收成一份能直接执行的方案。",
        "bundle-1",
    )
    event = TaskEvent(
        event_type="create",
        operation="require_confirmation",
        affected_fields=["title", "objective", "deliverable", "scope"],
        link_type="new_intent",
        formation_signal="task_confirmed",
        task_description=StructuredTaskDescription(
            title="活动执行方案",
            objective="整合数据、人群、预算和合规",
            deliverable="可直接执行的活动方案",
            scope=["数据", "人群", "预算", "合规"],
        ),
        evidence_message_ids=[message.id],
        reason_codes=[
            "explicit_task_request",
            "explicit_task_confirmation",
            "cross_scope_bundle",
            "authorized_decision",
        ],
        confidence=0.95,
    )
    act = MessageAct(
        act_type="request",
        semantic_kind="one_shot_action",
        operation="open",
        link_type="new_goal",
        goal_key="campaign_bundle",
        goal="整合数据、人群、预算和合规",
        requested_effect="reversible",
        durability="durable",
        required_capabilities=["campaign_coordination", "budget_review"],
        evidence_message_ids=[message.id],
        confidence=0.95,
    )
    goals: list[dict] = []

    result = _merge_acts_for_test(
        goal_tracks=goals,
        message=message,
        intent_result=IntentResult(message_acts=[act], task_events=[event]),
        task_merge_actions=[{
            "task_id": "task-campaign-bundle",
            "resolved_candidate_ids": [],
        }],
        message_history=[{"id": message.id}],
    )

    assert goals[0]["task_refs"] == [
        {"type": "task", "id": "task-campaign-bundle"}
    ]
    assert result["actionPlan"]["execution_commands"] == []
    assert result["actionPlan"]["planning_requests"] == []
    assert result["goalActions"][0]["status"] == "ready"


def test_composite_task_absorbs_explicitly_related_candidate_goal() -> None:
    child_message = _message(
        "智能搜索外部灰度需要发布准入结论。",
        "release-1",
    )
    child = _new_goal(child_message, MessageAct(
        act_type="request",
        semantic_kind="durable_work",
        operation="open",
        link_type="new_goal",
        goal_key="smart_search_release_gate",
        goal="评估智能搜索外部灰度发布准入",
        requested_effect="reversible",
        durability="durable",
        evidence_message_ids=[child_message.id],
        confidence=0.9,
    ))
    child["task_refs"] = [{"type": "candidate", "id": "candidate-release"}]
    message = _message(
        "形成综合交付包，整理测试证据、安全风险和内部试点准入结论。",
        "release-9",
    )
    event = TaskEvent(
        event_type="create",
        operation="require_confirmation",
        affected_fields=["title", "objective", "deliverable", "scope"],
        link_type="new_intent",
        formation_signal="task_confirmed",
        task_description=StructuredTaskDescription(
            title="综合交付包",
            objective="整理测试证据、安全风险和内部试点准入结论",
            deliverable="综合交付包",
            scope=["测试验收", "安全风险", "发布准入"],
        ),
        evidence_message_ids=[message.id, child_message.id],
        reason_codes=["cross_scope_bundle", "authorized_decision"],
        confidence=0.95,
    )
    act = MessageAct(
        act_type="confirm",
        semantic_kind="durable_work",
        operation="confirm",
        link_type="new_goal",
        goal_key="release_package",
        goal=event.task_description.objective,
        requested_effect="reversible",
        durability="durable",
        evidence_message_ids=[message.id],
        confidence=0.95,
    )
    goals = [child]

    result = _merge_acts_for_test(
        goal_tracks=goals,
        message=message,
        intent_result=IntentResult(
            message_acts=[act],
            task_events=[event],
            context_links=[ContextLink(
                link_type="candidate",
                link_id="candidate-release",
                task_title="智能搜索发布准入",
                relation="impacts",
                confidence=0.95,
            )],
        ),
        task_merge_actions=[{
            "task_id": "task-release-package",
            "resolved_candidate_ids": [],
        }],
        message_history=[{"id": child_message.id}, {"id": message.id}],
    )

    assert child["status"] == "superseded"
    assert result["goalActions"][0]["absorbed_goal_ids"] == [child["id"]]


def test_composite_task_evidence_absorbs_component_without_context_link() -> None:
    child_message = _message("验收加入主键唯一性和关键标签抽样一致。", "migration-9")
    child = _new_goal(child_message, MessageAct(
        act_type="refine",
        semantic_kind="durable_work",
        operation="refine",
        link_type="new_goal",
        goal_key="quality_dashboard",
        goal="质量看板",
        requested_effect="reversible",
        durability="durable",
        evidence_message_ids=[child_message.id],
        confidence=0.9,
    ))
    child["task_refs"] = [{"type": "candidate", "id": "candidate-quality"}]
    message = _message("按新的 canary 方案推进，最终给我一份完整切换包。", "migration-10")
    event = TaskEvent(
        event_type="create",
        operation="require_confirmation",
        affected_fields=["title", "objective", "deliverable", "scope"],
        link_type="new_intent",
        formation_signal="task_confirmed",
        task_description=StructuredTaskDescription(
            title="完整切换包",
            objective="整合数据映射、迁移、切换、回滚、影响证据和观察指标",
            deliverable="完整切换包",
            scope=["数据映射", "迁移验证", "切换回滚", "质量验收"],
        ),
        evidence_message_ids=[message.id, child_message.id],
        reason_codes=["cross_scope_bundle", "authorized_decision"],
        confidence=0.95,
    )
    act = MessageAct(
        act_type="confirm",
        semantic_kind="durable_work",
        operation="confirm",
        link_type="new_goal",
        goal_key="migration_package",
        goal=event.task_description.objective,
        requested_effect="reversible",
        durability="durable",
        evidence_message_ids=[message.id],
        confidence=0.95,
    )

    result = _merge_acts_for_test(
        goal_tracks=[child],
        message=message,
        intent_result=IntentResult(message_acts=[act], task_events=[event]),
        task_merge_actions=[{
            "task_id": "task-migration-package",
            "resolved_candidate_ids": [],
        }],
        message_history=[{"id": child_message.id}, {"id": message.id}],
    )

    assert child["status"] == "superseded"
    assert result["goalActions"][0]["absorbed_goal_ids"] == [child["id"]]


def test_formal_composite_task_does_not_reuse_its_component_candidate_goal() -> None:
    child_message = _message("验收加入主键唯一性和关键标签抽样一致。", "migration-9b")
    child = _new_goal(child_message, MessageAct(
        act_type="refine",
        semantic_kind="durable_work",
        operation="refine",
        link_type="new_goal",
        goal_key="migration_quality_dashboard",
        goal="迁移质量看板",
        requested_effect="reversible",
        durability="durable",
        evidence_message_ids=[child_message.id],
        confidence=0.9,
    ))
    child["task_refs"] = [{"type": "candidate", "id": "candidate-quality"}]
    message = _message("按新的 canary 方案推进，最终给我一份完整切换包。", "migration-10b")
    event = TaskEvent(
        event_type="create",
        operation="require_confirmation",
        affected_fields=["title", "objective", "deliverable", "scope"],
        link_type="new_intent",
        formation_signal="task_confirmed",
        task_description=StructuredTaskDescription(
            title="完整切换包",
            objective="整合数据映射、迁移、测试、切换、回滚和观察指标",
            deliverable="完整切换包",
            scope=["数据映射", "迁移验证", "切换回滚", "质量验收"],
        ),
        evidence_message_ids=[message.id, child_message.id],
        reason_codes=["cross_scope_bundle", "authorized_decision"],
        confidence=0.95,
    )
    act = MessageAct(
        act_type="confirm",
        semantic_kind="durable_work",
        operation="confirm",
        link_type="goal",
        link_id=child["id"],
        goal_key=child["semantic_key"],
        goal="整合数据映射、迁移、测试、切换、回滚和观察指标",
        requested_effect="reversible",
        durability="durable",
        evidence_message_ids=[message.id],
        confidence=0.95,
    )
    goals = [child]

    result = _merge_acts_for_test(
        goal_tracks=goals,
        message=message,
        intent_result=IntentResult(message_acts=[act], task_events=[event]),
        task_merge_actions=[{
            "task_id": "task-complete-cutover",
            "candidate_id": "candidate-quality",
            "resolved_candidate_ids": [],
        }],
        message_history=[{"id": child_message.id}, {"id": message.id}],
    )

    assert len(goals) == 2
    parent = next(goal for goal in goals if goal is not child)
    assert child["status"] == "superseded"
    assert parent["semantic_key"].startswith("task_完整切换包")
    assert {"type": "task", "id": "task-complete-cutover"} in parent["task_refs"]
    assert result["goalActions"][0]["goal_id"] == parent["id"]


def test_new_candidate_track_overrides_provider_link_to_existing_goal() -> None:
    first_message = _message("支付回调延迟升高，按 P0 处置。", "incident-1")
    incident = _new_goal(first_message, MessageAct(
        act_type="request",
        semantic_kind="durable_work",
        operation="open",
        link_type="new_goal",
        goal_key="payment_incident",
        goal="处置支付回调故障",
        requested_effect="reversible",
        durability="durable",
        evidence_message_ids=[first_message.id],
        confidence=0.9,
    ))
    # Even if an upstream reconciliation has already exposed the new
    # candidate ref on the stale Goal, the state merger's `candidate_updated`
    # flag proves this event created a new semantic track.
    incident["task_refs"] = [
        {"type": "candidate", "id": "candidate-incident"},
        {"type": "candidate", "id": "candidate-notice"},
    ]
    message = _message(
        "重点客户已经在问，需要一份故障说明和临时替代支付方式。",
        "incident-2",
    )
    event = TaskEvent(
        event_type="create",
        operation="propose_update",
        affected_fields=["title", "deliverable"],
        link_type="new_intent",
        formation_signal="task_proposed",
        task_description=StructuredTaskDescription(
            title="客户沟通说明与临时替代支付",
            deliverable="故障说明和临时替代支付方式",
        ),
        evidence_message_ids=[message.id],
        reason_codes=["explicit_deliverable"],
        confidence=0.9,
    )
    act = MessageAct(
        act_type="request",
        semantic_kind="durable_work",
        operation="refine",
        link_type="goal",
        link_id=incident["id"],
        goal_key=incident["semantic_key"],
        goal="客户沟通说明与临时替代支付",
        requested_effect="reversible",
        durability="durable",
        required_capabilities=["communication"],
        evidence_message_ids=[message.id],
        confidence=0.9,
    )
    goals = [incident]

    result = _merge_acts_for_test(
        goal_tracks=goals,
        message=message,
        intent_result=IntentResult(message_acts=[act], task_events=[event]),
        task_merge_actions=[{
            "mode": "candidate",
            "candidate_id": "candidate-notice",
            "candidate_updated": 0,
            "match_score": 0,
            "match_reasons": ["new_intent_track"],
        }],
        message_history=[{"id": first_message.id}, {"id": message.id}],
    )

    assert len(goals) == 2
    notice = next(goal for goal in goals if goal is not incident)
    assert notice["goal"] == "客户沟通说明与临时替代支付"
    assert notice["task_refs"] == [
        {"type": "candidate", "id": "candidate-notice"}
    ]
    assert result["goalActions"][0]["goal_id"] == notice["id"]


def test_formal_agent_task_preserves_exact_message_act_capability_contract() -> None:
    store = TaskStateStore(
        formation_policy="auto_authorized",
        group_members=[
            {
                "id": "alice",
                "name": "Alice",
                "actor_type": "human",
                "decision_authority": True,
            },
            {
                "id": "agent-channel",
                "name": "ChannelAgent",
                "actor_type": "agent",
                "metadata": {
                    "capabilities": [{"id": "channel_performance_analysis"}],
                    "execution": {"backend": "hermes", "agent_key": "channel"},
                },
            },
            {
                "id": "agent-audience",
                "name": "AudienceAgent",
                "actor_type": "agent",
                "metadata": {
                    "capabilities": [{"id": "audience_research"}],
                    "execution": {"backend": "hermes", "agent_key": "audience"},
                },
            },
        ],
    )
    message = _message(
        "把渠道和人群结论收成执行方案，明天下午四点前给我。",
        "capability-bundle",
    )
    store.add_message(message)
    event = TaskEvent(
        event_type="create",
        operation="require_confirmation",
        affected_fields=["title", "objective", "deliverable", "deadline", "scope"],
        link_type="new_intent",
        formation_signal="task_confirmed",
        task_description=StructuredTaskDescription(
            title="渠道与客群执行方案",
            objective="整合渠道表现和客群洞察",
            deliverable="执行方案",
            deadline="2026-07-30T16:00:00+08:00",
            scope=["渠道表现", "客群洞察"],
            acceptance_criteria=["渠道和客群结论均可核验"],
        ),
        evidence_message_ids=[message.id],
        reason_codes=[
            "authorized_decision",
            "explicit_task_request",
            "explicit_task_confirmation",
            "explicit_deadline",
            "explicit_deliverable",
            "cross_scope_bundle",
            "system_planning_requested",
            "natural_execution_commitment",
            "agent_handoff_requested",
            "agent_task_runnable",
        ],
        confidence=0.95,
    )
    act = MessageAct(
        act_type="request",
        semantic_kind="one_shot_action",
        operation="open",
        link_type="new_goal",
        goal_key="channel_audience_bundle",
        goal="整合渠道表现和客群洞察",
        requested_effect="reversible",
        durability="durable",
        required_capabilities=[
            "channel_performance_analysis",
            "audience_research",
        ],
        evidence_message_ids=[message.id],
        confidence=0.95,
    )

    result = store.merge_intent(
        message,
        IntentResult(
            is_task_related=True,
            message_role_in_task="decision",
            message_acts=[act],
            task_events=[event],
            should_gm_agent_speak=True,
            gm_agent_decision=GmAgentDecision(
                action="create_agent_task",
                reason_codes=[
                    "authorized_decision",
                    "system_planning_requested",
                    "natural_execution_commitment",
                    "agent_handoff_requested",
                    "agent_task_runnable",
                ],
                confidence=0.95,
            ),
        ),
        {"provider": "test", "model": "test"},
    )

    assert result["agentTask"] is not None
    assert result["agentTask"]["required_capabilities"] == [
        "channel_performance_analysis",
        "audience_research",
    ]


def test_formal_task_commit_cannot_append_a_second_task_to_active_goal() -> None:
    first_message = _message("先处置支付回调故障。", "ownership-1")
    incident = _new_goal(
        first_message,
        MessageAct(
            act_type="request",
            semantic_kind="durable_work",
            operation="open",
            link_type="new_goal",
            goal_key="payment_incident",
            goal="处置支付回调故障",
            requested_effect="reversible",
            durability="durable",
            evidence_message_ids=[first_message.id],
            confidence=0.95,
        ),
    )
    # Reproduce the stochastic provider shape that used to bypass projection
    # repair: Candidate B was copied onto Goal A before formal Task B arrived.
    incident["task_refs"] = [
        {"type": "task", "id": "task-payment-recovery"},
        {"type": "candidate", "id": "candidate-customer-notice"},
    ]
    message = _message(
        "另外给客户发一份故障说明和替代支付方式。",
        "ownership-2",
    )
    event = TaskEvent(
        event_type="create",
        operation="require_confirmation",
        affected_fields=["title", "objective", "deliverable"],
        link_type="new_intent",
        formation_signal="task_confirmed",
        task_description=StructuredTaskDescription(
            title="客户故障说明",
            objective="向客户说明故障并提供替代支付方式",
            deliverable="客户故障说明",
        ),
        evidence_message_ids=[message.id],
        reason_codes=["explicit_task_request", "explicit_deliverable"],
        confidence=0.95,
    )
    act = MessageAct(
        act_type="request",
        semantic_kind="durable_work",
        operation="refine",
        link_type="goal",
        link_id=incident["id"],
        goal_key=incident["semantic_key"],
        goal="向客户说明故障并提供替代支付方式",
        requested_effect="reversible",
        durability="durable",
        evidence_message_ids=[message.id],
        confidence=0.95,
    )
    goals = [incident]

    result = _merge_acts_for_test(
        goal_tracks=goals,
        message=message,
        intent_result=IntentResult(message_acts=[act], task_events=[event]),
        task_merge_actions=[{
            "mode": "committed",
            "task_id": "task-customer-notice",
            "candidate_id": "candidate-customer-notice",
            "task_created": True,
        }],
        message_history=[{"id": first_message.id}, {"id": message.id}],
    )

    assert len(goals) == 2
    customer = next(goal for goal in goals if goal is not incident)
    assert incident["task_refs"] == [
        {"type": "task", "id": "task-payment-recovery"},
        {"type": "candidate", "id": "candidate-customer-notice"},
    ]
    assert customer["task_refs"] == [
        {"type": "task", "id": "task-customer-notice"}
    ]
    assert result["goalActions"][0]["goal_id"] == customer["id"]


def test_formal_task_commit_rebinds_to_its_existing_exact_goal_owner() -> None:
    first_message = _message("处置支付故障。", "rebind-1")
    incident = _new_goal(
        first_message,
        MessageAct(
            act_type="request",
            semantic_kind="durable_work",
            operation="open",
            link_type="new_goal",
            goal_key="payment_incident",
            goal="处置支付故障",
            requested_effect="reversible",
            durability="durable",
            evidence_message_ids=[first_message.id],
            confidence=0.95,
        ),
    )
    incident["task_refs"] = [{"type": "task", "id": "task-payment"}]
    customer_message = _message("准备客户说明。", "rebind-2")
    customer = _new_goal(
        customer_message,
        MessageAct(
            act_type="request",
            semantic_kind="durable_work",
            operation="open",
            link_type="new_goal",
            goal_key="customer_notice",
            goal="准备客户说明",
            requested_effect="reversible",
            durability="durable",
            evidence_message_ids=[customer_message.id],
            confidence=0.95,
        ),
    )
    customer["task_refs"] = [{"type": "task", "id": "task-customer"}]
    customer["status"] = "suspended"
    update = _message("客户说明里补上临时支付方式。", "rebind-3")
    event = TaskEvent(
        event_type="update",
        operation="propose_update",
        affected_fields=["scope"],
        link_type="task",
        link_id="task-customer",
        task_description=StructuredTaskDescription(
            title="客户说明",
            scope=["临时支付方式"],
        ),
        evidence_message_ids=[update.id],
        reason_codes=["existing_task_match"],
        confidence=0.9,
    )
    act = MessageAct(
        act_type="refine",
        semantic_kind="task_update",
        operation="refine",
        link_type="goal",
        link_id=incident["id"],
        goal_key=incident["semantic_key"],
        goal="给客户说明补充临时支付方式",
        requested_effect="reversible",
        durability="durable",
        evidence_message_ids=[update.id],
        confidence=0.9,
    )
    goals = [incident, customer]

    result = _merge_acts_for_test(
        goal_tracks=goals,
        message=update,
        intent_result=IntentResult(message_acts=[act], task_events=[event]),
        task_merge_actions=[{
            "mode": "committed",
            "task_id": "task-customer",
            "task_created": False,
        }],
        message_history=[
            {"id": first_message.id},
            {"id": customer_message.id},
            {"id": update.id},
        ],
    )

    assert len(goals) == 2
    assert result["goalActions"][0]["goal_id"] == customer["id"]
    assert incident["task_refs"] == [{"type": "task", "id": "task-payment"}]
    assert customer["task_refs"] == [{"type": "task", "id": "task-customer"}]
    assert customer["status"] == "suspended"
