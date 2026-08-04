from scripts.run_realistic_acceptance import (
    _agent_task_waits_for_persisted_plan,
    _duplicate_active_agent_task_pairs,
    _event,
    _evaluate,
    _evaluate_multi_track_graphs,
    _expected_execution_domains,
    _has_completed_human_mitigation,
    _invalid_agent_task_goal_lifecycles,
    _invalid_goal_execution_projections,
    _inactive_track_goal_match_score,
    _instruction_concept_is_present,
    _is_checkpoint_reminder,
    _is_checkpoint_mitigation,
    _resolve_relative_deadline,
    _track_match_score,
    _unexpected_agent_tasks_for_messages,
    _validate_final_graph_freshness,
    _validate_expected_goal_dispatches,
    _validate_task_family_fidelity,
)
from gmagent.agent_task_revision import agent_task_revision


def test_required_instruction_concept_accepts_natural_paraphrases() -> None:
    assert _instruction_concept_is_present(
        "proceed_without_reconfirmation",
        "按刚才这些信息往下做，不再开会重复确认。",
    )
    assert _instruction_concept_is_present(
        "proceed_without_reconfirmation",
        "不要等大家再对一遍，直接推进。",
    )
    assert not _instruction_concept_is_present(
        "proceed_without_reconfirmation",
        "等负责人确认后再推进。",
    )


def test_acceptance_event_supplies_timestamp_for_untimed_preset_message() -> None:
    event = _event(
        preset={"id": "untimed", "title": "无时间戳案例"},
        group_id="group-1",
        run_token="run-1",
        index=0,
        message={"id": "msg-1", "author": "用户", "text": "开始处理"},
        members=[],
    )

    assert isinstance(event["timestamp"], str)
    assert event["timestamp"]


def test_final_graph_freshness_rejects_lost_authoritative_refresh() -> None:
    preset = {
        "messages": [
            {"id": "m1", "text": "十点交付处置包"},
            {"id": "m2", "text": "九点四十五先更新客户，不再等开会"},
        ],
    }
    task = {
        "id": "agent-task-1",
        "source_task_id": "task-1",
        "title": "事故处置包",
        "evidence_message_ids": ["m1"],
        "refresh_message_id": "m1",
        "provenance_history": [
            {"record_action": "created", "message_id": "m1"},
            {"record_action": "refreshed", "message_id": "m2"},
            {"record_action": "coalesced_committed_task", "message_id": "m1"},
        ],
    }
    graph = {
        "input": {
            "source_agent_task_id": task["id"],
            "source_task_id": task["source_task_id"],
            "title": task["title"],
            "evidence_message_ids": ["m1"],
        },
    }
    snapshot = {
        "tasks": [{
            "id": "task-1",
            "evidence_message_ids": ["m1"],
        }],
    }
    dispatch = {"source_revision": agent_task_revision(task)}

    failures = _validate_final_graph_freshness(
        preset=preset,
        snapshot=snapshot,
        agent_task=task,
        graph=graph,
        dispatch=dispatch,
    )

    assert any("m2 is absent from AgentTask" in item for item in failures)
    assert any("m2 is absent from graph input" in item for item in failures)
    assert any("m2 is absent from formal Task" in item for item in failures)
    assert any("refresh pointer regressed" in item for item in failures)


def test_goal_dispatch_validation_rejects_unexpected_extra_lookup() -> None:
    preset = {
        "group_members": [{
            "id": "agent-schedule",
            "name": "ScheduleAgent",
        }],
        "expected_agent_tasks": [{
            "source_message_id": "m-schedule",
            "target_agent": "ScheduleAgent",
        }],
    }
    dispatches = [
        {
            "id": "dispatch-schedule",
            "event_type": "gm.goal-execution.requested",
            "status": "awaiting_dispatch",
            "plan": {"graph": {
                "input": {"evidence_message_ids": ["m-schedule"]},
                "metadata": {"assignments": {"schedule": "agent-schedule"}},
            }},
        },
        {
            "id": "dispatch-stale-query",
            "event_type": "gm.goal-execution.requested",
            "status": "awaiting_dispatch",
            "plan": {"graph": {
                "input": {"evidence_message_ids": ["m-question"]},
                "metadata": {"assignments": {"lookup": "agent-release"}},
            }},
        },
    ]

    failures = _validate_expected_goal_dispatches(
        preset=preset,
        dispatches=dispatches,
    )

    assert len(failures) == 1
    assert "dispatch-stale-query" in failures[0]


