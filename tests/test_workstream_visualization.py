from __future__ import annotations

from copy import deepcopy

import pytest

from gmagent.visualization.service import GroupStateGraphService


def five_tracks() -> dict:
    titles = ["会场预约", "圆桌策划", "活动预算", "线上直播", "开发者比赛"]
    return {
        "schemaVersion": "6.0",
        "group": {"groupKey": "tenant:test:hc", "displayName": "HC Developer Day"},
        "candidates": [{"id": f"c{i}", "title": title, "status": "merged", "target_task_id": f"t{i}",
                        "created_at": "2026-09-01T09:00:00Z", "evidence_message_ids": [f"m{i}"]}
                       for i, title in enumerate(titles)],
        "tasks": [{"id": f"t{i}", "title": title, "status": "active", "source_candidate_id": f"c{i}",
                   "created_at": "2026-09-01T10:00:00Z", "scope": [f"{title}的最新确认内容"],
                   "owner": {"displayName": f"成员{i}"}, "evidence_message_ids": [f"m{i}"]}
                  for i, title in enumerate(titles)],
        "agentTasks": [{"id": "a0", "title": "整理会场比较表", "status": "ready_to_plan", "source_task_id": "t0"}],
        "messages": [{"id": f"m{i}", "text": f"我这边更新一下，{title}还在对接。", "author": {"displayName": f"成员{i}"},
                      "timestamp": f"2026-09-01T10:0{i}:00Z"} for i, title in enumerate(titles)],
        "goalTracks": [], "actionPlans": [],
    }


def project(snapshot: dict | None = None, **kwargs):
    return GroupStateGraphService().project(snapshot or five_tracks(), representation="workstreams", **kwargs)


def tracks(graph):
    return [node for node in graph.nodes if node.kind == "workstream"]


def test_five_tracks_collapse_exact_lifecycle_and_keep_three_status_axes():
    graph = project(include_evidence=True)
    work = tracks(graph)
    assert graph.schema_version == "1.4"
    assert graph.projection_version == "workstreams-1"
    assert graph.representation == "workstreams"
    assert len(work) == 5
    assert len([n for n in graph.nodes if n.kind == "message"]) == 5
    venue = next(n for n in work if n.id == "workstream:intent:c0")
    assert [ref["type"] for ref in venue.data["recordRefs"]] == ["intent", "task", "agent_task"]
    assert venue.data["recognitionStatus"]["value"] == "confirmed"
    assert venue.data["progressStatus"]["value"] == "unknown"
    assert venue.data["executionStatus"]["value"] == "planning"
    assert venue.canonical_status == "confirmed"
    assert graph.summary["unknownProgress"] == 5
    assert venue.data["owner"] == "成员0"
    assert venue.data["latestUpdate"] == "会场预约的最新确认内容"
    assert venue.data["topicId"] == venue.id


def test_identity_is_stable_after_promotion_and_source_retirement():
    initial = five_tracks()
    initial["tasks"] = []
    initial["agentTasks"] = []
    for candidate in initial["candidates"]:
        candidate.pop("target_task_id")
        candidate["status"] = "collecting"
    promoted = five_tracks()
    retired = deepcopy(promoted)
    retired["candidates"] = []
    assert {n.id for n in tracks(project(initial))} == {n.id for n in tracks(project(promoted))}
    assert {n.id for n in tracks(project(initial))} == {n.id for n in tracks(project(retired))}
    assert {n.id for n in tracks(project(promoted, include_evidence=True, scope="all"))} == {n.id for n in tracks(project(promoted))}


def test_only_explicit_identity_merges_never_title_or_cross_goal_plan():
    state = five_tracks()
    state["tasks"][1]["title"] = state["tasks"][0]["title"]
    state["goalTracks"] = [{"id": "g0", "goal": "共同活动", "status": "active"},
                           {"id": "g1", "goal": "共同活动", "status": "active"}]
    state["actionPlans"] = [{"action_plan_id": "p0", "goal_ids": ["g0", "g1"], "status": "accepted"}]
    assert len(tracks(project(state))) == 7
    state["goalTracks"][0]["canonical_work_id"] = "same-work"
    state["tasks"][0]["work_intent_id"] = "same-work"
    assert len(tracks(project(state))) == 6


def test_missing_shared_lifecycle_source_does_not_duplicate_ids():
    state = five_tracks()
    state["candidates"] = []
    state["tasks"][1]["source_candidate_id"] = "c0"
    work = tracks(project(state))
    assert len(work) == 4
    assert len({n.id for n in work}) == len(work)


