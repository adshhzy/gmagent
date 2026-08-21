from __future__ import annotations

import asyncio

import pytest

from gmagent.engine import (
    GMAgentEngine,
    _combine_pipeline_meta,
    _message_act_requires_task_projection,
    _multi_track_deictic_update_requires_task_intent,
    _task_projection_requirement_for_message,
    _task_projection_requirement_satisfied,
    _task_projection_message_ids,
    _trace_intent_stage,
)
from gmagent.integration_schema import IMMessageEvent
from gmagent.message_act_skill import MessageActBatchResult, MessageActItem
from gmagent.openai_compatible_chat import StructuredOutputError
from gmagent.pre_filter import prefilter_message
from gmagent.routing import (
    RoutingContext,
    build_routing_context,
    decide_route,
    refine_routing_context_from_typed_acts,
)
from gmagent.schema import (
    ChatMessage,
    IntentResult,
    MessageAct,
    MessageFact,
    ModelExecutionDecision,
    StructuredTaskDescription,
    TaskEvent,
)


def _message(
    text: str,
    *,
    message_id: str = "m1",
    reply_to: str | None = None,
    author_type: str = "human",
    metadata: dict | None = None,
) -> ChatMessage:
    return ChatMessage(
        id=message_id,
        groupId="routing-test",
        author="Alice",
        authorType=author_type,
        text=text,
        timestamp="2026-07-29T12:00:00+08:00",
        replyToMessageId=reply_to,
        metadata=metadata or {},
    )


def _route(
    text: str,
    *,
    goals: list[dict] | None = None,
    tasks: dict[str, dict] | None = None,
    candidates: list[dict] | None = None,
    reply_to: str | None = None,
) -> str:
    message = _message(text, reply_to=reply_to)
    prefilter = prefilter_message(message)
    context = build_routing_context(
        message,
        goal_tracks=goals or [],
        tasks=tasks or {},
        candidates=candidates or [],
        prefilter=prefilter,
    )
    return decide_route(message, prefilter, context).route


def test_unique_active_work_owned_by_author_is_visible_for_colloquial_progress() -> None:
    message = _message("收到，我今天开始整理。")
    context = build_routing_context(
        message,
        goal_tracks=[{
            "id": "goal-release",
            "status": "authorized",
            "work_intent_id": "work-release",
        }],
        tasks={
            "task-release": {
                "id": "task-release",
                "title": "会员灰度发布检查单",
                "status": "active",
                "owner": "Alice",
                "work_intent_id": "work-release",
            },
        },
        candidates=[],
        prefilter=prefilter_message(message),
    )

    assert context.relevant_task_ids == ("task-release",)
    assert "unique_active_work_owned_by_author" in context.relation_reason_codes


def test_author_with_multiple_active_work_lineages_is_not_guessed() -> None:
    message = _message("收到，我今天开始整理。")
    context = build_routing_context(
        message,
        goal_tracks=[],
        tasks={
            "task-a": {
                "id": "task-a",
                "title": "发布清单",
                "status": "active",
                "owner": "Alice",
                "work_intent_id": "work-a",
            },
            "task-b": {
                "id": "task-b",
                "title": "复盘报告",
                "status": "active",
                "owner": "Alice",
                "work_intent_id": "work-b",
            },
        },
        candidates=[],
        prefilter=prefilter_message(message),
    )

    assert context.relevant_task_ids == ()
    assert "unique_active_work_owned_by_author" not in context.relation_reason_codes


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("今天是星期几？", "deterministic"),
        ("明天北京天气怎么样？", "message_act"),
        ("我 Agent 注册时提示没有权限，是什么问题？", "message_act"),
        ("润色一下这段话", "message_act"),
        ("把这个文件转成 PDF", "message_act"),
        ("创建一个售后工单", "message_act"),
        ("给小王开一下项目权限", "message_act"),
        ("给这个用户退款", "message_act"),
        ("删除这条测试记录", "message_act"),
        ("把客户手机号导出给我", "message_act"),
        ("提醒我下午三点开会", "message_act"),
        ("把分析结果发给客户", "message_act"),
        (
            "请在周五前输出发布方案、测试报告和回滚预案，由 ReleaseAgent 负责",
            "hybrid",
        ),
        (
            "这个需求需要一起来评估一下，谁来帮我看？需求："
            "设计一个洞察Agent，专门用来洞察各种科技峰会，帮我撰写软文。",
            "hybrid",
        ),
        ("@张三 在吗？", "observe"),
        ("@GM", "message_act"),
        ("Please summarize this discussion.", "message_act"),
        ("Please create a release checklist by Friday.", "hybrid"),
    ],
)
def test_fresh_message_route_matrix(text: str, expected: str) -> None:
    assert _route(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "官网转化率最近掉了，找人分析一下原因并给建议",
            "task_intent",
        ),
        (
            "新品发布会下周就要开了，宣传材料还没准备",
            "task_intent",
        ),
        (
            "把峰会名单拉出来，按行业分类，再写三版邀约文案",
            "task_intent",
        ),
        (
            "小王刚说“谁来负责写报告”，我只是转述一下",
            "message_act",
        ),
        (
            "如果客户要报告，我们再安排人写",
            "message_act",
        ),
        (
            "这个事情就按昨天讨论的办",
            "message_act",
        ),
        (
            "需要有人盯一下竞品发布会，有消息随时同步",
            "task_intent",
        ),
        (
            "帮忙看下这个PR",
            "message_act",
        ),
        (
            "月底前要把官网、白皮书和媒体稿都弄好",
            "task_intent",
        ),
        (
            "We should have someone own the summit brief and draft "
            "three launch posts by Friday.",
            "hybrid",
        ),
        (
            "DataAgent analyze the source list, WriterAgent draft the brief, "
            "and ReviewAgent review it.",
            "hybrid",
        ),
        (
            "delete from users 只是 SQL 例子，别执行",
            "message_act",
        ),
        (
            "周末爬山真开心",
            "message_act",
        ),
    ],
)
def test_high_recall_semantic_route_matrix(text: str, expected: str) -> None:
    assert _route(text) == expected