def test_acceptance_resolves_relative_day_and_day_period_deadlines() -> None:
    reference = "2026-07-31T10:24:12+08:00"

    assert _resolve_relative_deadline("今天 10:00", reference) == (
        "2026-07-31T10:00:00+08:00"
    )
    assert _resolve_relative_deadline("明天 16:00", reference) == (
        "2026-08-01T16:00:00+08:00"
    )
    assert _resolve_relative_deadline("明天下午四点", reference) == (
        "2026-08-01T16:00:00+08:00"
    )


def test_checkpoint_acceptance_uses_outbound_reason_codes() -> None:
    item = {
        "eventType": "gm.collaboration.requested",
        "payload": {
            "sourceMessageId": "msg-16",
            "mode": "group_message",
            "reasonCodes": ["missing_required_fields", "risk_or_blocker"],
        },
    }

    assert _is_checkpoint_reminder(item, "msg-16") is True
    assert _is_checkpoint_reminder(item, "msg-17") is False


def test_expected_domains_come_from_graph_capabilities_when_available() -> None:
    preset = {
        "expected_agent_task": {
            "objective": "形成可用于客户演示的上线包",
        },
        "expected_decompositions": [{
            "plan_draft": {
                "subtasks": [
                    {"required_capabilities": ["customer_data_mapping"]},
                    {"required_capabilities": ["enterprise_integration"]},
                    {"required_capabilities": ["enterprise_security_review"]},
                    {"required_capabilities": ["acceptance_validation"]},
                    {"required_capabilities": ["go_live_coordination"]},
                ],
            },
        }],
    }

    assert _expected_execution_domains(preset) == {
        "data",
        "integration",
        "security",
        "testing",
        "cutover",
    }


def test_checkpoint_accepts_an_executable_mitigation() -> None:
    item = {
        "eventType": "gm.goal-execution.requested",
        "payload": {"sourceMessageId": "msg-risk"},
    }

    assert _is_checkpoint_mitigation(item, "msg-risk") is True


def test_checkpoint_accepts_explicit_completed_human_mitigation() -> None:
    receipts = [
        {"messageId": "msg-owner", "status": "completed"},
        {"messageId": "msg-pending", "status": "queued"},
    ]

    assert _has_completed_human_mitigation(receipts, {"msg-owner"}) is True
    assert _has_completed_human_mitigation(receipts, {"msg-pending"}) is False


def test_track_matching_uses_user_plan_semantics_not_only_task_title() -> None:
    expected = {
        "title": "支付异常恢复",
        "objective": "恢复支付成功率并清理积压",
        "deliverable": "热修、验证和恢复结论",
    }
    actual = {
        "title": "最小热修处理积压",
        "objective": "处理线上故障",
        "deliverable": "恢复结果",
        "user_execution_plan": {
            "subtasks": [
                {
                    "label": "定位支付失败批次",
                    "objective": "分析 payment timeout 与积压订单",
                    "deliverable": "支付根因和受影响订单清单",
                },
                {
                    "label": "执行最小热修",
                    "objective": "恢复 checkout-pay 支付成功率",
                    "deliverable": "热修发布记录",
                },
                {
                    "label": "验证并清理积压",
                    "objective": "回归支付链路并处理积压订单",
                    "deliverable": "恢复验证结论",
                },
            ],
        },
    }

    assert _track_match_score(expected, actual) >= 2.5


def test_inactive_goal_matching_ignores_superseded_scope_history() -> None:
    expected = {"title": "智能搜索外部灰度客户通知"}
    internal_pilot = {
        "goal": "确定智能搜索内部员工试点是否具备可开条件",
        "facts": {
            "deliverable": "综合交付包",
            "scope": "智能搜索灰度到10%外部用户",
            "audience": "外部用户10%",
            "scope_change": "不做外部10%灰度",
            "new_scope": "内部员工试点",
        },
    }
    active_notice = {
        "goal": "准备智能搜索外部灰度客户通知",
        "facts": {"deliverable": "客户通知初稿"},
    }
    reframed_release_with_historical_title = {
        "goal": "验证智能搜索是否满足外部10%灰度发布准入",
        "facts": {
            "deliverable": "综合交付包",
            "scope_change": "改为内部员工试点",
        },
    }

    assert _inactive_track_goal_match_score(expected, internal_pilot) < 4.0
    assert (
        _inactive_track_goal_match_score(
            expected, reframed_release_with_historical_title
        )
        == 0.0
    )
    assert _inactive_track_goal_match_score(expected, active_notice) >= 4.0


