from __future__ import annotations

import tempfile
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from gmagent.api import create_integration_router
from gmagent.core_service import GMAgentCoreService
from gmagent.visualization import GroupStateGraphService


def snapshot() -> dict:
    return {
        "schemaVersion": "6.0",
        "group": {
            "groupKey": "tenant-a:test:group-a",
            "groupId": "group-a",
            "displayName": "发布作战群",
            "platform": "test",
            "updatedAt": "2026-08-19T12:00:00Z",
        },
        "messages": [{
            "id": "message-1",
            "author": {"id": "alice", "displayName": "Alice"},
            "text": "请整理发布评审包",
            "timestamp": "2026-08-19T10:00:00Z",
            "metadata": {"lifecycleStatus": "active"},
        }, {
            "id": "message-2",
            "author": {"id": "alice", "displayName": "Alice"},
            "text": "发布评审包已补充回滚要求",
            "timestamp": "2026-08-19T10:05:00Z",
            "metadata": {"lifecycleStatus": "active"},
        }],
        "candidates": [{
            "id": "candidate-1",
            "title": "整理发布评审包",
            "status": "merged",
            "target_task_id": "task-1",
            "readiness_score": 90,
            "evidence_message_ids": ["message-1"],
            "created_at": "2026-08-19T10:00:00Z",
        }],
        "tasks": [{
            "id": "task-1",
            "title": "生成发布评审包",
            "status": "active",
            "source_candidate_id": "candidate-1",
            "readiness_score": 100,
            "dependencies": ["task-missing"],
            "evidence_message_ids": ["message-1"],
            "created_at": "2026-08-19T10:02:00Z",
            "scope": ["整理检查项", "补充回滚要求"],
            "history": [{
                "event_type": "create",
                "message_id": "message-1",
                "at": "2026-08-19T10:02:00Z",
            }, {
                "event_type": "update",
                "message_id": "message-2",
                "at": "2026-08-19T10:05:00Z",
            }],
        }, {
            "id": "task-completed",
            "title": "历史检查",
            "status": "completed",
            "created_at": "2026-08-18T10:00:00Z",
        }],
        "agentTasks": [{
            "id": "agent-task-1",
            "title": "生成发布评审包",
            "status": "ready_to_plan",
            "planning_ready": True,
            "source_task_id": "task-1",
            "source_action_plan_id": "plan-1",
            "target_agent": {"id": "agent-writer", "name": "WritingAgent"},
            "evidence_message_ids": ["message-1"],
            "created_at": "2026-08-19T10:03:00Z",
        }],
        "goalTracks": [{
            "id": "goal-1",
            "goal": "准备发布",
            "status": "active",
            "created_at": "2026-08-19T09:00:00Z",
        }],
        "actionPlans": [{
            "action_plan_id": "plan-1",
            "status": "accepted",
            "summary": "请求生成任务图",
            "effective_execution_commands": [{"id": "command-1"}],
        }],
    }


def test_deterministic_projection_links_exact_lifecycle_records() -> None:
    graph = GroupStateGraphService().project(
        snapshot(),
        scope="all",
        include_evidence=True,
    )
    node_ids = {node.id for node in graph.nodes}
    relation_keys = {
        (edge.source, edge.target, edge.kind)
        for edge in graph.relation_edges
    }

    assert graph.group_key == "tenant-a:test:group-a"
    assert "intent:candidate-1" in node_ids
    assert "task:task-1" in node_ids
    assert "agent_task:agent-task-1" in node_ids
    assert "message:message-1" in node_ids
    assert (
        "intent:candidate-1",
        "task:task-1",
        "evolves_to",
    ) in relation_keys
    assert (
        "task:task-1",
        "agent_task:agent-task-1",
        "executes_as",
    ) in relation_keys
    assert (
        "action_plan:plan-1",
        "agent_task:agent-task-1",
        "proposed_by",
    ) in relation_keys
    assert (
        "message:message-1",
        "task:task-1",
        "evidence_for",
    ) in relation_keys
    assert graph.summary["planning"] == 1
    assert graph.summary["completed"] == 1
    assert next(
        node for node in graph.nodes if node.id == "action_plan:plan-1"
    ).canonical_status == "confirmed"
    task = next(node for node in graph.nodes if node.id == "task:task-1")
    assert task.subtitle == "补充回滚要求"
    assert task.data["changeCount"] == 2
    assert task.data["recentChanges"][-1]["summary"] == "发布评审包已补充回滚要求"
    assert any(badge.label == "变更" and badge.value == 2 for badge in task.badges)