def test_positive_commitment_survives_clause_local_negative_constraint() -> None:
    assert _route(
        "今晚十点我切只读副本，老钱帮我盯下监控。先只读跑半小时，旧连接先别删。"
    ) == "task_intent"
    assert _route(
        "帮我把今天三点的项目周会挪到明天十点半，还是海棠间，人别动；"
        "撞销售早会的话以周会为准。"
    ) == "task_intent"
    assert _route("delete from users 只是 SQL 例子，别执行") == "message_act"


@pytest.mark.parametrize(
    "text",
    [
        "今晚这个版本还是九点全量吧？我看群公告还写着 21:00。",
        "我原本准备八点半发全量通知，那我先不发？",
    ],
)
def test_existing_work_plan_question_stays_on_task_lane(text: str) -> None:
    message = _message(text)
    prefilter = prefilter_message(message)
    assert "current_work_plan" in prefilter.matched_signals
    assert _route(text) == "task_intent"


@pytest.mark.parametrize(
    "text",
    [
        "我另外提一个培训文档任务，给运营讲新湖仓查询方式。",
        "月底定价会还缺三家竞品收费方式，另做一份价盘分析。",
    ],
)
def test_explicit_additional_artifact_uses_durable_intent_lane(text: str) -> None:
    assert _route(text) in {"task_intent", "hybrid"}


def test_only_unambiguous_noise_is_dropped_without_semantic_analysis() -> None:
    assert _route("收到") == "drop"
    assert _route("！！！") == "drop"
    assert _route("@张三 在吗？") == "observe"

    message = _message("这个事情就按昨天讨论的办")
    prefilter = prefilter_message(message)
    context = build_routing_context(
        message,
        goal_tracks=[],
        tasks={},
        candidates=[],
        prefilter=prefilter,
    )
    decision = decide_route(message, prefilter, context)

    assert prefilter.hard_skip is False
    assert decision.should_analyze is True
    assert decision.needs_message_acts is True
    assert decision.reason_codes == ("semantic_fallback_nontrivial",)


def test_unrelated_task_does_not_promote_simple_query_to_task_intent() -> None:
    tasks = {
        "task-release": {
            "id": "task-release",
            "title": "支付系统灰度发布",
            "objective": "完成支付系统灰度并验证交易链路",
            "deliverable": "发布报告",
            "status": "active",
            "history": [],
        }
    }

    assert _route("今天是星期几？", tasks=tasks) == "deterministic"
    assert _route("明天北京天气怎么样？", tasks=tasks) == "message_act"


def test_active_goal_does_not_absorb_new_durable_task() -> None:
    goals = [{
        "id": "goal-permission",
        "semantic_key": "permission-diagnostic",
        "semantic_kind": "diagnostic_request",
        "goal": "排查 Agent 注册权限错误",
        "status": "queued",
        "evidence_message_ids": ["permission-question"],
        "facts": {},
    }]

    assert _route(
        "请在周五前输出发布方案、测试报告和回滚预案，由 ReleaseAgent 负责",
        goals=goals,
    ) == "hybrid"


@pytest.mark.parametrize(
    "text",
    [
        "平台侧我能配，CIDR 我拿不到，而且安全审批最晚要留半天。",
        "新密码能登录但没有管理员权限，UAT 要建测试用户，这个权限现在也没人处理。",
    ],
)
def test_unresolved_ownership_and_work_routes_hybrid(text: str) -> None:
    assert _route(text) == "hybrid"


def test_goal_diagnostic_question_links_unique_goal_for_same_requester() -> None:
    message = _message("你需要什么样能力的 Agent？")
    prefilter = prefilter_message(message)
    context = build_routing_context(
        message,
        goal_tracks=[{
            "id": "goal-summary",
            "semantic_key": "summary_report",
            "semantic_kind": "one_shot_action",
            "goal": "总结群内提出的问题并出一份报告",
            "status": "waiting",
            "requester": "Alice",
            "evidence_message_ids": ["m-summary"],
            "facts": {},
        }],
        tasks={},
        candidates=[],
        prefilter=prefilter,
    )
    decision = decide_route(message, prefilter, context)

    assert context.relevant_goal_ids == ("goal-summary",)
    assert "recent_requester_goal_inquiry" in context.relation_reason_codes
    assert decision.route == "message_act"


def test_reply_and_short_followups_use_relevant_state() -> None:
    goals = [{
        "id": "goal-permission",
        "semantic_key": "permission",
        "semantic_kind": "privileged_action",
        "goal": "给测试账号开通管理员权限",
        "status": "awaiting_confirmation",
        "evidence_message_ids": ["request-1"],
        "facts": {},
    }]
    tasks = {
        "task-release": {
            "id": "task-release",
            "title": "支付系统灰度发布",
            "objective": "完成灰度发布",
            "status": "active",
            "history": [{"message_id": "task-message-1"}],
        }
    }

    assert (
        _route("同意", goals=goals, reply_to="request-1")
        == "message_act"
    )
    assert (
        _route("改成下周五交付", tasks=tasks, reply_to="task-message-1")
        == "task_intent"
    )