@pytest.mark.parametrize("statement", [
    "不是全部完成，场地还没批。", "直播已完成，会场仍需确认。", "不要把这个保留为当前风险。",
    "请勿标记已完成；比赛完成不等于直播结束。", "没有阻塞，但是还没开始。",
])
def test_statements_do_not_infer_status_or_clear_authoritative_facts(statement):
    state = five_tracks()
    record = state["tasks"][0]
    record.update({"scope": [statement], "dependencies": ["消防图", "task-external"], "risks": ["审批未定"]})
    state["messages"][0]["text"] = statement
    venue = next(n for n in tracks(project(state)) if n.id.endswith("c0"))
    assert venue.data["progressStatus"]["value"] == "unknown"
    assert venue.canonical_status == "confirmed"
    assert not venue.terminal
    assert venue.data["dependencies"] == ["消防图", "task-external"]
    assert venue.data["risks"] == ["审批未定"]
    assert venue.data["latestUpdate"] == statement


def test_execution_success_is_not_business_completion_and_terminal_scope_is_explicit():
    state = five_tracks()
    state["agentTasks"][0]["execution_status"] = "completed"
    state["tasks"][1]["status"] = "completed"
    state["tasks"][2]["status"] = "cancelled"
    state["tasks"][2]["progress_status"] = "running"
    state["tasks"][3]["progress_status"] = "blocked"
    state["tasks"][4]["progressStatus"] = {"value": "in_progress"}
    active = tracks(project(state, scope="active"))
    assert {n.id for n in active} == {"workstream:intent:c0", "workstream:intent:c3", "workstream:intent:c4"}
    assert next(n for n in active if n.id.endswith("c0")).data["progressStatus"]["value"] == "unknown"
    assert len(tracks(project(state, scope="all"))) == 5
    attention = tracks(project(state, scope="attention"))
    assert [n.id for n in attention] == ["workstream:intent:c3"]


def test_shared_evidence_is_one_outer_node_with_two_provenance_edges():
    state = five_tracks()
    state["tasks"][1]["evidence_message_ids"].append("m0")
    graph = project(state, include_evidence=True)
    assert len([n for n in graph.nodes if n.id == "message:m0"]) == 1
    edges = [e for e in graph.relation_edges if e.source == "message:m0" and e.kind == "evidence_for"]
    assert {e.target for e in edges} == {"workstream:intent:c0", "workstream:intent:c1"}
    assert next(n for n in graph.nodes if n.id == "message:m0").data["sharedEvidence"] is True
    assert all(n.kind != "message" for n in project(state).nodes)
    assert len(next(n for n in tracks(project(state)) if n.id.endswith("c0")).data["evidence"]) == 1


def test_retracted_evidence_is_not_exposed_and_history_evidence_is_preserved():
    state = five_tracks()
    state["messages"][0]["metadata"] = {"lifecycleStatus": "withdrawn"}
    state["tasks"][0]["history"] = [{"message_id": "m1", "event_type": "update"}]
    graph = project(state, include_evidence=True)
    venue = next(n for n in tracks(graph) if n.id.endswith("c0"))
    assert [item["id"] for item in venue.data["evidence"]] == ["m1"]
    assert "message:m0" not in {n.id for n in graph.nodes}
    assert any("不可用" in warning for warning in venue.data["statusWarnings"])


def test_budget_retains_business_before_evidence_and_has_no_dangling_edges():
    graph = project(include_evidence=True, max_nodes=7)
    assert len(tracks(graph)) == 5
    assert len(graph.nodes) == 7
    assert graph.diagnostics.truncated_node_count == 4
    ids = {node.id for node in graph.nodes}
    assert all(edge.source in ids and edge.target in ids for edge in [*graph.layout_edges, *graph.relation_edges])
    assert len(project(include_evidence=True, max_nodes=1).nodes) == 1


def test_dependencies_link_exact_tasks_and_topics_are_never_inferred():
    state = five_tracks()
    state["tasks"][0].update({"dependencies": ["t1", "圆桌策划"], "topic_id": "activity-logistics", "topic_label": "后勤"})
    graph = project(state)
    venue = next(n for n in tracks(graph) if n.id.endswith("c0"))
    assert venue.data["topicId"] == "activity-logistics"
    assert venue.data["topicLabel"] == "后勤"
    assert [(e.source, e.target) for e in graph.relation_edges if e.kind == "depends_on"] == [("workstream:intent:c0", "workstream:intent:c1")]


def test_projection_is_read_only_and_cache_returns_isolated_values(monkeypatch):
    state = five_tracks()
    original = deepcopy(state)
    service = GroupStateGraphService(cache_size=2)
    graph = service.project(state, representation="workstreams")
    token = graph.state_token
    graph.nodes[1].data["risks"].append("caller mutation")
    import gmagent.visualization.service as module
    original_projector = module.project_workstreams
    calls = []

    def counting(*args, **kwargs):
        calls.append(1)
        return original_projector(*args, **kwargs)

    monkeypatch.setattr(module, "project_workstreams", counting)
    again = service.project(state, representation="workstreams")
    assert not calls
    assert again.nodes[1].data["risks"] == []
    assert state == original
    state["tasks"][0]["scope"].append("新进展")
    refreshed = service.project(state, representation="workstreams")
    assert calls == [1]
    assert refreshed.state_token != token
    service.project(state, representation="workstreams", include_evidence=True)
    assert len(service._cache) == 2