def test_active_scope_hides_terminal_records_and_reports_exact_orphans() -> None:
    graph = GroupStateGraphService().project(snapshot(), scope="active")
    node_ids = {node.id for node in graph.nodes}

    assert "task:task-completed" not in node_ids
    # Descriptive/external dependencies are not guessed into graph edges.
    assert not any(
        item["field"] == "dependencies"
        for item in graph.diagnostics.orphan_references
    )
    assert all(
        edge.source in node_ids and edge.target in node_ids
        for edge in [*graph.layout_edges, *graph.relation_edges]
    )


def test_latest_accepted_progress_fact_drives_visual_task_status() -> None:
    state = snapshot()
    state["tasks"] = [{
        "id": "task-done",
        "title": "场地验收",
        "status": "active",
        "scope": [
            "消防复核阻塞",
            "合同、消防和容量验收全部完成",
            "消防图旧依赖已清理",
        ],
    }, {
        "id": "task-running",
        "title": "直播联排",
        "status": "active",
        "scope": ["备用线路阻塞", "阻塞解除，完成度约85%，等待联排"],
    }, {
        "id": "task-blocked",
        "title": "比赛规则",
        "status": "active",
        "scope": ["法务条款尚未通过，当前阻塞"],
    }]
    state["candidates"] = []
    state["agentTasks"] = []
    state["goalTracks"] = []
    state["actionPlans"] = []

    graph = GroupStateGraphService().project(state, scope="all")
    statuses = {
        node.label: node.canonical_status
        for node in graph.nodes
        if node.kind == "task"
    }

    assert statuses == {
        "场地验收": "completed",
        "直播联排": "running",
        "比赛规则": "blocked",
    }


def test_natural_dependency_resolution_is_separated_from_current_dependencies() -> None:
    state = snapshot()
    state["messages"][1]["text"] = (
        "作品许可、隐私告知和5位评委都齐了，之前两类卡点都已经解决，现在没有阻塞。"
    )
    state["tasks"] = [{
        "id": "task-cleanup",
        "title": "比赛筹备",
        "status": "active",
        "dependencies": ["法务未放行条款", "评委还缺2位"],
        "history": [{
            "event_type": "update",
            "message_id": "message-2",
            "at": "2026-08-19T10:05:00Z",
        }],
    }]
    state["candidates"] = []
    state["agentTasks"] = []
    state["goalTracks"] = []
    state["actionPlans"] = []

    graph = GroupStateGraphService().project(state, scope="all")
    task = next(node for node in graph.nodes if node.kind == "task")

    assert task.data["dependencies"] == []
    assert task.data["resolvedDependencies"] == [
        "法务未放行条款",
        "评委还缺2位",
    ]


def test_latest_human_status_message_drives_completed_and_running_projection() -> None:
    state = snapshot()
    state["messages"] = [{
        "id": "venue-final",
        "author": {"id": "venue-owner", "displayName": "周岚"},
        "text": "我这边已经做完了。合同、消防和容量都确认，没有遗留项。",
        "timestamp": "2026-08-20T17:08:00Z",
        "metadata": {"lifecycleStatus": "active"},
    }, {
        "id": "live-final",
        "author": {"id": "live-owner", "displayName": "陈默"},
        "text": "我这里还没结束，上行问题解决，目前约85%。",
        "timestamp": "2026-08-20T17:14:00Z",
        "metadata": {"lifecycleStatus": "active"},
    }]
    state["group"]["members"] = [{
        "id": "live-owner",
        "name": "陈默-直播技术",
        "aliases": ["陈默"],
    }]
    state["tasks"] = [{
        "id": "venue",
        "title": "会场确认",
        "status": "active",
        "scope": ["合同、消防和容量确认，无未完成依赖"],
        "history": [{
            "event_type": "unblock",
            "message_id": "venue-final",
            "at": "2026-08-20T17:08:00Z",
        }],
    }, {
        "id": "live",
        "title": "直播联排",
        "status": "active",
        "owner": "live-owner",
        "scope": ["50Mbps备用专线通过，下一步联排"],
        "risks": ["公共网备用丢包"],
        "history": [{
            "event_type": "unblock",
            "message_id": "live-final",
            "at": "2026-08-20T17:14:00Z",
        }],
    }]
    state["candidates"] = []
    state["agentTasks"] = []
    state["goalTracks"] = []
    state["actionPlans"] = []

    graph = GroupStateGraphService().project(state, scope="all")
    tasks = {node.label: node for node in graph.nodes if node.kind == "task"}

    assert tasks["会场确认"].canonical_status == "completed"
    assert tasks["会场确认"].data["statusEvidence"]["messageId"] == "venue-final"
    assert tasks["直播联排"].canonical_status == "running"
    assert tasks["直播联排"].data["owner"] == "陈默"
    assert next(
        badge.value
        for badge in tasks["直播联排"].badges
        if badge.type == "owner"
    ) == "陈默"
    assert tasks["直播联排"].data["risks"] == []
    assert tasks["直播联排"].data["resolvedRisks"] == ["公共网备用丢包"]