def test_relevant_task_compound_followup_uses_hybrid_lane() -> None:
    tasks = {
        "task-customer": {
            "id": "task-customer",
            "title": "整理北河客户问题答复",
            "objective": "形成北河客户问题复盘材料",
            "status": "active",
            "history": [{"message_id": "task-message-1"}],
        }
    }

    assert _route(
        "那明天中午前给我北河的使用数据、问题清单和下周跟进项；"
        "哦对，另外把周五四点内部复盘挪到下周一十点，屋子和人都不变。",
        tasks=tasks,
    ) == "hybrid"


def test_explicit_independent_schedule_does_not_inherit_unrelated_active_work() -> None:
    message = _message(
        "顺手把周五四点销售复盘挪到下周一十点半吧，人不变。"
    )
    prefilter = prefilter_message(message)
    context = build_routing_context(
        message,
        goal_tracks=[{
            "id": "goal-campaign",
            "goal": "快闪活动外宣发布改期",
            "status": "ready",
            "facts": {"deadline": "周五"},
        }],
        tasks={},
        candidates=[{
            "id": "candidate-campaign",
            "status": "pending",
            "event": {
                "task_description": {
                    "title": "快闪活动外宣发布改期",
                    "execution_steps": ["周五发布"],
                },
            },
        }],
        prefilter=prefilter,
    )

    assert context.relevant_goal_ids == ()
    assert context.relevant_candidate_ids == ()
    assert decide_route(message, prefilter, context).route == "task_intent"


def test_anaphor_plus_unique_active_token_retrieves_one_candidate() -> None:
    message = _message(
        "竞品那条周五十七点前一张表和三条建议即可，范围定了。"
    )
    prefilter = prefilter_message(message)
    context = build_routing_context(
        message,
        goal_tracks=[],
        tasks={},
        candidates=[
            {
                "id": "candidate-competitor",
                "status": "pending",
                "event": {"task_description": {
                    "title": "五家竞品结账容错能力调研",
                }},
            },
            {
                "id": "candidate-release",
                "status": "pending",
                "event": {"task_description": {
                    "title": "本周发布说明中英文草稿",
                }},
            },
        ],
        prefilter=prefilter,
    )

    assert context.relevant_candidate_ids == ("candidate-competitor",)
    assert "unique_state_token_anaphor" in context.relation_reason_codes


def test_anaphor_does_not_choose_when_token_is_shared_by_active_records() -> None:
    message = _message("结账那条截止时间定了。")
    prefilter = prefilter_message(message)
    context = build_routing_context(
        message,
        goal_tracks=[],
        tasks={},
        candidates=[
            {
                "id": "candidate-incident",
                "status": "pending",
                "event": {"task_description": {"title": "结账接口故障排查"}},
            },
            {
                "id": "candidate-research",
                "status": "pending",
                "event": {"task_description": {"title": "结账竞品调研"}},
            },
        ],
        prefilter=prefilter,
    )

    assert context.relevant_candidate_ids == ()
    assert "unique_state_token_anaphor" not in context.relation_reason_codes


def test_relevant_task_execution_closure_uses_hybrid_lane() -> None:
    tasks = {
        "task-export": {
            "id": "task-export",
            "title": "企业客户报表导出故障排查",
            "objective": "复现导出卡住问题并提出恢复方案",
            "status": "active",
            "history": [{"message_id": "task-message-1"}],
        }
    }

    message = _message(
        "好，今天 18 点前把脱敏证据、复现结果和恢复方案收成一份，"
        "按刚才这个边界开始查。"
    )
    prefilter = prefilter_message(message)
    assert {"context_reference", "deliverable", "deadline"}.issubset(
        set(prefilter.matched_signals)
    )
    assert _route(message.text, tasks=tasks) == "hybrid"


@pytest.mark.parametrize(
    "text",
    [
        "退款口径和截止都确认，付费那份也建起来。",
        "激活漏斗的字段和时间就这样，建成正式任务。",
        "付费漏斗等我确认退款口径后再建，暂时不要立项。",
    ],
)
def test_candidate_formation_followup_uses_independent_message_act_lane(
    text: str,
) -> None:
    title = "激活漏斗" if "激活" in text else "付费漏斗"
    candidates = [{
        "id": "candidate-payment",
        "status": "pending",
        "event": {
            "task_description": {
                "title": title,
                "objective": f"分析{title}",
            },
        },
    }]

    decision = decide_route(
        _message(text),
        prefilter_message(_message(text)),
        build_routing_context(
            _message(text),
            goal_tracks=[],
            tasks={},
            candidates=candidates,
            prefilter=prefilter_message(_message(text)),
        ),
    )

    assert decision.route == "hybrid"
    assert decision.needs_message_acts is True
    assert decision.needs_task_intent is True
    assert "candidate_formation_control_lane" in decision.reason_codes


def test_relevant_goal_cancellation_uses_hybrid_lifecycle_lane() -> None:
    goals = [{
        "id": "goal-customer-notice",
        "semantic_key": "customer_notice",
        "semantic_kind": "task_update",
        "goal": "准备客户补偿通知模板",
        "status": "waiting",
        "requester": "客服负责人-安姐",
        "evidence_message_ids": ["notice-request"],
        "facts": {"deliverable": "客户补偿通知模板"},
    }]

    assert _route(
        "删掉，旧模板作废。这次只对名单里确认重复扣券的人处理。",
        goals=goals,
    ) == "hybrid"