def test_legacy_default_and_version_contract_are_backwards_compatible():
    service = GroupStateGraphService()
    graph = service.project(five_tracks())
    assert graph.schema_version == "1.3"
    assert graph.representation == "records"
    assert graph.projection_version == service.projection_version("records")
    assert not tracks(graph)
    assert service.projection_version("workstreams") == "workstreams-1"
    with pytest.raises(ValueError):
        service.project(five_tracks(), representation="not-a-mode")


def test_canonical_identity_stays_stable_when_candidate_joins_goal():
    state = five_tracks()
    state.update({"candidates": [], "tasks": [], "agentTasks": [],
                  "goalTracks": [{"id": "g1", "goal": "活动筹备", "canonical_work_id": "w1", "status": "active"}]})
    before = tracks(project(state))[0].id
    state["candidates"] = [{"id": "c1", "title": "活动筹备", "work_intent_id": "w1", "status": "pending"}]
    assert len(tracks(project(state))) == 1
    assert tracks(project(state))[0].id == before == "workstream:canonical:w1"


def test_nested_legacy_candidate_description_is_displayed_without_promoting_proposed_status():
    state = five_tracks()
    state.update({"tasks": [], "agentTasks": [], "candidates": [{
        "id": "legacy", "status": "pending", "event": {
            "status": "completed", "evidence_message_ids": ["m0"],
            "task_description": {"title": "准备会场", "objective": "确认容量", "owner": "小林",
                                 "scope": ["是不是已经完成了？"], "risks": ["消防未确认"]}}}]})
    original = deepcopy(state)
    node = tracks(project(state))[0]
    assert node.label == "准备会场"
    assert node.data["owner"] == "小林"
    assert node.data["progressStatus"]["value"] == "unknown"
    assert node.data["recognitionStatus"]["value"] == "forming"
    assert node.data["latestUpdateSource"] == "intent_scope"
    assert node.data["evidence"][0]["id"] == "m0"
    assert state == original


@pytest.mark.parametrize("terminal,canonical", [
    ("cancelled", "cancelled"), ("rejected", "cancelled"), ("suppressed", "superseded"),
    ("completed", "completed"), ("failed", "failed"),
])
def test_stale_business_progress_never_resurrects_a_terminal_task(terminal, canonical):
    state = five_tracks()
    state["tasks"][0].update({"status": terminal, "progress_status": "running"})
    assert not any(n.id.endswith("c0") for n in tracks(project(state, scope="active")))
    node = next(n for n in tracks(project(state, scope="all")) if n.id.endswith("c0"))
    assert node.canonical_status == canonical
    assert node.data["progressStatus"]["source"] == "task.status"
    assert any("不一致" in warning for warning in node.data["statusWarnings"])


def test_mixed_agent_execution_keeps_attention_and_running_metrics():
    state = five_tracks()
    state["agentTasks"] = [
        {"id": "a0", "source_task_id": "t0", "execution_status": "running"},
        {"id": "a1", "source_task_id": "t0", "execution_status": "failed"},
    ]
    graph = project(state, scope="attention")
    assert [n.id for n in tracks(graph)] == ["workstream:intent:c0"]
    assert tracks(graph)[0].data["executionStatus"]["value"] == "mixed"
    assert tracks(graph)[0].data["progressStatus"]["value"] == "unknown"
    assert graph.summary["executing"] == 1


def test_identity_aliases_merge_transitively_and_ignore_collection_order():
    state = five_tracks()
    state["tasks"][0].update({"canonical_work_id": "new-work", "work_intent_id": "old-work"})
    state["tasks"][1]["canonical_work_id"] = "old-work"
    state["agentTasks"][0]["canonical_work_id"] = "new-work"
    first = project(state, scope="all").model_dump(by_alias=True)
    for key in ("candidates", "tasks", "agentTasks", "messages"):
        state[key].reverse()
    second = project(state, scope="all").model_dump(by_alias=True)
    assert len(tracks(project(state))) == 4
    assert first["nodes"] == second["nodes"]
    assert first["relationEdges"] == second["relationEdges"]


def test_committed_snapshot_reader_only_loads_and_does_not_mutate_source():
    from gmagent.visualization.snapshot_reader import read_committed_graph_snapshot

    record = {"group_key": "hc", "tenant_id": "tenant", "platform": "test", "group_id": "hc",
              "display_name": "HC Developer Day", "group_members": [{"id": "m0", "displayName": "小林"}],
              "metadata": {}, "snapshot": five_tracks()}
    original = deepcopy(record)

    class Store:
        calls = []

        def load_group(self, group_key):
            self.calls.append(group_key)
            return record

    store = Store()
    committed = read_committed_graph_snapshot(store, "hc")
    graph = project(committed, include_evidence=True)
    assert graph.group_key == "hc"
    assert store.calls == ["hc"]
    assert record == original
    committed["group"]["members"][0]["displayName"] = "external mutation"
    assert record == original