def test_colloquial_wrap_up_and_still_stuck_messages_drive_projection() -> None:
    state = snapshot()
    state["messages"] = [{
        "id": "recruit-final",
        "author": {"id": "community-owner", "displayName": "苏禾"},
        "text": "用户招募已经收口，500 人回签并全部进群。",
        "timestamp": "2026-08-20T17:08:00Z",
    }, {
        "id": "app-final",
        "author": {"id": "app-owner", "displayName": "唐宁"},
        "text": "App 现在还是卡住的，iOS 补完说明后仍在复审。",
        "timestamp": "2026-08-20T17:10:00Z",
    }]
    state["tasks"] = [{
        "id": "recruit",
        "title": "种子用户招募",
        "status": "active",
        "scope": ["500 人回签并全部进群"],
        "history": [{"event_type": "update", "message_id": "recruit-final"}],
    }, {
        "id": "app",
        "title": "App 双端审核",
        "status": "active",
        "scope": ["iOS 补完说明后仍在复审"],
        "history": [{"event_type": "update", "message_id": "app-final"}],
    }]
    state["candidates"] = []
    state["agentTasks"] = []
    state["goalTracks"] = []
    state["actionPlans"] = []

    graph = GroupStateGraphService().project(state, scope="all")
    tasks = {node.label: node for node in graph.nodes if node.kind == "task"}

    assert tasks["种子用户招募"].canonical_status == "completed"
    assert tasks["App 双端审核"].canonical_status == "blocked"


def test_action_plan_audit_ledger_is_collapsed_into_goal_history() -> None:
    state = snapshot()
    state["agentTasks"] = []
    state["actionPlans"] = [{
        "id": "audit-1",
        "at": "2026-08-19T10:01:00Z",
        "message_id": "message-1",
        "goal_ids": ["goal-1"],
        "goal_mutations": [{
            "change_type": "requirements_refinement",
            "changed_text": "补充发布范围",
            "changed_fields": ["facts.scope"],
        }],
        "effective_execution_commands": [],
        "effective_planning_requests": [],
        "suppressed_commands": [],
    }, {
        "id": "audit-2",
        "at": "2026-08-19T10:02:00Z",
        "message_id": "message-2",
        "goal_ids": ["goal-1"],
        "goal_mutations": [{
            "change_type": "requirements_refinement",
            "changed_text": "增加回滚要求",
            "changed_fields": ["facts.rollback"],
        }],
        "effective_execution_commands": [],
        "effective_planning_requests": [],
        "suppressed_commands": [],
    }, {
        "id": "plan-live",
        "at": "2026-08-19T10:03:00Z",
        "message_id": "message-3",
        "goal_ids": ["goal-1"],
        "goal_mutations": [{
            "change_type": "requirements_refinement",
            "changed_text": "生成发布回滚包",
        }],
        "effective_execution_commands": [{
            "id": "command-live",
            "command_type": "invoke_agent",
            "goal_id": "goal-1",
            "status": "requested",
            "executor": {"name": "ReleaseAgent"},
            "payload": {"goal": "生成发布回滚包"},
        }],
        "effective_planning_requests": [],
        "suppressed_commands": [],
    }]

    graph = GroupStateGraphService().project(state, scope="active")
    plan_nodes = [node for node in graph.nodes if node.kind == "action_plan"]
    goal = next(node for node in graph.nodes if node.id == "goal:goal-1")

    assert len(plan_nodes) == 1
    assert plan_nodes[0].id == "action_plan:plan-live"
    assert plan_nodes[0].label == "生成发布回滚包 · ReleaseAgent"
    assert plan_nodes[0].canonical_status == "ready_to_dispatch"
    assert plan_nodes[0].data["planHistoryCount"] == 3
    assert goal.data["changeCount"] == 3
    assert goal.data["latestChange"]["changedText"] == "生成发布回滚包"
    assert graph.summary["actionPlanCount"] == 3
    assert graph.summary["renderedActionPlanCount"] == 1
    assert graph.diagnostics.collapsed_action_plan_count == 2
    assert graph.diagnostics.mutation_only_action_plan_count == 2