@pytest.mark.parametrize(
    ("text", "expected_route"),
    [
        (
            "可以做。没确认的标待核实，别编嘉宾观点；先给三篇提纲看看效果。",
            "message_act",
        ),
        (
            "CHG-8821 已批，生产白名单现在生效，刚才那个卡点解了。",
            "hybrid",
        ),
        (
            "那按原计划走，做完给我核心报表一致的结论，回滚也确认能用。",
            "task_intent",
        ),
    ],
)
def test_lifecycle_followup_prefers_single_task_track_over_sibling_goal(
    text: str,
    expected_route: str,
) -> None:
    goals = [{
        "id": "goal-status",
        "semantic_key": "status-followup",
        "semantic_kind": "task_update",
        "goal": "跟进只读副本切换状态",
        "status": "waiting",
        "evidence_message_ids": ["prior-goal"],
        "facts": {},
    }]
    candidates = [{
        "id": "candidate-replica",
        "status": "pending",
        "title": "只读副本切换与监控",
        "event": {
            "task_description": {
                "title": "只读副本切换与监控",
                "objective": "切换生产只读副本并验证报表一致性",
                "deliverable": "切换结果和回滚验证结论",
            },
            "evidence_message_ids": ["prior-task"],
        },
    }]

    assert _route(text, goals=goals, candidates=candidates) == expected_route


def test_attachment_only_im_event_is_accepted_and_routes_lightweight() -> None:
    event = IMMessageEvent.model_validate({
        "eventId": "evt-attachment",
        "tenantId": "tenant-routing",
        "platform": "test-im",
        "conversation": {"id": "routing-group"},
        "messageId": "message-attachment",
        "sender": {
            "id": "alice",
            "displayName": "Alice",
            "actorType": "human",
        },
        "content": {
            "text": "",
            "attachments": [{
                "id": "file-1",
                "name": "error.log",
                "contentType": "text/plain",
                "summary": "Agent registry returned 403",
            }],
        },
    })
    message = _message(
        "",
        metadata={"attachments": event.content.attachments},
    )
    prefilter = prefilter_message(message)
    context = build_routing_context(
        message,
        goal_tracks=[],
        tasks={},
        candidates=[],
        prefilter=prefilter,
    )

    assert decide_route(message, prefilter, context).route == "message_act"


def test_batch_routes_only_complex_subset_through_task_intent() -> None:
    engine = GMAgentEngine()
    result = asyncio.run(engine.ingest_message_batch(
        [
            {
                "id": "batch-simple",
                "groupId": "routing-test",
                "author": "Alice",
                "text": "今天是星期几？",
                "timestamp": "2026-07-29T12:00:00+08:00",
                "metadata": {"sequence": 1},
            },
            {
                "id": "batch-task",
                "groupId": "routing-test",
                "author": "Alice",
                "text": (
                    "请在周五前输出发布方案、测试报告和回滚预案，"
                    "由 ReleaseAgent 负责"
                ),
                "timestamp": "2026-07-29T12:00:01+08:00",
                "metadata": {"sequence": 2},
            },
            {
                "id": "batch-social",
                "groupId": "routing-test",
                "author": "Alice",
                "text": "@张三 在吗？",
                "timestamp": "2026-07-29T12:00:02+08:00",
                "metadata": {"sequence": 3},
            },
        ],
        force_mock=True,
        batch_id="routing-selective-batch",
    ))

    assert result["model"]["message_act_message_ids"] == ["batch-task"]
    assert result["model"]["task_intent_message_ids"] == ["batch-task"]
    assert result["items"][0]["analysis"]["analyzed"] is True
    assert result["items"][0]["analysis"]["merge_result"]["actionPlan"][
        "interaction_commands"
    ][0]["interaction_type"] == "direct_answer"
    assert result["items"][1]["analysis"]["analyzed"] is True
    assert result["items"][2]["analysis"]["analyzed"] is False


def test_batch_preserves_semantic_scope_after_durable_task() -> None:
    engine = GMAgentEngine()
    result = asyncio.run(engine.ingest_message_batch(
        [
            {
                "id": "batch-durable",
                "groupId": "routing-test",
                "author": "Alice",
                "text": "把峰会名单拉出来，按行业分类，再写三版邀约文案",
                "timestamp": "2026-07-29T12:00:00+08:00",
                "metadata": {"sequence": 1},
            },
            {
                "id": "batch-reported",
                "groupId": "routing-test",
                "author": "Alice",
                "text": "小王刚说“谁来负责写报告”，我只是转述一下",
                "timestamp": "2026-07-29T12:00:01+08:00",
                "metadata": {"sequence": 2},
            },
            {
                "id": "batch-negated",
                "groupId": "routing-test",
                "author": "Alice",
                "text": "delete from users 只是 SQL 例子，别执行",
                "timestamp": "2026-07-29T12:00:02+08:00",
                "metadata": {"sequence": 3},
            },
        ],
        force_mock=True,
        batch_id="routing-semantic-scope-batch",
    ))

    assert result["model"]["task_intent_message_ids"] == ["batch-durable"]
    assert result["model"]["message_act_message_ids"] == [
        "batch-reported",
        "batch-negated",
    ]


def test_one_shot_privileged_request_stays_out_of_task_state() -> None:
    engine = GMAgentEngine()

    result = asyncio.run(engine.ingest_message(
        {
            "id": "grant-request",
            "groupId": "routing-test",
            "author": "Alice",
            "text": "给小王开一下项目权限",
            "timestamp": "2026-07-29T12:00:00+08:00",
        },
        force_mock=True,
    ))

    assert result["routing"]["route"] == "message_act"
    assert result["snapshot"]["tasks"] == []
    assert result["snapshot"]["candidates"] == []
    assert result["snapshot"]["goalTracks"][0]["status"] == "awaiting_confirmation"