def test_brief_exposes_accepted_delivery_and_exact_latest_discussion_not_last_scope():
    state = five_tracks()
    state["tasks"][0].update({
        "objective": "按新日期发布活动",
        "deliverable": "周六版本的执行包（素材、名单、法务结论、回滚方案、检查清单）",
        "scope": ["本城会员，去重，近30天投诉用户先排除"],
        "constraints": ["法务确认后发布"],
        "acceptance_criteria": ["检查清单完整"],
        "execution_steps": ["汇总素材与名单"],
        "updated_from_message_id": "m-latest",
    })
    state["messages"].append({"id": "m-latest", "text": "明天下午四点前给我执行包，按周六版本来。",
                              "author": "阿宁", "timestamp": "2026-09-01T10:08:00Z"})
    original = deepcopy(state)
    node = next(n for n in tracks(project(state, include_evidence=True)) if n.id.endswith("c0"))
    data = node.data
    assert data["sourceRecordKind"] == "task"
    assert data["objective"] == "按新日期发布活动"
    assert data["deliverable"] == state["tasks"][0]["deliverable"]
    assert data["scope"] == ["本城会员，去重，近30天投诉用户先排除"]
    assert data["constraints"] == ["法务确认后发布"]
    assert data["acceptanceCriteria"] == ["检查清单完整"]
    assert data["executionSteps"] == ["汇总素材与名单"]
    assert data["latestDiscussion"]["id"] == "m-latest"
    assert data["latestDiscussion"]["text"] == "明天下午四点前给我执行包，按周六版本来。"
    assert data["latestDiscussionMessageId"] == "m-latest"
    assert data["latestDiscussionSource"] == "task.updated_from_message_id"
    assert data["latestUpdate"] == data["scope"][-1]  # Backwards-compatible, not the new brief.
    assert "m-latest" in data["evidenceMessageIds"]
    assert state == original
    data["scope"].append("外部修改")
    data["executionSteps"].append("外部修改")
    assert state == original


@pytest.mark.parametrize("availability", ["withdrawn", "absent"])
def test_latest_discussion_never_substitutes_another_quote_for_unavailable_source(availability):
    state = five_tracks()
    state["tasks"][0]["updated_from_message_id"] = "m-latest"
    if availability == "withdrawn":
        state["messages"].append({"id": "m-latest", "text": "不可展示的撤回原话",
                                  "metadata": {"lifecycleStatus": "withdrawn"}})
    data = next(n for n in tracks(project(state)) if n.id.endswith("c0")).data
    assert data["evidence"][0]["id"] == "m0"  # Another valid quote still exists.
    assert data["latestDiscussion"] is None
    assert data["latestDiscussionMessageId"] == "m-latest"
    assert data["latestDiscussionSource"] == "task.updated_from_message_id"
    assert any("未用其他对话替代" in warning for warning in data["statusWarnings"])


def test_latest_discussion_is_unknown_without_an_explicit_update_source():
    data = next(n for n in tracks(project()) if n.id.endswith("c0")).data
    assert data["evidence"]
    assert data["latestDiscussion"] is None
    assert data["latestDiscussionMessageId"] is None
    assert data["latestDiscussionSource"] == "unavailable"


def test_discussion_changes_keep_source_order_exact_deltas_and_separate_timestamps():
    state = five_tracks()
    delta = [{"field": "deadline", "operation": "set", "value": "明天下午四点前"}]
    state["tasks"][0]["history"] = [
        {"event_type": "update", "message_id": "m0", "at": "2026-09-06T10:00:00Z",
         "source": "v6_action_plan", "reason_codes": ["explicit_deadline"], "field_ops": delta},
        {"event_type": "block", "message_id": "m1", "at": "2026-09-05T09:00:00Z", "status": "blocked"},
        {"event_type": "update", "message_id": "withdrawn", "at": "2026-09-07T09:00:00Z"},
    ]
    state["messages"].append({"id": "withdrawn", "text": "不要再展示的原话",
                              "metadata": {"lifecycleStatus": "withdrawn"}})
    original = deepcopy(state)
    data = next(n for n in tracks(project(state)) if n.id.endswith("c0")).data
    changes = data["discussionChanges"]
    assert [item["messageId"] for item in changes] == ["m0", "m1", "withdrawn"]
    assert [item["sourceIndex"] for item in changes] == [0, 1, 2]
    assert changes[0]["timestamp"] == "2026-09-06T10:00:00Z"
    assert changes[0]["evidence"]["timestamp"] == "2026-09-01T10:00:00Z"
    assert changes[0]["changes"] == delta
    assert changes[0]["changesSource"] == "task.history.field_ops"
    assert changes[0]["source"] == "v6_action_plan"
    assert changes[0]["sourceRecordKind"] == "task"
    assert changes[0]["sourceRecordId"] == "t0"
    assert changes[0]["reasonCodes"] == ["explicit_deadline"]
    assert changes[1]["type"] == "block"
    assert changes[1]["status"] == "blocked"
    assert changes[1]["changes"] == []  # No inferred delta from the quote or event type.
    assert changes[2]["evidence"] is None
    assert data["progressStatus"]["value"] == "unknown"  # Old block event is not current state.
    assert state == original
    changes[0]["changes"][0]["value"] = "外部修改"
    assert state == original