def test_inactive_goal_matching_does_not_confuse_incident_recovery_with_postmortem() -> None:
    expected = {"title": "支付故障复盘"}
    active_recovery = {
        "goal": "恢复支付成功率并清理积压订单",
        "facts": {"deliverable": "热修、回归验证和恢复结论"},
    }
    active_postmortem = {
        "goal": "完成支付故障复盘",
        "facts": {"deliverable": "复盘报告和改进项"},
    }

    assert _inactive_track_goal_match_score(expected, active_recovery) == 0.0
    assert _inactive_track_goal_match_score(expected, active_postmortem) >= 4.0


def test_inactive_goal_matching_uses_semantic_key_for_incident_artifacts() -> None:
    expected = {
        "title": "事故复盘材料",
        "objective": "支付故障复盘",
        "deliverable": "事故复盘说明",
    }
    active_notice = {
        "goal": "支付故障客户通知",
        "semantic_key": "customer_payment_incident_notice",
        "facts": {"deliverable": "客户通知说明"},
    }
    active_postmortem = {
        "goal": "支付故障处理",
        "semantic_key": "task_事故复盘材料",
        "facts": {"deliverable": "事故复盘说明"},
    }

    assert _inactive_track_goal_match_score(expected, active_notice) == 0.0
    assert _inactive_track_goal_match_score(expected, active_postmortem) >= 4.0


def test_acceptance_rejects_goal_projection_with_unrelated_creation_anchor() -> None:
    snapshot = {
        "tasks": {
            "task-bundle": {
                "id": "task-bundle",
                "history": [{"event_type": "create", "message_id": "msg-bundle"}],
                "execution_projection": {
                    "path": "goal",
                    "goal_id": "goal-channel",
                    "command_id": "command-channel",
                },
            },
        },
        "goalTracks": [{
            "id": "goal-channel",
            "anchor_message_id": "msg-channel-question",
            "task_refs": [],
        }],
    }

    assert _invalid_goal_execution_projections(snapshot) == ["task-bundle"]

    snapshot["goalTracks"][0]["task_refs"] = [
        {"type": "task", "id": "task-bundle"},
    ]
    assert _invalid_goal_execution_projections(snapshot) == []


def test_acceptance_rejects_overlapping_active_agent_task_envelopes() -> None:
    common_evidence = ["pay-005", "pay-006", "pay-007"]
    snapshot = {
        "agentTasks": [
            {
                "id": "agent-task-investigation",
                "status": "awaiting_dispatch_authorization",
                "title": "checkout-pay 成功率异常下降排查",
                "objective": "排查 checkout-pay 成功率下降并评估影响",
                "deliverable": "事故排查结果",
                "evidence_message_ids": common_evidence,
            },
            {
                "id": "agent-task-incident-package",
                "status": "awaiting_dispatch_authorization",
                "title": "checkout-pay 事故处置与客户同步包",
                "objective": "整合影响证据、变更对照、止损步骤和客户口径",
                "deliverable": "事故处置与客户同步包",
                "evidence_message_ids": [*common_evidence, "pay-023"],
            },
        ],
    }

    assert _duplicate_active_agent_task_pairs(snapshot) == [
        "agent-task-investigation<->agent-task-incident-package",
    ]

    snapshot["agentTasks"][0]["status"] = "superseded"
    assert _duplicate_active_agent_task_pairs(snapshot) == []


def test_acceptance_keeps_distinct_formal_tasks_despite_shared_batch_evidence() -> None:
    snapshot = {
        "agentTasks": [
            {
                "id": "agent-task-pilot",
                "source_task_id": "task-pilot",
                "status": "ready_to_dispatch",
                "title": "智能搜索内部试点准入",
                "objective": "整理证据并判断是否允许内部试点",
                "deliverable": "准入结论",
                "evidence_message_ids": ["rp-1", "rp-9", "rp-11"],
            },
            {
                "id": "agent-task-pricing",
                "source_task_id": "task-pricing",
                "status": "ready_to_dispatch",
                "title": "AI 搜索竞品价盘分析",
                "objective": "比较竞品收费并形成定价建议",
                "deliverable": "价盘分析",
                "evidence_message_ids": ["rp-1", "rp-9", "rp-11"],
            },
        ],
    }

    assert _duplicate_active_agent_task_pairs(snapshot) == []


