from __future__ import annotations

import asyncio

import pytest

from gmagent.engine import GMAgentEngine, _message_act_requires_task_projection
from gmagent.integration_schema import IMMessageEvent
from gmagent.message_act_skill import MessageActBatchResult, MessageActItem
from gmagent.openai_compatible_chat import StructuredOutputError
from gmagent.pre_filter import prefilter_message
from gmagent.routing import build_routing_context, decide_route
from gmagent.schema import ChatMessage, IntentResult, MessageAct, MessageFact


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
            "task_intent",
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
    ) == "task_intent"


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

    assert result["model"]["message_act_message_ids"] == []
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

    assert calls["task"] == 1
    assert result["routing"]["route"] == "hybrid"
    assert "durable_message_act_escalation" in result["routing"]["reasonCodes"]
    assert result["model"]["routing_escalated"] is True
    assert result["model"]["task_projection_guard"]["missing"] is True
    interactions = result["merge_result"]["actionPlan"]["interaction_commands"]
    assert interactions[0]["interaction_type"] == "task_projection_pending"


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