def test_missing_block_reason_is_not_fabricated_from_risks_or_history():
    state = five_tracks()
    state["tasks"][0].update({"status": "blocked", "risks": ["旧二维码是否还能关闭需确认"],
                              "history": [{"event_type": "block", "message_id": "m0",
                                           "reason_codes": ["scope_confirmed"]}]})
    data = next(n for n in tracks(project(state)) if n.id.endswith("c0")).data
    assert data["progressStatus"]["value"] == "blocked"
    assert data["blockingReason"] is None
    assert data["risks"] == ["旧二维码是否还能关闭需确认"]
    assert data["discussionChanges"][0]["changes"] == []


@pytest.mark.parametrize("risk_key,dependency_key", [
    ("resolved_risks", "resolved_dependencies"),
    ("resolvedRisks", "resolvedDependencies"),
])
def test_resolved_fields_only_pass_through_explicit_source_arrays(risk_key, dependency_key):
    state = five_tracks()
    state["tasks"][0].update({
        "risks": ["旧二维码是否还能关闭需确认", "审批尚未结束"],
        "dependencies": ["消防图", "法务审批"],
        risk_key: [{"text": "旧二维码是否还能关闭需确认", "status": "resolved"}],
        dependency_key: ["消防图"],
        "scope": ["审批已经结束，但不要借这句话修改正式记录"],
    })
    original = deepcopy(state)
    data = next(n for n in tracks(project(state)) if n.id.endswith("c0")).data
    assert data["risks"] == original["tasks"][0]["risks"]
    assert data["dependencies"] == original["tasks"][0]["dependencies"]
    assert data["resolvedRisks"] == original["tasks"][0][risk_key]
    assert data["resolvedDependencies"] == ["消防图"]
    assert state == original
    data["resolvedRisks"][0]["text"] = "外部修改"
    data["resolvedDependencies"].append("外部修改")
    assert state == original


def test_resolved_fields_default_empty_without_source_resolution_records():
    state = five_tracks()
    state["tasks"][0]["scope"] = ["风险已解决，依赖已解除"]
    data = next(n for n in tracks(project(state)) if n.id.endswith("c0")).data
    assert data["resolvedRisks"] == []
    assert data["resolvedDependencies"] == []


def test_resolved_fields_require_arrays_and_keep_explicit_empty_primary_field():
    state = five_tracks()
    state["tasks"][0].update({"resolved_risks": [], "resolvedRisks": ["旧字段"],
                              "resolved_dependencies": "全部已解决"})
    data = next(n for n in tracks(project(state)) if n.id.endswith("c0")).data
    assert data["resolvedRisks"] == []
    assert data["resolvedDependencies"] == []


def test_legacy_condition_text_is_unverified_without_borrowing_task_provenance():
    state = five_tracks()
    state["tasks"][0].update({
        "status": "blocked", "dependencies": ["税率回写补丁", "外贸复验"],
        "risks": ["准备照常，最终 go/no-go 等 UAT"], "field_items": [],
        "updated_from_message_id": "m4", "updated_at": "2026-09-06T10:00:00Z",
    })
    original = deepcopy(state)
    data = next(n for n in tracks(project(state)) if n.id.endswith("c0")).data
    assert data["conditionFacts"] == {
        "dependencies": [
            {"text": text, "status": "unverified", "evidenceMessageIds": [],
             "sourceMessageId": None, "observedAt": None, "source": "task.dependencies"}
            for text in ["税率回写补丁", "外贸复验"]
        ],
        "risks": [{"text": "准备照常，最终 go/no-go 等 UAT", "status": "unverified",
                   "evidenceMessageIds": [], "sourceMessageId": None, "observedAt": None,
                   "source": "task.risks"}],
    }
    assert data["blockingReason"] is None
    assert data["progressStatus"]["value"] == "blocked"
    assert data["dependencies"] == original["tasks"][0]["dependencies"]
    assert data["latestDiscussion"]["id"] == "m4"
    assert state == original


