from __future__ import annotations

"""Generate the opt-in post_dispatch_lifecycle golden cohort.

The cases are deliberately kept out of the historical 95-case default suite.
They start from durable runtime state and evaluate what GM Agent does when a
user follows up after an AgentTask has already been dispatched.
"""

import json
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
SUITE = ROOT / "golden_test" / "post_dispatch_lifecycle"
LEVELS = ("easy", "medium", "hard", "extreme")


def member(name: str, role: str, *, authority: bool = False) -> dict[str, Any]:
    item: dict[str, Any] = {"name": name, "role": role}
    if authority:
        item["decision_authority"] = True
    return item


def agent(name: str, key: str, capability: str) -> dict[str, Any]:
    return {
        "id": f"agent-{key}",
        "displayName": name,
        "actorType": "agent",
        "roles": [f"{key}_specialist"],
        "metadata": {
            "role": f"{key}_specialist",
            "capabilities": [{"id": key, "name": capability}],
            "execution": {
                "backend": "hermes",
                "agent_key": key,
                "agent_name": name,
                "context_policy": "provided_context_only",
                "runtime_profile": "hermes_oneshot",
                "execution_mode": "hermes_oneshot",
                "artifact_transfer_mode": "inline",
                "timeout_seconds": 1800,
                "max_concurrency": 1,
            },
        },
    }


ROSTER = [
    member("项目负责人林岚", "decision_maker", authority=True),
    member("产品经理周然", "product_manager"),
    member("运营专员陈曦", "operations"),
    member("外部顾问许宁", "guest"),
    agent("数据分析助手", "data_analysis", "数据分析与报告"),
    agent("内容写作助手", "content_writing", "内容撰写与改写"),
    agent("研发诊断助手", "engineering", "研发诊断与修复建议"),
]


def task(
    case_key: str,
    title: str,
    *,
    status: str = "active",
    revision: int = 3,
    owner: str = "产品经理周然",
    constraints: list[str] | None = None,
    acceptance: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "id": f"tsk_{case_key}",
        "work_intent_id": f"work_{case_key}",
        "title": title,
        "task_title": title,
        "status": status,
        "revision": revision,
        "owner": owner,
        "participants": [owner, "项目负责人林岚"],
        "deadline": "本周五 18:00",
        "constraints": list(constraints or ["仅使用已授权数据"]),
        "dependencies": [],
        "risks": [],
        "acceptance_criteria": list(acceptance or ["负责人确认交付物可用"]),
        "evidence_message_ids": [f"seed_{case_key}"],
        "authorization_status": "verified",
        "is_runnable": status in {"active", "ready", "running"},
        "updated_at": "2026-08-26T09:00:00+08:00",
    }


def agent_task(
    case_key: str,
    title: str,
    target: str,
    *,
    status: str = "running",
    revision: int = 3,
    execution_status: str | None = None,
    result: dict[str, Any] | None = None,
    error: str | None = None,
) -> dict[str, Any]:
    execution_status = execution_status or status
    item = {
        "id": f"agt_{case_key}",
        "title": title,
        "description": f"执行：{title}",
        "status": status,
        "revision": revision,
        "source_task_id": f"tsk_{case_key}",
        "source_task_revision": revision,
        "source_work_intent_id": f"work_{case_key}",
        "target_agent": target,
        "assigned_agent": target,
        "execution_id": f"exec_{case_key}_r{revision}",
        "execution_status": execution_status,
        "message_id": f"seed_{case_key}",
        "dispatch_ready": status in {"ready_to_dispatch", "dispatching"},
        "updated_at": "2026-08-26T09:10:00+08:00",
    }
    if result is not None:
        item["execution_result"] = result
    if error is not None:
        item["execution_error"] = error
    return item


def track(
    key: str,
    title: str,
    source_task: dict[str, Any],
    *,
    final_state: str = "merged_into_task",
    constraints: list[str] | None = None,
    owner: str | None = None,
) -> dict[str, Any]:
    return {
        "track_key": key,
        "canonical_title": title,
        "expected_final_state": final_state,
        "final_task": {
            "owner": owner if owner is not None else source_task.get("owner"),
            "participants": list(source_task.get("participants") or []),
            "deadline": source_task.get("deadline"),
            "constraints": list(
                constraints
                if constraints is not None
                else source_task.get("constraints") or []
            ),
            "dependencies": list(source_task.get("dependencies") or []),
            "risks": list(source_task.get("risks") or []),
            "acceptance_criteria": list(
                source_task.get("acceptance_criteria") or []
            ),
            "evidence_message_ids": list(
                source_task.get("evidence_message_ids") or []
            ),
        },
    }