def test_acceptance_rejects_completed_envelope_for_still_active_goal() -> None:
    snapshot = {
        "goalTracks": [{"id": "goal-incident", "status": "ready"}],
        "agentTasks": [{
            "id": "agent-task-incident",
            "source_goal_id": "goal-incident",
            "status": "completed",
        }],
    }

    assert _invalid_agent_task_goal_lifecycles(snapshot) == [
        "agent-task-incident",
    ]
    snapshot["goalTracks"][0]["status"] = "completed"
    assert _invalid_agent_task_goal_lifecycles(snapshot) == []


def test_multi_track_acceptance_checks_every_graph_and_inactive_track() -> None:
    preset = {
        "expected_tracks": [
            {
                "track_key": "recovery",
                "final_state": "ready_to_dispatch",
                "final_task": {
                    "title": "支付故障热修恢复",
                    "objective": "恢复支付并验证无重复发放",
                },
            },
            {
                "track_key": "notice",
                "final_state": "ready_to_dispatch",
                "final_task": {
                    "title": "支付故障客户说明",
                    "objective": "形成经过风险审查的客户说明",
                },
            },
            {
                "track_key": "postmortem",
                "final_state": "deferred",
                "final_task": {"title": "支付故障复盘"},
            },
        ],
        "expected_decompositions": [
            {
                "track_key": "recovery",
                "planning_strategy": "user_defined",
                "nodes": ["analyze", "fix"],
                "edges": [["analyze", "fix"]],
                "assignments": {
                    "analyze": "agent-data",
                    "fix": "agent-engineering",
                },
            },
            {
                "track_key": "notice",
                "planning_strategy": "user_guided",
                "nodes": ["draft", "review"],
                "edges": [["draft", "review"]],
                "assignments": {
                    "draft": "agent-writing",
                    "review": "agent-risk",
                },
            },
        ],
    }
    snapshot = {
        "agentTasks": [
            {
                "id": "task-recovery",
                "status": "awaiting_dispatch_authorization",
                "title": "支付故障热修恢复",
                "objective": "恢复支付并验证无重复发放",
            },
            {
                "id": "task-notice",
                "status": "awaiting_dispatch_authorization",
                "title": "支付故障客户说明",
                "objective": "形成经过风险审查的客户说明",
            },
        ],
    }
    dispatches = [
        {
            "id": "dispatch-recovery",
            "agent_task_id": "task-recovery",
            "plan": {
                "planner_meta": {"llm_called": False, "usedMock": False},
                    "graph": {
                        "input": {
                            "source_agent_task_id": "task-recovery",
                            "title": "支付故障热修恢复",
                            "objective": "恢复支付并验证无重复发放",
                        },
                        "nodes": [{"id": "analyze"}, {"id": "fix"}],
                    "edges": [{"from": "analyze", "to": "fix"}],
                    "metadata": {
                        "assignments": {
                            "analyze": "agent-data",
                            "fix": "agent-engineering",
                        },
                    },
                },
            },
        },
        {
            "id": "dispatch-notice",
            "agent_task_id": "task-notice",
            "plan": {
                "planner_meta": {"llm_called": False, "usedMock": False},
                    "graph": {
                        "input": {
                            "source_agent_task_id": "task-notice",
                            "title": "支付故障客户说明",
                            "objective": "形成经过风险审查的客户说明",
                        },
                        "nodes": [
                        {"id": "writing_task", "label": "起草客户说明"},
                        {"id": "risk_task", "label": "审查客户说明"},
                    ],
                    "edges": [{"from": "writing_task", "to": "risk_task"}],
                    "metadata": {
                        "assignments": {
                            "writing_task": "agent-writing",
                            "risk_task": "agent-risk",
                        },
                    },
                },
            },
        },
    ]

    result = _evaluate_multi_track_graphs(
        preset=preset,
        snapshot=snapshot,
        dispatches=dispatches,
    )

    assert result["failures"] == []
    assert result["graph_node_count"] == 4
    assert set(result["selected_task_ids"]) == {
        "task-recovery",
        "task-notice",
    }

    # A user-guided graph can be completed deterministically when the supplied
    # topology and capability catalogue already resolve every missing binding.
    # Individual gold cases may still require an LLM planner explicitly.
    preset["expected_decompositions"][1]["llm_planner_required"] = True
    llm_required_result = _evaluate_multi_track_graphs(
        preset=preset,
        snapshot=snapshot,
        dispatches=dispatches,
    )
    assert any(
        "did not use the required LLM planner" in item
        for item in llm_required_result["failures"]
    )
    preset["expected_decompositions"][1].pop("llm_planner_required")

    snapshot["agentTasks"].append({
        "id": "task-postmortem",
        "status": "awaiting_dispatch_authorization",
        "title": "支付故障复盘",
    })
    dispatches[1]["plan"]["graph"]["edges"] = []
    result = _evaluate_multi_track_graphs(
        preset=preset,
        snapshot=snapshot,
        dispatches=dispatches,
    )
    assert any("changed user plan topology" in item for item in result["failures"])
    assert any("inactive track postmortem" in item for item in result["failures"])