def test_condition_facts_preserve_field_lifecycle_and_only_exact_field_evidence():
    state = five_tracks()
    state["tasks"][0].update({
        "status": "blocked", "dependencies": ["税率回写补丁", "外贸复验", "其他待核实条件"],
        "risks": ["旧二维码"], "updated_from_message_id": "m4", "blocking_reason": "已有明确原因",
        "field_items": [
            {"id": "f1", "field": "dependencies", "value": "税率回写补丁", "status": "active",
             "evidence_message_ids": ["m1", "m1", "", None, 42], "source_message_id": "m-fact",
             "created_at": "2026-09-02T10:00:00+08:00", "reason": "原字段原因"},
            {"id": "f2", "field": "dependency", "value": "外贸复验", "status": "resolved",
             "evidence_message_ids": ["m2"], "source_message_id": "m2"},
            {"id": "f3", "field": "risks", "value": "旧二维码", "status": "withdrawn",
             "evidence_message_ids": ["m3"], "source_message_id": "m3"},
            {"id": "f4", "field": "scope", "value": "不应冒充依赖", "status": "active"},
        ],
    })
    state["messages"].append({"id": "m-fact", "text": "补丁等回写验证后再确认。",
                              "timestamp": "2026-09-02T09:00:00+08:00", "author": "小林"})
    original = deepcopy(state)
    graph = project(state, include_evidence=True)
    data = next(n for n in tracks(graph) if n.id.endswith("c0")).data
    dependencies = data["conditionFacts"]["dependencies"]
    assert dependencies[0] == {
        "text": "税率回写补丁", "status": "active", "evidenceMessageIds": ["m1"],
        "sourceMessageId": "m-fact", "observedAt": "2026-09-02T10:00:00+08:00",
        "source": "task.field_items",
    }
    assert [(item["text"], item["status"]) for item in dependencies] == [
        ("税率回写补丁", "active"), ("外贸复验", "resolved"), ("其他待核实条件", "unverified")]
    assert data["conditionFacts"]["risks"][0]["status"] == "withdrawn"
    assert data["blockingReason"] == "已有明确原因"
    assert data["progressStatus"]["value"] == "blocked"  # Conditions never rewrite business progress.
    assert "m-fact" in data["evidenceMessageIds"]
    assert next(item for item in data["evidence"] if item["id"] == "m-fact")["text"] == "补丁等回写验证后再确认。"
    assert "message:m-fact" in {node.id for node in graph.nodes}
    assert all("m4" not in fact["evidenceMessageIds"] for fact in dependencies)
    assert state == original
    dependencies[0]["evidenceMessageIds"].append("external-mutation")
    assert state == original


@pytest.mark.parametrize("field_key,field_items", [
    ("field_items", [{"field": "dependency", "value": "消防图", "status": "active"}]),
    ("field_items", {"fact-1": {"field": "dependencies", "value": "消防图", "status": "active"}}),
    ("field_items", {"dependencies": [{"value": "消防图", "status": "active"}]}),
    ("field_items", {"dependency": {"fact-1": {"value": "消防图", "status": "active"}}}),
    ("field_items", {"dependencies": {"value": "消防图", "status": "active"}}),
    ("fieldItems", [{"fieldName": "dependency", "text": "消防图", "status": "ACTIVE"}]),
])
def test_condition_facts_accept_historical_flat_and_dictionary_shapes(field_key, field_items):
    state = five_tracks()
    state["tasks"][0].update({field_key: field_items, "dependencies": ["消防图"]})
    original = deepcopy(state)
    data = next(n for n in tracks(project(state)) if n.id.endswith("c0")).data
    assert data["conditionFacts"]["dependencies"] == [{
        "text": "消防图", "status": "active", "evidenceMessageIds": [], "sourceMessageId": None,
        "observedAt": None, "source": f"task.{field_key}",
    }]
    assert data["progressStatus"]["value"] == "unknown"
    assert state == original


@pytest.mark.parametrize("raw_status,status", [
    (" ACTIVE ", "active"), ("RESOLVED", "resolved"), ("Withdrawn", "withdrawn"),
    ("superseded", "superseded"), ("removed", "withdrawn"), ("retracted", "withdrawn"),
    ("COMPLETED", "completed"), ("CANCELLED", "cancelled"), ("canceled", "cancelled"), ("rejected", "rejected"),
    ("satisfied", "resolved"), ("blocked", "unverified"), ("maybe", "unverified"),
    (None, "unverified"), (True, "unverified"),
])
def test_condition_status_normalization_does_not_infer_blocking(raw_status, status):
    state = five_tracks()
    state["tasks"][0]["field_items"] = [{"field": "risk", "value": "审批条件", "status": raw_status}]
    data = next(n for n in tracks(project(state)) if n.id.endswith("c0")).data
    assert data["conditionFacts"]["risks"][0]["status"] == status
    assert data["blockingReason"] is None
    assert data["progressStatus"]["value"] == "unknown"


def test_condition_fact_aliases_preserve_exact_provenance_without_task_time_fallback():
    state = five_tracks()
    state["tasks"][0].update({
        "updated_at": "2026-09-09T10:00:00Z", "updated_from_message_id": "m4",
        "fieldItems": {"risks": [
            {"text": "审批窗口", "status": "superseded", "evidenceMessageIds": ["m1", "missing"],
             "sourceMessageId": "m2", "observedAt": "2026-09-02T10:00:00Z"},
            {"text": "新窗口", "status": "active", "messageId": "m3", "timestamp": "2026-09-03T10:00:00Z"},
            {"text": "无记录时间", "status": "active", "evidenceMessageIds": "m4"},
        ]},
    })
    data = next(n for n in tracks(project(state)) if n.id.endswith("c0")).data
    facts = data["conditionFacts"]["risks"]
    assert facts[0]["evidenceMessageIds"] == ["m1", "missing"]
    assert facts[0]["sourceMessageId"] == "m2"
    assert facts[0]["observedAt"] == "2026-09-02T10:00:00Z"
    assert facts[1]["sourceMessageId"] == "m3"
    assert facts[1]["observedAt"] == "2026-09-03T10:00:00Z"
    assert facts[2]["sourceMessageId"] is None
    assert facts[2]["observedAt"] is None
    assert facts[2]["evidenceMessageIds"] == []  # Malformed IDs are not split into characters.
    assert "missing" in data["evidenceMessageIds"]
    assert any("不可用" in warning for warning in data["statusWarnings"])


