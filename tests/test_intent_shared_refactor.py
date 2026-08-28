from __future__ import annotations

import subprocess
import sys
from datetime import datetime
from pathlib import Path

from gmagent.intent_shared.context import ContextBudget, build_semantic_payload
from gmagent.intent_shared.deterministic_capabilities import (
    match_deterministic_capability,
)
from gmagent.schema import ChatMessage
from gmagent.intent_shared.prefilter import prefilter_message


def _message(message_id: str, text: str, sequence: int) -> ChatMessage:
    return ChatMessage.model_validate({
        "id": message_id,
        "groupId": "g1",
        "author": "张三",
        "authorType": "human",
        "text": text,
        "timestamp": f"2026-08-19T10:00:0{sequence}+08:00",
        "metadata": {"sequence": sequence},
    })


def test_cost_router_import_does_not_load_legacy_routing_module() -> None:
    completed = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import sys; import gmagent.intent_shared.cost_router; "
                "print('gmagent.routing' in sys.modules)"
            ),
        ],
        cwd=Path(__file__).resolve().parents[1],
        check=True,
        capture_output=True,
        text=True,
    )
    assert completed.stdout.strip() == "False"


def test_v6_pipeline_does_not_load_legacy_prefilter() -> None:
    completed = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import sys; import gmagent.intent_v6.pipeline; "
                "print('gmagent.pre_filter' in sys.modules)"
            ),
        ],
        cwd=Path(__file__).resolve().parents[1],
        check=True,
        capture_output=True,
        text=True,
    )
    assert completed.stdout.strip() == "False"


def test_v6_prefilter_only_hard_skips_provable_noise() -> None:
    assert prefilter_message(_message("m1", "收到", 1)).hard_skip is True
    assert prefilter_message(_message("m2", "……", 2)).hard_skip is True
    ordinary = prefilter_message(_message("m3", "这个怎么处理", 3))
    assert ordinary.hard_skip is False
    assert ordinary.should_analyze is True


def test_deterministic_capability_owns_matching_act_and_reply() -> None:
    result = match_deterministic_capability(
        _message("m1", "今天是星期几？", 1),
        now=datetime(2026, 8, 19, 10, 30),
    )

    assert result is not None
    assert result.capability == "local_weekday"
    assert result.message_act.evidence_message_ids == ["m1"]
    assert result.reply_text == "今天是2026年08月19日，星期三。"


def test_colloquial_weekday_query_keeps_the_same_bounded_capability() -> None:
    result = match_deterministic_capability(
        _message("m2", "今天周几来着，我真的忙懵了。", 2),
        now=datetime(2026, 8, 19, 10, 30),
    )

    assert result is not None
    assert result.capability == "local_weekday"
    assert result.message_act.act_type == "question"


def test_micro_batch_retrieves_per_message_then_builds_fair_union() -> None:
    messages = [
        _message("m1", "支付恢复方案补上回滚步骤", 1),
        _message("m2", "供应商试点补齐安全边界", 2),
        _message("m3", "峰会洞察报告增加引用链接", 3),
    ]
    tasks = {
        "payment": {
            "id": "payment", "title": "支付恢复方案", "status": "active",
        },
        "vendor": {
            "id": "vendor", "title": "供应商试点评估", "status": "active",
        },
        "summit": {
            "id": "summit", "title": "峰会洞察报告", "status": "active",
        },
        "unrelated": {
            "id": "unrelated", "title": "办公室采购", "status": "active",
        },
    }

    payload = build_semantic_payload(
        messages=messages,
        recent_messages=[],
        tasks=tasks,
        candidates=[],
        goals=[],
        group_members=[],
        budget=ContextBudget(max_work_items=1, max_batch_work_items=3),
    )

    assert {item["id"] for item in payload["work_items"]} == {
        "payment", "vendor", "summit",
    }
    refs = {
        item["message_id"]: item["candidate_work_refs"]
        for item in payload["messages"]
    }
    assert refs == {
        "m1": ["task:payment"],
        "m2": ["task:vendor"],
        "m3": ["task:summit"],
    }


def test_same_work_candidate_and_task_use_one_active_projection() -> None:
    payload = build_semantic_payload(
        messages=[_message("m1", "继续价格调研", 1)],
        recent_messages=[],
        tasks={
            "task-1": {
                "id": "task-1", "work_intent_id": "work-1",
                "title": "价格调研", "status": "active",
            },
        },
        candidates=[{
            "id": "candidate-1", "work_intent_id": "work-1",
            "title": "价格调研", "status": "merged",
        }],
        goals=[],
        group_members=[],
    )

    assert [(item["type"], item["id"]) for item in payload["work_items"]] == [
        ("task", "task-1"),
    ]


def test_active_work_index_keeps_identity_beyond_detailed_top_k() -> None:
    payload = build_semantic_payload(
        messages=[_message("m9", "另起一个发布复盘", 9)],
        recent_messages=[],
        tasks={
            f"task-{index}": {
                "id": f"task-{index}", "title": f"历史工作{index}",
                "status": "active", "revision": index,
            }
            for index in range(1, 5)
        },
        candidates=[], goals=[], group_members=[],
        budget=ContextBudget(max_work_items=1),
    )

    assert len(payload["work_items"]) == 1
    assert {item["id"] for item in payload["active_work_index"]} == {
        "task-1", "task-2", "task-3", "task-4",
    }
    assert payload["messages"][0]["matched_work_refs"] == []