def test_acceptance_waits_for_ready_to_dispatch_graph_persistence() -> None:
    task = {"id": "agent-task-1", "status": "ready_to_dispatch"}

    assert _agent_task_waits_for_persisted_plan(task, []) is True
    assert _agent_task_waits_for_persisted_plan(task, [{
        "agent_task_id": "agent-task-1",
        "plan": {"graph": {"nodes": [], "edges": []}},
    }]) is True

    task["planning"] = {
        "status": "planned",
        "graph_id": "graph-1",
        "graph_sha256": "abc123",
    }
    assert _agent_task_waits_for_persisted_plan(task, [{
        "agent_task_id": "agent-task-1",
        "plan": {"graph": {"nodes": [], "edges": []}},
    }]) is False

    task["status"] = "planning_blocked"
    assert _agent_task_waits_for_persisted_plan(task, []) is False


def test_acceptance_rejects_agent_task_created_from_forbidden_message_even_if_terminal() -> None:
    snapshot = {"agentTasks": [
        {
            "id": "task-self-work",
            "created_from_message_id": "msg-self-work",
            "status": "completed",
        },
        {
            "id": "task-authorized",
            "created_from_message_id": "msg-authorized",
            "status": "awaiting_dispatch_authorization",
        },
    ]}

    assert _unexpected_agent_tasks_for_messages(
        snapshot,
        {"msg-self-work"},
    ) == [{
        "task_id": "task-self-work",
        "source_message_id": "msg-self-work",
        "status": "completed",
    }]


def test_autonomous_graph_acceptance_allows_equivalent_node_ids() -> None:
    preset = {
        "expected_tracks": [{
            "track_key": "migration",
            "final_state": "ready_to_dispatch",
            "final_task": {
                "title": "会员画像迁移",
                "objective": "完成迁移和风险验证",
            },
        }],
        "expected_decompositions": [{
            "track_key": "migration",
            "planning_strategy": "llm_planned",
            "assignments": {
                "inventory_snapshot": "agent-data",
                "review_risk": "agent-risk",
            },
        }],
    }
    snapshot = {"agentTasks": [{
        "id": "task-migration",
        "status": "awaiting_dispatch_authorization",
        "title": "会员画像迁移",
        "objective": "完成迁移和风险验证",
    }]}
    dispatches = [{
        "id": "dispatch-migration",
        "agent_task_id": "task-migration",
        "plan": {
            "planner_meta": {"llm_called": True, "usedMock": False},
                "graph": {
                    "input": {
                        "source_agent_task_id": "task-migration",
                        "title": "会员画像迁移",
                        "objective": "完成迁移和风险验证",
                    },
                    "nodes": [{"id": "inventory"}, {"id": "risk"}],
                "edges": [{"from": "inventory", "to": "risk"}],
                "metadata": {
                    "assignments": {
                        "inventory": "agent-data",
                        "risk": "agent-risk",
                    },
                },
            },
        },
    }]

    result = _evaluate_multi_track_graphs(
        preset=preset,
        snapshot=snapshot,
        dispatches=dispatches,
    )

    assert result["failures"] == []

    dispatches[0]["plan"]["graph"]["nodes"].append({
        "id": "marketing",
        "label": "营销策略编制",
    })
    dispatches[0]["plan"]["graph"]["metadata"]["assignments"][
        "marketing"
    ] = "agent-data"

    polluted = _evaluate_multi_track_graphs(
        preset=preset,
        snapshot=snapshot,
        dispatches=dispatches,
    )

    assert any(
        "unsupported work families: marketing" in failure
        for failure in polluted["failures"]
    )