def test_resolved_field_fact_is_not_resurrected_by_plain_legacy_condition():
    state = five_tracks()
    state["tasks"][0].update({
        "dependencies": [" 消防图 ", "消防图"], "risks": ["OLD RISK"],
        "field_items": [{"field": "dependency", "text": "消防图", "status": "resolved"},
                        {"field": "risk", "text": "Old Risk", "status": "superseded"}],
    })
    data = next(n for n in tracks(project(state)) if n.id.endswith("c0")).data
    assert [(fact["text"], fact["status"]) for fact in data["conditionFacts"]["dependencies"]] == [("消防图", "resolved")]
    assert [(fact["text"], fact["status"]) for fact in data["conditionFacts"]["risks"]] == [("Old Risk", "superseded")]
    assert data["dependencies"] == [" 消防图 ", "消防图"]
    assert data["risks"] == ["OLD RISK"]


def test_condition_fact_history_is_not_merged_by_text_when_fact_states_differ():
    state = five_tracks()
    state["tasks"][0].update({
        "dependencies": ["复验"], "field_items": [
            {"field": "dependency", "value": "复验", "status": "withdrawn", "source_message_id": "m1"},
            {"field": "dependency", "value": "复验", "status": "active", "source_message_id": "m2"},
        ],
    })
    facts = next(n for n in tracks(project(state)) if n.id.endswith("c0")).data["conditionFacts"]["dependencies"]
    assert [(fact["status"], fact["sourceMessageId"]) for fact in facts] == [("withdrawn", "m1"), ("active", "m2")]


@pytest.mark.parametrize("resolved_key", ["resolved_dependencies", "resolvedDependencies"])
def test_explicit_resolved_arrays_suppress_legacy_fallback_without_invented_evidence(resolved_key):
    state = five_tracks()
    state["tasks"][0].update({"dependencies": ["消防图", "另一条件"], resolved_key: ["消防图"],
                              "updated_from_message_id": "m4"})
    data = next(n for n in tracks(project(state)) if n.id.endswith("c0")).data
    assert data["conditionFacts"]["dependencies"][0] == {
        "text": "消防图", "status": "resolved", "evidenceMessageIds": [], "sourceMessageId": None,
        "observedAt": None, "source": f"task.{resolved_key}",
    }
    assert data["conditionFacts"]["dependencies"][1]["status"] == "unverified"
    assert data["resolvedDependencies"] == ["消防图"]


def test_condition_facts_respect_explicit_empty_primary_aliases():
    state = five_tracks()
    state["tasks"][0].update({
        "field_items": [], "fieldItems": [{"field": "risk", "value": "旧风险", "status": "active"}],
        "resolved_risks": [], "resolvedRisks": ["旧风险"], "risks": ["旧风险"],
    })
    data = next(n for n in tracks(project(state)) if n.id.endswith("c0")).data
    assert data["conditionFacts"]["risks"] == [{
        "text": "旧风险", "status": "unverified", "evidenceMessageIds": [], "sourceMessageId": None,
        "observedAt": None, "source": "task.risks",
    }]


def test_condition_provenance_keeps_reference_but_never_reexposes_withdrawn_message():
    state = five_tracks()
    state["tasks"][0]["field_items"] = [{
        "field": "dependency", "value": "消防图", "status": "active",
        "source_message_id": "withdrawn", "evidence_message_ids": ["withdrawn"],
    }]
    state["messages"].append({"id": "withdrawn", "text": "已经撤回的原话", "metadata": {"lifecycleStatus": "withdrawn"}})
    graph = project(state, include_evidence=True)
    data = next(n for n in tracks(graph) if n.id.endswith("c0")).data
    assert data["conditionFacts"]["dependencies"][0]["evidenceMessageIds"] == ["withdrawn"]
    assert all(item["id"] != "withdrawn" for item in data["evidence"])
    assert "message:withdrawn" not in {node.id for node in graph.nodes}


def test_malformed_condition_values_are_not_stringified_but_explicit_object_lifecycle_is_preserved():
    state = five_tracks()
    state["tasks"][0].update({
        "dependencies": [True, 123, None, {"id": "not-condition-text"},
                         {"text": "仅原始展示值", "status": "resolved", "evidence_message_ids": ["m4"]}],
        "field_items": [{"field": "dependency", "value": {"text": "嵌套对象不是文本"}, "status": "active"},
                        {"field": "scope", "value": "范围不是依赖"}, None],
    })
    facts = next(n for n in tracks(project(state)) if n.id.endswith("c0")).data["conditionFacts"]
    assert facts == {"dependencies": [{
        "text": "仅原始展示值", "status": "resolved", "evidenceMessageIds": ["m4"],
        "sourceMessageId": None, "observedAt": None, "source": "task.dependencies",
    }], "risks": []}