def test_durable_message_act_escalates_light_route_to_task_intent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = {"task": 0}

    async def fake_message_act(_payload, **_kwargs):
        return MessageActBatchResult(
            schema_version="1.0",
            message_results=[MessageActItem(
                message_id="compound-demand",
                sequence=None,
                message_acts=[MessageAct(
                    act_type="request",
                    semantic_kind="durable_work",
                    operation="open",
                    link_type="new_goal",
                    goal_key="insight_agent_design",
                    goal="设计洞察 Agent，洞察科技峰会并撰写软文",
                    requested_effect="reversible",
                    durability="durable",
                    required_capabilities=[],
                    evidence_message_ids=["compound-demand"],
                    confidence=0.95,
                )],
            )],
        ), {
            "provider": "test",
            "model": "act-model",
            "used_mock": True,
            "latency_ms": 1,
            "usage": {},
        }

    async def fake_task_intent(_payload, **_kwargs):
        calls["task"] += 1
        return IntentResult(), {
            "provider": "test",
            "model": "task-model",
            "used_mock": True,
            "latency_ms": 1,
            "usage": {},
        }

    monkeypatch.setattr("gmagent.engine.run_message_act_skill", fake_message_act)
    monkeypatch.setattr("gmagent.engine.run_intent_skill", fake_task_intent)
    engine = GMAgentEngine()
    result = asyncio.run(engine.ingest_message({
        "id": "compound-demand",
        "groupId": "routing-test",
        "author": "Alice",
        # Deliberately keep this variant below the deterministic durable score:
        # the semantic act must still promote it to the task channel.
        "text": "可以一起看看这个方向吗？",
        "timestamp": "2026-07-29T12:00:00+08:00",
    }))

    # A durable MessageAct requires at least one TaskDelta.  An empty but
    # structurally valid first response therefore receives the one bounded
    # semantic retry used in production instead of being accepted silently.
    assert calls["task"] == 2
    assert result["routing"]["route"] == "hybrid"
    assert "durable_message_act_escalation" in result["routing"]["reasonCodes"]
    assert result["model"]["routing_escalated"] is True
    assert result["model"]["task_projection_guard"]["missing"] is True
    interactions = result["merge_result"]["actionPlan"]["interaction_commands"]
    assert interactions[0]["interaction_type"] == "task_projection_pending"


def test_confirm_act_requires_matching_task_formation_signal() -> None:
    act_batch = MessageActBatchResult(
        schema_version="1.0",
        message_results=[MessageActItem(
            message_id="confirm-goal",
            message_acts=[MessageAct(
                act_type="confirm",
                semantic_kind="task_update",
                operation="confirm",
                link_type="goal",
                link_id="goal-pricing",
                goal_key="pricing",
                goal="竞品定价调研",
                requested_effect="reversible",
                durability="durable",
                evidence_message_ids=["confirm-goal"],
                confidence=0.95,
            )],
        )],
    )
    requirement = _task_projection_requirement_for_message(
        act_batch,
        "confirm-goal",
    )
    event = TaskEvent(
        event_type="decision",
        operation="require_confirmation",
        link_type="candidate",
        link_id="candidate-pricing",
        task_kind="research",
        formation_signal="none",
        task_description=StructuredTaskDescription(title="竞品定价调研"),
        evidence_message_ids=["confirm-goal"],
        reason_codes=["authorized_decision"],
        confidence=0.95,
    )
    result = IntentResult(
        is_task_related=True,
        message_role_in_task="decision",
        task_events=[event],
        canonical_task_deltas=[{
            "link_type": "goal",
            "link_id": "goal-pricing",
            "formation_signal": "none",
        }],
    )

    assert requirement["typed_task_tracks"][0][
        "required_formation_signal"
    ] == "task_confirmed"
    assert _task_projection_requirement_satisfied(result, requirement) is False
    result.task_events[0].formation_signal = "task_confirmed"
    result.canonical_task_deltas[0]["formation_signal"] = "task_confirmed"
    assert _task_projection_requirement_satisfied(result, requirement) is True