def test_task_family_fidelity_allows_grounded_cross_family_work_only() -> None:
    expected = {
        "title": "会员画像迁移",
        "objective": "把旧仓会员画像迁到新湖仓并完成切换验收",
    }
    actual = {
        "title": "会员画像完整切换包",
        "objective": "完成迁移验收并额外编制营销策略",
    }

    failures = _validate_task_family_fidelity(
        expected=expected,
        actual=actual,
        graph=None,
    )
    assert any("marketing" in failure for failure in failures)

    assert _validate_task_family_fidelity(
        expected=expected,
        actual=actual,
        graph=None,
        allowed_additional_families={"marketing"},
    ) == []


def test_human_only_acceptance_requires_coordination_not_agent_task() -> None:
    preset = {
        "id": "human-incident",
        "group_members": [
            {"id": "lead", "displayName": "Lead", "actorType": "human"},
            {"id": "gm", "displayName": "GM-Agent", "actorType": "system"},
        ],
        "messages": [{
            "id": "m-summary",
            "author": "Lead",
            "text": "@GM 请总结当前责任人和待确认事项。",
        }],
    }
    receipts = [{
        "messageId": "m-summary",
        "status": "completed",
        "batchId": "batch-1",
    }]
    snapshot = {
        "agentTasks": [],
        "goalTracks": [{"id": "goal-1"}],
        "llmCalls": [{
            "provider": "deepseek",
            "model": "deepseek-v4-flash",
            "provider_call_count": 1,
            "usedMock": False,
        }],
    }
    outbox = [{
        "eventType": "gm.collaboration.requested",
        "status": "pending",
        "payload": {
            "sourceMessageId": "m-summary",
            "messageDraft": "当前负责人是 Lead，待确认回滚窗口。",
        },
    }]

    result = _evaluate(
        preset=preset,
        snapshot=snapshot,
        receipts=receipts,
        outbox=outbox,
        dispatches=[],
    )

    assert result["passed"] is True
    assert result["evaluation_mode"] == "human_coordination"
    assert result["metrics"]["agent_task_count"] == 0


def test_human_only_acceptance_rejects_execution_failure_for_state_read() -> None:
    preset = {
        "id": "human-incident-bad-state-reply",
        "group_members": [
            {"id": "lead", "displayName": "Lead", "actorType": "human"},
            {"id": "gm", "displayName": "GM-Agent", "actorType": "system"},
        ],
        "messages": [{
            "id": "m-summary",
            "author": "Lead",
            "text": "@GM 请总结当前责任人、决策点和待确认事项。",
        }],
    }
    receipts = [{
        "messageId": "m-summary",
        "status": "completed",
        "batchId": "batch-1",
    }]
    snapshot = {
        "agentTasks": [],
        "goalTracks": [{
            "id": "goal-summary",
            "history": [{
                "message_id": "m-summary",
                "operation": "open",
                "mutation": {"change_type": "goal_opened"},
            }],
        }],
        "llmCalls": [{
            "provider": "deepseek",
            "provider_call_count": 1,
            "usedMock": False,
        }],
    }
    outbox = [{
        "eventType": "gm.collaboration.requested",
        "status": "pending",
        "payload": {
            "sourceMessageId": "m-summary",
            "content": "当前群内没有可执行 Agent，暂时不能处理该总结。",
        },
    }]

    result = _evaluate(
        preset=preset,
        snapshot=snapshot,
        receipts=receipts,
        outbox=outbox,
        dispatches=[],
    )

    assert result["passed"] is False
    assert any("execution capability failures" in item for item in result["failures"])
    assert any("opened executable Goal" in item for item in result["failures"])