@pytest.mark.parametrize("field", ["dependencies", "risks"])
@pytest.mark.parametrize("text_key", ["text", "value", "label", "title", "name"])
def test_legacy_condition_objects_preserve_text_status_and_only_their_own_provenance(field, text_key):
    state = five_tracks()
    state["tasks"][0].update({
        field: [{text_key: "旧容量问题", "status": "RESOLVED", "evidenceMessageIds": ["m1", "m1"],
                 "sourceMessageId": "m2", "createdAt": "2026-09-02T10:00:00Z"}],
        "updated_from_message_id": "m4", "updated_at": "2026-09-09T10:00:00Z",
    })
    original = deepcopy(state)
    data = next(n for n in tracks(project(state)) if n.id.endswith("c0")).data
    assert data["conditionFacts"][field] == [{
        "text": "旧容量问题", "status": "resolved", "evidenceMessageIds": ["m1"],
        "sourceMessageId": "m2", "observedAt": "2026-09-02T10:00:00Z", "source": f"task.{field}",
    }]
    assert data[field] == original["tasks"][0][field]
    assert state == original


@pytest.mark.parametrize("status", ["resolved", "withdrawn", "superseded", "completed", "cancelled", "rejected"])
@pytest.mark.parametrize("reverse", [False, True])
def test_inactive_legacy_object_cannot_be_revived_by_same_text_string_in_either_order(status, reverse):
    state = five_tracks()
    values = ["旧容量问题", {"label": "旧容量问题", "status": status}]
    state["tasks"][0]["dependencies"] = list(reversed(values)) if reverse else values
    facts = next(n for n in tracks(project(state)) if n.id.endswith("c0")).data["conditionFacts"]["dependencies"]
    assert [(fact["text"], fact["status"]) for fact in facts] == [("旧容量问题", status)]
    assert facts[0]["evidenceMessageIds"] == []
    assert facts[0]["sourceMessageId"] is None
    assert facts[0]["observedAt"] is None


def test_inactive_legacy_object_is_not_erased_by_same_text_active_field_fact():
    state = five_tracks()
    state["tasks"][0].update({
        "dependencies": [{"name": "旧容量问题", "status": "resolved"}],
        "field_items": [{"field": "dependency", "value": "旧容量问题", "status": "active"}],
    })
    facts = next(n for n in tracks(project(state)) if n.id.endswith("c0")).data["conditionFacts"]["dependencies"]
    assert [(fact["status"], fact["source"]) for fact in facts] == [
        ("active", "task.field_items"), ("resolved", "task.dependencies")]


def test_legacy_object_without_lifecycle_or_provenance_remains_unverified():
    state = five_tracks()
    state["tasks"][0].update({"risks": [{"title": "审批条件"}],
                              "updated_from_message_id": "m4", "updated_at": "2026-09-09T10:00:00Z"})
    data = next(n for n in tracks(project(state)) if n.id.endswith("c0")).data
    assert data["conditionFacts"]["risks"] == [{
        "text": "审批条件", "status": "unverified", "evidenceMessageIds": [],
        "sourceMessageId": None, "observedAt": None, "source": "task.risks",
    }]


def test_condition_string_buckets_remain_unverified_and_do_not_require_parallel_raw_lists():
    state = five_tracks()
    state["tasks"][0]["field_items"] = {"dependencies": ["字段桶中的旧字符串"]}
    data = next(n for n in tracks(project(state)) if n.id.endswith("c0")).data
    assert data["conditionFacts"]["dependencies"][0]["status"] == "unverified"
    assert data["conditionFacts"]["dependencies"][0]["source"] == "task.field_items"


@pytest.mark.parametrize("resolution_source", ["field_items", "resolved_dependencies"])
def test_legacy_string_bucket_never_revives_a_recorded_resolved_condition(resolution_source):
    state = five_tracks()
    state["tasks"][0]["field_items"] = {"dependencies": ["消防图"]}
    if resolution_source == "field_items":
        state["tasks"][0]["field_items"]["dependencies"].append({"value": "消防图", "status": "resolved"})
    else:
        state["tasks"][0]["resolved_dependencies"] = ["消防图"]
    facts = next(n for n in tracks(project(state)) if n.id.endswith("c0")).data["conditionFacts"]["dependencies"]
    assert [(fact["text"], fact["status"]) for fact in facts] == [("消防图", "resolved")]


def test_condition_facts_default_empty_and_do_not_infer_from_scope_or_goal_execution():
    state = five_tracks()
    state["tasks"][0]["scope"] = ["依赖已解除，风险已闭环"]
    data = next(n for n in tracks(project(state)) if n.id.endswith("c0")).data
    assert data["conditionFacts"] == {"dependencies": [], "risks": []}
    assert data["progressStatus"]["value"] == "unknown"