def test_message_act_is_single_execution_decision_authority_on_hybrid_route(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_message_act(_payload, **_kwargs):
        return MessageActBatchResult(
            schema_version="1.0",
            message_results=[MessageActItem(
                message_id="hybrid-execution-authority",
                sequence=None,
                message_acts=[MessageAct(
                    act_type="request",
                    semantic_kind="durable_work",
                    operation="open",
                    link_type="new_goal",
                    goal_key="weekly_brief",
                    goal="生成本周项目简报",
                    requested_effect="reversible",
                    durability="durable",
                    evidence_message_ids=["hybrid-execution-authority"],
                    confidence=0.96,
                )],
                execution_decision=ModelExecutionDecision(
                    action="execute_agent",
                    request_target="agent",
                    addressing_basis="explicit_assistant_request",
                    kind="durable",
                    context_mode="full_context",
                    reason_codes=["explicit_assistant_request"],
                    reason="用户明确要求助手生成简报",
                    confidence=0.97,
                ),
            )],
        ), {
            "provider": "test",
            "model": "act-model",
            "used_mock": False,
            "latency_ms": 1,
            "usage": {},
        }

    async def fake_task_intent(_payload, **_kwargs):
        return IntentResult(
            execution_decision=ModelExecutionDecision(
                action="skip",
                request_target="human_group",
                addressing_basis="group_human_question",
                kind="none",
                context_mode="full_context",
                reason_codes=["group_human_question"],
                reason="任务模型给出了冲突的非权威判定",
                confidence=0.6,
            )
        ), {
            "provider": "test",
            "model": "task-model",
            "used_mock": False,
            "latency_ms": 1,
            "usage": {},
        }

    monkeypatch.setattr("gmagent.engine.run_message_act_skill", fake_message_act)
    monkeypatch.setattr("gmagent.engine.run_intent_skill", fake_task_intent)
    engine = GMAgentEngine()

    result = asyncio.run(engine.ingest_message({
        "id": "hybrid-execution-authority",
        "groupId": "routing-test",
        "author": "Alice",
        "text": "可以帮我把这个方向整理成周报吗？",
        "timestamp": "2026-07-29T12:00:00+08:00",
    }))

    assert result["model"]["execution_decision_source"] == "message_act"
    assert result["model"]["model_execution_decision"]["action"] == "execute_agent"
    assert result["model"]["task_model_execution_decision"] is None
    assert result["model"]["task_model_execution_decision_present"] is False
    llm_call = result["snapshot"]["llmCalls"][-1]
    assert llm_call["execution_decision_source"] == "message_act"
    assert llm_call["effective_execution_decision"]["action"] == "execute_agent"
    assert llm_call["task_delta_contract"]["schema_version"] == "3.0"
    assert llm_call["task_delta_contract"]["source"] == "v2_shadow_adapter"
    assert llm_call["task_delta_contract"]["legacy_projection_gaps"] == []
    assert [item["stage"] for item in llm_call["postprocessing_trace"]] == [
        "model_output",
        "task_projection_normalized",
        "collaboration_policy_applied",
        "execution_policy_applied",
        "consistency_derived",
    ]
    assert "semantic_normalizations" in llm_call


def test_postprocessing_trace_accepts_legacy_string_override_chain() -> None:
    meta = {
        "decision_override": "new_override",
        "decision_override_chain": ["legacy_override"],
    }

    _trace_intent_stage(meta, "policy", IntentResult())

    assert meta["decision_override_chain"] == [
        "legacy_override",
        {"stage": "policy", "override": "new_override"},
    ]


def test_single_message_structured_failure_degrades_to_full_intent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = {"task": 0}

    async def failing_message_act(_payload, **_kwargs):
        raise StructuredOutputError(
            "provider returned conflicting projections",
            category="schema_validation_error",
            response_meta={"usage": {}},
            output_text="not-json",
        )

    async def safe_task_intent(_payload, **_kwargs):
        calls["task"] += 1
        return IntentResult(), {
            "provider": "test",
            "model": "task-model",
            "used_mock": False,
            "latency_ms": 1,
            "usage": {},
        }

    monkeypatch.setattr("gmagent.engine.run_message_act_skill", failing_message_act)
    monkeypatch.setattr("gmagent.engine.run_intent_skill", safe_task_intent)
    engine = GMAgentEngine()

    result = asyncio.run(engine.ingest_message({
        "id": "structured-fallback",
        "groupId": "routing-test",
        "author": "Alice",
        "text": "帮我看一下这个权限问题",
        "timestamp": "2026-07-29T12:00:00+08:00",
    }))

    assert calls["task"] == 1
    assert "message_act_structured_failure_fallback" in result["routing"]["reasonCodes"]
    act_call = result["model"]["pipeline_calls"]["message_act"]
    assert act_call["status"] == "degraded_to_full_intent"
    assert act_call["semantic_content_preserved"] is True
    assert act_call["used_mock"] is False


def test_combined_pipeline_meta_keeps_each_attempt_provenance() -> None:
    combined = _combine_pipeline_meta(
        {
            "provider": "test",
            "attempt_count": 1,
            "retry_count": 0,
            "provider_call_count": 1,
            "attempts": [{"attempt": 1, "status": "succeeded"}],
            "usage": {},
        },
        {
            "provider": "test",
            "attempt_count": 2,
            "retry_count": 1,
            "provider_call_count": 2,
            "attempts": [
                {"attempt": 1, "status": "failed"},
                {"attempt": 2, "status": "succeeded"},
            ],
            "usage": {},
        },
    )

    assert combined["provider_call_count"] == 3
    assert combined["attempt_count"] == 3
    assert combined["retry_count"] == 1
    assert combined["pipeline_invocation_count"] == 2
    assert [item["pipeline"] for item in combined["attempts"]] == [
        "task_intent",
        "message_act",
        "message_act",
    ]


def test_durable_one_shot_delivery_contract_requires_task_projection() -> None:
    act = MessageAct(
        act_type="request",
        semantic_kind="one_shot_action",
        operation="open",
        link_type="new_goal",
        goal_key="campaign_consolidation",
        goal="汇总渠道和创意结果并回传最终上线清单",
        fact_updates=[
            MessageFact(key="content_scope", value="渠道和创意结果"),
            MessageFact(key="deliverable_format", value="上线清单"),
        ],
        requested_effect="reversible",
        durability="durable",
        required_capabilities=["campaign_coordination"],
        evidence_message_ids=["campaign-final"],
        confidence=0.96,
    )

    assert _message_act_requires_task_projection(act) is True


def test_authorized_immediate_one_shot_also_gets_task_projection() -> None:
    act = MessageAct(
        act_type="request",
        semantic_kind="one_shot_action",
        operation="open",
        link_type="new_goal",
        goal_key="weekly_brief",
        goal="生成一页增长周报",
        requested_effect="read_only",
        durability="immediate",
        required_capabilities=["weekly_metrics_brief"],
        evidence_message_ids=["brief-1"],
        confidence=0.9,
    )
    batch = MessageActBatchResult(
        schema_version="1.0",
        message_results=[MessageActItem(
            message_id="brief-1",
            sequence=1,
            message_acts=[act],
            execution_decision=ModelExecutionDecision(
                action="execute_agent",
                request_target="agent",
                addressing_basis="explicit_assistant_request",
                kind="one_shot",
                context_mode="current_message_only",
                reason_codes=["explicit_request"],
                reason="request authorizes immediate Agent work",
                confidence=0.9,
            ),
        )],
    )

    assert _task_projection_message_ids(batch) == {"brief-1"}


def test_scheduled_operational_action_requires_task_projection() -> None:
    act = MessageAct(
        act_type="request",
        semantic_kind="scheduled_action",
        operation="open",
        link_type="new_goal",
        goal_key="payment_dispute_rate_alert",
        goal="配置支付拒付率异常告警，今天 18 点前上线",
        fact_updates=[
            MessageFact(key="owner", value="SRE-方"),
            MessageFact(key="deadline", value="今天 18 点前"),
        ],
        requested_effect="reversible",
        durability="scheduled",
        evidence_message_ids=["alert-1"],
        confidence=0.9,
    )

    assert _message_act_requires_task_projection(act) is True


def test_durable_reference_with_fact_update_requires_disambiguation_projection() -> None:
    act = MessageAct(
        act_type="question",
        semantic_kind="coordination",
        operation="reference",
        link_type="goal",
        link_id="goal-dashboard",
        goal_key="candidate_dashboard",
        goal="分析漏斗看板",
        fact_updates=[MessageFact(key="segment_addition", value="按地区切片")],
        requested_effect="reversible",
        durability="durable",
        required_capabilities=["data_analysis"],
        evidence_message_ids=["dashboard-clarify"],
        confidence=0.9,
    )

    assert _message_act_requires_task_projection(act) is True


def test_task_update_with_inconsistent_none_operation_still_requires_projection() -> None:
    act = MessageAct(
        act_type="inform",
        semantic_kind="task_update",
        operation="none",
        link_type="none",
        goal_key="duplicate_coupon_incident",
        goal="三位用户反馈优惠券被重复扣除",
        fact_updates=[MessageFact(
            key="incident_scope",
            value="三位用户反馈优惠券被重复扣除",
            task_field="scope",
        )],
        requested_effect="none",
        durability="session",
        evidence_message_ids=["incident-1"],
        confidence=0.9,
    )

    assert _message_act_requires_task_projection(act) is True


def test_typed_task_fields_override_inconsistent_none_semantic_kind() -> None:
    act = MessageAct(
        act_type="inform",
        semantic_kind="none",
        operation="none",
        link_type="goal",
        link_id="goal-campaign",
        goal_key="campaign",
        goal="快闪活动发布",
        fact_updates=[
            MessageFact(
                key="sms_opt_out",
                value="短信需带退订入口",
                task_field="constraints",
            ),
            MessageFact(
                key="legal_review",
                value="海报和短信先过法务审阅",
                task_field="dependency",
            ),
        ],
        requested_effect="reversible",
        durability="durable",
        evidence_message_ids=["legal-1"],
        confidence=0.9,
    )

    assert _message_act_requires_task_projection(act) is True


def test_durable_diagnostic_new_goal_requires_task_projection() -> None:
    act = MessageAct(
        act_type="request",
        semantic_kind="diagnostic_request",
        operation="open",
        link_type="new_goal",
        goal_key="refund_not_arrived",
        goal="调查页面显示退款成功但银行卡未到账的异常",
        requested_effect="read_only",
        durability="durable",
        evidence_message_ids=["refund-1"],
        confidence=0.9,
    )

    assert _message_act_requires_task_projection(act) is True


def test_immediate_informational_query_does_not_require_task_projection() -> None:
    act = MessageAct(
        act_type="question",
        semantic_kind="realtime_query",
        operation="open",
        link_type="new_goal",
        goal_key="weekday_query",
        goal="今天是星期几",
        requested_effect="read_only",
        durability="immediate",
        evidence_message_ids=["weekday-1"],
        confidence=0.9,
    )

    assert _message_act_requires_task_projection(act) is False


def test_session_one_shot_with_typed_deliverable_requires_projection() -> None:
    act = MessageAct(
        act_type="request",
        semantic_kind="one_shot_action",
        operation="open",
        link_type="new_goal",
        goal_key="regional_slice",
        goal="再加一个按地区的切片",
        fact_updates=[MessageFact(
            key="切片维度",
            value="按地区",
            task_field="scope",
        )],
        requested_effect="reversible",
        durability="session",
        evidence_message_ids=["slice-1"],
        confidence=0.8,
    )

    assert _message_act_requires_task_projection(act) is True


def test_multi_track_deictic_update_requires_task_intent_without_message_act() -> None:
    assert _multi_track_deictic_update_requires_task_intent(
        "那个再加一个按地区的切片，可以吗？",
        {"activeTaskCount": 3, "activeGoalCount": 2},
    ) is True
    assert _multi_track_deictic_update_requires_task_intent(
        "那个再加一个按地区的切片，可以吗？",
        {"activeTaskCount": 1, "activeGoalCount": 0},
    ) is False


def test_typed_task_update_exposes_single_active_candidate_to_identity() -> None:
    message = _message("所以改周六？客户已经在问二维码了。")
    context = RoutingContext(active_goal_count=1, active_task_count=1)
    act = MessageAct(
        act_type="question",
        semantic_kind="task_update",
        operation="refine",
        link_type="new_goal",
        goal_key="campaign-followup",
        goal="确认快闪活动改期",
        evidence_message_ids=[message.id],
        confidence=0.9,
    )

    refined = refine_routing_context_from_typed_acts(
        context,
        message,
        [act],
        tasks={},
        candidates=[{
            "id": "candidate-campaign",
            "status": "pending",
        }],
    )

    assert refined.relevant_candidate_ids == ("candidate-campaign",)
    assert "typed_task_update_single_active_work" in (
        refined.relation_reason_codes
    )


def test_typed_task_update_does_not_guess_between_two_active_work_items() -> None:
    message = _message("这个时间再改一下。")
    context = RoutingContext(active_task_count=2)
    act = MessageAct(
        act_type="refine",
        semantic_kind="task_update",
        operation="refine",
        link_type="new_goal",
        goal_key="ambiguous-followup",
        goal="修改时间",
        evidence_message_ids=[message.id],
        confidence=0.9,
    )

    assert refine_routing_context_from_typed_acts(
        context,
        message,
        [act],
        tasks={},
        candidates=[
            {"id": "candidate-a", "status": "pending"},
            {"id": "candidate-b", "status": "pending"},
        ],
    ) == context


def test_ambiguous_followup_with_multiple_active_tasks_uses_hybrid_identity_lane() -> None:
    message = _message(
        "名单我能出，但到底全量会员还是只要本城？还有投诉用户要不要排？"
    )
    prefilter = prefilter_message(message)
    context = RoutingContext(active_task_count=2)

    decision = decide_route(message, prefilter, context)

    assert decision.route == "hybrid"
    assert decision.needs_message_acts is True
    assert decision.needs_task_intent is True
    assert decision.reason_codes == (
        "ambiguous_multi_task_followup_requires_typed_identity",
    )


def test_ambiguous_followup_with_active_goal_and_unrelated_task_uses_hybrid_lane() -> None:
    message = _message(
        "名单我能出，但到底全量会员还是只要本城？还有投诉用户要不要排？"
    )
    prefilter = prefilter_message(message)
    context = build_routing_context(
        message,
        goal_tracks=[{
            "id": "goal-campaign",
            "status": "collecting",
            "goal": "周六快闪活动上线",
            "facts": {},
        }],
        tasks={
            "task-sales-review": {
                "id": "task-sales-review",
                "status": "active",
                "title": "销售复盘改期",
            },
        },
        candidates=[],
        prefilter=prefilter,
    )

    decision = decide_route(message, prefilter, context)

    assert context.relevant_task_ids == ()
    assert decision.route == "hybrid"
    assert decision.reason_codes == (
        "ambiguous_multi_task_followup_requires_typed_identity",
    )


def test_typed_task_update_does_not_override_explicit_independent_work() -> None:
    message = _message("顺手把周五四点销售复盘挪到下周一，人不变。")
    context = RoutingContext(active_task_count=1)
    act = MessageAct(
        act_type="request",
        semantic_kind="task_update",
        operation="refine",
        link_type="new_goal",
        goal_key="wrong-provider-classification",
        goal="销售复盘改期",
        evidence_message_ids=[message.id],
        confidence=0.7,
    )

    assert refine_routing_context_from_typed_acts(
        context,
        message,
        [act],
        tasks={},
        candidates=[{"id": "candidate-campaign", "status": "pending"}],
    ) == context


def test_exact_typed_goal_reference_is_exposed_to_task_identity_prompt() -> None:
    message = _message(
        "海报我重导，明天中午前给。那个宣传词还留吗？"
    )
    context = RoutingContext(active_goal_count=1, active_task_count=0)
    acts = [
        MessageAct(
            act_type="inform",
            semantic_kind="task_update",
            operation="refine",
            link_type="new_goal",
            goal_key="poster-delivery",
            goal="重导活动海报",
            evidence_message_ids=[message.id],
            confidence=0.9,
        ),
        MessageAct(
            act_type="question",
            semantic_kind="none",
            operation="none",
            link_type="goal",
            link_id="goal-campaign",
            goal_key="campaign",
            goal="活动发布",
            evidence_message_ids=[message.id],
            confidence=0.88,
        ),
    ]

    refined = refine_routing_context_from_typed_acts(
        context,
        message,
        acts,
        tasks={},
        candidates=[],
        goal_tracks=[{
            "id": "goal-campaign",
            "status": "collecting",
            "goal": "活动发布",
        }],
    )

    assert refined.relevant_goal_ids == ("goal-campaign",)
    assert "typed_act_exact_goal_reference" in refined.relation_reason_codes


def test_exact_typed_goal_reference_removes_unrelated_lexical_task_context() -> None:
    message = _message("上线前最好有一张清单。")
    context = RoutingContext(
        relevant_task_ids=("task-sales-review",),
        active_goal_count=1,
        active_task_count=1,
    )
    act = MessageAct(
        act_type="refine",
        semantic_kind="task_update",
        operation="refine",
        link_type="goal",
        link_id="goal-campaign",
        goal_key="campaign",
        goal="周六快闪活动上线",
        evidence_message_ids=[message.id],
        confidence=0.95,
    )

    refined = refine_routing_context_from_typed_acts(
        context,
        message,
        [act],
        tasks={
            "task-sales-review": {
                "id": "task-sales-review",
                "status": "active",
            },
        },
        candidates=[],
        goal_tracks=[{
            "id": "goal-campaign",
            "status": "collecting",
            "goal": "周六快闪活动上线",
            "task_refs": [],
        }],
    )

    assert refined.relevant_goal_ids == ("goal-campaign",)
    assert refined.relevant_task_ids == ()


def test_unique_typed_goal_key_exposes_existing_goal_lineage() -> None:
    message = _message("这些都收一下，按周六版本来。")
    context = RoutingContext(active_goal_count=2, active_task_count=1)
    act = MessageAct(
        act_type="request",
        semantic_kind="durable_work",
        operation="refine",
        link_type="new_goal",
        goal_key="campaign-package",
        goal="周六快闪活动上线执行包",
        evidence_message_ids=[message.id],
        confidence=0.9,
    )

    refined = refine_routing_context_from_typed_acts(
        context,
        message,
        [act],
        tasks={},
        candidates=[{"id": "candidate-campaign", "status": "pending"}],
        goal_tracks=[
            {
                "id": "goal-campaign",
                "semantic_key": "campaign-package",
                "status": "ready",
                "task_refs": [{
                    "type": "candidate",
                    "id": "candidate-campaign",
                }],
            },
            {
                "id": "goal-sales",
                "semantic_key": "sales-review",
                "status": "ready",
                "task_refs": [],
            },
        ],
    )

    assert refined.relevant_goal_ids == ("goal-campaign",)
    assert "typed_act_exact_goal_key" in refined.relation_reason_codes