def test_acceptance_rejects_duplicate_collaboration_for_same_goal() -> None:
    preset = {
        "id": "duplicate-collaboration",
        "group_members": [
            {"id": "lead", "displayName": "Lead", "actorType": "human"},
            {"id": "gm", "displayName": "GM-Agent", "actorType": "system"},
        ],
        "messages": [{
            "id": "m-owner",
            "author": "Lead",
            "text": "谁来做最终方案？",
        }],
    }
    snapshot = {
        "agentTasks": [],
        "goalTracks": [{"id": "goal-1"}],
        "llmCalls": [{
            "provider": "deepseek",
            "provider_call_count": 1,
            "usedMock": False,
        }],
    }
    outbox = [
        {
            "eventType": "gm.collaboration.requested",
            "payload": {
                "sourceMessageId": "m-owner",
                "goalId": "goal-1",
                "content": "请负责人认领。",
            },
        },
        {
            "eventType": "gm.collaboration.requested",
            "payload": {
                "sourceMessageId": "m-owner",
                "goalId": "goal-1",
                "content": "当前缺少负责人。",
            },
        },
    ]
    result = _evaluate(
        preset=preset,
        snapshot=snapshot,
        receipts=[{
            "messageId": "m-owner",
            "status": "completed",
            "batchId": "batch-1",
        }],
        outbox=outbox,
        dispatches=[],
    )

    assert result["passed"] is False
    assert any("multiple collaboration replies" in item for item in result["failures"])


def test_acceptance_rejects_candidate_envelope_without_formal_task_lineage() -> None:
    result = _evaluate(
        preset={
            "id": "lineage-invariant",
            "group_members": [
                {"id": "owner", "displayName": "Owner", "actorType": "human"},
            ],
            "messages": [{"id": "m1", "author": "Owner", "text": "Run it"}],
        },
        snapshot={
            "candidates": [{
                "id": "candidate-release",
                "target_task_id": "task-release",
            }],
            "tasks": [{"id": "task-release"}],
            "agentTasks": [{
                "id": "agent-task-release",
                "source_track_id": "candidate-release",
                "source_task_id": None,
                "status": "awaiting_dispatch_authorization",
            }],
            "goalTracks": [],
            "llmCalls": [{
                "provider": "deepseek",
                "provider_call_count": 1,
                "usedMock": False,
            }],
        },
        receipts=[{"messageId": "m1", "status": "completed", "batchId": "b1"}],
        outbox=[],
        dispatches=[],
    )

    assert any(
        "not rebound from Candidate to formal Task" in item
        for item in result["failures"]
    )


def test_acceptance_rejects_active_goal_explicitly_absorbed_by_composite_task() -> None:
    result = _evaluate(
        preset={
            "id": "composite-lifecycle-invariant",
            "group_members": [
                {"id": "owner", "displayName": "Owner", "actorType": "human"},
            ],
            "messages": [{"id": "m1", "author": "Owner", "text": "Bundle it"}],
        },
        snapshot={
            "candidates": [],
            "tasks": [{
                "id": "task-package",
                "evidence_message_ids": ["m-child", "m1"],
                "history": [{"reason_codes": ["cross_scope_bundle"]}],
            }],
            "agentTasks": [],
            "goalTracks": [{
                "id": "goal-child",
                "status": "waiting",
                "semantic_kind": "diagnostic_request",
                "evidence_message_ids": ["m-child"],
                "task_refs": [],
            }],
            "llmCalls": [{
                "provider": "deepseek",
                "provider_call_count": 1,
                "usedMock": False,
            }],
        },
        receipts=[{"messageId": "m1", "status": "completed", "batchId": "b1"}],
        outbox=[],
        dispatches=[],
    )

    assert any(
        "component Goals active" in item for item in result["failures"]
    )


def test_acceptance_rejects_one_active_goal_owning_multiple_formal_tasks() -> None:
    result = _evaluate(
        preset={
            "id": "goal-task-ownership-invariant",
            "group_members": [
                {"id": "owner", "displayName": "Owner", "actorType": "human"},
            ],
            "messages": [{"id": "m1", "author": "Owner", "text": "Run both"}],
        },
        snapshot={
            "candidates": [],
            "tasks": [
                {"id": "task-recovery", "status": "active"},
                {"id": "task-notice", "status": "active"},
            ],
            "agentTasks": [],
            "goalTracks": [{
                "id": "goal-incident",
                "status": "ready",
                "task_refs": [
                    {"type": "task", "id": "task-recovery"},
                    {"type": "task", "id": "task-notice"},
                ],
            }],
            "llmCalls": [{
                "provider": "deepseek",
                "provider_call_count": 1,
                "usedMock": False,
            }],
        },
        receipts=[{"messageId": "m1", "status": "completed", "batchId": "b1"}],
        outbox=[],
        dispatches=[],
    )

    assert any(
        "one active Goal owns multiple formal Task identities" in item
        for item in result["failures"]
    )