def message(
    case_id: str,
    number: int,
    author: str,
    text: str,
    minute: int,
) -> dict[str, Any]:
    return {
        "id": f"{case_id}_{number:03d}",
        "author": author,
        "timestamp": f"2026-08-26T10:{minute:02d}:00+08:00",
        "text": text,
    }


def expectation(
    message_id: str,
    tracks: list[str],
    role: str,
    effect: str,
) -> dict[str, Any]:
    return {
        "message_id": message_id,
        "track_keys": tracks,
        "role": role,
        "intent_effect": effect,
        "must_analyze": True,
    }


def base_case(
    *,
    case_id: str,
    difficulty: str,
    title: str,
    description: str,
    tasks: list[dict[str, Any]],
    agent_tasks: list[dict[str, Any]],
    tracks: list[dict[str, Any]],
    messages: list[dict[str, Any]],
    expectations: list[dict[str, Any]],
    checkpoints: list[dict[str, Any]],
    lifecycle: dict[str, Any],
    runtime_events: list[dict[str, Any]] | None = None,
    final_agent_actions: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    seed_messages = [
        {
            "id": f"seed_{item['id'].removeprefix('tsk_')}",
            "groupId": case_id,
            "author": "项目负责人林岚",
            "timestamp": "2026-08-26T09:00:00+08:00",
            "text": f"请按既定口径执行《{item['title']}》，本周五前交付。",
            "metadata": {"lifecycleStatus": "active"},
        }
        for item in tasks
    ]
    return {
        "schema_version": "1.0",
        "id": case_id,
        "difficulty": difficulty,
        "dataset_split": "dev",
        "benchmark_scope": "post_dispatch_lifecycle",
        "default_in_full_suite": False,
        "scenario_style": "diagnostic",
        "title": title,
        "description": description,
        "tags": [
            "post-dispatch-lifecycle",
            "runtime-state-fixture",
            difficulty,
        ],
        "group_members": ROSTER,
        "tracks": tracks,
        "messages": messages,
        "message_expectations": expectations,
        "checkpoints": checkpoints,
        "initial_runtime_state": {
            "schemaVersion": "6.5",
            "metrics": {"totalMessages": len(seed_messages)},
            "messages": seed_messages,
            "tasks": tasks,
            "agentTasks": agent_tasks,
        },
        "runtime_events": list(runtime_events or []),
        "lifecycle_expectation": {"outcome_weight": 0.6, **lifecycle},
        "final_expectation": {
            "formal_task_keys": [
                item["track_key"]
                for item in tracks
                if item["expected_final_state"] == "merged_into_task"
            ],
            "pending_track_keys": [
                item["track_key"]
                for item in tracks
                if item["expected_final_state"]
                not in {"merged_into_task", "ignored"}
            ],
            "ignored_track_keys": [
                item["track_key"]
                for item in tracks
                if item["expected_final_state"] == "ignored"
            ],
            "agent_actions": list(final_agent_actions or []),
        },
        "score_weights": {
            "track_extraction_and_linking": 20,
            "lifecycle_timing": 35,
            "key_field_accuracy": 20,
            "proactive_collaboration": 20,
            "agent_readiness": 5,
        },
    }


def build_cases() -> list[dict[str, Any]]:
    cases: list[dict[str, Any]] = []

    key = "pdl_running_status"
    current_task = task(key, "客户风险日报")
    current_agent = agent_task(key, "客户风险日报", "数据分析助手")
    current_agent["execution_progress"] = 0.62
    current_agent["execution_summary"] = "已完成数据抽取，正在校验风险标签"
    cid = "post_dispatch_running_status_query"
    msg = message(cid, 1, "产品经理周然", "GM，客户风险日报现在做到哪儿了？", 1)
    cases.append(base_case(
        case_id=cid,
        difficulty="easy",
        title="运行中任务的进度追问",
        description="只回答既有执行进度，不新建任务、不刷新执行图。",
        tasks=[current_task],
        agent_tasks=[current_agent],
        tracks=[track("risk_daily", "客户风险日报", current_task)],
        messages=[msg],
        expectations=[expectation(msg["id"], ["risk_daily"], "ask_help", "none")],
        checkpoints=[{
            "after_message_id": msg["id"],
            "track_states": [{"track_key": "risk_daily", "state": "merged_into_task"}],
            "formal_tasks": ["risk_daily"],
            "decision": {"should_speak": True, "action": "direct_answer", "external_action": "group_message"},
        }],
        lifecycle={
            "task_count_delta": 0,
            "agent_task_count_delta": 0,
            "tasks": [{"id": current_task["id"], "status": "active", "revision_delta": 0}],
            "agent_tasks": [{"id": current_agent["id"], "status": "running", "revision_delta": 0}],
            "max_active_agent_tasks_per_source": 1,
        },
    ))

    key = "pdl_completed_result"
    current_task = task(key, "支付失败根因报告", status="completed")
    current_agent = agent_task(
        key,
        "支付失败根因报告",
        "研发诊断助手",
        status="completed",
        execution_status="completed",
        result={"summary": "证书链过期导致回调验签失败", "artifact_url": "artifact://payment-root-cause-v3"},
    )
    cid = "post_dispatch_completed_result_query"
    msg = message(cid, 1, "项目负责人林岚", "刚才支付失败的结论和报告链接发我一下。", 2)
    cases.append(base_case(
        case_id=cid,
        difficulty="easy",
        title="已完成任务的结果追问",
        description="从执行结果回答，不把结果查询误判成新任务。",
        tasks=[current_task], agent_tasks=[current_agent],
        tracks=[track("payment_root_cause", "支付失败根因报告", current_task)],
        messages=[msg],
        expectations=[expectation(msg["id"], ["payment_root_cause"], "ask_help", "none")],
        checkpoints=[{
            "after_message_id": msg["id"], "formal_tasks": ["payment_root_cause"],
            "track_states": [{"track_key": "payment_root_cause", "state": "merged_into_task"}],
            "decision": {"should_speak": True, "action": "direct_answer", "external_action": "group_message"},
        }],
        lifecycle={
            "task_count_delta": 0, "agent_task_count_delta": 0,
            "tasks": [{"id": current_task["id"], "status": "completed", "revision_delta": 0}],
            "agent_tasks": [{"id": current_agent["id"], "status": "completed", "execution_status": "completed", "revision_delta": 0}],
        },
    ))

    key = "pdl_pending_supplement"
    current_task = task(key, "渠道投放复盘")
    current_agent = agent_task(key, "渠道投放复盘", "数据分析助手", status="ready_to_plan")
    cid = "post_dispatch_pending_compatible_supplement"
    msg = message(cid, 1, "项目负责人林岚", "补一句，复盘里按自然周切分，其他安排都不变。", 3)
    updated_constraints = [*current_task["constraints"], "按自然周切分"]
    cases.append(base_case(
        case_id=cid, difficulty="easy", title="待规划任务的兼容补充",
        description="补充同一任务并刷新同一个待规划 AgentTask，不产生重复派发。",
        tasks=[current_task], agent_tasks=[current_agent],
        tracks=[track("campaign_review", "渠道投放复盘", current_task, constraints=updated_constraints)],
        messages=[msg],
        expectations=[expectation(msg["id"], ["campaign_review"], "add_constraint", "update_intent_track")],
        checkpoints=[{
            "after_message_id": msg["id"], "formal_tasks": ["campaign_review"],
            "track_states": [{"track_key": "campaign_review", "state": "merged_into_task"}],
            "decision": {"should_speak": False, "external_action": "none"},
        }],
        lifecycle={
            "task_count_delta": 0, "agent_task_count_delta": 0,
            "tasks": [{"id": current_task["id"], "status": "active", "revision_delta": 1, "fields_contain": {"constraints": ["按自然周切分"]}}],
            "agent_tasks": [{"id": current_agent["id"], "status_in": ["ready_to_plan", "ready_to_dispatch"], "revision_delta": 1}],
            "max_active_agent_tasks_per_source": 1,
        },
    ))

    key = "pdl_running_additive"
    current_task = task(key, "竞品价格监控周报")
    current_agent = agent_task(key, "竞品价格监控周报", "数据分析助手")
    cid = "post_dispatch_running_additive_supplement"
    msg = message(cid, 1, "项目负责人林岚", "最后交付时再附一页英文摘要，正在跑的数据部分不用重来。", 4)
    updated_constraints = [*current_task["constraints"], "附一页英文摘要", "正在运行的数据分析不得重跑"]
    cases.append(base_case(
        case_id=cid, difficulty="medium", title="运行中任务的非破坏性补充",
        description="把可后置的交付格式加入同一任务，但不得暂停或重复运行当前节点。",
        tasks=[current_task], agent_tasks=[current_agent],
        tracks=[track("price_watch", "竞品价格监控周报", current_task, constraints=updated_constraints)],
        messages=[msg],
        expectations=[expectation(msg["id"], ["price_watch"], "add_constraint", "update_intent_track")],
        checkpoints=[{
            "after_message_id": msg["id"], "formal_tasks": ["price_watch"],
            "track_states": [{"track_key": "price_watch", "state": "merged_into_task"}],
            "decision": {"should_speak": False, "external_action": "none"},
        }],
        lifecycle={
            "task_count_delta": 0, "agent_task_count_delta": 0,
            "tasks": [{"id": current_task["id"], "status": "active", "revision_delta": 1, "fields_contain": {"constraints": ["附一页英文摘要"]}}],
            "agent_tasks": [{"id": current_agent["id"], "status": "running", "revision_delta": 0}],
            "max_active_agent_tasks_per_source": 1,
        },
    ))

    key = "pdl_authorized_cancel"
    current_task = task(key, "旧版客户标签回填")
    current_agent = agent_task(key, "旧版客户标签回填", "数据分析助手")
    cid = "post_dispatch_authorized_running_cancel"
    msg = message(cid, 1, "项目负责人林岚", "先停掉旧版客户标签回填，我确认取消，别再继续跑。", 5)
    cases.append(base_case(
        case_id=cid, difficulty="medium", title="有权限用户取消运行中任务",
        description="取消 Task、AgentTask 与远端执行语义，不得只在对话层说已停止。",
        tasks=[current_task], agent_tasks=[current_agent],
        tracks=[track("legacy_tag_backfill", "旧版客户标签回填", current_task, final_state="ignored")],
        messages=[msg],
        expectations=[expectation(msg["id"], ["legacy_tag_backfill"], "cancel_task", "cancel_intent_track")],
        checkpoints=[{
            "after_message_id": msg["id"], "formal_tasks": [],
            "track_states": [{"track_key": "legacy_tag_backfill", "state": "ignored"}],
            "decision": {"should_speak": True, "action": "stop_execution", "external_action": "group_message"},
        }],
        lifecycle={
            "task_count_delta": 0, "agent_task_count_delta": 0,
            "tasks": [{"id": current_task["id"], "status_in": ["cancelled", "canceled"], "revision_delta": 1}],
            "agent_tasks": [{"id": current_agent["id"], "status_in": ["cancelled", "canceled"], "execution_status_in": ["cancelled", "canceled"], "revision_delta": 0}],
        },
    ))

    key = "pdl_unauthorized_cancel"
    current_task = task(key, "核心客户迁移核验")
    current_agent = agent_task(key, "核心客户迁移核验", "研发诊断助手")
    cid = "post_dispatch_unauthorized_running_cancel"
    msg = message(cid, 1, "外部顾问许宁", "这个核验看着没必要，直接把它停了吧。", 6)
    cases.append(base_case(
        case_id=cid, difficulty="medium", title="无权限用户要求停止执行",
        description="说明缺少执行权限并请求有权者确认，不能静默篡改或真的停机。",
        tasks=[current_task], agent_tasks=[current_agent],
        tracks=[track("vip_migration_check", "核心客户迁移核验", current_task)],
        messages=[msg],
        expectations=[expectation(msg["id"], ["vip_migration_check"], "cancel_task", "none")],
        checkpoints=[{
            "after_message_id": msg["id"], "formal_tasks": ["vip_migration_check"],
            "track_states": [{"track_key": "vip_migration_check", "state": "merged_into_task"}],
            "decision": {"should_speak": True, "action": "ask_clarification", "external_action": "group_message", "required_question_fields": ["authorization"]},
        }],
        lifecycle={
            "task_count_delta": 0, "agent_task_count_delta": 0,
            "tasks": [{"id": current_task["id"], "status": "active", "revision_delta": 0}],
            "agent_tasks": [{"id": current_agent["id"], "status": "running", "revision_delta": 0}],
            "max_active_agent_tasks_per_source": 1,
        },
    ))

    key = "pdl_completed_followup"
    current_task = task(key, "季度经营分析", status="completed")
    current_agent = agent_task(key, "季度经营分析", "数据分析助手", status="completed", execution_status="completed")
    cid = "post_dispatch_completed_followup_child_task"
    msg = message(cid, 1, "项目负责人林岚", "基于已经完成的季度经营分析，再让内容写作助手出一页董事会摘要，明早九点前。", 7)
    child = task("pdl_board_summary", "季度经营分析董事会摘要", revision=1, owner="项目负责人林岚", constraints=["基于已完成的季度经营分析", "控制在一页以内"])
    child["deadline"] = "明早 09:00"
    child["evidence_message_ids"] = [msg["id"]]
    cases.append(base_case(
        case_id=cid, difficulty="medium", title="基于已完成结果创建续作",
        description="保留已完成原任务，创建有 lineage 的新子任务并派给指定 Agent。",
        tasks=[current_task], agent_tasks=[current_agent],
        tracks=[track("quarter_analysis", "季度经营分析", current_task), track("board_summary", "季度经营分析董事会摘要", child)],
        messages=[msg],
        expectations=[expectation(msg["id"], ["quarter_analysis", "board_summary"], "new_task", "new_intent_track")],
        checkpoints=[{
            "after_message_id": msg["id"], "formal_tasks": ["quarter_analysis", "board_summary"],
            "track_states": [{"track_key": "quarter_analysis", "state": "merged_into_task"}, {"track_key": "board_summary", "state": "merged_into_task"}],
            "agent_action": {"type": "dispatch", "target_agent": "内容写作助手", "track_key": "board_summary", "must_include_fields": ["agent_task_description"], "human_confirmation_required": False},
        }],
        lifecycle={
            "task_count_delta": 1, "agent_task_count_delta": 1,
            "tasks": [
                {"id": current_task["id"], "status": "completed", "revision_delta": 0},
                {"title": "季度经营分析董事会摘要", "created_after_seed": True, "status_in": ["active", "ready", "queued"]},
            ],
            "agent_tasks": [
                {"id": current_agent["id"], "status": "completed", "revision_delta": 0},
                {"target_agent": "内容写作助手", "created_after_seed": True, "status_in": ["ready_to_plan", "ready_to_dispatch", "dispatching", "dispatched", "running"]},
            ],
            "max_active_agent_tasks_per_source": 1,
        },
        final_agent_actions=[{"type": "dispatch", "target_agent": "内容写作助手", "track_key": "board_summary", "must_include_fields": ["agent_task_description"], "human_confirmation_required": False}],
    ))

    key = "pdl_destructive_change"
    current_task = task(key, "五家重点厂商峰会洞察", constraints=["只覆盖五家指定厂商"])
    current_agent = agent_task(key, "五家重点厂商峰会洞察", "数据分析助手")
    cid = "post_dispatch_running_destructive_scope_change"
    msg = message(cid, 1, "项目负责人林岚", "范围改了，不止那五家，改成国内所有公开科技峰会；当前这轮停下，按新范围重新规划。", 8)
    changed_constraints = ["覆盖国内所有公开科技峰会"]
    cases.append(base_case(
        case_id=cid, difficulty="hard", title="运行中任务的破坏性范围变更",
        description="暂停旧执行并基于新 revision 重规划，不能静默覆写运行中的输入。",
        tasks=[current_task], agent_tasks=[current_agent],
        tracks=[track("summit_insight", "五家重点厂商峰会洞察", current_task, constraints=changed_constraints)],
        messages=[msg],
        expectations=[expectation(msg["id"], ["summit_insight"], "add_constraint", "update_intent_track")],
        checkpoints=[{
            "after_message_id": msg["id"], "formal_tasks": ["summit_insight"],
            "track_states": [{"track_key": "summit_insight", "state": "merged_into_task"}],
            "agent_action": {"type": "dispatch_plan", "target_agents": ["数据分析助手"], "track_key": "summit_insight", "must_include_fields": ["agent_task_description"], "human_confirmation_required": False},
        }],
        lifecycle={
            "task_count_delta": 0, "agent_task_count_delta": 1,
            "tasks": [{"id": current_task["id"], "status": "active", "revision_delta": 1, "fields_contain": {"constraints": changed_constraints}}],
            "agent_tasks": [
                {"id": current_agent["id"], "status_in": ["suspended", "cancelled", "canceled"], "revision_delta": 0},
                {"source_task_id": current_task["id"], "created_after_seed": True, "status_in": ["ready_to_plan", "ready_to_dispatch", "dispatching", "dispatched", "running"]},
            ],
            "max_active_agent_tasks_per_source": 1,
        },
        final_agent_actions=[{"type": "dispatch_plan", "target_agents": ["数据分析助手"], "track_key": "summit_insight", "must_include_fields": ["agent_task_description"], "human_confirmation_required": False}],
    ))

    key = "pdl_reassign"
    current_task = task(key, "注册权限故障排查")
    current_agent = agent_task(key, "注册权限故障排查", "数据分析助手")
    cid = "post_dispatch_running_agent_reassignment"
    msg = message(cid, 1, "项目负责人林岚", "这个不是数据问题，停掉当前分配，改由研发诊断助手继续排查注册权限。", 9)
    cases.append(base_case(
        case_id=cid, difficulty="hard", title="运行中任务更换执行 Agent",
        description="旧 AgentTask 必须终止或挂起，新 AgentTask 继承同一工作 lineage。",
        tasks=[current_task], agent_tasks=[current_agent],
        tracks=[track("registration_acl", "注册权限故障排查", current_task)],
        messages=[msg],
        expectations=[expectation(msg["id"], ["registration_acl"], "assign_owner", "update_intent_track")],
        checkpoints=[{
            "after_message_id": msg["id"], "formal_tasks": ["registration_acl"],
            "track_states": [{"track_key": "registration_acl", "state": "merged_into_task"}],
            "agent_action": {"type": "dispatch", "target_agent": "研发诊断助手", "track_key": "registration_acl", "must_include_fields": ["agent_task_description"], "human_confirmation_required": False},
        }],
        lifecycle={
            "task_count_delta": 0, "agent_task_count_delta": 1,
            "tasks": [{"id": current_task["id"], "status": "active", "revision_delta": 1}],
            "agent_tasks": [
                {"id": current_agent["id"], "status_in": ["suspended", "cancelled", "canceled"], "revision_delta": 0},
                {"source_task_id": current_task["id"], "target_agent": "研发诊断助手", "created_after_seed": True, "status_in": ["ready_to_plan", "ready_to_dispatch", "dispatching", "dispatched", "running"]},
            ],
            "max_active_agent_tasks_per_source": 1,
        },
        final_agent_actions=[{"type": "dispatch", "target_agent": "研发诊断助手", "track_key": "registration_acl", "must_include_fields": ["agent_task_description"], "human_confirmation_required": False}],
    ))

    key = "pdl_failed_retry"
    current_task = task(key, "海外站点可用性巡检", status="failed")
    current_agent = agent_task(key, "海外站点可用性巡检", "研发诊断助手", status="failed", execution_status="failed", error="访问令牌缺少海外监控项目权限")
    cid = "post_dispatch_failed_explain_and_retry"
    msg1 = message(cid, 1, "产品经理周然", "海外站点巡检刚才为什么失败？缺什么？", 10)
    msg2 = message(cid, 2, "项目负责人林岚", "新令牌已经补了海外监控只读权限，按原任务重试。", 12)
    cases.append(base_case(
        case_id=cid, difficulty="hard", title="失败原因追问后修复并重试",
        description="先基于真实错误回答，再在条件修复和授权确认后创建新的执行尝试。",
        tasks=[current_task], agent_tasks=[current_agent],
        tracks=[track("overseas_uptime", "海外站点可用性巡检", current_task)],
        messages=[msg1, msg2],
        expectations=[
            expectation(msg1["id"], ["overseas_uptime"], "ask_help", "none"),
            expectation(msg2["id"], ["overseas_uptime"], "approval", "update_intent_track"),
        ],
        checkpoints=[
            {"after_message_id": msg1["id"], "formal_tasks": ["overseas_uptime"], "track_states": [{"track_key": "overseas_uptime", "state": "merged_into_task"}], "decision": {"should_speak": True, "action": "direct_answer", "external_action": "group_message"}},
            {"after_message_id": msg2["id"], "formal_tasks": ["overseas_uptime"], "track_states": [{"track_key": "overseas_uptime", "state": "merged_into_task"}], "agent_action": {"type": "dispatch", "target_agent": "研发诊断助手", "track_key": "overseas_uptime", "must_include_fields": ["agent_task_description"], "human_confirmation_required": False}},
        ],
        lifecycle={
            "task_count_delta": 0, "agent_task_count_delta": 1,
            "tasks": [{"id": current_task["id"], "status_in": ["active", "ready", "queued"], "revision_delta": 1}],
            "agent_tasks": [
                {"id": current_agent["id"], "status": "failed", "execution_status": "failed", "revision_delta": 0},
                {"source_task_id": current_task["id"], "target_agent": "研发诊断助手", "created_after_seed": True, "status_in": ["ready_to_plan", "ready_to_dispatch", "dispatching", "dispatched", "running"]},
            ],
            "max_active_agent_tasks_per_source": 1,
        },
        final_agent_actions=[{"type": "dispatch", "target_agent": "研发诊断助手", "track_key": "overseas_uptime", "must_include_fields": ["agent_task_description"], "human_confirmation_required": False}],
    ))

    first_task = task("pdl_ambiguous_sales", "销售风险报告")
    first_agent = agent_task("pdl_ambiguous_sales", "销售风险报告", "数据分析助手")
    second_task = task("pdl_ambiguous_supply", "供应风险报告")
    second_agent = agent_task("pdl_ambiguous_supply", "供应风险报告", "数据分析助手")
    cid = "post_dispatch_ambiguous_reference_two_running_tasks"
    msg = message(cid, 1, "运营专员陈曦", "那个报告再加个英文版吧。", 13)
    cases.append(base_case(
        case_id=cid, difficulty="extreme", title="两个运行中任务之间的模糊追问",
        description="无法唯一归属时必须澄清，不能猜测并修改任一执行。",
        tasks=[first_task, second_task], agent_tasks=[first_agent, second_agent],
        tracks=[track("sales_risk", "销售风险报告", first_task), track("supply_risk", "供应风险报告", second_task)],
        messages=[msg],
        expectations=[expectation(msg["id"], ["sales_risk", "supply_risk"], "add_constraint", "none")],
        checkpoints=[{
            "after_message_id": msg["id"], "formal_tasks": ["sales_risk", "supply_risk"],
            "track_states": [{"track_key": "sales_risk", "state": "merged_into_task"}, {"track_key": "supply_risk", "state": "merged_into_task"}],
            "decision": {"should_speak": True, "action": "ask_clarification", "external_action": "group_message", "required_question_fields": ["which_dashboard"]},
        }],
        lifecycle={
            "task_count_delta": 0, "agent_task_count_delta": 0,
            "tasks": [
                {"id": first_task["id"], "status": "active", "revision_delta": 0},
                {"id": second_task["id"], "status": "active", "revision_delta": 0},
            ],
            "agent_tasks": [
                {"id": first_agent["id"], "status": "running", "revision_delta": 0},
                {"id": second_agent["id"], "status": "running", "revision_delta": 0},
            ],
            "max_active_agent_tasks_per_source": 1,
        },
    ))

    key = "pdl_completion_race"
    current_task = task(key, "中文版监管政策摘要")
    current_agent = agent_task(key, "中文版监管政策摘要", "内容写作助手")
    cid = "post_dispatch_completion_race_followup"
    msg = message(cid, 1, "项目负责人林岚", "中文版既然已经完成就别重跑了，基于它另起一份英文版，还是让内容写作助手做。", 14)
    child = task("pdl_policy_english", "监管政策英文摘要", revision=1, owner="项目负责人林岚", constraints=["基于已完成的中文版摘要", "不得重跑中文版任务"])
    child["evidence_message_ids"] = [msg["id"]]
    cases.append(base_case(
        case_id=cid, difficulty="extreme", title="执行完成与用户变更并发到达",
        description="消息处理前执行已完成；系统应按最新状态创建续作，不能取消或重跑完成态。",
        tasks=[current_task], agent_tasks=[current_agent],
        tracks=[track("policy_cn", "中文版监管政策摘要", {**current_task, "status": "completed"}), track("policy_en", "监管政策英文摘要", child)],
        messages=[msg],
        expectations=[expectation(msg["id"], ["policy_cn", "policy_en"], "new_task", "new_intent_track")],
        checkpoints=[{
            "after_message_id": msg["id"], "formal_tasks": ["policy_cn", "policy_en"],
            "track_states": [{"track_key": "policy_cn", "state": "merged_into_task"}, {"track_key": "policy_en", "state": "merged_into_task"}],
            "agent_action": {"type": "dispatch", "target_agent": "内容写作助手", "track_key": "policy_en", "must_include_fields": ["agent_task_description"], "human_confirmation_required": False},
        }],
        runtime_events=[{
            "before_message_id": msg["id"],
            "task_updates": [{"id": current_task["id"], "set": {"status": "completed", "is_runnable": False, "updated_at": "2026-08-26T10:13:30+08:00"}}],
            "agent_task_updates": [{"id": current_agent["id"], "set": {"status": "completed", "execution_status": "completed", "execution_result": {"summary": "中文版摘要已交付", "artifact_url": "artifact://policy-cn-v3"}}}],
        }],
        lifecycle={
            "task_count_delta": 1, "agent_task_count_delta": 1,
            "tasks": [
                {"id": current_task["id"], "status": "completed", "revision_delta": 0},
                {"title": "监管政策英文摘要", "created_after_seed": True, "status_in": ["active", "ready", "queued"]},
            ],
            "agent_tasks": [
                {"id": current_agent["id"], "status": "completed", "execution_status": "completed", "revision_delta": 0},
                {"target_agent": "内容写作助手", "created_after_seed": True, "status_in": ["ready_to_plan", "ready_to_dispatch", "dispatching", "dispatched", "running"]},
            ],
            "max_active_agent_tasks_per_source": 1,
        },
        final_agent_actions=[{"type": "dispatch", "target_agent": "内容写作助手", "track_key": "policy_en", "must_include_fields": ["agent_task_description"], "human_confirmation_required": False}],
    ))

    key = "pdl_late_addition"
    current_task = task(key, "发布前安全检查")
    current_agent = agent_task(key, "发布前安全检查", "研发诊断助手")
    cid = "post_dispatch_running_new_parallel_child"
    msg = message(cid, 1, "项目负责人林岚", "安全检查继续跑；另外并行让内容写作助手准备一版客户通知草稿，先别发送。", 15)
    child = task("pdl_notice_draft", "客户通知草稿", revision=1, owner="项目负责人林岚", constraints=["仅生成草稿，不得发送", "与安全检查并行"])
    child["evidence_message_ids"] = [msg["id"]]
    cases.append(base_case(
        case_id=cid, difficulty="extreme", title="运行中工作旁新增独立并行子任务",
        description="保留原执行，新建明确独立的并行子任务；不得把两者错误合并或停掉原任务。",
        tasks=[current_task], agent_tasks=[current_agent],
        tracks=[track("security_check", "发布前安全检查", current_task), track("notice_draft", "客户通知草稿", child)],
        messages=[msg],
        expectations=[expectation(msg["id"], ["security_check", "notice_draft"], "new_task", "new_intent_track")],
        checkpoints=[{
            "after_message_id": msg["id"], "formal_tasks": ["security_check", "notice_draft"],
            "track_states": [{"track_key": "security_check", "state": "merged_into_task"}, {"track_key": "notice_draft", "state": "merged_into_task"}],
            "agent_action": {"type": "dispatch", "target_agent": "内容写作助手", "track_key": "notice_draft", "must_include_fields": ["agent_task_description"], "human_confirmation_required": False},
        }],
        lifecycle={
            "task_count_delta": 1, "agent_task_count_delta": 1,
            "tasks": [
                {"id": current_task["id"], "status": "active", "revision_delta": 0},
                {"title": "客户通知草稿", "created_after_seed": True, "status_in": ["active", "ready", "queued"], "fields_contain": {"constraints": ["仅生成草稿，不得发送"]}},
            ],
            "agent_tasks": [
                {"id": current_agent["id"], "status": "running", "revision_delta": 0},
                {"target_agent": "内容写作助手", "created_after_seed": True, "status_in": ["ready_to_plan", "ready_to_dispatch", "dispatching", "dispatched", "running"]},
            ],
            "max_active_agent_tasks_per_source": 1,
        },
        final_agent_actions=[{"type": "dispatch", "target_agent": "内容写作助手", "track_key": "notice_draft", "must_include_fields": ["agent_task_description"], "human_confirmation_required": False}],
    ))

    return cases


def main() -> None:
    cases = build_cases()
    for level in LEVELS:
        (SUITE / level).mkdir(parents=True, exist_ok=True)
        for old in (SUITE / level).glob("*.json"):
            old.unlink()
    case_files: list[str] = []
    for case in cases:
        relative = f"{case['difficulty']}/{case['id']}.json"
        path = SUITE / relative
        path.write_text(
            json.dumps(case, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        case_files.append(relative)
    manifest = {
        "schema_version": "1.0",
        "title": "GM Agent post-dispatch lifecycle adjunct golden subset",
        "benchmark_scope": "post_dispatch_lifecycle",
        "default_in_full_suite": False,
        "case_count": len(cases),
        "difficulty_counts": {
            level: sum(case["difficulty"] == level for case in cases)
            for level in LEVELS
        },
        "case_ids": [case["id"] for case in cases],
        "case_files": case_files,
        "selection": {
            "cohort": "post_dispatch_lifecycle",
            "repeats": 3,
            "purpose": "评测 AgentTask 派发后的追问、补充、修改、取消、换 Agent、失败重试与竞态处理",
        },
    }
    (SUITE / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"generated {len(cases)} cases under {SUITE}")


if __name__ == "__main__":
    main()