def test_first_formation_gets_bounded_origin_and_bridge_history() -> None:
    history = [
        _message(f"h{index}", f"第{index}段群聊", index)
        for index in range(1, 11)
    ]
    payload = build_semantic_payload(
        messages=[_message("m11", "那就收成一份，今天给我", 11)],
        recent_messages=history,
        tasks={}, candidates=[], goals=[], group_members=[],
        budget=ContextBudget(
            max_recent_messages=3,
            max_formation_messages=4,
        ),
    )

    assert [item["id"] for item in payload["recent_messages"]] == [
        "h8", "h9", "h10",
    ]
    assert [item["id"] for item in payload["formation_history"]] == [
        "h1", "h5", "h6", "h7",
    ]


def test_work_fact_budget_is_balanced_across_critical_fields() -> None:
    payload = build_semantic_payload(
        messages=[_message("m1", "继续发布计划", 1)],
        recent_messages=[],
        tasks={"release": {
            "id": "release", "title": "发布计划", "status": "active",
            "scope": [f"范围{index}" for index in range(8)],
            "constraints": ["先灰度"],
            "dependencies": ["等待安全审批"],
            "risks": ["可能回滚"],
            "acceptance_criteria": ["错误率低于阈值"],
        }},
        candidates=[], goals=[], group_members=[],
        budget=ContextBudget(max_fact_items=7),
    )

    fields = {item["field"] for item in payload["work_items"][0]["facts"]}
    assert {"constraints", "dependency", "risk", "acceptance_criteria"} <= fields


def test_retrieved_work_keeps_bounded_user_execution_topology() -> None:
    payload = build_semantic_payload(
        messages=[_message("m1", "第三阶段继续交给测试助手", 1)],
        recent_messages=[],
        tasks={"project": {
            "id": "project", "title": "多阶段项目", "status": "active",
            "user_execution_plan": {
                "mode": "user_defined", "preserve_topology": True,
                "subtasks": [
                    {
                        "id": "phase1", "label": "需求",
                        "objective": "梳理范围", "deliverable": "需求清单",
                        "assigned_agent": "需求助手", "deps": [],
                    },
                    {"id": "phase2", "label": "设计", "assigned_agent": "架构助手", "deps": ["phase1"]},
                ],
            },
        }},
        candidates=[], goals=[], group_members=[],
    )

    plan = payload["work_items"][0]["user_execution_plan"]
    assert [item["id"] for item in plan["subtasks"]] == ["phase1", "phase2"]
    assert plan["subtasks"][1]["deps"] == ["phase1"]
    assert plan["subtasks"][0]["objective"] == "梳理范围"
    assert plan["subtasks"][0]["deliverable"] == "需求清单"


def test_retrieved_candidate_prefers_canonical_delta_projection_over_creation_event() -> None:
    payload = build_semantic_payload(
        messages=[_message("m3", "继续收口", 3)], recent_messages=[], tasks={},
        candidates=[{
            "id": "candidate-1", "title": "客户通知", "status": "pending",
            "execution_owner": "客服-周", "participants": ["数据-何"],
            "constraints": ["不得承诺赔偿"],
            "dependencies": ["等待影响名单"],
            "event": {"task_description": {"title": "旧标题"}},
        }],
        goals=[], group_members=[],
    )

    work = payload["work_items"][0]
    facts = {item["field"]: item["value"] for item in work["facts"]}
    assert work["title"] == "客户通知"
    assert facts["title"] == "客户通知"
    assert facts["constraints"] == "不得承诺赔偿"
    assert facts["dependency"] == "等待影响名单"
    assert work["roles"] == {
        "execution_owner": "客服-周", "participants": ["数据-何"],
    }


def test_context_exposes_only_recent_ephemeral_agent_executions() -> None:
    payload = build_semantic_payload(
        messages=[_message("m3", "继续前面的比较", 3)],
        recent_messages=[_message("m1", "请助手比较两个方案", 1)],
        tasks={}, candidates=[], goals=[], group_members=[],
        agent_tasks=[
            {
                "message_id": "m1", "status": "ready_to_dispatch",
                "execution_kind": "one_shot", "persistence": "ephemeral",
                "formal_task_required": False, "target_agent": "方案助手",
                "title": "比较两个方案",
            },
            {
                "message_id": "m2", "status": "ready_to_dispatch",
                "execution_kind": "durable", "persistence": "durable",
                "formal_task_required": True, "title": "持久工作",
            },
        ],
    )

    assert payload["session_agent_executions"] == [{
        "message_id": "m1", "status": "ready_to_dispatch",
        "target_agent": "方案助手", "title": "比较两个方案",
    }]

    agent_tasks = [{
        "message_id": "m1", "status": "ready_to_dispatch",
        "execution_kind": "one_shot", "persistence": "ephemeral",
        "formal_task_required": False, "title": "比较两个方案",
    }]
    with_work = build_semantic_payload(
        messages=[_message("m3", "继续正式项目", 3)],
        recent_messages=[_message("m1", "请助手比较两个方案", 1)],
        tasks={"t1": {"id": "t1", "title": "正式项目", "status": "active"}},
        candidates=[], goals=[], group_members=[], agent_tasks=agent_tasks,
    )
    assert with_work["session_agent_executions"] == []


def test_context_and_retrieval_responsibilities_remain_bounded() -> None:
    root = Path(__file__).resolve().parents[1]
    limits = {
        "context.py": 160,
        "context_messages.py": 110,
        "directory_projection.py": 110,
        "work_retrieval.py": 160,
        "work_ranking.py": 170,
        "work_projection.py": 130,
        "work_fact_view.py": 120,
        "session_execution_context.py": 45,
    }
    directory = root / "gmagent" / "intent_shared"
    oversized = {
        name: len((directory / name).read_text(encoding="utf-8").splitlines())
        for name, limit in limits.items()
        if len((directory / name).read_text(encoding="utf-8").splitlines()) > limit
    }
    assert oversized == {}