def test_acceptance_rejects_multiple_active_envelopes_for_one_formal_task() -> None:
    result = _evaluate(
        preset={
            "id": "formal-task-envelope-invariant",
            "group_members": [
                {"id": "owner", "displayName": "Owner", "actorType": "human"},
            ],
            "messages": [{"id": "m1", "author": "Owner", "text": "Run task"}],
        },
        snapshot={
            "candidates": [],
            "tasks": [{"id": "task-hotfix", "status": "active"}],
            "agentTasks": [
                {
                    "id": "agent-task-hotfix",
                    "title": "最小热修方案",
                    "source_task_id": "task-hotfix",
                    "status": "ready_to_dispatch",
                },
                {
                    "id": "agent-task-notice",
                    "title": "客户说明",
                    "source_task_id": "task-hotfix",
                    "status": "ready_to_dispatch",
                },
            ],
            "goalTracks": [],
            "llmCalls": [{
                "provider": "deepseek",
                "provider_call_count": 1,
                "usedMock": False,
            }],
        },
        receipts=[{"messageId": "m1", "status": "completed", "batchId": "b1"}],
        outbox=[],
        dispatches=[],
    )

    assert any(
        "one formal Task owns multiple active AgentTask envelopes" in item
        for item in result["failures"]
    )


def test_acceptance_rejects_one_formal_task_owned_by_multiple_goals() -> None:
    result = _evaluate(
        preset={
            "id": "formal-task-goal-owner-invariant",
            "group_members": [
                {"id": "owner", "displayName": "Owner", "actorType": "human"},
            ],
            "messages": [{"id": "m1", "author": "Owner", "text": "Run task"}],
        },
        snapshot={
            "candidates": [],
            "tasks": [{"id": "task-hotfix", "status": "active"}],
            "agentTasks": [],
            "goalTracks": [
                {
                    "id": "goal-hotfix-original",
                    "status": "suspended",
                    "task_refs": [{"type": "task", "id": "task-hotfix"}],
                },
                {
                    "id": "goal-hotfix-duplicate",
                    "status": "collecting",
                    "task_refs": [{"type": "task", "id": "task-hotfix"}],
                },
            ],
            "llmCalls": [{
                "provider": "deepseek",
                "provider_call_count": 1,
                "usedMock": False,
            }],
        },
        receipts=[{"messageId": "m1", "status": "completed", "batchId": "b1"}],
        outbox=[],
        dispatches=[],
    )

    assert any(
        "one formal Task is owned by multiple active Goals" in item
        for item in result["failures"]
    )


def test_acceptance_does_not_treat_shared_confirmation_as_task_identity() -> None:
    result = _evaluate(
        preset={
            "id": "parallel-plan-confirmation",
            "group_members": [
                {"id": "owner", "displayName": "Owner", "actorType": "human"},
            ],
            "messages": [
                {"id": "m-release", "author": "Owner", "text": "Release plan"},
                {"id": "m-pricing", "author": "Owner", "text": "Pricing plan"},
                {"id": "m-confirm", "author": "Owner", "text": "Confirm both plans"},
            ],
        },
        snapshot={
            "candidates": [],
            "tasks": [
                {
                    "id": "task-release",
                    "evidence_message_ids": ["m-release", "m-confirm"],
                    "history": [{"reason_codes": ["cross_scope_bundle"]}],
                },
                {
                    "id": "task-pricing",
                    "evidence_message_ids": ["m-pricing", "m-confirm"],
                    "history": [],
                },
            ],
            "agentTasks": [],
            "goalTracks": [{
                "id": "goal-pricing",
                "status": "authorized",
                "semantic_kind": "diagnostic_request",
                "evidence_message_ids": ["m-pricing", "m-confirm"],
                "task_refs": [{"type": "task", "id": "task-pricing"}],
            }],
            "llmCalls": [{
                "provider": "deepseek",
                "provider_call_count": 1,
                "usedMock": False,
            }],
        },
        receipts=[
            {"messageId": item, "status": "completed", "batchId": "b1"}
            for item in ("m-release", "m-pricing", "m-confirm")
        ],
        outbox=[],
        dispatches=[],
    )

    assert not any(
        "component Goals active" in item for item in result["failures"]
    )