def test_suppressed_only_plan_is_history_outside_active_scope() -> None:
    state = snapshot()
    state["agentTasks"] = []
    state["actionPlans"] = [{
        "id": "plan-suppressed",
        "at": "2026-08-19T10:01:00Z",
        "goal_ids": ["goal-1"],
        "goal_mutations": [{"changed_text": "旧执行方案"}],
        "effective_execution_commands": [],
        "effective_planning_requests": [],
        "suppressed_commands": [{
            "id": "command-old",
            "reason": "superseded_within_batch",
        }],
        "batch_finalized": True,
    }]

    active = GroupStateGraphService().project(state, scope="active")
    all_records = GroupStateGraphService().project(state, scope="all")

    assert not any(node.kind == "action_plan" for node in active.nodes)
    historical = next(
        node for node in all_records.nodes if node.kind == "action_plan"
    )
    assert historical.label == "旧执行方案"
    assert historical.canonical_status == "superseded"
    assert historical.data["suppressedReasons"] == ["superseded_within_batch"]


def test_v6_execution_plan_uses_linked_agent_task_title_and_filters_interaction_only() -> None:
    state = snapshot()
    state["agentTasks"][0]["source_action_plan_id"] = "plan-v6"
    state["actionPlans"] = [{
        "schema_version": "1.0",
        "action_plan_id": "plan-v6",
        "message_id": "message-1",
        "status": "ACCEPT",
        "created_at": "2026-08-19T10:03:00Z",
        "execution_actions": [{
            "proposal_id": "proposal-1",
            "action": "dispatch_agent",
            "source_delta_indexes": [0],
        }],
        "verdicts": [{
            "proposal_id": "proposal-1",
            "proposal_kind": "execution",
            "verdict": "ACCEPT",
            "resolved_work_ref": "task-1",
        }],
    }, {
        "schema_version": "1.0",
        "action_plan_id": "plan-reply-only",
        "message_id": "message-2",
        "status": "ACCEPT",
        "created_at": "2026-08-19T10:04:00Z",
        "interaction": {
            "action": "direct_answer",
            "message_draft": "收到",
        },
        "execution_actions": [],
        "verdicts": [],
    }]

    graph = GroupStateGraphService().project(state, scope="active")
    plans = [node for node in graph.nodes if node.kind == "action_plan"]

    assert len(plans) == 1
    assert plans[0].id == "action_plan:plan-v6"
    assert plans[0].label == "生成发布评审包"
    assert plans[0].data["agentTaskIds"] == ["agent-task-1"]
    assert graph.summary["actionPlanCount"] == 2
    assert graph.summary["collapsedActionPlanCount"] == 1


def test_state_token_is_stable_and_changes_with_authoritative_state() -> None:
    service = GroupStateGraphService()
    first = service.state_token(snapshot())
    second = service.state_token(snapshot())
    changed = snapshot()
    changed["agentTasks"][0]["status"] = "running"

    assert first == second
    assert first != service.state_token(changed)


def test_state_graph_api_returns_etag_and_honors_if_none_match() -> None:
    with tempfile.TemporaryDirectory() as temp_dir:
        core = GMAgentCoreService(db_path=Path(temp_dir) / "gmagent.db")
        runtime = core.get_runtime()
        runtime.engine.store.restore(snapshot())
        core._persist(runtime)
        app = FastAPI()
        app.include_router(create_integration_router(core))

        with TestClient(app) as client:
            path = f"/api/v1/groups/{runtime.group_key}/state-graph?scope=all"
            first = client.get(path)
            second = client.get(path, headers={"If-None-Match": first.headers["etag"]})
            legacy_etag = first.headers["etag"].replace(
                '"graph-1.3.',
                '"',
                1,
            )
            legacy_projection = client.get(
                path,
                headers={"If-None-Match": legacy_etag},
            )
            other_representation = client.get(
                f"/api/v1/groups/{runtime.group_key}/state-graph?scope=active",
                headers={"If-None-Match": first.headers["etag"]},
            )

    assert first.status_code == 200
    assert first.json()["schemaVersion"] == "1.3"
    assert first.headers["etag"].startswith('"graph-1.3.')
    assert first.headers["cache-control"] == "private, no-cache"
    assert second.status_code == 304
    assert second.content == b""
    assert legacy_projection.status_code == 200
    assert other_representation.status_code == 200
